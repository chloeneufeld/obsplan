"""Pure astronomy functions (no database, no web): usable from notebooks."""
from .coords import (parse_coord, format_ra, format_dec, offset_arcsec, apply_offset,
                     separation_arcsec, position_angle_deg)
from .footprints import Footprint, rectangle_on_sky, tangent_to_sky, sky_to_tangent
from .lines import LINES, Line, observed_wavelength, z_from_velocity, velocity_from_z
from .visibility import (Constraints, NightTimes, VisibilityResult, night_times,
                         compute_visibility, check_interval)

__all__ = [
    "parse_coord", "format_ra", "format_dec", "offset_arcsec", "apply_offset",
    "separation_arcsec", "position_angle_deg", "Footprint", "rectangle_on_sky",
    "tangent_to_sky", "sky_to_tangent", "LINES", "Line", "observed_wavelength",
    "z_from_velocity", "velocity_from_z", "Constraints", "NightTimes",
    "VisibilityResult", "night_times", "compute_visibility", "check_interval",
]
