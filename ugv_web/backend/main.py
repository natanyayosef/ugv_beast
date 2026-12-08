"""
Main entrypoint for UGV Beast Unified Web Interface (Flask + Socket.IO + Offline-First PWA host).
Serves both the REST/WebSocket robot bridge and the pre-compiled Frontend PWA from a single port (5000).
"""
import logging
import mimetypes
import os
from pathlib import Path

from flask import Flask, jsonify, send_from_directory
from flask_socketio import SocketIO

from config import FRONTEND_DIST
from api.routes_autonomy import autonomy_bp
from api.routes_cameras import cameras_bp
from api.routes_media import media_bp
from api.routes_system import system_bp
from api.ws_hub import register_ws_handlers

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("font/woff2", ".woff2")


def create_app() -> tuple[Flask, SocketIO]:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024  # 64MB max audio upload

    # Quiet down noisy per-request HTTP logs on the Raspberry Pi
    if os.environ.get("UGV_HTTP_LOGS") != "1":
        logging.getLogger("werkzeug").setLevel(logging.WARNING)

    socketio = SocketIO(
        app,
        cors_allowed_origins="*",
        async_mode="threading",
        ping_interval=5,
        ping_timeout=10,
    )

    # Register API blueprints
    app.register_blueprint(cameras_bp)
    app.register_blueprint(autonomy_bp)
    app.register_blueprint(media_bp)
    app.register_blueprint(system_bp)

    register_ws_handlers(socketio)

    @app.get("/api/health")
    def api_health():
        return jsonify({"ok": True, "service": "ugv-beast-web", "pwa_built": FRONTEND_DIST.exists()})

    # Serve pre-built Offline-First Frontend PWA & clean SPA routes (/control, /map, /cameras, /media, /system)
    @app.route("/", defaults={"req_path": ""})
    @app.route("/<path:req_path>")
    def serve_pwa(req_path: str):
        if req_path.startswith("api/"):
            return jsonify({"ok": False, "message": "נתיב ה-API המבוקש לא נמצא."}), 404

        if not FRONTEND_DIST.exists():
            return (
                "<!doctype html><html lang='he' dir='rtl'><meta charset='utf-8'>"
                "<body style='font-family:sans-serif;background:#0B0F17;color:#EEF2F7;padding:2rem'>"
                "<h1>שרת ה-UGV Beast פעיל</h1>"
                "<p>תיקיית הבנייה של ה-Frontend (<code>frontend/dist</code>) טרם נוצרה. הרץ <code>npm run build</code> בתיקיית <code>frontend</code>.</p>"
                "</body></html>",
                200,
            )

        candidate: Path = (FRONTEND_DIST / req_path).resolve()
        dist_root: Path = FRONTEND_DIST.resolve()
        if req_path and str(candidate).startswith(str(dist_root)) and candidate.is_file():
            resp = send_from_directory(str(dist_root), req_path)
            if req_path in ("sw.js", "manifest.webmanifest", "index.html"):
                resp.headers["Cache-Control"] = "no-cache"
            elif req_path.startswith(("assets/", "fonts/")):
                resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return resp

        resp = send_from_directory(str(dist_root), "index.html")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    return app, socketio


app, socketio = create_app()


if __name__ == "__main__":
    host = os.environ.get("UGV_WEB_HOST", "0.0.0.0")
    port = int(os.environ.get("UGV_WEB_PORT", "5000"))
    print(f"[UGV Beast Web] Starting server on http://{host}:{port}")
    socketio.run(app, host=host, port=port, allow_unsafe_werkzeug=True)
