"""Instrument adapter protocol.

An instrument module turns a configuration (a plain dict of settings) into:
footprint geometry, validation messages, spectral coverage, exposure
durations and calibration requirements.  KCWI is the first adapter; a new
instrument implements the same methods and registers itself in
``obsplan.instruments.get_instrument``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class Message:
    level: str          # "error" | "warning" | "info"
    code: str
    text: str
    field: str | None = None

    def to_dict(self):
        return dict(level=self.level, code=self.code, text=self.text, field=self.field)


@dataclass
class Validation:
    messages: list = field(default_factory=list)

    def error(self, code, text, field=None):
        self.messages.append(Message("error", code, text, field))

    def warn(self, code, text, field=None):
        self.messages.append(Message("warning", code, text, field))

    def info(self, code, text, field=None):
        self.messages.append(Message("info", code, text, field))

    @property
    def ok(self) -> bool:
        return not any(m.level == "error" for m in self.messages)

    def to_dict(self):
        return dict(ok=self.ok, messages=[m.to_dict() for m in self.messages])


class Instrument(Protocol):
    key: str
    version: str

    def footprint(self, ra: float, dec: float, pa: float, config: dict, label: str = ""): ...
    def validate(self, config: dict) -> Validation: ...
    def coverage(self, config: dict) -> dict: ...
    def estimate(self, recipe: dict, config: dict) -> dict: ...
    def calibrations(self, configs: list[dict]) -> list[dict]: ...
