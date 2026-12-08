"""
Display layers for the 2D map: a cleaned copy of the SLAM occupancy grid plus vector walls.

Display only. Nav2 keeps using the raw /map, because cleaning can remove real obstacles (chair legs).

The walls produced here are the "skeleton" of both views:
  * the browser draws them as crisp vector shapes on the 2D map, and
  * extrudes them into the 3D model, so 3D walls always agree with the lidar map.

Pipeline (cheap, runs only when /map changes):
  1. drop tiny occupied specks, bridge one-cell gaps in walls
  2. free space: close small gaps, open away the single lidar rays that poke into unknown space,
     fill small unknown holes that are surrounded by free space
  3. walls: smooth upsampled outline -> polygons -> Douglas-Peucker -> snap to the dominant
     (Manhattan) directions when the map clearly has them
  4. frontier cells (edge of the explored area) for the exploration overlay

Pure numpy + OpenCV (no ROS), so it can be tested on a PC. Written for numpy 1.21 / OpenCV 4.5.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover - reported by the node at startup
    cv2 = None

UNKNOWN, FREE, WALL = 0, 1, 2


@dataclass
class MapLayers:
    """All arrays are in OccupancyGrid order: row 0 = lowest y, column 0 = lowest x."""
    classes: np.ndarray            # (H, W) uint8: UNKNOWN / FREE / WALL (any obstacle)
    wall_mask: np.ndarray          # (H, W) bool, cleaned obstacle cells that are walls (tall)
    wall_dist: np.ndarray          # (H, W) float32, meters to the nearest wall cell
    occ_dist: np.ndarray           # (H, W) float32, meters to the nearest obstacle cell (walls + furniture)
    walls: List[Dict]              # [{"outer": [[x, y], ...], "holes": [[[x, y], ...], ...]}], meters
    furniture: List[Dict]          # same format: lidar obstacles the camera saw over (low objects)
    frontier_xy: np.ndarray        # (N, 2) float32, meters
    manhattan_deg: Optional[float]  # dominant wall direction when the walls were snapped
    resolution: float
    origin_x: float
    origin_y: float
    width: int
    height: int

    def cell_of(self, xy: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(N, 2) meters -> (row, col, inside) index arrays."""
        c = np.floor((xy[:, 0] - self.origin_x) / self.resolution).astype(np.int64)
        r = np.floor((xy[:, 1] - self.origin_y) / self.resolution).astype(np.int64)
        inside = (r >= 0) & (r < self.height) & (c >= 0) & (c < self.width)
        return np.clip(r, 0, self.height - 1), np.clip(c, 0, self.width - 1), inside

    def to_json(self) -> Dict:
        return {
            "resolution": self.resolution, "origin_x": self.origin_x, "origin_y": self.origin_y,
            "width": self.width, "height": self.height, "walls": self.walls, "furniture": self.furniture,
            "frontiers": np.round(self.frontier_xy, 3).tolist(), "manhattan_deg": self.manhattan_deg,
        }


def _disk(n: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (n, n))


def _odd(x: float, lo: int = 3) -> int:
    n = max(lo, int(round(x)))
    return n if n % 2 else n + 1


# ------------------------------------------------------------------------------------------------
# 1 + 2: cleaning
# ------------------------------------------------------------------------------------------------
def clean_grid(data: np.ndarray, width: int, height: int, resolution: float,
               min_wall_cells: int = 3, spike_m: float = 0.18, hole_max_m2: float = 0.3
               ) -> Tuple[np.ndarray, np.ndarray]:
    """OccupancyGrid data -> (free mask, wall mask), both cleaned for display."""
    g = np.asarray(data, dtype=np.int16).reshape(height, width)
    occ = g >= 50
    free = (g >= 0) & (g < 50)

    # specks: occupied blobs smaller than a few cells are almost always lidar noise
    n, lab, stats, _ = cv2.connectedComponentsWithStats(occ.astype(np.uint8), connectivity=8)
    keep = stats[:, cv2.CC_STAT_AREA] >= min_wall_cells
    keep[0] = False
    occ = keep[lab]
    # far walls are dotted (lidar ray spacing > cell size): bridge one-cell gaps
    occ = cv2.morphologyEx(occ.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)).astype(bool)

    # free space: close pin-holes between rays, then open away the rays that poke into unknown space.
    # Walls count as "free-like" during the opening so free space right next to a wall is not eroded.
    f = cv2.morphologyEx((free & ~occ).astype(np.uint8), cv2.MORPH_CLOSE, _disk(3)).astype(bool) & ~occ
    k = _odd(spike_m / resolution)
    f = cv2.morphologyEx((f | occ).astype(np.uint8), cv2.MORPH_OPEN, _disk(k)).astype(bool) & ~occ

    # small unknown holes surrounded (mostly) by free space are lidar shadows: show them as floor
    unk = ~(f | occ)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(unk.astype(np.uint8), connectivity=4)
    max_cells = hole_max_m2 / (resolution * resolution)
    ring_k = np.ones((3, 3), np.uint8)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area > max_cells or x == 0 or y == 0 or x + w >= width or y + h >= height:
            continue
        y0, y1, x0, x1 = y - 1, y + h + 1, x - 1, x + w + 1
        sub = lab[y0:y1, x0:x1] == i
        ring = cv2.dilate(sub.astype(np.uint8), ring_k).astype(bool) & ~sub
        if ring.any() and f[y0:y1, x0:x1][ring].mean() >= 0.6:
            f[y0:y1, x0:x1][sub] = True
    return f, occ


# ------------------------------------------------------------------------------------------------
# 3: vector walls
# ------------------------------------------------------------------------------------------------
def _contours_to_polygons(mask: np.ndarray, resolution: float, origin_x: float, origin_y: float,
                          up: int = 4, blur_cells: float = 0.7, threshold: float = 0.3,
                          eps_cells: float = 1.0, min_area_cells: float = 2.0,
                          fill_hole_m2: float = 0.5) -> List[Dict]:
    m = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), blur_cells)
    big = cv2.resize(m, (mask.shape[1] * up, mask.shape[0] * up), interpolation=cv2.INTER_LINEAR)
    bw = (big >= threshold).astype(np.uint8)
    found = cv2.findContours(bw, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    contours, hier = found[-2], found[-1]
    if hier is None or not len(contours):
        return []
    hier = hier[0]
    min_area = min_area_cells * up * up
    eps = eps_cells * up
    # holes this small are the unseen inside of a pillar or a cabinet: draw the object solid
    fill_hole = fill_hole_m2 / (resolution * resolution) * up * up

    def ring(c: np.ndarray, min_a: float = min_area) -> Optional[np.ndarray]:
        if abs(cv2.contourArea(c)) < min_a:
            return None
        a = cv2.approxPolyDP(c, eps, True).reshape(-1, 2).astype(np.float64)
        if a.shape[0] < 3:
            return None
        # upsampled pixel centre -> meters (cv2.resize keeps pixel centres aligned)
        x = origin_x + (a[:, 0] + 0.5) / up * resolution
        y = origin_y + (a[:, 1] + 0.5) / up * resolution
        return np.stack([x, y], axis=1)

    polys: List[Dict] = []
    for i in range(len(contours)):
        if hier[i][3] != -1:  # holes are collected with their parent
            continue
        outer = ring(contours[i])
        if outer is None:
            continue
        holes = []
        child = hier[i][2]
        while child != -1:
            h = ring(contours[child], fill_hole)
            if h is not None:
                holes.append(h)
            child = hier[child][0]
        polys.append({"outer": outer, "holes": holes})
    return polys


def dominant_direction(mask: np.ndarray, min_strength: float = 0.35) -> Optional[float]:
    """Dominant wall direction in degrees [0, 90) from the wall-mask gradients (structure tensor on the
    90-degree period), or None when the walls are not mostly orthogonal. Gradients are used instead of
    polygon edges because rasterised slanted walls are staircases whose short edges bias the angle."""
    m = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 1.2)
    gx = cv2.Sobel(m, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(m, cv2.CV_32F, 0, 1, ksize=3)
    w = (gx * gx + gy * gy).astype(np.float64)
    total = w.sum()
    if total <= 1e-9:
        return None
    th4 = 4.0 * np.arctan2(gy, gx).astype(np.float64)
    z = complex(np.sum(w * np.cos(th4)), np.sum(w * np.sin(th4)))
    if abs(z) / total < min_strength:
        return None
    return float(np.degrees(np.angle(z)) / 4.0) % 90.0


def _snap_ring(pts: np.ndarray, theta0: float, tol_deg: float, max_move: float, min_len: float,
               merge_off: float, absorb_len: float) -> np.ndarray:
    """Straightens one polygon ring: edges close to the dominant axes are snapped to them, consecutive
    snapped edges on the same wall line are merged into one line (short staircase steps between them
    are absorbed), and the corners are recomputed as intersections of the resulting lines."""
    n = pts.shape[0]
    if n < 3:
        return pts
    nxt = np.roll(pts, -1, axis=0)
    d = nxt - pts
    length = np.hypot(d[:, 0], d[:, 1])
    ang = np.degrees(np.arctan2(d[:, 1], d[:, 0]))
    rel = (ang - theta0 + 45.0) % 90.0 - 45.0          # offset from the closest axis
    snap = (np.abs(rel) <= tol_deg) & (length >= min_len)
    axis = np.round((ang - rel - theta0) / 90.0).astype(int) % 2
    mids = (pts + nxt) / 2.0
    ax_dir = [np.array([math.cos(math.radians(theta0 + 90.0 * a)), math.sin(math.radians(theta0 + 90.0 * a))])
              for a in (0, 1)]
    ax_nrm = [np.array([-v[1], v[0]]) for v in ax_dir]
    off = np.array([np.dot(mids[i], ax_nrm[axis[i]]) for i in range(n)])

    def joins(cur_axis: int, cur_off: float, j: int, ref: int) -> bool:
        # same axis, same wall line and the same direction: the two sides of a thin wall run in
        # opposite directions and must never be merged into one line
        return (bool(snap[j]) and axis[j] == cur_axis and abs(off[j] - cur_off) <= merge_off
                and float(np.dot(d[j], d[ref])) > 0.0)

    # start at an edge that cannot be merged into the previous one, so groups never wrap around
    start = None
    for i in range(n):
        p = (i - 1) % n
        if not (snap[i] and snap[p] and axis[i] == axis[p] and abs(off[i] - off[p]) <= merge_off
                and float(np.dot(d[i], d[p])) > 0.0):
            start = i
            break
    if start is None:
        return pts

    # groups: (first edge index, line point, line direction)
    groups = []
    k = 0
    while k < n:
        i = (start + k) % n
        if not snap[i]:
            groups.append((i, mids[i], d[i] / max(length[i], 1e-9)))
            k += 1
            continue
        a, wsum, osum, members = axis[i], length[i], off[i] * length[i], 1
        while k + members < n:
            j = (start + k + members) % n
            cur = osum / wsum
            if joins(a, cur, j, i):
                wsum += length[j]
                osum += off[j] * length[j]
                members += 1
            elif (not snap[j] and length[j] <= absorb_len and k + members + 1 < n
                  and joins(a, cur, (j + 1) % n, i)):
                members += 1  # absorb a staircase step; the next edge joins on the next pass
            else:
                break
        o = osum / wsum
        u = ax_dir[a] if np.dot(ax_dir[a], d[i]) >= 0 else -ax_dir[a]
        p0 = mids[i] + (o - off[i]) * ax_nrm[a]
        groups.append((i, p0, u))
        k += members

    out: List[np.ndarray] = []
    g = len(groups)
    if g < 3:
        return pts
    for gi in range(g):
        _, p1, d1 = groups[gi - 1]
        first, p2, d2 = groups[gi]
        v = pts[first]
        cross = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(cross) > 0.3:
            t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / cross
            q = p1 + t * d1
            out.append(q if np.hypot(*(q - v)) <= max_move else v)
        else:  # (almost) parallel neighbours: a real jog -> two right-angle corners
            q1 = p1 + np.dot(v - p1, d1) * d1
            q2 = p2 + np.dot(v - p2, d2) * d2
            if np.hypot(*(q1 - q2)) < 1e-3:
                out.append(q1)
            elif max(np.hypot(*(q1 - v)), np.hypot(*(q2 - v))) <= max_move:
                out.extend([q1, q2])
            else:
                out.append(v)
    r = np.array(out)
    keep = np.hypot(*(np.roll(r, -1, axis=0) - r).T) > 1e-3  # duplicates
    r = r[keep]
    if r.shape[0] >= 3:  # collinear points
        a_, b_ = np.roll(r, 1, axis=0) - r, np.roll(r, -1, axis=0) - r
        col = np.abs(a_[:, 0] * b_[:, 1] - a_[:, 1] * b_[:, 0]) < 1e-6
        r = r[~col]
    return r if r.shape[0] >= 3 else pts


def vectorize_walls(wall_mask: np.ndarray, resolution: float, origin_x: float, origin_y: float,
                    manhattan: bool = True, theta0: Optional[float] = None) -> Tuple[List[Dict], Optional[float]]:
    polys = _contours_to_polygons(wall_mask, resolution, origin_x, origin_y)
    if theta0 is None and manhattan:
        theta0 = dominant_direction(wall_mask)
    if theta0 is not None:
        kw = dict(theta0=theta0, tol_deg=14.0, max_move=3.0 * resolution, min_len=1.5 * resolution,
                  merge_off=1.6 * resolution, absorb_len=2.5 * resolution)
        polys = [{"outer": _snap_ring(p["outer"], **kw), "holes": [_snap_ring(h, **kw) for h in p["holes"]]}
                 for p in polys]
    out = [{"outer": np.round(p["outer"], 3).tolist(), "holes": [np.round(h, 3).tolist() for h in p["holes"]]}
           for p in polys]
    return out, theta0


# ------------------------------------------------------------------------------------------------
# Public entry point
# ------------------------------------------------------------------------------------------------
def build_layers(data: np.ndarray, width: int, height: int, resolution: float, origin_x: float,
                 origin_y: float, with_frontiers: bool = True,
                 low_top: Optional[Callable[[np.ndarray], np.ndarray]] = None) -> MapLayers:
    """`low_top(xy) -> top height or nan` (scene3d.ColumnLayer.low_top) splits lidar obstacles into walls
    and low furniture. Without it every obstacle is treated as a wall."""
    if cv2 is None:
        raise RuntimeError("OpenCV is required for the map layers")
    free, occ = clean_grid(data, width, height, resolution)
    classes = np.zeros((height, width), np.uint8)
    classes[free] = FREE
    classes[occ] = WALL

    low = np.zeros_like(occ)
    if low_top is not None and occ.any():
        rows, cols = np.nonzero(occ)
        xy = np.stack([origin_x + (cols + 0.5) * resolution, origin_y + (rows + 0.5) * resolution], axis=1)
        low[rows, cols] = np.isfinite(low_top(xy))
        # majority vote with the neighbours: one noisy column must not cut a wall in two
        low = (cv2.medianBlur(low.astype(np.uint8) * 255, 3) > 0) & occ
        n, lab, stats, _ = cv2.connectedComponentsWithStats(low.astype(np.uint8), connectivity=8)
        small = stats[:, cv2.CC_STAT_AREA] < 4
        small[0] = False
        low &= ~small[lab]
    tall = occ & ~low

    theta0 = dominant_direction(occ)
    walls, theta0 = vectorize_walls(tall, resolution, origin_x, origin_y, theta0=theta0)
    furniture, _ = vectorize_walls(low, resolution, origin_x, origin_y, theta0=theta0) if low.any() else ([], None)
    wall_dist = cv2.distanceTransform((~tall).astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32) * resolution
    occ_dist = cv2.distanceTransform((~occ).astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32) * resolution

    frontier_xy = np.zeros((0, 2), np.float32)
    if with_frontiers:
        unk = ~(free | occ)
        up = np.pad(unk, 1, constant_values=False)
        touches = up[:-2, 1:-1] | up[2:, 1:-1] | up[1:-1, :-2] | up[1:-1, 2:]
        fr = free & touches
        n, lab, stats, _ = cv2.connectedComponentsWithStats(fr.astype(np.uint8), connectivity=8)
        keep = stats[:, cv2.CC_STAT_AREA] >= max(3, int(0.25 / resolution))
        keep[0] = False
        rows, cols = np.nonzero(keep[lab])
        if rows.size > 1500:
            sel = np.linspace(0, rows.size - 1, 1500).astype(int)
            rows, cols = rows[sel], cols[sel]
        frontier_xy = np.stack([origin_x + (cols + 0.5) * resolution,
                                origin_y + (rows + 0.5) * resolution], axis=1).astype(np.float32)

    return MapLayers(classes=classes, wall_mask=tall, wall_dist=wall_dist, occ_dist=occ_dist, walls=walls,
                     furniture=furniture, frontier_xy=frontier_xy, manhattan_deg=theta0, resolution=float(resolution),
                     origin_x=float(origin_x), origin_y=float(origin_y), width=int(width), height=int(height))


def classes_png(layers: MapLayers) -> np.ndarray:
    """Grayscale image for the browser (row 0 = highest y, like any picture):
    0 unknown, 128 free, 192 low obstacle (furniture), 255 wall. The browser colours it with the theme tokens."""
    lut = np.array([0, 128, 255], np.uint8)
    img = lut[layers.classes]
    img[(layers.classes == WALL) & ~layers.wall_mask] = 192
    return img[::-1].copy()


# ------------------------------------------------------------------------------------------------
# Server-side picture (saved-map thumbnails and the legacy /map2d.png)
# ------------------------------------------------------------------------------------------------
UNKNOWN_RGB = (22, 29, 43)
FREE_RGB = (36, 48, 70)
WALL_RGB = (226, 232, 240)
GRID_RGB = (44, 58, 82)
FURNITURE_RGB = (104, 120, 146)


def render_layers(layers: MapLayers, target_px: int = 900, robot: Optional[Tuple[float, float, float]] = None,
                  path_xy: Optional[np.ndarray] = None, scan_xy: Optional[np.ndarray] = None,
                  goal: Optional[Tuple[float, float]] = None, waypoints: Sequence[Tuple[float, float]] = ()
                  ) -> Tuple[np.ndarray, Dict]:
    """RGB picture of the cleaned map with anti-aliased vector walls. Returns (image, meta) where meta
    has the same fields as render.render_map2d (scale = pixels per grid cell)."""
    H, W, res = layers.height, layers.width, layers.resolution
    scale = float(max(1.0, min(8.0, target_px / max(W, H, 1))))
    img_w, img_h = int(round(W * scale)), int(round(H * scale))
    lut = np.array([UNKNOWN_RGB, FREE_RGB, FREE_RGB], np.uint8)
    base = lut[layers.classes][::-1]
    img = cv2.resize(base, (img_w, img_h), interpolation=cv2.INTER_LINEAR)
    sub = 8  # fixed-point bits for cv2 drawing (sub-pixel accuracy)

    def px(xy: np.ndarray) -> np.ndarray:
        u = (xy[:, 0] - layers.origin_x) / res * scale
        v = img_h - (xy[:, 1] - layers.origin_y) / res * scale
        return np.round(np.stack([u, v], axis=1) * (1 << sub)).astype(np.int32)

    # 1 m grid on free space only
    step = scale / res
    if step >= 14:
        grid = np.zeros(img.shape[:2], np.uint8)
        x0 = (math.ceil(layers.origin_x) - layers.origin_x) / res * scale
        for k in range(int(img_w / step) + 2):
            u = int(round(x0 + k * step))
            cv2.line(grid, (u, 0), (u, img_h), 255, 1)
        y0 = (layers.origin_y + H * res - math.floor(layers.origin_y + H * res)) / res * scale
        for k in range(int(img_h / step) + 2):
            v = int(round(y0 + k * step))
            cv2.line(grid, (0, v), (img_w, v), 255, 1)
        free_big = cv2.resize((layers.classes[::-1] == FREE).astype(np.uint8), (img_w, img_h),
                              interpolation=cv2.INTER_NEAREST).astype(bool)
        img[(grid > 0) & free_big] = GRID_RGB

    # walls: soft shadow, then crisp anti-aliased fill
    def rings_of(polys):
        out = []
        for p in polys:
            out.append(px(np.asarray(p["outer"], np.float64)))
            out.extend(px(np.asarray(h, np.float64)) for h in p["holes"])
        return out

    frings = rings_of(layers.furniture)
    if frings:
        cv2.fillPoly(img, frings, FURNITURE_RGB, cv2.LINE_AA, sub)
    rings = rings_of(layers.walls)
    if rings:
        shadow = np.zeros(img.shape[:2], np.uint8)
        cv2.fillPoly(shadow, rings, 255, cv2.LINE_AA, sub)
        shadow = cv2.GaussianBlur(shadow, (0, 0), max(1.0, scale * 0.8)).astype(np.float32)[:, :, None] / 255.0
        img = (img.astype(np.float32) * (1 - 0.45 * shadow)).astype(np.uint8)
        cv2.fillPoly(img, rings, WALL_RGB, cv2.LINE_AA, sub)

    if scan_xy is not None and len(scan_xy):
        for q in px(np.asarray(scan_xy, np.float64)):
            cv2.circle(img, (int(q[0]), int(q[1])), int(max(1.5, scale * 0.6) * (1 << sub)), (34, 211, 238), -1,
                       cv2.LINE_AA, sub)
    if path_xy is not None and len(path_xy) >= 2:
        cv2.polylines(img, [px(np.asarray(path_xy, np.float64))], False, (56, 189, 248), 2, cv2.LINE_AA, sub)
    for i, w in enumerate(waypoints):
        q = px(np.array([w], np.float64))[0] >> sub
        cv2.circle(img, (int(q[0]), int(q[1])), 9, (250, 204, 21), 2, cv2.LINE_AA)
    if goal is not None:
        q = px(np.array([goal], np.float64))[0] >> sub
        cv2.drawMarker(img, (int(q[0]), int(q[1])), (250, 204, 21), cv2.MARKER_CROSS, 18, 2)
    if robot is not None:
        x, y, yaw = robot
        q = px(np.array([[x, y]], np.float64))[0] >> sub
        r = max(7, int(0.15 / res * scale))
        tip = (int(q[0] + r * 1.6 * math.cos(yaw)), int(q[1] - r * 1.6 * math.sin(yaw)))
        cv2.circle(img, (int(q[0]), int(q[1])), r, (56, 189, 248), -1, cv2.LINE_AA)
        cv2.line(img, (int(q[0]), int(q[1])), tip, (6, 19, 31), 3, cv2.LINE_AA)

    meta = {"scale": scale, "resolution": res, "origin_x": layers.origin_x, "origin_y": layers.origin_y,
            "width": W, "height": H, "img_w": img_w, "img_h": img_h}
    return img, meta
