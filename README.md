<p align="center"><img src="docs/logo/logo-512.png" width="120" alt="obsplan logo"></p>

# obsplan

A planner for Keck II / KCWI observing runs that runs in your browser, on your own computer. It covers target
visibility, instrument setups, IFU pointings on survey images, flux standards, the night schedule, Keck starlists,
finding charts and the observing log.

## Install

Needs Python 3.10 or later.

```bash
git clone https://github.com/YOUR-USERNAME/YOUR-REPO.git
cd YOUR-REPO
pip install -e .
```

## Start

```bash
obsplan serve
```

This opens http://127.0.0.1:8765. The first time, it asks where to keep your data. On the start page, **Load demo
run** gives you a filled-in example to explore.

## Using it

1. **Overview**: add the nights you were awarded.
2. **Instrument setups**: make your KCWI setups and exposure presets, and pick flux standards.
3. **Targets**: import a catalog or a Keck starlist, or add targets by name.
4. **A target's page**: place its pointings on the image and choose its setup and exposures.
5. **Schedule**: put pointings and standards on each night.
6. **Export run**: download starlists, finding charts and a printable plan for each night.

At the telescope, **Schedule → Tonight** has the clock, the checklist and what is next, and **Observing log** is
the night sheet. The moon button in the top bar switches red night mode. **Quick visibility** on the start page
checks any object on any night without making a run.

## Your data

Everything you create is kept in your data folder (default `~/obsplan-data`), never in this repository. It is
backed up there automatically while obsplan runs. **Settings** shows the locations and lets you download a run or
import one on another computer.

To move your data, stop obsplan, move the folder, and start with `obsplan serve --data NEW/PATH`.

## Options

| | |
|---|---|
| `obsplan serve --offline` | never use the network; images and lookups already downloaded keep working |
| `obsplan serve --port 9000` | use another port |
| `obsplan serve --no-browser` | don't open a browser window |

If survey images fail to download on a university or VPN network, **Settings → Connection → Test connection**
says why.

## Updating

```bash
git pull
pip install -e .
```

Your data folder is not touched.

## More

- `docs/verification.md`: where each instrument number comes from and what is not yet verified on sky.
- `docs/architecture.md`: how the code is organized.
- `pytest` runs the tests (`pip install -e ".[dev]"` first).
