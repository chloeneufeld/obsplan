"""obsplan — observing planner for Keck/KCWI (and other instruments later).

Three ways in:

* **Notebook / script** — pure functions plus the ``Project`` API::

      import obsplan as op
      vis = op.compute_visibility([dict(name="NGC4214", ra=183.9133, dec=36.3269)], "2027-03-09")
      vis.plot()
      kcwi = op.get_instrument("kcwi")
      fp = kcwi.footprint(183.9133, 36.3269, pa=60, config=dict(slicer="medium"))

* **Command line** — ``obsplan --help`` (visibility, standards, starlists, charts).
* **Web app** — ``obsplan serve`` opens the planning workspace in your browser.
"""
__version__ = "0.10.0"

from .astronomy.coords import parse_coord, format_ra, format_dec, offset_arcsec, apply_offset
from .astronomy.visibility import Constraints, compute_visibility, night_times, check_interval
from .astronomy.footprints import Footprint
from .instruments import get_instrument
from .instruments.kcwi import KCWI, KCWIConfig
from .observatories import get_site
from .project import Project

__all__ = ["__version__", "parse_coord", "format_ra", "format_dec", "offset_arcsec", "apply_offset",
           "Constraints", "compute_visibility", "night_times", "check_interval", "Footprint",
           "get_instrument", "KCWI", "KCWIConfig", "get_site", "Project"]
