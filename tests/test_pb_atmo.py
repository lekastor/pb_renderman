# -*- coding: utf-8 -*-
"""Tests of pb_atmo (pure Python, no Maya): python3 tests/test_pb_atmo.py"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pb_renderman"))
import pb_atmo as A   # noqa: E402


def test_koschmieder():
    # at the visibility distance a black object keeps 2 % of its contrast
    for v in (200.0, 1000.0, 20000.0):
        assert abs(A.contrast_lost(A.extinction(v), v) - 0.98) < 1e-9
        assert abs(A.visibility(A.extinction(v)) - v) < 1e-6


def test_density_units():
    # 10 km at real scale: 3.912e-4 /m = 3.912e-6 per cm
    d = A.outdoor_density(10.0, 0.01)
    assert abs(d - math.log(50) * 1e-6) < 1e-15
    # 1 cm = 1 m: a hundred times denser per Maya unit
    assert abs(A.outdoor_density(10.0, 1.0) / d - 100.0) < 1e-9
    # interior: meters to scene units
    assert abs(A.interior_distance(10.0, 0.01) - 1000.0) < 1e-9
    assert abs(A.interior_distance(10.0, 1.0) - 10.0) < 1e-12


def test_presets():
    for _, rgb in A.COLOR_PRESETS:
        assert len(rgb) == 3 and all(0.0 < c <= 1.0 for c in rgb)
    for _, v in A.VISIBILITY_PRESETS:
        assert A.MIN_VISIBILITY_KM <= v <= A.MAX_VISIBILITY_KM
    for _, g1, g2, blend in A.ANISOTROPY_PRESETS:
        assert -1.0 < g1 < 1.0 and -1.0 < g2 < 1.0 and 0.0 <= blend <= 1.0
        assert blend or g2 == 0.0                    # one lobe: no stray secondary value
    for g in A.DEFAULT_ANISOTROPY:                   # the reset finds its preset
        assert any(p[1:] == (g, 0.0, 0.0) for p in A.ANISOTROPY_PRESETS)
    assert any(abs(v - A.DEFAULT_METERS_PER_UNIT) < 1e-12 for _, v in A.SCALE_PRESETS)
    for _, v in A.EXTINCTION_PRESETS:
        assert A.MIN_EXTINCTION_M <= v <= A.MAX_EXTINCTION_M


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
