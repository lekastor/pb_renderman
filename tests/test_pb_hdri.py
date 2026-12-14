# -*- coding: utf-8 -*-
"""pb_hdri outside Maya: python tests/test_pb_hdri.py (the extraction test needs oiiotool)."""
import math
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pb_renderman"))
import pb_hdri  # noqa: E402
import pb_sun  # noqa: E402


def test_direction_roundtrip():
    w, h = 4096, 2048
    for x, y in ((0, 0), (2047, 1023), (4095, 2047), (1000, 300)):
        d = pb_hdri.pixel_direction(x, y, w, h)
        px, py = pb_hdri.direction_pixel(d, w, h)
        assert abs(px - x) < 1e-6 and abs(py - y) < 1e-6
    d = pb_hdri.pixel_direction(2047.5, 1023.5, w, h)         # center of the image: +Z
    assert d[2] > 0.999


def test_solid_angles_sum_to_sphere():
    w, h = 512, 256
    total = sum(pb_hdri.pixel_solid_angle(y, w, h) for y in range(h)) * w
    assert abs(total - 4 * math.pi) < 1e-3


def test_csr_from_fraction_inverts_the_model():
    for c in (0.02, 0.1, 0.3, 0.6):
        s = pb_sun.Sunshape(pb_sun.SUN_DIAMETER, c)
        assert abs(pb_hdri.csr_from_fraction(s.energy(pb_hdri.CORE_DEG, s.outer)) - c) < 1e-4


def test_exr_roundtrip():
    tmp = tempfile.mkdtemp()
    try:
        img = pb_hdri.Image(5, 3)
        img.set(0, 0, (1.0, 2.0, 3.0))
        img.set(4, 2, (4.0, 5.0, 6.0))
        img.set(3, 2, (7.0, 8.0, 9.0))
        f = os.path.join(tmp, "t.exr")
        pb_hdri.write_exr(f, img)
        back = pb_hdri.read_exr(f)
        assert back.get(0, 0) == (1.0, 2.0, 3.0) and back.get(4, 2) == (4.0, 5.0, 6.0)
        try:                                      # and oiiotool reads it, and writes what we read
            pb_hdri.find_oiiotool()
        except RuntimeError:
            return
        g = os.path.join(tmp, "o.exr")
        pb_hdri._run([f, "--cut", "3x2+1+1"] + pb_hdri._RAW + ["-o", g])
        cut = pb_hdri.read_exr(g)
        assert (cut.width, cut.height) == (3, 2) and cut.get(2, 1) == (7.0, 8.0, 9.0)
    finally:
        shutil.rmtree(tmp)


def test_extract_synthetic_sun():
    """A Buie sun drawn into a small sky: direction, energy and CSR come back."""
    try:
        pb_hdri.find_oiiotool()
    except RuntimeError:
        print("  (skipped: no oiiotool)")
        return
    w, h = 1024, 512
    el, az, csr, energy = 40.0, -120.0, 0.15, 50.0
    s = (math.sin(math.radians(az)) * math.cos(math.radians(el)), math.sin(math.radians(el)),
         math.cos(math.radians(az)) * math.cos(math.radians(el)))
    shape = pb_sun.Sunshape(pb_sun.SUN_DIAMETER, csr)
    edges = [shape.outer * i / 200 for i in range(201)]
    rad = [shape.energy(a, b) / (2 * math.pi * (math.cos(math.radians(a)) - math.cos(math.radians(b))))
           for a, b in zip(edges, edges[1:])]
    img = pb_hdri.Image(w, h)
    drawn = 0.0                        # energy on the pixel grid (the disk is ~1.5 px wide here)
    for y in range(h):
        for x in range(w):
            d = pb_hdri.pixel_direction(x, y, w, h)
            t = math.degrees(math.acos(max(-1.0, min(1.0, sum(a * b for a, b in zip(d, s))))))
            sun = rad[min(int(t / shape.outer * 200), 199)] * energy if t < shape.outer else 0.0
            sky = 0.5 + 0.3 * max(d[1], 0.0)
            drawn += sun * pb_hdri.pixel_solid_angle(y, w, h)
            img.set(x, y, (sky + sun, sky + sun, sky + sun))
    tmp = tempfile.mkdtemp()
    try:
        raw, exr = os.path.join(tmp, "sky_raw.exr"), os.path.join(tmp, "sky.exr")
        pb_hdri.write_exr(raw, img)
        pb_hdri._run([raw, "-d", "float", "--compression", "piz", "-o", exr])   # half overflows on a sun
        m = pb_hdri.extract(exr, log=None)
        assert abs(m.elevation - el) < 0.3 and abs(m.azimuth - az) < 0.3
        assert abs(pb_hdri._luma(m.energy) - drawn) / drawn < 0.01
        assert abs(m.csr - csr) < 0.05 and not m.clipped
        assert os.path.isfile(m.output)
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
