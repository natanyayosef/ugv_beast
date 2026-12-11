"""
Multi-camera manager for UGV Beast Unified Web Interface:
- Top Camera ('top'): Integrates ugv_rpi/cv_ctrl.py (CSI Picamera2 or primary USB camera)
  supporting all 9 CV modes, detection reactions, motion lock, head light, zoom (1x/2x/4x),
  instant photo capture, and MP4 video recording.
- Bottom Camera ('bottom'): Luxonis OAK-D Lite (via depthai) first, then Pi 5 dual-CSI or a secondary
  USB UVC camera, streaming on-demand only while viewed (saving Raspberry Pi CPU & Wi-Fi bandwidth per UX §6.2).
  The OAK is booted only while viewed and released after UGV_OAK_IDLE_SEC so ROS2 can use it otherwise.
  Override discovery with UGV_BOTTOM_CAM=oak | csi:1 | /dev/videoX.
- Thermal Camera ('thermal'): Future-ready unconnected slot (per current hardware scope).
"""
import datetime
import glob
import io
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Generator, Optional

from config import PHOTOS_DIR, RPI_ROOT, VIDEOS_DIR, config_manager
from services.oak_camera import (
    DEPTHAI_IMPORT_ERROR,
    SETUP_HINT,
    OakRgbCamera,
    depthai_available,
    oak_usb_present,
)
from services.thermal_wifi_client import ThermalWifiClient

OAK_IDLE_RELEASE_SEC = float(os.environ.get("UGV_OAK_IDLE_SEC", "10"))

# Watchdog: a camera that is being watched but has produced no frame for this long is restarted.
TOP_STALL_SEC = float(os.environ.get("UGV_TOP_STALL_SEC", "4"))
BOTTOM_STALL_SEC = float(os.environ.get("UGV_BOTTOM_STALL_SEC", "10"))  # OAK boot alone takes 2-4s
AUTO_RESTART_MIN_INTERVAL_SEC = 15.0
OAK_READ_RETRIES = 2  # silent OAK reopen attempts before the camera is reported disconnected

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None  # type: ignore
    np = None  # type: ignore

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore


CV_MODE_TO_CONFIG_KEY = {
    "none": "cv_none",
    "motion": "cv_moti",
    "face": "cv_face",
    "objects": "cv_objs",
    "color": "cv_clor",
    "mp_hand": "mp_hand",
    "mp_face": "mp_face",
    "mp_pose": "mp_pose",
    "auto": "cv_auto",
}

REACTION_TO_CONFIG_KEY = {
    "none": "re_none",
    "capture": "re_capt",
    "record": "re_reco",
}

HEAD_LIGHT_TO_INT = {
    "off": 0,
    "auto": 1,
    "on": 2,
}


def _list_linux_usb_video_devices(exclude_index: Optional[int] = None) -> list[str]:
    """Finds real USB V4L2 video capture devices on Linux, skipping Pi ISP/codec metadata nodes."""
    if os.name == "nt":
        return []
    devices: list[str] = []
    # Prefer /dev/v4l/by-id/*-video-index0 links (always the primary capture node of a USB UVC cam)
    for by_id in sorted(glob.glob("/dev/v4l/by-id/*-video-index0")):
        real = os.path.realpath(by_id)
        if exclude_index is not None and real == f"/dev/video{exclude_index}":
            continue
        if real not in devices:
            devices.append(real)

    # Fallback: scan /sys/class/video4linux/video*
    for sys_node in sorted(glob.glob("/sys/class/video4linux/video*")):
        dev_name = os.path.basename(sys_node)
        try:
            idx = int(dev_name.replace("video", ""))
        except ValueError:
            continue
        if exclude_index is not None and idx == exclude_index:
            continue
        # Only even-numbered or primary capture nodes; skip internal Pi ISP/codec nodes
        name_file = Path(sys_node) / "name"
        card_name = name_file.read_text(errors="ignore").strip().lower() if name_file.exists() else ""
        if any(skip in card_name for skip in ("bcm2835", "pispbe", "rp1-cfe", "rpi-hevc", "unicam", "isp")):
            continue
        dev_path = f"/dev/{dev_name}"
        if dev_path not in devices and os.path.exists(dev_path):
            devices.append(dev_path)
    return devices


class CameraManager:
    """Thread-safe manager for Top, Bottom, and future Thermal camera streams."""

    def __init__(self, rpi_bridge: Any) -> None:
        self.rpi = rpi_bridge
        self._lock = threading.RLock()

        # Shared UI camera state
        self.zoom: int = 1
        self.cv_mode: str = "none"
        self.detection_reaction: str = "none"
        self.motion_lock: bool = True
        self.head_light: str = "off"

        self.is_recording: bool = False
        self.recording_started_at: Optional[float] = None
        self.recording_filename: Optional[str] = None

        # Top camera hardware state
        self._cvf: Any = None
        self.top_connected: bool = False
        self.top_source: str = "uninitialized"
        self.top_error: Optional[str] = None
        self.top_fps: float = 0.0
        self._top_latest_jpeg: Optional[bytes] = None
        self._top_latest_low_jpeg: Optional[bytes] = None
        self._top_viewers: int = 0
        self._top_frame_cond = threading.Condition()

        # Bottom camera hardware state
        self._bottom_cap: Any = None
        self._bottom_picam2: Any = None
        self._bottom_oak: Optional[OakRgbCamera] = None
        self._bottom_last_viewed: float = 0.0
        self.bottom_connected: bool = False
        self.bottom_source: Optional[str] = None
        self.bottom_error: Optional[str] = None
        self.bottom_fps: float = 0.0
        self._bottom_latest_jpeg: Optional[bytes] = None
        self._bottom_viewers: int = 0
        self._bottom_frame_cond = threading.Condition()
        self._bottom_oak_failures: int = 0

        # Restart / watchdog state. Each producer thread carries a generation number; a restart bumps
        # it and starts a fresh thread, so a thread stuck inside a blocking camera read is simply abandoned.
        self._top_gen: int = 0
        self._bottom_gen: int = 0
        self._top_last_frame_ts: float = time.time()
        self._bottom_last_frame_ts: float = time.time()
        self._restart_locks = {"top": threading.Lock(), "bottom": threading.Lock()}
        self._last_auto_restart = {"top": 0.0, "bottom": 0.0}
        self.auto_restarts = {"top": 0, "bottom": 0}
        # OAK through ROS (set by the service container): while ugv_autonomy_node runs the OAK driver,
        # the device belongs to ROS and the bottom camera shows its frames instead of opening depthai here.
        self._ros_oak_active: Callable[[], bool] = lambda: False
        self._ros_oak_jpeg: Callable[[], Optional[bytes]] = lambda: None

        self.simulation_mode: bool = (os.environ.get("UGV_MOCK") == "1") or (not self.rpi.hardware_connected and os.name == "nt")

        # Thermal Wi-Fi Camera receiver (Waveshare ESP32-S3 80x62 on TCP :3333; zero-CPU idle until connected)
        self.thermal = ThermalWifiClient()

        self._init_top_camera()
        self._init_bottom_camera()

        self._start_top_producer()
        self._start_bottom_producer()
        threading.Thread(target=self._watchdog_loop, daemon=True, name="ugv-cam-watchdog").start()

    def set_ros_oak_source(self, is_active: Callable[[], bool], get_jpeg: Callable[[], Optional[bytes]]) -> None:
        self._ros_oak_active = is_active
        self._ros_oak_jpeg = get_jpeg

    def _ros_oak(self) -> bool:
        if self.simulation_mode:
            return False
        try:
            return bool(self._ros_oak_active())
        except Exception:
            return False

    def _start_top_producer(self) -> None:
        threading.Thread(target=self._top_producer_loop, args=(self._top_gen,), daemon=True,
                         name=f"ugv-cam-top-{self._top_gen}").start()

    def _start_bottom_producer(self) -> None:
        threading.Thread(target=self._bottom_producer_loop, args=(self._bottom_gen,), daemon=True,
                         name=f"ugv-cam-bottom-{self._bottom_gen}").start()

    def _init_top_camera(self) -> None:
        if self.simulation_mode:
            self.top_connected = True
            self.top_source = "simulation:top"
            self.top_error = None
            return

        # Check if Picamera2 CSI cameras exist on Raspberry Pi so cv_ctrl doesn't mistakenly pick USB over CSI
        csi_count = 0
        try:
            from picamera2 import Picamera2
            csi_info = Picamera2.global_camera_info()
            csi_count = len(csi_info) if csi_info else 0
        except Exception:
            csi_count = 0

        try:
            import cv_ctrl
            orig_detect = cv_ctrl.OpencvFuncs.usb_camera_detection
            if csi_count >= 1 and os.environ.get("UGV_TOP_CAM") != "usb":
                cv_ctrl.OpencvFuncs.usb_camera_detection = lambda _self: False
            try:
                cvf = cv_ctrl.OpencvFuncs(str(RPI_ROOT), self.rpi)
            finally:
                cv_ctrl.OpencvFuncs.usb_camera_detection = orig_detect

            cvf.photo_path = str(PHOTOS_DIR) + os.sep
            cvf.video_path = str(VIDEOS_DIR) + os.sep
            self._cvf = cvf
            self.top_connected = True
            self.top_source = "usb:/dev/video0" if getattr(cvf, "usb_camera_connected", False) else "csi:picamera2:0"
            self.top_error = None
            return
        except Exception as exc:
            self._cvf = None
            self.top_error = f"אתחול מצלמה ראשית דרך cv_ctrl נכשל: {exc}"

        # Fallback: direct OpenCV USB camera if cv_ctrl / picamera2 wasn't available
        if cv2 is not None:
            usb_devs = _list_linux_usb_video_devices()
            target: Any = usb_devs[0] if usb_devs else 0
            cap = cv2.VideoCapture(target)
            if cap.isOpened():
                cfg = config_manager.data.get("video", {})
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(cfg.get("default_res_w", 640)))
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(cfg.get("default_res_h", 480)))
                self._cvf = cap
                self.top_connected = True
                self.top_source = f"opencv:{target}"
                self.top_error = None
                return
            cap.release()

        self.top_connected = False

    def _init_bottom_camera(self) -> None:
        with self._lock:
            self._release_bottom_locked()

            if self.simulation_mode:
                self.bottom_connected = True
                self.bottom_source = "simulation:bottom"
                self.bottom_error = None
                return

            env_bottom = (os.environ.get("UGV_BOTTOM_CAM") or "").strip() or None
            oak_error: Optional[str] = None

            # 0. Luxonis OAK-D Lite (USB 03e7, no /dev/video node: only reachable via depthai).
            #    Only detected here; it is booted lazily by the producer loop while someone is viewing.
            if not env_bottom or env_bottom.lower() == "oak":
                if oak_usb_present():
                    if depthai_available():
                        cfg = config_manager.data.get("video", {})
                        w = int(cfg.get("default_res_w", 640))
                        h = int(round(w * 9 / 16 / 2) * 2)  # keep the OAK's full 16:9 field of view
                        self._bottom_oak = OakRgbCamera(width=w, height=h, fps=15.0)
                        self.bottom_connected = True
                        self.bottom_source = "oak:usb"
                        self.bottom_error = None
                        return
                    oak_error = f"זוהתה מצלמת OAK ב-USB אך ספריית depthai אינה מותקנת ({DEPTHAI_IMPORT_ERROR}). {SETUP_HINT}"
                elif env_bottom:
                    oak_error = "UGV_BOTTOM_CAM=oak הוגדר אך לא נמצאה מצלמת OAK ב-USB. בדוק חיבור כבל/Hub."
                if env_bottom:
                    self.bottom_connected = False
                    self.bottom_source = None
                    self.bottom_error = oak_error
                    return

            # 1. Check dual-CSI on Raspberry Pi 5 if top is CSI 0
            if (not env_bottom or env_bottom == "csi:1") and self.top_source.startswith("csi:"):
                try:
                    from picamera2 import Picamera2
                    csi_info = Picamera2.global_camera_info()
                    if csi_info and len(csi_info) >= 2:
                        cfg = config_manager.data.get("video", {})
                        w = int(cfg.get("default_res_w", 640))
                        h = int(cfg.get("default_res_h", 480))
                        picam = Picamera2(1)
                        picam.configure(picam.create_video_configuration(main={"format": "XRGB8888", "size": (w, h)}))
                        picam.start()
                        self._bottom_picam2 = picam
                        self.bottom_connected = True
                        self.bottom_source = "csi:picamera2:1"
                        self.bottom_error = None
                        return
                except Exception:
                    self._bottom_picam2 = None

            # 2. Check USB V4L2 video capture devices
            if cv2 is not None:
                exclude_idx = 0 if "video0" in self.top_source or self.top_source == "opencv:0" else None
                if env_bottom and env_bottom.startswith("/dev/"):
                    candidates = [env_bottom]
                elif env_bottom:
                    candidates = []  # "csi:1" was handled above; don't hand it to OpenCV as a device path
                else:
                    candidates = _list_linux_usb_video_devices(exclude_index=exclude_idx)
                for dev in candidates:
                    if not dev:
                        continue
                    cap = cv2.VideoCapture(dev)
                    if cap.isOpened():
                        ok, _ = cap.read()
                        if ok:
                            cfg = config_manager.data.get("video", {})
                            cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(cfg.get("default_res_w", 640)))
                            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(cfg.get("default_res_h", 480)))
                            self._bottom_cap = cap
                            self.bottom_connected = True
                            self.bottom_source = f"usb:{dev}"
                            self.bottom_error = None
                            return
                    cap.release()

            self.bottom_connected = False
            self.bottom_source = None
            self.bottom_error = oak_error or "המצלמה התחתונה לא מזוהה כרגע. בדוק חיבור USB/CSI פיזי."

    def _release_bottom_locked(self) -> None:
        if self._bottom_oak is not None:
            self._bottom_oak.close()
            self._bottom_oak = None
        if self._bottom_cap is not None:
            try:
                self._bottom_cap.release()
            except Exception:
                pass
            self._bottom_cap = None
        if self._bottom_picam2 is not None:
            try:
                self._bottom_picam2.stop()
                self._bottom_picam2.close()
            except Exception:
                pass
            self._bottom_picam2 = None

    def reconnect_camera(self, cam_id: str) -> Dict[str, Any]:
        if cam_id == "thermal":
            is_conn = self.thermal.connected
            return {
                "ok": is_conn,
                "connected": is_conn,
                "message": (
                    f"המצלמה הטרמית מחוברת ({self.thermal.source})."
                    if is_conn
                    else (self.thermal.error or f"ממתין לחיבור מצלמה טרמית ב-Wi-Fi (TCP :{self.thermal.port}).")
                ),
            }
        if cam_id == "top":
            self.restart_camera("top", reason="manual")
            return {
                "ok": self.top_connected,
                "connected": self.top_connected,
                "message": "המצלמה העליונה מחוברת." if self.top_connected else (self.top_error or "המצלמה העליונה לא זמינה."),
            }
        if cam_id == "thermal":
            if not self.thermal.connected:
                raise RuntimeError("המצלמה הטרמית אינה מחוברת כרגע.")
            jpeg_data = self.thermal.get_latest_jpeg()
        elif cam_id == "bottom":
            self.restart_camera("bottom", reason="manual")
            return {
                "ok": self.bottom_connected,
                "connected": self.bottom_connected,
                "message": "המצלמה התחתונה חוברה בהצלחה." if self.bottom_connected else (self.bottom_error or "המצלמה התחתונה לא נמצאה."),
            }
        raise ValueError(f"מזהה מצלמה לא מוכר: {cam_id}")

    # --- Simulation frame generator (for Windows/dev testing without Pi hardware) ---
    def _build_simulation_jpeg(self, cam_id: str, low_quality: bool = False) -> bytes:
        w, h = (320, 180) if low_quality else (640, 360)
        ts = time.strftime("%H:%M:%S")
        pan = self.rpi.pan_angle
        tilt = self.rpi.tilt_angle

        if Image is not None and ImageDraw is not None:
            bg = (14, 24, 38) if cam_id == "top" else (18, 28, 34)
            img = Image.new("RGB", (w, h), bg)
            draw = ImageDraw.Draw(img)
            # Subtle horizon & tactical reticle
            horizon_y = int(h * 0.5 + (tilt * 1.5))
            horizon_y = max(20, min(h - 20, horizon_y))
            draw.line([(0, horizon_y), (w, horizon_y)], fill=(38, 62, 92), width=1)
            cx = int(w * 0.5 + (pan * 1.1))
            cx = max(30, min(w - 30, cx))
            cy = h // 2
            r = 22 if not low_quality else 12
            draw.ellipse([(cx - r, cy - r), (cx + r, cy + r)], outline=(56, 189, 248), width=2)
            draw.line([(cx - r - 10, cy), (cx - 6, cy)], fill=(56, 189, 248), width=1)
            draw.line([(cx + 6, cy), (cx + r + 10, cy)], fill=(56, 189, 248), width=1)
            draw.text((14, 12), f"UGV BEAST [{cam_id.upper()}] SIM • {ts} • x{self.zoom} • CV:{self.cv_mode}", fill=(167, 184, 207))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=55 if low_quality else 78)
            return buf.getvalue()
        return b""

    def _crop_digital_zoom(self, frame: Any) -> Any:
        if self.zoom <= 1 or np is None:
            return frame
        h, w = frame.shape[:2]
        half_w = int((w / self.zoom) / 2)
        half_h = int((h / self.zoom) / 2)
        cx, cy = w // 2, h // 2
        cropped = frame[max(0, cy - half_h): min(h, cy + half_h), max(0, cx - half_w): min(w, cx + half_w)]
        if cv2 is not None and cropped.size > 0:
            return cv2.resize(cropped, (w, h), interpolation=cv2.INTER_LINEAR)
        return cropped

    # --- Producer Loops (pause automatically when 0 viewers to save Pi CPU!) ---
    def _top_should_run(self) -> bool:
        return self._top_viewers > 0 or self.is_recording or self.cv_mode != "none"

    def _top_producer_loop(self, gen: int) -> None:
        fps_counter = 0
        fps_ts = time.time()
        while gen == self._top_gen:
            if not self._top_should_run() or not self.top_connected:
                self.top_fps = 0.0
                self._top_last_frame_ts = time.time()  # idle time is not a stall
                time.sleep(0.15)
                continue

            jpeg_bytes: Optional[bytes] = None
            low_jpeg_bytes: Optional[bytes] = None
            cvf = self._cvf  # a restart may swap self._cvf at any moment

            try:
                if self.simulation_mode:
                    jpeg_bytes = self._build_simulation_jpeg("top", low_quality=False)
                    low_jpeg_bytes = self._build_simulation_jpeg("top", low_quality=True)
                    time.sleep(0.05)  # ~20 FPS in simulation
                elif cvf is None:
                    time.sleep(0.1)
                elif hasattr(cvf, "frame_process"):
                    jpeg_bytes = cvf.frame_process()
                    if gen != self._top_gen:
                        break
                    if getattr(cvf, "pan_angle", None) is not None and self.cv_mode != "none":
                        self.rpi.pan_angle = round(float(cvf.pan_angle), 1)
                        self.rpi.tilt_angle = round(float(cvf.tilt_angle), 1)
                elif cv2 is not None and hasattr(cvf, "read"):
                    ok, frame = cvf.read()
                    if ok and frame is not None:
                        frame = self._crop_digital_zoom(frame)
                        ret, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                        if ret:
                            jpeg_bytes = enc.tobytes()
                        small = cv2.resize(frame, (320, 240))
                        ret_s, enc_s = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 50])
                        if ret_s:
                            low_jpeg_bytes = enc_s.tobytes()
                    else:
                        time.sleep(0.1)
            except Exception as exc:
                if gen == self._top_gen:
                    self.top_error = str(exc)
                time.sleep(0.25)

            if jpeg_bytes and gen == self._top_gen:
                fps_counter += 1
                now = time.time()
                self._top_last_frame_ts = now
                if now - fps_ts >= 1.5:
                    self.top_fps = round(fps_counter / (now - fps_ts), 1)
                    fps_counter = 0
                    fps_ts = now

                with self._top_frame_cond:
                    self._top_latest_jpeg = jpeg_bytes
                    self._top_latest_low_jpeg = low_jpeg_bytes or jpeg_bytes
                    self._top_frame_cond.notify_all()

    def _bottom_producer_loop(self, gen: int) -> None:
        fps_counter = 0
        fps_ts = time.time()
        while gen == self._bottom_gen:
            ros_oak = self._ros_oak()
            if ros_oak:
                self._release_oak_for_ros()
            if self._bottom_viewers <= 0 or not (self.bottom_connected or ros_oak):
                self.bottom_fps = 0.0
                self._bottom_last_frame_ts = time.time()  # idle time is not a stall
                self._release_idle_oak()
                time.sleep(0.2)
                continue
            self._bottom_last_viewed = time.time()

            jpeg_bytes: Optional[bytes] = None
            oak = self._bottom_oak
            try:
                if ros_oak:
                    jpeg_bytes = self._ros_oak_jpeg()
                    if jpeg_bytes:
                        self.bottom_connected = True
                        self.bottom_source = "oak:ros"
                        self.bottom_error = None
                    else:
                        self.bottom_error = "מצלמת ה-OAK מנוהלת ע\"י ROS ועדיין לא שידרה תמונה (מאתחלת...)"
                    time.sleep(0.08)  # ~12 fps max; ROS publishes 15
                elif self.simulation_mode:
                    jpeg_bytes = self._build_simulation_jpeg("bottom", low_quality=False)
                    time.sleep(0.066)  # ~15 FPS
                elif oak is not None and cv2 is not None:
                    jpeg_bytes = self._read_oak_jpeg(oak)
                elif self._bottom_picam2 is not None and cv2 is not None:
                    frame = self._bottom_picam2.capture_array()
                    frame = self._crop_digital_zoom(frame)
                    ret, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
                    if ret:
                        jpeg_bytes = enc.tobytes()
                elif self._bottom_cap is not None and cv2 is not None:
                    ok, frame = self._bottom_cap.read()
                    if ok and frame is not None:
                        frame = self._crop_digital_zoom(frame)
                        ret, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
                        if ret:
                            jpeg_bytes = enc.tobytes()
                    else:
                        self.bottom_connected = False
                        self.bottom_error = "אבד קשר עם המצלמה התחתונה."
                        time.sleep(0.5)
            except Exception as exc:
                if oak is None or oak is self._bottom_oak:  # ignore errors from a camera replaced by reconnect
                    self.bottom_error = str(exc)
                time.sleep(0.3)

            if jpeg_bytes and gen == self._bottom_gen:
                fps_counter += 1
                now = time.time()
                self._bottom_last_frame_ts = now
                if now - fps_ts >= 1.5:
                    self.bottom_fps = round(fps_counter / (now - fps_ts), 1)
                    fps_counter = 0
                    fps_ts = now
                with self._bottom_frame_cond:
                    self._bottom_latest_jpeg = jpeg_bytes
                    self._bottom_frame_cond.notify_all()

    def _read_oak_jpeg(self, oak: OakRgbCamera) -> Optional[bytes]:
        """Boots the OAK on first view, then returns one JPEG. Marks the camera disconnected on failure."""
        if not oak.is_open:
            self.bottom_source = "oak:booting"
            try:
                oak.open()  # takes a few seconds (firmware upload over USB)
            except RuntimeError as exc:
                if oak is self._bottom_oak:
                    self.bottom_connected = False
                    self.bottom_source = "oak:usb"
                    self.bottom_error = str(exc)
                return None
            if oak is not self._bottom_oak:  # reconnect replaced it while booting
                oak.close()
                return None
            self.bottom_source = f"oak:{oak.device_id}" if oak.device_id else "oak:usb"

        frame = oak.read(timeout=3.0)
        if frame is None:
            if oak is self._bottom_oak:
                oak.close()  # the next loop iteration boots it again
                self._bottom_oak_failures += 1
                if self._bottom_oak_failures > OAK_READ_RETRIES:
                    self._bottom_oak_failures = 0
                    self.bottom_connected = False
                    self.bottom_error = "אבד קשר עם מצלמת ה-OAK (לא התקבלו פריימים). בדוק כבל/Hub ולחץ 'חבר מחדש'."
                else:
                    print(f"[UGV Web] OAK stalled, reopening (attempt {self._bottom_oak_failures}/{OAK_READ_RETRIES})")
            return None
        self._bottom_oak_failures = 0
        frame = self._crop_digital_zoom(frame)
        ret, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
        return enc.tobytes() if ret else None

    def _release_oak_for_ros(self) -> None:
        """ROS wants the OAK: close our direct depthai session right away so its driver can open it."""
        oak = self._bottom_oak
        if oak is not None and oak.is_open:
            print("[UGV Web] Releasing the OAK to ROS (ugv_autonomy_node runs the OAK driver)")
            oak.close()

    def _release_idle_oak(self) -> None:
        """Frees the OAK for ROS2 once nobody has watched the bottom camera for OAK_IDLE_RELEASE_SEC."""
        oak = self._bottom_oak
        if oak is not None and oak.is_open and time.time() - self._bottom_last_viewed >= OAK_IDLE_RELEASE_SEC:
            oak.close()
            if oak is self._bottom_oak and self.bottom_connected:
                self.bottom_source = "oak:usb"

    # --- Restart & watchdog ---
    def restart_camera(self, cam_id: str, reason: str = "manual") -> None:
        """Fully restarts one camera: abandons its producer thread, frees the device, reopens it."""
        lock = self._restart_locks[cam_id]
        if not lock.acquire(timeout=20.0):
            raise RuntimeError("הפעלה מחדש של המצלמה כבר מתבצעת. נסה שוב בעוד רגע.")
        try:
            print(f"[UGV Web] Restarting {cam_id} camera ({reason})")
            if cam_id == "top":
                self._restart_top()
            elif cam_id == "bottom":
                self._restart_bottom()
            else:
                raise ValueError(f"מזהה מצלמה לא מוכר: {cam_id}")
        finally:
            lock.release()

    def _restart_top(self) -> None:
        with self._lock:
            self._top_gen += 1
            old = self._cvf
            self._cvf = None
            was_recording = self.is_recording
            if was_recording:
                self.is_recording = False
                self.recording_started_at = None
        self._close_top_source(old, stop_recording=was_recording)
        with self._lock:
            self._init_top_camera()
            if self._cvf is not None:
                self._apply_top_settings_locked()
            self._top_last_frame_ts = time.time()
            self._start_top_producer()

    def _restart_bottom(self) -> None:
        with self._lock:
            self._bottom_gen += 1
            self._bottom_oak_failures = 0
        self._init_bottom_camera()  # releases the old device itself
        with self._lock:
            self._bottom_last_frame_ts = time.time()
            self._start_bottom_producer()

    @staticmethod
    def _close_top_source(old: Any, stop_recording: bool = False) -> None:
        """Frees the old top camera. Runs in a helper thread so a wedged driver cannot hang the restart."""
        if old is None:
            return

        def _close() -> None:
            if stop_recording and hasattr(old, "video_record"):
                try:
                    old.video_record(False)
                except Exception:
                    pass
            picam = getattr(old, "picam2", None)
            if picam is not None:
                for fn in ("stop", "close"):
                    try:
                        getattr(picam, fn)()
                    except Exception:
                        pass
            for cap in (getattr(old, "camera", None), old if hasattr(old, "release") else None):
                if cap is not None and hasattr(cap, "release"):
                    try:
                        cap.release()
                    except Exception:
                        pass

        t = threading.Thread(target=_close, daemon=True, name="ugv-cam-top-close")
        t.start()
        t.join(timeout=5.0)
        if t.is_alive():
            print("[UGV Web] Warning: old top camera did not close within 5s; reopening anyway")
        time.sleep(0.5)  # let libcamera / V4L2 settle before reopening

    def _apply_top_settings_locked(self) -> None:
        """Re-applies the UI's camera settings to a freshly created cv_ctrl instance."""
        cvf = self._cvf
        if cvf is None or not hasattr(cvf, "set_cv_mode"):
            return
        code_map = config_manager.data.get("code", {})
        try:
            cvf.set_cv_mode(code_map.get(CV_MODE_TO_CONFIG_KEY[self.cv_mode], 10301))
            cvf.set_detection_reaction(code_map.get(REACTION_TO_CONFIG_KEY[self.detection_reaction], 10401))
            cvf.set_movtion_lock(self.motion_lock)
            cvf.head_light_ctrl(HEAD_LIGHT_TO_INT[self.head_light])
            if self.zoom != 1:
                cvf.scale_ctrl(self.zoom)
        except Exception as exc:
            print(f"[UGV Web] Could not re-apply top camera settings: {exc}")

    def _watchdog_loop(self) -> None:
        """Restarts a camera that is being watched but has stopped producing frames."""
        while True:
            time.sleep(1.0)
            if self.simulation_mode:
                continue
            now = time.time()
            checks = (
                ("top", self.top_connected and self._top_should_run(), self._top_last_frame_ts, TOP_STALL_SEC),
                # an OAK served by ROS is supervised by ugv_autonomy_node, not restarted from here
                ("bottom", self.bottom_connected and self._bottom_viewers > 0 and not self._ros_oak(),
                 self._bottom_last_frame_ts, BOTTOM_STALL_SEC),
            )
            for cam_id, active, last_ts, stall_sec in checks:
                if not active or now - last_ts < stall_sec:
                    continue
                if now - self._last_auto_restart[cam_id] < AUTO_RESTART_MIN_INTERVAL_SEC:
                    continue
                if self._restart_locks[cam_id].locked():
                    continue
                self._last_auto_restart[cam_id] = now
                self.auto_restarts[cam_id] += 1
                print(f"[UGV Web] {cam_id} camera stalled for {now - last_ts:.1f}s")
                threading.Thread(
                    target=self._safe_restart, args=(cam_id,), daemon=True, name=f"ugv-cam-{cam_id}-autorestart"
                ).start()

    def _safe_restart(self, cam_id: str) -> None:
        try:
            self.restart_camera(cam_id, reason="watchdog: no frames")
        except Exception as exc:
            print(f"[UGV Web] Auto-restart of {cam_id} camera failed: {exc}")

    # --- MJPEG Stream Generators ---
    def stream_camera(self, cam_id: str, low_quality: bool = False) -> Generator[bytes, None, None]:
        if cam_id == "top":
            with self._lock:
                self._top_viewers += 1
            try:
                while self.top_connected:
                    with self._top_frame_cond:
                        self._top_frame_cond.wait(timeout=1.0)
                        frame = self._top_latest_low_jpeg if low_quality else self._top_latest_jpeg
                    if frame:
                        yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                        if low_quality:
                            time.sleep(0.08)  # Throttle PiP / low-RSSI stream bandwidth
            finally:
                with self._lock:
                    self._top_viewers = max(0, self._top_viewers - 1)

        elif cam_id == "bottom":
            with self._lock:
                self._bottom_viewers += 1
            try:
                while self.bottom_connected:
                    with self._bottom_frame_cond:
                        self._bottom_frame_cond.wait(timeout=1.0)
                        frame = self._bottom_latest_jpeg
                    if frame:
                        yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                        if low_quality:
                            time.sleep(0.08)
            finally:
                with self._lock:
                    self._bottom_viewers = max(0, self._bottom_viewers - 1)

        elif cam_id == "thermal":
            self.thermal.add_viewer()
            try:
                while self.thermal.connected:
                    frame = self.thermal.wait_for_jpeg(low_quality=low_quality, timeout=1.0)
                    if frame:
                        yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                        if low_quality:
                            time.sleep(0.08)
            finally:
                self.thermal.remove_viewer()

    # --- Controls: Capture, Record, Zoom, CV, Head Light ---
    def capture_photo(self, cam_id: str = "top") -> Dict[str, Any]:
        ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")[:-3]
        filename = f"photo_{cam_id}_{ts}.jpg"
        out_path = PHOTOS_DIR / filename

        jpeg_data: Optional[bytes] = None
        if cam_id == "thermal":
            if not self.thermal.connected:
                raise RuntimeError("המצלמה הטרמית אינה מחוברת כרגע.")
            jpeg_data = self.thermal.get_latest_jpeg()
        elif cam_id == "bottom":
            if not self.bottom_connected:
                raise RuntimeError("המצלמה התחתונה אינה מחוברת כרגע.")
            jpeg_data = self._bottom_latest_jpeg
            if not jpeg_data and self.simulation_mode:
                jpeg_data = self._build_simulation_jpeg("bottom")
        else:
            if not self.top_connected:
                raise RuntimeError("המצלמה העליונה אינה מחוברת כרגע.")
            jpeg_data = self._top_latest_jpeg
            if not jpeg_data:
                if self.simulation_mode:
                    jpeg_data = self._build_simulation_jpeg("top")
                elif self._cvf is not None and hasattr(self._cvf, "frame_process"):
                    jpeg_data = self._cvf.frame_process()

        if not jpeg_data:
            raise RuntimeError("לא התקבל פריים מהמצלמה לצילום. נסה שוב בעוד רגע.")

        out_path.write_bytes(jpeg_data)
        self.rpi.refresh_storage_stats()
        return {
            "ok": True,
            "filename": filename,
            "url": f"/api/media/photos/{filename}",
            "message": "התמונה נשמרה בהצלחה",
        }

    def set_recording(self, start: bool) -> Dict[str, Any]:
        with self._lock:
            if start and not self.is_recording:
                if not self.top_connected:
                    raise RuntimeError("לא ניתן להתחיל הקלטה כשהמצלמה העליונה מנותקת.")
                self.is_recording = True
                self.recording_started_at = time.time()
                ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                self.recording_filename = f"video_{ts}.mp4"
                if self._cvf is not None and hasattr(self._cvf, "video_record"):
                    self._cvf.video_path = str(VIDEOS_DIR) + os.sep
                    self._cvf.video_record(True)
            elif not start and self.is_recording:
                self.is_recording = False
                self.recording_started_at = None
                if self._cvf is not None and hasattr(self._cvf, "video_record"):
                    self._cvf.video_record(False)
                self.rpi.refresh_storage_stats()
        return self.get_status()

    def set_zoom(self, zoom_level: int) -> int:
        if zoom_level not in (1, 2, 4):
            raise ValueError("רמת הזום חייבת להיות 1, 2 או 4.")
        with self._lock:
            self.zoom = zoom_level
            if self._cvf is not None and hasattr(self._cvf, "scale_ctrl"):
                self._cvf.scale_ctrl(zoom_level)
        return self.zoom

    def set_cv_mode(self, mode: str) -> str:
        if mode not in CV_MODE_TO_CONFIG_KEY:
            raise ValueError(f"מצב ראייה ממוחשבת לא חוקי: {mode}")
        code_map = config_manager.data.get("code", {})
        code_val = code_map.get(CV_MODE_TO_CONFIG_KEY[mode], 10301)
        with self._lock:
            self.cv_mode = mode
            if self._cvf is not None and hasattr(self._cvf, "set_cv_mode"):
                self._cvf.set_cv_mode(code_val)
        return self.cv_mode

    def set_detection_reaction(self, reaction: str) -> str:
        if reaction not in REACTION_TO_CONFIG_KEY:
            raise ValueError(f"תגובת זיהוי לא חוקית: {reaction}")
        code_map = config_manager.data.get("code", {})
        code_val = code_map.get(REACTION_TO_CONFIG_KEY[reaction], 10401)
        with self._lock:
            self.detection_reaction = reaction
            if self._cvf is not None and hasattr(self._cvf, "set_detection_reaction"):
                self._cvf.set_detection_reaction(code_val)
        return self.detection_reaction

    def set_motion_lock(self, locked: bool) -> bool:
        with self._lock:
            self.motion_lock = bool(locked)
            if self._cvf is not None and hasattr(self._cvf, "set_movtion_lock"):
                self._cvf.set_movtion_lock(self.motion_lock)
        return self.motion_lock

    def set_head_light(self, mode: str) -> str:
        if mode not in HEAD_LIGHT_TO_INT:
            raise ValueError("מצב תאורת ראש חייב להיות off, auto או on.")
        mode_int = HEAD_LIGHT_TO_INT[mode]
        with self._lock:
            self.head_light = mode
            if self._cvf is not None and hasattr(self._cvf, "head_light_ctrl"):
                self._cvf.head_light_ctrl(mode_int)
            else:
                pwm = 255 if mode == "on" else 0
                self.rpi.lights_ctrl(self.rpi.base_light_status, pwm)
        return self.head_light

    def set_video_quality(self, quality: int) -> None:
        q = max(10, min(95, int(quality)))
        if self._cvf is not None and hasattr(self._cvf, "set_video_quality"):
            self._cvf.set_video_quality(q)

    def select_target_color(self, color_name: str) -> None:
        if self._cvf is not None and hasattr(self._cvf, "selet_target_color"):
            self._cvf.selet_target_color(color_name)

    def emergency_halt_cv(self) -> None:
        self.thermal.emergency_stop_pump()
        if self._cvf is not None:
            if hasattr(self._cvf, "mission_stop"):
                self._cvf.mission_stop()
            if self.cv_mode == "auto":
                self.set_cv_mode("none")

    def get_status(self) -> Dict[str, Any]:
        rec_sec = int(time.time() - self.recording_started_at) if (self.is_recording and self.recording_started_at) else 0
        thermal_conn = self.thermal.connected
        return {
            "zoom": self.zoom,
            "cv_mode": self.cv_mode,
            "detection_reaction": self.detection_reaction,
            "motion_lock": self.motion_lock,
            "head_light": self.head_light,
            "recording": {
                "active": self.is_recording,
                "duration_sec": rec_sec,
                "filename": self.recording_filename,
            },
            "cameras": {
                "top": {
                    "id": "top",
                    "name": "מצלמה עליונה",
                    "connected": self.top_connected,
                    "future_placeholder": False,
                    "fps": self.top_fps,
                    "source": self.top_source,
                    "error": self.top_error,
                    "auto_restarts": self.auto_restarts["top"],
                    "stream_url": "/api/cameras/top/stream",
                },
                "bottom": {
                    "id": "bottom",
                    "name": "מצלמה תחתונה",
                    "connected": self.bottom_connected,
                    "future_placeholder": False,
                    "fps": self.bottom_fps,
                    "source": self.bottom_source,
                    "error": None if self.bottom_connected else (self.bottom_error or "לא מחוברת כרגע"),
                    "auto_restarts": self.auto_restarts["bottom"],
                    "stream_url": "/api/cameras/bottom/stream",
                },
                "thermal": {
                    "id": "thermal",
                    "name": "מצלמה טרמית",
                    "connected": thermal_conn,
                    "future_placeholder": not thermal_conn,
                    "fps": self.thermal.fps if thermal_conn else 0.0,
                    "source": self.thermal.source,
                    "error": None if thermal_conn else (
                        self.thermal.error or "המצלמה הטרמית אינה מחוברת בגרסה זו (מוכן לחיבור עתידי)."
                    ),
                    "stream_url": "/api/cameras/thermal/stream" if thermal_conn else None,
                    "temps": self.thermal.get_temps(),
                },
            },
        }
