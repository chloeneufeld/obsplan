"""Exposure blocks: a preset is one block (blue + red together), repeated, with sky visits placed in the sequence."""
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


def test_pointing_and_block_repeats(project):
    r = project.create_run("blocks")
    rid = r["id"]
    rec = project.add_recipe(rid, "990/3x300", BLOCK)
    assert rec["params"]["sky_pattern"] == "between"
    t = project.add_target(rid, "X", ra=150.0, dec=10.0)
    p1 = project.add_pointing(t["id"], pa=0, recipe_id=rec["id"])
    p2 = project.add_pointing(t["id"], pa=0, east_arcsec=20, recipe_id=rec["id"])
    project.update_pointing(p2["id"], repeats=5)
    project.queue_pointings(rid)
    by = {b["pointing_id"]: b for b in project.list_blocks(rid)}
    assert by[p1["id"]]["recipe_id"] is None and by[p1["id"]]["effective_recipe_id"] == rec["id"]
    assert by[p1["id"]]["effective_repeats"] == 3 and by[p1["id"]]["repeats_source"] == "preset"
    assert by[p2["id"]]["effective_repeats"] == 5 and by[p2["id"]]["repeats_source"] == "pointing"
    assert by[p2["id"]]["duration_s"] > by[p1["id"]]["duration_s"]
    b = project.update_block(by[p1["id"]]["id"], repeats=2)
    assert b["effective_repeats"] == 2 and b["repeats_source"] == "block"
    # a queued block follows its pointing when the pointing's preset changes
    other = project.add_recipe(rid, "short", dict(n_exp=2, exptime_s=600))
    project.update_pointing(p2["id"], recipe_id=other["id"])
    b2 = next(b for b in project.list_blocks(rid) if b["pointing_id"] == p2["id"])
    assert b2["effective_recipe_id"] == other["id"]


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
    project.add_block(rid, pointing_id=p1["id"], night_id=n["id"], start_utc="2027-03-10T08:00:00Z")
    project.add_block(rid, pointing_id=p2["id"], night_id=n["id"], start_utc="2027-03-10T11:00:00Z")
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
    b = project.add_block(rid, pointing_id=pt["id"], night_id=n["id"], start_utc="2027-03-10T10:00:00Z")
    assert b["exposure_summary"] == "2 steps + 1 sky" and [s["label"] for s in b["estimate"]["steps"]] == ["Sky 1", "Short", "Deep 1"]
    assert b["duration_s"] == b["estimate"]["total_s"]
    rows = [x for x in rows_from_plan(project, rid, n["id"]) if (x.get("target") or "").startswith(pt["name"])]
    assert [(x["target"], x["obs_type"], x["b_notes"]) for x in rows] == [
        (pt["name"] + "_sky", "sky", "Sky 1"), (pt["name"], "sci", "Short"), (pt["name"], "sci", ""), (pt["name"], "sci", "Deep 1")]
    assert rows[1]["r_exptime"] == "" and float(rows[3]["r_exptime"]) == 300 and "2 red" in rows[3]["r_notes"]


def test_deleting_a_pointing_and_where_it_is_scheduled(project):
    """Blocks waiting in "To schedule" never stop a deletion; blocks placed on a night do, unless asked to remove them."""
    rid = project.create_run("del")["id"]
    n = project.add_night(rid, "2027-03-09")
    t = project.add_target(rid, "X", ra=183.91, dec=36.33)
    a, b, c = (project.add_pointing(t["id"], pa=0) for _ in range(3))
    project.queue_pointings(rid)                                           # all three wait in "To schedule"
    assert project.pointing_schedule(rid)[a["id"]] == dict(placed=[], queued=1)
    project.delete_pointing(a["id"])                                       # not on a night: goes, with its waiting block
    blk = next(x for x in project.list_blocks(rid) if x["pointing_id"] == b["id"])
    project.update_block(blk["id"], night_id=n["id"], start_utc="2027-03-10T10:00:00Z")
    s = project.pointing_schedule(rid)[b["id"]]
    assert s["queued"] == 0 and [(x["night_number"], x["date"], x["active"], x["block_id"]) for x in s["placed"]] == [(1, "2027-03-09", True, blk["id"])]
    with pytest.raises(ValidationError, match="on the schedule"):
        project.delete_pointing(b["id"])
    with pytest.raises(ValidationError, match="on the schedule"):
        project.delete_target(t["id"])
    project.delete_pointing(b["id"], remove_blocks=True)
    assert [x["pointing_id"] for x in project.list_blocks(rid)] == [c["id"]]
    project.delete_target(t["id"])                                         # only a waiting block left
    assert project.list_blocks(rid) == [] and project.list_targets(rid) == []
