"""
Future-ready placeholder service for Map, LiDAR & Autonomous Mode (ROS2 / SLAM / NBV).
Per current project scope, autonomous mode is intentionally NOT connected to ROS2/Docker yet,
while preserving the complete API contract and UI structure for seamless future integration.
"""
from typing import Any, Dict, List


class AutonomyFutureService:
    """Provides clean future-placeholder state for the Map & Autonomy views."""

    def get_status(self) -> Dict[str, Any]:
        return {
            "connected": False,
            "future_placeholder": True,
            "mode": "manual",  # Always manual until ROS2 bridge is enabled
            "system_state": "FUTURE_STANDBY",
            "status_label": "מוכן לחיבור עתידי",
            "notice": "מצב אוטונומי ומיפוי ROS2/SLAM אינם מחוברים בגרסה זו. כל יכולות הנהיגה הידנית, המצלמות והחיישנים פעילות כרגיל.",
            "services": [
                {"id": "ros2", "name": "ליבת ROS 2 Humble", "status": "unconnected", "label": "לא מחובר (עתידי)"},
                {"id": "slam", "name": "מיפוי SLAM Toolbox", "status": "unconnected", "label": "לא מחובר (עתידי)"},
                {"id": "ekf", "name": "היתוך חיישנים EKF", "status": "unconnected", "label": "לא מחובר (עתידי)"},
                {"id": "lidar", "name": "סורק LD19 LiDAR", "status": "unconnected", "label": "לא מחובר (עתידי)"},
            ],
            "pose": {"x": 0.0, "y": 0.0, "yaw_deg": 0.0},
            "saved_maps": [],
            "available_missions": [
                {
                    "id": "nbv_explore",
                    "name": "חקירה ומיפוי אוטונומי (NBV)",
                    "description": "בחירת יעדי גבול (Frontier) אוטומטית למיפוי חלל לא מוכר והימנעות ממכשולים.",
                    "default_duration_sec": 300,
                    "enabled": False,
                },
                {
                    "id": "return_origin",
                    "name": "חזרה לנקודת מוצא",
                    "description": "ניווט בטוח חזרה לנקודת ההתחלה (0, 0) על גבי המפה הפעילה.",
                    "default_duration_sec": 120,
                    "enabled": False,
                },
                {
                    "id": "goto_goal",
                    "name": "ניווט לנקודת יעד על המפה",
                    "description": "בחירת יעד בלחיצה על קנבס המפה ותכנון מסלול עוקף מכשולים.",
                    "default_duration_sec": 180,
                    "enabled": False,
                },
            ],
            "active_mission": None,
        }

    def get_maps(self) -> List[Dict[str, Any]]:
        return []
