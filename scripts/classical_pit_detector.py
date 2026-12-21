#!/usr/bin/env python3
"""
SELENE — Hardened Classical Shadow, Geometry & Red-Team Pit Detector (v1.1.0).

Features:
- Multi-scale shadow segmentation + sunlit opposite rim check
- Radial circularity & rim-to-floor contrast
- Shadow-length depth estimate: depth_m = shadow_len_m * tan(90° - incidence_deg)
- Rille / sinuous channel alignment heuristic
- Overhang evidence heuristic (sharp rim shadow discontinuity)
- Great-circle lunar distance to nearest known Lunar Pit Atlas entry
- Explicit Red-Team Tier 4 artifact kills with logged kill_reason:
  * saturated / blown-out tile
  * horizontal/vertical seam or banding artifact
  * secondary crater chain (collinear cluster of small pits)
  * boulder shadow (small high-aspect shadow outside depression rim)
  * impact crater (symmetric raised bright rim surrounding shallow interior)
  * missing sunlit opposite rim / insufficient contrast
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any, Sequence

import numpy as np

DETECTOR_VERSION = "classical-shadow-geom-v1.1.0"
LUNAR_RADIUS_KM = 1737.4


@dataclass
class DetectionResult:
    row: int
    col: int
    diameter_px: float
    diameter_m: float
    shadow_length_m: float
    estimated_depth_m: float | None
    circularity: float
    shadow_fraction: float
    rim_to_floor_contrast: float
    sunlit_rim_ratio: float
    rille_alignment_score: float
    overhang_evidence: float
    nearest_known_pit_km: float | None
    tier: str
    classification: str
    red_team_status: str
    kill_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_depth_from_shadow(shadow_length_m: float, sun_incidence_deg: float | None) -> float | None:
    """Estimate pit depth using depth = shadow_len * tan(90 - sun_incidence_deg)."""
    if sun_incidence_deg is None or shadow_length_m <= 0:
        return None
    if not (1.0 <= sun_incidence_deg <= 89.0):
        return None
    elev_rad = math.radians(90.0 - sun_incidence_deg)
    return round(shadow_length_m * math.tan(elev_rad), 2)


def lunar_haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two selenographic coordinates in km."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return round(2.0 * LUNAR_RADIUS_KM * math.asin(min(1.0, math.sqrt(a))), 3)


def nearest_known_pit_km(
    lat: float, lon: float, known_coords: Sequence[tuple[float, float]] | None
) -> float | None:
    if not known_coords:
        return None
    return min(lunar_haversine_km(lat, lon, klat, klon) for klat, klon in known_coords)


def _connected_components(mask: np.ndarray) -> list[np.ndarray]:
    """Pure-NumPy 8-connected component extractor."""
    h, w = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    components: list[np.ndarray] = []

    for r in range(h):
        for c in range(w):
            if not mask[r, c] or visited[r, c]:
                continue
            stack = [(r, c)]
            visited[r, c] = True
            coords = []
            while stack:
                cr, cc = stack.pop()
                coords.append((cr, cc))
                for dr in (-1, 0, 1):
                    nr = cr + dr
                    if nr < 0 or nr >= h:
                        continue
                    for dc in (-1, 0, 1):
                        nc = cc + dc
                        if nc < 0 or nc >= w or visited[nr, nc]:
                            continue
                        if mask[nr, nc]:
                            visited[nr, nc] = True
                            stack.append((nr, nc))
            components.append(np.array(coords, dtype=np.int32))
    return components


def _detect_tile_saturation(arr: np.ndarray, sat_threshold: float = 0.99, frac_limit: float = 0.35) -> bool:
    return float(np.mean(arr >= sat_threshold)) >= frac_limit


def _detect_seam_banding(bh: int, bw: int, h: int, w: int) -> bool:
    """Flag razor-thin straight dark lines spanning most of a tile edge as mosaic seams."""
    thin_h = bh <= 3 and bw >= int(w * 0.70)
    thin_v = bw <= 3 and bh >= int(h * 0.70)
    return thin_h or thin_v


def _is_in_secondary_chain(
    centers: list[tuple[float, float, float]], idx: int, max_dist_factor: float = 6.0
) -> bool:
    """Detect collinear clusters of 3+ small dark features (secondary crater chain)."""
    if len(centers) < 3:
        return False
    cy, cx, diam = centers[idx]
    if diam > 22.0:
        return False
    neighbors = []
    for j, (ny, nx, nd) in enumerate(centers):
        if j == idx:
            continue
        if nd <= 24.0 and math.hypot(ny - cy, nx - cx) <= max(diam, nd) * max_dist_factor:
            neighbors.append((ny - cy, nx - cx))
    if len(neighbors) < 2:
        return False
    # Check approximate collinearity between any pair of neighbors through current point
    for i in range(len(neighbors)):
        y1, x1 = neighbors[i]
        l1 = math.hypot(y1, x1)
        if l1 < 1e-3:
            continue
        for k in range(i + 1, len(neighbors)):
            y2, x2 = neighbors[k]
            l2 = math.hypot(y2, x2)
            if l2 < 1e-3:
                continue
            cos_theta = abs((y1 * y2 + x1 * x2) / (l1 * l2))
            if cos_theta >= 0.94:  # within ~20 degrees of a line
                return True
    return False


def _rille_alignment_score(arr: np.ndarray, cy: float, cx: float, eq_diam_px: float) -> float:
    """
    Lightweight proxy for alignment along a dark linear/sinuous rille trough:
    checks directional variance across 4 axes in a wider annulus.
    """
    h, w = arr.shape
    r_inner = max(2.0, eq_diam_px * 0.8)
    r_outer = max(r_inner + 4.0, eq_diam_px * 2.2)
    angles = (0.0, 45.0, 90.0, 135.0)
    axis_means = []
    for deg in angles:
        rad = math.radians(deg)
        samples = []
        for sign in (-1.0, 1.0):
            for step in np.linspace(r_inner, r_outer, 6):
                rr = int(round(cy + sign * step * math.sin(rad)))
                cc = int(round(cx + sign * step * math.cos(rad)))
                if 0 <= rr < h and 0 <= cc < w:
                    samples.append(float(arr[rr, cc]))
        if samples:
            axis_means.append(float(np.mean(samples)))
    if len(axis_means) < 2:
        return 0.0
    spread = float(max(axis_means) - min(axis_means))
    return round(float(np.clip(spread / 0.35, 0.0, 1.0)), 3)


def detect_pits_in_array(
    image: np.ndarray,
    resolution_m_px: float = 1.0,
    sun_azimuth_deg: float = 270.0,
    sun_incidence_deg: float | None = 45.0,
    tile_lat: float | None = None,
    tile_lon: float | None = None,
    known_pit_coords: Sequence[tuple[float, float]] | None = None,
    shadow_threshold: float = 0.18,
    min_area_px: int = 25,
    max_area_px: int = 25000,
    min_circularity: float = 0.62,
    min_contrast: float = 0.35,
    min_sunlit_rim_ratio: float = 0.25,
) -> list[DetectionResult]:
    """Analyze a normalized [0, 1] grayscale lunar image tile and emit red-team-gated detections."""
    if image.ndim != 2:
        raise ValueError("Expected 2D grayscale image array")
    arr = np.clip(image.astype(np.float32), 0.0, 1.0)
    h, w = arr.shape
    bg_median = float(np.median(arr))

    if _detect_tile_saturation(arr):
        return [
            DetectionResult(
                row=h // 2,
                col=w // 2,
                diameter_px=0.0,
                diameter_m=0.0,
                shadow_length_m=0.0,
                estimated_depth_m=None,
                circularity=0.0,
                shadow_fraction=0.0,
                rim_to_floor_contrast=0.0,
                sunlit_rim_ratio=0.0,
                rille_alignment_score=0.0,
                overhang_evidence=0.0,
                nearest_known_pit_km=None,
                tier="Tier 4",
                classification="artifact_rejected",
                red_team_status="killed",
                kill_reason="Saturated tile (>=35% pixels >= 0.99)",
            )
        ]

    shadow_mask = arr <= shadow_threshold
    raw_comps = [c for c in _connected_components(shadow_mask) if min_area_px <= len(c) <= max_area_px]

    centers: list[tuple[float, float, float]] = [
        (float(c[:, 0].mean()), float(c[:, 1].mean()), 2.0 * math.sqrt(len(c) / math.pi))
        for c in raw_comps
    ]
    dist_known = (
        nearest_known_pit_km(tile_lat, tile_lon, known_pit_coords)
        if (tile_lat is not None and tile_lon is not None)
        else None
    )

    rad = math.radians(sun_azimuth_deg)
    sun_dy = -math.cos(rad)
    sun_dx = math.sin(rad)

    results: list[DetectionResult] = []
    for idx, coords in enumerate(raw_comps):
        area = len(coords)
        r_min, c_min = coords.min(axis=0)
        r_max, c_max = coords.max(axis=0)
        bh = max(1, int(r_max - r_min + 1))
        bw = max(1, int(c_max - c_min + 1))
        cy, cx, eq_diam_px = centers[idx]

        major = float(max(bh, bw))
        minor = float(min(bh, bw))
        aspect = minor / major
        fill = area / float(bh * bw)
        circularity = float(np.clip(aspect * (1.0 - abs(fill - math.pi / 4.0)), 0.0, 1.0))

        # Project shadow extent along solar azimuth for depth estimation
        proj = (coords[:, 0] - cy) * sun_dy + (coords[:, 1] - cx) * sun_dx
        shadow_len_px = float(max(1.0, proj.max() - proj.min()))
        shadow_len_m = round(shadow_len_px * resolution_m_px, 2)
        est_depth_m = estimate_depth_from_shadow(shadow_len_m, sun_incidence_deg)

        # Rim annulus sampling
        rim_vals = []
        sunlit_rim_vals = []
        dark_rim_vals = []
        r_in = max(1.0, eq_diam_px * 0.55)
        r_out = r_in + max(2.0, eq_diam_px * 0.25)

        y0 = max(0, int(cy - r_out - 1))
        y1 = min(h, int(cy + r_out + 2))
        x0 = max(0, int(cx - r_out - 1))
        x1 = min(w, int(cx + r_out + 2))

        for rr in range(y0, y1):
            for cc in range(x0, x1):
                dy = rr - cy
                dx = cc - cx
                dist = math.hypot(dy, dx)
                if r_in <= dist <= r_out:
                    val = float(arr[rr, cc])
                    rim_vals.append(val)
                    dot = (dy * sun_dy + dx * sun_dx) / max(dist, 1e-6)
                    if dot >= 0.35:
                        sunlit_rim_vals.append(val)
                    elif dot <= -0.35:
                        dark_rim_vals.append(val)

        if not rim_vals:
            continue

        floor_vals = arr[coords[:, 0], coords[:, 1]]
        floor_mean = float(floor_vals.mean())
        floor_std = float(floor_vals.std())
        rim_p90 = float(np.percentile(rim_vals, 90))
        contrast = float(np.clip(rim_p90 - floor_mean, 0.0, 1.0))

        sunlit_arr = np.array(sunlit_rim_vals, dtype=np.float32) if sunlit_rim_vals else np.array([bg_median])
        sunlit_thresh = min(0.95, max(bg_median + 0.10, shadow_threshold + 0.30))
        sunlit_ratio = float(np.mean(sunlit_arr >= sunlit_thresh))
        shadow_fraction = float(area / max(1.0, float(bh * bw)))

        # Overhang heuristic: extremely uniform deep floor + razor-sharp rim jump
        overhang_evidence = round(
            float(np.clip(contrast * (1.0 - min(floor_std * 4.0, 1.0)), 0.0, 1.0)), 3
        )
        rille_score = _rille_alignment_score(arr, cy, cx, eq_diam_px)

        # Raised symmetric rim check (classic simple impact crater vs rimless collapse pit)
        dark_side_mean = float(np.mean(dark_rim_vals)) if dark_rim_vals else bg_median
        symmetric_bright_rim = (
            dark_side_mean >= bg_median + 0.18
            and sunlit_ratio >= 0.80
            and abs(float(np.mean(sunlit_arr)) - dark_side_mean) < 0.10
        )

        # Explicit Red-Team gating
        if _detect_seam_banding(bh, bw, h, w):
            tier, cls, rt = "Tier 4", "artifact_rejected", "killed"
            kill = f"Mosaic seam/banding artifact ({bw}x{bh} px)"
        elif _is_in_secondary_chain(centers, idx):
            tier, cls, rt = "Tier 4", "artifact_rejected", "killed"
            kill = "Secondary crater chain (collinear cluster of small shadows)"
        elif area <= 40 and aspect < 0.55 and sunlit_ratio < 0.55:
            tier, cls, rt = "Tier 4", "artifact_rejected", "killed"
            kill = f"Boulder shadow artifact (small elongated patch, area={area} px)"
        elif symmetric_bright_rim:
            tier, cls, rt = "Tier 4", "artifact_rejected", "killed"
            kill = "Impact crater morphology (symmetric raised bright rim)"
        elif sunlit_ratio < min_sunlit_rim_ratio:
            tier, cls, rt = "Tier 4", "artifact_rejected", "killed"
            kill = f"Missing sunlit opposite rim (ratio={sunlit_ratio:.2f} < {min_sunlit_rim_ratio:.2f})"
        elif contrast < min_contrast:
            tier, cls, rt = "Tier 4", "artifact_rejected", "killed"
            kill = f"Insufficient rim-to-floor contrast ({contrast:.2f} < {min_contrast:.2f})"
        elif circularity < min_circularity:
            tier, cls, rt = "Tier 3", "unexplained feature pending review", "quarantined_review"
            kill = None
        else:
            tier, cls, rt = "Tier 2", "candidate_pit", "pending_multi_illumination"
            kill = None

        results.append(
            DetectionResult(
                row=int(round(cy)),
                col=int(round(cx)),
                diameter_px=round(eq_diam_px, 2),
                diameter_m=round(eq_diam_px * resolution_m_px, 2),
                shadow_length_m=shadow_len_m,
                estimated_depth_m=est_depth_m,
                circularity=round(circularity, 3),
                shadow_fraction=round(shadow_fraction, 3),
                rim_to_floor_contrast=round(contrast, 3),
                sunlit_rim_ratio=round(sunlit_ratio, 3),
                rille_alignment_score=rille_score,
                overhang_evidence=overhang_evidence,
                nearest_known_pit_km=dist_known,
                tier=tier,
                classification=cls,
                red_team_status=rt,
                kill_reason=kill,
            )
        )

    return results
