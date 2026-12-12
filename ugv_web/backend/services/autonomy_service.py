"""
Autonomy gateway: the web backend's side of the mapping / 3D / navigation stack.

The heavy work runs inside the ROS2 container in ugv_autonomy_node (ugv_cont/autonomy), which serves a
small HTTP API on 127.0.0.1:5812. This service polls its status four times a second, proxies actions and
rendered images (2D map PNG, 3D views JPEG, OAK frames) and adds the web-side safety rules:

  * E-Stop triggered in the UI  -> navigation / patrol is cancelled immediately.
  * While E-Stop is active, new goals are refused (motors are blocked anyway by RosLink).
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

AUTONOMY_URL = os.environ.get("UGV_AUTONOMY_URL", "http://127.0.0.1:5812")
POLL_SEC = 0.25  # the UI interpolates the robot between status samples
STALE_SEC = 3.0

MOTION_ACTIONS = {"goto", "follow", "nav_start", "explore"}
ALLOWED_ACTIONS = {
    "start_mapping", "save_map", "load_map", "delete_map", "goto", "follow", "cancel",
    "set_initial_pose", "set_waypoints", "explore", "nav_start", "nav_stop", "oak_start", "oak_stop", "clear_3d",
}

MISSIONS = [
    {"id": "explore", "name": "חקירה ומיפוי אוטומטי", "description": "הרובוט נוסע לבד לקצוות האזור הלא ממופה עד שהמפה שלמה, "
     "ונמנע ממכשולים בעזרת הלידר ומצלמת העומק.", "default_duration_sec": 900, "enabled": True},
    {"id": "goto_goal", "name": "ניווט לנקודה", "description": "לחץ על המפה כדי לבחור יעד. Nav2 מתכנן מסלול עוקף מכשולים.",
     "default_duration_sec": 0, "enabled": True},
    {"id": "waypoints", "name": "מסלול נקודות ציון", "description": "סמן כמה נקודות על המפה והרובוט יעבור בהן לפי הסדר.",
     "default_duration_sec": 0, "enabled": True},
    {"id": "patrol", "name": "סיור מחזורי", "description": "הרובוט עובר בנקודות הציון שוב ושוב עד שתעצור אותו.",
     "default_duration_sec": 0, "enabled": True},
    {"id": "return_origin", "name": "חזרה לנקודת מוצא", "description": "ניווט חזרה לנקודה (0,0) - המקום שבו התחיל המיפוי.",
     "default_duration_sec": 0, "enabled": True},
]


def _age_ok(topics: Dict[str, Any], key: str, limit: float) -> Optional[bool]:
    age = topics.get(key)
    return None if age is None else age < limit


class AutonomyService:
    def __init__(self, ros_link: Any = None, estop: Any = None) -> None:
        self._ros_link = ros_link
        self._estop = estop
        self._lock = threading.Lock()
        self._remote: Optional[Dict[str, Any]] = None
        self._remote_ts = 0.0
        self._last_error: Optional[str] = None
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        if estop is not None:
            estop.add_listener(self._on_safety_event)
        threading.Thread(target=self._poll_loop, daemon=True, name="ugv-autonomy-poll").start()

    # ------------------------------------------------------------------ transport
    def _request(self, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 2.0
                 ) -> Tuple[int, Dict[str, str], bytes]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(AUTONOMY_URL + path, data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers or {}), exc.read()

    def _poll_loop(self) -> None:
        while True:
            try:
                code, _, raw = self._request("/status", timeout=1.5)
                if code == 200:
                    st = json.loads(raw)
                    with self._lock:
                        self._remote = st
                        self._remote_ts = time.time()
                        self._last_error = None
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
            time.sleep(POLL_SEC)

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._remote is not None and time.time() - self._remote_ts < STALE_SEC

    def remote(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._remote is None or time.time() - self._remote_ts >= STALE_SEC:
                return None
            return self._remote

    def lidar_scan(self) -> Optional[Tuple[List[List[float]], float]]:
        """Latest lidar points in the robot frame (x forward, y left, metres) and their age in seconds,
        or None while ROS / the lidar is not running."""
        with self._lock:
            st, ts = self._remote, self._remote_ts
        if st is None:
            return None
        scan_age = (st.get("topics") or {}).get("scan")
        if scan_age is None:
            return None
        return list(st.get("scan_xy") or []), float(scan_age) + (time.time() - ts)

    def heading_deg(self, max_age: float = 0.6) -> Optional[float]:
        """Robot heading in the map frame (degrees, counter-clockwise positive) when ROS has a fresh, valid pose."""
        with self._lock:
            st, ts = self._remote, self._remote_ts
        if st is None or time.time() - ts > max_age:
            return None
        pose = st.get("pose") or {}
        return float(pose["yaw_deg"]) if pose.get("valid") and "yaw_deg" in pose else None

    def pose_xy(self, max_age: float = 0.6) -> Optional[Tuple[float, float]]:
        """Robot position in the map frame (metres) when ROS has a fresh, valid pose."""
        with self._lock:
            st, ts = self._remote, self._remote_ts
        if st is None or time.time() - ts > max_age:
            return None
        pose = st.get("pose") or {}
        if not pose.get("valid") or "x" not in pose or "y" not in pose:
            return None
        return float(pose["x"]), float(pose["y"])

    # ------------------------------------------------------------------ safety
    def _on_safety_event(self, evt: Dict[str, Any]) -> None:
        if evt.get("type") == "estop_triggered" and self.connected:
            threading.Thread(target=self._safe_cancel, args=("עצירת חירום (E-Stop) - הניווט בוטל",), daemon=True).start()

    def _safe_cancel(self, reason: str) -> None:
        try:
            self._request("/action", {"action": "cancel", "reason": reason}, timeout=2.0)
        except Exception:
            pass

    # ------------------------------------------------------------------ API used by routes / ws / cameras
    def action(self, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        name = str(body.get("action", ""))
        if name not in ALLOWED_ACTIONS:
            return {"ok": False, "message": f"פעולה לא מוכרת: {name}"}, 400
        if name in MOTION_ACTIONS and self._estop is not None and getattr(self._estop, "estop_active", False):
            return {"ok": False, "message": "עצירת חירום פעילה. שחרר את ה-E-Stop לפני ניווט אוטונומי."}, 409
        if not self.connected:
            return {"ok": False, "message": "מערכת ה-ROS לא פעילה. הפעל ברובוט: ugv_cont/scripts/start_ros.sh"}, 503
        try:
            code, _, raw = self._request("/action", body, timeout=25.0)  # load_map stops/starts processes
            res = json.loads(raw or b"{}")
            return res, code
        except Exception as exc:
            return {"ok": False, "message": f"אין תקשורת עם צומת האוטונומיה: {exc}"}, 502

    def fetch_image(self, path: str, params: Dict[str, str], timeout: float = 6.0
                    ) -> Tuple[int, Dict[str, str], bytes]:
        if not self.connected:
            return 503, {}, b""
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
        try:
            return self._request(path + ("?" + query if query else ""), timeout=timeout)
        except Exception:
            return 502, {}, b""

    def ros_owns_oak(self) -> bool:
        """True when the OAK should be read through ROS (the node is up and runs/wants the OAK driver)."""
        st = self.remote()
        return bool(st and (st.get("oak_wanted") or (st.get("processes") or {}).get("oak")))

    def oak_jpeg(self) -> Optional[bytes]:
        try:
            code, _, raw = self._request("/oak.jpg?q=70", timeout=1.0)
            return raw if code == 200 else None
        except Exception:
            return None

    def get_maps(self) -> List[Dict[str, Any]]:
        st = self.remote()
        return list(st.get("saved_maps", [])) if st else []

    def get_status(self, include_scan: bool = True) -> Dict[str, Any]:
        st = self.remote()
        bridge = self._ros_link.get_status() if self._ros_link is not None else {}
        bridge_ok = bool(bridge.get("bridge_connected"))
        if st is None:
            return {
                "connected": False,
                "future_placeholder": False,
                "mode": "manual",
                "system_state": "ROS_OFFLINE",
                "status_label": "ROS לא פעיל",
                "notice": "מערכת המיפוי והניווט (ROS2) לא פעילה. הפעל ברובוט: ~/ugv_beast/ugv_cont/scripts/start_ros.sh "
                          "(אחרי ששרת ה-Web כבר רץ). הנהיגה הידנית והמצלמות פועלות כרגיל.",
                "services": [
                    {"id": "ros2", "name": "צומת אוטונומיה (ROS 2)", "status": "unconnected", "label": "לא פעיל"},
                    {"id": "bridge", "name": "גשר בקר ESP32 ↔ ROS", "status": "ok" if bridge_ok else "unconnected",
                     "label": "מחובר" if bridge_ok else "לא מחובר"},
                ],
                "pose": {"x": 0.0, "y": 0.0, "yaw_deg": 0.0, "valid": False},
                "saved_maps": [],
                "available_missions": MISSIONS,
                "active_mission": None,
                "nav": {"state": "idle", "message": ""},
                "map_info": None,
                "scan_xy": [],
                "voxels": 0,
                "active_map": None,
                "waypoints": [],
                "scene": None,
                "plan_xy": [],
                "errors": [self._last_error] if self._last_error else [],
            }

        topics = st.get("topics") or {}
        procs = st.get("processes") or {}
        nav = st.get("nav") or {}
        mode = st.get("mode", "idle")

        def svc(id_: str, name: str, ok: Optional[bool], running: bool, ok_label: str, off_label: str = "כבוי",
                warn_label: str = "פועל, אין נתונים") -> Dict[str, str]:
            if ok:
                return {"id": id_, "name": name, "status": "ok", "label": ok_label}
            if running:
                return {"id": id_, "name": name, "status": "warning", "label": warn_label}
            return {"id": id_, "name": name, "status": "unconnected", "label": off_label}

        lidar_ok = _age_ok(topics, "scan", 1.0)
        odom_ok = _age_ok(topics, "odom", 1.0)
        map_ok = _age_ok(topics, "map", 15.0)
        if mode == "localization":
            # map_server publishes /map once (latched), so its age says nothing about AMCL. AMCL works
            # when it gives a pose (map -> base_footprint).
            map_ok = bool((st.get("pose") or {}).get("valid"))
        oak_ok = _age_ok(topics, "oak_rgb", 2.0)
        services = [
            {"id": "ros2", "name": "צומת אוטונומיה (ROS 2)", "status": "ok", "label": "מחובר"},
            {"id": "bridge", "name": "גשר בקר ESP32 ↔ ROS", "status": "ok" if bridge_ok else "error",
             "label": "מחובר" if bridge_ok else "לא מחובר (IMU/גלגלים)"},
            svc("lidar", "לידר LD19", lidar_ok, procs.get("lidar", False), "סורק"),
            svc("ekf", "אודומטריה EKF", odom_ok, procs.get("ekf", False), "פעיל"),
            svc("slam", "מיפוי SLAM" if mode != "localization" else "מיקום במפה (AMCL)",
                bool(map_ok and (procs.get("slam") or procs.get("localization"))),
                procs.get("slam", False) or procs.get("localization", False), "פעיל", warn_label="מאתחל..."),
            svc("oak", "מצלמת עומק OAK (ROS)", oak_ok, procs.get("oak", False), "משדרת", warn_label="מאתחלת..."),
            svc("nav2", "ניווט Nav2", procs.get("nav_ready", False), procs.get("nav", False), "מוכן",
                off_label="כבוי (יופעל ביעד הראשון)", warn_label="עולה..."),
        ]

        nav_state = nav.get("state", "idle")
        active_mission = None
        if nav_state in ("starting", "navigating"):
            active_mission = ("explore" if nav.get("exploring") else "patrol" if nav.get("patrol")
                              else "waypoints" if nav.get("total_wp") else "goto_goal")
        labels = {"mapping": "ממפה", "localization": f"ניווט במפה: {st.get('active_map') or ''}", "idle": "ממתין"}
        if nav_state == "navigating":
            label = "חקירה אוטומטית" if nav.get("exploring") else "סיור פעיל" if nav.get("patrol") else "בניווט"
        else:
            label = labels.get(mode, mode)

        out = {
            "connected": True,
            "future_placeholder": False,
            "mode": "autonomous" if nav_state in ("starting", "navigating") else "manual",
            "system_state": mode.upper(),
            "status_label": label,
            "notice": "",
            "services": services,
            "pose": st.get("pose") or {"x": 0.0, "y": 0.0, "yaw_deg": 0.0, "valid": False},
            "saved_maps": st.get("saved_maps", []),
            "available_missions": MISSIONS,
            "active_mission": active_mission,
            "nav": nav,
            "explore": st.get("explore"),
            "map_info": st.get("map_info"),
            "voxels": st.get("voxels", 0),
            "active_map": st.get("active_map"),
            "map_mode": mode,
            "waypoints": st.get("waypoints", []),
            "scene": st.get("scene"),
            "layers_version": st.get("layers_version"),
            "plan_xy": st.get("plan_xy", []),
            "refine": st.get("refine"),
            "wall_height": st.get("wall_height"),
            "topics": topics,
            "errors": st.get("errors", []),
        }
        if include_scan:
            out["scan_xy"] = st.get("scan_xy", [])
        return out
