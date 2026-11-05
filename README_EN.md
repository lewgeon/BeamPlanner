# beamplanner: Annual Radar Opportunity Catalogue and New-Target Response

A decision-support prototype for research radar facilities. The demo uses one evidence-based synthetic equipment profile, asteroid targets, and one verifiable observation method (range/range-rate). Both core workflows are implemented:

1. Generate a one-year catalogue of opportunities and proposals from equipment capability, stored as immutable `CatalogVersion` records.
2. Respond to new-target / orbit-update events with equipment-adapted proposals, in-site notifications, user preview, confirmation, and a new schedule version.

## Quick start

Python 3.11+; no third-party runtime dependency for local use.

```bash
python scripts/seed_demo.py --targets 100
python -m unittest discover -s tests -v
python run.py
```

Open <http://127.0.0.1:8000>. Five sections: equipment, annual catalogue, new-target centre, proposal detail, schedule workspace.

## Honest scope

- Catalog windows are coarse (3600 s) with limited 60 s refinement; synthetic two-body geometry, not JPL Horizons.
- G is a 2-D range/range-rate local Gaussian information gain, not detection probability, impact risk, or cross-purpose science value.
- The demo policy uses time cost only; electricity fields exist but are not enabled.
- The old v1 prototype is archived under `legacy/v1/` for reference only.

See the [architecture](docs/架构与对象.md) and [data assumptions](docs/数据与假设.md).

## Licence

Code: [MIT](LICENSE). Synthetic fixtures are redistributable; external papers, official pages and model weights are not redistributed.
