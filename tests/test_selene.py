#!/usr/bin/env python3
"""Unit tests for SELENE v1.1.0 manifest, streaming, morphometrics, red-team, multi-illumination, and change detection."""

from __future__ import annotations

import io
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from blind_control_harness import run_blind_controls
from change_detection import compare_epoch_pair
from classical_pit_detector import (
    detect_pits_in_array,
    estimate_depth_from_shadow,
    lunar_haversine_km,
)
from essa_eval import check_essa_environment
from lroc_stream import (
    estimate_resolution_m_px,
    generate_bbox_grid,
    stream_and_process_tile,
)
from multi_illumination import evaluate_multi_illumination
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
        self.policy = self.manifest["dedup_policy"]

    def test_real_manifest_passes_all_278_lpa_entries(self) -> None:
        self.assertEqual(len(self.manifest["entries"]), 278)
        self.assertEqual(validate_manifest(self.manifest), [])

    def test_real_version_bridges_reconcile(self) -> None:
        counts = compute_counts(self.manifest["entries"])
        self.assertEqual(validate_version_bridges(self.bridges, counts), [])
        self.assertEqual(self.bridges["bridges"][-1]["version"], "v1.1.0")

    def test_dedup_key_merges_overlapping_observations(self) -> None:
        g = self.policy["grid_precision_deg"]
        r = self.policy["radius_bucket_m"]
        k1 = compute_dedup_key(8.3355, 33.2220, 73.0, g, r)
        k2 = compute_dedup_key(8.33555, 33.22204, 72.0, g, r)
        self.assertEqual(k1, k2)

        entry = {"observations": [{"lroc_product_id": "M126710873R"}]}
        self.assertTrue(merge_observation(entry, {"lroc_product_id": "M155016845R"}))
        self.assertFalse(merge_observation(entry, {"lroc_product_id": "M126710873R"}))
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
        g, r = self.policy["grid_precision_deg"], self.policy["radius_bucket_m"]
        e = json.loads(json.dumps(bad["entries"][0]))
        e.update({
            "id": "SELENE-KILL-001",
            "lat": 10.0,
            "lon": 10.0,
            "dedup_key": compute_dedup_key(10.0, 10.0, e["morphometrics"]["diameter_m"] / 2.0, g, r),
            "tier": "Tier 4",
            "classification": "artifact_rejected",
            "red_team_status": "killed",
            "kill_reason": None,
        })
        bad["entries"].append(e)
        self.assertTrue(any("kill_reason" in err for err in validate_manifest(bad)))

    def test_forbidden_discovery_term_blocked_on_candidates(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        g, r = self.policy["grid_precision_deg"], self.policy["radius_bucket_m"]
        e = json.loads(json.dumps(bad["entries"][0]))
        e.update({
            "id": "SELENE-CAND-001",
            "lat": 12.0,
            "lon": 12.0,
            "dedup_key": compute_dedup_key(12.0, 12.0, e["morphometrics"]["diameter_m"] / 2.0, g, r),
            "tier": "Tier 2",
            "classification": "candidate_pit",
            "red_team_status": "pending_multi_illumination",
            "name": "New Cave Discovery",
            "kill_reason": None,
        })
        bad["entries"].append(e)
        self.assertTrue(any("forbidden term" in err for err in validate_manifest(bad)))

    def test_bridge_delta_mismatch_caught(self) -> None:
        counts = compute_counts(self.manifest["entries"])
        bad_bridges = json.loads(json.dumps(self.bridges))
        bad_bridges["bridges"][-1]["deltas"]["Tier 0"] = 99
        self.assertTrue(len(validate_version_bridges(bad_bridges, counts)) > 0)

    def test_portal_stats_reconciliation(self) -> None:
        stats_path = ROOT / "docs" / "data" / "stats.json"
        if stats_path.exists():
            stats = json.loads(stats_path.read_text(encoding="utf-8"))
            self.assertEqual(stats["total_manifest_entries"], len(self.manifest["entries"]))
            self.assertEqual(stats["release_version"], self.manifest["release_version"])


class TestStreamingAndCleanup(unittest.TestCase):
    def test_bbox_grid_and_resolution_estimate(self) -> None:
        boxes = generate_bbox_grid(33.0, 8.0, 33.4, 8.4, step_deg=0.2)
        self.assertEqual(len(boxes), 4)
        res = estimate_resolution_m_px(boxes[0], 512, 512)
        self.assertGreater(res, 1.0)

    def test_stream_deletes_temp_tile_immediately(self) -> None:
        buf = io.BytesIO()
        Image.fromarray(np.full((64, 64), 120, dtype=np.uint8)).save(buf, format="PNG")
        png_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            result, meta = stream_and_process_tile(
                layer="luna_apollo_11_high_resolution_nac_mosaic",
                bbox=(23.4, 0.6, 23.5, 0.7),
                extractor=lambda arr, m: float(arr.mean()),
                width_px=64,
                height_px=64,
                sun_incidence_deg=45.0,
                fetcher=lambda _url: png_bytes,
                temp_dir=td_path,
            )
            self.assertAlmostEqual(result, 120.0 / 255.0, places=2)
            self.assertTrue(meta.temp_deleted)
            self.assertEqual(list(td_path.glob("*.png")), [])


class TestMorphometricsMultiIllumAndRedTeam(unittest.TestCase):
    def test_shadow_depth_math_and_haversine(self) -> None:
        # At 45 deg incidence, tan(90 - 45) = 1.0 -> depth == shadow_len
        self.assertAlmostEqual(estimate_depth_from_shadow(40.0, 45.0), 40.0, places=2)
        self.assertAlmostEqual(
            estimate_depth_from_shadow(40.0, 60.0),
            round(40.0 * math.tan(math.radians(30.0)), 2),
            places=2,
        )
        self.assertIsNone(estimate_depth_from_shadow(40.0, None))
        self.assertEqual(lunar_haversine_km(8.3355, 33.222, 8.3355, 33.222), 0.0)
        self.assertGreater(lunar_haversine_km(8.3355, 33.222, 14.0917, 303.2299), 1000.0)

    def test_multi_illumination_gate(self) -> None:
        single = [{"sun_incidence_deg": 45.0, "diameter_m": 80.0}]
        self.assertFalse(evaluate_multi_illumination(single).promoted_to_tier1)

        too_close = [
            {"sun_incidence_deg": 45.0, "diameter_m": 80.0},
            {"sun_incidence_deg": 47.0, "diameter_m": 80.0},
        ]
        self.assertFalse(evaluate_multi_illumination(too_close).promoted_to_tier1)

        mismatch = [
            {"sun_incidence_deg": 25.0, "diameter_m": 50.0},
            {"sun_incidence_deg": 65.0, "diameter_m": 120.0},
        ]
        self.assertFalse(evaluate_multi_illumination(mismatch).promoted_to_tier1)

        confirmed = [
            {"sun_incidence_deg": 25.0, "diameter_m": 80.0},
            {"sun_incidence_deg": 60.0, "diameter_m": 84.0},
        ]
        verdict = evaluate_multi_illumination(confirmed)
        self.assertTrue(verdict.promoted_to_tier1)
        self.assertEqual(verdict.distinct_incidence_count, 2)

    def test_flat_mare_zero_false_alarms(self) -> None:
        self.assertEqual(detect_pits_in_array(np.full((128, 128), 0.45, dtype=np.float32)), [])

    def test_circular_pit_with_sunlit_rim_emits_tier2_with_morphometrics(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        yy, xx = np.ogrid[:128, :128]
        dist = np.hypot(yy - 64, xx - 64)
        img[dist <= 12] = 0.05
        img[(dist > 12) & (dist <= 17) & (xx < 64)] = 0.85
        dets = detect_pits_in_array(
            img,
            resolution_m_px=1.0,
            sun_azimuth_deg=270.0,
            sun_incidence_deg=45.0,
            tile_lat=8.3355,
            tile_lon=33.222,
            known_pit_coords=[(8.3355, 33.222)],
        )
        t2 = [d for d in dets if d.tier == "Tier 2"]
        self.assertEqual(len(t2), 1)
        self.assertIsNotNone(t2[0].estimated_depth_m)
        self.assertEqual(t2[0].nearest_known_pit_km, 0.0)

    def test_red_team_kills_saturated_seam_chain_and_impact_crater(self) -> None:
        # Saturated tile
        sat = np.ones((64, 64), dtype=np.float32)
        d_sat = detect_pits_in_array(sat)
        self.assertEqual(d_sat[0].tier, "Tier 4")
        self.assertIn("Saturated", d_sat[0].kill_reason)

        # Mosaic seam artifact
        seam = np.full((100, 100), 0.45, dtype=np.float32)
        seam[50:52, 5:95] = 0.05
        d_seam = detect_pits_in_array(seam)
        self.assertEqual(d_seam[0].tier, "Tier 4")
        self.assertIn("seam", d_seam[0].kill_reason.lower())

        # Symmetric raised bright rim -> impact crater kill
        crater = np.full((128, 128), 0.40, dtype=np.float32)
        yy, xx = np.ogrid[:128, :128]
        dist = np.hypot(yy - 64, xx - 64)
        crater[dist <= 12] = 0.05
        crater[(dist > 12) & (dist <= 18)] = 0.85
        d_crater = detect_pits_in_array(crater, sun_azimuth_deg=270.0)
        self.assertEqual(d_crater[0].tier, "Tier 4")
        self.assertIn("Impact crater", d_crater[0].kill_reason)

    def test_secondary_chain_killed_tier4(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        yy, xx = np.ogrid[:128, :128]
        for cx in (30, 50, 70):
            img[np.hypot(yy - 64, xx - cx) <= 4] = 0.05
        dets = detect_pits_in_array(img)
        self.assertEqual(len(dets), 3)
        self.assertTrue(all(d.tier == "Tier 4" and "Secondary" in (d.kill_reason or "") for d in dets))

    def test_linear_shadow_with_sunlit_rim_flagged_tier3(self) -> None:
        img = np.full((128, 128), 0.45, dtype=np.float32)
        img[20:100, 60:68] = 0.05
        img[20:100, 52:60] = 0.85
        dets = detect_pits_in_array(img, sun_azimuth_deg=270.0)
        self.assertEqual(len(dets), 1)
        self.assertEqual(dets[0].tier, "Tier 3")
        self.assertEqual(dets[0].classification, "unexplained feature pending review")

    def test_change_detection_separates_crater_vs_tier3(self) -> None:
        before = np.full((100, 100), 0.40, dtype=np.float32)
        after = before.copy()
        after[20:26, 20:80] = 0.90  # Linear non-crater change -> Tier 3
        yy, xx = np.ogrid[:100, :100]
        after[np.hypot(yy - 70, xx - 50) <= 6] = 0.90  # Circular crater-like -> Tier 4
        events = compare_epoch_pair(
            before, after, "M_BEFORE", "M_AFTER", before_date="2022-03-03", after_date="2024-06-07"
        )
        tiers = {e.tier for e in events}
        self.assertIn("Tier 3", tiers)
        self.assertIn("Tier 4", tiers)
        t3 = [e for e in events if e.tier == "Tier 3"][0]
        self.assertEqual(t3.before_date, "2022-03-03")
        self.assertEqual(t3.after_date, "2024-06-07")

    def test_blind_harness_and_essa_honesty(self) -> None:
        res = run_blind_controls(None, None)
        self.assertEqual(res["status"], "not_run_no_live_nac_tiles")
        self.assertIsNone(res["recall"])
        rep = check_essa_environment(None)
        self.assertEqual(rep["license"], "Apache-2.0")
        self.assertIn("blocked_", rep["checkpoint_status"])


if __name__ == "__main__":
    unittest.main()
