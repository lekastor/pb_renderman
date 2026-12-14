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
    d = A.density(10.0, 0.01)
    assert abs(d - math.log(50) * 1e-6) < 1e-15
    # 1 cm = 1 m: a hundred times denser per Maya unit
    assert abs(A.density(10.0, 1.0) / d - 100.0) < 1e-9


def test_parse_distance():
    for text, m in (("200", 200.0), ("200 m", 200.0), ("1.5 km", 1500.0), ("1,5km", 1500.0),
                    ("80cm", 0.8), (A.format_distance(15.0), 15.0), (A.format_distance(20000.0), 20000.0)):
        assert abs(A.parse_distance(text) - m) < 1e-9, (text, A.parse_distance(text))
    assert A.parse_distance("") is None and A.parse_distance("km") is None and A.parse_distance("x") is None


def test_presets():
    for _, rgb in A.COLOR_PRESETS:
        assert len(rgb) == 3 and all(0.0 < c <= 1.0 for c in rgb)
    vis = [v for _, v in A.VISIBILITY_PRESETS]
    assert vis == sorted(vis)                         # densest first
    assert all(A.MIN_VISIBILITY_KM <= v <= A.MAX_VISIBILITY_KM for v in vis)
    assert A.DEFAULT_VISIBILITY_KM in vis
    for _, g1, g2, blend in A.ANISOTROPY_PRESETS:
        assert -1.0 < g1 < 1.0 and -1.0 < g2 < 1.0 and 0.0 <= blend <= 1.0
        assert blend or g2 == 0.0                    # one lobe: no stray secondary value
    assert any(p[1:] == (A.DEFAULT_ANISOTROPY, 0.0, 0.0) for p in A.ANISOTROPY_PRESETS)   # the reset finds it
    assert any(abs(v - A.DEFAULT_METERS_PER_UNIT) < 1e-12 for _, v in A.SCALE_PRESETS)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
