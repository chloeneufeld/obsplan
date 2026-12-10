<p align="center"><img src="docs/logo/logo-512.png" width="120" alt="obsplan logo: a reticle with a rotated KCWI field over a galaxy"></p>

# obsplan: observing planner for Keck/KCWI

obsplan is a local, browser-based workspace for preparing and running a Keck II / KCWI (+KCRM) observing run, with
a Python library underneath for notebooks. It covers visibility, instrument setups and wavelength coverage, IFU
pointings on survey images, flux standards, the night schedule, Keck starlists, finding charts and the observing
log. It runs on your own computer and keeps your runs in a folder you choose.

## Install

Python 3.10 or later.

```bash
git clone <this repository> && cd observing-planner
pip install -e .                 # ".[dev]" adds what the tests need
```

## Quick start

```bash
obsplan demo        # loads a demo run: public dwarf galaxies on three made-up nights
obsplan serve       # opens http://127.0.0.1:8765 in your browser
```

The first `obsplan serve` asks where to keep your data.

## The workflow

| Step | Page | What you do |
|---|---|---|
| 1 | **Overview** | Name the run and add the nights you were awarded. It shows the time budget and a list of concrete problems to fix. |
| 2 | **Instrument setups** | Make the few KCWI setups you will reuse (slicer, gratings, wavelengths, binning) and check line coverage at your redshifts. Make exposure presets (blue and red exposures, sky pattern, overheads). Pick flux standards. |
| 3 | **Targets** | Import a catalog or a Keck starlist, or add targets by name (NED fills coordinates, velocity and distance). One plot shows every target for any night. |
| 4 | A target's page | Place its pointings on a Legacy Surveys, SDSS or GALEX image: drag, rotate, add sky pointings, build mosaics, measure. Choose its setup and exposures. See when it is up on each night. |
| 5 | **Schedule → Plan** | Put pointings and standards on each night and reorder them against the airmass curves. Blocks outside their limits are flagged. |
| 6 | **Export run** | Keck starlists (e.g. `2027mar09.lst`), finding charts, a printable plan per night. |

At the telescope, **Schedule → Tonight** shows the clock (site time, UT, LST), twilight times, time left, the
checklist of blocks, and for the next block its coordinates, PA, airmass now and at its end, and its starlist line.
The **Observing log** is the night sheet (setups, then every frame on the blue and red side); copy it into Google
Sheets, download a CSV or print it. The moon button in the top bar switches red night mode on and off.

**Quick visibility** on the start page checks any object on any night without making a run.

Words: a **pointing** is one IFU placement (science or sky); a target's planned time is what its pointings add up
to, overheads included.

## Where your data lives

Everything you create goes in your data folder (default `~/obsplan-data`), never in this repository:

```
obsplan-data/
  obsplan.sqlite            all runs
  backups/runs/*.json       one readable file per run, rewritten every 5 minutes while obsplan runs
  backups/snapshots/        database copies (hourly at most)
  backups/deleted/          a copy of every run you delete
  backups/upgrades/         a copy saved before an upgrade changes the database
  exports/                  starlists and charts
```

`~/.obsplan` holds only `config.json` (which data folder to use) and a cache of survey images and NED answers,
which is safe to delete.

| Command | |
|---|---|
| `obsplan where` | show every location |
| `obsplan data-dir PATH [--move]` | choose another data folder |
| `obsplan --data PATH serve` or `OBSPLAN_DATA=PATH` | use a folder for one session |
| `obsplan backup` | archive every run and snapshot the database now |
| `obsplan export-run RUN -o run.json` / `obsplan import-run run.json` | move a run between computers |
| `obsplan restore SNAPSHOT` | put back a whole database (the current one is kept) |

A synced folder (Dropbox, iCloud) works; don't open the same folder from two computers at once.

## Offline use

`obsplan serve --offline` (or `OBSPLAN_OFFLINE=1`) never touches the network. Cached images and NED results keep
working, and an uncached field shows a blank grid with the correct coordinates, so pointings can still be placed.

If image downloads fail with a certificate error on a university or VPN network: obsplan uses your computer's
certificates through the `truststore` package. If that is not enough, set `REQUESTS_CA_BUNDLE=/path/to/cert.pem`.
**Settings → Connection → Test connection** checks image and NED access.

## From a notebook

Everything the web app does is a Python call (see `examples/quickstart.ipynb`):

```python
import obsplan as op

vis = op.compute_visibility([dict(name="NGC4214", ra=183.91333, dec=36.32694)], "2027-03-09")
vis.summary()          # windows, when highest, best airmass
vis.plot()

kcwi = op.KCWI()
cfg = op.KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4950, red_grating="RH2", red_cwave=6600)
kcwi.coverage(cfg, z=291/299792.458, lines=["Hbeta", "OIII5007", "Halpha", "SII6716"])["lines"]
kcwi.recommend_standards(cfg, date="2027-03-09")[:5]
fp = kcwi.footprint(183.91333, 36.32694, pa=60, config=cfg)      # sky polygon of the field

p = op.Project()       # the same database the web app uses
run = p.list_runs()[0]
print(p.starlist(run["id"])["text"])
```

## Command line

| Command | What it does |
|---|---|
| `obsplan serve [--offline] [--port 8765]` | start the web app |
| `obsplan demo` | load the demo run |
| `obsplan visibility -d 2027-03-09 -t targets.csv --plot night.png` | observable windows and an airmass plot |
| `obsplan coverage --blue BM:4950 --red RH2:6600 --velocity 1105` | which lines land where |
| `obsplan standards --blue BH2:4400 --slicer small -d 2027-03-09` | rank flux standards for a setup and night |
| `obsplan resolve "NGC 4214"` | NED coordinates, cz and distance |
| `obsplan import RUN file.csv` (`--starlist`, `--dry-run`) | import targets or a starlist into a run |
| `obsplan starlist RUN --night 2027-03-09 -o 2027mar09.lst` | Keck starlist in scheduled order |
| `obsplan check-starlist my.lst` | check the Keck format and DRP standard names |
| `obsplan night-plan RUN --night 2027-03-09` | printable night plan |
| `obsplan charts RUN -o charts/` · `obsplan regions RUN -o fields.reg` | finding charts · DS9 regions |
| `obsplan verify-pa CUBE...` | check the position-angle convention against reduced cubes |

## Starlists

Starlists follow the [Keck format](https://www2.keck.hawaii.edu/observing/starlist.html) and are checked against it
on every export: plain ASCII, name in columns 1–16 (15 characters at most, made unique), `rotdest=<PA> rotmode=pa`,
`raoffset`/`decoffset` for offset stars, `vmag`/`pmra`/`pmdec` for standards. Two styles: **keck**
(`HH MM SS.SS +DD MM SS.S`, the documented pattern) and **precise** (four decimals, which avoids up to 0.08″ of
rounding and can matter with the small slicer).

## Flux standards

The KCWI DRP flux-calibrates only against its own reference spectra, and those are sampled very differently: some
stars have thousands of points, others about 30 across the optical. obsplan counts the reference points inside each
arm's band for your setup: **good** (20 or more), **sparse** (5 to 19) or **unusable**, then ranks usable stars by
how long they are observable. The DRP recognizes a standard only when `OBJECT` matches a reference file name, so
exported starlists use the DRP names. The table of 88 reference stars was built from KCWI_DRP commit `a0a736f` by
`scripts/build_kcwi_standards.py`.

## What is and isn't verified

Every instrument number in `src/obsplan/instruments/kcwi/definition.yaml` carries its source and a `verified` flag;
`docs/verification.md` has the full list. In short: the position-angle convention is verified on reduced data
(`obsplan verify-pa` re-checks it), KCRM grating values are lab-measured, bandpasses are a nominal model, and
overheads are planning estimates. Twilight times, airmass, footprint geometry and the browser's drag math are tested
against astropy and astroplan (`pytest`).

## Publishing your own copy

The repository holds only code, tests, docs, KCWI reference data and a demo run of public galaxies. Before pushing,
`python scripts/check_private.py` reads every file git would publish and fails on databases, home-folder paths, and
any word you list in `~/.obsplan/private_terms.txt` (target names, proposal IDs).

## Layout

```
src/obsplan/
  astronomy/      coordinates, footprints, visibility, emission lines
  observatories/  site definitions
  instruments/    KCWI: definition with sources, spectral model, standards, DRP reference data
  surveys/        Legacy Surveys, SDSS and GALEX cutouts with a cache
  resolvers/      NED
  catalog/        catalog and starlist import
  project/        database models and migrations, the Project service, backups, night sheet
  scheduler/      timeline validation
  exporters/      starlists, finding charts, DS9 regions, night plan
  web/            FastAPI app, Jinja templates, Alpine.js pages (Alpine and Plotly are vendored, so it works offline)
  examples/       the demo run
tests/  docs/  scripts/
```

Not planned: exposure-time calculators, automatic scheduling or target selection, telescope control, multi-user hosting.
