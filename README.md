# SELENE — Lunar Cave & Anomaly Forensics (`v1.1.0`)

Infrastructure-first, red-team-gated lunar pit and surface anomaly catalog built around a single source of truth (`data/manifest.json`), strict provenance tiers, and honest reporting.

Live Portal: `https://mjsechrest2.github.io/selene-lunar-forensics/`

## Catalog Summary (`v1.1.0`)
- **Tier 0 — Known Catalog**: **278** deduplicated entries imported directly from the live ASU/LROC Lunar Pit Atlas (`lroc.im-ldi.com/atlases/pits/list`: `14` mare pits/skylights, `264` impact melt pits).
- **Tier 1 — Confirmed Skylight**: `0` (requires ≥2 LROC NAC observations at distinct sun incidence angles via `scripts/multi_illumination.py`).
- **Tier 2 — Candidate Pit**: `0` (always labeled **candidates**, never discoveries).
- **Tier 3 — Strange Lane / Anomaly**: `0` (strictly labeled **`unexplained feature pending review`**).
- **Tier 4 — Artifact / Rejected**: `0` (requires mandatory logged `kill_reason`).
- **Human Hardware Lane (`data/human_hardware_catalog.json`)**: **51** verified Apollo, Surveyor, Luna, Lunokhod, Ranger, S-IVB, GRAIL, LADEE, Chang'e 3/4/5/6, and Chandrayaan-3 sites.

## Scripts & Pipeline
- `scripts/validate_manifest.py` — Enforces schema, dedup keys (`0.0002°` / `10 m`), terminology rules, version bridge delta math, and builds `docs/data/*.json`.
- `scripts/lroc_stream.py` — 8GB-safe LROC WMS bounding-box tile streamer with retry/backoff and guaranteed temp-tile cleanup.
- `scripts/classical_pit_detector.py` — Multi-scale shadow/geometry detector with shadow-length depth estimate (`depth = shadow_len * tan(90° - incidence_deg)`), rille alignment, overhang heuristic, nearest-known-pit distance, and explicit Tier 4 red-team kills.
- `scripts/multi_illumination.py` — Enforces multi-incidence confirmation before promoting any Tier 2 candidate to Tier 1.
- `scripts/change_detection.py` — Multi-epoch pair comparison separating circular craters (`Tier 4`) from non-crater changes (`Tier 3`).
- `scripts/essa_eval.py` & `notebooks/selene_essa_blind_colab.ipynb` — ESSA Mask R-CNN readiness checker and Colab GPU runner (`Apache-2.0`, Zenodo DOI `10.5281/zenodo.15438463`, `551.67 MB`, `cc-by-4.0`, published `2025-05-16`).
- `scripts/blind_control_harness.py` — Honest blind control evaluator (never fabricates recall scores).

## Researcher-First Disclosure Policy
Any `Tier 1` skylight candidate or novel subsurface-access finding is disclosed directly to the **LROC Science Operations Center at Arizona State University** prior to public promotion as a confirmed feature.

## Credits
- **NASA / GSFC / ASU / Intuitive Machines — LROC**: NAC/WAC imagery, WMS (`wms.im-ldi.com/lroc`), Spacecraft Coordinates 2016 Update (Wagner et al., 2016, *Icarus*, DOI `10.1016/j.icarus.2016.05.011`), Lunar Pit Atlas (`lroc.im-ldi.com/atlases/pits/list`).
- **ESSA**: Daniel Le Corre (`dlecorre387/Entrances-to-Sub-Surface-Areas`, Apache-2.0), checkpoint DOI `10.5281/zenodo.15438463` (`cc-by-4.0`).
