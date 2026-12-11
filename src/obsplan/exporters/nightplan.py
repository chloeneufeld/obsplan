"""Printable night plan: everything needed at the telescope on paper (or as a PDF from the browser).

The plan table says which target when (the windows you drew, with the setup changes between them); a section
per target then lists its pointings with the setup and the exposures you planned for each, as a reminder.

Served at ``/runs/<id>/print?night=<id>``.
"""
from __future__ import annotations

import datetime as dt
import re

import astropy.units as u
from astropy.time import Time

from ..astronomy.coords import format_dec, format_ra
from ..astronomy.visibility import night_times
from ..observatories import get_site


_TOKEN = re.compile(r"\[\[t:([0-9T:\-]+Z)\]\]")       # a time inside a validation message, shown in the site's zone


def _fmt(t: Time, tz) -> str:
    return t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).strftime("%H:%M")


def night_plan(p, run_id, night_id, schedule_id=None) -> dict:
    run = p.get_run(run_id)
    site = get_site(run["observatory"])
    idx, night = next((i, n) for i, n in enumerate(run["nights"], 1) if n["id"] == night_id)
    nt = night_times(night["date"], site)
    cons = p._constraints(run, site)
    w = p.night_window(night, site.key, cons.twilight)
    blocks = sorted((b for b in p.list_blocks(run_id, schedule_id, night_id=night_id) if b["start_utc"]),
                    key=lambda b: b["start_utc"])
    tz, utc = site.tz, dt.timezone.utc
    val = p.validate_night(run_id, night_id, schedule_id)
    before = {}                                  # setup changes that fall between two blocks, by the later block
    inside = {}                                  # ... and the ones between the pointings of one target
    for sw in val.get("switches") or []:
        (inside if sw["within"] else before).setdefault(sw["block_id"], []).append(sw)
    rows, targets = [], {}
    for k, b in enumerate(blocks, 1):
        st, en = Time(b["start_utc"]), Time(b["end_utc"])
        am0 = am1 = None
        if b.get("ra") is not None:
            am0, _ = p._airmass_at(b["ra"], b["dec"], st, site)
            am1, _ = p._airmass_at(b["ra"], b["dec"], en, site)
        lst = st.sidereal_time("apparent", longitude=site.longitude_deg * u.deg).hour
        need = b.get("needed_s")
        row = dict(n=k, id=b["id"], label=b["label"], kind=b["kind"], status=b["status"],
                   start_local=_fmt(st, tz), end_local=_fmt(en, tz), start_ut=_fmt(st, utc), end_ut=_fmt(en, utc),
                   lst=f"{int(lst):02d}:{int((lst % 1) * 60):02d}", minutes=round(b["duration_s"] / 60),
                   needed_min=round(need / 60) if need else None,
                   ra=format_ra(b["ra"], precision=2) if b.get("ra") is not None else "",
                   dec=format_dec(b["dec"], precision=1, plus=True) if b.get("dec") is not None else "",
                   config=b.get("configuration_name") or "", n_pointings=b.get("n_science"),
                   airmass=" → ".join(f"{a:.2f}" for a in (am0, am1) if a is not None),
                   notes=b.get("notes") or "", target_id=b.get("target_id"),
                   switches=[f"{x['from_name']} → {x['to_name']}" + (f" (allow about {x['minutes']} min)" if x["minutes"] else "")
                             for x in before.get(b["id"], [])],
                   warnings=[_TOKEN.sub(lambda m: _fmt(Time(m.group(1)), tz), i["message"]) for i in val["blocks"].get(b["id"], [])])
        rows.append(row)
        if b.get("target_id") and b["kind"] == "science":
            t = targets.get(b["target_id"])
            if t is None:
                full = p.get_target(b["target_id"])
                t = targets[b["target_id"]] = dict(
                    id=b["target_id"], name=b["label"], ra=row["ra"], dec=row["dec"], priority=b.get("priority"),
                    notes=full.get("notes") or "", windows=[], window_min=0, needed_min=row["needed_min"], config=row["config"],
                    setup_changes=[f"{x['from_name']} → {x['to_name']}" for x in inside.get(b["id"], [])],
                    pointings=[dict(q, ra_s=format_ra(q["ra"], precision=2), dec_s=format_dec(q["dec"], precision=1, plus=True),
                                    minutes=round(q["total_s"] / 60) if q.get("total_s") else None,
                                    steps=[f"{i}. {s['label']}: " + ", ".join(x for x in (
                                        s["blue"] and f"B {s['blue']}", s["red"] and f"R {s['red']}",
                                        s.get("dither") and f"dither {s.get('dither_sky') or s['dither']}") if x)
                                           for i, s in enumerate(q.get("steps") or [], 1)])
                               for q in b.get("pointings") or []])
            t["windows"].append(f"{row['start_local']}–{row['end_local']}")
            t["window_min"] += row["minutes"]
    for t in targets.values():
        t["short"] = bool(t["needed_min"] and t["window_min"] < t["needed_min"] - 1)
    T = lambda t: dict(local=_fmt(t, tz), ut=_fmt(t, utc))
    times = dict(sunset=T(nt.sunset), civil_end=T(nt.civil[0]), nautical_end=T(nt.nautical[0]),
                 astro_end=T(nt.astronomical[0]), astro_start=T(nt.astronomical[1]), nautical_start=T(nt.nautical[1]),
                 civil_start=T(nt.civil[1]), sunrise=T(nt.sunrise))
    cfg_used = {c for b in blocks if b["kind"] == "science" for c in b.get("configuration_ids") or []}
    cfgs = [c for c in p.list_configurations(run_id) if c["id"] in cfg_used]
    inst = p.instrument(run_id)
    cal = inst.calibrations([dict(c["params"], name=c["name"]) for c in cfgs]) if cfgs else []
    sl = p.starlist(run_id, night_id=night_id, comments=False)
    chart_targets = [dict(id=t["id"], name=t["name"]) for t in targets.values()]
    return dict(run=run, night=night, night_index=idx, site=site.to_dict(), tz_label=site.short + " " + _tzabbr(nt.midnight, tz),
                window=w, times=times, moon_pct=round(nt.moon_illumination * 100), lst_midnight=nt.lst_midnight_h,
                rows=rows, targets=list(targets.values()), scheduled_h=round(sum(b["duration_s"] for b in blocks) / 3600, 2),
                calibrations=cal, starlist=sl["text"], charts=chart_targets,
                generated=dt.datetime.now(utc).strftime("%Y-%m-%d %H:%M UT"))


def _tzabbr(t: Time, tz) -> str:
    return t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).tzname() or ""
