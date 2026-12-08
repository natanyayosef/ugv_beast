"""
Luxonis OAK (OAK-D Lite) RGB source for the bottom camera.

The OAK is not a UVC webcam: it never shows up as /dev/videoX and can only be reached
through the `depthai` library. This module wraps it behind a tiny open() / read() / close()
interface that works with both depthai v2 (ColorCamera + XLinkOut) and depthai v3
(Camera.requestOutput + createOutputQueue).

Only one process can hold an OAK at a time. CameraManager therefore opens it on demand
(while someone watches the bottom camera) and closes it when idle, so ROS2
(depthai_ros_driver / oak_d_lite.launch.py) can use the device the rest of the time.
"""
import glob
import os
import threading
import time
from typing import Any, Optional

OAK_USB_VENDOR_ID = "03e7"  # Intel Movidius / Luxonis (03e7:2485 unbooted, 03e7:f63b booted)

try:
    import depthai as dai  # type: ignore
    DEPTHAI_IMPORT_ERROR: Optional[str] = None
except Exception as _exc:  # ImportError, or a broken native wheel
    dai = None  # type: ignore
    DEPTHAI_IMPORT_ERROR = str(_exc)

SETUP_HINT = "הרץ על הרובוט: ~/ugv_beast/ugv_web/scripts/setup_oak.sh"


def oak_usb_present() -> bool:
    """True if an OAK is plugged in (by USB vendor id), even if depthai is missing or another process holds it."""
    if os.name == "nt":
        return False
    for vid_file in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        try:
            with open(vid_file, "r", encoding="ascii", errors="ignore") as f:
                if f.read().strip().lower() == OAK_USB_VENDOR_ID:
                    return True
        except OSError:
            continue
    return False


def depthai_available() -> bool:
    return dai is not None


def depthai_major_version() -> int:
    if dai is None:
        return 0
    try:
        return int(str(dai.__version__).split(".")[0])
    except (AttributeError, ValueError):
        return 2


def _oak_held_by_other_process() -> bool:
    """An OAK that is connected but not available is already booted by someone else (usually ROS2)."""
    if dai is None:
        return False
    try:
        if dai.Device.getAllAvailableDevices():
            return False
        get_connected = getattr(dai.Device, "getAllConnectedDevices", None)
        connected = get_connected() if get_connected else []
        return bool(connected) or oak_usb_present()
    except Exception:
        return False


class OakRgbCamera:
    """RGB stream from the OAK's color sensor (CAM_A), returned as BGR numpy frames for OpenCV."""

    def __init__(self, width: int = 640, height: int = 360, fps: float = 15.0) -> None:
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self.device_id: Optional[str] = None
        self._lock = threading.RLock()
        self._device: Any = None
        self._pipeline: Any = None
        self._queue: Any = None

    @property
    def is_open(self) -> bool:
        return self._queue is not None

    # --- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        """Boots the OAK and starts the RGB stream. Raises RuntimeError with a Hebrew, user-facing reason."""
        if dai is None:
            raise RuntimeError(f"ספריית depthai אינה מותקנת ({DEPTHAI_IMPORT_ERROR}). {SETUP_HINT}")
        with self._lock:
            self.close()
            try:
                if depthai_major_version() >= 3:
                    self._open_v3()
                else:
                    self._open_v2()
            except Exception as exc:
                self.close()
                raise RuntimeError(self._explain_open_error(exc)) from exc

    def _open_v2(self) -> None:
        pipeline = dai.Pipeline()
        cam = pipeline.create(dai.node.ColorCamera)
        socket = getattr(dai.CameraBoardSocket, "CAM_A", None) or dai.CameraBoardSocket.RGB
        cam.setBoardSocket(socket)
        cam.setResolution(dai.ColorCameraProperties.SensorResolution.THE_1080_P)
        cam.setPreviewSize(self.width, self.height)
        cam.setInterleaved(False)
        cam.setColorOrder(dai.ColorCameraProperties.ColorOrder.BGR)
        cam.setFps(self.fps)

        xout = pipeline.create(dai.node.XLinkOut)
        xout.setStreamName("rgb")
        cam.preview.link(xout.input)

        device = dai.Device(pipeline)
        self._device = device
        self._queue = device.getOutputQueue(name="rgb", maxSize=2, blocking=False)
        try:
            self.device_id = device.getMxId()
        except Exception:
            self.device_id = None

    def _open_v3(self) -> None:
        pipeline = dai.Pipeline()  # connects to the first available device
        cam = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_A)
        output = cam.requestOutput((self.width, self.height), dai.ImgFrame.Type.BGR888p, fps=self.fps)
        queue = output.createOutputQueue(maxSize=2, blocking=False)
        pipeline.start()
        self._pipeline = pipeline
        self._queue = queue
        try:
            self._device = pipeline.getDefaultDevice()
            self.device_id = self._device.getDeviceId()
        except Exception:
            self.device_id = None

    def close(self) -> None:
        with self._lock:
            self._queue = None
            if self._pipeline is not None:
                try:
                    self._pipeline.stop()
                except Exception:
                    pass
                self._pipeline = None
            if self._device is not None:
                try:
                    self._device.close()
                except Exception:
                    pass
                self._device = None

    # --- frames ------------------------------------------------------------
    def read(self, timeout: float = 3.0) -> Optional[Any]:
        """Latest BGR frame, or None if nothing arrived within `timeout` (device stalled or unplugged)."""
        with self._lock:
            queue = self._queue
            if queue is None:
                return None
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self._pipeline is not None and not self._pipeline.isRunning():
                    return None
                if self._device is not None and self._pipeline is None and self._device.isClosed():
                    return None
                msg = queue.tryGet()
                if msg is not None:
                    return msg.getCvFrame()
                time.sleep(0.005)
            return None

    # --- diagnostics -------------------------------------------------------
    @staticmethod
    def _explain_open_error(exc: Exception) -> str:
        text = str(exc)
        lowered = text.lower()
        if "permission" in lowered:
            return f"אין הרשאת USB למצלמת ה-OAK (חסר כלל udev). {SETUP_HINT}"
        if _oak_held_by_other_process():
            return ("מצלמת ה-OAK תפוסה על ידי תהליך אחר (כנראה ROS2 / oak_d_lite.launch.py בקונטיינר). "
                    "עצור אותו ולחץ 'חבר מחדש'.")
        if "not found" in lowered or "no available" in lowered or "cannot find" in lowered:
            return "מצלמת ה-OAK לא נמצאה ב-USB. בדוק חיבור כבל/Hub ולחץ 'חבר מחדש'."
        return f"פתיחת מצלמת ה-OAK נכשלה: {text}"
