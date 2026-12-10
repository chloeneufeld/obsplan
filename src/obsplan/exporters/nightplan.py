"""Printable night plan: everything needed at the telescope on paper (or as a PDF from the browser).

The same template serves the web app (``/runs/<id>/print?night=<id>``) and
``obsplan night-plan``, which writes one self-contained HTML file with the
finding charts embedded; open it and print (or "Save as PDF").
"""
from __future__ import annotations

import base64
import datetime as dt
import io
from pathlib import Path

import astropy.units as u
from astropy.time import Time

from ..astronomy.coords import format_dec, format_ra
from ..astronomy.visibility import night_times
from ..observatories import get_site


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
    rows = []
    for k, b in enumerate(blocks, 1):
        st, en = Time(b["start_utc"]), Time(b["end_utc"])
        am0 = am1 = None
        if b.get("ra") is not None:
            am0, _ = p._airmass_at(b["ra"], b["dec"], st, site)
            am1, _ = p._airmass_at(b["ra"], b["dec"], en, site)
        lst = st.sidereal_time("apparent", longitude=site.longitude_deg * u.deg).hour
        rows.append(dict(n=k, id=b["id"], label=b["label"], kind=b["kind"], status=b["status"],
                         start_local=_fmt(st, tz), end_local=_fmt(en, tz), start_ut=_fmt(st, utc), end_ut=_fmt(en, utc),
                         lst=f"{int(lst):02d}:{int((lst % 1) * 60):02d}", minutes=round(b["duration_s"] / 60),
                         ra=format_ra(b["ra"], precision=2) if b.get("ra") is not None else "",
                         dec=format_dec(b["dec"], precision=1, plus=True) if b.get("dec") is not None else "",
                         pa=b.get("pa"), rotdest=b.get("rotdest"), config=b.get("configuration_name") or "",
                         exposures=b.get("exposure_summary") or b.get("recipe_name") or "",
                         airmass=" → ".join(f"{a:.2f}" for a in (am0, am1) if a is not None),
                         notes=b.get("notes") or "", target_id=b.get("target_id")))
    T = lambda t: dict(local=_fmt(t, tz), ut=_fmt(t, utc))
    times = dict(sunset=T(nt.sunset), civil_end=T(nt.civil[0]), nautical_end=T(nt.nautical[0]),
                 astro_end=T(nt.astronomical[0]), astro_start=T(nt.astronomical[1]), nautical_start=T(nt.nautical[1]),
                 civil_start=T(nt.civil[1]), sunrise=T(nt.sunrise))
    cfg_used = {b.get("effective_configuration_id") for b in blocks if b["kind"] == "science"}
    cfgs = [c for c in p.list_configurations(run_id) if c["id"] in cfg_used]
    inst = p.instrument(run_id)
    cal = inst.calibrations([dict(c["params"], name=c["name"]) for c in cfgs]) if cfgs else []
    sl = p.starlist(run_id, night_id=night_id, comments=False)
    chart_targets = []
    for r in rows:
        if r["target_id"] and r["kind"] == "science" and r["target_id"] not in [c["id"] for c in chart_targets]:
            chart_targets.append(dict(id=r["target_id"], name=r["label"].rsplit("_", 1)[0] if "_" in r["label"] else r["label"]))
    for c in chart_targets:
        c["name"] = p.get_target(c["id"])["name"]
    return dict(run=run, night=night, night_index=idx, site=site.to_dict(), tz_label=site.short + " " + _tzabbr(nt.midnight, tz),
                window=w, times=times, moon_pct=round(nt.moon_illumination * 100), lst_midnight=nt.lst_midnight_h,
                rows=rows, scheduled_h=round(sum(b["duration_s"] for b in blocks) / 3600, 2),
                calibrations=cal, starlist=sl["text"], charts=chart_targets,
                generated=dt.datetime.now(utc).strftime("%Y-%m-%d %H:%M UT"))


def _tzabbr(t: Time, tz) -> str:
    return t.to_datetime(timezone=dt.timezone.utc).astimezone(tz).tzname() or ""


def write_night_plan(p, run_id, night_id, path, charts=True) -> Path:
    """Self-contained HTML (finding charts embedded) for printing or saving as PDF."""
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    data = night_plan(p, run_id, night_id)
    if charts:
        for c in data["charts"]:
            buf = io.BytesIO()
            tmp = Path(path).with_suffix(f".chart{c['id']}.png")
            try:
                p.finding_chart(c["id"], path=tmp)
                c["src"] = "data:image/png;base64," + base64.b64encode(tmp.read_bytes()).decode()
            finally:
                tmp.unlink(missing_ok=True)
            del buf
    env = Environment(loader=FileSystemLoader(str(Path(__file__).parents[1] / "web" / "templates")),
                      autoescape=select_autoescape(["html"]))
    html = env.get_template("print/night_plan.html").render(d=data, standalone=True)
    Path(path).write_text(html, encoding="utf-8")
    return Path(path)
