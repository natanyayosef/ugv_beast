"""REST API routes for future Map, LiDAR & Autonomous Mode (unconnected standby)."""
from flask import Blueprint, jsonify
from services.container import registry

autonomy_bp = Blueprint("autonomy_api", __name__, url_prefix="/api/autonomy")


@autonomy_bp.get("/status")
def get_autonomy_status():
    return jsonify(registry.autonomy.get_status())


@autonomy_bp.get("/maps")
def get_saved_maps():
    return jsonify({"maps": registry.autonomy.get_maps(), "future_placeholder": True})


@autonomy_bp.post("/action")
def autonomy_action():
    return jsonify({
        "ok": False,
        "future_placeholder": True,
        "message": "מצב אוטונומי ומיפוי ROS2 אינם מחוברים בגרסה זו. נהיגה ידנית זמינה כרגיל.",
    }), 200
