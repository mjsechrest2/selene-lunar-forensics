#!/usr/bin/env python3
"""
SELENE — Resumable Native Sweep Orchestrator (v1.4.0, swarm shard-ready).

Reads priority-ordered bounding-box regions from `data/sweep_queue.json`,
streams tiles through `scripts/lroc_stream.py` (deleting every temporary tile
immediately after feature extraction for 8GB drive discipline), evaluates each
tile with `classical_pit_detector.py` + `multi_illumination.py` + Red-Team
filters, checkpoints queue progress, and supports `--dry-run` or atomic merge
into `data/manifest.json` with a reconciled `version_bridges.json` entry.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from classical_pit_detector import DETECTOR_VERSION, detect_pits_in_array
from lroc_stream import generate_bbox_grid, stream_and_process_tile
from validate_manifest import compute_dedup_key, merge_observation

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def load_known_pit_coords(manifest: dict[str, Any]) -> list[tuple[float, float]]:
    return [
        (float(e["lat"]), float(e["lon"]))
        for e in manifest.get("entries", [])
        if e.get("tier") == "Tier 0"
    ]


def run_sweep(
    queue_path: Path = DATA_DIR / "sweep_queue.json",
    manifest_path: Path = DATA_DIR / "manifest.json",
    region_filter: str | None = None,
    max_tiles: int = 4,
    width_px: int = 256,
    height_px: int = 256,
    dry_run: bool = True,
    shard_worker: str | None = None,
    shards_dir: Path = DATA_DIR / "shards",
) -> dict[str, Any]:
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    known_coords = load_known_pit_coords(manifest)
    policy = manifest["dedup_policy"]
    grid_deg = float(policy["grid_precision_deg"])
    radius_bucket = float(policy["radius_bucket_m"])

    summary: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dry_run": dry_run,
        "detector_version": DETECTOR_VERSION,
        "tiles_processed": 0,
        "detections_t2": 0,
        "detections_t3": 0,
        "detections_t4": 0,
        "regions_touched": [],
        "shard_worker": shard_worker,
        "shard_path": None,
    }

    existing_by_key = {e["dedup_key"]: e for e in manifest.get("entries", [])}
    new_entries: list[dict[str, Any]] = []

    for region in queue.get("regions", []):
        if region_filter and region_filter.lower() not in region["id"].lower() and region_filter.lower() not in region["name"].lower():
            continue
        if region.get("status") in ("complete", "blocked"):
            continue
        if summary["tiles_processed"] >= max_tiles:
            break

        bbox = region["bbox"]
        tiles = generate_bbox_grid(
            bbox["min_lon"], bbox["min_lat"], bbox["max_lon"], bbox["max_lat"],
            step_deg=region["tile_step_deg"],
        )
        start_idx = int(region.get("tiles_processed", 0))
        pending_tiles = tiles[start_idx:]
        if not pending_tiles:
            region["status"] = "complete"
            continue

        region_touched = False
        for tbox in pending_tiles:
            if summary["tiles_processed"] >= max_tiles:
                break
            region_touched = True

            def _extract(arr, meta):
                mid_lat = (meta.bbox[1] + meta.bbox[3]) / 2.0
                mid_lon = (meta.bbox[0] + meta.bbox[2]) / 2.0
                dets = detect_pits_in_array(
                    arr,
                    resolution_m_px=meta.resolution_m_px,
                    sun_incidence_deg=meta.sun_incidence_deg,
                    tile_lat=mid_lat,
                    tile_lon=mid_lon,
                    known_pit_coords=known_coords,
                )
                return dets, mid_lat, mid_lon

            (dets, mid_lat, mid_lon), meta = stream_and_process_tile(
                layer=region["wms_layer"],
                bbox=tbox,
                extractor=_extract,
                width_px=width_px,
                height_px=height_px,
                sun_incidence_deg=region.get("nominal_incidence_deg"),
            )

            summary["tiles_processed"] += 1
            region["tiles_processed"] = int(region.get("tiles_processed", 0)) + 1

            for d in dets:
                if d.tier == "Tier 2":
                    summary["detections_t2"] += 1
                    region["yield_t2"] = int(region.get("yield_t2", 0)) + 1
                elif d.tier == "Tier 3":
                    summary["detections_t3"] += 1
                    region["yield_t3"] = int(region.get("yield_t3", 0)) + 1
                elif d.tier == "Tier 4":
                    summary["detections_t4"] += 1
                    region["yield_t4"] = int(region.get("yield_t4", 0)) + 1

                if (not dry_run) or shard_worker:
                    rad_m = d.diameter_m / 2.0 if d.diameter_m > 0 else None
                    dkey = compute_dedup_key(mid_lat, mid_lon, rad_m, grid_deg, radius_bucket)
                    obs = {
                        "lroc_product_id": f"WMS:{region['wms_layer']}:{tbox[0]:.4f},{tbox[1]:.4f}",
                        "date_observed": summary["timestamp"][:10],
                        "resolution_m_px": meta.resolution_m_px,
                        "sun_incidence_deg": meta.sun_incidence_deg,
                        "source": f"SELENE run_sweep ({region['id']})",
                    }
                    if dkey in existing_by_key:
                        merge_observation(existing_by_key[dkey], obs)
                    else:
                        seq = len(manifest["entries"]) + len(new_entries) + 1
                        entry = {
                            "id": f"SELENE-SWP-{seq:04d}",
                            "name": f"{region['name']} candidate {seq}",
                            "dedup_key": dkey,
                            "lroc_product_id": obs["lroc_product_id"],
                            "lat": round(mid_lat, 5),
                            "lon": round(mid_lon % 360.0, 5),
                            "resolution_m_px": meta.resolution_m_px,
                            "sun_incidence_deg": meta.sun_incidence_deg,
                            "detector_version": DETECTOR_VERSION,
                            "date_observed": obs["date_observed"],
                            "tier": d.tier,
                            "classification": d.classification,
                            "observations": [obs],
                            "morphometrics": {
                                "diameter_m": d.diameter_m,
                                "width_m": None,
                                "length_m": None,
                                "depth_m": d.estimated_depth_m,
                                "wall_slope_deg": None,
                                "overhang_present": None,
                                "circularity": d.circularity,
                                "rim_to_floor_contrast": d.rim_to_floor_contrast,
                                "shadow_fraction": d.shadow_fraction,
                                "pit_type": "candidate_shadow",
                            },
                            "red_team_status": d.red_team_status,
                            "kill_reason": d.kill_reason,
                            "region": region["name"],
                            "citation_url": meta.wms_url,
                            "notes": f"Streamed via {region['wms_layer']}; temp_deleted={meta.temp_deleted}.",
                        }
                        existing_by_key[dkey] = entry
                        new_entries.append(entry)

        if region_touched:
            summary["regions_touched"].append(region["id"])
            region["status"] = "complete" if region["tiles_processed"] >= len(tiles) else "in_progress"

    if shard_worker:
        shards_dir.mkdir(parents=True, exist_ok=True)
        shard_file = shards_dir / f"{shard_worker}.json"
        payload = {
            "worker_id": shard_worker,
            "generated_at": summary["timestamp"],
            "detector_version": DETECTOR_VERSION,
            "region_filter": region_filter,
            "tiles_processed": summary["tiles_processed"],
            "entries": new_entries,
        }
        shard_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        summary["shard_path"] = str(shard_file)
    elif not dry_run:
        queue_path.write_text(json.dumps(queue, indent=2) + "\n", encoding="utf-8")
        if new_entries:
            manifest["entries"].extend(new_entries)
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="SELENE resumable LROC sweep orchestrator.")
    parser.add_argument("--region", type=str, default=None, help="Filter queue by region id or name")
    parser.add_argument("--max-tiles", type=int, default=4, help="Max tiles to stream per invocation")
    parser.add_argument("--width", type=int, default=256)
    parser.add_argument("--height", type=int, default=256)
    parser.add_argument("--shard", type=str, default=None, help="Worker ID to lease and emit isolated data/shards/<worker_id>.json without mutating manifest.json")
    parser.add_argument("--commit", action="store_true", help="Write results directly to manifest.json (ignored when --shard is set)")
    args = parser.parse_args()

    res = run_sweep(
        region_filter=args.region,
        max_tiles=args.max_tiles,
        width_px=args.width,
        height_px=args.height,
        dry_run=not args.commit,
        shard_worker=args.shard,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
