# Architecture

```
Browser (Jinja pages + Alpine.js; Plotly for plots; SVG for the sky viewer & timeline)
   │  JSON over HTTP (localhost only)
FastAPI app (web/app.py): thin adapters, error envelope {code, message, details}, 409 on stale revision
   │
Project service (project/service.py): the single place where state changes
   ├── astronomy/    pure functions (coords, footprints, visibility, lines)
   ├── instruments/  KCWI adapter (geometry, validation, coverage, timing, calibrations, standards)
   ├── scheduler/    validate_blocks (hard constraints)
   ├── surveys/      Legacy cutouts + cache;  resolvers/ NED;  catalog/ import
   └── exporters/    starlist, charts, regions
SQLite (project/models.py)            File cache (~/.obsplan/cache)
```

## Conventions

* **Coordinates**: ICRS degrees. **Offsets**: on-sky arcsec, east and north (cos δ applied). **PA**: degrees E of N.
* **Times**: ISO-8601 UTC in storage and the API; the browser shows the site's local time (HST) and UT.
* **Night**: identified by the local evening date; it is one interval spanning midnight. Full nights use the run's twilight limit (12° by default); half nights split at the midpoint; custom bounds override.
* **Durations**: seconds. **Wavelengths**: Å in air (flagged in the instrument definition).

## State and propagation

* Every editable row has a `revision`. Writes that carry a stale revision fail, which keeps two browser tabs from silently overwriting each other.
* Configurations are immutable rows. Editing creates a new revision (`parent_id`), and pointings plus unlocked, planned blocks move to it. Locked or executed blocks keep the revision they used.
* Derived values are recomputed from current state on every request, never cached: block durations (from recipe and configuration), validation, Overview reminders and budgets. A change to coordinates, PA, configuration or recipe is therefore reflected everywhere at once.
* Packing a night never moves locked blocks. Unscheduled blocks stay in the "To schedule" list, and invalid placements are shown, not corrected.

## Adding an instrument

Implement the methods in `instruments/base.py` (`footprint`, `validate`, `bands`/`coverage`, `estimate`, `calibrations`, `describe`), add a YAML definition with sources and `verified` flags, and register it in `instruments/get_instrument`. Pages that read the instrument definition (`/api/instruments/{key}`) pick it up.
