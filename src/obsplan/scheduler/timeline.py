"""Validate a night's blocks over their *entire* intervals.

Hard errors (block the plan from being marked ready):
  * block outside the allocated window, overlapping another block;
  * target outside the telescope's pointing limits at any time inside the block (below the
    elevation limit, or above 89.5 deg in the zenith keyhole), Sun above the twilight limit.
Warnings: above your max airmass (still reachable), a target whose windows add up to less than its
pointings' exposures need, no standard for a configuration.

Setup changes are not problems: they are listed (``switches``) so the plan shows where they fall and
roughly how long to allow for each.
"""
from __future__ import annotations

from astropy.time import Time
import astropy.units as u

from ..astronomy.visibility import Constraints, check_interval, local_str, tok


def validate_blocks(blocks: list[dict], window: dict, site, constraints: Constraints, instrument,
                    standards_needed: dict | None = None, target_windows: dict | None = None) -> dict:
    """``target_windows``: per ``window_key`` (a target, with the setup and pointings where a window has its own),
    the lengths (s) of those windows on every night of the plan; without it each window is compared with what it
    needs on its own."""
    ws, we = Time(window["start_utc"]), Time(window["end_utc"])
    placed = sorted([b for b in blocks if b.get("start_utc")], key=lambda b: b["start_utc"])
    results = {}
    change_s = float(instrument.overheads().get("configuration_change_s") or 0.0)
    prev, last_cfg, switches = None, None, []
    for b in placed:
        issues = []
        s, e = Time(b["start_utc"]), Time(b["end_utc"])
        if s < ws - 30 * u.s:
            issues.append(dict(level="error", code="before_window",
                               message=f"starts {((ws - s).to_value(u.min)):.0f} min before the allocation ({tok(ws)})"))
        if e > we + 30 * u.s:
            issues.append(dict(level="error", code="after_window",
                               message=f"ends {((e - we).to_value(u.min)):.0f} min after the allocation ({tok(we)})"))
        if prev is not None and s < Time(prev["end_utc"]) - 1 * u.s:
            issues.append(dict(level="error", code="overlap", message=f"overlaps {prev['label']}"))
        for k, (cid, name) in enumerate(b.get("configuration_sequence") or []):
            if last_cfg is not None and cid != last_cfg[0]:
                switches.append(dict(block_id=b["id"], label=b["label"], within=k > 0, from_name=last_cfg[1], to_name=name,
                                     at_utc=b["start_utc"] if k == 0 else None, minutes=round(change_s / 60)))
            last_cfg = (cid, name)
        if b.get("ra") is not None and b["kind"] in ("science", "sky", "standard"):
            c = constraints.merged(b.get("target_constraints") or {})
            if b["kind"] == "standard":  # standards are routinely taken in twilight
                c = c.merged(dict(max_airmass=max(c.max_airmass, 2.0), twilight="civil"))
            for iss in check_interval(dict(ra=b["ra"], dec=b["dec"]), s, e, site, c):
                # the telescope's pointing limits (18-89.5 deg, incl. the zenith keyhole) are hard; your max
                # airmass is a preference (rising targets can be observed below it, down to the pointing limit)
                lvl = "warning" if iss["code"] == "airmass" else "error"
                issues.append(dict(level=lvl, code=iss["code"], message=iss["message"]))
        if b.get("target_id") and b["kind"] == "science":
            need, n = b.get("needed_s"), b.get("n_science") or 0
            mine = (target_windows or {}).get(b.get("window_key", b["target_id"])) or [b["duration_s"]]
            have = sum(mine)
            pts = f"{n} pointing{'' if n == 1 else 's'}"
            if not n:
                issues.append(dict(level="warning", code="no_pointings", message="this target has no pointings yet"))
            elif need and have < 0.9 * need:          # the estimate is rough; only say so when it is clearly short
                what = f"this {have / 60:.0f} min window is" if len(mine) == 1 else f"its {len(mine)} windows add up to {have / 60:.0f} min,"
                issues.append(dict(level="warning", code="short",
                                   message=f"{what} shorter than the roughly {need / 60:.0f} min its {pts} need (exposures and overheads)"))
        results[b["id"]] = issues
        prev = b
    night_issues = []
    for cid, ok in (standards_needed or {}).items():
        # reported only on the nights that use the setup, so the message can always name it
        names = sorted({name for b in placed if b["kind"] == "science"
                        for c, name in b.get("configuration_sequence") or [] if c == cid})
        if not ok and names:
            night_issues.append(dict(level="warning", code="no_standard",
                                     message=f"No flux standard is scheduled on any night for the setup {', '.join(names)}"))
    used = sum(b["duration_s"] for b in placed) / 3600
    alloc = float(window.get("allocation_hours") or window["hours"])
    if used > alloc + 1e-6:
        night_issues.append(dict(level="error", code="over_allocation",
                                 message=f"{used:.2f} h scheduled > {alloc:.2f} h allocated"))
    gaps = []
    cur = ws
    for b in placed:
        s = Time(b["start_utc"])
        if (s - cur).to_value(u.min) > 5:
            gaps.append(dict(start_local=local_str(cur, site), end_local=local_str(s, site),
                             start_utc=cur.isot[:19] + "Z", end_utc=s.isot[:19] + "Z",
                             minutes=round((s - cur).to_value(u.min))))
        cur = max(cur, Time(b["end_utc"]), key=lambda t: t.jd)
    if (we - cur).to_value(u.min) > 5:
        gaps.append(dict(start_local=local_str(cur, site), end_local=local_str(we, site),
                         start_utc=cur.isot[:19] + "Z", end_utc=we.isot[:19] + "Z",
                         minutes=round((we - cur).to_value(u.min))))
    n_err = sum(1 for v in results.values() for i in v if i["level"] == "error") + \
        sum(1 for i in night_issues if i["level"] == "error")
    return dict(blocks=results, night=night_issues, gaps=gaps, n_errors=n_err,
                n_warnings=sum(1 for v in results.values() for i in v if i["level"] == "warning") +
                sum(1 for i in night_issues if i["level"] == "warning"),
                switches=switches, scheduled_h=round(used, 2), allocated_h=round(alloc, 2), available_h=round(alloc - used, 2),
                window=window)
