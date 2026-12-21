#!/usr/bin/env python3
"""Unit tests for SELENE v1.2.0 manifest, portal integrity, sweep queue, streaming, morphometrics, red-team, multi-illumination, and change detection."""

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
    parse_ode_nac_response,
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
    validate_portal_integrity,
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
        self.assertEqual(self.bridges["bridges"][-1]["version"], "v1.3.0")

    def test_portal_link_version_and_count_integrity(self) -> None:
        self.assertEqual(validate_portal_integrity(self.manifest["release_version"]), [])

    def test_colab_notebook_removed(self) -> None:
        self.assertFalse((ROOT / "notebooks" / "selene_essa_blind_colab.ipynb").exists())

    def test_sweep_queue_and_blind_controls_valid(self) -> None:
        q = json.loads((ROOT / "data" / "sweep_queue.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(q["regions"]), 9)
        self.assertTrue(all(r["status"] in ("pending", "in_progress", "complete", "blocked") for r in q["regions"]))

        bc = json.loads((ROOT / "data" / "blind_controls.json").read_text(encoding="utf-8"))
        self.assertEqual(bc["positive_tiles_tested"], 5)
        self.assertEqual(bc["negative_tiles_tested"], 5)
        self.assertTrue(bc["all_temp_tiles_deleted"])

    def test_dedup_key_merges_overlapping_observations(self) -> None:
        g, r = self.policy["grid_precision_deg"], self.policy["radius_bucket_m"]
        self.assertEqual(
            compute_dedup_key(8.3355, 33.2220, 73.0, g, r),
            compute_dedup_key(8.33555, 33.22204, 72.0, g, r),
        )
        entry = {"observations": [{"lroc_product_id": "M126710873R"}]}
        self.assertTrue(merge_observation(entry, {"lroc_product_id": "M155016845R"}))
        self.assertFalse(merge_observation(entry, {"lroc_product_id": "M126710873R"}))

    def test_duplicate_dedup_key_rejected(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        dup = json.loads(json.dumps(bad["entries"][0]))
        dup["id"] = "SELENE-DUP-999"
        bad["entries"].append(dup)
        self.assertTrue(any("duplicate dedup_key" in e for e in validate_manifest(bad)))

    def test_tier4_requires_kill_reason(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        g, r = self.policy["grid_precision_deg"], self.policy["radius_bucket_m"]
        e = json.loads(json.dumps(bad["entries"][0]))
        e.update({
            "id": "SELENE-KILL-001", "lat": 10.0, "lon": 10.0,
            "dedup_key": compute_dedup_key(10.0, 10.0, e["morphometrics"]["diameter_m"] / 2.0, g, r),
            "tier": "Tier 4", "classification": "artifact_rejected",
            "red_team_status": "killed", "kill_reason": None,
        })
        bad["entries"].append(e)
        self.assertTrue(any("kill_reason" in err for err in validate_manifest(bad)))

    def test_forbidden_discovery_term_blocked_on_candidates(self) -> None:
        bad = json.loads(json.dumps(self.manifest))
        g, r = self.policy["grid_precision_deg"], self.policy["radius_bucket_m"]
        e = json.loads(json.dumps(bad["entries"][0]))
        e.update({
            "id": "SELENE-CAND-001", "lat": 12.0, "lon": 12.0,
            "dedup_key": compute_dedup_key(12.0, 12.0, e["morphometrics"]["diameter_m"] / 2.0, g, r),
            "tier": "Tier 2", "classification": "candidate_pit",
            "red_team_status": "pending_multi_illumination",
            "name": "New Cave Discovery", "kill_reason": None,
        })
        bad["entries"].append(e)
        self.assertTrue(any("forbidden term" in err for err in validate_manifest(bad)))

    def test_bridge_delta_mismatch_caught(self) -> None:
        counts = compute_counts(self.manifest["entries"])
        bad_bridges = json.loads(json.dumps(self.bridges))
        bad_bridges["bridges"][-1]["deltas"]["Tier 0"] = 99
        self.assertTrue(len(validate_version_bridges(bad_bridges, counts)) > 0)


class TestStreamingAndCleanup(unittest.TestCase):
    def test_bbox_grid_and_resolution_estimate(self) -> None:
        boxes = generate_bbox_grid(33.0, 8.0, 33.4, 8.4, step_deg=0.2)
        self.assertEqual(len(boxes), 4)
        self.assertGreater(estimate_resolution_m_px(boxes[0], 512, 512), 1.0)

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
                width_px=64, height_px=64, sun_incidence_deg=45.0,
                fetcher=lambda _url: png_bytes, temp_dir=td_path,
            )
            self.assertAlmostEqual(result, 120.0 / 255.0, places=2)
            self.assertTrue(meta.temp_deleted)
            self.assertEqual(list(td_path.glob("*.png")), [])


class TestMorphometricsMultiIllumAndRedTeam(unittest.TestCase):
    def test_shadow_depth_math_and_haversine(self) -> None:
        self.assertAlmostEqual(estimate_depth_from_shadow(40.0, 45.0), 40.0, places=2)
        self.assertAlmostEqual(
            estimate_depth_from_shadow(40.0, 60.0),
            round(40.0 * math.tan(math.radians(30.0)), 2), places=2,
        )
        self.assertIsNone(estimate_depth_from_shadow(40.0, None))
        self.assertEqual(lunar_haversine_km(8.3355, 33.222, 8.3355, 33.222), 0.0)

    def test_multi_illumination_gate(self) -> None:
        self.assertFalse(evaluate_multi_illumination([{"sun_incidence_deg": 45.0, "diameter_m": 80.0}]).promoted_to_tier1)
        self.assertFalse(evaluate_multi_illumination([
            {"sun_incidence_deg": 45.0, "diameter_m": 80.0},
            {"sun_incidence_deg": 47.0, "diameter_m": 80.0},
        ]).promoted_to_tier1)
        self.assertTrue(evaluate_multi_illumination([
            {"sun_incidence_deg": 25.0, "diameter_m": 80.0},
            {"sun_incidence_deg": 60.0, "diameter_m": 84.0},
        ]).promoted_to_tier1)

    def test_flat_mare_and_pit_detection(self) -> None:
        self.assertEqual(detect_pits_in_array(np.full((128, 128), 0.45, dtype=np.float32)), [])
        img = np.full((128, 128), 0.45, dtype=np.float32)
        yy, xx = np.ogrid[:128, :128]
        dist = np.hypot(yy - 64, xx - 64)
        img[dist <= 12] = 0.05
        img[(dist > 12) & (dist <= 17) & (xx < 64)] = 0.85
        t2 = [d for d in detect_pits_in_array(img, sun_azimuth_deg=270.0, sun_incidence_deg=45.0) if d.tier == "Tier 2"]
        self.assertEqual(len(t2), 1)
        self.assertIsNotNone(t2[0].estimated_depth_m)

    def test_red_team_kills_and_tier3(self) -> None:
        self.assertIn("Saturated", detect_pits_in_array(np.ones((64, 64), dtype=np.float32))[0].kill_reason)
        seam = np.full((100, 100), 0.45, dtype=np.float32)
        seam[50:52, 5:95] = 0.05
        self.assertIn("seam", detect_pits_in_array(seam)[0].kill_reason.lower())

        lin = np.full((128, 128), 0.45, dtype=np.float32)
        lin[20:100, 60:68] = 0.05
        lin[20:100, 52:60] = 0.85
        d_lin = detect_pits_in_array(lin, sun_azimuth_deg=270.0)
        self.assertEqual(d_lin[0].tier, "Tier 3")
        self.assertEqual(d_lin[0].classification, "unexplained feature pending review")

    def test_change_detection_separates_crater_vs_tier3(self) -> None:
        before = np.full((100, 100), 0.40, dtype=np.float32)
        after = before.copy()
        after[20:26, 20:80] = 0.90
        yy, xx = np.ogrid[:100, :100]
        after[np.hypot(yy - 70, xx - 50) <= 6] = 0.90
        events = compare_epoch_pair(before, after, "M_BEFORE", "M_AFTER", before_date="2022-03-03", after_date="2024-06-07")
        self.assertEqual({e.tier for e in events}, {"Tier 3", "Tier 4"})

    def test_blind_harness_and_essa_honesty(self) -> None:
        self.assertIsNone(run_blind_controls(None, None)["recall"])
        self.assertEqual(check_essa_environment(None)["license"], "Apache-2.0")


    def test_ode_nac_parser_and_index(self) -> None:
        sample = {"ODEResults": {"Products": {"Product": [{
            "Map_resolution": "0.428",
            "Incidence_angle": "41.61",
            "Emission_angle": "29.53",
            "Phase_angle": "13.87",
            "UTC_start_time": "2011-11-04T14:47:38.507000Z",
            "LabelURL": "https://example.org/M175057326RC.xml",
            "External_url": "https://data.lroc.im-ldi.com/lroc/view_lroc/LRO-L-LROC-3-CDR-V1.0/M175057326RC",
            "Product_files": {"Product_file": [{"FileName": "M175057326RC.IMG", "URL": "https://example.org/M175057326RC.IMG"}]}
        }]}}}
        parsed = parse_ode_nac_response(sample)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].product_id, "M175057326RC")
        self.assertAlmostEqual(parsed[0].map_resolution_m_px, 0.428, places=3)
        idx = json.loads((ROOT / "data" / "nac_catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual(idx["pilot_tiles_indexed"], 4)
        self.assertGreater(idx["total_daylight_products"], 0)

if __name__ == "__main__":
    unittest.main()
