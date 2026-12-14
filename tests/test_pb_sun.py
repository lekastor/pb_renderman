# -*- coding: utf-8 -*-
"""Sunshape math of pb_sun, outside Maya:  python -m pytest tests  (or python tests/test_pb_sun.py)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pb_renderman"))
import pb_sun  # noqa: E402


def test_sunshape_csr_is_exact():
    for csr in (0.01, 0.05, 0.15, 0.3):
        s = pb_sun.Sunshape(0.53, csr)
        assert abs(s.energy(s.disk, s.outer) - csr) < 1e-6
        assert abs(s.energy(0, s.outer) - 1.0) < 1e-6


def test_layers_match_sunshape_rings():
    """The closed form keeps the energy of each ring of the continuous profile."""
    for csr, n in [(c, n) for c in (0.02, 0.05, 0.15, 0.3, 0.8) for n in range(1, pb_sun.MAX_AUREOLES + 1)]:
        layers = pb_sun.sun_layers(0.53, csr, n)
        assert len(layers) == n + 1
        assert abs(sum(l["energy"] for l in layers) - 1.0) < 1e-9
        assert layers[0]["radiance"] == 1.0 and all(l["radiance"] > 0 for l in layers)
        assert [l["angle_extent"] for l in layers] == sorted(l["angle_extent"] for l in layers)
        s = pb_sun.Sunshape(0.53, csr)
        edges = [l["angle_extent"] / 2 for l in layers]
        # light k adds its radiance over [0, edge k]: ring energies from the stack
        lev = [l["energy"] / (l["angle_extent"] / 0.53) ** 2 for l in layers]   # level of each light
        for k, (a, b) in enumerate(zip([0.0] + edges[:-1], edges)):
            stack = sum(lev[j] for j in range(k, len(layers))) * ((b / s.disk) ** 2 - (a / s.disk) ** 2)
            assert abs(stack - s.energy(a, b)) < 1e-6


def test_csr_zero_is_plain_distant_light():
    layers = pb_sun.sun_layers(0.53, 0.0)
    assert layers[0]["energy"] > 0.99999 and all(l["energy"] < 1e-5 for l in layers[1:])
    assert abs(pb_sun.total_light(0.53, 0.0) - 1.0) < 1e-5


def test_total_light_grows_with_csr():
    t = [pb_sun.total_light(0.53, c) for c in (0.0, 0.05, 0.15, 0.3)]
    assert t == sorted(t) and 1.0 < t[-1] < 1.6


def test_shadow_preview():
    rows = pb_sun.shadow_preview(pb_sun.sun_layers(0.53, 0.15), 40, 20, 2.6)
    assert len(rows) == 20 and all(len(r) == 40 for r in rows)
    assert rows[0][-1] > rows[-1][-1]                        # lit side brighter than the shadow
    assert rows[9][0] > rows[10][0] + 50                      # sharp at contact


def test_shadow_edge():
    xs = [-1.0, 0.0, 0.3, 1.0]
    p = pb_sun.shadow_edge([dict(angle_extent=0.53, energy=1.0)], xs)
    assert abs(p[0] - 1) < 1e-9 and abs(p[1] - 0.5) < 1e-3 and p[2] == 0 and p[3] == 0
    s = pb_sun.shadow_edge(pb_sun.sun_layers(0.53, 0.15), xs)
    assert abs(s[1] - 0.5) < 1e-3 and s[2] > 0.01 and s[3] > 0       # the long soft tail


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
