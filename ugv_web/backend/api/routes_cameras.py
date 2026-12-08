"""REST API routes for Top, Bottom, and future Thermal cameras & CV settings."""
from flask import Blueprint, Response, jsonify, request
from services.container import registry

cameras_bp = Blueprint("cameras_api", __name__, url_prefix="/api/cameras")


@cameras_bp.get("/status")
def get_cameras_status():
    return jsonify(registry.cameras.get_status())


@cameras_bp.get("/<cam_id>/stream")
def stream_camera(cam_id: str):
    if cam_id == "thermal":
        return jsonify({
            "ok": False,
            "message": "המצלמה הטרמית אינה מחוברת בגרסה זו (מוכן לחיבור עתידי).",
        }), 404
    if cam_id not in ("top", "bottom"):
        return jsonify({"ok": False, "message": "מצלמה לא מוכרת."}), 404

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
        return jsonify({"ok": True, "status": registry.cameras.get_status()})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
