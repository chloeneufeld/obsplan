"""Read DS9 region files as IFU pointings.

Understood shapes, in a sky system (``fk5``, ``icrs`` or ``j2000``; a file with no system line is read as fk5 with
a warning):

* ``box(ra, dec, width, height, angle)`` -- a pointing at the center.  DS9 turns a box counter-clockwise, which on
  a north-up, east-left image is from north toward east, so the *height* axis points at position angle ``angle``
  and the width axis at ``angle + 90``.
* ``polygon`` with four corners -- the footprint outline (what obsplan itself exports).
* ``circle`` and ``point`` -- a center only; the position angle is left at 0.

The position angle is the direction of the slice axis (the side that is one slice long).  A rectangle looks the
same turned by 180 degrees, so the angle is given in 0-180 unless the label carries ``PA=<deg>``, as obsplan's own
export does; then the half-turn nearer to that value is taken.
"""
from __future__ import annotations

import math
import re

SKY_SYSTEMS = {"fk5", "icrs", "j2000"}
OTHER_SYSTEMS = {"image", "physical", "galactic", "ecliptic", "fk4", "b1950", "detector", "amplifier", "wcs", "linear"}
_SHAPE = re.compile(r"^\s*([+-]?)\s*(box|polygon|circle|point|ellipse|annulus|line|vector|text|ruler|compass|projection)\s*\(([^)]*)\)", re.I)
_TOL = 0.08                    # how close a side must be to the slice length to be taken as the slice axis (fraction)


def _angle(tok: str, is_ra: bool) -> float:
    """A coordinate as degrees: ``12:15:39.2`` / ``12h15m39.2s`` (hours for RA), ``+36:19:37``, or plain degrees."""
    t = tok.strip().lower()
    hms = "h" in t
    if ":" in t or hms or ("m" in t and "s" in t):
        parts = [p for p in re.split(r"[:hdms\s]+", t) if p != ""]
        sign = -1.0 if parts[0].startswith("-") else 1.0
        v = sum(abs(float(p)) / 60 ** i for i, p in enumerate(parts[:3]))
        return sign * v * (15.0 if is_ra and ("h" in t or ":" in t) else 1.0)
    return float(t.rstrip("d"))


def _size(tok: str) -> float:
    """A length as arcsec: ``20.4"``, ``0.34'``, ``0.0057d`` or plain degrees."""
    t = tok.strip()
    if t.endswith('"'):
        return float(t[:-1])
    if t.endswith("'"):
        return float(t[:-1]) * 60
    return float(t.rstrip("d")) * 3600


def _props(comment: str) -> dict:
    out = {}
    m = re.search(r'text\s*=\s*(?:\{([^}]*)\}|"([^"]*)"|\'([^\']*)\')', comment)
    if m:
        out["text"] = next(g for g in m.groups() if g is not None).strip()
    for k in ("color", "dash", "point"):
        m = re.search(rf"\b{k}\s*=\s*(\S+)", comment)
        if m:
            out[k] = m.group(1).lower()
    return out


def _pa_of(dx: float, dy: float) -> float:
    """Direction of an (east, north) vector as a position angle in 0-180."""
    return math.degrees(math.atan2(dx, dy)) % 180.0


def _closest_slicer(across: float, slicers: dict) -> str | None:
    best = min(slicers.items(), key=lambda kv: abs(kv[1]["across_arcsec"] - across), default=None)
    return best[0] if best and abs(best[1]["across_arcsec"] - across) <= 0.15 * best[1]["across_arcsec"] else None


def parse_ds9_regions(text: str, slice_length_arcsec: float, slicers: dict | None = None) -> dict:
    """``{"items": [...], "warnings": [...]}``.  Each item: ``shape``, ``ra``, ``dec`` (degrees), ``pa``,
    ``label``, ``role`` ("science" or "sky", a guess the user can change), ``along_arcsec``/``across_arcsec`` (the
    region's own size, when it has one), ``slicer`` (the slicer that size matches, if any) and ``note``."""
    L, slicers = float(slice_length_arcsec), slicers or {}
    items, warnings, system, declared, skipped = [], [], "fk5", False, {}
    for n, raw in enumerate(text.replace("\r", "\n").split("\n"), 1):
        body, _, comment = raw.partition("#")                    # "fk5; box(...) # text={...}": properties follow the last shape
        stmts = [x for x in body.split(";") if x.strip()]
        for k, stmt in enumerate(stmts):
            line = stmt.strip() + (" #" + comment if comment and k == len(stmts) - 1 else "")
            if not line or line.startswith("#") or line.lower().startswith("global"):
                continue
            word = line.split("(")[0].split("#")[0].strip().lower()
            if word in SKY_SYSTEMS or word in OTHER_SYSTEMS:
                system, declared = word, True
                continue
            m = _SHAPE.match(line)
            if not m:
                continue
            excluded, shape, args = m.group(1) == "-", m.group(2).lower(), [a for a in re.split(r"[,\s]+", m.group(3).strip()) if a]
            props = _props(line[m.end():])
            if excluded or shape not in ("box", "polygon", "circle", "point"):
                skipped[shape] = skipped.get(shape, 0) + 1
                continue
            if system not in SKY_SYSTEMS:
                raise ValueError(f"line {n}: the regions are in “{system}” coordinates. Save them from DS9 in fk5 (WCS) coordinates.")
            try:
                it = _item(shape, args, props, L, slicers)
            except (ValueError, IndexError) as e:
                warnings.append(f"line {n}: could not read this {shape} ({e})")
                continue
            if it:
                items.append(it)
    if items and not declared:
        warnings.append("The file names no coordinate system; read as fk5.")
    if skipped:
        warnings.append("Skipped " + ", ".join(f"{k} × {v}" for k, v in skipped.items()) + " (not a box, 4-corner polygon, circle or point).")
    return dict(items=items, warnings=warnings)


def _item(shape, args, props, L, slicers) -> dict | None:
    label = props.get("text", "")
    pa_label = re.search(r"\bPA\s*=\s*([-+]?\d+(?:\.\d+)?)", label)
    name = re.sub(r"\s*\bPA\s*=\s*[-+]?\d+(?:\.\d+)?", "", label).strip()
    sky = "sky" in name.lower() or (props.get("color") == "yellow" and props.get("dash") == "1")
    it = dict(shape=shape, label=name, role="sky" if sky else "science", pa=0.0, along_arcsec=None, across_arcsec=None,
              slicer=None, note="")
    if shape in ("circle", "point"):
        it.update(ra=_angle(args[0], True) % 360.0, dec=_angle(args[1], False), note="no angle in the file: PA 0")
        return it
    if shape == "box":
        ra, dec = _angle(args[0], True) % 360.0, _angle(args[1], False)
        w, h = _size(args[2]), _size(args[3])
        ang = float(args[4]) if len(args) > 4 else 0.0
        sides = [(h, ang % 180.0), (w, (ang + 90.0) % 180.0)]                 # (length, direction as a position angle)
    else:
        if len(args) != 8:
            raise ValueError("a polygon needs exactly four corners")
        pts = [(_angle(args[i], True), _angle(args[i + 1], False)) for i in range(0, 8, 2)]
        dec = sum(p[1] for p in pts) / 4
        ra0 = pts[0][0]
        dra = [((p[0] - ra0 + 180.0) % 360.0) - 180.0 for p in pts]            # safe across RA = 0
        ra = (ra0 + sum(dra) / 4) % 360.0
        xy = [((d - sum(dra) / 4) * math.cos(math.radians(dec)) * 3600.0, (p[1] - dec) * 3600.0) for d, p in zip(dra, pts)]
        e1 = (xy[1][0] - xy[0][0], xy[1][1] - xy[0][1])
        e2 = (xy[2][0] - xy[1][0], xy[2][1] - xy[1][1])
        sides = [(math.hypot(*e1), _pa_of(*e1)), (math.hypot(*e2), _pa_of(*e2))]
        if abs(e1[0] * e2[0] + e1[1] * e2[1]) > 0.05 * sides[0][0] * sides[1][0]:
            it["note"] = "not a rectangle"
    # the slice axis is the side one slice long; if neither is, take the longer side and say so
    match = [s for s in sides if abs(s[0] - L) <= _TOL * L]
    if len(match) == 1:
        along = match[0]
    elif len(match) == 2:                         # a square of the slice length: keep the file's own angle
        along = sides[0]
    else:
        along = max(sides, key=lambda s: s[0])
        it["note"] = (it["note"] + "; " if it["note"] else "") + f"no side is {L:g}″ long: the angle follows the longer side"
    across = sides[1] if along is sides[0] else sides[0]
    it.update(ra=ra, dec=dec, pa=round(along[1], 2), along_arcsec=round(along[0], 2), across_arcsec=round(across[0], 2),
              slicer=_closest_slicer(across[0], slicers) if not it["note"] else None)
    if pa_label:                                  # the label settles which of the two half-turns was meant
        want = float(pa_label.group(1)) % 360.0
        if abs(((want - it["pa"] + 180.0) % 360.0) - 180.0) > 90.0:
            it["pa"] = round((it["pa"] + 180.0) % 360.0, 2)
    return it
