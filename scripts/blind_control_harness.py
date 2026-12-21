#!/usr/bin/env python3
"""
SELENE — Blind Control Harness.

Withholds known Lunar Pit Atlas coordinates (positives) and known empty mare terrain
tiles (negatives), runs classical_pit_detector.py, and computes honest recall and
false-alarm rate.

Never fabricates recall scores: when no real LROC NAC GeoTIFF/PNG tile stack is
supplied, outputs status='not_run_no_live_nac_tiles' with null metrics.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from classical_pit_detector import DETECTOR_VERSION, detect_pits_in_array


def run_blind_controls(
    positives_dir: Path | None,
    negatives_dir: Path | None,
    resolution_m_px: float = 1.0,
) -> dict[str, Any]:
    if (
        positives_dir is None
        or negatives_dir is None
        or not positives_dir.exists()
        or not negatives_dir.exists()
    ):
        return {
            "status": "not_run_no_live_nac_tiles",
            "detector_version": DETECTOR_VERSION,
            "positive_tiles_tested": 0,
            "positive_tiles_recovered": None,
            "negative_tiles_tested": 0,
            "negative_tiles_false_alarm": None,
            "recall": None,
            "false_alarm_rate": None,
            "note": (
                "No real LROC NAC positive/negative control tile directories were provided. "
                "Zero blind recall numbers are reported until verified NAC tiles are supplied."
            ),
        }

    pos_files = sorted(
        p for p in positives_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".tif", ".tiff")
    )
    neg_files = sorted(
        p for p in negatives_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".tif", ".tiff")
    )

    if not pos_files and not neg_files:
        return {
            "status": "not_run_empty_control_dirs",
            "detector_version": DETECTOR_VERSION,
            "positive_tiles_tested": 0,
            "positive_tiles_recovered": None,
            "negative_tiles_tested": 0,
            "negative_tiles_false_alarm": None,
            "recall": None,
            "false_alarm_rate": None,
        }

    pos_hits = 0
    for fpath in pos_files:
        img = np.asarray(Image.open(fpath).convert("L"), dtype=np.float32) / 255.0
        dets = detect_pits_in_array(img, resolution_m_px=resolution_m_px)
        if any(d.tier in ("Tier 2", "Tier 3") for d in dets):
            pos_hits += 1

    neg_fa = 0
    for fpath in neg_files:
        img = np.asarray(Image.open(fpath).convert("L"), dtype=np.float32) / 255.0
        dets = detect_pits_in_array(img, resolution_m_px=resolution_m_px)
        if any(d.tier == "Tier 2" for d in dets):
            neg_fa += 1

    return {
        "status": "completed",
        "detector_version": DETECTOR_VERSION,
        "positive_tiles_tested": len(pos_files),
        "positive_tiles_recovered": pos_hits,
        "negative_tiles_tested": len(neg_files),
        "negative_tiles_false_alarm": neg_fa,
        "recall": round(pos_hits / len(pos_files), 4) if pos_files else None,
        "false_alarm_rate": round(neg_fa / len(neg_files), 4) if neg_files else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SELENE blind control evaluation.")
    parser.add_argument("--positives", type=Path, default=None, help="Directory of positive pit tiles")
    parser.add_argument("--negatives", type=Path, default=None, help="Directory of empty mare tiles")
    parser.add_argument("--res", type=float, default=1.0, help="Tile resolution in m/px")
    args = parser.parse_args()

    result = run_blind_controls(args.positives, args.negatives, resolution_m_px=args.res)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
