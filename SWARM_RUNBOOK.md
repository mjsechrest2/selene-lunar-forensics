# SELENE Swarm Runbook (`v1.4.0`)

Operational guide for running parallel native Python workers against **SELENE — Lunar Cave & Anomaly Forensics** without corrupting `data/manifest.json` or inflating candidate counts.

## Core Invariants
1. **Workers never edit `data/manifest.json` directly.** Every worker emits an isolated shard file under `data/shards/<worker_id>.json`.
2. **8GB drive discipline.** Every streamed tile is deleted immediately after feature extraction (`scripts/lroc_stream.py`).
3. **Strict tier governance** (enforced by `scripts/swarm_merge.py` and `scripts/validate_manifest.py`):
   - **Tier 0** (Lunar Pit Atlas): immutable — incoming shards may append `observations[]`, never overwrite or downgrade.
   - **Tier 1** (Confirmed Skylight Morphology): requires `>= 2` distinct daylight incidence angles (`>= 5°` apart) via `scripts/multi_illumination.py`; single-image Tier 1 claims are automatically capped at **Tier 2**.
   - **Tier 2** (Candidate Pit): unconfirmed shadow/rim geometry — always called **"candidates"**, never "discoveries".
   - **Tier 3** (Strange Lane / Anomaly): quarantined and strictly labeled **`unexplained feature pending review`** — never auto-promoted or auto-deleted.
   - **Tier 4** (Artifact / Rejected): requires an explicit, non-empty `kill_reason`.
4. **Zero fabrication.** If binary LROC `.IMG`/`.tif` downloads return HTTP `403` (CloudFront/WAF), record the exact HTTP error and leave Tier 1–4 counts untouched.

## Worker Roles & Commands

### 1. Scout / Indexer
Refreshes calibrated `0.4–2.0 m/px` `CDRNAC4` metadata and multi-illumination readiness per region from `https://oderest.rsl.wustl.edu/live2`.
```bash
python3 - << 'EOF'
import sys; sys.path.insert(0, "scripts")
from lroc_stream import query_ode_nac_products
print(len(query_ode_nac_products(7.4, 7.6, 32.4, 32.6, limit=8)))
EOF
```
Primary artifact: `data/nac_catalog_index.json`.

### 2. Detector (Region-Leased Shard Worker)
Leases one region from `data/sweep_queue.json`, extracts shadow/rim morphometrics, deletes every temp tile immediately, and writes an isolated shard.
```bash
python3 scripts/run_sweep.py --region SQ-MARE-02 --max-tiles 12 --shard worker_mare02_a
```
Output: `data/shards/worker_mare02_a.json`.

### 3. Red-Team Auditor
Reviews surviving candidates in `data/shards/*.json` against impact crater, secondary chain, boulder shadow, seam/banding, and saturation filters. Any rejected record must remain in the shard as `Tier 4` with `red_team_status: "rejected"` and a non-empty `kill_reason`.

### 4. Strange Lane Curator
Inspects non-crater multi-epoch changes (`scripts/change_detection.py`) and anomalous features routed to `Tier 3`. Confirms human hardware cross-match against `data/human_hardware_catalog.json` (51 known sites) and keeps `classification: "unexplained feature pending review"`.

### 5. Bookkeeper / Merger (Single Writer)
Merges all `data/shards/*.json` files atomically into `data/manifest.json`, reconciles `data/version_bridges.json`, validates invariants, runs tests, and deploys.
```bash
# 1. Dry-run inspection (default)
python3 scripts/swarm_merge.py --shards-dir data/shards --next-version v1.4.1 --note "Merge mare shards"

# 2. Apply atomic merge once clean
python3 scripts/swarm_merge.py --shards-dir data/shards --next-version v1.4.1 --note "Merge mare shards" --apply

# 3. Full audit & test suite
python3 scripts/validate_manifest.py
python3 -m unittest discover -s tests -v
```

## Current Regional Readiness (`v1.4.0`)
- **7/9 regions** (`SQ-MARE-01`..`05`, `SQ-HL-01`, `SQ-HL-02`) are multi-illumination ready on PDS ODE `CDRNAC4` (`>= 2` daylight angles `>= 5°` apart across `4/4` probe boxes each).
- **2/9 regions** (`SQ-POL-01`, `SQ-POL-02`) have `0` daylight (`< 85°`) `CDRNAC4` strips and require ShadowCam / long-exposure verification before active sweeping.
- **Note on binary access**: run Detector workers from a host/mirror where `pds.lroc.im-ldi.com` allows binary `.IMG` downloads (`HTTP 200`).
