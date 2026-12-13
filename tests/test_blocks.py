"""Exposure blocks: a preset is one block (blue + red together), repeated, with sky visits placed in the sequence."""
import numpy as np
import pytest

from obsplan.instruments import get_instrument
from obsplan.project import ValidationError
from obsplan.instruments.kcwi import exposure_summary, normalize_recipe, sequence

BLOCK = dict(n_exp=1, exptime_s=990, n_red=3, red_exptime_s=300, n_sky=1, sky_exptime_s=990,
             sky_pattern="between", repeats=3)


def test_sequence_patterns():
    assert sequence("none", 2) == ["block", "block"]
    assert sequence("before", 2) == ["sky", "block", "block"]
    assert sequence("after", 2) == ["block", "block", "sky"]
    assert sequence("between", 3) == ["block", "sky", "block", "sky", "block"]
    assert sequence("around", 2) == ["sky", "block", "sky", "block", "sky"]
    assert sequence("between", 4, every=2) == ["block", "block", "sky", "block", "block"]


def test_repeats_scale_blocks_and_sky_visits():
    k = get_instrument("kcwi")
    e3 = k.estimate(BLOCK)
    assert e3["repeats"] == 3 and e3["sky_visits"] == 2
    assert e3["sequence"] == ["block", "sky", "block", "sky", "block"]
    e5 = k.estimate(BLOCK, repeats=5)
    assert e5["repeats"] == 5 and e5["sky_visits"] == 4
    # each extra repeat adds exactly one block and one sky visit
    assert e5["total_s"] - e3["total_s"] == pytest.approx(2 * (e3["block_s"] + e3["sky_visit_s"]), abs=0.2)
    # red 3x300 s is the longer arm with readouts (3x(300+ro) > 990+ro)
    assert e3["block_s"] > 990


def test_old_presets_keep_their_totals():
    k = get_instrument("kcwi")
    old_simple = dict(n_exp=3, exptime_s=1200, n_sky=1, sky_exptime_s=600, overhead_s=1500)
    new = normalize_recipe(old_simple)
    assert new["sky_pattern"] == "after" and new["repeats"] == 1
    assert k.estimate(new)["total_s"] == 3 * 1200 + 600 + 1500          # 85 min, as before
    assert normalize_recipe(dict(n_exp=2, exptime_s=600))["sky_pattern"] == "none"
    assert normalize_recipe(new) == new                                   # idempotent


def test_exposure_summary():
    s = exposure_summary(BLOCK)
    assert s.startswith("3 × [blue 1×990 s + red 3×300 s]") and "between" in s
    assert exposure_summary(BLOCK, 2).startswith("2 ×")
    assert exposure_summary(dict(n_exp=3, exptime_s=1200)) == "3×1200 s"


def test_a_window_lists_its_pointings(project):
    """A block is a window for a target.  Exposures stay on the pointings: the window shows them and what they
    would take together, and follows them when they change, but its own length is never set from them."""
    r = project.create_run("blocks")
    rid = r["id"]
    n = project.add_night(rid, "2027-03-09")
    rec = project.add_recipe(rid, "990/3x300", BLOCK)
    t = project.add_target(rid, "X", ra=150.0, dec=10.0)
    p1 = project.add_pointing(t["id"], pa=0, recipe_id=rec["id"])
    p2 = project.add_pointing(t["id"], pa=0, east_arcsec=20, recipe_id=rec["id"])
    project.update_pointing(p2["id"], repeats=5)
    project.add_pointing(t["id"], pa=0, east_arcsec=90, role="sky")
    (b,) = project.stage_targets(rid)
    assert project.stage_targets(rid) == []                                # already in the plan
    q = {x["id"]: x for x in b["pointings"]}
    assert b["label"] == "X" and b["target_id"] == t["id"] and b["n_science"] == 2 and len(q) == 3
    assert q[p1["id"]]["repeats"] == 3 and q[p2["id"]]["repeats"] == 5 and q[p2["id"]]["total_s"] > q[p1["id"]]["total_s"]
    assert b["needed_s"] == pytest.approx(q[p1["id"]]["total_s"] + q[p2["id"]]["total_s"], abs=0.2)
    assert b["duration_from_recipe"] and b["duration_s"] >= b["needed_s"] and b["duration_s"] % 300 == 0   # a suggestion
    placed = project.schedule_block_at(rid, b["id"], n["id"])
    assert not placed["duration_from_recipe"] and placed["duration_s"] == b["duration_s"]
    # shorter exposures later: the window keeps its length, only what the pointings need changes
    other = project.add_recipe(rid, "short", dict(n_exp=2, exptime_s=600))
    project.update_pointing(p2["id"], recipe_id=other["id"], repeats=None)
    after = project.get_block(b["id"])
    assert after["duration_s"] == placed["duration_s"] and after["needed_s"] < b["needed_s"]
    assert next(x for x in after["pointings"] if x["id"] == p2["id"])["recipe_name"] == "short"


def test_short_window_warning_and_setup_changes(project):
    r = project.create_run("warn", default_config=dict(name="BL", slicer="medium", blue_grating="BL", blue_cwave=4550.0))
    rid = r["id"]
    bm = project.add_configuration(rid, "BM", dict(slicer="small", blue_grating="BM", blue_cwave=4800.0))
    n = project.add_night(rid, "2027-03-09")
    project.add_recipe(rid, "3x1200", dict(n_exp=3, exptime_s=1200))
    a = project.add_target(rid, "A", ra=183.91, dec=36.33)
    project.add_pointing(a["id"], pa=0)
    project.add_pointing(a["id"], pa=0, east_arcsec=20)
    c = project.add_target(rid, "C", ra=190.0, dec=30.0)
    project.add_pointing(c["id"], pa=0, configuration_id=bm["id"])
    project.add_pointing(c["id"], pa=0, east_arcsec=20)                    # back to BL: a change inside the target
    wa = project.add_block(rid, target_id=a["id"], night_id=n["id"], start_utc="2027-03-10T08:00:17Z", duration_s=45 * 60)
    wc = project.add_block(rid, target_id=c["id"], night_id=n["id"], start_utc="2027-03-10T09:00:00Z")
    assert wa["start_utc"] == "2027-03-10T08:00:00Z" and wa["needed_s"] > 2 * 3600
    v = project.validate_night(rid, n["id"])
    short = [i for i in v["blocks"][wa["id"]] if i["code"] == "short"]
    assert len(short) == 1 and short[0]["level"] == "warning" and "45 min window" in short[0]["message"] and "2 pointings" in short[0]["message"]
    assert not [i for i in v["blocks"][wc["id"]] if i["code"] == "short"]   # placed at its suggested length
    # a second window for A: the two are judged together
    wa2 = project.add_block(rid, target_id=a["id"], night_id=n["id"], start_utc="2027-03-10T13:00:00Z", duration_s=30 * 60)
    v = project.validate_night(rid, n["id"])
    assert "2 windows add up to 75 min" in next(i for i in v["blocks"][wa2["id"]] if i["code"] == "short")["message"]
    project.update_block(wa2["id"], duration_s=wa["needed_s"])
    assert not any(i["code"] == "short" for x in project.validate_night(rid, n["id"])["blocks"].values() for i in x)
    # setup changes are listed, not flagged: BL -> BM going into C, BM -> BL inside C, none going back to A
    sw = [(x["label"], x["within"], x["from_name"], x["to_name"]) for x in v["switches"]]
    assert sw == [("C", False, "BL", "BM"), ("C", True, "BM", "BL")] and v["switches"][0]["minutes"] > 0
    assert wc["configuration_name"] == "BM → BL" and not any(i["code"] == "config_change" for x in v["blocks"].values() for i in x)
    empty = project.add_target(rid, "E", ra=185.0, dec=30.0)
    we = project.add_block(rid, target_id=empty["id"], night_id=n["id"], start_utc="2027-03-10T12:15:00Z", duration_s=1800)
    assert [i["code"] for i in project.validate_night(rid, n["id"])["blocks"][we["id"]]] == ["no_pointings"]


def test_old_pointing_blocks_become_target_windows(project):
    """Databases and archives from before 0.12 scheduled every pointing; opening one merges them."""
    from sqlalchemy import select
    from obsplan.project import Project
    from obsplan.project.models import ObservationBlock
    rid = project.create_run("old")["id"]
    n = project.add_night(rid, "2027-03-09")
    rec = project.add_recipe(rid, "2x600", dict(n_exp=2, exptime_s=600))
    one = project.estimate_recipe(rid, rec["params"])["total_s"]
    a = project.add_target(rid, "A", ra=183.91, dec=36.33)
    b = project.add_target(rid, "B", ra=190.0, dec=30.0)
    c = project.add_target(rid, "C", ra=170.0, dec=20.0)
    pa = [project.add_pointing(a["id"], pa=0, east_arcsec=20 * k, recipe_id=rec["id"])["id"] for k in range(3)]
    pb = [project.add_pointing(b["id"], pa=0, east_arcsec=20 * k, recipe_id=rec["id"])["id"] for k in range(2)]
    pc = [project.add_pointing(c["id"], pa=0, east_arcsec=20 * k, recipe_id=rec["id"])["id"] for k in range(2)]
    sid = project.schedule(rid)["id"]
    std = project.add_block(rid, kind="standard", standard_name="g191b2b", night_id=n["id"], start_utc="2027-03-10T09:10:00Z")
    old = lambda pid, start=None, **kw: ObservationBlock(schedule_id=sid, kind="science", pointing_id=pid, start_utc=start,
                                                         night_id=n["id"] if start else None, **kw)
    with project.session() as s:
        s.add_all([old(pa[0], "2027-03-10T08:00:42Z", notes="first"), old(pa[1], "2027-03-10T08:30:00Z", locked=True),
                   old(pb[0], "2027-03-10T09:30:00Z", duration_s=1500.0, duration_from_recipe=False),
                   old(pa[2], "2027-03-10T10:00:00Z"),                      # A again, after B: a window of its own
                   old(pb[1]),                                              # B is on the night: this waiting one goes
                   old(pc[0]), old(pc[1], notes="both")])                   # C only waiting: one staged window
    again = Project(project.path)
    assert again.migration["merged_blocks"] == 7 and Project(project.path).migration["merged_blocks"] == 0
    blocks = again.list_blocks(rid)
    with again.session() as s:
        assert not s.execute(select(ObservationBlock).where(ObservationBlock.pointing_id.is_not(None))).first()
    on = [(x["label"], x["start_utc"], x["duration_s"]) for x in blocks if x["night_id"]]
    assert on == [("A", "2027-03-10T08:01:00Z", 60 * round((30 * 60 + one) / 60) - 60), ("g191b2b", std["start_utc"], std["duration_s"]),
                  ("B", "2027-03-10T09:30:00Z", 1500.0), ("A", "2027-03-10T10:00:00Z", 60 * round(one / 60))]
    first = next(x for x in blocks if x["night_id"])
    assert first["locked"] and first["notes"] == "first" and not first["duration_from_recipe"] and first["n_science"] == 3
    staged = [x for x in blocks if not x["night_id"]]
    assert [(x["label"], x["notes"], x["duration_from_recipe"]) for x in staged] == [("C", "both", True)]
    # an archive written before 0.12 is converted when imported
    arch = again.export_run_archive(rid)
    for row in arch["tables"]["blocks"]:
        if row["target_id"] == c["id"]:
            row.update(target_id=None, pointing_id=pc[0])
    imp = again.import_run_archive(arch, rename="old copy")
    assert [x["label"] for x in again.list_blocks(imp["run_id"]) if not x["night_id"]] == ["C"]


def test_night_log_expands_the_sequence(project):
    from obsplan.project.nightlog import rows_from_plan
    r = project.create_run("log")
    rid = r["id"]
    n = project.add_night(rid, "2027-03-09")
    rec = project.add_recipe(rid, "990/3x300", BLOCK)
    t = project.add_target(rid, "X", ra=183.91, dec=36.33)
    pt = project.add_pointing(t["id"], pa=0, recipe_id=rec["id"])
    project.add_block(rid, pointing_id=pt["id"], night_id=n["id"], start_utc="2027-03-10T10:00:00Z")
    rows = [x for x in rows_from_plan(project, rid, n["id"]) if (x.get("target") or "").startswith(pt["name"])]
    names = [x["target"] for x in rows]
    sky = [x for x in names if x.endswith("_sky")]
    assert len(sky) == 2 and len(names) == 3 + 2                         # 3 blocks (1 row each) + 2 sky visits
    first = rows[0]
    assert names == [pt["name"], pt["name"] + "_sky"] * 2 + [pt["name"]]
    assert float(first["b_exptime"]) == 990 and float(first["r_exptime"]) == 300 and "3 red" in first["r_notes"]


def test_log_setups_from_configurations(project):
    from obsplan.project.nightlog import default_setups, rows_from_plan
    r = project.create_run("cfg", default_config=dict(name="BL", slicer="medium", blue_grating="BL", blue_cwave=4550.0,
                                                       red_grating="RL", red_cwave=7150.0, binning="2x2"))
    rid = r["id"]
    other = project.add_configuration(rid, "BM", dict(slicer="small", blue_grating="BM", blue_cwave=4800.0, blue_pwave=4700.0))
    n = project.add_night(rid, "2027-03-09")
    allc = default_setups(project, rid, n["id"], "all")
    bl = next(x for x in allc if x["blue_grating"] == "BL")
    assert (bl["cwave_b"], bl["pwave_b"], bl["red_grating"], bl["cwave_r"], bl["binning_b"]) == ("4550", "4250", "RL", "7150", "2x2")
    bm = next(x for x in allc if x["blue_grating"] == "BM")
    assert bm["pwave_b"] == "4700" and bm["red_grating"] == "" and bm["slicer"] == "Small"
    # two configurations on one night: a divider row when the configuration changes
    t = project.add_target(rid, "X", ra=183.91, dec=36.33)
    p1 = project.add_pointing(t["id"], pa=0)
    p2 = project.add_pointing(t["id"], pa=0, east_arcsec=20, configuration_id=other["id"])
    project.add_block(rid, target_id=t["id"], night_id=n["id"], start_utc="2027-03-10T08:00:00Z")
    rows = rows_from_plan(project, rid, n["id"])
    seps = [x["target"] for x in rows if x["kind"] == "separator"]
    assert seps == ["BL 4550 / RL 7150 (medium)", "BM 4800 (small)"]
    assert [x["blue_grating"] for x in default_setups(project, rid, n["id"])] == ["BL", "BM"]


def test_night_log_follows_a_step_by_step_preset(project):
    from obsplan.project.nightlog import rows_from_plan
    rid = project.create_run("steps")["id"]
    n = project.add_night(rid, "2027-03-09")
    steps = [dict(label="Sky 1", kind="sky", blue_n=1, blue_s=360, red_n=2, red_s=150),
             dict(label="Short", kind="science", blue_n=2, blue_s=10, red_n=0, red_s=0),
             dict(label="Deep 1", kind="science", blue_n=1, blue_s=660, red_n=2, red_s=300)]
    rec = project.add_recipe(rid, "core", dict(steps=steps))
    t = project.add_target(rid, "X", ra=183.91, dec=36.33)
    pt = project.add_pointing(t["id"], pa=0, recipe_id=rec["id"])
    b = project.add_block(rid, target_id=t["id"], night_id=n["id"], start_utc="2027-03-10T10:00:00Z")
    (q,) = b["pointings"]
    assert q["exposure_summary"] == "2 steps + 1 sky" and [s["label"] for s in q["steps"]] == ["Sky 1", "Short", "Deep 1"]
    assert b["needed_s"] == q["total_s"] <= b["duration_s"] < q["total_s"] + 300
    rows = [x for x in rows_from_plan(project, rid, n["id"]) if (x.get("target") or "").startswith(pt["name"])]
    assert [(x["target"], x["obs_type"], x["b_notes"]) for x in rows] == [
        (pt["name"] + "_sky", "sky", "Sky 1"), (pt["name"], "sci", "Short"), (pt["name"], "sci", ""), (pt["name"], "sci", "Deep 1")]
    assert rows[1]["r_exptime"] == "" and float(rows[3]["r_exptime"]) == 300 and "2 red" in rows[3]["r_notes"]


def test_deleting_targets_and_where_they_are_scheduled(project):
    """Staged windows never stop a deletion; windows on a night do, unless asked to remove them.  A window belongs
    to the target, so deleting one of its pointings leaves the schedule alone."""
    rid = project.create_run("del")["id"]
    n = project.add_night(rid, "2027-03-09")
    t, u, w = (project.add_target(rid, nm, ra=183.91, dec=36.33) for nm in "XYZ")
    a, b = (project.add_pointing(t["id"], pa=0) for _ in range(2))
    project.add_pointing(u["id"], pa=0)
    staged = project.stage_targets(rid)
    assert [x["label"] for x in staged] == ["X", "Y", "Z"]
    assert project.pointing_schedule(rid)[a["id"]] == dict(placed=[], queued=1)
    blk = project.schedule_block_at(rid, staged[0]["id"], n["id"])
    s = project.pointing_schedule(rid)[b["id"]]
    assert s["queued"] == 0 and [(x["night_number"], x["date"], x["active"], x["block_id"]) for x in s["placed"]] == [(1, "2027-03-09", True, blk["id"])]
    project.delete_pointing(a["id"])                                       # the window stays
    assert project.get_block(blk["id"])["n_science"] == 1
    with pytest.raises(ValidationError, match="on the schedule"):
        project.delete_target(t["id"])
    # several at once: all or none
    assert project.scheduled_targets([t["id"], u["id"], w["id"]]) == [dict(id=t["id"], name="X", windows=1)]
    with pytest.raises(ValidationError, match="1 of these targets is on the schedule: X"):
        project.delete_targets([t["id"], u["id"]])
    assert len(project.list_targets(rid)) == 3
    assert project.delete_targets([u["id"], w["id"]]) == dict(deleted=2, names=["Y", "Z"])     # only staged: they go
    assert project.delete_targets([t["id"]], remove_blocks=True)["deleted"] == 1
    assert project.list_blocks(rid) == [] and project.list_targets(rid) == [] and project.list_pointings(rid) == []


def test_bulk_delete_and_stage_over_http(tmp_path):
    from fastapi.testclient import TestClient
    from obsplan.project import Project
    from obsplan.web.app import create_app
    db = tmp_path / "web.sqlite"
    p = Project(db)
    rid = p.create_run("http")["id"]
    n = p.add_night(rid, "2027-03-09")
    ids = [p.add_target(rid, nm, ra=183.91, dec=36.33)["id"] for nm in "ABC"]
    c = TestClient(create_app(str(db)))
    made = c.post(f"/api/runs/{rid}/stage", json={"target_ids": ids[:2]}).json()
    assert [b["label"] for b in made] == ["A", "B"] and c.post(f"/api/runs/{rid}/stage", json={"target_ids": ids[:2]}).json() == []
    assert len(c.post(f"/api/runs/{rid}/stage", json={"target_ids": ids[:1], "again": True}).json()) == 1
    assert c.post(f"/api/runs/{rid}/blocks/{made[0]['id']}/schedule", json={"night_id": n["id"]}).status_code == 200
    assert [x["name"] for x in c.post(f"/api/runs/{rid}/targets/delete", json={"ids": ids, "check": True}).json()["scheduled"]] == ["A"]
    r = c.post(f"/api/runs/{rid}/targets/delete", json={"ids": ids})
    assert r.status_code == 422 and "on the schedule: A" in r.json()["error"]["message"] and len(c.get(f"/api/runs/{rid}/targets").json()) == 3
    assert c.post(f"/api/runs/{rid}/targets/delete", json={"ids": ids, "remove_blocks": True}).json()["deleted"] == 3
    assert c.get(f"/api/runs/{rid}/targets").json() == [] and c.get(f"/api/runs/{rid}/blocks").json() == []


def test_a_second_window_with_its_own_setup_and_pointings(project):
    """One pointing that needs two setups: the target gets a second window, in the other setup and limited to that
    pointing.  Each kind of window is judged for length on its own, and the setup change between them is listed."""
    r = project.create_run("two setups", default_config=dict(name="low", slicer="medium", blue_grating="BL", blue_cwave=4550.0))
    rid = r["id"]
    high = project.add_configuration(rid, "high", dict(slicer="medium", blue_grating="BL", blue_cwave=4550.0, red_grating="RL", red_cwave=8950.0))
    n = project.add_night(rid, "2027-03-09")
    project.add_recipe(rid, "2x600", dict(n_exp=2, exptime_s=600))
    t = project.add_target(rid, "BH", ra=183.91, dec=36.33)
    p0, p1 = (project.add_pointing(t["id"], pa=0, east_arcsec=20 * k) for k in range(2))
    a = project.add_block(rid, target_id=t["id"], night_id=n["id"], start_utc="2027-03-10T08:00:00Z")
    (b,) = project.stage_targets(rid, [t["id"]], again=True)
    assert a["window_key"] == b["window_key"] and a["setup_id"] is None and a["other_pointings"] == []
    b = project.update_block(b["id"], configuration_id=high["id"], only_pointings=[p0["id"], 999999])
    assert b["setup_id"] == high["id"] and b["configuration_name"] == "high" and b["only_pointings"] == [p0["id"]]
    assert [q["name"] for q in b["pointings"]] == [p0["name"]] and b["pointings"][0]["configuration_name"] == "high"
    assert [q["name"] for q in b["other_pointings"]] == [p1["name"]] and b["n_science"] == 1
    assert b["needed_s"] < a["needed_s"] and b["duration_s"] == b["suggested_s"] and b["window_key"] != a["window_key"]
    b = project.schedule_block_at(rid, b["id"], n["id"])
    v = project.validate_night(rid, n["id"])
    assert not any(i["code"] == "short" for x in v["blocks"].values() for i in x)          # each has what it needs
    assert [(s["from_name"], s["to_name"], s["within"]) for s in v["switches"]] == [("low", "high", False)]
    project.update_block(b["id"], duration_s=600)                                           # the second one too short: only it warns
    v = project.validate_night(rid, n["id"])
    assert [i["code"] for i in v["blocks"][b["id"]]] == ["short"] and "1 pointing" in v["blocks"][b["id"]][0]["message"]
    assert not v["blocks"][a["id"]]
    # the observing log and the printed plan follow: both pointings in low, then the one pointing in high
    from obsplan.exporters.nightplan import night_plan
    from obsplan.project.nightlog import rows_from_plan
    rows = rows_from_plan(project, rid, n["id"])
    count = lambda name: sum(1 for x in rows if x.get("target") == name)
    assert len([x for x in rows if x.get("kind") == "separator"]) == 2 and count(p0["name"]) == 2 * count(p1["name"]) > 0
    d = night_plan(project, rid, n["id"], figure=False)
    assert [(x["name"], x["setup"], len(x["pointings"]), x["chart"]) for x in d["targets"]] == [("BH", "", 2, True), ("BH", "high", 1, False)]
    assert [s["name"] for s in d["setups"]] == ["low", "high"]
    # choosing every pointing again, or no setup, is the plain window
    c = project.update_block(b["id"], configuration_id=None, only_pointings=[p0["id"], p1["id"]])
    assert c["only_pointings"] is None and c["setup_id"] is None and c["window_key"] == a["window_key"]
    assert project.branch_schedule(project.schedule(rid)["id"], "copy")                     # copies keep the choices


def test_offset_stars_in_the_starlist(project, monkeypatch):
    """A bright star to acquire on: its line carries the star's position and the move from the star to the
    pointing (raoffset, decoffset; east and north positive), follows its pointing, and keeps up when either moves."""
    from astropy.table import Table
    from obsplan.catalog import stars as S
    rid = project.create_run("faint")["id"]
    t = project.add_target(rid, "198xq", ra="23:54:36.46", dec="+41:53:26.5")
    p0 = project.add_pointing(t["id"], pa=33.0)
    # the worked example on Keck's starlist page: S1 lies 14.51" east and 16.99" north of the target
    star = project.add_offset_star(t["id"], "23:54:37.76", "+41:53:43.49", pointing_id=p0["id"], gmag=14.2, source_id="123")
    assert star["role"] == "offset" and star["offset_for_id"] == p0["id"] and star["pa"] == 33.0 and star["name"] == "198xq_OS1"
    assert star["raoffset"] == pytest.approx(-14.51, abs=0.03) and star["decoffset"] == pytest.approx(-16.99, abs=0.03)
    lines = [l for l in project.starlist(rid)["text"].splitlines() if l and not l.startswith("#")]
    assert [l.split()[0] for l in lines] == ["198xq_p0", "198xq_OS1"]                      # the star follows its pointing
    assert lines[1].startswith("198xq_OS1       23 54 37.76  +41 53 43.5 2000 rotdest=")
    assert f"raoffset={star['raoffset']:.2f} decoffset={star['decoffset']:.2f}" in lines[1] and "raoffset" not in lines[0]
    assert lines[1].rstrip().endswith('W, %.2f" S to 198xq_p0' % abs(star["decoffset"]))
    # the pointing moves 5" north: the star's offsets follow
    project.update_pointing(p0["id"], east_arcsec=0, north_arcsec=5.0)
    again = project.list_pointings(target_id=t["id"])[1]
    assert again["decoffset"] == pytest.approx(star["decoffset"] + 5.0, abs=0.02) and again["raoffset"] == pytest.approx(star["raoffset"], abs=0.02)
    # a pointing made an offset star by hand gets offsets too; turned back, it loses them
    q = project.add_pointing(t["id"], pa=0, east_arcsec=30, north_arcsec=0)
    q = project.update_pointing(q["id"], role="offset")
    assert q["offset_for_id"] == p0["id"] and q["raoffset"] == pytest.approx(-30.0, abs=0.02)
    q = project.update_pointing(q["id"], role="science")
    assert q["raoffset"] is None and q["decoffset"] is None and q["offset_for_id"] is None
    # deleting the pointing leaves the star with the offsets it had
    project.delete_pointing(p0["id"])
    left = next(x for x in project.list_pointings(target_id=t["id"]) if x["role"] == "offset")
    assert left["offset_for_id"] is None and left["decoffset"] == again["decoffset"]

    # candidates: Gaia rows, moved by proper motion, brightest first, with the move from each star to the pointing
    tab = Table(dict(Source=[11, 22, 33], RA_ICRS=[358.6530, 358.6600, 358.6519], DE_ICRS=[41.8950, 41.8900, 41.8907],
                     Gmag=[15.5, 12.1, 18.0], pmRA=[0.0, 3600.0, 0.0], pmDE=[0.0, 0.0, float("nan")]))
    rows = S.rows_from_table(tab)
    assert [r["source_id"] for r in rows] == ["11", "22", "33"] and rows[2]["pmdec_mas"] == 0.0
    moved = S.at_epoch(rows[1], 2017.0)                                                    # 3.6"/yr east for one year
    assert (moved["ra"] - rows[1]["ra"]) * 3600 * np.cos(np.radians(41.89)) == pytest.approx(3.6, abs=0.01) and moved["dec"] == rows[1]["dec"]
    monkeypatch.setattr(S, "nearby_stars", lambda ra, dec, radius, gmax, year=None: sorted(rows, key=lambda r: r["gmag"]))
    p1 = project.add_pointing(t["id"], pa=0)
    c = project.offset_star_candidates(t["id"], pointing_id=p1["id"])
    assert c["reference"]["name"] == p1["name"] and [s["source_id"] for s in c["stars"]] == ["22", "11"]   # 33 sits on the target itself: left out
    s0 = c["stars"][0]
    assert s0["sep_arcsec"] == pytest.approx((s0["raoffset"] ** 2 + s0["decoffset"] ** 2) ** 0.5, abs=0.1) and s0["raoffset"] < 0   # the star is east of the target
    def offline(*a, **k):
        raise RuntimeError("Offline mode is on")
    monkeypatch.setattr(S, "nearby_stars", offline)
    assert project.offset_star_candidates(t["id"])["message"] == "Offline mode is on"


def test_night_reminders(project):
    """The Tonight page's reminders come from the instrument; which ones are ticked is kept with the night."""
    rid = project.create_run("reminders")["id"]
    n = project.add_night(rid, "2026-03-10")
    lists = project.console_state(rid, n["id"])["checklist"]
    assert [s["key"] for s in lists] == ["start", "target", "end"] and [s["when"] for s in lists] == ["once", "each", "once"]
    assert all(i["key"] and i["text"] for s in lists for i in s["items"])
    assert any("MARK BASE" in i["text"] for i in lists[1]["items"]) and any("rotator" in i["text"] for i in lists[2]["items"])
    project.update_night(n["id"], checklist={"start.oa_starlist": True})
    project.update_night(n["id"], notes="clear")                      # other edits leave the ticks alone
    assert project.get_run(rid)["nights"][0]["checklist"] == {"start.oa_starlist": True}
