"""
Thermal Hotspot Detector & Gimbal FOV Sensor Fusion (per UGV_Beast_System_Architecture.pdf).

1. ThermalHotspotDetector:
   - Finds living heat signatures (28°C - 42°C above ambient background) in the 80x62 LWIR matrix,
     operating even in complete darkness or smoke.
   - Also detects fire / high-heat sources (>= 100°C per project fire-detection requirement).

2. GimbalFovFusion:
   - When AI runs on the 'top' gimbal camera (co-mounted with the ESP32-S3 thermal camera),
     projects each RGB bounding box (person / cat / dog) into the 80x62 thermal FOV, accounting for
     digital zoom (1x / 2x / 4x) and physical lens offset, to attach accurate °C readings.
   - Projects unmatched thermal hotspots (e.g., living target in pitch-black room or >=100°C fire source)
     into the top camera overlay so the operator sees them immediately.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

COCO_CLASS_META: Dict[int, Tuple[str, str]] = {
    0: ("person", "אדם"),
    15: ("cat", "חתול"),
    16: ("dog", "כלב"),
}


@dataclass
class FovCalibration:
    top_hfov_deg: float = 62.2
    top_vfov_deg: float = 48.8
    thermal_hfov_deg: float = 45.0
    thermal_vfov_deg: float = 35.0
    offset_x_norm: float = 0.0
    offset_y_norm: float = 0.0
    flip_thermal_x: bool = False
    flip_thermal_y: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FovCalibration":
        return cls(
            top_hfov_deg=float(data.get("top_hfov_deg", 62.2)),
            top_vfov_deg=float(data.get("top_vfov_deg", 48.8)),
            thermal_hfov_deg=float(data.get("thermal_hfov_deg", 45.0)),
            thermal_vfov_deg=float(data.get("thermal_vfov_deg", 35.0)),
            offset_x_norm=float(data.get("offset_x_norm", 0.0)),
            offset_y_norm=float(data.get("offset_y_norm", 0.0)),
            flip_thermal_x=bool(data.get("flip_thermal_x", False)),
            flip_thermal_y=bool(data.get("flip_thermal_y", False)),
        )


@dataclass
class ThermalThresholds:
    living_min_c: float = 28.0
    living_max_c: float = 42.0
    ambient_delta_c: float = 2.5
    fire_min_c: float = 100.0
    min_hotspot_pixels: int = 3

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ThermalThresholds":
        return cls(
            living_min_c=float(data.get("living_min_c", 28.0)),
            living_max_c=float(data.get("living_max_c", 42.0)),
            ambient_delta_c=float(data.get("ambient_delta_c", 2.5)),
            fire_min_c=float(data.get("fire_min_c", 100.0)),
            min_hotspot_pixels=max(1, int(data.get("min_hotspot_pixels", 3))),
        )


class ThermalHotspotDetector:
    """Detects living (28-42°C) and fire (>=100°C) hotspots in an 80x62 temperature matrix."""

    def __init__(self, thresholds: Optional[ThermalThresholds] = None) -> None:
        self.cfg = thresholds or ThermalThresholds()

    def detect(self, matrix: np.ndarray, calib: Optional[FovCalibration] = None) -> List[Dict[str, Any]]:
        if matrix is None or matrix.size == 0:
            return []

        mat = matrix
        if calib is not None:
            if calib.flip_thermal_x:
                mat = np.fliplr(mat)
            if calib.flip_thermal_y:
                mat = np.flipud(mat)

        h, w = mat.shape[:2]
        ambient = float(np.nanmedian(mat))
        hotspots: List[Dict[str, Any]] = []

        # 1. Fire / extreme heat hotspots (>= 100°C)
        fire_mask = (mat >= self.cfg.fire_min_c).astype(np.uint8)
        hotspots.extend(self._extract_blobs(mat, fire_mask, w, h, kind="fire"))

        # 2. Living thermal signatures (28°C..42°C and warmer than ambient background)
        min_living = max(self.cfg.living_min_c, ambient + self.cfg.ambient_delta_c)
        if min_living <= self.cfg.living_max_c:
            living_mask = ((mat >= min_living) & (mat <= self.cfg.living_max_c)).astype(np.uint8)
            hotspots.extend(self._extract_blobs(mat, living_mask, w, h, kind="living"))

        hotspots.sort(key=lambda item: item["temp_max_c"], reverse=True)
        return hotspots[:15]

    def _extract_blobs(
        self, mat: np.ndarray, mask: np.ndarray, w: int, h: int, kind: str
    ) -> List[Dict[str, Any]]:
        if int(mask.sum()) < self.cfg.min_hotspot_pixels:
            return []

        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        results: List[Dict[str, Any]] = []
        for lbl in range(1, num_labels):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            if area < self.cfg.min_hotspot_pixels:
                continue
            x = int(stats[lbl, cv2.CC_STAT_LEFT])
            y = int(stats[lbl, cv2.CC_STAT_TOP])
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])

            region_vals = mat[y : y + bh, x : x + bw][labels[y : y + bh, x : x + bw] == lbl]
            if region_vals.size == 0:
                continue

            temp_core = float(np.percentile(region_vals, 80))
            temp_max = float(np.max(region_vals))
            results.append({
                "bbox": [
                    round(x / w, 4),
                    round(y / h, 4),
                    round((x + bw) / w, 4),
                    round((y + bh) / h, 4),
                ],
                "temp_c": round(temp_core, 1),
                "temp_max_c": round(temp_max, 1),
                "kind": kind,
            })
        return results


def _bbox_iou(a: List[float], b: List[float]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / (area_a + area_b - inter)


class GimbalFovFusion:
    """Aligns Top CSI RGB camera coordinates with the co-mounted 80x62 Thermal camera."""

    def __init__(self, calibration: Optional[FovCalibration] = None) -> None:
        self.calib = calibration or FovCalibration()

    def rgb_to_thermal_norm(
        self, rgb_bbox: List[float], zoom: int = 1
    ) -> Optional[Tuple[float, float, float, float]]:
        """
        Maps a normalized [x1, y1, x2, y2] box from the zoomed RGB stream to normalized [0..1]
        coordinates in the thermal matrix. Returns None if completely outside the thermal 45° FOV.
        """
        z = max(1.0, float(zoom))
        # Undo digital center-crop zoom back to full unzoomed top camera normalized space [-0.5..+0.5]
        ux1 = (rgb_bbox[0] - 0.5) / z
        uy1 = (rgb_bbox[1] - 0.5) / z
        ux2 = (rgb_bbox[2] - 0.5) / z
        uy2 = (rgb_bbox[3] - 0.5) / z

        scale_x = self.calib.top_hfov_deg / max(1.0, self.calib.thermal_hfov_deg)
        scale_y = self.calib.top_vfov_deg / max(1.0, self.calib.thermal_vfov_deg)

        tx1 = 0.5 + (ux1 - self.calib.offset_x_norm) * scale_x
        ty1 = 0.5 + (uy1 - self.calib.offset_y_norm) * scale_y
        tx2 = 0.5 + (ux2 - self.calib.offset_x_norm) * scale_x
        ty2 = 0.5 + (uy2 - self.calib.offset_y_norm) * scale_y

        cx1 = max(0.0, min(1.0, tx1))
        cy1 = max(0.0, min(1.0, ty1))
        cx2 = max(0.0, min(1.0, tx2))
        cy2 = max(0.0, min(1.0, ty2))
        if (cx2 - cx1) < 0.015 or (cy2 - cy1) < 0.015:
            return None
        return (cx1, cy1, cx2, cy2)

    def thermal_to_rgb_norm(
        self, thermal_bbox: List[float], zoom: int = 1
    ) -> Optional[List[float]]:
        """Projects a normalized thermal hotspot bbox back onto the zoomed Top RGB viewport."""
        z = max(1.0, float(zoom))
        inv_x = self.calib.thermal_hfov_deg / max(1.0, self.calib.top_hfov_deg)
        inv_y = self.calib.thermal_vfov_deg / max(1.0, self.calib.top_vfov_deg)

        ux1 = (thermal_bbox[0] - 0.5) * inv_x + self.calib.offset_x_norm
        uy1 = (thermal_bbox[1] - 0.5) * inv_y + self.calib.offset_y_norm
        ux2 = (thermal_bbox[2] - 0.5) * inv_x + self.calib.offset_x_norm
        uy2 = (thermal_bbox[3] - 0.5) * inv_y + self.calib.offset_y_norm

        rx1 = max(0.0, min(1.0, 0.5 + ux1 * z))
        ry1 = max(0.0, min(1.0, 0.5 + uy1 * z))
        rx2 = max(0.0, min(1.0, 0.5 + ux2 * z))
        ry2 = max(0.0, min(1.0, 0.5 + uy2 * z))
        if (rx2 - rx1) < 0.015 or (ry2 - ry1) < 0.015:
            return None
        return [round(rx1, 4), round(ry1, 4), round(rx2, 4), round(ry2, 4)]

    def fuse_top_detections(
        self,
        rgb_detections: List[Dict[str, Any]],
        thermal_matrix: Optional[np.ndarray],
        hotspots: List[Dict[str, Any]],
        zoom: int = 1,
    ) -> List[Dict[str, Any]]:
        if thermal_matrix is None or thermal_matrix.size == 0:
            return rgb_detections

        mat = thermal_matrix
        if self.calib.flip_thermal_x:
            mat = np.fliplr(mat)
        if self.calib.flip_thermal_y:
            mat = np.flipud(mat)
        th_h, th_w = mat.shape[:2]

        fused: List[Dict[str, Any]] = []
        for det in rgb_detections:
            item = dict(det)
            mapped = self.rgb_to_thermal_norm(item["bbox"], zoom=zoom)
            if mapped is not None:
                tx1, ty1, tx2, ty2 = mapped
                # Shrink slightly (inner 75% core) to minimize cool wall background inside bbox corners
                pad_x = (tx2 - tx1) * 0.125
                pad_y = (ty2 - ty1) * 0.125
                px1 = max(0, min(th_w - 1, int(round((tx1 + pad_x) * th_w))))
                py1 = max(0, min(th_h - 1, int(round((ty1 + pad_y) * th_h))))
                px2 = max(px1 + 1, min(th_w, int(round((tx2 - pad_x) * th_w))))
                py2 = max(py1 + 1, min(th_h, int(round((ty2 - pad_y) * th_h))))

                roi = mat[py1:py2, px1:px2]
                if roi.size > 0:
                    item["temp_c"] = round(float(np.percentile(roi, 85)), 1)
                    item["temp_max_c"] = round(float(np.max(roi)), 1)
                    item["source"] = "fused"
            fused.append(item)

        # Project unmatched thermal hotspots (e.g. human in total darkness or >=100°C fire source)
        for hs in hotspots:
            proj_bbox = self.thermal_to_rgb_norm(hs["bbox"], zoom=zoom)
            if proj_bbox is None:
                continue
            overlaps_existing = any(_bbox_iou(proj_bbox, d["bbox"]) > 0.20 for d in fused)
            if not overlaps_existing:
                is_fire = hs.get("kind") == "fire"
                fused.append({
                    "bbox": proj_bbox,
                    "class": "fire" if is_fire else "hotspot",
                    "class_id": -2 if is_fire else -1,
                    "label_he": "מוקד אש/חום" if is_fire else "כתם חום חי",
                    "conf": None,
                    "temp_c": hs["temp_c"],
                    "temp_max_c": hs["temp_max_c"],
                    "source": "thermal_only",
                })

        return fused
