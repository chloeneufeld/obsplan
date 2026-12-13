"""Project database schema (SQLite via SQLAlchemy).

Intended science, planned execution and actual execution are separate:

    Run ─┬─ Night
         ├─ TargetGroup ── Target ── Pointing ──┬─ SkyLink (science ↔ sky)
         ├─ Configuration (immutable revisions)  │
         ├─ ExposureRecipe                       │
         └─ ScheduleVersion ── ObservationBlock    (night, target window | standard | calibration | buffer)
                                   └─ ExposureLog (actual frames; P2)

All coordinates are ICRS degrees, PAs degrees E of N, durations seconds,
spatial sizes arcsec, timestamps ISO-8601 UTC.  Every editable row carries
a ``revision`` that increments on each change; writes with a stale revision
are rejected (HTTP 409 in the API).
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import (JSON, Boolean, Float, ForeignKey, Integer, String, Text, DateTime, UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SCHEMA_VERSION = 8   # 8: offset stars know their pointing; 7: a window's own setup and pointings; 6: blocks are per-target windows; 5: exposure-block repeats; 3: per-run exposure identity + provenance (Alembic from here on); 4: night_logs


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Meta(Base):
    __tablename__ = "meta"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)


class Revisioned:
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    updated: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class Run(Revisioned, Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    proposal_id: Mapped[str | None] = mapped_column(String, nullable=True)
    semester: Mapped[str | None] = mapped_column(String, nullable=True)
    pi: Mapped[str | None] = mapped_column(String, nullable=True)
    observers: Mapped[str | None] = mapped_column(String, nullable=True)
    observatory: Mapped[str] = mapped_column(String, default="keck2")
    instrument: Mapped[str] = mapped_column(String, default="kcwi")
    instrument_version: Mapped[str | None] = mapped_column(String, nullable=True)
    science_goals: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    constraints: Mapped[dict] = mapped_column(JSON, default=dict)     # default Constraints overrides
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)     # time display, chart sizes, ...
    archived: Mapped[bool] = mapped_column(Boolean, default=False)

    nights = relationship("Night", back_populates="run", cascade="all, delete-orphan", order_by="Night.date")
    groups = relationship("TargetGroup", back_populates="run", cascade="all, delete-orphan")
    targets = relationship("Target", back_populates="run", cascade="all, delete-orphan", order_by="Target.id")
    configurations = relationship("Configuration", back_populates="run", cascade="all, delete-orphan")
    recipes = relationship("ExposureRecipe", back_populates="run", cascade="all, delete-orphan")
    schedules = relationship("ScheduleVersion", back_populates="run", cascade="all, delete-orphan")


class Night(Revisioned, Base):
    __tablename__ = "nights"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    date: Mapped[str] = mapped_column(String)                  # local evening date YYYY-MM-DD
    portion: Mapped[str] = mapped_column(String, default="full")  # full | first_half | second_half | custom
    start_utc: Mapped[str | None] = mapped_column(String, nullable=True)  # custom bounds (ISO UTC)
    end_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    allocation_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    conditions: Mapped[str | None] = mapped_column(String, nullable=True)  # assumptions (seeing, clouds)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    checklist: Mapped[dict | None] = mapped_column(JSON, nullable=True)   # ticked reminders on the Tonight page: {"start.oa_starlist": true}
    run = relationship("Run", back_populates="nights")


class TargetGroup(Revisioned, Base):
    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String, default="science")   # science|control|backup|standard|sky
    color: Mapped[str | None] = mapped_column(String, nullable=True)
    required_complete: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    run = relationship("Run", back_populates="groups")
    targets = relationship("Target", back_populates="group")


class Target(Revisioned, Base):
    __tablename__ = "targets"
    __table_args__ = (UniqueConstraint("run_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id"), nullable=True)
    name: Mapped[str] = mapped_column(String)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    ra: Mapped[float] = mapped_column(Float)
    dec: Mapped[float] = mapped_column(Float)
    epoch: Mapped[str] = mapped_column(String, default="2000")
    pm_ra_s_per_yr: Mapped[float | None] = mapped_column(Float, nullable=True)
    pm_dec_arcsec_per_yr: Mapped[float | None] = mapped_column(Float, nullable=True)
    velocity_kms: Mapped[float | None] = mapped_column(Float, nullable=True)
    redshift: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_mpc: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_source: Mapped[str | None] = mapped_column(String, nullable=True)
    log_mstar: Mapped[float | None] = mapped_column(Float, nullable=True)
    magnitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    size_arcsec: Mapped[float | None] = mapped_column(Float, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=3)        # 1 = highest
    kind: Mapped[str] = mapped_column(String, default="science")     # science | standard | sky | offset
    constraints: Mapped[dict] = mapped_column(JSON, default=dict)    # per-target Constraints overrides
    lines: Mapped[list] = mapped_column(JSON, default=list)          # required line keys
    desired_time_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_time_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    color: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    resolver: Mapped[dict] = mapped_column(JSON, default=dict)       # NED provenance
    coord_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    run = relationship("Run", back_populates="targets")
    group = relationship("TargetGroup", back_populates="targets")
    pointings = relationship("Pointing", back_populates="target", cascade="all, delete-orphan", order_by="Pointing.id")


class Configuration(Base):
    """Immutable instrument preset revision.  Editing creates a new row."""
    __tablename__ = "configurations"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    name: Mapped[str] = mapped_column(String)
    params: Mapped[dict] = mapped_column(JSON)                       # slicer, gratings, cwaves, binning, nas
    instrument: Mapped[str] = mapped_column(String, default="kcwi")
    definition_version: Mapped[str] = mapped_column(String)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("configurations.id"), nullable=True)
    revision_number: Mapped[int] = mapped_column(Integer, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)   # kept (hidden) when history references it
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    run = relationship("Run", back_populates="configurations")


class ExposureRecipe(Revisioned, Base):
    __tablename__ = "recipes"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    name: Mapped[str] = mapped_column(String)
    params: Mapped[dict] = mapped_column(JSON)        # n_exp, exptime_s, red_exptime_s, n_red, n_sky, ...
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    run = relationship("Run", back_populates="recipes")


class Pointing(Revisioned, Base):
    __tablename__ = "pointings"
    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"))
    name: Mapped[str] = mapped_column(String)                     # starlist name, <= 15 chars
    ra: Mapped[float] = mapped_column(Float)                       # absolute center (persisted)
    dec: Mapped[float] = mapped_column(Float)
    pa: Mapped[float] = mapped_column(Float, default=0.0)          # sky PA = Keck rotdest (rotmode=pa)
    role: Mapped[str] = mapped_column(String, default="science")   # science | sky | offset | standard
    configuration_id: Mapped[int | None] = mapped_column(ForeignKey("configurations.id"), nullable=True)
    recipe_id: Mapped[int | None] = mapped_column(ForeignKey("recipes.id"), nullable=True)
    repeats: Mapped[int | None] = mapped_column(Integer, nullable=True)  # times to repeat the preset's exposure block (None = preset default)
    raoffset: Mapped[float | None] = mapped_column(Float, nullable=True)   # offset-star -> target (arcsec E)
    # for an offset star: the pointing it leads to (its offsets are worked out again when either of the two moves);
    # empty: the offsets lead to the target's own position, or were read from a starlist and are kept as they are
    offset_for_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decoffset: Mapped[float | None] = mapped_column(Float, nullable=True)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    order: Mapped[int] = mapped_column(Integer, default=0)
    desired_time_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    chart_reviewed: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    target = relationship("Target", back_populates="pointings")
    configuration = relationship("Configuration")
    recipe = relationship("ExposureRecipe")


class SkyLink(Base):
    __tablename__ = "sky_links"
    id: Mapped[int] = mapped_column(primary_key=True)
    science_id: Mapped[int] = mapped_column(ForeignKey("pointings.id"))
    sky_id: Mapped[int] = mapped_column(ForeignKey("pointings.id"))
    strategy: Mapped[str] = mapped_column(String, default="interleaved")  # interleaved | before | after | shared
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class ScheduleVersion(Revisioned, Base):
    __tablename__ = "schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    label: Mapped[str] = mapped_column(String, default="nominal")
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("schedules.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    ready: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)    # e.g. optimizer report
    run = relationship("Run", back_populates="schedules")
    blocks = relationship("ObservationBlock", back_populates="schedule", cascade="all, delete-orphan",
                          order_by="ObservationBlock.start_utc")


class ObservationBlock(Revisioned, Base):
    __tablename__ = "blocks"
    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey("schedules.id"))
    night_id: Mapped[int | None] = mapped_column(ForeignKey("nights.id"), nullable=True)  # None = queue
    kind: Mapped[str] = mapped_column(String, default="science")  # science|sky|standard|calibration|buffer|other
    label: Mapped[str] = mapped_column(String, default="")
    # A science block is a window of the night for one target (all of its pointings).  ``pointing_id`` is only
    # set on blocks written before 0.12, which scheduled each pointing; those are merged into windows when opened.
    target_id: Mapped[int | None] = mapped_column(ForeignKey("targets.id"), nullable=True)
    # A window normally covers every pointing of its target, each in the setup set on the pointing.  Either can be
    # narrowed for one window: ``configuration_id`` observes the window in that setup instead, and ``only_pointings``
    # (ids) limits it to some pointings.  So a pointing that needs two setups gets a second window for its target.
    only_pointings: Mapped[list | None] = mapped_column(JSON, nullable=True)
    pointing_id: Mapped[int | None] = mapped_column(ForeignKey("pointings.id"), nullable=True)
    standard_name: Mapped[str | None] = mapped_column(String, nullable=True)
    configuration_id: Mapped[int | None] = mapped_column(ForeignKey("configurations.id"), nullable=True)
    recipe_id: Mapped[int | None] = mapped_column(ForeignKey("recipes.id"), nullable=True)
    start_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    duration_s: Mapped[float] = mapped_column(Float, default=3600.0)
    duration_from_recipe: Mapped[bool] = mapped_column(Boolean, default=True)   # True: no length chosen yet (suggested one is shown)
    repeats: Mapped[int | None] = mapped_column(Integer, nullable=True)   # unused since 0.12 (pointings carry the repeats)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String, default="planned")  # planned|active|done|skipped|aborted
    actual_start_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    actual_end_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    schedule = relationship("ScheduleVersion", back_populates="blocks")
    night = relationship("Night")
    target = relationship("Target")
    pointing = relationship("Pointing")
    configuration = relationship("Configuration")
    recipe = relationship("ExposureRecipe")


class ExposureLog(Base):
    """Actual frames: logged by hand in the night console or ingested from FITS headers.

    Identity is per run: ``identity_key`` (filename + camera + start time for
    FITS frames) is unique within a run, so identical filenames from different
    runs coexist.  The pointing/PA/configuration/recipe and instrument
    definition version *as observed* are copied onto the frame so history
    survives later edits to the plan.
    """
    __tablename__ = "exposures"
    __table_args__ = (UniqueConstraint("run_id", "identity_key", name="uq_exposure_identity"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), nullable=True)
    night_id: Mapped[int | None] = mapped_column(ForeignKey("nights.id"), nullable=True)
    block_id: Mapped[int | None] = mapped_column(ForeignKey("blocks.id"), nullable=True)
    pointing_id: Mapped[int | None] = mapped_column(ForeignKey("pointings.id"), nullable=True)
    target_id: Mapped[int | None] = mapped_column(ForeignKey("targets.id"), nullable=True)
    standard_name: Mapped[str | None] = mapped_column(String, nullable=True)
    object_name: Mapped[str | None] = mapped_column(String, nullable=True)   # OBJECT / TARGNAME as written
    filename: Mapped[str | None] = mapped_column(String, nullable=True)
    identity_key: Mapped[str | None] = mapped_column(String, nullable=True)
    arm: Mapped[str | None] = mapped_column(String, nullable=True)            # blue | red
    frame_type: Mapped[str] = mapped_column(String, default="science")      # science|sky|standard|arc|flat|bias|dark|cal|other
    start_utc: Mapped[str | None] = mapped_column(String, nullable=True)
    exptime_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    airmass: Mapped[float | None] = mapped_column(Float, nullable=True)
    ra: Mapped[float | None] = mapped_column(Float, nullable=True)
    dec: Mapped[float | None] = mapped_column(Float, nullable=True)
    pa: Mapped[float | None] = mapped_column(Float, nullable=True)
    stateid: Mapped[str | None] = mapped_column(String, nullable=True)
    statename: Mapped[str | None] = mapped_column(String, nullable=True)
    quality: Mapped[str] = mapped_column(String, default="ok")   # ok | partial | rejected
    usable_s: Mapped[float | None] = mapped_column(Float, nullable=True)   # counts toward completion (partial: explicit)
    configuration_id: Mapped[int | None] = mapped_column(ForeignKey("configurations.id"), nullable=True)
    source: Mapped[str] = mapped_column(String, default="manual")           # manual | fits
    recipe_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    definition_version: Mapped[str | None] = mapped_column(String, nullable=True)
    slicer: Mapped[str | None] = mapped_column(String, nullable=True)
    match_confidence: Mapped[str | None] = mapped_column(String, nullable=True)   # high | review | unknown | manual
    match_reasons: Mapped[list | None] = mapped_column(JSON, nullable=True)
    header: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created: Mapped[dt.datetime | None] = mapped_column(DateTime, default=_now, nullable=True)


class LogNote(Base):
    """Time-stamped conditions and remarks for a night (part of the observing log)."""
    __tablename__ = "log_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    night_id: Mapped[int | None] = mapped_column(ForeignKey("nights.id"), nullable=True)
    block_id: Mapped[int | None] = mapped_column(ForeignKey("blocks.id"), nullable=True)
    time_utc: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String, default="note")   # conditions | note | event
    seeing_arcsec: Mapped[float | None] = mapped_column(Float, nullable=True)
    clouds: Mapped[str | None] = mapped_column(String, nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)



class NightLog(Revisioned, Base):
    """The observing-night sheet: header, instrument setup rows and the frame-by-frame log (one per night).

    ``setups`` and ``rows`` are lists of plain dicts (see :data:`obsplan.project.nightlog.ROW_FIELDS`),
    stored as one document so the page can edit it like a spreadsheet.
    """
    __tablename__ = "night_logs"
    __table_args__ = (UniqueConstraint("night_id", name="uq_night_logs_night"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    night_id: Mapped[int] = mapped_column(ForeignKey("nights.id"))
    observers: Mapped[str | None] = mapped_column(String, nullable=True)
    telescope: Mapped[str | None] = mapped_column(String, nullable=True)
    setups: Mapped[list] = mapped_column(JSON, default=list)
    rows: Mapped[list] = mapped_column(JSON, default=list)
