"""Regenerate the public demo data in src/obsplan/examples/demo (well-known galaxies, made-up pointings).

    python scripts/build_demo.py
"""
from pathlib import Path
from obsplan.exporters.starlist import write_starlist, StarlistEntry
import astropy.units as u
from astropy.coordinates import SkyCoord
D = Path(__file__).resolve().parents[1] / "src" / "obsplan" / "examples" / "demo"
cat = """id,ra,dec,vel,logmsun,dist
NGC4214,183.91333,36.32694,291,8.9,2.93
NGC4449,187.04625,44.09361,207,9.1,4.27
I_Zw_18,143.50833,55.24000,751,7.1,18.2
NGC3738,173.95125,54.52361,229,8.6,4.9
He2-10,129.06125,-26.40917,873,9.3,9.0
NGC5253,204.98292,-31.64000,407,9.2,3.56
NGC2366,112.22833,69.20528,80,8.5,3.2
UGC4483,129.24208,69.77667,156,7.0,3.2
NGC4861,194.75958,34.85917,847,8.6,10.0
UGC5340,149.50083,28.82500,503,7.5,0.0
NGC1569,67.70417,64.84778,-104,8.8,3.2
"""
(D / "targets.csv").write_text(cat)
T = {l.split(",")[0]: (float(l.split(",")[1]), float(l.split(",")[2])) for l in cat.strip().splitlines()[1:]}
def off(name, e, n):
    ra, dec = T[name]; c = SkyCoord(ra*u.deg, dec*u.deg)
    o = c.spherical_offsets_by(e*u.arcsec, n*u.arcsec); return o.ra.deg, o.dec.deg
def E(nm, tgt, e, n, pa, **kw):
    ra, dec = off(tgt, e, n); return StarlistEntry(nm, ra, dec, pa=pa, **kw)
def S(nm):
    from obsplan.instruments.kcwi.standards import get_standard
    s = get_standard(nm); return StarlistEntry(nm, s["ra_deg"], s["dec_deg"])
n1 = [S("feige34"), S("hz44"),
      E("He2-10_p0", "He2-10", 0, 0, 30), E("He2-10_p1", "He2-10", 10, 12, 30), E("He2-10_p2", "He2-10", -10, -12, 30),
      E("He2-10_sky", "He2-10", 120, 60, 30),
      E("IZw18_p0", "I_Zw_18", 0, 0, 45), E("IZw18_sky", "I_Zw_18", 90, -90, 45),
      E("NGC4214_p0", "NGC4214", -8, 6, 0), E("NGC4214_p1", "NGC4214", 8, -6, 0), E("NGC4214_p2", "NGC4214", 0, 20, 90),
      E("NGC4214_sky", "NGC4214", -150, 120, 0),
      E("NGC4449_p0", "NGC4449", 0, 0, 135), E("NGC4449_p1", "NGC4449", 15, 15, 135)]
n2 = [S("feige34"), S("feige66"),
      E("NGC4214_p0", "NGC4214", -30, -10, 60), E("NGC4214_p1", "NGC4214", 30, 10, 60),
      E("NGC4214_sky1", "NGC4214", 160, -100, 60), E("NGC4214_sky2", "NGC4214", 160, -100, 150),
      E("NGC3738_p0", "NGC3738", 0, 0, 20), E("NGC3738_of", "NGC3738", 0, 90, 20),
      E("NGC4861_on", "NGC4861", 0, 0, 40), E("NGC4861_of", "NGC4861", 60, 0, 40)]
n3 = [S("hz44"), S("bd33d2642"),
      E("NGC5253_C", "NGC5253", 0, 0, 0), E("NGC5253_OS_1", "NGC5253", 25, -18, 0, raoffset=-25.0, decoffset=18.0),
      E("NGC5253_OS_2", "NGC5253", -30, 22, 0, raoffset=30.0, decoffset=-22.0),
      E("NGC2366_p0", "NGC2366", 0, 0, 160), E("NGC2366_sky", "NGC2366", -100, 100, 160),
      E("UGC4483_p0", "UGC4483", 0, 0, 0), E("UGC5340_p0", "UGC5340", 0, 0, 110)]
for fn, ent in [("starlist_night1.txt", n1), ("starlist_night2.txt", n2), ("starlist_night3.txt", n3)]:
    text, notes = write_starlist(ent, header=None, style="precise", comments=False)
    (D / fn).write_text("\n".join(l for l in text.splitlines() if l.strip() and not l.startswith("#")) + "\n")
    print(fn, notes)
print((D / "starlist_night3.txt").read_text())
