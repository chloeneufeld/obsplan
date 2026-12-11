"""KCWI + KCRM adapter: geometry, configuration validation, spectral coverage,
exposure-time bookkeeping, calibration planning and standard-star choice.

Quick use::

    from obsplan.instruments.kcwi import KCWI, KCWIConfig
    kcwi = KCWI()
    cfg = KCWIConfig(slicer="medium", blue_grating="BM", blue_cwave=4800,
                     red_grating="RM1", red_cwave=7250)
    kcwi.validate(cfg).ok
    kcwi.coverage(cfg)["bands"]           # {'blue': (4375, 5225), 'red': (6530, 7930)}
    fp = kcwi.footprint(183.9133, 36.3269, pa=60, config=cfg)
    kcwi.recommend_standards(cfg, date="2027-03-09")[:5]
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import cached_property
from pathlib import Path

import math
import yaml

from ..base import Validation
from ...astronomy.footprints import Footprint
from . import spectral, standards as _std

_HERE = Path(__file__).parent


@dataclass
class KCWIConfig:
    name: str = "default"
    slicer: str = "medium"
    blue_grating: str | None = "BM"
    blue_cwave: float | None = 4800.0
    red_grating: str | None = None
    red_cwave: float | None = None
    binning: str = "1x1"
    nas: bool = False
    blue_readout: str = "dual_slow"
    blue_pwave: float | None = None       # grating peak wavelength; blank = from the grating (BL: cwave - 300)
    red_pwave: float | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "KCWIConfig":
        fields = cls.__dataclass_fields__
        return cls(**{k: v for k, v in (d or {}).items() if k in fields})

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def state_key(self) -> str:
        """Identifies configurations that share calibrations (cf. DRP STATEID)."""
        parts = [self.slicer, self.blue_grating or "-", f"{self.blue_cwave or 0:.0f}",
                 self.red_grating or "-", f"{self.red_cwave or 0:.0f}", self.binning, "nas" if self.nas else "",
                 "" if self.blue_readout == "dual_slow" else self.blue_readout]
        return "/".join(p for p in parts if p)


SKY_PATTERNS = {
    "none": "no sky",
    "before": "sky before",
    "after": "sky after",
    "between": "sky between blocks",
    "around": "sky before, between and after",
}


def sequence(pattern: str, repeats: int, every: int = 1) -> list[str]:
    """Order of exposure blocks and sky visits, e.g. ``between`` x3 -> block, sky, block, sky, block."""
    R, k = max(int(repeats), 0), max(int(every or 1), 1)
    out = []
    if pattern in ("before", "around"):
        out.append("sky")
    for i in range(R):
        out.append("block")
        if pattern in ("between", "around") and i < R - 1 and (i + 1) % k == 0:
            out.append("sky")
    if pattern in ("after", "around") and R:
        out.append("sky")
    return out


def normalize_recipe(params: dict) -> dict:
    """Make a preset's sequence explicit.  Presets from before 0.6 had one block with the sky after it
    (``n_sky`` frames, ``sky_offsets`` trips); a simple-mode ``overhead_s`` covered everything.  The
    conversion keeps their total time exactly the same."""
    p = dict(params or {})
    if "sky_pattern" in p:
        return p
    nsky = int(p.get("n_sky") or 0)
    trips = int(p.get("sky_offsets") if p.get("sky_offsets") not in (None, "") else (1 if nsky else 0))
    p["repeats"] = int(p.get("repeats") or 1)
    p["sky_pattern"] = "after" if nsky and trips else "none"
    if nsky and trips > 1:
        p["sky_visits"] = trips
    if p.get("overhead_s") not in (None, ""):           # the old single overhead included acquisition and offsets
        p.setdefault("acquisition_s", 0)
        p.setdefault("offset_s", 0)
    p.pop("sky_offsets", None)
    return p


def recipe_steps(params: dict) -> list[dict]:
    """The steps of a step-by-step preset, cleaned up; ``[]`` for a preset described by a block and a sky pattern.

    A step is one stop in the sequence at a pointing: ``label``, ``kind`` ("science" or "sky"), and for each arm a
    number of exposures and their length (``blue_n`` x ``blue_s``, ``red_n`` x ``red_s``; 0 means the arm takes nothing).
    A science step may carry a dither, ``dither_a`` and ``dither_b`` in arcsec from the pointing center: east and north
    when the preset's ``dither_frame`` is "sky" (the default), along and across the slices when it is "slicer".
    """
    def num(s, k):
        try:
            return max(float(s.get(k) or 0), 0.0)
        except (TypeError, ValueError):
            return 0.0

    def signed(s, k):
        try:
            return float(s.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0
    frame = "slicer" if (params or {}).get("dither_frame") == "slicer" else "sky"
    out = []
    for i, s in enumerate((params or {}).get("steps") or []):
        if not isinstance(s, dict):
            continue
        kind = "sky" if s.get("kind") == "sky" else "science"
        st = dict(label=str(s.get("label") or "").strip() or ("Sky" if kind == "sky" else f"Step {i + 1}"), kind=kind,
                  blue_n=int(num(s, "blue_n")), blue_s=num(s, "blue_s"), red_n=int(num(s, "red_n")), red_s=num(s, "red_s"))
        for arm in ("blue", "red"):                      # "1 x 0 s" and "0 x 60 s" both mean: nothing on this arm
            if not st[f"{arm}_n"] or not st[f"{arm}_s"]:
                st[f"{arm}_n"], st[f"{arm}_s"] = 0, 0.0
        a, b = (signed(s, "dither_a"), signed(s, "dither_b")) if kind == "science" else (0.0, 0.0)
        st.update(dither_a=a, dither_b=b, dither_frame=frame, dither=dither_text(a, b, frame))
        out.append(st)
    return out


def dither_text(a: float, b: float, frame: str = "sky") -> str:
    """``1.5″ E, 0.5″ S`` (sky frame) or ``2″ along, -0.7″ across`` (slicer frame); empty for no dither."""
    if not a and not b:
        return ""
    if frame == "slicer":
        return ", ".join(f"{v:g}″ {w}" for v, w in ((a, "along"), (b, "across")) if v)
    return ", ".join(f"{abs(v):g}″ {pos if v > 0 else neg}" for v, pos, neg in ((a, "E", "W"), (b, "N", "S")) if v)


def dither_east_north(a: float, b: float, frame: str, pa_deg: float) -> tuple[float, float]:
    """A dither as arcsec east and north.  In the slicer frame, "along" is the slice axis (the direction of the
    position angle) and "across" is 90 degrees clockwise from it as drawn north-up, east-left -- the same axes the
    mosaic tool uses."""
    if frame != "slicer":
        return a, b
    t = math.radians(pa_deg or 0.0)
    return a * math.sin(t) + b * math.cos(t), a * math.cos(t) - b * math.sin(t)


def _arm_text(n: int, t: float) -> str:
    return "" if not n else f"{t:g} s" if n == 1 else f"{n} × {t:g} s"


def exposure_summary(params: dict, repeats: int | None = None) -> str:
    """e.g. ``3 × [blue 990 s + red 3×300 s], sky between (1×990 s)``; for a step-by-step preset, ``6 steps + 4 sky``."""
    p = normalize_recipe(params)
    R = int(repeats if repeats not in (None, "") else (p.get("repeats") or 1))
    steps = recipe_steps(p)
    if steps:
        nsky = sum(s["kind"] == "sky" for s in steps)
        txt = f"{len(steps) - nsky} step{'s' if len(steps) - nsky != 1 else ''}" + (f" + {nsky} sky" if nsky else "")
        return f"{R} × [{txt}]" if R != 1 else txt
    n, tb = int(p.get("n_exp") or 0), float(p.get("exptime_s") or 0)
    if not n or not tb:
        return ""
    nr, tr = int(p.get("n_red") or n), float(p.get("red_exptime_s") or tb)
    blk = f"{n}×{tb:g} s" if (nr, tr) == (n, tb) else f"blue {n}×{tb:g} s + red {nr}×{tr:g} s"
    out = (f"{R} × [{blk}]" if R != 1 else f"[{blk}]") if (nr, tr) != (n, tb) or R != 1 else blk
    nsky = int(p.get("n_sky") or 0)
    if nsky and p.get("sky_pattern", "none") != "none":
        ts = float(p.get("sky_exptime_s") or 0)
        every = int(p.get("sky_every") or 1)
        pat = SKY_PATTERNS.get(p["sky_pattern"], p["sky_pattern"])
        if p["sky_pattern"] in ("between", "around") and every > 1:
            pat += f" (every {every})"
        out += f", {pat}" + (f" ({nsky}×{ts:g} s)" if ts else "")
    return out


def _cfg(c) -> KCWIConfig:
    if isinstance(c, KCWIConfig):
        return c
    return KCWIConfig.from_dict(c or {})


class KCWI:
    key = "kcwi"

    @cached_property
    def definition(self) -> dict:
        return yaml.safe_load((_HERE / "definition.yaml").read_text())

    @property
    def version(self) -> str:
        return self.definition["version"]

    # ------------------------------------------------------------ geometry
    def slicer(self, name: str) -> dict:
        try:
            return self.definition["slicers"][name.lower()]
        except KeyError:
            raise KeyError(f"Unknown KCWI slicer {name!r}; choose large/medium/small") from None

    def field_size(self, slicer: str) -> tuple[float, float]:
        """(length along slices, width across slices) in arcsec."""
        s = self.slicer(slicer)
        return self.definition["geometry"]["slice_length_arcsec"], s["across_arcsec"]

    def n_slices(self, slicer: str) -> int:
        s = self.slicer(slicer)
        return int(round(s["across_arcsec"] / s["slice_width_arcsec"]))

    # ---- the three angles, kept distinct (see geometry in definition.yaml)
    def rotdest_for(self, slice_axis_pa: float) -> float:
        """Rotator destination (rotmode=pa) that puts the slice axis at ``slice_axis_pa`` (deg E of N)."""
        g = self.definition["geometry"]
        return (g.get("rotdest_sign", 1) * slice_axis_pa + g.get("rotdest_offset_deg", 0.0)) % 360.0

    def slice_axis_pa_for(self, rotdest: float) -> float:
        """Inverse of :meth:`rotdest_for`."""
        g = self.definition["geometry"]
        return ((rotdest - g.get("rotdest_offset_deg", 0.0)) * g.get("rotdest_sign", 1)) % 360.0

    def footprint_orientation(self, slice_axis_pa: float) -> float:
        """Sky PA of the footprint's 20.4\" (length) side."""
        g = self.definition["geometry"]
        return slice_axis_pa if g["pa_reference_axis"] == "slice_axis" else slice_axis_pa + 90.0

    def footprint(self, ra: float, dec: float, pa: float, config=None, label: str = "") -> Footprint:
        """Footprint for a pointing whose *slice axis* is at sky PA ``pa``."""
        cfg = _cfg(config)
        length, width = self.field_size(cfg.slicer)
        g = self.definition["geometry"]
        return Footprint(ra=ra, dec=dec, pa=self.footprint_orientation(pa), length_arcsec=length, width_arcsec=width,
                         n_slices=self.n_slices(cfg.slicer), label=label,
                         meta=dict(slicer=cfg.slicer, slice_axis_pa=pa % 360.0, rotdest=self.rotdest_for(pa),
                                   instrument="kcwi", definition_version=self.version,
                                   pa_convention_verified=g["pa_convention_verified"]))

    def pwave(self, config, arm: str = "blue"):
        """Peak (grating) wavelength for the night log: the configuration's own value, else the grating's
        known offset from the central wavelength (BL: 300 A below), else None (unknown)."""
        cfg = _cfg(config)
        own = cfg.blue_pwave if arm == "blue" else cfg.red_pwave
        if own not in (None, ""):
            return float(own)
        g, cw = (cfg.blue_grating, cfg.blue_cwave) if arm == "blue" else (cfg.red_grating, cfg.red_cwave)
        tab = self.definition["blue_gratings" if arm == "blue" else "red_gratings"]
        off = (tab.get(g) or {}).get("pwave_offset_A") if g else None
        return float(cw) + float(off) if off is not None and cw not in (None, "") else None

    def readouts(self, config) -> dict:
        """Per-exposure readout times (s) for a configuration, from Keck's overheads page."""
        cfg, oh = _cfg(config), self.overheads()
        k = 1 if cfg.binning == "2x2" else 0
        bm = oh["blue_readout_modes"].get(cfg.blue_readout) or oh["blue_readout_modes"]["dual_slow"]
        rm = oh["red_readout_modes"]["dual_slow"]
        return dict(blue_s=float(bm["s"][k]), red_s=float(rm["s"][k]) + float(oh.get("red_erase_s", 0)),
                    blue_mode=bm["label"], red_mode=rm["label"], red_erase_s=float(oh.get("red_erase_s", 0)))

    # ------------------------------------------------------------ validation / coverage
    def validate(self, config) -> Validation:
        cfg = _cfg(config)
        d = self.definition
        v = Validation()
        if cfg.slicer not in d["slicers"]:
            v.error("slicer", f"Unknown slicer {cfg.slicer!r}", "slicer")
        if not cfg.blue_grating and not cfg.red_grating:
            v.error("no_arm", "Configure at least one arm (blue and/or red grating)")
        bm = d["overheads_estimate"]["blue_readout_modes"].get(cfg.blue_readout)
        if bm is None:
            v.error("blue_readout", f"Unknown blue readout mode {cfg.blue_readout!r}", "blue_readout")
        elif bm.get("note", "").startswith("Keck:"):
            v.warn("blue_readout", f"Blue readout {bm['label'].lower()}: {bm['note'][6:]}", "blue_readout")
        if cfg.blue_grating:
            if cfg.blue_cwave is None:
                v.error("blue_cwave", "Blue central wavelength required", "blue_cwave")
            else:
                spectral.blue_band(d, cfg.blue_grating, float(cfg.blue_cwave), cfg.nas, v)
            g = d["blue_gratings"].get(cfg.blue_grating, {})
            if g and not g.get("verified"):
                v.warn("unverified", f"{cfg.blue_grating}: {g.get('note', 'values not yet verified by Keck')}")
        if cfg.red_grating:
            if cfg.red_cwave is None:
                v.error("red_cwave", "Red central wavelength required", "red_cwave")
            else:
                spectral.red_band(d, cfg.red_grating, float(cfg.red_cwave), v)
            v.warn("red_lab", "KCRM grating values are lab-measured (Keck: to be updated on sky)", "red_grating")
            if cfg.nas and not d["nod_and_shuffle"]["red_available"]:
                v.error("red_nas", "Nod-and-shuffle is not offered on the red arm", "nas")
        if cfg.binning not in d["binning_options"]:
            v.warn("binning", f"Binning {cfg.binning} not in {d['binning_options']}", "binning")
        if not d["geometry"]["pa_convention_verified"]:
            v.info("pa_convention", "The position-angle convention is not verified on sky.")
        return v

    def bands(self, config) -> dict:
        cfg = _cfg(config)
        d = self.definition
        out = {}
        if cfg.blue_grating and cfg.blue_cwave:
            out["blue"] = spectral.blue_band(d, cfg.blue_grating, float(cfg.blue_cwave), cfg.nas)
        if cfg.red_grating and cfg.red_cwave:
            out["red"] = spectral.red_band(d, cfg.red_grating, float(cfg.red_cwave))
        return {k: v for k, v in out.items() if v}

    def coverage(self, config, z: float = 0.0, lines=None, dv_kms: float = 300.0, margin_A: float = 20.0) -> dict:
        cfg = _cfg(config)
        bands = self.bands(cfg)
        return dict(config=cfg.to_dict(), bands=bands,
                    resolution=spectral.resolution_summary(self.definition, cfg.slicer, cfg.blue_grating,
                                                           cfg.red_grating, cfg.binning),
                    lines=spectral.line_coverage(bands, z, lines, dv_kms, margin_A,
                                                 self.definition.get("wavelength_convention", "air")),
                    model_note="Nominal bandpass model from the Keck configuration page; verify edges with the "
                               "official KCWI tools before relying on lines flagged 'edge'.",
                    validation=self.validate(cfg).to_dict(), definition_version=self.version)

    # ------------------------------------------------------------ time accounting
    def overheads(self) -> dict:
        return dict(self.definition["overheads_estimate"])

    normalize_recipe = staticmethod(normalize_recipe)
    exposure_summary = staticmethod(exposure_summary)
    recipe_steps = staticmethod(recipe_steps)
    dither_text = staticmethod(dither_text)
    dither_east_north = staticmethod(dither_east_north)
    sky_patterns = SKY_PATTERNS

    def estimate(self, recipe: dict, config=None, repeats: int | None = None) -> dict:
        """Elapsed time for an exposure preset.

        A preset describes one **exposure block** -- blue ``n_exp`` x ``exptime_s`` and red
        ``n_red`` x ``red_exptime_s`` taken together (the arms expose simultaneously, so the
        longer arm sets the block's length) -- repeated ``repeats`` times, with sky visits
        placed by ``sky_pattern``:

        ``none`` | ``before`` | ``after`` | ``between`` (after every ``sky_every`` blocks, not after
        the last) | ``around`` (before, between and after).  Each sky visit is ``n_sky`` x
        ``sky_exptime_s`` (red ``sky_red_exptime_s``) plus an offset there and back (``offset_s``).

        Overheads: ``acquisition_s`` once per visit; per block either the detailed readouts or,
        if ``overhead_s`` is set, that value instead (simple mode).  ``repeats`` (argument)
        overrides the preset's default, e.g. a pointing that needs more time.
        """
        cfg = _cfg(config)
        oh = self.overheads()
        r = normalize_recipe(recipe or {})
        R = max(int(repeats if repeats not in (None, "") else (r.get("repeats") or 1)), 0)
        n = int(r.get("n_exp", 1))
        tb = float(r.get("exptime_s", 0))
        tr = float(r.get("red_exptime_s") or tb)
        nr = int(r.get("n_red") or n)
        nsky = int(r.get("n_sky", 0))
        tsky_b = float(r.get("sky_exptime_s") or 0)
        tsky_r = float(r.get("sky_red_exptime_s") or tsky_b)
        ro = self.readouts(cfg)
        rob = float(r.get("readout_blue_s") or ro["blue_s"])
        ror = float(r.get("readout_red_s") or ro["red_s"])
        offset_s = float(r.get("offset_s") if r.get("offset_s") not in (None, "") else oh["offset_to_sky_s"])
        has_blue, has_red = bool(cfg.blue_grating), bool(cfg.red_grating)
        # per visit: acquisition, plus the slew -- except the part hidden behind the previous target's last readout
        # (the telescope moves while the detectors read out)
        last_ro = max(rob if has_blue else 0.0, ror if has_red else 0.0)
        slew = float(oh.get("slew_s", 0))
        acq_default = float(oh["acquisition_s"]) + max(0.0, slew - last_ro)
        acq = float(r.get("acquisition_s") if r.get("acquisition_s") not in (None, "") else acq_default)
        allowance = max(float(r.get("allowance_s") or 0), 0.0)       # per step: saturation checks, guider settling, ...
        steps = recipe_steps(r)
        if steps:
            return self._estimate_steps(steps, R, has_blue, has_red, rob, ror, acq, offset_s, float(r.get("extra_s", 0) or 0), allowance,
                                        dict(readout_blue_s=rob, readout_red_s=ror, offset_s=offset_s, acquisition_s=acq,
                                             acquisition_default_s=acq_default, acquisition_keck_s=float(oh["acquisition_s"]),
                                             slew_s=slew, slew_hidden_s=min(slew, last_ro), readout_blue_mode=ro["blue_mode"],
                                             readout_red_mode=ro["red_mode"], overheads_url=self.definition.get("overheads_url"),
                                             overheads_verified=bool(oh.get("verified"))))
        simple = r.get("overhead_s") not in (None, "")
        # one exposure block
        b_open = n * tb if has_blue else 0.0
        r_open = nr * tr if has_red else 0.0
        b_arm = n * (tb + rob) if has_blue else 0.0
        r_arm = nr * (tr + ror) if has_red else 0.0
        block_s = max(b_open, r_open) + float(r["overhead_s"]) if simple else max(b_arm, r_arm)
        block_ro = max(b_arm, r_arm) - max(b_open, r_open)                       # readouts in one block
        # one sky visit
        sb_open = nsky * tsky_b if has_blue else 0.0
        sr_open = nsky * tsky_r if has_red else 0.0
        sky_exp_s = max(sb_open, sr_open) if simple else max(nsky * (tsky_b + rob) if has_blue else 0.0,
                                                               nsky * (tsky_r + ror) if has_red else 0.0)
        seq = sequence(r.get("sky_pattern", "none"), R, int(r.get("sky_every") or 1)) if nsky else ["block"] * R
        if r.get("sky_visits") not in (None, "") and nsky:                    # explicit count (converted old presets)
            seq = ["block"] * R + ["sky"] * int(r["sky_visits"])
        V = seq.count("sky")
        sky_visit_s = sky_exp_s + 2 * offset_s
        extra = float(r.get("extra_s", 0) or 0)
        allow = allowance * len(seq)                                             # one allowance per block and per sky visit
        total = acq + R * block_s + V * sky_visit_s + extra + allow
        science_elapsed = R * block_s
        sky_elapsed = V * sky_exp_s
        offsets = V * 2 * offset_s
        shutter = R * max(b_open, r_open)
        sky_shutter = V * max(sb_open, sr_open)
        readout = (science_elapsed - shutter - (R * float(r["overhead_s"]) if simple else 0.0)) + (sky_elapsed - sky_shutter)
        # what the time is made of, for display: exposures + readouts + sky + offsets + acquisition (+ fixed overhead)
        parts = [("exposures", shutter), ("readout", readout), ("sky", sky_shutter), ("offsets to sky", offsets),
                 ("acquisition", acq), ("per-block overhead", R * float(r["overhead_s"]) if simple else 0.0),
                 ("allowance", allow), ("extra", extra)]
        return dict(
            parts=[dict(label=k, s=round(v, 1)) for k, v in parts if v > 0.05],
            total_s=round(total, 1),
            repeats=R, sky_visits=V, sequence=seq, block_s=round(block_s, 1), sky_visit_s=round(sky_visit_s, 1),
            allowance_s=round(allow, 1),
            breakdown=dict(acquisition_s=acq, science_elapsed_s=science_elapsed, sky_elapsed_s=sky_elapsed,
                           offsets_s=offsets, overhead_s=R * float(r["overhead_s"]) if simple else 0.0, extra_s=extra),
            overhead_total_s=round(total - R * max(b_open, r_open) - V * max(sb_open, sr_open), 1),
            detailed_overhead_s=round(block_ro, 1),
            integration=dict(blue_s=R * b_open, red_s=R * r_open, sky_blue_s=V * sb_open, sky_red_s=V * sr_open),
            arms=dict(blue_elapsed_s=R * b_arm, red_elapsed_s=R * r_arm),
            assumptions=dict(readout_blue_s=rob, readout_red_s=ror, offset_s=offset_s, acquisition_s=acq,
                             acquisition_default_s=acq_default, acquisition_keck_s=float(oh["acquisition_s"]),
                             slew_s=slew, slew_hidden_s=min(slew, last_ro), readout_blue_mode=ro["blue_mode"],
                             readout_red_mode=ro["red_mode"], overheads_url=self.definition.get("overheads_url"),
                             overheads_verified=bool(oh.get("verified"))),
        )

    @staticmethod
    def _estimate_steps(steps, R, has_blue, has_red, rob, ror, acq, offset_s, extra, allowance, assumptions) -> dict:
        """Time for a step-by-step preset.  The arms expose together, so a step lasts as long as its longer arm
        (exposures plus a readout each).  Consecutive sky steps are one visit to the sky position: an offset there
        and one back.  ``R`` repeats the whole list."""
        rows, visits, prev = [], 0, None
        tot = dict(sci_open=0.0, sky_open=0.0, readout=0.0, blue=0.0, red=0.0, sky_blue=0.0, sky_red=0.0)
        for s in steps:
            bn, rn = (s["blue_n"] if has_blue else 0), (s["red_n"] if has_red else 0)
            b_open, r_open = bn * s["blue_s"], rn * s["red_s"]
            t = max(bn * (s["blue_s"] + rob), rn * (s["red_s"] + ror))
            opened = max(b_open, r_open)
            sky = s["kind"] == "sky"
            rows.append(dict(label=s["label"], kind=s["kind"], blue=_arm_text(bn, s["blue_s"]), red=_arm_text(rn, s["red_s"]),
                             s=round(t, 1), dither=s["dither"], dither_a=s["dither_a"], dither_b=s["dither_b"],
                             dither_frame=s["dither_frame"]))
            tot["sky_open" if sky else "sci_open"] += opened
            tot["readout"] += t - opened
            tot["sky_blue" if sky else "blue"] += b_open
            tot["sky_red" if sky else "red"] += r_open
            if sky and prev != "sky":
                visits += 1
            prev = s["kind"]
        one = sum(x["s"] for x in rows)
        offsets = R * visits * 2 * offset_s
        allow = R * len(rows) * allowance
        total = acq + R * one + offsets + allow + extra
        parts = [("exposures", R * tot["sci_open"]), ("readout", R * tot["readout"]), ("sky", R * tot["sky_open"]),
                 ("offsets to sky", offsets), ("acquisition", acq), ("allowance", allow), ("extra", extra)]
        return dict(
            parts=[dict(label=k, s=round(v, 1)) for k, v in parts if v > 0.05],
            total_s=round(total, 1), steps=rows, steps_s=round(one, 1), allowance_s=round(allow, 1),
            repeats=R, sky_visits=R * visits, sequence=["sky" if s["kind"] == "sky" else "block" for s in steps] * R,
            block_s=round(one, 1), sky_visit_s=0.0,
            breakdown=dict(acquisition_s=acq, science_elapsed_s=R * (one - sum(x["s"] for x in rows if x["kind"] == "sky")),
                           sky_elapsed_s=R * sum(x["s"] for x in rows if x["kind"] == "sky"), offsets_s=offsets,
                           overhead_s=0.0, extra_s=extra),
            overhead_total_s=round(total - R * (tot["sci_open"] + tot["sky_open"]), 1),
            detailed_overhead_s=round(tot["readout"], 1),
            integration=dict(blue_s=R * tot["blue"], red_s=R * tot["red"], sky_blue_s=R * tot["sky_blue"], sky_red_s=R * tot["sky_red"]),
            arms=dict(blue_elapsed_s=0.0, red_elapsed_s=0.0),
            assumptions=assumptions,
        )

    # ------------------------------------------------------------ calibrations / standards
    def calibrations(self, configs) -> list[dict]:
        """Afternoon calibration tasks: one set per distinct configuration state."""
        typical = self.definition["calibrations_typical"]
        seen, out = {}, []
        for c in configs:
            cfg = _cfg(c)
            if cfg.state_key in seen:
                seen[cfg.state_key]["used_by"].append(cfg.name)
                continue
            frames = [dict(f) for f in typical["per_configuration"]]
            item = dict(state=cfg.state_key, configuration=cfg.to_dict(), used_by=[cfg.name],
                        frames=frames, duration_s=self.calibration_time(cfg, frames),
                        standards_required=typical["standards_per_configuration"],
                        verified=bool(typical.get("verified")))
            seen[cfg.state_key] = item
            out.append(item)
        return out

    def calibration_time(self, config, frames=None) -> float:
        """Afternoon calibration time for one configuration: each set runs through the CAL script
        (fixed time + exposures x slicer factor + readouts; the arms run together)."""
        cfg, typ = _cfg(config), self.definition["calibrations_typical"]
        ro = self.readouts(cfg)
        fac = float(typ.get("slicer_factor", {}).get(cfg.slicer, 1))
        bkey = (cfg.blue_grating or "")[:2] if cfg.blue_grating else None
        rkey = (cfg.red_grating or "")[:2] if cfg.red_grating else None
        total = 0.0
        for f in frames or typ["per_configuration"]:
            b = f.get("blue_n", f.get("count", 0)) * (f.get("blue_s", {}).get(bkey, 0) * fac + ro["blue_s"]) if bkey else 0.0
            r = f.get("red_n", f.get("count", 0)) * (f.get("red_s", {}).get(rkey, 0) * fac + ro["red_s"]) if rkey else 0.0
            total += float(typ.get("cal_script_s", 0)) + max(b, r)
        return round(total, 1)

    def recommend_standards(self, config, date: str | None = None, **kw) -> list[dict]:
        return _std.recommend_standards(self.bands(config), date=date, **kw)

    def describe(self) -> dict:
        d = self.definition
        return dict(key=self.key, name=d["name"], version=d["version"], verified_on=d["verified_on"],
                    sources=d["sources"], slicers=d["slicers"], blue_gratings=d["blue_gratings"],
                    red_gratings=d["red_gratings"], geometry=d["geometry"], dichroic=d["dichroic_cut_angstrom"],
                    binning=d["binning_options"], overheads=d["overheads_estimate"],
                    calibrations=d["calibrations_typical"], applicability=d["applicability"],
                    wavelength_convention=d.get("wavelength_convention", "air"), nod_and_shuffle=d["nod_and_shuffle"],
                    provenance=d.get("provenance", []),
                    provenance_summary=[dict(parameter=x["parameter"], status=x["status"], source_type=x["source_type"],
                                             empirical_validation=x["empirical_validation"],
                                             affects_planning=x.get("affects_planning", True)) for x in d.get("provenance", [])])


standards = _std
__all__ = ["KCWI", "KCWIConfig", "standards"]
