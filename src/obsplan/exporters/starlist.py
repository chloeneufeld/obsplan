"""Keck-format starlists, written and validated against the documented rules.

Rules (https://www2.keck.hawaii.edu/observing/starlist.html):
  * name in columns 1-16, at most 15 characters;
  * RA ``HH MM SS.SS`` starting at column 17; Dec ``(-)DD MM SS.S`` with
    ``-00`` for declinations between 0 and -1; epoch token (2000 / APP);
  * keywords ``key=value`` with no spaces around ``=``; any order;
  * ``rotmode=pa rotdest=<deg>`` sets the sky PA; ``raoffset``/``decoffset``
    (arcsec, + = east / north) are passive: they pre-fill the OA's offset GUI;
  * ``pmra`` in seconds of time per year, ``pmdec`` in arcsec per year;
  * fields separated by spaces (no tabs); ``#`` starts a comment.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..astronomy.coords import format_ra, format_dec
from ..catalog.io import parse_starlist

MAX_NAME = 15

# Output styles.  "keck" follows the documented pattern literally:
#   name(cols 1-16)  HH MM SS.SS  +DD MM SS.S  2000  rotdest=… rotmode=pa
# "precise" keeps 4 decimals (0.0015" in Dec, ~0.02" in RA) and no '+' sign,
# as some observers' tools write; both are valid (Keck allows any number of decimals).
STYLES = {
    "keck": dict(ra_precision=2, dec_precision=1, plus_sign=True),
    "precise": dict(ra_precision=4, dec_precision=4, plus_sign=False),
}


def ascii_only(text: str) -> str:
    """Keck's software expects plain ASCII: transliterate (é->e, —->-) and drop the rest."""
    text = str(text).replace("\u2014", "-").replace("\u2013", "-").replace("\u2032", "'").replace("\u2033", '"').replace("\u00b0", " deg")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


@dataclass
class StarlistEntry:
    name: str
    ra: float
    dec: float
    epoch: str = "2000"
    pa: float | None = None
    rotmode: str = "pa"
    raoffset: float | None = None
    decoffset: float | None = None
    vmag: float | None = None
    pmra_s_per_yr: float | None = None
    pmdec_arcsec_per_yr: float | None = None
    comment: str = ""
    extra: dict = field(default_factory=dict)


def safe_name(name: str, used: set | None = None) -> tuple[str, list[str]]:
    """Make a Keck-legal, unique name (<= 15 chars, no spaces/'#')."""
    notes = []
    n = re.sub(r"\s+", "_", ascii_only(name).strip()).replace("#", "")
    if len(n) > MAX_NAME:
        notes.append(f"name {n!r} shortened to 15 characters")
        n = n[:MAX_NAME]
    if used is not None:
        base, k = n, 1
        while n.lower() in used:
            suf = str(k)
            n = base[: MAX_NAME - len(suf)] + suf
            k += 1
        if n != base:
            notes.append(f"renamed {base!r} -> {n!r} to keep names unique")
        used.add(n.lower())
    return n, notes


def format_line(e: StarlistEntry, ra_precision: int = 4, dec_precision: int = 4, plus_sign: bool = False) -> str:
    name = e.name[:MAX_NAME].ljust(16)
    parts = [name + format_ra(e.ra, ra_precision), " " + format_dec(e.dec, dec_precision, plus_sign), str(e.epoch)]
    if e.pa is not None:
        parts.append(f"rotdest={e.pa % 360:.2f} rotmode={e.rotmode}")
    if e.raoffset is not None:
        parts.append(f"raoffset={e.raoffset:.2f}")
    if e.decoffset is not None:
        parts.append(f"decoffset={e.decoffset:.2f}")
    if e.vmag is not None:
        parts.append(f"vmag={e.vmag:.2f}")
    if e.pmra_s_per_yr:
        parts.append(f"pmra={e.pmra_s_per_yr:.4f}")
    if e.pmdec_arcsec_per_yr:
        parts.append(f"pmdec={e.pmdec_arcsec_per_yr:.4f}")
    for k, v in e.extra.items():
        parts.append(f"{k}={v}")
    line = " ".join(parts)
    if e.comment:
        line += "  # " + ascii_only(e.comment.replace("\n", " "))
    return line


def write_starlist(entries, header: str | None = None, path=None, style: str = "keck", comments: bool = True,
                   **fmt) -> tuple[str, list[str]]:
    """Format entries (StarlistEntry or dicts) as a Keck starlist; returns (text, notes).

    ``style``: "keck" (documented pattern, default) or "precise" (4 decimals);
    explicit ``ra_precision``/``dec_precision``/``plus_sign`` override it.
    ``comments=False`` drops the header and inline comments.
    """
    fmt = {**STYLES.get(style, STYLES["keck"]), **fmt}
    used, notes, lines = set(), [], []
    if header and comments:
        lines += ["# " + ascii_only(h) for h in header.splitlines()]
    for e in entries:
        if isinstance(e, dict):
            e = StarlistEntry(**{k: v for k, v in e.items() if k in StarlistEntry.__dataclass_fields__})
        if e.name.startswith("#"):
            lines.append(e.name)  # section comment passthrough
            continue
        n, nn = safe_name(e.name, used)
        notes += nn
        e.name = n
        if not comments:
            e.comment = ""
        lines.append(format_line(e, **fmt))
    text = "\n".join(lines) + "\n"
    problems = validate_starlist(text)
    notes += [f"line {p['line']}: {p['message']}" for p in problems]
    if path:
        with open(path, "w") as f:
            f.write(text)
    return text, notes


def validate_starlist(text: str) -> list[dict]:
    """Check a starlist against the Keck formatting rules."""
    problems = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        body = line.split("#", 1)[0]
        if "\t" in body[16:]:
            problems.append(dict(line=i, message="tab used as a field separator"))
        if len(body) < 17 or body[15] not in " \t":
            problems.append(dict(line=i, message="name longer than 15 characters (column 16 must be blank)"))
        if not re.match(r"\d{2} \d{2} \d{2}", body[16:24]):
            problems.append(dict(line=i, message="RA must start in column 17 as 'HH MM SS'"))
        if re.search(r"\s=|=\s", body):
            problems.append(dict(line=i, message="spaces around '=' in a keyword"))
        if any(ord(ch) > 127 for ch in line):
            problems.append(dict(line=i, message="non-ASCII character"))
    entries, issues = parse_starlist(text)
    problems += [dict(line=x["line"], message=x["message"]) for x in issues]
    return problems
