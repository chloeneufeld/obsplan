"""Download the KCWI DRP's standard-star plots (kcwidrp/data/stds/<name>.png) into the package.

Each plot shows a reference spectrum's flux against wavelength with the reference samples marked;
obsplan shows them as a quick look next to its own sampling check.  Re-run when the DRP adds stars:

    python scripts/fetch_kcwi_std_plots.py            # uses the star list in standards.json
"""
import json
import sys
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/Keck-DataReductionPipelines/KCWI_DRP/{ref}/kcwidrp/data/stds/{name}.png"
ROOT = Path(__file__).resolve().parents[1] / "src" / "obsplan" / "instruments" / "kcwi" / "data"


def main(ref="master"):
    stars = json.loads((ROOT / "standards.json").read_text())["stars"]
    out = ROOT / "stds_png"
    out.mkdir(exist_ok=True)
    got, missing = 0, []
    for s in stars:
        url = BASE.format(ref=ref, name=s["name"])
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = r.read()
            if data[:8] != b"\x89PNG\r\n\x1a\n":
                raise ValueError("not a PNG")
            (out / f"{s['name']}.png").write_bytes(data)
            got += 1
        except Exception as e:
            missing.append(f"{s['name']} ({e})")
    calibrate(out)
    (out / "SOURCE.txt").write_text(f"KCWI_DRP kcwidrp/data/stds/*.png, ref {ref}\n{BASE.format(ref=ref, name='<name>')}\n")
    print(f"{got} plots saved to {out}" + (f"; missing: {', '.join(missing)}" if missing else ""))


def calibrate(folder: Path):
    """Measure each plot's wavelength axis (tick marks at 4000 and 11000 A) so bands can be overlaid exactly."""
    import numpy as np
    from PIL import Image
    cal = {}
    for f in sorted(folder.glob("*.png")):
        a = np.asarray(Image.open(f).convert("L")).astype(int)
        H, W = a.shape
        dark = a < 60
        cols = [x for x in range(W) if dark[int(H * .2):int(H * .83), x].mean() > 0.95]
        rows = [y for y in range(H) if dark[y, int(W * .25):int(W * .78)].mean() > 0.95]
        if len(cols) < 2 or len(rows) < 2:
            continue
        yb = max(rows)
        ticks = [x for x in range(W) if dark[yb + 2:yb + 5, x].all()]
        if len(ticks) != 8:        # 4000, 5000, ... 11000
            continue
        cal[f.stem] = dict(w=W, h=H, x4000=ticks[0], x11000=ticks[-1], left=min(cols), right=max(cols), top=min(rows), bottom=yb)
    (folder / "axes.json").write_text(json.dumps(cal, indent=0))
    return cal


if __name__ == "__main__":
    main(*sys.argv[1:])
