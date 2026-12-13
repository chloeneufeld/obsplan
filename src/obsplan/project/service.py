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


def _minute(t, how: str = "nearest") -> str:
    """A time as ISO UTC on a whole minute ("nearest", "up" or "down"): plans are kept to the minute."""
    d = Time(t).to_datetime(timezone=dt.timezone.utc)
    base = d.replace(second=0, microsecond=0)
    extra = (d - base).total_seconds()
    if (how == "up" and extra > 0) or (how == "nearest" and extra >= 30):
        base += dt.timedelta(minutes=1)
    return base.strftime("%Y-%m-%dT%H:%M:%SZ")


def _whole_minutes(seconds) -> float:
    return max(60.0, round(float(seconds) / 60.0) * 60.0)


def _ser(obj, fields):
    return {f: getattr(obj, f) for f in fields}


# ---------------------------------------------------------------- serialisers
RUN_F = ["id", "name", "proposal_id", "semester", "pi", "observers", "observatory", "instrument",
         "instrument_version", "science_goals", "notes", "constraints", "preferences", "archived", "revision"]
NIGHT_F = ["id", "run_id", "date", "portion", "start_utc", "end_utc", "allocation_hours", "conditions", "notes", "checklist", "revision"]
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
    """For blocks written before 0.12 (one per pointing), the preset the block used: its own, else its pointing's,
    else (science/sky) the run's first preset.  Only read when such blocks are merged into target windows."""
    rec = b.recipe or (b.pointing.recipe if b.pointing else None)
    if rec is None and b.kind in ("science", "sky") and b.schedule is not None:
        rec = min(b.schedule.run.recipes, key=lambda r: r.id, default=None)
    return rec


POINT_F = ["id", "target_id", "name", "ra", "dec", "pa", "role", "configuration_id", "recipe_id", "repeats", "raoffset",
           "decoffset", "offset_for_id", "locked", "order", "desired_time_s", "chart_reviewed", "notes", "revision"]
BLOCK_F = ["id", "schedule_id", "night_id", "kind", "label", "target_id", "only_pointings", "pointing_id", "standard_name", "configuration_id",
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
        self.migration["merged_blocks"] = self._convert_pointing_blocks()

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
            out = import_run(self.engine, data, rename=rename)
        except (ValueError, KeyError) as e:
            raise ValidationError(str(e)) from e
        self._convert_pointing_blocks()              # an archive from before 0.12 schedules single pointings
        return out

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
            self._delete_target(s, self._get(s, Target, target_id), remove_blocks)

    def _delete_target(self, s, t: Target, remove_blocks: bool):
        self._release_blocks(s, [t.id], t.name, remove_blocks)
        pids = [p.id for p in t.pointings]
        if pids:
            for l in s.execute(select(SkyLink).where((SkyLink.science_id.in_(pids)) | (SkyLink.sky_id.in_(pids)))).scalars():
                s.delete(l)
        s.delete(t)

    def scheduled_targets(self, target_ids) -> list[dict]:
        """Of these targets, the ones with a window on a night (in any plan): ``[{id, name, windows}]``."""
        with self.session() as s:
            out = {}
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.target_id.in_(list(target_ids)),
                                                              ObservationBlock.night_id.is_not(None))).scalars():
                out.setdefault(b.target_id, dict(id=b.target_id, name=b.target.name, windows=0))["windows"] += 1
            return sorted(out.values(), key=lambda d: d["name"])

    def delete_targets(self, target_ids, remove_blocks=False) -> dict:
        """Delete several targets with their pointings, all or none.  Targets with a window on a night stop the
        deletion (they are named in the error) unless ``remove_blocks`` is set; staged windows simply go."""
        ids = list(dict.fromkeys(int(i) for i in target_ids))
        with self.session() as s:
            ts = [self._get(s, Target, i) for i in ids]
            names = [t.name for t in ts]
            if not remove_blocks:
                on = self.scheduled_targets(ids)
                if on:
                    raise ValidationError(f"{len(on)} of these targets {'is' if len(on) == 1 else 'are'} on the schedule: "
                                          + ", ".join(d["name"] for d in on[:8]) + ("…" if len(on) > 8 else ""))
            for t in ts:
                self._delete_target(s, t, remove_blocks=True)
        return dict(deleted=len(names), names=names)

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
            was = p.role
            self._apply(p, fields, POINT_F)
            s.flush()
            if p.role == "offset" and was != "offset" and p.raoffset is None:      # made an offset star by hand: lead to the first science pointing
                ref = next((q for q in sorted(p.target.pointings, key=lambda q: (q.order or 0, q.id)) if q.role == "science" and q.id != p.id), None)
                p.offset_for_id = ref.id if ref is not None else None
                self._set_offsets(s, p)
            elif p.role != "offset" and was == "offset":                            # no longer one: it has no offsets
                p.raoffset = p.decoffset = p.offset_for_id = None
            self._refresh_offsets(s, p)
            return ser_pointing(p)

    # ------------------------------------------------------------ offset stars
    def _set_offsets(self, s, star: Pointing):
        """An offset star's line gives the star's position and the move from the star to where the telescope
        should end up (arcsec, east and north positive): its pointing, or the target itself."""
        ref = s.get(Pointing, star.offset_for_id) if star.offset_for_id else None
        to = parse_coord(ref.ra, ref.dec) if ref is not None else parse_coord(star.target.ra, star.target.dec)
        e, n = offset_arcsec(parse_coord(star.ra, star.dec), to)
        star.raoffset, star.decoffset = round(e, 2), round(n, 2)
        if ref is not None:
            star.pa = ref.pa                                # the rotator is set for the science pointing

    def _refresh_offsets(self, s, p: Pointing):
        """After a pointing moves: its own offsets if it is a linked offset star, and those of the stars that lead to it."""
        if p.role == "offset" and p.offset_for_id:
            self._set_offsets(s, p)
        for star in s.execute(select(Pointing).where(Pointing.offset_for_id == p.id, Pointing.role == "offset")).scalars():
            self._set_offsets(s, star)
        s.flush()

    def offset_star_candidates(self, target_id, pointing_id=None, radius_arcsec=180.0, gmax=17.0) -> dict:
        """Bright Gaia stars near a target, each with the offset from the star to the pointing (or to the target
        when it has no science pointing), brightest first."""
        from ..catalog.stars import nearby_stars
        with self.session() as s:
            t = self._get(s, Target, target_id)
            ref = self._get(s, Pointing, pointing_id) if pointing_id else next(
                (p for p in sorted(t.pointings, key=lambda p: (p.order or 0, p.id)) if p.role == "science"), None)
            to = parse_coord(ref.ra, ref.dec) if ref is not None else parse_coord(t.ra, t.dec)
            out = dict(reference=dict(pointing_id=ref.id if ref is not None else None, name=ref.name if ref is not None else t.name,
                                      ra=float(to.ra.deg), dec=float(to.dec.deg)), stars=[], message="")
        try:
            stars = nearby_stars(out["reference"]["ra"], out["reference"]["dec"], float(radius_arcsec), float(gmax))
        except RuntimeError as e:
            out["message"] = str(e)
            return out
        for st in stars:
            e, n = offset_arcsec(parse_coord(st["ra"], st["dec"]), to)
            sep = (e * e + n * n) ** 0.5
            if sep < 1.0:                                   # the target itself, if it is a star in Gaia
                continue
            out["stars"].append(dict(st, raoffset=round(e, 2), decoffset=round(n, 2), sep_arcsec=round(sep, 1)))
        if not out["stars"]:
            out["message"] = f"No Gaia star brighter than G = {gmax:g} within {radius_arcsec / 60:g} arcmin."
        return out

    def add_offset_star(self, target_id, ra, dec, pointing_id=None, name=None, gmag=None, source_id=None) -> dict:
        """Add an offset star for a target: a starlist line at the star's position with the move to the pointing."""
        with self.session() as s:
            t = self._get(s, Target, target_id)
            ref = self._get(s, Pointing, pointing_id) if pointing_id else next(
                (p for p in sorted(t.pointings, key=lambda p: (p.order or 0, p.id)) if p.role == "science"), None)
            if ref is not None and ref.target_id != t.id:
                raise ValidationError("that pointing belongs to another target")
            ref_id, cfg = (ref.id, ref.configuration_id) if ref is not None else (None, None)
        note = "offset star" + (f", Gaia DR3 G={float(gmag):.1f}" if gmag is not None else "") + (f" ({source_id})" if source_id else "")
        made = self.add_pointing(target_id, ra=ra, dec=dec, role="offset", name=name, configuration_id=cfg,
                                 offset_for_id=ref_id, notes=note)
        with self.session() as s:
            p = self._get(s, Pointing, made["id"])
            self._set_offsets(s, p)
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
        """Where each pointing of the run is scheduled, over every plan.  Windows belong to targets, so a pointing
        is scheduled where its target is: ``{pointing_id: {"placed": [window on a night, ...], "queued": windows
        staged in the current plan}}``."""
        with self.session() as s:
            r = self._get(s, Run, run_id)
            plans = {sv.id: sv for sv in r.schedules}
            nights = {n.id: (i, n) for i, n in enumerate(sorted(r.nights, key=lambda n: n.date), 1)}
            by_target, out = {}, {}
            if not plans:
                return out
            for b in s.execute(select(ObservationBlock).where(ObservationBlock.schedule_id.in_(list(plans)),
                                                              ObservationBlock.target_id.is_not(None))).scalars():
                o = by_target.setdefault(b.target_id, dict(placed=[], queued=0))
                if b.night_id is None or b.night_id not in nights or not b.start_utc:
                    o["queued"] += 1 if plans[b.schedule_id].active else 0        # staged in the current plan
                    continue
                k, n = nights[b.night_id]
                sv = plans[b.schedule_id]
                o["placed"].append(dict(block_id=b.id, night_id=n.id, night_number=k, date=str(n.date), start_utc=b.start_utc,
                                        status=b.status, schedule_id=sv.id, schedule_name=sv.label, active=bool(sv.active)))
            for o in by_target.values():
                o["placed"].sort(key=lambda x: (not x["active"], x["start_utc"]))
            for t in r.targets:
                if t.id in by_target:
                    for p in t.pointings:
                        if p.role in ("science", "sky"):
                            out[p.id] = by_target[t.id]
            return out

    def _release_blocks(self, s, target_ids, what: str, remove_blocks: bool):
        """Before deleting targets: windows still waiting in the staged list go with them; windows placed on a
        night stop the deletion unless ``remove_blocks`` is set."""
        from .models import ExposureLog, LogNote
        blocks = s.execute(select(ObservationBlock).where(ObservationBlock.target_id.in_(list(target_ids)))).scalars().all()
        placed = [b for b in blocks if b.night_id is not None]
        if placed and not remove_blocks:
            raise ValidationError(f"{what} is on the schedule ({len(placed)} block{'s' if len(placed) != 1 else ''}); "
                                  "remove it from the night first")
        for b in blocks:
            for M in (ExposureLog, LogNote):               # the hand-kept record stays, without its block
                for row in s.execute(select(M).where(M.block_id == b.id)).scalars():
                    row.block_id = None
            s.delete(b)
        s.flush()

    def delete_pointing(self, pid, remove_blocks=False):
        """A window belongs to the target, so deleting one of its pointings leaves the schedule as it is."""
        with self.session() as s:
            p = self._get(s, Pointing, pid)
            for l in s.execute(select(SkyLink).where((SkyLink.science_id == pid) | (SkyLink.sky_id == pid))).scalars():
                s.delete(l)
            for star in s.execute(select(Pointing).where(Pointing.offset_for_id == pid)).scalars():
                star.offset_for_id = None                   # its offsets stay as they were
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

    # ------------------------------------------------------------ blocks: windows of the night
    def _target_plan(self, t: Target, inst, default_cfg, default_rec, setup=None, only=None) -> dict:
        """What a target needs on sky, from its pointings: each pointing with its setup and planned exposures (a
        reminder for the plan, nothing is scheduled from it), the time they would take together with overheads,
        and the setups in the order they are used.  A window is compared with ``needed_s``; its length is yours.

        For one window: ``setup`` (a configuration) replaces the setups of the pointings, and ``only`` (pointing
        ids) limits it to those pointings; the others are listed in ``other_pointings``."""
        rows, seq, total, integ, others = [], [], 0.0, 0.0, []
        every = [p for p in sorted(t.pointings, key=lambda p: (p.order or 0, p.id)) if p.role in ("science", "sky")]
        only = {int(i) for i in only or []} & {p.id for p in every}          # ids of pointings since deleted are ignored
        for p in every:
            if only and p.id not in only:
                others.append(dict(id=p.id, name=p.name, role=p.role))
                continue
            cfg = setup or p.configuration or default_cfg
            row = dict(id=p.id, name=p.name, role=p.role, ra=p.ra, dec=p.dec, pa=p.pa, notes=p.notes or "",
                       rotdest=inst.rotdest_for(p.pa) if p.pa is not None and hasattr(inst, "rotdest_for") else None,
                       configuration_id=cfg.id if cfg else None, configuration_name=cfg.name if cfg else None,
                       recipe_id=None, recipe_name=None, recipe_notes="", exposure_summary="", repeats=None,
                       total_s=None, integration_s=None, steps=[], sequence=[])
            rec = (p.recipe or default_rec) if p.role == "science" else None
            if rec is not None:
                try:
                    est = inst.estimate(rec.params, cfg.params if cfg else None, repeats=p.repeats)
                except Exception:              # a broken preset should not take the schedule down
                    est = None
                row.update(recipe_id=rec.id, recipe_name=rec.name, recipe_notes=rec.notes or "")
                if est:
                    for st in est.get("steps") or []:   # a slicer-frame dither, as east/north for this pointing's angle
                        if st.get("dither") and st["dither_frame"] == "slicer" and p.pa is not None:
                            e, n = inst.dither_east_north(st["dither_a"], st["dither_b"], "slicer", p.pa)
                            st["dither_sky"] = inst.dither_text(round(e, 2), round(n, 2), "sky")
                    on = max(est["integration"]["blue_s"], est["integration"]["red_s"])
                    row.update(repeats=est.get("repeats"), total_s=est["total_s"], integration_s=on,
                               steps=est.get("steps") or [], sequence=est.get("sequence") or [],
                               exposure_summary=inst.exposure_summary(rec.params, est.get("repeats"))
                               if hasattr(inst, "exposure_summary") else "")
                    total += est["total_s"]
                    integ += on
            if p.role == "science" and cfg is not None and (not seq or seq[-1][0] != cfg.id):
                seq.append([cfg.id, cfg.name])
            rows.append(row)
        change = float(inst.overheads().get("configuration_change_s") or 0.0)
        needed = total + change * max(len(seq) - 1, 0)
        n_sci = sum(1 for r in rows if r["role"] == "science")
        return dict(pointings=rows, other_pointings=others, n_science=n_sci, needed_s=round(needed, 1) if n_sci and total else None,
                    integration_s=round(integ, 1),
                    suggested_s=float(max(600, -(-needed // 300) * 300)) if total else 3600.0,
                    configuration_sequence=seq, configuration_ids=[c[0] for c in seq],
                    effective_configuration_id=seq[0][0] if seq else None,
                    configuration_name=" → ".join(c[1] for c in seq) if seq else None)

    def _block_dict(self, s, b: ObservationBlock, inst, default_cfg, plans: dict | None = None) -> dict:
        d = _ser(b, BLOCK_F)
        t = b.target or (b.pointing.target if b.pointing else None)
        if t is not None:                                   # a window of the night for a target
            plans = plans if plans is not None else {}
            # windows of one target with the same setup and pointings are one job (and are judged together)
            key = (t.id, b.configuration_id, tuple(sorted(int(i) for i in b.only_pointings or [])))
            if key not in plans:
                plans[key] = self._target_plan(t, inst, default_cfg, min(t.run.recipes, key=lambda r: r.id, default=None),
                                               setup=b.configuration, only=b.only_pointings)
            plan = plans[key]
            d.update(window_key="|".join(str(k) for k in key), setup_id=b.configuration_id)
            first = next((p for p in plan["pointings"] if p["role"] == "science"), None)
            d.update(plan)
            d.update(kind="science", label=t.name, target_id=t.id, target_name=t.name, color=t.color, priority=t.priority,
                     target_constraints=t.constraints or {},
                     ra=t.ra if t.ra is not None else (first or {}).get("ra"),
                     dec=t.dec if t.dec is not None else (first or {}).get("dec"))
            if b.duration_from_recipe:                      # no length chosen yet: what its pointings would take
                d["duration_s"] = plan["suggested_s"]
        else:
            cfg = (b.configuration or default_cfg) if b.kind == "standard" else b.configuration
            d.update(configuration_name=cfg.name if cfg else None, effective_configuration_id=cfg.id if cfg else None,
                     configuration_ids=[cfg.id] if cfg else [], configuration_sequence=[[cfg.id, cfg.name]] if cfg else [])
            if b.kind == "standard" and b.duration_from_recipe:
                d["duration_s"] = inst.overheads()["standard_star_block_s"]
            if b.standard_name:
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
                selectinload(ObservationBlock.target).selectinload(Target.pointings),
                selectinload(ObservationBlock.configuration))
            if night_id != "all":
                q = q.where(ObservationBlock.night_id == night_id) if night_id is not None else q.where(ObservationBlock.night_id.is_(None))
            blocks = s.execute(q).scalars().all()
            plans = {}
            out = [self._block_dict(s, b, inst, dc, plans) for b in blocks]
            out.sort(key=lambda d: (d["night_id"] or 0, d["start_utc"] or "9999", d["id"]))
            return out

    def _settle(self, s, b: ObservationBlock, inst, dc):
        """Once a block is on a night its length is its own: the suggestion is written down and stops following
        the exposure presets."""
        if b.duration_from_recipe and b.night_id is not None and b.start_utc:
            b.duration_s = float(self._block_dict(s, b, inst, dc)["duration_s"])
            b.duration_from_recipe = False

    def add_block(self, run_id, kind="science", target_id=None, pointing_id=None, night_id=None, start_utc=None,
                  duration_s=None, recipe_id=None, configuration_id=None, label="", standard_name=None, schedule_id=None,
                  notes=None, locked=False) -> dict:
        """A window for a target (``target_id``; a ``pointing_id`` is taken as its target), a standard star, or a
        calibration / buffer block.  Without a night it waits in the staged list."""
        sid = schedule_id or self.schedule(run_id)["id"]
        with self.session() as s:
            if pointing_id and not target_id:
                target_id = self._get(s, Pointing, pointing_id).target_id
            if target_id:
                self._get(s, Target, target_id)
                kind = "science"
            elif kind in ("science", "sky"):
                raise ValidationError("a science block needs a target")
            if standard_name:
                from ..instruments.kcwi.standards import get_standard
                get_standard(standard_name)
            b = ObservationBlock(schedule_id=sid, kind=kind, target_id=target_id or None, night_id=night_id,
                                 start_utc=_minute(start_utc) if start_utc else None, configuration_id=configuration_id,
                                 label="" if target_id else (label or ""), standard_name=standard_name, notes=notes,
                                 locked=locked, duration_s=_whole_minutes(duration_s) if duration_s else 3600.0,
                                 duration_from_recipe=duration_s is None)
            if kind in ("buffer", "calibration", "other") and duration_s is None:
                b.duration_from_recipe = False
                b.duration_s = 1800.0
            s.add(b)
            s.flush()
            inst, dc = self.instrument(run_id, s), self._default_config(s, run_id)
            self._settle(s, b, inst, dc)
            return self._block_dict(s, b, inst, dc)

    _BLOCK_EDIT = ["night_id", "label", "configuration_id", "only_pointings", "start_utc", "duration_s", "duration_from_recipe",
                   "locked", "status", "notes"]

    def update_block(self, block_id, revision=None, confirm_resize=False, **fields) -> dict:
        """Move, lengthen or annotate a block.  Times are kept to the minute; any length is accepted."""
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            self._check(b, revision)
            if b.locked and fields.get("locked", True) and any(k in fields for k in ("start_utc", "night_id", "duration_s")):
                raise ValidationError(f"Block {b.label or b.id} is locked")
            if fields.get("start_utc"):
                fields["start_utc"] = _minute(fields["start_utc"])
            if "only_pointings" in fields:               # all of them is the same as no choice
                ids = sorted({int(i) for i in fields["only_pointings"] or []})
                every = {p.id for p in b.target.pointings if p.role in ("science", "sky")} if b.target else set()
                fields["only_pointings"] = None if not ids or set(ids) >= every else [i for i in ids if i in every] or None
            if fields.get("duration_s") is not None:
                fields["duration_s"] = _whole_minutes(fields["duration_s"])
                fields["duration_from_recipe"] = False
            else:
                fields.pop("duration_s", None)
            self._apply(b, fields, self._BLOCK_EDIT)
            rid = b.schedule.run_id
            s.flush()
            inst, dc = self.instrument(rid, s), self._default_config(s, rid)
            self._settle(s, b, inst, dc)
            return self._block_dict(s, b, inst, dc)

    def delete_block(self, block_id):
        from .models import ExposureLog
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            if s.execute(select(ExposureLog).where(ExposureLog.block_id == block_id)).first():
                raise ValidationError(f"{b.label or b.id} has logged frames; skip it instead of deleting")
            s.delete(b)

    def stage_targets(self, run_id, target_ids=None, schedule_id=None, again=False) -> list[dict]:
        """Stage targets: each gets a window that waits, without a night, until you put it on one.  Targets
        already in the plan are left alone unless ``again`` is set (a second window, e.g. on another night).
        With no ids, every science target not yet in the plan is staged."""
        sid = schedule_id or self.schedule(run_id)["id"]
        have = {b["target_id"] for b in self.list_blocks(run_id, sid) if b.get("target_id")}
        made = []
        for t in self.list_targets(run_id):
            if (t["kind"] != "science") if target_ids is None else (t["id"] not in target_ids):
                continue
            if t["id"] in have and not again:
                continue
            made.append(self.add_block(run_id, target_id=t["id"], schedule_id=sid))
        return made

    def queue_pointings(self, run_id, pointing_ids=None, recipe_id=None) -> list[dict]:
        """Kept for older callers: stages the targets of these pointings (see :meth:`stage_targets`)."""
        if pointing_ids is None:
            return self.stage_targets(run_id)
        tids = {p["target_id"] for p in self.list_pointings(run_id) if p["id"] in set(pointing_ids)}
        return self.stage_targets(run_id, sorted(tids))

    def pack_night(self, run_id, night_id, order: list[int] | None = None, schedule_id=None, start_utc=None) -> list[dict]:
        """Place blocks back-to-back from the night start in ``order`` (locked blocks stay put)."""
        run = self.get_run(run_id)
        n = next(x for x in run["nights"] if x["id"] == night_id)
        site = get_site(run["observatory"])
        w = self.night_window(n, site.key, self._constraints(run, site).twilight)
        blocks = self.list_blocks(run_id, schedule_id, night_id=night_id)
        queue = self.list_blocks(run_id, schedule_id, night_id=None)
        byid = {b["id"]: b for b in blocks + queue}      # staged blocks may be pulled onto the night
        order = [i for i in (order or [b["id"] for b in blocks]) if i in byid]
        locked = sorted([b for b in blocks if b["locked"] and b["start_utc"]], key=lambda b: b["start_utc"])
        cursor = Time(_minute(start_utc or w["start_utc"], "up"))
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
        """Put a block on a night, at ``start_utc`` or after the last block there."""
        if start_utc is None:
            with self.session() as s:
                sid = self._get(s, ObservationBlock, block_id).schedule_id
            blocks = [b for b in self.list_blocks(run_id, sid, night_id=night_id) if b["start_utc"] and b["id"] != block_id]
            if blocks:
                start_utc = max(b["end_utc"] for b in blocks)
            else:
                run = self.get_run(run_id)
                n = next(x for x in run["nights"] if x["id"] == night_id)
                site = get_site(run["observatory"])
                start_utc = _minute(self.night_window(n, site.key, self._constraints(run, site).twilight)["start_utc"], "up")
        return self.update_block(block_id, night_id=night_id, start_utc=start_utc)

    def unschedule_block(self, block_id) -> dict:
        """Back to the staged list (it keeps the length you gave it)."""
        return self.update_block(block_id, night_id=None, start_utc=None)

    def validate_night(self, run_id, night_id, schedule_id=None) -> dict:
        from ..scheduler.timeline import validate_blocks
        run = self.get_run(run_id)
        n = next(x for x in run["nights"] if x["id"] == night_id)
        site = get_site(run["observatory"])
        cons = self._constraints(run, site)
        w = self.night_window(n, site.key, cons.twilight)
        every = self.list_blocks(run_id, schedule_id)
        blocks = [b for b in every if b["night_id"] == night_id]
        windows = {}                                     # per target (and setup / pointings, where a window has its own): its windows on all nights
        for b in every:
            if b.get("target_id") and b["night_id"] and b["start_utc"]:
                windows.setdefault(b["window_key"], []).append(b["duration_s"])
        inst = self.instrument(run_id)
        return validate_blocks(blocks, w, site, cons, inst, target_windows=windows,
                               standards_needed=self._configs_needing_standards(run_id, schedule_id, every))

    def _configs_needing_standards(self, run_id, schedule_id=None, blocks=None) -> dict:
        """{config_id: has_standard_scheduled} across the whole run."""
        blocks = blocks if blocks is not None else self.list_blocks(run_id, schedule_id)
        used = {c for b in blocks if b["kind"] == "science" and b["night_id"] for c in b.get("configuration_ids") or []}
        with_std = {b["effective_configuration_id"] for b in blocks if b["kind"] == "standard" and b["night_id"]}
        return {c: (c in with_std) for c in used if c}

    def _convert_pointing_blocks(self) -> int:
        """Blocks written before 0.12 scheduled single pointings.  Turn them into windows: on a night, neighbouring
        blocks of one target become one window from the first start to the last end; pointings that were only
        waiting become one staged window for their target (or nothing, if the target already has a window).
        Returns the number of old blocks handled; does nothing when there are none."""
        from .models import ExposureLog, LogNote
        with self.session() as s:
            old = s.execute(select(ObservationBlock).where(ObservationBlock.pointing_id.is_not(None))).scalars().all()
            if not old:
                return 0

            def drop(blocks, keep=None):
                for b in blocks:
                    for M in (ExposureLog, LogNote):
                        for row in s.execute(select(M).where(M.block_id == b.id)).scalars():
                            row.block_id = keep.id if keep is not None else None
                    s.delete(b)

            def window(b, tid, others=()):
                bs = [b, *others]
                st = {x.status for x in bs}
                notes = list(dict.fromkeys(x.notes.strip() for x in bs if x.notes and x.notes.strip()))
                b.target_id, b.pointing_id, b.kind, b.label = tid, None, "science", ""
                b.recipe_id = b.repeats = b.configuration_id = None
                b.locked, b.status = any(x.locked for x in bs), (st.pop() if len(st) == 1 else "planned")
                b.actual_start_utc = min((x.actual_start_utc for x in bs if x.actual_start_utc), default=None)
                b.actual_end_utc = max((x.actual_end_utc for x in bs if x.actual_end_utc), default=None)
                b.notes = "\n".join(notes) or None
                b.revision = (b.revision or 0) + 1

            for sid in sorted({b.schedule_id for b in old}):
                sv = s.get(ScheduleVersion, sid)
                inst, dc = get_instrument(sv.run.instrument), self._default_config(s, sv.run_id)
                info = {}                                   # block id -> (target id, end time under the old rules)
                for b in sv.blocks:
                    if b.pointing is None:
                        continue
                    dur, rec = float(b.duration_s or 3600.0), block_recipe(b)
                    if b.duration_from_recipe and rec is not None:
                        cfg = b.configuration or b.pointing.configuration or dc
                        reps = b.repeats if b.repeats is not None else b.pointing.repeats
                        try:
                            dur = float(inst.estimate(rec.params, cfg.params if cfg else None, repeats=reps)["total_s"])
                        except Exception:
                            pass
                    info[b.id] = (b.pointing.target_id, dur)
                placed = sorted((b for b in sv.blocks if b.night_id is not None and b.start_utc),
                                key=lambda b: (b.night_id, b.start_utc, b.id))
                groups = []
                for b in placed:
                    tid = info.get(b.id, (None, 0))[0]
                    if tid is None:
                        groups.append(None)                 # a standard, calibration or buffer separates windows
                    elif groups and groups[-1] and groups[-1][0] == (b.night_id, tid):
                        groups[-1][1].append(b)
                    else:
                        groups.append(((b.night_id, tid), [b]))
                on_night, done, last = set(), set(), {}
                for g in groups:
                    if not g:
                        continue
                    (night, tid), bs = g
                    start = _minute(bs[0].start_utc)
                    if night in last and Time(bs[0].start_utc) >= last[night][0] - 1 * u.s:
                        start = max(start, last[night][1])   # rounding must not make neighbours overlap
                    end = max((Time(b.start_utc) + info[b.id][1] * u.s for b in bs), key=lambda t: t.jd)
                    last[night] = (end, _minute(end))
                    window(bs[0], tid, bs[1:])
                    bs[0].start_utc = start
                    bs[0].duration_s = _whole_minutes((Time(_minute(end)) - Time(start)).to_value(u.s))
                    bs[0].duration_from_recipe = False
                    drop(bs[1:], keep=bs[0])
                    on_night.add(tid)
                    done.update(b.id for b in bs)
                waiting = {}
                for b in sv.blocks:
                    if b.id in info and b.id not in done:                 # not merged above: without a night or a time
                        waiting.setdefault(info[b.id][0], []).append(b)
                for tid, bs in waiting.items():
                    if tid in on_night:
                        drop(bs)
                        continue
                    window(bs[0], tid, bs[1:])
                    bs[0].night_id = bs[0].start_utc = None
                    bs[0].duration_from_recipe = True
                    drop(bs[1:], keep=bs[0])
            return len(old)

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
            # exposure time planned for the target, at most what fits in its window
            sci_int = sum(min(b.get("integration_s") or 0, b["duration_s"]) for b in nb if b["kind"] == "science") / 3600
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
        """The Keck starlist lines for one block (one per pointing of its target), formatted exactly as in the
        exported starlist."""
        from ..exporters.starlist import StarlistEntry, write_starlist
        from ..instruments.kcwi.standards import get_standard
        with self.session() as s:
            b = self._get(s, ObservationBlock, block_id)
            run_id = b.schedule.run_id
            std = b.standard_name
            if b.target is not None:                     # a target's window: one line per pointing
                inst = self.instrument(run_id)
                rows = self._starlist_order([ser_pointing(p) for p in sorted(b.target.pointings, key=lambda p: (p.order or 0, p.id))])
                es = [StarlistEntry(name=p["name"], ra=p["ra"], dec=p["dec"], pa=inst.rotdest_for(p["pa"]), raoffset=p["raoffset"],
                                    decoffset=p["decoffset"]) for p in rows]
                if not es:
                    raise ValidationError(f"{b.target.name} has no pointings yet")
            elif std:
                st = get_standard(std)
                es = [StarlistEntry(name=st["name"], ra=st["ra_deg"], dec=st["dec_deg"], vmag=st["vmag"],
                                    pmra_s_per_yr=st["pmra_s_per_yr"], pmdec_arcsec_per_yr=st["pmdec_arcsec_per_yr"])]
            else:
                raise ValidationError("this block has no coordinates (calibration or buffer)")
        text, _ = write_starlist(es, header=None, style=style, comments=False)
        return "\n".join(l for l in text.splitlines() if l.strip() and not l.startswith("#"))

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

    @staticmethod
    def _starlist_order(pts: list[dict]) -> list[dict]:
        """One target's pointings in starlist order: each offset star straight after the pointing it leads to."""
        stars = [p for p in pts if p["role"] == "offset" and p.get("offset_for_id")]
        out = []
        for p in pts:
            if p["role"] == "offset" and p.get("offset_for_id"):
                continue
            out.append(p)
            out += [x for x in stars if x["offset_for_id"] == p["id"]]
        return out + [x for x in stars if not any(x is y for y in out)]

    @staticmethod
    def _offset_comment(p: dict, names: dict) -> str:
        """What Keck's own examples write after an offset star: ``14.51" W, 16.99" S to 198xq``."""
        if p.get("raoffset") is None or p.get("decoffset") is None:
            return ""
        e, n = p["raoffset"], p["decoffset"]
        to = names.get(p.get("offset_for_id")) or p.get("target_name") or "target"
        return f'{abs(e):.2f}" {"E" if e >= 0 else "W"}, {abs(n):.2f}" {"N" if n >= 0 else "S"} to {to}'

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
            names = {i: p["name"] for i, p in pts.items()}
            for b in blocks:
                for p in self._starlist_order([x for x in pts.values() if b.get("target_id") and x["target_id"] == b["target_id"]]):
                    if p["id"] in seen or p["role"] == "sky":      # sky pointings follow the science pointing they serve
                        continue
                    entries.append(StarlistEntry(name=p["name"], ra=p["ra"], dec=p["dec"], pa=inst.rotdest_for(p["pa"]),
                                                 raoffset=p["raoffset"], decoffset=p["decoffset"],
                                                 comment=self._offset_comment(p, names)))
                    seen.add(p["id"])
                    for sk in p.get("sky_ids", []):
                        if include_sky and sk not in seen and sk in pts:
                            q = pts[sk]
                            entries.append(StarlistEntry(name=q["name"], ra=q["ra"], dec=q["dec"], pa=inst.rotdest_for(q["pa"]),
                                                         comment=f"sky for {p['name']}"))
                            seen.add(sk)
                for q in (x for x in pts.values() if include_sky and b.get("target_id") and x["target_id"] == b["target_id"]):
                    if q["id"] not in seen and q["role"] == "sky":   # a sky pointing not linked to a science one
                        entries.append(StarlistEntry(name=q["name"], ra=q["ra"], dec=q["dec"], pa=inst.rotdest_for(q["pa"])))
                        seen.add(q["id"])
                if b.get("standard_name"):
                    stds.append(b["standard_name"])
        else:
            for t in self.list_targets(run_id):
                if t["kind"] == "standard":
                    stds.append(t["name"])
                    continue
                mine = self.list_pointings(target_id=t["id"])
                names = {p["id"]: p["name"] for p in mine}
                for p in self._starlist_order(mine):
                    if p["role"] == "sky" and not include_sky:
                        continue
                    entries.append(StarlistEntry(name=p["name"], ra=p["ra"], dec=p["dec"], pa=inst.rotdest_for(p["pa"]),
                                                 raoffset=p["raoffset"], decoffset=p["decoffset"],
                                                 comment=self._offset_comment(p, names) or p["notes"] or ""))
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
