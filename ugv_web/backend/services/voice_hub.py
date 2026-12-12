"""
VoiceHub: server side of the English voice assistant (spec: ugv_ai_worker/VOICE_COMMANDS.md).

The PC AI worker does speech-to-text, picks ONE tool with a small LLM and synthesizes the spoken
reply. Every tool is executed HERE, on the robot, so all safety checks (E-Stop, mapping mode)
live in one place and the worker never drives the robot directly.

Also keeps the voice settings (enabled / mute robot speaker / mute operator browser), persisted to
backend/.cache/voice_settings.json so they survive restarts and apply to every connected client.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

SETTINGS_PATH = Path(__file__).resolve().parent.parent / ".cache" / "voice_settings.json"
DEFAULT_SETTINGS = {"enabled": False, "mute_robot": False, "mute_browser": False}
WORKER_STATES = ("off", "loading", "ready", "listening", "thinking", "speaking", "error")

GIMBAL_STEP_DEG = {"small": 10.0, "normal": 20.0, "large": 45.0}
# Same signs as the web joystick: right = +pan, up = +tilt
GIMBAL_DIRECTIONS = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "up": (0.0, 1.0), "down": (0.0, -1.0)}

ESTOP_ACTIVE_SAY = "Emergency stop is active. Clear it in the web UI first."
COCO_PLURALS = {"person": "people", "cat": "cats", "dog": "dogs"}


def _number_words(n: int) -> str:
    words = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
    return words[n] if 0 <= n < len(words) else str(n)


class VoiceHub:
    def __init__(self, registry: Any) -> None:
        self._registry = registry
        self._lock = threading.RLock()
        self.settings: Dict[str, bool] = dict(DEFAULT_SETTINGS)
        self._load_settings()
        self.worker_state = "off"
        self.worker_detail = ""
        self.last_transcript = ""
        self.last_reply = ""
        self.last_ts = 0.0

    # ------------------------------------------------------------------ settings & state
    def _load_settings(self) -> None:
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            for k in DEFAULT_SETTINGS:
                if isinstance(data.get(k), bool):
                    self.settings[k] = data[k]
        except Exception:
            pass

    def _save_settings(self) -> None:
        try:
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_PATH.write_text(json.dumps(self.settings), encoding="utf-8")
        except Exception:
            pass

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for k in DEFAULT_SETTINGS:
                if k in patch:
                    self.settings[k] = bool(patch[k])
            self._save_settings()
        return self.get_status()

    def set_worker_state(self, state: str, detail: str = "", transcript: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self.worker_state = state if state in WORKER_STATES else "error"
            self.worker_detail = str(detail or "")[:200]
            if transcript:
                self.last_transcript = str(transcript)[:300]
                self.last_ts = time.time()
        return self.get_status()

    def worker_disconnected(self) -> None:
        with self._lock:
            self.worker_state = "off"
            self.worker_detail = ""

    def record_reply(self, text: str, transcript: str = "") -> None:
        with self._lock:
            self.last_reply = str(text or "")[:300]
            if transcript:
                self.last_transcript = str(transcript)[:300]
            self.last_ts = time.time()

    def get_status(self) -> Dict[str, Any]:
        worker_connected = self._registry.detections.get_status().get("worker_connected", False)
        with self._lock:
            return {
                **self.settings,
                "worker_connected": bool(worker_connected),
                "state": self.worker_state if worker_connected else "off",
                "detail": self.worker_detail,
                "last_transcript": self.last_transcript,
                "last_reply": self.last_reply,
                "last_ts": self.last_ts,
                "drive": self._registry.voice_drive.status(),
            }

    # ------------------------------------------------------------------ command execution
    def execute(self, tool: str, args: Optional[Dict[str, Any]], emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        """Runs one tool chosen by the worker. Returns {ok, say}; `say` is the English reply to speak."""
        a = args if isinstance(args, dict) else {}
        handler = getattr(self, f"_tool_{tool}", None)
        if tool.startswith("_") or handler is None:
            return {"ok": False, "say": "Sorry, I can't do that yet."}
        try:
            return handler(a, emit)
        except Exception as exc:  # never let a voice command crash the hub
            return {"ok": False, "say": "Sorry, that command failed.", "error": str(exc)}

    @property
    def _estop_active(self) -> bool:
        return bool(getattr(self._registry.estop, "estop_active", False))

    def _tool_stop(self, _a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        reg = self._registry
        reg.voice_drive.cancel(stop_motors=True)
        reg.rpi.send_immediate_stop()
        try:
            reg.autonomy.action({"action": "cancel", "reason": "Voice: stop"})
        except Exception:
            pass  # ROS offline: the motors are already stopped
        return {"ok": True, "say": "Stopped."}

    def _tool_emergency_stop(self, _a: Dict[str, Any], emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        status = self._registry.estop.trigger_estop("עצירת חירום בפקודה קולית (Voice E-Stop)")
        emit("estop_state", status)
        return {"ok": True, "say": "Emergency stop engaged."}

    def _tool_start_exploration(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        if self._estop_active:
            return {"ok": False, "say": ESTOP_ACTIVE_SAY}
        st = self._registry.autonomy.get_status()
        if not st.get("connected"):
            return {"ok": False, "say": "The mapping system is not running on the robot."}
        if st.get("map_mode") != "mapping":
            return {"ok": False, "say": "I need a new map first. Start new mapping in the web UI."}
        try:
            minutes = int(round(float(a.get("minutes", 5))))
        except (TypeError, ValueError):
            minutes = 5
        minutes = max(1, min(120, minutes))
        self._registry.voice_drive.cancel(stop_motors=True)
        res, _code = self._registry.autonomy.action({
            "action": "explore", "max_minutes": minutes, "return_home": True, "auto_save": True, "name": "",
        })
        if not res.get("ok"):
            return {"ok": False, "say": "I couldn't start exploring.", "error": res.get("message")}
        unit = "minute" if minutes == 1 else "minutes"
        return {"ok": True, "say": f"Starting exploration for {minutes} {unit}."}

    def _tool_go_home(self, _a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        if self._estop_active:
            return {"ok": False, "say": ESTOP_ACTIVE_SAY}
        if not self._registry.autonomy.get_status().get("connected"):
            return {"ok": False, "say": "The navigation system is not running on the robot."}
        self._registry.voice_drive.cancel(stop_motors=True)
        res, _code = self._registry.autonomy.action({"action": "goto", "x": 0.0, "y": 0.0, "yaw": 0.0})
        if not res.get("ok"):
            return {"ok": False, "say": "I couldn't start driving home.", "error": res.get("message")}
        return {"ok": True, "say": "Heading back to the start point."}

    # ---- driving by voice (services/voice_drive.py does the motion and the obstacle checks)
    def _yield_autonomy(self) -> None:
        """Voice driving replaces a running Nav2 goal / exploration / patrol."""
        st = self._registry.autonomy.remote() or {}
        if (st.get("nav") or {}).get("state") in ("starting", "navigating"):
            try:
                self._registry.autonomy.action({"action": "cancel", "reason": "Voice driving"})
            except Exception:
                pass

    def _tool_drive(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        if self._estop_active:
            return {"ok": False, "say": ESTOP_ACTIVE_SAY}
        direction = "backward" if str(a.get("direction", "")).lower() == "backward" else "forward"
        speed = str(a.get("speed") or "").lower() or None
        try:
            meters = float(a["meters"]) if a.get("meters") not in (None, "") else None
        except (TypeError, ValueError):
            meters = None
        if meters is not None:
            meters = max(0.1, min(5.0, meters))
        self._yield_autonomy()
        return self._registry.voice_drive.drive(direction, speed, meters)

    def _tool_turn(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        if self._estop_active:
            return {"ok": False, "say": ESTOP_ACTIVE_SAY}
        direction = "right" if str(a.get("direction", "")).lower() == "right" else "left"
        try:
            degrees = float(a.get("degrees", 90))
        except (TypeError, ValueError):
            degrees = 90.0
        self._yield_autonomy()
        return self._registry.voice_drive.turn(direction, degrees)

    def _tool_change_speed(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        return self._registry.voice_drive.change_speed(str(a.get("change", "faster")).lower())

    def _tool_set_lights(self, a: Dict[str, Any], emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        target = str(a.get("target", "both")).lower()
        if target not in ("base", "head", "both"):
            target = "both"
        on = str(a.get("state", "on")).lower() != "off"
        reg = self._registry
        # Base first: lights_ctrl re-sends the cached head PWM, which may be stale when the
        # camera stack drives the head light, so the head command must be the last one sent.
        if target in ("base", "both"):
            reg.rpi.lights_ctrl(255 if on else 0, reg.rpi.head_light_status)
        if target in ("head", "both"):
            reg.cameras.set_head_light("on" if on else "off")
        emit("lights_changed", {})
        name = {"base": "Base lights", "head": "Head light", "both": "Lights"}[target]
        return {"ok": True, "say": f"{name} {'on' if on else 'off'}."}

    def _tool_take_photo(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        cam = str(a.get("camera", "top")).lower()
        cam = cam if cam in ("top", "bottom") else "top"
        try:
            self._registry.cameras.capture_photo(cam)
        except Exception as exc:
            return {"ok": False, "say": f"I couldn't take a photo with the {cam} camera.", "error": str(exc)}
        return {"ok": True, "say": "Photo saved."}

    def _tool_move_camera(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        direction = str(a.get("direction", "")).lower()
        rpi = self._registry.rpi
        if direction == "center":
            rpi.center_gimbal()
            return {"ok": True, "say": "Camera centered."}
        if direction not in GIMBAL_DIRECTIONS:
            return {"ok": False, "say": "Which way should I look?"}
        step = GIMBAL_STEP_DEG.get(str(a.get("amount", "normal")).lower(), GIMBAL_STEP_DEG["normal"])
        sx, sy = GIMBAL_DIRECTIONS[direction]
        rpi.nudge_gimbal(sx * step, sy * step)
        return {"ok": True, "say": f"Looking {direction}."}

    def _tool_get_status(self, a: Dict[str, Any], _emit: Callable[[str, Any], None]) -> Dict[str, Any]:
        topic = str(a.get("topic", "battery")).lower()
        reg = self._registry
        if topic == "detections":
            det = reg.detections.get_status()
            if det.get("ai_camera", "off") == "off" or not det.get("worker_connected"):
                return {"ok": True, "say": "AI detection is off. Turn it on in the web UI."}
            dets = reg.detections.get_latest_detections().get("detections", [])
            counts: Dict[str, int] = {}
            for d in dets:
                cls = str(d.get("class") or "object")
                counts[cls] = counts.get(cls, 0) + 1
            if not counts:
                return {"ok": True, "say": "I don't see any people or animals right now."}
            parts = [f"{_number_words(n)} {cls if n == 1 else COCO_PLURALS.get(cls, cls + 's')}"
                     for cls, n in counts.items()]
            listing = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
            return {"ok": True, "say": f"I see {listing}."}
        if topic == "activity":
            return {"ok": True, "say": self._describe_activity()}
        bat = reg.rpi.get_battery_summary()
        say = f"Battery at {bat['voltage']:.1f} volts, about {bat['percent']} percent."
        if bat.get("level") in ("low", "critical"):
            say += " The battery is low."
        return {"ok": True, "say": say}

    def _describe_activity(self) -> str:
        if self._estop_active:
            return "I'm stopped. The emergency stop is active."
        driving = self._registry.voice_drive.describe()
        if driving:
            return driving
        st = self._registry.autonomy.get_status()
        if not st.get("connected"):
            return "I'm in manual mode. The mapping system is not running."
        nav = st.get("nav") or {}
        if nav.get("state") in ("starting", "navigating"):
            if nav.get("exploring"):
                deadline = (st.get("explore") or {}).get("deadline")
                if deadline:
                    left = max(0, round((float(deadline) - time.time()) / 60))
                    return f"I'm exploring. About {left} minutes left."
                return "I'm exploring."
            if nav.get("patrol"):
                return "I'm patrolling between waypoints."
            return "I'm driving to a goal."
        mode = st.get("map_mode")
        if mode == "mapping":
            return "I'm mapping, waiting for commands."
        if mode == "localization":
            return f"I'm on the saved map {st.get('active_map') or ''}, waiting for commands."
        return "I'm idle, waiting for commands."
