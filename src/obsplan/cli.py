"""obsplan command line.

    obsplan serve                      open the planning workspace in a browser
    obsplan data-dir ~/Research/obsplan-data   choose where your runs are kept
    obsplan where                      show where everything is stored
    obsplan demo                       load the bundled demo run
    obsplan visibility -d 2027-03-09 -t targets.csv --plot night.png
    obsplan standards --blue BM:4950 --red RH2:6600 -d 2027-03-09
    obsplan coverage --blue BM:4950 --red RH2:6600 --velocity 1105
    obsplan starlist "KCWI demo" --night 2027-03-09 -o 2027mar09.lst
    obsplan check-starlist my_starlist.txt
"""
from __future__ import annotations

import argparse
import datetime
import json

import numpy as np
import sys
from pathlib import Path


def _project(args):
    from .project import Project
    return Project(args.db) if getattr(args, "db", None) else Project()


def _run_id(p, ref) -> int:
    runs = p.list_runs(include_archived=True)
    if str(ref).isdigit():
        return int(ref)
    for r in runs:
        if r["name"].lower() == str(ref).lower():
            return r["id"]
    matches = [r for r in runs if str(ref).lower() in r["name"].lower()]
    if len(matches) == 1:
        return matches[0]["id"]
    sys.exit(f"No unique run matching {ref!r}. Runs: " + ", ".join(f"{r['id']}:{r['name']}" for r in runs))


def _night_id(p, rid, date):
    for n in p.get_run(rid)["nights"]:
        if n["date"] == date:
            return n["id"]
    sys.exit(f"Run has no night {date}")


def _arm(s):
    if not s:
        return None, None
    g, _, w = s.partition(":")
    return g.upper(), float(w) if w else None


def _table(rows, cols):
    widths = [max(len(str(c)), *(len(str(r.get(c, "") if r.get(c) is not None else "")) for r in rows)) for c in cols]
    print("  ".join(str(c).ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(str(r.get(c, "") if r.get(c) is not None else "").ljust(w) for c, w in zip(cols, widths)))


# ---------------------------------------------------------------- commands
def _first_run_choose_data_dir():
    """Ask once, in the terminal, where to keep the data (only if nothing is configured yet)."""
    from .settings import settings
    if settings.configured:
        return
    default = settings.data_dir
    if sys.stdin.isatty():
        print("obsplan keeps your runs, backups and exports in one data folder of your choice.")
        ans = input(f"Data folder [{default}]: ").strip()
        path = Path(ans).expanduser() if ans else default
    else:
        path = default
    p = settings.set_data_dir(path)
    print(f"Data folder: {p}  (change later with `obsplan data-dir PATH --move`)")


def cmd_data_dir(args):
    import shutil
    from .settings import settings
    cur = settings.data_dir
    if not args.path:
        print(f"{cur}  ({settings.data_dir_source})")
        return
    new = Path(args.path).expanduser().resolve()
    if new == cur:
        print(f"Already using {new}")
        return
    if (new / "obsplan.sqlite").exists() and args.move:
        sys.exit(f"{new} already contains obsplan.sqlite; not moving on top of it (omit --move to just switch to it)")
    if args.move and cur.exists():
        new.mkdir(parents=True, exist_ok=True)
        # the database is copied consistently with SQLite's backup API, everything else as files
        from .project.archive import snapshot_db  # noqa: F401  (imports sqlite3 helpers)
        import sqlite3
        if (cur / "obsplan.sqlite").exists():
            a, b = sqlite3.connect(str(cur / "obsplan.sqlite")), sqlite3.connect(str(new / "obsplan.sqlite"))
            with b:
                a.backup(b)
            a.close()
            b.close()
        for sub in ("backups", "exports"):
            if (cur / sub).exists():
                shutil.copytree(cur / sub, new / sub, dirs_exist_ok=True)
        print(f"Copied your data to {new}. The old folder {cur} was left in place; delete it once you have checked.")
    settings.set_data_dir(new)
    if settings.data_dir_source != "config":
        print(f"Note: {settings.data_dir_source} is set and takes precedence over the saved folder.")
    print(f"Data folder is now {new}" + ("" if (new / "obsplan.sqlite").exists() or args.move else " (new, empty)"))


def cmd_serve(args):
    import os
    if not args.db:
        _first_run_choose_data_dir()
    if args.offline:
        os.environ["OBSPLAN_OFFLINE"] = "1"
    if args.db:
        os.environ["OBSPLAN_DB"] = str(Path(args.db).resolve())
    from .web.app import serve
    serve(host=args.host, port=args.port, open_browser=not args.no_browser)


def cmd_demo(args):
    from .examples import load_demo
    p = _project(args)
    out = load_demo(p)
    r = out["run"]
    print(f"Created run {r['id']}: {r['name']}  ({p.path})")
    for k, v in out["reports"].items():
        if k == "targets":
            print(f"  catalog: {len(v['created'])} targets")
        else:
            print(f"  {k}: {len(v['created_pointings'])} pointings, standards {v['standards']}"
                  + (f", renamed {len(v['renamed'])}" if v["renamed"] else ""))
    print("Next: obsplan serve")


def cmd_runs(args):
    p = _project(args)
    _table(p.list_runs(include_archived=True), ["id", "name", "semester", "instrument", "n_nights", "n_targets", "n_pointings"])


def cmd_where(args):
    p = _project(args)
    i = p.storage_info()
    b = i["backups"]
    print(f"data       {i['data_dir']}  (set by {i['data_dir_source']})")
    print(f"database   {i['database']}  ({i['database_bytes'] / 1e6:.1f} MB)")
    print(f"backups    {b['directory']}{'  (OBSPLAN_BACKUP_DIR)' if b['configured_by_env'] else ''}")
    print(f"           last run export {b['last_run_export'] or 'never'}, last snapshot {b['last_snapshot'] or 'never'}, "
          f"{len(b['snapshots'])} snapshot(s), {len(b['run_files'])} run file(s)")
    print(f"exports    {i['exports']}")
    print(f"cache      {i['cache']}  (downloaded images / NED answers; safe to delete)")
    print(f"config     {i['config']}")


def cmd_backup(args):
    p = _project(args)
    if args.to:
        import os
        os.environ["OBSPLAN_BACKUP_DIR"] = args.to
        from .project.archive import AutoBackup
        p.backups = AutoBackup(p.engine, p.path)
    r = p.backup_now()
    print(f"Backed up to {p.backups.dir}: {len(r['exported'])} run file(s), snapshot {r['snapshot']}")


def cmd_export_run(args):
    from .project.archive import write_json, slug
    p = _project(args)
    data = p.export_run_archive(_run_id(p, args.run))
    out = Path(args.output or f"{slug(data['run_name'])}.obsplan.json")
    write_json(data, out)
    n = {k: len(v) for k, v in data["tables"].items() if v}
    print(f"Wrote {out}  ({', '.join(f'{v} {k}' for k, v in n.items())})")


def cmd_import_run(args):
    import json
    p = _project(args)
    r = p.import_run_archive(json.loads(Path(args.file).read_text()), rename=args.name)
    print(f"Imported as run {r['run_id']}: {r['name']}")


def cmd_restore(args):
    """Replace the database with a snapshot (the current one is snapshotted first)."""
    import shutil
    from .project.archive import snapshot_db
    from .project.db import make_engine
    from sqlalchemy import text
    src = Path(args.snapshot)
    eng = make_engine(src)
    with eng.connect() as c:
        runs = [r[0] for r in c.execute(text("select name from runs"))]
    eng.dispose()
    p = _project(args)
    print(f"Snapshot {src.name} contains {len(runs)} run(s): {', '.join(runs) or '-'}")
    if not args.yes and input(f"Replace {p.path}? A snapshot of the current database is kept. [y/N] ").lower() != "y":
        return
    keep = snapshot_db(p.path, p.backups.dir / "snapshots", tag="before-restore")
    p.engine.dispose()
    for ext in ("-wal", "-shm"):
        Path(str(p.path) + ext).unlink(missing_ok=True)
    shutil.copyfile(src, p.path)
    print(f"Restored. Previous database kept as {keep}")


def cmd_night_plan(args):
    from .exporters.nightplan import write_night_plan
    p = _project(args)
    rid = _run_id(p, args.run)
    run = p.get_run(rid)
    n = next((x for x in run["nights"] if x["date"] == args.night or str(x["id"]) == str(args.night)), None)
    if n is None:
        sys.exit(f"no night {args.night} in {run['name']} (nights: {', '.join(x['date'] for x in run['nights'])})")
    d = datetime.date.fromisoformat(n["date"])
    out = Path(args.output or f"{d.year}{d.strftime('%b').lower()}{d.day:02d}_plan.html")
    write_night_plan(p, rid, n["id"], out, charts=not args.no_charts)
    print(f"Wrote {out} — open it in a browser and print (or save as PDF)")


def cmd_new_run(args):
    p = _project(args)
    r = p.create_run(args.name, semester=args.semester, observatory=args.observatory, pi=args.pi)
    for d in args.night or []:
        p.add_night(r["id"], d)
    print(f"Created run {r['id']}: {r['name']}")


def cmd_import(args):
    p = _project(args)
    rid = _run_id(p, args.run)
    text = Path(args.file).read_text()
    if args.starlist:
        res = p.import_starlist(rid, text, dry_run=args.dry_run, on_conflict=args.on_conflict)
    else:
        res = p.import_targets(rid, args.file, dry_run=args.dry_run, group=args.group)
        if args.dry_run:
            res = dict(mapping=res["mapping"], n_rows=res["n_rows"], issues=res["issues"],
                       targets=[(t["name"], t["action"]) for t in res["targets"]])
    print(json.dumps(res, indent=1, default=str))


def cmd_resolve(args):
    from .resolvers.ned import resolve
    rows = []
    for n in args.names:
        r = resolve(n, use_cache=not args.refresh)
        rows.append(dict(query=n, name=r.name, ra=None if r.ra is None else round(r.ra, 6),
                         dec=None if r.dec is None else round(r.dec, 6), cz=r.velocity_kms, z=r.redshift,
                         dist_mpc=r.distance_mpc, method=r.distance_method, source=r.source,
                         warnings="; ".join(r.warnings)))
    _table(rows, ["query", "name", "ra", "dec", "cz", "z", "dist_mpc", "method", "source", "warnings"])


def _load_targets(args):
    tg = []
    if args.targets:
        p = Path(args.targets)
        if p.suffix in (".lst",) or "starlist" in p.name or args.starlist:
            from .catalog.io import parse_starlist
            tg = [dict(name=e["name"], ra=e["ra"], dec=e["dec"]) for e in parse_starlist(p.read_text())[0]]
        else:
            from .catalog.io import read_targets
            tg = read_targets(p)[0]
    for c in args.coord or []:
        name, ra, dec = c.split(None, 2) if c.count(" ") >= 2 and "," not in c else (c, None, None)
        from .astronomy.coords import parse_coord
        cc = parse_coord(f"{ra} {dec}" if dec else ra)
        tg.append(dict(name=name, ra=float(cc.ra.deg), dec=float(cc.dec.deg)))
    for n in args.name or []:
        from .resolvers.ned import resolve
        r = resolve(n)
        if not r.ok:
            sys.exit(f"Could not resolve {n}: {r.warnings}")
        tg.append(dict(name=n, ra=r.ra, dec=r.dec))
    return tg


def cmd_visibility(args):
    from .astronomy.visibility import Constraints, compute_visibility
    cons = Constraints(max_airmass=args.max_airmass, twilight=args.twilight, min_moon_sep_deg=args.moon_sep)
    if args.run:
        p = _project(args)
        rid = _run_id(p, args.run)
        v = p.visibility(rid, _night_id(p, rid, args.date), constraints=cons.to_dict())
    else:
        tg = _load_targets(args)
        if not tg:
            sys.exit("Give targets with -t FILE, -c 'name ra dec' or -n NAME (or --run)")
        v = compute_visibility(tg, args.date, args.site, cons)
    from .astronomy.visibility import local_str, resolve_tz
    nt, s, tz = v.night, v.site, args.time
    L = lambda t: local_str(t, s, tz=tz)
    zname = datetime.datetime.now(resolve_tz(tz, s)).tzname()
    print(f"{s.name} — night of {v.date} (times in {zname})")
    print(f"  sunset {L(nt.sunset)}  12° {L(nt.nautical[0])}–{L(nt.nautical[1])}"
          f"  18° {L(nt.astronomical[0])}–{L(nt.astronomical[1])}  sunrise {L(nt.sunrise)}"
          f"  | Moon {nt.moon_illumination:.0%}  | LST@midnight {nt.lst_midnight_h:.2f} h\n")
    _table(v.summary(tz=tz), ["name", "usable_hours", "best_airmass", "transit", "windows", "reasons"])
    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        ax = v.plot(tz=args.time)
        plt.savefig(args.plot, dpi=150, bbox_inches="tight")
        print(f"\nplot written to {args.plot}")


def cmd_coverage(args):
    from .instruments.kcwi import KCWI, KCWIConfig
    from .astronomy.lines import z_from_velocity
    bg, bw = _arm(args.blue)
    rg, rw = _arm(args.red)
    cfg = KCWIConfig(slicer=args.slicer, blue_grating=bg, blue_cwave=bw, red_grating=rg, red_cwave=rw,
                     binning=args.binning, nas=args.nas)
    z = args.z if args.z is not None else z_from_velocity(args.velocity or 0.0)
    cov = KCWI().coverage(cfg, z=z, lines=args.lines.split(",") if args.lines else None, dv_kms=args.dv)
    print(f"Bands: " + ", ".join(f"{k} {a:.0f}–{b:.0f} Å" for k, (a, b) in cov["bands"].items()) + f"   (z = {z:.5f})")
    for arm, r in cov["resolution"].items():
        print(f"  {arm}: {r['grating']} R{'>' if r['lower_limit'] else '~'}{r['resolving_power']}  "
              f"Δv≈{r['velocity_resolution_kms']} km/s  {r['dispersion_A_per_pix']:.3f} Å/pix")
    for m in cov["validation"]["messages"]:
        print(f"  [{m['level']}] {m['text']}")
    print()
    _table(cov["lines"], ["label", "rest", "observed", "status", "arm"])


def cmd_standards(args):
    from .instruments.kcwi import KCWI, KCWIConfig
    bg, bw = _arm(args.blue)
    rg, rw = _arm(args.red)
    cfg = KCWIConfig(slicer=args.slicer, blue_grating=bg, blue_cwave=bw, red_grating=rg, red_cwave=rw, nas=args.nas)
    k = KCWI()
    print("Bands: " + ", ".join(f"{a} {x:.0f}–{y:.0f} Å" for a, (x, y) in k.bands(cfg).items()))
    rows = k.recommend_standards(cfg, date=args.date, max_airmass=args.max_airmass, include_unusable=args.all,
                                 limit=args.limit, tz=args.time)
    for r in rows:
        r["points"] = " / ".join(f"{a}:{x['n_points']}" for a, x in r["arms"].items())
        r["ref_dλ"] = r["median_dw_A"]
    cols = ["name", "status", "points", "ref_dλ", "vmag", "sptype"] + (["usable_hours", "best_airmass", "transit_local"] if args.date else [])
    _table(rows, cols)
    print("\nstatus: good ≥ 20 reference points per arm, sparse 5–19 (crude), unusable < 5 or band not spanned"
          " (KCWI DRP calibration guidance). Use these exact names as OBJECT so the DRP matches them.")


def cmd_starlist(args):
    p = _project(args)
    rid = _run_id(p, args.run)
    nid = _night_id(p, rid, args.night) if args.night else None
    res = p.starlist(rid, night_id=nid, include_standards=not args.no_standards, style=args.style,
                     comments=not args.no_comments)
    if args.output:
        Path(args.output).write_text(res["text"])
        print(f"wrote {res['n']} lines to {args.output}")
    else:
        print(res["text"], end="")
    for n in res["notes"]:
        print("note:", n, file=sys.stderr)


def cmd_check_starlist(args):
    from .exporters.starlist import validate_starlist
    from .catalog.io import parse_starlist
    from .instruments.kcwi.standards import check_names
    text = Path(args.file).read_text()
    probs = validate_starlist(text)
    entries, _ = parse_starlist(text)
    print(f"{len(entries)} entries; {len(probs)} formatting problem(s)")
    for pr in probs:
        print(f"  line {pr['line']}: {pr['message']}")
    std_like = [e["name"] for e in entries if e.get("pa") is None]
    names = check_names(std_like)
    ren = [n for n in names if n["rename_to"]]
    miss = [n["name"] for n in names if not n["has_reference"] and not n["rename_to"]]
    ok = [n["name"] for n in names if n["has_reference"]]
    if ok:
        print("DRP standards recognized: " + ", ".join(ok))
    if ren:
        print("In the DRP library under another name — use the DRP name as OBJECT or the DRP will not match them: "
              + ", ".join(f"{n['name']} -> {n['rename_to']}" for n in ren))
    if miss:
        print("Entries without rotdest and without a KCWI DRP reference spectrum (cannot be used as flux standards "
              "by the DRP): " + ", ".join(miss))


def cmd_charts(args):
    p = _project(args)
    rid = _run_id(p, args.run)
    out = Path(args.output or ".")
    out.mkdir(parents=True, exist_ok=True)
    for t in p.list_targets(rid, kind="science"):
        if args.target and t["name"] != args.target:
            continue
        if not t["n_pointings"]:
            continue
        f = out / f"{t['name']}_chart.{args.format}"
        r = p.finding_chart(t["id"], path=f, show_slices=args.slices)
        w = r["cutout"]["warnings"]
        print(f"{f}" + (f"   ({w[0]})" if w else ""))


def cmd_regions(args):
    p = _project(args)
    rid = _run_id(p, args.run)
    txt = p.regions(rid, slices=args.slices)
    if args.output:
        Path(args.output).write_text(txt)
        print(f"wrote {args.output}")
    else:
        print(txt)


def cmd_verify_pa(args):
    from .tools.verify_pa import compare
    rows = compare(args.cubes)
    for r in rows:
        if "difference_deg" in r:
            print(f"{r['file']}: {r['rot_keyword']}={r['rotdest']:.2f}  measured slice-axis PA {r['slice_axis_pa']:.2f}  "
                  f"planner predicts {r['predicted_slice_axis_pa']:.2f}  diff {r['difference_deg']:+.2f} deg  [{r['status']}]")
        else:
            print(f"{r['file']}: {r['status']}")
    d = [r["difference_deg"] for r in rows if "difference_deg" in r]
    if d:
        print(f"\nmedian difference {np.median(d):+.2f} deg over {len(d)} cube(s). If consistent and non-zero, set "
              "geometry.rotdest_offset_deg in instruments/kcwi/definition.yaml; if all agree within 1 deg, set "
              "pa_convention_verified: true.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="obsplan", description="Observing planner for Keck/KCWI",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--data", help="data folder for this command (default: the saved one, see `obsplan data-dir`)")
    ap.add_argument("--db", help="use this database file directly (advanced; default <data folder>/obsplan.sqlite)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="start the web app")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.add_argument("--offline", action="store_true", help="never use the network (cached data only)")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("demo", help="load the bundled demo run")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("runs", help="list runs")
    s.set_defaults(fn=cmd_runs)

    s = sub.add_parser("data-dir", help="show or choose the folder where your runs, backups and exports are kept")
    s.add_argument("path", nargs="?")
    s.add_argument("--move", action="store_true", help="copy the current data into the new folder")
    s.set_defaults(fn=cmd_data_dir)

    s = sub.add_parser("night-plan", help="printable night plan (HTML with finding charts; print or save as PDF)")
    s.add_argument("run")
    s.add_argument("--night", required=True, help="night date (YYYY-MM-DD) or id")
    s.add_argument("-o", "--output")
    s.add_argument("--no-charts", action="store_true")
    s.set_defaults(fn=cmd_night_plan)

    s = sub.add_parser("where", help="show where runs, backups and caches are stored")
    s.set_defaults(fn=cmd_where)

    s = sub.add_parser("backup", help="write run archives (JSON) and a database snapshot now")
    s.add_argument("--to", help="backup folder (default ~/.obsplan/backups or $OBSPLAN_BACKUP_DIR)")
    s.set_defaults(fn=cmd_backup)

    s = sub.add_parser("export-run", help="write one run as a portable, re-importable JSON archive")
    s.add_argument("run")
    s.add_argument("-o", "--output")
    s.set_defaults(fn=cmd_export_run)

    s = sub.add_parser("import-run", help="import a run archive (JSON) as a new run")
    s.add_argument("file")
    s.add_argument("--name", help="name for the imported run")
    s.set_defaults(fn=cmd_import_run)

    s = sub.add_parser("restore", help="replace the database with a snapshot from backups/snapshots")
    s.add_argument("snapshot")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_restore)

    s = sub.add_parser("new-run", help="create a run")
    s.add_argument("name")
    s.add_argument("--semester")
    s.add_argument("--pi")
    s.add_argument("--observatory", default="keck2")
    s.add_argument("--night", action="append", help="observing night (local evening date), repeatable")
    s.set_defaults(fn=cmd_new_run)

    s = sub.add_parser("import", help="import a catalog (CSV/ECSV/text) or a Keck starlist into a run")
    s.add_argument("run")
    s.add_argument("file")
    s.add_argument("--starlist", action="store_true")
    s.add_argument("--group")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--on-conflict", choices=["skip", "rename"], default="skip")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("resolve", help="look up names in NED (coords, cz, distance)")
    s.add_argument("names", nargs="+")
    s.add_argument("--refresh", action="store_true", help="ignore the cache")
    s.set_defaults(fn=cmd_resolve)

    s = sub.add_parser("visibility", help="airmass / observable windows for one night")
    s.add_argument("-d", "--date", required=True, help="local evening date, e.g. 2027-03-09")
    s.add_argument("-t", "--targets", help="catalog or starlist file")
    s.add_argument("--starlist", action="store_true", help="treat --targets as a Keck starlist")
    s.add_argument("-c", "--coord", action="append", help="'name ra dec' (deg or sexagesimal), repeatable")
    s.add_argument("-n", "--name", action="append", help="resolve a name with NED, repeatable")
    s.add_argument("--run", help="use a run's targets instead")
    s.add_argument("--site", default="keck2")
    s.add_argument("--max-airmass", type=float, default=2.0)
    s.add_argument("--twilight", default="nautical", choices=["sunset", "civil", "nautical", "astronomical"])
    s.add_argument("--moon-sep", type=float, default=0.0)
    s.add_argument("--plot", help="write an airmass plot (png/pdf)")
    s.add_argument("--time", default="site", help="time zone: site (HST), utc, local (this computer) or an IANA name")
    s.set_defaults(fn=cmd_visibility)

    for name, fn, hlp in (("coverage", cmd_coverage, "which lines a KCWI configuration covers"),
                          ("standards", cmd_standards, "rank DRP flux standards for a configuration")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("--slicer", default="medium", choices=["large", "medium", "small"])
        s.add_argument("--blue", help="grating:cwave, e.g. BM:4950")
        s.add_argument("--red", help="grating:cwave, e.g. RH2:6600")
        s.add_argument("--nas", action="store_true")
        s.add_argument("--binning", default="1x1")
        if name == "coverage":
            s.add_argument("--z", type=float)
            s.add_argument("--velocity", type=float, help="cz in km/s")
            s.add_argument("--dv", type=float, default=300.0, help="+/- velocity range (km/s)")
            s.add_argument("--lines", help="comma-separated line keys (default: all)")
        else:
            s.add_argument("-d", "--date")
            s.add_argument("--max-airmass", type=float, default=1.6)
            s.add_argument("--limit", type=int, default=15)
            s.add_argument("--all", action="store_true", help="include unusable stars")
            s.add_argument("--time", default="site", help="time zone for transit times: site, utc, local or IANA")
        s.set_defaults(fn=fn)

    s = sub.add_parser("starlist", help="export a Keck starlist")
    s.add_argument("run")
    s.add_argument("--night", help="only blocks scheduled on this night, in time order")
    s.add_argument("--no-standards", action="store_true")
    s.add_argument("--style", choices=["keck", "precise"], default="keck",
                   help="keck: HH MM SS.SS +DD MM SS.S (documented pattern); precise: 4 decimals")
    s.add_argument("--no-comments", action="store_true", help="omit the header and inline comments")
    s.add_argument("-o", "--output")
    s.set_defaults(fn=cmd_starlist)

    s = sub.add_parser("check-starlist", help="validate a starlist and check DRP standard names")
    s.add_argument("file")
    s.set_defaults(fn=cmd_check_starlist)

    s = sub.add_parser("charts", help="finding charts for every target with pointings")
    s.add_argument("run")
    s.add_argument("-o", "--output", help="directory")
    s.add_argument("--target")
    s.add_argument("--format", default="pdf", choices=["pdf", "png"])
    s.add_argument("--slices", action="store_true")
    s.set_defaults(fn=cmd_charts)

    s = sub.add_parser("verify-pa", help="check the PA/rotator convention against reduced KCWI cubes")
    s.add_argument("cubes", nargs="+")
    s.set_defaults(fn=cmd_verify_pa)

    s = sub.add_parser("regions", help="DS9 region file of all footprints")
    s.add_argument("run")
    s.add_argument("-o", "--output")
    s.add_argument("--slices", action="store_true")
    s.set_defaults(fn=cmd_regions)

    args = ap.parse_args(argv)
    from .net import use_system_certificates
    use_system_certificates()            # HTTPS trusts the same certificates as your browser
    if args.data:
        from .settings import settings
        settings.data_override = Path(args.data).expanduser().resolve()
    args.fn(args)


if __name__ == "__main__":
    main()
