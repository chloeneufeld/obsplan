"""Visibility without a run: parse a few typed targets and compute their night.

Each line is one target, any of::

    NGC 4214                      a name (looked up in NED, cached)
    NGC4214  12:15:39.2 +36:19:37 name + sexagesimal
    myfield  183.913 36.327       name + degrees
    12 15 39.2 +36 19 37          coordinates only
    NGC4214 12 15 39.20 +36 19 37.0 2000 rotdest=60 rotmode=pa   (a Keck starlist line)
"""
from __future__ import annotations

import re

from .coords import parse_coord

PALETTE = ["#5b8bd0", "#6fae8b", "#9b8ccf", "#c98b5e", "#d06b8b", "#4fb0c6", "#c9b25e", "#8aa1b4",
           "#b07fc4", "#7fbf6a", "#e08a6b", "#6b8fe0"]


def _try_coord(text):
    try:
        c = parse_coord(text)
        return float(c.ra.deg), float(c.dec.deg)
    except Exception:
        return None


def parse_targets(text: str, resolve=True) -> tuple[list[dict], list[str]]:
    targets, issues = [], []
    for k, raw in enumerate(str(text or "").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        tok = [t for t in line.replace(",", " ").split() if "=" not in t]
        if tok and tok[-1] in ("2000", "2000.0", "J2000"):
            tok = tok[:-1]
        name, pos = None, None
        if len(tok) > 1 and not re.match(r"^[-+]?\d", tok[0]):
            pos = _try_coord(" ".join(tok[1:]))
            name = tok[0] if pos else None
        if pos is None:
            pos = _try_coord(" ".join(tok))
            if pos:
                name = f"target {len(targets) + 1}"
        if pos is None and resolve:
            from ..resolvers.ned import resolve as ned
            q = " ".join(tok)
            try:
                r = ned(q)
                if r.ra is not None:
                    pos, name = (r.ra, r.dec), q
                else:
                    issues.append(f"line {k}: could not find “{q}” in NED" + (f" ({'; '.join(r.warnings)})" if r.warnings else ""))
            except Exception as e:
                issues.append(f"line {k}: could not look up “{q}” ({e})")
        elif pos is None:
            issues.append(f"line {k}: no coordinates in “{line}”")
        if pos:
            targets.append(dict(name=name, ra=pos[0], dec=pos[1], color=PALETTE[len(targets) % len(PALETTE)]))
    return targets, issues
