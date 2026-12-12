"""
Frontier exploration: picks the next place to drive to so the robot maps an unknown area by itself.

A frontier is a known-free map cell that touches unknown space. Frontier cells are grouped into
clusters; for each large-enough cluster we choose a reachable, obstacle-clear cell near its middle
and score it by (frontier size) / (distance from the robot). Goals that failed before are skipped.

Pure numpy + OpenCV (no ROS) so it can be unit-tested on a PC.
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


@dataclass
class Frontier:
    x: float            # goal point (map frame, meters)
    y: float
    size_m: float       # frontier length (meters)
    distance: float     # straight-line distance from the robot
    score: float


def find_frontiers(data: np.ndarray, width: int, height: int, resolution: float, origin_x: float,
                   origin_y: float, robot_xy: Tuple[float, float],
                   blacklist: Sequence[Tuple[float, float]] = (), clearance_m: float = 0.22,
                   min_size_m: float = 0.3, min_goal_dist: float = 0.4, blacklist_radius: float = 0.5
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
