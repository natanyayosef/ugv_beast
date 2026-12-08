#!/usr/bin/env python3
"""
ugv_autonomy_node - mapping, 3D model, saved maps and Nav2 navigation for the UGV Beast.

Runs inside the ROS2 container (copied to /root/ugv_autonomy by start_ros.sh) and exposes a small
HTTP API on 127.0.0.1:5812 that only the web backend (same host, network_mode: host) talks to.
Only rendered images and small JSON leave this process - never point clouds.

What it does
  * 3D model: OAK-D Lite aligned depth + RGB (from depthai_ros_driver) -> colored voxel map in the
    `map` frame (slam_toolbox / AMCL provide map->odom, EKF provides odom->base_footprint).
  * Rendering: live chase view, full-map top / isometric views, 2D occupancy map with robot/path.
  * Maps: save (PGM+YAML for Nav2, voxels.npz for 3D, meta.json, previews), list, load, delete.
  * Modes: mapping (slam_toolbox) <-> localization in a saved map (map_server + AMCL).
  * Navigation: Nav2 NavigateToPose / FollowWaypoints, looping patrol, cancel (E-Stop from the web UI).
  * Obstacles: publishes /oak/obstacle_points (sparse depth cloud) for the Nav2 costmaps.
  * Process supervision for slam_toolbox, the OAK driver, Nav2 navigation and localization.

Safety: this node never talks to the motors. Nav2 publishes /cmd_vel -> ugv_web_bridge -> web backend,
which still applies the E-Stop, manual-override and dead-man gates.
"""
from __future__ import annotations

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render as R  # noqa: E402
from voxel_map import VoxelMap, depth_to_points, quat_to_matrix, transform_points  # noqa: E402
from explore import find_frontiers  # noqa: E402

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
VOXEL_SIZE = float(os.environ.get("UGV_VOXEL_SIZE", "0.04"))
DEPTH_MAX_M = float(os.environ.get("UGV_DEPTH_MAX", "4.0"))
INTEGRATE_PERIOD = float(os.environ.get("UGV_INTEGRATE_PERIOD", "0.7"))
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
        self.voxels = VoxelMap(VOXEL_SIZE)
        self.live_points: Optional[Tuple[np.ndarray, np.ndarray]] = None  # current frame (localization)
        self.grid: Optional[Tuple[np.ndarray, R.GridInfo]] = None
        self.scan_base_xy = np.zeros((0, 2), np.float32)   # robot frame, for the radar
        self.scan_map_xy = np.zeros((0, 2), np.float32)    # map frame, for overlays
        self.plan_xy = np.zeros((0, 2), np.float32)
        self.last_rgb: Optional[Image] = None
        self.last_depth: Optional[Image] = None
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
        self._view_cache: Dict[str, Tuple[float, bytes]] = {}
        self._oak_jpeg_cache: Tuple[int, bytes] = (0, b"")
        self._walls_cache: Tuple[int, np.ndarray, np.ndarray] = (0, np.zeros((0, 3), np.float32),
                                                                  np.zeros((0, 3), np.uint8))

        # navigation state
        self.nav: Dict[str, Any] = {"state": "idle", "goal": None, "patrol": False, "loops": 0,
                                    "distance_remaining": None, "message": "", "current_wp": None,
                                    "total_wp": 0, "exploring": False}
        self._goal_handle = None
        self._nav_seq = 0  # invalidates callbacks of superseded goals
        # autonomous exploration (frontier-based) state
        self.explore: Dict[str, Any] = {"active": False, "started": None, "deadline": None, "reached": 0,
                                        "failed": 0, "frontiers": None, "phase": "", "saved_as": None}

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

    def _on_rgb(self, msg: Image) -> None:
        self._seen("oak_rgb")
        self.last_rgb = msg

    def _on_depth(self, msg: Image) -> None:
        self._seen("oak_depth")
        self.last_depth = msg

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

    # ---------------------------------------------------------------- 3D integration
    def _depth_frame(self, step: int, max_range: float):
        """Latest depth -> (points in optical frame, pixel coords, depth msg) or None."""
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

    def _integrate_tick(self) -> None:
        try:
            frame = self._depth_frame(step=4, max_range=DEPTH_MAX_M)
            if frame is None:
                return
            pts, pix, depth_msg, shape = frame
            if self.odom_ang_vel > 0.9:  # fast spin -> TF/time-sync errors smear the model
                return
            pose = self.robot_pose()
            if pose is None:
                return
            world = self._tf_points(pts, depth_msg.header.frame_id, "map", depth_msg.header.stamp)
            if world is None:
                return
            colors = np.full((pts.shape[0], 3), 150, np.uint8)
            rgb_msg = self.last_rgb
            if rgb_msg is not None and time.time() - self.last_seen.get("oak_rgb", 0) < 1.0:
                rgb = image_to_numpy(rgb_msg)
                if rgb is not None and rgb.ndim == 3:
                    vy = (pix[:, 0] * rgb.shape[0] / shape[0]).astype(int).clip(0, rgb.shape[0] - 1)
                    ux = (pix[:, 1] * rgb.shape[1] / shape[1]).astype(int).clip(0, rgb.shape[1] - 1)
                    colors = rgb[vy, ux].astype(np.uint8)
            keep = (world[:, 2] > -0.15) & (world[:, 2] < 2.6)
            world, colors = world[keep], colors[keep]
            with self.lock:
                mode = self.mode
            if mode != "mapping":
                with self.lock:
                    self.live_points = (world, colors)  # saved map stays untouched; show the live frame
                return
            moved = True
            if self.last_integrated_pose is not None:
                lx, ly, lyaw = self.last_integrated_pose
                dyaw = abs((pose[2] - lyaw + math.pi) % (2 * math.pi) - math.pi)
                moved = math.hypot(pose[0] - lx, pose[1] - ly) > 0.04 or dyaw > math.radians(4)
            if not moved and time.time() - self.last_integrate_ts < 5.0:
                return
            with self.lock:
                self.voxels.insert(world, colors)
                self.live_points = None
            self.last_integrated_pose = pose
            self.last_integrate_ts = time.time()
        except Exception as exc:
            self._error(f"integrate: {exc}")

    def _obstacle_tick(self) -> None:
        try:
            frame = self._depth_frame(step=8, max_range=3.0)
            if frame is None:
                return
            pts, _, depth_msg, _ = frame
            self.obstacle_pub.publish(make_cloud(pts, depth_msg.header.frame_id, depth_msg.header.stamp))
        except Exception as exc:
            self._error(f"obstacles: {exc}")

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
    def start_mapping(self, reset: bool) -> Dict[str, Any]:
        self._stop_nav()
        self.procs.stop("loc", patterns=LOC_NODE_PATTERNS)
        if reset or not ProcessManager.any_running("slam_toolbox"):
            self._start_slam()
        with self.lock:
            if reset or self.mode != "mapping":
                self.voxels = VoxelMap(VOXEL_SIZE)
                self.grid = None
            self.mode = "mapping"
            self.active_map = None
            self.live_points = None
            self.waypoints = []
            self.last_integrated_pose = None
        if not self.oak_wanted or not ProcessManager.any_running("__node:=oak"):
            threading.Thread(target=self.start_oak, daemon=True).start()
        return {"ok": True, "message": "מיפוי חדש התחיל" if reset else "המיפוי ממשיך"}

    def list_maps(self) -> List[Dict[str, Any]]:
        out = []
        for d in sorted(MAPS_DIR.iterdir() if MAPS_DIR.exists() else [], key=lambda p: p.stat().st_mtime, reverse=True):
            meta_path = d / "meta.json"
            if not d.is_dir() or not meta_path.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            out.append({"id": d.name, "name": meta.get("name", d.name), "created_at": meta.get("created_at", ""),
                        "voxels": meta.get("voxels", 0), "waypoints": len(meta.get("waypoints", [])),
                        "area_m2": meta.get("area_m2")})
        return out

    def save_map(self, name: str) -> Dict[str, Any]:
        sid = safe_name(name) or time.strftime("map_%Y%m%d_%H%M%S")
        with self.lock:
            grid = self.grid
            voxels = self.voxels
            waypoints = list(self.waypoints)
        if grid is None:
            return {"ok": False, "message": "אין עדיין מפה דו-ממדית (/map) לשמירה. ודא ש-SLAM רץ ושהרובוט זז מעט."}
        d = MAPS_DIR / sid
        d.mkdir(parents=True, exist_ok=True)
        data, info = grid
        R.write_pgm_yaml(data, info, d / "map.pgm", d / "map.yaml")
        voxels.save(d / "voxels.npz")
        area = float(np.count_nonzero((data >= 0) & (data < 50))) * info.resolution ** 2
        meta = {"name": name.strip() or sid, "id": sid, "created_at": time.strftime("%Y-%m-%d %H:%M"),
                "voxels": len(voxels), "voxel_size": voxels.voxel_size, "waypoints": waypoints,
                "area_m2": round(area, 1), "resolution": info.resolution}
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            (d / "preview_iso.jpg").write_bytes(self.render_overview("iso", 0, 640, 360, None, voxels=voxels,
                                                                    robot=False, grid=grid))
            img, _ = R.render_map2d(data, info, target_px=480)
            (d / "preview_2d.jpg").write_bytes(R.encode_jpeg(img, 80))
        except Exception as exc:
            self._error(f"preview: {exc}")
        with self.lock:
            if self.mode == "localization":
                self.active_map = sid
        log(f"saved map {sid}: {len(voxels)} voxels, {area:.1f} m2")
        return {"ok": True, "id": sid, "message": f"המפה '{meta['name']}' נשמרה ({len(voxels)} ווקסלים, {area:.0f} מ\"ר)"}

    def delete_map(self, map_id: str) -> Dict[str, Any]:
        d = MAPS_DIR / safe_name(map_id)
        if not d.is_dir() or d.resolve().parent != MAPS_DIR.resolve():
            return {"ok": False, "message": "המפה לא נמצאה"}
        if self.active_map == d.name:
            return {"ok": False, "message": "לא ניתן למחוק את המפה הפעילה. עבור קודם למיפוי חדש."}
        shutil.rmtree(d)
        return {"ok": True, "message": "המפה נמחקה"}

    def load_map(self, map_id: str) -> Dict[str, Any]:
        d = MAPS_DIR / safe_name(map_id)
        if not (d / "map.yaml").exists():
            return {"ok": False, "message": "המפה לא נמצאה"}
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        voxels = VoxelMap.load(d / "voxels.npz") if (d / "voxels.npz").exists() else VoxelMap(VOXEL_SIZE)
        grid = load_saved_grid(d)

        self._stop_nav()
        self.procs.stop("slam", patterns=["slam_toolbox"])
        self.procs.stop("loc", patterns=LOC_NODE_PATTERNS)
        self.procs.start("loc", "ros2 launch nav2_bringup localization_launch.py use_sim_time:=false "
                                f"autostart:=true params_file:={NAV2_PARAMS} map:={d / 'map.yaml'}")
        with self.lock:
            self.mode = "localization"
            self.active_map = d.name
            self.voxels = voxels
            self.grid = grid
            self.waypoints = [list(map(float, w)) for w in meta.get("waypoints", [])]
            self.live_points = None
        self._start_nav()
        if not ProcessManager.any_running("__node:=oak"):
            threading.Thread(target=self.start_oak, daemon=True).start()
        # AMCL needs a first guess: the place where mapping started (0,0,0) unless the user sets another
        threading.Thread(target=self._publish_initial_pose_when_ready, args=(0.0, 0.0, 0.0, 30.0), daemon=True).start()
        return {"ok": True, "message": f"המפה '{meta.get('name', d.name)}' נטענה. הצב את הרובוט בנקודת ההתחלה של המיפוי, "
                                       "או סמן את מיקומו על המפה ('קבע מיקום')."}

    def _publish_initial_pose_when_ready(self, x: float, y: float, yaw: float, wait: float) -> None:
        deadline = time.time() + wait
        while time.time() < deadline and self.initpose_pub.get_subscription_count() == 0:
            time.sleep(0.5)
        time.sleep(1.0)
        for _ in range(3):
            self.set_initial_pose(x, y, yaw)
            time.sleep(0.5)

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
            if self.nav["state"] in ("starting", "navigating"):
                self.nav.update(state="canceled", message=reason)
            self.nav["patrol"] = False
            self.nav["exploring"] = False
            if self.explore["active"]:
                self.explore.update(active=False, phase="stopped")
        return {"ok": True, "message": reason}

    # ---------------------------------------------------------------- autonomous exploration
    def explore_start(self, max_minutes: float, return_home: bool, save_name: Optional[str]) -> Dict[str, Any]:
        """Drive to frontiers (edges of the unknown) until the map is complete or time runs out.
        Obstacles: lidar + OAK depth in the Nav2 costmaps; stuck/failed goals are blacklisted."""
        with self.lock:
            mode = self.mode
        if mode != "mapping":
            return {"ok": False, "message": "חקירה אוטומטית עובדת רק במצב מיפוי. התחל 'מיפוי חדש' קודם."}
        if self.nav_to_pose is None:
            return {"ok": False, "message": "Nav2 לא זמין בקונטיינר"}
        self._nav_seq += 1
        seq = self._nav_seq
        now = time.time()
        max_minutes = max(1.0, min(120.0, float(max_minutes)))
        with self.lock:
            self.explore = {"active": True, "started": now, "deadline": now + max_minutes * 60, "reached": 0,
                            "failed": 0, "frontiers": None, "phase": "starting", "saved_as": None,
                            "return_home": bool(return_home),
                            "save_name": None if save_name is None else save_name.strip()}
        self._set_nav(state="starting", goal=None, patrol=False, loops=0, distance_remaining=None,
                      current_wp=None, total_wp=0, exploring=True, message="מתחיל חקירה אוטומטית...")
        if not self.oak_wanted or not ProcessManager.any_running("__node:=oak"):
            threading.Thread(target=self.start_oak, daemon=True).start()
        threading.Thread(target=self._explore_loop, args=(seq,), daemon=True, name="explore").start()
        return {"ok": True, "message": f"חקירה אוטומטית התחילה (עד {max_minutes:.0f} דקות)"}

    def _explore_set(self, **kw) -> None:
        with self.lock:
            self.explore.update(kw)

    def _nav_blocking(self, seq: int, x: float, y: float, yaw: float, timeout: float,
                      stall_sec: float = 25.0) -> str:
        """Sends one NavigateToPose goal and waits. Returns succeeded|failed|stuck|timeout|canceled."""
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

    def _explore_loop(self, seq: int) -> None:
        try:
            self._set_nav(state="starting", message="מפעיל את Nav2 (עד ~30 שניות)")
            if not self._ensure_nav(self.nav_to_pose):
                self._set_nav(state="failed", exploring=False, message="Nav2 לא עלה. בדוק /tmp/ugv_nav.log")
                self._explore_set(active=False, phase="failed")
                return
            blacklist: List[Tuple[float, float]] = []
            empty_rounds = 0
            while seq == self._nav_seq and time.time() < self.explore["deadline"]:
                pose = self.robot_pose()
                with self.lock:
                    grid = self.grid
                if pose is None or grid is None:
                    self._set_nav(message="ממתין למפה ולמיקום...")
                    time.sleep(1.0)
                    continue
                data, info = grid
                frontiers = find_frontiers(data, info.width, info.height, info.resolution, info.origin_x,
                                           info.origin_y, (pose[0], pose[1]), blacklist=blacklist)
                self._explore_set(frontiers=len(frontiers))
                if not frontiers:
                    empty_rounds += 1
                    if empty_rounds >= 3:  # map stable and nothing left to explore
                        break
                    self._set_nav(state="navigating", message="מחפש אזורים לא ממופים...")
                    time.sleep(2.5)  # let SLAM integrate the latest scans
                    continue
                empty_rounds = 0
                f = frontiers[0]
                yaw = math.atan2(f.y - pose[1], f.x - pose[0])
                self._explore_set(phase="driving")
                self._set_nav(state="navigating", goal=[round(f.x, 2), round(f.y, 2)],
                              message=f"נוסע לגבול לא ממופה ({f.distance:.1f} מ', נותרו {len(frontiers)} אזורים)")
                result = self._nav_blocking(seq, f.x, f.y, yaw, timeout=max(45.0, f.distance * 25))
                if result == "canceled" or seq != self._nav_seq:
                    return
                if result == "succeeded":
                    with self.lock:
                        self.explore["reached"] += 1
                else:
                    blacklist.append((f.x, f.y))
                    with self.lock:
                        self.explore["failed"] += 1
                    log(f"explore: goal ({f.x:.2f},{f.y:.2f}) {result} -> blacklisted")
                time.sleep(0.5)

            if seq != self._nav_seq:
                return
            timed_out = time.time() >= self.explore["deadline"]
            done_msg = "הזמן המוקצב לחקירה הסתיים" if timed_out else "המיפוי הושלם - לא נשארו אזורים לא ממופים"
            if self.explore.get("return_home"):
                self._explore_set(phase="returning")
                self._set_nav(state="navigating", goal=[0.0, 0.0], message=done_msg + ". חוזר לנקודת המוצא...")
                self._nav_blocking(seq, 0.0, 0.0, 0.0, timeout=180.0)
                if seq != self._nav_seq:
                    return
            saved = None
            if self.explore.get("save_name") is not None:
                name = self.explore.get("save_name") or time.strftime("explore_%Y%m%d_%H%M")
                res = self.save_map(name)
                saved = res.get("id") if res.get("ok") else None
            self._explore_set(active=False, phase="done", saved_as=saved)
            self._set_nav(state="succeeded", exploring=False, goal=None, distance_remaining=None,
                          message=done_msg + (f". נשמר בשם '{saved}'" if saved else ""))
        except Exception as exc:
            self._error(f"explore: {exc}")
            traceback.print_exc()
            self._explore_set(active=False, phase="failed")
            self._set_nav(state="failed", exploring=False, message=f"החקירה נעצרה בשגיאה: {exc}")

    # ---------------------------------------------------------------- rendering
    def _walls(self, grid) -> Tuple[np.ndarray, np.ndarray]:
        """3D walls extruded from the lidar map (cached per map update)."""
        if grid is None:
            return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint8)
        key = id(grid)
        if self._walls_cache[0] != key:
            self._walls_cache = (key, *R.grid_wall_points(grid[0], grid[1], z_step=self.voxels.voxel_size))
        return self._walls_cache[1], self._walls_cache[2]

    def render_chase(self, w: int, h: int, zmax: Optional[float]) -> bytes:
        pose = self.robot_pose()
        with self.lock:
            pts, cols = self.voxels.points(min_hits=2 if len(self.voxels) > 20000 else 1, z_max=zmax)
            live = self.live_points
            scan = self.scan_map_xy.copy()
            plan = self.plan_xy.copy()
            grid = self.grid
        wall_pts, wall_cols = self._walls(grid)
        pts = np.concatenate([wall_pts, pts])
        cols = np.concatenate([wall_cols, cols])
        if live is not None and live[0].shape[0]:
            pts = np.concatenate([pts, live[0]])
            cols = np.concatenate([cols, live[1]])
        x, y, yaw = pose if pose else (0.0, 0.0, 0.0)
        # keep only the neighbourhood (fast on the Pi)
        near = (np.abs(pts[:, 0] - x) < 8) & (np.abs(pts[:, 1] - y) < 8)
        cam = R.chase_camera(x, y, yaw)
        img = R.render_view(pts[near], cols[near], cam, w, h, self.voxels.voxel_size,
                            robot=(x, y, yaw) if pose else None, scan_xy=scan, path_xy=plan,
                            grid_center=np.array([x, y, 0.0]))
        if pose is None:
            self._stamp(img, "no pose (TF map->base_footprint)")
        return R.encode_jpeg(img, 75)

    def render_overview(self, view: str, az: float, w: int, h: int, zmax: Optional[float],
                        voxels: Optional[VoxelMap] = None, robot: bool = True, grid=None) -> bytes:
        with self.lock:
            vm = voxels or self.voxels
            pts, cols = vm.points(min_hits=2 if len(vm) > 20000 else 1, z_max=zmax)
            plan = self.plan_xy.copy()
            if voxels is None and grid is None:
                grid = self.grid
        if grid is not None:
            wall_pts, wall_cols = (self._walls(grid) if grid is self.grid
                                   else R.grid_wall_points(grid[0], grid[1], z_step=vm.voxel_size))
            pts = np.concatenate([wall_pts, pts])
            cols = np.concatenate([wall_cols, cols])
        pose = self.robot_pose() if robot else None
        if pts.shape[0] == 0:
            img = R._background(w, h)
            self._stamp(img, "empty model - drive the robot with SLAM / OAK running")
            return R.encode_jpeg(img, 80)
        bmin, bmax = pts.min(axis=0), pts.max(axis=0)
        cam = R.overview_camera(bmin.copy(), bmax.copy(), view, az, w, h)
        img = R.render_view(pts, cols, cam, w, h, vm.voxel_size, robot=pose, path_xy=plan, fog_far=1e9)
        return R.encode_jpeg(img, 85)

    @staticmethod
    def _stamp(img: np.ndarray, text: str) -> None:
        if R.cv2 is not None:  # Hebrew glyphs are not in Hershey fonts; the UI shows its own text too
            R.cv2.putText(img, "".join(c if ord(c) < 128 else "" for c in text) or "no data", (12, 24),
                          R.cv2.FONT_HERSHEY_SIMPLEX, 0.6, (230, 230, 230), 1, R.cv2.LINE_AA)

    def render_map2d(self, target_px: int) -> Tuple[Optional[bytes], Optional[Dict]]:
        with self.lock:
            grid = self.grid
            scan = self.scan_map_xy.copy()
            plan = self.plan_xy.copy()
            wps = [tuple(w) for w in self.waypoints]
            goal = self.nav.get("goal") if self.nav.get("state") in ("starting", "navigating") else None
        if grid is None:
            return None, None
        img, meta = R.render_map2d(grid[0], grid[1], target_px=target_px, robot=self.robot_pose(), scan_xy=scan,
                                   path_xy=plan, goal=tuple(goal) if goal else None, waypoints=wps)
        return R.encode_png(img), meta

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
                "voxels": len(self.voxels),
                "voxel_size": self.voxels.voxel_size,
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
        st["saved_maps"] = self.list_maps()
        return st

    # ---------------------------------------------------------------- actions
    def action(self, body: Dict[str, Any]) -> Dict[str, Any]:
        a = str(body.get("action", ""))
        f = lambda k, d=0.0: float(body.get(k, d))  # noqa: E731
        if a == "start_mapping":
            return self.start_mapping(bool(body.get("reset", True)))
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
                self.voxels = VoxelMap(VOXEL_SIZE)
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
                            vm, grid = None, None
                            if q.get("map"):
                                d = MAPS_DIR / safe_name(q["map"])
                                vm = VoxelMap.load(d / "voxels.npz") if (d / "voxels.npz").exists() else VoxelMap(VOXEL_SIZE)
                                grid = load_saved_grid(d)
                            jpg = node.render_overview("top" if view == "top" else "iso", float(q.get("az", 0)),
                                                       w, h, zmax, voxels=vm, robot=vm is None, grid=grid)
                    finally:
                        node.render_lock.release()
                    return self._send(200, jpg, "image/jpeg")
                m = re.match(r"^/maps/([^/]+)/preview_(iso|2d)\.jpg$", unquote(u.path))
                if m:
                    p = MAPS_DIR / safe_name(m.group(1)) / f"preview_{m.group(2)}.jpg"
                    return self._send(200, p.read_bytes(), "image/jpeg") if p.exists() else self._json({}, 404)
                return self._json({"ok": False, "message": "not found"}, 404)
            except Exception as exc:
                node._error(f"GET {u.path}: {exc}")
                traceback.print_exc()
                return self._json({"ok": False, "message": str(exc)}, 500)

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
