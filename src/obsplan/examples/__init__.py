"""Bundled demo run: public, illustrative data only.

``load_demo(project)`` creates a run "KCWI demo" with three nights, a small catalog of
well-known nearby star-forming dwarf galaxies (``demo/targets.csv``, positions approximate) and
pointings from three made-up starlists, plus two configurations, every target staged and a scheduled first night so every
page of the web app has something to show.  Nothing here needs the network, and nothing in it comes
from a real observing program.
"""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).parent / "demo"

NIGHTS = ["2027-03-09", "2027-03-23", "2027-04-06"]
# targets with a window on the first night, in order, and how long each window is (minutes).  Rough on purpose:
# two are shorter than their pointings need, so the schedule shows what that looks like.
NIGHT1 = {"He2-10": 100, "I_Zw_18": 90, "NGC4214": 225, "NGC4449": 175}
STARLISTS = ["starlist_night1.txt", "starlist_night2.txt", "starlist_night3.txt"]


def load_demo(project, name: str = "KCWI demo") -> dict:
    run = project.create_run(
        name, semester="2027A", observatory="keck2", instrument="kcwi",
        science_goals="Demo: ionized gas in nearby star-forming dwarf galaxies.",
        constraints=dict(max_airmass=2.0, twilight="nautical"),
        default_config=dict(name="BM 4950 / RH2 6600", slicer="medium", blue_grating="BM", blue_cwave=4950.0,
                            red_grating="RH2", red_cwave=6600.0, binning="1x1"))
    rid = run["id"]
    project.add_configuration(rid, "BL 4550 / RL 7150 (low-res)",
                              dict(slicer="medium", blue_grating="BL", blue_cwave=4550.0,
                                   red_grating="RL", red_cwave=7150.0, binning="2x2"))
    nights = [project.add_night(rid, d) for d in NIGHTS]
    reports = {"targets": project.import_targets(rid, HERE / "targets.csv")}
    for d, fn in zip(NIGHTS, STARLISTS):
        reports[d] = project.import_starlist(rid, (HERE / fn).read_text(), on_conflict="rename")
    for t in project.list_targets(rid, kind="science"):
        if t["name"] in ("NGC4214", "He2-10", "I_Zw_18", "NGC4449"):
            project.update_target(t["id"], lines=["Hbeta", "OIII5007", "Halpha", "NII6583", "SII6716"])
    # stage every science target and give four of them a window on night 1, between two flux standards
    project.stage_targets(rid)
    blocks = {b["label"]: b for b in project.list_blocks(rid)}
    n1 = nights[0]["id"]
    order = [project.add_block(rid, kind="standard", standard_name="g191b2b", night_id=n1, label="g191b2b")["id"]]
    for lbl, minutes in NIGHT1.items():
        if lbl in blocks:
            project.update_block(blocks[lbl]["id"], duration_s=minutes * 60)
            order.append(blocks[lbl]["id"])
    order.append(project.add_block(rid, kind="standard", standard_name="hz44", night_id=n1, label="hz44")["id"])
    project.pack_night(rid, n1, order)
    return dict(run=run, reports=reports)


load_example = load_demo
