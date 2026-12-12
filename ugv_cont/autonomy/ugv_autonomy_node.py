#!/usr/bin/env python3
"""
ugv_autonomy_node - mapping, 3D model, saved maps and Nav2 navigation for the UGV Beast.

Runs inside the ROS2 container (copied to /root/ugv_autonomy by start_ros.sh) and exposes a small
HTTP API on 127.0.0.1:5812 that only the web backend (same host, network_mode: host) talks to.
Only rendered images and small JSON leave this process - never point clouds.

What it does
  * 3D model (scene3d.py): gated OAK-D depth + RGB -> TSDF objects + floor texture; walls come from the
    vectorized 2D map (map2d.py). The browser renders it (three.js) from /scene/*. Poses: the
    `map` frame (slam_toolbox / AMCL provide map->odom, EKF provides odom->base_footprint).
  * Rendering fallbacks: JPEG chase / overview views and a PNG 2D map for thumbnails and old clients.
  * Maps: save (PGM+YAML for Nav2, vector layers, 3D scene blocks + floor texture, meta.json, previews),
    list, load, delete. A saved session is re-fused in the background with poses re-aligned to the final map.
  * Modes: mapping (slam_toolbox) <-> localization in a saved map (map_server + AMCL).
  * Navigation: Nav2 NavigateToPose / FollowWaypoints, looping patrol, cancel (E-Stop from the web UI).
  * Obstacles: publishes /oak/obstacle_points (sparse depth cloud) and /oak/obstacle_memory (camera
    obstacles remembered after they leave the view, e.g. a chair base right in front of the bumper)
    for the Nav2 costmaps.
  * Process supervision for slam_toolbox, the OAK driver, Nav2 navigation and localization.

Safety: this node never talks to the motors. Nav2 publishes /cmd_vel -> ugv_web_bridge -> web backend,
which still applies the E-Stop, manual-override and dead-man gates.
"""
from __future__ import annotations

import gzip
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render as R  # noqa: E402
import map2d  # noqa: E402
import scene3d  # noqa: E402
from voxel_map import depth_to_points, quat_to_matrix, transform_points  # noqa: E402
from explore import (STOP_CLEARANCE_M, ObstacleMemory, find_frontiers,  # noqa: E402
                     front_bumper_clearance, corridor_free_run, pick_explore_direction,
                     rear_bumper_clearance, side_steering_bias, speckle_mask, stuck_marker_points,
                     summarize_exploration, to_body, to_world, wrap_angle)

import rclpy  # noqa: E402
from rclpy.action import ActionClient  # noqa: E402
from rclpy.callback_groups import ReentrantCallbackGroup  # noqa: E402
from rclpy.duration import Duration  # noqa: E402
from rclpy.executors import MultiThreadedExecutor  # noqa: E402
from rclpy.node import Node  # noqa: E402
from rclpy.qos import (DurabilityPolicy, QoSProfile, ReliabilityPolicy,  # noqa: E402
                       qos_profile_sensor_data)
from rclpy.time import Time  # noqa: E402

from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped, Twist  # noqa: E402
from nav_msgs.msg import OccupancyGrid, Odometry, Path as PathMsg  # noqa: E402
from sensor_msgs.msg import CameraInfo, Image, LaserScan, PointCloud2, PointField  # noqa: E402
from sensor_msgs.msg import Imu  # noqa: E402
import tf2_ros  # noqa: E402

try:
    from nav2_msgs.action import FollowWaypoints, NavigateToPose
    NAV2_MSGS_OK = True
except Exception:  # pragma: no cover
    NAV2_MSGS_OK = False

# ------------------------------------------------------------------------------------------------
# Configuration (env overridable)
# ------------------------------------------------------------------------------------------------
API_HOST = os.environ.get("UGV_AUTONOMY_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("UGV_AUTONOMY_PORT", "5812"))
HERE = Path(os.path.dirname(os.path.abspath(__file__)))
MAPS_DIR = Path(os.environ.get("UGV_MAPS_DIR", "/root/ugv_maps"))
SLAM_PARAMS = os.environ.get("UGV_SLAM_PARAMS", "/tmp/slam_toolbox_optimized.yaml")
NAV2_PARAMS = os.environ.get("UGV_NAV2_PARAMS", str(HERE / "nav2_params.yaml"))
OAK_LAUNCH = os.environ.get("UGV_OAK_LAUNCH", str(HERE / "oak_ros.launch.py"))
AUTOSTART_OAK = os.environ.get("UGV_AUTOSTART_OAK", "1") == "1"
VOXEL_SIZE = float(os.environ.get("UGV_VOXEL_SIZE", "0.05"))
# Depth used for the 3D model. Stereo error grows with range^2: ~1 cm at 1 m, 2-3 cm at 2 m, 10+ cm at 4 m
DEPTH_MAX_M = float(os.environ.get("UGV_DEPTH_MAX", "2.5"))
INTEGRATE_PERIOD = float(os.environ.get("UGV_INTEGRATE_PERIOD", "0.6"))
MAX_SPIN = float(os.environ.get("UGV_MAX_SPIN", "0.5"))            # rad/s; faster turns smear the model
MAX_LIDAR_RESIDUAL = float(os.environ.get("UGV_MAX_LIDAR_RESIDUAL", "0.07"))  # m, frame gate
RGB_SYNC_SEC = 0.05                                                   # max RGB/depth stamp difference
TF_SETTLE_SEC = 0.12                                                  # integrate frames this old (TF ready)
WALL_HEIGHT = float(os.environ.get("UGV_WALL_HEIGHT", "0.3"))  # low walls: a clear floor plan, nothing hidden
SESSION_DIR = MAPS_DIR / ".session"
ROS_SOURCE = "source /opt/ros/humble/setup.bash && source /root/ugv_ws/install/setup.bash"

RGB_TOPIC = "/oak/rgb/image_raw"
DEPTH_TOPIC = "/oak/stereo/image_raw"
DEPTH_INFO_TOPIC = "/oak/stereo/camera_info"
RGB_INFO_TOPIC = "/oak/rgb/camera_info"

NAV_NODE_PATTERNS = ["controller_server", "planner_server", "bt_navigator", "behavior_server",
                     "smoother_server", "waypoint_follower", "velocity_smoother",
                     "lifecycle_manager_navigation"]
LOC_NODE_PATTERNS = ["nav2_map_server/map_server", "nav2_amcl/amcl", "lifecycle_manager_localization"]


def log(msg: str) -> None:
    print(f"[ugv_autonomy] {time.strftime('%H:%M:%S')} {msg}", flush=True)


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w\-]+", "_", (name or "").strip(), flags=re.UNICODE).strip("_")
    return name[:60]


def ascii_id(name: str) -> str:
    """Folder id for a new map: ASCII only. A non-ASCII path is mangled on its way through
    `ros2 launch ... map:=<path>` (u05D7u05D3...), so map_server could not load maps with Hebrew names."""
    name = (name or "").strip()
    sid = re.sub(r"[^A-Za-z0-9_\-]+", "_", name).strip("_")[:60]
    if not name.isascii() or sum(ch.isalnum() for ch in sid) < 2:
        sid = time.strftime("map_%Y%m%d_%H%M%S")
    return sid


def _stamp_sec(stamp) -> float:
    return float(stamp.sec) + float(stamp.nanosec) * 1e-9


def yaw_from_quat(q) -> float:
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


# ------------------------------------------------------------------------------------------------
# Child-process supervision
# ------------------------------------------------------------------------------------------------
class ProcessManager:
    def __init__(self) -> None:
        self._procs: Dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def start(self, name: str, ros_cmd: str) -> None:
        self.stop(name)
        logf = open(f"/tmp/ugv_{name}.log", "ab")
        logf.write(f"\n=== {time.ctime()} {ros_cmd}\n".encode())
        logf.flush()
        proc = subprocess.Popen(["bash", "-c", f"{ROS_SOURCE} && exec {ros_cmd}"], stdout=logf,
                                stderr=subprocess.STDOUT, start_new_session=True)
        with self._lock:
            self._procs[name] = proc
        ProcessManager._cache.clear()
        log(f"started {name} (pid {proc.pid}): {ros_cmd}")

    def stop(self, name: str, patterns: Optional[List[str]] = None, timeout: float = 8.0) -> None:
        with self._lock:
            proc = self._procs.pop(name, None)
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(timeout=timeout)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    pass
            log(f"stopped {name}")
        for pat in patterns or []:  # also kill instances we did not start (e.g. start_ros.sh) or orphans
            subprocess.run(["pkill", "-INT", "-f", pat], capture_output=True)
        ProcessManager._cache.clear()
        if patterns:
            time.sleep(1.0)
            for pat in patterns:
                subprocess.run(["pkill", "-9", "-f", pat], capture_output=True)

    def owned_running(self, name: str) -> bool:
        with self._lock:
            proc = self._procs.get(name)
        return proc is not None and proc.poll() is None

    _cache: Dict[str, Tuple[float, bool]] = {}

    @classmethod
    def any_running(cls, pattern: str, max_age: float = 1.5) -> bool:
        """pgrep -f, cached briefly (the status endpoint is polled twice per second)."""
        hit = cls._cache.get(pattern)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        running = subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0
        cls._cache[pattern] = (time.time(), running)
        return running


# ------------------------------------------------------------------------------------------------
# Helpers for ROS messages without cv_bridge
# ------------------------------------------------------------------------------------------------
def image_to_numpy(msg: Image) -> Optional[np.ndarray]:
    enc = msg.encoding.lower()
    h, w = msg.height, msg.width
    buf = np.frombuffer(bytes(msg.data), dtype=np.uint8)
    if enc in ("rgb8", "bgr8"):
        arr = buf.reshape(h, msg.step)[:, : w * 3].reshape(h, w, 3)
        return arr if enc == "rgb8" else arr[:, :, ::-1]
    if enc in ("rgba8", "bgra8"):
        arr = buf.reshape(h, msg.step)[:, : w * 4].reshape(h, w, 4)[:, :, :3]
        return arr if enc == "rgba8" else arr[:, :, ::-1]
    if enc in ("mono8", "8uc1"):
        g = buf.reshape(h, msg.step)[:, :w]
        return np.repeat(g[:, :, None], 3, axis=2)
    if enc in ("16uc1", "mono16"):
        dt = np.dtype(">u2" if msg.is_bigendian else "<u2")
        return np.frombuffer(bytes(msg.data), dtype=dt).reshape(h, msg.step // 2)[:, :w].astype(np.float32) / 1000.0
    if enc == "32fc1":
        dt = np.dtype(">f4" if msg.is_bigendian else "<f4")
        return np.frombuffer(bytes(msg.data), dtype=dt).reshape(h, msg.step // 4)[:, :w].astype(np.float32)
    return None


def make_cloud(points: np.ndarray, frame_id: str, stamp) -> PointCloud2:
    msg = PointCloud2()
    msg.header.frame_id = frame_id
    msg.header.stamp = stamp
    msg.height = 1
    msg.width = int(points.shape[0])
    msg.fields = [PointField(name=n, offset=4 * i, datatype=PointField.FLOAT32, count=1)
                  for i, n in enumerate("xyz")]
    msg.is_bigendian = False
    msg.point_step = 12
    msg.row_step = 12 * msg.width
    msg.is_dense = True
    msg.data = np.ascontiguousarray(points, dtype=np.float32).tobytes()
    return msg


def load_saved_grid(d: Path):
    """Saved map dir -> (occupancy data, GridInfo) from map.pgm + map.yaml, or None."""
    if not (d / "map.pgm").exists() or not (d / "map.yaml").exists():
        return None
    img, _, _ = R.read_pgm(d / "map.pgm")
    yaml_txt = (d / "map.yaml").read_text(encoding="utf-8")
    res = float(re.search(r"resolution:\s*([-\d.eE]+)", yaml_txt).group(1))
    ox, oy = [float(v) for v in re.search(r"origin:\s*\[([^\]]+)\]", yaml_txt).group(1).split(",")[:2]]
    return R.pgm_to_grid(img), R.GridInfo(img.shape[1], img.shape[0], res, ox, oy)


# ------------------------------------------------------------------------------------------------
# Main node
# ------------------------------------------------------------------------------------------------
class AutonomyNode(Node):
    def __init__(self) -> None:
        super().__init__("ugv_autonomy")
        self.lock = threading.RLock()
        self.render_lock = threading.Semaphore(1)
        self.procs = ProcessManager()
        self.cb = ReentrantCallbackGroup()
        MAPS_DIR.mkdir(parents=True, exist_ok=True)

        # state
        self.mode = "mapping" if ProcessManager.any_running("slam_toolbox") else "idle"
        self.active_map: Optional[str] = None
        # 3D model (scene3d): TSDF objects + floor texture; walls come from the 2D map layers
        self.scene = scene3d.Scene(VOXEL_SIZE)
        self.keyframes = scene3d.KeyframeStore(SESSION_DIR / "keyframes")
        self.keyframes.clear()
        self._mesh_guard = threading.Lock()
        self.session_gen = 0                                 # bumped on a new model (stops a running refine)
        self._live_pts_cache: Tuple[Any, Any, Any] = (None, None, None)
        self._raster_cache: Tuple[int, bytes] = (-1, b"")
        self._floor_cache: Tuple[Any, bytes, Any] = (None, b"", None)
        self.gate = {"accepted": 0, "rejected_residual": 0, "rejected_spin": 0, "no_tf": 0, "no_rgb_sync": 0,
                     "last_residual": None}
        # 2D display layers (map2d), rebuilt when /map changes (throttled)
        self.map_version = 0
        self._layers: Optional[map2d.MapLayers] = None
        self._layers_key: Tuple[int, float] = (-1, 0.0)
        self.layers_version = 0
        self._layers_lock = threading.Lock()
        self._png_cache: Dict[str, Tuple[Any, bytes]] = {}
        self._saved_cache: Dict[str, Dict[str, Any]] = {}
        self.refine: Dict[str, Any] = {"state": "idle", "progress": 0.0, "map_id": None, "report": None}
        self._maps_cache: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
        self.grid: Optional[Tuple[np.ndarray, R.GridInfo]] = None
        self.scan_base_xy = np.zeros((0, 2), np.float32)   # robot frame, for the radar
        self.scan_map_xy = np.zeros((0, 2), np.float32)    # map frame, for overlays
        self.scan_buf: deque = deque(maxlen=20)             # (stamp sec, robot-frame xy) for keyframes
        self.oak_obs_base_xy = np.zeros((0, 2), np.float32)  # remembered OAK obstacles in base_footprint
        self.oak_obs_ts = 0.0
        self.oak_memory = ObstacleMemory()  # OAK obstacles in the odom frame, kept after they leave the view
        self._last_turn_cmd_ts = 0.0
        self.plan_xy = np.zeros((0, 2), np.float32)
        self.last_rgb: Optional[Image] = None
        self.last_depth: Optional[Image] = None
        self.rgb_buf: deque = deque(maxlen=10)              # recent frames, matched to depth by stamp
        self.depth_buf: deque = deque(maxlen=8)
        self._last_depth_used = None
        self.depth_info: Optional[CameraInfo] = None
        self.rgb_info: Optional[CameraInfo] = None
        self.last_seen: Dict[str, float] = {}
        self.odom_ang_vel = 0.0
        self.last_integrated_pose: Optional[Tuple[float, float, float]] = None
        self.last_integrate_ts = 0.0
        self.waypoints: List[List[float]] = []
        self.errors: List[str] = []
        self.oak_wanted = AUTOSTART_OAK
        self.oak_restart_after = time.time() + 3.0
        self._oak_jpeg_cache: Tuple[int, bytes] = (0, b"")

        # navigation state
        self.nav: Dict[str, Any] = {"state": "idle", "goal": None, "patrol": False, "loops": 0,
                                    "distance_remaining": None, "message": "", "current_wp": None,
                                    "total_wp": 0, "exploring": False}
        self._goal_handle = None
        self._nav_seq = 0  # invalidates callbacks of superseded goals
        # autonomous exploration (frontier-based) state
        self.explore: Dict[str, Any] = {"active": False, "started": None, "deadline": None, "reached": 0,
                                        "failed": 0, "frontiers": None, "phase": "", "saved_as": None}
        self._last_mapping_save = 0.0  # time of the last save made while in mapping mode
        self._mapping_travel = 0.0     # metres driven in the current mapping session (for autosave)
        self._odom_last: Optional[Tuple[float, float]] = None

        # TF
        self.tf_buffer = tf2_ros.Buffer(cache_time=Duration(seconds=15))
        self.tf_listener = tf2_ros.TransformListener(self.tf_buffer, self)

        # subscriptions
        map_qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                             reliability=ReliabilityPolicy.RELIABLE)
        sd = qos_profile_sensor_data
        self.create_subscription(OccupancyGrid, "/map", self._on_map, map_qos, callback_group=self.cb)
        self.create_subscription(LaserScan, "/scan", self._on_scan, sd, callback_group=self.cb)
        self.create_subscription(PathMsg, "/plan", self._on_plan, 5, callback_group=self.cb)
        self.create_subscription(Odometry, "/odom", self._on_odom, sd, callback_group=self.cb)
        self.create_subscription(Imu, "/imu/data_raw", lambda m: self._seen("imu"), sd, callback_group=self.cb)
        self.create_subscription(Image, RGB_TOPIC, self._on_rgb, sd, callback_group=self.cb)
        self.create_subscription(Image, DEPTH_TOPIC, self._on_depth, sd, callback_group=self.cb)
        self.create_subscription(CameraInfo, DEPTH_INFO_TOPIC, self._on_depth_info, sd, callback_group=self.cb)
        self.create_subscription(CameraInfo, RGB_INFO_TOPIC, self._on_rgb_info, sd, callback_group=self.cb)

        # publishers
        self.obstacle_pub = self.create_publisher(PointCloud2, "/oak/obstacle_points", sd)
        self.obstacle_mem_pub = self.create_publisher(PointCloud2, "/oak/obstacle_memory", sd)
        self.initpose_pub = self.create_publisher(PoseWithCovarianceStamped, "/initialpose", 1)
        self.cmd_pub = self.create_publisher(Twist, "/cmd_vel", 1)

        # Nav2 action clients
        if NAV2_MSGS_OK:
            self.nav_to_pose = ActionClient(self, NavigateToPose, "navigate_to_pose", callback_group=self.cb)
            self.follow_wps = ActionClient(self, FollowWaypoints, "follow_waypoints", callback_group=self.cb)
        else:
            self.nav_to_pose = self.follow_wps = None
            self._error("nav2_msgs is not installed in the container - navigation disabled")

        self.create_timer(INTEGRATE_PERIOD, self._integrate_tick, callback_group=self.cb)
        self.create_timer(1.0, self._mesh_tick, callback_group=self.cb)
        self.create_timer(0.2, self._obstacle_tick, callback_group=self.cb)
        self.create_timer(2.0, self._supervise_tick, callback_group=self.cb)
        log(f"ready - mode={self.mode} maps={MAPS_DIR} api=http://{API_HOST}:{API_PORT}")

    # ---------------------------------------------------------------- callbacks
    def _seen(self, key: str) -> None:
        self.last_seen[key] = time.time()

    def _error(self, msg: str) -> None:
        log("ERROR " + msg)
        with self.lock:
            self.errors = (self.errors + [f"{time.strftime('%H:%M:%S')} {msg}"])[-8:]

    def _on_map(self, msg: OccupancyGrid) -> None:
        self._seen("map")
        info = R.GridInfo(msg.info.width, msg.info.height, msg.info.resolution,
                          msg.info.origin.position.x, msg.info.origin.position.y)
        data = np.array(msg.data, dtype=np.int8)
        with self.lock:
            self.grid = (data, info)
            self.map_version += 1

    def _on_scan(self, msg: LaserScan) -> None:
        self._seen("scan")
        r = np.asarray(msg.ranges, dtype=np.float32)
        ang = msg.angle_min + np.arange(r.shape[0], dtype=np.float32) * msg.angle_increment
        ok = np.isfinite(r) & (r > max(msg.range_min, 0.05)) & (r < min(msg.range_max, 12.0))
        r, ang = r[ok], ang[ok]
        if r.shape[0] > 360:
            sel = np.linspace(0, r.shape[0] - 1, 360).astype(int)
            r, ang = r[sel], ang[sel]
        pts = np.stack([r * np.cos(ang), r * np.sin(ang), np.zeros_like(r)], axis=1)
        base = self._tf_points(pts, msg.header.frame_id, "base_footprint", None)
        world = self._tf_points(pts, msg.header.frame_id, "map", None)
        with self.lock:
            if base is not None:
                self.scan_base_xy = base[:, :2]
                self.scan_buf.append((_stamp_sec(msg.header.stamp), msg.header.stamp, base[:, :2].copy()))
            if world is not None:
                self.scan_map_xy = world[:, :2]

    def _on_plan(self, msg: PathMsg) -> None:
        xy = np.array([[p.pose.position.x, p.pose.position.y] for p in msg.poses], dtype=np.float32)
        if xy.shape[0] > 300:
            xy = xy[np.linspace(0, xy.shape[0] - 1, 300).astype(int)]
        with self.lock:
            self.plan_xy = xy

    def _on_odom(self, msg: Odometry) -> None:
        self._seen("odom")
        self.odom_ang_vel = abs(msg.twist.twist.angular.z)
        x, y = msg.pose.pose.position.x, msg.pose.pose.position.y
        if self._odom_last is not None and math.isfinite(x) and math.isfinite(y):
            step = math.hypot(x - self._odom_last[0], y - self._odom_last[1])
            if step < 0.5:  # ignore odometry resets / jumps
                self._mapping_travel += step
        self._odom_last = (x, y)

    def _on_rgb(self, msg: Image) -> None:
        self._seen("oak_rgb")
        self.last_rgb = msg
        self.rgb_buf.append(msg)

    def _on_depth(self, msg: Image) -> None:
        self._seen("oak_depth")
        self.last_depth = msg
        self.depth_buf.append(msg)

    def _on_depth_info(self, msg: CameraInfo) -> None:
        self.depth_info = msg

    def _on_rgb_info(self, msg: CameraInfo) -> None:
        self.rgb_info = msg

    def _age(self, key: str) -> Optional[float]:
        t = self.last_seen.get(key)
        return None if t is None else round(time.time() - t, 2)

    # ---------------------------------------------------------------- TF helpers
    def _lookup(self, target: str, source: str, stamp) -> Optional[Tuple[np.ndarray, np.ndarray]]:
        try:
            when = Time.from_msg(stamp) if stamp is not None else Time()
            tf = self.tf_buffer.lookup_transform(target, source, when, timeout=Duration(seconds=0.05))
        except Exception:
            if stamp is None:
                return None
            try:
                tf = self.tf_buffer.lookup_transform(target, source, Time())
            except Exception:
                return None
        t = tf.transform.translation
        q = tf.transform.rotation
        return quat_to_matrix(q.x, q.y, q.z, q.w), np.array([t.x, t.y, t.z])

    def _tf_points(self, pts: np.ndarray, source: str, target: str, stamp) -> Optional[np.ndarray]:
        rt = self._lookup(target, source, stamp)
        return None if rt is None else transform_points(pts, rt[0], rt[1])

    def robot_pose(self) -> Optional[Tuple[float, float, float]]:
        try:
            tf = self.tf_buffer.lookup_transform("map", "base_footprint", Time())
        except Exception:
            return None
        t = tf.transform.translation
        return t.x, t.y, yaw_from_quat(tf.transform.rotation)

    def _lookup_strict(self, target: str, source: str, stamp) -> Optional[np.ndarray]:
        """4x4 transform at exactly `stamp` (no fallback to the latest TF: a wrong pose smears the model)."""
        try:
            tf = self.tf_buffer.lookup_transform(target, source, Time.from_msg(stamp), timeout=Duration(seconds=0.05))
        except Exception:
            return None
        t, q = tf.transform.translation, tf.transform.rotation
        T = np.eye(4)
        T[:3, :3] = quat_to_matrix(q.x, q.y, q.z, q.w)
        T[:3, 3] = (t.x, t.y, t.z)
        return T

    # ---------------------------------------------------------------- 3D integration
    def _depth_frame(self, step: int, max_range: float):
        """Latest depth -> (points in optical frame, pixel coords, depth msg) or None (obstacle cloud)."""
        depth_msg, info = self.last_depth, self.depth_info or self.rgb_info
        if depth_msg is None or info is None or time.time() - self.last_seen.get("oak_depth", 0) > 1.5:
            return None
        depth = image_to_numpy(depth_msg)
        if depth is None or depth.ndim != 2:
            return None
        k = info.k
        sx, sy = depth.shape[1] / float(info.width or depth.shape[1]), depth.shape[0] / float(info.height or depth.shape[0])
        pts, pix = depth_to_points(depth, k[0] * sx, k[4] * sy, k[2] * sx, k[5] * sy, step=step,
                                   min_range=0.2, max_range=max_range)
        return pts, pix, depth_msg, depth.shape

    def _pick_depth(self):
        """Newest depth frame that is at least TF_SETTLE_SEC old, so its exact-stamp TF is available."""
        now = _stamp_sec(self.get_clock().now().to_msg())
        frames = list(self.depth_buf)
        for msg in reversed(frames):
            age = now - _stamp_sec(msg.header.stamp)
            if age >= TF_SETTLE_SEC or age < -1.0 or age > 30.0:  # clock mismatch -> just use the frame
                return msg
        return None

    def _pick_rgb(self, stamp_sec: float) -> Optional[Image]:
        best, best_dt = None, 1e9
        for msg in list(self.rgb_buf):
            dt = abs(_stamp_sec(msg.header.stamp) - stamp_sec)
            if dt < best_dt:
                best, best_dt = msg, dt
        return best if best_dt <= RGB_SYNC_SEC else None

    def _scan_at(self, stamp_sec: float):
        """Lidar scan closest in time (robot frame) and the robot pose at that scan, for keyframes."""
        best, best_dt = None, 1e9
        for item in list(self.scan_buf):
            dt = abs(item[0] - stamp_sec)
            if dt < best_dt:
                best, best_dt = item, dt
        if best is None or best_dt > 0.15:
            return None, None
        T = self._lookup_strict("map", "base_footprint", best[1])
        if T is None:
            return None, None
        return best[2], (float(T[0, 3]), float(T[1, 3]), math.atan2(T[1, 0], T[0, 0]))

    def _integrate_tick(self) -> None:
        """Frame gate + fusion. A frame enters the model only when: its RGB is time-synced, the TF at its
        exact stamp exists, the robot is not spinning fast, and its depth agrees with the lidar map."""
        try:
            with self.lock:
                mode = self.mode
            if mode != "mapping":
                return
            depth_msg = self._pick_depth()
            info = self.depth_info or self.rgb_info
            if depth_msg is None or info is None or depth_msg is self._last_depth_used:
                return
            if time.time() - self.last_seen.get("oak_depth", 0) > 1.5:
                return
            self._last_depth_used = depth_msg
            if self.odom_ang_vel > MAX_SPIN:
                self.gate["rejected_spin"] += 1
                return
            pose = self.robot_pose()
            if pose is None:
                return
            moved = True
            if self.last_integrated_pose is not None:
                lx, ly, lyaw = self.last_integrated_pose
                dyaw = abs((pose[2] - lyaw + math.pi) % (2 * math.pi) - math.pi)
                moved = math.hypot(pose[0] - lx, pose[1] - ly) > 0.04 or dyaw > math.radians(4)
            if not moved and time.time() - self.last_integrate_ts < 8.0:
                return

            T = self._lookup_strict("map", depth_msg.header.frame_id, depth_msg.header.stamp)
            if T is None:
                self.gate["no_tf"] += 1
                return
            depth = image_to_numpy(depth_msg)
            if depth is None or depth.ndim != 2:
                return
            k = info.k
            sx = depth.shape[1] / float(info.width or depth.shape[1])
            sy = depth.shape[0] / float(info.height or depth.shape[0])
            pts, pix, inc = scene3d.depth_to_points_filtered(depth, k[0] * sx, k[4] * sy, k[2] * sx, k[5] * sy,
                                                              step=4, max_range=DEPTH_MAX_M)
            if pts.shape[0] < 50:
                return
            stamp = _stamp_sec(depth_msg.header.stamp)
            colors = np.full((pts.shape[0], 3), 150, np.uint8)
            if time.time() - self.last_seen.get("oak_rgb", 0) < 2.0:  # RGB alive -> require a synced frame
                rgb_msg = self._pick_rgb(stamp)
                rgb = image_to_numpy(rgb_msg) if rgb_msg is not None else None
                if rgb is None or rgb.ndim != 3:
                    self.gate["no_rgb_sync"] += 1
                    return
                vy = (pix[:, 0] * rgb.shape[0] / depth.shape[0]).astype(int).clip(0, rgb.shape[0] - 1)
                ux = (pix[:, 1] * rgb.shape[1] / depth.shape[1]).astype(int).clip(0, rgb.shape[1] - 1)
                colors = rgb[vy, ux].astype(np.uint8)
            world = (pts @ T[:3, :3].T + T[:3, 3]).astype(np.float32)

            layers = self.get_layers()
            residual, _ = scene3d.lidar_consistency(world, layers)
            self.gate["last_residual"] = None if residual is None else round(residual, 3)
            if residual is not None and residual > MAX_LIDAR_RESIDUAL:
                self.gate["rejected_residual"] += 1
                return
            self.scene.add_frame(world, colors, T[:3, 3].copy(), inc, layers)
            scan, scan_pose = self._scan_at(stamp)
            self.keyframes.add(pts, colors, inc, T, scan, scan_pose)
            self.gate["accepted"] += 1
            self.last_integrated_pose = pose
            self.last_integrate_ts = time.time()
        except Exception as exc:
            self._error(f"integrate: {exc}")
            traceback.print_exc()

    def _suppress_fn(self, layers: Optional[map2d.MapLayers]):
        """Mesh triangles hidden in the browser model: floor-level ones (the floor is a textured plane)
        and those on lidar walls (walls are extruded from the 2D map)."""
        def suppress(pos: np.ndarray) -> np.ndarray:
            hide = pos[:, 2] < 0.03
            if layers is not None:
                r, c, inside = layers.cell_of(pos[:, :2].astype(np.float64))
                hide |= inside & (layers.wall_dist[r, c] < 0.07)
            return hide
        return suppress

    def _mesh_tick(self) -> None:
        if not self._mesh_guard.acquire(blocking=False):
            return
        try:
            with self.lock:
                mode = self.mode
            if mode == "mapping":
                self.scene.update_meshes(self._suppress_fn(self.get_layers()), max_blocks=250)
        except Exception as exc:
            self._error(f"mesh: {exc}")
            traceback.print_exc()
        finally:
            self._mesh_guard.release()

    # ---------------------------------------------------------------- 2D display layers
    def get_layers(self, max_age: float = 2.5) -> Optional[map2d.MapLayers]:
        """Cleaned map + vector walls, rebuilt at most every `max_age` s when /map (or, while mapping,
        the camera height evidence) changed."""
        with self.lock:
            grid, mver, mode = self.grid, self.map_version, self.mode
        if grid is None:
            return None
        with self._layers_lock:
            key_ver, built = self._layers_key
            stale = key_ver != mver or (mode == "mapping" and time.time() - built > 6.0)
            if self._layers is not None and max_age > 0 and (not stale or time.time() - built < max_age):
                return self._layers
            data, info = grid
            # walls vs furniture needs the camera height evidence of this mapping session; a loaded map
            # serves the split stored with it (see scene_layers)
            if mode == "mapping":
                low = self.scene.columns.low_top
            else:
                sv = self._saved(self.active_map)
                low = sv["low_top"] if sv else None
            self._layers = map2d.build_layers(data, info.width, info.height, info.resolution, info.origin_x,
                                              info.origin_y, with_frontiers=(mode == "mapping"), low_top=low)
            self._layers_key = (mver, time.time())
            self.layers_version += 1
            return self._layers

    def _odom_pose(self):
        """Latest odom -> base_footprint as ((x, y, yaw), stamp msg), or (None, None)."""
        try:
            tf = self.tf_buffer.lookup_transform("odom", "base_footprint", Time())
        except Exception:
            return None, None
        t = tf.transform.translation
        return (t.x, t.y, yaw_from_quat(tf.transform.rotation)), tf.header.stamp

    def _obstacle_tick(self) -> None:
        """Camera obstacles (6-45 cm above the floor) for exploration and Nav2.

        The OAK cannot see the last ~0.3 m in front of the bumper (see explore.ObstacleMemory), so each
        frame's obstacles go into a memory in the odom frame; exploration and Nav2 use the memory, and
        a low object stays known while the robot drives up to it."""
        try:
            now = time.time()
            # During turns the yaw lags: obstacles would be smeared as ghosts onto open floor
            steady = self.odom_ang_vel <= 0.25 and (now - self._last_turn_cmd_ts) > 0.35
            frame = self._depth_frame(step=8, max_range=3.0)
            if frame is not None and steady:
                pts, _, depth_msg, _ = frame
                fid, stamp = depth_msg.header.frame_id, depth_msg.header.stamp
                self.obstacle_pub.publish(make_cloud(pts, fid, stamp))
                cam = self._lookup("odom", fid, stamp)
                base_pts = self._tf_points(pts, fid, "base_footprint", None)  # static: heights above floor
                if cam is not None and base_pts is not None and base_pts.shape[0]:
                    keep = ((base_pts[:, 2] >= 0.06) & (base_pts[:, 2] <= 0.45)
                            & ((base_pts[:, 0] ** 2 + base_pts[:, 1] ** 2) <= 1.8 ** 2))
                    odom_xy = transform_points(pts[keep], cam[0], cam[1])[:, :2]
                    odom_xy = odom_xy[speckle_mask(base_pts[keep, :2])]
                    fwd = cam[0][:, 2]  # optical z axis = viewing direction
                    self.oak_memory.update(odom_xy, now, (float(cam[1][0]), float(cam[1][1])),
                                           math.atan2(fwd[1], fwd[0]))
            pose, pose_stamp = self._odom_pose()
            if pose is None:
                return
            self.oak_memory.prune(now, pose)
            base_xy = to_body(self.oak_memory.points(), pose)
            with self.lock:
                self.oak_obs_base_xy = base_xy
                self.oak_obs_ts = now
            cloud = np.zeros((base_xy.shape[0], 3), np.float32)
            cloud[:, :2] = base_xy
            cloud[:, 2] = 0.15  # inside the costmap's 6-45 cm obstacle band
            self.obstacle_mem_pub.publish(make_cloud(cloud, "base_footprint", pose_stamp))
        except Exception as exc:
            self._error(f"obstacles: {exc}")

    def remember_stuck_here(self) -> None:
        """Marks the spot just past the front bumper as an obstacle for 30 s: the robot got stuck there on
        something its sensors may not see (a cable, a door threshold, a very low box)."""
        pose, _ = self._odom_pose()
        if pose is not None:
            self.oak_memory.inject(to_world(stuck_marker_points(), pose), time.time())

    # ---------------------------------------------------------------- supervision
    def _supervise_tick(self) -> None:
        # keep the OAK driver alive while wanted (it may lose a race with the web backend's direct access)
        if self.oak_wanted and time.time() > self.oak_restart_after:
            rgb_age = self._age("oak_rgb")
            alive = self.procs.owned_running("oak") or ProcessManager.any_running("__node:=oak")
            if not alive or (rgb_age is not None and rgb_age > 20.0) or (rgb_age is None and alive and
                                                                          time.time() > self.oak_restart_after + 45):
                log("OAK driver not delivering frames - (re)starting")
                threading.Thread(target=self.start_oak, daemon=True).start()
                self.oak_restart_after = time.time() + 45.0

    def start_oak(self) -> None:
        self.oak_wanted = True
        self.procs.stop("oak", patterns=["__node:=oak", "oak_ros.launch"])
        self.last_seen.pop("oak_rgb", None)
        self.procs.start("oak", f"ros2 launch {OAK_LAUNCH}")
        self.oak_restart_after = time.time() + 45.0

    def stop_oak(self) -> None:
        self.oak_wanted = False
        self.procs.stop("oak", patterns=["__node:=oak", "oak_ros.launch"])

    def _start_slam(self) -> None:
        self.procs.stop("slam", patterns=["slam_toolbox"])
        self.procs.start("slam", "ros2 launch slam_toolbox online_async_launch.py use_sim_time:=false "
                                 f"slam_params_file:={SLAM_PARAMS}")

    def _stop_nav(self) -> None:
        self.cancel_navigation("ניווט הופסק בעקבות החלפת מצב")
        self.procs.stop("nav", patterns=NAV_NODE_PATTERNS)

    def _start_nav(self) -> None:
        self.procs.stop("nav", patterns=NAV_NODE_PATTERNS)
        self.procs.start("nav", "ros2 launch nav2_bringup navigation_launch.py use_sim_time:=false "
                                f"autostart:=true params_file:={NAV2_PARAMS}")

    def nav_running(self) -> bool:
        return self.procs.owned_running("nav") or ProcessManager.any_running("bt_navigator")

    # ---------------------------------------------------------------- modes & maps
    def _reset_scene(self) -> None:
        """New empty 3D model + keyframes (a running refine of the previous session stops itself)."""
        with self._mesh_guard:
            self.scene = scene3d.Scene(VOXEL_SIZE)
            self.session_gen += 1
            self.keyframes.clear()
            for k in self.gate:
                self.gate[k] = None if k == "last_residual" else 0
            self._live_pts_cache = (None, None, None)

    AUTOSAVE_KEEP = 3

    def _autosave_mapping(self) -> Optional[str]:
        """Saves the live (unsaved) mapping before it is discarded by 'new mapping' or 'load map'.
        Returns the saved name, or None when there was nothing worth saving."""
        with self.lock:
            grid, mode = self.grid, self.mode
        if mode != "mapping" or grid is None:
            return None
        data, info = grid
        area = float(np.count_nonzero((data >= 0) & (data < 50))) * info.resolution ** 2
        if area < 1.0 or self._mapping_travel < 1.0 or time.time() - self._last_mapping_save < 15.0:
            return None  # nothing mapped beyond the first scans (robot barely moved), or just saved
        name = time.strftime("שמירה אוטומטית %d.%m %H:%M")
        try:
            res = self.save_map(name)
        except Exception as exc:
            self._error(f"autosave: {exc}")
            return None
        if not res.get("ok"):
            return None
        autos = [d for d in MAPS_DIR.iterdir() if d.is_dir() and (d / "meta.json").exists()
                 and json.loads((d / "meta.json").read_text(encoding="utf-8")).get("autosave")]
        meta_path = MAPS_DIR / res["id"] / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["autosave"] = True
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        autos = sorted(autos, key=lambda d: d.stat().st_mtime, reverse=True)
        for old in autos[self.AUTOSAVE_KEEP - 1:]:
            if old.name != res["id"] and old.name != self.active_map:
                shutil.rmtree(old, ignore_errors=True)
                self._saved_cache.pop(old.name, None)
        self._maps_cache = (0.0, [])
        log(f"autosaved mapping as {res['id']} ({area:.1f} m2)")
        return name

    def start_mapping(self, reset: bool) -> Dict[str, Any]:
        autosaved = self._autosave_mapping() if reset else None
        self._stop_nav()
        self.procs.stop("loc", patterns=LOC_NODE_PATTERNS)
        if reset or not ProcessManager.any_running("slam_toolbox"):
            self._start_slam()
        with self.lock:
            fresh = reset or self.mode != "mapping"
            if fresh:
                self.grid = None
                self.map_version += 1
            self.mode = "mapping"
            self.active_map = None
            self.waypoints = []
            self.last_integrated_pose = None
            if fresh:
                self._mapping_travel = 0.0
        if fresh:
            self._reset_scene()
            with self._layers_lock:
                self._layers = None
        if not self.oak_wanted or not ProcessManager.any_running("__node:=oak"):
            threading.Thread(target=self.start_oak, daemon=True).start()
        msg = "מיפוי חדש התחיל" if reset else "המיפוי ממשיך"
        if autosaved:
            msg += f". המיפוי הקודם נשמר בשם '{autosaved}'"
        return {"ok": True, "message": msg}

    def list_maps(self) -> List[Dict[str, Any]]:
        ts, cached = self._maps_cache
        if time.time() - ts < 3.0:
            return cached
        out = []
        for d in sorted(MAPS_DIR.iterdir() if MAPS_DIR.exists() else [], key=lambda p: p.stat().st_mtime, reverse=True):
            meta_path = d / "meta.json"
            if not d.is_dir() or d.name.startswith(".") or not meta_path.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            out.append({"id": d.name, "name": meta.get("name", d.name), "created_at": meta.get("created_at", ""),
                        "voxels": meta.get("triangles", meta.get("voxels", 0)),
                        "waypoints": len(meta.get("waypoints", [])), "area_m2": meta.get("area_m2"),
                        "has_scene": (d / "scene.bin.gz").exists(), "scene_refined": bool(meta.get("scene_refined"))})
        self._maps_cache = (time.time(), out)
        return out

    def _saved(self, map_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """Files of a saved map, cached until its meta.json changes (meta is always written last)."""
        if not map_id:
            return None
        d = MAPS_DIR / safe_name(map_id)
        meta_path = d / "meta.json"
        if not meta_path.exists():
            return None
        mtime = meta_path.stat().st_mtime
        hit = self._saved_cache.get(d.name)
        if hit is not None and hit["mtime"] == mtime:
            return hit
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        sv: Dict[str, Any] = {"id": d.name, "dir": d, "mtime": mtime, "meta": meta,
                              "version": int(mtime * 1000) & 0x7FFFFFFF}
        sv["grid"] = load_saved_grid(d)
        classes = wall_mask = None
        if (d / "masks.npz").exists():
            with np.load(d / "masks.npz") as z:
                classes, wall_mask = z["classes"], z["wall_mask"].astype(bool)
        sv["classes"], sv["wall_mask"] = classes, wall_mask
        sv["layers_json"] = json.loads((d / "layers.json").read_text(encoding="utf-8")) \
            if (d / "layers.json").exists() else None
        sv["floor_meta"] = json.loads((d / "floor.json").read_text(encoding="utf-8")) \
            if (d / "floor.json").exists() else None
        sv["low_top"] = None
        if classes is not None and sv["grid"] is not None:
            info = sv["grid"][1]
            low = (classes == map2d.WALL) & ~wall_mask

            def low_top(xy: np.ndarray, low=low, info=info) -> np.ndarray:
                c = np.floor((xy[:, 0] - info.origin_x) / info.resolution).astype(np.int64)
                r = np.floor((xy[:, 1] - info.origin_y) / info.resolution).astype(np.int64)
                ok = (r >= 0) & (r < low.shape[0]) & (c >= 0) & (c < low.shape[1])
                out = np.full(xy.shape[0], np.nan, np.float32)
                hit = np.zeros(xy.shape[0], bool)
                hit[ok] = low[r[ok], c[ok]]
                out[hit] = 0.5
                return out
            sv["low_top"] = low_top
        self._saved_cache[d.name] = sv
        return sv

    @staticmethod
    def _write_atomic(path: Path, data: bytes) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def _write_scene_files(self, d: Path, scene: "scene3d.Scene") -> None:
        self._write_atomic(d / "scene.bin.gz", scene3d.gzip_bytes(scene.blocks_blob(0)))
        fl = scene.floor.image()
        if fl is not None:
            self._write_atomic(d / "floor.png", scene3d.png_bytes(fl[0]))
            self._write_atomic(d / "floor.json", json.dumps(fl[1]).encode())

    def _write_preview_iso(self, d: Path, scene: "scene3d.Scene", layers: Optional[map2d.MapLayers]) -> None:
        _, blocks = scene3d.unpack_blob(scene.blocks_blob(0))
        info = None if layers is None else R.GridInfo(layers.width, layers.height, layers.resolution,
                                                      layers.origin_x, layers.origin_y)
        fl = scene.floor.image()
        jpg = self._preview_jpeg(blocks, None if layers is None else layers.classes,
                                 None if layers is None else layers.wall_mask, info, fl, "iso", 0.0, 640, 360, None)
        self._write_atomic(d / "preview_iso.jpg", jpg)

    def _map_id_for(self, name: str) -> str:
        """Saving under a name that already exists overwrites that map; otherwise a new ASCII id."""
        name = name.strip()
        if name:
            for m in self.list_maps():
                if m["name"] == name:
                    return m["id"]
        sid = ascii_id(name)
        base, n = sid, 2
        while (MAPS_DIR / sid).exists():
            sid, n = f"{base}_{n}", n + 1
        return sid

    def save_map(self, name: str) -> Dict[str, Any]:
        self._maps_cache = (0.0, [])
        sid = self._map_id_for(name)
        with self.lock:
            grid, mode, active = self.grid, self.mode, self.active_map
            waypoints = list(self.waypoints)
        if grid is None:
            return {"ok": False, "message": "אין עדיין מפה דו-ממדית (/map) לשמירה. ודא ש-SLAM רץ ושהרובוט זז מעט."}
        d = MAPS_DIR / sid
        d.mkdir(parents=True, exist_ok=True)
        data, info = grid
        R.write_pgm_yaml(data, info, d / "map.pgm", d / "map.yaml")
        layers = self.get_layers(max_age=0.0)
        if layers is not None:
            lj = layers.to_json()
            lj["frontiers"] = []
            lj["wall_height"] = WALL_HEIGHT
            (d / "layers.json").write_text(json.dumps(lj), encoding="utf-8")
            np.savez_compressed(d / "masks.npz", classes=layers.classes, wall_mask=layers.wall_mask)
            (d / "raster.png").write_bytes(scene3d.png_bytes(map2d.classes_png(layers)))
        area = float(np.count_nonzero((data >= 0) & (data < 50))) * info.resolution ** 2
        old_meta: Dict[str, Any] = {}
        if (d / "meta.json").exists():
            try:
                old_meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except Exception:
                pass
        meta = {"name": name.strip() or sid, "id": sid, "created_at": time.strftime("%Y-%m-%d %H:%M"),
                "voxel_size": VOXEL_SIZE, "waypoints": waypoints, "area_m2": round(area, 1),
                "resolution": info.resolution, "wall_height": WALL_HEIGHT}
        refine_files: List[Path] = []
        if mode == "mapping":
            self._last_mapping_save = time.time()
            scene = self.scene
            with self._mesh_guard:
                scene.remesh_all(self._suppress_fn(layers))
            self._write_scene_files(d, scene)
            meta.update(triangles=scene.triangles, scene_epoch=scene.epoch, scene_version=scene.mesh_version,
                        frames=scene.stats["frames"], scene_refined=False)
            refine_files = self.keyframes.files()
        else:
            # localization: the 3D model is the loaded map's, keep (or copy) it
            src = MAPS_DIR / active if active else None
            if src is not None and src.resolve() != d.resolve():
                for fn in ("scene.bin.gz", "floor.png", "floor.json", "preview_iso.jpg"):
                    if (src / fn).exists():
                        shutil.copy2(src / fn, d / fn)
            src_meta = (self._saved(active) or {}).get("meta", {}) if active else old_meta
            for k in ("triangles", "scene_epoch", "scene_version", "frames", "scene_refined", "refine"):
                if k in src_meta:
                    meta[k] = src_meta[k]
        meta["voxels"] = meta.get("triangles", 0)
        try:
            if layers is not None:
                img, _ = map2d.render_layers(layers, target_px=480)
                (d / "preview_2d.jpg").write_bytes(R.encode_jpeg(img, 82))
            if mode == "mapping":
                self._write_preview_iso(d, self.scene, layers)
        except Exception as exc:
            self._error(f"preview: {exc}")
            traceback.print_exc()
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        self._saved_cache.pop(sid, None)
        self._maps_cache = (0.0, [])
        with self.lock:
            if self.mode == "localization":
                self.active_map = sid
        tri = int(meta.get("triangles", 0))
        log(f"saved map {sid}: {tri} triangles, {area:.1f} m2, {len(refine_files)} keyframes")
        msg = f"המפה '{meta['name']}' נשמרה ({area:.0f} מ\"ר)"
        if len(refine_files) >= 5 and layers is not None:
            threading.Thread(target=self._refine_worker, args=(sid, refine_files, layers, self.session_gen),
                             daemon=True, name="refine").start()
            msg += ". המודל התלת-ממדי מחודד ברקע"
        return {"ok": True, "id": sid, "message": msg}

    def _refine_worker(self, sid: str, files: List[Path], layers: map2d.MapLayers, gen: int) -> None:
        """Re-fuses the saved session with every keyframe re-aligned to the final 2D map, then replaces
        the saved 3D files. Runs at low priority next to the live mapping."""
        self.refine = {"state": "running", "progress": 0.0, "map_id": sid, "report": None}
        try:
            try:
                os.nice(5)
            except Exception:
                pass

            def progress(p: float) -> None:
                self.refine["progress"] = round(p, 3)

            scene, report = scene3d.refuse_keyframes(files, layers, VOXEL_SIZE, progress=progress,
                                                     should_stop=lambda: self.session_gen != gen)
            scene.remesh_all(self._suppress_fn(layers))
            d = MAPS_DIR / sid
            meta_path = d / "meta.json"
            if not meta_path.exists():
                raise RuntimeError("the map was deleted")
            self._write_scene_files(d, scene)
            try:
                self._write_preview_iso(d, scene, layers)
            except Exception as exc:
                self._error(f"preview: {exc}")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta.update(triangles=scene.triangles, voxels=scene.triangles, scene_epoch=scene.epoch,
                        scene_version=scene.mesh_version, scene_refined=True, refine=report)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            self._saved_cache.pop(sid, None)
            self._maps_cache = (0.0, [])
            self.refine = {"state": "done", "progress": 1.0, "map_id": sid, "report": report}
            log(f"refined map {sid}: {report}")
        except InterruptedError:
            self.refine = {"state": "idle", "progress": 0.0, "map_id": sid, "report": None}
        except Exception as exc:
            self._error(f"refine {sid}: {exc}")
            traceback.print_exc()
            self.refine = {"state": "failed", "progress": 0.0, "map_id": sid, "report": str(exc)}

    def delete_map(self, map_id: str) -> Dict[str, Any]:
        d = MAPS_DIR / safe_name(map_id)
        if not d.is_dir() or d.resolve().parent != MAPS_DIR.resolve():
            return {"ok": False, "message": "המפה לא נמצאה"}
        if self.active_map == d.name:
            return {"ok": False, "message": "לא ניתן למחוק את המפה הפעילה. עבור קודם למיפוי חדש."}
        shutil.rmtree(d)
        self._saved_cache.pop(d.name, None)
        self._maps_cache = (0.0, [])
        return {"ok": True, "message": "המפה נמחקה"}

    def load_map(self, map_id: str) -> Dict[str, Any]:
        d = MAPS_DIR / safe_name(map_id)
        if not (d / "map.yaml").exists():
            return {"ok": False, "message": "המפה לא נמצאה"}
        autosaved = self._autosave_mapping()
        sv = self._saved(d.name)
        meta = sv["meta"] if sv else {}
        grid = load_saved_grid(d)
        # map_server gets an ASCII path (older maps may have Hebrew folder names)
        stage = Path("/tmp/ugv_active_map")
        stage.mkdir(parents=True, exist_ok=True)
        yaml_txt = (d / "map.yaml").read_text(encoding="utf-8")
        img = re.search(r"^image:\s*(.+)$", yaml_txt, flags=re.M)
        img_name = img.group(1).strip() if img else "map.pgm"
        shutil.copy2(d / img_name, stage / "map.pgm")
        (stage / "map.yaml").write_text(re.sub(r"^image:.*$", "image: map.pgm", yaml_txt, flags=re.M),
                                        encoding="utf-8")

        self._stop_nav()
        self.procs.stop("slam", patterns=["slam_toolbox"])
        self.procs.stop("loc", patterns=LOC_NODE_PATTERNS)
        self.procs.start("loc", "ros2 launch nav2_bringup localization_launch.py use_sim_time:=false "
                                f"autostart:=true params_file:={NAV2_PARAMS} map:={stage / 'map.yaml'}")
        self._reset_scene()  # the 3D model shown is the saved one (served from the map folder)
        with self.lock:
            self.mode = "localization"
            self.active_map = d.name
            self.grid = grid
            self.map_version += 1
            self.waypoints = [list(map(float, w)) for w in meta.get("waypoints", [])]
        with self._layers_lock:
            self._layers = None
        self._start_nav()
        if not ProcessManager.any_running("__node:=oak"):
            threading.Thread(target=self.start_oak, daemon=True).start()
        # AMCL needs a first guess: the place where mapping started (0,0,0) unless the user sets another
        threading.Thread(target=self._publish_initial_pose_when_ready, args=(0.0, 0.0, 0.0, 30.0), daemon=True).start()
        msg = (f"המפה '{meta.get('name', d.name)}' נטענה. הצב את הרובוט בנקודת ההתחלה של המיפוי, "
               "או סמן את מיקומו על המפה ('קבע מיקום').")
        if autosaved:
            msg = f"המיפוי שלא נשמר נשמר אוטומטית בשם '{autosaved}'. " + msg
        return {"ok": True, "message": msg}

    def _publish_initial_pose_when_ready(self, x: float, y: float, yaw: float, wait: float) -> None:
        deadline = time.time() + wait
        while time.time() < deadline and self.initpose_pub.get_subscription_count() == 0:
            time.sleep(0.5)
        time.sleep(1.0)
        for _ in range(3):
            self.set_initial_pose(x, y, yaw)
            time.sleep(0.5)
        # AMCL ignores an initial pose until it is active ("not yet in the active state"), and on
        # 2026-12-12 it stayed inactive after a lifecycle reply timed out: the UI only said "מאתחל...".
        # Keep sending the pose while AMCL gives no map->odom, and say so if it never comes up.
        with self.lock:
            my_map = self.active_map
        end = time.time() + 45.0
        while time.time() < end:
            with self.lock:
                if self.mode != "localization" or self.active_map != my_map:
                    return  # the user switched mode or map meanwhile
            if self._amcl_publishing():
                return
            self.set_initial_pose(x, y, yaw)
            time.sleep(3.0)
        if not self._amcl_publishing():
            self._error("AMCL gave no pose 45 s after loading the map")
            self._set_nav(state="failed", message="המיקום במפה (AMCL) לא עלה. הפעל מחדש את ROS (עמוד המערכת) "
                                                  "וטען את המפה שוב.")

    def _amcl_publishing(self, max_age: float = 3.0) -> bool:
        """True when AMCL publishes a fresh map->odom (a cached transform from SLAM does not count)."""
        try:
            tf = self.tf_buffer.lookup_transform("map", "odom", Time())
        except Exception:
            return False
        age = (self.get_clock().now() - Time.from_msg(tf.header.stamp)).nanoseconds * 1e-9
        return age < max_age  # AMCL stamps it slightly ahead (transform_tolerance), so age may be < 0

    def set_initial_pose(self, x: float, y: float, yaw: float) -> Dict[str, Any]:
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = "map"
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.pose.pose.position.x = float(x)
        msg.pose.pose.position.y = float(y)
        msg.pose.pose.orientation.z = math.sin(yaw / 2.0)
        msg.pose.pose.orientation.w = math.cos(yaw / 2.0)
        cov = [0.0] * 36
        cov[0] = cov[7] = 0.25 ** 2
        cov[35] = math.radians(15) ** 2
        msg.pose.covariance = cov
        self.initpose_pub.publish(msg)
        return {"ok": True, "message": "מיקום התחלתי נשלח ל-AMCL"}

    # ---------------------------------------------------------------- navigation
    def _pose_msg(self, x: float, y: float, yaw: float) -> PoseStamped:
        p = PoseStamped()
        p.header.frame_id = "map"
        p.header.stamp = self.get_clock().now().to_msg()
        p.pose.position.x = float(x)
        p.pose.position.y = float(y)
        p.pose.orientation.z = math.sin(yaw / 2.0)
        p.pose.orientation.w = math.cos(yaw / 2.0)
        return p

    def _ensure_nav(self, client: ActionClient) -> bool:
        if client is None:
            return False
        if client.server_is_ready():
            return True
        if not self.nav_running():
            self._set_nav(state="starting", message="מפעיל את Nav2 (עד ~30 שניות)")
            self._start_nav()
        return client.wait_for_server(timeout_sec=45.0)

    def _set_nav(self, **kw) -> None:
        with self.lock:
            self.nav.update(kw)

    def goto(self, x: float, y: float, yaw: Optional[float]) -> Dict[str, Any]:
        if yaw is None:
            pose = self.robot_pose()
            yaw = math.atan2(y - pose[1], x - pose[0]) if pose else 0.0
        self._nav_seq += 1
        seq = self._nav_seq
        self._set_nav(state="starting", goal=[x, y], patrol=False, loops=0, distance_remaining=None,
                      current_wp=None, total_wp=0, message="שולח יעד...")
        threading.Thread(target=self._run_goto, args=(seq, x, y, yaw), daemon=True).start()
        return {"ok": True, "message": f"נוסע ליעד ({x:.2f}, {y:.2f})"}

    def _run_goto(self, seq: int, x: float, y: float, yaw: float) -> None:
        if not self._ensure_nav(self.nav_to_pose):
            self._set_nav(state="failed", message="Nav2 לא עלה. בדוק /tmp/ugv_nav.log בקונטיינר")
            return
        if seq != self._nav_seq:
            return
        goal = NavigateToPose.Goal()
        goal.pose = self._pose_msg(x, y, yaw)

        def feedback(fb):
            if seq == self._nav_seq:
                self._set_nav(distance_remaining=round(float(fb.feedback.distance_remaining), 2))

        fut = self.nav_to_pose.send_goal_async(goal, feedback_callback=feedback)
        fut.add_done_callback(lambda f: self._on_goal_accepted(f, seq, "goto"))

    def follow(self, points: List[List[float]], loop: bool) -> Dict[str, Any]:
        pts = [[float(p[0]), float(p[1])] for p in points if len(p) >= 2]
        if not pts:
            return {"ok": False, "message": "לא הוגדרו נקודות ציון"}
        self._nav_seq += 1
        seq = self._nav_seq
        self._set_nav(state="starting", goal=pts[-1], patrol=bool(loop), loops=0, distance_remaining=None,
                      current_wp=0, total_wp=len(pts), message="שולח מסלול...")
        threading.Thread(target=self._run_follow, args=(seq, pts), daemon=True).start()
        return {"ok": True, "message": ("סיור מחזורי התחיל" if loop else "נסיעה במסלול התחילה") + f" ({len(pts)} נקודות)"}

    def _run_follow(self, seq: int, pts: List[List[float]]) -> None:
        if not self._ensure_nav(self.follow_wps):
            self._set_nav(state="failed", message="Nav2 לא עלה. בדוק /tmp/ugv_nav.log בקונטיינר")
            return
        if seq != self._nav_seq:
            return
        poses = []
        for i, (x, y) in enumerate(pts):
            nx, ny = pts[(i + 1) % len(pts)] if (i + 1 < len(pts) or self.nav.get("patrol")) else (x, y)
            yaw = math.atan2(ny - y, nx - x) if (nx, ny) != (x, y) else (poses[-1][2] if poses else 0.0)
            poses.append((x, y, yaw))
        goal = FollowWaypoints.Goal()
        goal.poses = [self._pose_msg(*p) for p in poses]

        def feedback(fb):
            if seq == self._nav_seq:
                self._set_nav(current_wp=int(fb.feedback.current_waypoint))

        fut = self.follow_wps.send_goal_async(goal, feedback_callback=feedback)
        fut.add_done_callback(lambda f: self._on_goal_accepted(f, seq, "follow", pts))

    def _on_goal_accepted(self, fut, seq: int, kind: str, pts=None) -> None:
        try:
            handle = fut.result()
        except Exception as exc:
            self._set_nav(state="failed", message=f"שליחת יעד נכשלה: {exc}")
            return
        if seq != self._nav_seq:
            handle.cancel_goal_async()
            return
        if not handle.accepted:
            self._set_nav(state="failed", message="Nav2 דחה את היעד (מחוץ למפה / בתוך מכשול?)")
            return
        self._goal_handle = handle
        self._set_nav(state="navigating", message="בדרך")
        handle.get_result_async().add_done_callback(lambda f: self._on_result(f, seq, kind, pts))

    def _on_result(self, fut, seq: int, kind: str, pts) -> None:
        if seq != self._nav_seq:
            return
        try:
            res = fut.result()
            status = res.status  # 4 succeeded, 5 canceled, 6 aborted
        except Exception as exc:
            self._set_nav(state="failed", message=str(exc))
            return
        missed = list(getattr(res.result, "missed_waypoints", []) or []) if kind == "follow" else []
        if status == 4 and kind == "follow" and self.nav.get("patrol"):
            with self.lock:
                self.nav["loops"] += 1
            self._set_nav(message=f"סבב {self.nav['loops']} הושלם" + (f" (דילג על {len(missed)})" if missed else ""))
            threading.Thread(target=self._run_follow, args=(seq, pts), daemon=True).start()
            return
        if status == 4:
            self._set_nav(state="succeeded", distance_remaining=0.0,
                          message="הגיע ליעד" + (f" (דילג על {len(missed)} נקודות)" if missed else ""))
        elif status == 5:
            self._set_nav(state="canceled", message="הניווט בוטל")
        else:
            self._set_nav(state="failed", message="הניווט נכשל (אין מסלול / הרובוט נתקע)")
        self._goal_handle = None

    def cancel_navigation(self, reason: str = "הניווט בוטל") -> Dict[str, Any]:
        self._nav_seq += 1
        handle = self._goal_handle
        self._goal_handle = None
        if handle is not None:
            try:
                handle.cancel_goal_async()
            except Exception:
                pass
        for _ in range(3):
            self.cmd_pub.publish(Twist())
        with self.lock:
            self.plan_xy = np.zeros((0, 2), np.float32)
            if self.nav["state"] in ("starting", "navigating"):
                self.nav.update(state="canceled", message=reason)
            self.nav["patrol"] = False
            self.nav["exploring"] = False
            if self.explore["active"]:
                self.explore.update(active=False, phase="stopped")
        return {"ok": True, "message": reason}

    # ---------------------------------------------------------------- autonomous exploration (direct reactive)
    EXPLORE_STOP_M = STOP_CLEARANCE_M       # 0.20 m (20 cm from front bumper)
    EXPLORE_CRUISE_MPS = 0.16               # steady straight forward speed (m/s)
    EXPLORE_SLOW_MPS = 0.11                 # gentle approach speed when < 38 cm from obstacle
    EXPLORE_TURN_RADS = 0.42                # gentle turn command (scaled in ros_link.py to ~25-30 deg/s)
    EXPLORE_TURN_FINE_RADS = 0.32           # finer turn rate for the last ~25 deg
    EXPLORE_TURN_STOP_TOL = 0.16            # ~9 deg lead angle to prevent turn overshoot

    def _send_vel(self, vx: float = 0.0, wz: float = 0.0) -> None:
        msg = Twist()
        msg.linear.x = float(vx)
        msg.angular.z = float(wz)
        if abs(wz) > 0.15:
            self._last_turn_cmd_ts = time.time()
        self.cmd_pub.publish(msg)

    def _stop_motors(self, settle_sec: float = 0.2) -> None:
        for _ in range(3):
            self._send_vel(0.0, 0.0)
            time.sleep(0.03)
        if settle_sec > 0.09:
            time.sleep(settle_sec - 0.09)

    def _live_obstacles_base(self) -> Tuple[np.ndarray, Optional[np.ndarray], Optional[float]]:
        with self.lock:
            scan_xy = self.scan_base_xy.copy()
            oak_fresh = (time.time() - self.oak_obs_ts) < 1.0
            oak_xy = self.oak_obs_base_xy.copy() if oak_fresh and self.oak_obs_base_xy.shape[0] else None
        return scan_xy, oak_xy, self._age("scan")

    def explore_start(self, max_minutes: float, return_home: bool, save_name: Optional[str]) -> Dict[str, Any]:
        """Direct reactive exploration: drives straight toward open/unmapped areas until 20 cm from
        an obstacle (LiDAR + OAK depth), stops, turns gently to the next open space, and repeats."""
        with self.lock:
            mode = self.mode
        if mode != "mapping":
            return {"ok": False, "message": "חקירה אוטומטית עובדת רק במצב מיפוי. התחל 'מיפוי חדש' קודם."}
        # Cancel any leftover Nav2 goal so Nav2 never competes on /cmd_vel while exploring directly
        handle = self._goal_handle
        self._goal_handle = None
        if handle is not None:
            try:
                handle.cancel_goal_async()
            except Exception:
                pass
        self._nav_seq += 1
        seq = self._nav_seq
        now = time.time()
        max_minutes = max(1.0, min(120.0, float(max_minutes)))
        with self.lock:
            self.plan_xy = np.zeros((0, 2), np.float32)
            self.explore = {"active": True, "started": now, "deadline": now + max_minutes * 60, "reached": 0,
                            "failed": 0, "frontiers": None, "phase": "starting", "saved_as": None,
                            "return_home": bool(return_home),
                            "save_name": None if save_name is None else save_name.strip()}
        self._set_nav(state="starting", goal=None, patrol=False, loops=0, distance_remaining=None,
                      current_wp=None, total_wp=0, exploring=True, message="מתחיל סריקה וחקירה אוטומטית...")
        if not self.oak_wanted or not ProcessManager.any_running("__node:=oak"):
            threading.Thread(target=self.start_oak, daemon=True).start()
        threading.Thread(target=self._explore_loop, args=(seq,), daemon=True, name="explore").start()
        return {"ok": True, "message": f"חקירה אוטומטית התחילה (עד {max_minutes:.0f} דקות)"}

    def _explore_set(self, **kw) -> None:
        with self.lock:
            self.explore.update(kw)

    def _nav_blocking(self, seq: int, x: float, y: float, yaw: float, timeout: float,
                      stall_sec: float = 20.0) -> str:
        """Sends one NavigateToPose goal and waits. Returns succeeded|failed|stuck|timeout|canceled."""
        if self.nav_to_pose is None or not self._ensure_nav(self.nav_to_pose):
            return "failed"
        goal = NavigateToPose.Goal()
        goal.pose = self._pose_msg(x, y, yaw)
        progress = {"best": None, "t": time.time()}

        def feedback(fb):
            if seq != self._nav_seq:
                return
            d = float(fb.feedback.distance_remaining)
            if d <= 0.01:  # not planned yet
                return
            self._set_nav(distance_remaining=round(d, 2))
            if progress["best"] is None or d < progress["best"] - 0.1:
                progress["best"], progress["t"] = d, time.time()

        fut = self.nav_to_pose.send_goal_async(goal, feedback_callback=feedback)
        t0 = time.time()
        while not fut.done():
            if seq != self._nav_seq or time.time() - t0 > 10:
                return "canceled" if seq != self._nav_seq else "failed"
            time.sleep(0.1)
        handle = fut.result()
        if not handle.accepted:
            return "failed"
        self._goal_handle = handle
        res_fut = handle.get_result_async()
        t0 = progress["t"] = time.time()
        while not res_fut.done():
            if seq != self._nav_seq:
                return "canceled"
            now = time.time()
            if now - t0 > timeout or now - progress["t"] > stall_sec:
                handle.cancel_goal_async()
                time.sleep(0.5)
                return "timeout" if now - t0 > timeout else "stuck"
            time.sleep(0.2)
        self._goal_handle = None
        status = res_fut.result().status
        return {4: "succeeded", 5: "canceled"}.get(status, "failed")

    def _explore_backup_if_tight(self, seq: int) -> None:
        """If the front bumper is closer than 13 cm to an obstacle and the rear is clear, back up gently."""
        scan_xy, oak_xy, scan_age = self._live_obstacles_base()
        if scan_age is None or scan_age > 1.2:
            return
        if front_bumper_clearance(scan_xy, oak_xy) >= 0.13 or rear_bumper_clearance(scan_xy) <= 0.20:
            return
        t0 = time.time()
        while seq == self._nav_seq and (time.time() - t0) < 0.75:
            scan_xy, oak_xy, scan_age = self._live_obstacles_base()
            if scan_age is None or scan_age > 1.2:
                break
            if front_bumper_clearance(scan_xy, oak_xy) >= 0.22 or rear_bumper_clearance(scan_xy) <= 0.16:
                break
            self._send_vel(-self.EXPLORE_SLOW_MPS, 0.0)
            time.sleep(0.05)
        self._stop_motors(0.20)

    EXPLORE_BACKOFF_M = 0.25                # how far to reverse after getting stuck

    def _explore_back_off(self, seq: int, max_m: float = EXPLORE_BACKOFF_M, max_sec: float = 3.5) -> float:
        """Reverses up to `max_m` while the lidar sees free space behind. Returns the distance reversed."""
        start = self.robot_pose()
        if start is None:
            return 0.0
        self._explore_set(phase="backing")
        self._set_nav(state="navigating", message="נתקע - נוסע אחורה כדי למצוא דרך אחרת...")
        t0 = last_move_t = time.time()
        moved = best = 0.0
        while seq == self._nav_seq and time.time() - t0 < max_sec:
            scan_xy, _, scan_age = self._live_obstacles_base()
            if scan_age is None or scan_age > 1.2 or rear_bumper_clearance(scan_xy) <= 0.10:
                break
            pose = self.robot_pose()
            if pose is not None:
                moved = math.hypot(pose[0] - start[0], pose[1] - start[1])
                if moved >= max_m:
                    break
                if moved > best + 0.02:
                    best, last_move_t = moved, time.time()
            if time.time() - last_move_t > 1.5:
                log("explore: cannot back off either")
                break  # stuck backwards too: stop instead of pushing
            self._send_vel(-self.EXPLORE_SLOW_MPS, 0.0)
            time.sleep(0.05)
        self._stop_motors(0.25)
        return moved

    def _explore_turn_to(self, seq: int, target_yaw: float, max_sec: float = 7.5) -> bool:
        """Turns gently in place toward `target_yaw` without overshooting. Returns False if canceled."""
        pose = self.robot_pose()
        if pose is None:
            return True
        err = wrap_angle(target_yaw - pose[2])
        if abs(err) <= self.EXPLORE_TURN_STOP_TOL:
            return True
        self._explore_set(phase="turning")
        t0 = time.time()
        last_yaw = pose[2]
        last_move_t = t0
        stalled = False
        while seq == self._nav_seq and time.time() < self.explore["deadline"] and (time.time() - t0) < max_sec:
            pose = self.robot_pose()
            if pose is None:
                break
            err = wrap_angle(target_yaw - pose[2])
            if abs(err) <= self.EXPLORE_TURN_STOP_TOL:
                break
            if abs(wrap_angle(pose[2] - last_yaw)) >= math.radians(3.0):
                last_yaw = pose[2]
                last_move_t = time.time()
            elif (time.time() - last_move_t) > 2.4:
                stalled = True  # tracks push but the robot does not turn
                break
            rate = self.EXPLORE_TURN_FINE_RADS if abs(err) < math.radians(25.0) else self.EXPLORE_TURN_RADS
            self._send_vel(0.0, rate if err > 0.0 else -rate)
            time.sleep(0.05)
        self._stop_motors(0.25)  # let rf2o, SLAM and OAK settle on the new heading
        if stalled and seq == self._nav_seq:
            log("explore: stuck while turning - backing off")
            self._explore_back_off(seq, max_m=0.15)
        return seq == self._nav_seq

    def _explore_cruise_leg(self, seq: int, goal_xy: Tuple[float, float],
                            max_sec: float = 18.0) -> Tuple[str, float]:
        """Drives straight forward toward `goal_xy` until within 20 cm of an obstacle or at `goal_xy`."""
        start_pose = self.robot_pose()
        if start_pose is None:
            return "no_pose", 0.0
        sx, sy, _ = start_pose
        gx, gy = goal_xy
        self._explore_set(phase="driving")
        t0 = time.time()
        best_prog = 0.0
        last_prog_t = t0

        while seq == self._nav_seq and time.time() < self.explore["deadline"] and (time.time() - t0) < max_sec:
            pose = self.robot_pose()
            scan_xy, oak_xy, scan_age = self._live_obstacles_base()
            if pose is None or scan_age is None or scan_age > 1.2:
                self._send_vel(0.0, 0.0)
                time.sleep(0.1)
                continue

            x, y, yaw = pose
            traveled = math.hypot(x - sx, y - sy)
            if traveled > best_prog + 0.04:
                best_prog = traveled
                last_prog_t = time.time()

            clear = front_bumper_clearance(scan_xy, oak_xy)
            if clear <= self.EXPLORE_STOP_M:
                self._stop_motors(0.25)
                return "obstacle_20cm", traveled

            dist = math.hypot(gx - x, gy - y)
            with self.lock:
                self.plan_xy = np.array([[x, y], [gx, gy]], dtype=np.float32)
            self._set_nav(distance_remaining=round(dist, 2))
            if dist <= 0.24:
                self._stop_motors(0.18)
                return "reached", traveled

            if (time.time() - last_prog_t) > 3.2:
                # Stuck: the tracks push but the robot does not move, on something the sensors did not
                # see. Stop, remember the spot as an obstacle, and reverse to look for another way.
                self._stop_motors(0.15)
                log(f"explore: stuck at ({x:.2f},{y:.2f}) - stopping and backing off")
                self.remember_stuck_here()
                self._explore_back_off(seq)
                return "jammed", traveled

            yaw_err = wrap_angle(math.atan2(gy - y, gx - x) - yaw)
            if abs(yaw_err) > math.radians(55.0):
                self._stop_motors(0.15)
                return "realign", traveled

            vx = self.EXPLORE_SLOW_MPS if clear < 0.38 else self.EXPLORE_CRUISE_MPS
            wz = max(-0.18, min(0.18, 0.55 * yaw_err)) + side_steering_bias(scan_xy, oak_xy)
            wz = max(-0.24, min(0.24, wz))
            self._send_vel(vx, wz)
            time.sleep(0.05)

        self._stop_motors(0.15)
        pose = self.robot_pose()
        traveled = math.hypot(pose[0] - sx, pose[1] - sy) if pose else best_prog
        return ("canceled" if seq != self._nav_seq else "leg_done"), traveled

    def _explore_loop(self, seq: int) -> None:
        try:
            blacklist: List[Tuple[float, float]] = []
            avoid_headings: deque = deque(maxlen=2)
            empty_rounds = 0
            retried_blacklist = False
            initial_spin_done = False

            while seq == self._nav_seq and time.time() < self.explore["deadline"]:
                pose = self.robot_pose()
                scan_xy, oak_xy, scan_age = self._live_obstacles_base()
                with self.lock:
                    grid = self.grid
                if pose is None or scan_age is None or scan_age > 1.5:
                    self._set_nav(state="starting", message="ממתין ללידר ולמיקום...")
                    time.sleep(0.4)
                    continue

                frontiers = []
                if grid is not None:
                    data, info = grid
                    frontiers = find_frontiers(data, info.width, info.height, info.resolution, info.origin_x,
                                               info.origin_y, (pose[0], pose[1]), blacklist=blacklist)
                    self._explore_set(frontiers=len(frontiers))

                if grid is not None and not frontiers:
                    if not initial_spin_done and self.explore["reached"] == 0:
                        initial_spin_done = True
                        self._set_nav(state="navigating", message="סורק סביב לאיתור אזורים פתוחים...")
                        if not self._explore_turn_to(seq, wrap_angle(pose[2] + math.radians(110.0))):
                            return
                        time.sleep(0.8)
                        continue
                    empty_rounds += 1
                    if empty_rounds >= 3 and blacklist and not retried_blacklist:
                        log(f"explore: no new frontiers, retrying {len(blacklist)} skipped goals")
                        blacklist.clear()
                        with self.lock:
                            self.explore["failed"] = 0
                        retried_blacklist = True
                        empty_rounds = 0
                        continue
                    if empty_rounds >= 3:
                        break
                    self._set_nav(state="navigating", message="מעדכן מפה ובודק אזורים לא ממופים...")
                    time.sleep(1.5)
                    continue
                empty_rounds = 0

                self._explore_backup_if_tight(seq)
                if seq != self._nav_seq:
                    return
                pose = self.robot_pose() or pose
                scan_xy, oak_xy, _ = self._live_obstacles_base()

                choice = pick_explore_direction(
                    pose, scan_xy, frontiers=frontiers, oak_base_xy=oak_xy,
                    avoid_headings=list(avoid_headings), stop_clearance=self.EXPLORE_STOP_M,
                )
                if choice is None:
                    # Boxed in closely on all sides: turn ~95 deg to free the view / unstick
                    self._set_nav(state="navigating", message="מכשולים קרובים - מסתובב לחיפוש מעבר פנוי...")
                    if not self._explore_turn_to(seq, wrap_angle(pose[2] + math.radians(95.0))):
                        return
                    continue

                gx, gy = choice.goal_xy
                leg_dist = math.hypot(gx - pose[0], gy - pose[1])
                with self.lock:
                    self.plan_xy = np.array([[pose[0], pose[1]], [gx, gy]], dtype=np.float32)
                f_txt = f", נותרו {len(frontiers)} אזורים" if frontiers else ""
                self._set_nav(state="navigating", goal=[round(gx, 2), round(gy, 2)],
                              distance_remaining=round(leg_dist, 2),
                              message=f"מסתובב ונוסע לאזור פתוח ({leg_dist:.1f} מ'{f_txt})")

                if not self._explore_turn_to(seq, choice.target_yaw):
                    return
                if seq != self._nav_seq:
                    return

                self._set_nav(state="navigating", goal=[round(gx, 2), round(gy, 2)],
                              message=f"נוסע ישר לסריקה ({leg_dist:.1f} מ'{f_txt})")
                reason, traveled = self._explore_cruise_leg(seq, (gx, gy))
                if reason == "canceled" or seq != self._nav_seq:
                    return

                if reason == "jammed":
                    avoid_headings.append(choice.target_yaw)
                if traveled >= 0.25 or reason == "reached":
                    with self.lock:
                        self.explore["reached"] += 1
                    # Discourage immediately bouncing 180 deg straight back along the leg just driven
                    avoid_headings.append(wrap_angle(choice.target_yaw + math.pi))
                else:
                    # Blocked right away in that direction: avoid picking it again immediately
                    avoid_headings.append(choice.target_yaw)
                    if frontiers and choice.is_frontier:
                        f0 = frontiers[0]
                        if abs(wrap_angle(math.atan2(f0.y - pose[1], f0.x - pose[0]) - choice.target_yaw)) < 0.45:
                            blacklist.append((f0.x, f0.y))
                            with self.lock:
                                self.explore["failed"] += 1
                            log(f"explore: frontier ({f0.x:.2f},{f0.y:.2f}) blocked ({reason}) -> blacklisted")

            if seq != self._nav_seq:
                return
            with self.lock:
                self.plan_xy = np.zeros((0, 2), np.float32)
            timed_out = time.time() >= self.explore["deadline"]
            with self.lock:
                reached, failed = int(self.explore["reached"]), int(self.explore["failed"])
            outcome = summarize_exploration(reached, failed, timed_out)
            log(f"explore: finished reached={reached} failed={failed} timed_out={timed_out} ok={outcome.ok}")

            if self.explore.get("return_home") and reached > 0:
                self._explore_set(phase="returning")
                self._set_nav(state="navigating", goal=[0.0, 0.0], message=outcome.message + ". חוזר לנקודת המוצא...")
                pose = self.robot_pose()
                dist_home = math.hypot(pose[0], pose[1]) if pose else 0.0
                if pose is not None and dist_home > 0.28:
                    scan_xy, oak_xy, _ = self._live_obstacles_base()
                    home_yaw = math.atan2(-pose[1], -pose[0])
                    rel_home = wrap_angle(home_yaw - pose[2])
                    pts = scan_xy if oak_xy is None else np.vstack([scan_xy, oak_xy])
                    if corridor_free_run(pts, rel_home, stop_clearance=self.EXPLORE_STOP_M) >= dist_home - 0.15:
                        if self._explore_turn_to(seq, home_yaw):
                            self._explore_cruise_leg(seq, (0.0, 0.0), max_sec=25.0)
                    elif self.nav_to_pose is not None:
                        self._nav_blocking(seq, 0.0, 0.0, 0.0, timeout=120.0)
                if seq != self._nav_seq:
                    return

            saved = None
            msg = outcome.message
            if self.explore.get("save_name") is not None:
                if outcome.save_map:
                    name = self.explore.get("save_name") or time.strftime("explore_%Y%m%d_%H%M")
                    res = self.save_map(name)
                    saved = res.get("id") if res.get("ok") else None
                    msg += f". נשמר בשם '{saved}'" if saved else ". השמירה נכשלה"
                else:
                    msg += ". המפה לא נשמרה (אפשר לשמור ידנית)"
            self._explore_set(active=False, phase="done" if outcome.ok else "failed", saved_as=saved)
            self._set_nav(state="succeeded" if outcome.ok else "failed", exploring=False, goal=None,
                          distance_remaining=None, message=msg)
        except Exception as exc:
            self._error(f"explore: {exc}")
            traceback.print_exc()
            self._explore_set(active=False, phase="failed")
            self._set_nav(state="failed", exploring=False, message=f"החקירה נעצרה בשגיאה: {exc}")
        finally:
            self._stop_motors(0.05)
            with self.lock:
                self.plan_xy = np.zeros((0, 2), np.float32)

    # ---------------------------------------------------------------- rendering (server-side fallbacks)
    # The main 3D view is drawn by the browser (three.js) from /scene/*. These JPEGs are for saved-map
    # thumbnails and older clients.
    def _preview_jpeg(self, blocks, classes, wall_mask, info, floor, view: str, az: float, w: int, h: int,
                      zmax: Optional[float], robot=None, plan=None) -> bytes:
        pts, cols = R.scene_points(blocks, classes, wall_mask, info, floor,
                                   wall_height=min(WALL_HEIGHT, 1.2), z_max=zmax)
        if pts.shape[0] == 0:
            img = R._background(w, h)
            self._stamp(img, "empty model - drive the robot with SLAM / OAK running")
            return R.encode_jpeg(img, 80)
        bmin, bmax = R.robust_bounds(pts)
        cam = R.overview_camera(bmin.copy(), bmax.copy(), view, az, w, h)
        img = R.render_view(pts, cols, cam, w, h, VOXEL_SIZE, robot=robot, path_xy=plan, fog_far=1e9)
        return R.encode_jpeg(img, 85)

    def _live_points(self, zmax: Optional[float]) -> Tuple[np.ndarray, np.ndarray]:
        """Live scene as points (cached until the meshes / layers / floor change)."""
        layers = self.get_layers()
        key = (self.scene.epoch, self.scene.mesh_version, self.layers_version, self.scene.floor.version, zmax)
        if self._live_pts_cache[0] == key:
            return self._live_pts_cache[1], self._live_pts_cache[2]
        _, blocks = scene3d.unpack_blob(self.scene.blocks_blob(0))
        info = None if layers is None else R.GridInfo(layers.width, layers.height, layers.resolution,
                                                      layers.origin_x, layers.origin_y)
        pts, cols = R.scene_points(blocks, None if layers is None else layers.classes,
                                   None if layers is None else layers.wall_mask, info, self.scene.floor.image(),
                                   wall_height=min(WALL_HEIGHT, 1.2), z_max=zmax)
        self._live_pts_cache = (key, pts, cols)
        return pts, cols

    def _saved_points(self, sv: Dict[str, Any], zmax: Optional[float]) -> Tuple[np.ndarray, np.ndarray]:
        key = ("pts", zmax)
        if key in sv:
            return sv[key]
        d = sv["dir"]
        blocks = []
        if (d / "scene.bin.gz").exists():
            _, blocks = scene3d.unpack_blob(gzip.decompress((d / "scene.bin.gz").read_bytes()))
        floor = None
        if (d / "floor.png").exists() and sv["floor_meta"] and R.cv2 is not None:
            img = R.cv2.imdecode(np.fromfile(str(d / "floor.png"), np.uint8), R.cv2.IMREAD_UNCHANGED)
            if img is not None and img.ndim == 3 and img.shape[2] == 4:
                floor = (R.cv2.cvtColor(img, R.cv2.COLOR_BGRA2RGBA), sv["floor_meta"])
        info = sv["grid"][1] if sv["grid"] is not None else None
        sv[key] = R.scene_points(blocks, sv["classes"], sv["wall_mask"], info, floor,
                                 wall_height=min(WALL_HEIGHT, 1.2), z_max=zmax)
        return sv[key]

    def _active_saved(self) -> Optional[Dict[str, Any]]:
        with self.lock:
            mode, active = self.mode, self.active_map
        return self._saved(active) if mode == "localization" and active else None

    def render_chase(self, w: int, h: int, zmax: Optional[float]) -> bytes:
        pose = self.robot_pose()
        with self.lock:
            scan = self.scan_map_xy.copy()
            plan = self.plan_xy.copy()
        sv = self._active_saved()
        pts, cols = self._saved_points(sv, zmax) if sv else self._live_points(zmax)
        x, y, yaw = pose if pose else (0.0, 0.0, 0.0)
        near = (np.abs(pts[:, 0] - x) < 8) & (np.abs(pts[:, 1] - y) < 8)
        cam = R.chase_camera(x, y, yaw)
        img = R.render_view(pts[near], cols[near], cam, w, h, VOXEL_SIZE,
                            robot=(x, y, yaw) if pose else None, scan_xy=scan, path_xy=plan,
                            grid_center=np.array([x, y, 0.0]))
        if pose is None:
            self._stamp(img, "no pose (TF map->base_footprint)")
        return R.encode_jpeg(img, 75)

    def render_overview(self, view: str, az: float, w: int, h: int, zmax: Optional[float],
                        map_id: Optional[str] = None) -> bytes:
        sv = self._saved(map_id) if map_id else self._active_saved()
        live = not map_id
        pts, cols = self._saved_points(sv, zmax) if sv else self._live_points(zmax)
        with self.lock:
            plan = self.plan_xy.copy() if live else None
        pose = self.robot_pose() if live else None
        if pts.shape[0] == 0:
            img = R._background(w, h)
            self._stamp(img, "empty model - drive the robot with SLAM / OAK running")
            return R.encode_jpeg(img, 80)
        bmin, bmax = R.robust_bounds(pts)
        cam = R.overview_camera(bmin.copy(), bmax.copy(), view, az, w, h)
        img = R.render_view(pts, cols, cam, w, h, VOXEL_SIZE, robot=pose, path_xy=plan, fog_far=1e9)
        return R.encode_jpeg(img, 85)

    @staticmethod
    def _stamp(img: np.ndarray, text: str) -> None:
        if R.cv2 is not None:  # Hebrew glyphs are not in Hershey fonts; the UI shows its own text too
            R.cv2.putText(img, "".join(c if ord(c) < 128 else "" for c in text) or "no data", (12, 24),
                          R.cv2.FONT_HERSHEY_SIMPLEX, 0.6, (230, 230, 230), 1, R.cv2.LINE_AA)

    def render_map2d(self, target_px: int) -> Tuple[Optional[bytes], Optional[Dict]]:
        with self.lock:
            scan = self.scan_map_xy.copy()
            plan = self.plan_xy.copy()
            wps = [tuple(w) for w in self.waypoints]
            goal = self.nav.get("goal") if self.nav.get("state") in ("starting", "navigating") else None
        layers = self.get_layers()
        if layers is None:
            return None, None
        img, meta = map2d.render_layers(layers, target_px=target_px, robot=self.robot_pose(), scan_xy=scan,
                                        path_xy=plan, goal=tuple(goal) if goal else None, waypoints=wps)
        return R.encode_png(img), meta

    # ---------------------------------------------------------------- scene API (browser renderer)
    def _scene_source(self, map_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """Saved map to serve (explicit ?map=, or the map loaded for localization), or None = live."""
        return self._saved(map_id) if map_id else self._active_saved()

    def scene_layers(self, map_id: Optional[str], since: Optional[str]) -> Dict[str, Any]:
        sv = self._scene_source(map_id)
        if sv is not None:
            meta = sv["meta"]
            version = f"s{sv['version']}"
            head = {"source": "saved", "map_id": sv["id"], "version": version,
                    "floor_version": version if sv["floor_meta"] else None,
                    "scene": {"epoch": meta.get("scene_epoch", 0), "version": meta.get("scene_version", 0),
                              "refined": bool(meta.get("scene_refined"))}, "floor": sv["floor_meta"]}
            if since == version:
                return dict(head, unchanged=True)
            lj = dict(sv["layers_json"] or {})
            lj["wall_height"] = WALL_HEIGHT  # saved maps follow the current setting
            lj["frontiers"] = []
            return dict(head, layers=lj if sv["layers_json"] else None)
        layers = self.get_layers()
        fl_ver = self.scene.floor.version
        version = f"l{self.layers_version}"
        floor_meta = None
        if fl_ver:
            fl = self._floor_png()
            floor_meta = fl[1] if fl else None
        head = {"source": "live", "map_id": None, "version": version, "floor_version": f"f{fl_ver}" if fl_ver else None,
                "scene": {"epoch": self.scene.epoch, "version": self.scene.mesh_version, "refined": False},
                "floor": floor_meta}
        if since == version:
            return dict(head, unchanged=True)
        lj = None
        if layers is not None:
            lj = layers.to_json()
            lj["wall_height"] = WALL_HEIGHT
        return dict(head, layers=lj)

    def scene_raster(self, map_id: Optional[str]) -> Optional[bytes]:
        sv = self._scene_source(map_id)
        if sv is not None:
            p = sv["dir"] / "raster.png"
            return p.read_bytes() if p.exists() else None
        layers = self.get_layers()
        if layers is None:
            return None
        if self._raster_cache[0] != self.layers_version:
            self._raster_cache = (self.layers_version, scene3d.png_bytes(map2d.classes_png(layers)))
        return self._raster_cache[1]

    def _floor_png(self) -> Optional[Tuple[bytes, Dict]]:
        key = (self.scene.epoch, self.scene.floor.version)
        if self._floor_cache[0] == key:
            return (self._floor_cache[1], self._floor_cache[2]) if self._floor_cache[1] else None
        fl = self.scene.floor.image()
        self._floor_cache = (key, scene3d.png_bytes(fl[0]), fl[1]) if fl else (key, b"", None)
        return (self._floor_cache[1], self._floor_cache[2]) if fl else None

    def scene_floor(self, map_id: Optional[str]) -> Optional[bytes]:
        sv = self._scene_source(map_id)
        if sv is not None:
            p = sv["dir"] / "floor.png"
            return p.read_bytes() if p.exists() else None
        fl = self._floor_png()
        return fl[0] if fl else None

    def scene_blocks(self, map_id: Optional[str], since: int, epoch: Optional[int]) -> bytes:
        """gzip'ed UGS1 blob: blocks changed after `since` (all of them when the epoch differs)."""
        sv = self._scene_source(map_id)
        if sv is not None:
            meta = sv["meta"]
            ep, ver = int(meta.get("scene_epoch", 0)), int(meta.get("scene_version", 0))
            p = sv["dir"] / "scene.bin.gz"
            if (epoch == ep and since >= ver) or not p.exists():
                return scene3d.gzip_bytes(scene3d._pack_header(ep, ver, 0, VOXEL_SIZE))
            return p.read_bytes()
        sc = self.scene
        if epoch is not None and epoch != sc.epoch:
            since = 0
        return scene3d.gzip_bytes(sc.blocks_blob(since))

    def oak_jpeg(self, quality: int = 70) -> Optional[bytes]:
        msg = self.last_rgb
        if msg is None or time.time() - self.last_seen.get("oak_rgb", 0) > 2.0:
            return None
        key = id(msg)
        if self._oak_jpeg_cache[0] == key:
            return self._oak_jpeg_cache[1]
        rgb = image_to_numpy(msg)
        if rgb is None:
            return None
        jpg = R.encode_jpeg(np.ascontiguousarray(rgb), quality)
        self._oak_jpeg_cache = (key, jpg)
        return jpg

    # ---------------------------------------------------------------- status
    def status(self) -> Dict[str, Any]:
        pose = self.robot_pose()
        with self.lock:
            grid = self.grid
            nav = dict(self.nav)
            st = {
                "ok": True,
                "ts": time.time(),
                "mode": self.mode,
                "active_map": self.active_map,
                "voxels": self.scene.triangles,
                "voxel_size": VOXEL_SIZE,
                "waypoints": self.waypoints,
                "nav": nav,
                "explore": {k: v for k, v in self.explore.items() if k != "save_name"},
                "scan_xy": np.round(self.scan_base_xy, 2).tolist(),
                "errors": list(self.errors),
            }
        st["pose"] = ({"x": round(pose[0], 3), "y": round(pose[1], 3), "yaw_deg": round(math.degrees(pose[2]), 1),
                       "valid": True} if pose else {"x": 0.0, "y": 0.0, "yaw_deg": 0.0, "valid": False})
        st["map_info"] = (None if grid is None else
                          {"width": grid[1].width, "height": grid[1].height, "resolution": grid[1].resolution,
                           "origin_x": grid[1].origin_x, "origin_y": grid[1].origin_y})
        st["topics"] = {k: self._age(k) for k in ("scan", "odom", "imu", "map", "oak_rgb", "oak_depth")}
        st["processes"] = {
            "slam": ProcessManager.any_running("slam_toolbox"),
            "oak": ProcessManager.any_running("__node:=oak"),
            "nav": self.nav_running(),
            "nav_ready": bool(self.nav_to_pose and self.nav_to_pose.server_is_ready()),
            "localization": ProcessManager.any_running("nav2_amcl"),
            "ekf": ProcessManager.any_running("ekf_node"),
            "lidar": ProcessManager.any_running("ldlidar"),
        }
        st["oak_wanted"] = self.oak_wanted
        sc = self.scene
        sv = self._active_saved()
        st["scene"] = {
            "source": "saved" if sv else "live",
            "epoch": int(sv["meta"].get("scene_epoch", 0)) if sv else sc.epoch,
            "version": int(sv["meta"].get("scene_version", 0)) if sv else sc.mesh_version,
            "triangles": int(sv["meta"].get("triangles", 0)) if sv else sc.triangles,
            "blocks": len(sc.meshes), "frames": sc.stats["frames"], "keyframes": self.keyframes.count,
            "gate": dict(self.gate),
        }
        if sv:
            st["voxels"] = st["scene"]["triangles"]
        st["layers_version"] = f"s{sv['version']}" if sv else f"l{self.layers_version}"
        with self.lock:
            plan = self.plan_xy
        if plan.shape[0] > 60:
            plan = plan[np.linspace(0, plan.shape[0] - 1, 60).astype(int)]
        st["plan_xy"] = np.round(plan, 2).tolist()
        st["refine"] = dict(self.refine)
        st["wall_height"] = WALL_HEIGHT
        st["saved_maps"] = self.list_maps()
        return st

    # ---------------------------------------------------------------- actions
    def action(self, body: Dict[str, Any]) -> Dict[str, Any]:
        a = str(body.get("action", ""))
        f = lambda k, d=0.0: float(body.get(k, d))  # noqa: E731
        if a == "start_mapping":
            return self.start_mapping(bool(body.get("reset", True)))
        if a == "autosave":  # before the web UI restarts ROS
            saved = self._autosave_mapping()
            return {"ok": True, "saved": saved, "message": f"נשמר בשם '{saved}'" if saved else "אין מה לשמור"}
        if a == "save_map":
            return self.save_map(str(body.get("name", "")))
        if a == "load_map":
            return self.load_map(str(body.get("id", "")))
        if a == "delete_map":
            return self.delete_map(str(body.get("id", "")))
        if a == "goto":
            yaw = body.get("yaw")
            return self.goto(f("x"), f("y"), None if yaw is None else math.radians(float(yaw)))
        if a == "follow":
            return self.follow(body.get("points") or self.waypoints, bool(body.get("loop", False)))
        if a == "explore":
            return self.explore_start(f("max_minutes", 15.0), bool(body.get("return_home", True)),
                                      str(body.get("name", "")) if body.get("auto_save", True) else None)
        if a == "cancel":
            return self.cancel_navigation(str(body.get("reason", "הניווט בוטל")))
        if a == "set_initial_pose":
            return self.set_initial_pose(f("x"), f("y"), math.radians(f("yaw_deg")))
        if a == "set_waypoints":
            pts = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in body.get("points", []) if len(p) >= 2]
            with self.lock:
                self.waypoints = pts
                active = self.active_map
            if active:  # persist with the saved map
                meta_path = MAPS_DIR / active / "meta.json"
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    meta["waypoints"] = pts
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                except Exception as exc:
                    self._error(f"waypoints save: {exc}")
            return {"ok": True, "message": f"{len(pts)} נקודות ציון נשמרו"}
        if a == "nav_start":
            threading.Thread(target=self._start_nav, daemon=True).start()
            return {"ok": True, "message": "מפעיל את Nav2"}
        if a == "nav_stop":
            self._stop_nav()
            return {"ok": True, "message": "Nav2 נעצר"}
        if a == "oak_start":
            threading.Thread(target=self.start_oak, daemon=True).start()
            return {"ok": True, "message": "מפעיל את מצלמת ה-OAK ב-ROS"}
        if a == "oak_stop":
            self.stop_oak()
            return {"ok": True, "message": "מצלמת ה-OAK שוחררה מ-ROS"}
        if a == "clear_3d":
            with self.lock:
                if self.mode != "mapping":
                    return {"ok": False, "message": "איפוס המודל אפשרי רק בזמן מיפוי"}
            self._reset_scene()
            return {"ok": True, "message": "המודל התלת-ממדי אופס"}
        return {"ok": False, "message": f"פעולה לא מוכרת: {a}"}


# ------------------------------------------------------------------------------------------------
# HTTP API
# ------------------------------------------------------------------------------------------------
def make_handler(node: AutonomyNode):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str, headers: Optional[Dict[str, str]] = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, code: int = 200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            qi = lambda k, d, lo, hi: max(lo, min(hi, int(float(q.get(k, d)))))  # noqa: E731
            try:
                zmax = float(q["zmax"]) if q.get("zmax") not in (None, "", "none") else None
                if u.path == "/status":
                    return self._json(node.status())
                if u.path == "/maps":
                    return self._json({"maps": node.list_maps()})
                if u.path == "/oak.jpg":
                    jpg = node.oak_jpeg(qi("q", 70, 30, 95))
                    return self._send(200, jpg, "image/jpeg") if jpg else self._json({"ok": False}, 404)
                if u.path == "/map2d.png":
                    png, meta = node.render_map2d(qi("w", 900, 200, 2000))
                    if png is None:
                        return self._json({"ok": False, "message": "no map yet"}, 404)
                    return self._send(200, png, "image/png", {"X-Map-Meta": json.dumps(meta)})
                if u.path == "/view3d.jpg":
                    w, h = qi("w", 640, 160, 1920), qi("h", 360, 120, 1080)
                    view = q.get("view", "chase")
                    if not node.render_lock.acquire(timeout=5.0):
                        return self._json({"ok": False, "message": "busy"}, 503)
                    try:
                        if view == "chase":
                            jpg = node.render_chase(w, h, zmax)
                        else:
                            jpg = node.render_overview("top" if view == "top" else "iso", float(q.get("az", 0)),
                                                       w, h, zmax, map_id=q.get("map") or None)
                    finally:
                        node.render_lock.release()
                    return self._send(200, jpg, "image/jpeg")
                if u.path.startswith("/scene/"):
                    return self._scene(u.path, q)
                m = re.match(r"^/maps/([^/]+)/preview_(iso|2d)\.jpg$", unquote(u.path))
                if m:
                    p = MAPS_DIR / safe_name(m.group(1)) / f"preview_{m.group(2)}.jpg"
                    return self._send(200, p.read_bytes(), "image/jpeg") if p.exists() else self._json({}, 404)
                return self._json({"ok": False, "message": "not found"}, 404)
            except Exception as exc:
                node._error(f"GET {u.path}: {exc}")
                traceback.print_exc()
                return self._json({"ok": False, "message": str(exc)}, 500)

        def _scene(self, path: str, q: Dict[str, str]):
            map_id = safe_name(q.get("map", "")) or None
            if path == "/scene/layers.json":
                return self._json(node.scene_layers(map_id, q.get("since")))
            if path == "/scene/raster.png":
                png = node.scene_raster(map_id)
                return self._send(200, png, "image/png") if png else self._json({"ok": False}, 404)
            if path == "/scene/floor.png":
                png = node.scene_floor(map_id)
                return self._send(200, png, "image/png") if png else self._json({"ok": False}, 404)
            if path == "/scene/blocks.bin":
                ep = q.get("epoch")
                blob = node.scene_blocks(map_id, int(q.get("since", 0) or 0), int(ep) if ep else None)
                return self._send(200, blob, "application/octet-stream", {"Content-Encoding": "gzip"})
            return self._json({"ok": False, "message": "not found"}, 404)

        def do_POST(self):  # noqa: N802
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                if urlparse(self.path).path != "/action":
                    return self._json({"ok": False, "message": "not found"}, 404)
                res = node.action(body if isinstance(body, dict) else {})
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                node._error(f"POST: {exc}")
                traceback.print_exc()
                return self._json({"ok": False, "message": str(exc)}, 500)

    return Handler


def main() -> None:
    rclpy.init()
    node = AutonomyNode()
    if R.cv2 is None:
        node._error("python3-opencv is missing in the container - images cannot be encoded")
    server = ThreadingHTTPServer((API_HOST, API_PORT), make_handler(node))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="api").start()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        node.cancel_navigation("autonomy node stopped")
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
