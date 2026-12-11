"""
DetectionHub: Real-time coordination service between Web PWA clients and the Offboard PC AI Worker.

Responsibilities (per UGV_Beast_System_Architecture.pdf):
- Holds active AI camera source selection ('off' | 'top' | 'bottom'), defaulting to 'off' so existing
  robot operation has zero overhead when AI is unused.
- Tracks Offboard PC AI Worker connection health, GPU/CPU device name, and live inference FPS.
- Validates and relays lightweight JSON bounding-box + temperature fusion packets ('ai_detections_push'
  -> 'ai_detections') and auto-clears stale overlays if the worker stops or disconnects.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, List, Optional

VALID_AI_CAMERAS = ("off", "top", "bottom")
DETECTION_STALE_SEC = 2.0


def empty_detections_payload(camera: str = "off") -> Dict[str, Any]:
    return {
        "camera": camera,
        "ts": time.time(),
        "frame_w": 640,
        "frame_h": 480,
        "fps": 0.0,
        "thermal_available": False,
        "detections": [],
        "hotspots": [],
    }


class DetectionHub:
    """Thread-safe hub managing AI camera selection, worker state, and latest detections."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        default_cam = os.environ.get("UGV_AI_CAMERA", "off").strip().lower()
        self.ai_camera: str = default_cam if default_cam in VALID_AI_CAMERAS else "off"

        self._worker_sid: Optional[str] = None
        self._worker_device: Optional[str] = None
        self._worker_model: Optional[str] = None
        self._worker_state: str = "disconnected"
        self._worker_fps: float = 0.0
        self._worker_connected_at: float = 0.0
        self._last_push_ts: float = 0.0
        self._latest_payload: Dict[str, Any] = empty_detections_payload(self.ai_camera)

    def set_ai_camera(self, camera: str) -> str:
        cam = (camera or "off").strip().lower()
        if cam not in VALID_AI_CAMERAS:
            raise ValueError(f"מקור מצלמת AI לא חוקי: {camera} (חייב להיות off, top או bottom).")
        with self._lock:
            changed = cam != self.ai_camera
            self.ai_camera = cam
            if changed or cam == "off":
                self._latest_payload = empty_detections_payload(cam)
                if cam == "off":
                    self._worker_fps = 0.0
                    if self._worker_sid is not None:
                        self._worker_state = "standby"
                elif self._worker_sid is not None and self._worker_state == "standby":
                    self._worker_state = "loading"
        return cam

    def register_worker(self, sid: str, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        info = meta if isinstance(meta, dict) else {}
        with self._lock:
            self._worker_sid = sid
            self._worker_device = str(info.get("device") or "PC Worker")[:80]
            self._worker_model = str(info.get("model") or "YOLO11s")[:40]
            self._worker_state = "standby" if self.ai_camera == "off" else "loading"
            self._worker_connected_at = time.time()
            self._worker_fps = 0.0
        return self.get_status()

    def update_worker_state(self, sid: str, state_name: str, device: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            if self._worker_sid == sid or self._worker_sid is None:
                self._worker_sid = sid
                if device:
                    self._worker_device = str(device)[:80]
                if state_name in ("standby", "loading", "active"):
                    self._worker_state = state_name
                if state_name != "active":
                    self._worker_fps = 0.0
        return self.get_status()

    def handle_disconnect(self, sid: str) -> bool:
        """Clears worker state if the disconnected Socket.IO session was the AI worker."""
        if not sid:
            return False
        with self._lock:
            if self._worker_sid == sid:
                self._worker_sid = None
                self._worker_device = None
                self._worker_model = None
                self._worker_state = "disconnected"
                self._worker_fps = 0.0
                self._last_push_ts = 0.0
                self._latest_payload = empty_detections_payload(self.ai_camera)
                return True
        return False

    def ingest_detections(self, sid: str, raw: Any) -> Optional[Dict[str, Any]]:
        """Validates an incoming ai_detections_push packet and returns the broadcast payload."""
        if not isinstance(raw, dict):
            return None

        now = time.time()
        with self._lock:
            # Auto-adopt worker SID if it pushed without explicit registration (e.g. fast reconnect)
            if self._worker_sid is None and sid:
                self._worker_sid = sid
                self._worker_device = str(raw.get("device") or "PC Worker")[:80]
                self._worker_model = str(raw.get("model") or "YOLO11s")[:40]

            cam = str(raw.get("camera") or self.ai_camera).strip().lower()
            # Drop in-flight frame if operator already switched to 'off' or another camera
            if self.ai_camera == "off" or (cam in ("top", "bottom") and cam != self.ai_camera):
                return None

            fps = round(float(raw.get("fps") or 0.0), 1)
            frame_w = max(1, int(raw.get("frame_w") or 640))
            frame_h = max(1, int(raw.get("frame_h") or 480))
            thermal_avail = bool(raw.get("thermal_available", False))

            clean_dets: List[Dict[str, Any]] = []
            for item in (raw.get("detections") or [])[:40]:
                if not isinstance(item, dict):
                    continue
                bbox = item.get("bbox")
                if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                    continue
                try:
                    coords = [round(max(0.0, min(1.0, float(v))), 4) for v in bbox]
                except (TypeError, ValueError):
                    continue
                temp_c = item.get("temp_c")
                temp_max_c = item.get("temp_max_c")
                conf = item.get("conf")
                clean_dets.append({
                    "bbox": coords,
                    "class": str(item.get("class") or "person"),
                    "class_id": int(item.get("class_id", 0)),
                    "label_he": str(item.get("label_he") or item.get("class") or "אובייקט"),
                    "conf": None if conf is None else round(float(conf), 3),
                    "temp_c": None if temp_c is None else round(float(temp_c), 1),
                    "temp_max_c": None if temp_max_c is None else round(float(temp_max_c), 1),
                    "source": str(item.get("source") or "rgb"),
                })

            clean_hotspots: List[Dict[str, Any]] = []
            for hs in (raw.get("hotspots") or [])[:25]:
                if not isinstance(hs, dict):
                    continue
                bbox = hs.get("bbox")
                if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                    continue
                try:
                    coords = [round(max(0.0, min(1.0, float(v))), 4) for v in bbox]
                    t_c = round(float(hs.get("temp_c", 0.0)), 1)
                    t_max = round(float(hs.get("temp_max_c", t_c)), 1)
                except (TypeError, ValueError):
                    continue
                clean_hotspots.append({
                    "bbox": coords,
                    "temp_c": t_c,
                    "temp_max_c": t_max,
                    "kind": str(hs.get("kind") or "living"),
                })

            payload = {
                "camera": self.ai_camera,
                "ts": now,
                "frame_w": frame_w,
                "frame_h": frame_h,
                "fps": fps,
                "thermal_available": thermal_avail,
                "detections": clean_dets,
                "hotspots": clean_hotspots,
            }
            self._worker_state = "active"
            self._worker_fps = fps
            self._last_push_ts = now
            self._latest_payload = payload
            return payload

    def get_latest_detections(self) -> Dict[str, Any]:
        with self._lock:
            if self.ai_camera == "off" or (time.time() - self._last_push_ts) > DETECTION_STALE_SEC:
                return empty_detections_payload(self.ai_camera)
            return dict(self._latest_payload)

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            active_push = (now - self._last_push_ts) <= DETECTION_STALE_SEC
            worker_conn = self._worker_sid is not None
            w_state = (
                "disconnected"
                if not worker_conn
                else ("standby" if self.ai_camera == "off" else self._worker_state)
            )
            return {
                "ai_camera": self.ai_camera,
                "worker_connected": worker_conn,
                "worker_state": w_state,
                "worker_device": self._worker_device,
                "worker_model": self._worker_model,
                "worker_fps": self._worker_fps if (worker_conn and active_push) else 0.0,
                "active_stream": worker_conn and self.ai_camera != "off",
            }
