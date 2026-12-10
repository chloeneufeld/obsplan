from pathlib import Path

import pytest

from obsplan.catalog import read_targets, parse_starlist, group_starlist_entries
from obsplan.exporters.starlist import write_starlist, validate_starlist, StarlistEntry, safe_name

EX = Path(__file__).resolve().parents[1] / "src" / "obsplan" / "examples" / "demo"


def test_demo_catalog():
    t, issues = read_targets(EX / "targets.csv")
    assert len(t) == 11
    m = {x["name"]: x for x in t}
    assert m["NGC4214"]["distance_mpc"] == pytest.approx(2.93)
    assert m["UGC5340"]["distance_mpc"] is None                 # 0.0 means unknown
    assert any("treated as unknown" in i["message"] for i in issues)


@pytest.mark.parametrize("fn", ["starlist_night1.txt", "starlist_night2.txt", "starlist_night3.txt"])
def test_demo_starlists_valid_and_round_trip(fn):
    text = (EX / fn).read_text()
    assert validate_starlist(text) == []
    entries, issues = parse_starlist(text)
    assert entries and not issues
    out, notes = write_starlist([StarlistEntry(name=e["name"], ra=e["ra"], dec=e["dec"], pa=e.get("pa"),
                                               raoffset=e.get("raoffset"), decoffset=e.get("decoffset")) for e in entries],
                               style="precise")
    again, _ = parse_starlist(out)
    for a, b in zip(entries, again):
        assert a["name"] == b["name"] and abs(a["ra"] - b["ra"]) < 1e-7 and abs(a["dec"] - b["dec"]) < 1e-7
        assert a.get("pa") == b.get("pa")


def test_written_line_matches_previous_tool():
    out, _ = write_starlist([StarlistEntry("NGC4214_p0", 183.910572, 36.3286066, pa=60)], style="precise")
    assert out.strip().endswith("NGC4214_p0      12 15 38.5373  36 19 42.9838 2000 rotdest=60.00 rotmode=pa")


def test_names_shortened_and_unique():
    used = set()
    a, _ = safe_name("a_very_long_target_name_p0", used)
    b, notes = safe_name("a_very_long_target_name_p1", used)
    assert len(a) <= 15 and len(b) <= 15 and a != b and notes


def test_validator_catches_problems():
    bad = "this_name_is_too_long 10 00 24.00  00 30 00.00 2000\nok              10 00 24.00\t00 30 00.00 2000 rotdest = 5\n"
    msgs = " ".join(p["message"] for p in validate_starlist(bad))
    assert "15 characters" in msgs and "tab" in msgs and "spaces around" in msgs


def test_grouping_roles():
    e, _ = parse_starlist((EX / "starlist_night3.txt").read_text() + (EX / "starlist_night2.txt").read_text())
    g = group_starlist_entries(e)
    roles = {x["name"]: x["role"] for v in g.values() for x in v}
    assert roles["NGC4861_of"] == "sky" and roles["NGC5253_OS_1"] == "offset" and roles["NGC2366_sky"] == "sky"
    assert {x["name"] for x in g["NGC5253"]} == {"NGC5253_C", "NGC5253_OS_1", "NGC5253_OS_2"}


def test_keck_pattern_style():
    out, notes = write_starlist([StarlistEntry("field_p0", 150.1, 0.5, pa=60),
                                 StarlistEntry("gd50", 57.208583, -0.975111, comment="DA2 — white dwarf")],
                                header="Run — test")
    lines = out.splitlines()
    assert lines[0] == "# Run - test"
    assert lines[1] == "field_p0        10 00 24.00  +00 30 00.0 2000 rotdest=60.00 rotmode=pa"
    assert lines[2].startswith("gd50            03 48 50.06  -00 58 30.4 2000")
    assert all(ord(c) < 128 for c in out) and validate_starlist(out) == [] and not notes
    bare, _ = write_starlist([StarlistEntry("x", 1, 1, comment="hi")], header="h", comments=False)
    assert "#" not in bare


def test_keck_style_rounding_is_small():
    import numpy as np
    text = (EX / "starlist_night1.txt").read_text()
    entries, _ = parse_starlist(text)
    out, _ = write_starlist([StarlistEntry(name=e["name"], ra=e["ra"], dec=e["dec"], pa=e.get("pa")) for e in entries])
    again, _ = parse_starlist(out)
    for a, b in zip(entries, again):
        dra = (a["ra"] - b["ra"]) * 3600 * np.cos(np.radians(a["dec"]))
        assert abs(dra) <= 0.076 and abs(a["dec"] - b["dec"]) * 3600 <= 0.051   # half a rounding step
