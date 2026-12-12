"""REST API routes for System Diagnostics, Servo Calibration, JSON/CLI Terminal & config.yaml."""
from flask import Blueprint, jsonify, request

from config import config_manager
from services.container import registry

system_bp = Blueprint("system_api", __name__, url_prefix="/api/system")


@system_bp.get("/status")
def get_system_status():
    return jsonify({
        "telemetry": registry.rpi.get_telemetry_snapshot(),
        "estop": registry.estop.get_status(),
        "cameras": registry.cameras.get_status(),
        "autonomy": registry.autonomy.get_status(),
        "audio": registry.audio.get_status(),
        "serial_log": list(registry.rpi.serial_log),
    })


@system_bp.post("/ros/start")
def start_ros():
    """Runs ugv_cont/start_ros.sh (restarts the ROS container). Progress: GET /api/system/ros/status."""
    res = registry.ros_launcher.start()
    return jsonify(res), (200 if res.get("ok") else 409)


@system_bp.get("/ros/status")
def ros_launch_status():
    return jsonify(registry.ros_launcher.get_status())


@system_bp.post("/serial/reconnect")
def reconnect_serial():
    connected = registry.rpi.reconnect_serial()
    return jsonify({
        "ok": connected,
        "hardware_connected": connected,
        "message": "החיבור הסריאלי לבקר הרובוט חודש בהצלחה." if connected else "לא זוהה פורט סריאלי פעיל — המערכת במצב סימולציה.",
    })


@system_bp.post("/servo")
def servo_action():
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action", ""))
    try:
        msg = registry.rpi.servo_maintenance(action)
        return jsonify({"ok": True, "message": msg})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@system_bp.post("/command")
def run_terminal_command():
    payload = request.get_json(silent=True) or {}
    cmd_text = str(payload.get("command", ""))
    try:
        res = registry.rpi.execute_terminal_command(
            cmd_text,
            audio_service=registry.audio,
            camera_mgr=registry.cameras,
        )
        return jsonify({**res, "serial_log": list(registry.rpi.serial_log)})
    except Exception as exc:
        return jsonify({
            "ok": False,
            "message": str(exc),
            "serial_log": list(registry.rpi.serial_log),
        }), 400


@system_bp.get("/config")
def get_config():
    return jsonify({
        "parsed": config_manager.data,
        "raw": config_manager.read_raw(),
    })


@system_bp.put("/config")
def save_config():
    payload = request.get_json(silent=True) or {}
    try:
        if "raw" in payload:
            saved = config_manager.save_raw(str(payload["raw"]))
        elif "updates" in payload and isinstance(payload["updates"], dict):
            saved = config_manager.update_section(payload["updates"])
        else:
            return jsonify({"ok": False, "message": "לא נשלח תוכן תצורה לעדכון."}), 400
        return jsonify({
            "ok": True,
            "message": "קובץ התצורה config.yaml נשמר בהצלחה.",
            "parsed": saved,
            "raw": config_manager.read_raw(),
        })
    except Exception as exc:
        return jsonify({"ok": False, "message": f"שגיאה בשמירת התצורה: {exc}"}), 400
