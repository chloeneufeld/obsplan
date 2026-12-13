# Architecture

```
Browser (Jinja pages + Alpine.js; Plotly for plots; SVG for the sky viewer & timeline)
   │  JSON over HTTP (localhost only)
FastAPI app (web/app.py): thin adapters, error envelope {code, message, details}, 409 on stale revision
   │
Project service (project/service.py): the single place where state changes
   ├── astronomy/    pure functions (coords, footprints, visibility, lines)
   ├── instruments/  KCWI adapter (geometry, validation, coverage, timing, calibrations, standards)
   ├── scheduler/    validate_blocks (hard constraints, short-window warning, setup changes)
   ├── surveys/      Legacy cutouts + cache;  resolvers/ NED;  catalog/ import, Gaia stars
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
* Derived values are recomputed from current state on every request, never cached: what a target's pointings need (from their presets and configurations), validation, Overview reminders and budgets. A change to coordinates, PA, configuration or preset is therefore reflected everywhere at once.
* Packing a night ("Close gaps") never moves locked blocks. Staged blocks stay in the "Staged" list, and invalid placements are shown, not corrected.

## The schedule

* A science block is a **window of one night for one target** (`blocks.target_id`): a start and a length chosen by the observer, kept to the minute. It covers all of the target's pointings; nothing is scheduled per pointing. A block without a night is *staged*. A target can have several windows.
* Exposure presets and configurations stay on the pointings. `Project._target_plan` gathers them per target: the pointings in order, the time they would take with overheads (`needed_s`) and the sequence of setups. That is a reminder (window panel, Tonight, printed plan, observing-log rows) and the basis of one warning: a target whose windows over the whole plan add up to less than 90% of `needed_s`. It never sets or changes a window, except as the suggested length of a staged window until it is first put on a night.
* A window can be narrowed: `blocks.configuration_id` observes it in that setup instead of the pointings' own, and `blocks.only_pointings` limits it to some pointings. Windows of one target with the same setup and pointings (`window_key`) are judged together for length; others separately. This is how a pointing that needs two setups is planned: a second window for its target.
* An offset star is a pointing with role `offset`. `pointings.offset_for_id` names the pointing it leads to; `raoffset`/`decoffset` (arcsec, east/north positive, star → pointing) are derived from the two positions and refreshed by `Project._refresh_offsets` when either moves. Without a link the stored offsets are left as typed. Candidates come from `catalog/stars.py` (Gaia DR3 through VizieR, moved to the current epoch, cached under the cache folder); the lookup raises `RuntimeError` when offline and the page then offers manual entry.
* `nights.checklist` holds the ticked reminders of the Tonight page as `{"section.item": true}`. The lists themselves are instrument knowledge: `night_checklist` in the instrument's `definition.yaml`, returned with the console state.
* Setup changes are reported by `validate_blocks` as `switches` (between blocks, and between the pointings of one target), with the estimated time to allow. They are information, not issues.
* Standards, calibrations and buffers are blocks without a target.
* Databases written before 0.12 scheduled single pointings (`blocks.pointing_id`). `Project._convert_pointing_blocks` merges those into target windows whenever a database is opened or an archive imported; it does nothing once none are left.

## Your own FITS images

* `surveys/custom.py` reads only what a view needs: the part of the file the field covers, every n-th pixel when the view is coarser than the image, and of a cube only the planes asked for (`planes=(first, last)`, combined as mean, sum, median or maximum).
* The server does not make the picture. `GET /api/targets/{id}/fits/{name}.f32` returns the pixel values on the view's grid as 32-bit floats; `static/js/pixels.js` applies scale, levels and colors in the browser. A change of scale, levels or colors therefore never causes a request; a change of field or planes causes one. (`.png` still exists for the same pixels as a finished picture.)

## Adding an instrument

Implement the methods in `instruments/base.py` (`footprint`, `validate`, `bands`/`coverage`, `estimate`, `calibrations`, `describe`), add a YAML definition with sources and `verified` flags, and register it in `instruments/get_instrument`. Pages that read the instrument definition (`/api/instruments/{key}`) pick it up.
