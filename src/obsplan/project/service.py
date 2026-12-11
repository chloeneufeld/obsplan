"""The Project service: the one place where planning state changes.

Every page goes through this class, so each change is validated the same way and dependent results
(durations, validation, reminders) are recomputed from current state, never cached.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import numpy as np
from astropy.time import Time
import astropy.units as u
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker, selectinload

from ..astronomy.coords import apply_offset, offset_arcsec, parse_coord, separation_arcsec
from ..astronomy.visibility import Constraints, compute_visibility, check_interval, night_times, local_str
from ..catalog.io import read_targets, preview_table, parse_starlist, group_starlist_entries
from ..instruments import get_instrument
from ..observatories import get_site
from ..settings import settings
from .db import init_db, make_engine, session_scope
from .execution import ExecutionMixin
from .models import (Configuration, ExposureRecipe, Night, ObservationBlock, Pointing, Run, ScheduleVersion,
                     SkyLink, Target, TargetGroup)

PALETTE = ["#5b8bd0", "#6fae8b", "#9b8ccf", "#c98b5e", "#d06b8b", "#4fb0c6", "#c9b25e", "#8aa1b4",
           "#d08f5b", "#7fbf6a", "#b37ad6", "#e0a15c"]


class StaleRevision(Exception):
    def __init__(self, entity, current):
        super().__init__(f"{entity} was changed elsewhere (current revision {current}); reload and retry")
        self.current = current


class NotFound(KeyError):
    pass


class ValidationError(ValueError):
    pass


def _norm(name: str) -> str:
    """Loose name key: 'I_Zw_18' == 'IZw18', 'He2-10' == 'He210'."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _iso(t: Time) -> str:
    return t.isot[:19] + "Z"


def _ser(obj, fields):
    return {f: getattr(obj, f) for f in fields}


# ---------------------------------------------------------------- serialisers
RUN_F = ["id", "name", "proposal_id", "semester", "pi", "observers", "observatory", "instrument",
         "instrument_version", "science_goals", "notes", "constraints", "preferences", "archived", "revision"]
NIGHT_F = ["id", "run_id", "date", "portion", "start_utc", "end_utc", "allocation_hours", "conditions", "notes", "revision"]
TARGET_F = ["id", "run_id", "group_id", "name", "aliases", "ra", "dec", "epoch", "pm_ra_s_per_yr",
            "pm_dec_arcsec_per_yr", "velocity_kms", "redshift", "distance_mpc", "distance_source", "log_mstar",
            "magnitude", "size_arcsec", "priority", "kind", "constraints", "lines", "desired_time_s", "min_time_s",
            "color", "notes", "resolver", "coord_verified", "revision"]
_TARGET_FLOAT = ("velocity_kms", "redshift", "distance_mpc", "log_mstar", "magnitude", "size_arcsec", "desired_time_s",
                 "min_time_s", "pm_ra_s_per_yr", "pm_dec_arcsec_per_yr")
_TARGET_LABEL = dict(velocity_kms="cz", distance_mpc="distance", desired_time_s="desired time", min_time_s="minimum time")


def _clean_target_fields(fields: dict) -> dict:
    """Numbers typed into forms: blank -> None, "1200" -> 1200.0, anything else -> a clear error."""
    for k in _TARGET_FLOAT + ("priority",):
        if k not in fields:
            continue
        v = fields[k]
        if v is None or (isinstance(v, str) and not v.strip()):
            fields[k] = None
            continue
        try:
            fields[k] = int(float(v)) if k == "priority" else float(v)
        except (TypeError, ValueError):
            raise ValidationError(f"{_TARGET_LABEL.get(k, k.replace('_', ' '))} must be a number (got {v!r})") from None
    return fields


def _jname(ra_deg: float, dec_deg: float) -> str:
    """IAU-style name from coordinates, e.g. J123456.7+123456."""
    from astropy.coordinates import SkyCoord
    c = SkyCoord(ra_deg * u.deg, dec_deg * u.deg)
    h = c.ra.hms
    d = c.dec.signed_dms
    return (f"J{int(h.h):02d}{int(h.m):02d}{h.s:04.1f}"
            f"{'+' if d.sign >= 0 else '-'}{int(d.d):02d}{int(d.m):02d}{int(d.s):02d}")


def block_recipe(b):
    """The preset a block uses: its own, else its pointing's, else (science/sky) the run's first preset."""
    rec = b.recipe or (b.pointing.recipe if b.pointing else None)
    if rec is None and b.kind in ("science", "sky") and b.schedule is not None:
        rec = min(b.schedule.run.recipes, key=lambda r: r.id, default=None)
    return rec


POINT_F = ["id", "target_id", "name", "ra", "dec", "pa", "role", "configuration_id", "recipe_id", "repeats", "raoffset",
           "decoffset", "locked", "order", "desired_time_s", "chart_reviewed", "notes", "revision"]
BLOCK_F = ["id", "schedule_id", "night_id", "kind", "label", "pointing_id", "standard_name", "configuration_id",
           "recipe_id", "repeats", "start_utc", "duration_s", "duration_from_recipe", "locked", "status", "notes", "revision",
           "actual_start_utc", "actual_end_utc"]
GROUP_F = ["id", "run_id", "name", "kind", "color", "required_complete", "notes", "revision"]


def ser_target(t: Target) -> dict:
    d = _ser(t, TARGET_F)
    d["metadata"] = t.metadata_ or {}
    d["group"] = t.group.name if t.group else None
    d["n_pointings"] = len(t.pointings)
    return d


def ser_pointing(p: Pointing) -> dict:
    d = _ser(p, POINT_F)
    t = p.target
    if t is not None:
        e, n = offset_arcsec(parse_coord(t.ra, t.dec), parse_coord(p.ra, p.dec))
        d.update(target_name=t.name, east_arcsec=round(e, 3), north_arcsec=round(n, 3))
    return d


def ser_config(c: Configuration) -> dict:
    return dict(id=c.id, run_id=c.run_id, name=c.name, params=c.params, instrument=c.instrument,
                definition_version=c.definition_version, parent_id=c.parent_id, revision_number=c.revision_number,
                is_current=c.is_current, is_default=c.is_default, deleted=bool(c.deleted), notes=c.notes)


def ser_recipe(r: ExposureRecipe) -> dict:
    return dict(id=r.id, run_id=r.run_id, name=r.name, params=r.params, notes=r.notes, revision=r.revision)


class Project(ExecutionMixin):
    """Open (or create) a planning database."""

    ValidationError = ValidationError

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else settings.ensure().db_path
        self.engine = make_engine(self.path)
        self.migration = init_db(self.engine)
        self.Session = sessionmaker(self.engine, future=True, expire_on_commit=False)
        from .archive import AutoBackup
        self.backups = AutoBackup(self.engine, self.path)

    def session(self):
        return session_scope(self.Session)

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _get(s, model, id_):
        obj = s.get(model, id_)
        if obj is None:
            raise NotFound(f"{model.__name__} {id_} not found")
        return obj

    @staticmethod
    def _check(obj, revision):
        if revision is not None and int(revision) != obj.revision:
            raise StaleRevision(type(obj).__name__, obj.revision)

    @staticmethod
    def _apply(obj, fields: dict, allowed):
        for k, v in fields.items():
            if k in allowed and k not in ("id", "revision", "run_id"):
                setattr(obj, k, v)
        if hasattr(obj, "revision"):
            obj.revision = (obj.revision or 0) + 1

    def instrument(self, run_id=None, s=None):
        key = "kcwi"
        if run_id is not None:
            if s is not None:
                key = self._get(s, Run, run_id).instrument
            else:
                with self.session() as s2:
                    key = self._get(s2, Run, run_id).instrument
        return get_instrument(key)

    # ------------------------------------------------------------ runs
    def create_run(self, name: str, observatory="keck2", instrument="kcwi", default_config: dict | None = None,
                   **fields) -> dict:
        inst = get_instrument(instrument)
        get_site(observatory)
        with self.session() as s:
            r = Run(name=name, observatory=observatory, instrument=instrument, instrument_version=inst.version,
                    constraints=fields.pop("constraints", {}) or {}, preferences=fields.pop("preferences", {}) or {})
            for k, v in fields.items():
                if k in RUN_F:
                    setattr(r, k, v)
            s.add(r)
            s.flush()
            for nm, kind in (("Science", "science"), ("Standards", "standard"), ("Sky", "sky")):
                s.add(TargetGroup(run_id=r.id, name=nm, kind=kind))
            cfg = default_config or dict(slicer="medium", blue_grating="BM", blue_cwave=4800.0)
            s.add(Configuration(run_id=r.id, name=cfg.pop("name", "Default"), params=cfg, instrument=instrument,
                                definition_version=inst.version, is_default=True))
            base = dict(n_exp=3, exptime_s=1200, n_sky=1, sky_exptime_s=600, sky_pattern="after", repeats=1)
            s.add(ExposureRecipe(run_id=r.id, name="3 x 1200 s + sky",
                                 params=inst.normalize_recipe(base) if hasattr(inst, "normalize_recipe") else base))
            s.add(ScheduleVersion(run_id=r.id, label="nominal", active=True))
            s.flush()
            return _ser(r, RUN_F)

    def list_runs(self, include_archived=False) -> list[dict]:
        with self.session() as s:
            q = select(Run).order_by(Run.id.desc())
            runs = s.execute(q).scalars().all()
            out = []
            for r in runs:
                if r.archived and not include_archived:
                    continue
                d = _ser(r, RUN_F)
                d.update(n_nights=len(r.nights), n_targets=len(r.targets),
                         n_pointings=sum(len(t.pointings) for t in r.targets),
                         dates=[n.date for n in r.nights])
                out.append(d)
            return out

    def get_run(self, run_id: int) -> dict:
        with self.session() as s:
            r = self._get(s, Run, run_id)
            d = _ser(r, RUN_F)
            d["nights"] = [_ser(n, NIGHT_F) for n in r.nights]
            d["groups"] = [_ser(g, GROUP_F) for g in r.groups]
            return d

    def update_run(self, run_id, revision=None, **fields) -> dict:
        with self.session() as s:
            r = self._get(s, Run, run_id)
            self._check(r, revision)
            self._apply(r, fields, RUN_F)
            return _ser(r, RUN_F)

    def duplicate_run(self, run_id, name=None) -> dict:
        """Copy targets, pointings, configurations, recipes and nights (not schedule/log)."""
        src = self.get_run(run_id)
        new = self.create_run(name or src["name"] + " (copy)", observatory=src["observatory"],
                              instrument=src["instrument"], semester=src["semester"], pi=src["pi"],
                              constraints=src["constraints"])
        for n in src["nights"]:
            self.add_night(new["id"], n["date"], portion=n["portion"], allocation_hours=n["allocation_hours"],
                           start_utc=n["start_utc"], end_utc=n["end_utc"])
        cmap = {}
        for c in self.list_configurations(run_id):
            cmap[c["id"]] = self.add_configuration(new["id"], c["name"], c["params"])["id"]
        for t in self.list_targets(run_id):
            nt = self.add_target(new["id"], **{k: t[k] for k in TARGET_F if k not in ("id", "run_id", "group_id", "revision")})
            for p in self.list_pointings(target_id=t["id"]):
                self.add_pointing(nt["id"], ra=p["ra"], dec=p["dec"], pa=p["pa"], role=p["role"], name=p["name"],
                                  configuration_id=cmap.get(p["configuration_id"]))
        return new

    # ------------------------------------------------------------ archives / backups
    def export_run_archive(self, run_id) -> dict:
        """Complete, re-importable JSON of one run (see :mod:`obsplan.project.archive`)."""
        from .archive import export_run
        with self.session() as s:
            self._get(s, Run, run_id)
        return export_run(self.engine, run_id)

    def import_run_archive(self, data: dict, rename: str | None = None) -> dict:
        from .archive import import_run
        try:
            return import_run(self.engine, data, rename=rename)
        except (ValueError, KeyError) as e:
            raise ValidationError(str(e)) from e

    def backup_now(self) -> dict:
        return self.backups.tick(force=True)

    def storage_info(self) -> dict:
        from ..settings import settings
        default_db = self.path.resolve() == settings.db_path.resolve()
        return dict(data_dir=str(self.path.parent), data_dir_source=settings.data_dir_source if default_db else "database path",
                    database=str(self.path), config=str(settings.config_path), cache=str(settings.cache_dir),
                    exports=str(settings.export_dir if default_db else self.path.parent / "exports"),
                    backups=self.backups.status(),
                    database_bytes=self.path.stat().st_size if self.path.exists() else 0)

    def delete_run(self, run_id):
        with self.session() as s:
            self._get(s, Run, run_id)
        self.backups.archive_before_delete(run_id)      # deleted runs can always be re-imported
        from .archive import delete_run_rows
        delete_run_rows(self.engine, run_id)

    # ------------------------------------------------------------ nights
    def add_night(self, run_id, date: str, portion="full", allocation_hours=None, start_utc=None, end_utc=None,
                  notes=None) -> dict:
        dt.date.fromisoformat(str(date))
        with self.session() as s:
            self._get(s, Run, run_id)
            n = Night(run_id=run_id, date=str(date), portion=portion, allocation_hours=allocation_hours,
                      start_utc=start_utc, end_utc=end_utc, notes=notes)
            s.add(n)
            s.flush()
            return _ser(n, NIGHT_F)

    def update_night(self, night_id, revision=None, **fields):
        with self.session() as s:
            n = self._get(s, Night, night_id)
            self._check(n, revision)
            self._apply(n, fields, NIGHT_F)
            return _ser(n, NIGHT_F)

    def delete_night(self, night_id):
        with self.session() as s:
            n = self._get(s, Night, night_id)
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.night_id == night_id)).scalars():
                b.night_id, b.start_utc = None, None
            s.delete(n)

    def night_window(self, night: dict, site_key: str, twilight: str = "nautical") -> dict:
        """Allocated interval for a night (full, half, or custom)."""
        nt = night_times(night["date"], site_key)
        a, b = nt.window(twilight)
        mid = Time((a.jd + b.jd) / 2, format="jd", scale="utc")
        if night["portion"] == "first_half":
            b = mid
        elif night["portion"] == "second_half":
            a = mid
        if night.get("start_utc"):
            a = Time(night["start_utc"])
        if night.get("end_utc"):
            b = Time(night["end_utc"])
        hours = float((b - a).to_value(u.hour))
        site = get_site(site_key)
        return dict(start_utc=_iso(a), end_utc=_iso(b), start_local=local_str(a, site), end_local=local_str(b, site),
                    hours=round(hours, 3), allocation_hours=night.get("allocation_hours") or round(hours, 2),
                    night=nt.to_dict(site))

    # ------------------------------------------------------------ groups

    def _group_id(self, s, run_id, name_or_id):
        if name_or_id is None:
            return None
        if isinstance(name_or_id, int):
            return name_or_id
        g = s.execute(select(TargetGroup).where(TargetGroup.run_id == run_id, TargetGroup.name == name_or_id)).scalar_one_or_none()
        if g is None:
            g = TargetGroup(run_id=run_id, name=name_or_id, kind="science")
            s.add(g)
            s.flush()
        return g.id

    # ------------------------------------------------------------ targets
    def add_target(self, run_id, name: str, ra=None, dec=None, group=None, **fields) -> dict:
        """Add a target from its coordinates (no lookup needed).  A blank name becomes a J-name."""
        if ra is None or str(ra).strip() == "":
            raise ValidationError("Enter RA and Dec (hh:mm:ss.s / ±dd:mm:ss, or degrees), or look the name up in NED")
        both = dec is None or str(dec).strip() == ""          # "12:15:39.2 +36:19:37" pasted into RA
        try:
            c = parse_coord(ra) if both else parse_coord(ra, dec)
        except ValidationError:
            raise
        except Exception as e:
            raise ValidationError(f"Can't read the coordinates RA {ra!r}, Dec {dec!r}: {e}") from None
        _clean_target_fields(fields)
        name = (name or "").strip() or _jname(float(c.ra.deg), float(c.dec.deg))
        with self.session() as s:
            r = self._get(s, Run, run_id)
            if s.execute(select(Target).where(Target.run_id == run_id, Target.name == name)).scalar_one_or_none():
                raise ValidationError(f"Target {name!r} already exists in this run")
            t = Target(run_id=run_id, name=name, ra=float(c.ra.deg), dec=float(c.dec.deg))
            meta = fields.pop("metadata", None)
            for k, v in fields.items():
                if k in TARGET_F and k not in ("id", "run_id", "revision"):
                    setattr(t, k, v)
            if meta:
                t.metadata_ = meta
            kind = fields.get("kind", "science")
            gid = self._group_id(s, run_id, group) if group else self._group_id(
                s, run_id, {"standard": "Standards", "sky": "Sky"}.get(kind, "Science"))
            t.group_id = gid
            if t.velocity_kms is not None and t.redshift is None:
                t.redshift = t.velocity_kms / 299792.458
            if not t.color:
                t.color = PALETTE[len(r.targets) % len(PALETTE)]
            if t.priority is None:
                t.priority = 3
            s.add(t)
            s.flush()
            return ser_target(t)

    def list_targets(self, run_id, kind=None) -> list[dict]:
        with self.session() as s:
            q = select(Target).where(Target.run_id == run_id).options(selectinload(Target.pointings),
                                                                     selectinload(Target.group)).order_by(Target.id)
            rows = s.execute(q).scalars().all()
            return [ser_target(t) for t in rows if kind is None or t.kind == kind]

    def get_target(self, target_id) -> dict:
        with self.session() as s:
            return ser_target(self._get(s, Target, target_id))

    def update_target(self, target_id, revision=None, **fields) -> dict:
        with self.session() as s:
            t = self._get(s, Target, target_id)
            self._check(t, revision)
            if "group" in fields:
                t.group_id = self._group_id(s, t.run_id, fields.pop("group"))
            if "ra" in fields or "dec" in fields:
                c = parse_coord(fields.get("ra", t.ra), fields.get("dec", t.dec))
                fields["ra"], fields["dec"] = float(c.ra.deg), float(c.dec.deg)
            if "metadata" in fields:
                t.metadata_ = fields.pop("metadata")
            _clean_target_fields(fields)
            if "velocity_kms" in fields and fields["velocity_kms"] is not None and "redshift" not in fields:
                fields["redshift"] = float(fields["velocity_kms"]) / 299792.458
            self._apply(t, fields, TARGET_F)
            return ser_target(t)

    def delete_target(self, target_id, remove_blocks=False):
        with self.session() as s:
            t = self._get(s, Target, target_id)
            pids = [p.id for p in t.pointings]
            if pids:
                self._release_blocks(s, pids, t.name, remove_blocks)
                for l in s.execute(select(SkyLink).where((SkyLink.science_id.in_(pids)) | (SkyLink.sky_id.in_(pids)))).scalars():
                    s.delete(l)
            s.delete(t)

    def bulk_update_targets(self, ids, preview=False, **fields) -> list[dict]:
        """Apply the same change to many targets; ``preview=True`` returns the diff only."""
        out = []
        with self.session() as s:
            for i in ids:
                t = self._get(s, Target, i)
                cur = lambda k: (t.group.name if t.group else None) if k == "group" else getattr(t, k, None)
                diff = {k: (cur(k), v) for k, v in fields.items() if cur(k) != v}
                out.append(dict(id=i, name=t.name, changes=diff))
        if not preview:
            for i in ids:
                self.update_target(i, **fields)
        return out

    def import_targets(self, run_id, source, mapping=None, group=None, dry_run=False, update_existing=False,
                       kind="science") -> dict:
        """Import a CSV/ECSV/whitespace catalog.  ``dry_run`` returns the preview only."""
        pv = preview_table(source, mapping)
        existing = {t["name"].lower(): t for t in self.list_targets(run_id)}
        for t in pv["targets"]:
            t["action"] = "update" if t["name"].lower() in existing else "create"
        if dry_run:
            return pv
        created, updated, skipped = [], [], []
        for t in pv["targets"]:
            fields = {k: v for k, v in t.items() if k not in ("action", "group") and v is not None}
            fields.pop("name")
            grp = t.get("group") or group
            if t["action"] == "update":
                if update_existing:
                    ex = existing[t["name"].lower()]
                    updated.append(self.update_target(ex["id"], **fields)["name"])
                else:
                    skipped.append(t["name"])
                continue
            fields.setdefault("kind", kind)
            created.append(self.add_target(run_id, t["name"], group=grp, **fields)["name"])
        return dict(created=created, updated=updated, skipped=skipped, issues=pv["issues"])

    def import_starlist(self, run_id, text, dry_run=False, configuration_id=None, on_conflict="skip") -> dict:
        """Import a Keck starlist: targets are inferred from name suffixes (_p0, _sky, _of, _OS_1).

        ``on_conflict``: what to do when a pointing name already exists at a
        *different* position (> 1"): ``"skip"`` (default) or ``"rename"``
        (next free index, reported in ``renamed``).
        """
        entries, issues = parse_starlist(text)
        groups = group_starlist_entries(entries)
        from ..instruments.kcwi.standards import standard_names, drp_name, aliases
        stds = set(standard_names()) | set(aliases())
        plan = []
        for base, items in groups.items():
            is_std = drp_name(base) in stds and len(items) == 1 and items[0].get("pa") is None
            sci = [i for i in items if i["role"] == "science"]
            anchor = sci[0] if sci else items[0]
            plan.append(dict(target=base, kind="standard" if is_std else "science", ra=anchor["ra"], dec=anchor["dec"],
                             pointings=[dict(name=i["name"], ra=i["ra"], dec=i["dec"], pa=i.get("pa"), role=i["role"],
                                             raoffset=i.get("raoffset"), decoffset=i.get("decoffset"),
                                             notes=i.get("comment") or None) for i in items]))
        if dry_run:
            return dict(plan=plan, issues=issues)
        inst = self.instrument(run_id)
        existing = {_norm(t["name"]): t for t in self.list_targets(run_id)}
        for t in self.list_targets(run_id):
            for a in t["aliases"] or []:
                existing.setdefault(_norm(a), t)
        made_t, made_p, skipped, renamed = [], [], [], []
        for g in plan:
            t = existing.get(_norm(g["target"]))
            if t is not None and t["name"] != g["target"] and g["target"] not in (t["aliases"] or []):
                self.update_target(t["id"], aliases=list(t["aliases"] or []) + [g["target"]])
            if t is None:
                t = self.add_target(run_id, g["target"], ra=g["ra"], dec=g["dec"], kind=g["kind"])
                made_t.append(t["name"])
            if g["kind"] == "standard":
                continue
            have = {p["name"]: p for p in self.list_pointings(target_id=t["id"])}
            sci_ids = []
            sky_ids = []
            for p in g["pointings"]:
                name = p["name"]
                if name in have:
                    old = have[name]
                    same = separation_arcsec(parse_coord(old["ra"], old["dec"]), parse_coord(p["ra"], p["dec"])) < 1.0
                    if same or on_conflict != "rename":
                        skipped.append(name)
                        continue
                    k = len(have)
                    base = re.sub(r"\d+$", "", name)
                    while f"{base}{k}" in have:
                        k += 1
                    name = f"{base}{k}"
                    renamed.append(dict(original=p["name"], new=name))
                np_ = self.add_pointing(t["id"], ra=p["ra"], dec=p["dec"],
                                        pa=inst.slice_axis_pa_for(p["pa"]) if p["pa"] is not None else 0.0, role=p["role"],
                                        name=name, raoffset=p["raoffset"], decoffset=p["decoffset"],
                                        notes=p["notes"], configuration_id=configuration_id)
                have[name] = np_
                made_p.append(np_["name"])
                (sky_ids if p["role"] == "sky" else sci_ids).append(np_["id"])
            for sk in sky_ids:
                for sc in sci_ids:
                    self.link_sky(sc, sk)
        return dict(created_targets=made_t, created_pointings=made_p, skipped=skipped, renamed=renamed,
                    standards=[g["target"] for g in plan if g["kind"] == "standard"], issues=issues)

    def resolve_name(self, name: str) -> dict:
        from ..resolvers.ned import resolve
        return resolve(name).to_dict()

    def resolve_target(self, target_id, overwrite=False,
                       fields=("ra", "dec", "velocity_kms", "redshift", "distance_mpc")) -> dict:
        t = self.get_target(target_id)
        res = self.resolve_name(t["name"] if not t["aliases"] else t["aliases"][0])
        if res["ra"] is None or res["dec"] is None:
            return dict(target=t, resolved=res, changed={})
        upd = {}
        if "ra" in fields and t["ra"] is None:
            upd.update(ra=res["ra"], dec=res["dec"])               # a target without coordinates takes NED's
        elif "ra" in fields and (overwrite or not t["coord_verified"]):
            # keep the catalog position unless asked; report the offset
            sep = separation_arcsec(parse_coord(t["ra"], t["dec"]), parse_coord(res["ra"], res["dec"]))
            res["offset_from_catalog_arcsec"] = round(sep, 2)
            if overwrite:
                upd.update(ra=res["ra"], dec=res["dec"])
        if "velocity_kms" in fields and res["velocity_kms"] is not None and (overwrite or t["velocity_kms"] is None):
            upd["velocity_kms"] = res["velocity_kms"]
        if "redshift" in fields and res.get("redshift") is not None and (overwrite or t.get("redshift") is None):
            upd["redshift"] = res["redshift"]
        if "distance_mpc" in fields and res["distance_mpc"] is not None and (overwrite or t["distance_mpc"] is None):
            upd.update(distance_mpc=res["distance_mpc"], distance_source=res["distance_method"])
        upd["resolver"] = res
        upd["coord_verified"] = True
        nt = self.update_target(target_id, **upd)
        return dict(target=nt, resolved=res, changed={k: v for k, v in upd.items() if k != "resolver"})

    # ------------------------------------------------------------ configurations
    def add_configuration(self, run_id, name, params: dict, notes=None, default=False) -> dict:
        with self.session() as s:
            r = self._get(s, Run, run_id)
            inst = get_instrument(r.instrument)
            v = inst.validate(params)
            c = Configuration(run_id=run_id, name=name, params=dict(params), instrument=r.instrument,
                              definition_version=inst.version, notes=notes, is_default=default)
            if default:
                for o in r.configurations:
                    o.is_default = False
            s.add(c)
            s.flush()
            d = ser_config(c)
            d["validation"] = v.to_dict()
            return d

    def revise_configuration(self, config_id, params: dict | None = None, name=None, notes=None) -> dict:
        """Configurations are immutable: a revision is a new row; the old one stays for history."""
        with self.session() as s:
            old = self._get(s, Configuration, config_id)
            inst = get_instrument(old.instrument)
            new = Configuration(run_id=old.run_id, name=name or old.name, params=dict(params or old.params),
                                instrument=old.instrument, definition_version=inst.version, parent_id=old.id,
                                revision_number=old.revision_number + 1, is_default=old.is_default,
                                notes=notes if notes is not None else old.notes)
            old.is_current = False
            old.is_default = False
            s.add(new)
            s.flush()
            # pointings and unlocked, unexecuted blocks follow the new revision
            for p in s.execute(select(Pointing).where(Pointing.configuration_id == old.id)).scalars():
                p.configuration_id = new.id
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.configuration_id == old.id)).scalars():
                if not b.locked and b.status == "planned":
                    b.configuration_id = new.id
            d = ser_config(new)
            d["validation"] = inst.validate(new.params).to_dict()
            return d

    def delete_configuration(self, config_id, replacement_id=None) -> dict:
        """Delete a preset (all its revisions).

        Pointings and unlocked, planned blocks that use it move to
        ``replacement_id`` (default: the run's default preset, or another
        current preset).  Revisions referenced by executed/locked blocks or
        logged frames are kept but hidden (``deleted``) so history stays
        intact; unreferenced revisions are removed.  The last preset of a
        run cannot be deleted.
        """
        from .models import ExposureLog
        with self.session() as s:
            c = self._get(s, Configuration, config_id)
            allc = s.execute(select(Configuration).where(Configuration.run_id == c.run_id)).scalars().all()
            # the revision chain = every revision sharing this preset's ancestry
            by_id = {x.id: x for x in allc}
            def root(x):
                while x.parent_id and x.parent_id in by_id:
                    x = by_id[x.parent_id]
                return x.id
            chain = {x.id for x in allc if root(x) == root(c)}
            others = [x for x in allc if x.id not in chain and x.is_current and not x.deleted]
            if not others:
                raise ValidationError("A run needs at least one setup; create another before deleting this one")
            rep = by_id.get(replacement_id) if replacement_id else None
            if rep is None or rep.id in chain:
                rep = next((x for x in others if x.is_default), others[0])
            moved_p = moved_b = 0
            for p in s.execute(select(Pointing).where(Pointing.configuration_id.in_(chain))).scalars():
                p.configuration_id = rep.id
                moved_p += 1
            kept = set()
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.configuration_id.in_(chain))).scalars():
                if b.locked or b.status != "planned":
                    kept.add(b.configuration_id)
                else:
                    b.configuration_id = rep.id
                    moved_b += 1
            for e in s.execute(select(ExposureLog).where(ExposureLog.configuration_id.in_(chain))).scalars():
                kept.add(e.configuration_id)
            was_default = any(by_id[i].is_default for i in chain)
            s.flush()
            for i in sorted(chain, reverse=True):
                x = by_id[i]
                x.is_default = False
                x.is_current = False
                if i in kept or any(by_id[j].parent_id == i and j in kept for j in chain):
                    x.deleted = True
                else:
                    for child in (y for y in allc if y.parent_id == i):
                        child.parent_id = None
                    s.flush()
                    s.delete(x)
            if was_default:
                rep.is_default = True
            return dict(deleted=sorted(chain), replacement=dict(id=rep.id, name=rep.name), moved_pointings=moved_p,
                        moved_blocks=moved_b, kept_for_history=sorted(kept))

    def set_default_configuration(self, config_id):
        with self.session() as s:
            c = self._get(s, Configuration, config_id)
            for o in s.execute(select(Configuration).where(Configuration.run_id == c.run_id)).scalars():
                o.is_default = o.id == c.id

    def get_configuration(self, config_id) -> dict:
        with self.session() as s:
            return ser_config(self._get(s, Configuration, config_id))

    def list_configurations(self, run_id, current_only=True) -> list[dict]:
        with self.session() as s:
            r = self._get(s, Run, run_id)
            inst = get_instrument(r.instrument)
            out = []
            for c in sorted(r.configurations, key=lambda c: c.id):
                if current_only and (not c.is_current or c.deleted):
                    continue
                d = ser_config(c)
                d["validation"] = inst.validate(c.params).to_dict()
                d["bands"] = inst.bands(c.params)
                out.append(d)
            return out

    def _default_config(self, s, run_id) -> Configuration | None:
        cs = [c for c in s.execute(select(Configuration).where(Configuration.run_id == run_id, Configuration.is_current)).scalars()
              if not c.deleted]
        for c in cs:
            if c.is_default:
                return c
        return cs[0] if cs else None

    # ------------------------------------------------------------ recipes
    def add_recipe(self, run_id, name, params: dict, notes=None) -> dict:
        with self.session() as s:
            r = ExposureRecipe(run_id=run_id, name=name, params=self._norm_recipe(run_id, params), notes=notes)
            s.add(r)
            s.flush()
            return ser_recipe(r)

    def update_recipe(self, recipe_id, revision=None, **fields) -> dict:
        with self.session() as s:
            r = self._get(s, ExposureRecipe, recipe_id)
            self._check(r, revision)
            if "params" in fields:
                fields["params"] = self._norm_recipe(r.run_id, fields["params"])
            self._apply(r, fields, ["name", "params", "notes"])
            return ser_recipe(r)

    def delete_recipe(self, recipe_id):
        with self.session() as s:
            r = self._get(s, ExposureRecipe, recipe_id)
            for p in s.execute(select(Pointing).where(Pointing.recipe_id == recipe_id)).scalars():
                p.recipe_id = None
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.recipe_id == recipe_id)).scalars():
                b.recipe_id = None
            s.delete(r)

    def _norm_recipe(self, run_id, params):
        inst = self.instrument(run_id)
        return inst.normalize_recipe(params) if hasattr(inst, "normalize_recipe") else dict(params)

    def list_recipes(self, run_id, config_id=None) -> list[dict]:
        with self.session() as s:
            r = self._get(s, Run, run_id)
            inst = get_instrument(r.instrument)
            cfg = s.get(Configuration, config_id) if config_id else self._default_config(s, run_id)
            out = []
            for rc in sorted(r.recipes, key=lambda x: x.id):
                d = ser_recipe(rc)
                d["estimate"] = inst.estimate(rc.params, cfg.params if cfg else None)
                out.append(d)
            return out

    def estimate_recipe(self, run_id, params, config_params=None, repeats=None) -> dict:
        return self.instrument(run_id).estimate(params, config_params, repeats=repeats)

    def target_overview(self, run_id, step_min=15.0, with_visibility=True) -> dict:
        """Per target: planned time (its science fields × their exposures × blocks) and when it is up on each night.

        Planned time is what the fields will take on sky, overheads included; it replaces the old hand-typed
        "time wanted"."""
        run = self.get_run(run_id)
        inst = self.instrument(run_id)
        cfgs = {c["id"]: c for c in self.list_configurations(run_id, current_only=False)}
        recs = {r["id"]: r for r in self.list_recipes(run_id)}
        dcfg = next((c for c in cfgs.values() if c.get("is_default")), next(iter(cfgs.values()), None))
        drec = next((r for r in recs.values() if r.get("is_default")), next(iter(recs.values()), None))
        cache, out = {}, {}
        for t in self.list_targets(run_id):
            out[t["id"]] = dict(planned_s=0.0, integration_s=0.0, n_fields=0, nights=[])
        for p in self.list_pointings(run_id):
            if p["role"] == "sky" or p["target_id"] not in out:
                continue
            c = cfgs.get(p["configuration_id"]) or dcfg
            r = recs.get(p["recipe_id"]) or drec
            if r is None:
                continue
            k = (r["id"], c["id"] if c else None, p.get("repeats"))
            if k not in cache:
                try:
                    cache[k] = inst.estimate(r["params"], c["params"] if c else None, repeats=p.get("repeats"))
                except Exception:          # a broken preset should not break the overview
                    cache[k] = None
            e, o = cache[k], out[p["target_id"]]
            o["n_fields"] += 1
            if e:
                o["planned_s"] += e["total_s"]
                o["integration_s"] += max(e["integration"]["blue_s"], e["integration"]["red_s"])
        ids = {t["name"]: t["id"] for t in self.list_targets(run_id)}
        nights = [dict(id=n["id"], date=n["date"]) for n in run["nights"]]
        for k, n in enumerate(run["nights"] if with_visibility else []):
            try:
                v = self.visibility(run_id, n["id"], kinds=None, step_min=step_min)
                d = v.to_dict()
                by = {ids.get(tv.name): (tv, td) for tv, td in zip(v.targets, d["targets"])}
                # the night's frame for the little strips: time samples and twilight
                nights[k].update(times_utc=d["times_utc"], dusk_utc=d["night"]["nautical"][0]["utc"],
                                 dawn_utc=d["night"]["nautical"][1]["utc"],
                                 max_airmass=v.targets[0].constraints.max_airmass if v.targets and v.targets[0].constraints else None)
            except Exception:
                by = {}
            for tid, o in out.items():
                tv, td = by.get(tid, (None, None))
                o["nights"].append(None if tv is None else dict(
                    usable_hours=round(tv.usable_hours, 2),
                    best_airmass=round(float(tv.best_airmass), 2) if np.isfinite(tv.best_airmass) else None,
                    transit_utc=_iso(tv.transit) if tv.transit is not None else None,
                    transit_airmass=round(float(tv.transit_airmass), 2) if tv.transit_airmass is not None else None,
                    start_utc=_iso(tv.intervals[0].start) if tv.intervals else None,
                    end_utc=_iso(tv.intervals[-1].end) if tv.intervals else None,
                    intervals=[[_iso(i.start), _iso(i.end)] for i in tv.intervals],
                    airmass=[None if a is None or a > 4 else round(a, 2) for a in td["airmass"]]))
        for o in out.values():
            o["planned_s"] = round(o["planned_s"], 1)
            o["integration_s"] = round(o["integration_s"], 1)
        return dict(nights=nights, targets=out)

    # ------------------------------------------------------------ pointings
    def add_pointing(self, target_id, ra=None, dec=None, pa=0.0, role="science", name=None, east_arcsec=None,
                     north_arcsec=None, configuration_id=None, recipe_id=None, **fields) -> dict:
        with self.session() as s:
            t = self._get(s, Target, target_id)
            base = parse_coord(t.ra, t.dec)
            if ra is None or dec is None:
                c = apply_offset(base, east_arcsec or 0.0, north_arcsec or 0.0)
            else:
                c = parse_coord(ra, dec)
            if name is None:
                n_role = sum(1 for p in t.pointings if p.role == role)
                suffix = {"science": f"p{n_role}", "sky": f"sky{n_role}" if n_role else "sky", "offset": f"OS{n_role + 1}"}.get(role, f"{role}{n_role}")
                name = f"{t.name}_{suffix}"
            if configuration_id is None:
                dc = self._default_config(s, t.run_id)
                configuration_id = dc.id if dc else None
            p = Pointing(target_id=target_id, name=name, ra=float(c.ra.deg), dec=float(c.dec.deg),
                         pa=float(pa or 0.0) % 360.0, role=role, configuration_id=configuration_id,
                         recipe_id=recipe_id, order=len(t.pointings))
            for k, v in fields.items():
                if k in POINT_F and k not in ("id", "revision"):
                    setattr(p, k, v)
            s.add(p)
            s.flush()
            s.refresh(p)
            return ser_pointing(p)

    def list_pointings(self, run_id=None, target_id=None) -> list[dict]:
        with self.session() as s:
            q = select(Pointing).options(selectinload(Pointing.target))
            if target_id is not None:
                q = q.where(Pointing.target_id == target_id)
            elif run_id is not None:
                q = q.join(Target).where(Target.run_id == run_id)
            q = q.order_by(Pointing.target_id, Pointing.order, Pointing.id)
            out = [ser_pointing(p) for p in s.execute(q).scalars()]
            ids = [p["id"] for p in out]
            links = s.execute(select(SkyLink).where(SkyLink.science_id.in_(ids) | SkyLink.sky_id.in_(ids))).scalars().all()
            for p in out:
                p["sky_ids"] = [l.sky_id for l in links if l.science_id == p["id"]]
                p["science_ids"] = [l.science_id for l in links if l.sky_id == p["id"]]
            return out

    def get_pointing(self, pid) -> dict:
        with self.session() as s:
            return ser_pointing(self._get(s, Pointing, pid))

    def update_pointing(self, pid, revision=None, **fields) -> dict:
        with self.session() as s:
            p = self._get(s, Pointing, pid)
            self._check(p, revision)
            if p.locked and any(k in fields for k in ("ra", "dec", "pa")) and fields.get("locked", True):
                raise ValidationError(f"{p.name} is locked; unlock it to move or rotate")
            if "east_arcsec" in fields or "north_arcsec" in fields:
                t = p.target
                e0, n0 = offset_arcsec(parse_coord(t.ra, t.dec), parse_coord(p.ra, p.dec))
                c = apply_offset(parse_coord(t.ra, t.dec), float(fields.pop("east_arcsec", e0)),
                                 float(fields.pop("north_arcsec", n0)))
                fields["ra"], fields["dec"] = float(c.ra.deg), float(c.dec.deg)
            if "ra" in fields or "dec" in fields:
                c = parse_coord(fields.get("ra", p.ra), fields.get("dec", p.dec))
                fields["ra"], fields["dec"] = float(c.ra.deg), float(c.dec.deg)
            if "pa" in fields and fields["pa"] is not None:
                fields["pa"] = float(fields["pa"]) % 360.0
            self._apply(p, fields, POINT_F)
            s.flush()
            return ser_pointing(p)

    def preview_regions(self, target_id, text: str) -> dict:
        """Read a DS9 region file as pointings for this target, without creating anything."""
        from ..catalog.regions import parse_ds9_regions
        t = self.get_target(target_id)
        inst = self.instrument(t["run_id"])
        d = inst.definition
        try:
            out = parse_ds9_regions(text or "", d["geometry"]["slice_length_arcsec"], d.get("slicers") or {})
        except ValueError as e:
            raise ValidationError(str(e))
        if t.get("ra") is not None:
            base = parse_coord(t["ra"], t["dec"])
            for it in out["items"]:
                e, n = offset_arcsec(base, parse_coord(it["ra"], it["dec"]))
                it.update(east_arcsec=round(e, 2), north_arcsec=round(n, 2), sep_arcsec=round((e * e + n * n) ** 0.5, 1))
        return out

    def import_pointings(self, target_id, items: list[dict], configuration_id=None, recipe_id=None) -> list[dict]:
        """Create several pointings at once (from a region file).  Names already in use, or unfit for a starlist,
        are replaced by the usual automatic ones."""
        t = self.get_target(target_id)
        taken = {p["name"] for p in self.list_pointings(t["run_id"])}
        made = []
        for it in items:
            role = it.get("role") if it.get("role") in ("science", "sky", "offset") else "science"
            name = re.sub(r"\s+", "_", str(it.get("name") or "").strip())
            if not name or len(name) > 15 or name in taken or not re.fullmatch(r"[A-Za-z0-9_.+-]+", name):
                name = None
            p = self.add_pointing(target_id, ra=float(it["ra"]), dec=float(it["dec"]), pa=float(it.get("pa") or 0.0), role=role,
                                  name=name, configuration_id=configuration_id, recipe_id=recipe_id if role != "sky" else None)
            taken.add(p["name"])
            made.append(p)
        return made

    def duplicate_pointing(self, pid, east_arcsec=0.0, north_arcsec=0.0) -> dict:
        p = self.get_pointing(pid)
        c = apply_offset(parse_coord(p["ra"], p["dec"]), east_arcsec, north_arcsec)
        return self.add_pointing(p["target_id"], ra=float(c.ra.deg), dec=float(c.dec.deg), pa=p["pa"], role=p["role"],
                                 configuration_id=p["configuration_id"], recipe_id=p["recipe_id"])

    def pointing_schedule(self, run_id) -> dict:
        """Where each pointing of the run is scheduled, over every plan:
        ``{pointing_id: {"placed": [block on a night, ...], "queued": blocks waiting in the current plan's
        "To schedule" list}}``."""
        with self.session() as s:
            r = self._get(s, Run, run_id)
            plans = {sv.id: sv for sv in r.schedules}
            nights = {n.id: (i, n) for i, n in enumerate(sorted(r.nights, key=lambda n: n.date), 1)}
            out = {}
            if not plans:
                return out
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.schedule_id.in_(list(plans)),
                                                              ObservationBlock.pointing_id.is_not(None))).scalars():
                o = out.setdefault(b.pointing_id, dict(placed=[], queued=0))
                if b.night_id is None or b.night_id not in nights or not b.start_utc:
                    o["queued"] += 1 if plans[b.schedule_id].active else 0        # waiting in the current plan's list
                    continue
                k, n = nights[b.night_id]
                sv = plans[b.schedule_id]
                o["placed"].append(dict(block_id=b.id, night_id=n.id, night_number=k, date=str(n.date), start_utc=b.start_utc,
                                        status=b.status, schedule_id=sv.id, schedule_name=sv.label, active=bool(sv.active)))
            for o in out.values():
                o["placed"].sort(key=lambda x: (not x["active"], x["start_utc"]))
            return out

    def _release_blocks(self, s, pointing_ids, what: str, remove_blocks: bool):
        """Before deleting pointings: blocks still waiting in a "To schedule" list go with them; blocks placed on a
        night stop the deletion unless ``remove_blocks`` is set."""
        blocks = s.execute(select(ObservationBlock).where(ObservationBlock.pointing_id.in_(list(pointing_ids)))).scalars().all()
        placed = [b for b in blocks if b.night_id is not None]
        if placed and not remove_blocks:
            raise ValidationError(f"{what} is on the schedule ({len(placed)} block{'s' if len(placed) != 1 else ''}); "
                                  "remove it from the night first")
        for b in blocks:
            s.delete(b)
        s.flush()

    def delete_pointing(self, pid, remove_blocks=False):
        with self.session() as s:
            p = self._get(s, Pointing, pid)
            self._release_blocks(s, [pid], p.name, remove_blocks)
            for l in s.execute(select(SkyLink).where((SkyLink.science_id == pid) | (SkyLink.sky_id == pid))).scalars():
                s.delete(l)
            s.delete(p)

    def link_sky(self, science_id, sky_id, strategy="interleaved") -> dict:
        with self.session() as s:
            sc, sk = self._get(s, Pointing, science_id), self._get(s, Pointing, sky_id)
            if sk.role != "sky":
                sk.role = "sky"
            l = s.execute(select(SkyLink).where(SkyLink.science_id == science_id, SkyLink.sky_id == sky_id)).scalar_one_or_none()
            if l is None:
                l = SkyLink(science_id=science_id, sky_id=sky_id, strategy=strategy)
                s.add(l)
            sep = separation_arcsec(parse_coord(sc.ra, sc.dec), parse_coord(sk.ra, sk.dec))
            s.flush()
            return dict(id=l.id, science_id=science_id, sky_id=sky_id, strategy=l.strategy,
                        separation_arcsec=round(sep, 1))

    def unlink_sky(self, science_id, sky_id):
        with self.session() as s:
            for l in s.execute(select(SkyLink).where(SkyLink.science_id == science_id, SkyLink.sky_id == sky_id)).scalars():
                s.delete(l)

    def footprints(self, run_id=None, target_id=None, pointing_ids=None, with_slices=False) -> list:
        """Footprint objects for pointings (geometry from each pointing's configuration)."""
        out = []
        with self.session() as s:
            q = select(Pointing).options(selectinload(Pointing.configuration), selectinload(Pointing.target))
            if pointing_ids is not None:
                q = q.where(Pointing.id.in_(pointing_ids))
            elif target_id is not None:
                q = q.where(Pointing.target_id == target_id)
            else:
                q = q.join(Target).where(Target.run_id == run_id)
            ps = s.execute(q.order_by(Pointing.target_id, Pointing.order, Pointing.id)).scalars().all()
            for p in ps:
                rid = p.target.run_id
                inst = self.instrument(rid, s)
                cfg = p.configuration.params if p.configuration else (self._default_config(s, rid).params
                                                                       if self._default_config(s, rid) else {})
                fp = inst.footprint(p.ra, p.dec, p.pa, cfg, label=p.name)
                fp.meta.update(role=p.role, pointing_id=p.id, target=p.target.name, color=p.target.color if p.role != "sky" else None)
                out.append(fp)
        return out

    # ------------------------------------------------------------ visibility
    def _constraints(self, run: dict, site) -> Constraints:
        c = Constraints(twilight=site.default_twilight)
        return c.merged(run.get("constraints") or {})

    def visibility(self, run_id, date_or_night, kinds=("science",), target_ids=None, step_min=5.0,
                   constraints: dict | None = None, standards=None):
        """Visibility of the run's targets on a night (night id or date).

        ``standards``: extra KCWI DRP standard names to include (e.g. the ones chosen for the night).
        """
        run = self.get_run(run_id)
        site = get_site(run["observatory"])
        date = date_or_night
        bounds = {}
        if isinstance(date_or_night, int):
            n = next(n for n in run["nights"] if n["id"] == date_or_night)
            date = n["date"]
            w = self.night_window(n, site.key, self._constraints(run, site).twilight)
            if n["portion"] != "full" or n["start_utc"] or n["end_utc"]:
                bounds = dict(start_utc=w["start_utc"], end_utc=w["end_utc"])
        targets = [t for t in self.list_targets(run_id) if (kinds is None or t["kind"] in kinds)
                   and (target_ids is None or t["id"] in target_ids)]
        if standards:
            from ..instruments.kcwi.standards import get_standard
            have = {t["name"].lower() for t in targets}
            for nm in dict.fromkeys(standards):
                try:
                    st = get_standard(nm)
                except KeyError:
                    continue
                if st["name"].lower() not in have:
                    targets.append(dict(name=st["name"], ra=st["ra_deg"], dec=st["dec_deg"], constraints={}))
                    have.add(st["name"].lower())
        cons = self._constraints(run, site).merged(bounds).merged(constraints)
        per = {t["name"]: t["constraints"] for t in targets if t["constraints"]}
        return compute_visibility(targets, date, site, cons, step_min=step_min, per_target_constraints=per)

    # ------------------------------------------------------------ schedule
    def schedule(self, run_id, schedule_id=None) -> dict:
        with self.session() as s:
            r = self._get(s, Run, run_id)
            sv = None
            if schedule_id:
                sv = self._get(s, ScheduleVersion, schedule_id)
            else:
                sv = next((x for x in r.schedules if x.active), None)
                if sv is None:
                    sv = ScheduleVersion(run_id=run_id, label="nominal", active=True)
                    s.add(sv)
                    s.flush()
            return dict(id=sv.id, label=sv.label, active=sv.active, ready=sv.ready, parent_id=sv.parent_id,
                        revision=sv.revision, meta=sv.meta,
                        versions=[dict(id=x.id, label=x.label, active=x.active, parent_id=x.parent_id) for x in r.schedules])

    def branch_schedule(self, schedule_id, label, meta=None) -> dict:
        """Scenario: copy a schedule (e.g. 'poor seeing') to edit independently."""
        with self.session() as s:
            src = self._get(s, ScheduleVersion, schedule_id)
            new = ScheduleVersion(run_id=src.run_id, label=label, parent_id=src.id, active=False, meta=meta)
            s.add(new)
            s.flush()
            id_map = {}
            for b in src.blocks:
                nb = ObservationBlock(schedule_id=new.id,
                                      **{k: getattr(b, k) for k in BLOCK_F if k not in ("id", "schedule_id", "revision")})
                s.add(nb)
                s.flush()
                id_map[b.id] = nb.id
            return dict(id=new.id, label=label, id_map=id_map)

    def delete_schedule(self, schedule_id):
        from .models import ExposureLog
        with self.session() as s:
            sv = self._get(s, ScheduleVersion, schedule_id)
            if sv.active:
                raise ValidationError("The active schedule cannot be deleted; promote another scenario first")
            ids = [b.id for b in sv.blocks]
            if ids and s.execute(select(ExposureLog).where(ExposureLog.block_id.in_(ids))).first():
                raise ValidationError("This scenario has logged frames and is kept for the record")
            s.delete(sv)

    def promote_schedule(self, schedule_id):
        with self.session() as s:
            sv = self._get(s, ScheduleVersion, schedule_id)
            for o in s.execute(select(ScheduleVersion).where(ScheduleVersion.run_id == sv.run_id)).scalars():
                o.active = o.id == sv.id

    def _block_dict(self, s, b: ObservationBlock, inst, default_cfg) -> dict:
        d = _ser(b, BLOCK_F)
        cfg = b.configuration or (b.pointing.configuration if b.pointing else None) or default_cfg
        rec = block_recipe(b)
        d["configuration_name"] = cfg.name if cfg else None
        d["effective_configuration_id"] = cfg.id if cfg else None
        d["recipe_name"] = rec.name if rec else None
        d["recipe_notes"] = (rec.notes or "") if rec else ""
        d["effective_recipe_id"] = rec.id if rec else None
        if rec is not None:
            # repeats of the preset's exposure block: block override > pointing > preset default
            reps = b.repeats if b.repeats is not None else (b.pointing.repeats if b.pointing and b.pointing.repeats is not None else None)
            est = inst.estimate(rec.params, cfg.params if cfg else None, repeats=reps)
            d["estimate"] = est
            pa = b.pointing.pa if b.pointing is not None else None
            for st in est.get("steps") or []:         # a slicer-frame dither, as east/north for this pointing's angle
                if st.get("dither") and st["dither_frame"] == "slicer" and pa is not None:
                    e, n = inst.dither_east_north(st["dither_a"], st["dither_b"], "slicer", pa)
                    st["dither_sky"] = inst.dither_text(round(e, 2), round(n, 2), "sky")
            d["effective_repeats"] = est.get("repeats")
            d["repeats_source"] = "block" if b.repeats is not None else "pointing" if reps is not None else "preset"
            if hasattr(inst, "exposure_summary"):
                d["exposure_summary"] = inst.exposure_summary(rec.params, est.get("repeats"))
            if b.duration_from_recipe:
                d["duration_s"] = est["total_s"]
        if b.kind == "standard" and b.duration_from_recipe and rec is None:
            d["duration_s"] = inst.overheads()["standard_star_block_s"]
        if b.pointing:
            t = b.pointing.target
            d.update(pointing_name=b.pointing.name, target_name=t.name, target_id=t.id, ra=b.pointing.ra,
                     dec=b.pointing.dec, pa=b.pointing.pa, color=t.color, priority=t.priority,
                     target_constraints=t.constraints or {}, role=b.pointing.role,
                     rotdest=inst.rotdest_for(b.pointing.pa) if b.pointing.pa is not None and hasattr(inst, "rotdest_for") else None)
            if not d["label"]:
                d["label"] = b.pointing.name
        elif b.standard_name:
            from ..instruments.kcwi.standards import get_standard
            try:
                st = get_standard(b.standard_name)
                d.update(ra=st["ra_deg"], dec=st["dec_deg"], target_name=st["name"], color="#c9b25e")
            except KeyError:
                pass
            if not d["label"]:
                d["label"] = b.standard_name
        if d["start_utc"]:
            d["end_utc"] = _iso(Time(d["start_utc"]) + d["duration_s"] * u.s)
        return d

    def list_blocks(self, run_id, schedule_id=None, night_id="all") -> list[dict]:
        sid = schedule_id or self.schedule(run_id)["id"]
        with self.session() as s:
            inst = self.instrument(run_id, s)
            dc = self._default_config(s, run_id)
            q = select(ObservationBlock).where(ObservationBlock.schedule_id == sid).options(
                selectinload(ObservationBlock.pointing).selectinload(Pointing.target),
                selectinload(ObservationBlock.configuration), selectinload(ObservationBlock.recipe))
            if night_id != "all":
                q = q.where(ObservationBlock.night_id == night_id) if night_id is not None else q.where(ObservationBlock.night_id.is_(None))
            blocks = s.execute(q).scalars().all()
            out = [self._block_dict(s, b, inst, dc) for b in blocks]
            out.sort(key=lambda d: (d["night_id"] or 0, d["start_utc"] or "9999", d["id"]))
            return out

    def add_block(self, run_id, kind="science", pointing_id=None, night_id=None, start_utc=None, duration_s=None,
                  recipe_id=None, configuration_id=None, label="", standard_name=None, schedule_id=None,
                  notes=None, locked=False) -> dict:
        sid = schedule_id or self.schedule(run_id)["id"]
        with self.session() as s:
            if pointing_id:
                self._get(s, Pointing, pointing_id)
            if standard_name:
                from ..instruments.kcwi.standards import get_standard
                get_standard(standard_name)
            b = ObservationBlock(schedule_id=sid, kind=kind, pointing_id=pointing_id, night_id=night_id,
                                 start_utc=start_utc, recipe_id=recipe_id, configuration_id=configuration_id,
                                 label=label or "", standard_name=standard_name, notes=notes, locked=locked,
                                 duration_s=float(duration_s or 3600.0),
                                 duration_from_recipe=duration_s is None)
            if kind in ("buffer", "calibration", "other") and duration_s is None:
                b.duration_from_recipe = False
                b.duration_s = 1800.0
            s.add(b)
            s.flush()
            return self._block_dict(s, b, self.instrument(run_id, s), self._default_config(s, run_id))

    def update_block(self, block_id, revision=None, confirm_resize=False, **fields) -> dict:
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            self._check(b, revision)
            if b.locked and fields.get("locked", True) and any(k in fields for k in ("start_utc", "night_id", "duration_s")):
                raise ValidationError(f"Block {b.label or b.id} is locked")
            if "duration_s" in fields and fields["duration_s"] is not None:
                if block_recipe(b) is not None and b.duration_from_recipe and not confirm_resize:
                    raise ValidationError("Resizing overrides the recipe duration; resend with confirm_resize=true")
                fields["duration_from_recipe"] = False
            self._apply(b, fields, BLOCK_F)
            rid = b.schedule.run_id
            s.flush()
            return self._block_dict(s, b, self.instrument(rid, s), self._default_config(s, rid))

    def delete_block(self, block_id):
        from .models import ExposureLog
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            if s.execute(select(ExposureLog).where(ExposureLog.block_id == block_id)).first():
                raise ValidationError(f"{b.label or b.id} has logged frames; skip it instead of deleting")
            s.delete(b)

    def queue_pointings(self, run_id, pointing_ids=None, recipe_id=None) -> list[dict]:
        """Create unscheduled science blocks for pointings that have none yet."""
        sched = self.schedule(run_id)
        have = {b["pointing_id"] for b in self.list_blocks(run_id, sched["id"])}
        made = []
        for p in self.list_pointings(run_id):
            if p["role"] not in ("science", "sky") or p["id"] in have:
                continue
            if pointing_ids is not None and p["id"] not in pointing_ids:
                continue
            made.append(self.add_block(run_id, kind=p["role"], pointing_id=p["id"],
                                       recipe_id=recipe_id))      # None: follow the pointing's preset
        return made

    def pack_night(self, run_id, night_id, order: list[int] | None = None, schedule_id=None, start_utc=None) -> list[dict]:
        """Place blocks back-to-back from the night start in ``order`` (locked blocks stay put)."""
        run = self.get_run(run_id)
        n = next(x for x in run["nights"] if x["id"] == night_id)
        site = get_site(run["observatory"])
        w = self.night_window(n, site.key, self._constraints(run, site).twilight)
        blocks = self.list_blocks(run_id, schedule_id, night_id=night_id)
        queue = self.list_blocks(run_id, schedule_id, night_id=None)
        byid = {b["id"]: b for b in blocks + queue}      # queued blocks may be pulled onto the night
        order = [i for i in (order or [b["id"] for b in blocks]) if i in byid]
        locked = sorted([b for b in blocks if b["locked"] and b["start_utc"]], key=lambda b: b["start_utc"])
        cursor = Time(start_utc or w["start_utc"])
        for i in order:
            b = byid[i]
            if b["locked"]:
                continue
            dur = b["duration_s"] * u.s
            moved = True
            while moved:
                moved = False
                for lb in locked:
                    ls, le = Time(lb["start_utc"]), Time(lb["end_utc"])
                    if cursor < le and cursor + dur > ls:
                        cursor = le
                        moved = True
            self.update_block(i, start_utc=_iso(cursor), night_id=night_id)
            cursor = cursor + dur
        return self.list_blocks(run_id, schedule_id, night_id=night_id)

    def schedule_block_at(self, run_id, block_id, night_id, start_utc=None) -> dict:
        """Move a block onto a night (appends after the last block if no start given)."""
        if start_utc is None:
            blocks = [b for b in self.list_blocks(run_id, night_id=night_id) if b["start_utc"]]
            if blocks:
                start_utc = max(b["end_utc"] for b in blocks)
            else:
                run = self.get_run(run_id)
                n = next(x for x in run["nights"] if x["id"] == night_id)
                site = get_site(run["observatory"])
                start_utc = self.night_window(n, site.key, self._constraints(run, site).twilight)["start_utc"]
        return self.update_block(block_id, night_id=night_id, start_utc=start_utc)

    def unschedule_block(self, block_id) -> dict:
        return self.update_block(block_id, night_id=None, start_utc=None)

    def validate_night(self, run_id, night_id, schedule_id=None) -> dict:
        from ..scheduler.timeline import validate_blocks
        run = self.get_run(run_id)
        n = next(x for x in run["nights"] if x["id"] == night_id)
        site = get_site(run["observatory"])
        cons = self._constraints(run, site)
        w = self.night_window(n, site.key, cons.twilight)
        blocks = self.list_blocks(run_id, schedule_id, night_id=night_id)
        inst = self.instrument(run_id)
        return validate_blocks(blocks, w, site, cons, inst, standards_needed=self._configs_needing_standards(run_id, schedule_id))

    def _configs_needing_standards(self, run_id, schedule_id=None) -> dict:
        """{config_id: has_standard_scheduled} across the whole run."""
        blocks = self.list_blocks(run_id, schedule_id)
        used = {b["effective_configuration_id"] for b in blocks if b["kind"] == "science" and b["night_id"]}
        with_std = {b["effective_configuration_id"] for b in blocks if b["kind"] == "standard" and b["night_id"]}
        return {c: (c in with_std) for c in used if c}

    # ------------------------------------------------------------ budget / readiness
    def budget(self, run_id, schedule_id=None) -> dict:
        run = self.get_run(run_id)
        site = get_site(run["observatory"])
        cons = self._constraints(run, site)
        blocks = self.list_blocks(run_id, schedule_id)
        nights = []
        tot = dict(allocated_h=0.0, scheduled_h=0.0, science_h=0.0, overheads_h=0.0, calibrations_h=0.0, buffer_h=0.0)
        for n in run["nights"]:
            try:
                w = self.night_window(n, site.key, cons.twilight)
            except Exception:
                continue
            nb = [b for b in blocks if b["night_id"] == n["id"] and b["start_utc"]]
            alloc = float(n["allocation_hours"] or w["hours"])
            sci_int = sum(max(b.get("estimate", {}).get("integration", {}).get("blue_s", 0),
                              b.get("estimate", {}).get("integration", {}).get("red_s", 0)) for b in nb if b["kind"] in ("science", "sky")) / 3600
            sched = sum(b["duration_s"] for b in nb) / 3600
            cal = sum(b["duration_s"] for b in nb if b["kind"] in ("standard", "calibration")) / 3600
            buf = sum(b["duration_s"] for b in nb if b["kind"] == "buffer") / 3600
            over = max(sched - sci_int - cal - buf, 0.0)
            nights.append(dict(night_id=n["id"], date=n["date"], allocated_h=round(alloc, 2), scheduled_h=round(sched, 2),
                               science_h=round(sci_int, 2), overheads_h=round(over, 2), calibrations_h=round(cal, 2),
                               buffer_h=round(buf, 2), available_h=round(alloc - sched, 2),
                               fraction=round(sched / alloc, 3) if alloc else 0, window=w,
                               blocks=[dict(id=b["id"], label=b["label"], kind=b["kind"], start_utc=b["start_utc"],
                                            end_utc=b["end_utc"], color=b.get("color"), duration_s=b["duration_s"]) for b in nb]))
            for k in ("allocated_h", "scheduled_h", "science_h", "overheads_h", "calibrations_h", "buffer_h"):
                tot[k] += nights[-1][k]
        targets = self.list_targets(run_id, kind="science")
        req = sum(t["desired_time_s"] or 0 for t in targets) / 3600
        queued = [b for b in blocks if not b["night_id"]]
        return dict(nights=nights, totals={k: round(v, 2) for k, v in tot.items()},
                    requested_h=round(req, 2), unscheduled_blocks=len(queued),
                    unscheduled_h=round(sum(b["duration_s"] for b in queued) / 3600, 2))

    # ------------------------------------------------------------ observing-night sheet
    def night_log(self, run_id, night_id) -> dict:
        from .nightlog import get_log
        return get_log(self, run_id, night_id)

    def save_night_log(self, night_id, revision=None, **fields) -> dict:
        from .nightlog import save_log
        return save_log(self, night_id, revision, **fields)

    def night_log_rows_from_plan(self, run_id, night_id) -> list[dict]:
        from .nightlog import rows_from_plan
        return rows_from_plan(self, run_id, night_id)

    def night_log_setups(self, run_id, night_id, scope="night") -> list[dict]:
        """Setup rows of the sheet from the configurations (used tonight, or all)."""
        from .nightlog import default_setups
        return default_setups(self, run_id, night_id, scope)

    def reminders(self, run_id) -> list[dict]:
        """Concrete planning problems (see :func:`obsplan.project.readiness.planning_reminders`)."""
        from .readiness import planning_reminders
        return planning_reminders(self, run_id)

    # ------------------------------------------------------------ exports
    def block_starlist_line(self, block_id, style="keck") -> str:
        """The Keck starlist line for one block, formatted exactly as in the exported starlist."""
        from ..exporters.starlist import StarlistEntry, write_starlist
        from ..instruments.kcwi.standards import get_standard
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            run_id = b.schedule.run_id
            p = b.pointing
            std = b.standard_name
            if p is not None:
                e = StarlistEntry(name=p.name, ra=p.ra, dec=p.dec, pa=self.instrument(run_id).rotdest_for(p.pa),
                                  raoffset=p.raoffset, decoffset=p.decoffset)
            elif std:
                st = get_standard(std)
                e = StarlistEntry(name=st["name"], ra=st["ra_deg"], dec=st["dec_deg"], vmag=st["vmag"],
                                  pmra_s_per_yr=st["pmra_s_per_yr"], pmdec_arcsec_per_yr=st["pmdec_arcsec_per_yr"])
            else:
                raise ValidationError("this block has no coordinates (calibration or buffer)")
        text, _ = write_starlist([e], header=None, style=style, comments=False)
        return next(l for l in text.splitlines() if l.strip() and not l.startswith("#"))

    def pointing_starlist(self, pointing_ids, style="keck") -> list[str]:
        """Keck starlist lines for pointings (same format as the exported starlist), in the order given."""
        from ..exporters.starlist import StarlistEntry, write_starlist
        entries = []
        with self.session() as s:
            for pid in pointing_ids:
                p = self._get(s, Pointing, pid)
                inst = self.instrument(p.target.run_id)
                entries.append(StarlistEntry(name=p.name, ra=p.ra, dec=p.dec, pa=inst.rotdest_for(p.pa),
                                             raoffset=p.raoffset, decoffset=p.decoffset))
        text, _ = write_starlist(entries, header=None, style=style, comments=False)
        return [l for l in text.splitlines() if l.strip() and not l.startswith("#")]

    def starlist(self, run_id, night_id=None, include_standards=True, include_sky=True, standards=None,
                 schedule_id=None, style="keck", comments=True, **fmt) -> dict:
        """Keck starlist for the run (or the blocks on one night, in time order)."""
        from ..exporters.starlist import StarlistEntry, write_starlist
        from ..instruments.kcwi.standards import get_standard
        run = self.get_run(run_id)
        inst = self.instrument(run_id)
        entries = []
        stds = list(standards or [])
        if night_id is not None:
            blocks = [b for b in self.list_blocks(run_id, schedule_id, night_id=night_id) if b["start_utc"]]
            seen = set()
            pts = {p["id"]: p for p in self.list_pointings(run_id)}
            for b in blocks:
                if b.get("pointing_id") and b["pointing_id"] not in seen:
                    p = pts[b["pointing_id"]]
                    entries.append(StarlistEntry(name=p["name"], ra=p["ra"], dec=p["dec"], pa=inst.rotdest_for(p["pa"]),
                                                 raoffset=p["raoffset"], decoffset=p["decoffset"]))
                    seen.add(b["pointing_id"])
                    for sk in p.get("sky_ids", []):
                        if include_sky and sk not in seen:
                            q = pts[sk]
                            entries.append(StarlistEntry(name=q["name"], ra=q["ra"], dec=q["dec"], pa=inst.rotdest_for(q["pa"]),
                                                         comment=f"sky for {p['name']}"))
                            seen.add(sk)
                if b.get("standard_name"):
                    stds.append(b["standard_name"])
        else:
            for t in self.list_targets(run_id):
                if t["kind"] == "standard":
                    stds.append(t["name"])
                    continue
                for p in self.list_pointings(target_id=t["id"]):
                    if p["role"] == "sky" and not include_sky:
                        continue
                    entries.append(StarlistEntry(name=p["name"], ra=p["ra"], dec=p["dec"], pa=inst.rotdest_for(p["pa"]),
                                                 raoffset=p["raoffset"], decoffset=p["decoffset"],
                                                 comment=p["notes"] or ""))
        std_entries = []
        if include_standards:
            for nm in dict.fromkeys(stds):
                try:
                    st = get_standard(nm)
                    std_entries.append(StarlistEntry(name=st["name"], ra=st["ra_deg"], dec=st["dec_deg"],
                                                     vmag=st["vmag"], pmra_s_per_yr=st["pmra_s_per_yr"],
                                                     pmdec_arcsec_per_yr=st["pmdec_arcsec_per_yr"],
                                                     comment=st["sptype"]))
                except KeyError:
                    pass
        hdr = (f"{run['name']} - obsplan export {dt.datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC\n"
               f"instrument definition {run['instrument_version']}; rotdest from slice-axis PA (rotmode=pa)")
        text, notes = write_starlist(std_entries + entries, header=hdr, style=style, comments=comments, **fmt)
        return dict(text=text, notes=notes, n=len(std_entries) + len(entries), style=style)

    def pointing_table(self, run_id) -> list[dict]:
        rows = []
        cfgs = {c["id"]: c for c in self.list_configurations(run_id, current_only=False)}
        for p in self.list_pointings(run_id):
            c = cfgs.get(p["configuration_id"])
            rows.append(dict(name=p["name"], target=p["target_name"], role=p["role"], ra_deg=round(p["ra"], 7),
                             dec_deg=round(p["dec"], 7), pa_deg=p["pa"], east_arcsec=p["east_arcsec"],
                             north_arcsec=p["north_arcsec"], configuration=c["name"] if c else "",
                             slicer=(c["params"].get("slicer") if c else ""), notes=p["notes"] or ""))
        return rows

    def regions(self, run_id, target_id=None, slices=False) -> str:
        from ..exporters.regions import footprints_to_ds9
        fps = self.footprints(run_id=run_id, target_id=target_id)
        tg = [t for t in self.list_targets(run_id) if target_id is None or t["id"] == target_id]
        return footprints_to_ds9(fps, targets=tg, slices=slices)

    def finding_chart(self, target_id, path=None, size=None, pixscale=0.262, show_slices=False, offline=None,
                      survey="auto"):
        from ..exporters.charts import finding_chart
        from ..surveys.legacy import get_cutout
        t = self.get_target(target_id)
        fps = self.footprints(target_id=target_id)
        sci = [f for f in fps if f.meta.get("role") != "sky"]
        # frame science pointings; show sky fields on their own charts when far away
        if sci:
            from ..astronomy.footprints import sky_to_tangent
            xs, ys = [], []
            for f in sci:
                r, d = f.corners
                x, y = sky_to_tangent(t["ra"], t["dec"], r, d)
                xs += list(x)
                ys += list(y)
            ext = max(max(map(abs, xs)), max(map(abs, ys))) * 2 + 20
        else:
            ext = 120
        size = size or int(min(max(575, ext / pixscale), 3000))
        if survey == "galex" and pixscale < 1.0:
            pixscale = 1.5                                   # GALEX resolution is ~5"; finer sampling only blurs
            size = int(min(max(300, ext / pixscale), 1500))
        cut = get_cutout(t["ra"], t["dec"], size=size, pixscale=pixscale, offline=offline, survey=survey)
        kpc = (t["distance_mpc"] * 1000 / 206265.0) if t["distance_mpc"] else None
        info = []
        if t["velocity_kms"]:
            info.append(f"cz = {t['velocity_kms']:.0f} km/s   z = {t['redshift']:.5f}"
                        + (f"   D = {t['distance_mpc']:.2f} Mpc ({t['distance_source'] or 'catalog'})" if t["distance_mpc"] else ""))
        fig = finding_chart(cut, fps, target=t, path=path, show_slices=show_slices, kpc_per_arcsec=kpc,
                            info_lines=info)
        return dict(path=str(path) if path else None, cutout=cut.provenance(), figure=fig)
