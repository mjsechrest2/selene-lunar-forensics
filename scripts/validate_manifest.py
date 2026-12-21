#!/usr/bin/env python3
"""
SELENE — Manifest Validator, Audit Script & Portal Data Builder.

Single source of truth enforcer:
- Validates required fields, types, coordinate bounds, tier invariants, and dedup keys.
- Enforces strict terminology rules ("candidates", never "discoveries"; Tier 3 strictly
  "unexplained feature pending review").
- Reconciles version_bridges.json delta arithmetic against manifest.json counts.
- Generates docs/data/*.json (including stats.json) directly from data/ so zero hardcoded
  counts exist anywhere on the portal.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DOCS_DATA_DIR = ROOT / "docs" / "data"

VALID_TIERS = ("Tier 0", "Tier 1", "Tier 2", "Tier 3", "Tier 4")
TIER_TO_CLASSIFICATION = {
    "Tier 0": "known_catalog",
    "Tier 1": "confirmed_skylight",
    "Tier 2": "candidate_pit",
    "Tier 3": "unexplained feature pending review",
    "Tier 4": "artifact_rejected",
}
VALID_RED_TEAM = {
    "known_reference",
    "multi_illumination_confirmed",
    "pending_multi_illumination",
    "quarantined_review",
    "killed",
}
REQUIRED_ENTRY_FIELDS = (
    "id",
    "name",
    "dedup_key",
    "lroc_product_id",
    "lat",
    "lon",
    "resolution_m_px",
    "sun_incidence_deg",
    "detector_version",
    "date_observed",
    "tier",
    "classification",
    "observations",
    "morphometrics",
    "red_team_status",
    "kill_reason",
)
FORBIDDEN_DISCOVERY_RE = re.compile(r"\bdiscover(?:y|ies|ed)\b", re.IGNORECASE)


def compute_dedup_key(
    lat: float,
    lon: float,
    radius_m: float | None,
    grid_deg: float = 0.005,
    radius_bucket_m: float = 50.0,
) -> str:
    """Compute fixed-grid rounded (lat, lon) + feature radius bucket key."""
    # Normalize longitude to [0, 360) for consistent grid hashing
    norm_lon = lon % 360.0
    g_lat = round(round(lat / grid_deg) * grid_deg, 4)
    g_lon = round(round(norm_lon / grid_deg) * grid_deg, 4)
    r_val = 0.0 if radius_m is None else float(radius_m)
    r_bucket = int(round(r_val / radius_bucket_m) * radius_bucket_m)
    return f"g{g_lat:+.4f}_{g_lon:.4f}_r{r_bucket}m"


def merge_observation(entry: dict[str, Any], obs: dict[str, Any]) -> bool:
    """Merge an overlapping observation into an existing entry without duplicating."""
    existing_ids = {o.get("lroc_product_id") for o in entry.get("observations", [])}
    pid = obs.get("lroc_product_id")
    if pid in existing_ids:
        return False
    entry.setdefault("observations", []).append(obs)
    return True


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    """Return a list of validation error strings (empty if valid)."""
    errors: list[str] = []

    for top_key in (
        "schema_version",
        "release_version",
        "generated_at",
        "coordinate_frame",
        "dedup_policy",
        "entries",
    ):
        if top_key not in manifest:
            errors.append(f"Missing top-level field: {top_key}")

    policy = manifest.get("dedup_policy", {})
    grid_deg = float(policy.get("grid_precision_deg", 0.005))
    radius_bucket_m = float(policy.get("radius_bucket_m", 50.0))

    entries = manifest.get("entries", [])
    if not isinstance(entries, list):
        return errors + ["manifest.entries must be a list"]

    seen_ids: set[str] = set()
    seen_dedup: set[str] = set()

    for idx, entry in enumerate(entries):
        prefix = f"entries[{idx}] ({entry.get('id', 'NO_ID')})"
        for field in REQUIRED_ENTRY_FIELDS:
            if field not in entry:
                errors.append(f"{prefix}: missing required field '{field}'")

        eid = entry.get("id")
        if eid in seen_ids:
            errors.append(f"{prefix}: duplicate id '{eid}'")
        elif eid:
            seen_ids.add(eid)

        dkey = entry.get("dedup_key")
        if dkey in seen_dedup:
            errors.append(f"{prefix}: duplicate dedup_key '{dkey}' (merge into observations[])")
        elif dkey:
            seen_dedup.add(dkey)

        lat = entry.get("lat")
        lon = entry.get("lon")
        if not isinstance(lat, (int, float)) or math.isnan(lat) or not (-90.0 <= lat <= 90.0):
            errors.append(f"{prefix}: invalid lat {lat}")
        if not isinstance(lon, (int, float)) or math.isnan(lon) or not (-180.0 <= lon <= 360.0):
            errors.append(f"{prefix}: invalid lon {lon}")

        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            morph = entry.get("morphometrics") or {}
            diam = morph.get("diameter_m")
            radius_m = diam / 2.0 if isinstance(diam, (int, float)) else None
            expected_key = compute_dedup_key(lat, lon, radius_m, grid_deg, radius_bucket_m)
            if dkey and dkey != expected_key:
                errors.append(f"{prefix}: dedup_key '{dkey}' != expected '{expected_key}'")

        tier = entry.get("tier")
        if tier not in VALID_TIERS:
            errors.append(f"{prefix}: invalid tier '{tier}'")
        else:
            expected_cls = TIER_TO_CLASSIFICATION[tier]
            if entry.get("classification") != expected_cls:
                errors.append(
                    f"{prefix}: tier '{tier}' requires classification '{expected_cls}', "
                    f"got '{entry.get('classification')}'"
                )

        if entry.get("red_team_status") not in VALID_RED_TEAM:
            errors.append(f"{prefix}: invalid red_team_status '{entry.get('red_team_status')}'")

        if tier == "Tier 4" and not (entry.get("kill_reason") or "").strip():
            errors.append(f"{prefix}: Tier 4 entries must include a non-empty kill_reason")
        if tier != "Tier 4" and entry.get("kill_reason"):
            errors.append(f"{prefix}: non-Tier-4 entry should have null kill_reason")

        if tier == "Tier 1":
            obs_list = entry.get("observations") or []
            distinct_inc = {
                round(o["sun_incidence_deg"], 1)
                for o in obs_list
                if isinstance(o.get("sun_incidence_deg"), (int, float))
            }
            if len(distinct_inc) < 2:
                errors.append(
                    f"{prefix}: Tier 1 requires >=2 observations at distinct sun incidence angles"
                )

        obs_list = entry.get("observations")
        if not isinstance(obs_list, list) or len(obs_list) == 0:
            errors.append(f"{prefix}: observations[] must be a non-empty list")

        # Strict terminology check on unconfirmed entries
        if tier in ("Tier 2", "Tier 3"):
            for text_field in ("name", "notes"):
                val = entry.get(text_field) or ""
                if FORBIDDEN_DISCOVERY_RE.search(val):
                    errors.append(
                        f"{prefix}: forbidden term matching 'discovery' in {text_field}: {val!r}"
                    )

    return errors


def compute_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    counts = {tier: 0 for tier in VALID_TIERS}
    for entry in entries:
        t = entry.get("tier")
        if t in counts:
            counts[t] += 1
    counts["total"] = len(entries)
    counts["total_observations"] = sum(len(e.get("observations", [])) for e in entries)
    return counts


def validate_version_bridges(
    bridges_data: dict[str, Any], manifest_counts: dict[str, int]
) -> list[str]:
    errors: list[str] = []
    bridges = bridges_data.get("bridges", [])
    if not bridges:
        return ["version_bridges.json contains no release bridges"]

    running = {tier: 0 for tier in VALID_TIERS}
    for b in bridges:
        ver = b.get("version", "UNKNOWN")
        deltas = b.get("deltas", {})
        reported = b.get("totals_after", {})
        for tier in VALID_TIERS:
            running[tier] += int(deltas.get(tier, 0))
            if running[tier] != int(reported.get(tier, -9999)):
                errors.append(
                    f"Bridge {ver}: {tier} running sum {running[tier]} != reported {reported.get(tier)}"
                )
        expected_total = sum(running.values())
        if expected_total != int(reported.get("total", -9999)):
            errors.append(
                f"Bridge {ver}: total running sum {expected_total} != reported {reported.get('total')}"
            )

    for tier in VALID_TIERS:
        if running[tier] != manifest_counts[tier]:
            errors.append(
                f"Latest bridge {tier} ({running[tier]}) != manifest.json ({manifest_counts[tier]})"
            )
    if sum(running.values()) != manifest_counts["total"]:
        errors.append(
            f"Latest bridge total ({sum(running.values())}) != manifest.json ({manifest_counts['total']})"
        )
    return errors


def build_portal_data(emit_docs: bool = True) -> dict[str, Any]:
    manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
    hardware = json.loads((DATA_DIR / "human_hardware_catalog.json").read_text(encoding="utf-8"))
    bridges = json.loads((DATA_DIR / "version_bridges.json").read_text(encoding="utf-8"))
    blind = json.loads((DATA_DIR / "blind_control_report.json").read_text(encoding="utf-8"))

    errors = validate_manifest(manifest)
    counts = compute_counts(manifest.get("entries", []))
    errors.extend(validate_version_bridges(bridges, counts))

    if errors:
        print("VALIDATION FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        sys.exit(1)

    stats = {
        "release_version": manifest["release_version"],
        "schema_version": manifest["schema_version"],
        "generated_at": manifest["generated_at"],
        "coordinate_frame": manifest["coordinate_frame"],
        "tier_counts": {tier: counts[tier] for tier in VALID_TIERS},
        "total_manifest_entries": counts["total"],
        "total_observations": counts["total_observations"],
        "human_hardware_count": len(hardware.get("sites", [])),
        "lpa_published_total": manifest.get("reference_catalog_notes", {}).get(
            "lpa_total_published"
        ),
        "lpa_loaded_anchors": counts["Tier 0"],
        "blind_control_status": blind.get("status"),
        "essa_checkpoint_status": blind.get("essa_status", {}).get("checkpoint_status"),
    }

    if emit_docs:
        DOCS_DATA_DIR.mkdir(parents=True, exist_ok=True)
        for fname in (
            "manifest.json",
            "human_hardware_catalog.json",
            "version_bridges.json",
            "blind_control_report.json",
        ):
            shutil.copyfile(DATA_DIR / fname, DOCS_DATA_DIR / fname)
        (DOCS_DATA_DIR / "stats.json").write_text(
            json.dumps(stats, indent=2) + "\n", encoding="utf-8"
        )

    print(
        f"SELENE AUDIT PASS ({manifest['release_version']}): "
        f"{counts['total']} manifest entries "
        f"(T0={counts['Tier 0']}, T1={counts['Tier 1']}, T2={counts['Tier 2']}, "
        f"T3={counts['Tier 3']}, T4={counts['Tier 4']}), "
        f"{counts['total_observations']} observations, "
        f"{stats['human_hardware_count']} human hardware sites."
    )
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate SELENE manifest and emit portal JSON.")
    parser.add_argument("--no-emit", action="store_true", help="Validate only; do not write docs/data.")
    args = parser.parse_args()
    build_portal_data(emit_docs=not args.no_emit)


if __name__ == "__main__":
    main()
