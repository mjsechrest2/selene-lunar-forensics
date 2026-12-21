#!/usr/bin/env python3
"""Unit tests for SELENE manifest validation, dedup, version bridges, detector, and change detection."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from blind_control_harness import run_blind_controls
from change_detection import compare_epoch_pair
from classical_pit_detector import detect_pits_in_array
from essa_eval import check_essa_environment
from validate_manifest import (
    compute_counts,
    compute_dedup_key,
    merge_observation,
    validate_manifest,
    validate_version_bridges,
)


class TestManifestAndBridges(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = json.loads((ROOT / "data" / "manifest.json").read_text(encoding="utf-8"))
        self.bridges = json.loads((ROOT / "data" / "version_bridges.json").read_text(encoding="utf-8"))

    def test_real_manifest_passes(self) -> None:
        self.assertEqual(validate_manifest(self.manifest), [])

    def test_real_version_bridges_reconcile(self) -> None:
        counts = compute_counts(self.manifest["entries"])
        self.assertEqual(validate_version_bridges(self.bridges, counts), [])

    def test_dedup_key_merges_overlapping_observations(self) -> None:
        k1 = compute_dedup_key(8.3340, 33.2210, 50.0)
        k2 = compute_dedup_key(8.3345, 33.2208, 48.0)
        self.assertEqual(k1, k2)

        entry = {"observations": [{"lroc_product_id": "M126710873R"}]}
        added = merge_observation(entry, {"lroc_product_id": "M155016845R"})
        added_dup = merge_observation(entry, {"lroc_product_id": "M126710873R"})
        self.assertTrue(added)
        self.assertFalse(added_dup)
        self.assertEqual(len(entry["observations"]), 2)

    def test_duplicate_dedup_key_rejected(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        dup = json.loads(json.dumps(bad["entries"][0]))
        dup["id"] = "SELENE-DUP-999"
        bad["entries"].append(dup)
        errs = validate_manifest(bad)
        self.assertTrue(any("duplicate dedup_key" in e for e in errs))

    def test_tier4_requires_kill_reason(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        e = json.loads(json.dumps(bad["entries"][0]))
        e["id"] = "SELENE-KILL-001"
        e["lat"] = 10.0
        e["lon"] = 10.0
        e["dedup_key"] = compute_dedup_key(10.0, 10.0, 50.0)
        e["tier"] = "Tier 4"
        e["classification"] = "artifact_rejected"
        e["red_team_status"] = "killed"
        e["kill_reason"] = None
        bad["entries"].append(e)
        errs = validate_manifest(bad)
        self.assertTrue(any("kill_reason" in err for err in errs))

    def test_forbidden_discovery_term_blocked_on_candidates(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        e = json.loads(json.dumps(bad["entries"][0]))
        e["id"] = "SELENE-CAND-001"
        e["lat"] = 12.0
        e["lon"] = 12.0
        e["dedup_key"] = compute_dedup_key(12.0, 12.0, 50.0)
        e["tier"] = "Tier 2"
        e["classification"] = "candidate_pit"
        e["red_team_status"] = "pending_multi_illumination"
        e["name"] = "New Cave Discovery"
        e["kill_reason"] = None
        bad["entries"].append(e)
        errs = validate_manifest(bad)
        self.assertTrue(any("forbidden term" in err for err in errs))

    def test_bridge_delta_mismatch_caught(self) -> None:
        counts = compute_counts(self.manifest["entries"])
        bad_bridges = json.loads(json.dumps(self.bridges))
        bad_bridges["bridges"][0]["deltas"]["Tier 0"] = 99
        errs = validate_version_bridges(bad_bridges, counts)
        self.assertTrue(len(errs) > 0)


class TestDetectorsAndHarnesses(unittest.TestCase):
    def test_flat_mare_zero_false_alarms(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        dets = detect_pits_in_array(img)
        self.assertEqual(dets, [])

    def test_circular_pit_with_sunlit_rim_emits_tier2(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        yy, xx = np.ogrid[:128, :128]
        dist = np.hypot(yy - 64, xx - 64)
        img[dist <= 12] = 0.05  # Deep interior shadow
        # Bright sunlit rim on the west/opposite side (sun_azimuth_deg=270 -> dx < 0)
        rim = (dist > 12) & (dist <= 17) & (xx < 64)
        img[rim] = 0.85
        dets = detect_pits_in_array(img, sun_azimuth_deg=270.0)
        self.assertTrue(any(d.tier == "Tier 2" for d in dets))

    def test_shadow_without_sunlit_rim_killed_tier4(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        yy, xx = np.ogrid[:128, :128]
        img[np.hypot(yy - 64, xx - 64) <= 12] = 0.05
        dets = detect_pits_in_array(img, sun_azimuth_deg=270.0)
        self.assertEqual(len(dets), 1)
        self.assertEqual(dets[0].tier, "Tier 4")
        self.assertIsNotNone(dets[0].kill_reason)

    def test_linear_shadow_with_sunlit_rim_flagged_tier3(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        img[20:100, 60:68] = 0.05  # Elongated linear void
        img[20:100, 52:60] = 0.85  # Sunlit opposite edge
        dets = detect_pits_in_array(img, sun_azimuth_deg=270.0)
        self.assertEqual(len(dets), 1)
        self.assertEqual(dets[0].tier, "Tier 3")
        self.assertEqual(dets[0].classification, "unexplained feature pending review")

    def test_change_detection_routes_non_crater_to_tier3(self) -> None:
        before = np.full((100, 100), 0.40, dtype=np.float32)
        after = before.copy()
        after[40:46, 20:80] = 0.90  # Linear non-crater brightening
        events = compare_epoch_pair(before, after, "M_BEFORE", "M_AFTER")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].tier, "Tier 3")
        self.assertFalse(events[0].is_crater_like)

    def test_blind_harness_refuses_to_fabricate(self) -> None:
        res = run_blind_controls(None, None)
        self.assertEqual(res["status"], "not_run_no_live_nac_tiles")
        self.assertIsNone(res["recall"])

    def test_essa_harness_returns_honest_status(self) -> None:
        rep = check_essa_environment(None)
        self.assertEqual(rep["license"], "Apache-2.0")
        self.assertIn("blocked_", rep["checkpoint_status"])


if __name__ == "__main__":
    unittest.main()
