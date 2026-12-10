"""DS9 region files for footprints (fk5 polygons, degrees)."""
from __future__ import annotations


def footprints_to_ds9(footprints, targets=None, color="cyan", slices: bool = False) -> str:
    lines = ["# Region file format: DS9 version 4.1", "# written by obsplan",
             f'global color={color} dashlist=8 3 width=1 font="helvetica 10 normal roman" select=1',
             "fk5"]
    for t in targets or []:
        lines.append(f'point({t["ra"]:.7f},{t["dec"]:.7f}) # point=cross text={{{t["name"]}}}')
    for fp in footprints:
        ra, dec = fp.corners
        pts = ",".join(f"{a:.7f},{d:.7f}" for a, d in zip(ra, dec))
        lbl = fp.label or ""
        role = fp.meta.get("role", "")
        col = " color=yellow dash=1" if role == "sky" else ""
        lines.append(f"polygon({pts}) # text={{{lbl} PA={fp.meta.get('rotdest', fp.pa):.1f}}}{col}")
        if slices:
            for r, d in fp.slices():
                pts = ",".join(f"{a:.7f},{b:.7f}" for a, b in zip(r, d))
                lines.append(f"polygon({pts}) # color=white width=1")
    return "\n".join(lines) + "\n"
