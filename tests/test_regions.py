"""DS9 region files read as pointings: boxes, obsplan's own polygons, centers, and the errors worth explaining."""
import pytest

from obsplan.catalog.regions import parse_ds9_regions
from obsplan.project import Project, ValidationError

SLICERS = dict(small=dict(across_arcsec=8.4), medium=dict(across_arcsec=16.5), large=dict(across_arcsec=33.0))
L = 20.4


def parse(text):
    return parse_ds9_regions(text, L, SLICERS)


def test_box_angle_and_which_side_is_the_slice_axis():
    # DS9 turns a box from north toward east; the height axis points at the angle
    it = parse('fk5\nbox(183.9133,36.3269,16.5",20.4",30) # text={core}')["items"][0]
    assert (it["pa"], it["along_arcsec"], it["across_arcsec"], it["slicer"], it["label"], it["role"]) == (30, 20.4, 16.5, "medium", "core", "science")
    it = parse('fk5;box(12:15:39.2,+36:19:37,20.4",8.4",30)')["items"][0]            # width is the slice axis: PA = angle + 90
    assert it["pa"] == 120 and it["slicer"] == "small" and it["ra"] == pytest.approx(183.91333, abs=1e-4) and it["dec"] == pytest.approx(36.32694, abs=1e-4)
    it = parse("icrs\nbox(183.9,36.3,0.0091667,0.0056667,0)")["items"][0]            # plain numbers are degrees: 33" x 20.4"
    assert it["pa"] == 0 and it["slicer"] == "large"
    it = parse('fk5\nbox(183.9,36.3,40",12",10)')["items"][0]                        # neither side is a slice long
    assert it["pa"] == 100 and "longer side" in it["note"] and it["slicer"] is None


def test_centers_sky_guess_skipped_shapes_and_systems():
    out = parse('circle(183.9,36.3,5") # text={NGC4214_sky}\nfk5\npoint(183.91,36.31) # point=cross\n'
                '-box(183.9,36.3,5",5",0)\nellipse(183.9,36.3,5",3",0)\nline(1,2,3,4)')
    a, b = out["items"]
    assert a["role"] == "sky" and a["pa"] == 0 and "PA 0" in a["note"] and b["shape"] == "point"
    assert any("no coordinate system" in w for w in parse('box(183.9,36.3,16.5",20.4",0)')["warnings"])
    assert any("Skipped" in w for w in out["warnings"])
    with pytest.raises(ValueError, match="image"):
        parse("image\nbox(512,512,60,80,0)")


def test_round_trip_with_the_export(tmp_path):
    """What obsplan exports comes back as the same pointings, PAs beyond 180 included."""
    p = Project(tmp_path / "t.sqlite")
    rid = p.create_run("reg")["id"]
    t = p.add_target(rid, "X", ra=183.91333, dec=36.32694)
    a = p.add_pointing(t["id"], pa=37.5, east_arcsec=5, north_arcsec=-3)
    b = p.add_pointing(t["id"], pa=250, east_arcsec=-20, north_arcsec=12)
    s = p.add_pointing(t["id"], pa=0, role="sky", east_arcsec=120)
    text = p.regions(rid, t["id"])
    t2 = p.add_target(rid, "Y", ra=183.91333, dec=36.32694)
    pre = p.preview_regions(t2["id"], text)
    boxes = [i for i in pre["items"] if i["shape"] == "polygon"]
    assert [i["role"] for i in boxes] == ["science", "science", "sky"] and [i["pa"] for i in boxes] == pytest.approx([37.5, 250, 0], abs=0.05)
    assert (boxes[0]["east_arcsec"], boxes[0]["north_arcsec"]) == pytest.approx((5, -3), abs=0.05) and boxes[0]["slicer"] == "medium"
    cfg = p.add_configuration(rid, "other", dict(p.list_configurations(rid)[0]["params"], slicer="small"))
    made = p.import_pointings(t2["id"], [dict(i, name=i["label"]) for i in boxes], configuration_id=cfg["id"])
    assert all(m["configuration_id"] == cfg["id"] for m in made) and [m["role"] for m in made] == ["science", "science", "sky"]
    for m, src in zip(made, (a, b, s)):
        assert (m["ra"], m["dec"]) == pytest.approx((src["ra"], src["dec"]), abs=2e-6) and m["pa"] == pytest.approx(src["pa"], abs=0.05)
        assert m["name"] != src["name"] and m["name"].startswith("Y_")                 # names in use are replaced
    with pytest.raises(ValidationError, match="fk5"):
        p.preview_regions(t2["id"], "physical\nbox(1,2,3,4,0)")


def test_target_export_reads_back_as_the_same_pointings(tmp_path):
    """"Export DS9 regions" on a target is the inverse of "Import DS9 regions": positions, angles (including the
    half-turn), names and sky pointings survive the round trip."""
    from fastapi.testclient import TestClient
    from obsplan.web.app import create_app
    db = tmp_path / "reg.sqlite"
    p = Project(db)
    rid = p.create_run("regions")["id"]
    t = p.add_target(rid, "NGC 4214", ra=183.91333, dec=36.32694)
    other = p.add_target(rid, "Elsewhere", ra=10.0, dec=-5.0)
    p.add_pointing(other["id"], pa=10)
    made = [p.add_pointing(t["id"], pa=30.0, name="core"), p.add_pointing(t["id"], pa=215.5, east_arcsec=25, north_arcsec=-8, name="arm"),
            p.add_pointing(t["id"], pa=30.0, east_arcsec=120, role="sky", name="core_sky")]
    r = TestClient(create_app(str(db))).get(f"/api/targets/{t['id']}/regions.reg")
    assert r.status_code == 200 and 'filename="NGC_4214_pointings.reg"' in r.headers["content-disposition"]
    text = r.text
    assert text.startswith("# Region file format: DS9") and "\nfk5\n" in text and text.count("polygon(") == 3   # this target only
    back = [it for it in p.preview_regions(t["id"], text)["items"] if it["shape"] == "polygon"]
    assert [(it["label"], it["role"]) for it in back] == [("core", "science"), ("arm", "science"), ("core_sky", "sky")]
    for it, m in zip(back, made):
        assert it["pa"] == pytest.approx(m["pa"], abs=0.02) and it["slicer"] == "medium"
        assert it["ra"] == pytest.approx(m["ra"], abs=1e-6) and it["dec"] == pytest.approx(m["dec"], abs=1e-6)
