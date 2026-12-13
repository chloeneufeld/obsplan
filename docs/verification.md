# Verification log

What each number and convention rests on, and what still needs to be confirmed before you rely on it. Update this file and the `verified` flags in the YAML definitions together.

## KCWI / KCRM (`src/obsplan/instruments/kcwi/definition.yaml`, version 2026.12.08)

| Item | Source | Status |
|---|---|---|
| Slicer fields: 33×20.4″, 16.5×20.4″, 8.4×20.4″ | Keck configurations page, table | verified (the page text says 1.39″ / 0.7″ slices and "20 arcsec"; the table values are used) |
| Slice widths 1.35 / 0.69 / 0.35″; 24 slices | same | verified (24 = width / slice width) |
| **PA convention**: rotdest = E of N angle of the 20.4″ slice axis | KCWI planning convention (`w=20.4″`, `theta=PA`) | **verified** on reduced KCWI data |
| Blue R, dispersion, total range, instantaneous width, NAS width | configurations page | verified, except BH1 ("forthcoming") |
| Blue band model: centered, mean of the quoted instantaneous width | obsplan model | approximate; no detector-edge vignetting |
| Red R (lower limits), dispersion, ranges, cwave → range examples | configurations page (lab values) | **not verified on sky** (Keck) |
| Red band model: linear interpolation between Keck's two examples | obsplan model | exact at the examples, approximate elsewhere; extrapolation is flagged |
| RH4 dispersion | page gives 0.28–0.33 Å/px | midpoint 0.305 used |
| Dichroic cut 5600 Å | configurations page | verified |
| Red NAS not offered | configurations page (2023B) | check for your semester |
| Binning options 1×1, 2×2 | not on the page | observer to confirm |
| Wavelength convention: air | assumption | confirm against your DRP settings |
| Overheads (readout 170/53 s blue, 90/30 s + 13 s erase red; acquisition 2 min; config changes) | Keck's estimated-overheads page; slew (hidden behind the last readout), sky offset 60 s and standard block 900 s are assumptions | **estimates**: refine from logs |
| Afternoon calibration counts | typical values | **estimates**: confirm with your support astronomer |

## Standards (`instruments/kcwi/data/`)

* Built from KCWI_DRP `kcwidrp/data/stds`, commit `a0a736fa12c74ed42f29c0a4635902905fe58d70` (2026-10-22). It holds 88 reference spectra, each with coordinates from the DRP's `kcwi_stds_starlist.txt`.
* One DRP starlist line is malformed (`l745-46a … vmag=13.061pmra=0.0759`, no space). The builder parses it tolerantly.
* Sampling thresholds (good ≥ 20 points, sparse 5–19, unusable < 5 or band not spanned) are obsplan's. The minimum of 5 and the advice to prefer dense sampling come from the DRP calibration docs.
* Aliases are taken from the DRP starlist comments (`=l970-30`, `=GD 279`, …).

## Site (`observatories/sites.yaml`)

* Keck II: lat 19.82636°, lon −155.47502°, h = 4160 m (astropy site registry values).
* Elevation limits are 18° (low) and 88.5° (zenith keyhole, soft warning). These are **planning defaults**; confirm them against current Keck documentation.

## Starlist format

Rules come from https://www2.keck.hawaii.edu/observing/starlist.html: name in columns 1–16 (≤ 15 characters), RA from column 17, `-00` for declinations between 0 and −1, no spaces around `=`, `pmra` in s/yr, `pmdec` in ″/yr, `raoffset`/`decoffset` in ″ (+ is E/N). The writer reproduces existing precise-style starlist lines byte for byte (see `tests/test_catalog_starlist.py`). An offset star's line carries the star's coordinates and the move from the star to the pointing, with the comment form of Keck's examples; the arithmetic is tested (`tests/test_blocks.py`), the Gaia lookup itself was written without network access and is **not yet run against VizieR**.

## Network services (not exercised during development)

* NED object lookup via `astroquery.ipac.ned.Ned.query_object`. Distances come from `https://ned.ipac.caltech.edu/NED::API/DistancesOfObject` (median of the metric distances). The VOTable parsing is defensive about column names and has **not been tested against a live response**. The Hubble-flow fallback is labeled.
* Legacy Surveys cutouts: `https://www.legacysurvey.org/viewer/cutout.fits?ra&dec&layer&pixscale&size&bands=grz`. Band order is read from `BANDn` header keywords.

## Independent numerical checks (pytest)

* Twilight / sunset times vs astroplan: |Δ| < 60 s on three dates.
* Airmass vs astroplan AltAz sec z: rtol 1e-4.
* Footprint corners vs astropy TAN WCS: < 1 µas; side lengths exactly 20.4″ × width.
* Browser TAN math (`static/js/app.js`) vs astropy WCS, including rotated CD and Dec = 85°: < 1e-6 px.

## Browser clock

* Browser LST uses the Meeus GMST formula and agrees with astropy's mean sidereal time to < 1 s.
