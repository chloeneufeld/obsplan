// node tests/js_math_check.js '<json input>' -> prints JSON results (used by tests/test_js_math.py)
global.window = {}; global.document = { querySelectorAll: () => [], addEventListener: () => {} }; global.localStorage = { getItem: () => null, setItem: () => {} };
require("../src/obsplan/web/static/js/app.js");
const OP = window.OP, inp = JSON.parse(process.argv[2]);
const out = { pix: inp.points.map(([r, d]) => OP.tan.world2pix(inp.wcs, r, d)),
              world: inp.pixels.map(([x, y]) => OP.tan.pix2world(inp.wcs, x, y)),
              rect: OP.rect(inp.rect.ra, inp.rect.dec, inp.rect.length, inp.rect.width, inp.rect.pa),
              lst: (inp.lst || []).map((iso) => OP.lst(new Date(iso), inp.lon)),
              times: (inp.times || []).map(([iso, zone]) => OP.t(iso, { zone, label: true })),
              msg: inp.msg ? OP.msg(inp.msg) : null };
console.log(JSON.stringify(out));
