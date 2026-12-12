"""
Frontier & reactive exploration for autonomous self-mapping on the UGV Beast.

Combines:
  1. Map frontier detection (`find_frontiers`): locates known-free map cells touching unknown space so
     the robot knows where unmapped areas remain and when the map is complete.
  2. Direct body-frame reactive guidance (`front_bumper_clearance`, `corridor_free_run`,
     `pick_explore_direction`): drives straight into open/unmapped space using live 360-deg LiDAR +
     front OAK depth in `base_footprint` (zero SLAM/odometry yaw lag), stopping at `STOP_CLEARANCE_M`
     (0.20 m = 20 cm from the physical front bumper) to turn gently toward the next open area.

Pure numpy + OpenCV (no ROS) so it can be unit-tested on any PC.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None


# Physical UGV Beast chassis around `base_footprint` (~0.26 m long x 0.22 m wide)
ROBOT_HALF_LENGTH = 0.13   # m; front bumper is at x = +0.13 m, rear bumper at x = -0.13 m
ROBOT_HALF_WIDTH = 0.11    # m; outer track edges are at y = +-0.11 m
LANE_HALF_WIDTH = 0.15     # m; driving corridor half-width (11 cm track + 4 cm side clearance)
STOP_CLEARANCE_M = 0.20    # m; stop & turn when an obstacle is 20 cm from the front bumper


def wrap_angle(angle_rad: float) -> float:
    """Wraps an angle in radians to [-pi, pi]."""
    return (float(angle_rad) + math.pi) % (2.0 * math.pi) - math.pi


@dataclass
class Frontier:
    x: float            # goal point (map frame, meters)
    y: float
    size_m: float       # frontier length (meters)
    distance: float     # straight-line distance from the robot
    score: float


def find_frontiers(data: np.ndarray, width: int, height: int, resolution: float, origin_x: float,
                   origin_y: float, robot_xy: Tuple[float, float],
                   blacklist: Sequence[Tuple[float, float]] = (), clearance_m: float = 0.18,
                   min_size_m: float = 0.3, min_goal_dist: float = 0.35, blacklist_radius: float = 0.45
                   ) -> List[Frontier]:
    """All usable frontiers, best first."""
    if cv2 is None:
        raise RuntimeError("OpenCV is required for exploration")
    g = np.asarray(data, dtype=np.int16).reshape(height, width)
    unknown = g < 0
    occupied = g >= 50
    free = (g >= 0) & (g < 50)

    # free cells with an unknown 4-neighbour
    up = np.pad(unknown, 1, constant_values=False)
    touches_unknown = up[:-2, 1:-1] | up[2:, 1:-1] | up[1:-1, :-2] | up[1:-1, 2:]
    frontier = free & touches_unknown

    # metric distance to the nearest obstacle (unknown counts as free here; the planner allows unknown)
    clear = cv2.distanceTransform((~occupied).astype(np.uint8), cv2.DIST_L2, 5) * resolution
    safe = clear >= clearance_m

    # reachability: free + safe cells connected to the robot (8-connectivity)
    rc = int((robot_xy[0] - origin_x) / resolution)
    rr = int((robot_xy[1] - origin_y) / resolution)
    reach_mask = (free & (clear >= clearance_m * 0.6)).astype(np.uint8)
    reachable = None
    if 0 <= rr < height and 0 <= rc < width:
        _, comp = cv2.connectedComponents(reach_mask, connectivity=8)
        # the robot cell itself may be unknown / noisy right under the robot: look around it
        r0, r1 = max(0, rr - 4), min(height, rr + 5)
        c0, c1 = max(0, rc - 4), min(width, rc + 5)
        labels = comp[r0:r1, c0:c1]
        labels = labels[labels > 0]
        if labels.size:
            reachable = comp == np.bincount(labels).argmax()

    n, lab, stats, cents = cv2.connectedComponentsWithStats(frontier.astype(np.uint8), connectivity=8)
    out: List[Frontier] = []
    min_cells = max(2, int(min_size_m / resolution))
    for k in range(1, n):
        size = int(stats[k, cv2.CC_STAT_AREA])
        if size < min_cells:
            continue
        rows, cols = np.nonzero(lab == k)
        ok = safe[rows, cols]
        if reachable is not None:
            ok &= reachable[rows, cols]
        if not np.any(ok):
            # frontier cells hug a wall: use the nearest safe+reachable free cell within 0.6 m instead
            cand = free & safe if reachable is None else (free & safe & reachable)
            win = int(0.6 / resolution)
            cr, cc = int(cents[k][1]), int(cents[k][0])
            r0, r1 = max(0, cr - win), min(height, cr + win + 1)
            c0, c1 = max(0, cc - win), min(width, cc + win + 1)
            sub_r, sub_c = np.nonzero(cand[r0:r1, c0:c1])
            if sub_r.size == 0:
                continue
            rows, cols = sub_r + r0, sub_c + c0
        else:
            rows, cols = rows[ok], cols[ok]
        cx, cy = cents[k]
        i = int(np.argmin((cols - cx) ** 2 + (rows - cy) ** 2))
        gx = origin_x + (cols[i] + 0.5) * resolution
        gy = origin_y + (rows[i] + 0.5) * resolution
        dist = math.hypot(gx - robot_xy[0], gy - robot_xy[1])
        if dist < min_goal_dist:
            continue
        if any(math.hypot(gx - bx, gy - by) < blacklist_radius for bx, by in blacklist):
            continue
        size_m = size * resolution
        out.append(Frontier(gx, gy, size_m, dist, size_m / (dist + 0.75)))
    out.sort(key=lambda f: f.score, reverse=True)
    return out


def best_frontier(*args, **kwargs) -> Optional[Frontier]:
    found = find_frontiers(*args, **kwargs)
    return found[0] if found else None


# ------------------------------------------------------------------------------------------------
# Direct reactive obstacle clearance & direction selection (body frame: +x forward, +y left)
# ------------------------------------------------------------------------------------------------
def speckle_mask(pts_xy: np.ndarray, cell_m: float = 0.08, min_hits: int = 3) -> np.ndarray:
    """True for points in a cell_m cell with at least min_hits points: drops isolated 1-2 pixel stereo
    speckles while keeping real low obstacles (chair bases, bags). Points must come from ONE depth frame."""
    pts = np.asarray(pts_xy, dtype=np.float32).reshape(-1, 2)
    if pts.shape[0] < min_hits:
        return np.zeros(pts.shape[0], dtype=bool)
    gx = np.floor(pts[:, 0] / cell_m).astype(np.int64)
    gy = np.floor(pts[:, 1] / cell_m).astype(np.int64)
    keys = (gx << 20) ^ (gy & 0xFFFFF)
    _, inv, counts = np.unique(keys, return_inverse=True, return_counts=True)
    return counts[inv] >= min_hits


def _oak_points(oak_xy: Optional[np.ndarray]) -> np.ndarray:
    """Camera obstacle points in the body frame, minus returns from the robot itself. They come from
    ObstacleMemory and were already cleaned of speckles there (frame by frame)."""
    if oak_xy is None:
        return np.zeros((0, 2), dtype=np.float32)
    pts = np.asarray(oak_xy, dtype=np.float32).reshape(-1, 2)
    ok = np.isfinite(pts).all(axis=1) & ((np.abs(pts[:, 0]) > 0.12) | (np.abs(pts[:, 1]) > 0.10))
    return pts[ok]


# ------------------------------------------------------------------------------------------------
# Camera obstacle memory
# ------------------------------------------------------------------------------------------------
# The OAK-D Lite is 16 cm above the floor and looks level, with a ~69 deg wide depth image (aligned to
# RGB, ~42 deg tall). Stereo depth starts only ~0.35 m out (480P, no extended disparity), and the lower
# edge of the image meets the top of a 6 cm object ~0.26 m out. So the last ~0.3 m in front of the
# bumper is blind: a chair base or bag under the 17.7 cm lidar plane leaves the image just before the
# robot reaches it. Using only the latest frame, the robot forgot it there and drove into it.
CAM_SEE_MIN_M = 0.45            # from the camera: closer than this, an obstacle may be out of the image
CAM_SEE_MAX_M = 1.6             # farther than this, stereo misses too much to prove a spot is free
CAM_SEE_HALF_FOV = math.radians(28.0)


class ObstacleMemory:
    """Camera obstacles kept in the odom frame after they leave the camera view (pure numpy, no ROS).

    A remembered cell is dropped when:
      * the camera looks straight at it (well inside the view) `miss_frames` frames in a row without
        seeing it again;
      * the robot body drives over it;
      * it was not seen for `ttl` seconds, or it is more than `keep_radius` from the robot.
    Sticky cells (`inject`: a place the robot got stuck on, which the camera may not see at all) skip
    the camera check until their own expiry.
    """

    def __init__(self, cell_m: float = 0.03, ttl: float = 15.0, miss_frames: int = 3,
                 keep_radius: float = 3.0) -> None:
        import threading
        self.cell_m = cell_m
        self.ttl = ttl
        self.miss_frames = miss_frames
        self.keep_radius = keep_radius
        self._lock = threading.Lock()
        # key -> [x, y, last_seen, misses, sticky_until]
        self._cells: dict = {}

    def _key(self, x: float, y: float) -> Tuple[int, int]:
        return int(math.floor(x / self.cell_m)), int(math.floor(y / self.cell_m))

    def __len__(self) -> int:
        return len(self._cells)

    def clear(self) -> None:
        with self._lock:
            self._cells.clear()

    def update(self, obs_xy: np.ndarray, now: float, cam_xy: Tuple[float, float], cam_yaw: float) -> None:
        """Adds one camera frame: `obs_xy` (odom frame) are its obstacle points, already cleaned of
        speckles, and the camera was at `cam_xy` looking along `cam_yaw` (odom frame)."""
        obs = np.asarray(obs_xy, dtype=np.float64).reshape(-1, 2)
        seen = set()
        with self._lock:
            if obs.shape[0]:
                keys = np.floor(obs / self.cell_m).astype(np.int64)
                _, first = np.unique(keys, axis=0, return_index=True)
                for i in first:
                    k = (int(keys[i, 0]), int(keys[i, 1]))
                    seen.add(k)
                    c = self._cells.get(k)
                    if c is None:
                        self._cells[k] = [float(obs[i, 0]), float(obs[i, 1]), now, 0, 0.0]
                    else:
                        c[2], c[3] = now, 0
            cx, cy = cam_xy
            for k, c in list(self._cells.items()):
                if k in seen or c[4] > now:
                    continue
                d = math.hypot(c[0] - cx, c[1] - cy)
                rel = wrap_angle(math.atan2(c[1] - cy, c[0] - cx) - cam_yaw)
                if CAM_SEE_MIN_M <= d <= CAM_SEE_MAX_M and abs(rel) <= CAM_SEE_HALF_FOV:
                    c[3] += 1
                    if c[3] >= self.miss_frames:
                        del self._cells[k]

    def inject(self, pts_xy: np.ndarray, now: float, sticky_sec: float = 30.0) -> None:
        """Remembers points the camera cannot confirm (where the robot got stuck)."""
        with self._lock:
            for x, y in np.asarray(pts_xy, dtype=np.float64).reshape(-1, 2):
                self._cells[self._key(x, y)] = [float(x), float(y), now, 0, now + sticky_sec]

    def prune(self, now: float, robot_pose: Tuple[float, float, float]) -> None:
        """Drops expired cells, far cells, and cells under the robot body (it drove over them)."""
        rx, ry, ryaw = robot_pose
        c_, s_ = math.cos(ryaw), math.sin(ryaw)
        with self._lock:
            for k, c in list(self._cells.items()):
                dx, dy = c[0] - rx, c[1] - ry
                if (now - c[2] > self.ttl and now > c[4]) or dx * dx + dy * dy > self.keep_radius ** 2:
                    del self._cells[k]
                    continue
                bx, by = c_ * dx + s_ * dy, -s_ * dx + c_ * dy
                if abs(bx) < ROBOT_HALF_LENGTH and abs(by) < ROBOT_HALF_WIDTH:
                    del self._cells[k]

    def points(self) -> np.ndarray:
        """All remembered points (odom frame), shape (N, 2)."""
        with self._lock:
            if not self._cells:
                return np.zeros((0, 2), dtype=np.float32)
            return np.array([(c[0], c[1]) for c in self._cells.values()], dtype=np.float32)


def to_body(pts_xy: np.ndarray, pose: Tuple[float, float, float]) -> np.ndarray:
    """odom/map-frame points -> body frame of a robot at `pose` (x, y, yaw)."""
    pts = np.asarray(pts_xy, dtype=np.float32).reshape(-1, 2)
    c, s = math.cos(pose[2]), math.sin(pose[2])
    dx, dy = pts[:, 0] - pose[0], pts[:, 1] - pose[1]
    return np.stack([c * dx + s * dy, -s * dx + c * dy], axis=1).astype(np.float32)


def to_world(pts_xy: np.ndarray, pose: Tuple[float, float, float]) -> np.ndarray:
    """Body-frame points of a robot at `pose` -> odom/map frame."""
    pts = np.asarray(pts_xy, dtype=np.float32).reshape(-1, 2)
    c, s = math.cos(pose[2]), math.sin(pose[2])
    return np.stack([pose[0] + c * pts[:, 0] - s * pts[:, 1],
                     pose[1] + s * pts[:, 0] + c * pts[:, 1]], axis=1).astype(np.float32)


def stuck_marker_points(lane_half_w: float = ROBOT_HALF_WIDTH) -> np.ndarray:
    """Body-frame points across the front of the robot, just past the bumper: where it got stuck."""
    ys = np.arange(-lane_half_w, lane_half_w + 1e-6, 0.03, dtype=np.float32)
    xs = np.full_like(ys, ROBOT_HALF_LENGTH + 0.04)
    return np.stack([xs, ys], axis=1)


def front_bumper_clearance(scan_xy: np.ndarray, oak_xy: Optional[np.ndarray] = None,
                           lane_half_w: float = LANE_HALF_WIDTH) -> float:
    """Distance (m) from the physical front bumper (x=+0.13 m) to the nearest obstacle in the forward lane."""
    best = 10.0
    if scan_xy is not None:
        s = np.asarray(scan_xy, dtype=np.float32).reshape(-1, 2)
        if s.shape[0]:
            in_lane = (
                np.isfinite(s).all(axis=1)
                & (s[:, 0] > ROBOT_HALF_LENGTH - 0.02)
                & (np.abs(s[:, 1]) <= lane_half_w)
            )
            if np.any(in_lane):
                best = min(best, float(np.min(s[in_lane, 0])) - ROBOT_HALF_LENGTH)

    oak_clean = _oak_points(oak_xy)
    if oak_clean.shape[0]:
        in_lane = (oak_clean[:, 0] > ROBOT_HALF_LENGTH - 0.02) & (np.abs(oak_clean[:, 1]) <= lane_half_w)
        xs = oak_clean[in_lane, 0]
        if xs.shape[0] >= 3:
            kth = float(np.partition(xs, 2)[2])
            best = min(best, kth - ROBOT_HALF_LENGTH)
        elif xs.shape[0] > 0:
            best = min(best, float(np.min(xs)) - ROBOT_HALF_LENGTH)

    return max(0.0, best)


def rear_bumper_clearance(scan_xy: np.ndarray, lane_half_w: float = LANE_HALF_WIDTH) -> float:
    """Distance (m) from the rear bumper (x=-0.13 m) to the nearest LiDAR obstacle behind the robot."""
    if scan_xy is None:
        return 10.0
    s = np.asarray(scan_xy, dtype=np.float32).reshape(-1, 2)
    if s.shape[0] == 0:
        return 10.0
    behind = (
        np.isfinite(s).all(axis=1)
        & (s[:, 0] < -(ROBOT_HALF_LENGTH - 0.01))
        & (np.abs(s[:, 1]) <= lane_half_w)
    )
    if not np.any(behind):
        return 10.0
    return max(0.0, float(np.min(-s[behind, 0])) - ROBOT_HALF_LENGTH)


def side_steering_bias(scan_xy: np.ndarray, oak_xy: Optional[np.ndarray] = None,
                       max_bias: float = 0.16) -> float:
    """Gentle angular velocity nudge (rad/s, +left / -right) away from close side walls while cruising."""
    parts = []
    if scan_xy is not None:
        s = np.asarray(scan_xy, dtype=np.float32).reshape(-1, 2)
        if s.shape[0]:
            parts.append(s[np.isfinite(s).all(axis=1)])
    oak_clean = _oak_points(oak_xy)
    if oak_clean.shape[0]:
        parts.append(oak_clean)
    if not parts:
        return 0.0
    pts = np.vstack(parts)
    fwd = (pts[:, 0] > 0.05) & (pts[:, 0] < 0.50)
    left_pts = pts[fwd & (pts[:, 1] > ROBOT_HALF_WIDTH) & (pts[:, 1] < 0.28)]
    right_pts = pts[fwd & (pts[:, 1] < -ROBOT_HALF_WIDTH) & (pts[:, 1] > -0.28)]

    left_gap = (float(np.min(left_pts[:, 1])) - ROBOT_HALF_WIDTH) if left_pts.shape[0] else 0.30
    right_gap = (float(np.min(-right_pts[:, 1])) - ROBOT_HALF_WIDTH) if right_pts.shape[0] else 0.30

    push = 0.0
    # Close obstacle on left -> steer gently right (negative); close on right -> steer left (positive)
    if left_gap < 0.14:
        push -= (0.14 - left_gap) / 0.14 * max_bias
    if right_gap < 0.14:
        push += (0.14 - right_gap) / 0.14 * max_bias
    return max(-max_bias, min(max_bias, push))


def corridor_free_run(pts_xy: np.ndarray, angle_rel: float, lane_half_w: float = LANE_HALF_WIDTH,
                      stop_clearance: float = STOP_CLEARANCE_M, max_run: float = 4.0) -> float:
    """How far (m) the robot can drive along `angle_rel` before its front bumper is `stop_clearance` from an obstacle."""
    if pts_xy.shape[0] == 0:
        return max_run
    c = math.cos(-angle_rel)
    s = math.sin(-angle_rel)
    rx = pts_xy[:, 0] * c - pts_xy[:, 1] * s
    ry = pts_xy[:, 0] * s + pts_xy[:, 1] * c
    in_lane = (rx > ROBOT_HALF_LENGTH - 0.02) & (np.abs(ry) <= lane_half_w)
    if not np.any(in_lane):
        return max_run
    nearest_bumper = max(0.0, float(np.min(rx[in_lane])) - ROBOT_HALF_LENGTH)
    return min(max_run, max(0.0, nearest_bumper - stop_clearance))


@dataclass
class ExploreChoice:
    target_yaw: float               # map-frame heading (radians) to turn to
    goal_xy: Tuple[float, float]    # map-frame point (meters) at the end of this scan leg
    free_run_m: float               # clear forward travel (meters) available before 20 cm stop
    is_frontier: bool               # True when guided by an unmapped frontier


def pick_explore_direction(
    robot_pose: Tuple[float, float, float],
    scan_base_xy: np.ndarray,
    frontiers: Sequence[Frontier] = (),
    oak_base_xy: Optional[np.ndarray] = None,
    avoid_headings: Sequence[float] = (),
    stop_clearance: float = STOP_CLEARANCE_M,
    min_run_m: float = 0.22,
) -> Optional[ExploreChoice]:
    """Picks the best open direction to turn to and drive straight along.

    Prefers wide-open corridors aligned with unmapped frontiers, avoids obstacles within
    `stop_clearance` (20 cm) + `min_run_m`, and penalizes immediately bouncing straight back along
    `avoid_headings` unless dead-ended.
    """
    rx, ry, ryaw = robot_pose
    parts = []
    if scan_base_xy is not None:
        s = np.asarray(scan_base_xy, dtype=np.float32).reshape(-1, 2)
        if s.shape[0]:
            ok = np.isfinite(s).all(axis=1) & ((np.abs(s[:, 0]) > 0.12) | (np.abs(s[:, 1]) > 0.10))
            if np.any(ok):
                parts.append(s[ok])
    oak_clean = _oak_points(oak_base_xy)
    if oak_clean.shape[0]:
        parts.append(oak_clean)
    pts_xy = np.vstack(parts) if parts else np.zeros((0, 2), dtype=np.float32)

    # 36 uniform directions (every 10 deg) + exact bearings to top frontiers
    cand_rels: List[float] = [math.radians(deg) for deg in range(-180, 180, 10)]
    top_frontiers = list(frontiers[:8])
    frontier_bearings: List[Tuple[float, Frontier]] = []
    for f in top_frontiers:
        bearing = math.atan2(f.y - ry, f.x - rx)
        frontier_bearings.append((bearing, f))
        cand_rels.append(wrap_angle(bearing - ryaw))

    def evaluate(threshold: float) -> Optional[ExploreChoice]:
        best_score = -1e9
        best_choice: Optional[ExploreChoice] = None
        for rel in cand_rels:
            run_m = corridor_free_run(pts_xy, rel, stop_clearance=stop_clearance)
            if run_m < threshold:
                continue
            world_yaw = wrap_angle(ryaw + rel)
            # Base score: open driving length + mild preference for smaller turns (smooth forward progress)
            score = 0.85 * min(run_m, 3.2) + 0.35 * math.cos(rel)

            matched_frontier: Optional[Frontier] = None
            best_f_bonus = 0.0
            for bearing, f in frontier_bearings:
                align = math.cos(wrap_angle(world_yaw - bearing))
                if align > 0.35:
                    bonus = 2.6 * (align ** 2) * min(2.2, 0.5 + f.score * 1.8)
                    if bonus > best_f_bonus:
                        best_f_bonus = bonus
                        if align > 0.92:
                            matched_frontier = f
            score += best_f_bonus

            for bad_yaw in avoid_headings:
                if abs(wrap_angle(world_yaw - bad_yaw)) < math.radians(28):
                    score -= 1.6

            if score > best_score:
                best_score = score
                if matched_frontier is not None:
                    leg = min(matched_frontier.distance, run_m)
                    gx = rx + leg * math.cos(world_yaw)
                    gy = ry + leg * math.sin(world_yaw)
                    is_f = True
                else:
                    leg = min(run_m, 2.2)
                    gx = rx + leg * math.cos(world_yaw)
                    gy = ry + leg * math.sin(world_yaw)
                    is_f = bool(best_f_bonus > 0.4)
                best_choice = ExploreChoice(world_yaw, (gx, gy), run_m, is_f)
        return best_choice

    choice = evaluate(min_run_m)
    if choice is None:
        # Tight corner: accept any direction with at least 8 cm of breathing room
        choice = evaluate(0.08)
    return choice


@dataclass
class ExploreOutcome:
    ok: bool            # False -> report the run as failed
    message: str        # operator-facing summary (Hebrew)
    save_map: bool      # whether an auto-save is worth keeping


def summarize_exploration(reached: int, failed: int, timed_out: bool) -> ExploreOutcome:
    """How an exploration run ended, and whether its map is worth auto-saving.

    "No frontiers left" only means the map is complete when no goal was skipped: skipped goals are
    blacklisted, so their frontiers disappear from the search even though the area is still unmapped.
    A run in which the robot reached no goal at all produced no usable map and is not saved.
    """
    if timed_out:
        if reached == 0:
            return ExploreOutcome(False, "הזמן המוקצב לחקירה הסתיים לפני שהרובוט הגיע ליעד כלשהו", False)
        return ExploreOutcome(True, f"הזמן המוקצב לחקירה הסתיים (הושגו {reached} יעדים)", True)
    if failed and reached == 0:
        return ExploreOutcome(False, f"החקירה נכשלה: הרובוט לא הגיע לאף יעד ({failed} יעדים דולגו)", False)
    if failed:
        return ExploreOutcome(True, f"החקירה הסתיימה חלקית: הושגו {reached} יעדים, {failed} לא היו נגישים ודולגו",
                              True)
    return ExploreOutcome(True, "המיפוי הושלם - לא נשארו אזורים לא ממופים", True)
