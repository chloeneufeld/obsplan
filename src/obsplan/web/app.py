"""Local web app: FastAPI JSON API + server-rendered pages (Jinja2 + Alpine.js).

The API routes are thin adapters over ``obsplan.project.Project``.  Binds to
localhost only; there is no telescope control.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import os
import threading
import webbrowser
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import OperationalError

from .. import __version__
from ..instruments import get_instrument
from ..observatories import get_site, list_sites
from ..project import NotFound, Project, StaleRevision, ValidationError
from ..settings import settings

HERE = Path(__file__).parent
PAGES = ["overview", "instrument", "targets", "schedule", "tonight", "log", "exports", "settings"]

def create_app(db_path: str | None = None) -> FastAPI:
    from ..net import use_system_certificates
    use_system_certificates()            # HTTPS trusts the same certificates as your browser
    app = FastAPI(title="obsplan", version=__version__)
    proj = Project(db_path or os.environ.get("OBSPLAN_DB") or None)
    app.state.project = proj
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    # cache-busting: page scripts and styles are requested as ?v=<version>-<newest file time>, so after an
    # upgrade the browser never mixes new pages with old cached JavaScript
    _newest = max((f.stat().st_mtime for f in (HERE / "static").rglob("*") if f.is_file()), default=0)
    templates.env.globals["asset_v"] = f"{__version__}-{int(_newest)}"
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def _revalidate_static(request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/static/") and "cache-control" not in resp.headers:
            resp.headers["Cache-Control"] = "no-cache"          # revalidate (cheap, ETag) instead of guessing
        return resp

    def J(x):
        """JSON-safe copy (numpy scalars -> float)."""
        return json.loads(json.dumps(x, default=float))

    async def _read_text(file, limit=20 * 1024 * 1024):
        raw = await file.read(limit + 1)
        if len(raw) > limit:
            raise ValidationError("file larger than 20 MB")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1")

    # ------------------------------------------------------------ errors
    def err(status, code, message, **details):
        return JSONResponse(status_code=status, content=dict(error=dict(code=code, message=message, details=details)))

    @app.exception_handler(StaleRevision)
    async def _stale(_, e: StaleRevision):
        return err(409, "stale_revision", str(e), current_revision=e.current)

    @app.exception_handler(NotFound)
    async def _nf(_, e: NotFound):
        return err(404, "not_found", str(e).strip("'\""))

    @app.exception_handler(ValidationError)
    async def _ve(_, e: ValidationError):
        return err(422, "invalid", str(e))

    @app.exception_handler(ValueError)
    async def _val(_, e: ValueError):
        return err(422, "invalid", str(e))

    @app.exception_handler(OperationalError)
    async def _db(_, e: OperationalError):
        """The database file could not be read or written: say so in the page instead of failing silently."""
        why = str(getattr(e, "orig", e))
        hint = ("The change was not saved; try it again. If your data folder is in OneDrive, Dropbox or iCloud, the sync "
                "program may have been using the file: wait for it to finish, or set the folder to stay on this computer.")
        if "locked" in why:
            hint = "The change was not saved because the database was busy; try it again. Is obsplan running twice?"
        return err(503, "storage", f"Could not write to your data folder ({why}). {hint}")

    @app.exception_handler(KeyError)
    async def _ke(_, e: KeyError):
        return err(404, "not_found", str(e).strip("'\""))

    # ------------------------------------------------------------ pages
    def ctx(request, run_id=None, page=None):
        runs = proj.list_runs()
        run = proj.get_run(run_id) if run_id else None
        site = get_site(run["observatory"]) if run else get_site("keck2")
        return dict(request=request, runs=runs, run=run, page=page, version=__version__,
                    offline=settings.offline, pages=PAGES, site_tz=site.timezone, site_lon=site.longitude_deg,
                    site_short=site.short)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "pages/index.html", ctx(request))

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        """Settings without an open run: data folder, backups, connection, display, instrument definition."""
        return templates.TemplateResponse(request, "pages/settings.html", ctx(request, None, "settings"))

    @app.get("/runs/{run_id}")
    def run_root(run_id: int):
        return RedirectResponse(f"/runs/{run_id}/overview")

    @app.get("/runs/{run_id}/print", response_class=HTMLResponse)
    def print_night(request: Request, run_id: int, night: int | None = None, tz: str | None = None):
        from ..exporters.nightplan import night_plan
        run = proj.get_run(run_id)
        if not run["nights"]:
            return HTMLResponse("<p>Add an observing night first.</p>")
        nid = night if night and any(n["id"] == night for n in run["nights"]) else run["nights"][0]["id"]
        return templates.TemplateResponse(request, "print/night_plan.html", dict(d=night_plan(proj, run_id, nid, tz_name=tz), tz=tz))

    # each target has its own page: details, its instrument setup and exposures, and its fields on the sky
    @app.get("/runs/{run_id}/targets/{target_id}", response_class=HTMLResponse)
    def target_page(request: Request, run_id: int, target_id: int):
        t = proj.get_target(target_id)
        if t["run_id"] != run_id:
            raise HTTPException(404)
        c = ctx(request, run_id, "targets")
        c["target"] = t
        return templates.TemplateResponse(request, "pages/target.html", c)

    @app.get("/runs/{run_id}/{page}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: int, page: str):
        target = request.query_params.get("target")
        if page == "targets" and target:          # links from reminders: /targets?target=ID[&pointing=ID]
            pt = request.query_params.get("pointing")
            return RedirectResponse(f"/runs/{run_id}/targets/{int(target)}" + (f"?pointing={int(pt)}" if pt else ""))
        if page not in PAGES:
            raise HTTPException(404)
        return templates.TemplateResponse(request, f"pages/{page}.html", ctx(request, run_id, page))

    # ------------------------------------------------------------ meta
    @app.get("/api/meta")
    def meta():
        return dict(version=__version__, offline=settings.offline, db=str(proj.path), cache=str(settings.cache_dir),
                    sites=[get_site(k).to_dict() for k in list_sites()])

    @app.get("/api/net/check")
    def net_check():
        """Can this computer reach the image and lookup services? (Settings → Connection)"""
        import time

        import requests

        from ..net import certificate_source, describe
        out = []
        if settings.offline:
            return dict(checks=[dict(name=n, ok=False, message="not checked: offline mode is on (OBSPLAN_OFFLINE / --offline)", ms=0)
                                for n in ("Legacy Surveys images", "NED lookups")],
                        certificates=certificate_source(), offline=True)
        for name, host, url in (("Legacy Surveys images", "legacysurvey.org",
                                 "https://www.legacysurvey.org/viewer/jpeg-cutout?ra=180&dec=30&layer=ls-dr10&pixscale=1&size=8"),
                                ("NED lookups", "NED", "https://ned.ipac.caltech.edu/")):
            t0 = time.time()
            try:
                r = requests.get(url, timeout=settings.http_timeout_s, headers={"User-Agent": settings.user_agent})
                ok = r.status_code < 500
                msg = "reachable" if ok else f"answered with HTTP {r.status_code}"
            except Exception as e:
                ok, msg = False, describe(e, host)
            out.append(dict(name=name, ok=ok, message=msg, ms=round(1000 * (time.time() - t0))))
        return dict(checks=out, certificates=certificate_source(), offline=settings.offline)

    @app.get("/api/instruments/{key}")
    def instrument_def(key: str):
        return get_instrument(key).describe()

    @app.get("/api/lines")
    def lines():
        from ..astronomy.lines import LINES, DEFAULT_LINES
        return dict(lines=[dict(key=l.key, label=l.label, wave=l.wave, kind=l.kind) for l in LINES.values()],
                    default=DEFAULT_LINES)

    # ------------------------------------------------------------ runs & nights
    @app.get("/api/runs")
    def runs():
        return proj.list_runs(include_archived=True)

    @app.post("/api/runs")
    def create_run(body: dict = Body(...)):
        name = body.pop("name", None) or "New run"
        nights = body.pop("nights", []) or []
        r = proj.create_run(name, **body)
        for d in nights:
            proj.add_night(r["id"], d)
        return r

    @app.post("/api/demo")
    def demo():
        from ..examples import load_demo
        return load_demo(proj)["run"]

    @app.get("/api/runs/{rid}")
    def get_run(rid: int):
        return proj.get_run(rid)

    @app.patch("/api/runs/{rid}")
    def patch_run(rid: int, body: dict = Body(...)):
        return proj.update_run(rid, body.pop("revision", None), **body)

    @app.delete("/api/runs/{rid}")
    def delete_run(rid: int):
        proj.delete_run(rid)
        return dict(ok=True)

    @app.post("/api/runs/{rid}/duplicate")
    def dup_run(rid: int, body: dict = Body(default={})):
        return proj.duplicate_run(rid, body.get("name"))

    @app.post("/api/runs/{rid}/nights")
    def add_night(rid: int, body: dict = Body(...)):
        return proj.add_night(rid, **body)

    @app.patch("/api/nights/{nid}")
    def patch_night(nid: int, body: dict = Body(...)):
        return proj.update_night(nid, body.pop("revision", None), **body)

    @app.delete("/api/nights/{nid}")
    def del_night(nid: int):
        proj.delete_night(nid)
        return dict(ok=True)

    @app.get("/api/runs/{rid}/overview")
    def overview(rid: int):
        tg = proj.list_targets(rid)
        pts = proj.list_pointings(rid)
        return dict(run=proj.get_run(rid), budget=proj.budget(rid), reminders=proj.reminders(rid),
                    counts=dict(targets=sum(1 for t in tg if t["kind"] == "science"), all_targets=len(tg),
                                pointings=sum(1 for x in pts if x["role"] == "science"),
                                configurations=len(proj.list_configurations(rid))))

    # ------------------------------------------------------------ targets
    @app.get("/api/runs/{rid}/targets")
    def targets(rid: int):
        return proj.list_targets(rid)

    @app.get("/api/runs/{rid}/targets/overview")
    def targets_overview(rid: int, vis: int = 1):
        """Planned time per target and when it is up on each night (Targets list, target switcher)."""
        return proj.target_overview(rid, with_visibility=bool(vis))

    @app.post("/api/runs/{rid}/targets")
    def add_target(rid: int, body: dict = Body(...)):
        name = body.pop("name")
        return proj.add_target(rid, name, **body)

    @app.get("/api/targets/{tid}")
    def get_target(tid: int):
        return proj.get_target(tid)

    @app.patch("/api/targets/{tid}")
    def patch_target(tid: int, body: dict = Body(...)):
        return proj.update_target(tid, body.pop("revision", None), **body)

    @app.delete("/api/targets/{tid}")
    def del_target(tid: int, remove_blocks: bool = False):
        proj.delete_target(tid, remove_blocks=remove_blocks)
        return dict(ok=True)

    @app.post("/api/runs/{rid}/targets/delete")
    def delete_targets(rid: int, body: dict = Body(...)):
        """Delete several targets.  ``check`` only reports which of them are on the schedule."""
        ids = [int(i) for i in body.get("ids") or []]
        if body.get("check"):
            return dict(scheduled=proj.scheduled_targets(ids))
        return proj.delete_targets(ids, remove_blocks=bool(body.get("remove_blocks")))

    @app.post("/api/runs/{rid}/targets/bulk")
    def bulk(rid: int, body: dict = Body(...)):
        return proj.bulk_update_targets(body["ids"], preview=body.get("preview", True), **body.get("fields", {}))

    @app.post("/api/runs/{rid}/targets/import")
    async def import_targets(rid: int, file: UploadFile | None = File(None), text: str | None = Form(None),
                             dry_run: bool = Form(True), mapping: str | None = Form(None), group: str | None = Form(None),
                             update_existing: bool = Form(False)):
        src = (await _read_text(file)) if file is not None else (text or "")
        res = proj.import_targets(rid, src, mapping=json.loads(mapping) if mapping else None, group=group or None,
                                  dry_run=dry_run, update_existing=update_existing)
        return json.loads(json.dumps(res, default=str))

    @app.post("/api/runs/{rid}/starlist/import")
    async def import_starlist(rid: int, file: UploadFile | None = File(None), text: str | None = Form(None),
                              dry_run: bool = Form(True), on_conflict: str = Form("skip")):
        src = (await _read_text(file)) if file is not None else (text or "")
        return proj.import_starlist(rid, src, dry_run=dry_run, on_conflict=on_conflict)

    @app.post("/api/targets/{tid}/resolve")
    def resolve_target(tid: int, body: dict = Body(default={})):
        return proj.resolve_target(tid, overwrite=body.get("overwrite", False))

    @app.get("/api/resolve")
    def resolve(name: str):
        return proj.resolve_name(name)

    # ------------------------------------------------------------ visibility
    @app.post("/api/runs/{rid}/visibility")
    def visibility(rid: int, body: dict = Body(...)):
        key = body.get("night_id") or body.get("date")
        cons = {k: body[k] for k in ("max_airmass", "twilight", "min_moon_sep_deg", "airmass_model") if body.get(k) is not None}
        kinds = tuple(body.get("kinds") or ("science",))
        stds = list(body.get("standards") or [])
        night_key = int(key) if str(key).isdigit() else key
        if isinstance(night_key, int) and body.get("night_standards", True):     # standards chosen for this night
            stds += [b["standard_name"] for b in proj.list_blocks(rid, night_id=night_key) if b.get("standard_name")]
        v = proj.visibility(rid, night_key, kinds=kinds, constraints=cons,
                            target_ids=body.get("target_ids"), step_min=float(body.get("step_min", 5)), standards=stds)
        d = v.to_dict()
        d["times_local_full"] = [t.to_datetime(timezone=dt.timezone.utc).astimezone(v.site.tz).strftime("%Y-%m-%d %H:%M:%S")
                                 for t in v.times]
        az = {t.name: [round(float(a), 1) for a in t.azimuth] for t in v.targets}
        ids = {x["name"]: x for x in proj.list_targets(rid)}
        std_set = {s.lower() for s in stds}
        for t in d["targets"]:
            t["azimuth"] = az[t["name"]]
            meta = ids.get(t["name"], {})
            if not meta and t["name"].lower() in std_set:
                meta = dict(color="#d9b44a", kind="standard")        # DRP standard chosen for the night
                t["standard_name"] = t["name"]
            t.update(id=meta.get("id"), color=meta.get("color"), priority=meta.get("priority"),
                     group=meta.get("group"), kind=meta.get("kind"))
        return d

    @app.post("/api/runs/{rid}/calendar")
    def calendar(rid: int, body: dict = Body(...)):
        """Usable hours per target per night over a date range (P1 calendar view)."""
        start = dt.date.fromisoformat(body["start"])
        n = int(min(int(body.get("days", 14)), 60))
        step = max(1, int(body.get("every", 1)))
        rows = {}
        dates = []
        for i in range(0, n, step):
            d = (start + dt.timedelta(days=i)).isoformat()
            dates.append(d)
            v = proj.visibility(rid, d, step_min=15, constraints={k: body[k] for k in ("max_airmass",) if body.get(k)})
            for t in v.targets:
                rows.setdefault(t.name, []).append(round(t.usable_hours, 1))
        return dict(dates=dates, targets=[dict(name=k, hours=v) for k, v in rows.items()])

    # ------------------------------------------------------------ visibility without a run
    def _quick_cons(body):
        from ..astronomy.visibility import Constraints
        site = get_site(body.get("site") or "keck2")
        kw = {k: body[k] for k in ("max_airmass", "twilight", "min_moon_sep_deg", "airmass_model") if body.get(k) is not None}
        return site, Constraints(**{"twilight": site.default_twilight, **kw})

    @app.post("/api/visibility")
    def quick_visibility(body: dict = Body(...)):
        from ..astronomy.quick import parse_targets
        from ..astronomy.visibility import compute_visibility
        targets, issues = parse_targets(body.get("text", ""))
        site, cons = _quick_cons(body)
        date = body.get("date") or dt.date.today().isoformat()
        if not targets:
            return dict(targets=[], issues=issues or ["type at least one target"], date=date)
        v = compute_visibility(targets, date, site, cons, step_min=float(body.get("step_min", 5)))
        d = v.to_dict()
        for t, tv, src in zip(d["targets"], v.targets, targets):
            t.update(azimuth=[round(float(a), 1) for a in tv.azimuth], color=src["color"], ra=src["ra"], dec=src["dec"], id=None)
        d["issues"] = issues
        return J(d)

    @app.post("/api/calendar")
    def quick_calendar(body: dict = Body(...)):
        from ..astronomy.quick import parse_targets
        from ..astronomy.visibility import compute_visibility
        targets, issues = parse_targets(body.get("text", ""))
        site, cons = _quick_cons(body)
        start = dt.date.fromisoformat(body["start"])
        n, step = int(min(int(body.get("days", 30)), 120)), max(1, int(body.get("every", 1)))
        rows, dates = {}, []
        for i in range(0, n, step):
            d = (start + dt.timedelta(days=i)).isoformat()
            dates.append(d)
            if targets:
                for t in compute_visibility(targets, d, site, cons, step_min=15).targets:
                    rows.setdefault(t.name, []).append(round(t.usable_hours, 1))
        return dict(dates=dates, targets=[dict(name=k, hours=v) for k, v in rows.items()], issues=issues)

    @app.get("/visibility", response_class=HTMLResponse)
    def quick_visibility_page(request: Request):
        c = ctx(request, None, "quick-visibility")
        c["sites"] = [get_site(k).to_dict() for k in list_sites()]
        return templates.TemplateResponse(request, "pages/quick_visibility.html", c)

    # ------------------------------------------------------------ pointings & imagery
    @app.get("/api/runs/{rid}/pointings")
    def pointings(rid: int):
        return proj.list_pointings(rid)

    @app.post("/api/targets/{tid}/pointings")
    def add_pointing(tid: int, body: dict = Body(default={})):
        return proj.add_pointing(tid, **body)

    @app.get("/api/targets/{tid}/offset-stars")
    def offset_star_candidates(tid: int, pointing_id: int | None = None, radius: float = 180.0, gmax: float = 17.0):
        """Bright Gaia stars near the target, each with the move from the star to the pointing."""
        return proj.offset_star_candidates(tid, pointing_id, radius, gmax)

    @app.post("/api/targets/{tid}/offset-stars")
    def add_offset_star(tid: int, body: dict = Body(...)):
        return proj.add_offset_star(tid, body["ra"], body["dec"], body.get("pointing_id"), body.get("name"),
                                    body.get("gmag"), body.get("source_id"))

    @app.post("/api/targets/{tid}/regions/preview")
    def regions_preview(tid: int, body: dict = Body(...)):
        return proj.preview_regions(tid, body.get("text") or "")

    @app.post("/api/targets/{tid}/pointings/import")
    def import_pointings(tid: int, body: dict = Body(...)):
        return proj.import_pointings(tid, body.get("items") or [], body.get("configuration_id"), body.get("recipe_id"))

    @app.patch("/api/pointings/{pid}")
    def patch_pointing(pid: int, body: dict = Body(...)):
        return proj.update_pointing(pid, body.pop("revision", None), **body)

    @app.get("/api/runs/{rid}/pointings/schedule")
    def pointing_schedule(rid: int):
        return proj.pointing_schedule(rid)

    @app.delete("/api/pointings/{pid}")
    def del_pointing(pid: int, remove_blocks: bool = False):
        proj.delete_pointing(pid, remove_blocks=remove_blocks)
        return dict(ok=True)

    @app.post("/api/pointings/{pid}/duplicate")
    def dup_pointing(pid: int, body: dict = Body(default={})):
        return proj.duplicate_pointing(pid, body.get("east_arcsec", 0.0), body.get("north_arcsec", 0.0))

    @app.post("/api/pointings/{pid}/sky")
    def link_sky(pid: int, body: dict = Body(...)):
        return proj.link_sky(pid, int(body["sky_id"]), body.get("strategy", "interleaved"))

    @app.delete("/api/pointings/{pid}/sky/{sky_id}")
    def unlink_sky(pid: int, sky_id: int):
        proj.unlink_sky(pid, sky_id)
        return dict(ok=True)

    def _cutout_for(tid, size, pixscale, ra=None, dec=None, survey="auto"):
        from ..surveys.legacy import get_cutout, SURVEYS
        t = proj.get_target(tid)
        return get_cutout(ra if ra is not None else t["ra"], dec if dec is not None else t["dec"],
                          size=size, pixscale=pixscale, survey=survey if survey in SURVEYS else "auto")

    @app.get("/api/surveys")
    def surveys():
        from ..surveys.legacy import SURVEYS
        return [dict(key=k, label=v["label"]) for k, v in SURVEYS.items()]

    @app.get("/api/targets/{tid}/image.json")
    def image_meta(tid: int, size: int = 575, pixscale: float = 0.262, ra: float | None = None, dec: float | None = None,
                   survey: str = "auto"):
        c = _cutout_for(tid, size, pixscale, ra, dec, survey)
        return dict(wcs=c.wcs_dict(), provenance=c.provenance(), warnings=c.warnings)

    @app.get("/api/targets/{tid}/image.png")
    def image_png(tid: int, size: int = 575, pixscale: float = 0.262, ra: float | None = None, dec: float | None = None,
                  q: float = 20.0, survey: str = "auto"):
        from ..surveys.render import rgb_image, save_png
        c = _cutout_for(tid, size, pixscale, ra, dec, survey)
        return Response(save_png(rgb_image(c, q=q)), media_type="image/png",
                        headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/targets/{tid}/cutout.fits")
    def image_fits(tid: int, size: int = 575, pixscale: float = 0.262, ra: float | None = None, dec: float | None = None,
                   survey: str = "auto"):
        """The survey image now shown for a target, as a FITS file with its WCS (one plane per band), for DS9 or
        anything else.  The same cutout the page shows: nothing new is fetched if it is already there."""
        import numpy as np
        from astropy.io import fits
        c = _cutout_for(tid, size, pixscale, ra, dec, survey)
        if c.synthetic:
            raise ValidationError("There is no survey image for this field to download (offline, or outside the survey)")
        h = c.header.copy()
        h["SURVEY"] = (str(c.layer), "survey layer")
        h["BANDS"] = (" ".join(str(b) for b in c.bands or []), "one plane per band" if not c.rgb else "display colors R G B")
        h["PIXSCALE"] = (float(c.pixscale), "arcsec / pixel")
        buf = io.BytesIO()
        fits.PrimaryHDU(np.asarray(c.data, dtype="float32"), header=h).writeto(buf, output_verify="silentfix")
        name = re.sub(r"[^A-Za-z0-9._+-]+", "_", proj.get_target(tid)["name"]).strip("_") or "target"
        return Response(buf.getvalue(), media_type="application/fits",
                        headers={"Content-Disposition": f'attachment; filename="{name}_{c.layer}.fits"'})

    # ------------------------------------------------------------ your own FITS images
    def _img_dir(tid):
        from ..surveys.custom import images_dir
        proj.get_target(tid)
        return images_dir(proj.path.parent, tid)

    OWN_MAX_PX = 4096            # widest picture made from one of your images

    def _own_grid(tid, size, pixscale, ra, dec, native=None):
        """The north-up grid an uploaded image is shown on.  Built locally, so it never waits for a survey server.
        The field of view is the one asked for (``size`` pixels of ``pixscale``); the pixels are the image's own size
        (``native``, arcsec) when that is finer, so your image is not degraded to the survey's sampling.  Very wide
        fields are limited to OWN_MAX_PX pixels across."""
        from ..surveys.legacy import blank_cutout
        t = proj.get_target(tid)
        if native and native > 0:
            n = min(max(int(round(size * pixscale / native)), size), max(OWN_MAX_PX, size))
            size, pixscale = n, size * pixscale / n
        return blank_cutout(ra if ra is not None else t["ra"], dec if dec is not None else t["dec"], size=size, pixscale=pixscale)

    @app.get("/api/targets/{tid}/fits")
    def list_fits(tid: int):
        from ..surveys.custom import list_images
        return list_images(_img_dir(tid))

    @app.post("/api/targets/{tid}/fits")
    def upload_fits(tid: int, file: UploadFile = File(...)):
        """Keep a copy of an uploaded image in the data folder (written in pieces; any size)."""
        from ..surveys.custom import save_upload
        try:
            return save_upload(_img_dir(tid), file.filename or "image.fits", file.file)
        except ValueError as e:
            return err(422, "invalid", str(e))

    @app.post("/api/targets/{tid}/fits/link")
    def link_fits(tid: int, body: dict = Body(...)):
        """Use a file where it is on this computer, without copying it (for large files)."""
        from ..surveys.custom import link_file
        try:
            return link_file(_img_dir(tid), body.get("path") or "")
        except ValueError as e:
            return err(422, "invalid", str(e))

    @app.delete("/api/targets/{tid}/fits/{name}")
    def delete_fits(tid: int, name: str):
        from ..surveys.custom import remove
        if not remove(_img_dir(tid), name):
            raise NotFound(name)
        return dict(ok=True)

    def _own_file(tid, name):
        from ..surveys.custom import resolve
        p = resolve(_img_dir(tid), name)
        if p is None:
            raise NotFound(name)
        if not p.exists():
            raise ValidationError(f"{name} is not at {p} any more (moved, or on a drive that is not connected)")
        return p

    @app.get("/api/targets/{tid}/fits/{name}.json")
    def fits_meta(tid: int, name: str, size: int = 575, pixscale: float = 0.262, ra: float | None = None, dec: float | None = None):
        """The grid the image is shown on (same shape as image.json), and whether the image covers that field."""
        from ..surveys.custom import describe
        from ..astronomy.coords import parse_coord, separation_arcsec
        info = describe(_own_file(tid, name))
        c = _own_grid(tid, size, pixscale, ra, dec, info["pixscale_arcsec"])
        sep = separation_arcsec(parse_coord(c.request["ra"], c.request["dec"]), parse_coord(info["center_ra"], info["center_dec"]))
        half = 0.5 * info["pixscale_arcsec"] * (info["nx"] ** 2 + info["ny"] ** 2) ** 0.5 + 0.71 * c.shape[0] * c.pixscale
        warn = [f"{name} does not cover this field (its center is {sep / 60:.1f}′ away)"] if sep > half else []
        return dict(wcs=c.wcs_dict(), provenance=dict(layer="own", name=name, pixscale_arcsec=info["pixscale_arcsec"], shown_arcsec=round(c.pixscale, 4),
                                                      synthetic=False), warnings=warn, cube=info.get("cube"))

    def _own_pixels(tid, name, size, pixscale, ra, dec, p0, p1, how):
        from ..surveys.custom import COMBINE, describe, resample
        f = _own_file(tid, name)
        c = _own_grid(tid, size, pixscale, ra, dec, describe(f)["pixscale_arcsec"])
        planes = None if p0 is None else (p0, p0 if p1 is None else p1)
        return resample(f, c.wcs, c.shape, planes, how if how in COMBINE else "mean")

    @app.get("/api/targets/{tid}/fits/{name}.f32")
    def fits_pixels(tid: int, name: str, size: int = 575, pixscale: float = 0.262, ra: float | None = None,
                    dec: float | None = None, p0: int | None = None, p1: int | None = None, how: str = "mean",
                    v: str | None = None):
        """The pixel values of the image on the grid of fits/{name}.json, as little-endian 32-bit floats, row by row
        from the bottom (south); blank pixels are NaN.  The page turns them into a picture itself, so changing the
        scale, levels or colors never comes back here.  Of a cube: planes ``p0``..``p1`` (0-based, inclusive)
        combined with ``how``; without ``p0`` the whole cube."""
        import numpy as np
        arr = _own_pixels(tid, name, size, pixscale, ra, dec, p0, p1, how)
        return Response(np.ascontiguousarray(arr, dtype="<f4").tobytes(), media_type="application/octet-stream",
                        headers={"Cache-Control": "max-age=3600" if v else "no-cache",
                                 "X-Image-Shape": f"{arr.shape[0]},{arr.shape[1]}"})

    @app.get("/api/targets/{tid}/fits/{name}.png")
    def fits_png(tid: int, name: str, size: int = 575, pixscale: float = 0.262, ra: float | None = None,
                 dec: float | None = None, stretch: str = "asinh", pmin: float = 1.0, pmax: float = 99.5, cmap: str = "gray",
                 p0: int | None = None, p1: int | None = None, how: str = "mean", v: str | None = None):
        """The same pixels as fits/{name}.f32, as a finished picture (the page itself uses the .f32 values).
        ``v`` (the file's modification time) makes the address change when the file does, so the browser can keep
        the picture."""
        from ..surveys.custom import render_png
        arr = _own_pixels(tid, name, size, pixscale, ra, dec, p0, p1, how)
        return Response(render_png(arr, stretch, pmin, pmax, cmap), media_type="image/png",
                        headers={"Cache-Control": "max-age=3600" if v else "no-cache"})

    # ------------------------------------------------------------ configurations / standards
    @app.get("/api/runs/{rid}/configurations")
    def configs(rid: int, all: bool = False):
        return proj.list_configurations(rid, current_only=not all)

    @app.post("/api/runs/{rid}/configurations")
    def add_config(rid: int, body: dict = Body(...)):
        return proj.add_configuration(rid, body.get("name") or "Preset", body["params"], body.get("notes"),
                                      bool(body.get("default")))

    @app.post("/api/configurations/{cid}/revise")
    def revise_config(cid: int, body: dict = Body(...)):
        return proj.revise_configuration(cid, body.get("params"), body.get("name"), body.get("notes"))

    @app.delete("/api/configurations/{cid}")
    def delete_config(cid: int, replacement_id: int | None = None):
        return proj.delete_configuration(cid, replacement_id)

    @app.post("/api/configurations/{cid}/default")
    def default_config(cid: int):
        proj.set_default_configuration(cid)
        return dict(ok=True)

    @app.post("/api/configurations/coverage")
    def coverage(body: dict = Body(...)):
        inst = get_instrument(body.get("instrument", "kcwi"))
        return inst.coverage(body.get("params") or {}, z=float(body.get("z") or 0.0), lines=body.get("lines"),
                             dv_kms=float(body.get("dv_kms", 300.0)), margin_A=float(body.get("margin_A", 20.0)))

    @app.post("/api/standards/recommend")
    def standards(body: dict = Body(...)):
        inst = get_instrument(body.get("instrument", "kcwi"))
        rows = inst.recommend_standards(body.get("params") or {}, date=body.get("date"),
                                        max_airmass=float(body.get("max_airmass", 1.6)), at_utc=body.get("at_utc"),
                                        include_unusable=bool(body.get("include_unusable")),
                                        limit=body.get("limit"), phase=body.get("phase"),
                                        twilight=body.get("twilight") or "nautical")
        return dict(bands=inst.bands(body.get("params") or {}), standards=rows)

    @app.get("/api/standards/{name}/plot.json")
    def standard_plot_info(name: str, config_id: int | None = None):
        from ..instruments.kcwi.standards import plot_info, get_standard, evaluate_standard
        d = plot_info(name)
        out = dict(name=d["name"], url=f"/api/standards/{d['name']}/plot.png" if d["path"] else None, axes=d["axes"], source=d["source"])
        if config_id:
            c = proj.get_configuration(config_id)
            inst = get_instrument(c.get("instrument") or "kcwi")
            out["bands"] = inst.bands(c["params"])
            out["row"] = evaluate_standard(get_standard(name), out["bands"])
        return out

    @app.get("/api/standards/{name}/plot.png")
    def standard_plot(name: str):
        from ..instruments.kcwi.standards import plot_info
        d = plot_info(name)
        if not d["path"]:
            raise NotFound(f"no DRP plot for {name}")
        return Response(d["path"].read_bytes(), media_type="image/png", headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/runs/{rid}/calibrations")
    def calibrations(rid: int):
        cfgs = proj.list_configurations(rid)
        blocks = proj.list_blocks(rid)
        used = {b["effective_configuration_id"] for b in blocks if b["night_id"]}
        inst = proj.instrument(rid)
        plan = inst.calibrations([dict(c["params"], name=c["name"]) for c in cfgs if c["id"] in used or not used])
        return dict(plan=plan, overheads=inst.overheads())

    # ------------------------------------------------------------ recipes
    @app.get("/api/runs/{rid}/recipes")
    def recipes(rid: int, config_id: int | None = None):
        return proj.list_recipes(rid, config_id)

    @app.post("/api/runs/{rid}/recipes")
    def add_recipe(rid: int, body: dict = Body(...)):
        return proj.add_recipe(rid, body.get("name") or "Recipe", body.get("params") or {}, body.get("notes"))

    @app.patch("/api/recipes/{rcid}")
    def patch_recipe(rcid: int, body: dict = Body(...)):
        return proj.update_recipe(rcid, body.pop("revision", None), **body)

    @app.delete("/api/recipes/{rcid}")
    def del_recipe(rcid: int):
        proj.delete_recipe(rcid)
        return dict(ok=True)

    @app.post("/api/runs/{rid}/recipes/estimate")
    def estimate(rid: int, body: dict = Body(...)):
        return proj.estimate_recipe(rid, body.get("params") or {}, body.get("config"), repeats=body.get("repeats"))

    # ------------------------------------------------------------ schedule
    @app.get("/api/runs/{rid}/schedule")
    def schedule(rid: int, schedule_id: int | None = None):
        return proj.schedule(rid, schedule_id)

    @app.post("/api/schedules/{sid}/branch")
    def branch(sid: int, body: dict = Body(...)):
        return proj.branch_schedule(sid, body.get("label") or "scenario")

    @app.delete("/api/schedules/{sid}")
    def delete_schedule(sid: int):
        proj.delete_schedule(sid)
        return dict(ok=True)

    @app.post("/api/schedules/{sid}/promote")
    def promote(sid: int):
        proj.promote_schedule(sid)
        return dict(ok=True)

    @app.get("/api/runs/{rid}/blocks")
    def blocks(rid: int, schedule_id: int | None = None):
        return proj.list_blocks(rid, schedule_id)

    @app.post("/api/runs/{rid}/blocks")
    def add_block(rid: int, body: dict = Body(...)):
        return proj.add_block(rid, **body)

    @app.patch("/api/blocks/{bid}")
    def patch_block(bid: int, body: dict = Body(...)):
        return proj.update_block(bid, body.pop("revision", None), confirm_resize=bool(body.pop("confirm_resize", False)), **body)

    @app.delete("/api/blocks/{bid}")
    def del_block(bid: int):
        proj.delete_block(bid)
        return dict(ok=True)

    @app.post("/api/runs/{rid}/stage")
    def stage(rid: int, body: dict = Body(default={})):
        """Stage targets for scheduling (all science targets not yet in the plan when no ids are given)."""
        return proj.stage_targets(rid, body.get("target_ids"), body.get("schedule_id"), again=bool(body.get("again")))

    @app.post("/api/runs/{rid}/queue")
    def queue(rid: int, body: dict = Body(default={})):
        return proj.queue_pointings(rid, body.get("pointing_ids"))

    @app.post("/api/runs/{rid}/blocks/{bid}/schedule")
    def schedule_block(rid: int, bid: int, body: dict = Body(...)):
        if body.get("night_id") is None:
            return proj.unschedule_block(bid)
        return proj.schedule_block_at(rid, bid, int(body["night_id"]), body.get("start_utc"))

    @app.post("/api/runs/{rid}/nights/{nid}/pack")
    def pack(rid: int, nid: int, body: dict = Body(default={})):
        return proj.pack_night(rid, nid, body.get("order"), body.get("schedule_id"), body.get("start_utc"))

    @app.get("/api/runs/{rid}/nights/{nid}/validate")
    def validate(rid: int, nid: int, schedule_id: int | None = None):
        return proj.validate_night(rid, nid, schedule_id)

    # ------------------------------------------------------------ night execution & observing log

    @app.get("/api/runs/{rid}/nights/{nid}/console")
    def console(rid: int, nid: int, now: str | None = None):
        return J(proj.console_state(rid, nid, now))

    @app.post("/api/blocks/{bid}/finish")
    def block_finish(bid: int, body: dict = Body(default={})):
        return J(proj.finish_block(bid, body.get("at_utc"), body.get("status", "done"), body.get("note")))

    # ------------------------------------------------------------ observing-night sheet
    @app.get("/api/runs/{rid}/nights/{nid}/log")
    def get_night_log(rid: int, nid: int):
        return proj.night_log(rid, nid)

    @app.put("/api/runs/{rid}/nights/{nid}/log")
    def put_night_log(rid: int, nid: int, body: dict = Body(...)):
        proj.night_log(rid, nid)
        return proj.save_night_log(nid, body.pop("revision", None), **{k: body[k] for k in ("observers", "telescope", "setups", "rows") if k in body})

    @app.get("/api/runs/{rid}/nights/{nid}/log/from_plan")
    def night_log_from_plan(rid: int, nid: int):
        return proj.night_log_rows_from_plan(rid, nid)

    @app.get("/api/runs/{rid}/nights/{nid}/log/setups")
    def night_log_setups(rid: int, nid: int, scope: str = "night"):
        return proj.night_log_setups(rid, nid, scope)

    @app.get("/api/runs/{rid}/nights/{nid}/log.{fmt}")
    def night_log_file(rid: int, nid: int, fmt: str):
        from ..project.nightlog import to_csv
        if fmt not in ("csv", "tsv"):
            raise HTTPException(404)
        log = proj.night_log(rid, nid)
        d = dt.date.fromisoformat(log["date"])
        fn = f"{d.year}{d.strftime('%b').lower()}{d.day:02d}_log.{fmt}"
        return PlainTextResponse(to_csv(log, "," if fmt == "csv" else "\t"), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{fn}"'})

    @app.get("/api/pointings/{pid}/starlist")
    def pointing_starlist(pid: int, style: str = "keck", sky: bool = False, target: bool = False):
        """Starlist line(s): this pointing and the offset stars that lead to it; with sky=true also its sky pointings;
        target=true: every pointing of its target (science first, each followed by its offset stars, then sky)."""
        p0 = proj.get_pointing(pid)
        pts = proj.list_pointings(target_id=p0["target_id"])
        p = next(x for x in pts if x["id"] == pid)
        ids = [pid] + [x["id"] for x in pts if x.get("role") == "offset" and x.get("offset_for_id") == pid]
        if target:
            ordered = proj._starlist_order(pts)
            ids = [x["id"] for x in ordered if x.get("role") != "sky"] + [x["id"] for x in ordered if x.get("role") == "sky"]
        elif sky:
            ids += [i for i in (p.get("sky_ids") or []) if i not in ids]
        return dict(lines=proj.pointing_starlist(ids, style))

    @app.get("/api/blocks/{bid}/starlist_line")
    def block_starlist_line(bid: int, style: str = "keck"):
        return dict(line=proj.block_starlist_line(bid, style))

    @app.post("/api/blocks/{bid}/reopen")
    def block_reopen(bid: int):
        return proj.reopen_block(bid)

    # ------------------------------------------------------------ exports
    def _fname(run, suffix):
        base = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in run["name"]).strip("_")
        return f"{base}_{suffix}"

    @app.get("/api/runs/{rid}/export/starlist")
    def export_starlist(rid: int, night_id: int | None = None, standards: bool = True, sky: bool = True,
                        download: bool = False, extra_standards: str | None = None, style: str = "keck",
                        comments: bool = True):
        res = proj.starlist(rid, night_id=night_id, include_standards=standards, include_sky=sky,
                            standards=[s for s in (extra_standards or "").split(",") if s], style=style,
                            comments=comments)
        if not download:
            return res
        run = proj.get_run(rid)
        tag = next((n["date"] for n in run["nights"] if n["id"] == night_id), "all") if night_id else "all"
        if night_id:   # Keck convention: name the file for the observing date, e.g. 2027mar09.txt
            d = dt.date.fromisoformat(tag)
            fn = f"{d.year}{d.strftime('%b').lower()}{d.day:02d}.txt"
        else:
            fn = f"{_fname(run, 'starlist_all')}.txt"
        return PlainTextResponse(res["text"], headers={"Content-Disposition": f'attachment; filename="{fn}"'})

    @app.get("/api/runs/{rid}/export/pointings.csv")
    def export_pointings(rid: int):
        rows = proj.pointing_table(rid)
        buf = io.StringIO()
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        run = proj.get_run(rid)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{_fname(run, "pointings")}.csv"'})

    @app.get("/api/runs/{rid}/export/regions.reg")
    def export_regions(rid: int, target_id: int | None = None, slices: bool = False):
        run = proj.get_run(rid)
        return PlainTextResponse(proj.regions(rid, target_id, slices),
                                 headers={"Content-Disposition": f'attachment; filename="{_fname(run, "footprints")}.reg"'})

    @app.get("/api/targets/{tid}/regions.reg")
    def target_regions(tid: int, slices: bool = False):
        """One target's pointings as DS9 regions (fk5 polygons): what "Import DS9 regions" reads back."""
        t = proj.get_target(tid)
        name = re.sub(r"[^A-Za-z0-9._+-]+", "_", t["name"]).strip("_") or "target"
        return PlainTextResponse(proj.regions(t["run_id"], tid, slices),
                                 headers={"Content-Disposition": f'attachment; filename="{name}_pointings.reg"'})

    @app.get("/api/runs/{rid}/export/night_plan.csv")
    def export_night_plan(rid: int, night_id: int):
        run = proj.get_run(rid)
        site = get_site(run["observatory"])
        from ..astronomy.visibility import local_str
        from astropy.time import Time
        bl = [b for b in proj.list_blocks(rid, night_id=night_id) if b["start_utc"]]
        val = proj.validate_night(rid, night_id)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["start_local", "end_local", "start_utc", "end_utc", "kind", "target", "setup", "pointings",
                    "window_min", "needed_min", "notes", "issues"])
        for b in bl:
            iss = "; ".join(i["message"] for i in val["blocks"].get(b["id"], []))
            w.writerow([local_str(Time(b["start_utc"]), site), local_str(Time(b["end_utc"]), site), b["start_utc"],
                        b["end_utc"], b["kind"], b["label"], b.get("configuration_name") or "",
                        " ".join(q["name"] for q in b.get("pointings") or []), round(b["duration_s"] / 60),
                        round(b["needed_s"] / 60) if b.get("needed_s") else "", b.get("notes") or "", iss])
        date = next(n["date"] for n in run["nights"] if n["id"] == night_id)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{_fname(run, "plan_" + date)}.csv"'})

    @app.get("/api/targets/{tid}/chart.{fmt}")
    def chart(tid: int, fmt: str, slices: bool = False, download: bool = False, survey: str = "auto"):
        from ..surveys.legacy import SURVEYS
        if fmt not in ("png", "pdf"):
            raise HTTPException(404)
        survey = survey if survey in SURVEYS else "auto"
        t = proj.get_target(tid)
        tag = "" if survey == "auto" else "_" + survey
        out = settings.ensure().export_dir / f"{re.sub(r'[^A-Za-z0-9._+-]+', '_', t['name']) or 'target'}{tag}_chart.{fmt}"
        proj.finding_chart(tid, path=out, show_slices=slices, survey=survey)
        data = out.read_bytes()
        headers = {"Content-Disposition": f'{"attachment" if download else "inline"}; filename="{out.name}"'}
        return Response(data, media_type="application/pdf" if fmt == "pdf" else "image/png", headers=headers)

    # ------------------------------------------------------------ archives / backups
    @app.get("/api/runs/{rid}/archive.json")
    def run_archive(rid: int):
        data = proj.export_run_archive(rid)
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", data["run_name"]).strip("_") or "run"
        return Response(json.dumps(data, indent=1, default=str), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}.obsplan.json"'})

    MAX_UPLOAD = 50 * 1024 * 1024

    @app.post("/api/runs/import-archive")
    async def import_archive(file: UploadFile = File(...), rename: str | None = Form(None)):
        raw = await file.read(MAX_UPLOAD + 1)
        if len(raw) > MAX_UPLOAD:
            return err(413, "too_large", "archive larger than 50 MB")
        try:
            data = json.loads(raw)
        except ValueError:
            return err(422, "invalid", "not a JSON file")
        out = proj.import_run_archive(data, rename=rename or None)
        proj.backups.tick()
        return out

    @app.get("/api/storage")
    def storage():
        return proj.storage_info()

    @app.post("/api/backup")
    def backup_now():
        return dict(result=proj.backup_now(), storage=proj.storage_info())

    return app

def _start_backup_loop(proj, every_s: float = 300):
    """Background thread: JSON archive of changed runs every 5 min, database snapshot at most hourly."""
    import atexit

    def safe():
        try:
            proj.backups.tick()
        except Exception as e:                      # a backup problem must never stop observing
            print(f"obsplan: backup failed: {e}")

    def loop():
        safe()
        while not stop.wait(every_s):
            safe()

    stop = threading.Event()
    threading.Thread(target=loop, daemon=True, name="obsplan-backup").start()
    atexit.register(lambda: (stop.set(), safe()))

def serve(host: str = "127.0.0.1", port: int = 8765):
    import uvicorn
    settings.ensure()
    app = create_app()
    proj = app.state.project
    url = f"http://{host}:{port}/"
    print(f"obsplan {__version__} — {url}\n  data folder: {proj.path.parent}\n  backups:     {proj.backups.dir}")
    _start_backup_loop(proj)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
