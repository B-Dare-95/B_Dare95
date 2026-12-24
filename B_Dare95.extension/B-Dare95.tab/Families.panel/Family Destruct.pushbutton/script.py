# -*- coding: utf-8 -*-
__doc__ = """Saves the full recipe of a family to one file, so it can be rebuilt in an older Revit version.

It records the parameters, formulas, types, reference planes, sketches, forms, dimensions, locks and nested families. It also flexes a copy of the family and saves the resulting sizes, so the rebuilt family can be checked against the original. Nothing is changed in your project or in the family.

Before saving, it rebuilds every shape in memory from the saved data alone and compares it with the real one. A summary, and a text report next to the file if you want one, shows the result and lists anything that was not saved.

How to use:
-> Check the families you want in the list. They are grouped by category, and families selected in the model are already checked. In the Family Editor it exports the open family
-> Choose the folder for the .fam files. Each family gets its own file
-> Uncheck Save a text report if you only need the summary
-> Press Export and wait for the summary
-> Open the .fam file with Family Rebuild in the older Revit version

Author: Mohamed Bedair"""

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")

import io
import os
import re
import json
import math
import datetime

import System
from System import Environment, EventHandler
from System.Collections.Generic import List
from System.Diagnostics import Process
from System.Windows import RoutedEventHandler, Thickness, Visibility, VerticalAlignment
from System.Windows.Controls import CheckBox, StackPanel, Orientation, TextBlock, TextChangedEventHandler
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Markup import XamlReader
from System.Windows.Media import BrushConverter
from System.Windows.Threading import Dispatcher, DispatcherFrame
from System.Windows.Forms import FolderBrowserDialog, DialogResult

from Autodesk.Revit import DB
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons, TaskDialogCommandLinkId, TaskDialogResult

from pyrevit import forms, revit, script


doc = revit.doc
uidoc = revit.uidoc
app = doc.Application

TOOL = "Family Export"
FORMAT = "bd-family"
FORMAT_VERSION = 4
FOLDER = "Family Transfer"

# Settings and views every family has. Anything else that is not read gets reported
HOUSEKEEPING = set([
    "AppearanceAssetElement", "AreaVolumeSettings", "AssemblyCodeTable", "BasePoint", "DatumPlane",
    "DefaultDivideSettings", "Element", "ElementType", "Family", "FillPatternElement", "GraphicsStyle",
    "InternalOrigin", "KeynoteTable", "Level", "LinePatternElement", "LoadCase", "LoadNature", "Material",
    "ParameterElement", "Phase", "PhaseFilter", "PrintSetting", "ProjectInfo", "PropertySetElement",
    "SharedParameterElement", "Sketch", "SketchPlane", "StructuralSettings", "SunAndShadowSettings",
    "View", "View3D", "ViewPlan", "ViewSection", "ViewSheet", "ViewNavigationToolSettings", "Viewport"])

UNIT_SPECS = ["Length", "Angle", "Area", "Volume", "Slope", "Number", "Currency"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def eid_int(eid):
    if eid is None:
        return None
    try:
        return int(eid.Value)
    except AttributeError:
        return int(eid.IntegerValue)


def is_valid_id(eid):
    return eid is not None and eid_int(eid) != -1


def quiet(func, default=None):
    """Optional reading: returns default when the property does not apply."""
    try:
        return func()
    except Exception:
        return default


def is_a(obj, *names):
    for n in names:
        cls = getattr(DB, n, None)
        if cls is not None and isinstance(obj, cls):
            return True
    return False


def el_name(e):
    if e is None:
        return None
    try:
        return DB.Element.Name.__get__(e)
    except Exception:
        return quiet(lambda: e.Name)


def cat_builtin(cat):
    if cat is None:
        return None
    v = quiet(lambda: str(cat.BuiltInCategory))
    if v and v != "INVALID":
        return v
    return quiet(lambda: str(System.Enum.ToObject(DB.BuiltInCategory, eid_int(cat.Id))))


def el_cat(e):
    return cat_builtin(quiet(lambda: e.Category)) or ""


def xyz(p):
    """Full precision, Revit internal feet."""
    return None if p is None else [float(p.X), float(p.Y), float(p.Z)]


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def add(a, b, k=1.0):
    return [a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k]


def unit(a):
    n = math.sqrt(dot(a, a))
    return [c / n for c in a]


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def P(a):
    return DB.XYZ(a[0], a[1], a[2])


# ---------------------------------------------------------------------------
# From saved data back to geometry: used to prove that the saved data is enough
# ---------------------------------------------------------------------------

def make_curve(d, off):
    """A Revit curve from the saved description, moved by off."""
    m = lambda p: P(add(p, off))
    c = d["class"]
    if c == "Line":
        return DB.Line.CreateBound(m(d["start"]), m(d["end"]))
    if c == "Arc" and d["bound"]:
        return DB.Arc.Create(m(d["start"]), m(d["end"]), m(d["mid"]))
    if c == "Arc":
        return DB.Arc.Create(m(d["center"]), d["radius"], 0.0, 2.0 * math.pi, P(d["x"]), P(d["y"]))
    if c == "Ellipse":
        return DB.Ellipse.CreateCurve(m(d["center"]), d["rx"], d["ry"], P(d["x"]), P(d["y"]),
                                      d.get("p0", 0.0), d.get("p1", 2.0 * math.pi))
    pts = List[DB.XYZ]()
    for q in d["points"]:
        pts.Add(m(q))
    if c == "NurbSpline":
        knots, weights = List[float](), List[float]()
        for k in d["knots"]:
            knots.Add(k)
        for w in d["weights"]:
            weights.Add(w)
        return DB.NurbSpline.CreateCurve(d["degree"], knots, pts, weights)
    return DB.HermiteSpline.Create(pts, bool(d.get("periodic")))


def make_curves(curves, off):
    """Revit wants a full circle or ellipse as two halves."""
    out = []
    for d in curves:
        whole = not d["bound"] or (d["class"] == "Ellipse" and d.get("p1", 7.0) - d.get("p0", 0.0) > 2.0 * math.pi - 1e-6)
        if whole and d["class"] in ("Arc", "Ellipse"):
            o, x, y = P(add(d["center"], off)), P(d["x"]), P(d["y"])
            for a in (0.0, math.pi):
                if d["class"] == "Arc":
                    out.append(DB.Arc.Create(o, d["radius"], a, a + math.pi, x, y))
                else:
                    out.append(DB.Ellipse.CreateCurve(o, d["rx"], d["ry"], x, y, a, a + math.pi))
        else:
            out.append(make_curve(d, off))
    return out


def make_loop(curves, off):
    loop = DB.CurveLoop()
    for c in make_curves(curves, off):
        loop.Append(c)
    return loop


def make_loops(sketch, off):
    out = List[DB.CurveLoop]()
    for c in sketch["loops"]:
        out.Add(make_loop(c, off))
    return out


def solid_from(d):
    """The solid described by the saved data of one form. Uses nothing from the live element."""
    G = DB.GeometryCreationUtilities
    if d["class"] == "Extrusion":
        lo, hi = min(d["start"], d["end"]), max(d["start"], d["end"])
        n = d["direction"]
        return G.CreateExtrusionGeometry(make_loops(d["sketch"], [c * lo for c in n]), P(n), hi - lo)
    if d["class"] == "Blend":
        n = d["direction"]
        base = d["bottom_sketch"]["plane"]["origin"]
        gap = dot(sub(d["top_sketch"]["plane"]["origin"], base), n)
        return G.CreateBlendGeometry(make_loop(d["bottom_sketch"]["loops"][0], [c * d["bottom"] for c in n]),
                                     make_loop(d["top_sketch"]["loops"][0], [c * (d["top"] - gap) for c in n]), None)
    if d["class"] == "Sweep":
        zero = [0.0, 0.0, 0.0]
        path = [c for loop in d["path_sketch"]["loops"] for c in loop]
        pl = d["profile_sketch"]["plane"]
        for i, c in enumerate(make_curves(path, zero)):
            for t in (0.0, 0.5, 1.0):
                at = xyz(c.Evaluate(t, True))
                along = unit(xyz(c.ComputeDerivatives(t, True).BasisX))
                if abs(dot(sub(at, pl["origin"]), pl["normal"])) < 1e-6 and abs(abs(dot(along, pl["normal"])) - 1.0) < 1e-6:
                    a, b = c.GetEndParameter(0), c.GetEndParameter(1)
                    return G.CreateSweptGeometry(make_loop(path, zero), i, a + (b - a) * t,
                                                 make_loops(d["profile_sketch"], zero))
        raise ValueError("the profile does not sit on the path")
    if d["class"] == "Revolution":
        z = unit(sub(d["axis"]["end"], d["axis"]["start"]))
        o = d["axis"]["start"]
        far = max((c.get("mid") or c["center"] for loop in d["sketch"]["loops"] for c in loop),
                  key=lambda q: dot(cross(sub(q, o), z), cross(sub(q, o), z)))
        x = sub(far, o)
        x = unit(add(x, z, -dot(x, z)))
        y = cross(z, x)
        a, b = d["start"], d["end"]
        if dot(y, d["direction"]) < 0:
            a, b = -b, -a
        return G.CreateRevolvedGeometry(DB.Frame(P(o), P(x), P(y), P(z)), make_loops(d["sketch"], [0.0, 0.0, 0.0]), a, b)
    raise ValueError("this kind of shape is not checked")


def solid_centre(g):
    """Centre of a solid from its fine mesh. Revit's own ComputeCentroid can be millimetres off on round
    shapes. Returns (centre, corner points)."""
    c = DB.SolidOrShellTessellationControls()
    c.LevelOfDetail = 1.0
    mesh = DB.SolidUtils.TessellateSolidOrShell(g, c)
    total, acc, pts, first = 0.0, [0.0, 0.0, 0.0], [], None
    for i in range(mesh.ShellComponentCount):
        part = mesh.GetShellComponent(i)
        v = [xyz(part.GetVertex(k)) for k in range(part.VertexCount)]
        pts.extend(v)
        first = first or v[0]
        for k in range(part.TriangleCount):
            t = part.GetTriangle(k)
            a, b, d = [sub(v[j], first) for j in (t.VertexIndex0, t.VertexIndex1, t.VertexIndex2)]
            w = dot(a, cross(b, d))
            total += w
            acc = [q + w * (x + y + z) for q, x, y, z in zip(acc, a, b, d)]
    return add(first, acc, 0.25 / total), pts


def measure_solids(solids):
    """[volume, surface area, centre x y z, min x y z, max x y z]"""
    vol, area = 0.0, 0.0
    cen = [0.0, 0.0, 0.0]
    pts = []
    for g in solids:
        v = abs(g.Volume)
        if v < 1e-12:
            continue
        c, p = solid_centre(g)
        vol += v
        area += g.SurfaceArea
        cen = add(cen, c, v)
        pts.extend(p)
    if not pts:
        return None
    return [vol, area] + [c / vol for c in cen] + [f(q[i] for q in pts) for f in (min, max) for i in (0, 1, 2)]


def line_ends(e):
    """Both ends and the middle of a line, so the flex check sees lines that stay behind."""
    c = quiet(lambda: e.GeometryCurve)
    if c is None or not c.IsBound:
        return None
    return [xyz(c.GetEndPoint(0)), xyz(c.GetEndPoint(1)), xyz(c.Evaluate(0.5, True))]


def ser_curve(c):
    if c is None:
        return None
    o = {"class": c.GetType().Name, "bound": c.IsBound}
    if c.IsBound:
        o["start"] = xyz(c.GetEndPoint(0))
        o["end"] = xyz(c.GetEndPoint(1))
        o["mid"] = xyz(c.Evaluate(0.5, True))
    if is_a(c, "Line"):
        o["origin"] = xyz(c.Origin)
        o["direction"] = xyz(c.Direction)
    elif is_a(c, "Arc"):
        o["center"] = xyz(c.Center)
        o["radius"] = float(c.Radius)
        o["x"] = xyz(c.XDirection)
        o["y"] = xyz(c.YDirection)
    elif is_a(c, "Ellipse"):
        o["center"] = xyz(c.Center)
        o["rx"] = float(c.RadiusX)
        o["ry"] = float(c.RadiusY)
        o["x"] = xyz(c.XDirection)
        o["y"] = xyz(c.YDirection)
        if c.IsBound:
            o["p0"] = float(c.GetEndParameter(0))
            o["p1"] = float(c.GetEndParameter(1))
    elif is_a(c, "NurbSpline"):
        o["degree"] = int(c.Degree)
        o["points"] = [xyz(p) for p in c.CtrlPoints]
        o["knots"] = [float(k) for k in c.Knots]
        o["weights"] = [float(w) for w in c.Weights]
    elif is_a(c, "HermiteSpline"):
        o["points"] = [xyz(p) for p in c.ControlPoints]
        o["periodic"] = c.IsPeriodic
    return o


VIS_FLAGS = ["IsShownInCoarse", "IsShownInMedium", "IsShownInFine", "IsShownInFrontBack",
             "IsShownInLeftRight", "IsShownInTopBottom", "IsShownInPlanRCPCut"]


def ser_visibility(e):
    v = quiet(lambda: e.GetVisibility())
    if v is None:
        return None
    o = {"type": quiet(lambda: str(v.VisibilityType))}
    for n in VIS_FLAGS:
        val = quiet(lambda: getattr(v, n))
        if val is not None:
            o[n] = bool(val)
    return o


def ser_pattern(e):
    """The full drawing of a hatch, so it can be made again where it does not exist."""
    if e is None:
        return None
    f = e.GetFillPattern()
    return {"name": f.Name, "target": str(f.Target), "orientation": str(f.HostOrientation), "solid": f.IsSolidFill,
            "grids": [] if f.IsSolidFill else [
                {"angle": float(g.Angle), "origin": [float(g.Origin.U), float(g.Origin.V)], "offset": float(g.Offset),
                 "shift": float(g.Shift), "segments": [float(x) for x in g.GetSegments()]} for g in f.GetFillGrids()]}


def subcategory_name(e):
    """Forms return a category here, lines return a graphics style."""
    s = quiet(lambda: e.Subcategory)
    if s is None:
        return None
    return quiet(lambda: s.GraphicsStyleCategory.Name) or quiet(lambda: s.Name)


# ---------------------------------------------------------------------------
# One family
# ---------------------------------------------------------------------------

def what_name(o):
    return u"{0} {1}".format(o["class"], o["id"])


def same_place(want, got):
    """How far two measured shapes are apart, or 0 when they are in the same place. Revit's mesh of a round
    shape can be uneven, which shifts its centre by millimetres. The outer corners are exact, so they decide
    when the centres are close."""
    centre = max(abs(a - b) for a, b in zip(want[2:5], got[2:5]))
    corners = max(abs(a - b) for a, b in zip(want[5:11], got[5:11]))
    size = max(b - a for a, b in zip(want[5:8], want[8:11]))
    return 0.0 if centre <= 0.0017 or (corners <= 0.0017 and centre <= 0.04 * size) else centre


def same_solid(real, made):
    """None when both solids are the same, or what differs."""
    bad = []
    if abs(real[0] - made[0]) > max(2e-6, real[0] * 0.001):
        bad.append(u"volume {0:.6f} instead of {1:.6f} cubic feet".format(made[0], real[0]))
    off = same_place(real, made)
    if off > 0.0017:          # half a millimetre
        bad.append(u"centre is off by {0:.2f} mm".format(off * 304.8))
    return u", ".join(bad) or None


class Exporter(object):
    def __init__(self, fd, name):
        self.fd = fd
        self.name = name
        self.fm = fd.FamilyManager
        self.log = []            # everything found but not captured
        self.materials = {}
        self.nested = {}         # family name -> Family
        self.planes = []
        self.levels = []
        self.forms = []          # live elements, measured while flexing
        self.instances = []
        self.live_planes = []
        self.live_lines = []
        self.sketch_lines = {}   # sketch id -> its line elements
        self.checks = []         # [shape, None or what is wrong]

    def miss(self, what, why):
        self.log.append(u"{0}: {1}".format(what, why))

    def read(self, out, key, func, what):
        try:
            out[key] = func()
        except Exception as ex:
            self.miss(u"{0} / {1}".format(what, key), ex)

    # -- values -------------------------------------------------------------

    def value_ref(self, eid):
        """A parameter value that points at another element, described by name."""
        if not is_valid_id(eid):
            return None
        e = quiet(lambda: self.fd.GetElement(eid))
        if e is None:
            return None
        if is_a(e, "Material"):
            self.add_material(e)
            return {"kind": "material", "name": e.Name}
        if is_a(e, "FamilySymbol"):
            self.nested[e.Family.Name] = e.Family
            return {"kind": "symbol", "family": e.Family.Name, "name": el_name(e),
                    "category": cat_builtin(e.Category)}
        return {"kind": "other", "class": e.GetType().Name, "name": el_name(e)}

    def add_material(self, m):
        if m.Name in self.materials:
            return
        def rgb(c):
            return [int(c.Red), int(c.Green), int(c.Blue)]
        self.materials[m.Name] = {
            "color": quiet(lambda: rgb(m.Color)),
            "transparency": quiet(lambda: int(m.Transparency)),
            "shininess": quiet(lambda: int(m.Shininess)),
            "smoothness": quiet(lambda: int(m.Smoothness)),
            "class": quiet(lambda: m.MaterialClass),
            "surface_color": quiet(lambda: rgb(m.SurfaceForegroundPatternColor)),
            "cut_color": quiet(lambda: rgb(m.CutForegroundPatternColor)),
            "surface_pattern": quiet(lambda: el_name(self.fd.GetElement(m.SurfaceForegroundPatternId))),
            "cut_pattern": quiet(lambda: el_name(self.fd.GetElement(m.CutForegroundPatternId))),
            "surface_fill": quiet(lambda: ser_pattern(self.fd.GetElement(m.SurfaceForegroundPatternId))),
            "cut_fill": quiet(lambda: ser_pattern(self.fd.GetElement(m.CutForegroundPatternId))),
            "appearance": quiet(lambda: el_name(self.fd.GetElement(m.AppearanceAssetId))),
        }

    def ser_params(self, e):
        """Editable parameters of an element."""
        out = []
        for p in e.Parameters:
            if quiet(lambda: p.IsReadOnly, True):
                continue
            o = {"name": quiet(lambda: p.Definition.Name),
                 "builtin": quiet(lambda: str(p.Definition.BuiltInParameter)),
                 "storage": str(p.StorageType)}
            st = p.StorageType
            if st == DB.StorageType.Double:
                o["value"] = float(p.AsDouble())
            elif st == DB.StorageType.Integer:
                o["value"] = int(p.AsInteger())
            elif st == DB.StorageType.String:
                o["value"] = p.AsString()
            elif st == DB.StorageType.ElementId:
                o["value"] = self.value_ref(p.AsElementId())
            out.append(o)
        return out

    def type_value(self, ft, fp):
        if not ft.HasValue(fp):
            return None
        st = fp.StorageType
        if st == DB.StorageType.Double:
            return float(ft.AsDouble(fp))
        if st == DB.StorageType.Integer:
            return int(ft.AsInteger(fp))
        if st == DB.StorageType.String:
            return ft.AsString(fp)
        if st == DB.StorageType.ElementId:
            return self.value_ref(ft.AsElementId(fp))
        return None

    # -- setup --------------------------------------------------------------

    def ser_setup(self):
        fam = self.fd.OwnerFamily
        o = {"name": self.name,
             "category": {"name": fam.FamilyCategory.Name, "builtin": cat_builtin(fam.FamilyCategory)},
             "placement": str(fam.FamilyPlacementType),
             "hosting": quiet(lambda: fam.get_Parameter(DB.BuiltInParameter.FAMILY_HOSTING_BEHAVIOR).AsInteger(), 0),
             "parameters": self.ser_params(fam),
             "units": {}, "subcategories": []}
        units = self.fd.GetUnits()
        for n in UNIT_SPECS:
            u = quiet(lambda: units.GetFormatOptions(getattr(DB.SpecTypeId, n)).GetUnitTypeId().TypeId)
            if u:
                o["units"][n] = u
        for c in fam.FamilyCategory.SubCategories:
            o["subcategories"].append({
                "name": c.Name,
                "projection_weight": quiet(lambda: int(c.GetLineWeight(DB.GraphicsStyleType.Projection))),
                "cut_weight": quiet(lambda: int(c.GetLineWeight(DB.GraphicsStyleType.Cut))),
                "color": quiet(lambda: [int(c.LineColor.Red), int(c.LineColor.Green), int(c.LineColor.Blue)]),
            })
        return o

    # -- parameters and types -----------------------------------------------

    def ser_links(self, fp):
        out = []
        for p in fp.AssociatedParameters:
            e = quiet(lambda: p.Element)
            if e is None:
                self.miss("Parameter link", u"owner of {0} not returned".format(fp.Definition.Name))
                continue
            link = {"id": eid_int(e.Id), "class": e.GetType().Name,
                    "parameter": p.Definition.Name,
                    "builtin": quiet(lambda: str(p.Definition.BuiltInParameter))}
            if is_a(e, "FamilySymbol"):
                self.nested[e.Family.Name] = e.Family
                link["symbol"] = {"family": e.Family.Name, "name": el_name(e)}
            out.append(link)
        return out

    def ser_parameters(self):
        out = []
        cur = self.fm.CurrentType
        for fp in self.fm.GetParameters() if hasattr(self.fm, "GetParameters") else self.fm.Parameters:
            d = fp.Definition
            o = {"name": d.Name,
                 "builtin": quiet(lambda: str(d.BuiltInParameter)),
                 "storage": str(fp.StorageType),
                 "data_type": quiet(lambda: d.GetDataType().TypeId) or "",
                 "group": quiet(lambda: d.GetGroupTypeId().TypeId) or "",
                 "is_instance": fp.IsInstance,
                 "is_reporting": fp.IsReporting,
                 "formula": fp.Formula,
                 "is_shared": fp.IsShared,
                 "value": None}
            if fp.IsShared:
                o["guid"] = str(fp.GUID)
            if cur is not None:
                self.read(o, "value", lambda: self.type_value(cur, fp), u"Parameter {0}".format(d.Name))
            self.read(o, "links", lambda: self.ser_links(fp), u"Parameter {0}".format(d.Name))
            out.append(o)
        return out

    def ser_types(self, params):
        """Only what a type stores itself: formulas work out the rest."""
        fixed = [p["name"] for p in params if not p["formula"]]
        fps = dict((fp.Definition.Name, fp) for fp in self.fm.Parameters)
        out = []
        for ft in self.fm.Types:
            if not (ft.Name or "").strip():
                continue
            vals = {}
            for n in fixed:
                try:
                    vals[n] = self.type_value(ft, fps[n])
                except Exception as ex:
                    self.miss(u"Type {0} / {1}".format(ft.Name, n), ex)
            out.append({"name": ft.Name, "values": vals})
        return out

    # -- planes, levels, sketches -------------------------------------------

    def ser_plane(self, rp):
        named = quiet(lambda: rp.get_Parameter(DB.BuiltInParameter.DATUM_TEXT).AsString())
        self.live_planes.append(rp)
        return {"id": eid_int(rp.Id), "name": rp.Name, "named": bool(named),
                "bubble": xyz(rp.BubbleEnd), "free": xyz(rp.FreeEnd),
                "normal": xyz(rp.Normal), "direction": xyz(rp.Direction),
                "parameters": [p for p in self.ser_params(rp) if p["storage"] == "Integer"]}

    def ser_sketch_plane(self, sp):
        pl = sp.GetPlane()
        o = {"origin": xyz(pl.Origin), "x": xyz(pl.XVec), "y": xyz(pl.YVec),
             "normal": xyz(pl.Normal), "name": el_name(sp), "host": None}
        same = []
        for p in self.planes:
            on = abs(dot(sub(p["bubble"], o["origin"]), o["normal"])) < 1e-6
            if on and abs(abs(dot(p["normal"], o["normal"])) - 1.0) < 1e-6 and p["name"] == o["name"]:
                same.append(p)
        if same:
            o["host"] = {"kind": "plane", "id": same[0]["id"]}
            if len(same) > 1:
                self.miss("Sketch plane", u"{0} planes share the same place and name, the first was used".format(len(same)))
        else:
            for lv in self.levels:
                if lv["name"] == o["name"] and abs(o["origin"][2] - lv["elevation"]) < 1e-6:
                    o["host"] = {"kind": "level", "id": lv["id"]}
        return o

    def ser_sketch(self, sk):
        loops = []
        live = self.sketch_lines[eid_int(sk.Id)] = []
        for loop in sk.Profile:
            row = []
            for c in loop:
                d = ser_curve(c)
                d["id"] = quiet(lambda: eid_int(c.Reference.ElementId))
                e = quiet(lambda: self.fd.GetElement(c.Reference.ElementId))
                if e is not None:
                    live.append(e)
                d["style"] = quiet(lambda: self.fd.GetElement(c.Reference.ElementId).LineStyle.Name)
                row.append(d)
            loops.append(row)
        return {"id": eid_int(sk.Id), "plane": self.ser_sketch_plane(sk.SketchPlane), "loops": loops}

    def owned_sketch(self, e):
        for i in e.GetDependentElements(DB.ElementClassFilter(DB.Sketch)):
            s = quiet(lambda: self.ser_sketch(self.fd.GetElement(i)))
            if s is not None and s["loops"]:
                return s
        return None

    # -- forms --------------------------------------------------------------

    def ser_form(self, e):
        o = {"id": eid_int(e.Id), "class": e.GetType().Name,
             "is_solid": e.IsSolid, "visible": quiet(lambda: e.Visible),
             "visibility": ser_visibility(e), "subcategory": subcategory_name(e),
             "parameters": self.ser_params(e)}
        sk = lambda s: None if s is None else self.ser_sketch(s)
        if is_a(e, "Extrusion"):
            o["sketch"] = sk(e.Sketch)
            o["start"] = float(e.StartOffset)
            o["end"] = float(e.EndOffset)
        elif is_a(e, "Blend"):
            o["bottom_sketch"] = sk(e.BottomSketch)
            o["top_sketch"] = sk(e.TopSketch)
            o["vertex_pairs"] = quiet(lambda: [[int(v.Bottom), int(v.Top)] for v in e.GetVertexConnectionMap()])
            o["bottom"] = float(e.BottomOffset)
            o["top"] = float(e.TopOffset)
        elif is_a(e, "Revolution"):
            o["sketch"] = sk(e.Sketch)
            o["axis"] = ser_curve(e.Axis.GeometryCurve)
            o["axis"]["id"] = eid_int(e.Axis.Id)
            if o["sketch"] is not None:
                # Revit lists the axis with the outlines, as a loop that does not close
                o["sketch"]["loops"] = [k for k in o["sketch"]["loops"]
                                        if not (len(k) == 1 and (k[0]["id"] == o["axis"]["id"] or k[0]["class"] == "Line"))]
            o["start"] = float(e.StartAngle)
            o["end"] = float(e.EndAngle)
        elif is_a(e, "Sweep"):
            o["path_sketch"] = sk(quiet(lambda: e.PathSketch))
            o["profile_sketch"] = sk(quiet(lambda: e.ProfileSketch))
            o["segmented"] = quiet(lambda: e.IsTrajectorySegmentationEnabled)
            o["segment_angle"] = quiet(lambda: float(e.MaxSegmentAngle))
            if o["path_sketch"] is None:
                self.miss("Sweep {0}".format(o["id"]), "its path was picked from edges, which is not supported yet")
            if o["profile_sketch"] is None:
                self.miss("Sweep {0}".format(o["id"]), "it uses a loaded profile, which is not supported yet")
        else:
            self.miss(u"{0} {1}".format(o["class"], o["id"]), "form type not supported yet")
        self.forms.append(e)
        real = self.measure_form(e)
        if real is None:
            self.checks.append([what_name(o), "not checked: Revit returned no solid"])
            return o
        try:
            self.find_direction(o, real)
            made = measure_solids([solid_from(o)])
        except Exception as ex:
            self.checks.append([what_name(o), u"not checked: {0}".format(ex)])
            return o
        self.checks.append([what_name(o), same_solid(real, made)])
        return o

    def find_direction(self, o, real):
        """Revit does not say which way a shape grows from its sketch, and the sketch plane's normal
        is often the opposite. So both ways are built, and the one that matches the real shape is saved."""
        key = {"Extrusion": "sketch", "Blend": "bottom_sketch", "Revolution": "sketch"}.get(o["class"])
        if key is None:
            return
        n = o[key]["plane"]["normal"]
        best = None
        for k in (1.0, -1.0):
            o["direction"] = [c * k for c in n]
            made = measure_solids([solid_from(o)])
            off = abs(dot(sub(made[2:5], real[2:5]), n))
            if best is None or off < best[0] - 1e-9:
                best = (off, o["direction"])
        o["direction"] = best[1]

    # -- everything else ----------------------------------------------------

    def ser_line(self, e):
        self.live_lines.append(e)
        return {"id": eid_int(e.Id), "class": e.GetType().Name,
                "symbolic": is_a(e, "SymbolicCurve"),
                "reference_line": bool(quiet(lambda: e.IsReferenceLine)) or el_cat(e) == "OST_ReferenceLines",
                "curve": ser_curve(e.GeometryCurve),
                "plane": self.ser_sketch_plane(e.SketchPlane),
                "subcategory": subcategory_name(e),
                "visibility": ser_visibility(e),
                "parameters": [p for p in self.ser_params(e) if p["storage"] == "Integer"]}

    def ser_instance(self, fi):
        fam = fi.Symbol.Family
        self.nested[fam.Name] = fam
        self.instances.append(fi)
        t = fi.GetTransform()
        return {"id": eid_int(fi.Id), "family": fam.Name, "type": el_name(fi.Symbol),
                "origin": xyz(t.Origin), "x": xyz(t.BasisX), "y": xyz(t.BasisY), "z": xyz(t.BasisZ),
                "hand_flipped": quiet(lambda: fi.HandFlipped, False),
                "facing_flipped": quiet(lambda: fi.FacingFlipped, False),
                "visibility": ser_visibility(fi),
                "parameters": self.ser_params(fi)}

    def ser_control(self, e):
        v = quiet(lambda: self.fd.GetElement(e.OwnerViewId))
        return {"id": eid_int(e.Id), "shape": str(e.Shape), "origin": xyz(e.Origin), "view": el_name(v)}

    # -- references, dimensions, locks --------------------------------------

    def ser_ref(self, ref):
        """Describes a target without Revit's own ids, so it can be found again."""
        e = self.fd.GetElement(ref.ElementId)
        if e is None:
            return {"kind": "unknown"}
        o = {"id": eid_int(e.Id), "class": e.GetType().Name}
        st = quiet(lambda: ref.ConvertToStableRepresentation(self.fd)) or ""
        if st.startswith(e.UniqueId):
            o["suffix"] = st[len(e.UniqueId):]
        if is_a(e, "ReferencePlane"):
            o["kind"] = "plane"
        elif e.GetType().Name == "DatumPlane":
            o["kind"] = "datum"         # a sketch's own helper plane, only used by automatic dimensions
        elif is_a(e, "Level"):
            o["kind"] = "level"
        elif is_a(e, "CurveElement"):
            o["kind"] = "curve"
            o["curve"] = ser_curve(e.GeometryCurve)
            m = re.search(r"LINEAR/([01])$", st)
            if m:
                o["point"] = o["curve"]["start" if m.group(1) == "0" else "end"]
            elif ":0:" not in st:
                o["special"] = True      # for example the centre of an arc
        elif is_a(e, "FamilyInstance"):
            o["kind"] = "instance"
            o["ref_name"] = quiet(lambda: e.GetReferenceName(ref))
            o["ref_type"] = quiet(lambda: str(e.GetReferenceType(ref)))
        else:
            g = quiet(lambda: e.GetGeometryObjectFromReference(ref))
            o["kind"] = "face"
            if is_a(g, "PlanarFace"):
                o["normal"] = xyz(g.FaceNormal)
                o["origin"] = xyz(g.Origin)
            elif is_a(g, "CylindricalFace"):
                o["axis"] = xyz(g.Axis)
                o["origin"] = xyz(g.Origin)
                o["radius"] = quiet(lambda: float(g.get_Radius(0).GetLength()))
            elif is_a(g, "Edge"):
                o["kind"] = "edge"
                o["curve"] = ser_curve(g.AsCurve())
            else:
                o["kind"] = "unknown"
                self.miss(u"Reference to {0} {1}".format(o["class"], o["id"]), "not a flat face, round face or edge")
        return o

    def ser_dimension(self, dm):
        o = {"id": eid_int(dm.Id), "shape": quiet(lambda: str(dm.DimensionShape)),
             "refs": [self.ser_ref(r) for r in dm.References],
             "locked": quiet(lambda: dm.IsLocked),
             "equal": bool(quiet(lambda: dm.AreSegmentsEqual, False)),
             "curve": quiet(lambda: ser_curve(dm.Curve)),
             "value": quiet(lambda: float(dm.Value)),
             "view": None, "label": None}
        lab = quiet(lambda: dm.FamilyLabel)
        if lab is not None:
            o["label"] = lab.Definition.Name
        v = quiet(lambda: dm.View)
        if v is not None:
            o["view"] = {"name": el_name(v), "direction": quiet(lambda: xyz(v.ViewDirection)),
                         "type": quiet(lambda: str(v.ViewType))}
        if (quiet(lambda: dm.NumberOfSegments) or 0) > 1:
            o["segments_locked"] = quiet(lambda: [bool(s.IsLocked) for s in dm.Segments])
        return o

    # -- flexing ------------------------------------------------------------

    def measure_form(self, e):
        opt = DB.Options()
        opt.IncludeNonVisibleObjects = True
        return measure_solids([g for g in quiet(lambda: list(e.get_Geometry(opt)), [])
                               if is_a(g, "Solid") and g.Edges.Size > 0])

    def measure(self):
        """Same measurement in both tools: sizes of forms, position of planes and instances."""
        out = {}
        for e in self.forms:
            m = self.measure_form(e)
            if m is not None:
                out["form {0}".format(eid_int(e.Id))] = m
        for e in self.live_lines:
            m = line_ends(e)
            if m is not None:
                out["line {0}".format(eid_int(e.Id))] = m
        for rp in self.live_planes:
            n, b = rp.Normal, rp.BubbleEnd
            out["plane {0}".format(eid_int(rp.Id))] = [abs(n.X * b.X + n.Y * b.Y + n.Z * b.Z)]
        for fi in self.instances:
            out["instance {0}".format(eid_int(fi.Id))] = xyz(fi.GetTransform().Origin)
        return out

    def flex_steps(self, params, types):
        steps = [{"type": t["name"]} for t in types]
        for p in params:
            if p["formula"] or p["is_reporting"] or p["value"] is None:
                continue
            kind = p["data_type"].split(":")[-1].split("-")[0]
            v = p["value"]
            if kind == "length":
                steps.append({"param": p["name"], "value": v + max(abs(v) * 0.1, 0.02)})
            elif kind == "angle":
                steps.append({"param": p["name"], "value": v * 0.9 if abs(v) > 0.01 else 0.2})
            elif kind == "spec.bool":
                steps.append({"param": p["name"], "value": 0 if v else 1})
        wall = self.first_wall()
        if wall is not None and quiet(lambda: wall.WallType.GetCompoundStructure()) is not None:
            # Walls in a project are rarely as thick as the one in the family
            steps.append({"wall": float(wall.Width) + 0.3})
        return steps

    def first_wall(self):
        return DB.FilteredElementCollector(self.fd).OfClass(DB.Wall).FirstElement()

    def widen_wall(self, width):
        wt = self.first_wall().WallType
        cs = wt.GetCompoundStructure()
        i = cs.GetFirstCoreLayerIndex()
        cs.SetLayerWidth(i, cs.GetLayerWidth(i) + width - self.first_wall().Width)
        wt.SetCompoundStructure(cs)

    def run_flex(self, steps):
        """Works on the copy in memory and is always rolled back."""
        t = DB.Transaction(self.fd, "Flex test")
        t.Start()
        try:
            base = self.measure()
            for s in steps:
                st = DB.SubTransaction(self.fd)
                st.Start()
                try:
                    if "type" in s:
                        for ft in self.fm.Types:
                            if ft.Name == s["type"]:
                                self.fm.CurrentType = ft
                    elif "wall" in s:
                        self.widen_wall(s["wall"])
                    else:
                        self.fm.Set(self.fm.get_Parameter(s["param"]), s["value"])
                    self.fd.Regenerate()
                    now = self.measure()
                    # Only what moved is stored
                    s["result"] = dict((k, v) for k, v in now.items() if v != base.get(k))
                    s["gone"] = [k for k in base if k not in now]
                except Exception as ex:
                    s["failed"] = str(ex)
                st.RollBack()
        finally:
            t.RollBack()
        return {"exact": True, "base": base, "steps": steps}

    # -- all ----------------------------------------------------------------

    def run(self):
        out = self.ser_setup()
        elements = list(DB.FilteredElementCollector(self.fd).WhereElementIsNotElementType().ToElements())
        for e in elements:
            if is_a(e, "Level"):
                self.levels.append({"id": eid_int(e.Id), "name": e.Name, "elevation": float(e.Elevation)})
        for e in elements:
            if is_a(e, "ReferencePlane"):
                self.planes.append(self.ser_plane(e))

        params = self.ser_parameters()
        types = self.ser_types(params)
        out.update({"levels": self.levels, "planes": self.planes, "family_parameters": params, "types": types,
                    "current_type": quiet(lambda: self.fm.CurrentType.Name)})
        groups = dict((k, []) for k in ("forms", "lines", "instances", "regions", "openings", "joins",
                                        "controls", "dimensions", "locks"))
        auto = 0
        hidden, texts, census = [], [], {}
        for e in elements:
            what = u"{0} {1}".format(e.GetType().Name, eid_int(e.Id))
            try:
                if is_a(e, "Dimension"):
                    c = el_cat(e)
                    if c == "OST_WeakDims":
                        auto += 1
                        hidden.append(self.ser_dimension(e))
                    else:
                        groups["locks" if c == "OST_Constraints" else "dimensions"].append(self.ser_dimension(e))
                elif is_a(e, "CurveElement"):
                    # Lines inside a sketch are saved with the sketch
                    if el_cat(e) != "OST_SketchLines" and quiet(lambda: e.Category.Name) != "<Sketch>":
                        groups["lines"].append(self.ser_line(e))
                elif is_a(e, "FamilyInstance"):
                    groups["instances"].append(self.ser_instance(e))
                elif is_a(e, "GeomCombination"):
                    groups["joins"].append({"id": eid_int(e.Id), "members": [eid_int(m.Id) for m in e.AllMembers]})
                elif is_a(e, "FreeFormElement", "Form", "DirectShape", "ImportInstance"):
                    self.miss(what, "only the final shape exists, not how it was made")
                elif is_a(e, "GenericForm"):
                    groups["forms"].append(self.ser_form(e))
                elif is_a(e, "FilledRegion"):
                    sk = self.owned_sketch(e)
                    if sk is not None:
                        self.live_lines.extend(self.sketch_lines.get(sk["id"], []))
                    groups["regions"].append({"id": eid_int(e.Id), "sketch": sk,
                                              "masking": quiet(lambda: e.IsMasking),
                                              "parameters": self.ser_params(e),
                                              "visibility": ser_visibility(e)})
                elif is_a(e, "Opening"):
                    groups["openings"].append({"id": eid_int(e.Id), "sketch": self.owned_sketch(e),
                                               "host": quiet(lambda: eid_int(e.Host.Id))})
                elif is_a(e, "Control"):
                    groups["controls"].append(self.ser_control(e))
                elif is_a(e, "Wall"):
                    out["wall"] = {"id": eid_int(e.Id), "width": float(e.Width), "type": el_name(e.WallType),
                                   "faces": self.wall_faces(e)}
                elif is_a(e, "TextNote"):
                    texts.append({"text": e.Text, "origin": xyz(e.Coord),
                                  "view": el_name(self.fd.GetElement(e.OwnerViewId)),
                                  "view_type": quiet(lambda: str(self.fd.GetElement(e.OwnerViewId).ViewType)),
                                  "direction": quiet(lambda: xyz(self.fd.GetElement(e.OwnerViewId).ViewDirection))})
                elif is_a(e, "BaseArray", "ConnectorElement", "ModelText"):
                    self.miss(what, "not supported yet")
                elif not is_a(e, "ReferencePlane", "Level", "Material", "Sketch", "SketchPlane"):
                    k = u"{0} ({1})".format(e.GetType().Name, quiet(lambda: e.Category.Name) or "no category")
                    census[k] = census.get(k, 0) + 1
                    if census[k] == 1 and e.GetType().Name not in HOUSEKEEPING:
                        self.miss(k, "this kind of element is not read yet")
            except Exception as ex:
                self.miss(what, ex)
        out.update(groups)
        out["automatic_dimensions"] = auto
        out["automatic"] = hidden            # Revit makes these itself; kept for reference
        out["texts"] = texts
        out["not_read"] = census
        if quiet(lambda: DB.FamilySizeTableManager.GetFamilySizeTableManager(
                self.fd, self.fd.OwnerFamily.Id).NumberOfSizeTables, 0):
            self.miss("Lookup tables", "not supported yet")
        try:
            out["flex"] = self.run_flex(self.flex_steps(params, types))
        except Exception as ex:
            out["flex"] = None
            self.miss("Flex test", ex)
        out["materials"] = self.materials
        out["nested"] = sorted(self.nested.keys())
        try:
            self.find_loose_ends(out)
        except Exception as ex:          # a check may never cost the user the export
            self.miss("Completeness check", ex)
        out["recipe_check"] = [{"shape": n, "problem": w} for n, w in self.checks]
        out["not_captured"] = self.log
        return out

    def wall_faces(self, w):
        opt = DB.Options()
        out = []
        for g in quiet(lambda: list(w.get_Geometry(opt)), []):
            if is_a(g, "Solid"):
                out.extend({"normal": xyz(f.FaceNormal), "origin": xyz(f.Origin)}
                           for f in g.Faces if is_a(f, "PlanarFace") and abs(f.FaceNormal.Z) < 0.5)
        return out

    def find_loose_ends(self, out):
        """Everything a dimension, lock, link or join points at must be in the file too."""
        ids = set()
        for k in ("levels", "planes", "forms", "lines", "instances", "regions", "openings", "joins", "dimensions", "locks",
                  "controls"):
            ids.update(x.get("id") for x in out[k])
        if out.get("wall"):
            ids.add(out["wall"]["id"])
        sketches = []
        for x in out["forms"]:
            sketches += [x.get(k) for k in ("sketch", "bottom_sketch", "top_sketch", "path_sketch", "profile_sketch")]
            if x.get("axis"):
                ids.add(x["axis"]["id"])
        sketches += [x["sketch"] for x in out["regions"] + out["openings"]]
        for sk in sketches:
            for loop in (sk or {}).get("loops", []):
                ids.update(c.get("id") for c in loop)
        for kind in ("dimensions", "locks"):
            for d in out[kind]:
                for r in d["refs"]:
                    if r["kind"] != "unknown" and r.get("id") not in ids:
                        self.miss(u"{0} {1}".format(kind[:-1].capitalize(), d["id"]),
                                  u"it points at {0} {1}, which is not in the file".format(r.get("class"), r.get("id")))
        for p in out["family_parameters"]:
            for k in p.get("links") or []:
                if not k.get("symbol") and k["id"] not in ids:
                    self.miss(u"Parameter {0}".format(p["name"]),
                              u"it controls {0} {1}, which is not in the file".format(k["class"], k["id"]))
        for j in out["joins"]:
            if any(m not in ids for m in j["members"]):
                self.miss(u"Join {0}".format(j["id"]), "one of its shapes is not in the file")


def export_tree(fd, name, families):
    """Exports a family and everything nested in it. Each family is saved once."""
    if name in families:
        return
    families[name] = None
    ex = Exporter(fd, name)
    data = ex.run()
    families[name] = data
    for child, fam in ex.nested.items():
        if child in families:
            continue
        already = list(app.Documents)
        try:
            cd = fd.EditFamily(fam)
        except Exception as err:
            data["not_captured"].append(u"Nested family {0}: {1}".format(child, err))
            continue
        try:
            export_tree(cd, child, families)
        finally:
            if not any(d.Equals(cd) for d in already):
                cd.Close(False)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

COUNTS = [("family_parameters", "Parameters"), ("types", "Types"), ("planes", "Reference planes"),
          ("forms", "Shapes"), ("joins", "Joins and cuts"), ("lines", "Lines"), ("regions", "Masking regions"),
          ("openings", "Openings"), ("instances", "Nested instances"), ("dimensions", "Dimensions"),
          ("locks", "Locks"), ("automatic", "Automatic sketch dimensions"), ("controls", "Flip arrows"),
          ("texts", "Text notes"), ("materials", "Materials"), ("subcategories", "Subcategories")]


def check_counts(f):
    """(shapes that came back the same, shapes that differ, shapes not checked)"""
    good = len([c for c in f["recipe_check"] if c["problem"] is None])
    skipped = len([c for c in f["recipe_check"] if (c["problem"] or "").startswith("not checked")])
    return good, len(f["recipe_check"]) - good - skipped, skipped


def report_text(families, path):
    out = [u"FAMILY EXPORT", path, u"Revit {0} ({1})".format(app.VersionNumber, app.VersionBuild)]
    for n in sorted(families):
        f = families[n]
        out += [u"", u"=" * 78, n, u"=" * 78, u"", u"SAVED"]
        for key, label in COUNTS:
            if len(f[key]):
                out.append(u"    {0:<30}{1:>6}".format(label, len(f[key])))
        good, bad, skipped = check_counts(f)
        out += [u"", u"RECIPE CHECK: {0} of {1} shapes come back identical from the saved data".format(
            good, len(f["recipe_check"]))]
        for c in f["recipe_check"]:
            out.append(u"    {0} {1}{2}".format("OK  " if c["problem"] is None else "?   " if c["problem"].startswith("not checked") else "BAD ", c["shape"],
                                                "" if c["problem"] is None else u": " + c["problem"]))
        if f["flex"]:
            stuck = [x for x in f["flex"]["steps"] if "failed" in x]
            out += [u"", u"FLEX RECORD: {0} steps, {1} the original family itself could not do".format(
                len(f["flex"]["steps"]), len(stuck))]
        out += [u"", u"NOT SAVED"]
        out += [u"    {0}".format(m) for m in f["not_captured"]] or [u"    Nothing"]
        out += [u"", u"SEEN BUT LEFT OUT (views, settings and other items every family has)"]
        out += [u"    {0} x {1}".format(f["not_read"][k], k) for k in sorted(f["not_read"])]
    return u"\r\n".join(out)


def write_text(path, text):
    if not isinstance(text, unicode):
        text = text.decode("utf-8")
    with io.open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def family_of(e):
    if is_a(e, "FamilyInstance"):
        return quiet(lambda: e.Symbol.Family)
    if is_a(e, "FamilySymbol"):
        return e.Family
    if is_a(e, "Family"):
        return e
    return None


def project_families():
    """{category name: [families]} of everything that can be exported, sorted by name."""
    out = {}
    for fam in DB.FilteredElementCollector(doc).OfClass(DB.Family):
        if fam.IsInPlace or not fam.IsEditable:
            continue
        out.setdefault(quiet(lambda: fam.FamilyCategory.Name) or "Other", []).append(fam)
    for fams in out.values():
        fams.sort(key=lambda f: f.Name.lower())
    return out


def selected_families():
    """Ids of the families of whatever is selected in the model."""
    found = [family_of(doc.GetElement(i)) for i in uidoc.Selection.GetElementIds()]
    return set(eid_int(f.Id) for f in found if f is not None)


def find_origin(fam):
    """The insertion point inside the family, read from a placed one. Not every family marks it with a plane."""
    for sid in fam.GetFamilySymbolIds():
        for e in DB.FilteredElementCollector(doc).WherePasses(DB.FamilyInstanceFilter(doc, sid)):
            if e.SuperComponent is not None:
                continue
            p = quiet(lambda: e.GetTransform().Inverse.OfPoint(e.Location.Point))
            if p is not None:
                return xyz(p)
    return None


def safe_filename(text):
    return re.sub(r'[\\/:*?"<>|]+', "_", text or "Family").strip() or "Family"


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Family Export" Width="480" SizeToContent="Height"
        WindowStartupLocation="CenterScreen" ResizeMode="NoResize"
        Background="#161616" FontFamily="Segoe UI" FontSize="12" Foreground="#F4F4F4">
  <Window.Resources>
    <Style x:Key="Card" TargetType="Border">
      <Setter Property="Background" Value="#262626"/>
      <Setter Property="CornerRadius" Value="6"/>
      <Setter Property="Padding" Value="14,12"/>
      <Setter Property="Margin" Value="0,0,0,10"/>
    </Style>
    <Style x:Key="Head" TargetType="TextBlock">
      <Setter Property="Foreground" Value="#A8A8A8"/>
      <Setter Property="FontSize" Value="11"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Margin" Value="0,0,0,8"/>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Background" Value="#393939"/>
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="BorderBrush" Value="#525252"/>
      <Setter Property="CaretBrush" Value="#F4F4F4"/>
      <Setter Property="Padding" Value="6,5"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style x:Key="Btn" TargetType="Button">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Background" Value="#393939"/>
      <Setter Property="Padding" Value="16,7"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="b" Background="{TemplateBinding Background}" CornerRadius="4"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="b" Property="Opacity" Value="0.85"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter Property="Opacity" Value="0.4"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Primary" TargetType="Button" BasedOn="{StaticResource Btn}">
      <Setter Property="Background" Value="#F1C21B"/>
      <Setter Property="Foreground" Value="#161616"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
    </Style>
    <Style TargetType="CheckBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="CheckBox">
            <StackPanel Orientation="Horizontal" Background="Transparent">
              <Border x:Name="box" Width="18" Height="18" CornerRadius="4" Background="#393939"
                      BorderBrush="#8D8D8D" BorderThickness="1" VerticalAlignment="Center">
                <Grid>
                  <Path x:Name="mark" Data="M0,3.5 L3.5,7 L10,0" Stroke="#161616" StrokeThickness="2"
                        Visibility="Collapsed" VerticalAlignment="Center" HorizontalAlignment="Center"/>
                  <Rectangle x:Name="dash" Width="9" Height="2" Fill="#161616" Visibility="Collapsed"/>
                </Grid>
              </Border>
              <ContentPresenter Margin="9,0,0,0" VerticalAlignment="Center"/>
            </StackPanel>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="box" Property="Background" Value="#F1C21B"/>
                <Setter TargetName="box" Property="BorderBrush" Value="#F1C21B"/>
                <Setter TargetName="mark" Property="Visibility" Value="Visible"/>
              </Trigger>
              <Trigger Property="IsChecked" Value="{x:Null}">
                <Setter TargetName="box" Property="Background" Value="#F1C21B"/>
                <Setter TargetName="box" Property="BorderBrush" Value="#F1C21B"/>
                <Setter TargetName="dash" Property="Visibility" Value="Visible"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter Property="Opacity" Value="0.4"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style TargetType="ScrollBar">
      <Setter Property="Width" Value="8"/>
      <Setter Property="MinWidth" Value="8"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ScrollBar">
            <Track x:Name="PART_Track" IsDirectionReversed="True">
              <Track.Thumb>
                <Thumb>
                  <Thumb.Template>
                    <ControlTemplate TargetType="Thumb">
                      <Border Background="#6F6F6F" CornerRadius="4"/>
                    </ControlTemplate>
                  </Thumb.Template>
                </Thumb>
              </Track.Thumb>
            </Track>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Fold" TargetType="ToggleButton">
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Focusable" Value="False"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ToggleButton">
            <Border Background="Transparent" Width="20" Height="24">
              <Path x:Name="p" Data="M0,0 L4,4 L0,8" Stroke="#C6C6C6" StrokeThickness="1.5"
                    HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="p" Property="Data" Value="M0,0 L4,4 L8,0"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>
  <StackPanel Margin="18">
    <TextBlock Text="Family Export" FontSize="18" FontWeight="SemiBold"/>
    <TextBlock Text="Save families so they can be rebuilt in an older Revit version."
               Foreground="#A8A8A8" Margin="0,2,0,14" TextWrapping="Wrap"/>
    <Border Style="{StaticResource Card}">
      <StackPanel>
        <TextBlock Text="FAMILIES TO EXPORT" Style="{StaticResource Head}"/>
        <Grid Margin="0,0,0,6">
          <TextBox x:Name="tbSearch"/>
          <TextBlock x:Name="txtHint" Text="Search families or categories" Foreground="#8D8D8D" Margin="10,0,0,0"
                     VerticalAlignment="Center" IsHitTestVisible="False"/>
        </Grid>
        <Border Background="#393939" BorderBrush="#525252" BorderThickness="1" CornerRadius="4">
          <ScrollViewer x:Name="scroll" Height="300" VerticalScrollBarVisibility="Auto" Padding="10,8,4,8">
            <StackPanel x:Name="list"/>
          </ScrollViewer>
        </Border>
        <Grid Margin="0,8,0,0">
          <TextBlock x:Name="txtCount" Foreground="#A8A8A8" VerticalAlignment="Center"/>
          <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
            <Button x:Name="btnAll" Style="{StaticResource Btn}" Content="Check all" Padding="10,4"
                    ToolTip="Checks everything the list shows now"/>
            <Button x:Name="btnNone" Style="{StaticResource Btn}" Content="Uncheck all" Padding="10,4" Margin="6,0,0,0"/>
          </StackPanel>
        </Grid>
      </StackPanel>
    </Border>
    <Border Style="{StaticResource Card}">
      <StackPanel>
        <TextBlock Text="SAVE TO FOLDER" Style="{StaticResource Head}"/>
        <Grid>
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="Auto"/>
          </Grid.ColumnDefinitions>
          <TextBox x:Name="tbFolder" Grid.Column="0"/>
          <Button x:Name="btnFolder" Grid.Column="1" Style="{StaticResource Btn}" Content="Browse" Margin="6,0,0,0"/>
        </Grid>
        <CheckBox x:Name="cbReport" Content="Save a text report for each family" Margin="0,12,0,0"/>
      </StackPanel>
    </Border>
    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,4,0,0">
      <Button x:Name="btnCancel" Style="{StaticResource Btn}" Content="Cancel" IsCancel="True" Margin="0,0,8,0"/>
      <Button x:Name="btnRun" Style="{StaticResource Primary}" Content="Export" IsDefault="True"/>
    </StackPanel>
  </StackPanel>
</Window>
"""


def option(name, value=None):
    """Reads a setting of this button, or saves it when a value is given."""
    cfg = script.get_config()
    if value is None:
        return bool(cfg.get_option(name, True))
    cfg.set_option(name, value)
    script.save_config()


def text_option(name, default, value=None):
    """The same for a text setting."""
    cfg = script.get_config()
    if value is None:
        return cfg.get_option(name, default) or default
    cfg.set_option(name, value)
    script.save_config()


def ready_folder(folder):
    """Creates the folder when needed. Tells the user and returns False when that fails."""
    if not folder:
        TaskDialog.Show(TOOL, "Choose a folder to save in.")
        return False
    if not os.path.isdir(folder):
        try:
            os.makedirs(folder)
        except Exception as ex:
            TaskDialog.Show(TOOL, u"The folder could not be created:\n{0}\n\n{1}".format(folder, ex))
            return False
    return True


def ask_folder(current):
    dlg = FolderBrowserDialog()
    if os.path.isdir(current or ""):
        dlg.SelectedPath = current
    return dlg.SelectedPath if dlg.ShowDialog() == DialogResult.OK else None


def with_progress(items, title, work):
    """Runs work(item) for each item behind a progress bar that can be cancelled between two items.
    Returns the items that were not reached."""
    with forms.ProgressBar(title=title + ": {value} of {max_value} done", cancellable=True) as bar:
        for i, item in enumerate(items):
            bar.update_progress(i, len(items))
            if bar.cancelled:
                return items[i:]
            work(item)
    return []


def show_window(groups, marked):
    """groups: {category: [(name, item)]}. marked: names that start checked.
    Returns (chosen items, folder, report wanted) or None."""
    win = XamlReader.Parse(XAML)
    f = win.FindName
    state = {"result": None}
    grey = BrushConverter().ConvertFromString("#A8A8A8")
    tb_search, tb_folder, cb_report = f("tbSearch"), f("tbFolder"), f("cbReport")
    default = os.path.join(Environment.GetFolderPath(Environment.SpecialFolder.Desktop), FOLDER)
    tb_folder.Text = text_option("folder", default)
    cb_report.IsChecked = option("save_report")
    blocks = []

    def refresh(sender=None, args=None):
        total = 0
        for b in blocks:
            on = len([r for r in b["rows"] if r["box"].IsChecked])
            total += on
            b["head"].IsChecked = True if on == len(b["rows"]) else (None if on else False)
            b["count"].Text = u"{0} of {1}".format(on, len(b["rows"])) if on else str(len(b["rows"]))
        f("txtCount").Text = u"{0} checked".format(total)
        f("btnRun").IsEnabled = total > 0

    def show_rows(sender=None, args=None):
        key = (tb_search.Text or "").strip().lower()
        f("txtHint").Visibility = Visibility.Collapsed if tb_search.Text else Visibility.Visible
        for b in blocks:
            whole = key in b["name"].lower()
            hits = 0
            for r in b["rows"]:
                r["shown"] = whole or key in r["name"].lower()
                hits += r["shown"]
                r["box"].Visibility = Visibility.Visible if r["shown"] else Visibility.Collapsed
            b["panel"].Visibility = Visibility.Visible if hits else Visibility.Collapsed
            b["body"].Visibility = Visibility.Visible if key or b["fold"].IsChecked else Visibility.Collapsed

    def add_block(name, items):
        b = {"name": name, "rows": [], "panel": StackPanel(), "body": StackPanel(), "head": CheckBox(),
             "fold": ToggleButton(), "count": TextBlock()}
        top = StackPanel()
        top.Orientation = Orientation.Horizontal
        b["fold"].Style = win.FindResource("Fold")
        b["head"].Content = name
        b["head"].VerticalAlignment = VerticalAlignment.Center
        b["count"].Foreground = grey
        b["count"].Margin = Thickness(8, 0, 0, 0)
        b["count"].VerticalAlignment = VerticalAlignment.Center
        for part in (b["fold"], b["head"], b["count"]):
            top.Children.Add(part)
        b["body"].Margin = Thickness(47, 0, 0, 6)
        for label, item in items:
            box = CheckBox()
            box.Content = label
            box.Margin = Thickness(0, 3, 0, 3)
            box.IsChecked = label in marked
            box.Click += RoutedEventHandler(refresh)
            b["body"].Children.Add(box)
            b["rows"].append({"name": label, "item": item, "box": box, "shown": True})
        b["fold"].IsChecked = any(r["box"].IsChecked for r in b["rows"])

        def on_head(sender, args):
            mine = [r for r in b["rows"] if r["shown"]]
            want = not all(r["box"].IsChecked for r in mine)
            for r in mine:
                r["box"].IsChecked = want
            refresh()

        b["head"].Click += RoutedEventHandler(on_head)
        b["fold"].Click += RoutedEventHandler(show_rows)
        b["panel"].Children.Add(top)
        b["panel"].Children.Add(b["body"])
        f("list").Children.Add(b["panel"])
        blocks.append(b)

    def set_all(want, only_shown):
        for b in blocks:
            for r in b["rows"]:
                if r["shown"] or not only_shown:
                    r["box"].IsChecked = want
        refresh()

    def on_folder(sender, args):
        got = ask_folder(tb_folder.Text)
        if got:
            tb_folder.Text = got

    def on_run(sender, args):
        folder = (tb_folder.Text or "").strip()
        if not ready_folder(folder):
            return
        text_option("folder", default, folder)
        option("save_report", bool(cb_report.IsChecked))
        state["result"] = ([r["item"] for b in blocks for r in b["rows"] if r["box"].IsChecked],
                           folder, bool(cb_report.IsChecked))
        win.Close()

    for name in sorted(groups, key=lambda k: k.lower()):
        add_block(name, groups[name])
    f("btnAll").Click += RoutedEventHandler(lambda s, a: set_all(True, True))
    f("btnNone").Click += RoutedEventHandler(lambda s, a: set_all(False, False))
    f("btnFolder").Click += RoutedEventHandler(on_folder)
    f("btnCancel").Click += RoutedEventHandler(lambda s, a: win.Close())
    f("btnRun").Click += RoutedEventHandler(on_run)
    tb_search.TextChanged += TextChangedEventHandler(show_rows)
    refresh()
    show_rows()

    frame = DispatcherFrame()

    def on_closed(sender, args):
        frame.Continue = False

    win.Closed += EventHandler(on_closed)
    win.Show()
    Dispatcher.PushFrame(frame)
    return state["result"]


def export_one(name, fam, folder, with_report):
    """Exports one family to its own file. fam is None for the family open in the Family Editor."""
    families = {}
    if fam is None:
        export_tree(doc, name, families)
    else:
        already = list(app.Documents)
        fd = doc.EditFamily(fam)
        try:
            export_tree(fd, name, families)
            if families.get(name):
                families[name]["origin"] = quiet(lambda: find_origin(fam))
        finally:
            if not any(d.Equals(fd) for d in already):
                fd.Close(False)

    now = datetime.datetime.now()
    path = os.path.join(folder, u"{0}_R{1}_{2}.fam".format(
        safe_filename(name), app.VersionNumber, now.strftime("%Y%m%d_%H%M%S")))
    data = {"format": FORMAT, "version": FORMAT_VERSION, "root": name, "families": families,
            "meta": {"created": now.isoformat(), "revit": app.VersionNumber, "build": app.VersionBuild,
                     "units": "Revit internal: feet and radians"}}
    write_text(path, json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False, default=lambda o: str(o)))
    log = None
    if with_report:
        log = path[:-len(".fam")] + "_export.txt"
        write_text(log, report_text(families, path))
    good = total = skipped = 0
    missed = []
    for n in sorted(families):
        good += check_counts(families[n])[0]
        skipped += check_counts(families[n])[2]
        total += len(families[n]["recipe_check"])
        missed.extend(u"{0} > {1}".format(n, m) for m in families[n]["not_captured"])
    return {"name": name, "path": path, "log": log, "good": good, "total": total, "skipped": skipped,
            "missed": missed}


def show_summary(done, failed, left, folder):
    td = TaskDialog(TOOL)
    if len(done) == 1 and not failed and not left:
        td.MainInstruction = u"Exported {0}".format(done[0]["name"])
    else:
        td.MainInstruction = u"Exported {0} of {1} families".format(len(done), len(done) + len(failed) + len(left))
    rows = [u"{0}: {1} of {2} shapes come back identical{3}{4}".format(
        d["name"], d["good"], d["total"], u", {0} not checked".format(d["skipped"]) if d["skipped"] else "",
        u", {0} items not saved".format(len(d["missed"])) if d["missed"] else "")
        for d in done]
    short = [u"{0}: not exported. {1}".format(n, why) for n, why in failed]
    if left:
        short.append(u"Cancelled before: {0}".format(u", ".join(left[:10]) + (u" and more" if len(left) > 10 else "")))
    room = max(0, 12 - len(short))
    text = short[:12] + rows[:room]
    if len(short) + len(rows) > len(text):
        text.append("The rest is under Show details")
    td.MainContent = u"\n".join(text + [u"", u"Folder:", folder])
    more = (short + rows if len(short) + len(rows) > 12 else []) + [m for d in done for m in d["missed"]]
    if more:
        td.ExpandedContent = u"\n".join(more[:60])
    if len(done) == 1 and done[0]["log"]:
        td.AddCommandLink(TaskDialogCommandLinkId.CommandLink1, "Open the export report")
    td.AddCommandLink(TaskDialogCommandLinkId.CommandLink2, "Open the folder")
    td.CommonButtons = TaskDialogCommonButtons.Close
    answer = td.Show()
    if answer == TaskDialogResult.CommandLink1:
        Process.Start("notepad.exe", u'"{0}"'.format(done[0]["log"]))
    elif answer == TaskDialogResult.CommandLink2:
        Process.Start("explorer.exe", u'"{0}"'.format(folder))


def main():
    if doc.IsFamilyDocument:
        name = os.path.splitext(doc.Title)[0]
        groups = {quiet(lambda: doc.OwnerFamily.FamilyCategory.Name) or "Other": [(name, (name, None))]}
        marked = set([name])
    else:
        found, picked = project_families(), selected_families()
        if not found:
            TaskDialog.Show(TOOL, "This project has no loadable families to export.")
            return
        groups = dict((c, [(x.Name, (x.Name, x)) for x in fams]) for c, fams in found.items())
        marked = set(x.Name for fams in found.values() for x in fams if eid_int(x.Id) in picked)
    choice = show_window(groups, marked)
    if not choice:
        return
    items, folder, with_report = choice
    done, failed = [], []

    def work(item):
        try:
            done.append(export_one(item[0], item[1], folder, with_report))
        except Exception as ex:
            failed.append((item[0], ex))

    left = with_progress(items, "Exporting families", work)
    show_summary(done, failed, [n for n, fam in left], folder)


main()
