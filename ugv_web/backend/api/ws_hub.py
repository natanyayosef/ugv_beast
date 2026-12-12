"""
Unified Socket.IO real-time hub for low-latency driving, gimbal, E-Stop, 4Hz telemetry,
and Offboard AI DetectionHub synchronization.
"""
import threading
import time
from typing import Any, Dict

from flask import request
from flask_socketio import SocketIO, emit

from services.container import registry
from services.detection_hub import empty_detections_payload

_telemetry_task_started = False


def register_ws_handlers(socketio: SocketIO) -> None:
    global _telemetry_task_started

    def _on_safety_event(evt: Dict[str, Any]) -> None:
        socketio.emit("safety_event", evt)

    registry.estop.add_listener(_on_safety_event)

    def _build_cameras_with_ai() -> Dict[str, Any]:
        cam_status = registry.cameras.get_status()
        cam_status["ai"] = registry.detections.get_status()
        return cam_status

    def _build_ai_status_packet() -> Dict[str, Any]:
        ai_st = registry.detections.get_status()
        ai_st["zoom"] = registry.cameras.zoom
        ai_st["thermal_connected"] = registry.cameras.thermal.connected
        return ai_st

    def _build_full_snapshot() -> Dict[str, Any]:
        return {
            "telemetry": registry.rpi.get_telemetry_snapshot(),
            "estop": registry.estop.get_status(),
            "cameras": _build_cameras_with_ai(),
            "ai": _build_ai_status_packet(),
            "thermal": {
                "connected": registry.cameras.thermal.connected,
                "temps": registry.cameras.thermal.get_temps(),
            },
            "autonomy": registry.autonomy.get_status(),
            "audio": registry.audio.get_status(),
            "sounds": registry.sounds.get_status(),
            "ros": registry.ros.get_status(),
            "voice": registry.voice.get_status(),
        }

    voice_status_lock = threading.Lock()

    def _broadcast_voice_status() -> Dict[str, Any]:
        """Reads and sends voice_status in one step. Handlers run in parallel threads: a status read early
        and sent late (e.g. 'speaking' after the worker already reported 'ready') would stick in the UI."""
        with voice_status_lock:
            status = registry.voice.get_status()
            socketio.emit("voice_status", status)
        return status

    def _deliver_voice_reply(text: str, transcript: str, wav_b64: str, skip_sender: bool = False) -> None:
        """Plays a spoken reply on the robot (unless muted) and sends it to the browsers (sound unless muted)."""
        registry.voice.record_reply(text, transcript)
        settings = registry.voice.get_status()
        if not settings["mute_robot"]:
            wav = b""
            if wav_b64:
                import base64
                try:
                    wav = base64.b64decode(wav_b64)
                except Exception:
                    wav = b""
            registry.audio.play_wav_bytes(wav, fallback_text=text)
        reply: Dict[str, Any] = {"text": text, "transcript": transcript, "ts": time.time()}
        if not settings["mute_browser"] and wav_b64:
            reply["wav_b64"] = wav_b64
        if skip_sender:
            socketio.emit("voice_reply", reply, include_self=False)
        else:
            socketio.emit("voice_reply", reply)
        _broadcast_voice_status()  # fresh read: the worker's 'ready' may have arrived while the reply played

    def _voice_announce(text: str) -> None:
        """A sentence the robot says by itself (e.g. it stopped for an obstacle while driving by voice).
        The PC worker speaks it with the Piper voice when its models are loaded, else espeak on the robot."""
        status = registry.voice.get_status()
        if status["enabled"] and status["state"] in ("ready", "listening", "thinking", "speaking"):
            socketio.emit("voice_say", {"text": text})
        else:
            _deliver_voice_reply(text, "", "")

    registry.voice_drive.set_callbacks(_voice_announce, _broadcast_voice_status)

    def _telemetry_broadcast_loop() -> None:
        tick = 0
        while True:
            socketio.sleep(0.25)
            tick += 1
            try:
                payload = {
                    "telemetry": registry.rpi.get_telemetry_snapshot(),
                    "estop": registry.estop.get_status(),
                    "cameras": _build_cameras_with_ai(),
                    "ai": _build_ai_status_packet(),
                    "thermal": {
                        "connected": registry.cameras.thermal.connected,
                        "temps": registry.cameras.thermal.get_temps(),
                    },
                    "ros": registry.ros.get_status(),
                    "sounds": registry.sounds.get_status(),
                }
                if tick % 2 == 0:  # mapping / navigation state + lidar radar at 2 Hz
                    payload["autonomy"] = registry.autonomy.get_status()
                socketio.emit("telemetry", payload)
            except Exception:
                pass

    @socketio.on("connect")
    def handle_connect():
        global _telemetry_task_started
        if not _telemetry_task_started:
            _telemetry_task_started = True
            socketio.start_background_task(_telemetry_broadcast_loop)
        emit("snapshot", _build_full_snapshot())
        emit("ai_status", _build_ai_status_packet())

    @socketio.on("disconnect")
    def handle_disconnect():
        sid = getattr(request, "sid", "")
        registry.estop.handle_client_disconnect(sid)
        # Same rule as manual driving: a lost client stops the robot (the PC worker hears "stop")
        registry.voice_drive.cancel(stop_motors=True, say="Connection lost, so I stopped.")
        if registry.detections.handle_disconnect(sid):
            registry.voice.worker_disconnected()
            socketio.emit("ai_status", _build_ai_status_packet())
            socketio.emit("ai_detections", empty_detections_payload(registry.detections.ai_camera))
            socketio.emit("cameras_updated", _build_cameras_with_ai())
            _broadcast_voice_status()

    @socketio.on("drive")
    def handle_drive(payload: Any):
        data = payload if isinstance(payload, dict) else {}
        sid = getattr(request, "sid", "")
        registry.voice_drive.cancel(stop_motors=False)  # the operator's joystick / keys always win

        if "speed_mode" in data:
            registry.rpi.set_speed_mode(str(data["speed_mode"]))

        if "left" in data and "right" in data:
            left = float(data.get("left", 0.0))
            right = float(data.get("right", 0.0))
            nonzero = abs(left) > 0.005 or abs(right) > 0.005
            if not registry.estop.record_drive_command(sid, nonzero):
                return
            if not nonzero:
                registry.rpi.send_immediate_stop()
            else:
                registry.rpi.drive_wheels(left, right)
            return

        vx = float(data.get("vx", 0.0))
        omega = float(data.get("omega", 0.0))
        nonzero = abs(vx) > 0.02 or abs(omega) > 0.02
        if not registry.estop.record_drive_command(sid, nonzero):
            return
        if not nonzero:
            registry.rpi.send_immediate_stop()
        else:
            registry.rpi.drive_joystick(vx, omega)

    @socketio.on("stop")
    def handle_stop(_payload: Any = None):
        sid = getattr(request, "sid", "")
        registry.voice_drive.cancel(stop_motors=False)
        registry.estop.record_drive_command(sid, False)
        registry.rpi.send_immediate_stop()

    @socketio.on("estop")
    def handle_estop(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        reason = str(data.get("reason", "עצירת חירום יזומה ע\"י המפעיל (E-Stop)"))
        status = registry.estop.trigger_estop(reason)
        socketio.emit("estop_state", status)

    @socketio.on("estop_clear")
    def handle_estop_clear(_payload: Any = None):
        status = registry.estop.clear_estop()
        socketio.emit("estop_state", status)

    @socketio.on("speed_mode")
    def handle_speed_mode(payload: Any):
        data = payload if isinstance(payload, dict) else {}
        mode = registry.rpi.set_speed_mode(str(data.get("mode", "normal")))
        socketio.emit("speed_mode_updated", {"speed_mode": mode})

    @socketio.on("gimbal")
    def handle_gimbal(payload: Any):
        data = payload if isinstance(payload, dict) else {}
        action = data.get("action")
        if action == "center":
            registry.rpi.center_gimbal()
        elif "dpan" in data or "dtilt" in data:
            registry.rpi.nudge_gimbal(float(data.get("dpan", 0.0)), float(data.get("dtilt", 0.0)))
        elif "pan" in data or "tilt" in data:
            registry.rpi.gimbal_ctrl(
                float(data.get("pan", registry.rpi.pan_angle)),
                float(data.get("tilt", registry.rpi.tilt_angle)),
                speed=int(data.get("speed", 0)),
                acc=int(data.get("acc", 128)),
            )

    @socketio.on("horn")
    def handle_horn(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        socketio.emit("sounds", registry.sounds.set_horn(bool(data.get("on", False))))

    @socketio.on("reverse_beep")
    def handle_reverse_beep(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        socketio.emit("sounds", registry.sounds.set_reverse_beep(bool(data.get("enabled", True))))

    @socketio.on("lights")
    def handle_lights(payload: Any):
        data = payload if isinstance(payload, dict) else {}
        if "base_pwm" in data:
            registry.rpi.lights_ctrl(int(data["base_pwm"]), registry.rpi.head_light_status)
        elif "base_on" in data:
            pwm = 255 if bool(data["base_on"]) else 0
            registry.rpi.lights_ctrl(pwm, registry.rpi.head_light_status)
        if "head_light" in data:
            registry.cameras.set_head_light(str(data["head_light"]))
        socketio.emit("snapshot", _build_full_snapshot())

    @socketio.on("camera_settings")
    def handle_camera_settings(payload: Any):
        data = payload if isinstance(payload, dict) else {}
        try:
            if "zoom" in data:
                registry.cameras.set_zoom(int(data["zoom"]))
            if "cv_mode" in data:
                registry.cameras.set_cv_mode(str(data["cv_mode"]))
            if "detection_reaction" in data:
                registry.cameras.set_detection_reaction(str(data["detection_reaction"]))
            if "motion_lock" in data:
                registry.cameras.set_motion_lock(bool(data["motion_lock"]))
            if "head_light" in data:
                registry.cameras.set_head_light(str(data["head_light"]))
            if "ai_camera" in data:
                cam = registry.detections.set_ai_camera(str(data["ai_camera"]))
                socketio.emit("ai_detections", empty_detections_payload(cam))
            socketio.emit("ai_status", _build_ai_status_packet())
            socketio.emit("cameras_updated", _build_cameras_with_ai())
        except Exception as exc:
            emit("error_notice", {"message": str(exc), "ts": time.time()})

    # ------------------------------------------------------------------
    # Offboard AI DetectionHub Socket.IO events
    # ------------------------------------------------------------------
    @socketio.on("ai_camera_select")
    def handle_ai_camera_select(payload: Any):
        data = payload if isinstance(payload, dict) else {}
        try:
            cam = registry.detections.set_ai_camera(str(data.get("ai_camera", data.get("camera", "off"))))
            ai_pkt = _build_ai_status_packet()
            socketio.emit("ai_status", ai_pkt)
            socketio.emit("ai_detections", empty_detections_payload(cam))
            socketio.emit("cameras_updated", _build_cameras_with_ai())
            return {"ok": True, "ai": ai_pkt}
        except Exception as exc:
            emit("error_notice", {"message": str(exc), "ts": time.time()})
            return {"ok": False, "message": str(exc)}

    @socketio.on("ai_worker_register")
    def handle_ai_worker_register(payload: Any = None):
        sid = getattr(request, "sid", "")
        meta = payload if isinstance(payload, dict) else {}
        registry.detections.register_worker(sid, meta)
        ai_pkt = _build_ai_status_packet()
        socketio.emit("ai_status", ai_pkt)
        socketio.emit("cameras_updated", _build_cameras_with_ai())
        _broadcast_voice_status()
        return ai_pkt

    @socketio.on("ai_worker_state")
    def handle_ai_worker_state(payload: Any = None):
        sid = getattr(request, "sid", "")
        data = payload if isinstance(payload, dict) else {}
        registry.detections.update_worker_state(
            sid,
            str(data.get("state") or "standby"),
            device=data.get("device"),
        )
        ai_pkt = _build_ai_status_packet()
        socketio.emit("ai_status", ai_pkt)
        return ai_pkt

    # ------------------------------------------------------------------
    # English voice assistant (spec: ugv_ai_worker/VOICE_COMMANDS.md)
    # ------------------------------------------------------------------
    def _voice_emit(event: str, payload: Any) -> None:
        if event == "lights_changed":
            socketio.emit("snapshot", _build_full_snapshot())
        else:
            socketio.emit(event, payload)

    @socketio.on("voice_settings_set")
    def handle_voice_settings_set(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        registry.voice.update_settings(data)
        if not registry.voice.settings["enabled"]:
            registry.voice_drive.cancel(stop_motors=True)  # nobody could say "stop" any more
        return _broadcast_voice_status()

    @socketio.on("voice_listen")
    def handle_voice_listen(_payload: Any = None):
        status = registry.voice.get_status()
        if not status["enabled"]:
            return {"ok": False, "message": "המצב הקולי כבוי"}
        if not status["worker_connected"]:
            return {"ok": False, "message": "שירות ה-AI במחשב אינו מחובר"}
        if status["state"] != "ready":
            return {"ok": False, "message": "השירות הקולי עדיין לא מוכן"}
        socketio.emit("voice_listen", {"ts": time.time()})
        return {"ok": True}

    @socketio.on("voice_state")
    def handle_voice_state(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        registry.voice.set_worker_state(
            str(data.get("state") or "error"), str(data.get("detail") or ""), data.get("transcript")
        )
        return _broadcast_voice_status()

    @socketio.on("voice_command")
    def handle_voice_command(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        result = registry.voice.execute(str(data.get("tool") or ""), data.get("args"), _voice_emit)
        print(f"[UGV Voice] '{data.get('transcript', '')}' -> {data.get('tool')} {data.get('args')} -> {result}")
        return result

    @socketio.on("voice_reply_push")
    def handle_voice_reply_push(payload: Any = None):
        data = payload if isinstance(payload, dict) else {}
        text = str(data.get("text") or "")[:300]
        transcript = str(data.get("transcript") or "")[:300]
        wav_b64 = data.get("wav_b64") if isinstance(data.get("wav_b64"), str) else ""
        _deliver_voice_reply(text, transcript, wav_b64, skip_sender=True)
        return {"ok": True}

    @socketio.on("ai_detections_push")
    def handle_ai_detections_push(payload: Any):
        sid = getattr(request, "sid", "")
        clean = registry.detections.ingest_detections(sid, payload)
        if clean is not None:
            socketio.emit("ai_detections", clean, include_self=False)
