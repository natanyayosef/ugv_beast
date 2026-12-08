"""
Colored voxel map: accumulates OAK-D Lite RGB-D frames (already transformed into the `map` frame)
into a sparse 3D grid. Pure numpy - no ROS - so it can be unit-tested on any PC.

Each voxel stores its first-seen color and a hit counter. Rendering only shows voxels hit at least
`min_hits` times, which removes most single-frame stereo noise.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

import numpy as np

# Voxel indices are packed into one int64: 21 bits per axis (+-1M voxels per axis = +-40 km at 4 cm).
_BITS = 21
_OFFSET = 1 << (_BITS - 1)
_MASK = (1 << _BITS) - 1


def pack_keys(idx: np.ndarray) -> np.ndarray:
    """(N,3) int voxel indices -> (N,) int64 keys."""
    i = idx.astype(np.int64) + _OFFSET
    return (i[:, 0] << (2 * _BITS)) | (i[:, 1] << _BITS) | i[:, 2]


def unpack_keys(keys: np.ndarray) -> np.ndarray:
    """(N,) int64 keys -> (N,3) int64 voxel indices."""
    x = (keys >> (2 * _BITS)) & _MASK
    y = (keys >> _BITS) & _MASK
    z = keys & _MASK
    return np.stack([x, y, z], axis=1) - _OFFSET


class VoxelMap:
    def __init__(self, voxel_size: float = 0.04, max_voxels: int = 1_500_000) -> None:
        self.voxel_size = float(voxel_size)
        self.max_voxels = int(max_voxels)
        self.keys = np.zeros(0, dtype=np.int64)
        self.colors = np.zeros((0, 3), dtype=np.uint8)
        self.hits = np.zeros(0, dtype=np.uint16)
        self.version = 0  # bumped on every change (render caches key on it)

    def __len__(self) -> int:
        return int(self.keys.shape[0])

    def clear(self) -> None:
        self.keys = np.zeros(0, dtype=np.int64)
        self.colors = np.zeros((0, 3), dtype=np.uint8)
        self.hits = np.zeros(0, dtype=np.uint16)
        self.version += 1

    def insert(self, points: np.ndarray, colors: np.ndarray) -> int:
        """Adds (N,3) float map-frame points with (N,3) uint8 RGB colors. Returns the number of new voxels."""
        if points.size == 0:
            return 0
        ok = np.isfinite(points).all(axis=1)
        points, colors = points[ok], colors[ok]
        if points.size == 0:
            return 0
        new_keys = pack_keys(np.floor(points / self.voxel_size))
        # One entry per voxel inside this frame (first color wins, hits counted once per frame)
        new_keys, first = np.unique(new_keys, return_index=True)
        new_cols = colors[first].astype(np.uint8)

        before = len(self)
        all_keys = np.concatenate([self.keys, new_keys])
        all_cols = np.concatenate([self.colors, new_cols])
        all_hits = np.concatenate([self.hits.astype(np.int64), np.ones(new_keys.shape[0], dtype=np.int64)])
        uk, first_idx, inverse = np.unique(all_keys, return_index=True, return_inverse=True)
        hits = np.bincount(inverse, weights=all_hits, minlength=uk.shape[0])
        self.keys = uk
        self.colors = all_cols[first_idx]  # existing voxels come first in the concat -> keep their color
        self.hits = np.minimum(hits, 65535).astype(np.uint16)

        if len(self) > self.max_voxels:  # drop the weakest voxels to bound memory on the Pi
            keep = np.argsort(self.hits, kind="stable")[-self.max_voxels:]
            keep.sort()
            self.keys, self.colors, self.hits = self.keys[keep], self.colors[keep], self.hits[keep]
        self.version += 1
        return len(self) - before

    def points(self, min_hits: int = 1, z_max: Optional[float] = None) -> Tuple[np.ndarray, np.ndarray]:
        """Voxel centers (N,3) float32 and colors (N,3) uint8, filtered by hit count and height."""
        sel = self.hits >= max(1, int(min_hits))
        keys = self.keys[sel]
        cols = self.colors[sel]
        pts = ((unpack_keys(keys).astype(np.float64) + 0.5) * self.voxel_size).astype(np.float32)
        if z_max is not None:
            low = pts[:, 2] <= z_max
            pts, cols = pts[low], cols[low]
        return pts, cols

    def bounds(self, min_hits: int = 1) -> Optional[Tuple[np.ndarray, np.ndarray]]:
        pts, _ = self.points(min_hits)
        if pts.shape[0] == 0:
            return None
        return pts.min(axis=0), pts.max(axis=0)

    # --- persistence ---------------------------------------------------------------------------
    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.stem + ".tmp.npz")  # np.savez appends .npz when missing
        np.savez_compressed(tmp, keys=self.keys, colors=self.colors, hits=self.hits,
                            voxel_size=np.array([self.voxel_size]))
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "VoxelMap":
        data = np.load(Path(path))
        vm = cls(voxel_size=float(data["voxel_size"][0]))
        vm.keys = data["keys"].astype(np.int64)
        vm.colors = data["colors"].astype(np.uint8)
        vm.hits = data["hits"].astype(np.uint16)
        vm.version += 1
        return vm


def depth_to_points(depth_m: np.ndarray, fx: float, fy: float, cx: float, cy: float,
                    step: int = 4, min_range: float = 0.25, max_range: float = 4.0
                    ) -> Tuple[np.ndarray, np.ndarray]:
    """Back-projects a depth image (meters, camera optical frame: x right, y down, z forward).

    Returns (N,3) float32 points and the (N,2) int pixel coordinates [v, u] they came from.
    """
    h, w = depth_m.shape[:2]
    vs = np.arange(step // 2, h, step)
    us = np.arange(step // 2, w, step)
    uu, vv = np.meshgrid(us, vs)
    z = depth_m[vv, uu].astype(np.float32)
    ok = np.isfinite(z) & (z > min_range) & (z < max_range)
    z, uu, vv = z[ok], uu[ok], vv[ok]
    x = (uu.astype(np.float32) - cx) * z / fx
    y = (vv.astype(np.float32) - cy) * z / fy
    return np.stack([x, y, z], axis=1), np.stack([vv, uu], axis=1)


def transform_points(points: np.ndarray, rotation: np.ndarray, translation: np.ndarray) -> np.ndarray:
    """Applies p' = R p + t to (N,3) points."""
    return (points @ rotation.T + translation).astype(np.float32)


def quat_to_matrix(x: float, y: float, z: float, w: float) -> np.ndarray:
    n = x * x + y * y + z * z + w * w
    if n < 1e-12:
        return np.eye(3)
    s = 2.0 / n
    return np.array([
        [1 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
        [s * (x * y + z * w), 1 - s * (x * x + z * z), s * (y * z - x * w)],
        [s * (x * z - y * w), s * (y * z + x * w), 1 - s * (x * x + y * y)],
    ])
