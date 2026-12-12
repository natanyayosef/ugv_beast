"""
Link between this web backend (the ONLY owner of the ESP32 serial port) and ROS2 in the Docker container.

Why: ROS's ugv_bringup/ugv_driver used to open /dev/ttyAMA0 at the same time as this backend.
Two readers on one UART split every JSON line between them ("multiple access on port"),
crashed ugv_bringup (KeyError 'gx') and left ROS without IMU / wheel odometry.

Now:
  backend --(UDP 127.0.0.1:UGV_ROS_FEEDBACK_PORT)--> ugv_web_bridge (ROS node) : every ESP32 T:1001 feedback
  ugv_web_bridge --(UDP 127.0.0.1:UGV_ROS_CMD_PORT)--> backend               : cmd_vel, led_ctrl, heartbeat

Every ROS motion command passes a safety gate here:
  - E-Stop latched            -> ignored (motors stay stopped)
  - recent manual driving     -> ignored (the operator always wins)
  - cmd_vel stream stops      -> motors stopped after CMD_TIMEOUT_SEC (dead-man)
  - bridge heartbeat lost     -> motors stopped if ROS was driving
The container runs with network_mode: host, so 127.0.0.1 is shared.
"""
import json
import os
import socket
import threading
import time
from typing import Any, Dict, Optional

FEEDBACK_PORT = int(os.environ.get("UGV_ROS_FEEDBACK_PORT", "5810"))
CMD_PORT = int(os.environ.get("UGV_ROS_CMD_PORT", "5811"))
MAX_LINEAR = float(os.environ.get("UGV_ROS_MAX_LINEAR", "0.5"))         # m/s
MIN_LINEAR = float(os.environ.get("UGV_ROS_MIN_LINEAR", "0.10"))        # m/s; rubber tracks stall below ~0.10
LINEAR_DEADBAND = 0.015                                                 # m/s; below this treat as pure turn / stop
MAX_ANGULAR = float(os.environ.get("UGV_ROS_MAX_ANGULAR", "1.2"))       # rad/s (ROS input clamp)
# Calibration: ESP32 T:13 with Z=0.5 spins the tracked base ~2.5x faster than 0.5 rad/s, causing rf2o
# (10 Hz, dead IMU) to lose yaw and overshoot. Scaling by ~0.42 matches ~20-25% manual turn power.
ANGULAR_SCALE = float(os.environ.get("UGV_ROS_ANGULAR_SCALE", "0.42"))  # ESP32 Z per requested rad/s
MAX_ESP32_Z = float(os.environ.get("UGV_ROS_MAX_ESP32_Z", "0.35"))      # hard cap on ESP32 Z turn power
MIN_TURN_IN_PLACE = float(os.environ.get("UGV_ROS_MIN_TURN", "0.18"))   # ESP32 Z floor to overcome track friction
CMD_TIMEOUT_SEC = 0.5     # Nav2 / autonomy publish cmd_vel continuously (~10-20 Hz)
HEARTBEAT_TIMEOUT_SEC = 2.0
MANUAL_OVERRIDE_SEC = 1.0


def cmd_vel_to_esp32(linear_x: float, angular_z: float) -> Dict[str, Any]:
    """ROS Twist (m/s, rad/s) -> calibrated ESP32 'T:13' velocity command with track friction floors."""
    raw_x = max(-MAX_LINEAR, min(MAX_LINEAR, float(linear_x)))
    raw_z = max(-MAX_ANGULAR, min(MAX_ANGULAR, float(angular_z)))
    z = max(-MAX_ESP32_Z, min(MAX_ESP32_Z, raw_z * ANGULAR_SCALE))

    if abs(raw_x) < LINEAR_DEADBAND:
        x = 0.0
        if abs(raw_z) >= 1e-3:
            if 0.0 <= z < MIN_TURN_IN_PLACE:
                z = MIN_TURN_IN_PLACE
            elif -MIN_TURN_IN_PLACE < z < 0.0:
                z = -MIN_TURN_IN_PLACE
        else:
            z = 0.0
    else:
        if 0.0 < raw_x < MIN_LINEAR:
            x = MIN_LINEAR
        elif -MIN_LINEAR < raw_x < 0.0:
            x = -MIN_LINEAR
        else:
            x = raw_x
    return {"T": 13, "X": round(x, 4), "Z": round(z, 4)}


class RosLink:
    def __init__(self, rpi_bridge: Any, estop: Any) -> None:
        self.rpi = rpi_bridge
        self.estop = estop
        self._lock = threading.Lock()

        self.bridge_alive_at: float = 0.0
        self.bridge_info: Dict[str, Any] = {}
        self.feedback_sent: int = 0
        self.cmd_received: int = 0
        self.cmd_blocked: int = 0
        self.last_block_reason: Optional[str] = None
        self.last_cmd: Dict[str, float] = {"x": 0.0, "z": 0.0}
        self._last_cmd_at: float = 0.0
        self._ros_driving: bool = False

        self._tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._rx_error: Optional[str] = None
        try:
            self._rx.bind(("127.0.0.1", CMD_PORT))
            self._rx.settimeout(0.2)
        except OSError as exc:
            self._rx_error = f"cannot bind UDP {CMD_PORT}: {exc}"

        self.rpi.add_feedback_listener(self._forward_feedback)
        if self._rx_error is None:
            threading.Thread(target=self._rx_loop, daemon=True, name="ugv-ros-rx").start()
        threading.Thread(target=self._watchdog_loop, daemon=True, name="ugv-ros-watchdog").start()

    # --- backend -> ROS ---------------------------------------------------
    def _forward_feedback(self, msg: Dict[str, Any]) -> None:
        if msg.get("T") != 1001:
            return
        try:
            self._tx.sendto(json.dumps({"type": "feedback", "msg": msg}).encode("utf-8"), ("127.0.0.1", FEEDBACK_PORT))
            self.feedback_sent += 1
        except OSError:
            pass  # bridge not running (ICMP port unreachable) - harmless

    # --- ROS -> backend ---------------------------------------------------
    def _rx_loop(self) -> None:
        while True:
            try:
                data, _addr = self._rx.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                time.sleep(0.2)
                continue
            try:
                pkt = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(pkt, dict):
                continue
            kind = pkt.get("type")
            if kind == "heartbeat":
                with self._lock:
                    self.bridge_alive_at = time.time()
                    self.bridge_info = {k: v for k, v in pkt.items() if k != "type"}
            elif kind == "cmd_vel":
                self.bridge_alive_at = time.time()
                self.handle_cmd_vel(float(pkt.get("x", 0.0)), float(pkt.get("z", 0.0)))
            elif kind == "led":
                self.rpi.lights_ctrl(int(pkt.get("io4", 0)), int(pkt.get("io5", 0)))

    def handle_cmd_vel(self, x: float, z: float) -> bool:
        """Applies a ROS velocity command if the safety gate allows it. Returns True if sent to the motors."""
        nonzero = abs(x) > 1e-3 or abs(z) > 1e-3
        with self._lock:
            self.cmd_received += 1
            self.last_cmd = {"x": x, "z": z}
            self._last_cmd_at = time.time()

        reason = None
        if self.estop.estop_active:
            reason = "estop"
        elif self.estop.manual_override_active(MANUAL_OVERRIDE_SEC):
            reason = "manual_override"
        if reason:
            with self._lock:
                self.cmd_blocked += 1
                self.last_block_reason = reason
                was_driving, self._ros_driving = self._ros_driving, False
            if was_driving and reason == "estop":
                self.rpi.send_immediate_stop()
            return False

        if not nonzero:
            with self._lock:
                was_driving, self._ros_driving = self._ros_driving, False
            if was_driving:  # only stop motion that ROS itself started; idle zero streams must not fight manual driving
                self.rpi.send_immediate_stop()
            return True

        with self._lock:
            self._ros_driving = True
            self.last_block_reason = None
        self.rpi.send_command(cmd_vel_to_esp32(x, z))
        return True

    def _watchdog_loop(self) -> None:
        while True:
            time.sleep(0.1)
            now = time.time()
            stop_reason = None
            with self._lock:
                if self._ros_driving:
                    if now - self._last_cmd_at > CMD_TIMEOUT_SEC:
                        stop_reason = "cmd_vel_timeout"
                    elif now - self.bridge_alive_at > HEARTBEAT_TIMEOUT_SEC:
                        stop_reason = "bridge_lost"
                    if stop_reason:
                        self._ros_driving = False
                        self.last_block_reason = stop_reason
            if stop_reason:
                self.rpi.send_immediate_stop()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            alive = (time.time() - self.bridge_alive_at) < HEARTBEAT_TIMEOUT_SEC
            return {
                "bridge_connected": alive,
                "bridge": self.bridge_info if alive else {},
                "ros_driving": self._ros_driving,
                "feedback_sent": self.feedback_sent,
                "cmd_received": self.cmd_received,
                "cmd_blocked": self.cmd_blocked,
                "last_block_reason": self.last_block_reason,
                "last_cmd": self.last_cmd,
                "error": self._rx_error,
            }
