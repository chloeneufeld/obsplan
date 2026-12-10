"""KCWI flux-standard selection driven by the DRP's reference spectra.

The KCWI DRP calibrates with the reference spectra shipped in
``kcwidrp/data/stds``.  Those spectra are sampled very differently
(CALSPEC stars: thousands of points; Oke-style stars: 29-60 points across
the optical), so whether a star is usable depends on the configuration's
bandpass.  The DRP documentation asks for a star that *covers* the
configuration's wavelength range and is *well sampled*, with at least five
reference points in range for even a crude calibration; high-resolution
(narrow) configurations therefore need densely sampled stars.

Classification per arm (thresholds are obsplan's, documented here):

  * ``unusable`` — reference does not span the band, or < 5 points in it
  * ``sparse``   — 5-19 points in the band (crude calibration)
  * ``good``     — >= 20 points in the band

The DRP identifies a standard by OBJECT (or TARGNAME) lowercased with
spaces removed matching a reference file name, so starlist names must be
the reference names exactly (e.g. ``feige34``).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import numpy as np

_DATA = Path(__file__).parent / "data"
MIN_POINTS = 5
GOOD_POINTS = 20
STATUS_RANK = {"good": 0, "sparse": 1, "unusable": 2}


@lru_cache
def load_standards() -> dict:
    meta = json.loads((_DATA / "standards.json").read_text())
    waves = np.load(_DATA / "standards_wave.npz")
    for s in meta["stars"]:
        s["_wave"] = waves[s["name"]].astype(float)
    return meta


def drp_name(name: str) -> str:
    """The normalization the DRP applies to OBJECT before matching."""
    return str(name).lower().replace(" ", "")


def standard_names() -> list[str]:
    return [s["name"] for s in load_standards()["stars"]]


@lru_cache
def aliases() -> dict:
    """Other names given in the DRP starlist comments ('DA3 =l970-30') -> reference name."""
    out = {}
    for s in load_standards()["stars"]:
        for m in re.findall(r"=\s*([^=?#]+)", s.get("sptype", "")):
            out[drp_name(m.strip())] = s["name"]
    return out


def get_standard(name: str) -> dict:
    """Look up a DRP standard by reference name or by an alias from the DRP starlist."""
    n = drp_name(name)
    n = n if n in set(standard_names()) else aliases().get(n, n)
    for s in load_standards()["stars"]:
        if s["name"] == n:
            return s
    raise KeyError(f"{name!r} has no KCWI DRP reference spectrum")


def evaluate_band(star: dict, band: tuple[float, float]) -> dict:
    lo, hi = band
    w = star["_wave"]
    inband = w[(w >= lo) & (w <= hi)]
    n = int(inband.size)
    spans = bool(star["ref_wmin"] <= lo and star["ref_wmax"] >= hi)
    # largest gap between consecutive reference points (incl. band edges)
    pts = np.concatenate([[lo], inband, [hi]])
    max_gap = float(np.max(np.diff(pts))) if pts.size > 1 else hi - lo
    if not spans or n < MIN_POINTS:
        status = "unusable"
    elif n < GOOD_POINTS:
        status = "sparse"
    else:
        status = "good"
    masks = [m for m in star.get("line_masks", []) if m[1] >= lo and m[0] <= hi]
    return dict(band=[round(lo, 1), round(hi, 1)], n_points=n, spans_band=spans,
                max_gap_A=round(max_gap, 1), status=status, line_masks_in_band=masks)


def evaluate_standard(star: dict, bands: dict) -> dict:
    arms = {arm: evaluate_band(star, b) for arm, b in bands.items() if b}
    worst = max((a["status"] for a in arms.values()), key=lambda s: STATUS_RANK[s], default="unusable")
    return dict(name=star["name"], ra=star["ra_deg"], dec=star["dec_deg"], vmag=star["vmag"],
                sptype=star["sptype"], ref_range=[star["ref_wmin"], star["ref_wmax"]],
                median_dw_A=star["median_dw_kcwi"], arms=arms, status=worst,
                starlist_line=star["starlist_line"],
                pmra_s_per_yr=star["pmra_s_per_yr"], pmdec_arcsec_per_yr=star["pmdec_arcsec_per_yr"])


def recommend_standards(bands: dict, date: str | None = None, site="keck2", max_airmass: float = 1.6,
                        twilight: str = "nautical", at_utc: str | None = None, include_unusable: bool = False,
                        limit: int | None = None, tz=None, phase: str | None = None) -> list[dict]:
    """Rank DRP standards for a configuration's bands and (optionally) a night.

    Ordering: sampling status (good > sparse), then observability on the
    night (hours at airmass <= ``max_airmass``), then airmass at ``at_utc``
    if given, then number of reference points.  With ``phase`` = ``start``,
    ``middle`` or ``end``, stars are ranked by their airmass at that point of
    the night (evening twilight, midpoint, morning twilight) instead.

    With a date, each row also has ``phase_airmass`` ({start, middle, end}),
    ``good_phases`` (those within ``max_airmass``) and ``best_phase``.
    """
    stars = load_standards()["stars"]
    rows = [evaluate_standard(s, bands) for s in stars]
    if not include_unusable:
        rows = [r for r in rows if r["status"] != "unusable"]
    if date and rows:
        from astropy.time import Time
        from ...astronomy.visibility import compute_visibility, Constraints, local_str
        vis = compute_visibility([dict(name=r["name"], ra=r["ra"], dec=r["dec"]) for r in rows], date, site,
                                 Constraints(max_airmass=max_airmass, twilight=twilight), step_min=10)
        for r, tv in zip(rows, vis.targets):
            r["usable_hours"] = round(tv.usable_hours, 2)
            r["best_airmass"] = None if not np.isfinite(tv.best_airmass) else round(tv.best_airmass, 2)
            r["transit_local"] = local_str(tv.transit, vis.site, tz=tz) if tv.transit is not None else None
            r["transit_utc"] = tv.transit.isot[:19] + "Z" if tv.transit is not None else None
            r["windows"] = [dict(start_local=local_str(i.start, vis.site, tz=tz), end_local=local_str(i.end, vis.site, tz=tz),
                                 start_utc=i.start.isot[:19] + "Z", end_utc=i.end.isot[:19] + "Z")
                            for i in tv.intervals]
            if at_utc:
                k = int(np.argmin(np.abs(vis.times.jd - Time(at_utc).jd)))
                am = float(tv.airmass[k])
                r["airmass_at_time"] = round(am, 2) if np.isfinite(am) and am < 10 else None
            # airmass at the start (evening twilight), middle and end (morning twilight) of the night
            w0, w1 = vis.night.window(twilight)
            mid = Time((w0.jd + w1.jd) / 2, format="jd", scale="utc")
            ph = {}
            for key_, tt in (("start", w0), ("middle", mid), ("end", w1)):
                k = int(np.argmin(np.abs(vis.times.jd - tt.jd)))
                a = float(tv.airmass[k])
                ph[key_] = round(a, 2) if np.isfinite(a) and 1 <= a < 10 and tv.altitude[k] > 0 else None
            r["phase_airmass"] = ph
            r["phase_utc"] = dict(start=w0.isot[:19] + "Z", middle=mid.isot[:19] + "Z", end=w1.isot[:19] + "Z")
            good = {k_: v for k_, v in ph.items() if v is not None and v <= max_airmass}
            r["good_phases"] = [k_ for k_ in ("start", "middle", "end") if k_ in good]
            r["best_phase"] = min(good, key=good.get) if good else None
    def key(r):
        npts = sum(a["n_points"] for a in r["arms"].values())
        vis_h = r.get("usable_hours", 1.0)
        am_t = r.get("airmass_at_time") or 9.9
        if phase in ("start", "middle", "end"):
            am_t = (r.get("phase_airmass") or {}).get(phase) or 9.9
            return (STATUS_RANK[r["status"]], 0 if am_t <= max_airmass else 1, am_t, -npts)
        return (STATUS_RANK[r["status"]], 0 if vis_h > 0 else 1, am_t if at_utc else -vis_h, -npts)
    rows.sort(key=key)
    return rows[:limit] if limit else rows


def check_names(names) -> list[dict]:
    """Which starlist names will (not) be recognized by the DRP as standards.

    ``rename_to`` is set when the star *is* in the DRP library but under
    another name: the DRP only matches OBJECT against reference file names,
    so the starlist entry must use ``rename_to``.
    """
    known, al = set(standard_names()), aliases()
    out = []
    for n in names:
        k = drp_name(n)
        out.append(dict(name=n, drp_name=k, has_reference=k in known, rename_to=al.get(k) if k not in known else None))
    return out


# ---------------------------------------------------------------------------- DRP quick-look plots
_PLOTS = Path(__file__).parent / "data" / "stds_png"
_DEFAULT_AXES = dict(w=640, h=480, x4000=131, x11000=576, left=80, right=576, top=58, bottom=427)


def plot_info(name: str) -> dict:
    """The KCWI DRP's own plot of a reference spectrum (flux vs wavelength, samples marked) and its axis calibration.

    Plots are bundled from ``kcwidrp/data/stds/*.png`` (see ``scripts/fetch_kcwi_std_plots.py``).
    Pixel x of wavelength L: ``x4000 + (L - 4000) * (x11000 - x4000) / 7000``.
    """
    st = get_standard(name)
    path = _PLOTS / f"{st['name']}.png"
    try:
        axes = json.loads((_PLOTS / "axes.json").read_text()).get(st["name"], _DEFAULT_AXES)
    except (OSError, ValueError):
        axes = _DEFAULT_AXES
    return dict(name=st["name"], path=path if path.exists() else None, axes=axes,
                source="KCWI_DRP kcwidrp/data/stds/" + st["name"] + ".png")
