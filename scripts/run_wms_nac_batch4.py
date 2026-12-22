#!/usr/bin/env python3
"""
SELENE — Live Sub-Meter WMS NAC Mosaic Sweep Batch 4 (v1.5.0).

Sweeps non-overlapping outer rings (0.018° and 0.036° N/S/E/W offsets) across
Apollo 16 (Descartes Highlands) and Apollo 17 (Taurus-Littrow Valley) at ~0.95 m/px,
deleting every temporary tile immediately after processing (8GB discipline).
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
    return fetch_bytes_with_retry(url, timeout_s=25.0, max_retries=2, backoff_base_s=1.5)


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


def run_batch4(output_path: Path = DATA_DIR / "wms_nac_batch4_report.json") -> dict[str, Any]:
    known_coords = _load_known_coords()
    sites_by_id = {s["id"]: s for s in APOLLO_NAC_WMS_SITES}

    offsets = [
        ("N-018", 0.018, 0.0), ("S-018", -0.018, 0.0), ("E-018", 0.0, 0.018), ("W-018", 0.0, -0.018),
        ("N-036", 0.036, 0.0), ("S-036", -0.036, 0.0), ("E-036", 0.0, 0.036), ("W-036", 0.0, -0.036),
    ]

    tiles: list[dict[str, Any]] = []
    tier_totals: Counter[str] = Counter()
    kill_totals: Counter[str] = Counter()
    raw_survivors: list[dict[str, Any]] = []

    for sid in ("APOLLO-16", "APOLLO-17"):
        s = sites_by_id[sid]
        layer = s["layers"]["high_res"]
        inc = s["nominal_incidence_deg"]["high_res"]
        for label, dlat, dlon in offsets:
            clat = round(float(s["lat"]) + dlat, 6)
            clon = round(float(s["lon"]) + dlon, 6)
            bbox = _box(clat, clon, half_deg=0.008)
            try:
                (dets, dark_frac), meta = stream_and_process_tile(
                    layer=layer,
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
                    sun_incidence_deg=inc,
                    fetcher=_fetcher,
                )
            except Exception as exc:
                tiles.append({"site_id": sid, "offset": label, "bbox": list(bbox), "status": "error", "error": str(exc)[:180]})
                continue

            tc = Counter(d.tier for d in dets)
            surv = []
            for d in dets:
                tier_totals[d.tier] += 1
                if d.tier == "Tier 4" and d.kill_reason:
                    kill_totals[d.kill_reason] += 1
                elif d.tier in ("Tier 1", "Tier 2", "Tier 3"):
                    surv.append(d.to_dict())
                    raw_survivors.append({"site_id": sid, "offset": label, "bbox": list(bbox), **d.to_dict()})

            tiles.append({
                "site_id": sid,
                "offset": label,
                "bbox": list(bbox),
                "resolution_m_px": meta.resolution_m_px,
                "fetched_bytes": meta.fetched_bytes,
                "temp_deleted": meta.temp_deleted,
                "dark_frac": dark_frac,
                "total_detections": len(dets),
                "tier_counts": dict(tc),
                "survivor_count": len(surv),
                "status": "ok" if meta.fetched_bytes > 5000 else "blank_or_no_coverage",
            })

    ok_tiles = [t for t in tiles if t.get("status") == "ok"]
    total_bytes = sum(int(t.get("fetched_bytes", 0)) for t in ok_tiles)
    report: dict[str, Any] = {
        "schema_version": "1.5.0",
        "release_version": "v1.5.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "detector_version": DETECTOR_VERSION,
        "batch": "WMS-NAC-BATCH-4",
        "tiles_attempted": len(tiles),
        "tiles_ok": len(ok_tiles),
        "bytes_streamed": total_bytes,
        "all_temp_tiles_deleted": all(t.get("temp_deleted", False) for t in ok_tiles),
        "tier_counts": {k: tier_totals.get(k, 0) for k in ("Tier 1", "Tier 2", "Tier 3", "Tier 4")},
        "kill_reasons": dict(kill_totals),
        "raw_survivors_pending_multi_sun": raw_survivors,
        "tiles": tiles,
    }
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_batch4()
    print(
        f"BATCH 4 COMPLETE: {rep['tiles_ok']}/{rep['tiles_attempted']} tiles OK, "
        f"{rep['bytes_streamed']/1e6:.2f} MB streamed, "
        f"temp_deleted={rep['all_temp_tiles_deleted']}, "
        f"tiers={rep['tier_counts']}, "
        f"raw_survivors={len(rep['raw_survivors_pending_multi_sun'])}"
    )
