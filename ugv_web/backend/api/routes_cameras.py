"""REST API routes for Top, Bottom, and Thermal cameras, raw thermal matrix, & CV/AI settings."""
from flask import Blueprint, Response, jsonify, request
from services.container import registry
from services.thermal_wifi_client import THERMAL_H, THERMAL_W

cameras_bp = Blueprint("cameras_api", __name__, url_prefix="/api/cameras")


@cameras_bp.get("/status")
def get_cameras_status():
    status = registry.cameras.get_status()
    status["ai"] = registry.detections.get_status()
    return jsonify(status)


@cameras_bp.get("/thermal/raw")
def get_thermal_raw():
    """
    Exposes the latest 80x62 radiometric matrix (°C) to the Offboard PC AI Worker.
    - ?format=f32 : binary little-endian float32 (19840 bytes) with X-Thermal-* headers (204 if disconnected)
    - default     : JSON object with connected flag, min/center/max temps, and flat float matrix
    """
    ok, ts, temps, raw_b, mat_list = registry.cameras.thermal.get_raw_snapshot()
    if request.args.get("format") == "f32":
        if not ok or raw_b is None:
            return Response(b"", status=204, headers={"Cache-Control": "no-store", "X-Thermal-Connected": "0"})
        return Response(
            raw_b,
            mimetype="application/octet-stream",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "X-Thermal-Connected": "1",
                "X-Thermal-Width": str(THERMAL_W),
                "X-Thermal-Height": str(THERMAL_H),
                "X-Thermal-Timestamp": f"{ts:.3f}",
                "X-Thermal-Min": "" if temps["min"] is None else str(temps["min"]),
                "X-Thermal-Center": "" if temps["center"] is None else str(temps["center"]),
                "X-Thermal-Max": "" if temps["max"] is None else str(temps["max"]),
            },
        )

    return jsonify({
        "ok": ok,
        "connected": ok,
        "width": THERMAL_W,
        "height": THERMAL_H,
        "timestamp": ts,
        "temps": temps,
        "matrix": mat_list,
    })


@cameras_bp.post("/thermal/pump")
def control_thermal_pump():
    """Forwards PWM duty cycle (0..100%) to the ESP32-S3 water pump driver (blocked during E-Stop)."""
    if registry.estop.get_status().get("estop_active"):
        registry.cameras.thermal.emergency_stop_pump()
        return jsonify({"ok": False, "message": "משאבה חסומה בזמן עצירת חירום (E-Stop)."}), 409
    payload = request.get_json(silent=True) or {}
    pwm = int(payload.get("pwm", 0))
    sent = registry.cameras.thermal.send_pump_pwm(pwm)
    return jsonify({
        "ok": sent,
        "pwm": max(0, min(100, pwm)),
        "message": "פקודת משאבה נשלחה." if sent else "בקר המצלמה הטרמית/המשאבה אינו מחובר כרגע.",
    }), (200 if sent else 503)


@cameras_bp.get("/<cam_id>/stream")
def stream_camera(cam_id: str):
    if cam_id not in ("top", "bottom", "thermal"):
        return jsonify({"ok": False, "message": "מצלמה לא מוכרת."}), 404

    if cam_id == "thermal" and not registry.cameras.thermal.connected:
        return jsonify({
            "ok": False,
            "message": "המצלמה הטרמית אינה מחוברת כרגע (מוכן לחיבור ב-TCP :3333).",
        }), 503
    if cam_id == "top" and not registry.cameras.top_connected:
        return jsonify({"ok": False, "message": "המצלמה העליונה אינה זמינה כרגע."}), 503
    if cam_id == "bottom" and not registry.cameras.bottom_connected:
        return jsonify({"ok": False, "message": "המצלמה התחתונה אינה מחוברת כרגע."}), 503

    low_quality = request.args.get("quality", "normal") == "low"
    return Response(
        registry.cameras.stream_camera(cam_id, low_quality=low_quality),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@cameras_bp.post("/<cam_id>/reconnect")
def reconnect_camera(cam_id: str):
    try:
        res = registry.cameras.reconnect_camera(cam_id)
        return jsonify(res), (200 if res["ok"] else 503)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 409


@cameras_bp.post("/capture")
def capture_photo():
    payload = request.get_json(silent=True) or {}
    cam_id = str(payload.get("camera", "top"))
    try:
        result = registry.cameras.capture_photo(cam_id)
        return jsonify(result)
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@cameras_bp.post("/record")
def toggle_recording():
    payload = request.get_json(silent=True) or {}
    action = payload.get("action")
    start = bool(payload.get("start")) if action is None else (action == "start")
    try:
        status = registry.cameras.set_recording(start)
        return jsonify({"ok": True, "status": status})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@cameras_bp.post("/settings")
def update_camera_settings():
    payload = request.get_json(silent=True) or {}
    try:
        if "zoom" in payload:
            registry.cameras.set_zoom(int(payload["zoom"]))
        if "cv_mode" in payload:
            registry.cameras.set_cv_mode(str(payload["cv_mode"]))
        if "detection_reaction" in payload:
            registry.cameras.set_detection_reaction(str(payload["detection_reaction"]))
        if "motion_lock" in payload:
            registry.cameras.set_motion_lock(bool(payload["motion_lock"]))
        if "head_light" in payload:
            registry.cameras.set_head_light(str(payload["head_light"]))
        if "ai_camera" in payload:
            registry.detections.set_ai_camera(str(payload["ai_camera"]))
        status = registry.cameras.get_status()
        status["ai"] = registry.detections.get_status()
        return jsonify({"ok": True, "status": status})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
