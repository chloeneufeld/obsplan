"""Rebuild the bundled KCWI standard-star table from a KCWI_DRP checkout.

The KCWI DRP flux-calibrates against the reference spectra in
``kcwidrp/data/stds``.  Each reference file samples the star's SED at a
different set of wavelengths (CALSPEC stars are densely sampled, Oke-style
stars may have only ~30 points across the whole optical range), so the
usefulness of a standard depends on the wavelength window of the
configuration being calibrated.  This script records, for every reference
file, its coordinates (from the DRP's own ``kcwi_stds_starlist.txt``) and
its sample wavelengths so the planner can count reference points inside any
configuration's bandpass.

Usage::

    git clone --depth 1 --filter=blob:none --sparse \
        https://github.com/Keck-DataReductionPipelines/KCWI_DRP.git
    cd KCWI_DRP && git sparse-checkout set kcwidrp/data/stds && cd ..
    python scripts/build_kcwi_standards.py KCWI_DRP

Writes ``src/obsplan/instruments/kcwi/data/standards.json`` and
``standards_wave.npz`` (and the reference flux at those samples in ``standards_flux.npz``,
for the quick-look plot).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
import astropy.units as u

WMIN, WMAX = 3000.0, 11500.0  # keep samples spanning KCWI+KCRM (with margin)


def parse_starlist(path: Path) -> dict:
    out = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        body, _, comment = line.partition("#")
        tok = body.split()
        name = tok[0]
        ra = " ".join(tok[1:4])
        dec = " ".join(tok[4:7])
        # tolerant keyword parse: one DRP line lacks a space ("vmag=13.061pmra=0.0759")
        kw = dict(re.findall(r"([A-Za-z]+)=([-+]?[0-9.]+|[A-Za-z]+)", " ".join(tok[8:])))
        c = SkyCoord(ra, dec, unit=(u.hourangle, u.deg))
        ctoks = comment.split()
        out[name] = dict(
            ra_deg=round(float(c.ra.deg), 7),
            dec_deg=round(float(c.dec.deg), 7),
            vmag=float(kw["vmag"]) if "vmag" in kw else None,
            pmra_s_per_yr=float(kw.get("pmra", 0.0)),
            pmdec_arcsec_per_yr=float(kw.get("pmdec", 0.0)),
            sptype=" ".join(ctoks[1:]) if len(ctoks) > 1 else "",
            starlist_line=line.rstrip(),
        )
    return out


def main(drp_root: str) -> None:
    root = Path(drp_root)
    stds = root / "kcwidrp" / "data" / "stds"
    try:
        commit = subprocess.check_output(["git", "-C", str(root), "log", "-1", "--format=%H %cI"], text=True).strip()
    except Exception:
        commit = "unknown"
    starlist = parse_starlist(stds / "kcwi_stds_starlist.txt")

    stars, waves, fluxes = [], {}, {}
    for f in sorted(stds.glob("*.fits")):
        name = f.stem
        with fits.open(f) as hdul:
            tab = hdul[1].data
            wave = np.asarray(tab["WAVELENGTH"], dtype=float)
            flux = np.asarray(tab["FLUX"], dtype=float) if "FLUX" in tab.columns.names else np.full(wave.shape, np.nan)
            fwhm = np.asarray(tab["FWHM"], dtype=float) if "FWHM" in tab.columns.names else None
        good = np.isfinite(wave)
        order = np.argsort(wave[good])
        wave = wave[good][order]
        flux = flux[good][order]
        fwhm = fwhm[good][order] if fwhm is not None else None
        sel = (wave >= WMIN) & (wave <= WMAX)
        wk = wave[sel]
        dw = np.diff(wk)
        lmsk = stds / f"{name}.lmsk"
        masks = []
        if lmsk.exists():
            for ln in lmsk.read_text().split("\n"):
                p = ln.split()
                if len(p) >= 2:
                    masks.append([float(p[0]), float(p[1])])
        meta = starlist.get(name)
        stars.append(
            dict(
                name=name,
                **(meta or dict(ra_deg=None, dec_deg=None, vmag=None, pmra_s_per_yr=0.0,
                                pmdec_arcsec_per_yr=0.0, sptype="", starlist_line="")),
                in_drp_starlist=meta is not None,
                ref_wmin=round(float(wave.min()), 2),
                ref_wmax=round(float(wave.max()), 2),
                n_samples_kcwi=int(sel.sum()),
                median_dw_kcwi=round(float(np.median(dw)), 3) if dw.size else None,
                median_fwhm_kcwi=(round(float(np.nanmedian(fwhm[sel])), 3)
                                  if fwhm is not None and sel.any() else None),
                line_masks=masks,
            )
        )
        waves[name] = wk.astype(np.float32)
        fluxes[name] = flux[sel].astype(np.float32)

    outdir = Path(__file__).resolve().parents[1] / "src" / "obsplan" / "instruments" / "kcwi" / "data"
    outdir.mkdir(parents=True, exist_ok=True)
    payload = dict(
        source="https://github.com/Keck-DataReductionPipelines/KCWI_DRP/tree/master/kcwidrp/data/stds",
        source_commit=commit,
        built=dt.date.today().isoformat(),
        selection_rule=("KCWI DRP calibration docs: choose a star whose reference spectrum covers the "
                        "configuration's wavelength range and is well sampled; at least 5 reference "
                        "points in range (crude calibration). https://kcwi-drp.readthedocs.io/en/latest/calibration.html"),
        name_matching=("DRP treats a frame as a standard when OBJECT (or TARGNAME), lowercased with spaces "
                       "removed, matches a reference file name, e.g. 'Feige 34' -> feige34."),
        wavelength_window_kept=[WMIN, WMAX],
        stars=stars,
    )
    (outdir / "standards.json").write_text(json.dumps(payload, indent=1))
    np.savez_compressed(outdir / "standards_wave.npz", **waves)
    np.savez_compressed(outdir / "standards_flux.npz", **fluxes)     # same samples as standards_wave.npz
    print(f"wrote {len(stars)} standards from {commit}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "KCWI_DRP")
