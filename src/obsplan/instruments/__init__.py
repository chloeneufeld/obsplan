"""Instrument registry."""
from __future__ import annotations

from functools import lru_cache


@lru_cache
def get_instrument(key: str = "kcwi"):
    k = key.lower()
    if k in {"kcwi", "kcrm", "kcwi+kcrm"}:
        from .kcwi import KCWI
        return KCWI()
    raise KeyError(f"Unknown instrument {key!r} (available: kcwi)")


def list_instruments() -> list[str]:
    return ["kcwi"]
