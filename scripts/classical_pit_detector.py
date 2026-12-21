#!/usr/bin/env python3
"""
SELENE — Classical Shadow & Geometry Pit Detector.

Detects candidate negative-relief pits in single-band lunar orbital imagery using:
1. Deep interior shadow segmentation (low percentile albedo floor)
2. Sunlit opposite rim check along the solar illumination vector
3. Radial circularity (4 * pi * area / perimeter^2 surrogate via bounding compactness)
4. Rim-to-floor normalized contrast

Routes outputs into strict provenance tiers:
- Tier 2 (candidate_pit): passes shadow, sunlit-rim, circularity, and contrast checks.
- Tier 3 (unexplained feature pending review): deep shadow anomaly that fails circularity
  (e.g., linear trench/non-pit void) without matching a known crater shadow artifact.
- Tier 4 (artifact_rejected): fails sunlit opposite rim or contrast checks, with logged kill_reason.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any

import numpy as np

DETECTOR_VERSION = "classical-shadow-geom-v1.0.0"


@dataclass
class DetectionResult:
    row: int
    col: int
    diameter_px: float
    diameter_m: float
    circularity: float
    shadow_fraction: float
    rim_to_floor_contrast: float
    sunlit_rim_ratio: float
    tier: str
    classification: str
    red_team_status: str
    kill_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _connected_components(mask: np.ndarray) -> list[np.ndarray]:
    """Simple pure-NumPy 8-connected component extractor (no scipy/cv2 required)."""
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


def detect_pits_in_array(
    image: np.ndarray,
    resolution_m_px: float = 1.0,
    sun_azimuth_deg: float = 270.0,
    shadow_threshold: float = 0.18,
    min_area_px: int = 25,
    max_area_px: int = 25000,
    min_circularity: float = 0.62,
    min_contrast: float = 0.35,
    min_sunlit_rim_ratio: float = 0.25,
) -> list[DetectionResult]:
    """
    Analyze a normalized [0, 1] grayscale image array and emit structured detections.
    """
    if image.ndim != 2:
        raise ValueError("Expected 2D grayscale image array")
    arr = np.clip(image.astype(np.float32), 0.0, 1.0)
    h, w = arr.shape
    bg_median = float(np.median(arr))

    shadow_mask = arr <= shadow_threshold
    components = _connected_components(shadow_mask)
    results: list[DetectionResult] = []

    # Unit vector pointing toward the sunlit opposite wall (opposite of shadow cast)
    rad = math.radians(sun_azimuth_deg)
    sun_dy = -math.cos(rad)
    sun_dx = math.sin(rad)

    for coords in components:
        area = len(coords)
        if area < min_area_px or area > max_area_px:
            continue

        r_min, c_min = coords.min(axis=0)
        r_max, c_max = coords.max(axis=0)
        bh = max(1, int(r_max - r_min + 1))
        bw = max(1, int(c_max - c_min + 1))
        cy = float(coords[:, 0].mean())
        cx = float(coords[:, 1].mean())

        # Equivalent diameter and aspect-ratio-adjusted circularity surrogate
        eq_diam_px = 2.0 * math.sqrt(area / math.pi)
        major = float(max(bh, bw))
        minor = float(min(bh, bw))
        aspect = minor / major
        fill = area / float(bh * bw)
        # Compact circle fills ~pi/4 = 0.785 of its bounding square with aspect ~1.0
        circularity = float(np.clip(aspect * (1.0 - abs(fill - math.pi / 4.0)), 0.0, 1.0))

        # Sample rim annulus just outside bounding radius
        rim_vals = []
        sunlit_rim_vals = []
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

        if not rim_vals:
            continue

        floor_mean = float(arr[coords[:, 0], coords[:, 1]].mean())
        rim_p90 = float(np.percentile(rim_vals, 90))
        contrast = float(np.clip(rim_p90 - floor_mean, 0.0, 1.0))

        sunlit_arr = np.array(sunlit_rim_vals, dtype=np.float32) if sunlit_rim_vals else np.array([bg_median])
        sunlit_thresh = min(0.95, max(bg_median + 0.10, shadow_threshold + 0.30))
        sunlit_ratio = float(np.mean(sunlit_arr >= sunlit_thresh))
        shadow_fraction = float(area / max(1.0, float(bh * bw)))

        # Red-team gating logic
        if sunlit_ratio < min_sunlit_rim_ratio:
            tier = "Tier 4"
            cls = "artifact_rejected"
            rt = "killed"
            kill = f"Missing sunlit opposite rim (ratio={sunlit_ratio:.2f} < {min_sunlit_rim_ratio:.2f})"
        elif contrast < min_contrast:
            tier = "Tier 4"
            cls = "artifact_rejected"
            rt = "killed"
            kill = f"Insufficient rim-to-floor contrast ({contrast:.2f} < {min_contrast:.2f})"
        elif circularity < min_circularity:
            tier = "Tier 3"
            cls = "unexplained feature pending review"
            rt = "quarantined_review"
            kill = None
        else:
            tier = "Tier 2"
            cls = "candidate_pit"
            rt = "pending_multi_illumination"
            kill = None

        results.append(
            DetectionResult(
                row=int(round(cy)),
                col=int(round(cx)),
                diameter_px=round(eq_diam_px, 2),
                diameter_m=round(eq_diam_px * resolution_m_px, 2),
                circularity=round(circularity, 3),
                shadow_fraction=round(shadow_fraction, 3),
                rim_to_floor_contrast=round(contrast, 3),
                sunlit_rim_ratio=round(sunlit_ratio, 3),
                tier=tier,
                classification=cls,
                red_team_status=rt,
                kill_reason=kill,
            )
        )

    return results
