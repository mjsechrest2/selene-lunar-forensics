# Changelog & Version Bridges

Every release delta sums cleanly into `data/manifest.json` with zero silent count jumps. Canonical machine-readable ledger: `data/version_bridges.json`.

## v1.2.0 — 2026-12-21
- **Delta**: `Tier 0: +0`, `Tier 1: +0`, `Tier 2: +0`, `Tier 3: +0`, `Tier 4: +0` (total `278` manifest entries).
- **Removed Colab**: Deleted `notebooks/selene_essa_blind_colab.ipynb`; SELENE is strictly native Python CLI + GitHub Actions/CI.
- **Native Sweep Orchestrator**: Added resumable `scripts/run_sweep.py` and priority-ordered `data/sweep_queue.json` (9 non-overlapping regions across Mare, Highlands, and Polar/PSR margins; `353` planned tiles) with immediate temp-tile cleanup and `--dry-run` / `--commit` support.
- **Live LROC WMS Blind-Control Calibration (`data/blind_controls.json`)**: Streamed 10 real tiles from `wms.im-ldi.com/lroc` (`luna_wac_global`, ~100 m/px native; all temp tiles deleted). Measured honestly: **`0/5` (`0.0`) positive recall** (92–280 m pits fall below ~1–3 native WAC px) and **`0/5` (`0.0`) negative false-alarm rate** (Red-Team Tier 4 killed 7 shadow/artifact detections across Mare Serenitatis & Mare Crisium).
- **Tier 0 278 vs 281 Verification**: Confirmed IDs `1..278` are contiguous (`0` gaps) on `lroc.im-ldi.com/atlases/pits/list`; `/atlases/pits/279`, `/280`, and `/281` each return `HTTP 404`.
- **Portal & CI Hardening**: Added inline SVG global lunar coordinate projection map, live Blind Control Results card, Sweep Queue Progress ledger, and automated link/version/hardcoded-count CI checks in `scripts/validate_manifest.py`.

## v1.1.0 — 2026-12-21
- **Delta**: `Tier 0: +273`, `Tier 1–4: +0` (total `278`). Imported live ASU/LROC Lunar Pit Atlas, added `lroc_stream.py`, `multi_illumination.py`, hardened `classical_pit_detector.py` & `change_detection.py`.

## v1.0.0 — 2026-12-21
- **Delta**: `Tier 0: +5`, `Tier 1–4: +0` (total `5`). Initial infrastructure release and 51 verified human hardware sites.
