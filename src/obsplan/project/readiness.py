"""Planning reminders for the Overview: concrete, fixable problems computed from the run (never manual checkboxes)."""
from __future__ import annotations


def planning_reminders(p, run_id) -> list[dict]:
    """Short list of concrete problems to fix (shown on the Overview).

    Only things that are actually wrong or missing: no nights, targets without
    coordinates or pointings, invalid instrument setups, targets never up,
    blocks outside limits or overlapping, nights over their allocation, and a
    configuration used on a night without a flux standard.  Nothing here judges
    whether a plan is scientifically good.
    """
    run = p.get_run(run_id)
    rid = run_id
    L = lambda page, **q: f"/runs/{rid}/{page}" + ("?" + "&".join(f"{k}={v}" for k, v in q.items()) if q else "")
    out = []

    def add(text, link, items=(), level="warn"):
        items = list(items)
        out.append(dict(level=level, text=text, link=link, items=items[:6], more=max(len(items) - 6, 0)))

    plural = lambda n, one, many=None: f"{n} {one if n == 1 else (many or one + 's')}"
    if not run["nights"]:
        add("Add the nights you were awarded", L("overview"), level="info")
    targets = p.list_targets(rid)
    sci = [t for t in targets if t["kind"] == "science"]
    nocoord = [t for t in targets if t.get("ra") is None or t.get("dec") is None]
    if nocoord:
        add(f"{plural(len(nocoord), 'target')} {'has' if len(nocoord) == 1 else 'have'} no coordinates", L("targets"),
            [dict(label=t["name"], link=L("targets", target=t["id"])) for t in nocoord])
    pts = p.list_pointings(rid)
    nopt = [t for t in sci if t.get("ra") is not None and not any(x["target_id"] == t["id"] and x["role"] == "science" for x in pts)]
    if nopt:
        add(f"{plural(len(nopt), 'target')} {'has' if len(nopt) == 1 else 'have'} no pointings", L("targets"),
            [dict(label=t["name"], link=L("targets", target=t["id"])) for t in nopt])
    bad = [c for c in p.list_configurations(rid) if not c["validation"]["ok"]]
    if bad:
        add(f"{plural(len(bad), 'instrument setup')} {'is' if len(bad) == 1 else 'are'} not valid", L("instrument"),
            [dict(label=c["name"], link=L("instrument", tab="configs", config=c["id"])) for c in bad])
    if run["nights"] and sci:
        up = set()
        for n in run["nights"]:
            try:
                up |= {t.name for t in p.visibility(rid, n["id"], step_min=10).targets if t.usable_hours > 0}
            except Exception:
                continue
        never = [t for t in sci if t.get("ra") is not None and t["name"] not in up]
        if never:
            add(f"{plural(len(never), 'target')} {'is' if len(never) == 1 else 'are'} not observable on any of your nights",
                L("targets"), [dict(label=t["name"], link=L("targets", target=t["id"])) for t in never])
    for i, n in enumerate(run["nights"], 1):
        try:
            v = p.validate_night(rid, n["id"])
        except Exception:
            continue
        blocks = {b["id"]: b for b in p.list_blocks(rid, night_id=n["id"])}
        errs = []
        for bid, issues in v["blocks"].items():
            e = next((x for x in issues if x["level"] == "error"), None)
            if e and bid in blocks:
                errs.append(dict(label=blocks[bid]["label"], link=L("schedule", night=n["id"], block=bid), detail=e["message"]))
        if errs:
            add(f"Night {i}: {plural(len(errs), 'block')} outside {'its' if len(errs) == 1 else 'their'} limits or overlapping",
                L("schedule", night=n["id"]), errs)
        if v["scheduled_h"] > v["allocated_h"] + 0.01:
            add(f"Night {i} is over its time by {v['scheduled_h'] - v['allocated_h']:.1f} h", L("schedule", night=n["id"]))
        if any(x["code"] == "no_standard" for x in v["night"]):
            add(f"Night {i}: no flux standard for a configuration you use", L("schedule", night=n["id"]), level="info")
    return out
