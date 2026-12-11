"""Validate a night's blocks over their *entire* intervals.

Hard errors (block the plan from being marked ready):
  * block outside the allocated window, overlapping another block;
  * target outside the telescope's pointing limits at any time inside the block (below the
    elevation limit, or above 89.5 deg in the zenith keyhole), Sun above the twilight limit.
Warnings: above your max airmass (still reachable), manual duration shorter than its recipe,
configuration change without slack, no standard for a configuration.
"""
from __future__ import annotations

from astropy.time import Time
import astropy.units as u

from ..astronomy.visibility import Constraints, check_interval, local_str, tok


def validate_blocks(blocks: list[dict], window: dict, site, constraints: Constraints, instrument,
                    standards_needed: dict | None = None) -> dict:
    ws, we = Time(window["start_utc"]), Time(window["end_utc"])
    placed = sorted([b for b in blocks if b.get("start_utc")], key=lambda b: b["start_utc"])
    results = {}
    oh = instrument.overheads()
    prev = None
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
        if prev is not None and b.get("effective_configuration_id") and prev.get("effective_configuration_id") \
                and b["effective_configuration_id"] != prev["effective_configuration_id"]:
            gap = (s - Time(prev["end_utc"])).to_value(u.s)
            if gap < oh["configuration_change_s"]:
                issues.append(dict(level="warning", code="config_change",
                                   message=f"setup changes from {prev.get('configuration_name')} with "
                                           f"{gap / 60:.0f} min slack (estimate {oh['configuration_change_s'] / 60:.0f} min)"))
        if b.get("ra") is not None and b["kind"] in ("science", "sky", "standard"):
            c = constraints.merged(b.get("target_constraints") or {})
            if b["kind"] == "standard":  # standards are routinely taken in twilight
                c = c.merged(dict(max_airmass=max(c.max_airmass, 2.0), twilight="civil"))
            for iss in check_interval(dict(ra=b["ra"], dec=b["dec"]), s, e, site, c):
                # the telescope's pointing limits (18-89.5 deg, incl. the zenith keyhole) are hard; your max
                # airmass is a preference (rising targets can be observed below it, down to the pointing limit)
                lvl = "warning" if iss["code"] == "airmass" else "error"
                issues.append(dict(level=lvl, code=iss["code"], message=iss["message"]))
        est = b.get("estimate")
        if est and not b.get("duration_from_recipe") and b["duration_s"] < est["total_s"] - 1:
            issues.append(dict(level="warning", code="short",
                               message=f"duration {b['duration_s'] / 60:.0f} min is shorter than its recipe ({est['total_s'] / 60:.0f} min)"))
        results[b["id"]] = issues
        prev = b
    night_issues = []
    for cid, ok in (standards_needed or {}).items():
        # reported only on the nights that use the setup, so the message can always name it
        names = sorted({b.get("configuration_name") or f"setup {cid}" for b in placed
                        if b["kind"] == "science" and b.get("effective_configuration_id") == cid})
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
                scheduled_h=round(used, 2), allocated_h=round(alloc, 2), available_h=round(alloc - used, 2),
                window=window)
