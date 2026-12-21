#!/usr/bin/env python3
"""
SELENE — Swarm Sharding & Atomic Merge Engine (v1.4.0).

Allows parallel swarm workers to write isolated `data/shards/<worker_id>.json`
files without mutating `data/manifest.json` directly. Merges shards atomically
with strict scientific governance:
  - Deduplicates via fixed-grid rounded (lat, lon) + feature radius (0.0002 deg / 10 m)
    merging `observations[]` cleanly into one canonical entry.
  - Tier 0 (Known Catalog — Lunar Pit Atlas) is immutable: never overwritten or downgraded.
  - Tier 3 ("unexplained feature pending review") is quarantined: never auto-promoted
    or auto-deleted by incoming shard records.
  - Tier 4 (Artifact / Rejected) requires an explicit non-empty `kill_reason`.
  - Single-image hits stay Tier 2 until multi-illumination geometry agrees
    (>=2 distinct daylight incidence angles >=5 deg apart -> Tier 1).
  - Reconciles exact delta rows in `data/version_bridges.json` and validates the
    merged manifest via `validate_manifest` before atomic write.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from multi_illumination import evaluate_multi_illumination
from validate_manifest import (
    compute_counts,
    compute_dedup_key,
    merge_observation,
    validate_manifest,
    validate_version_bridges,
)

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SHARDS_DIR = DATA_DIR / "shards"

ALLOWED_TIERS = ("Tier 0", "Tier 1", "Tier 2", "Tier 3", "Tier 4")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _enforce_single_entry_rules(entry: dict[str, Any], worker_id: str) -> dict[str, Any]:
    out = copy.deepcopy(entry)
    tier = out.get("tier")
    if tier not in ALLOWED_TIERS:
        raise ValueError(f"Shard {worker_id}: invalid tier {tier!r} on entry {out.get('id')}")

    # Tier 4 MUST carry explicit non-empty kill_reason
    if tier == "Tier 4":
        kr = out.get("kill_reason")
        if not kr and isinstance(out.get("red_team_status"), dict):
            kr = out["red_team_status"].get("kill_reason")
        kr_str = (kr or "").strip() if isinstance(kr, str) else ""
        if not kr_str:
            raise ValueError(f"Shard {worker_id}: Tier 4 entry {out.get('id')} missing kill_reason")
        out["kill_reason"] = kr_str
        out["red_team_status"] = "rejected"

    # Tier 3 strict label hygiene
    if tier == "Tier 3":
        cls_val = (out.get("classification") or "").lower()
        if "unexplained feature pending review" not in cls_val:
            out["classification"] = "unexplained feature pending review"

    # Single-image Tier 1 guard: cap at Tier 2 unless multi-illumination passes
    if tier == "Tier 1":
        obs_list = out.get("observations") or []
        verdict = evaluate_multi_illumination(obs_list)
        if not verdict.promoted_to_tier1:
            out["tier"] = "Tier 2"
            note = (
                "Capped at Tier 2 by swarm_merge: requires >=2 distinct daylight "
                "incidence angles >=5 deg apart."
            )
            existing_notes = out.get("notes") or ""
            if note not in existing_notes:
                out["notes"] = (existing_notes + " " + note).strip()

    return out


def merge_shards_into_manifest(
    manifest: dict[str, Any],
    shards: list[dict[str, Any]],
    bridges: dict[str, Any] | None = None,
    next_version: str | None = None,
    note: str = "Swarm shard merge",
    validate: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """Pure in-memory merge returning (merged_manifest, updated_bridges, report)."""
    merged = copy.deepcopy(manifest)
    entries: list[dict[str, Any]] = merged.setdefault("entries", [])
    policy = merged["dedup_policy"]
    grid_deg = float(policy["grid_precision_deg"])
    radius_bucket = float(policy["radius_bucket_m"])

    before_counts = compute_counts(entries)
    by_key: dict[str, dict[str, Any]] = {e["dedup_key"]: e for e in entries}

    report: dict[str, Any] = {
        "shards_processed": len(shards),
        "records_seen": 0,
        "new_entries_added": 0,
        "observations_merged": 0,
        "tier0_immutable_protected": 0,
        "tier3_quarantine_protected": 0,
        "tier1_capped_to_tier2": 0,
        "tier1_promoted_multi_illum": 0,
        "tier4_kills_added": 0,
    }

    for shard in shards:
        worker_id = shard.get("worker_id", "unknown_worker")
        shard_entries = shard.get("entries", [])
        if not isinstance(shard_entries, list):
            raise ValueError(f"Shard {worker_id}: 'entries' must be a list")

        for raw in shard_entries:
            report["records_seen"] += 1
            requested_tier = raw.get("tier")
            rec = _enforce_single_entry_rules(raw, worker_id)
            if requested_tier == "Tier 1" and rec["tier"] == "Tier 2":
                report["tier1_capped_to_tier2"] += 1

            morph = rec.get("morphometrics") or {}
            diam = morph.get("diameter_m")
            rad_m = float(diam) / 2.0 if isinstance(diam, (int, float)) and diam > 0 else None
            dkey = rec.get("dedup_key") or compute_dedup_key(
                float(rec["lat"]), float(rec["lon"]), rad_m, grid_deg, radius_bucket
            )
            rec["dedup_key"] = dkey

            incoming_obs = rec.get("observations") or []
            if not incoming_obs:
                incoming_obs = [{
                    "lroc_product_id": rec["lroc_product_id"],
                    "date_observed": rec["date_observed"],
                    "resolution_m_px": rec["resolution_m_px"],
                    "sun_incidence_deg": rec["sun_incidence_deg"],
                    "source": f"SELENE shard ({worker_id})",
                }]
                rec["observations"] = incoming_obs

            if dkey in by_key:
                existing = by_key[dkey]
                existing_tier = existing["tier"]

                # Merge observations cleanly without duplicating identical product IDs
                before_obs_n = len(existing.get("observations", []))
                for obs in incoming_obs:
                    merge_observation(existing, obs)
                after_obs_n = len(existing.get("observations", []))
                report["observations_merged"] += max(0, after_obs_n - before_obs_n)

                # Tier 0 immutability rule
                if existing_tier == "Tier 0":
                    if rec["tier"] != "Tier 0":
                        report["tier0_immutable_protected"] += 1
                    continue

                # Tier 3 quarantine rule: never auto-promote or auto-delete
                if existing_tier == "Tier 3":
                    if rec["tier"] != "Tier 3":
                        report["tier3_quarantine_protected"] += 1
                    continue

                # Tier 2 -> Tier 1 promotion ONLY via multi-illumination agreement
                if existing_tier == "Tier 2" and rec["tier"] in ("Tier 1", "Tier 2"):
                    verdict = evaluate_multi_illumination(existing.get("observations", []))
                    if verdict.promoted_to_tier1:
                        existing["tier"] = "Tier 1"
                        report["tier1_promoted_multi_illum"] += 1
                    continue

                # Tier 2 -> Tier 4 only when explicit kill_reason provided
                if existing_tier == "Tier 2" and rec["tier"] == "Tier 4":
                    existing["tier"] = "Tier 4"
                    existing["red_team_status"] = "rejected"
                    existing["kill_reason"] = rec["kill_reason"]
                    report["tier4_kills_added"] += 1
                    continue
            else:
                if rec["tier"] == "Tier 0":
                    raise ValueError(
                        f"Shard {worker_id}: cannot introduce new Tier 0 entry {rec.get('id')} "
                        "via swarm merge (Tier 0 is reserved for verified catalog imports)."
                    )
                entries.append(rec)
                by_key[dkey] = rec
                report["new_entries_added"] += 1
                if rec["tier"] == "Tier 4":
                    report["tier4_kills_added"] += 1

    after_counts = compute_counts(entries)
    deltas = {t: after_counts[t] - before_counts[t] for t in ALLOWED_TIERS}
    report["before_counts"] = before_counts
    report["after_counts"] = after_counts
    report["deltas"] = deltas

    prev_version = merged.get("release_version", "v0.0.0")
    target_version = next_version or prev_version
    merged["release_version"] = target_version
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    merged["updated_at"] = now_iso

    if validate:
        errors = validate_manifest(merged)
        if errors:
            raise ValueError(f"Merged manifest failed validation: {errors[:5]}")

    updated_bridges = None
    if bridges is not None:
        updated_bridges = copy.deepcopy(bridges)
        if next_version and next_version != prev_version:
            updated_bridges.setdefault("bridges", []).append({
                "version": target_version,
                "date": now_iso[:10],
                "summary": note,
                "deltas": deltas,
                "totals_after": {
                    "Tier 0": after_counts["Tier 0"],
                    "Tier 1": after_counts["Tier 1"],
                    "Tier 2": after_counts["Tier 2"],
                    "Tier 3": after_counts["Tier 3"],
                    "Tier 4": after_counts["Tier 4"],
                    "total": after_counts["total"],
                },
                "notes": (
                    f"Merged {len(shards)} swarm shard(s): "
                    f"{report['new_entries_added']} new entries, "
                    f"{report['observations_merged']} observations merged."
                ),
            })
            updated_bridges["release_version"] = target_version
            b_errors = validate_version_bridges(updated_bridges, after_counts)
            if b_errors:
                raise ValueError(f"Updated version_bridges failed validation: {b_errors[:5]}")

    return merged, updated_bridges, report


def load_shards(shards_dir: Path) -> list[dict[str, Any]]:
    if not shards_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(shards_dir.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload.setdefault("worker_id", path.stem)
        out.append(payload)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="SELENE atomic swarm shard merger")
    parser.add_argument("--shards-dir", type=Path, default=SHARDS_DIR)
    parser.add_argument("--manifest", type=Path, default=DATA_DIR / "manifest.json")
    parser.add_argument("--bridges", type=Path, default=DATA_DIR / "version_bridges.json")
    parser.add_argument("--next-version", type=str, default=None, help="e.g. v1.4.1")
    parser.add_argument("--note", type=str, default="Swarm shard merge")
    parser.add_argument("--apply", action="store_true", help="Write merged manifest and bridges atomically")
    args = parser.parse_args()

    shards = load_shards(args.shards_dir)
    if not shards:
        print(f"No shard JSON files found in {args.shards_dir}; nothing to merge.")
        return 0

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    bridges = json.loads(args.bridges.read_text(encoding="utf-8")) if args.bridges.exists() else None

    merged, updated_bridges, report = merge_shards_into_manifest(
        manifest=manifest,
        shards=shards,
        bridges=bridges,
        next_version=args.next_version,
        note=args.note,
    )
    print(json.dumps(report, indent=2))

    if args.apply:
        _atomic_write_json(args.manifest, merged)
        if updated_bridges is not None and args.next_version:
            _atomic_write_json(args.bridges, updated_bridges)
        print(f"Applied atomic merge to {args.manifest}.")
    else:
        print("Dry-run complete (pass --apply to write atomically).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
