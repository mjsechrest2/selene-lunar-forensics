# Changelog & Version Bridges

Every release delta sums cleanly into `data/manifest.json` with zero silent count jumps. Canonical machine-readable ledger: `data/version_bridges.json`.

## v1.1.0 — 2026-12-21
- **Delta**: `Tier 0: +273`, `Tier 1: +0`, `Tier 2: +0`, `Tier 3: +0`, `Tier 4: +0` (total `278` manifest entries).
- **Tier 0 Complete Import**: Ingested all `278` real published Lunar Pit Atlas rows verbatim from `https://lroc.im-ldi.com/atlases/pits/list` (`14` mare pits/skylights + `264` impact melt pits), preserving verified NAC IDs for the 5 flagship anchor sites (`Mare Tranquillitatis Pit`, `Mare Ingenii Pit`, `Marius Hills Pit`, `Lacus Mortis Pit`, and `King 1a` natural bridge). Tightened dedup grid to `0.0002°` / `10 m` radius bucket to avoid collapsing distinct twin sub-pits.
- **LROC Streaming Pipeline**: Added `scripts/lroc_stream.py` with retry/backoff, spherical resolution estimation, bounding-box grid generation, and immediate temp-tile deletion (`8GB` drive discipline).
- **Hardened Detector & Multi-Illumination Gate**: Upgraded `scripts/classical_pit_detector.py` (shadow-length depth estimate `shadow_len * tan(90° - incidence_deg)`, rille alignment heuristic, overhang evidence heuristic, lunar great-circle distance to nearest known pit, explicit Tier 4 red-team kills for saturation, seams/banding, secondary chains, boulder shadows, and impact craters), added `scripts/multi_illumination.py` (Tier 2 → Tier 1 confirmation gate), and upgraded `scripts/change_detection.py` (signed delta + dates + Tier 4 crater vs Tier 3 non-crater quarantine).
- **ESSA GPU Readiness**: Verified Zenodo DOI `10.5281/zenodo.15438463` live (`cc-by-4.0`, published `2025-05-16`: `ESSA_ResNet50FPN_best_version.pt` 551.67 MB, `ESSA_shapefiles.zip` 0.88 MB, `training_images.csv` 0.01 MB) and added `notebooks/selene_essa_blind_colab.ipynb`.
- **Portal Upgrade**: Added region filter, morphometrics & multi-illumination readiness columns, and dynamic pre-sweep gate checklist in `docs/index.html`.

## v1.0.0 — 2026-12-21
- **Delta**: `Tier 0: +5`, `Tier 1: +0`, `Tier 2: +0`, `Tier 3: +0`, `Tier 4: +0` (total `5` manifest entries, `8` LROC observations).
- Initial infrastructure release, 5 verified Tier 0 anchors, and 51 verified human hardware sites.
