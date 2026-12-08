"""REST API for mapping, the 3D model, saved maps and autonomous navigation (proxied to ugv_autonomy_node)."""
from flask import Blueprint, Response, jsonify, request

from services.container import registry

autonomy_bp = Blueprint("autonomy_api", __name__, url_prefix="/api/autonomy")


def _image(path: str, params: dict, mimetype: str, timeout: float = 6.0):
    code, headers, body = registry.autonomy.fetch_image(path, params, timeout=timeout)
    if code != 200 or not body:
        return jsonify({"ok": False, "message": "התמונה אינה זמינה כרגע"}), (code if code >= 400 else 404)
    resp = Response(body, mimetype=mimetype)
    resp.headers["Cache-Control"] = "no-store"
    meta = headers.get("X-Map-Meta") or headers.get("x-map-meta")
    if meta:
        resp.headers["X-Map-Meta"] = meta
        resp.headers["Access-Control-Expose-Headers"] = "X-Map-Meta"
    return resp


@autonomy_bp.get("/status")
def get_autonomy_status():
    return jsonify(registry.autonomy.get_status())


@autonomy_bp.get("/maps")
def get_saved_maps():
    return jsonify({"maps": registry.autonomy.get_maps()})


@autonomy_bp.post("/action")
def autonomy_action():
    body = request.get_json(silent=True) or {}
    res, code = registry.autonomy.action(body if isinstance(body, dict) else {})
    return jsonify(res), code


@autonomy_bp.get("/map2d.png")
def map2d():
    return _image("/map2d.png", {"w": request.args.get("w", "900")}, "image/png")


@autonomy_bp.get("/view3d.jpg")
def view3d():
    params = {k: request.args.get(k) for k in ("view", "az", "w", "h", "zmax", "map")}
    return _image("/view3d.jpg", params, "image/jpeg", timeout=12.0)


@autonomy_bp.get("/maps/<map_id>/preview_<kind>.jpg")
def map_preview(map_id: str, kind: str):
    if kind not in ("iso", "2d"):
        return jsonify({"ok": False}), 404
    from urllib.parse import quote
    return _image(f"/maps/{quote(map_id)}/preview_{kind}.jpg", {}, "image/jpeg")
