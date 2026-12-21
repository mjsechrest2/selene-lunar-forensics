# SELENE — Lunar Cave & Anomaly Forensics (`v1.4.0`)

Native, self-contained (Python CLI + GitHub Actions/CI) lunar pit and surface anomaly catalog built around a single source of truth (`data/manifest.json`), strict provenance tiers, and honest reporting.

Live Portal: `https://mjsechrest2.github.io/selene-lunar-forensics/`

## Reconciled Catalog (`v1.4.0`)
- **Tier 0 — Known Catalog**: **278** deduplicated entries imported verbatim from `lroc.im-ldi.com/atlases/pits/list` (IDs `1..278` contiguous; `/279`, `/280`, `/281` return `HTTP 404`).
- **Tier 1 / Tier 2 / Tier 3 / Tier 4**: `0 / 0 / 0 / 0` (no inflated or fabricated finds).
- **Human Hardware Lane (`data/human_hardware_catalog.json`)**: **51** verified Apollo, Surveyor, Luna, Lunokhod, Ranger, S-IVB, GRAIL, LADEE, Chang'e 3/4/5/6, and Chandrayaan-3 sites.
- **Sweep Queue (`data/sweep_queue.json`)**: `9` priority-ordered non-overlapping regions (`353` planned tiles across Mare, Highlands, and Polar/PSR margins).
- **Live WAC Blind-Control Baseline (`data/blind_controls.json`)**: `0/5` positive recall (`92–280 m` pits below ~100 m/px WAC native scale), `0/5` negative false-alarm rate (`7` Tier 4 red-team kills across 10 streamed tiles, all temp tiles deleted).

## Native CLI Workflow
```bash
# Audit manifest, version bridges, and portal link/version/count integrity
python3 scripts/validate_manifest.py

# Run full unit test suite
python3 -m unittest discover -s tests -v

# Dry-run resumable sweep on Mare Tranquillitatis (8GB-safe temp cleanup)
python3 scripts/run_sweep.py --region SQ-MARE-01 --max-tiles 4

# Check local ESSA PyTorch readiness (Apache-2.0, Zenodo DOI 10.5281/zenodo.15438463)
python3 scripts/essa_eval.py
```

## Researcher-First Disclosure Policy
Any `Tier 1` skylight candidate or novel subsurface-access finding is disclosed directly to the **LROC Science Operations Center at Arizona State University** prior to public promotion.


## Multi-Agent Swarm Operations
See [`SWARM_RUNBOOK.md`](SWARM_RUNBOOK.md) for worker roles, shard leasing (`scripts/run_sweep.py --shard`), and atomic merging (`scripts/swarm_merge.py`).
