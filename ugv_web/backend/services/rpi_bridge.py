"""
Hardware bridge to the Raspberry Pi SBC and UGV Beast ESP32 lower controller.
Compatible with ugv_rpi/cv_ctrl.py while eliminating blocking serial hangs and port conflicts.
Falls back cleanly to simulation mode when running on a dev PC without /dev/ttyAMA0.
"""
import collections
import json
import math
import os
import queue
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

import psutil

try:
    import serial
except ImportError:
    serial = None  # type: ignore

try:
    import netifaces
except ImportError:
    netifaces = None  # type: ignore

from config import PHOTOS_DIR, VIDEOS_DIR, config_manager


class _CompatReadLineStub:
    """Provides the .rl attributes expected by ugv_rpi/cv_ctrl.py OSD renderer."""

    def __init__(self) -> None:
        self.lidar_angles_show: List[float] = []
        self.lidar_distances_show: List[float] = []
        self.sensor_data: List[str] = []


def _detect_serial_port() -> Optional[str]:
    """Detects Raspberry Pi UART port (/dev/ttyAMA0 on Pi 5, /dev/serial0 on Pi 4)."""
    if os.environ.get("UGV_MOCK") == "1":
        return None
    env_port = os.environ.get("UGV_SERIAL_PORT")
    if env_port and os.path.exists(env_port):
        return env_port

    is_pi5 = False
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        try:
            text = cpuinfo.read_text(encoding="utf-8", errors="ignore")
            if "Raspberry Pi 5" in text:
                is_pi5 = True
        except Exception:
            pass

    candidates = ["/dev/ttyAMA0", "/dev/serial0"] if is_pi5 else ["/dev/serial0", "/dev/ttyAMA0"]
    for port in candidates:
        if os.path.exists(port):
            return port
    return None


class RpiBridge:
    """Thread-safe hardware bridge for UGV Beast base controller, gimbal, lights & SBC metrics."""

    def __init__(self) -> None:
        self.rl = _CompatReadLineStub()
        self.serial_port_name: Optional[str] = _detect_serial_port()
        self.ser: Any = None
        self.hardware_connected: bool = False
        self.hardware_error: Optional[str] = None

        self._cmd_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=120)
        self._state_lock = threading.RLock()
        self._start_time = time.time()

        # Robot actuator state
        self.base_light_status: int = 0
        self.head_light_status: int = 0
        self.pan_angle: float = 0.0
        self.tilt_angle: float = 0.0
        self.speed_mode: str = "normal"  # "slow" | "normal" | "fast"
        self.cmd_left: float = 0.0
        self.cmd_right: float = 0.0

        # Telemetry state from ESP32 + SBC
        self.base_voltage: float = 12.1
        self.wheel_left: float = 0.0
        self.wheel_right: float = 0.0
        self.odom_left_m: float = 0.0
        self.odom_right_m: float = 0.0
        self.imu_roll: float = 0.0
        self.imu_pitch: float = 0.0
        self.imu_yaw: float = 0.0
        self.imu_gx: float = 0.0
        self.imu_gy: float = 0.0
        self.imu_gz: float = 0.0
        self._last_imu_ts: float = time.time()

        # SBC metrics
        self.cpu_load: float = 0.0
        self.cpu_temp: float = 42.0
        self.ram_usage: float = 0.0
        self.wifi_rssi: int = -54
        self.wifi_mode: str = "STA"
        self.wlan_ip: Optional[str] = None
        self.eth0_ip: Optional[str] = None
        self.photos_size_mb: float = 0.0
        self.videos_size_mb: float = 0.0
        self.photos_count: int = 0
        self.videos_count: int = 0

        self.serial_log: Deque[Dict[str, Any]] = collections.deque(maxlen=60)
        self._feedback_listeners: List[Callable[[Dict[str, Any]], None]] = []
        # called with True for a motion command that drives backward, False for any other motion / stop
        self._motion_listeners: List[Callable[[bool], None]] = []
        self._connect_serial()

        # Start background workers
        threading.Thread(target=self._serial_writer_loop, daemon=True, name="ugv-serial-tx").start()
        threading.Thread(target=self._serial_reader_loop, daemon=True, name="ugv-serial-rx").start()
        threading.Thread(target=self._system_metrics_loop, daemon=True, name="ugv-sbc-metrics").start()

        if self.hardware_connected:
            self._run_boot_handshake()

    def _connect_serial(self) -> None:
        if not self.serial_port_name or serial is None:
            self.hardware_connected = False
            return
        try:
            self.ser = serial.Serial(self.serial_port_name, 115200, timeout=0.25, write_timeout=0.5)
            self.hardware_connected = True
            self.hardware_error = None
            self._append_log("SYS", f"מחובר לבקר התנועה דרך {self.serial_port_name} (115200 baud)")
        except Exception as exc:
            self.ser = None
            self.hardware_connected = False
            self.hardware_error = str(exc)
            self._append_log("ERR", f"פתיחת פורט סריאלי {self.serial_port_name} נכשלה: {exc}")

    def reconnect_serial(self) -> bool:
        with self._state_lock:
            try:
                if self.ser:
                    self.ser.close()
            except Exception:
                pass
            self.serial_port_name = _detect_serial_port()
            self._connect_serial()
            if self.hardware_connected:
                self._run_boot_handshake()
            return self.hardware_connected

    def _append_log(self, direction: str, payload: Any) -> None:
        ts = time.strftime("%H:%M:%S")
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        self.serial_log.appendleft({"time": ts, "dir": direction, "text": text})

    def _run_boot_handshake(self) -> None:
        cfg = config_manager.data
        base_cfg = cfg.get("base_config", {})
        main_type = int(base_cfg.get("main_type", 3))
        module_type = int(base_cfg.get("module_type", 0))

        self.base_oled(0, str(base_cfg.get("robot_name", "UGV Beast")))
        self.base_oled(1, f"Web UI v1.0")
        self.base_oled(2, "Port: 5000")
        self.base_oled(3, "Ready")

        boot_cmds = [
            {"T": 142, "cmd": 50},  # 50ms feedback interval
            {"T": 131, "cmd": 1},   # enable continuous feedback stream
            {"T": 143, "cmd": 0},   # disable serial echo
            {"T": 4, "cmd": module_type},
            {"T": 300, "mode": 0, "mac": "EF:EF:EF:EF:EF:EF"},
            {"T": 303, "mac": "FF:FF:FF:FF:FF:FF"},
            {"T": 900, "main": main_type, "module": module_type},
        ]
        for cmd in boot_cmds:
            self.send_command(cmd)

        if module_type == 1:
            args_cfg = cfg.get("args_config", {})
            cmd_cfg = cfg.get("cmd_config", {})
            self.send_command({
                "T": cmd_cfg.get("cmd_arm_ctrl_ui", 144),
                "E": args_cfg.get("arm_default_e", 60),
                "Z": args_cfg.get("arm_default_z", 24),
                "R": args_cfg.get("arm_default_r", 0),
            })
        else:
            self.gimbal_ctrl(0, 0, 200, 10)

        self.lights_ctrl(0, 0)

    def send_command(self, data: Dict[str, Any], log_it: bool = False) -> None:
        if log_it:
            self._append_log("TX", data)
        reversing = self._is_reverse_command(data)
        if reversing is not None:
            self._notify_motion(reversing)
        try:
            self._cmd_queue.put_nowait(data)
        except queue.Full:
            try:
                self._cmd_queue.get_nowait()
                self._cmd_queue.put_nowait(data)
            except queue.Empty:
                pass

    def send_immediate_stop(self) -> None:
        """Flushes queued motion commands and writes immediate zero-velocity directly."""
        self._notify_motion(False)
        while not self._cmd_queue.empty():
            try:
                self._cmd_queue.get_nowait()
            except queue.Empty:
                break
        with self._state_lock:
            self.cmd_left = 0.0
            self.cmd_right = 0.0
        stop_pkt = {"T": 1, "L": 0.0, "R": 0.0}
        if self.hardware_connected and self.ser:
            try:
                raw = (json.dumps(stop_pkt) + "\n").encode("utf-8")
                self.ser.write(raw)
                self.ser.write(raw)
                self.ser.flush()
            except Exception as exc:
                self._append_log("ERR", f"שגיאה בשליחת עצירה מיידית: {exc}")
        else:
            self.wheel_left = 0.0
            self.wheel_right = 0.0

    # --- Compatibility methods used by cv_ctrl.py ---
    def base_json_ctrl(self, input_json: Dict[str, Any]) -> None:
        self.send_command(input_json)

    def lights_ctrl(self, pwm_a: int, pwm_b: int) -> None:
        pwm_a = max(0, min(255, int(pwm_a)))
        pwm_b = max(0, min(255, int(pwm_b)))
        with self._state_lock:
            self.base_light_status = pwm_a
            self.head_light_status = pwm_b
        self.send_command({"T": 132, "IO4": pwm_a, "IO5": pwm_b})

    def base_lights_ctrl(self) -> int:
        new_val = 0 if self.base_light_status != 0 else 255
        self.lights_ctrl(new_val, self.head_light_status)
        return new_val

    def gimbal_ctrl(self, x_deg: float, y_deg: float, speed: int = 0, acc: int = 128) -> None:
        x_clamped = max(-180.0, min(180.0, float(x_deg)))
        y_clamped = max(-30.0, min(90.0, float(y_deg)))
        with self._state_lock:
            self.pan_angle = round(x_clamped, 1)
            self.tilt_angle = round(y_clamped, 1)
        self.send_command({
            "T": 133,
            "X": self.pan_angle,
            "Y": self.tilt_angle,
            "SPD": int(speed),
            "ACC": int(acc),
        })

    def center_gimbal(self) -> None:
        self.gimbal_ctrl(0.0, 0.0, speed=200, acc=10)

    def nudge_gimbal(self, dpan: float, dtilt: float) -> None:
        with self._state_lock:
            target_pan = self.pan_angle + dpan
            target_tilt = self.tilt_angle + dtilt
        self.gimbal_ctrl(target_pan, target_tilt, speed=0, acc=128)

    def base_oled(self, line_num: int, text: str) -> None:
        self.send_command({"T": 3, "lineNum": int(line_num), "Text": str(text)[:21]})

    # --- High-level driving ---
    def get_speed_rate(self, mode: Optional[str] = None) -> float:
        args_cfg = config_manager.data.get("args_config", {})
        target = mode or self.speed_mode
        if target == "slow":
            return float(args_cfg.get("min_rate", 0.3))
        if target == "fast":
            return float(args_cfg.get("max_rate", 1.0))
        return float(args_cfg.get("mid_rate", 0.66))

    def set_speed_mode(self, mode: str) -> str:
        if mode in ("slow", "normal", "fast"):
            with self._state_lock:
                self.speed_mode = mode
        return self.speed_mode

    def drive_joystick(self, vx: float, omega: float, speed_mode: Optional[str] = None) -> Dict[str, float]:
        """
        Converts normalized joystick/WASD input:
          vx in [-1, 1] (forward positive)
          omega in [-1, 1] (physical right turn positive — RTL invariant per UX spec)
        into differential wheel speeds (L, R).
        """
        vx = max(-1.0, min(1.0, float(vx)))
        omega = max(-1.0, min(1.0, float(omega)))

        if abs(vx) < 0.02 and abs(omega) < 0.02:
            return self.drive_wheels(0.0, 0.0)

        raw_l = vx + omega
        raw_r = vx - omega
        peak = max(1.0, abs(raw_l), abs(raw_r))
        norm_l = raw_l / peak
        norm_r = raw_r / peak

        args_cfg = config_manager.data.get("args_config", {})
        max_spd = float(args_cfg.get("max_speed", 1.0))
        rate = self.get_speed_rate(speed_mode)

        left = round(norm_l * max_spd * rate, 3)
        right = round(norm_r * max_spd * rate, 3)
        return self.drive_wheels(left, right)

    def drive_wheels(self, left: float, right: float) -> Dict[str, float]:
        cfg = config_manager.data
        max_spd = float(cfg.get("args_config", {}).get("max_speed", 1.3))
        cmd_id = int(cfg.get("cmd_config", {}).get("cmd_movition_ctrl", 1))
        left_c = round(max(-max_spd, min(max_spd, float(left))), 3)
        right_c = round(max(-max_spd, min(max_spd, float(right))), 3)

        with self._state_lock:
            self.cmd_left = left_c
            self.cmd_right = right_c
            if not self.hardware_connected:
                self.wheel_left = left_c
                self.wheel_right = right_c

        self.send_command({"T": cmd_id, "L": left_c, "R": right_c})
        return {"left": left_c, "right": right_c}

    def servo_maintenance(self, action: str) -> str:
        cmd_cfg = config_manager.data.get("cmd_config", {})
        if action == "release_torque":
            pkt = {"T": int(cmd_cfg.get("cmd_servo_torque", 210)), "id": 255, "cmd": 0}
            self.send_command(pkt, log_it=True)
            return "מומנט הסרוו שוחרר — ניתן להזיז ידנית בעדינות."
        if action == "lock_torque":
            pkt = {"T": int(cmd_cfg.get("cmd_servo_torque", 210)), "id": 255, "cmd": 1}
            self.send_command(pkt, log_it=True)
            return "מומנט הסרוו ננעל מחדש."
        if action == "set_mid":
            pkt = {"T": int(cmd_cfg.get("cmd_set_servo_mid", 502)), "id": 255}
            self.send_command(pkt, log_it=True)
            return "נקודת האמצע של הסרוו נקבעה למיקום הנוכחי."
        if action == "set_pan_id":
            pkt = {"T": int(cmd_cfg.get("cmd_set_servo_id", 501)), "raw": 255, "new": 2}
            self.send_command(pkt, log_it=True)
            return "נשלחה פקודת הגדרת מזהה סרוו צידוד (Pan ID = 2)."
        if action == "set_tilt_id":
            pkt = {"T": int(cmd_cfg.get("cmd_set_servo_id", 501)), "raw": 255, "new": 1}
            self.send_command(pkt, log_it=True)
            return "נשלחה פקודת הגדרת מזהה סרוו הטיה (Tilt ID = 1)."
        raise ValueError(f"פעולת סרוו לא מוכרת: {action}")

    def execute_terminal_command(self, raw_text: str, audio_service: Any = None, camera_mgr: Any = None) -> Dict[str, Any]:
        """Executes either direct JSON (e.g. {"T":1,"L":0,"R":0}) or legacy ugv_rpi CLI commands."""
        cleaned = (raw_text or "").strip()
        if not cleaned:
            raise ValueError("נא להזין פקודת JSON או פקודת CLI.")

        if cleaned.startswith("{"):
            parsed = json.loads(cleaned)
            if not isinstance(parsed, dict) or "T" not in parsed:
                raise ValueError('אובייקט ה-JSON חייב להכיל מפתח "T" (קוד פקודה לבקר).')
            self.send_command(parsed, log_it=True)
            return {"ok": True, "sent": parsed, "message": "פקודת ה-JSON נשלחה לבקר התנועה."}

        parts = cleaned.split()
        head = parts[0].lower()
        if head == "base" and len(parts) >= 3 and parts[1] in ("-c", "--cmd"):
            json_str = cleaned.split(parts[1], 1)[1].strip()
            parsed = json.loads(json_str)
            self.send_command(parsed, log_it=True)
            return {"ok": True, "sent": parsed, "message": "פקודת base -c נשלחה לבקר."}

        if head == "audio" and audio_service is not None and len(parts) >= 3:
            flag = parts[1]
            rest = " ".join(parts[2:])
            if flag in ("-s", "--say"):
                audio_service.speak(rest)
                return {"ok": True, "message": f"מקריא ברובוט: {rest}"}
            if flag in ("-v", "--volume"):
                vol = float(parts[2])
                audio_service.set_volume(vol)
                return {"ok": True, "message": f"עוצמת השמע עודכנה ל-{int(vol * 100)}%"}
            if flag in ("-p", "--play_file"):
                audio_service.play_file(parts[2])
                return {"ok": True, "message": f"מנגן קובץ: {parts[2]}"}

        if head in ("video", "v") and camera_mgr is not None and len(parts) >= 3 and parts[1] in ("-q", "--quality"):
            q = int(parts[2])
            camera_mgr.set_video_quality(q)
            return {"ok": True, "message": f"איכות קידוד הווידאו עודכנה ל-{q}."}

        if head == "cv" and camera_mgr is not None and len(parts) >= 3 and parts[1] in ("-s", "--select"):
            camera_mgr.select_target_color(parts[2])
            return {"ok": True, "message": f"צבע מעקב CV עודכן ל-{parts[2]}."}

        raise ValueError("פורמט הפקודה לא זוהה. הזן JSON תקין (למשל {\"T\":1,\"L\":0,\"R\":0}) או פקודת base/audio/video.")

    # --- Background worker loops ---
    def _serial_writer_loop(self) -> None:
        while True:
            pkt = self._cmd_queue.get()
            if not self.hardware_connected or not self.ser:
                continue
            try:
                encoded = (json.dumps(pkt) + "\n").encode("utf-8")
                self.ser.write(encoded)
            except Exception as exc:
                self._append_log("ERR", f"שגיאת כתיבה לסריאל: {exc}")
                time.sleep(0.2)

    def _serial_reader_loop(self) -> None:
        buf = bytearray()
        while True:
            if not self.hardware_connected or not self.ser:
                # Simulation gentle telemetry drift for realistic dev preview
                with self._state_lock:
                    now = time.time()
                    dt = now - self._last_imu_ts
                    self._last_imu_ts = now
                    ang_vel = (self.wheel_left - self.wheel_right) * 38.0
                    self.imu_yaw = (self.imu_yaw + ang_vel * dt) % 360.0
                    lin_step = ((self.wheel_left + self.wheel_right) * 0.5) * dt
                    self.odom_left_m = round(self.odom_left_m + self.wheel_left * dt, 2)
                    self.odom_right_m = round(self.odom_right_m + self.wheel_right * dt, 2)
                    _ = lin_step
                time.sleep(0.1)
                continue

            try:
                waiting = self.ser.in_waiting
                chunk = self.ser.read(max(1, min(512, waiting)))
                if not chunk:
                    continue
                buf.extend(chunk)
                while b"\n" in buf:
                    idx = buf.find(b"\n")
                    raw_line = bytes(buf[:idx]).strip()
                    del buf[: idx + 1]
                    if not raw_line or not raw_line.startswith(b"{"):
                        continue
                    try:
                        msg = json.loads(raw_line.decode("utf-8", errors="ignore"))
                    except json.JSONDecodeError:
                        continue
                    self._handle_serial_feedback(msg)
            except Exception as exc:
                self._append_log("ERR", f"שגיאת קריאה מסריאל: {exc}")
                time.sleep(0.5)

    def add_motion_listener(self, cb: Callable[[bool], None]) -> None:
        """Registers a callback for every motion command / stop (True = driving backward), e.g. the reverse beep."""
        self._motion_listeners.append(cb)

    @staticmethod
    def _is_reverse_command(data: Dict[str, Any]) -> Optional[bool]:
        """True/False for a motion command (T:13 X/Z from ROS, or wheel speeds L/R), None for anything else.
        An in-place turn is not reversing: the mean of the two wheels decides."""
        try:
            if data.get("T") == 13 and "X" in data:
                return float(data["X"]) < -0.01
            if "L" in data and "R" in data:
                return (float(data["L"]) + float(data["R"])) / 2.0 < -0.02
        except (TypeError, ValueError):
            return None
        return None

    def _notify_motion(self, reversing: bool) -> None:
        for cb in self._motion_listeners:
            try:
                cb(reversing)
            except Exception:
                pass

    def add_feedback_listener(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        """Registers a callback for every parsed ESP32 JSON message (e.g. RosLink forwarding to ROS2)."""
        self._feedback_listeners.append(cb)

    def _handle_serial_feedback(self, msg: Dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        for cb in self._feedback_listeners:
            try:
                cb(msg)
            except Exception:
                pass
        msg_type = msg.get("T")
        now = time.time()
        with self._state_lock:
            dt = max(0.0, min(0.5, now - self._last_imu_ts))
            self._last_imu_ts = now

            if msg_type == 1001:
                raw_v = float(msg.get("v", self.base_voltage))
                if raw_v > 50.0:
                    raw_v = raw_v / 100.0
                if raw_v > 1.0:
                    self.base_voltage = round(raw_v, 2)

                self.wheel_left = round(float(msg.get("L", self.wheel_left)), 3)
                self.wheel_right = round(float(msg.get("R", self.wheel_right)), 3)

                if "odl" in msg:
                    self.odom_left_m = round(float(msg["odl"]) / 100.0, 2)
                if "odr" in msg:
                    self.odom_right_m = round(float(msg["odr"]) / 100.0, 2)

                if "pan" in msg:
                    self.pan_angle = round(float(msg["pan"]), 1)
                if "tilt" in msg:
                    self.tilt_angle = round(float(msg["tilt"]), 1)

                # IMU orientation: direct r/p/y if present, else compute from ax/ay/az & gz
                if "r" in msg and "p" in msg:
                    self.imu_roll = round(float(msg.get("r", 0.0)), 1)
                    self.imu_pitch = round(float(msg.get("p", 0.0)), 1)
                    if "y" in msg:
                        self.imu_yaw = round(float(msg.get("y", self.imu_yaw)), 1)
                elif "ax" in msg and "ay" in msg and "az" in msg:
                    ax = float(msg.get("ax", 0.0))
                    ay = float(msg.get("ay", 0.0))
                    az = float(msg.get("az", 8192.0)) or 1.0
                    self.imu_roll = round(math.degrees(math.atan2(ay, az)), 1)
                    self.imu_pitch = round(math.degrees(math.atan2(-ax, math.hypot(ay, az))), 1)

                if "gz" in msg:
                    self.imu_gx = round(float(msg.get("gx", 0.0)) / 16.4, 1)
                    self.imu_gy = round(float(msg.get("gy", 0.0)) / 16.4, 1)
                    self.imu_gz = round(float(msg.get("gz", 0.0)) / 16.4, 1)
                    if "y" not in msg and abs(self.imu_gz) > 0.35:
                        self.imu_yaw = round((self.imu_yaw + self.imu_gz * dt) % 360.0, 1)
            else:
                self._append_log("RX", msg)

    # --- SBC system metrics ---
    @staticmethod
    def _read_cpu_temp() -> float:
        thermal_file = Path("/sys/class/thermal/thermal_zone0/temp")
        if thermal_file.exists():
            try:
                return round(int(thermal_file.read_text().strip()) / 1000.0, 1)
            except Exception:
                pass
        try:
            out = subprocess.check_output(["vcgencmd", "measure_temp"], encoding="utf-8", timeout=1.5)
            val = out.replace("temp=", "").replace("'C", "").strip()
            return round(float(val), 1)
        except Exception:
            return 43.5

    @staticmethod
    def _read_ip(iface: str) -> Optional[str]:
        if netifaces is not None:
            try:
                addrs = netifaces.ifaddresses(iface).get(netifaces.AF_INET, [])
                if addrs and addrs[0].get("addr"):
                    return str(addrs[0]["addr"])
            except Exception:
                pass
        try:
            for name, snics in psutil.net_if_addrs().items():
                if name == iface:
                    for snic in snics:
                        if snic.family == socket.AF_INET:
                            return snic.address
        except Exception:
            pass
        return None

    @staticmethod
    def _read_local_fallback_ip() -> Optional[str]:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("10.255.255.255", 1))
                return s.getsockname()[0]
        except Exception:
            return "127.0.0.1"

    @staticmethod
    def _read_wifi_info(iface: str = "wlan0") -> tuple[int, str]:
        if os.name == "nt":
            return -52, "DEV"
        iwconfig_bin = "/sbin/iwconfig" if os.path.exists("/sbin/iwconfig") else "iwconfig"
        try:
            out = subprocess.check_output([iwconfig_bin, iface], encoding="utf-8", stderr=subprocess.DEVNULL, timeout=1.5)
            mode = "STA"
            if "Mode:Master" in out or "Mode:AP" in out:
                mode = "AP"
            m = re.search(r"Signal level=(-\d+)", out)
            rssi = int(m.group(1)) if m else -55
            return rssi, mode
        except Exception:
            return -58, "AP/LAN"

    @staticmethod
    def _folder_stats(folder: Path, suffixes: tuple[str, ...]) -> tuple[int, float]:
        count = 0
        total_bytes = 0
        if folder.exists():
            for f in folder.iterdir():
                if f.is_file() and f.suffix.lower() in suffixes and not f.name.startswith("."):
                    try:
                        sz = f.stat().st_size
                        if sz > 0:
                            count += 1
                            total_bytes += sz
                    except OSError:
                        pass
        return count, round(total_bytes / (1024 * 1024), 2)

    def refresh_storage_stats(self) -> None:
        p_cnt, p_mb = self._folder_stats(PHOTOS_DIR, (".jpg", ".jpeg", ".png"))
        v_cnt, v_mb = self._folder_stats(VIDEOS_DIR, (".mp4", ".webm"))
        with self._state_lock:
            self.photos_count = p_cnt
            self.photos_size_mb = p_mb
            self.videos_count = v_cnt
            self.videos_size_mb = v_mb

    def _system_metrics_loop(self) -> None:
        oled_tick = 0
        while True:
            try:
                cpu = round(psutil.cpu_percent(interval=1.0), 1)
                ram = round(psutil.virtual_memory().percent, 1)
                temp = self._read_cpu_temp()
                eth_ip = self._read_ip("eth0")
                wlan_ip = self._read_ip("wlan0") or self._read_local_fallback_ip()
                rssi, wmode = self._read_wifi_info("wlan0")
                self.refresh_storage_stats()

                with self._state_lock:
                    self.cpu_load = cpu
                    self.ram_usage = ram
                    self.cpu_temp = temp
                    self.eth0_ip = eth_ip
                    self.wlan_ip = wlan_ip
                    self.wifi_rssi = rssi
                    self.wifi_mode = wmode

                oled_tick += 1
                if self.hardware_connected and oled_tick >= 3:
                    oled_tick = 0
                    elapsed = int(time.time() - self._start_time)
                    hh, rem = divmod(elapsed, 3600)
                    mm, ss = divmod(rem, 60)
                    self.base_oled(0, f"E:{eth_ip}" if eth_ip else "E: Disconnected")
                    self.base_oled(1, f"W:{wlan_ip}" if wlan_ip else "W: No Wi-Fi")
                    self.base_oled(2, "UGV Web :5000")
                    self.base_oled(3, f"{wmode} {hh:02d}:{mm:02d}:{ss:02d} {rssi}dBm")
            except Exception:
                pass
            time.sleep(1.5)

    def get_battery_summary(self) -> Dict[str, Any]:
        v = self.base_voltage
        # 3S Li-Ion voltage curve (~9.6V empty .. 12.6V full)
        pct = int(max(0, min(100, round(((v - 9.6) / (12.6 - 9.6)) * 100))))
        if v < 9.9:
            level = "critical"
        elif v < 10.6:
            level = "low"
        else:
            level = "ok"
        return {"voltage": round(v, 2), "percent": pct, "level": level}

    def get_telemetry_snapshot(self) -> Dict[str, Any]:
        with self._state_lock:
            bat = self.get_battery_summary()
            return {
                "timestamp": round(time.time(), 3),
                "hardware_connected": self.hardware_connected,
                "hardware_mode": "hardware" if self.hardware_connected else "simulation",
                "serial_port": self.serial_port_name or "simulation",
                "battery": bat,
                "sbc": {
                    "cpu": self.cpu_load,
                    "ram": self.ram_usage,
                    "temp": self.cpu_temp,
                    "uptime_sec": int(time.time() - self._start_time),
                },
                "network": {
                    "rssi": self.wifi_rssi,
                    "wifi_mode": self.wifi_mode,
                    "wlan_ip": self.wlan_ip,
                    "eth0_ip": self.eth0_ip,
                },
                "motion": {
                    "speed_mode": self.speed_mode,
                    "cmd_left": self.cmd_left,
                    "cmd_right": self.cmd_right,
                    "wheel_left": self.wheel_left,
                    "wheel_right": self.wheel_right,
                    "odom_left_m": self.odom_left_m,
                    "odom_right_m": self.odom_right_m,
                },
                "gimbal": {
                    "pan": self.pan_angle,
                    "tilt": self.tilt_angle,
                },
                "imu": {
                    "roll": self.imu_roll,
                    "pitch": self.imu_pitch,
                    "yaw": self.imu_yaw,
                    "gx": self.imu_gx,
                    "gy": self.imu_gy,
                    "gz": self.imu_gz,
                },
                "lights": {
                    "base_on": self.base_light_status > 0,
                    "base_pwm": self.base_light_status,
                    "head_pwm": self.head_light_status,
                },
                "storage": {
                    "photos_count": self.photos_count,
                    "photos_size_mb": self.photos_size_mb,
                    "videos_count": self.videos_count,
                    "videos_size_mb": self.videos_size_mb,
                },
            }
