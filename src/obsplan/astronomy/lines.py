"""Spectral lines and redshift helpers.

Rest wavelengths are stored in **air** (Angstrom, NIST-style values) for
lines above 2000 A, and vacuum below.  ``Line.rest(convention)`` returns
either; conversion uses the IAU standard (Morton 2000) formula.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

C_KMS = 299792.458


def vac_to_air(w_vac):
    w = np.asarray(w_vac, float)
    s2 = (1e4 / w) ** 2
    n = 1 + 0.0000834254 + 0.02406147 / (130 - s2) + 0.00015998 / (38.9 - s2)
    return np.where(w > 2000, w / n, w)


def air_to_vac(w_air):
    w_air = np.asarray(w_air, float)
    w = w_air.copy()
    for _ in range(4):  # fixed-point iteration converges to < 1e-6 A
        w = w + (w_air - vac_to_air(w))
    return np.where(w_air > 2000, w, w_air)


@dataclass(frozen=True)
class Line:
    key: str
    label: str
    wave: float           # air if > 2000 A, else vacuum
    kind: str = "emission"

    def rest(self, convention: str = "air") -> float:
        """Rest wavelength in 'air' or 'vacuum' (UV lines are always vacuum)."""
        if convention == "vacuum" and self.wave > 2000:
            return float(air_to_vac(self.wave))
        return float(self.wave)


_LINES = [
    ("Lya", "Lyα", 1215.67), ("CIV1549", "C IV", 1549.06), ("HeII1640", "He II", 1640.42),
    ("CIII1909", "C III]", 1908.73), ("MgII2800", "Mg II", 2798.75),
    ("OII3726", "[O II] 3726", 3726.03), ("OII3729", "[O II] 3729", 3728.82),
    ("NeIII3869", "[Ne III]", 3868.76), ("H8", "H8", 3889.05),
    ("CaK", "Ca K", 3933.66, "absorption"), ("CaH", "Ca H", 3968.47, "absorption"),
    ("Heps", "Hε", 3970.07), ("Hdelta", "Hδ", 4101.74), ("Hgamma", "Hγ", 4340.47),
    ("OIII4363", "[O III] 4363", 4363.21), ("HeII4686", "He II 4686", 4685.71),
    ("Hbeta", "Hβ", 4861.33), ("OIII4959", "[O III] 4959", 4958.91),
    ("OIII5007", "[O III] 5007", 5006.84),
    ("Mgb", "Mg b", 5172.68, "absorption"), ("HeI5876", "He I 5876", 5875.62),
    ("NaD", "Na D", 5892.94, "absorption"), ("OI6300", "[O I] 6300", 6300.30),
    ("OI6364", "[O I] 6364", 6363.78), ("NII6548", "[N II] 6548", 6548.05),
    ("Halpha", "Hα", 6562.80), ("NII6583", "[N II] 6583", 6583.45),
    ("HeI6678", "He I 6678", 6678.15), ("SII6716", "[S II] 6716", 6716.44),
    ("SII6731", "[S II] 6731", 6730.82), ("ArIII7136", "[Ar III]", 7135.79),
    ("OII7320", "[O II] 7320", 7319.99), ("OII7330", "[O II] 7330", 7330.73),
    ("CaT8498", "Ca T 8498", 8498.02, "absorption"), ("CaT8542", "Ca T 8542", 8542.09, "absorption"),
    ("CaT8662", "Ca T 8662", 8662.14, "absorption"), ("SIII9069", "[S III] 9069", 9068.6),
    ("SIII9531", "[S III] 9531", 9530.6),
]
LINES: dict[str, Line] = {t[0]: Line(*t) for t in _LINES}
DEFAULT_LINES = ["OII3729", "Hbeta", "OIII5007", "Halpha", "NII6583", "SII6716", "SII6731"]


def z_from_velocity(v_kms: float) -> float:
    """Redshift for a recession velocity cz (the usual catalog convention)."""
    return float(v_kms) / C_KMS


def velocity_from_z(z: float) -> float:
    return float(z) * C_KMS


def observed_wavelength(rest: float, z: float) -> float:
    return float(rest) * (1.0 + float(z))


def velocity_resolution(resolving_power: float) -> float:
    """FWHM velocity resolution c/R (km/s)."""
    return C_KMS / float(resolving_power)


def observed_range(rest: float, z: float, dv_kms: float = 0.0) -> tuple[float, float]:
    """Observed wavelength span for a line at z with +/- dv (km/s) of kinematics."""
    w = observed_wavelength(rest, z)
    return w * (1 - dv_kms / C_KMS), w * (1 + dv_kms / C_KMS)
