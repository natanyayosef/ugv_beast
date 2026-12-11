"""
ThermalWifiClient for Waveshare ESP32-S3 Thermal Camera (80x62 LWIR, Wi-Fi TCP :3333).

Responsibilities (per UGV_Beast_System_Architecture.pdf & System_Architecture_p3_fire_module.png):
1. Accepts incoming Wi-Fi TCP connections from the ESP32-S3 on port 3333 (default), or connects out
   to UGV_THERMAL_HOST:3333 when UGV_THERMAL_HOST is specified.
2. Decodes 80x62 radiometric temperature frames (°C), supporting:
   - Headered binary packets: b"THRM" + uint16(w) + uint16(h) + uint8(dtype) + uint8(reserved) + payload
     (dtype 0 = float32 °C, dtype 1 = int16 centi-°C [val / 100.0], dtype 2 = uint16 centi-Kelvin [val / 100.0 - 273.15])
   - Raw float32 stream (80 * 62 * 4 = 19840 bytes per frame) when framed with magic b"TF32"
   - Optional simulation mode (UGV_MOCK_THERMAL=1) for offline testing before hardware arrival.
3. Computes continuous Min / Center / Max °C statistics and encodes perceptual Inferno MJPEG frames.
4. Supports sending PWM water-pump commands back over the active ESP32-S3 TCP socket (with E-Stop cutoff).
5. Zero CPU impact and clean disconnected state when the physical camera is not yet connected.
"""
from __future__ import annotations

import io
import json
import math
import os
import socket
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

THERMAL_W = 80
THERMAL_H = 62
THERMAL_PIXELS = THERMAL_W * THERMAL_H
THERMAL_PORT = int(os.environ.get("UGV_THERMAL_PORT", "3333"))
THERMAL_HOST = (os.environ.get("UGV_THERMAL_HOST") or "").strip() or None
THERMAL_STALE_SEC = float(os.environ.get("UGV_THERMAL_STALE_SEC", "3.0"))

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore


# Key stops for perceptual Inferno colormap (matches frontend .inferno-bar gradient)
_INFERNO_STOPS: Tuple[Tuple[float, Tuple[int, int, int]], ...] = (
    (0.00, (0, 0, 4)),
    (0.25, (66, 10, 104)),
    (0.50, (147, 38, 103)),
    (0.75, (221, 81, 58)),
    (0.90, (252, 165, 10)),
    (1.00, (252, 255, 164)),
)


def _build_inferno_lut() -> List[Tuple[int, int, int]]:
    lut: List[Tuple[int, int, int]] = []
    for i in range(256):
        t = i / 255.0
        rgb = _INFERNO_STOPS[-1][1]
        for idx in range(len(_INFERNO_STOPS) - 1):
            t0, c0 = _INFERNO_STOPS[idx]
            t1, c1 = _INFERNO_STOPS[idx + 1]
            if t0 <= t <= t1:
                u = (t - t0) / max(1e-6, (t1 - t0))
                rgb = (
                    int(round(c0[0] + u * (c1[0] - c0[0]))),
                    int(round(c0[1] + u * (c1[1] - c0[1]))),
                    int(round(c0[2] + u * (c1[2] - c0[2]))),
                )
                break
        lut.append(rgb)
    return lut


_INFERNO_LUT = _build_inferno_lut()


def _recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except socket.timeout:
            continue
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


class ThermalWifiClient:
    """Thread-safe Wi-Fi TCP receiver, Inferno MJPEG encoder, and raw matrix provider."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._frame_cond = threading.Condition()

        self.mock_enabled: bool = os.environ.get("UGV_MOCK_THERMAL") == "1"
        self.port: int = THERMAL_PORT
        self.target_host: Optional[str] = THERMAL_HOST

        self._peer_sock: Optional[socket.socket] = None
        self._peer_addr: Optional[str] = None
        self._last_frame_ts: float = 0.0
        self.fps: float = 0.0
        self.error: Optional[str] = None

        # Latest 80x62 float32 bytes (little-endian, row-major, 19840 bytes) & stats
        self._latest_raw_f32: Optional[bytes] = None
        self._latest_matrix_list: Optional[List[float]] = None
        self._latest_jpeg: Optional[bytes] = None
        self._latest_low_jpeg: Optional[bytes] = None
        self._temps: Dict[str, Optional[float]] = {"min": None, "center": None, "max": None}

        self._viewers: int = 0
        self._pump_pwm_percent: int = 0
        self._running: bool = True

        if self.mock_enabled:
            threading.Thread(
                target=self._mock_loop, daemon=True, name="ugv-thermal-mock"
            ).start()
        elif self.target_host:
            threading.Thread(
                target=self._outbound_client_loop, daemon=True, name="ugv-thermal-client"
            ).start()
        else:
            threading.Thread(
                target=self._tcp_server_loop, daemon=True, name="ugv-thermal-server"
            ).start()

    @property
    def connected(self) -> bool:
        if self.mock_enabled:
            return True
        if self._last_frame_ts <= 0:
            return False
        return (time.time() - self._last_frame_ts) <= THERMAL_STALE_SEC

    @property
    def source(self) -> Optional[str]:
        if self.mock_enabled:
            return "simulation:thermal-80x62"
        if self.connected and self._peer_addr:
            return f"tcp:{self._peer_addr}"
        return None

    def get_temps(self) -> Dict[str, Optional[float]]:
        if not self.connected:
            return {"min": None, "center": None, "max": None}
        with self._lock:
            return dict(self._temps)

    def get_raw_snapshot(self) -> Tuple[bool, float, Dict[str, Optional[float]], Optional[bytes], Optional[List[float]]]:
        """Returns (connected, timestamp, temps_dict, raw_float32_bytes, float_list)."""
        if not self.connected:
            return False, 0.0, {"min": None, "center": None, "max": None}, None, None
        with self._lock:
            raw_b = self._latest_raw_f32
            ts = self._last_frame_ts
            temps = dict(self._temps)
            mat_list = self._latest_matrix_list
            if mat_list is None and raw_b is not None:
                mat_list = [round(v, 2) for v in struct.unpack(f"<{THERMAL_PIXELS}f", raw_b)]
                self._latest_matrix_list = mat_list
        return raw_b is not None, ts, temps, raw_b, mat_list

    def add_viewer(self) -> None:
        with self._lock:
            self._viewers += 1

    def remove_viewer(self) -> None:
        with self._lock:
            self._viewers = max(0, self._viewers - 1)

    def wait_for_jpeg(self, low_quality: bool = False, timeout: float = 1.0) -> Optional[bytes]:
        with self._frame_cond:
            self._frame_cond.wait(timeout=timeout)
            if not self.connected:
                return None
            return self._latest_low_jpeg if low_quality else self._latest_jpeg

    def get_latest_jpeg(self) -> Optional[bytes]:
        if not self.connected:
            return None
        with self._lock:
            return self._latest_jpeg

    def send_pump_pwm(self, duty_percent: int) -> bool:
        """Sends PWM duty command (0..100%) to the ESP32-S3 controller over the active TCP link."""
        duty = max(0, min(100, int(duty_percent)))
        with self._lock:
            self._pump_pwm_percent = duty
            sock = self._peer_sock
        if self.mock_enabled:
            return True
        if sock is None:
            return False
        try:
            msg = json.dumps({"cmd": "pump", "pwm": duty}).encode("utf-8") + b"\n"
            sock.sendall(msg)
            return True
        except OSError:
            return False

    def emergency_stop_pump(self) -> None:
        """Immediately zeroes pump PWM on E-Stop or communication loss."""
        self.send_pump_pwm(0)

    # ------------------------------------------------------------------
    # Frame ingestion & Inferno rendering
    # ------------------------------------------------------------------
    def _ingest_f32_bytes(self, raw_f32: bytes, fps_tracker: List[float]) -> None:
        if len(raw_f32) != THERMAL_PIXELS * 4:
            return

        now = time.time()
        fps_tracker[0] += 1
        dt = now - fps_tracker[1]
        if dt >= 1.5:
            self.fps = round(fps_tracker[0] / dt, 1)
            fps_tracker[0] = 0.0
            fps_tracker[1] = now

        if np is not None:
            mat = np.frombuffer(raw_f32, dtype="<f4").reshape((THERMAL_H, THERMAL_W))
            t_min = float(np.nanmin(mat))
            t_max = float(np.nanmax(mat))
            cy, cx = THERMAL_H // 2, THERMAL_W // 2
            t_center = float(np.nanmean(mat[cy - 1 : cy + 2, cx - 1 : cx + 2]))
        else:
            vals = struct.unpack(f"<{THERMAL_PIXELS}f", raw_f32)
            t_min = min(vals)
            t_max = max(vals)
            center_idx = (THERMAL_H // 2) * THERMAL_W + (THERMAL_W // 2)
            t_center = vals[center_idx]
            mat = None

        temps = {
            "min": round(t_min, 1),
            "center": round(t_center, 1),
            "max": round(t_max, 1),
        }

        # Encode JPEG only if someone is watching thermal stream or no frame cached yet
        need_jpeg = self._viewers > 0 or self._latest_jpeg is None
        jpeg_bytes: Optional[bytes] = None
        low_jpeg_bytes: Optional[bytes] = None
        if need_jpeg:
            jpeg_bytes, low_jpeg_bytes = self._encode_inferno_jpegs(raw_f32, mat, t_min, t_max)

        with self._lock:
            self._latest_raw_f32 = raw_f32
            self._latest_matrix_list = None  # computed lazily if JSON /raw is requested
            self._temps = temps
            self._last_frame_ts = now
            self.error = None
            if jpeg_bytes:
                self._latest_jpeg = jpeg_bytes
                self._latest_low_jpeg = low_jpeg_bytes or jpeg_bytes

        with self._frame_cond:
            self._frame_cond.notify_all()

    def _encode_inferno_jpegs(
        self, raw_f32: bytes, mat: Any, t_min: float, t_max: float
    ) -> Tuple[Optional[bytes], Optional[bytes]]:
        # Dynamic span with minimum 8°C floor so uniform ambient rooms don't flicker wildly
        lo = min(t_min, 20.0) if (t_max - t_min) < 8.0 else t_min
        hi = max(t_max, lo + 8.0)
        span = max(1e-3, hi - lo)

        if np is not None and cv2 is not None and mat is not None:
            norm = np.clip((mat - lo) / span * 255.0, 0, 255).astype(np.uint8)
            colored = cv2.applyColorMap(norm, cv2.COLORMAP_INFERNO)
            up = cv2.resize(colored, (640, 496), interpolation=cv2.INTER_CUBIC)
            # Subtle center reticle
            cv2.drawMarker(up, (320, 248), (238, 242, 247), cv2.MARKER_CROSS, 14, 1, cv2.LINE_AA)
            ok1, enc1 = cv2.imencode(".jpg", up, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            small = cv2.resize(colored, (320, 248), interpolation=cv2.INTER_LINEAR)
            ok2, enc2 = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 60])
            return (enc1.tobytes() if ok1 else None, enc2.tobytes() if ok2 else None)

        if Image is not None:
            vals = struct.unpack(f"<{THERMAL_PIXELS}f", raw_f32)
            rgb_bytes = bytearray(THERMAL_PIXELS * 3)
            for idx, v in enumerate(vals):
                q = int(max(0.0, min(255.0, (v - lo) / span * 255.0)))
                r, g, b = _INFERNO_LUT[q]
                base = idx * 3
                rgb_bytes[base] = r
                rgb_bytes[base + 1] = g
                rgb_bytes[base + 2] = b
            img = Image.frombytes("RGB", (THERMAL_W, THERMAL_H), bytes(rgb_bytes))
            big = img.resize((640, 496), resample=Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            big.save(buf, format="JPEG", quality=80)
            small = img.resize((320, 248), resample=Image.Resampling.BILINEAR)
            buf_s = io.BytesIO()
            small.save(buf_s, format="JPEG", quality=60)
            return buf.getvalue(), buf_s.getvalue()

        return None, None

    # ------------------------------------------------------------------
    # TCP Transport Loops (Server on :3333 or Outbound Client)
    # ------------------------------------------------------------------
    def _tcp_server_loop(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", self.port))
            srv.listen(1)
            srv.settimeout(2.0)
        except OSError as exc:
            self.error = f"שגיאה בפתיחת פורט מצלמה טרמית ({self.port}): {exc}"
            return

        while self._running:
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            peer = f"{addr[0]}:{addr[1]}"
            self._handle_connection(conn, peer)

    def _outbound_client_loop(self) -> None:
        assert self.target_host is not None
        while self._running:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(3.0)
            try:
                sock.connect((self.target_host, self.port))
                self._handle_connection(sock, f"{self.target_host}:{self.port}")
            except OSError as exc:
                self.error = f"ממתין לחיבור מצלמה טרמית ב-{self.target_host}:{self.port} ({exc})"
                try:
                    sock.close()
                except OSError:
                    pass
                time.sleep(3.0)

    def _handle_connection(self, conn: socket.socket, peer: str) -> None:
        conn.settimeout(2.0)
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        with self._lock:
            if self._peer_sock is not None:
                try:
                    self._peer_sock.close()
                except OSError:
                    pass
            self._peer_sock = conn
            self._peer_addr = peer

        fps_tracker = [0.0, time.time()]
        try:
            while self._running:
                magic = _recv_exact(conn, 4)
                if magic is None:
                    break

                if magic == b"THRM":
                    hdr = _recv_exact(conn, 6)
                    if hdr is None:
                        break
                    w, h, dtype, _ = struct.unpack("<HHBB", hdr)
                    if w != THERMAL_W or h != THERMAL_H:
                        break
                    if dtype == 0:  # float32 °C
                        payload = _recv_exact(conn, THERMAL_PIXELS * 4)
                        if payload is None:
                            break
                        self._ingest_f32_bytes(payload, fps_tracker)
                    elif dtype == 1:  # int16 centi-Celsius (val / 100.0)
                        payload = _recv_exact(conn, THERMAL_PIXELS * 2)
                        if payload is None:
                            break
                        if np is not None:
                            arr = np.frombuffer(payload, dtype="<i2").astype("<f4") / 100.0
                            self._ingest_f32_bytes(arr.tobytes(), fps_tracker)
                        else:
                            vals = [v / 100.0 for v in struct.unpack(f"<{THERMAL_PIXELS}h", payload)]
                            self._ingest_f32_bytes(struct.pack(f"<{THERMAL_PIXELS}f", *vals), fps_tracker)
                    elif dtype == 2:  # uint16 centi-Kelvin (val / 100.0 - 273.15)
                        payload = _recv_exact(conn, THERMAL_PIXELS * 2)
                        if payload is None:
                            break
                        if np is not None:
                            arr = np.frombuffer(payload, dtype="<u2").astype("<f4") / 100.0 - 273.15
                            self._ingest_f32_bytes(arr.tobytes(), fps_tracker)
                        else:
                            vals = [v / 100.0 - 273.15 for v in struct.unpack(f"<{THERMAL_PIXELS}H", payload)]
                            self._ingest_f32_bytes(struct.pack(f"<{THERMAL_PIXELS}f", *vals), fps_tracker)
                elif magic == b"TF32":
                    payload = _recv_exact(conn, THERMAL_PIXELS * 4)
                    if payload is None:
                        break
                    self._ingest_f32_bytes(payload, fps_tracker)
                else:
                    # Resync by scanning byte-by-byte until next magic header
                    continue
        finally:
            with self._lock:
                if self._peer_sock is conn:
                    self._peer_sock = None
                self.fps = 0.0
            try:
                conn.close()
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Simulation Loop (enabled ONLY when UGV_MOCK_THERMAL=1)
    # ------------------------------------------------------------------
    def _mock_loop(self) -> None:
        fps_tracker = [0.0, time.time()]
        t_start = time.time()
        while self._running:
            t = time.time() - t_start
            # Smoothly orbiting warm living target (~36.8°C) over 23.0°C ambient background
            hx = 40.0 + 18.0 * math.sin(t * 0.55)
            hy = 31.0 + 8.0 * math.cos(t * 0.40)

            if np is not None:
                yy, xx = np.mgrid[0:THERMAL_H, 0:THERMAL_W].astype(np.float32)
                ambient = 22.8 + 0.6 * np.sin(xx * 0.08) + 0.4 * np.cos(yy * 0.1)
                dist2 = ((xx - hx) / 5.5) ** 2 + ((yy - hy) / 9.0) ** 2
                blob = 14.2 * np.exp(-0.5 * dist2)
                mat = (ambient + blob).astype("<f4")
                raw_f32 = mat.tobytes()
            else:
                vals: List[float] = []
                for y in range(THERMAL_H):
                    for x in range(THERMAL_W):
                        d2 = ((x - hx) / 5.5) ** 2 + ((y - hy) / 9.0) ** 2
                        vals.append(23.0 + 14.0 * math.exp(-0.5 * d2))
                raw_f32 = struct.pack(f"<{THERMAL_PIXELS}f", *vals)

            self._ingest_f32_bytes(raw_f32, fps_tracker)
            time.sleep(1.0 / 12.0)  # ~12 FPS simulated thermal feed
