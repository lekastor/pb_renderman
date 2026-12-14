# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
pb_atmo.py — Atmosphere for RenderMan (part of pb_renderman)
=============================================================
A fog volume around the scene: a RenderMan volume box (Maya renderBox, what RfM's
"Create Volume Box" makes) with a homogeneous PxrVolume, so RIS and XPU. Its
parameters are plain values, no input connection: Pixar's advice for constant fog
(a connected density makes RenderMan treat the volume as a pattern).

One setting, the visibility distance V, from a smoky room (a few meters) to a clear
sky (tens of km). The extinction follows Koschmieder's law, sigma = 3.912 / V (the
distance where a black object keeps 2 % of its contrast), written to Density Float
per scene unit with the scene scale (meters per Maya centimeter).

    PxrVolume_atmosphere       the box (transform + renderBox shape); the settings are
                               stored on the shape (visibilityKm, metersPerUnit) and
                               pushed by the tab
    PxrVolume_atmosphereMat    its PxrVolume

Author: Julien Duval (MIT). Developed with the assistance of Claude (Anthropic).
"""

import math

# --------------------------------------------------------------------------- #
#  Model, pure Python
# --------------------------------------------------------------------------- #

KOSCHMIEDER = math.log(50.0)   # 3.912 = -ln(0.02): contrast threshold of the eye, 2 %
DEFAULT_VISIBILITY_KM = 10.0
MIN_VISIBILITY_KM = 0.001      # 1 m
MAX_VISIBILITY_KM = 300.0
VISIBILITY_PRESETS = (("Very dense fog", 0.005), ("Dense fog", 0.015), ("Fog", 0.05), ("Light fog", 0.2),
                      ("Mist", 1.0), ("Haze", 5.0), ("Light haze", 10.0), ("Clear", 20.0),
                      ("Very clear", 50.0))
DEFAULT_ANISOTROPY = 0.7       # aerosols and droplets scatter forward
DEFAULT_ALBEDO = (0.95, 0.95, 0.95)
# Fog color = PxrVolume Diffuse Color, the albedo (share of the light scattered, not
# absorbed), in the rendering space. Water droplets barely absorb; dust and smoke do.
COLOR_PRESETS = (("Fog, mist (white)", (0.98, 0.98, 0.98)),
                 ("Haze", (0.95, 0.95, 0.95)),
                 ("Cool haze", (0.86, 0.91, 0.98)),
                 ("Warm dust", (0.93, 0.82, 0.66)),
                 ("Smog", (0.78, 0.74, 0.64)),
                 ("Smoke", (0.5, 0.5, 0.5)))
DEFAULT_METERS_PER_UNIT = 0.01      # real scale: 1 Maya centimeter = 1 cm
SCALE_PRESETS = (("1 cm = 1 mm (miniature)", 0.001), ("Real scale (1 cm = 1 cm)", 0.01),
                 ("1 cm = 1 dm", 0.1), ("1 cm = 1 m", 1.0), ("1 cm = 10 m", 10.0))
# (name, primary anisotropy, secondary anisotropy, lobe blend factor). One lobe: blend 0.
# Two lobes: mostly forward (glow toward the light) plus some backscatter, so the fog stays
# lit with the light behind the camera.
ANISOTROPY_PRESETS = (("Isotropic", 0.0, 0.0, 0.0), ("Smoke", 0.2, 0.0, 0.0), ("Interior haze", 0.4, 0.0, 0.0),
                      ("Haze", 0.7, 0.0, 0.0), ("Fog, mist", 0.85, 0.0, 0.0), ("Fog, two lobes", 0.8, -0.3, 0.2))
EQUIANGULAR = 0.5              # PxrVolume default: for lights inside the volume
FIT_PADDING = 0.05             # box margin around the scene, share of its size


def extinction(visibility_m):
    """Extinction coefficient (1/m) for a visibility distance (m), Koschmieder."""
    return KOSCHMIEDER / max(visibility_m, 1e-9)


def visibility(sigma):
    """Visibility distance for an extinction coefficient (same length unit)."""
    return KOSCHMIEDER / sigma if sigma > 0 else float("inf")


def contrast_lost(sigma, distance):
    """Share of an object's contrast lost to the fog over a distance."""
    return 1.0 - math.exp(-sigma * max(distance, 0.0))


def density(visibility_km, meters_per_unit):
    """PxrVolume Density Float (per scene unit, Maya centimeter) for a visibility."""
    return extinction(visibility_km * 1000.0) * meters_per_unit


def format_distance(meters):
    if meters == float("inf"):
        return "infinite"
    if meters >= 1000.0:
        return "%.3g km" % (meters / 1000.0)
    if meters >= 1.0:
        return "%.3g m" % meters
    return "%.3g cm" % (meters * 100.0)


def parse_distance(text):
    """'200', '200 m', '1.5 km', '80cm' -> meters (a bare number is meters), or None."""
    t = text.strip().lower().replace(",", ".").replace(" ", "")
    for unit, factor in (("km", 1000.0), ("cm", 0.01), ("mm", 0.001), ("m", 1.0)):
        if t.endswith(unit):
            t, scale = t[:-len(unit)], factor
            break
    else:
        scale = 1.0
    try:
        return float(t) * scale
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
#  Maya rig
# --------------------------------------------------------------------------- #

ATMO_NAME = "PxrVolume_atmosphere"
MAT_SUFFIX = "Mat"
OLD_EXPR_SUFFIX = "_pbAtmoExpression"     # first version: removed when met
_BOX_TYPE = "renderBox"
VIS_ATTR = "visibilityKm"
MPU_ATTR = "metersPerUnit"
SPAN_ATTR = "pbBoxSpan"        # hidden: box edge (cm) = size * scale * span
MAT_ATTR = "pbAtmoMaterial"    # message from the PxrVolume: marks an atmosphere
OLD_ATTRS = ("atmosphereMode", "extinctionMeters", "fogAmount", "lightPenetration")   # earlier versions
_CM_PER_UNIT = {"mm": 0.1, "cm": 1.0, "m": 100.0, "km": 100000.0, "in": 2.54, "ft": 30.48, "yd": 91.44}
_GEOMETRY = ("mesh", "nurbsSurface", "subdiv", "gpuCache")
# lights that can sit inside the fog (local lights); distant and dome lights are outside
LOCAL_LIGHTS = ("PxrRectLight", "PxrSphereLight", "PxrDiskLight", "PxrCylinderLight", "PxrMeshLight",
                "pointLight", "spotLight", "areaLight", "volumeLight")


def _cmds():
    from maya import cmds
    return cmds


def _has(node, attr):
    return _cmds().attributeQuery(attr, node=node, exists=True)


def _short(node):
    return _cmds().ls(node)[0]


def _shape(node):
    """renderBox shape (long name) of an atmosphere transform or shape, or None."""
    cmds = _cmds()
    if not node or not cmds.objExists(node):
        return None
    if cmds.nodeType(node) == _BOX_TYPE:
        shape = cmds.ls(node, long=True)[0]
    else:
        shapes = cmds.listRelatives(node, shapes=True, type=_BOX_TYPE, fullPath=True) or []
        shape = shapes[0] if shapes else None
    return shape if shape and _has(shape, MAT_ATTR) else None


def _transform(shape):
    return _cmds().listRelatives(shape, parent=True, fullPath=True)[0]


def is_atmosphere(node):
    return bool(_shape(node))


def list_atmospheres():
    cmds = _cmds()
    return [_short(_transform(s)) for s in cmds.ls(type=_BOX_TYPE, long=True) or [] if _has(s, MAT_ATTR)]


def material(node):
    """The PxrVolume of an atmosphere."""
    shape = _shape(node)
    if not shape:
        return None
    src = _cmds().listConnections(shape + "." + MAT_ATTR, source=True, destination=False) or []
    return src[0] if src else None


def _cm_per_ui_unit():
    return _CM_PER_UNIT.get(_cmds().currentUnit(query=True, linear=True), 1.0)


def box_length(node):
    """Longest edge of the box, in scene units (Maya centimeters)."""
    cmds = _cmds()
    shape = _shape(node)
    tf = _transform(shape)
    span = cmds.getAttr(shape + "." + SPAN_ATTR)
    return max(abs(cmds.getAttr("%s.size%s" % (shape, a)) * cmds.getAttr("%s.scale%s" % (tf, a)))
               for a in "XYZ") * span


def _get(shape, attr, default):
    return _cmds().getAttr(shape + "." + attr) if _has(shape, attr) else default


def settings(node):
    """Dict of the atmosphere settings."""
    cmds = _cmds()
    shape = _shape(node)
    mat = material(shape)
    s = dict(visibility_km=_get(shape, VIS_ATTR, DEFAULT_VISIBILITY_KM),
             meters_per_unit=_get(shape, MPU_ATTR, DEFAULT_METERS_PER_UNIT),
             length=box_length(shape))
    if mat:
        c = cmds.getAttr(mat + ".diffuseColor")
        s.update(albedo=tuple(c[0]) if isinstance(c, list) else tuple(c),
                 anisotropy=cmds.getAttr(mat + ".anisotropy"),
                 anisotropy2=cmds.getAttr(mat + ".anisotropy2"),
                 blend=cmds.getAttr(mat + ".blendFactor"),
                 multi_scatter=bool(cmds.getAttr(mat + ".multiScatter")),
                 lights_inside=cmds.getAttr(mat + ".equiangularWeight") > 0)
    return s


def _add_attrs(shape):
    """Storage of the tab's settings on the shape (pushed to the PxrVolume by the tab)."""
    cmds = _cmds()
    for attr, nice, default, lo in ((VIS_ATTR, "Visibility (km)", DEFAULT_VISIBILITY_KM, MIN_VISIBILITY_KM),
                                    (MPU_ATTR, "Meters Per Unit", DEFAULT_METERS_PER_UNIT, 1e-6)):
        if not _has(shape, attr):
            cmds.addAttr(shape, longName=attr, niceName=nice, attributeType="double",
                         minValue=lo, defaultValue=default)
        elif (cmds.attributeQuery(attr, node=shape, minimum=True) or [lo])[0] > lo:
            cmds.addAttr(shape + "." + attr, edit=True, minValue=lo)     # earlier version: 10 m
    if not _has(shape, SPAN_ATTR):
        cmds.addAttr(shape, longName=SPAN_ATTR, attributeType="double", defaultValue=1.0, hidden=True)
    if not _has(shape, MAT_ATTR):
        cmds.addAttr(shape, longName=MAT_ATTR, attributeType="message")


def _upgrade(shape, mat):
    """Earlier versions: an expression drove the density (removed, the shadow density
    restored); an interior mode used the Extinction Distance (taken as the visibility, the
    distance where the fog closes up); their attributes are deleted."""
    cmds = _cmds()
    for plug in ("densityFloat", "shadowDensityMultiplier"):
        for e in cmds.listConnections(mat + "." + plug, source=True, destination=False) or []:
            if OLD_EXPR_SUFFIX in e and cmds.objExists(e):
                cmds.delete(e)
                cmds.setAttr(mat + ".shadowDensityMultiplier", 1.0)
    if _get(shape, "atmosphereMode", 0) == 1 and _has(shape, "extinctionMeters"):
        cmds.setAttr(shape + "." + VIS_ATTR, max(cmds.getAttr(shape + ".extinctionMeters") / 1000.0,
                                                 MIN_VISIBILITY_KM))
    for attr in OLD_ATTRS:
        if _has(shape, attr):
            cmds.deleteAttr(shape + "." + attr)


def _apply(shape):
    """Push the stored settings to the PxrVolume (plain values)."""
    cmds = _cmds()
    mat = material(shape)
    if not mat:
        return
    _upgrade(shape, mat)
    s = settings(shape)
    if cmds.getAttr(mat + ".extinctionDistance"):
        cmds.setAttr(mat + ".extinctionDistance", 0.0)          # > 0 would override the density
    cmds.setAttr(mat + ".densityFloat", density(s["visibility_km"], s["meters_per_unit"]))


def _box_bounds(tf):
    bb = _cmds().exactWorldBoundingBox(tf)
    return bb[:3], bb[3:]


def lights_inside(node):
    """Local lights (rect, sphere, spot...) whose position is inside the box."""
    cmds = _cmds()
    lo, hi = _box_bounds(_transform(_shape(node)))
    found = []
    for light in cmds.ls(type=list(LOCAL_LIGHTS), long=True) or []:
        p = cmds.xform(_transform(light), query=True, worldSpace=True, translation=True)
        if all(lo[i] <= p[i] <= hi[i] for i in range(3)):
            found.append(_short(_transform(light)))
    return found


def _measure_span(shape):
    """Box edge in cm per unit of size * scale (renderBox size may be an edge or a half
    edge: measured once, then Fit to Scene uses it)."""
    cmds = _cmds()
    tf = _transform(shape)
    try:
        lo, hi = _box_bounds(tf)
        edge = (hi[0] - lo[0]) * _cm_per_ui_unit()
    except Exception:
        edge = 0.0
    size = cmds.getAttr(shape + ".sizeX") * cmds.getAttr(tf + ".scaleX")
    if edge > 0 and size > 0:
        cmds.setAttr(shape + "." + SPAN_ATTR, edge / size)
        return True
    return False


def scene_bounds(exclude=()):
    """World bounding box (UI units) of the visible geometry and the render cameras, or None.
    Render cameras: the renderable ones; Maya's startup cameras (persp...) only when no other
    camera renders, so a far viewport camera does not blow the box up."""
    cmds = _cmds()
    skip = set(_short(e) for e in exclude)
    shapes = [s for s in cmds.ls(type=list(_GEOMETRY), long=True, visible=True, noIntermediate=True) or []
              if _short(_transform(s)) not in skip]
    points = []
    if shapes:
        bb = cmds.exactWorldBoundingBox(shapes)                     # one call: the union
        points += [bb[:3], bb[3:]]
    cams = [c for c in cmds.ls(type="camera", long=True) or [] if cmds.getAttr(c + ".renderable")]
    own = [c for c in cams if not cmds.camera(c, query=True, startupCamera=True)]
    for cam in own or cams:
        points.append(cmds.xform(_transform(cam), query=True, worldSpace=True, translation=True))
    if not points:
        return None
    return [min(p[i] for p in points) for i in range(3)], [max(p[i] for p in points) for i in range(3)]


def fit_to_scene(node, padding=FIT_PADDING):
    """Place and scale the box around the scene (geometry and render cameras)."""
    cmds = _cmds()
    shape = _shape(node)
    tf = _transform(shape)
    bounds = scene_bounds(exclude=[tf])
    if not bounds:
        return False
    lo, hi = bounds
    size = [max(h - l, 1e-3) for l, h in zip(lo, hi)]
    pad = max(size) * padding
    span = cmds.getAttr(shape + "." + SPAN_ATTR) / _cm_per_ui_unit()     # UI units per size unit
    cmds.undoInfo(openChunk=True, chunkName="pbAtmo_fit")
    try:
        for i, a in enumerate("XYZ"):
            unit = max(abs(cmds.getAttr("%s.size%s" % (shape, a))) * span, 1e-9)
            cmds.setAttr("%s.rotate%s" % (tf, a), 0)
            cmds.setAttr("%s.translate%s" % (tf, a), (lo[i] + hi[i]) / 2.0)
            cmds.setAttr("%s.scale%s" % (tf, a), (size[i] + 2 * pad) / unit)
    finally:
        cmds.undoInfo(closeChunk=True)
    return True


def create_atmosphere(visibility_km=DEFAULT_VISIBILITY_KM, meters_per_unit=DEFAULT_METERS_PER_UNIT,
                      albedo=DEFAULT_ALBEDO, anisotropy=DEFAULT_ANISOTROPY, anisotropy2=0.0, blend=0.0,
                      multi_scatter=False, lights=None, fit=True):
    """New atmosphere box with its PxrVolume, fitted to the scene. lights: lights inside the
    fog (equiangular sampling); None = found in the box. One undo step."""
    cmds = _cmds()
    cmds.undoInfo(openChunk=True, chunkName="pbAtmo_create")
    try:
        tf = cmds.createNode("transform", name=ATMO_NAME)
        shape = cmds.createNode(_BOX_TYPE, name=_short(tf) + "Shape", parent=tf)
        shape = cmds.ls(shape, long=True)[0]
        mat = cmds.shadingNode("PxrVolume", asShader=True, name=_short(tf) + MAT_SUFFIX)
        sg = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=mat + "SG")
        cmds.defaultNavigation(connectToExisting=True, source=mat, destination=sg)   # as RfM does
        cmds.sets(shape, edit=True, forceElement=sg)
        _add_attrs(shape)
        cmds.connectAttr(mat + ".message", shape + "." + MAT_ATTR, force=True)
        _measure_span(shape)
        if fit:
            fit_to_scene(shape)
        if lights is None:
            lights = bool(lights_inside(shape))
        update_atmosphere(shape, visibility_km=visibility_km, meters_per_unit=meters_per_unit, albedo=albedo,
                          anisotropy=anisotropy, anisotropy2=anisotropy2, blend=blend,
                          multi_scatter=multi_scatter, lights=lights)
        cmds.select(tf)
    finally:
        cmds.undoInfo(closeChunk=True)
    return _short(tf)


def update_atmosphere(node, visibility_km=None, meters_per_unit=None, albedo=None, anisotropy=None,
                      anisotropy2=None, blend=None, multi_scatter=None, lights=None):
    """Apply settings (None = unchanged) as plain values on the PxrVolume. One undo step.
    lights: lights inside the fog (equiangular sampling on) or not (off, Pixar's advice when
    the light comes from outside: sun, dome)."""
    cmds = _cmds()
    shape = _shape(node)
    if not shape:
        raise ValueError("%s is not an atmosphere" % node)
    mat = material(shape)
    cmds.undoInfo(openChunk=True, chunkName="pbAtmo_update")
    try:
        _add_attrs(shape)
        for attr, value in ((VIS_ATTR, visibility_km), (MPU_ATTR, meters_per_unit)):
            if value is not None:
                cmds.setAttr(shape + "." + attr, value)
        if mat:
            if albedo is not None:
                cmds.setAttr(mat + ".diffuseColor", *albedo, type="double3")
            for attr, value in (("anisotropy", anisotropy), ("anisotropy2", anisotropy2),
                                ("blendFactor", blend)):
                if value is not None:
                    cmds.setAttr(mat + "." + attr, value)
            if multi_scatter is not None:
                cmds.setAttr(mat + ".multiScatter", int(bool(multi_scatter)))
            if lights is not None:
                cmds.setAttr(mat + ".equiangularWeight", EQUIANGULAR if lights else 0.0)
        _apply(shape)
    finally:
        cmds.undoInfo(closeChunk=True)
    return _short(_transform(shape))


def warnings(node):
    """Things that make the atmosphere render differently than the tab says."""
    cmds = _cmds()
    shape = _shape(node)
    out = []
    for s in cmds.ls(type="rmanVolumeAggregateSet") or []:
        if cmds.sets(shape, isMember=s) or cmds.sets(_transform(shape), isMember=s):
            out.append("%s is in the volume aggregate %s: aggregates are multiple scattering only "
                       "and not optimized for homogeneous fog. Remove it from the set." % (_short(shape), s))
    mat = material(shape)
    if mat:
        for plug in ("densityFloat", "densityColor", "extinctionDistance"):
            if cmds.listConnections(mat + "." + plug, source=True, destination=False):
                out.append("%s.%s has an input connection: the fog is no longer homogeneous (slower, "
                           "and not what the tab sets)." % (mat, plug))
    return out


# --------------------------------------------------------------------------- #
#  UI: the Atmosphere tab of the pb_renderman window
# --------------------------------------------------------------------------- #

def build_tab(QtCore, QtGui, QtWidgets, reset_label=None):
    """
    Returns the Atmosphere tab widget. The Qt modules and the click-to-reset label class
    come from pb_renderman.
    """
    import traceback

    def label(text, reset_fn, controls, default_text):
        w = reset_label(text, reset_fn, controls, default_text) if reset_label else QtWidgets.QLabel(text)
        w.setMinimumWidth(115)            # same column in the separate forms
        return w

    class FogStrip(QtWidgets.QWidget):
        """A black and a white object seen through the fog, by distance on a fixed log scale
        (1 m to 100 km), so the haze moves when the visibility changes."""
        LO, HI = 1.0, 100000.0           # meters

        def __init__(self, parent=None):
            super(FogStrip, self).__init__(parent)
            self.setMinimumHeight(70)
            self.sigma = 0.0              # per meter
            self.box = None               # meters
            self.vis = None               # meters
            self.color = QtGui.QColor(200, 200, 200)
            self.setToolTip("A black object (top) and a white one (bottom) seen through the fog, by distance\n"
                            "from the camera (log scale, 1 m to 100 km). Marks: the far side of the box\n"
                            "and the visibility. Only the fog's attenuation: no lighting, no sky.")

        def set_params(self, sigma_per_m, box_m, albedo, vis_m=None):
            self.sigma, self.box, self.vis = sigma_per_m, box_m, vis_m
            self.color = QtGui.QColor.fromRgbF(*[min(max(c, 0.0), 1.0) ** (1 / 2.2) * 0.8 for c in albedo])
            self.update()

        def _x(self, r, meters):
            u = math.log10(max(meters, self.LO) / self.LO) / math.log10(self.HI / self.LO)
            return r.left() + min(max(u, 0.0), 1.0) * r.width()

        def paintEvent(self, _event):
            p = QtGui.QPainter(self)
            p.fillRect(self.rect(), QtGui.QColor("#222"))
            r = self.rect().adjusted(4, 4, -4, -20)
            fog = self.color
            span = math.log10(self.HI / self.LO)
            half = r.height() / 2.0
            for k, base in enumerate((QtGui.QColor(0, 0, 0), QtGui.QColor(235, 235, 235))):
                grad = QtGui.QLinearGradient(r.left(), 0, r.right(), 0)
                for i in range(41):
                    u = i / 40.0
                    t = math.exp(-self.sigma * self.LO * 10 ** (u * span))
                    grad.setColorAt(u, QtGui.QColor(*[int(round(b * t + f * (1 - t))) for b, f in
                                                      zip(base.getRgb()[:3], fog.getRgb()[:3])]))
                p.fillRect(QtCore.QRectF(r.left(), r.top() + k * half, r.width(), half), grad)
            f = p.font()
            f.setPointSizeF(max(f.pointSizeF() - 1, 7))
            p.setFont(f)
            for meters, text, color in ((self.box, "box", "#5ab0ff"), (self.vis, "visibility", "#e8a33d")):
                if meters:
                    x = self._x(r, meters)
                    p.setPen(QtGui.QPen(QtGui.QColor(color), 2))
                    p.drawLine(QtCore.QPointF(x, r.top()), QtCore.QPointF(x, r.bottom()))
                    p.drawText(QtCore.QRectF(x + 3, r.top() + (0 if text == "box" else half), 80, half),
                               QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, text)
            p.setPen(QtGui.QColor("#999"))
            for d in range(int(span) + 1):
                meters = self.LO * 10 ** d
                x = self._x(r, meters)
                align = (QtCore.Qt.AlignLeft if d == 0 else
                         QtCore.Qt.AlignRight if d == int(span) else QtCore.Qt.AlignHCenter)
                left = x if d == 0 else (x - 60 if d == int(span) else x - 30)
                p.drawLine(QtCore.QPointF(x, r.bottom()), QtCore.QPointF(x, r.bottom() + 3))
                p.drawText(QtCore.QRectF(left, r.bottom() + 3, 60, 16), align | QtCore.Qt.AlignVCenter,
                           format_distance(meters))
            p.end()

    class DistanceSpin(QtWidgets.QDoubleSpinBox):
        """A distance in meters shown as '50 m' or '10 km'; typing '200', '200 m' or '1.5 km'
        works. The arrows step by about 25 %, so the whole range stays at hand."""
        def __init__(self, lo_m, hi_m, parent=None):
            super(DistanceSpin, self).__init__(parent)
            self.setDecimals(3)
            self.setRange(lo_m, hi_m)
            self.setKeyboardTracking(False)

        def textFromValue(self, value):
            return format_distance(value)

        def valueFromText(self, text):
            v = parse_distance(text)
            return self.value() if v is None else v

        def validate(self, text, pos):
            v = parse_distance(text)
            ok = v is not None and self.minimum() <= v <= self.maximum()
            state = QtGui.QValidator.Acceptable if ok else QtGui.QValidator.Intermediate
            return state, text, pos

        def stepBy(self, steps):
            self.setValue(self.value() * 1.25 ** steps)

    class AtmoTab(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super(AtmoTab, self).__init__(parent)
            self._loading = False
            self.albedo = DEFAULT_ALBEDO
            self.lobe2 = (0.0, 0.0)       # secondary anisotropy, lobe blend factor
            top = QtWidgets.QVBoxLayout(self)
            box = QtWidgets.QGroupBox("Atmosphere")
            top.addWidget(box)
            v = QtWidgets.QVBoxLayout(box)
            intro = QtWidgets.QLabel(
                "A fog volume around the scene: a RenderMan volume box with a homogeneous PxrVolume "
                "(RIS and XPU), set by the visibility distance, physically based: from a smoky room to a "
                "clear sky. Lit by your lights and the dome (sky light gives distant haze its blue).")
            intro.setWordWrap(True)
            v.addWidget(intro)

            row = QtWidgets.QHBoxLayout()
            self.volumes = QtWidgets.QComboBox()
            self.volumes.setToolTip("Atmosphere volumes of the scene. Changes below apply to it at once.")
            self.volumes.currentIndexChanged.connect(lambda *_: self._load())
            row.addWidget(QtWidgets.QLabel("Volume:"))
            row.addWidget(self.volumes, 1)
            b = QtWidgets.QPushButton("Refresh")
            b.setToolTip("Rescan the scene; picks the selected atmosphere if any")
            b.clicked.connect(lambda *_: self.refresh(pick_selection=True))
            row.addWidget(b)
            v.addLayout(row)

            brow = QtWidgets.QHBoxLayout()
            self.create_btn = QtWidgets.QPushButton("Create Atmosphere")
            self.create_btn.setToolTip("New %s around the scene (visible geometry and render\n"
                                       "cameras), from the values below." % ATMO_NAME)
            self.create_btn.clicked.connect(lambda *_: self._create())
            self.fit_btn = QtWidgets.QPushButton("Fit to Scene")
            self.fit_btn.setToolTip("Place and scale the box around the visible geometry and the render\n"
                                    "cameras (%d %% margin): the camera must be inside for the fog to start\n"
                                    "at the lens. The renderable cameras count; persp, top... only when no\n"
                                    "other camera is renderable." % round(FIT_PADDING * 100))
            self.fit_btn.clicked.connect(lambda *_: self._fit())
            self.select_btn = QtWidgets.QPushButton("Select")
            self.select_btn.setToolTip("Select the box (move or scale it by hand).")
            self.select_btn.clicked.connect(lambda *_: self._select())
            for w in (self.create_btn, self.fit_btn, self.select_btn):
                brow.addWidget(w)
            v.addLayout(brow)

            form = QtWidgets.QFormLayout()
            form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldsStayAtSizeHint)
            srow = QtWidgets.QHBoxLayout()
            self.scale = QtWidgets.QComboBox()
            self.scale.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
            for text, value in SCALE_PRESETS:
                self.scale.addItem(text, value)
            self.scale.addItem("Custom", None)
            self.scale.setToolTip("Size of the scene in the real world: what one Maya centimeter stands\n"
                                  "for (Maya works in cm whatever the display unit; RenderMan gets cm).\n"
                                  "Modeled at true size, in cm or m: Real scale.")
            srow.addWidget(self.scale)
            self.mpu = QtWidgets.QDoubleSpinBox()
            self.mpu.setDecimals(4)
            self.mpu.setRange(1e-4, 1000.0)
            self.mpu.setValue(DEFAULT_METERS_PER_UNIT)
            self.mpu.setSuffix(" m")
            self.mpu.setKeyboardTracking(False)
            self.mpu.setFixedWidth(100)
            self.mpu.setToolTip("Custom scale: real meters per Maya centimeter.")
            srow.addWidget(self.mpu)
            srow.addStretch(1)
            form.addRow(label("Scene scale:", lambda: self._set_mpu(DEFAULT_METERS_PER_UNIT, apply=True),
                              [self.scale], SCALE_PRESETS[1][0]), srow)
            restart = QtWidgets.QLabel("Changing the scene scale needs a render restart.")
            restart.setStyleSheet("color:#e8a33d")
            form.addRow("", restart)

            vrow = QtWidgets.QHBoxLayout()
            self.vis = DistanceSpin(MIN_VISIBILITY_KM * 1000.0, MAX_VISIBILITY_KM * 1000.0)
            self.vis.setValue(DEFAULT_VISIBILITY_KM * 1000.0)
            self.vis.setFixedWidth(100)
            self.vis.setToolTip("Visibility distance, in real meters or km ('200', '200 m', '1.5 km'):\n"
                                "where a black object keeps 2 % of its contrast (Koschmieder). Weather\n"
                                "reports give it: > 20 km clear, 2-10 km haze, 1-5 km mist, < 1 km fog.\n"
                                "In a room: a few meters to a few hundred. Arrows: about 25 % per step.")
            vrow.addWidget(self.vis)
            self.vis_preset = QtWidgets.QComboBox()
            self.vis_preset.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
            for text, value in VISIBILITY_PRESETS:
                self.vis_preset.addItem("%s (%s)" % (text, format_distance(value * 1000)), value * 1000.0)
            self.vis_preset.addItem("Custom", None)
            self.vis_preset.activated.connect(self._vis_preset)
            vrow.addWidget(self.vis_preset)
            vrow.addStretch(1)
            form.addRow(label("Visibility:", lambda: self.vis.setValue(DEFAULT_VISIBILITY_KM * 1000.0),
                              [self.vis], format_distance(DEFAULT_VISIBILITY_KM * 1000)), vrow)

            self.color_btn = QtWidgets.QPushButton()
            self.color_btn.setFixedWidth(100)
            self.color_btn.setToolTip("Click: Maya's color editor. PxrVolume Diffuse Color: the albedo (share of\n"
                                      "the light scattered, not absorbed). Haze and fog: near white. Smoke: darker.")
            self.color_btn.clicked.connect(self._pick_color)
            crow = QtWidgets.QHBoxLayout()
            # in Maya: the attribute editor's own swatch (click: the small color picker, live, color
            # managed), built when the tab shows; the button is the fallback
            self.color_holder = QtWidgets.QWidget()
            self.color_holder.setFixedWidth(100)      # the width of the number fields: same column
            hl = QtWidgets.QHBoxLayout(self.color_holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setObjectName("pbAtmoColorLayout")
            self.color_holder.hide()
            self._maya_color = None           # attrColorSliderGrp name
            self._color_job = None            # scriptJob following the color
            crow.addWidget(self.color_holder)
            crow.addWidget(self.color_btn)
            self.color_preset = QtWidgets.QComboBox()
            self.color_preset.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
            for text, rgb in COLOR_PRESETS:
                self.color_preset.addItem(text, rgb)
            self.color_preset.addItem("Custom", None)
            self.color_preset.setToolTip("Typical albedos. Water droplets (fog, mist) barely absorb; dust,\n"
                                         "smog and smoke absorb more and tint the scattered light.")
            self.color_preset.activated.connect(self._color_preset)
            crow.addWidget(self.color_preset)
            crow.addStretch(1)
            form.addRow(label("Fog color:", lambda: self._set_color(DEFAULT_ALBEDO, apply=True), [self.color_btn],
                              "%g" % DEFAULT_ALBEDO[0]), crow)

            self.aniso = QtWidgets.QDoubleSpinBox()
            self.aniso.setDecimals(2)
            self.aniso.setRange(-0.95, 0.95)
            self.aniso.setSingleStep(0.05)
            self.aniso.setValue(DEFAULT_ANISOTROPY)
            self.aniso.setKeyboardTracking(False)
            self.aniso.setFixedWidth(100)
            self.aniso.setToolTip("PxrVolume Anisotropy. Haze and fog droplets scatter forward (0.7-0.85):\n"
                                  "a bright glow toward the sun, little light sent back. Lower values\n"
                                  "show beams better from the side.")
            arow = QtWidgets.QHBoxLayout()
            arow.addWidget(self.aniso)
            self.aniso_preset = QtWidgets.QComboBox()
            self.aniso_preset.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
            for text, g1, g2, blend in ANISOTROPY_PRESETS:
                label_text = "%s (%g)" % (text, g1) if not blend else "%s (%g / %g, %g)" % (text, g1, g2, blend)
                self.aniso_preset.addItem(label_text, (g1, g2, blend))
            self.aniso_preset.addItem("Custom", None)
            self.aniso_preset.setToolTip("Two lobes: primary / secondary anisotropy, blend factor (share of the\n"
                                         "secondary). One-lobe presets set the blend to 0.\n"
                                         "0: light scattered evenly in all directions. Toward 1: scattered\n"
                                         "forward (glow toward the light, beams seen against the light).")
            self.aniso_preset.activated.connect(self._aniso_preset)
            arow.addWidget(self.aniso_preset)
            arow.addStretch(1)
            form.addRow(label("Anisotropy:", lambda: self._aniso_preset(self.aniso_preset.findData(
                                  (DEFAULT_ANISOTROPY, 0.0, 0.0))), [self.aniso], "%g" % DEFAULT_ANISOTROPY), arow)

            self.lights = QtWidgets.QCheckBox("Lights inside the fog")
            self.lights.setToolTip("PxrVolume Equiangular Weight: %g when lights sit inside the fog (a lamp, a\n"
                                   "window light in a room), 0 when the light comes from outside (sun, dome),\n"
                                   "as Pixar advises. Set at creation from the lights found in the box.\n"
                                   "XPU: Pixar lists lights inside a homogeneous single-scattering volume as\n"
                                   "not shadowed correctly; check in RIS." % EQUIANGULAR)
            form.addRow(label("Sampling:", lambda: self._detect_lights(), [self.lights], "found in the box"),
                        self.lights)
            self.multi = QtWidgets.QCheckBox("Multiple scattering (softer, slower)")
            self.multi.setToolTip("PxrVolume Multiple Scattering. Off: light scatters once (haze: enough).\n"
                                  "On: light bounces inside the fog, softer and brighter in dense fog,\n"
                                  "much slower to render.")
            form.addRow(label("Scattering:", lambda: self.multi.setChecked(False), [self.multi], "off"),
                        self.multi)
            v.addLayout(form)

            self.strip = FogStrip()
            v.addWidget(self.strip)
            self.readout = QtWidgets.QLabel()
            self.readout.setWordWrap(True)
            v.addWidget(self.readout)
            self.status = QtWidgets.QLabel("")
            self.status.setWordWrap(True)
            top.addWidget(self.status)
            top.addStretch(1)

            self._set_color(DEFAULT_ALBEDO)
            self.vis.valueChanged.connect(lambda val: self._changed(visibility_km=val / 1000.0))
            self.scale.activated.connect(self._scale_preset)
            self.mpu.valueChanged.connect(lambda val: (self._show_scale(), self._changed(meters_per_unit=val)))
            self.aniso.valueChanged.connect(lambda val: self._changed(anisotropy=val))
            self.lights.toggled.connect(lambda on: self._changed(lights=on))
            self.multi.toggled.connect(lambda on: self._changed(multi_scatter=on))
            self._preview()

        # -- values --
        def _length(self):
            root = self.volumes.currentText()
            try:
                if root and is_atmosphere(root):
                    return box_length(root)
            except ImportError:
                pass
            return None

        def _preview(self):
            if self._loading:                 # _load previews once at the end
                return
            self._show_preset(self.vis, self.vis_preset)
            self._show_aniso()
            self._show_scale()
            mpu = self.mpu.value()
            length = self._length()
            has = length is not None
            for w in (self.fit_btn, self.select_btn):
                w.setEnabled(has)
            vis_m = self.vis.value()
            sigma = extinction(vis_m)                                  # per meter
            length_m = (length if has else 0.0) * mpu
            self.strip.set_params(sigma, length_m if has else None, self.albedo, vis_m)
            parts = []
            if has:
                lost = contrast_lost(sigma, length_m)
                parts.append("Box: %s across. Over it, %.1f %% of the contrast is lost."
                             % (format_distance(length_m), 100 * lost))
                if lost < 0.05:
                    parts.append("Under 5 %: true to life at this scale, hard to see. Lower the visibility "
                                 "to exaggerate (the number above shows how much).")
                elif lost > 0.98:
                    parts.append("The far side of the box is past the visibility: lost in the fog.")
            parts.append("<span style='color:#999'>Density Float %.4g per cm.</span>"
                         % density(vis_m / 1000.0, mpu))
            self.readout.setText(" ".join(parts))

        def _show_preset(self, spin, combo):
            value = spin.value()
            index = combo.count() - 1
            for i in range(combo.count()):
                p = combo.itemData(i)
                if p is not None and abs(p - value) < 1e-3 * max(1.0, p):
                    index = i
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

        def _vis_preset(self, index):
            value = self.vis_preset.itemData(index)
            if value is not None:
                self.vis.setValue(value)
            self._preview()

        def _aniso_preset(self, index):
            value = self.aniso_preset.itemData(index)
            if value is not None:
                g1, g2, blend = value
                self.lobe2 = (g2, blend)
                self.aniso.blockSignals(True)
                self.aniso.setValue(g1)
                self.aniso.blockSignals(False)
                self._changed(anisotropy=g1, anisotropy2=g2, blend=blend)
            self._preview()

        def _show_aniso(self):
            current = (self.aniso.value(),) + tuple(self.lobe2)
            index = self.aniso_preset.count() - 1
            for i in range(self.aniso_preset.count() - 1):
                if all(abs(a - b) < 1e-3 for a, b in zip(self.aniso_preset.itemData(i), current)):
                    index = i
            self.aniso_preset.blockSignals(True)
            self.aniso_preset.setCurrentIndex(index)
            self.aniso_preset.blockSignals(False)

        def _show_scale(self):
            index = self.scale.count() - 1
            for i in range(self.scale.count() - 1):
                if abs(self.scale.itemData(i) - self.mpu.value()) < 1e-9:
                    index = i
            self.scale.blockSignals(True)
            self.scale.setCurrentIndex(index)
            self.scale.blockSignals(False)
            self.mpu.setVisible(index == self.scale.count() - 1)

        def _scale_preset(self, index):
            value = self.scale.itemData(index)
            if value is None:                 # Custom: show the field, keep the value
                self.mpu.setVisible(True)
                self.mpu.setFocus()
                return
            self._set_mpu(value, apply=True)

        def _set_mpu(self, value, apply=False):
            self.mpu.blockSignals(True)
            self.mpu.setValue(value)
            self.mpu.blockSignals(False)
            self._show_scale()
            if apply:
                self._changed(meters_per_unit=value)
            else:
                self._preview()

        def _color_preset(self, index):
            rgb = self.color_preset.itemData(index)
            if rgb is not None:
                self._set_color(rgb, apply=True)

        def _set_color(self, rgb, apply=False):
            self.albedo = tuple(float(c) for c in rgb)
            q = QtGui.QColor.fromRgbF(*[min(max(c, 0.0), 1.0) ** (1 / 2.2) for c in self.albedo])
            self.color_btn.setStyleSheet("background-color:%s; color:%s"
                                         % (q.name(), "#111" if q.lightnessF() > 0.55 else "#eee"))
            self.color_btn.setText("%.2f %.2f %.2f" % self.albedo)
            index = self.color_preset.count() - 1
            for i in range(index):
                if all(abs(a - b) < 1e-3 for a, b in zip(self.color_preset.itemData(i), self.albedo)):
                    index = i
            self.color_preset.blockSignals(True)
            self.color_preset.setCurrentIndex(index)
            self.color_preset.blockSignals(False)
            if apply:
                self._changed(albedo=self.albedo)

        def _attach_maya_color(self):
            """Maya's color slider on the PxrVolume's Diffuse Color, or the button if not possible."""
            root = self.volumes.currentText()
            try:
                from maya import cmds, OpenMayaUI
                mat = material(root) if root and is_atmosphere(root) else None
                if not mat:
                    raise LookupError("no atmosphere")
                plug = mat + ".diffuseColor"
                if not (self._maya_color and cmds.attrColorSliderGrp(self._maya_color, exists=True)):
                    try:
                        import shiboken6 as shiboken
                    except ImportError:
                        import shiboken2 as shiboken
                    lay = self.color_holder.layout()
                    parent = OpenMayaUI.MQtUtil.fullName(int(shiboken.getCppPointer(lay)[0]))
                    if not parent:
                        raise RuntimeError("the tab is not in a Maya window")
                    cmds.setParent(parent)
                    self._maya_color = cmds.attrColorSliderGrp(attribute=plug, label="", showButton=False)
                    # the swatch only, in the column of the number fields: no label, no slider
                    cmds.attrColorSliderGrp(self._maya_color, edit=True,
                                            columnWidth=[(1, 0), (2, 100), (3, 0)],
                                            columnAttach=[(1, "both", 0), (2, "both", 0), (3, "both", 0)])
                else:
                    cmds.attrColorSliderGrp(self._maya_color, edit=True, attribute=plug)
                if self._color_job and cmds.scriptJob(exists=self._color_job):
                    cmds.scriptJob(kill=self._color_job, force=True)
                self._color_job = cmds.scriptJob(attributeChange=[plug, self._color_from_scene],
                                                 parent=self._maya_color)
                self.color_holder.show()
                self.color_btn.hide()
            except ImportError:
                pass                              # outside Maya: the button
            except Exception as exc:
                if not isinstance(exc, LookupError):
                    print("[PB] Atmosphere: Maya color slider not available (%s), using the button." % exc)
                self.color_holder.hide()
                self.color_btn.show()

        def _color_from_scene(self):
            """The color was changed in Maya's picker: follow it (presets, preview)."""
            root = self.volumes.currentText()
            mat = material(root) if root and is_atmosphere(root) else None
            if mat and not self._loading:
                c = _cmds().getAttr(mat + ".diffuseColor")
                self._set_color(c[0] if isinstance(c, list) else c)
                self._preview()

        def _pick_color(self):
            """Maya's color editor (color managed, values in the rendering space, like the
            attribute editor); Qt's dialog outside Maya."""
            try:
                cmds = _cmds()
            except ImportError:
                cmds = None
            if cmds is not None:
                cmds.colorEditor(rgbValue=[min(max(c, 0.0), 1.0) for c in self.albedo])
                if cmds.colorEditor(query=True, result=True):
                    self._set_color(cmds.colorEditor(query=True, rgb=True), apply=True)
                return
            start = QtGui.QColor.fromRgbF(*[min(max(c, 0.0), 1.0) ** (1 / 2.2) for c in self.albedo])
            c = QtWidgets.QColorDialog.getColor(start, self, "Fog color (albedo)")
            if c.isValid():
                self._set_color([x ** 2.2 for x in c.getRgbF()[:3]], apply=True)

        # -- scene --
        def _error(self, exc):
            traceback.print_exc()
            self.status.setText("Error: %s" % exc)

        def _detect_lights(self):
            root = self.volumes.currentText()
            try:
                found = lights_inside(root) if root and is_atmosphere(root) else []
            except Exception as exc:
                self._error(exc)
                return
            self.lights.setChecked(bool(found))
            if root:
                self.status.setText("Lights inside the box: %s." % (", ".join(found) if found else "none"))

        def _changed(self, **kw):
            if self._loading:
                return
            root = self.volumes.currentText()
            if root and is_atmosphere(root):
                try:
                    update_atmosphere(root, **kw)
                    msg = "%s updated." % root
                    if "meters_per_unit" in kw:
                        msg += " Restart the render to see it."
                    self.status.setText(msg)
                except Exception as exc:
                    self._error(exc)
            self._preview()

        def _create(self):
            try:
                tf = create_atmosphere(visibility_km=self.vis.value() / 1000.0, meters_per_unit=self.mpu.value(),
                                       albedo=self.albedo, anisotropy=self.aniso.value(),
                                       anisotropy2=self.lobe2[0], blend=self.lobe2[1],
                                       multi_scatter=self.multi.isChecked())
                self.refresh(select=tf)
                inside = lights_inside(tf)
                msg = "%s created around the scene. Lights inside: %s." % (tf, ", ".join(inside) if inside
                                                                            else "none")
                self.status.setText(" ".join([msg] + warnings(tf)))
            except Exception as exc:
                self._error(exc)

        def _fit(self):
            root = self.volumes.currentText()
            try:
                if root and is_atmosphere(root):
                    ok = fit_to_scene(root)
                    self.status.setText("%s fitted to the scene." % root if ok else "No visible geometry.")
            except Exception as exc:
                self._error(exc)
            self._preview()

        def _select(self):
            root = self.volumes.currentText()
            if root:
                _cmds().select(root)

        def refresh(self, pick_selection=False, select=None):
            try:
                items = list_atmospheres()
            except ImportError:
                items = []
            current = select or self.volumes.currentText()
            if pick_selection:
                try:
                    for n in _cmds().ls(selection=True) or []:
                        if is_atmosphere(n):
                            current = _short(_transform(_shape(n)))
                            break
                except ImportError:
                    pass
            self.volumes.blockSignals(True)
            self.volumes.clear()
            self.volumes.addItems(items)
            if current in items:
                self.volumes.setCurrentIndex(items.index(current))
            self.volumes.blockSignals(False)
            self._load()

        def _load(self):
            root = self.volumes.currentText()
            if not root:
                self._attach_maya_color()
                self._preview()
                return
            try:
                if any(_has(_shape(root), a) for a in OLD_ATTRS):
                    update_atmosphere(root)               # earlier version: convert it once
                s = settings(root)
            except Exception as exc:
                self._error(exc)
                return
            self._loading = True
            try:
                self.vis.setValue(s["visibility_km"] * 1000.0)
                self._set_mpu(s["meters_per_unit"])
                if "albedo" in s:
                    self._set_color(s["albedo"])
                    self.lobe2 = (s["anisotropy2"], s["blend"])
                    self.aniso.setValue(s["anisotropy"])
                    self.lights.setChecked(s["lights_inside"])
                    self.multi.setChecked(s["multi_scatter"])
            finally:
                self._loading = False
            self.status.setText(" ".join(warnings(root)))
            self._attach_maya_color()
            self._preview()

        def showEvent(self, event):
            super(AtmoTab, self).showEvent(event)
            self.refresh(pick_selection=True)

    return AtmoTab()
