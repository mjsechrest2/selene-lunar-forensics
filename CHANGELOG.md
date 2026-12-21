# Changelog & Version Bridges

Every release delta sums cleanly into `data/manifest.json` with zero silent count jumps. Canonical machine-readable ledger: `data/version_bridges.json`.

## v1.0.0 — 2026-12-21
- **Delta**: `Tier 0: +5`, `Tier 1: +0`, `Tier 2: +0`, `Tier 3: +0`, `Tier 4: +0` (total `5` manifest entries, `8` LROC observations).
- **Human Hardware Lane**: `51` verified sites (47 from LROC 2016 Update / Wagner et al. 2016 *Icarus* + Chang'e 4, Chang'e 5, Chandrayaan-3, and Chang'e 6).
- **Infrastructure**: Canonical JSON Schema (`schemas/manifest.schema.json`), validator & portal builder (`scripts/validate_manifest.py`), classical shadow/geometry detector (`scripts/classical_pit_detector.py`), ESSA evaluation harness (`scripts/essa_eval.py`), blind control harness (`scripts/blind_control_harness.py`), multi-epoch change detection pipeline (`scripts/change_detection.py`), unit test suite (`tests/test_selene.py`), GitHub Actions CI, and GitHub Pages portal (`docs/index.html`).
- **Honest Status**: Live LROC WMS GetCapabilities verified (`HTTP 200`, 351 layers). Zenodo ESSA checkpoint API returned `HTTP 504` during build and PyTorch is not installed in the build runtime; `Tier 1`–`Tier 4` remain `0` and blind recall remains `null` until real LROC NAC tile stacks are ingested and evaluated.
