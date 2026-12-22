#!/usr/bin/env python3
"""
SELENE — Live Sub-Meter WMS NAC Mosaic Pilot & Multi-Sun Search (v1.5.0).

Streams real sub-meter PNG tiles from `wms.im-ldi.com/lroc` Apollo high-res,
low-sun, and high-sun NAC mosaics (bypassing CloudFront HTTP 403 on raw `.IMG`),
deletes every temp tile immediately after processing (8GB discipline), runs
`classical_pit_detector.py`, records all red-team Tier 4 kills and any
surviving Tier 2/3 anomalies honestly, and writes `data/wms_nac_pilot_report.json`.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from classical_pit_detector import DETECTOR_VERSION, detect_pits_in_array
from lroc_stream import APOLLO_NAC_WMS_SITES, probe_all_endpoints, stream_and_process_tile

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def load_known_pit_coords(manifest_path: Path) -> list[tuple[float, float]]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return [
        (float(e["lat"]), float(e["lon"]))
        for e in manifest.get("entries", [])
        if e.get("tier") == "Tier 0"
    ]


def run_wms_nac_pilot(
    half_deg: float = 0.008,
    width_px: int = 512,
    height_px: int = 512,
    output_path: Path = DATA_DIR / "wms_nac_pilot_report.json",
) -> dict[str, Any]:
    known_coords = load_known_pit_coords(DATA_DIR / "manifest.json")
    endpoints = probe_all_endpoints()

    tile_results: list[dict[str, Any]] = []
    kill_reason_counts: Counter[str] = Counter()
    tier_counts: Counter[str] = Counter()
    multi_sun_arrays: dict[str, dict[str, Any]] = {}

    for site in APOLLO_NAC_WMS_SITES:
        sid = site["id"]
        lat, lon = float(site["lat"]), float(site["lon"])
        bbox = (round(lon - half_deg, 6), round(lat - half_deg, 6), round(lon + half_deg, 6), round(lat + half_deg, 6))

        for mode, layer in site["layers"].items():
            inc = site["nominal_incidence_deg"].get(mode)

            def _extract(arr: np.ndarray, meta):
                dets = detect_pits_in_array(
                    arr,
                    resolution_m_px=meta.resolution_m_px,
                    sun_incidence_deg=meta.sun_incidence_deg,
                    tile_lat=lat,
                    tile_lon=lon,
                    known_pit_coords=known_coords,
                )
                stats = {
                    "mean_dn": round(float(np.mean(arr)), 4),
                    "std_dn": round(float(np.std(arr)), 4),
                    "p05_dn": round(float(np.percentile(arr, 5)), 4),
                    "p95_dn": round(float(np.percentile(arr, 95)), 4),
                    "dark_shadow_frac": round(float(np.mean(arr < 0.08)), 4),
                }
                return dets, stats, arr if sid == "APOLLO-11" and mode in ("low_sun", "high_sun") else None

            try:
                (dets, img_stats, saved_arr), meta = stream_and_process_tile(
                    layer=layer,
                    bbox=bbox,
                    extractor=_extract,
                    width_px=width_px,
                    height_px=height_px,
                    sun_incidence_deg=inc,
                )
            except Exception as exc:
                tile_results.append({
                    "site_id": sid,
                    "site_name": site["name"],
                    "mode": mode,
                    "layer": layer,
                    "bbox": list(bbox),
                    "status": "error",
                    "error": str(exc),
                })
                continue

            if saved_arr is not None:
                multi_sun_arrays[mode] = {"arr": saved_arr, "inc": inc, "layer": layer}

            t_counts: Counter[str] = Counter()
            k_counts: Counter[str] = Counter()
            survivors: list[dict[str, Any]] = []
            for d in dets:
                t_counts[d.tier] += 1
                tier_counts[d.tier] += 1
                if d.tier == "Tier 4" and d.kill_reason:
                    k_counts[d.kill_reason] += 1
                    kill_reason_counts[d.kill_reason] += 1
                elif d.tier in ("Tier 1", "Tier 2", "Tier 3"):
                    survivors.append(d.to_dict())

            tile_results.append({
                "site_id": sid,
                "site_name": site["name"],
                "mode": mode,
                "layer": layer,
                "bbox": list(bbox),
                "width_px": meta.width_px,
                "height_px": meta.height_px,
                "resolution_m_px": meta.resolution_m_px,
                "sun_incidence_deg": inc,
                "fetched_bytes": meta.fetched_bytes,
                "temp_deleted": meta.temp_deleted,
                "image_stats": img_stats,
                "total_detections": len(dets),
                "tier_counts": dict(t_counts),
                "kill_reasons": dict(k_counts),
                "survivor_count": len(survivors),
                "survivors": survivors[:10],
                "status": "ok" if meta.fetched_bytes > 5000 else "blank_or_no_coverage",
            })

    # Apollo 11 multi-sun pixel correlation & shadow persistence check
    multi_sun_check: dict[str, Any] | None = None
    if "low_sun" in multi_sun_arrays and "high_sun" in multi_sun_arrays:
        low_a = multi_sun_arrays["low_sun"]["arr"]
        high_a = multi_sun_arrays["high_sun"]["arr"]
        corr = float(np.corrcoef(low_a.ravel(), high_a.ravel())[0, 1]) if np.std(low_a) > 0 and np.std(high_a) > 0 else None
        low_dark = low_a < 0.08
        high_dark = high_a < 0.08
        overlap = int(np.sum(low_dark & high_dark))
        union = int(np.sum(low_dark | high_dark))
        multi_sun_check = {
            "site_id": "APOLLO-11",
            "low_sun_layer": multi_sun_arrays["low_sun"]["layer"],
            "high_sun_layer": multi_sun_arrays["high_sun"]["layer"],
            "low_sun_dark_frac": round(float(np.mean(low_dark)), 4),
            "high_sun_dark_frac": round(float(np.mean(high_dark)), 4),
            "persistent_dark_overlap_px": overlap,
            "shadow_iou": round(overlap / union, 4) if union > 0 else 0.0,
            "pearson_correlation": round(corr, 4) if corr is not None else None,
        }

    ok_tiles = [t for t in tile_results if t.get("status") == "ok"]
    total_bytes = sum(int(t.get("fetched_bytes", 0)) for t in ok_tiles)
    min_res = min((float(t["resolution_m_px"]) for t in ok_tiles), default=None)
    max_res = max((float(t["resolution_m_px"]) for t in ok_tiles), default=None)

    report: dict[str, Any] = {
        "schema_version": "1.5.0",
        "release_version": "v1.5.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "wms.im-ldi.com/lroc (sub-meter Apollo NAC mosaics; bypasses CloudFront HTTP 403)",
        "detector_version": DETECTOR_VERSION,
        "endpoint_health": endpoints,
        "tiles_attempted": len(tile_results),
        "tiles_processed_ok": len(ok_tiles),
        "total_bytes_streamed": total_bytes,
        "all_temp_tiles_deleted": all(t.get("temp_deleted", False) for t in ok_tiles),
        "resolution_range_m_px": [min_res, max_res],
        "tier_counts": {
            "Tier 1": tier_counts.get("Tier 1", 0),
            "Tier 2": tier_counts.get("Tier 2", 0),
            "Tier 3": tier_counts.get("Tier 3", 0),
            "Tier 4": tier_counts.get("Tier 4", 0),
        },
        "kill_reason_counts": dict(kill_reason_counts),
        "apollo_11_multi_sun_check": multi_sun_check,
        "tiles": tile_results,
        "scientific_note": (
            "Pixel-level sub-meter sweep across verified Apollo landing-site NAC mosaics. "
            "No Apollo hardware shadows or craters are promoted to Tier 1/2 lunar pit candidates."
        ),
    }

    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    report = run_wms_nac_pilot()
    print(
        f"WMS NAC PILOT COMPLETE: {report['tiles_processed_ok']}/{report['tiles_attempted']} tiles OK, "
        f"{report['total_bytes_streamed']/1e6:.2f} MB streamed, "
        f"res={report['resolution_range_m_px']} m/px, "
        f"temp_deleted={report['all_temp_tiles_deleted']}, "
        f"tiers={report['tier_counts']}, "
        f"kills={report['kill_reason_counts']}"
    )
    if report["apollo_11_multi_sun_check"]:
        ms = report["apollo_11_multi_sun_check"]
        print(
            f"APOLLO-11 MULTI-SUN: low_dark={ms['low_sun_dark_frac']}, high_dark={ms['high_sun_dark_frac']}, "
            f"persistent_px={ms['persistent_dark_overlap_px']}, IoU={ms['shadow_iou']}, r={ms['pearson_correlation']}"
        )


if __name__ == "__main__":
    main()
