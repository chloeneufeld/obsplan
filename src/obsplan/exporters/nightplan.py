"""Printable night plan: everything needed at the telescope on paper (or as a PDF from the browser).

Kept short, to be followed during the night: the night at a glance (a picture and the sunset / twilight times), the
plan (which target when, in the site's time, UT and a zone of your choosing, with notes and warnings apart), then
each target with its pointings beside its finding chart.

Served at ``/runs/<id>/print?night=<id>&tz=<IANA zone>``.
"""
from __future__ import annotations

import datetime as dt
import re

from astropy.time import Time

from ..astronomy.coords import format_dec, format_ra
from ..astronomy.visibility import night_times
from ..observatories import get_site


_TOKEN = re.compile(r"\[\[t:([0-9T:\-]+Z)\]\]")       # a time inside a validation message, shown in the site's zone


def _fmt(t: Time, tz) -> str:
    return t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).strftime("%H:%M")


def _brief(issue: dict, b: dict, tz) -> str:
    """A validation message as it is printed: times in the site's zone, and the short-window warning in a few words."""
    if issue.get("code") == "short" and b.get("needed_s"):
        return f"window short: pointings need about {round(b['needed_s'] / 60)} min"
    return _TOKEN.sub(lambda m: _fmt(Time(m.group(1)), tz), issue["message"])


_SETUP_KEYS = {"slicer", "blue_grating", "blue_cwave", "red_grating", "red_cwave", "binning", "blue_readout", "red_readout", "name"}


def _setup(cfg: dict, inst) -> dict:
    """A configuration as it is entered at the telescope: slicer; per arm the grating, central and peak wavelength
    and the readout; binning; the wavelengths covered; anything else it holds, as it is stored."""
    from ..project.nightlog import setup_from_config
    p = cfg.get("params") or {}
    row = setup_from_config(p, "", inst)
    band = lambda arm: "–".join(f"{v:.0f}" for v in (cfg.get("bands") or {}).get(arm) or ())
    nice = lambda v: ("yes" if v else "no") if isinstance(v, bool) else str(v).replace("_", " ") if v not in (None, "") else ""
    try:                                         # the readout modes in force (the instrument's default where none is chosen)
        ro = inst.readouts(p)
    except Exception:
        ro = {}
    return dict(name=cfg["name"], slicer=row["slicer"], binning=p.get("binning") or "1x1",
                blue=dict(grating=row["blue_grating"], cwave=row["cwave_b"], pwave=row["pwave_b"], readout=ro.get("blue_mode") or nice(p.get("blue_readout")), band=band("blue")),
                red=dict(grating=row["red_grating"], cwave=row["cwave_r"], pwave=row["pwave_r"], readout=ro.get("red_mode") or nice(p.get("red_readout")), band=band("red")),
                other=[f"{k.replace('_', ' ')}: {nice(v)}" for k, v in p.items() if k not in _SETUP_KEYS and v not in (None, "", [], {}, False)],
                notes=(cfg.get("notes") or "").strip())


def _zone(name):
    """A time zone by IANA name, or ``None`` when it is missing or unknown."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name) if name else None
    except Exception:
        return None


def night_plan(p, run_id, night_id, schedule_id=None, tz_name: str | None = None, figure: bool = True) -> dict:
    """``tz_name``: a third time zone to give every time in (IANA name, e.g. where the observer is), next to the
    site's and UT; left out when it is not given or is the same as one of those."""
    run = p.get_run(run_id)
    site = get_site(run["observatory"])
    idx, night = next((i, n) for i, n in enumerate(run["nights"], 1) if n["id"] == night_id)
    nt = night_times(night["date"], site)
    cons = p._constraints(run, site)
    w = p.night_window(night, site.key, cons.twilight)
    blocks = sorted((b for b in p.list_blocks(run_id, schedule_id, night_id=night_id) if b["start_utc"]),
                    key=lambda b: b["start_utc"])
    tz, utc = site.tz, dt.timezone.utc
    mid = nt.midnight.to_datetime(timezone=utc)
    zones = [dict(key="site", label=f"{site.short} ({_tzabbr(nt.midnight, tz)})", tz=tz), dict(key="ut", label="UT", tz=utc)]
    extra = _zone(tz_name)
    if extra is not None and mid.astimezone(extra).utcoffset() not in (mid.astimezone(tz).utcoffset(), dt.timedelta(0)):
        city = tz_name.split("/")[-1].replace("_", " ")
        zones.append(dict(key="extra", label=f"{city} ({_tzabbr(nt.midnight, extra)})", tz=extra))
    span = lambda a, b: [f"{_fmt(a, z['tz'])}–{_fmt(b, z['tz'])}" for z in zones]
    val = p.validate_night(run_id, night_id, schedule_id)
    before = {}                                  # setup changes that fall between two blocks, by the later block
    for sw in val.get("switches") or []:
        if not sw["within"]:
            before.setdefault(sw["block_id"], []).append(sw)
    rows, targets, standards = [], {}, {}
    for b in blocks:
        st, en = Time(b["start_utc"]), Time(b["end_utc"])
        am0 = am1 = None
        if b.get("ra") is not None:
            am0, _ = p._airmass_at(b["ra"], b["dec"], st, site)
            am1, _ = p._airmass_at(b["ra"], b["dec"], en, site)
        row = dict(id=b["id"], label=b["label"], kind=b["kind"], status=b["status"], times=span(st, en),
                   minutes=round(b["duration_s"] / 60), config=b.get("configuration_name") or "",
                   ra=format_ra(b["ra"], precision=2) if b.get("ra") is not None else "",
                   dec=format_dec(b["dec"], precision=1, plus=True) if b.get("dec") is not None else "",
                   airmass=" → ".join(f"{a:.2f}" for a in (am0, am1) if a is not None),
                   notes=b.get("notes") or "", target_id=b.get("target_id"),
                   switches=[f"{x['from_name']} → {x['to_name']}" for x in before.get(b["id"], [])],
                   warnings=[_brief(i, b, tz) for i in val["blocks"].get(b["id"], [])])
        rows.append(row)
        if b.get("target_id") and b["kind"] == "science":
            t = targets.get(b["window_key"])             # a window with its own setup or pointings is listed apart
            if t is None:
                full = p.get_target(b["target_id"])
                pts = [dict(q, ra_s=format_ra(q["ra"], precision=2), dec_s=format_dec(q["dec"], precision=1, plus=True),
                            steps=[f"{i}. {s['label']}: " + ", ".join(x for x in (
                                s["blue"] and f"B {s['blue']}", s["red"] and f"R {s['red']}",
                                s.get("dither") and f"dither {s.get('dither_sky') or s['dither']}") if x)
                                   for i, s in enumerate(q.get("steps") or [], 1)])
                       for q in b.get("pointings") or []]
                first = {}                                  # the same step-by-step exposures are written out once
                for q in pts:
                    key = tuple(q["steps"])
                    q["same_as"] = first.get(key) if key else None
                    first.setdefault(key, q["name"])
                t = targets[b["window_key"]] = dict(
                    id=b["target_id"], name=b["label"], ra=row["ra"], dec=row["dec"], notes=(full.get("notes") or "").strip(),
                    windows=[], window_notes=[], pointings=pts, has_notes=any(q.get("notes") for q in pts),
                    setup=row["config"] if b.get("setup_id") else "",
                    chart=not any(x["id"] == b["target_id"] for x in targets.values()))      # the chart once per target
            t["windows"].append(row["times"][0])
            if row["notes"].strip():                     # what you wrote on the window itself, with the target's own notes
                t["window_notes"].append(dict(when=row["times"][0], text=row["notes"].strip()))
        elif b["kind"] == "standard" and b.get("standard_name"):
            s = standards.get(b["standard_name"].lower())
            if s is None:
                from ..instruments.kcwi.standards import get_standard
                try:
                    st0 = get_standard(b["standard_name"])
                except KeyError:
                    st0 = {}
                try:
                    line = p.block_starlist_line(b["id"])
                except Exception:
                    line = ""
                s = standards[b["standard_name"].lower()] = dict(
                    name=b["label"], ra=row["ra"], dec=row["dec"], vmag=st0.get("vmag"), sptype=st0.get("sptype") or st0.get("type") or "",
                    windows=[], setups=[], window_notes=[], starlist=line)
            s["windows"].append(row["times"][0])
            if row["config"] and row["config"] not in s["setups"]:
                s["setups"].append(row["config"])
            if row["notes"].strip():
                s["window_notes"].append(dict(when=row["times"][0], text=row["notes"].strip()))
    events = [("Sunset", nt.sunset), ("12° twilight", nt.nautical[0]), ("18° twilight", nt.astronomical[0]),
              ("18° twilight", nt.astronomical[1]), ("12° twilight", nt.nautical[1]), ("Sunrise", nt.sunrise)]
    times = dict(names=[n for n, _ in events], rows=[dict(label=z["label"], values=[_fmt(t, z["tz"]) for _, t in events]) for z in zones])
    cfg_used = {c for b in blocks if b["kind"] == "science" for c in b.get("configuration_ids") or []}
    cfgs = [c for c in p.list_configurations(run_id) if c["id"] in cfg_used]
    inst = p.instrument(run_id)
    # every setup of the night (science and standards) in the order it is first needed, with what is typed in at the telescope
    order = list(dict.fromkeys(c for b in blocks if b["kind"] in ("science", "standard") for c in b.get("configuration_ids") or []))
    by_id = {c["id"]: c for c in p.list_configurations(run_id, current_only=False)}
    setups = [_setup(by_id[c], inst) for c in order if c in by_id]
    cal = inst.calibrations([dict(c["params"], name=c["name"]) for c in cfgs]) if cfgs else []
    sl = p.starlist(run_id, night_id=night_id, comments=False)
    fig = ""
    if figure and blocks:
        from .nightfig import night_figure
        try:
            vis = p.visibility(run_id, night_id, kinds=("science", "standard", "sky"), step_min=5.0,
                               target_ids=sorted({t["id"] for t in targets.values()}) or [-1],
                               standards=[b["standard_name"] for b in blocks if b.get("standard_name")])
            fig = night_figure(vis, blocks, w, cons.max_airmass, {b["label"]: b.get("color") for b in blocks if b["kind"] == "science"})
        except Exception:                        # the plan is still worth printing without its picture
            fig = ""
    return dict(run=run, night=night, night_index=idx, site=site.to_dict(), zones=[z["label"] for z in zones],
                tz_name=tz_name if len(zones) > 2 else "", window=w, times=times, moon_pct=round(nt.moon_illumination * 100),
                rows=rows, targets=list(targets.values()), standards=list(standards.values()), scheduled_h=round(sum(b["duration_s"] for b in blocks) / 3600, 2),
                any_warnings=any(r["warnings"] for r in rows), figure=fig, setups=setups,
                setup_notes=any(s["notes"] for s in setups),
                calibrations=cal, starlist=sl["text"],
                generated=dt.datetime.now(utc).strftime("%Y-%m-%d %H:%M UT"))


def _tzabbr(t: Time, tz) -> str:
    return t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).tzname() or ""
