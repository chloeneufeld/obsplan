import pytest

from obsplan.project import StaleRevision, ValidationError


def test_demo_loads(demo):
    p, rid, out = demo
    assert len(p.get_run(rid)["nights"]) == 3
    names = {t["name"] for t in p.list_targets(rid)}
    assert {"NGC4214", "He2-10", "feige34", "hz44"} <= names
    assert "IZw18" not in names                              # matched to I_Zw_18, kept as alias
    assert out["reports"]["2027-03-23"]["renamed"]            # clashing NGC4214_p* names renamed


def test_stale_revision_rejected(project):
    r = project.create_run("t")
    t = project.add_target(r["id"], "X", ra=10, dec=10)
    project.update_target(t["id"], revision=t["revision"], priority=1)
    with pytest.raises(StaleRevision):
        project.update_target(t["id"], revision=t["revision"], priority=2)


def test_configuration_revisions_are_immutable(project):
    r = project.create_run("t")
    c = project.list_configurations(r["id"])[0]
    t = project.add_target(r["id"], "X", ra=10, dec=10)
    pt = project.add_pointing(t["id"], pa=30)
    assert pt["configuration_id"] == c["id"]
    new = project.revise_configuration(c["id"], dict(c["params"], slicer="small"))
    assert new["parent_id"] == c["id"] and new["revision_number"] == 2
    allc = project.list_configurations(r["id"], current_only=False)
    assert {x["id"] for x in allc} == {c["id"], new["id"]}
    assert project.get_pointing(pt["id"])["configuration_id"] == new["id"]
    assert [x for x in allc if x["id"] == c["id"]][0]["params"]["slicer"] == "medium"


def test_pointing_offsets_and_lock(project):
    r = project.create_run("t")
    t = project.add_target(r["id"], "X", ra=150.0, dec=-20.0)
    p = project.add_pointing(t["id"], east_arcsec=12.0, north_arcsec=-5.0, pa=400)
    assert abs(p["east_arcsec"] - 12.0) < 1e-6 and abs(p["north_arcsec"] + 5.0) < 1e-6 and p["pa"] == 40.0
    p = project.update_pointing(p["id"], locked=True)
    with pytest.raises(ValidationError):
        project.update_pointing(p["id"], pa=10)


def test_schedule_validation_and_pack(demo):
    p, rid, _ = demo
    n1 = p.get_run(rid)["nights"][0]["id"]
    v = p.validate_night(rid, n1)
    short = {b["label"] for b in p.list_blocks(rid, night_id=n1) if any(i["code"] == "short" for i in v["blocks"].get(b["id"], []))}
    assert short == {"He2-10", "NGC4214"} and v["n_errors"] == 0      # two windows drawn shorter than their pointings need
    assert v["scheduled_h"] <= v["allocated_h"] + 0.01
    placed = sorted([b for b in p.list_blocks(rid, night_id=n1)], key=lambda b: b["start_utc"])
    assert all(b["start_utc"].endswith(":00Z") and b["duration_s"] % 60 == 0 for b in placed)   # to the minute
    for a, b in zip(placed, placed[1:]):
        assert a["end_utc"] <= b["start_utc"]


def test_windows_resize_freely(demo):
    """A window's length is the observer's: no confirmation, and it no longer follows the exposure presets."""
    p, rid, _ = demo
    b = next(b for b in p.list_blocks(rid) if b["kind"] == "science" and b["night_id"])
    assert not b["duration_from_recipe"]                               # settled when it was put on the night
    nb = p.update_block(b["id"], duration_s=617)
    assert nb["duration_s"] == 600 and not nb["duration_from_recipe"]
    assert p.update_block(b["id"], duration_from_recipe=True)["duration_s"] == b["suggested_s"]   # back to the suggestion
    p.update_block(b["id"], duration_s=b["duration_s"])
    staged = next(b for b in p.list_blocks(rid) if b["kind"] == "science" and not b["night_id"])
    assert staged["duration_from_recipe"] and staged["duration_s"] == staged["suggested_s"]


def test_exports(demo):
    p, rid, _ = demo
    n1 = p.get_run(rid)["nights"][0]["id"]
    sl = p.starlist(rid, night_id=n1)
    lines = [l for l in sl["text"].splitlines() if l and not l.startswith("#")]
    assert lines[0].startswith("g191b2b") and any(l.startswith("NGC4214_p0") for l in lines)
    assert not sl["notes"]
    assert "polygon(" in p.regions(rid)


def test_delete_protects_scheduled(demo):
    p, rid, _ = demo
    b = next(b for b in p.list_blocks(rid) if b["night_id"] and b.get("target_id"))
    with pytest.raises(ValidationError, match="on the schedule"):
        p.delete_target(b["target_id"])


def test_delete_configuration_reassigns(project):
    r = project.create_run("t")
    c0 = project.list_configurations(r["id"])[0]
    c1 = project.add_configuration(r["id"], "other", dict(slicer="small", blue_grating="BH2", blue_cwave=4400))
    t = project.add_target(r["id"], "X", ra=10, dec=10)
    pt = project.add_pointing(t["id"], configuration_id=c1["id"])
    rev = project.revise_configuration(c1["id"], dict(slicer="large", blue_grating="BH2", blue_cwave=4400))
    out = project.delete_configuration(rev["id"])
    assert set(out["deleted"]) == {c1["id"], rev["id"]} and out["replacement"]["id"] == c0["id"]
    assert project.get_pointing(pt["id"])["configuration_id"] == c0["id"]
    assert [c["id"] for c in project.list_configurations(r["id"])] == [c0["id"]]
    with pytest.raises(ValidationError):
        project.delete_configuration(c0["id"])          # last one


def test_add_target_by_coordinates_only(project):
    """No NED lookup needed: sexagesimal or degrees (mixed is fine), blank form fields, blank name -> J-name."""
    from obsplan.project.service import ValidationError
    rid = project.create_run("coords")["id"]
    t = project.add_target(rid, "", ra="188.7", dec="+12:30:00", velocity_kms="", distance_mpc="")
    assert t["name"] == "J123448.0+123000" and abs(t["ra"] - 188.7) < 1e-9 and abs(t["dec"] - 12.5) < 1e-9
    assert t["velocity_kms"] is None and t["distance_mpc"] is None
    t = project.add_target(rid, "field", ra="12 15 39.2 +36 19 37", dec="", velocity_kms="1200", priority="2")
    assert abs(t["dec"] - 36.32694) < 1e-4 and t["velocity_kms"] == 1200 and t["priority"] == 2 and t["redshift"] > 0
    for ra, dec, kw in [("", "", {}), ("10:00:00", "95", {}), ("abc", "def", {}), ("10:00:00", "+20", {"velocity_kms": "fast"})]:
        with pytest.raises(ValidationError):
            project.add_target(rid, "bad", ra=ra, dec=dec, **kw)
    project.update_target(t["id"], distance_mpc="")                 # clearing a field in the editor
