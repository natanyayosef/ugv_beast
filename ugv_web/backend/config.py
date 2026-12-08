"""
Configuration & path resolution for UGV Beast Unified Web Interface.
Automatically resolves ugv_rpi paths on both Raspberry Pi (/home/ws/...) and repo layouts.
"""
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict
import yaml

BACKEND_DIR = Path(__file__).resolve().parent
WEB_ROOT = BACKEND_DIR.parent
REPO_ROOT = WEB_ROOT.parent

# Locate ugv_rpi (either sibling inside ugv_beast/ or /home/ws/ugv_rpi on Raspberry Pi)
_CANDIDATE_RPI_DIRS = [
    Path(os.environ["UGV_RPI_DIR"]) if os.environ.get("UGV_RPI_DIR") else None,
    REPO_ROOT / "ugv_rpi",
    Path("/home/ws/ugv_beast/ugv_rpi"),
    Path("/home/ws/ugv_rpi"),
]

RPI_ROOT: Path = REPO_ROOT / "ugv_rpi"
for _cand in _CANDIDATE_RPI_DIRS:
    if _cand and _cand.exists() and (_cand / "config.yaml").exists():
        RPI_ROOT = _cand.resolve()
        break

# Add ugv_rpi to sys.path so existing hardware modules (cv_ctrl, audio_ctrl, etc.) can be imported
if str(RPI_ROOT) not in sys.path:
    sys.path.insert(0, str(RPI_ROOT))

FRONTEND_DIST = WEB_ROOT / "frontend" / "dist"
STORAGE_DIR = WEB_ROOT / "storage"
PHOTOS_DIR = STORAGE_DIR / "photos"
VIDEOS_DIR = STORAGE_DIR / "videos"
AUDIO_DIR = STORAGE_DIR / "audio"
LEGACY_AUDIO_DIR = RPI_ROOT / "sounds" / "others"
LEGACY_PHOTOS_DIR = RPI_ROOT / "templates" / "pictures"
LEGACY_VIDEOS_DIR = RPI_ROOT / "templates" / "videos"
CONFIG_YAML_PATH = RPI_ROOT / "config.yaml"

for _folder in (PHOTOS_DIR, VIDEOS_DIR, AUDIO_DIR):
    _folder.mkdir(parents=True, exist_ok=True)


DEFAULT_CONFIG: Dict[str, Any] = {
    "args_config": {
        "arm_default_e": 60,
        "arm_default_r": 0,
        "arm_default_z": 24,
        "max_rate": 1.0,
        "max_speed": 1.0,
        "mid_rate": 0.66,
        "min_rate": 0.3,
        "slow_speed": 0.2,
    },
    "audio_config": {
        "audio_output": True,
        "default_volume": 1.0,
        "min_time_bewteen_play": 1,
        "speed_rate": 180,
    },
    "base_config": {
        "add_osd": False,
        "extra_sensor": False,
        "main_type": 3,
        "module_type": 0,
        "robot_name": "UGV Beast",
        "sbc_version": 0.93,
        "use_lidar": False,
    },
    "cmd_config": {
        "cmd_arm_ctrl_ui": 144,
        "cmd_gimbal_base_ctrl": 141,
        "cmd_gimbal_ctrl": 133,
        "cmd_gimbal_steady": 137,
        "cmd_movition_ctrl": 1,
        "cmd_pwm_ctrl": 11,
        "cmd_servo_torque": 210,
        "cmd_set_servo_id": 501,
        "cmd_set_servo_mid": 502,
    },
    "code": {
        "base_ct": 10410,
        "base_of": 10407,
        "base_on": 10408,
        "cv_auto": 10307,
        "cv_clor": 10305,
        "cv_face": 10303,
        "cv_moti": 10302,
        "cv_none": 10301,
        "cv_objs": 10304,
        "head_ct": 10409,
        "led_aut": 10405,
        "led_off": 10404,
        "led_ton": 10406,
        "max_res": 10101,
        "mc_lock": 10501,
        "mc_unlo": 10502,
        "mid_res": 10102,
        "min_res": 10103,
        "mp_face": 10308,
        "mp_hand": 10306,
        "mp_pose": 10309,
        "pic_cap": 10201,
        "re_capt": 10402,
        "re_none": 10401,
        "re_reco": 10403,
        "release": 10902,
        "s_panid": 10901,
        "s_tilid": 10904,
        "set_mid": 10903,
        "vid_end": 10203,
        "vid_sta": 10202,
        "zoom_x1": 10104,
        "zoom_x2": 10105,
        "zoom_x4": 10106,
    },
    "video": {
        "default_quality": 25,
        "default_res_h": 480,
        "default_res_w": 640,
    },
}


class ConfigManager:
    """Thread-safe reader/writer for ugv_rpi/config.yaml."""

    def __init__(self, config_path: Path = CONFIG_YAML_PATH):
        self.config_path = config_path
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {}
        self.reload()

    def reload(self) -> Dict[str, Any]:
        with self._lock:
            if self.config_path.exists():
                with open(self.config_path, "r", encoding="utf-8") as f:
                    loaded = yaml.safe_load(f) or {}
                merged = dict(DEFAULT_CONFIG)
                merged.update(loaded)
                self._data = merged
            else:
                self._data = dict(DEFAULT_CONFIG)
            return self._data

    @property
    def data(self) -> Dict[str, Any]:
        with self._lock:
            return self._data

    def read_raw(self) -> str:
        with self._lock:
            if self.config_path.exists():
                return self.config_path.read_text(encoding="utf-8")
            return yaml.safe_dump(self._data, allow_unicode=True, sort_keys=False)

    def save_raw(self, raw_yaml: str) -> Dict[str, Any]:
        parsed = yaml.safe_load(raw_yaml)
        if not isinstance(parsed, dict):
            raise ValueError("קובץ ה-YAML חייב להכיל מבנה מילון תקין בראש הקובץ.")
        for required_key in ("base_config", "args_config", "video"):
            if required_key not in parsed:
                raise ValueError(f"חסר מפתח חובה בקובץ התצורה: {required_key}")
        with self._lock:
            self.config_path.write_text(raw_yaml, encoding="utf-8")
            self._data = parsed
            return self._data

    def update_section(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for section, values in updates.items():
                if isinstance(values, dict) and isinstance(self._data.get(section), dict):
                    self._data[section].update(values)
                else:
                    self._data[section] = values
            if self.config_path.exists() or self.config_path.parent.exists():
                with open(self.config_path, "w", encoding="utf-8") as f:
                    yaml.safe_dump(self._data, f, allow_unicode=True, sort_keys=False)
            return self._data


config_manager = ConfigManager()
