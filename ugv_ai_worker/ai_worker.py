"""
UGV Beast — Silent Background PC AI Service (Controlled 100% from the Web UI).

Key capabilities:
1. Runs silently in the background on Windows via pythonw.exe (zero terminal window).
2. Auto-discovers the robot on ANY Wi-Fi network:
   - Instant browser wake signal via localhost bridge (http://127.0.0.1:5055/wake)
   - Outbound UDP broadcast discovery (:5005) for phone-only operation
   - Fallback candidate probing (calibration.json, 192.168.4.1, raspberrypi.local, localhost)
3. Zero GPU / VRAM footprint while AI is set to 'off' in the Web UI:
   - Lazily loads YOLO11s onto NVIDIA CUDA (FP16) ONLY when the operator selects 'top' or 'bottom' in the Web UI.
   - Automatically unloads YOLO11s from VRAM when the operator clicks 'AI כבוי' or powers down the robot.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

WORKER_DIR = Path(__file__).resolve().parent
CACHE_DIR = WORKER_DIR / ".cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("YOLO_CONFIG_DIR", str(CACHE_DIR))

DEFAULT_MODEL_PATH = WORKER_DIR / "models" / "yolo11s.pt"
DEFAULT_CALIB_PATH = WORKER_DIR / "calibration.json"
LOG_PATH = WORKER_DIR / "worker.log"
LOCAL_WAKE_HOST = "127.0.0.1"
LOCAL_WAKE_PORT = 5055
DISCOVERY_UDP_PORT = 5005
TARGET_CLASSES = [0, 15, 16]


if str(WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(WORKER_DIR))


def configure_logging(daemon_mode: bool) -> None:
    if daemon_mode or sys.stdout is None or sys.stderr is None:
        log_f = open(LOG_PATH, "w", encoding="utf-8", buffering=1)
        sys.stdout = log_f
        sys.stderr = log_f


if sys.stdout is None or sys.stderr is None:
    configure_logging(True)


import cv2
import numpy as np
import requests
import socketio

from sensor_fusion import (
    COCO_CLASS_META,
    FovCalibration,
    GimbalFovFusion,
    ThermalHotspotDetector,
    ThermalThresholds,
)
from stream_puller import MjpegStreamPuller, ThermalMatrixPuller
from voice_assistant import VoiceAssistant


def load_calibration(path: Path) -> Dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[AI Service] Warning: failed to parse {path.name} ({exc}), using defaults.")
    return {}


def is_valid_ugv_server(url: str, timeout: float = 0.75) -> bool:
    """Verifies that a candidate URL actually hosts the UGV Beast web backend."""
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    try:
        resp = requests.get(f"{url.rstrip('/')}/api/health", timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            return isinstance(data, dict) and data.get("service") == "ugv-beast-web"
    except Exception:
        pass
    return False


def udp_discover_robot(timeout: float = 0.35) -> Optional[str]:
    """Sends an outbound UDP discovery packet and checks for ugv_web's reply (firewall-friendly)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        sock.sendto(b"UGV_DISCOVER", ("255.255.255.255", DISCOVERY_UDP_PORT))
        data, addr = sock.recvfrom(512)
        info = json.loads(data.decode("utf-8", errors="ignore"))
        if isinstance(info, dict) and info.get("service") == "ugv-beast-web":
            port = int(info.get("port", 5000))
            candidate = f"http://{addr[0]}:{port}"
            if is_valid_ugv_server(candidate, timeout=0.6):
                return candidate
    except Exception:
        pass
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return None


def stop_existing_local_daemon() -> None:
    """If an older background instance is listening on 127.0.0.1:5055, asks it to exit cleanly."""
    try:
        with socket.create_connection((LOCAL_WAKE_HOST, LOCAL_WAKE_PORT), timeout=0.15):
            pass
    except OSError:
        return
    try:
        requests.post(f"http://{LOCAL_WAKE_HOST}:{LOCAL_WAKE_PORT}/shutdown", timeout=1.0)
        time.sleep(0.35)
    except Exception:
        pass


class OffboardAiWorker:
    def __init__(
        self,
        configured_url: Optional[str],
        model_path: Path,
        conf_threshold: float,
        iou_threshold: float,
        max_emit_hz: float,
        initial_camera: Optional[str],
        calib_data: Dict[str, Any],
        preview: bool = False,
    ) -> None:
        self.configured_url = (configured_url or "").rstrip("/")
        self.current_url: str = ""
        self._wake_hint_url: str = ""
        self._wake_event = threading.Event()

        self.model_path = model_path
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.min_emit_interval = 1.0 / max(1.0, max_emit_hz)
        self.initial_camera = initial_camera
        self.preview = preview

        # Lazy GPU model state (0 MB VRAM while ai_camera == 'off')
        self._model_lock = threading.Lock()
        self.model: Any = None
        self.has_cuda: bool = False
        self.device: Any = "cpu"
        self.quantize: Optional[int] = None
        self.device_name: str = self._detect_device_label()

        fov_calib = FovCalibration.from_dict(calib_data.get("fov_alignment", {}))
        th_cfg = ThermalThresholds.from_dict(calib_data.get("thermal", {}))
        self.hotspot_detector = ThermalHotspotDetector(th_cfg)
        self.fov_fusion = GimbalFovFusion(fov_calib)

        self._state_lock = threading.Lock()
        self._active_camera: str = "off"
        self._zoom: int = 1
        self._running: bool = True
        self._http_server: Optional[ThreadingHTTPServer] = None

        self.mjpeg_puller = MjpegStreamPuller()
        self.thermal_puller = ThermalMatrixPuller()

        self.sio = socketio.Client(
            reconnection=False,  # Managed by our multi-network auto-discovery loop
            logger=False,
            engineio_logger=False,
        )
        # English voice assistant: models on the GPU only while voice mode is enabled in the web UI
        self.voice = VoiceAssistant(emit=self._safe_emit, call=self.sio.call, cfg=calib_data.get("voice"))
        self._register_socket_handlers()

    def _safe_emit(self, event: str, payload: Any) -> None:
        if self.sio.connected:
            self.sio.emit(event, payload)

    @staticmethod
    def _detect_device_label() -> str:
        """Detects GPU name quickly via nvidia-ml-py if available without initializing a CUDA context."""
        try:
            import pynvml  # provided by nvidia-ml-py

            pynvml.nvmlInit()
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("utf-8", errors="ignore")
            pynvml.nvmlShutdown()
            return str(name)
        except Exception:
            return "PC GPU/CPU"

    def _ensure_model_loaded(self) -> Any:
        with self._model_lock:
            if self.model is not None:
                return self.model

            self._emit_worker_state("loading")
            import torch
            from ultralytics import YOLO

            self.has_cuda = torch.cuda.is_available()
            self.device = 0 if self.has_cuda else "cpu"
            self.quantize = 16 if self.has_cuda else None
            self.device_name = (
                torch.cuda.get_device_name(0) if self.has_cuda else "CPU"
            )

            print(
                f"[AI Service] Loading {self.model_path.name} onto {self.device_name} "
                f"(CUDA={self.has_cuda}, FP16={self.quantize == 16})..."
            )
            mdl = YOLO(str(self.model_path))
            dummy = np.zeros((480, 640, 3), dtype=np.uint8)
            mdl.predict(
                dummy,
                device=self.device,
                quantize=self.quantize,
                classes=TARGET_CLASSES,
                conf=self.conf_threshold,
                iou=self.iou_threshold,
                verbose=False,
            )
            self.model = mdl
            print("[AI Service] Model loaded on GPU and active.")
            self._emit_worker_state("active")
            return self.model

    def _unload_model(self) -> None:
        with self._model_lock:
            if self.model is None:
                return
            print("[AI Service] Unloading YOLO11s from GPU (entering 0% VRAM standby)...")
            self.model = None
            gc.collect()
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
        self._emit_worker_state("standby")

    def _emit_worker_state(self, state_name: str) -> None:
        if self.sio.connected:
            try:
                self.sio.emit(
                    "ai_worker_state",
                    {"state": state_name, "device": self.device_name},
                )
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Localhost Browser Wake Bridge (127.0.0.1:5055 — loopback only, no firewall prompt)
    # ------------------------------------------------------------------
    def start_local_wake_server(self) -> bool:
        worker = self

        class WakeHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return  # silent

            def _send_cors(self, code: int = 200, content_type: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.end_headers()

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._send_cors(204)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/status"):
                    with worker._state_lock:
                        cam = worker._active_camera
                    body = json.dumps({
                        "ok": True,
                        "running": worker._running,
                        "connected": worker.sio.connected,
                        "robot_url": worker.current_url,
                        "ai_camera": cam,
                        "gpu_loaded": worker.model is not None,
                        "device": worker.device_name,
                    }).encode("utf-8")
                    self._send_cors(200)
                    self.wfile.write(body)
                else:
                    self._send_cors(404)
                    self.wfile.write(b'{"ok":false}')

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(min(length, 4096)) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8", errors="ignore"))
                except Exception:
                    data = {}

                if self.path.startswith("/wake"):
                    hint = str(data.get("robot_url") or "").rstrip("/")
                    accepted = worker.notify_browser_wake(hint)
                    self._send_cors(200)
                    self.wfile.write(
                        json.dumps({
                            "ok": True,
                            "accepted": accepted,
                            "connected": worker.sio.connected,
                            "robot_url": worker.current_url,
                        }).encode("utf-8")
                    )
                elif self.path.startswith("/shutdown"):
                    self._send_cors(200)
                    self.wfile.write(b'{"ok":true,"shutting_down":true}')
                    threading.Thread(target=worker.shutdown, daemon=True).start()
                else:
                    self._send_cors(404)
                    self.wfile.write(b'{"ok":false}')

        try:
            srv = ThreadingHTTPServer((LOCAL_WAKE_HOST, LOCAL_WAKE_PORT), WakeHandler)
        except OSError as exc:
            print(f"[AI Service] Another instance is already bound to {LOCAL_WAKE_HOST}:{LOCAL_WAKE_PORT} ({exc}).")
            return False

        self._http_server = srv
        threading.Thread(target=srv.serve_forever, daemon=True, name="ai-local-wake").start()
        print(f"[AI Service] Local Web-UI wake bridge listening on http://{LOCAL_WAKE_HOST}:{LOCAL_WAKE_PORT}")
        return True

    def notify_browser_wake(self, hint_url: str) -> bool:
        if not hint_url:
            self._wake_event.set()
            return False
        if self.sio.connected and hint_url == self.current_url:
            return True
        if is_valid_ugv_server(hint_url, timeout=0.9):
            self._wake_hint_url = hint_url
            if self.sio.connected and self.current_url != hint_url:
                try:
                    self.sio.disconnect()
                except Exception:
                    pass
            self._wake_event.set()
            return True
        return False

    # ------------------------------------------------------------------
    # Socket.IO Synchronization with ugv_web DetectionHub
    # ------------------------------------------------------------------
    def _register_socket_handlers(self) -> None:
        @self.sio.event
        def connect() -> None:
            print(f"[AI Service] Connected to ugv_web at {self.current_url} (standby ready)")
            try:
                ack = self.sio.call(
                    "ai_worker_register",
                    {"device": self.device_name, "model": "YOLO11s"},
                    timeout=3,
                )
                if isinstance(ack, dict):
                    self._apply_ai_status(ack)
            except Exception:
                pass
            self.voice.announce()

            if self.initial_camera in ("top", "bottom"):
                self.sio.emit("ai_camera_select", {"ai_camera": self.initial_camera})
                self.initial_camera = None

        @self.sio.event
        def disconnect() -> None:
            print("[AI Service] Disconnected from robot — returning to standby.")
            self._set_active_camera("off")
            threading.Thread(target=self.voice.unload, daemon=True).start()
            self._wake_event.set()

        @self.sio.on("voice_status")
        def on_voice_status(data: Any) -> None:
            if isinstance(data, dict):
                self.voice.apply_settings(data)

        @self.sio.on("voice_listen")
        def on_voice_listen(_data: Any = None) -> None:
            self.voice.listen()

        @self.sio.on("voice_say")
        def on_voice_say(data: Any = None) -> None:
            if isinstance(data, dict):
                self.voice.say(str(data.get("text") or ""))

        @self.sio.on("ai_status")
        def on_ai_status(data: Any) -> None:
            if isinstance(data, dict):
                self._apply_ai_status(data)

        @self.sio.on("snapshot")
        def on_snapshot(data: Any) -> None:
            if isinstance(data, dict):
                if isinstance(data.get("voice"), dict):
                    self.voice.apply_settings(data["voice"])
                if isinstance(data.get("ai"), dict):
                    self._apply_ai_status(data["ai"])
                elif isinstance(data.get("cameras"), dict):
                    cams = data["cameras"]
                    ai_st = dict(cams.get("ai") or {})
                    ai_st["zoom"] = cams.get("zoom", 1)
                    ai_st["thermal_connected"] = bool(
                        ((cams.get("cameras") or {}).get("thermal") or {}).get("connected", False)
                    )
                    self._apply_ai_status(ai_st)

    def _apply_ai_status(self, st: Dict[str, Any]) -> None:
        cam = str(st.get("ai_camera") or "off").strip().lower()
        zoom = int(st.get("zoom") or 1)
        th_conn = st.get("thermal_connected")
        if th_conn is not None:
            self.thermal_puller.notify_thermal_connected(bool(th_conn))
        with self._state_lock:
            self._zoom = zoom if zoom in (1, 2, 4) else 1
        self._set_active_camera(cam)

    def _set_active_camera(self, cam: str) -> None:
        norm = cam if cam in ("top", "bottom") else "off"
        with self._state_lock:
            changed = norm != self._active_camera
            self._active_camera = norm
        self.mjpeg_puller.set_camera(norm)
        self.thermal_puller.set_ai_active(norm != "off")
        if changed:
            print(f"[AI Service] Web UI set AI camera -> {norm.upper()}")

    def _discover_robot_url(self) -> Optional[str]:
        candidates: List[str] = []
        for c in (
            self._wake_hint_url,
            self.current_url,
            self.configured_url,
            "http://192.168.4.1:5000",
            "http://raspberrypi.local:5000",
            "http://ugv.local:5000",
            "http://127.0.0.1:5000",
        ):
            if c and c not in candidates:
                candidates.append(c)

        for cand in candidates:
            if is_valid_ugv_server(cand, timeout=0.6):
                return cand

        return udp_discover_robot(timeout=0.35)

    def _connection_supervisor_loop(self) -> None:
        while self._running:
            if self.sio.connected:
                self._wake_event.wait(timeout=2.0)
                self._wake_event.clear()
                continue

            target = self._discover_robot_url()
            if target and self._running:
                self.current_url = target
                self.mjpeg_puller.set_base_url(target)
                self.thermal_puller.set_base_url(target)
                try:
                    self.sio.connect(target, transports=["websocket", "polling"], wait_timeout=4)
                    continue
                except Exception as exc:
                    print(f"[AI Service] Connect attempt to {target} failed ({exc})")

            self._wake_event.wait(timeout=2.5)
            self._wake_event.clear()

    def shutdown(self) -> None:
        self._running = False
        self._wake_event.set()
        self.mjpeg_puller.stop()
        self.thermal_puller.stop()
        if self.sio.connected:
            try:
                self.sio.disconnect()
            except Exception:
                pass
        self._unload_model()
        self.voice.unload()
        if self._http_server is not None:
            try:
                self._http_server.shutdown()
            except Exception:
                pass

    def run_forever(self) -> None:
        threading.Thread(
            target=self._connection_supervisor_loop,
            daemon=True,
            name="ai-conn-supervisor",
        ).start()

        last_seq = -1
        last_emit_ts = 0.0
        fps_ema = 0.0
        last_infer_ts = time.perf_counter()

        try:
            while self._running:
                with self._state_lock:
                    active_cam = self._active_camera
                    zoom = self._zoom

                if active_cam == "off" or not self.sio.connected:
                    if self.model is not None:
                        self._unload_model()
                        fps_ema = 0.0
                    time.sleep(0.12)
                    continue

                # Operator selected 'top' or 'bottom' in the Web UI -> ensure GPU model is loaded!
                mdl = self._ensure_model_loaded()

                seq, frame_cam, frame = self.mjpeg_puller.wait_for_next_frame(last_seq, timeout=0.35)
                if frame is None or seq == last_seq or frame_cam != active_cam:
                    continue
                last_seq = seq

                now_p = time.perf_counter()
                if (now_p - last_emit_ts) < self.min_emit_interval:
                    continue

                h, w = frame.shape[:2]
                results = mdl.predict(
                    frame,
                    device=self.device,
                    quantize=self.quantize,
                    classes=TARGET_CLASSES,
                    conf=self.conf_threshold,
                    iou=self.iou_threshold,
                    verbose=False,
                )

                rgb_dets: List[Dict[str, Any]] = []
                if results:
                    boxes = results[0].boxes
                    if boxes is not None and len(boxes) > 0:
                        xyxyn = boxes.xyxyn.detach().cpu().numpy()
                        confs = boxes.conf.detach().cpu().numpy()
                        clss = boxes.cls.detach().cpu().numpy().astype(int)
                        for coords, conf, cls_id in zip(xyxyn, confs, clss):
                            cls_en, cls_he = COCO_CLASS_META.get(int(cls_id), ("object", "אובייקט"))
                            rgb_dets.append({
                                "bbox": [round(float(v), 4) for v in coords.tolist()],
                                "class": cls_en,
                                "class_id": int(cls_id),
                                "label_he": cls_he,
                                "conf": round(float(conf), 3),
                                "temp_c": None,
                                "temp_max_c": None,
                                "source": "rgb",
                            })

                thermal_mat = self.thermal_puller.get_latest_matrix()
                hotspots = (
                    self.hotspot_detector.detect(thermal_mat, calib=self.fov_fusion.calib)
                    if thermal_mat is not None
                    else []
                )

                if active_cam == "top" and thermal_mat is not None:
                    final_dets = self.fov_fusion.fuse_top_detections(
                        rgb_dets, thermal_mat, hotspots, zoom=zoom
                    )
                else:
                    final_dets = rgb_dets

                dt = max(1e-3, time.perf_counter() - last_infer_ts)
                last_infer_ts = time.perf_counter()
                inst_fps = 1.0 / dt
                fps_ema = inst_fps if fps_ema <= 0.1 else (0.85 * fps_ema + 0.15 * inst_fps)

                payload = {
                    "camera": active_cam,
                    "ts": time.time(),
                    "frame_w": w,
                    "frame_h": h,
                    "fps": round(fps_ema, 1),
                    "device": self.device_name,
                    "model": "YOLO11s",
                    "thermal_available": thermal_mat is not None,
                    "detections": final_dets,
                    "hotspots": hotspots,
                }

                if self.sio.connected:
                    try:
                        self.sio.emit("ai_detections_push", payload)
                        last_emit_ts = time.perf_counter()
                    except Exception:
                        pass

                if self.preview:
                    self._render_local_preview(frame, final_dets, fps_ema)
        except KeyboardInterrupt:
            print("\n[AI Service] Shutting down...")
        finally:
            self.shutdown()
            if self.preview:
                cv2.destroyAllWindows()

    @staticmethod
    def _render_local_preview(frame: np.ndarray, dets: List[Dict[str, Any]], fps: float) -> None:
        vis = frame.copy()
        h, w = vis.shape[:2]
        for d in dets:
            x1, y1, x2, y2 = d["bbox"]
            p1 = (int(x1 * w), int(y1 * h))
            p2 = (int(x2 * w), int(y2 * h))
            color = (248, 189, 56) if d["class"] == "person" else (153, 211, 52)
            cv2.rectangle(vis, p1, p2, color, 2)
            conf_txt = f" {int(round(d['conf'] * 100))}%" if d.get("conf") is not None else ""
            temp_txt = f" {d['temp_c']:.1f}C" if d.get("temp_c") is not None else ""
            cv2.putText(
                vis,
                f"{d['class']}{conf_txt}{temp_txt}",
                (p1[0], max(18, p1[1] - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                color,
                2,
            )
        cv2.putText(vis, f"YOLO11s {fps:.1f} FPS", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (56, 189, 248), 2)
        cv2.imshow("UGV Beast - Offboard AI Worker", vis)
        cv2.waitKey(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="UGV Beast Silent PC AI Service (Controlled from Web UI)")
    parser.add_argument("--url", default=None, help="Optional initial robot URL (otherwise auto-discovered)")
    parser.add_argument("--camera", choices=["top", "bottom"], default=None)
    parser.add_argument("--model", default=str(DEFAULT_MODEL_PATH))
    parser.add_argument("--conf", type=float, default=None)
    parser.add_argument("--max-fps", type=float, default=None)
    parser.add_argument("--daemon", action="store_true", help="Run silently in background without console")
    parser.add_argument("--replace", action="store_true", help="Replace existing background instance if running")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()

    configure_logging(args.daemon)
    calib = load_calibration(DEFAULT_CALIB_PATH)
    configured_url = args.url or os.environ.get("UGV_URL") or calib.get("robot_url")

    if args.replace or args.daemon:
        stop_existing_local_daemon()

    worker = OffboardAiWorker(
        configured_url=configured_url,
        model_path=Path(args.model),
        conf_threshold=float(args.conf if args.conf is not None else calib.get("conf_threshold", 0.38)),
        iou_threshold=float(calib.get("iou_threshold", 0.45)),
        max_emit_hz=float(args.max_fps if args.max_fps is not None else calib.get("max_emit_hz", 20.0)),
        initial_camera=args.camera,
        calib_data=calib,
        preview=args.preview,
    )
    if not worker.start_local_wake_server():
        return 0
    worker.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
