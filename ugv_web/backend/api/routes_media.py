"""REST API routes for Media Gallery (Photos & MP4 Videos) and Audio / TTS."""
import datetime
import os
from pathlib import Path
from typing import Any, Dict, List

from flask import Blueprint, jsonify, request, send_from_directory

from config import LEGACY_PHOTOS_DIR, LEGACY_VIDEOS_DIR, PHOTOS_DIR, VIDEOS_DIR
from services.container import registry

media_bp = Blueprint("media_api", __name__, url_prefix="/api")


def _collect_media_files(primary_dir: Path, legacy_dir: Path, exts: tuple[str, ...], media_type: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    seen = set()
    for folder, prefix in ((primary_dir, "primary"), (legacy_dir, "legacy")):
        if not folder.exists():
            continue
        for f in folder.iterdir():
            if not f.is_file() or f.suffix.lower() not in exts or f.name.startswith("."):
                continue
            stat = f.stat()
            if stat.st_size == 0 or f.name in seen:
                continue
            seen.add(f.name)
            dt = datetime.datetime.fromtimestamp(stat.st_mtime)
            items.append({
                "filename": f.name,
                "type": media_type,
                "format": f.suffix.lstrip(".").upper(),
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "size_kb": round(stat.st_size / 1024, 1),
                "created_at": dt.strftime("%d/%m/%Y %H:%M"),
                "mtime": stat.st_mtime,
                "origin": prefix,
                "url": f"/api/media/{media_type}s/{f.name}",
            })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


@media_bp.get("/media/items")
def list_media_items():
    photos = _collect_media_files(PHOTOS_DIR, LEGACY_PHOTOS_DIR, (".jpg", ".jpeg", ".png"), "photo")
    videos = _collect_media_files(VIDEOS_DIR, LEGACY_VIDEOS_DIR, (".mp4", ".webm"), "video")
    return jsonify({
        "photos": photos,
        "videos": videos,
    })


@media_bp.get("/media/photos/<path:filename>")
def serve_photo(filename: str):
    safe = os.path.basename(filename)
    as_download = request.args.get("download") == "1"
    if (PHOTOS_DIR / safe).exists():
        return send_from_directory(str(PHOTOS_DIR), safe, as_attachment=as_download)
    if (LEGACY_PHOTOS_DIR / safe).exists():
        return send_from_directory(str(LEGACY_PHOTOS_DIR), safe, as_attachment=as_download)
    return jsonify({"ok": False, "message": "התמונה לא נמצאה."}), 404


@media_bp.get("/media/videos/<path:filename>")
def serve_video(filename: str):
    safe = os.path.basename(filename)
    as_download = request.args.get("download") == "1"
    if (VIDEOS_DIR / safe).exists():
        return send_from_directory(str(VIDEOS_DIR), safe, as_attachment=as_download, conditional=True)
    if (LEGACY_VIDEOS_DIR / safe).exists():
        return send_from_directory(str(LEGACY_VIDEOS_DIR), safe, as_attachment=as_download, conditional=True)
    return jsonify({"ok": False, "message": "קובץ הסרטון לא נמצא."}), 404


@media_bp.delete("/media/<media_type>/<path:filename>")
def delete_media_item(media_type: str, filename: str):
    safe = os.path.basename(filename)
    folders = (PHOTOS_DIR, LEGACY_PHOTOS_DIR) if media_type == "photo" else (VIDEOS_DIR, LEGACY_VIDEOS_DIR)
    for folder in folders:
        target = folder / safe
        if target.exists() and target.is_file():
            target.unlink()
            registry.rpi.refresh_storage_stats()
            return jsonify({"ok": True, "filename": safe})
    return jsonify({"ok": False, "message": "הקובץ המבוקש למחיקה לא נמצא."}), 404


# --- Audio & TTS Endpoints ---
@media_bp.get("/audio/files")
def list_audio():
    return jsonify({
        "files": registry.audio.list_files(),
        "status": registry.audio.get_status(),
    })


@media_bp.post("/audio/upload")
def upload_audio():
    if "file" not in request.files:
        return jsonify({"ok": False, "message": "לא נבחר קובץ שמע להעלאה."}), 400
    try:
        saved = registry.audio.save_upload(request.files["file"])
        return jsonify({"ok": True, "file": saved, "files": registry.audio.list_files()})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@media_bp.post("/audio/play")
def play_audio():
    payload = request.get_json(silent=True) or {}
    filename = str(payload.get("filename", ""))
    try:
        res = registry.audio.play_file(filename)
        return jsonify({"ok": True, **res})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@media_bp.post("/audio/stop")
def stop_audio():
    res = registry.audio.stop()
    return jsonify({"ok": True, **res})


@media_bp.post("/audio/volume")
def set_audio_volume():
    payload = request.get_json(silent=True) or {}
    try:
        vol = registry.audio.set_volume(float(payload.get("volume", 0.8)))
        return jsonify({"ok": True, "volume": vol})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@media_bp.post("/audio/tts")
def speak_tts():
    payload = request.get_json(silent=True) or {}
    try:
        res = registry.audio.speak(str(payload.get("text", "")))
        return jsonify(res)
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@media_bp.delete("/audio/files/<path:filename>")
def delete_audio(filename: str):
    try:
        registry.audio.delete_file(filename)
        return jsonify({"ok": True, "files": registry.audio.list_files()})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
