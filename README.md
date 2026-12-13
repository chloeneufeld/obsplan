<p align="center"><img src="docs/logo/logo-512.png" width="120" alt="obsplan logo"></p>

# obsplan

A planner for observing runs (just Keck II / KCWI for now), covering target selection and visibility, instrument setups, pointings using Legacy images, standard star selection using Keck starlists, and a nightly schedule with finding charts and an observing log.

## Install

Needs Python 3.10 or later.

```bash
git clone https://github.com/chloeneufeld/obsplan.git
cd obsplan
pip install -e .
```

## Start

```bash
obsplan serve
```

This opens a browser window. The first time you run it, it will ask where to keep your data (default `~/obsplan-data`), where your data will be backed up automatically while obsplan runs. **Settings** shows where everything is kept. On the start page, **Load demo run** gives you a filled-in example to explore.

## Using obsplan

1. **Overview**: add your observing nights.
2. **Instrument setups**: make your instrument setups and exposure presets, and pick flux standards.
3. **Targets**: import a catalog or a Keck starlist, or add targets by name (with the NED name resolver), and check visibility.
4. **Individual target page**: place a target's pointings on the image (a survey image or your own FITS image) and choose its setup and exposures. Pointings can be imported from, and exported to, DS9 region files.
5. **Schedule**: stage the targets you are considering, then give each a window on a night (drag to move, drag an edge to lengthen or shorten), and add standards. Windows are rough, to the minute; the exposures you set on the pointings are a reminder in the plan, and you get a warning if a target's windows look too short for them.
6. **Export run**: download starlists, finding charts, and a printable plan for each night that lists every target's pointings, setups and planned exposures.

During your observing night, **Schedule → Tonight** has a clock, a checklist, and what is next, and **Observing log** contains a sheet for keeping track of your nightly log. **Quick visibility** on the start page lets you check any object on any night without making a run (similar to airmass.org functionality). 

## Options

 `obsplan serve --offline` | use without a network; requires pre-downloaded images and lookups 

 `obsplan serve --port 9000` | use another port 

 `obsplan serve --data NEW/PATH` | keep your data in another folder from now on (to move existing data, move the folder there first) 

## Updating

```bash
git pull
pip install -e .
```

(your data folder will not be affected)

## Acknowledgements

- Made using Claude Opus 5.5 / Fable 5.2.
- Images come from the [DESI Legacy Imaging Surveys](https://www.legacysurvey.org/) viewer, which also serves the SDSS and GALEX cutouts.
- Name lookups use the [NASA/IPAC Extragalactic Database (NED)](https://ned.ipac.caltech.edu/), which is funded by NASA and operated by the California Institute of Technology.
- Offset-star lists come from [Gaia DR3](https://www.cosmos.esa.int/gaia) through the [VizieR](https://vizier.cds.unistra.fr/) service at CDS. A lookup sends the field's coordinates and a radius, nothing else, and only when you open the offset-star list.
- Flux-standard reference spectra come from the [KCWI Data Reduction Pipeline](https://github.com/Keck-DataReductionPipelines/KCWI_DRP).
- Built on [astropy](https://www.astropy.org/) and [astroplan](https://astroplan.readthedocs.io/).

## License

MIT; see `LICENSE`.
