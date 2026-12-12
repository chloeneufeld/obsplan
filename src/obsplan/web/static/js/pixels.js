/* Pictures of your own FITS images, made in the browser.
   The server sends the pixel values once (32-bit floats on the grid of the view); scale, levels and colors are
   applied here, so changing them never goes back to the server.  The picture is an uncompressed BMP: it needs no
   encoding, and its rows run bottom-up like FITS, so the values are written straight through. */
(function () {
  const N = 1024;
  // color tables as a few stops, interpolated
  const MAPS = {
    gray: [[0, 0, 0], [255, 255, 255]],
    inverted: [[255, 255, 255], [0, 0, 0]],
    heat: [[0, 0, 0], [128, 0, 0], [255, 96, 0], [255, 220, 80], [255, 255, 255]],
    viridis: [[68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37]],
    magma: [[0, 0, 4], [81, 18, 124], [183, 55, 121], [252, 137, 97], [252, 253, 191]],
  };
  const SCALES = {
    linear: (x) => x,
    sqrt: (x) => Math.sqrt(x),
    asinh: (x) => Math.asinh(10 * x) / Math.asinh(10),
    log: (x) => Math.log10(1 + 999 * x) / 3,
  };
  const luts = {};
  function lut(scale, cmap) {
    const key = scale + "|" + cmap; if (luts[key]) return luts[key];
    const f = SCALES[scale] || SCALES.asinh, stops = MAPS[cmap] || MAPS.gray, out = new Uint32Array(N);
    for (let i = 0; i < N; i++) {
      const t = Math.min(Math.max(f(i / (N - 1)), 0), 1) * (stops.length - 1), k = Math.min(Math.floor(t), stops.length - 2), u = t - k;
      const c = [0, 1, 2].map((j) => Math.round(stops[k][j] + (stops[k + 1][j] - stops[k][j]) * u));
      out[i] = (0xff000000 | (c[0] << 16) | (c[1] << 8) | c[2]) >>> 0;       // BMP pixel: B, G, R, opaque
    }
    return (luts[key] = out);
  }
  // a sorted sample of the finite values (for percentile levels), at most ~200 000 of them
  function sample(data) {
    const step = Math.max(1, Math.floor(data.length / 200000)), out = new Float32Array(Math.ceil(data.length / step));
    let n = 0;
    for (let i = 0; i < data.length; i += step) { const v = data[i]; if (v === v && v !== Infinity && v !== -Infinity) out[n++] = v; }
    return out.subarray(0, n).sort();
  }
  function percentile(sorted, p) {
    if (!sorted.length) return 0;
    const x = (Math.min(Math.max(p, 0), 100) / 100) * (sorted.length - 1), i = Math.floor(x), j = Math.min(i + 1, sorted.length - 1);
    return sorted[i] + (sorted[j] - sorted[i]) * (x - i);
  }
  // data: Float32Array of ny rows of nx values, first row at the bottom.  stride > 1 makes a smaller, quicker picture.
  function bmp(data, nx, ny, lo, hi, table, stride, blank) {
    const s = Math.max(1, stride | 0), w = Math.ceil(nx / s), h = Math.ceil(ny / s), HEAD = 64;
    const buf = new ArrayBuffer(HEAD + w * h * 4), dv = new DataView(buf), px = new Uint32Array(buf, HEAD, w * h);
    dv.setUint16(0, 0x4d42, true); dv.setUint32(2, buf.byteLength, true); dv.setUint32(10, HEAD, true);
    dv.setUint32(14, 40, true); dv.setInt32(18, w, true); dv.setInt32(22, h, true); dv.setUint16(26, 1, true); dv.setUint16(28, 32, true);
    dv.setUint32(34, w * h * 4, true); dv.setInt32(38, 2835, true); dv.setInt32(42, 2835, true);
    const k = (N - 1) / Math.max(hi - lo, 1e-30), top = N - 1, bg = (0xff000000 | blank) >>> 0;
    let o = 0;
    for (let y = 0; y < ny; y += s) {
      let i = y * nx;
      for (let x = 0; x < nx; x += s, i += s) {
        const v = data[i];
        if (v !== v) { px[o++] = bg; continue; }
        const t = (v - lo) * k;
        px[o++] = table[t <= 0 ? 0 : t >= top ? top : t | 0];
      }
    }
    return new Blob([buf], { type: "image/bmp" });
  }
  OP.pix = { lut, sample, percentile, bmp, maps: Object.keys(MAPS), scales: Object.keys(SCALES) };
})();
