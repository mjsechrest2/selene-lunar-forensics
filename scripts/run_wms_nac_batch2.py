#!/usr/bin/env python3
"""
SELENE — Live Sub-Meter WMS NAC Mosaic Sweep Batch 2 (v1.5.0).

1. Retries the two timed-out Batch 1 `low_sun` tiles (`APOLLO-11`, `APOLLO-15`)
   and computes exact pixel-level multi-sun correlation (`low_sun` vs `high_sun`).
2. Expands outward across a wider non-overlapping offset ring around Apollo 11,
   12, 14, and 15 `high_resolution` NAC mosaics (16 tiles total at ~0.95 m/px),
   cross-checking every raw Tier 2/3 shadow alert against `high_sun` to kill
   low-angle topographic/crater false positives immediately.
3. Deletes every temporary tile immediately after processing (8GB discipline).
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from classical_pit_detector import DETECTOR_VERSION, detect_pits_in_array
from lroc_stream import APOLLO_NAC_WMS_SITES, fetch_bytes_with_retry, stream_and_process_tile

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def _fetcher(url: str) -> bytes:
    return fetch_bytes_with_retry(url, timeout_s=35.0, max_retries=3, backoff_base_s=2.0)


def _load_known_coords() -> list[tuple[float, float]]:
    m = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
    return [(float(e["lat"]), float(e["lon"])) for e in m.get("entries", []) if e.get("tier") == "Tier 0"]


def _box(center_lat: float, center_lon: float, half_deg: float = 0.008) -> tuple[float, float, float, float]:
    return (
        round(center_lon - half_deg, 6),
        round(center_lat - half_deg, 6),
        round(center_lon + half_deg, 6),
        round(center_lat + half_deg, 6),
    )


def run_batch2(output_path: Path = DATA_DIR / "wms_nac_batch2_report.json") -> dict[str, Any]:
    known_coords = _load_known_coords()
    sites_by_id = {s["id"]: s for s in APOLLO_NAC_WMS_SITES}

    # 1. Retry timed-out low_sun tiles + multi-sun correlation against high_sun
    multi_sun_results: list[dict[str, Any]] = []
    for sid in ("APOLLO-11", "APOLLO-15"):
        s = sites_by_id[sid]
        bbox = _box(float(s["lat"]), float(s["lon"]), half_deg=0.008)
        entry: dict[str, Any] = {"site_id": sid, "bbox": list(bbox)}
        pair: dict[str, np.ndarray] = {}
        for mode in ("low_sun", "high_sun"):
            layer = s["layers"][mode]
            inc = s["nominal_incidence_deg"][mode]
            try:
                (dets, arr), meta = stream_and_process_tile(
                    layer=layer,
                    bbox=bbox,
                    extractor=lambda a, m: (
                        detect_pits_in_array(
                            a,
                            resolution_m_px=m.resolution_m_px,
                            sun_incidence_deg=m.sun_incidence_deg,
                            tile_lat=float(s["lat"]),
                            tile_lon=float(s["lon"]),
                            known_pit_coords=known_coords,
                        ),
                        a,
                    ),
                    width_px=512,
                    height_px=512,
                    sun_incidence_deg=inc,
                    fetcher=_fetcher,
                )
                pair[mode] = arr
                tc = Counter(d.tier for d in dets)
                entry[mode] = {
                    "status": "ok",
                    "bytes": meta.fetched_bytes,
                    "resolution_m_px": meta.resolution_m_px,
                    "temp_deleted": meta.temp_deleted,
                    "dark_frac": round(float(np.mean(arr < 0.08)), 4),
                    "total_detections": len(dets),
                    "tier_counts": dict(tc),
                }
            except Exception as exc:
                entry[mode] = {"status": "error", "error": str(exc)[:180]}
        if "low_sun" in pair and "high_sun" in pair:
            lo, hi = pair["low_sun"], pair["high_sun"]
            lo_d, hi_d = lo < 0.08, hi < 0.08
            overlap = int(np.sum(lo_d & hi_d))
            union = int(np.sum(lo_d | hi_d))
            corr = float(np.corrcoef(lo.ravel(), hi.ravel())[0, 1]) if np.std(lo) > 0 and np.std(hi) > 0 else None
            entry["multi_sun_comparison"] = {
                "persistent_dark_overlap_px": overlap,
                "shadow_iou": round(overlap / union, 4) if union > 0 else 0.0,
                "pearson_r": round(corr, 4) if corr is not None else None,
            }
        multi_sun_results.append(entry)

    # 2. Outer non-overlapping 0.018° offset ring (N, S, E, W) around Apollo 11, 12, 14, 15
    offsets = [("N", 0.018, 0.0), ("S", -0.018, 0.0), ("E", 0.0, 0.018), ("W", 0.0, -0.018)]
    outer_tiles: list[dict[str, Any]] = []
    tier_totals: Counter[str] = Counter()
    kill_totals: Counter[str] = Counter()
    multi_sun_survivors: list[dict[str, Any]] = []

    for sid in ("APOLLO-11", "APOLLO-12", "APOLLO-14", "APOLLO-15"):
        s = sites_by_id[sid]
        hi_layer = s["layers"]["high_res"]
        hi_inc = s["nominal_incidence_deg"]["high_res"]
        hs_layer = s["layers"]["high_sun"]
        hs_inc = s["nominal_incidence_deg"]["high_sun"]

        for label, dlat, dlon in offsets:
            clat = round(float(s["lat"]) + dlat, 6)
            clon = round(float(s["lon"]) + dlon, 6)
            bbox = _box(clat, clon, half_deg=0.008)
            try:
                (dets, dark_frac), meta = stream_and_process_tile(
                    layer=hi_layer,
                    bbox=bbox,
                    extractor=lambda a, m: (
                        detect_pits_in_array(
                            a,
                            resolution_m_px=m.resolution_m_px,
                            sun_incidence_deg=m.sun_incidence_deg,
                            tile_lat=clat,
                            tile_lon=clon,
                            known_pit_coords=known_coords,
                        ),
                        round(float(np.mean(a < 0.08)), 4),
                    ),
                    width_px=512,
                    height_px=512,
                    sun_incidence_deg=hi_inc,
                    fetcher=_fetcher,
                )
            except Exception as exc:
                outer_tiles.append({"site_id": sid, "offset": label, "bbox": list(bbox), "status": "error", "error": str(exc)[:180]})
                continue

            tc = Counter(d.tier for d in dets)
            raw_alerts = [d for d in dets if d.tier in ("Tier 1", "Tier 2", "Tier 3")]
            for d in dets:
                tier_totals[d.tier] += 1
                if d.tier == "Tier 4" and d.kill_reason:
                    kill_totals[d.kill_reason] += 1

            high_sun_check: dict[str, Any] | None = None
            if raw_alerts and meta.fetched_bytes > 5000:
                try:
                    (hs_dets, hs_dark), _ = stream_and_process_tile(
                        layer=hs_layer,
                        bbox=bbox,
                        extractor=lambda a, m: (
                            detect_pits_in_array(
                                a,
                                resolution_m_px=m.resolution_m_px,
                                sun_incidence_deg=m.sun_incidence_deg,
                                tile_lat=clat,
                                tile_lon=clon,
                                known_pit_coords=known_coords,
                            ),
                            round(float(np.mean(a < 0.08)), 4),
                        ),
                        width_px=512,
                        height_px=512,
                        sun_incidence_deg=hs_inc,
                        fetcher=_fetcher,
                    )
                    hs_alerts = [d for d in hs_dets if d.tier in ("Tier 1", "Tier 2", "Tier 3")]
                    high_sun_check = {
                        "high_sun_dark_frac": hs_dark,
                        "high_sun_raw_alerts": len(hs_alerts),
                        "high_sun_tier4_kills": sum(1 for d in hs_dets if d.tier == "Tier 4"),
                        "cleared_by_high_sun": len(hs_alerts) == 0,
                    }
                    if hs_alerts:
                        multi_sun_survivors.append({
                            "site_id": sid,
                            "offset": label,
                            "bbox": list(bbox),
                            "high_res_alerts": [d.to_dict() for d in raw_alerts[:5]],
                            "high_sun_alerts": [d.to_dict() for d in hs_alerts[:5]],
                        })
                except Exception as exc:
                    high_sun_check = {"status": "error", "error": str(exc)[:180]}

            outer_tiles.append({
                "site_id": sid,
                "offset": label,
                "bbox": list(bbox),
                "resolution_m_px": meta.resolution_m_px,
                "fetched_bytes": meta.fetched_bytes,
                "temp_deleted": meta.temp_deleted,
                "dark_frac": dark_frac,
                "total_detections": len(dets),
                "tier_counts": dict(tc),
                "high_sun_cross_check": high_sun_check,
                "status": "ok" if meta.fetched_bytes > 5000 else "blank_or_no_coverage",
            })

    ok_outer = [t for t in outer_tiles if t.get("status") == "ok"]
    total_bytes = sum(int(t.get("fetched_bytes", 0)) for t in ok_outer)
    report: dict[str, Any] = {
        "schema_version": "1.5.0",
        "release_version": "v1.5.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "detector_version": DETECTOR_VERSION,
        "batch": "WMS-NAC-BATCH-2",
        "multi_sun_retries": multi_sun_results,
        "outer_tiles_attempted": len(outer_tiles),
        "outer_tiles_ok": len(ok_outer),
        "outer_bytes_streamed": total_bytes,
        "all_temp_tiles_deleted": all(t.get("temp_deleted", False) for t in ok_outer),
        "outer_tier_counts": {k: tier_totals.get(k, 0) for k in ("Tier 1", "Tier 2", "Tier 3", "Tier 4")},
        "outer_kill_reasons": dict(kill_totals),
        "multi_sun_survivor_tiles": multi_sun_survivors,
        "outer_tiles": outer_tiles,
    }
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_batch2()
    print(
        f"BATCH 2 COMPLETE: {rep['outer_tiles_ok']}/{rep['outer_tiles_attempted']} outer tiles OK, "
        f"{rep['outer_bytes_streamed']/1e6:.2f} MB streamed, "
        f"temp_deleted={rep['all_temp_tiles_deleted']}, "
        f"tiers={rep['outer_tier_counts']}, "
        f"multi_sun_survivor_tiles={len(rep['multi_sun_survivor_tiles'])}"
    )
    for ms in rep["multi_sun_retries"]:
        print("RETRY:", ms["site_id"], "low=", ms.get("low_sun", {}).get("status"), "high=", ms.get("high_sun", {}).get("status"), "cmp=", ms.get("multi_sun_comparison"))
