"""
Low-latency MJPEG & raw 80x62 thermal matrix pullers from ugv_web (:5000).

- Supports dynamic robot URL updates (auto-discovery across hotspot / home / lab Wi-Fi).
- MjpegStreamPuller retains ONLY the latest complete JPEG frame (zero queue lag) and closes
  the HTTP connection immediately when ai_camera == 'off'.
- ThermalMatrixPuller sleeps with zero network traffic while ai_camera == 'off' or when the
  thermal camera is not yet connected.
"""
from __future__ import annotations

import threading
import time
from typing import Optional, Tuple

import cv2
import numpy as np
import requests

THERMAL_W = 80
THERMAL_H = 62
THERMAL_BYTES = THERMAL_W * THERMAL_H * 4


class MjpegStreamPuller:
    """Continuously pulls the active RGB camera MJPEG stream with zero frame-queue lag."""

    def __init__(self, base_url: str = "") -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)

        self._base_url: str = base_url.rstrip("/")
        self._target_camera: str = "off"
        self._running: bool = True

        self._latest_jpeg: Optional[bytes] = None
        self._latest_cam: str = "off"
        self._frame_seq: int = 0

        self._thread = threading.Thread(target=self._loop, daemon=True, name="ai-mjpeg-puller")
        self._thread.start()

    def set_base_url(self, base_url: str) -> None:
        clean = (base_url or "").rstrip("/")
        with self._cond:
            if clean != self._base_url:
                self._base_url = clean
                self._latest_jpeg = None
                self._cond.notify_all()

    def set_camera(self, camera: str) -> None:
        cam = (camera or "off").strip().lower()
        with self._cond:
            if cam != self._target_camera:
                self._target_camera = cam
                self._latest_jpeg = None
                self._cond.notify_all()

    def stop(self) -> None:
        with self._cond:
            self._running = False
            self._cond.notify_all()

    def wait_for_next_frame(
        self, last_seq: int, timeout: float = 0.5
    ) -> Tuple[int, str, Optional[np.ndarray]]:
        with self._cond:
            if self._frame_seq == last_seq:
                self._cond.wait(timeout=timeout)
            if self._latest_jpeg is None or self._frame_seq == last_seq:
                return last_seq, self._target_camera, None
            seq = self._frame_seq
            cam = self._latest_cam
            jpg = self._latest_jpeg

        arr = np.frombuffer(jpg, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return seq, cam, frame

    def _loop(self) -> None:
        session = requests.Session()
        while True:
            with self._cond:
                if not self._running:
                    return
                cam = self._target_camera
                base_url = self._base_url
                if cam not in ("top", "bottom") or not base_url:
                    self._cond.wait(timeout=1.0)
                    continue

            stream_url = f"{base_url}/api/cameras/{cam}/stream"
            try:
                with session.get(stream_url, stream=True, timeout=(3.0, 5.0)) as resp:
                    if resp.status_code != 200:
                        time.sleep(1.0)
                        continue

                    buf = bytearray()
                    for chunk in resp.iter_content(chunk_size=16384):
                        with self._lock:
                            if not self._running or self._target_camera != cam or self._base_url != base_url:
                                break
                        if not chunk:
                            continue
                        buf.extend(chunk)

                        latest_jpg: Optional[bytes] = None
                        while True:
                            soi = buf.find(b"\xff\xd8")
                            if soi < 0:
                                buf.clear()
                                break
                            eoi = buf.find(b"\xff\xd9", soi + 2)
                            if eoi < 0:
                                if soi > 0:
                                    del buf[:soi]
                                break
                            latest_jpg = bytes(buf[soi : eoi + 2])
                            del buf[: eoi + 2]

                        if latest_jpg is not None:
                            with self._cond:
                                if self._target_camera == cam and self._base_url == base_url:
                                    self._latest_jpeg = latest_jpg
                                    self._latest_cam = cam
                                    self._frame_seq += 1
                                    self._cond.notify_all()
            except requests.RequestException:
                time.sleep(1.0)


class ThermalMatrixPuller:
    """Pulls 80x62 float32 °C matrix only while AI is active and thermal sensor is connected."""

    def __init__(self, base_url: str = "", poll_hz: float = 12.0) -> None:
        self.poll_interval = 1.0 / max(1.0, poll_hz)
        self._lock = threading.Lock()
        self._base_url: str = base_url.rstrip("/")
        self._running = True
        self._ai_active = False
        self._server_reports_thermal = False

        self._latest_matrix: Optional[np.ndarray] = None
        self._latest_ts: float = 0.0

        self._thread = threading.Thread(target=self._loop, daemon=True, name="ai-thermal-puller")
        self._thread.start()

    def set_base_url(self, base_url: str) -> None:
        with self._lock:
            self._base_url = (base_url or "").rstrip("/")
            self._latest_matrix = None

    def set_ai_active(self, active: bool) -> None:
        with self._lock:
            self._ai_active = bool(active)
            if not active:
                self._latest_matrix = None

    def notify_thermal_connected(self, connected: bool) -> None:
        with self._lock:
            self._server_reports_thermal = bool(connected)
            if not connected:
                self._latest_matrix = None
                self._latest_ts = 0.0

    def get_latest_matrix(self, max_age_sec: float = 2.0) -> Optional[np.ndarray]:
        with self._lock:
            if self._latest_matrix is None:
                return None
            if (time.time() - self._latest_ts) > max_age_sec:
                return None
            return self._latest_matrix.copy()

    def stop(self) -> None:
        with self._lock:
            self._running = False

    def _loop(self) -> None:
        session = requests.Session()
        while True:
            with self._lock:
                if not self._running:
                    return
                base_url = self._base_url
                should_poll = self._ai_active and self._server_reports_thermal and bool(base_url)

            if not should_poll:
                time.sleep(0.5)
                continue

            raw_url = f"{base_url}/api/cameras/thermal/raw?format=f32"
            t0 = time.perf_counter()
            try:
                resp = session.get(raw_url, timeout=2.0)
                if resp.status_code == 200 and len(resp.content) == THERMAL_BYTES:
                    mat = np.frombuffer(resp.content, dtype="<f4").reshape((THERMAL_H, THERMAL_W)).copy()
                    with self._lock:
                        self._latest_matrix = mat
                        self._latest_ts = time.time()
                elif resp.status_code == 204:
                    with self._lock:
                        self._latest_matrix = None
                        self._server_reports_thermal = False
                    time.sleep(1.5)
                    continue
                else:
                    time.sleep(1.0)
                    continue
            except requests.RequestException:
                time.sleep(1.0)
                continue

            elapsed = time.perf_counter() - t0
            if elapsed < self.poll_interval:
                time.sleep(self.poll_interval - elapsed)
