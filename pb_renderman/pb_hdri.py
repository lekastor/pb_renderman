# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
pb_hdri.py — Extract the sun from an HDRI (part of pb_renderman)
================================================================
Takes the sun out of a latitude-longitude HDRI and gives it back as a Physically
Based Sun (pb_sun), so that the sun has a real shadow edge and can be aimed, tinted
and dimmed on its own, while the dome keeps the sky.

    1. Find the sun: the brightest spot, refined on the full-resolution pixels.
    2. Measure it against the sky around it (a smooth fit on a ring outside the
       aureole): direction, color, energy (pixel values x solid angle), and the
       circumsolar ratio (energy around the disk / total).
    3. Write <name>_nosun.exr: the disk and the aureole replaced by the fitted sky.
       The original file is never changed.
    4. In Maya: a PxrDistant_sun aimed at the sun, with the same energy (dome
       intensity, exposure and color included) and the measured CSR; the dome
       switched to the new file.

Images go through rmanoiiotool (shipped with RenderMan) and small uncompressed EXR crops read in
pure Python: no numpy, no extra install. Only the region around the sun is read at
full resolution, so a 16K HDRI costs about the same as a 2K one.

The energy removed from the image is exactly the energy given to the sun light, so
the total light of the scene does not change. A clipped HDRI (sun capped by the
camera) has lost most of its sun energy: it is detected and reported.

Latitude-longitude convention: OpenEXR (center of the image towards +Z, top towards
+Y, longitude increasing to the left). See DOME_YAW / DOME_MIRROR for RenderMan for
Maya's dome orientation.

Author: Julien Duval (MIT). Developed with the assistance of Claude (Anthropic).
"""

import math
import os
import re
import subprocess
import sys
import tempfile
from array import array

try:
    from . import pb_sun
except ImportError:  # pragma: no cover  (outside the package, e.g. tests)
    import pb_sun

FILL_DEG = None         # radius replaced around the sun (deg); None: found from the flare
MIN_FILL_DEG = 3.5      # always at least the disk and the aureole
MAX_FILL_DEG = 12.0     # lens flare (star spikes, glare) rarely goes further
FLARE_CONTRAST = 1.15   # ring brightness p95 / p50 below this: no more flare spikes
RING_DEG = 2.0          # width of the sky ring fitted just outside (deg)
SECTORS = 24            # robust sky samples: angular sectors x 2 bands, 30th percentile
BLEND_DEG = 1.5         # past the filled region, fade back to the image over this (deg)
CORE_DEG = 0.6          # disk + lens blur: inside is "disk", outside "aureole" (deg)
CLIP_RATIO = 50.0       # sun peak / sky around below this: probably clipped
HALF_MAX = 65504.0      # largest half float: RenderMan's .tex conversion (-d half) clamps above
# RenderMan for Maya dome orientation relative to the OpenEXR convention: a rotation
# about +Y (deg) and a left-right mirror. Set from the test in Maya (see README).
DOME_YAW = 0.0
DOME_MIRROR = False

LUMA = (0.2126, 0.7152, 0.0722)            # Rec.709 / linear sRGB luminance
SRGB_TO_ACESCG = ((0.6130974, 0.3395231, 0.0473795),
                  (0.0701937, 0.9163539, 0.0134524),
                  (0.0206156, 0.1095698, 0.8698147))


# --------------------------------------------------------------------------- #
#  oiiotool and raw EXR
# --------------------------------------------------------------------------- #

def find_oiiotool():
    """rmanoiiotool from RMANTREE, else oiiotool on the PATH (PB_OIIOTOOL overrides)."""
    exe = ".exe" if sys.platform.startswith("win") else ""
    candidates = [os.environ.get("PB_OIIOTOOL", "")]
    rmantree = os.environ.get("RMANTREE", "")
    if rmantree:
        candidates.append(os.path.join(rmantree, "bin", "rmanoiiotool" + exe))
    for d in os.environ.get("PATH", "").split(os.pathsep):
        candidates += [os.path.join(d, "rmanoiiotool" + exe), os.path.join(d, "oiiotool" + exe)]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    raise RuntimeError("rmanoiiotool not found: load RenderMan for Maya (RMANTREE), "
                       "or set PB_OIIOTOOL to an oiiotool executable.")


def _run(args):
    kw = {}
    if sys.platform.startswith("win"):
        kw["creationflags"] = 0x08000000          # CREATE_NO_WINDOW
    p = subprocess.run([find_oiiotool()] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, **kw)
    out = (p.stdout or b"").decode("utf-8", "replace")
    if p.returncode != 0:
        err = "\n".join(t for t in ((p.stderr or b"").decode("utf-8", "replace").strip(), out.strip()) if t)
        # oiiotool echoes the command ("> ...") after the error: keep the error lines
        lines = [l for l in err.splitlines() if l.strip() and not l.lstrip().startswith(">")]
        raise RuntimeError("oiiotool failed: %s" % (" | ".join(lines[-3:]) if lines else err or "no message"))
    return out


def image_info(path):
    """(width, height, channels, data format) of an image."""
    out = _run(["--info", path])
    m = re.search(r"(\d+)\s*x\s*(\d+),\s*(\d+)\s*channel,\s*(\w+)", out)
    if not m:
        raise RuntimeError("Cannot read the size of %s" % path)
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


class Image(object):
    """Float RGB image, rows top to bottom, channels interleaved (array 'f')."""

    def __init__(self, width, height, data=None):
        self.width, self.height = width, height
        self.data = data if data is not None else array("f", bytes(4 * 3 * width * height))

    def get(self, x, y):
        i = 3 * (y * self.width + x)
        d = self.data
        return d[i], d[i + 1], d[i + 2]

    def set(self, x, y, rgb):
        i = 3 * (y * self.width + x)
        self.data[i:i + 3] = array("f", rgb)


# Uncompressed scanline EXR, float RGB: what oiiotool writes with "-d float
# --compression none", simple enough to read and write in pure Python.
_EXR_MAGIC = b"\x76\x2f\x31\x01"


def _exr_header(raw):
    """(attributes {name: bytes}, channels [(name, type)], end of header) of EXR bytes.
    Channel types: 0 uint, 1 half, 2 float."""
    import struct
    if raw[:4] != _EXR_MAGIC:
        raise RuntimeError("not an OpenEXR file")
    pos, attrs = 8, {}
    while raw[pos] != 0:
        end = raw.index(b"\0", pos)
        name = raw[pos:end].decode("latin-1")
        end2 = raw.index(b"\0", end + 1)
        size = struct.unpack_from("<i", raw, end2 + 1)[0]
        attrs[name] = raw[end2 + 5:end2 + 5 + size]
        pos = end2 + 5 + size
    chans, c, i = [], attrs.get("channels", b"\0"), 0
    while c[i] != 0:
        e = c.index(b"\0", i)
        chans.append((c[i:e].decode("latin-1"), struct.unpack_from("<i", c, e + 1)[0]))
        i = e + 17
    return attrs, chans, pos + 1


def read_exr(path):
    """Read an uncompressed scanline float EXR (R, G, B). Returns an Image."""
    import struct
    with open(path, "rb") as f:
        raw = f.read()
    try:
        attrs, chans, pos = _exr_header(raw)
    except (RuntimeError, ValueError, IndexError):
        raise RuntimeError("%s is not a readable OpenEXR file" % path)
    if attrs["compression"][0] != 0:
        raise RuntimeError("%s is compressed: expected an uncompressed EXR" % path)
    xmin, ymin, xmax, ymax = struct.unpack("<4i", attrs["dataWindow"])
    w, h = xmax - xmin + 1, ymax - ymin + 1
    if any(t != 2 for _, t in chans):
        raise RuntimeError("%s is not 32-bit float" % path)
    names = [n for n, _ in chans]                  # sorted by name in the file
    want = [names.index(n) for n in ("R", "G", "B")]
    offsets = struct.unpack_from("<%dQ" % h, raw, pos)
    img = Image(w, h)
    nc = len(names)
    for off in offsets:
        y = struct.unpack_from("<i", raw, off)[0] - ymin
        line = array("f")
        line.frombytes(raw[off + 8:off + 8 + 4 * w * nc])
        if sys.byteorder != "little":
            line.byteswap()
        row = img.data
        base = 3 * w * y
        for k, ci in enumerate(want):
            row[base + k:base + 3 * w:3] = line[ci * w:(ci + 1) * w]
    return img


def write_exr(path, img):
    """Write an uncompressed scanline float EXR (R, G, B)."""
    import struct
    w, h = img.width, img.height

    def attr(name, typ, data):
        return name.encode() + b"\0" + typ.encode() + b"\0" + struct.pack("<i", len(data)) + data
    chlist = b"".join(n.encode() + b"\0" + struct.pack("<iB3xii", 2, 0, 1, 1) for n in "BGR") + b"\0"
    header = (_EXR_MAGIC + struct.pack("<i", 2)
              + attr("channels", "chlist", chlist)
              + attr("compression", "compression", b"\0")
              + attr("dataWindow", "box2i", struct.pack("<4i", 0, 0, w - 1, h - 1))
              + attr("displayWindow", "box2i", struct.pack("<4i", 0, 0, w - 1, h - 1))
              + attr("lineOrder", "lineOrder", b"\0")
              + attr("pixelAspectRatio", "float", struct.pack("<f", 1.0))
              + attr("screenWindowCenter", "v2f", struct.pack("<2f", 0.0, 0.0))
              + attr("screenWindowWidth", "float", struct.pack("<f", 1.0))
              + b"\0")
    line_size = 8 + 12 * w
    start = len(header) + 8 * h
    with open(path, "wb") as f:
        f.write(header)
        f.write(struct.pack("<%dQ" % h, *[start + y * line_size for y in range(h)]))
        for y in range(h):
            row = img.data[3 * w * y:3 * w * (y + 1)]
            line = array("f")
            for k in (2, 1, 0):                        # B, G, R: channels sorted by name
                line.extend(row[k::3])
            if sys.byteorder != "little":
                line.byteswap()
            f.write(struct.pack("<ii", y, 12 * w))
            f.write(line.tobytes())


_RAW = ["-d", "float", "--compression", "none"]      # how crops are written for read_exr


def _cut(src, x, y, w, h, dst):
    _run([src, "--ch", "R,G,B", "--cut", "%dx%d+%d+%d" % (w, h, x, y)] + _RAW + ["-o", dst])


# --------------------------------------------------------------------------- #
#  Lat-long geometry (OpenEXR convention)
# --------------------------------------------------------------------------- #

def pixel_direction(x, y, width, height):
    """Unit direction (x, y, z) of the center of pixel (x, y)."""
    lat = math.pi * (0.5 - (y + 0.5) / height)
    lon = -2.0 * math.pi * ((x + 0.5) / width - 0.5)
    c = math.cos(lat)
    return math.sin(lon) * c, math.sin(lat), math.cos(lon) * c


def direction_pixel(d, width, height):
    """Fractional pixel (x, y) of a unit direction."""
    lat = math.asin(max(-1.0, min(1.0, d[1])))
    lon = math.atan2(d[0], d[2])
    return (0.5 - lon / (2.0 * math.pi)) * width - 0.5, (0.5 - lat / math.pi) * height - 0.5


def pixel_solid_angle(y, width, height):
    lat = math.pi * (0.5 - (y + 0.5) / height)
    return (2.0 * math.pi / width) * (math.pi / height) * math.cos(lat)


def _luma(rgb):
    return LUMA[0] * rgb[0] + LUMA[1] * rgb[1] + LUMA[2] * rgb[2]


def _normalize(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def _solve(a, b):
    """Gauss-Jordan for a small dense system (lists)."""
    n = len(b)
    m = [list(a[i]) + [b[i]] for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-30:
            continue
        m[c], m[p] = m[p], m[c]
        piv = m[c][c]
        m[c] = [v / piv for v in m[c]]
        for r in range(n):
            if r != c and m[r][c]:
                f = m[r][c]
                m[r] = [vr - f * vc for vr, vc in zip(m[r], m[c])]
    return [m[i][n] if abs(m[i][i]) > 1e-30 else 0.0 for i in range(n)]


# --------------------------------------------------------------------------- #
#  Extraction
# --------------------------------------------------------------------------- #

class SunMeasure(object):
    """What extract() measured. Energies are irradiance (pixel value x sr), in RGB."""
    direction = (0.0, 1.0, 0.0)     # towards the sun, OpenEXR lat-long convention
    elevation = 0.0                 # deg above the horizon
    azimuth = 0.0                   # deg, longitude of the OpenEXR convention
    energy = (0.0, 0.0, 0.0)        # disk + aureole, as removed from the image
    disk_energy = (0.0, 0.0, 0.0)
    csr = 0.0                       # aureole / total (luminance)
    peak = 0.0                      # brightest pixel (luminance)
    sky = 0.0                       # fitted sky at the sun (luminance)
    clipped = False
    fill = 0.0                      # radius replaced around the sun (deg)
    half_loss = 0.0                 # stops of sun lost when the HDRI is stored in half float
    tex = None                      # RenderMan's .tex of the HDRI (renderman_texture), if any
    output = ""                     # the _nosun file
    pixel = (0.0, 0.0)

    def color(self):
        """Sun color, brightest channel 1."""
        m = max(self.energy) or 1.0
        return tuple(max(c, 0.0) / m for c in self.energy)

    def half_note(self):
        if self.half_loss < 0.05:
            return ""
        if self.tex and not self.tex["half"]:
            return ""                                   # converted in float: nothing was lost
        if self.tex:
            return ("The sun of this HDRI goes above 65504 and RenderMan converted it to half float (%s): "
                    "the original dome rendered the sun %.2f stop too dark. The extracted sun has its full "
                    "energy; lower its exposure by %.2f to match the old renders."
                    % (os.path.basename(self.tex["path"]), self.half_loss, self.half_loss))
        return ("The sun of this HDRI goes above 65504: if RenderMan converts it to half float (the default "
                "in RenderMan 27), the dome loses %.2f stop of sun. The extracted sun has its full energy."
                % self.half_loss)

    def summary(self):
        return ("Sun at %.1f deg elevation, %.1f deg azimuth. Irradiance %.4g (luminance), "
                "CSR %.3f, %.1f deg replaced%s." % (self.elevation, self.azimuth, _luma(self.energy),
                                                    self.csr, self.fill,
                                 ", probably CLIPPED: most of the sun's energy is missing" if self.clipped
                                 else ""))


def _find_peak(path, width, height, tmp):
    """Brightest pixel of a 1024-wide downscale, in full-resolution pixels."""
    sw = min(1024, width)
    sh = max(1, int(round(height * sw / float(width))))
    small = os.path.join(tmp, "small.exr")
    _run([path, "--ch", "R,G,B", "--resize", "%dx%d" % (sw, sh)] + _RAW + ["-o", small])
    img = read_exr(small)
    best, bx, by = -1.0, 0, 0
    d = img.data
    for y in range(img.height):
        row = 3 * y * img.width
        for x in range(img.width):
            i = row + 3 * x
            v = LUMA[0] * d[i] + LUMA[1] * d[i + 1] + LUMA[2] * d[i + 2]
            if v > best:
                best, bx, by = v, x, y
    return (bx + 0.5) * width / float(sw), (by + 0.5) * height / float(sh)


def _crop_region(cx, cy, width, height, radius_deg):
    """Columns (with wrap) and rows of a box of `radius_deg` around (cx, cy)."""
    ry = int(math.ceil(radius_deg / 180.0 * height)) + 2
    y0, y1 = max(0, int(cy) - ry), min(height, int(cy) + ry + 1)
    # columns widen towards the poles
    lat = math.pi * (0.5 - (cy + 0.5) / height)
    stretch = 1.0 / max(math.cos(min(abs(lat) + math.radians(radius_deg), math.radians(89.0))), 1e-3)
    rx = int(math.ceil(radius_deg / 360.0 * width * stretch)) + 2
    if 2 * rx + 1 >= width or y0 == 0 or y1 == height:
        rx = width // 2                                  # near a pole: whole rows
    x0 = int(cx) - rx
    return x0, 2 * rx + 1 if 2 * rx + 1 < width else width, y0, y1 - y0


def _read_crop(path, x0, w, y0, h, width, tmp):
    """Crop that may wrap around the left/right seam. Returns the image and its pieces."""
    pieces, x, done = [], x0 % width, 0
    while done < w:
        n = min(w - done, width - x)
        pieces.append((x, done, n))
        x, done = 0, done + n
    img = Image(w, h)
    for k, (sx, dx, n) in enumerate(pieces):
        f = os.path.join(tmp, "crop%d.exr" % k)
        _cut(path, sx, y0, n, h, f)
        part = read_exr(f)
        for yy in range(h):
            img.data[3 * (yy * w + dx):3 * (yy * w + dx + n)] = part.data[3 * yy * n:3 * (yy + 1) * n]
    return img, pieces


def _flare_radius(theta, lum):
    """
    Radius (deg) to replace: past the flare spikes. The brightness of thin rings around
    the sun is compared between its bright (p95) and middle (p50) pixels: spikes make
    it uneven; the first even ring, plus a margin, ends the flare.
    """
    step = 0.5
    rings = {}
    for t, v in zip(theta, lum):
        if MIN_FILL_DEG <= t < MAX_FILL_DEG:
            rings.setdefault(int((t - MIN_FILL_DEG) / step), []).append(v)
    for k in sorted(rings):
        vals = sorted(rings[k])
        if len(vals) < 20:
            continue
        p50, p95 = vals[len(vals) // 2], vals[int(0.95 * (len(vals) - 1))]
        if p50 > 0 and p95 / p50 < FLARE_CONTRAST:
            return min(MIN_FILL_DEG + k * step + 1.5, MAX_FILL_DEG)
    return MAX_FILL_DEG


def csr_from_fraction(outside, diameter=pb_sun.SUN_DIAMETER):
    """
    CSR of the Buie sunshape whose share of energy beyond CORE_DEG is `outside`. The
    camera and the lens blur the disk, so the disk is measured inside CORE_DEG (about
    2 x its radius): part of the aureole falls in that core too, and the model accounts
    for it.
    """
    def frac(c):
        s = pb_sun.Sunshape(diameter, c)
        return s.energy(CORE_DEG, s.outer)
    if outside <= frac(0.0):
        return 0.0
    lo, hi = 0.0, 0.95
    if outside >= frac(hi):
        return hi
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if frac(mid) < outside else (lo, mid)
    return 0.5 * (lo + hi)


def renderman_texture(path):
    """
    What RenderMan made of an HDRI: the .tex next to it (TxManager names it
    <name>_<color spaces>.exr.tex; a .tex is an EXR). Returns a dict (path, half,
    source color space from the conversion command) or None if there is none.
    """
    folder, name = os.path.split(path)
    base = os.path.splitext(name)[0]
    try:
        files = [f for f in os.listdir(folder or ".") if f.lower().endswith(".tex")
                 and f.startswith(base) and NOSUN not in f[len(base):]]
    except OSError:
        return None
    if not files:
        return None
    tex = os.path.join(folder, max(files, key=lambda f: os.path.getmtime(os.path.join(folder, f))))
    try:
        with open(tex, "rb") as f:
            attrs, chans, _ = _exr_header(f.read(1 << 16))
    except Exception:
        return None
    software = attrs.get("Software", b"").decode("latin-1", "replace").strip("\0")
    m = re.search(r"--colorconvert\s+(\S+)\s+(\S+)", software)
    return dict(path=tex, half=any(t == 1 for n, t in chans if n in ("R", "G", "B")),
                source_space=m.group(1) if m else None)


def output_path(path):
    base, _ = os.path.splitext(path)
    return base + "_nosun.exr"


def extract(path, out_path=None, fill_deg=FILL_DEG, write=True, log=print):
    """
    Measure the sun of a lat-long HDRI and (write=True) write a copy without it.
    Returns a SunMeasure.
    """
    width, height, channels, fmt = image_info(path)
    if abs(width - 2 * height) > 2:
        raise RuntimeError("%s is %dx%d: not a 2:1 latitude-longitude image" % (path, width, height))
    tmp = tempfile.mkdtemp(prefix="pb_sun_")
    try:
        cx, cy = _find_peak(path, width, height, tmp)
        reach = (fill_deg if fill_deg else MAX_FILL_DEG) + RING_DEG
        x0, w, y0, h = _crop_region(cx, cy, width, height, reach + 1.0)
        img, pieces = _read_crop(path, x0, w, y0, h, width, tmp)

        # refine: luminance-weighted centroid of the brightest pixels, as a direction
        lum = [_luma(img.get(x, y)) for y in range(h) for x in range(w)]
        peak = max(lum)
        acc = [0.0, 0.0, 0.0]
        for y in range(h):
            for x in range(w):
                v = lum[y * w + x]
                if v > 0.5 * peak:
                    d = pixel_direction(x0 + x, y0 + y, width, height)
                    acc = [a + v * c for a, c in zip(acc, d)]
        sun = _normalize(acc)

        # angular distance and tangent coordinates (deg) of every crop pixel
        up = (0.0, 1.0, 0.0) if abs(sun[1]) < 0.99 else (1.0, 0.0, 0.0)
        e1 = _normalize((up[1] * sun[2] - up[2] * sun[1], up[2] * sun[0] - up[0] * sun[2],
                         up[0] * sun[1] - up[1] * sun[0]))
        e2 = (sun[1] * e1[2] - sun[2] * e1[1], sun[2] * e1[0] - sun[0] * e1[2], sun[0] * e1[1] - sun[1] * e1[0])
        theta, ta, tb = [], [], []
        for y in range(h):
            for x in range(w):
                d = pixel_direction(x0 + x, y0 + y, width, height)
                dot = max(-1.0, min(1.0, d[0] * sun[0] + d[1] * sun[1] + d[2] * sun[2]))
                theta.append(math.degrees(math.acos(dot)))
                ta.append(math.degrees(d[0] * e1[0] + d[1] * e1[1] + d[2] * e1[2]))
                tb.append(math.degrees(d[0] * e2[0] + d[1] * e2[1] + d[2] * e2[2]))

        if not fill_deg:
            fill_deg = _flare_radius(theta, lum)
        outer = fill_deg + RING_DEG

        # sky: a plane per channel (a gradient across the hole: a curved fit would bulge
        # towards the sun, where the sky is brightest) on robust samples of the ring
        # [fill, outer]: the 30th percentile of each sector, which leaves out flare spikes
        cells = {}
        for i, t in enumerate(theta):
            if fill_deg <= t < outer:
                sector = int((math.atan2(tb[i], ta[i]) + math.pi) / (2 * math.pi) * SECTORS) % SECTORS
                cells.setdefault((sector, int(2 * (t - fill_deg) / RING_DEG)), []).append(i)
        samples = []
        for idx in cells.values():
            idx.sort(key=lambda i: lum[i])
            i = idx[int(0.3 * (len(idx) - 1))]
            samples.append((ta[i], tb[i], img.get(i % w, i // w)))
        if len(samples) < 12:
            raise RuntimeError("Not enough sky around the sun to measure it")
        ata = [[0.0] * 3 for _ in range(3)]
        atb = [[0.0] * 3 for _ in range(3)]
        for a, b, rgb in samples:
            basis = (1.0, a, b)
            for r in range(3):
                for c in range(3):
                    ata[r][c] += basis[r] * basis[c]
                for k in range(3):
                    atb[k][r] += basis[r] * rgb[k]
        coef = [_solve(ata, atb[k]) for k in range(3)]

        def sky(a, b):
            basis = (1.0, a, b)
            return tuple(max(sum(c * v for c, v in zip(coef[k], basis)), 0.0) for k in range(3))

        # the sky just outside the hole, all around it: robust value per sector
        # (median, then smoothed with its neighbours), to meet it without a seam
        nb = 2 * SECTORS
        edge = [[] for _ in range(nb)]
        for i, t in enumerate(theta):
            if fill_deg <= t < fill_deg + 0.75:
                edge[int((math.atan2(tb[i], ta[i]) + math.pi) / (2 * math.pi) * nb) % nb].append(i)
        border = []
        for k, idx in enumerate(edge):
            if idx:
                idx.sort(key=lambda i: lum[i])
                j = idx[int(0.5 * (len(idx) - 1))]           # median: spikes are thin
                border.append(img.get(j % w, j // w))
            else:
                ang = (k + 0.5) / nb * 2 * math.pi - math.pi
                border.append(sky(fill_deg * math.cos(ang), fill_deg * math.sin(ang)))
        border = [tuple((border[k - 1][c] + 2 * border[k][c] + border[(k + 1) % nb][c]) / 4.0 for c in range(3))
                  for k in range(nb)]

        def border_at(a, b):
            f = ((math.atan2(b, a) + math.pi) / (2 * math.pi) * nb - 0.5) % nb
            k = int(f)
            u = f - k
            return tuple((1 - u) * border[k][c] + u * border[(k + 1) % nb][c] for c in range(3))

        # how fast the sky brightens towards the sun just outside the hole (relative
        # slope per degree, from the median of two thin rings): carried inwards
        def ring_median(t0, t1):
            vals = sorted(lum[i] for i, t in enumerate(theta) if t0 <= t < t1)
            return vals[len(vals) // 2] if vals else 0.0
        m1, m2 = ring_median(fill_deg, fill_deg + 0.75), ring_median(fill_deg + 1.25, fill_deg + 2.0)
        slope = math.log(m2 / m1) / 1.25 if m1 > 0 and m2 > 0 else 0.0
        slope = min(slope, 0.0)

        def fill_value(t, a, b):
            """
            The sky at the border of each direction, brightening smoothly towards the
            center at the rate measured outside (no seam, no kink, flat at the center),
            plus the plane's gradient across the hole.
            """
            if t >= fill_deg:
                gain = math.exp(slope * (t - fill_deg))
            else:
                gain = 1.0 - slope * (fill_deg * fill_deg - t * t) / (2.0 * fill_deg)
            if t < 1e-9:
                bv, pb = tuple(sum(b_[c] for b_ in border) / nb for c in range(3)), sky(0.0, 0.0)
            else:
                r = fill_deg / t
                bv, pb = border_at(a, b), sky(a * r, b * r)
            p = sky(a, b)
            return tuple(max(bc * gain + pc - pbc, 0.0) for bc, pc, pbc in zip(bv, p, pb))

        # fill, and measure what was removed
        energy, disk, model = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        halfed = [0.0, 0.0, 0.0]                       # the same, with values clamped as in half
        model_outer = pb_sun.Sunshape().outer          # the aureole of the Buie model (deg)
        changed = False
        for i, t in enumerate(theta):
            if t >= fill_deg + BLEND_DEG:
                continue
            x, y = i % w, i // w
            orig = img.get(x, y)
            fit = fill_value(t, ta[i], tb[i])
            # past the hole, fade back to the image (takes the tips of the spikes away too)
            wgt = 0.0 if t <= fill_deg else (lambda s: s * s * (3 - 2 * s))((t - fill_deg) / BLEND_DEG)
            new = tuple(wgt * o + (1.0 - wgt) * f for o, f in zip(orig, fit))
            sa = pixel_solid_angle(y0 + y, width, height)
            for k in range(3):
                halfed[k] += (min(orig[k], HALF_MAX) - new[k]) * sa
                e = (orig[k] - new[k]) * sa
                energy[k] += e
                if t < model_outer:
                    model[k] += e
                if t < CORE_DEG:
                    disk[k] += e
            img.set(x, y, new)
            changed = True

        m = SunMeasure()
        m.direction = sun
        m.elevation = math.degrees(math.asin(max(-1.0, min(1.0, sun[1]))))
        m.azimuth = math.degrees(math.atan2(sun[0], sun[2]))
        m.energy, m.disk_energy = tuple(energy), tuple(disk)
        m.fill = fill_deg
        m.tex = renderman_texture(path)
        if _luma(halfed) > 0 and _luma(energy) > _luma(halfed) * 1.01:
            m.half_loss = math.log(_luma(energy) / _luma(halfed), 2)
        inner = _luma(model)               # CSR from the model's reach only: flare beyond it is lens
        m.csr = csr_from_fraction(1.0 - _luma(disk) / inner) if inner > 0 else 0.0
        m.peak = peak
        m.sky = _luma(sky(0.0, 0.0))
        m.clipped = m.sky > 0 and peak / m.sky < CLIP_RATIO
        m.pixel = direction_pixel(sun, width, height)

        if write and changed:
            out_path = out_path or output_path(path)
            if os.path.abspath(out_path) == os.path.abspath(path):
                raise RuntimeError("The output would overwrite the original HDRI")
            args = [path, "--ch", "R,G,B"]
            for k, (sx, dx, n) in enumerate(pieces):
                part = Image(n, h)
                for yy in range(h):
                    part.data[3 * yy * n:3 * (yy + 1) * n] = img.data[3 * (yy * w + dx):3 * (yy * w + dx + n)]
                f = os.path.join(tmp, "fixed%d.exr" % k)
                write_exr(f, part)
                args += [f, "--swap", "--paste", "+%d+%d" % (sx, y0)]    # --paste: fg, then bg on top
            args += ["-d", fmt if fmt in ("half", "float") else "float", "--compression", "zip", "-o", out_path]
            _run(args)
            m.output = out_path
        if log:
            log("[pb_sun] %s %s" % (m.summary(), m.half_note()))
        return m
    finally:
        for f in os.listdir(tmp):
            try:
                os.remove(os.path.join(tmp, f))
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass


# --------------------------------------------------------------------------- #
#  Maya: from a PxrDomeLight to a dome without sun + a Physically Based Sun
# --------------------------------------------------------------------------- #

def _cmds():
    from maya import cmds
    return cmds


def _dome_shape(node):
    """PxrDomeLight shape of a transform or shape (long name), or None."""
    cmds = _cmds()
    if not node or not cmds.objExists(node):
        return None
    if cmds.nodeType(node) == "PxrDomeLight":
        return cmds.ls(node, long=True)[0]
    shapes = cmds.listRelatives(node, shapes=True, type="PxrDomeLight", fullPath=True) or []
    return shapes[0] if shapes else None


def list_domes():
    """PxrDomeLights of the scene (transform names)."""
    cmds = _cmds()
    return sorted(cmds.ls(pb_sun._transform(s))[0] for s in cmds.ls(type="PxrDomeLight", long=True) or [])


def dome_texture(dome):
    cmds = _cmds()
    shape = _dome_shape(dome)
    path = cmds.getAttr(shape + ".lightColorMap") or ""
    path = os.path.expandvars(path)
    if path.lower().endswith(".tex"):           # converted texture: find its source
        base = path[:-4]
        for ext in (".exr", ".hdr"):
            if os.path.isfile(base + ext):
                return base + ext
        raise RuntimeError("%s is a .tex: point the dome to the source .exr first" % path)
    if not os.path.isfile(path):
        raise RuntimeError("Dome texture not found: %s" % path)
    return path


def _dome_scale(shape):
    """What the dome multiplies its texture by: intensity x 2^exposure x color."""
    cmds = _cmds()
    k = cmds.getAttr(shape + ".intensity") * 2.0 ** cmds.getAttr(shape + ".exposure")
    color = cmds.getAttr(shape + ".lightColor")[0] if pb_sun._has(shape, "lightColor") else (1, 1, 1)
    return [k * c for c in color]


_ACESCG_NAMES = ("acescg", "ap1", "aces - acescg", "acescg_lin")


def _is_acescg(name):
    n = (name or "").lower()
    return any(k in n for k in _ACESCG_NAMES)


def _rendering_space_acescg():
    try:
        name = _cmds().colorManagementPrefs(query=True, renderingSpaceName=True) or ""
    except Exception:
        return False
    return "acescg" in name.lower() or "ap1" in name.lower()


def _dome_to_maya(d):
    """OpenEXR lat-long direction -> RenderMan for Maya dome space (DOME_YAW, DOME_MIRROR)."""
    x, y, z = d
    if DOME_MIRROR:
        x = -x
    a = math.radians(DOME_YAW)
    return (x * math.cos(a) + z * math.sin(a), y, -x * math.sin(a) + z * math.cos(a))


def _aim_matrix(direction):
    """Matrix (Maya order, 16 floats) whose +Z points at `direction`: a distant light
    shines along its -Z, so from the sun towards the scene."""
    z = _normalize(direction)
    up = (0.0, 1.0, 0.0) if abs(z[1]) < 0.99 else (1.0, 0.0, 0.0)
    xa = _normalize((up[1] * z[2] - up[2] * z[1], up[2] * z[0] - up[0] * z[2], up[0] * z[1] - up[1] * z[0]))
    ya = (z[1] * xa[2] - z[2] * xa[1], z[2] * xa[0] - z[0] * xa[2], z[0] * xa[1] - z[1] * xa[0])
    return list(xa) + [0.0] + list(ya) + [0.0] + list(z) + [0.0] + [0.0, 0.0, 0.0, 1.0]


NOSUN = "_nosun"


def original_of(path):
    """The original HDRI of a <name>_nosun.exr (same folder), or None."""
    base, _ = os.path.splitext(path)
    if not base.endswith(NOSUN):
        return None
    for ext in (".exr", ".EXR", ".hdr", ".HDR"):
        if os.path.isfile(base[:-len(NOSUN)] + ext):
            return base[:-len(NOSUN)] + ext
    return None


def scene_check(dome):
    """
    What Extract Sun should warn about, as a dict:
        texture      the dome's HDRI
        original     the HDRI to measure (texture, or its original if texture is a _nosun)
        using_nosun  the dome already shows a _nosun file
        nosun        the _nosun file that will be written, and nosun_exists
        suns         Physically Based Suns of the scene
        lights       other visible PxrDistantLights (they would add a second sun)
    """
    cmds = _cmds()
    texture = dome_texture(dome)
    original = original_of(texture)
    using = original is not None or os.path.splitext(texture)[0].endswith(NOSUN)
    source = original or texture
    nosun = output_path(source)
    suns = pb_sun.list_suns()
    lights = []
    for sh in cmds.ls(type="PxrDistantLight", long=True) or []:
        tf = pb_sun._transform(sh)
        if pb_sun.is_sun(sh) or pb_sun.is_aureole(sh):
            continue
        if cmds.getAttr(tf + ".visibility") and cmds.getAttr(sh + ".visibility"):
            lights.append(cmds.ls(tf)[0])
    return dict(texture=texture, original=source if not using or original else None,
                using_nosun=using, nosun=nosun, nosun_exists=os.path.isfile(nosun),
                suns=suns, lights=sorted(lights))


def _set_sun(sun, world, rgb, csr, aureole_lights):
    """Aim a Physically Based Sun and give it the measured sun (rendering-space RGB irradiance)."""
    cmds = _cmds()
    shape = pb_sun._shape(sun)
    peak = max(rgb)
    color = [max(c, 0.0) / peak for c in rgb]
    pb_sun.update_sun(sun, csr=0.0, aureole_lights=aureole_lights, keep_total=False)
    pb_sun._normalize(shape)
    normalized = pb_sun._has(shape, "areaNormalize") and cmds.getAttr(shape + ".areaNormalize")
    if normalized and pb_sun._has(shape, "sphericalAreaNormalization"):
        cmds.setAttr(shape + ".sphericalAreaNormalization", 0)       # reference 0.53 deg
    diameter = cmds.getAttr(shape + ".angleExtent")
    # normalized: intensity = irradiance of a 0.53 deg light; else the radiance of this diameter
    radiance = peak / pb_sun._cone((pb_sun.SUN_DIAMETER if normalized else diameter) / 2.0)
    exposure = math.floor(math.log(radiance, 2)) if radiance > 1 else 0
    cmds.xform(sun, worldSpace=True, matrix=_aim_matrix(world))
    cmds.setAttr(shape + ".intensity", radiance / 2.0 ** exposure)
    cmds.setAttr(shape + ".exposure", exposure)
    cmds.setAttr(shape + ".lightColor", *color, type="float3")
    pb_sun.update_sun(sun, csr=csr)                           # same total light


def extract_from_dome(dome, use_measured_csr=True, csr=pb_sun.DEFAULT_CSR,
                      aureole_lights=pb_sun.AUREOLES, fill_deg=FILL_DEG, sun=None,
                      reuse_nosun=False, hide=(), log=print):
    """
    Dome -> <hdri>_nosun.exr on the dome + a Physically Based Sun with the sun's energy.
    If the dome already shows a _nosun file, its original HDRI is measured. With
    reuse_nosun, an existing _nosun file is kept (the sun is still measured). With sun,
    that Physically Based Sun is updated instead of a new one. `hide`: lights to hide.
    One undo step for the scene changes. Returns (sun transform, SunMeasure).
    """
    cmds = _cmds()
    shape = _dome_shape(dome)
    if not shape:
        raise ValueError("%s is not a PxrDomeLight" % dome)
    info = scene_check(dome)
    if not info["original"]:
        raise RuntimeError("The dome shows %s, and its original HDRI is not next to it: nothing "
                           "to measure the sun from." % os.path.basename(info["texture"]))
    path = info["original"]
    keep = reuse_nosun and info["nosun_exists"]
    m = extract(path, fill_deg=fill_deg, write=not keep, log=log)
    if keep:
        m.output = info["nosun"]

    # direction in world space: dome orientation (rotation only)
    d = _dome_to_maya(m.direction)
    mat = cmds.xform(pb_sun._transform(shape), query=True, worldSpace=True, matrix=True)
    world = _normalize((d[0] * mat[0] + d[1] * mat[4] + d[2] * mat[8],
                        d[0] * mat[1] + d[1] * mat[5] + d[2] * mat[9],
                        d[0] * mat[2] + d[1] * mat[6] + d[2] * mat[10]))

    # energy as the dome renders it, in the rendering space
    scale = _dome_scale(shape)
    rgb = [e * s for e, s in zip(m.energy, scale)]
    # the HDRI's color space: as RenderMan converted it (its .tex), else linear Rec.709 / sRGB
    source = (m.tex or {}).get("source_space") or "srgb_linear"
    if _rendering_space_acescg() and not _is_acescg(source):
        rgb = [sum(SRGB_TO_ACESCG[i][j] * rgb[j] for j in range(3)) for i in range(3)]
    if max(rgb) <= 0:
        raise RuntimeError("No sun energy measured in %s" % path)
    target = min(max(m.csr, 0.0), pb_sun.MAX_CSR) if use_measured_csr else csr
    cmds.undoInfo(openChunk=True, chunkName="pbSun_extract")
    try:
        for light in hide:
            cmds.setAttr(light + ".visibility", False)
        if sun is None or not pb_sun.is_sun(sun):
            sun = pb_sun.create_sun(csr=0.0, aureole_lights=aureole_lights)
        _set_sun(sun, world, rgb, target, aureole_lights)
        if m.output:
            cmds.setAttr(shape + ".lightColorMap", m.output.replace("\\", "/"), type="string")
        cmds.select(sun)
    finally:
        cmds.undoInfo(closeChunk=True)
    return pb_sun._transform(pb_sun._shape(sun)), m
