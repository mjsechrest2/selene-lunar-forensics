#!/usr/bin/env python3
"""
SELENE — Multi-Epoch LROC NAC Change Detection Pipeline (v1.1.0).

Compares co-registered before/after image pairs acquired under matched illumination
and separates expected circular impact craters (Tier 4, logged kill_reason) from
non-crater surface changes routed strictly to Tier 3 (`unexplained feature pending review`)
with complete before/after pair metadata.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any

import numpy as np

from classical_pit_detector import _connected_components


@dataclass
class ChangeEvent:
    before_product_id: str
    after_product_id: str
    before_date: str | None
    after_date: str | None
    row: int
    col: int
    area_px: int
    mean_delta: float
    signed_delta: float
    circularity: float
    is_crater_like: bool
    tier: str
    classification: str
    red_team_status: str
    kill_reason: str | None
    notes: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compare_epoch_pair(
    before: np.ndarray,
    after: np.ndarray,
    before_product_id: str,
    after_product_id: str,
    before_date: str | None = None,
    after_date: str | None = None,
    diff_threshold: float = 0.25,
    min_area_px: int = 16,
    crater_circularity_threshold: float = 0.72,
) -> list[ChangeEvent]:
    """
    Compare two normalized [0, 1] co-registered grayscale arrays.
    - Circular impact/ejecta-like changes -> Tier 4 (`artifact_rejected`) with logged kill_reason.
    - Non-crater changes -> Tier 3 (`unexplained feature pending review`) quarantined for human review.
    """
    if before.shape != after.shape:
        raise ValueError("before and after arrays must have identical shape")

    b = np.clip(before.astype(np.float32), 0.0, 1.0)
    a = np.clip(after.astype(np.float32), 0.0, 1.0)
    signed = a - b
    delta = np.abs(signed)
    mask = delta >= diff_threshold
    comps = _connected_components(mask)

    events: list[ChangeEvent] = []
    for coords in comps:
        area = len(coords)
        if area < min_area_px:
            continue
        r_min, c_min = coords.min(axis=0)
        r_max, c_max = coords.max(axis=0)
        bh = max(1, int(r_max - r_min + 1))
        bw = max(1, int(c_max - c_min + 1))
        aspect = float(min(bh, bw)) / float(max(bh, bw))
        fill = area / float(bh * bw)
        circularity = float(np.clip(aspect * (1.0 - abs(fill - math.pi / 4.0)), 0.0, 1.0))

        mean_d = float(delta[coords[:, 0], coords[:, 1]].mean())
        mean_signed = float(signed[coords[:, 0], coords[:, 1]].mean())
        is_crater = circularity >= crater_circularity_threshold

        if is_crater:
            tier = "Tier 4"
            cls = "artifact_rejected"
            rt = "killed"
            kill = f"Circular new-crater/ejecta-like change (circularity={circularity:.2f})"
            note = (
                f"Expected circular impact change between {before_product_id} and {after_product_id}; "
                "excluded from non-crater anomaly lane."
            )
        else:
            tier = "Tier 3"
            cls = "unexplained feature pending review"
            rt = "quarantined_review"
            kill = None
            note = (
                f"Non-crater change between {before_product_id} ({before_date or 'unknown'}) and "
                f"{after_product_id} ({after_date or 'unknown'}); quarantined for human review."
            )

        events.append(
            ChangeEvent(
                before_product_id=before_product_id,
                after_product_id=after_product_id,
                before_date=before_date,
                after_date=after_date,
                row=int(round(coords[:, 0].mean())),
                col=int(round(coords[:, 1].mean())),
                area_px=area,
                mean_delta=round(mean_d, 3),
                signed_delta=round(mean_signed, 3),
                circularity=round(circularity, 3),
                is_crater_like=is_crater,
                tier=tier,
                classification=cls,
                red_team_status=rt,
                kill_reason=kill,
                notes=note,
            )
        )
    return events
