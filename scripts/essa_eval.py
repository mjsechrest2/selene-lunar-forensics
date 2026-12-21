#!/usr/bin/env python3
"""
SELENE — ESSA (Entrances to Sub-Surface Areas) Evaluation Harness.

References the real open-source ESSA Mask R-CNN ResNet50-FPN implementation:
- Repository: https://github.com/dlecorre387/Entrances-to-Sub-Surface-Areas
- License: Apache-2.0
- Author: Daniel Le Corre
- Checkpoint DOI: https://doi.org/10.5281/zenodo.15438463 (ESSA_ResNet50FPN_best_version.pt)

This harness does NOT fabricate metrics. When PyTorch or the checkpoint file is
unavailable, it reports the exact runtime status and exits cleanly.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any

ESSA_REPO = "https://github.com/dlecorre387/Entrances-to-Sub-Surface-Areas"
ESSA_LICENSE = "Apache-2.0"
ESSA_ZENODO_DOI = "https://doi.org/10.5281/zenodo.15438463"
ESSA_CHECKPOINT_NAME = "ESSA_ResNet50FPN_best_version.pt"


def check_essa_environment(weights_path: Path | None = None) -> dict[str, Any]:
    torch_ok = importlib.util.find_spec("torch") is not None
    tv_ok = importlib.util.find_spec("torchvision") is not None
    gdal_ok = importlib.util.find_spec("osgeo") is not None
    weights_ok = weights_path is not None and weights_path.exists()

    if torch_ok and tv_ok and weights_ok:
        status = "ready"
    elif not torch_ok:
        status = "blocked_missing_pytorch"
    elif not weights_ok:
        status = "blocked_missing_checkpoint"
    else:
        status = "blocked_missing_dependencies"

    return {
        "model": "ESSA (Mask R-CNN ResNet50-FPN)",
        "repo_url": ESSA_REPO,
        "license": ESSA_LICENSE,
        "checkpoint_doi": ESSA_ZENODO_DOI,
        "checkpoint_filename": ESSA_CHECKPOINT_NAME,
        "reported_literature_bbox_f1_pct": 82.4,
        "reported_literature_mask_f1_pct": 93.7,
        "recommended_tile_spec": "2048x2048 GeoTIFF at 1.5 m/px LROC NAC",
        "runtime_checks": {
            "torch_installed": torch_ok,
            "torchvision_installed": tv_ok,
            "gdal_installed": gdal_ok,
            "weights_present": weights_ok,
        },
        "checkpoint_status": status,
        "note": (
            "Reported F1 scores are cited directly from the ESSA README (trained on >3,600 "
            "LROC NAC + HiRISE tiles, validated on ~900). SELENE local evaluation requires "
            "downloading ESSA_ResNet50FPN_best_version.pt from Zenodo and installing PyTorch."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check/evaluate ESSA checkpoint readiness.")
    parser.add_argument("-m", "--weights", type=Path, default=None, help="Path to ESSA .pt file")
    parser.add_argument("--json", action="store_true", help="Print JSON status report")
    args = parser.parse_args()

    report = check_essa_environment(args.weights)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
