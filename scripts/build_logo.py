"""Regenerate the logo and favicons from docs/logo/obsplan.aseprite.

    python scripts/build_logo.py

Reads the 64x64 indexed-colour sprite (two colours: reticle/field and galaxy), recolours it to the app's palette
and writes docs/logo/{logo.svg,logo-512.png} and src/obsplan/web/static/img/{logo.svg,favicon.svg,favicon.ico,
apple-touch-icon.png,icon-192.png}.  The header logo in base.html uses the same paths, coloured by the theme.
"""
import json, shutil, struct, sys, zlib
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs" / "logo" / "obsplan.aseprite"
OUT_STATIC = ROOT / "src" / "obsplan" / "web" / "static" / "img"
OUT_DOCS = ROOT / "docs" / "logo"
PALETTE = {"a": "#6b9be0", "b": "#e8c26a", "bg": "#17181b"}     # accent blue, gold, panel


def read_sprite(path):
    b = path.read_bytes()
    _, _, frames, w, h, depth = struct.unpack_from("<IHHHHH", b, 0)
    transparent = b[28]
    off, palette, cels = 128, {}, []
    for _ in range(frames):
        fsize, _, oldchunks, _ = struct.unpack_from("<IHHH", b, off)
        nchunks = struct.unpack_from("<I", b, off + 12)[0] or oldchunks
        p = off + 16
        for _ in range(nchunks):
            csize, ctype = struct.unpack_from("<IH", b, p)
            data = b[p + 6:p + csize]
            if ctype == 0x2019:
                _, first, last = struct.unpack_from("<III", data, 0)
                q = 20
                for i in range(first, last + 1):
                    flags, r, g, bb, a = struct.unpack_from("<HBBBB", data, q); q += 6
                    if flags & 1:
                        q += 2 + struct.unpack_from("<H", data, q)[0]
                    palette[i] = (r, g, bb, a)
            elif ctype == 0x0004 and not palette:
                npk = struct.unpack_from("<H", data, 0)[0]; q = 2; idx = 0
                for _ in range(npk):
                    idx += data[q]; cnt = data[q + 1] or 256; q += 2
                    for _ in range(cnt):
                        palette[idx] = (data[q], data[q + 1], data[q + 2], 255); q += 3; idx += 1
            elif ctype == 0x2005:
                _, x, y, _, ct = struct.unpack_from("<HhhBH", data, 0)
                if ct in (0, 2):
                    cw, ch = struct.unpack_from("<HH", data, 16)
                    px = data[20:] if ct == 0 else zlib.decompress(data[20:])
                    cels.append((x, y, cw, ch, px))
            p += csize
        off += fsize
    if depth != 8:
        raise SystemExit("expected an indexed-colour sprite")
    img = [[None] * w for _ in range(h)]
    for x, y, cw, ch, px in cels:
        for j in range(ch):
            for i in range(cw):
                v = px[j * cw + i]
                if v != transparent and 0 <= y + j < h and 0 <= x + i < w:
                    img[y + j][x + i] = palette.get(v)
    return w, h, img


def main():
    w, h, img = read_sprite(SRC)
    counts = {}
    for row in img:
        for c in row:
            if c:
                counts[c] = counts.get(c, 0) + 1
    order = sorted(counts, key=lambda c: -counts[c])           # most-used colour = reticle/field, next = galaxy
    role = {c: ("a" if i == 0 else "b") for i, c in enumerate(order)}
    grid = [[role.get(c) if c else None for c in row] for row in img]

    def path(r):
        out = []
        for y, row in enumerate(grid):
            x = 0
            while x < w:
                if row[x] == r:
                    n = 1
                    while x + n < w and row[x + n] == r:
                        n += 1
                    out.append(f"M{x} {y}h{n}v1h-{n}z"); x += n
                else:
                    x += 1
        return "".join(out)

    A, B = path("a"), path("b")
    def svg(bg, extra=""):
        s = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}"{extra}>'
        if bg:
            s += f'<rect width="{w}" height="{h}" rx="{w // 5}" fill="{PALETTE["bg"]}"/>'
        return s + f'<path fill="{PALETTE["a"]}" d="{A}"/><path fill="{PALETTE["b"]}" d="{B}"/></svg>\n'

    OUT_STATIC.mkdir(parents=True, exist_ok=True)
    (OUT_STATIC / "logo.svg").write_text(svg(False, ' shape-rendering="crispEdges"'))
    (OUT_STATIC / "favicon.svg").write_text(svg(True))
    (OUT_DOCS / "logo.svg").write_text(svg(False, ' shape-rendering="crispEdges"'))
    rgb = lambda hx: tuple(int(hx[i:i + 2], 16) for i in (1, 3, 5)) + (255,)

    def raster(scale, bg):
        im = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        if bg:
            dr.rounded_rectangle([0, 0, w * scale - 1, h * scale - 1], radius=w // 5 * scale, fill=rgb(PALETTE["bg"]))
        for y in range(h):
            for x in range(w):
                if grid[y][x]:
                    dr.rectangle([x * scale, y * scale, (x + 1) * scale - 1, (y + 1) * scale - 1], fill=rgb(PALETTE[grid[y][x]]))
        return im

    raster(8, False).save(OUT_DOCS / "logo-512.png")
    big = raster(16, True)
    big.resize((180, 180), Image.LANCZOS).save(OUT_STATIC / "apple-touch-icon.png")
    big.resize((192, 192), Image.LANCZOS).save(OUT_STATIC / "icon-192.png")
    big.resize((256, 256), Image.LANCZOS).save(OUT_STATIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    # keep the header logo in base.html in step with the sprite
    base = ROOT / "src" / "obsplan" / "web" / "templates" / "base.html"
    t = base.read_text()
    import re
    t = re.sub(r'(<path class="lg-a" d=")[^"]*(")', lambda m: m.group(1) + A + m.group(2), t)
    t = re.sub(r'(<path class="lg-b" d=")[^"]*(")', lambda m: m.group(1) + B + m.group(2), t)
    base.write_text(t)
    print("logo files written")


if __name__ == "__main__":
    main()
