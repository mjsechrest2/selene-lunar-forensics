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
from swarm_merge import merge_shards_into_manifest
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
        self.assertEqual(len(self.manifest["entries"]), 283)
        self.assertEqual(sum(1 for e in self.manifest["entries"] if e["tier"] == "Tier 0"), 280)
        self.assertEqual(sum(1 for e in self.manifest["entries"] if e["tier"] == "Tier 1"), 1)
        self.assertEqual(sum(1 for e in self.manifest["entries"] if e["tier"] == "Tier 3"), 2)
        self.assertEqual(validate_manifest(self.manifest), [])

    def test_real_version_bridges_reconcile(self) -> None:
        counts = compute_counts(self.manifest["entries"])
        self.assertEqual(validate_version_bridges(self.bridges, counts), [])
        self.assertEqual(self.bridges["bridges"][-1]["version"], "v1.7.0")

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
        self.assertEqual(idx["regions_indexed"], 9)
        self.assertEqual(idx["pilot_tiles_indexed"], 36)
        self.assertEqual(idx["total_ode_products_found"], 288)
        self.assertEqual(idx["multi_illumination_ready_regions"], 7)
        self.assertGreater(idx["total_daylight_products"], 0)



class TestSwarmMergeGovernance(unittest.TestCase):
    def _base_manifest(self):
        return {
            "schema_version": "1.4.0",
            "release_version": "v1.4.0",
            "generated_at": "2026-12-21T00:00:00Z",
            "coordinate_frame": "Planetocentric Mean Earth/Polar Axis (ME), East-positive longitude (0-360°)",
            "dedup_policy": {"grid_precision_deg": 0.0002, "radius_bucket_m": 10.0},
            "entries": [
                {
                    "id": "LPA-0001",
                    "name": "Known Pit",
                    "dedup_key": compute_dedup_key(8.3355, 33.2220, 48.0, 0.0002, 10.0),
                    "lroc_product_id": "M100001LC",
                    "lat": 8.3355,
                    "lon": 33.2220,
                    "resolution_m_px": 0.5,
                    "sun_incidence_deg": 40.0,
                    "detector_version": "catalog-lpa-v1.1.0",
                    "date_observed": "2020-01-01",
                    "tier": "Tier 0",
                    "classification": "known_pit",
                    "observations": [{
                        "lroc_product_id": "M100001LC",
                        "date_observed": "2020-01-01",
                        "resolution_m_px": 0.5,
                        "sun_incidence_deg": 40.0,
                        "source": "LPA",
                    }],
                    "morphometrics": {"diameter_m": 96.0},
                    "red_team_status": "not_applicable",
                    "kill_reason": None,
                },
                {
                    "id": "ANOM-0001",
                    "name": "Quarantined Anomaly",
                    "dedup_key": compute_dedup_key(9.0, 30.0, 20.0, 0.0002, 10.0),
                    "lroc_product_id": "M200001LC",
                    "lat": 9.0,
                    "lon": 30.0,
                    "resolution_m_px": 0.8,
                    "sun_incidence_deg": 35.0,
                    "detector_version": "classical-v1.1.0",
                    "date_observed": "2022-01-01",
                    "tier": "Tier 3",
                    "classification": "unexplained feature pending review",
                    "observations": [{
                        "lroc_product_id": "M200001LC",
                        "date_observed": "2022-01-01",
                        "resolution_m_px": 0.8,
                        "sun_incidence_deg": 35.0,
                        "source": "SELENE",
                    }],
                    "morphometrics": {"diameter_m": 40.0},
                    "red_team_status": "quarantined",
                    "kill_reason": None,
                },
            ],
        }

    def _base_bridges(self):
        return {
            "release_version": "v1.4.0",
            "bridges": [{
                "version": "v1.4.0",
                "date": "2026-12-21",
                "summary": "Base",
                "deltas": {"Tier 0": 1, "Tier 1": 0, "Tier 2": 0, "Tier 3": 1, "Tier 4": 0},
                "totals_after": {"Tier 0": 1, "Tier 1": 0, "Tier 2": 0, "Tier 3": 1, "Tier 4": 0, "total": 2},
                "notes": "Base fixture",
            }],
        }

    def _cand(self, eid, lat, lon, pid, inc, tier="Tier 2", kill_reason=None, diam=40.0):
        return {
            "id": eid,
            "name": f"Candidate {eid}",
            "lroc_product_id": pid,
            "lat": lat,
            "lon": lon,
            "resolution_m_px": 0.8,
            "sun_incidence_deg": inc,
            "detector_version": "classical-v1.1.0",
            "date_observed": "2026-12-21",
            "tier": tier,
            "classification": "candidate_pit" if tier in ("Tier 1", "Tier 2") else ("unexplained feature pending review" if tier == "Tier 3" else "artifact"),
            "observations": [{
                "lroc_product_id": pid,
                "date_observed": "2026-12-21",
                "resolution_m_px": 0.8,
                "sun_incidence_deg": inc,
                "diameter_m": diam,
                "source": "shard_test",
            }],
            "morphometrics": {"diameter_m": diam},
            "red_team_status": "rejected" if tier == "Tier 4" else "pending",
            "kill_reason": kill_reason,
        }

    def test_multi_shard_dedup_and_bridge_math(self) -> None:
        m = self._base_manifest()
        b = self._base_bridges()
        shard_a = {"worker_id": "w_a", "entries": [self._cand("C1", 10.0001, 20.0001, "M_A1", 25.0, tier="Tier 1")]}
        shard_b = {"worker_id": "w_b", "entries": [
            self._cand("C1_dup", 10.0001, 20.0001, "M_B1", 55.0, tier="Tier 2"),
            self._cand("K1", 11.0, 21.0, "M_K1", 40.0, tier="Tier 4", kill_reason="impact crater shadow"),
        ]}
        merged, ub, rep = merge_shards_into_manifest(
            m, [shard_a, shard_b], bridges=b, next_version="v1.4.1", note="Test merge", validate=False
        )
        # Single-image Tier 1 capped to Tier 2, then second shard merges obs with Δ30° -> promoted to Tier 1!
        self.assertEqual(rep["tier1_capped_to_tier2"], 1)
        self.assertEqual(rep["tier1_promoted_multi_illum"], 1)
        self.assertEqual(rep["new_entries_added"], 2)
        self.assertEqual(rep["observations_merged"], 1)
        self.assertEqual(len(merged["entries"]), 4)
        latest = ub["bridges"][-1]
        self.assertEqual(latest["version"], "v1.4.1")
        self.assertEqual(latest["deltas"]["Tier 1"], 1)
        self.assertEqual(latest["deltas"]["Tier 4"], 1)
        self.assertEqual(latest["totals_after"]["total"], 4)

    def test_tier0_immutable_and_tier3_quarantined(self) -> None:
        m = self._base_manifest()
        shard = {"worker_id": "w_q", "entries": [
            self._cand("T0_attack", 8.3355, 33.2220, "M_NEW0", 60.0, tier="Tier 4", kill_reason="false alarm", diam=96.0),
            self._cand("T3_attack", 9.0, 30.0, "M_NEW3", 60.0, tier="Tier 2", diam=40.0),
        ]}
        merged, _, rep = merge_shards_into_manifest(m, [shard], validate=False)
        by_id = {e["id"]: e for e in merged["entries"]}
        self.assertEqual(by_id["LPA-0001"]["tier"], "Tier 0")
        self.assertEqual(len(by_id["LPA-0001"]["observations"]), 2)
        self.assertEqual(by_id["ANOM-0001"]["tier"], "Tier 3")
        self.assertEqual(len(by_id["ANOM-0001"]["observations"]), 2)
        self.assertEqual(rep["tier0_immutable_protected"], 1)
        self.assertEqual(rep["tier3_quarantine_protected"], 1)

    def test_tier4_requires_kill_reason(self) -> None:
        m = self._base_manifest()
        bad_shard = {"worker_id": "w_bad", "entries": [
            self._cand("BAD_KILL", 12.0, 22.0, "M_BAD", 40.0, tier="Tier 4", kill_reason=None)
        ]}
        with self.assertRaises(ValueError):
            merge_shards_into_manifest(m, [bad_shard], validate=False)


if __name__ == "__main__":
    unittest.main()


class TestV150Upgrades(unittest.TestCase):
    def test_apollo_nac_wms_sites_registry(self):
        from lroc_stream import APOLLO_NAC_WMS_SITES
        self.assertEqual(len(APOLLO_NAC_WMS_SITES), 6)
        ids = {s["id"] for s in APOLLO_NAC_WMS_SITES}
        self.assertIn("APOLLO-11", ids)
        self.assertIn("APOLLO-17", ids)
        for s in APOLLO_NAC_WMS_SITES:
            self.assertIn("high_res", s["layers"])

    def test_decode_ode_browse_png_marks_non_submeter(self):
        import base64, io
        from PIL import Image
        from lroc_stream import decode_ode_browse_png
        buf = io.BytesIO()
        Image.new("L", (16, 32), color=128).save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        arr, meta = decode_ode_browse_png(b64)
        self.assertEqual(arr.shape, (32, 16))
        self.assertFalse(meta["is_submeter"])
        self.assertEqual(meta["usage"], "coarse_footprint_coverage_check_only")

    def test_cross_file_parity_catches_drift(self):
        from validate_manifest import validate_cross_file_parity
        errs = validate_cross_file_parity(
            "v1.6.0",
            357,
            {"release_version": "v1.3.0"},
            {"release_version": "v1.6.0"},
            {"release_version": "v1.6.0"},
        )
        self.assertTrue(any("blind_control_report.json" in e for e in errs))


class TestRedTeamV170Gates(unittest.TestCase):
    """Tests for SELENE v1.7.0 6-gate quantitative red-team verification."""

    def test_gate1_shadow_lock_flag(self):
        from scripts.red_team_v170 import evaluate_gate1_coregistration
        res = evaluate_gate1_coregistration(
            inlier_count=16, rmse_px=0.3, shift_m=8.0, diameter_m=40.0, psr=6.0,
            shift_vec_m=(8.0, 0.0), sun_vec_1=(1.0, 0.0), sun_vec_2=(-1.0, 0.0),
        )
        self.assertEqual(res["status"], "FAIL")
        self.assertTrue(res["suspect_shadow_lock"])

    def test_gate1_pass(self):
        from scripts.red_team_v170 import evaluate_gate1_coregistration
        res = evaluate_gate1_coregistration(
            inlier_count=18, rmse_px=0.35, shift_m=1.2, diameter_m=40.0, psr=7.5,
        )
        self.assertEqual(res["status"], "PASS")
        self.assertFalse(res["suspect_shadow_lock"])

    def test_gate2_high_sun_core(self):
        from scripts.red_team_v170 import evaluate_gate2_high_sun_core
        self.assertEqual(evaluate_gate2_high_sun_core(36.0, 0.50, 0.5, 10.0)["status"], "PASS")
        self.assertEqual(evaluate_gate2_high_sun_core(36.0, 0.12, 0.5, 10.0)["status"], "FAIL")
        self.assertEqual(evaluate_gate2_high_sun_core(56.0, 0.50, 0.5, 10.0)["status"], "SKIP_HIGH_INC")

    def test_gate3_apparent_dd(self):
        from scripts.red_team_v170 import evaluate_gate3_apparent_dd
        # Fresh crater at i=36 deg: L=1.09 m, D=7.5 m -> d/D ~ 0.20 -> FAIL
        self.assertEqual(evaluate_gate3_apparent_dd(1.09, 36.0, 7.5)["status"], "FAIL")
        # Deep shaft at i=36 deg: L=4.36 m, D=7.5 m -> d/D ~ 0.80 -> PASS
        self.assertEqual(evaluate_gate3_apparent_dd(4.36, 36.0, 7.5)["status"], "PASS")

    def test_gate4_and_gate5(self):
        from scripts.red_team_v170 import evaluate_gate4_rim_halo, evaluate_gate5_edge_sharpness
        self.assertEqual(evaluate_gate4_rim_halo(1.08, 0.0)["status"], "PASS")
        self.assertEqual(evaluate_gate4_rim_halo(1.35, 220.0)["status"], "FAIL")
        self.assertEqual(evaluate_gate5_edge_sharpness(1.2)["status"], "PASS")
        self.assertEqual(evaluate_gate5_edge_sharpness(3.4)["status"], "FAIL")

    def test_gate6_scale_gating(self):
        from scripts.red_team_v170 import evaluate_gate6_multisensor
        small = evaluate_gate6_multisensor(diameter_m=7.5, diviner_delta_t_k=0.0, minirf_halo_cpr=0.6)
        self.assertEqual(small["diviner"], "DIVINER_NA_SUBPIXEL")
        self.assertEqual(small["minirf"], "MINIRF_NA_SUBPIXEL")
        self.assertEqual(small["status"], "PASS")
        large = evaluate_gate6_multisensor(diameter_m=100.0, diviner_delta_t_k=85.0, minirf_halo_cpr=0.58)
        self.assertEqual(large["diviner"], "PASS")
        self.assertEqual(large["minirf"], "FLAG_FRESH_EJECTA_CPR")
        self.assertEqual(large["status"], "REVIEW")
