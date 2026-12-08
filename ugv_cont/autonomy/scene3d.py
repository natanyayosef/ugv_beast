"""
3D scene for the browser: OAK-D depth fused into a TSDF, surfaces extracted per block, floor texture.

Layered model ("skeleton from the lidar, details from the camera"):
  * walls  - NOT built here. They come from the 2D map (map2d.py) and are extruded by the browser,
             so they are always straight and always agree with the lidar map.
  * floor  - depth points on the floor only paint a top-down colour texture (5 cm cells).
  * objects- everything else (furniture, things the lidar does not see) is fused into a sparse
             TSDF (truncated signed distance) on 8x8x8 voxel blocks. Observations are averaged,
             rays carve free space (removes noise and "ghosts" of people) and a smooth surface is
             extracted per changed block with naive surface nets.

Everything the browser needs is versioned per block, so it only downloads what changed.

Also here: the frame gate helpers (depth filtering, lidar-consistency check) and keyframes with
scan-to-map registration, used to re-fuse the model with corrected poses when a map is saved.

Pure numpy + OpenCV (no ROS) so it can be unit-tested on a PC. Written for numpy 1.21.
"""
from __future__ import annotations

import gzip
import io
import math
import struct
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

from voxel_map import pack_keys  # noqa: E402

BLOCK = 8                    # voxels per block edge
BLOCK_VOX = BLOCK ** 3
FLOOR_Z = 0.04               # map-frame points below this are floor (the map frame z=0 is the floor)
WALL_BAND = 0.08             # points closer than this to a lidar wall belong to the wall
OBJECT_ZMAX = 2.2            # ignore anything higher (ceiling / noise)


# ------------------------------------------------------------------------------------------------
# Frame gate helpers
# ------------------------------------------------------------------------------------------------
def depth_to_points_filtered(depth_m: np.ndarray, fx: float, fy: float, cx: float, cy: float, step: int = 4,
                             min_range: float = 0.3, max_range: float = 2.5, edge_rel: float = 0.08
                             ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Back-projects a depth image on a sparse grid and removes flying pixels.

    Returns (points (N,3) camera optical frame, pixels (N,2) [v, u], incidence cosine (N,)).
    A sample is dropped when it differs from a grid neighbour by more than `edge_rel` * depth: those
    are the "streaks in mid-air" stereo produces between a foreground edge and the background.
    The incidence cosine (|normal . ray|) lets the caller skip grazing-angle samples, the noisiest ones.
    """
    h, w = depth_m.shape[:2]
    vs = np.arange(step // 2, h, step)
    us = np.arange(step // 2, w, step)
    z = depth_m[np.ix_(vs, us)].astype(np.float32)
    valid = np.isfinite(z) & (z > min_range) & (z < max_range)
    zz = np.where(valid, z, np.nan)

    # flying pixels: compare with the 4 grid neighbours (nan neighbours are ignored)
    pad = np.pad(zz, 1, constant_values=np.nan)
    bad = np.zeros_like(valid)
    with np.errstate(invalid="ignore"):
        for nb in (pad[:-2, 1:-1], pad[2:, 1:-1], pad[1:-1, :-2], pad[1:-1, 2:]):
            bad |= np.abs(nb - zz) > edge_rel * zz
    valid &= ~bad

    uu, vv = np.meshgrid(us.astype(np.float32), vs.astype(np.float32))
    X = (uu - cx) * zz / fx
    Y = (vv - cy) * zz / fy
    P = np.stack([X, Y, zz], axis=2)                      # (gh, gw, 3), nan where invalid

    # incidence: normal from the right and down neighbours on the grid
    dx = np.full_like(P, np.nan)
    dy = np.full_like(P, np.nan)
    dx[:, :-1] = P[:, 1:] - P[:, :-1]
    dy[:-1, :] = P[1:, :] - P[:-1, :]
    dx[:, -1] = dx[:, -2]
    dy[-1, :] = dy[-2, :]
    n = np.cross(dx, dy)
    with np.errstate(invalid="ignore", divide="ignore"):
        cos = np.abs(np.sum(n * P, axis=2)) / (np.linalg.norm(n, axis=2) * np.linalg.norm(P, axis=2))
    cos = np.where(np.isfinite(cos), cos, 1.0)            # unknown normal -> do not reject

    rr, cc = np.nonzero(valid)
    pts = P[rr, cc].astype(np.float32)
    pix = np.stack([vs[rr], us[cc]], axis=1)
    return pts, pix, cos[rr, cc].astype(np.float32)


def lidar_consistency(points_map: np.ndarray, layers, band: Tuple[float, float] = (0.10, 0.30),
                      min_points: int = 40) -> Tuple[Optional[float], int]:
    """Median distance (m) of depth points at the lidar height to the walls of the 2D map.

    The OAK (~16 cm) and the LD19 (~18 cm) look at almost the same plane, so with a correct pose the
    depth points in this band lie on the lidar walls. Only points over known map cells are used.
    Returns (median or None when there are too few usable points, number of points used)."""
    if layers is None or points_map.shape[0] == 0:
        return None, 0
    sel = (points_map[:, 2] > band[0]) & (points_map[:, 2] < band[1])
    p = points_map[sel]
    if p.shape[0] < min_points:
        return None, int(p.shape[0])
    r, c, inside = layers.cell_of(p[:, :2])
    known = inside & (layers.classes[r, c] != 0)
    d = layers.occ_dist[r[known], c[known]]
    d = d[d < 0.5]                      # far from any wall = an object the lidar map has as free/unknown
    if d.shape[0] < min_points:
        return None, int(d.shape[0])
    return float(np.median(d)), int(d.shape[0])


# ------------------------------------------------------------------------------------------------
# Sparse TSDF on voxel blocks
# ------------------------------------------------------------------------------------------------
_OFFS10 = np.stack(np.meshgrid(np.arange(10), np.arange(10), np.arange(10), indexing="ij"), axis=-1).reshape(-1, 3)
_CORNERS = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [0, 0, 1], [1, 0, 1], [0, 1, 1], [1, 1, 1]])
_EDGES = [(0, 1), (2, 3), (4, 5), (6, 7), (0, 2), (1, 3), (4, 6), (5, 7), (0, 4), (1, 5), (2, 6), (3, 7)]


class BlockTSDF:
    """Sparse TSDF. sdf is stored normalised to [-1, 1] (distance / truncation); positive = free side."""

    def __init__(self, voxel: float = 0.05, trunc_vox: int = 3, max_weight: float = 60.0, capacity: int = 2048):
        self.voxel = float(voxel)
        self.trunc = trunc_vox * self.voxel
        self.trunc_vox = int(trunc_vox)
        self.max_weight = float(max_weight)
        self.lock = threading.RLock()
        self.index: Dict[int, int] = {}                 # packed block key -> slot
        self._alloc(capacity)
        self.n = 0
        self.version = 0

    def _alloc(self, cap: int) -> None:
        self.bcoords = np.zeros((cap, 3), np.int64)
        self.sdf = np.ones((cap, BLOCK_VOX), np.float32)
        self.w = np.zeros((cap, BLOCK_VOX), np.float32)
        self.rgb = np.zeros((cap, BLOCK_VOX, 3), np.float32)
        self.cw = np.zeros((cap, BLOCK_VOX), np.float32)
        self.bver = np.zeros(cap, np.int64)

    def _grow(self) -> None:
        cap = self.bcoords.shape[0] * 2
        old = (self.bcoords, self.sdf, self.w, self.rgb, self.cw, self.bver)
        self._alloc(cap)
        for new, o in zip((self.bcoords, self.sdf, self.w, self.rgb, self.cw, self.bver), old):
            new[: o.shape[0]] = o

    def __len__(self) -> int:
        return self.n

    def _slots(self, bkeys: np.ndarray, bcoords: np.ndarray, create: bool) -> np.ndarray:
        """Unique block keys -> slots (-1 when missing and not created)."""
        out = np.empty(bkeys.shape[0], np.int64)
        for i, k in enumerate(bkeys.tolist()):
            s = self.index.get(k)
            if s is None:
                if not create:
                    out[i] = -1
                    continue
                if self.n >= self.bcoords.shape[0]:
                    self._grow()
                s = self.n
                self.n += 1
                self.index[k] = s
                self.bcoords[s] = bcoords[i]
            out[i] = s
        return out

    @staticmethod
    def _split(vidx: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        b = np.floor_divide(vidx, BLOCK)
        loc = vidx - b * BLOCK
        return b, loc[:, 0] * 64 + loc[:, 1] * 8 + loc[:, 2]

    def integrate(self, pts: np.ndarray, cols: np.ndarray, origin: np.ndarray, weights: np.ndarray,
                  carve: bool = True) -> int:
        """Fuses one frame: (N,3) map-frame surface points seen from `origin`, colours, per-point weights.
        Returns the number of voxels updated."""
        if pts.shape[0] == 0:
            return 0
        vox, T = self.voxel, self.trunc
        P = pts.astype(np.float64)
        v = P - origin[None, :]
        dist = np.linalg.norm(v, axis=1)
        u = v / np.maximum(dist, 1e-6)[:, None]

        # samples along the ray in [-T, +T] around the measured surface, one per voxel step
        ts = np.arange(-self.trunc_vox, self.trunc_vox + 1) * vox
        S = P[:, None, :] - u[:, None, :] * ts[None, :, None]
        vidx = np.floor(S / vox).astype(np.int64).reshape(-1, 3)
        centers = (vidx + 0.5) * vox
        sdf = np.sum((np.repeat(P, ts.size, axis=0) - centers) * np.repeat(u, ts.size, axis=0), axis=1)
        w0 = np.repeat(weights.astype(np.float64), ts.size)
        # behind the surface the evidence is weaker: fade the weight to 0 at -T
        w = np.where(sdf > -vox, w0, w0 * np.clip((T + sdf) / max(T - vox, 1e-6), 0.0, 1.0))
        wc = np.where(np.abs(sdf) < vox, w0, 0.0)           # colour only from samples at the surface
        keep = (sdf > -T) & (w > 0)
        vidx, sdf, w, wc = vidx[keep], np.clip(sdf[keep] / T, -1.0, 1.0), w[keep], wc[keep]
        col = np.repeat(cols.astype(np.float64), ts.size, axis=0)[keep]

        # one entry per voxel for this frame: weighted means; per-frame weight = mean point weight,
        # reduced when only 1-2 rays hit the voxel (single rays are the most likely noise)
        keys = pack_keys(vidx)
        uk, first, inv, cnt = np.unique(keys, return_index=True, return_inverse=True, return_counts=True)
        W = np.bincount(inv, weights=w)
        D = np.bincount(inv, weights=w * sdf) / np.maximum(W, 1e-12)
        Wc = np.bincount(inv, weights=wc)
        C = np.stack([np.bincount(inv, weights=wc * col[:, k]) for k in range(3)], axis=1) / np.maximum(Wc, 1e-12)[:, None]
        wf = (W / cnt) * np.minimum(1.0, cnt / 3.0)
        wcf = np.where(Wc > 0, (Wc / cnt) * np.minimum(1.0, cnt / 3.0), 0.0)
        uvox = vidx[first]

        bco, lidx = self._split(uvox)
        bkeys = pack_keys(bco)
        ub, bfirst, binv = np.unique(bkeys, return_index=True, return_inverse=True)
        with self.lock:
            slots = self._slots(ub, bco[bfirst], create=True)
            flat = slots[binv] * BLOCK_VOX + lidx
            sd, ww = self.sdf.reshape(-1), self.w.reshape(-1)
            rgb, cw = self.rgb.reshape(-1, 3), self.cw.reshape(-1)
            W0 = ww[flat].astype(np.float64)
            W1 = W0 + wf
            sd[flat] = (sd[flat] * W0 + D * wf) / W1
            ww[flat] = np.minimum(W1, self.max_weight)
            m = wcf > 0
            if np.any(m):
                fm = flat[m]
                C0 = cw[fm].astype(np.float64)
                C1 = C0 + wcf[m]
                rgb[fm] = (rgb[fm] * C0[:, None] + C[m] * wcf[m][:, None]) / C1[:, None]
                cw[fm] = np.minimum(C1, self.max_weight)
            self.version += 1
            self.bver[slots] = self.version
            n_upd = int(flat.shape[0])

        if carve:
            n_upd += self._carve(P, u, dist, origin, weights)
        return n_upd

    def _carve(self, P: np.ndarray, u: np.ndarray, dist: np.ndarray, origin: np.ndarray, weights: np.ndarray,
               start: float = 0.25) -> int:
        """Free-space evidence along every second ray, only for blocks that already exist. Removes stereo
        noise and things that moved away. Stops a truncation band before the measured surface."""
        vox, T = self.voxel, self.trunc
        sel = slice(None, None, 2)
        u, dist, w_ray = u[sel], dist[sel], weights[sel]
        stepc = 2.0 * vox
        K = int(math.ceil(float(dist.max()) / stepc)) if dist.size else 0
        if K <= 0:
            return 0
        s = start + np.arange(K) * stepc
        ok = s[None, :] < (dist[:, None] - T - vox)
        if not np.any(ok):
            return 0
        S = origin[None, None, :] + u[:, None, :] * s[None, :, None]
        vidx = np.floor(S[ok] / vox).astype(np.int64)
        wv = np.broadcast_to(w_ray[:, None], ok.shape)[ok] * 0.5
        keys = pack_keys(vidx)
        uk, first, inv = np.unique(keys, return_index=True, return_inverse=True)
        wf = np.bincount(inv, weights=wv) / np.bincount(inv)
        bco, lidx = self._split(vidx[first])
        bkeys = pack_keys(bco)
        ub, bfirst, binv = np.unique(bkeys, return_index=True, return_inverse=True)
        with self.lock:
            slots = self._slots(ub, bco[bfirst], create=False)
            vs = slots[binv]
            m = vs >= 0
            if not np.any(m):
                return 0
            flat = vs[m] * BLOCK_VOX + lidx[m]
            wf = wf[m]
            sd, ww = self.sdf.reshape(-1), self.w.reshape(-1)
            W0 = ww[flat].astype(np.float64)
            D0 = sd[flat]
            W1 = W0 + wf
            sd[flat] = (D0 * W0 + 1.0 * wf) / W1
            ww[flat] = np.minimum(W1, self.max_weight)
            changed = np.unique(vs[m][D0 <= 0.2])           # only where a surface may disappear
            if changed.size:
                self.version += 1
                self.bver[changed] = self.version
            return int(flat.shape[0])

    # ------------------------------------------------------------------ surface extraction
    def gather_window(self, bcoord: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """sdf, weight, rgb on the 10x10x10 voxel window [-1, 8] around one block (neighbours included)."""
        vox = bcoord * BLOCK - 1 + _OFFS10
        bco, lidx = self._split(vox)
        bkeys = pack_keys(bco)
        ub, bfirst, binv = np.unique(bkeys, return_index=True, return_inverse=True)
        D = np.ones(1000, np.float32)
        W = np.zeros(1000, np.float32)
        C = np.zeros((1000, 3), np.float32)
        with self.lock:
            slots = self._slots(ub, bco[bfirst], create=False)[binv]
            m = slots >= 0
            flat = slots[m] * BLOCK_VOX + lidx[m]
            D[m] = self.sdf.reshape(-1)[flat]
            W[m] = self.w.reshape(-1)[flat]
            C[m] = self.rgb.reshape(-1, 3)[flat]
        return D.reshape(10, 10, 10), W.reshape(10, 10, 10), C.reshape(10, 10, 10, 3)

    def extract_block(self, bcoord: np.ndarray, w_min: float,
                      suppress: Optional[Callable[[np.ndarray], np.ndarray]] = None):
        """Naive surface nets for one block. Returns (positions f32 (V,3), normals i8 (V,3), colours u8 (V,3),
        indices u16 (I,)) in the map frame, or None when the block has no surface."""
        D, W, C = self.gather_window(bcoord)
        valid = W >= w_min
        # corner values of the 9^3 cells (cell c spans window voxels c..c+1)
        cd = np.stack([D[x:x + 9, y:y + 9, z:z + 9] for x, y, z in _CORNERS], axis=-1)      # (9,9,9,8)
        cv = np.stack([valid[x:x + 9, y:y + 9, z:z + 9] for x, y, z in _CORNERS], axis=-1)
        has = cv.all(axis=-1) & (cd > 0).any(axis=-1) & (cd <= 0).any(axis=-1)
        if not np.any(has):
            return None
        ci = np.nonzero(has)
        cdh = cd[ci]                                                                          # (V,8)
        # vertex = mean of the zero crossings on the cell edges
        acc = np.zeros((cdh.shape[0], 3))
        num = np.zeros(cdh.shape[0])
        for a, b in _EDGES:
            da, db = cdh[:, a], cdh[:, b]
            cross = (da > 0) != (db > 0)
            t = np.where(cross, da / np.where(cross, da - db, 1.0), 0.0)
            p = _CORNERS[a][None, :] + t[:, None] * (_CORNERS[b] - _CORNERS[a])[None, :]
            acc += np.where(cross[:, None], p, 0.0)
            num += cross
        local = acc / np.maximum(num, 1)[:, None]
        cells = np.stack(ci, axis=1)
        base = bcoord * BLOCK - 1
        pos = ((base + cells + local + 0.5) * self.voxel).astype(np.float32)
        # normal = sdf gradient (points to the free side)
        g = np.stack([cdh[:, [1, 3, 5, 7]].sum(1) - cdh[:, [0, 2, 4, 6]].sum(1),
                      cdh[:, [2, 3, 6, 7]].sum(1) - cdh[:, [0, 1, 4, 5]].sum(1),
                      cdh[:, [4, 5, 6, 7]].sum(1) - cdh[:, [0, 1, 2, 3]].sum(1)], axis=1)
        g /= np.maximum(np.linalg.norm(g, axis=1), 1e-9)[:, None]
        # colour: corners near the surface weigh more
        cc = np.stack([C[x:x + 9, y:y + 9, z:z + 9][ci] for x, y, z in _CORNERS], axis=1)   # (V,8,3)
        wcol = np.exp(-3.0 * np.abs(cdh))
        col = (cc * wcol[:, :, None]).sum(1) / np.maximum(wcol.sum(1), 1e-9)[:, None]

        vid = np.full((9, 9, 9), -1, np.int64)
        vid[ci] = np.arange(cells.shape[0])
        tris = []
        # faces: one quad per own-block voxel edge with a sign change (start voxel in window 1..8)
        for axis in range(3):
            if axis == 0:
                d0, d1 = D[1:9, 1:9, 1:9], D[2:10, 1:9, 1:9]
                v0, v1 = valid[1:9, 1:9, 1:9], valid[2:10, 1:9, 1:9]
            elif axis == 1:
                d0, d1 = D[1:9, 1:9, 1:9], D[1:9, 2:10, 1:9]
                v0, v1 = valid[1:9, 1:9, 1:9], valid[1:9, 2:10, 1:9]
            else:
                d0, d1 = D[1:9, 1:9, 1:9], D[1:9, 1:9, 2:10]
                v0, v1 = valid[1:9, 1:9, 1:9], valid[1:9, 1:9, 2:10]
            e = v0 & v1 & ((d0 > 0) != (d1 > 0))
            if not np.any(e):
                continue
            i, j, k = [a + 1 for a in np.nonzero(e)]
            # the four cells around the edge, in cyclic order
            if axis == 0:
                quad = [(i, j - 1, k - 1), (i, j, k - 1), (i, j, k), (i, j - 1, k)]
            elif axis == 1:
                quad = [(i - 1, j, k - 1), (i, j, k - 1), (i, j, k), (i - 1, j, k)]
            else:
                quad = [(i - 1, j - 1, k), (i, j - 1, k), (i, j, k), (i - 1, j, k)]
            q = np.stack([vid[a, b, c] for a, b, c in quad], axis=1)
            q = q[(q >= 0).all(axis=1)]
            if q.shape[0]:
                tris.append(q[:, [0, 1, 2]])
                tris.append(q[:, [0, 2, 3]])
        if not tris:
            return None
        tri = np.concatenate(tris)
        # orientation: the face normal must agree with the sdf gradient
        p0, p1, p2 = pos[tri[:, 0]], pos[tri[:, 1]], pos[tri[:, 2]]
        fn = np.cross(p1 - p0, p2 - p0)
        flip = np.sum(fn * (g[tri[:, 0]] + g[tri[:, 1]] + g[tri[:, 2]]), axis=1) < 0
        tri[flip] = tri[flip][:, [0, 2, 1]]
        if suppress is not None:
            hide = suppress(pos)
            tri = tri[~hide[tri].all(axis=1)]
            if tri.shape[0] == 0:
                return None
        used = np.unique(tri)
        remap = np.full(pos.shape[0], -1, np.int64)
        remap[used] = np.arange(used.shape[0])
        tri = remap[tri]
        return (pos[used], np.round(g[used] * 127).astype(np.int8),
                np.clip(col[used], 0, 255).astype(np.uint8), tri.reshape(-1).astype(np.uint16))

    def observed_voxels(self) -> int:
        with self.lock:
            return int(np.count_nonzero(self.w[: self.n] > 0))


# ------------------------------------------------------------------------------------------------
# Floor colour texture
# ------------------------------------------------------------------------------------------------
class FloorLayer:
    """Top-down floor colours: weighted average per 5 cm cell, kept in 32x32-cell tiles."""
    TILE = 32

    def __init__(self, cell: float = 0.05) -> None:
        self.cell = float(cell)
        self.tiles: Dict[Tuple[int, int], Tuple[np.ndarray, np.ndarray]] = {}
        self.version = 0
        self.lock = threading.Lock()

    def integrate(self, xy: np.ndarray, cols: np.ndarray, weights: np.ndarray) -> None:
        if xy.shape[0] == 0:
            return
        ci = np.floor(xy / self.cell).astype(np.int64)
        t = np.floor_divide(ci, self.TILE)
        loc = ci - t * self.TILE
        tk = t[:, 0] * 1000003 + t[:, 1]
        with self.lock:
            for key in np.unique(tk).tolist():
                m = tk == key
                tx, ty = (int(v) for v in t[np.argmax(m)])
                acc, wsum = self.tiles.get((tx, ty), (None, None))
                if acc is None:
                    acc = np.zeros((self.TILE, self.TILE, 3), np.float32)
                    wsum = np.zeros((self.TILE, self.TILE), np.float32)
                    self.tiles[(tx, ty)] = (acc, wsum)
                lx, ly, w = loc[m, 0], loc[m, 1], weights[m]
                np.add.at(wsum, (ly, lx), w)
                for k in range(3):
                    np.add.at(acc[:, :, k], (ly, lx), w * cols[m, k])
            self.version += 1

    def image(self, min_weight: float = 0.5) -> Optional[Tuple[np.ndarray, Dict]]:
        """RGBA image (row 0 = highest y) + placement meta, or None when empty."""
        with self.lock:
            if not self.tiles:
                return None
            keys = np.array(list(self.tiles.keys()))
            tx0, ty0 = keys.min(axis=0)
            tx1, ty1 = keys.max(axis=0) + 1
            Wc, Hc = int(tx1 - tx0) * self.TILE, int(ty1 - ty0) * self.TILE
            acc = np.zeros((Hc, Wc, 3), np.float32)
            ws = np.zeros((Hc, Wc), np.float32)
            for (tx, ty), (a, w) in self.tiles.items():
                r0, c0 = (ty - ty0) * self.TILE, (tx - tx0) * self.TILE
                acc[r0:r0 + self.TILE, c0:c0 + self.TILE] = a
                ws[r0:r0 + self.TILE, c0:c0 + self.TILE] = w
        rgb = acc / np.maximum(ws, 1e-6)[:, :, None]
        alpha = np.clip((ws - min_weight * 0.5) / max(min_weight, 1e-6), 0, 1) * 255
        img = np.dstack([np.clip(rgb, 0, 255), alpha]).astype(np.uint8)[::-1].copy()
        meta = {"origin_x": float(tx0 * self.TILE * self.cell), "origin_y": float(ty0 * self.TILE * self.cell),
                "cell": self.cell, "width": Wc, "height": Hc}
        return img, meta


class ColumnLayer:
    """Per 5 cm floor cell: a small height histogram (10 cm bins up to 2 m) of camera hits and of
    free-space samples. Tells low furniture (rays pass above it) from walls (nothing passes above),
    which the 2D lidar map alone cannot do."""
    TILE = 32
    BINS = 20
    BIN = 0.1

    def __init__(self, cell: float = 0.05) -> None:
        self.cell = float(cell)
        self.tiles: Dict[Tuple[int, int], Tuple[np.ndarray, np.ndarray]] = {}
        self.lock = threading.Lock()

    def _add(self, xyz: np.ndarray, which: int) -> None:
        zb = np.floor(xyz[:, 2] / self.BIN).astype(np.int64)
        ok = (zb >= 0) & (zb < self.BINS)
        if not np.any(ok):
            return
        xyz, zb = xyz[ok], zb[ok]
        ci = np.floor(xyz[:, :2] / self.cell).astype(np.int64)
        t = np.floor_divide(ci, self.TILE)
        loc = ci - t * self.TILE
        tk = t[:, 0] * 1000003 + t[:, 1]
        with self.lock:
            for key in np.unique(tk).tolist():
                m = tk == key
                tx, ty = (int(v) for v in t[np.argmax(m)])
                tile = self.tiles.get((tx, ty))
                if tile is None:
                    tile = (np.zeros((self.TILE, self.TILE, self.BINS), np.uint16),
                            np.zeros((self.TILE, self.TILE, self.BINS), np.uint16))
                    self.tiles[(tx, ty)] = tile
                np.add.at(tile[which], (loc[m, 1], loc[m, 0], zb[m]), 1)
                np.minimum(tile[which], 60000, out=tile[which])

    def add_hits(self, xyz: np.ndarray) -> None:
        self._add(xyz, 0)

    def add_free(self, xyz: np.ndarray) -> None:
        self._add(xyz, 1)

    def low_top(self, xy: np.ndarray, min_hits: int = 2, min_free: int = 4, max_top: float = 1.3) -> np.ndarray:
        """For (N,2) points: the top height (m) of a low object at that cell, or nan when the column looks
        like a wall / was not observed. Low = free space seen above the highest surface hit."""
        out = np.full(xy.shape[0], np.nan, np.float32)
        if xy.shape[0] == 0:
            return out
        ci = np.floor(xy / self.cell).astype(np.int64)
        t = np.floor_divide(ci, self.TILE)
        loc = ci - t * self.TILE
        hits = np.zeros((xy.shape[0], self.BINS), np.int32)
        free = np.zeros((xy.shape[0], self.BINS), np.int32)
        with self.lock:
            for i, (tx, ty) in enumerate(t.tolist()):
                tile = self.tiles.get((tx, ty))
                if tile is not None:
                    hits[i] = tile[0][loc[i, 1], loc[i, 0]]
                    free[i] = tile[1][loc[i, 1], loc[i, 0]]
        has = hits >= min_hits
        any_hit = has.any(axis=1)
        # without camera hits (e.g. the top of a box the low camera cannot see) the lidar still saw
        # something at ~0.2 m in this column
        top = np.where(any_hit, self.BINS - 1 - np.argmax(has[:, ::-1], axis=1), 2)
        above = np.arange(self.BINS)[None, :] > top[:, None]
        free_above = (free * above).sum(axis=1)
        low = (free_above >= min_free) & ((top + 1) * self.BIN <= max_top)
        out[low] = (top[low] + 1) * self.BIN
        return out


# ------------------------------------------------------------------------------------------------
# Scene = TSDF + floor + per-block mesh cache, with the classification rules
# ------------------------------------------------------------------------------------------------
class Scene:
    def __init__(self, voxel: float = 0.05, w_min: float = 1.5) -> None:
        self.tsdf = BlockTSDF(voxel)
        self.floor = FloorLayer()
        self.columns = ColumnLayer()
        self.w_min = float(w_min)
        self.epoch = int(np.random.randint(1, 2 ** 31 - 1))
        self.meshes: Dict[int, Tuple[int, bytes, int]] = {}  # block key -> (mesh version, record, triangles)
        self.mesh_version = 0
        self._meshed_at: Dict[int, int] = {}                  # block key -> tsdf block version meshed
        self.mesh_lock = threading.Lock()
        self.triangles = 0
        self.stats = {"frames": 0, "rejected": 0, "last_residual": None}

    # ------------------------------------------------------------------ integration
    def add_frame(self, pts_map: np.ndarray, cols: np.ndarray, origin: np.ndarray, incidence: np.ndarray,
                  layers=None, min_incidence: float = 0.2) -> Dict[str, int]:
        """Classifies one gated frame (map frame) into floor / wall / object and integrates it."""
        z = pts_map[:, 2]
        rng = np.linalg.norm(pts_map - origin[None, :], axis=1)
        weight = 1.0 / np.maximum(rng, 0.5) ** 2                 # stereo error grows with range^2
        floor = z < FLOOR_Z
        wall = np.zeros_like(floor)
        if layers is not None:
            r, c, inside = layers.cell_of(pts_map[:, :2])
            wall = inside & (layers.wall_dist[r, c] < WALL_BAND) & ~floor
        obj = ~floor & ~wall & (z < OBJECT_ZMAX) & (incidence >= min_incidence)
        self._columns(pts_map, origin, floor)
        if np.any(floor):
            self.floor.integrate(pts_map[floor, :2], cols[floor].astype(np.float32), weight[floor].astype(np.float32))
        if np.any(obj):
            self.tsdf.integrate(pts_map[obj], cols[obj], origin, weight[obj])
        self.stats["frames"] += 1
        return {"floor": int(floor.sum()), "wall": int(wall.sum()), "object": int(obj.sum())}

    def _columns(self, pts_map: np.ndarray, origin: np.ndarray, floor: np.ndarray, step: float = 0.08) -> None:
        """Height evidence for the wall / furniture decision: surface hits, and free space sampled along
        every third ray (from 0.3 m to just before the hit)."""
        self.columns.add_hits(pts_map[~floor])
        P = pts_map[::3].astype(np.float64)
        v = P - origin[None, :]
        dist = np.linalg.norm(v, axis=1)
        u = v / np.maximum(dist, 1e-6)[:, None]
        K = int(math.ceil(float(dist.max()) / step)) if dist.size else 0
        if K <= 0:
            return
        s = 0.3 + np.arange(K) * step
        ok = s[None, :] < (dist[:, None] - 0.12)
        S = origin[None, None, :] + u[:, None, :] * s[None, :, None]
        S = S[ok]
        self.columns.add_free(S[(S[:, 2] > 0.15)])

    # ------------------------------------------------------------------ meshing
    def update_meshes(self, suppress: Optional[Callable[[np.ndarray], np.ndarray]] = None,
                      max_blocks: int = 400) -> int:
        """Re-extracts blocks whose TSDF (or a neighbour's) changed since they were last meshed."""
        t = self.tsdf
        with t.lock:
            n = t.n
            vers = t.bver[:n].copy()
            coords = t.bcoords[:n].copy()
            keys = pack_keys(coords)
        changed = [i for i, (k, v) in enumerate(zip(keys.tolist(), vers.tolist())) if self._meshed_at.get(k, -1) != v]
        if not changed:
            return 0
        # a block's mesh reads one voxel layer of each neighbour: re-mesh existing neighbours as well
        todo = {}
        for i in changed:
            todo[int(keys[i])] = (coords[i], int(vers[i]))
        index = t.index
        for i in changed:
            for off in _NEIGH:
                nb = coords[i] + off
                k = int(pack_keys(nb[None, :])[0])
                s = index.get(k)
                if s is not None and k not in todo:
                    todo[k] = (nb, None)
        items = list(todo.items())[:max_blocks]
        done = 0
        for k, (bc, ver) in items:
            mesh = t.extract_block(bc, self.w_min, suppress)
            with self.mesh_lock:
                self.mesh_version += 1
                prev = self.meshes.get(k)
                ntri = 0 if mesh is None else mesh[3].shape[0] // 3
                self.triangles += ntri - (prev[2] if prev else 0)
                self.meshes[k] = (self.mesh_version, _pack_block(bc, self.mesh_version, mesh), ntri)
            if ver is not None:
                self._meshed_at[k] = ver
            done += 1
        return done

    def remesh_all(self, suppress=None) -> None:
        self._meshed_at.clear()
        while self.update_meshes(suppress, max_blocks=100000):
            pass

    def blocks_blob(self, since: int = 0) -> bytes:
        with self.mesh_lock:
            recs = [r for v, r, _ in self.meshes.values() if v > since]
            ver = self.mesh_version
        return _pack_header(self.epoch, ver, len(recs), self.tsdf.voxel) + b"".join(recs)


_NEIGH = np.array([[dx, dy, dz] for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)
                   if (dx, dy, dz) != (0, 0, 0)], np.int64)


# ------------------------------------------------------------------------------------------------
# Binary format for the browser (little endian, every section padded to 4 bytes)
#   header : 'UGS1' u32 epoch, u32 version, u32 count, f32 voxel
#   block  : i32 bx, by, bz, u32 version, u32 nverts, u32 nindices,
#            f32 pos[3n], i8 normal[3n] (pad), u8 rgb[3n] (pad), u16 index[m] (pad)
#   nverts == 0 means "this block has no surface any more" (the browser removes it)
# ------------------------------------------------------------------------------------------------
def _pad4(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 4)


def _pack_header(epoch: int, version: int, count: int, voxel: float) -> bytes:
    return struct.pack("<4sIIIf", b"UGS1", epoch & 0xFFFFFFFF, version & 0xFFFFFFFF, count, voxel)


def _pack_block(bc: np.ndarray, version: int, mesh) -> bytes:
    if mesh is None:
        return struct.pack("<iiiIII", int(bc[0]), int(bc[1]), int(bc[2]), version & 0xFFFFFFFF, 0, 0)
    pos, nrm, col, idx = mesh
    return (struct.pack("<iiiIII", int(bc[0]), int(bc[1]), int(bc[2]), version & 0xFFFFFFFF, pos.shape[0], idx.shape[0])
            + pos.astype("<f4").tobytes() + _pad4(nrm.tobytes()) + _pad4(col.tobytes()) + _pad4(idx.astype("<u2").tobytes()))


def unpack_blob(blob: bytes) -> Tuple[Dict, List[Dict]]:
    """Inverse of Scene.blocks_blob (used by tests and by the server-side preview renderer)."""
    magic, epoch, version, count, voxel = struct.unpack_from("<4sIIIf", blob, 0)
    assert magic == b"UGS1"
    off = 20
    blocks = []
    for _ in range(count):
        bx, by, bz, ver, nv, ni = struct.unpack_from("<iiiIII", blob, off)
        off += 24
        b = {"key": (bx, by, bz), "version": ver}
        if nv:
            b["pos"] = np.frombuffer(blob, "<f4", nv * 3, off).reshape(-1, 3)
            off += nv * 12
            b["normal"] = np.frombuffer(blob, np.int8, nv * 3, off).reshape(-1, 3)
            off += (nv * 3 + 3) // 4 * 4
            b["rgb"] = np.frombuffer(blob, np.uint8, nv * 3, off).reshape(-1, 3)
            off += (nv * 3 + 3) // 4 * 4
            b["index"] = np.frombuffer(blob, "<u2", ni, off)
            off += (ni * 2 + 3) // 4 * 4
        blocks.append(b)
    return {"epoch": epoch, "version": version, "voxel": voxel}, blocks


def gzip_bytes(b: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=4, mtime=0) as f:
        f.write(b)
    return buf.getvalue()


def png_bytes(img: np.ndarray) -> bytes:
    """RGB/RGBA/gray uint8 -> PNG bytes."""
    if img.ndim == 3 and img.shape[2] == 4:
        bgr = cv2.cvtColor(img, cv2.COLOR_RGBA2BGRA)
    elif img.ndim == 3:
        bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    else:
        bgr = img
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise RuntimeError("PNG encode failed")
    return buf.tobytes()


# ------------------------------------------------------------------------------------------------
# Keyframes and scan-to-map registration (for re-fusing with corrected poses)
# ------------------------------------------------------------------------------------------------
def _se2(x: float, y: float, yaw: float) -> np.ndarray:
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, -s, 0, x], [s, c, 0, y], [0, 0, 1, 0], [0, 0, 0, 1]], np.float64)


def register_scan(scan_base: np.ndarray, pose: Tuple[float, float, float], layers,
                  cap: float = 0.25) -> Tuple[Tuple[float, float, float], float, float]:
    """Aligns a lidar scan (robot frame) to the walls of the 2D map around `pose`.

    Grid search on (dx, dy, dyaw) minimising the mean truncated distance of the scan points to the
    nearest wall (the map's distance transform), coarse then fine.
    Returns (best pose, best score, score at the original pose); scores are meters."""
    if scan_base.shape[0] < 30:
        return pose, float("inf"), float("inf")

    def scores(x0: float, y0: float, yaws: np.ndarray, offs: np.ndarray) -> np.ndarray:
        out = np.empty((yaws.size, offs.shape[0]))
        for i, yaw in enumerate(yaws):
            c, s = math.cos(yaw), math.sin(yaw)
            p = np.stack([x0 + c * scan_base[:, 0] - s * scan_base[:, 1],
                          y0 + s * scan_base[:, 0] + c * scan_base[:, 1]], axis=1)
            q = p[None, :, :] + offs[:, None, :]                       # (O, M, 2)
            r, cc, inside = layers.cell_of(q.reshape(-1, 2))
            d = np.where(inside, np.minimum(layers.occ_dist[r, cc], cap), cap).reshape(offs.shape[0], -1)
            out[i] = d.mean(axis=1)
        return out

    x, y, yaw = pose
    base = float(scores(x, y, np.array([yaw]), np.zeros((1, 2)))[0, 0])
    best = (x, y, yaw)
    for step, span, astep, aspan in ((0.04, 0.16, math.radians(1.0), math.radians(4.0)),
                                     (0.01, 0.03, math.radians(0.25), math.radians(0.75))):
        g = np.arange(-span, span + 1e-9, step)
        offs = np.stack(np.meshgrid(g, g, indexing="ij"), axis=-1).reshape(-1, 2)
        yaws = best[2] + np.arange(-aspan, aspan + 1e-9, astep)
        sc = scores(best[0], best[1], yaws, offs)
        i, j = np.unravel_index(int(np.argmin(sc)), sc.shape)
        best = (best[0] + offs[j, 0], best[1] + offs[j, 1], float(yaws[i]))
        best_score = float(sc[i, j])
    return best, best_score, base


class KeyframeStore:
    """One small .npz per integrated frame: points in the camera frame + the pose used + the lidar scan."""

    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.count = 0
        self.lock = threading.Lock()

    def clear(self) -> None:
        with self.lock:
            if self.dir.exists():
                for p in self.dir.glob("kf_*.npz"):
                    try:
                        p.unlink()
                    except OSError:
                        pass
            self.dir.mkdir(parents=True, exist_ok=True)
            self.count = 0

    def add(self, pts_cam: np.ndarray, cols: np.ndarray, incidence: np.ndarray, T_map_cam: np.ndarray,
            scan_base: Optional[np.ndarray], scan_pose: Optional[Tuple[float, float, float]]) -> None:
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            p = self.dir / f"kf_{self.count:06d}.npz"
            self.count += 1
        np.savez(p, pts=pts_cam.astype(np.float16), cols=cols.astype(np.uint8),
                 inc=np.round(np.clip(incidence, 0, 1) * 255).astype(np.uint8), T=T_map_cam.astype(np.float64),
                 scan=(scan_base if scan_base is not None else np.zeros((0, 2))).astype(np.float32),
                 scan_pose=np.array(scan_pose if scan_pose is not None else (np.nan, np.nan, np.nan)))

    def files(self) -> List[Path]:
        return sorted(self.dir.glob("kf_*.npz")) if self.dir.exists() else []


def refuse_keyframes(files: List[Path], layers, voxel: float, progress: Optional[Callable[[float], None]] = None,
                     should_stop: Optional[Callable[[], bool]] = None) -> Tuple["Scene", Dict]:
    """Re-builds the scene from keyframes, each re-aligned to the final 2D map.

    The correction of a keyframe is the change of its robot pose found by registering the lidar scan
    taken with it against the final map. Corrections are median-smoothed over neighbouring keyframes
    and only used when the registration is clearly good. Returns (scene, report)."""
    corr = []
    for i, f in enumerate(files):
        if should_stop and should_stop():
            raise InterruptedError
        with np.load(f) as kf:
            scan, sp = kf["scan"], kf["scan_pose"]
        dx = dy = dth = 0.0
        ok = False
        if scan.shape[0] >= 30 and np.all(np.isfinite(sp)):
            best, s1, s0 = register_scan(scan, (float(sp[0]), float(sp[1]), float(sp[2])), layers)
            if s1 < 0.05 and s1 <= s0:
                dx, dy, dth = best[0] - sp[0], best[1] - sp[1], best[2] - sp[2]
                ok = True
        corr.append((dx, dy, dth, ok, sp))
        if progress:
            progress(0.3 * (i + 1) / max(len(files), 1))
    arr = np.array([[c[0], c[1], c[2]] for c in corr]) if corr else np.zeros((0, 3))
    oks = np.array([c[3] for c in corr], bool)
    smooth = arr.copy()
    for i in range(arr.shape[0]):
        lo, hi = max(0, i - 2), min(arr.shape[0], i + 3)
        m = oks[lo:hi]
        if m.any():
            smooth[i] = np.median(arr[lo:hi][m], axis=0)

    scene = Scene(voxel)
    moved = []
    for i, f in enumerate(files):
        if should_stop and should_stop():
            raise InterruptedError
        with np.load(f) as kf:
            pts, cols, inc, T, sp = kf["pts"].astype(np.float64), kf["cols"], kf["inc"], kf["T"], kf["scan_pose"]
        Tc = T
        if oks.any() and np.all(np.isfinite(sp)):
            dx, dy, dth = smooth[i]
            # rotate about the robot position at scan time, then shift: T' = Tr(p+d) R(dth) Tr(-p) T
            px, py = float(sp[0]), float(sp[1])
            delta = _se2(px + dx, py + dy, dth) @ np.linalg.inv(_se2(px, py, 0.0))
            Tc = delta @ T
            moved.append(math.hypot(dx, dy))
        world = pts @ Tc[:3, :3].T + Tc[:3, 3]
        scene.add_frame(world.astype(np.float32), cols, Tc[:3, 3], inc.astype(np.float32) / 255.0, layers)
        if progress:
            progress(0.3 + 0.6 * (i + 1) / max(len(files), 1))
    report = {"keyframes": len(files), "registered": int(oks.sum()),
              "median_shift_m": float(np.median(moved)) if moved else 0.0,
              "max_shift_m": float(np.max(moved)) if moved else 0.0}
    return scene, report
