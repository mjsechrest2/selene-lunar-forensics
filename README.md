# SELENE — Lunar Cave & Anomaly Forensics (`v1.0.0`)

Infrastructure-first, red-team-gated lunar pit and surface anomaly catalog built around a single source of truth (`data/manifest.json`), strict provenance tiers, and honest reporting.

Live Portal: `https://mjsechrest2.github.io/selene-lunar-forensics/`

## Provenance Tiers
- **Tier 0 — Known Catalog**: Reference anchors from the ASU/LROC Lunar Pit Atlas (Wagner & Robinson). Full published atlas reports 281 pits; `v1.0.0` seeds **5 verified public anchors** with exact LROC NAC IDs and citations (no inflated counts).
- **Tier 1 — Confirmed Skylight Morphology**: Requires ≥2 LROC NAC observations at distinct sun incidence angles showing overhang/wall collapse geometry.
- **Tier 2 — Candidate Pit**: Single-image or unconfirmed detections passing shadow, sunlit-rim, circularity, and contrast checks. Always called **candidates**, never discoveries.
- **Tier 3 — Strange Lane / Anomaly**: Quarantined non-pit or non-crater multi-epoch changes. Strictly labeled **`unexplained feature pending review`**; never auto-promoted or auto-deleted.
- **Tier 4 — Artifact / Rejected**: Killed detections with a mandatory logged `kill_reason`.
- **Human Hardware Lane (`data/human_hardware_catalog.json`)**: Separate catalog of **51 verified** Apollo, Surveyor, Luna, Lunokhod, Ranger, S-IVB, GRAIL, LADEE, Chang'e 3/4/5/6, and Chandrayaan-3 sites. Unknown hardware-like objects route to Tier 3.

## Quick Start
```bash
# Validate canonical manifest, version bridges, and regenerate docs/data/*.json
python3 scripts/validate_manifest.py

# Run unit tests
python3 -m unittest discover -s tests -v

# Check ESSA Mask R-CNN readiness (Apache-2.0, Zenodo DOI 10.5281/zenodo.15438463)
python3 scripts/essa_eval.py

# Run blind controls against real withheld LROC NAC positive/negative tile dirs
python3 scripts/blind_control_harness.py --positives path/to/pos --negatives path/to/neg --res 1.0
```

## Researcher-First Disclosure Policy
Any `Tier 1` skylight candidate or novel subsurface-access finding is disclosed directly to the **LROC Science Operations Center at Arizona State University** prior to public promotion as a confirmed feature.

## Credits & Primary Sources
- **NASA / GSFC / Arizona State University / Intuitive Machines — LROC**: NAC/WAC imagery, WMS service (`wms.im-ldi.com/lroc`), Spacecraft Coordinates 2016 Update (Wagner et al., 2016, *Icarus*, DOI `10.1016/j.icarus.2016.05.011`).
- **Lunar Pit Atlas**: R. V. Wagner & M. S. Robinson (2021, 2022), `lroc.asu.edu/atlases/pits` & Zenodo point clouds (`10.5281/zenodo.6622042`).
- **ESSA (Entrances to Sub-Surface Areas)**: Daniel Le Corre, `dlecorre387/Entrances-to-Sub-Surface-Areas` (Apache-2.0 License), checkpoint DOI `10.5281/zenodo.15438463`.
- **NASA Solar System Treks**: Lunar WAC WMTS API (`trek.nasa.gov/tiles/apidoc/trekAPI.html?body=moon`).
