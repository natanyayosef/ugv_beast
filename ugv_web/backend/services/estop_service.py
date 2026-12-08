"""
Safety & Fail-Safe Watchdog Service (E-Stop + <500ms Dead-Man Switch).
Implements UX Specification §6.3 Fail-Safe requirements.
"""
import threading
import time
from typing import Any, Callable, Dict, List, Optional


class EStopService:
    """Manages Emergency Stop and <500ms communication loss motor auto-stop."""

    WATCHDOG_TIMEOUT_SEC = 0.48  # <500ms per UX §6.3

    def __init__(self, rpi_bridge: Any, camera_mgr_getter: Callable[[], Any]) -> None:
        self.rpi = rpi_bridge
        self._get_camera_mgr = camera_mgr_getter
        self._lock = threading.RLock()

        self.estop_active: bool = False
        self.last_estop_reason: Optional[str] = None
        self.last_estop_time: Optional[float] = None

        self._active_driver_sid: Optional[str] = None
        self._last_drive_heartbeat: float = 0.0
        self._is_driving: bool = False
        self._last_manual_motion: float = 0.0
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []

        threading.Thread(target=self._watchdog_loop, daemon=True, name="ugv-safety-watchdog").start()

    def add_listener(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        self._listeners.append(cb)

    def _notify(self, event: Dict[str, Any]) -> None:
        for cb in self._listeners:
            try:
                cb(event)
            except Exception:
                pass

    def record_drive_command(self, sid: Optional[str], is_nonzero: bool) -> bool:
        """
        Called on every drive command.
        Returns False if E-Stop is currently latched and blocking motion.
        """
        with self._lock:
            if self.estop_active and is_nonzero:
                return False
            self._active_driver_sid = sid
            self._last_drive_heartbeat = time.time()
            self._is_driving = is_nonzero
            if is_nonzero:
                self._last_manual_motion = self._last_drive_heartbeat
            return True

    def manual_override_active(self, window_sec: float = 1.0) -> bool:
        """True while the operator is driving manually (or did so within window_sec): autonomy must yield."""
        with self._lock:
            return self._is_driving or (time.time() - self._last_manual_motion) < window_sec

    def clear_estop(self) -> Dict[str, Any]:
        with self._lock:
            self.estop_active = False
            self._is_driving = False
        self.rpi.send_immediate_stop()
        payload = self.get_status()
        self._notify({"type": "estop_cleared", **payload})
        return payload

    def trigger_estop(self, reason: str = "לחיצת מפעיל על עצירת חירום (E-Stop)") -> Dict[str, Any]:
        with self._lock:
            self.estop_active = True
            self.last_estop_reason = reason
            self.last_estop_time = time.time()
            self._is_driving = False

        # 1. Immediate wheel stop + ESP32 emergency stop
        self.rpi.send_immediate_stop()
        self.rpi.send_command({"T": 0})

        # 2. Stop any CV auto-drive or timelapse on camera manager
        cam_mgr = self._get_camera_mgr()
        if cam_mgr is not None:
            try:
                cam_mgr.emergency_halt_cv()
            except Exception:
                pass

        payload = self.get_status()
        self._notify({"type": "estop_triggered", **payload})
        return payload

    def handle_client_disconnect(self, sid: str) -> None:
        with self._lock:
            should_stop = (self._active_driver_sid == sid) or self._is_driving
            if should_stop:
                self._is_driving = False
                self._active_driver_sid = None
        if should_stop:
            self.rpi.send_immediate_stop()

    def _watchdog_loop(self) -> None:
        while True:
            time.sleep(0.1)
            timed_out = False
            with self._lock:
                if self._is_driving and (time.time() - self._last_drive_heartbeat) > self.WATCHDOG_TIMEOUT_SEC:
                    self._is_driving = False
                    timed_out = True
            if timed_out:
                self.rpi.send_immediate_stop()
                self._notify({
                    "type": "watchdog_stop",
                    "message": "הנהיגה נעצרה אוטומטית עקב השהיית תקשורת (Watchdog <500ms).",
                })

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "estop_active": self.estop_active,
                "reason": self.last_estop_reason,
                "timestamp": self.last_estop_time,
            }
