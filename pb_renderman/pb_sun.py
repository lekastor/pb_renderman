# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
pb_sun.py — Physically Based Sun for RenderMan (part of pb_renderman)
=====================================================================
A sun with a natural shadow edge, for RenderMan RIS and XPU.

PxrDistantLight's angleExtent models the sun as a uniform disk: the penumbra has
the same even ramp everywhere, which reads as "CG". The real sun is surrounded by
the circumsolar aureole (light scattered by aerosols within a few degrees of the
disk), so a real shadow has a crisp core and a long soft tail.

The profile follows the Buie et al. (2003) sunshape, set by one parameter, the
circumsolar ratio CSR (share of the sun's energy in the aureole): about 0.02-0.05
for a clear sky, 0.1-0.2 hazy, 0.3-0.4 very hazy.

In Maya the sun is an ordinary PxrDistantLight (the disk) followed by 0 to 5 wider,
dimmer PxrDistantLights (the aureole, 2 by default), because XPU does not load custom
C++ lights. RenderMan picks one light per light sample, so the stack costs about the
same rays as one light; the extra noise comes from the wider penumbra itself.

    sun_grp               holds the sun and its aureole lights (a sun already in a
                          group keeps it, the aureole lights join it)
      PxrDistant_sun      the light you edit; extra attributes on its shape:
                          circumsolarRatio, aureoleViewportVisibility
      PxrDistant_aureole1 follow it: parent constraint (orientation), visibility
      PxrDistant_aureole2 connection, and one expression for the rest
      ...

The aureole lights' angleExtent and intensity come from the Buie profile in closed
form (no numerical integration), so the expression and this module give the same
values (see sun_layers and tests/test_pb_sun.py).

Author: Julien Duval (MIT). Developed with the assistance of Claude (Anthropic).
Reference: D. Buie, A. G. Monger, C. J. Dey, "Sunshape distributions for terrestrial
solar simulations", Solar Energy 74 (2003) 113-122.
"""

import math
import os

# --------------------------------------------------------------------------- #
#  Sunshape (Buie 2003), pure Python
# --------------------------------------------------------------------------- #

SUN_DIAMETER = 0.53            # deg, PxrDistantLight default angleExtent (the real sun)
BUIE_DISK_MRAD = 4.65          # half-angle of the solar disk in Buie's model
BUIE_AUREOLE_MRAD = 43.6       # outer edge of the circumsolar region in Buie's model
DEFAULT_CSR = 0.05
AUREOLES = 2                   # aureole lights per sun, by default
MAX_AUREOLES = 5
MAX_CSR = 0.8                  # highest circumsolar ratio (5 aureole lights still show it)
MEASURED_CSR = 0.4             # Buie's measurements go up to about this; beyond is art direction
CSR_PRESETS = (("Very clear", 0.02), ("Clear", 0.05), ("Hazy", 0.15), ("Very hazy", 0.3),
               ("Thick haze", 0.45), ("Smog", 0.6), ("Extreme", 0.8))
LIGHT_GROUP = "sun"            # light group of new suns (and of a converted light that has none)
_MIN_CSR = 1e-6                # log() of the Buie fit needs CSR > 0


def buie_gamma(csr):
    """Slope of the aureole power law (radiance ~ theta^gamma), Buie's fit."""
    chi = max(float(csr), _MIN_CSR)
    return 2.2 * math.log(0.52 * chi) * chi ** 0.43 - 0.1


def _disk_profile(t):
    """Buie's disk radiance (limb darkening), t in mrad on Buie's scale (0..4.65)."""
    return math.cos(0.326 * t) / math.cos(0.308 * t)


def _power_energy(t0, t1, gamma):
    """Integral of t^gamma * t dt (small angles)."""
    if t1 <= t0:
        return 0.0
    p = gamma + 2.0
    if abs(p) < 1e-4:
        return math.log(t1 / t0)
    return (t1 ** p - t0 ** p) / p


class Sunshape(object):
    """
    Continuous Buie sunshape for a sun of a given angular diameter (deg), with exactly
    `csr` of the energy in the aureole (Buie's kappa is only approximate, so only the
    slope gamma is taken from the model). Used for the exact curve of the graph.
    """

    def __init__(self, diameter=SUN_DIAMETER, csr=DEFAULT_CSR):
        self.diameter = max(float(diameter), 1e-4)
        self.csr = min(max(float(csr), 0.0), 0.999)
        self.disk = self.diameter / 2.0                                   # half-angle, deg
        self.outer = self.disk * BUIE_AUREOLE_MRAD / BUIE_DISK_MRAD       # deg
        self.scale = BUIE_DISK_MRAD / self.disk                           # deg -> Buie mrad
        self.gamma = buie_gamma(self.csr)
        disk_e = self._disk_energy(0.0, BUIE_DISK_MRAD)
        aur_e = _power_energy(BUIE_DISK_MRAD, BUIE_AUREOLE_MRAD, self.gamma)
        self._a_disk = (1.0 - self.csr) / disk_e
        self._a_aur = self.csr / aur_e if self.csr > 0 else 0.0

    @staticmethod
    def _disk_energy(t0, t1, n=64):
        """Integral of disk radiance * t dt (Simpson)."""
        if t1 <= t0:
            return 0.0
        h = (t1 - t0) / n
        s = sum((1 if i in (0, n) else (4 if i % 2 else 2)) * _disk_profile(t0 + i * h) * (t0 + i * h)
                for i in range(n + 1))
        return s * h / 3.0

    def energy(self, theta0, theta1):
        """Share of the total energy between theta0 and theta1 (deg)."""
        t0, t1 = max(theta0, 0.0) * self.scale, max(theta1, 0.0) * self.scale
        e = 0.0
        if t0 < BUIE_DISK_MRAD:
            e += self._a_disk * self._disk_energy(t0, min(t1, BUIE_DISK_MRAD))
        lo, hi = max(t0, BUIE_DISK_MRAD), min(t1, BUIE_AUREOLE_MRAD)
        if hi > lo:
            e += self._a_aur * _power_energy(lo, hi, self.gamma)
        return e


def _cone(half_angle_deg):
    """Solid angle of a cone (sr)."""
    return 2.0 * math.pi * (1.0 - math.cos(math.radians(half_angle_deg)))


def sun_layers(diameter=SUN_DIAMETER, csr=DEFAULT_CSR, layers=AUREOLES):
    """
    Stacked uniform disks that reproduce the sunshape, one per PxrDistantLight.
    Returns a list, sun first, of dicts:
        angle_extent: full angle (deg) for PxrDistantLight.angleExtent
        radiance:     intensity relative to the sun light (sun = 1)
        energy:       share of the total light (sums to 1)
    The aureole is cut in rings evenly spaced in log angle (it is a power law); each
    ring keeps its energy. Light k covers the disk out to ring k with radiance
    (ring k - ring k+1): the stack is a staircase that follows the profile.
    Closed form, mirrored by the expression of make_sun().
    """
    layers = int(min(max(layers, 0), MAX_AUREOLES))
    if layers == 0:                                  # no aureole: a plain PxrDistantLight
        return [dict(angle_extent=diameter, radiance=1.0, energy=1.0)]
    c = min(max(float(csr), _MIN_CSR), MAX_CSR)
    q = (BUIE_AUREOLE_MRAD / BUIE_DISK_MRAD) ** (1.0 / layers)    # ring ratio
    gamma = buie_gamma(c)
    t = [BUIE_DISK_MRAD * q ** k for k in range(layers + 1)]
    aur = [_power_energy(t[k], t[k + 1], gamma) for k in range(layers)]
    total = sum(aur)
    ring_e = [1.0 - c] + [c * a / total for a in aur]
    edges = [q ** k for k in range(layers + 1)]                    # in sun radii
    inner = [0.0] + edges[:-1]
    ring_r = [e / (b * b - a * a) for e, a, b in zip(ring_e, inner, edges)]
    level = [ring_r[k] - (ring_r[k + 1] if k < layers else 0.0) for k in range(layers + 1)]
    return [dict(angle_extent=diameter * edges[k], radiance=level[k] / level[0],
                 energy=level[k] * edges[k] ** 2) for k in range(layers + 1)]


def total_light(diameter, csr, layers=AUREOLES):
    """Total light of a sun relative to a plain PxrDistantLight of the same intensity and diameter."""
    return sum(l["radiance"] * _cone(l["angle_extent"] / 2.0)
               for l in sun_layers(diameter, csr, layers)) / _cone(diameter / 2.0)


def _disk_beyond(u):
    """Share of a uniform disk of radius 1 beyond a line at distance u from its center."""
    if u <= -1.0:
        return 1.0
    if u >= 1.0:
        return 0.0
    return (math.acos(u) - u * math.sqrt(1.0 - u * u)) / math.pi


def shadow_edge(layers_or_shape, offsets):
    """
    Light received behind a straight occluder edge, for each angular offset (deg) from
    the geometric shadow line (negative = lit side): the penumbra profile, 1 = fully lit.
    `layers_or_shape`: the output of sun_layers() (uniform disks, exact), or a Sunshape
    (continuous profile, integrated over thin rings).
    """
    if not isinstance(layers_or_shape, Sunshape):
        disks = [(l["angle_extent"] / 2.0, l["energy"]) for l in layers_or_shape]
        total = sum(e for _, e in disks) or 1.0
        return [sum(e * _disk_beyond(s / r) for r, e in disks) / total for s in offsets]
    shape, n = layers_or_shape, 400
    rings = [(shape.outer * (i + 0.5) / n, shape.energy(shape.outer * i / n, shape.outer * (i + 1) / n))
             for i in range(n)]
    total = sum(e for _, e in rings) or 1.0
    out = []
    for s in offsets:
        f = 0.0
        for r, e in rings:
            if s <= -r:
                f += e
            elif s < r:
                f += e * math.acos(s / r) / math.pi
        out.append(f / total)
    return out


# --------------------------------------------------------------------------- #
#  Maya: the sun light and its aureole lights
# --------------------------------------------------------------------------- #
#  Everything is a connection, evaluated by Maya like keyframes: a parent
#  constraint and a visibility connection on the transforms, and one expression
#  that drives the aureole lights' parameters from the sun light. No callback and
#  nothing to run before a render. Not RenderMan pattern nodes: on a light
#  parameter RenderMan would take them as a pattern, which a light's intensity or
#  angleExtent does not take (and XPU only runs OSL patterns).

_LIGHT_TYPE = "PxrDistantLight"
SUN_NAME = "PxrDistant_sun"
VIEWPORT_ATTR = "aureoleViewportVisibility"   # on the sun shape -> lodVisibility of the aureole shapes
CSR_ATTR = "circumsolarRatio"
SPEC_ATTR = "aureoleSpecular"            # on the sun shape: aureole specular = sun specular x this
LINK_ATTR = "pbSunMaster"                # message, on each aureole transform
LAYER_ATTR = "pbSunLayer"                # 1, 2... on the aureole transforms
EXPR_SUFFIX = "_pbSunExpression"
# sun light parameters the aureole lights copy (when the light has them)
COPY_ATTRS = ("exposure", "lightColor", "enableTemperature", "temperature", "diffuse", "specular",
              "enableShadows", "shadowColor", "shadowDistance", "shadowFalloff", "shadowFalloffGamma",
              "traceLightPaths", "thinShadow", "visibleInRefractionPath", "cheapCaustics",
              "fixedSampleCount", "importanceMultiplier", "emissionFocus", "emissionFocusTint",
              "lightPrimaryVisibility", "sphericalAreaNormalization")     # the last one: RenderMan 28+
STRING_ATTRS = ("lightGroup", "cheapCausticsExcludeGroup")   # copied when updating (no expression)


def _cmds():
    from maya import cmds
    return cmds


def _has(node, attr):
    return _cmds().attributeQuery(attr, node=node, exists=True)


def _shape(node):
    """PxrDistantLight shape of a transform or shape (long name), or None."""
    cmds = _cmds()
    if not node or not cmds.objExists(node):
        return None
    if cmds.nodeType(node) == _LIGHT_TYPE:
        return cmds.ls(node, long=True)[0]
    shapes = cmds.listRelatives(node, shapes=True, type=_LIGHT_TYPE, fullPath=True) or []
    return shapes[0] if shapes else None


def _transform(shape):
    return _cmds().listRelatives(shape, parent=True, fullPath=True)[0]


def _short(node):
    return _cmds().ls(node)[0]


def _get(plug):
    v = _cmds().getAttr(plug)
    return v[0] if isinstance(v, list) and v and isinstance(v[0], tuple) else v


def is_sun(node):
    shape = _shape(node)
    return bool(shape) and _has(shape, CSR_ATTR)


def is_aureole(node):
    shape = _shape(node)
    return bool(shape) and _has(_transform(shape), LINK_ATTR)


def list_suns():
    """Sun lights of the scene (transform names)."""
    cmds = _cmds()
    return sorted(_short(_transform(s)) for s in cmds.ls(type=_LIGHT_TYPE, long=True) or []
                  if _has(s, CSR_ATTR))


def sun_of(node):
    """Sun transform of a sun or aureole light, else None."""
    shape = _shape(node)
    if not shape:
        return None
    if _has(shape, CSR_ATTR):
        return _transform(shape)
    tf = _transform(shape)
    if _has(tf, LINK_ATTR):
        src = _cmds().listConnections(tf + "." + LINK_ATTR, source=True, destination=False) or []
        return _cmds().ls(src[0], long=True)[0] if src else None
    return None


def aureoles(sun):
    """Aureole (transform, shape) pairs of a sun, aureole1 first."""
    cmds = _cmds()
    tf_sun = _transform(_shape(sun))
    out = []
    for tf in cmds.listConnections(tf_sun + ".message", source=False, destination=True) or []:
        tf = cmds.ls(tf, long=True)[0]
        if _has(tf, LINK_ATTR) and _shape(tf):
            out.append((cmds.getAttr(tf + "." + LAYER_ATTR), tf, _shape(tf)))
    return [(tf, sh) for _, tf, sh in sorted(out)]


def sun_settings(sun):
    """(diameter, csr, aureole lights) of a sun, as in the scene."""
    shape = _shape(sun)
    return _get(shape + ".angleExtent"), _get(shape + "." + CSR_ATTR), len(aureoles(shape))


def selected_light():
    """First PxrDistantLight of the selection, as its sun if it belongs to one."""
    for n in _cmds().ls(selection=True, long=True) or []:
        if _shape(n):
            return sun_of(n) or _transform(_shape(n))
    return None


GROUP_NAME = "sun_grp"


def _aureole_name(sun_tf, index):
    """PxrDistant_sun -> PxrDistant_aureole1; PxrDistant_sun2 -> PxrDistant_aureole1_2."""
    name = sun_tf.split("|")[-1]
    if name.startswith(SUN_NAME):
        suffix = name[len(SUN_NAME):].lstrip("_")
        return "PxrDistant_aureole%d%s" % (index, "_" + suffix if suffix else "")
    return "%s_aureole%d" % (name, index)


def _new_light(name):
    """New PxrDistantLight named `name` (transform) and `name`Shape. Returns the long transform name."""
    cmds = _cmds()
    created = cmds.shadingNode(_LIGHT_TYPE, asLight=True)
    tf = created if cmds.nodeType(created) == "transform" else _transform(created)
    tf = cmds.rename(tf, name)
    _name_shape(tf)
    return cmds.ls(tf, long=True)[0]


def _name_shape(tf):
    """Shape named after its transform (PxrDistant_sun -> PxrDistant_sunShape)."""
    cmds = _cmds()
    shape = _shape(tf)
    want = tf.split("|")[-1] + "Shape"
    if shape and shape.split("|")[-1] != want:
        cmds.rename(shape, want)


def _rename_sun(tf):
    """Sun transform and shape -> PxrDistant_sun (or PxrDistant_sun1...)."""
    cmds = _cmds()
    tf = cmds.rename(tf, SUN_NAME)
    _name_shape(tf)
    return cmds.ls(tf, long=True)[0]


def _new_aureole(sun_tf, index):
    cmds = _cmds()
    tf = _new_light(_aureole_name(sun_tf, index))
    parent = cmds.listRelatives(sun_tf, parent=True, fullPath=True)
    if parent:                                                  # next to its sun (in sun_grp)
        tf = cmds.ls(cmds.parent(tf, parent[0])[0], long=True)[0]
    cmds.addAttr(tf, longName=LINK_ATTR, attributeType="message", hidden=True)
    cmds.addAttr(tf, longName=LAYER_ATTR, attributeType="long", defaultValue=index, hidden=True)
    cmds.connectAttr(sun_tf + ".message", tf + "." + LINK_ATTR)
    cmds.parentConstraint(sun_tf, tf, maintainOffset=False)        # same orientation, same place
    cmds.connectAttr(sun_tf + ".visibility", tf + ".visibility", force=True)
    shape, sun_shape = _shape(tf), _shape(sun_tf)
    if _has(sun_shape, VIEWPORT_ATTR):
        cmds.connectAttr(sun_shape + "." + VIEWPORT_ATTR, shape + ".lodVisibility", force=True)
    return tf, shape


def visibility_connected(sun):
    """True when every aureole light's visibility follows the sun's."""
    cmds = _cmds()
    tf_sun = _short(_transform(_shape(sun)))
    lights = aureoles(sun)
    return bool(lights) and all(
        (cmds.listConnections(tf + ".visibility", source=True, destination=False) or [None])[0] == tf_sun
        for tf, _ in lights)


def connect_visibility(sun, on=True):
    """Connect (or free) the aureole lights' visibility to the sun light's. One undo step."""
    cmds = _cmds()
    tf_sun = _transform(_shape(sun))
    cmds.undoInfo(openChunk=True, chunkName="pbSun_visibility")
    try:
        for tf, _ in aureoles(sun):
            plug = tf + ".visibility"
            for src in cmds.listConnections(plug, source=True, destination=False, plugs=True) or []:
                cmds.disconnectAttr(src, plug)
            if on:
                cmds.connectAttr(tf_sun + ".visibility", plug, force=True)
            else:
                cmds.setAttr(plug, cmds.getAttr(tf_sun + ".visibility"))
    finally:
        cmds.undoInfo(closeChunk=True)


def _plugs(node, attr):
    """Scalar plugs of an attribute: itself, or its children for a color."""
    children = _cmds().attributeQuery(attr, node=node, listChildren=True) or []
    return children or [attr]


def expression_text(sun_shape, aureole_shapes):
    """
    MEL expression that drives the aureole lights from the sun light. Same closed form
    as sun_layers(), unrolled for len(aureole_shapes) rings.
    """
    s = _short(sun_shape)
    n = len(aureole_shapes)
    q = (BUIE_AUREOLE_MRAD / BUIE_DISK_MRAD) ** (1.0 / n)
    lines = [
        "// Physically Based Sun (pb_renderman): %d aureole lights of %s, Buie sunshape." % (n, s),
        "// Do not edit: rebuilt by the Sun & Sky tab.",
        "float $c = min(max(%s.%s, %.6f), %g);" % (s, CSR_ATTR, _MIN_CSR, MAX_CSR),
        "float $q = %.10g;                       // ring ratio" % q,
        "float $p = 2.2 * log(0.52 * $c) * pow($c, 0.43) + 1.9;   // aureole slope + 2",
        "float $t[];                             // ring edges, Buie mrad, ^p",
        "float $e[];                             // ring energies",
        "int $i;",
        "for ($i = 0; $i <= %d; $i++) $t[$i] = pow(%g * pow($q, $i), $p);" % (n, BUIE_DISK_MRAD),
        "for ($i = 1; $i <= %d; $i++) {" % n,
        "    if (abs($p) > 0.0001) $e[$i] = $c * ($t[$i] - $t[$i - 1]) / ($t[%d] - $t[0]);" % n,
        "    else $e[$i] = $c / %d;" % n,
        "}",
        "float $r[];                             // average radiance of each ring",
        "$r[0] = 1.0 - $c;",
        "for ($i = 1; $i <= %d; $i++) $r[$i] = $e[$i] / (pow($q, 2 * $i) - pow($q, 2 * $i - 2));" % n,
        "$r[%d] = 0.0;" % (n + 1),
        "float $k[];                             // aureole radiance / sun radiance",
        "for ($i = 1; $i <= %d; $i++) $k[$i] = ($r[$i] - $r[$i + 1]) / ($r[0] - $r[1]);" % n,
    ]
    norm = _has(sun_shape, "areaNormalize")
    if norm:   # normalized lights: intensity per light, not per solid angle
        lines.append("if (%s.areaNormalize) for ($i = 1; $i <= %d; $i++) $k[$i] = $k[$i] * pow($q, 2 * $i);"
                     % (s, n))
    spec = _has(sun_shape, SPEC_ATTR) and _has(sun_shape, "specular")
    copied = [plug for attr in COPY_ATTRS if _has(sun_shape, attr) and not (spec and attr == "specular")
              for plug in _plugs(sun_shape, attr)]
    for k, shape in enumerate(aureole_shapes, 1):
        a = _short(shape)
        lines += ["",
                  "%s.angleExtent = %s.angleExtent * pow($q, %d);" % (a, s, k),
                  "%s.intensity = %s.intensity * $k[%d];" % (a, s, k)]
        if norm:
            lines.append("%s.areaNormalize = %s.areaNormalize;" % (a, s))
        if spec:
            lines.append("%s.specular = %s.specular * %s.%s;" % (a, s, s, SPEC_ATTR))
        lines += ["%s.%s = %s.%s;" % (a, plug, s, plug) for plug in copied]
    return "\n".join(lines)


def _expression(sun_shape):
    for e in _cmds().listConnections(sun_shape, type="expression", source=False, destination=True) or []:
        if EXPR_SUFFIX in e:
            return e
    return None


def _set_aureole_count(shape, count):
    """Create or delete aureole lights, then rebuild the expression and copy the text settings."""
    cmds = _cmds()
    tf = _transform(shape)
    existing = aureoles(shape)
    free_visibility = bool(existing) and not visibility_connected(shape)
    expr = _expression(shape)
    if expr:
        cmds.delete(expr)
    if len(existing) > count:
        cmds.delete([t for t, _ in existing[count:]])
    for k in range(len(existing) + 1, count + 1):
        _new_aureole(tf, k)
    shapes = [sh for _, sh in aureoles(shape)]
    _copy_strings(shape)
    if shapes:                                       # 0 aureole lights: nothing to drive
        cmds.expression(string=expression_text(shape, shapes), name=_short(tf) + EXPR_SUFFIX,
                        alwaysEvaluate=False, unitConversion="none")
    if free_visibility:
        connect_visibility(shape, False)


def _copy_strings(shape):
    """Light group and other text settings: the aureole lights take the sun light's."""
    cmds = _cmds()
    for _, sh in aureoles(shape):
        for a in STRING_ATTRS:
            if _has(sh, a) and _has(shape, a):
                value = cmds.getAttr(shape + "." + a) or ""
                if (cmds.getAttr(sh + "." + a) or "") != value:
                    cmds.setAttr(sh + "." + a, value, type="string")


def _keep_total(shape, old_total, new_total):
    """Scale the sun light's intensity so that the total light stays the same."""
    cmds = _cmds()
    plug = shape + ".intensity"
    if new_total > 0 and not cmds.listConnections(plug, source=True, destination=False):
        cmds.setAttr(plug, _get(plug) * old_total / new_total)


def update_sun(sun, diameter=None, csr=None, aureole_lights=None, keep_total=True):
    """
    Apply settings to a sun (None = unchanged); a new number of aureole lights
    rebuilds them. With keep_total, the sun light's intensity is adjusted so that the
    total light stays the same (in the channel box, the CSR changes without that).
    One undo step.
    """
    cmds = _cmds()
    shape = _shape(sun)
    if not shape or not _has(shape, CSR_ATTR):
        raise ValueError("%s is not a sun" % sun)
    d0, c0, n0 = sun_settings(shape)
    d = d0 if diameter is None else float(diameter)
    c = c0 if csr is None else min(max(float(csr), 0.0), MAX_CSR)
    n = n0 if aureole_lights is None else int(min(max(aureole_lights, 0), MAX_AUREOLES))
    cmds.undoInfo(openChunk=True, chunkName="pbSun_update")
    try:
        if d != d0:
            cmds.setAttr(shape + ".angleExtent", d)
        if c != c0:
            cmds.setAttr(shape + "." + CSR_ATTR, c)
        new_attr = _add_spec_attr(shape)
        if n != len(aureoles(shape)) or (n and (new_attr or not _expression(shape))):
            _set_aureole_count(shape, n)
        else:
            _copy_strings(shape)
        _add_viewport_attr(shape)
        if keep_total:
            _keep_total(shape, total_light(d0, c0, n0), total_light(d, c, n))
    finally:
        cmds.undoInfo(closeChunk=True)
    return _transform(shape)


def _add_spec_attr(shape):
    """Sun shape attribute Aureole Specular (0-1, default 1): the aureole lights' specular is
    the sun's times it. Lower it to keep the soft aureole in the diffuse lighting but a
    crisp sun highlight. Returns True when it was just added (the expression must use it)."""
    cmds = _cmds()
    if _has(shape, SPEC_ATTR) or not _has(shape, "specular"):
        return False
    cmds.addAttr(shape, longName=SPEC_ATTR, niceName="Aureole Specular", attributeType="double",
                 minValue=0.0, maxValue=1.0, defaultValue=1.0)
    cmds.setAttr(shape + "." + SPEC_ATTR, keyable=True)
    return True


def _add_viewport_attr(shape):
    """Sun shape attribute (off by default) driving the aureole shapes' lodVisibility:
    hides them in the viewport only, they still render."""
    cmds = _cmds()
    if not _has(shape, VIEWPORT_ATTR):
        cmds.addAttr(shape, longName=VIEWPORT_ATTR, niceName="Aureole Viewport Visibility",
                     attributeType="bool", defaultValue=False)
        cmds.setAttr(shape + "." + VIEWPORT_ATTR, keyable=True)
    for _, sh in aureoles(shape):
        plug = sh + ".lodVisibility"
        src = cmds.listConnections(plug, source=True, destination=False, plugs=True) or []
        if not src or src[0].split(".")[-1] != VIEWPORT_ATTR:
            cmds.connectAttr(shape + "." + VIEWPORT_ATTR, plug, force=True)


def _normalize(shape):
    """Turn on Normalize (areaNormalize), so that changing the angleExtent keeps the light's
    total (RenderMan's reference: 0.53 deg). The intensity is converted so that the light
    does not change now: normalized, intensity is the total of a 0.53 deg light."""
    cmds = _cmds()
    if not _has(shape, "areaNormalize") or cmds.getAttr(shape + ".areaNormalize"):
        return
    if cmds.listConnections(shape + ".intensity", source=True, destination=False):
        return                         # driven or animated intensity: can't convert, leave it as is
    angle = cmds.getAttr(shape + ".angleExtent")
    cmds.setAttr(shape + ".areaNormalize", 1)
    if _has(shape, "sphericalAreaNormalization"):
        cmds.setAttr(shape + ".sphericalAreaNormalization", 0)       # reference 0.53 deg
    if angle > 0:
        factor = _cone(angle / 2.0) / _cone(SUN_DIAMETER / 2.0)
        cmds.setAttr(shape + ".intensity", cmds.getAttr(shape + ".intensity") * factor)


def make_sun(light, csr=DEFAULT_CSR, aureole_lights=AUREOLES, rename=True):
    """
    Turn a PxrDistantLight into a sun: renamed PxrDistant_sun, a Circumsolar Ratio
    attribute on its shape, and its aureole lights. Its intensity is lowered so that
    the total light does not change. One undo step. Returns the sun transform.
    """
    cmds = _cmds()
    shape = _shape(light)
    if not shape:
        raise ValueError("%s is not a PxrDistantLight" % light)
    if is_aureole(shape):
        raise ValueError("%s is an aureole light: pick its sun" % light)
    if _has(shape, CSR_ATTR):
        return update_sun(shape, csr=csr, aureole_lights=aureole_lights)
    cmds.undoInfo(openChunk=True, chunkName="pbSun_make")
    try:
        tf = _transform(shape)
        if rename and not tf.split("|")[-1].startswith(SUN_NAME):
            tf = _rename_sun(tf)
            shape = _shape(tf)
        if not cmds.listRelatives(tf, parent=True):              # at the root: sun_grp holds the sun
            grp = cmds.group(empty=True, name=GROUP_NAME)        # and its aureoles; at the origin
            tf = cmds.ls(cmds.parent(tf, grp)[0], long=True)[0]
            shape = _shape(tf)
        cmds.addAttr(shape, longName=CSR_ATTR, niceName="Circumsolar Ratio (CSR)",
                     attributeType="double", minValue=0.0, maxValue=MAX_CSR, defaultValue=DEFAULT_CSR)
        cmds.setAttr(shape + "." + CSR_ATTR, keyable=True)
        cmds.setAttr(shape + "." + CSR_ATTR, 0.0)          # plain light: the starting point
        _normalize(shape)                                  # the angleExtent changes size, not total
        _add_viewport_attr(shape)
        if _has(shape, "lightGroup") and not cmds.getAttr(shape + ".lightGroup"):
            cmds.setAttr(shape + ".lightGroup", LIGHT_GROUP, type="string")
        update_sun(shape, csr=csr, aureole_lights=aureole_lights)
    finally:
        cmds.undoInfo(closeChunk=True)
    return tf


def create_sun(csr=DEFAULT_CSR, aureole_lights=AUREOLES, diameter=SUN_DIAMETER):
    """New PxrDistant_sun (RenderMan's defaults, aimed down at an angle) with its aureole lights."""
    cmds = _cmds()
    cmds.undoInfo(openChunk=True, chunkName="pbSun_create")
    try:
        tf = _new_light(SUN_NAME)
        cmds.setAttr(tf + ".rotate", -50, 30, 0)
        cmds.setAttr(_shape(tf) + ".angleExtent", float(diameter))
        sun = make_sun(tf, csr, aureole_lights)
        cmds.select(sun)
    finally:
        cmds.undoInfo(closeChunk=True)
    return sun


def remove_sun(sun):
    """Back to a plain PxrDistantLight (same total light): delete the aureole lights and the expression."""
    cmds = _cmds()
    shape = _shape(sun)
    if not shape or not _has(shape, CSR_ATTR):
        return
    cmds.undoInfo(openChunk=True, chunkName="pbSun_remove")
    try:
        d, c, n = sun_settings(shape)
        _keep_total(shape, total_light(d, c, n), 1.0)
        expr = _expression(shape)
        cmds.delete(([expr] if expr else []) + [tf for tf, _ in aureoles(shape)])
        for a in (CSR_ATTR, VIEWPORT_ATTR, SPEC_ATTR):
            if _has(shape, a):
                cmds.deleteAttr(shape + "." + a)
    finally:
        cmds.undoInfo(closeChunk=True)


# --------------------------------------------------------------------------- #
#  Shadow preview, pure Python
# --------------------------------------------------------------------------- #

PREVIEW_SKY = 0.04     # skylight in the shadow, relative to the sun (low, to read the penumbra)


def shadow_preview(layers, width, height, span, sky=PREVIEW_SKY):
    """
    Top view of the shadow of a straight edge that rises from the ground (contact, on
    the left) to a height h on the right, sun overhead along the edge: the penumbra
    widens with the distance to the occluder, from contact to far. Returns rows of
    8-bit display values (sRGB), lit side on top. `span` (deg): angle shown at the
    right edge, above and below the shadow line.
    """
    n = 256
    offsets = [-span * 1.6 + 3.2 * span * i / (n - 1) for i in range(n)]
    lut = shadow_edge(layers, offsets)
    step = (n - 1) / (3.2 * span)

    def lit(angle):
        x = (angle + span * 1.6) * step
        if x <= 0:
            return lut[0]
        if x >= n - 1:
            return lut[-1]
        i = int(x)
        return lut[i] + (lut[i + 1] - lut[i]) * (x - i)

    srgb = [int(round(255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055)))
            for v in (i / 1023.0 for i in range(1024))]

    tan_span = math.tan(math.radians(span))
    rows = []
    for y in range(height):
        g = (y + 0.5) / height * 2.0 - 1.0            # ground position, -1 (lit) .. 1 (shadow)
        row = bytearray(width)
        for x in range(width):
            h = (x + 0.5) / width                      # occluder height: 0 (contact) .. 1 (far)
            angle = math.degrees(math.atan2(g * tan_span, h))
            row[x] = srgb[int((lit(angle) + sky) / (1.0 + sky) * 0.9 * 1023)]
        rows.append(bytes(row))
    return rows


# --------------------------------------------------------------------------- #
#  UI: the Sun & Sky tab of the pb_renderman window
# --------------------------------------------------------------------------- #

def build_tab(QtCore, QtGui, QtWidgets, reset_label=None):
    """
    Returns the Sun & Sky tab widget. The Qt modules and the click-to-reset label class
    come from pb_renderman.
    """
    import traceback

    def plot_span(diameter, csr):
        shape = Sunshape(diameter, csr)
        return max(shape.outer if csr > 0 else shape.disk * 2, shape.disk * 2) * 1.05

    class ProfilePlot(QtWidgets.QWidget):
        """Shadow edge behind a straight occluder: plain PxrDistantLight vs sun."""
        STOPS = 12          # y axis: light received, in stops below full sun

        def __init__(self, parent=None):
            super(ProfilePlot, self).__init__(parent)
            self.setMinimumHeight(170)
            self.curves = []
            self.span = 1.0
            self.setToolTip("Light received across a shadow edge (straight occluder).\n"
                            "Gray: a plain PxrDistantLight of the same diameter (even ramp).\n"
                            "Orange: this sun (crisp core and long soft tail).\n"
                            "Dashed: the exact Buie profile that the lights approximate.\n"
                            "Y: light received, in stops below the full sun (0 = fully lit,\n"
                            "-12 = 1/4096): the eye and the camera see light in stops.\n"
                            "X: angle from the geometric shadow line (deg). Multiply by the\n"
                            "occluder-to-ground distance (in radians) for the width on the ground.")

        def set_params(self, diameter, csr, n):
            self.span = plot_span(diameter, csr)
            k = 121
            xs = [-self.span + 2 * self.span * i / (k - 1) for i in range(k)]
            plain = shadow_edge([dict(angle_extent=diameter, energy=1.0)], xs)
            stack = shadow_edge(sun_layers(diameter, csr, n), xs)
            exact = shadow_edge(Sunshape(diameter, csr), xs) if csr > 0 else stack
            self.curves = [(xs, plain, QtGui.QColor("#8a8a8a"), False),
                           (xs, exact, QtGui.QColor("#d0d0d0"), True),
                           (xs, stack, QtGui.QColor("#e8a33d"), False)]
            self.update()

        def paintEvent(self, _event):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            r = self.rect().adjusted(46, 8, -34, -36)
            p.fillRect(self.rect(), QtGui.QColor("#222"))
            p.setPen(QtGui.QColor("#444"))
            p.drawRect(r)
            f = p.font()
            f.setPointSizeF(max(f.pointSizeF() - 1, 7))
            p.setFont(f)
            # axis titles
            p.setPen(QtGui.QColor("#bbb"))
            p.save()
            p.translate(10, r.center().y())
            p.rotate(-90)
            p.drawText(QtCore.QRectF(-r.height() / 2.0, -8, r.height(), 16), QtCore.Qt.AlignCenter,
                       "light received (stops)")
            p.restore()
            p.drawText(QtCore.QRectF(r.left(), r.bottom() + 18, r.width(), 16), QtCore.Qt.AlignCenter,
                       "angle from the shadow line (deg)   lit ←  → shadow")
            stops = self.STOPS
            to_y = lambda v: r.top() + min(-math.log(max(v, 1e-12), 2), stops) / stops * r.height()
            for st in range(0, stops + 1, 2):
                y = r.top() + st / float(stops) * r.height()
                p.setPen(QtGui.QColor("#333"))
                p.drawLine(QtCore.QPointF(r.left() + 1, y), QtCore.QPointF(r.right() - 1, y))
                p.setPen(QtGui.QColor("#999"))
                p.drawText(QtCore.QRectF(r.left() - 34, y - 8, 30, 16),
                           QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, "%d" % -st)
            for v in (-self.span, -self.span / 2, 0.0, self.span / 2, self.span):
                x = r.left() + (v + self.span) / (2 * self.span) * r.width()
                p.setPen(QtGui.QColor("#333"))
                p.drawLine(QtCore.QPointF(x, r.top() + 1), QtCore.QPointF(x, r.bottom() - 1))
                p.setPen(QtGui.QColor("#999"))
                p.drawText(QtCore.QRectF(x - 40, r.bottom() + 3, 80, 16), QtCore.Qt.AlignCenter,
                           ("%+.2f°" % v) if v else "0")
            for xs, ys, color, dashed in self.curves:
                pen = QtGui.QPen(color, 1.3 if dashed else 2.0)
                if dashed:
                    pen.setStyle(QtCore.Qt.DashLine)
                p.setPen(pen)
                path = QtGui.QPainterPath()
                for i, (x, y) in enumerate(zip(xs, ys)):
                    pt = QtCore.QPointF(r.left() + (x + self.span) / (2 * self.span) * r.width(), to_y(y))
                    path.moveTo(pt) if i == 0 else path.lineTo(pt)
                p.drawPath(path)
            # legend
            items = (("PxrDistantLight", "#8a8a8a", False), ("Buie profile", "#d0d0d0", True),
                     ("this sun", "#e8a33d", False))
            fm = p.fontMetrics()
            lw = 26 + max(fm.horizontalAdvance(t) if hasattr(fm, "horizontalAdvance") else fm.width(t)
                          for t, _, _ in items)
            box = QtCore.QRectF(r.right() - lw - 8, r.top() + 6, lw + 4, 16 * len(items) + 6)
            p.fillRect(box, QtGui.QColor(34, 34, 34, 220))
            for i, (text, color, dashed) in enumerate(items):
                y = box.top() + 11 + 16 * i
                pen = QtGui.QPen(QtGui.QColor(color), 1.3 if dashed else 2.0)
                if dashed:
                    pen.setStyle(QtCore.Qt.DashLine)
                p.setPen(pen)
                p.drawLine(QtCore.QPointF(box.left() + 4, y), QtCore.QPointF(box.left() + 20, y))
                p.setPen(QtGui.QColor("#ccc"))
                p.drawText(QtCore.QRectF(box.left() + 24, y - 8, lw, 16),
                           QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, text)
            p.end()

    class ShadowPreview(QtWidgets.QWidget):
        """Top view of the shadow of this sun."""
        W, H = 600, 90

        def __init__(self, parent=None):
            super(ShadowPreview, self).__init__(parent)
            self.setMinimumHeight(self.H + 20)
            self.image = None
            self.setToolTip("Top view of the shadow of a straight edge rising from the ground: contact\n"
                            "on the left, far from the ground on the right (where the penumbra seen\n"
                            "from the shadow line spans half the aureole). Lit ground on top.\n"
                            "Skylight in the shadow: %d %% of the sun (less than a real sky, for\n"
                            "contrast). Display sRGB." %
                            round(PREVIEW_SKY * 100))

        def set_params(self, diameter, csr, n):
            span = max(diameter * 2.0, plot_span(diameter, csr) * 0.5)   # penumbra and most of the tail
            data = b"".join(shadow_preview(sun_layers(diameter, csr, n), self.W, self.H, span))
            self.image = QtGui.QImage(data, self.W, self.H, self.W, QtGui.QImage.Format_Grayscale8).copy()
            self.update()

        def paintEvent(self, _event):
            p = QtGui.QPainter(self)
            p.fillRect(self.rect(), QtGui.QColor("#222"))
            if self.image is None:
                return
            target = QtCore.QRect(0, 0, self.width(), self.height() - 18)
            p.drawImage(target, self.image)
            f = p.font()
            f.setPointSizeF(max(f.pointSizeF() - 1, 7))
            p.setFont(f)
            p.setPen(QtGui.QColor("#999"))
            p.drawText(QtCore.QRect(0, target.bottom() + 2, self.width(), 16),
                       QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, "Shadow: contact")
            p.drawText(QtCore.QRect(0, target.bottom() + 2, self.width(), 16),
                       QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, "far from the ground")
            p.end()

    def label(text, reset_fn, controls, default_text):
        if reset_label:
            return reset_label(text, reset_fn, controls, default_text)
        return QtWidgets.QLabel(text)

    class LightTab(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super(LightTab, self).__init__(parent)
            self._loading = False
            top = QtWidgets.QVBoxLayout(self)
            top.addWidget(self._build_hdri())
            sun_box = QtWidgets.QGroupBox("Physically Based Sun")
            top.addWidget(sun_box, 1)
            v = QtWidgets.QVBoxLayout(sun_box)
            intro = QtWidgets.QLabel(
                "A PxrDistantLight with the circumsolar aureole of the real sun (Buie sunshape): crisp "
                "contact shadows and a long soft tail, instead of the even ramp of angleExtent. Aureole "
                "lights follow the sun light. RIS and XPU. Use a sky without its sun: an HDRI that "
                "contains the sun already has its aureole.")
            intro.setWordWrap(True)
            v.addWidget(intro)

            row = QtWidgets.QHBoxLayout()
            self.suns = QtWidgets.QComboBox()
            self.suns.setToolTip("Sun lights of the scene (PxrDistantLights with a circumsolar ratio).\n"
                                 "Changes below apply to it at once.")
            self.suns.currentIndexChanged.connect(lambda *_: self._load())
            row.addWidget(QtWidgets.QLabel("Sun:"))
            row.addWidget(self.suns, 1)
            b = QtWidgets.QPushButton("Refresh")
            b.setToolTip("Rescan the scene; picks the sun of the selection if any")
            b.clicked.connect(lambda *_: self.refresh(pick_selection=True))
            row.addWidget(b)
            v.addLayout(row)

            brow = QtWidgets.QHBoxLayout()
            self.create_btn = QtWidgets.QPushButton("Create Sun")
            self.create_btn.setToolTip("New %s with its aureole lights, from the values below.\n"
                                       "One sun per scene: if there is one already, selects it." % SUN_NAME)
            self.create_btn.clicked.connect(lambda *_: self._create(False))
            self.add_btn = QtWidgets.QPushButton("Add Aureole to Selected Light")
            self.add_btn.setToolTip("Turn the selected PxrDistantLight into a sun: renamed %s,\n"
                                    "a Circumsolar Ratio attribute, aureole lights that follow it.\n"
                                    "Its intensity is lowered: same total light." % SUN_NAME)
            self.add_btn.clicked.connect(lambda *_: self._create(True))
            self.remove_btn = QtWidgets.QPushButton("Remove Aureole")
            self.remove_btn.setToolTip("Delete the aureole lights and the expression of this sun:\n"
                                       "a plain PxrDistantLight again, with the same total light.")
            self.remove_btn.clicked.connect(lambda *_: self._remove())
            self.vis_btn = QtWidgets.QPushButton("Connect Visibility")
            self.vis_btn.setCheckable(True)
            self.vis_btn.setToolTip("On: hiding the sun light hides its aureole lights too (their visibility\n"
                                    "is connected to the sun's). Off: the aureole lights can be hidden\n"
                                    "on their own, e.g. to compare with the plain sun.")
            self.vis_btn.toggled.connect(self._visibility)
            for w in (self.create_btn, self.add_btn, self.remove_btn, self.vis_btn):
                brow.addWidget(w)
            v.addLayout(brow)

            form = QtWidgets.QFormLayout()
            form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldsStayAtSizeHint)
            self.diameter = QtWidgets.QDoubleSpinBox()
            self.diameter.setDecimals(3)
            self.diameter.setRange(0.001, 20.0)
            self.diameter.setSingleStep(0.05)
            self.diameter.setValue(SUN_DIAMETER)
            self.diameter.setKeyboardTracking(False)
            self.diameter.setFixedWidth(90)
            self.diameter.setToolTip("The sun light's angleExtent: angular diameter of the solar disk\n"
                                     "(deg). Real sun: 0.53. The aureole scales with it.")
            form.addRow(label("Sun diameter (deg):", lambda: self.diameter.setValue(SUN_DIAMETER),
                              [self.diameter], "%g" % SUN_DIAMETER), self.diameter)
            crow = QtWidgets.QHBoxLayout()
            self.csr = QtWidgets.QDoubleSpinBox()
            self.csr.setDecimals(3)
            self.csr.setRange(0.0, MAX_CSR)
            self.csr.setSingleStep(0.01)
            self.csr.setValue(DEFAULT_CSR)
            self.csr.setToolTip("Circumsolar ratio: share of the sun's energy in the aureole.\n"
                                "0 = plain PxrDistantLight. Clear sky 0.02-0.05, hazy 0.1-0.2,\n"
                                "very hazy 0.3-0.4 (Buie's measurements). Above %g: beyond the\n"
                                "measured data, for art direction. Type any value up to %g, Enter.\n"
                                "Changed here, the total light stays the same; changed in the\n"
                                "channel box, the aureole is added on top." % (MEASURED_CSR, MAX_CSR))
            self.csr.setKeyboardTracking(False)          # typed values apply on Enter / leaving the field
            self.csr.setFixedWidth(90)
            crow.addWidget(self.csr)
            self.preset = QtWidgets.QComboBox()
            self.preset.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
            for text, value in CSR_PRESETS:
                self.preset.addItem("%s (%g)%s" % (text, value, " *" if value > MEASURED_CSR else ""), value)
            self.preset.addItem("Custom", None)
            self.preset.setToolTip("Sky presets for the circumsolar ratio. Custom: a value typed by hand.\n"
                                   "* beyond Buie's measurements (art direction)")
            self.preset.activated.connect(self._preset)
            crow.addWidget(self.preset)
            crow.addStretch(1)
            form.addRow(label("Circumsolar ratio:", lambda: self.csr.setValue(DEFAULT_CSR),
                              [self.csr], "%g" % DEFAULT_CSR), crow)
            self.count = QtWidgets.QSpinBox()
            self.count.setRange(0, MAX_AUREOLES)
            self.count.setValue(AUREOLES)
            self.count.setFixedWidth(90)
            self.count.setToolTip("Aureole lights, on top of the sun light (0-%d).\n"
                                  "0: the sun light alone, a plain PxrDistantLight (the CSR has no\n"
                                  "effect). 2 is usually enough; more follows the profile more closely.\n"
                                  "Cost: about the same rays (one light is picked per sample)." % MAX_AUREOLES)
            form.addRow(label("Aureole lights:", lambda: self.count.setValue(AUREOLES),
                              [self.count], "%d" % AUREOLES), self.count)
            self.viewport = QtWidgets.QCheckBox("Show aureole lights in the viewport")
            self.viewport.setChecked(False)
            self.viewport.setToolTip("Aureole Viewport Visibility (on the sun light's shape): drives the\n"
                                     "LOD Visibility of the aureole light shapes. Off: only the sun light\n"
                                     "shows in the viewport; the aureole lights still render.")
            self.viewport.toggled.connect(self._viewport)
            form.addRow(label("Viewport:", lambda: self.viewport.setChecked(False), [self.viewport], "off"),
                        self.viewport)
            self.spec = QtWidgets.QDoubleSpinBox()
            self.spec.setDecimals(2)
            self.spec.setRange(0.0, 1.0)
            self.spec.setSingleStep(0.1)
            self.spec.setValue(1.0)
            self.spec.setKeyboardTracking(False)
            self.spec.setFixedWidth(90)
            self.spec.setToolTip("Aureole Specular (on the sun light's shape): the aureole lights' specular\n"
                                 "is the sun's times this. 1: physical (the aureole also shows in the\n"
                                 "reflections, a soft halo around the sun's highlight). Lower: the aureole\n"
                                 "keeps softening the shadows but the highlight stays crisp. Not physical.")
            self.spec.valueChanged.connect(self._spec)
            form.addRow(label("Aureole specular:", lambda: self.spec.setValue(1.0), [self.spec], "1"), self.spec)
            v.addLayout(form)

            self.preview = ShadowPreview()
            v.addWidget(self.preview)
            self.plot = ProfilePlot()
            v.addWidget(self.plot, 1)
            self.table = QtWidgets.QLabel()
            v.addWidget(self.table)
            self.status = QtWidgets.QLabel("")
            self.status.setWordWrap(True)
            top.addWidget(self.status)
            note = QtWidgets.QLabel("Edit the sun light as usual (intensity, color, rotation…): the aureole "
                                    "lights follow it through an expression. Don't edit the aureole lights.")
            note.setWordWrap(True)
            note.setStyleSheet("color:#999")
            v.addWidget(note)

            self.diameter.valueChanged.connect(lambda val: self._changed(diameter=val))
            self.csr.valueChanged.connect(lambda val: self._changed(csr=val))
            self.count.valueChanged.connect(lambda val: self._changed(aureole_lights=val))
            self._preview()               # the scene is read when the tab shows (showEvent)

        def _values(self):
            return self.diameter.value(), self.csr.value(), self.count.value()

        def _preset(self, index):
            value = self.preset.itemData(index)
            if value is not None:
                self.csr.setValue(value)
            self._show_preset()

        def _show_preset(self):
            """The preset menu shows the preset matching the CSR, or Custom."""
            c = self.csr.value()
            index = self.preset.count() - 1                  # Custom
            for i in range(self.preset.count()):
                v = self.preset.itemData(i)
                if v is not None and abs(v - c) < 5e-4:
                    index = i
            self.preset.blockSignals(True)
            self.preset.setCurrentIndex(index)
            self.preset.blockSignals(False)

        def _preview(self):
            self._show_preset()
            d, c, n = self._values()
            for w in (self.csr, self.preset):         # no aureole light: the CSR does nothing
                w.setEnabled(n > 0)
            has_sun = bool(self.suns.currentText())
            for w in (self.vis_btn, self.viewport, self.spec):
                w.setEnabled(has_sun and n > 0)
            self.plot.set_params(d, c, n)
            self.preview.set_params(d, c, n)
            root = self.suns.currentText()
            names = []
            try:
                if root and is_sun(root):
                    names = [_short(root)] + [_short(tf) for tf, _ in aureoles(root)]
            except ImportError:
                pass
            layers = sun_layers(d, c, n)
            if len(names) != len(layers):
                names = [SUN_NAME] + [_aureole_name(SUN_NAME, k) for k in range(1, n + 1)]
            rows = "".join("<tr><td>%s</td><td align='right'>%.3f°</td><td align='right'>%.1f %%</td>"
                           "<td align='right'>%s</td></tr>"
                           % (name, l["angle_extent"], 100 * l["energy"],
                              "sun x %.4g" % l["radiance"] if k else "")
                           for k, (name, l) in enumerate(zip(names, layers)))
            self.table.setText("<table cellspacing='0' cellpadding='2'><tr><th align='left'>light</th>"
                               "<th>angleExtent</th><th>energy</th><th>intensity</th></tr>%s</table>" % rows)

        def _error(self, exc):
            traceback.print_exc()
            self.status.setText("Error: %s" % exc)

        def _changed(self, **kw):
            if self._loading:                # _load() sets the fields, then previews once
                return
            root = self.suns.currentText()
            if root and is_sun(root):
                try:
                    update_sun(root, **kw)
                    d, c, n = sun_settings(root)
                    self.status.setText("%s: CSR %g, %d aureole lights (same total light)." % (root, c, n))
                except Exception as exc:
                    self._error(exc)
            self._preview()

        def refresh(self, pick_selection=False):
            try:
                suns = list_suns()
                sel = selected_light() if pick_selection else None
                sel = _short(sel) if sel and is_sun(sel) else None
            except ImportError:              # outside Maya
                suns, sel = [], None
            current = sel or self.suns.currentText()
            self._refresh_domes()
            self.suns.blockSignals(True)
            self.suns.clear()
            self.suns.addItems(suns)
            if current in suns:
                self.suns.setCurrentText(current)
            self.suns.blockSignals(False)
            self._load()

        def _load(self):
            root = self.suns.currentText()
            self.remove_btn.setEnabled(bool(root))
            if not root:
                self.status.setText("No sun in the scene: Create Sun, or select a PxrDistantLight "
                                    "and Add Aureole.")
                self._preview()
                return
            d, c, n = sun_settings(root)
            self._loading = True
            try:
                self.diameter.setValue(d)
                self.csr.setValue(c)
                self.count.setValue(n)
                self.vis_btn.setChecked(visibility_connected(root))
                shape = _shape(root)
                self.viewport.setChecked(_has(shape, VIEWPORT_ATTR) and bool(_get(shape + "." + VIEWPORT_ATTR)))
                self.spec.setValue(_get(shape + "." + SPEC_ATTR) if _has(shape, SPEC_ATTR) else 1.0)
            finally:
                self._loading = False
            self._preview()
            self.status.setText("%s: sun + %d aureole lights." % (root, n))

        def _create(self, from_selection):
            d, c, n = self._values()
            try:
                if from_selection:
                    light = selected_light()
                    if not light:
                        self.status.setText("Select a PxrDistantLight first.")
                        return
                    root = make_sun(light, c, n)
                else:
                    existing = list_suns()
                    if existing:                     # one sun per scene: pick it, don't add one
                        current = self.suns.currentText()
                        root = current if current in existing else _short(existing[0])
                        _cmds().select(root)
                        self.refresh()
                        self.suns.setCurrentText(root)
                        self.status.setText("%s exists: selected. (A second sun: Add Aureole to Selected "
                                            "Light on another light.)" % root)
                        return
                    root = create_sun(c, n, diameter=d)
            except Exception as exc:
                self._error(exc)
                return
            root = _short(root)
            self.refresh()
            self.suns.setCurrentText(root)
            self.status.setText("%s is a sun. Edit it as usual: its aureole lights follow." % root)

        def _viewport(self, on):
            root = self.suns.currentText()
            if self._loading or not root or not is_sun(root):
                return
            shape = _shape(root)
            try:
                _add_viewport_attr(shape)
                _cmds().setAttr(shape + "." + VIEWPORT_ATTR, bool(on))
            except Exception as exc:
                self._error(exc)
                return
            self.status.setText("%s: aureole lights %s in the viewport." % (root, "shown" if on else "hidden"))

        def _spec(self, value):
            root = self.suns.currentText()
            if self._loading or not root or not is_sun(root):
                return
            shape = _shape(root)
            try:
                if _add_spec_attr(shape):               # older sun: rebuild the expression with it
                    _set_aureole_count(shape, sun_settings(shape)[2])
                _cmds().setAttr(shape + "." + SPEC_ATTR, float(value))
            except Exception as exc:
                self._error(exc)
                return
            self.status.setText("%s: aureole specular %.2f." % (root, value))

        def _visibility(self, on):
            root = self.suns.currentText()
            if self._loading or not root or not is_sun(root):
                return
            try:
                connect_visibility(root, on)
            except Exception as exc:
                self._error(exc)
                return
            self.status.setText("%s: aureole visibility %s." % (root, "connected to the sun" if on
                                                                  else "free (not connected)"))

        # -- sun from an HDRI --
        def _build_hdri(self):
            box = QtWidgets.QGroupBox("Sun from HDRI")
            g = QtWidgets.QGridLayout(box)
            intro = QtWidgets.QLabel(
                "Takes the sun out of a dome's HDRI and gives it back as a Physically Based Sun: aimed at "
                "it, with its energy, color and circumsolar ratio. The dome switches to a copy of the "
                "HDRI without the sun (<i>_nosun.exr</i>, the original is never changed): same total "
                "light, but a real shadow edge and a sun you can aim, tint or dim. Needs an unclipped HDRI.")
            intro.setWordWrap(True)
            g.addWidget(intro, 0, 0, 1, 3)
            self.domes = QtWidgets.QComboBox()
            self.domes.setToolTip("PxrDomeLights of the scene")
            g.addWidget(QtWidgets.QLabel("Dome:"), 1, 0)
            g.addWidget(self.domes, 1, 1)
            self.extract_btn = QtWidgets.QPushButton("Extract Sun")
            self.extract_btn.setToolTip(
                "Take the sun out of the dome's HDRI and give it back as a sun light:\n"
                " - writes <hdri>_nosun.exr next to the HDRI (the original is never changed)\n"
                "   and points the dome to it;\n"
                " - creates a PxrDistant_sun aimed at the sun, with the same energy (the dome's\n"
                "   intensity, exposure and color included), its color and its circumsolar ratio.\n"
                "Same total light as before. Needs an unclipped HDRI.")
            self.extract_btn.clicked.connect(lambda *_: self._extract())
            g.addWidget(self.extract_btn, 1, 2)
            self.measured = QtWidgets.QCheckBox("Use the measured circumsolar ratio")
            self.measured.setChecked(True)
            self.measured.setToolTip("On: the CSR measured in the HDRI (around the disk / total).\n"
                                     "Off: the Circumsolar ratio set above.")
            g.addWidget(self.measured, 2, 1, 1, 2)
            g.setColumnStretch(1, 1)
            return box

        def _hdri_module(self):
            try:
                from . import pb_hdri
            except ImportError:            # outside the package
                import pb_hdri
            return pb_hdri

        def _refresh_domes(self):
            try:
                domes = self._hdri_module().list_domes()
            except ImportError:
                domes = []
            current = self.domes.currentText()
            self.domes.clear()
            self.domes.addItems(domes)
            if current in domes:
                self.domes.setCurrentText(current)
            self.extract_btn.setEnabled(bool(domes))

        def _ask(self, title, text, choices):
            """Question box: returns the label of the button clicked, or None (Cancel / Esc)."""
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Warning)
            box.setWindowTitle(title)
            box.setText(text)
            buttons = {}
            for i, label in enumerate(choices):
                btn = box.addButton(label, QtWidgets.QMessageBox.AcceptRole)
                buttons[btn] = label
                if i == 0:
                    box.setDefaultButton(btn)
            box.setEscapeButton(box.addButton("Cancel", QtWidgets.QMessageBox.RejectRole))
            box.exec_() if hasattr(box, "exec_") else box.exec()
            return buttons.get(box.clickedButton())

        def _extract(self):
            dome = self.domes.currentText()
            if not dome:
                self.status.setText("No PxrDomeLight in the scene.")
                return
            hdri = self._hdri_module()
            try:
                info = hdri.scene_check(dome)
            except Exception as exc:
                self._error(exc)
                return
            kw = {}
            base = os.path.basename
            # 1. the dome already shows a sky without its sun
            if info["using_nosun"]:
                if not info["original"]:
                    self.status.setText("%s already shows %s, and its original HDRI is not next to it: "
                                        "nothing to measure the sun from." % (dome, base(info["texture"])))
                    return
                if self._ask("Sun already extracted",
                             "%s already shows %s: its sun was extracted before.\n\n"
                             "Measure the sun again from the original %s (the sky file is rewritten)?"
                             % (dome, base(info["texture"]), base(info["original"])),
                             ["Re-extract from the original"]) is None:
                    return
            # 2. a sky without sun is already next to the HDRI
            elif info["nosun_exists"]:
                choice = self._ask("Sky without sun already exists",
                                   "%s already exists next to the HDRI.\n\n"
                                   "Overwrite: extract again and rewrite it.\n"
                                   "Reuse: keep that file (the sun is still measured from the HDRI)."
                                   % base(info["nosun"]), ["Overwrite", "Reuse it"])
                if choice is None:
                    return
                kw["reuse_nosun"] = choice == "Reuse it"
            # 3. a Physically Based Sun is already in the scene
            if info["suns"]:
                current = self.suns.currentText() if self.suns.currentText() in info["suns"] else info["suns"][0]
                choice = self._ask("A sun already exists",
                                   "The scene already has a Physically Based Sun: %s.\n\n"
                                   "Update %s: aim it at the HDRI's sun and give it its energy.\n"
                                   "Create a new sun: the scene will have two suns."
                                   % (", ".join(info["suns"]), current),
                                   ["Update %s" % current, "Create a new sun"])
                if choice is None:
                    return
                if choice.startswith("Update"):
                    kw["sun"] = current
            # 4. other distant lights would add a second sun
            if info["lights"]:
                choice = self._ask("Other distant lights",
                                   "Visible PxrDistantLight(s): %s.\n\n"
                                   "With the HDRI's sun as a light, they would add light on top: "
                                   "hide them (they are kept, only hidden)?" % ", ".join(info["lights"]),
                                   ["Hide them", "Keep them"])
                if choice is None:
                    return
                if choice == "Hide them":
                    kw["hide"] = info["lights"]
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                sun, m = hdri.extract_from_dome(
                    dome, use_measured_csr=self.measured.isChecked(), csr=self.csr.value(),
                    aureole_lights=self.count.value(), **kw)
            except Exception as exc:
                self._error(exc)
                return
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            root = _short(sun)
            self.refresh()
            self.suns.setCurrentText(root)
            self.status.setText("%s %s %s; %s now uses %s.%s%s%s" % (
                m.summary(), root, "updated" if kw.get("sun") else "created", dome,
                os.path.basename(m.output), " Hidden: %s." % ", ".join(kw["hide"]) if kw.get("hide") else "",
                " Check the HDRI: its sun looks clipped, the sun light is too dim." if m.clipped else "",
                (" " + m.half_note()) if m.half_note() else ""))

        def _remove(self):
            root = self.suns.currentText()
            if root and is_sun(root):
                try:
                    remove_sun(root)
                except Exception as exc:
                    self._error(exc)
                    return
                self.refresh()
                self.status.setText("%s is a plain PxrDistantLight again." % root)

        def showEvent(self, event):
            super(LightTab, self).showEvent(event)
            self.refresh(pick_selection=True)

    return LightTab()
