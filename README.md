# SELENE — Lunar Cave & Anomaly Forensics (`v1.7.0`)

Native, self-contained (Python CLI + GitHub Actions/CI) lunar pit and surface anomaly catalog built around a single source of truth (`data/manifest.json`), strict provenance tiers, and honest reporting.

Live Portal: `https://mjsechrest2.github.io/selene-lunar-forensics/`

## Reconciled Catalog (`v1.7.0`)
- **Tier 0 — Known Catalog**: **278** deduplicated entries imported verbatim from `lroc.im-ldi.com/atlases/pits/list` (IDs `1..278` contiguous; `/279`, `/280`, `/281` return `HTTP 404`).
- **Tier 1 / Tier 2 / Tier 3 / Tier 4**: `1 / 0 / 2 / 0` (no inflated or fabricated finds).
- **Human Hardware Lane (`data/human_hardware_catalog.json`)**: **51** verified Apollo, Surveyor, Luna, Lunokhod, Ranger, S-IVB, GRAIL, LADEE, Chang'e 3/4/5/6, and Chandrayaan-3 sites.
- **Sweep Queue (`data/sweep_queue.json`)**: `9` priority-ordered non-overlapping regions (`357` planned tiles across Mare, Highlands, and Polar/PSR margins).
- **Live WAC Blind-Control Baseline (`data/blind_controls.json`)**: `0/5` positive recall (`92–280 m` pits below ~100 m/px WAC native scale), `0/5` negative false-alarm rate (`7` Tier 4 red-team kills across 10 streamed tiles, all temp tiles deleted).
- **Live Sub-Meter WMS NAC Mosaic Pilot (`data/wms_nac_pilot_report.json`)**: `12/14` Apollo high-res/low-sun/high-sun NAC mosaic tiles streamed at **0.948 m/px** (`3.10 MB` total, 100% temp tiles deleted), yielding **173** Tier 4 red-team kills (`89` secondary crater chains, `78` missing sunlit opposite rim, `5` boulder shadows, `1` impact crater) and `16` raw low-sun/high-res alerts cleared by high-sun multi-illumination checks. Bypasses the CloudFront `HTTP 403` block on direct `pds.lroc.im-ldi.com` `.IMG`/`.tif` downloads.

## Native CLI Workflow
```bash
# Audit manifest, version bridges, cross-file parity, and portal integrity
python3 scripts/validate_manifest.py

# Run full unit test suite
python3 -m unittest discover -s tests -v

# Run live sub-meter Apollo WMS NAC mosaic pilot & multi-sun check
python3 scripts/run_wms_nac_pilot.py

# Dry-run resumable sweep on Mare Tranquillitatis (8GB-safe temp cleanup)
python3 scripts/run_sweep.py --region SQ-MARE-01 --max-tiles 4

# Check local ESSA PyTorch readiness (Apache-2.0, Zenodo DOI 10.5281/zenodo.15438463)
python3 scripts/essa_eval.py
```

## Researcher-First Disclosure Policy
Any `Tier 1` skylight candidate or novel subsurface-access feature must clear multi-illumination verification (`>=2` distinct solar incidence angles), red-team artifact rejection, and peer-reviewed disclosure checks before public promotion.
