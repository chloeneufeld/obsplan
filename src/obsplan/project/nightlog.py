"""The observing-night sheet: what you fill in at the telescope, frame by frame.

Same layout as the usual KCWI night spreadsheet:

    2025 Feb 28 | Keck II / KCWI
    Observers: ...
    Target Type | Slicer | Blue Grating | PwaveB | CwaveB | FilterB | BinningB | Red Grating | PwaveR | CwaveR | BinningR
    TARGET | Blue: Frame # | Exptime | PA | UT Time | Obs Type | Notes | Red: Frame # | Exptime | Notes

Rows are plain dicts; a row with ``kind == "separator"`` is the gray divider bar.
Nothing here reads FITS files: it is the hand-kept log.
"""
from __future__ import annotations

import csv
import datetime as dt
import io

from sqlalchemy import select

from .models import NightLog

SETUP_FIELDS = ["target_type", "slicer", "blue_grating", "pwave_b", "cwave_b", "filter_b", "binning_b",
                "red_grating", "pwave_r", "cwave_r", "binning_r"]
SETUP_LABELS = ["Target Type", "Slicer", "Blue Grating", "PwaveB", "CwaveB", "FilterB", "BinningB",
                "Red Grating", "PwaveR", "CwaveR", "BinningR"]
ROW_FIELDS = ["target", "b_frame", "b_exptime", "pa", "ut", "obs_type", "b_notes", "r_frame", "r_exptime", "r_notes"]
ROW_LABELS = ["TARGET", "Frame #", "Exptime", "PA", "UT Time", "Obs Type", "Notes", "Frame #", "Exptime", "Notes"]


def _s(v):
    if v is None or v == "":
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def setup_from_config(params: dict, target_type: str = "", inst=None) -> dict:
    """One setup row of the sheet from a configuration (PwaveB from the grating, e.g. BL: CwaveB - 300 A)."""
    p = params or {}
    pw = (lambda arm: inst.pwave(p, arm)) if inst is not None and hasattr(inst, "pwave") else (lambda arm: None)
    blue, red = p.get("blue_grating") or "", p.get("red_grating") or ""
    return dict(target_type=target_type, slicer=(p.get("slicer") or "").capitalize(),
                blue_grating=blue, pwave_b=_s(pw("blue")) if blue else "", cwave_b=_s(p.get("blue_cwave")) if blue else "",
                filter_b="", binning_b=(p.get("binning") or "1x1") if blue else "",
                red_grating=red, pwave_r=_s(pw("red")) if red else "",
                cwave_r=_s(p.get("red_cwave")) if red else "", binning_r=(p.get("binning") or "1x1") if red else "")


def _blank_row(**kw):
    r = {k: "" for k in ROW_FIELDS}
    r.update(kind="row")
    r.update({k: _s(v) for k, v in kw.items()})
    return r


def _ser(n: NightLog) -> dict:
    return dict(id=n.id, run_id=n.run_id, night_id=n.night_id, observers=n.observers or "", telescope=n.telescope or "",
                setups=list(n.setups or []), rows=list(n.rows or []), revision=n.revision)


def _night_blocks(p, run_id, night_id):
    return sorted((b for b in p.list_blocks(run_id, night_id=night_id) if b["start_utc"]), key=lambda b: b["start_utc"])


def default_setups(p, run_id, night_id, scope: str = "night") -> list[dict]:
    """Setup rows from the configurations used on the night, in the order first used ("night"; all current
    configurations if none is scheduled), or from every current configuration ("all")."""
    inst = p.instrument(run_id)
    cfgs = {c["id"]: c for c in p.list_configurations(run_id, current_only=False)}
    if scope == "all":
        cur = [c for c in p.list_configurations(run_id)]
        return [setup_from_config(c["params"], "", inst) for c in cur] or [setup_from_config({})]
    used = []
    for b in _night_blocks(p, run_id, night_id):
        cid = b.get("effective_configuration_id")
        if b["kind"] == "science" and cid in cfgs and cid not in used:
            used.append(cid)
    if not used:
        d = next((c for c in cfgs.values() if c.get("is_default")), None) or next(iter(cfgs.values()), None)
        used = [d["id"]] if d else []
    groups = {}
    for b in _night_blocks(p, run_id, night_id):
        if b["kind"] == "science" and b.get("effective_configuration_id") in used:
            g = None
            if b.get("target_id"):
                g = p.get_target(b["target_id"]).get("group")
            groups.setdefault(b["effective_configuration_id"], g)
    return [setup_from_config(cfgs[c]["params"], groups.get(c) or "", inst) for c in used] or [setup_from_config({})]


def get_log(p, run_id, night_id) -> dict:
    run = p.get_run(run_id)
    night = next(n for n in run["nights"] if n["id"] == night_id)
    with p.session() as s:
        n = s.execute(select(NightLog).where(NightLog.night_id == night_id)).scalar_one_or_none()
        if n is None:
            n = NightLog(run_id=run_id, night_id=night_id, observers=run.get("observers") or "",
                         telescope=_telescope(p, run), setups=default_setups(p, run_id, night_id), rows=[])
            s.add(n)
            s.flush()
        out = _ser(n)
    out["date"] = night["date"]
    out["title_date"] = dt.date.fromisoformat(night["date"]).strftime("%Y %b %d")
    return out


def _telescope(p, run) -> str:
    from ..observatories import get_site
    site = get_site(run["observatory"])
    return f"{site.short} / {run['instrument'].upper()}"


def save_log(p, night_id, revision=None, **fields) -> dict:
    from .service import StaleRevision
    with p.session() as s:
        n = s.execute(select(NightLog).where(NightLog.night_id == night_id)).scalar_one_or_none()
        if n is None:
            raise KeyError(f"no log for night {night_id}")
        if revision is not None and int(revision) != n.revision:
            raise StaleRevision("observing log", n.revision)
        for k in ("observers", "telescope"):
            if k in fields:
                setattr(n, k, fields[k])
        if "setups" in fields:
            n.setups = [{f: _s(r.get(f)) for f in SETUP_FIELDS} for r in fields["setups"]]
        if "rows" in fields:
            rows = []
            for r in fields["rows"]:
                if r.get("kind") == "separator":
                    rows.append(dict(kind="separator", target=_s(r.get("target"))))
                else:
                    d = {f: _s(r.get(f)) for f in ROW_FIELDS}
                    d["kind"] = "row"
                    rows.append(d)
            n.rows = rows
        n.revision += 1
        return _ser(n)


def rows_from_plan(p, run_id, night_id) -> list[dict]:
    """One row per planned exposure (science and sky), standards and calibrations, in the night's order."""
    rows = []
    recipes = {r["id"]: r for r in p.list_recipes(run_id)}
    pts = {x["id"]: x for x in p.list_pointings(run_id)}
    cfgs = {c["id"]: c for c in p.list_configurations(run_id, current_only=False)}
    blocks = _night_blocks(p, run_id, night_id)
    used = [b.get("effective_configuration_id") for b in blocks if b["kind"] in ("science", "sky")]
    several = len({c for c in used if c is not None}) > 1
    cur_cfg = None
    for b in blocks:
        cid = b.get("effective_configuration_id")
        if several and b["kind"] in ("science", "sky") and cid is not None and cid != cur_cfg:
            cur_cfg = cid
            rows.append(dict(kind="separator", target=_cfg_title(cfgs.get(cid))))
        if b["kind"] == "calibration":
            rows.append(_blank_row(target=b["label"] or "calibrations", obs_type="cal"))
            continue
        if b["kind"] == "buffer":
            continue
        if b["kind"] == "standard":
            rows.append(_blank_row(target=b["label"], obs_type="std", pa=b.get("pa") if b.get("pa") is not None else ""))
            continue
        rp = (recipes.get(b.get("effective_recipe_id")) or {}).get("params", {})
        inst = p.instrument(run_id)
        rp = inst.normalize_recipe(rp) if hasattr(inst, "normalize_recipe") else rp
        n_exp = int(rp.get("n_exp") or 1)
        tb = rp.get("exptime_s") or ""
        tr = rp.get("red_exptime_s") or tb
        nr = int(rp.get("n_red") or n_exp)
        name = b.get("pointing_name") or b["label"]
        pa = b.get("pa")
        role = "sky" if b["kind"] == "sky" else "sci"
        seq = (b.get("estimate") or {}).get("sequence") or ["block"] * int(rp.get("repeats") or 1)
        sky_name = None
        if role == "sci" and "sky" in seq:
            p_ = pts.get(b.get("pointing_id")) or {}
            sky_name = pts[p_["sky_ids"][0]]["name"] if p_.get("sky_ids") and p_["sky_ids"][0] in pts else f"{name}_sky"
        first = True
        steps = inst.recipe_steps(rp) if hasattr(inst, "recipe_steps") else []
        if steps:                                         # a step-by-step preset: one row per exposure of each step
            for _ in range(int((b.get("estimate") or {}).get("repeats") or 1)):
                for s in steps:
                    sky = s["kind"] == "sky" and role == "sci"
                    n = max(s["blue_n"], 1 if s["red_n"] else 0)
                    note = f"{s['red_n']} red per {s['blue_n']} blue" if s["red_n"] and s["blue_n"] and s["red_n"] != s["blue_n"] else ""
                    for k in range(n):
                        rows.append(_blank_row(target=sky_name if sky else name, b_exptime=s["blue_s"] if s["blue_n"] else "",
                                               r_exptime=s["red_s"] if s["red_n"] else "", pa=pa if first or sky else "",
                                               obs_type="sky" if sky else role,
                                               b_notes=(s["label"] + (f" ({s['dither']})" if s["dither"] else "")) if k == 0 else "",
                                               r_notes=note if k == 0 else ""))
                        first = False
            continue
        red_note = f"{nr} red per blue" if nr != n_exp and n_exp else ""
        for step in seq:
            if step == "sky":
                for _ in range(int(rp.get("n_sky") or 1)):
                    rows.append(_blank_row(target=sky_name, b_exptime=rp.get("sky_exptime_s") or "",
                                           r_exptime=rp.get("sky_red_exptime_s") or rp.get("sky_exptime_s") or "",
                                           pa=pa, obs_type="sky"))
                continue
            for _ in range(n_exp):
                rows.append(_blank_row(target=name, b_exptime=tb, r_exptime=tr, pa=pa if first else "", obs_type=role,
                                       r_notes=red_note if first else ""))
                first = False
    return rows


def _cfg_title(c) -> str:
    """Divider text for a configuration change, e.g. "BL 4550 / RL 7150 (medium)"."""
    if not c:
        return ""
    q = c.get("params") or {}
    arms = [f"{q[g]} {_s(q.get(w))}" for g, w in (("blue_grating", "blue_cwave"), ("red_grating", "red_cwave")) if q.get(g)]
    return " / ".join(arms) + (f" ({q.get('slicer')})" if q.get("slicer") else "")


def to_table(log: dict) -> list[list[str]]:
    out = [[f"{log['title_date']}  |  {log['telescope']}"], [f"Observers: {log['observers']}"], [],
           SETUP_LABELS]
    for r in log["setups"]:
        out.append([r.get(f, "") for f in SETUP_FIELDS])
    out += [[], ["", "Blue side", "", "", "", "", "", "Red side"], ROW_LABELS]
    for r in log["rows"]:
        if r.get("kind") == "separator":
            out.append([r.get("target", "") or "—"])
        else:
            out.append([r.get(f, "") for f in ROW_FIELDS])
    return out


def to_csv(log: dict, delimiter=",") -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    for row in to_table(log):
        w.writerow(row)
    return buf.getvalue()
