"""
On-robot rendering: the 3D voxel model and the 2D occupancy map are turned into small JPEG/PNG images
here, so only pictures (never point clouds) travel over Wi-Fi to the browser.

Pure numpy + OpenCV (no ROS) so it can be tested on a PC.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover - reported by the node at startup
    cv2 = None

BG_TOP = np.array([24, 29, 43], dtype=np.float32)      # sky gradient (RGB)
BG_BOTTOM = np.array([11, 15, 23], dtype=np.float32)
ROBOT_RGB = (56, 189, 248)
SCAN_RGB = (248, 113, 113)
PATH_RGB = (56, 189, 248)
GOAL_RGB = (250, 204, 21)


# ---------------------------------------------------------------------------------------------
# 3D
# ---------------------------------------------------------------------------------------------
@dataclass
class Camera:
    eye: np.ndarray          # (3,) world position
    target: np.ndarray       # (3,) look-at point
    up: np.ndarray           # (3,) world up hint
    fov_deg: float = 60.0    # vertical FOV (perspective)
    ortho_height: float = 0.0  # >0 -> orthographic, world meters visible vertically


def _look_at(cam: Camera) -> np.ndarray:
    """World->camera rotation rows: right, down, forward (OpenCV optical convention)."""
    f = cam.target - cam.eye
    f = f / max(np.linalg.norm(f), 1e-9)
    r = np.cross(f, cam.up)
    if np.linalg.norm(r) < 1e-6:  # looking straight along `up`
        r = np.cross(f, np.array([0.0, 1.0, 0.0]))
    r = r / max(np.linalg.norm(r), 1e-9)
    d = np.cross(f, r)
    return np.stack([r, d, f])


def project(points: np.ndarray, cam: Camera, width: int, height: int
            ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """World points -> (u, v, depth, focal_px). Points behind the camera get depth <= 0."""
    R = _look_at(cam)
    pc = (points - cam.eye) @ R.T
    z = pc[:, 2]
    if cam.ortho_height > 0:
        scale = height / cam.ortho_height
        u = width / 2.0 + pc[:, 0] * scale
        v = height / 2.0 + pc[:, 1] * scale
        return u, v, z, scale
    f = (height / 2.0) / math.tan(math.radians(cam.fov_deg) / 2.0)
    zs = np.where(z > 1e-3, z, 1e-3)
    u = width / 2.0 + f * pc[:, 0] / zs
    v = height / 2.0 + f * pc[:, 1] / zs
    return u, v, z, f


def _background(width: int, height: int) -> np.ndarray:
    t = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    col = BG_TOP[None, :] * (1 - t) + BG_BOTTOM[None, :] * t
    return np.repeat(col[:, None, :], width, axis=1).astype(np.uint8)


def splat(img: np.ndarray, u: np.ndarray, v: np.ndarray, depth: np.ndarray, colors: np.ndarray,
          radius_px: np.ndarray) -> None:
    """Draws points as squares with a per-pixel z-buffer (nearest wins). Fully vectorized."""
    h, w = img.shape[:2]
    if u.size == 0:
        return
    r = np.clip(np.round(radius_px).astype(np.int32), 0, 6)
    ui = np.round(u).astype(np.int32)
    vi = np.round(v).astype(np.int32)
    pix_all, dep_all, idx_all = [], [], []
    for rad in np.unique(r):
        sel = np.nonzero(r == rad)[0]
        offs = np.arange(-rad, rad + 1)
        for dy in offs:
            for dx in offs:
                uu = ui[sel] + dx
                vv = vi[sel] + dy
                ok = (uu >= 0) & (uu < w) & (vv >= 0) & (vv < h)
                pix_all.append(vv[ok] * w + uu[ok])
                dep_all.append(depth[sel][ok])
                idx_all.append(sel[ok])
    pix = np.concatenate(pix_all)
    if pix.size == 0:
        return
    dep = np.concatenate(dep_all)
    idx = np.concatenate(idx_all)
    order = np.lexsort((dep, pix))             # by pixel, nearest first
    pix_s = pix[order]
    first = np.ones(pix_s.shape[0], dtype=bool)
    first[1:] = pix_s[1:] != pix_s[:-1]
    win = order[first]
    flat = img.reshape(-1, 3)
    flat[pix[win]] = colors[idx[win]]


def shade(colors: np.ndarray, points: np.ndarray, depth: np.ndarray, fog_far: float) -> np.ndarray:
    """Distance fog + slight height tint so geometry reads well even where the RGB is dark."""
    c = colors.astype(np.float32)
    dark = c.mean(axis=1) < 18  # unlit voxels (e.g. at night) -> height ramp instead of black
    if np.any(dark):
        zn = np.clip((points[dark, 2] + 0.1) / 2.0, 0, 1)[:, None]
        c[dark] = (1 - zn) * np.array([40, 110, 140]) + zn * np.array([200, 210, 225])
    fog = np.clip(depth / max(fog_far, 1e-3), 0, 1)[:, None] * 0.55
    c = c * (1 - fog) + BG_BOTTOM[None, :] * fog
    return np.clip(c, 0, 255).astype(np.uint8)


def _draw_poly3d(img: np.ndarray, cam: Camera, pts3: np.ndarray, color, thickness=2, closed=True) -> None:
    if cv2 is None:
        return
    h, w = img.shape[:2]
    near = 0.05
    pts3 = np.asarray(pts3, dtype=np.float64)
    if closed:
        pts3 = np.vstack([pts3, pts3[:1]])
    R = _look_at(cam)
    pc = (pts3 - cam.eye) @ R.T
    # Clip every segment against the near plane instead of dropping lines that pass behind the camera
    for a, b in zip(pc[:-1], pc[1:]):
        if a[2] < near and b[2] < near:
            continue
        if a[2] < near or b[2] < near:
            t = (near - a[2]) / (b[2] - a[2])
            cut = a + t * (b - a)
            a, b = (cut, b) if a[2] < near else (a, cut)
        seg = np.stack([a, b]) @ R + cam.eye  # back to world for project()
        u, v, _, _ = project(seg, cam, w, h)
        p1 = (int(np.clip(round(u[0]), -10000, 10000)), int(np.clip(round(v[0]), -10000, 10000)))
        p2 = (int(np.clip(round(u[1]), -10000, 10000)), int(np.clip(round(v[1]), -10000, 10000)))
        cv2.line(img, p1, p2, color, thickness, cv2.LINE_AA)


def draw_floor_grid(img: np.ndarray, cam: Camera, center: np.ndarray, half: float = 4.0, step: float = 1.0) -> None:
    if cv2 is None:
        return
    cx, cy = math.floor(center[0]), math.floor(center[1])
    col = (55, 65, 85)
    k = np.arange(-half, half + step, step)
    for a in k:
        _draw_poly3d(img, cam, np.array([[cx + a, cy - half, 0.0], [cx + a, cy + half, 0.0]]), col, 1, False)
        _draw_poly3d(img, cam, np.array([[cx - half, cy + a, 0.0], [cx + half, cy + a, 0.0]]), col, 1, False)


def draw_robot(img: np.ndarray, cam: Camera, x: float, y: float, yaw: float) -> None:
    """A 3D arrow-shaped footprint (0.3 x 0.24 m) at floor level plus a short mast."""
    c, s = math.cos(yaw), math.sin(yaw)
    local = np.array([[0.20, 0.0], [-0.12, 0.13], [-0.06, 0.0], [-0.12, -0.13]])
    world = np.stack([x + local[:, 0] * c - local[:, 1] * s, y + local[:, 0] * s + local[:, 1] * c,
                      np.full(4, 0.02)], axis=1)
    _draw_poly3d(img, cam, world, ROBOT_RGB, 3, True)
    top = world.copy()
    top[:, 2] = 0.22
    _draw_poly3d(img, cam, top, ROBOT_RGB, 2, True)
    for i in range(4):
        _draw_poly3d(img, cam, np.stack([world[i], top[i]]), ROBOT_RGB, 1, False)


def chase_camera(x: float, y: float, yaw: float, back: float = 1.7, height: float = 1.3,
                 ahead: float = 1.2) -> Camera:
    f = np.array([math.cos(yaw), math.sin(yaw), 0.0])
    p = np.array([x, y, 0.0])
    return Camera(eye=p - back * f + np.array([0, 0, height]), target=p + ahead * f + np.array([0, 0, 0.25]),
                  up=np.array([0.0, 0.0, 1.0]), fov_deg=65.0)


def overview_camera(bmin: np.ndarray, bmax: np.ndarray, view: str, azimuth_deg: float, width: int,
                    height: int) -> Camera:
    center = (bmin + bmax) / 2.0
    center[2] = 0.0
    span = float(max(bmax[0] - bmin[0], bmax[1] - bmin[1], 2.0))
    if view == "top":
        a = math.radians(azimuth_deg)
        up = np.array([math.cos(a + math.pi / 2), math.sin(a + math.pi / 2), 0.0])  # azimuth rotates the map
        aspect = width / height
        oh = max(bmax[1] - bmin[1], (bmax[0] - bmin[0]) / aspect, 2.0) * 1.1
        if azimuth_deg % 180 != 0:
            oh = max(bmax[0] - bmin[0], (bmax[1] - bmin[1]) / aspect, 2.0) * 1.1
        return Camera(eye=center + np.array([0, 0, 30.0]), target=center, up=up, ortho_height=oh)
    # isometric-ish perspective from the given compass direction
    a = math.radians(azimuth_deg + 225.0)
    dist = span * 1.15 + 1.5
    eye = center + np.array([math.cos(a) * dist, math.sin(a) * dist, dist * 0.85])
    return Camera(eye=eye, target=center, up=np.array([0.0, 0.0, 1.0]), fov_deg=45.0)


def render_view(points: np.ndarray, colors: np.ndarray, cam: Camera, width: int, height: int,
                voxel_size: float, robot: Optional[Tuple[float, float, float]] = None,
                scan_xy: Optional[np.ndarray] = None, path_xy: Optional[np.ndarray] = None,
                grid_center: Optional[np.ndarray] = None, fog_far: float = 12.0) -> np.ndarray:
    """Returns an RGB uint8 image of the voxel model from `cam`."""
    img = _background(width, height)
    if grid_center is not None:
        draw_floor_grid(img, cam, grid_center)
    if points.shape[0]:
        u, v, z, f = project(points, cam, width, height)
        vis = (z > 0.05) & (u > -8) & (u < width + 8) & (v > -8) & (v < height + 8)
        if np.any(vis):
            pts, u, v, z = points[vis], u[vis], v[vis], z[vis]
            if cam.ortho_height > 0:
                rad = np.full(z.shape, max(0.0, voxel_size * f * 0.6))
            else:
                rad = voxel_size * f / np.maximum(z, 0.05) * 0.6
            far = fog_far if cam.ortho_height <= 0 else 1e9
            splat(img, u, v, z, shade(colors[vis], pts, z, far), rad)
    if path_xy is not None and len(path_xy) >= 2:
        p3 = np.column_stack([path_xy, np.full(len(path_xy), 0.03)])
        _draw_poly3d(img, cam, p3, PATH_RGB, 2, False)
    if scan_xy is not None and len(scan_xy):
        s3 = np.column_stack([scan_xy, np.full(len(scan_xy), 0.15)]).astype(np.float32)
        u, v, z, _ = project(s3, cam, width, height)
        ok = z > 0.05
        splat(img, u[ok], v[ok], z[ok] - 0.05, np.tile(np.array(SCAN_RGB, np.uint8), (int(ok.sum()), 1)),
              np.ones(int(ok.sum())))
    if robot is not None:
        draw_robot(img, cam, *robot)
    return img


# ---------------------------------------------------------------------------------------------
# 2D occupancy map
# ---------------------------------------------------------------------------------------------
@dataclass
class GridInfo:
    width: int
    height: int
    resolution: float
    origin_x: float
    origin_y: float


def grid_to_rgb(data: np.ndarray, info: GridInfo) -> np.ndarray:
    """OccupancyGrid data (row 0 = lowest y) -> RGB image with north up (row 0 = highest y)."""
    g = data.reshape(info.height, info.width)
    img = np.empty((info.height, info.width, 3), dtype=np.uint8)
    img[:] = (22, 29, 43)                         # unknown
    img[(g >= 0) & (g < 35)] = (36, 48, 70)       # free
    occ = g >= 65
    img[occ] = (226, 232, 240)                    # occupied
    mid = (g >= 35) & (g < 65)
    img[mid] = (100, 116, 139)
    return img[::-1].copy()


def grid_wall_points(data: np.ndarray, info: GridInfo, height: float = 0.5, z_step: float = 0.05,
                     max_cells: int = 40000) -> Tuple[np.ndarray, np.ndarray]:
    """Extrudes occupied lidar-map cells into low 3D walls, so the 3D views show the lidar map
    even where the OAK has not added anything (or when it is not running)."""
    g = data.reshape(info.height, info.width)
    rows, cols = np.nonzero(g >= 65)
    if rows.size == 0:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint8)
    if rows.size > max_cells:
        sel = np.linspace(0, rows.size - 1, max_cells).astype(int)
        rows, cols = rows[sel], cols[sel]
    x = info.origin_x + (cols + 0.5) * info.resolution
    y = info.origin_y + (rows + 0.5) * info.resolution
    zs = np.arange(z_step / 2, height, z_step)
    n = x.size
    pts = np.empty((n * zs.size, 3), np.float32)
    pts[:, 0] = np.repeat(x, zs.size)
    pts[:, 1] = np.repeat(y, zs.size)
    pts[:, 2] = np.tile(zs, n)
    t = (pts[:, 2] / height)[:, None]  # darker at the floor, lighter at the top
    colors = ((1 - t) * np.array([70, 85, 110]) + t * np.array([170, 185, 210])).astype(np.uint8)
    return pts, colors


_LIGHT = np.array([0.35, 0.25, 0.9]) / np.linalg.norm([0.35, 0.25, 0.9])


def scene_points(blocks: list, classes: Optional[np.ndarray], wall_mask: Optional[np.ndarray],
                 info: Optional[GridInfo], floor: Optional[Tuple[np.ndarray, dict]] = None,
                 wall_height: float = 1.0, furniture_height: float = 0.45, z_max: Optional[float] = None,
                 max_floor: int = 120000) -> Tuple[np.ndarray, np.ndarray]:
    """Point set approximating the layered scene for the server-side (JPEG) previews.

    blocks: scene3d.unpack_blob(...)[1]; mesh vertices are lit with their normals (Lambert).
    classes / wall_mask: map2d layers (walls tall, other obstacles low furniture), extruded.
    floor: scene3d FloorLayer.image() (RGBA, row 0 = highest y) + meta, drawn at z = 0."""
    P, C = [], []
    for b in blocks:
        if "pos" not in b:
            continue
        n = b["normal"].astype(np.float32) / 127.0
        lam = 0.5 + 0.5 * np.clip(n @ _LIGHT, 0.0, 1.0)
        P.append(np.asarray(b["pos"], np.float32))
        C.append(np.clip(b["rgb"].astype(np.float32) * lam[:, None], 0, 255).astype(np.uint8))
    if classes is not None and info is not None:
        occ = classes == 2
        tall = wall_mask if wall_mask is not None else occ
        for mask, h in ((tall, wall_height), (occ & ~tall, furniture_height)):
            if not mask.any():
                continue
            g = np.where(mask, 100, 0).astype(np.int8).ravel()
            p, c = grid_wall_points(g, info, height=h, z_step=0.05)
            P.append(p)
            C.append(c)
    if floor is not None:
        img, meta = floor
        rows, cols = np.nonzero(img[:, :, 3] > 100)
        if rows.size > max_floor:
            sel = np.linspace(0, rows.size - 1, max_floor).astype(int)
            rows, cols = rows[sel], cols[sel]
        H, cell = img.shape[0], float(meta["cell"])
        x = meta["origin_x"] + (cols + 0.5) * cell
        y = meta["origin_y"] + (H - 1 - rows + 0.5) * cell
        P.append(np.stack([x, y, np.full_like(x, 0.005)], axis=1).astype(np.float32))
        C.append((img[rows, cols, :3].astype(np.float32) * 0.85).astype(np.uint8))
    if not P:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint8)
    pts, cols_ = np.concatenate(P), np.concatenate(C)
    if z_max is not None:
        keep = pts[:, 2] <= z_max
        pts, cols_ = pts[keep], cols_[keep]
    return pts, cols_


def robust_bounds(points: np.ndarray, q: float = 1.0) -> Tuple[np.ndarray, np.ndarray]:
    """Bounding box without the far outliers (a few stray points must not shrink the whole picture)."""
    lo = np.percentile(points, q, axis=0) - 0.3
    hi = np.percentile(points, 100 - q, axis=0) + 0.3
    return lo, hi


def world_to_px(x: float, y: float, info: GridInfo, scale: int) -> Tuple[int, int]:
    u = (x - info.origin_x) / info.resolution * scale
    v = (info.height - (y - info.origin_y) / info.resolution) * scale
    return int(round(u)), int(round(v))


def render_map2d(data: np.ndarray, info: GridInfo, target_px: int = 900,
                 robot: Optional[Tuple[float, float, float]] = None,
                 scan_xy: Optional[np.ndarray] = None, path_xy: Optional[np.ndarray] = None,
                 goal: Optional[Tuple[float, float]] = None,
                 waypoints: Sequence[Tuple[float, float]] = ()) -> Tuple[np.ndarray, Dict]:
    """Returns (RGB image, meta) where meta lets the browser convert a click back to map meters."""
    base = grid_to_rgb(data, info)
    scale = int(max(1, min(8, target_px // max(info.width, info.height, 1))))
    img = np.repeat(np.repeat(base, scale, axis=0), scale, axis=1) if scale > 1 else base
    if cv2 is not None:
        # 1 m grid
        step = 1.0 / info.resolution * scale
        if step >= 12:
            x0 = (math.ceil(info.origin_x) - info.origin_x) / info.resolution * scale
            for k in range(int(img.shape[1] / step) + 2):
                u = int(round(x0 + k * step))
                cv2.line(img, (u, 0), (u, img.shape[0]), (40, 52, 74), 1)
            y_top = info.origin_y + info.height * info.resolution
            y0 = (y_top - math.floor(y_top)) / info.resolution * scale
            for k in range(int(img.shape[0] / step) + 2):
                v = int(round(y0 + k * step))
                cv2.line(img, (0, v), (img.shape[1], v), (40, 52, 74), 1)
        if scan_xy is not None and len(scan_xy):
            for x, y in scan_xy:
                cv2.circle(img, world_to_px(x, y, info, scale), max(1, scale // 2), SCAN_RGB, -1)
        if path_xy is not None and len(path_xy) >= 2:
            pts = np.array([world_to_px(x, y, info, scale) for x, y in path_xy], np.int32).reshape(-1, 1, 2)
            cv2.polylines(img, [pts], False, PATH_RGB, max(2, scale // 2), cv2.LINE_AA)
        for i, (x, y) in enumerate(waypoints):
            p = world_to_px(x, y, info, scale)
            cv2.circle(img, p, 9, GOAL_RGB, 2, cv2.LINE_AA)
            cv2.putText(img, str(i + 1), (p[0] - 4, p[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, GOAL_RGB, 1,
                        cv2.LINE_AA)
        if goal is not None:
            p = world_to_px(goal[0], goal[1], info, scale)
            cv2.drawMarker(img, p, GOAL_RGB, cv2.MARKER_CROSS, 18, 2)
        if robot is not None:
            x, y, yaw = robot
            p = world_to_px(x, y, info, scale)
            r = max(7, int(0.15 / info.resolution * scale))
            tip = (int(p[0] + r * 1.6 * math.cos(yaw)), int(p[1] - r * 1.6 * math.sin(yaw)))
            cv2.circle(img, p, r, ROBOT_RGB, -1, cv2.LINE_AA)
            cv2.line(img, p, tip, (6, 19, 31), 3, cv2.LINE_AA)
    meta = {"scale": scale, "resolution": info.resolution, "origin_x": info.origin_x,
            "origin_y": info.origin_y, "width": info.width, "height": info.height,
            "img_w": int(img.shape[1]), "img_h": int(img.shape[0])}
    return img, meta


def write_pgm_yaml(data: np.ndarray, info: GridInfo, pgm_path, yaml_path) -> None:
    """Saves an OccupancyGrid in the nav2_map_server format (trinary PGM + YAML)."""
    g = data.reshape(info.height, info.width)
    img = np.full(g.shape, 205, dtype=np.uint8)  # unknown
    img[(g >= 0) & (g <= 25)] = 254               # free
    img[g >= 65] = 0                              # occupied
    img = img[::-1]
    with open(pgm_path, "wb") as f:
        f.write(f"P5\n# ugv_beast map\n{info.width} {info.height}\n255\n".encode("ascii"))
        f.write(img.tobytes())
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write(
            f"image: {pgm_path.name if hasattr(pgm_path, 'name') else pgm_path}\n"
            f"mode: trinary\nresolution: {info.resolution}\n"
            f"origin: [{info.origin_x}, {info.origin_y}, 0.0]\n"
            "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n"
        )


def read_pgm(pgm_path) -> Tuple[np.ndarray, int, int]:
    """Minimal binary PGM reader (for previews of saved maps). Returns (img, w, h)."""
    with open(pgm_path, "rb") as f:
        raw = f.read()
    tokens: List[bytes] = []
    pos = 0
    while len(tokens) < 4:
        while raw[pos:pos + 1].isspace():
            pos += 1
        if raw[pos:pos + 1] == b"#":
            pos = raw.index(b"\n", pos) + 1
            continue
        end = pos
        while not raw[end:end + 1].isspace():
            end += 1
        tokens.append(raw[pos:end])
        pos = end
    pos += 1
    w, h = int(tokens[1]), int(tokens[2])
    img = np.frombuffer(raw[pos:pos + w * h], dtype=np.uint8).reshape(h, w)
    return img, w, h


def pgm_to_grid(img: np.ndarray) -> np.ndarray:
    """Inverse of write_pgm_yaml -> OccupancyGrid-style int8 data (row 0 = lowest y)."""
    g = np.full(img.shape, -1, dtype=np.int8)
    g[img >= 250] = 0
    g[img <= 10] = 100
    return g[::-1].reshape(-1)


def encode_jpeg(rgb: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    return buf.tobytes()


def encode_png(rgb: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    if not ok:
        raise RuntimeError("PNG encode failed")
    return buf.tobytes()
