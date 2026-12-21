#!/usr/bin/env python3
"""
SELENE — Multi-Illumination Verification Gate (v1.1.0).

Enforces the core promotion rule:
- Single-image candidates remain Tier 2 (`candidate_pit`).
- Promotion to Tier 1 (`confirmed_skylight`) requires >=2 overlapping LROC NAC
  observations at distinct sun incidence angles (delta >= min_delta_deg) whose
  estimated diameters agree within tolerance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class MultiIlluminationVerdict:
    promoted_to_tier1: bool
    distinct_incidence_count: int
    max_incidence_spread_deg: float
    diameter_cv: float | None
    reason: str


def evaluate_multi_illumination(
    observations: list[dict[str, Any]],
    min_observations: int = 2,
    min_incidence_delta_deg: float = 5.0,
    max_diameter_cv: float = 0.25,
) -> MultiIlluminationVerdict:
    """
    Evaluate whether an entry's overlapping observations satisfy Tier 1
    multi-illumination confirmation requirements.
    """
    incidences = sorted(
        float(o["sun_incidence_deg"])
        for o in observations
        if isinstance(o.get("sun_incidence_deg"), (int, float))
    )
    distinct = sorted({round(v, 1) for v in incidences})
    spread = round(distinct[-1] - distinct[0], 2) if len(distinct) >= 2 else 0.0

    diams = [
        float(o["diameter_m"])
        for o in observations
        if isinstance(o.get("diameter_m"), (int, float)) and float(o["diameter_m"]) > 0
    ]
    diam_cv: float | None = None
    if len(diams) >= 2:
        mean_d = sum(diams) / len(diams)
        var = sum((d - mean_d) ** 2 for d in diams) / len(diams)
        diam_cv = round((var ** 0.5) / mean_d, 4) if mean_d > 0 else None

    if len(distinct) < min_observations:
        return MultiIlluminationVerdict(
            promoted_to_tier1=False,
            distinct_incidence_count=len(distinct),
            max_incidence_spread_deg=spread,
            diameter_cv=diam_cv,
            reason=f"Requires >={min_observations} distinct sun incidence angles (found {len(distinct)}); stays Tier 2.",
        )

    if spread < min_incidence_delta_deg:
        return MultiIlluminationVerdict(
            promoted_to_tier1=False,
            distinct_incidence_count=len(distinct),
            max_incidence_spread_deg=spread,
            diameter_cv=diam_cv,
            reason=(
                f"Incidence angle spread ({spread:.1f}°) below threshold "
                f"({min_incidence_delta_deg:.1f}°); stays Tier 2."
            ),
        )

    if diam_cv is not None and diam_cv > max_diameter_cv:
        return MultiIlluminationVerdict(
            promoted_to_tier1=False,
            distinct_incidence_count=len(distinct),
            max_incidence_spread_deg=spread,
            diameter_cv=diam_cv,
            reason=(
                f"Diameter dispersion across illuminations (CV={diam_cv:.3f} > {max_diameter_cv:.3f}); "
                "morphology mismatch — stays Tier 2."
            ),
        )

    return MultiIlluminationVerdict(
        promoted_to_tier1=True,
        distinct_incidence_count=len(distinct),
        max_incidence_spread_deg=spread,
        diameter_cv=diam_cv,
        reason=(
            f"Confirmed across {len(distinct)} distinct sun incidence angles "
            f"(spread={spread:.1f}°)."
        ),
    )
