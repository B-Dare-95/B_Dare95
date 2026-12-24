# -*- coding: utf-8 -*-
__doc__ = """Rebuilds families from .fam files made by Family Export, so families from a newer Revit version can be used in this one.

It starts from one of your family templates and recreates the parameters, formulas, planes, shapes, dimensions, locks, nested families and types. Then it flexes the new family and compares every size with the original. A report lists anything that could not be rebuilt.

How to use:
-> Add one or more .fam files. The list shows one family per file
-> Uncheck the ones you do not want now. Families nested inside them are rebuilt with them
-> Check Load into project to bring the new family straight into an open project
-> Uncheck Save a text report if you only need the summary
-> Press Rebuild, then read the result before using the family

Author: Mohamed Bedair"""

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Xml")
clr.AddReference("System.Windows.Forms")

import io
import os
import re
import json
import math
import tempfile
import datetime

from System import EventHandler, Environment, Guid
from System.Collections.Generic import List
from System.Diagnostics import Process
from System.Windows import RoutedEventHandler, Thickness, Visibility
from System.Windows.Controls import CheckBox, StackPanel, TextBlock, TextChangedEventHandler
from System.Windows.Markup import XamlReader
from System.Windows.Media import BrushConverter
from System.Windows.Threading import Dispatcher, DispatcherFrame
from System.Windows.Forms import FolderBrowserDialog, OpenFileDialog, DialogResult

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Structure import StructuralType
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons, TaskDialogCommandLinkId, TaskDialogResult

from pyrevit import forms, script


uiapp = __revit__
app = uiapp.Application

TOOL = "Family Rebuild"
FORMAT = "bd-family"
FORMAT_VERSION = 4
SETTLE_SECONDS = 20         # most time spent on tying loose line ends
MOST_STEPS = 40             # flex steps tried while looking for loose lines in a family with many sizes
CHECK_SECONDS = 600         # most time spent on the check at the end
LOOK_SECONDS = 60           # most time spent on one look at what stays behind. The check at the end does every step
FOLDER = "Family Transfer"
TOL = 1e-5               # feet, for matching geometry
FLEX_TOL = 1e-4          # feet, for comparing sizes (about 0.03 mm)

# Revit 2021 names. Newer versions use the ids stored in the file instead.
PARAM_TYPES = {
    "length": "Length", "angle": "Angle", "area": "Area", "volume": "Volume", "number": "Number",
    "slope": "Slope", "currency": "Currency", "spec.bool": "YesNo", "spec.string": "Text",
    "string": "Text", "spec.int64": "Integer", "spec.int": "Integer", "int": "Integer",
    "material": "Material", "url": "URL", "image": "Image", "multilineText": "MultilineText",
    "massDensity": "MassDensity", "force": "Force", "numberOfPoles": "NumberOfPoles",
}
PARAM_GROUPS = {
    "constraints": "PG_CONSTRAINTS", "construction": "PG_CONSTRUCTION", "materials": "PG_MATERIALS",
    "geometry": "PG_GEOMETRY", "identityData": "PG_IDENTITY_DATA", "graphics": "PG_GRAPHICS",
    "visibility": "PG_VISIBILITY", "general": "PG_GENERAL", "ifc": "PG_IFC", "text": "PG_TEXT",
    "data": "PG_DATA", "electrical": "PG_ELECTRICAL", "mechanical": "PG_MECHANICAL",
    "plumbing": "PG_PLUMBING", "structural": "PG_STRUCTURAL", "title": "PG_TITLE",
    "analyticalProperties": "PG_ANALYTICAL_PROPERTIES", "energyAnalysis": "PG_ENERGY_ANALYSIS",
    "phasing": "PG_PHASING", "lightPhotometrics": "PG_LIGHT_PHOTOMETRICS",
    "adaptiveComponent": "PG_ADAPTIVE_COMPONENT",
}
HOST_WORDS = {1: "wall based", 2: "floor based", 3: "ceiling based", 4: "roof based", 5: "face based"}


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
    try:
        return DB.Element.Name.__get__(e)
    except Exception:
        return quiet(lambda: e.Name)


def short_id(type_id):
    """'autodesk.spec.aec:length-2.0.0' -> 'length'"""
    return (type_id or "").split(":")[-1].split("-")[0]


def cap(text):
    return text[:1].upper() + text[1:]


def builtin(enum, name):
    if not name or name == "INVALID":
        return None
    return getattr(enum, name, None)


# Plain vectors: [x, y, z]
def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def add(a, b, k=1.0):
    return [a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k]


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def unit(a):
    n = math.sqrt(dot(a, a))
    return [c / n for c in a]


def dist(a, b):
    d = sub(a, b)
    return math.sqrt(dot(d, d))


def P(a):
    return DB.XYZ(a[0], a[1], a[2])


def L(p):
    return [float(p.X), float(p.Y), float(p.Z)]


def make_curve(d):
    c = d["class"]
    if c == "Line":
        return DB.Line.CreateBound(P(d["start"]), P(d["end"]))
    if c == "Arc":
        if d["bound"]:
            return DB.Arc.Create(P(d["start"]), P(d["end"]), P(d["mid"]))
        return DB.Arc.Create(P(d["center"]), d["radius"], 0.0, 2.0 * math.pi, P(d["x"]), P(d["y"]))
    if c == "Ellipse":
        return DB.Ellipse.CreateCurve(P(d["center"]), d["rx"], d["ry"], P(d["x"]), P(d["y"]),
                                      d.get("p0", 0.0), d.get("p1", 2.0 * math.pi))
    pts = List[DB.XYZ]()
    for p in d["points"]:
        pts.Add(P(p))
    if c == "NurbSpline":
        knots, weights = List[float](), List[float]()
        for k in d["knots"]:
            knots.Add(k)
        for w in d["weights"]:
            weights.Add(w)
        return DB.NurbSpline.CreateCurve(d["degree"], knots, pts, weights)
    if c == "HermiteSpline":
        return DB.HermiteSpline.Create(pts, bool(d.get("periodic")))
    raise ValueError("curve type {0} is not supported".format(c))


def map_curve(d, f):
    """Copy of a stored curve with every point passed through f."""
    if d["class"] not in ("Line", "Arc") or not d["bound"]:
        raise ValueError("a sweep profile with a {0} is not supported yet".format(d["class"]))
    return {"class": d["class"], "bound": True, "start": f(d["start"]), "end": f(d["end"]), "mid": f(d["mid"])}


def same_curve(d, c):
    """Stored curve against a Revit curve, either direction."""
    if not c.IsBound or not d["bound"]:
        return (not c.IsBound and not d["bound"] and is_a(c, "Arc") and d["class"] == "Arc"
                and dist(L(c.Center), d["center"]) < TOL and abs(c.Radius - d["radius"]) < TOL)
    a, b = L(c.GetEndPoint(0)), L(c.GetEndPoint(1))
    ends = (dist(a, d["start"]) < TOL and dist(b, d["end"]) < TOL) or \
           (dist(a, d["end"]) < TOL and dist(b, d["start"]) < TOL)
    return ends and dist(L(c.Evaluate(0.5, True)), d["mid"]) < TOL * 10


def on_same_track(d, c):
    """An edge and a line can be aligned when they run along the same line, or around the same centre."""
    if d["class"] == "Line" and is_a(c, "Line"):
        u = L(c.Direction)
        return dist(cross(u, d["direction"]), [0.0, 0.0, 0.0]) < 1e-6 and \
            dist(cross(sub(L(c.Origin), d["start"]), u), [0.0, 0.0, 0.0]) < TOL
    if d["class"] == "Arc" and is_a(c, "Arc"):
        n = cross(d["x"], d["y"])
        return abs(c.Radius - d["radius"]) < TOL and \
            dist(cross(sub(L(c.Center), d["center"]), n), [0.0, 0.0, 0.0]) < TOL
    return False


def solid_centre(g):
    """Centre of a solid from its fine mesh. Revit's own ComputeCentroid can be millimetres off on round
    shapes. Returns (centre, corner points)."""
    c = DB.SolidOrShellTessellationControls()
    c.LevelOfDetail = 1.0
    mesh = DB.SolidUtils.TessellateSolidOrShell(g, c)
    total, acc, pts, first = 0.0, [0.0, 0.0, 0.0], [], None
    for i in range(mesh.ShellComponentCount):
        part = mesh.GetShellComponent(i)
        v = [L(part.GetVertex(k)) for k in range(part.VertexCount)]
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
    return [L(c.GetEndPoint(0)), L(c.GetEndPoint(1)), L(c.Evaluate(0.5, True))]


def same_place(want, got):
    """How far two measured shapes are apart, or 0 when they are in the same place. Revit's mesh of a round
    shape can be uneven, which shifts its centre by millimetres. The outer corners are exact, so they decide
    when the centres are close."""
    centre = max(abs(a - b) for a, b in zip(want[2:5], got[2:5]))
    corners = max(abs(a - b) for a, b in zip(want[5:11], got[5:11]))
    size = max(b - a for a, b in zip(want[5:8], want[8:11]))
    return 0.0 if centre <= 0.0017 or (corners <= 0.0017 and centre <= 0.04 * size) else centre


def merge_arcs(data):
    """Some outlines have one arc drawn as several pieces on the same circle. Nothing holds the points between
    the pieces, so they slide along the circle when the family moves and the shape breaks. One arc cannot do that."""
    points = [r["point"] for k in data["locks"] + data["dimensions"] for r in k["refs"] if r.get("point")]
    same = {}
    sketches = [d.get("sketch") for d in data["forms"] + data["regions"]]
    for sk in [x for x in sketches if x]:
        for loop in sk["loops"]:
            i = 0
            while len(loop) > 2 and i < len(loop):
                a, b = loop[i], loop[(i + 1) % len(loop)]
                if not (a["class"] == b["class"] == "Arc" and a["bound"] and b["bound"]
                        and dist(a["center"], b["center"]) < TOL and abs(a["radius"] - b["radius"]) < TOL
                        and dist(a["end"], b["start"]) < TOL and dist(a["start"], b["end"]) > TOL
                        and not any(dist(p, a["end"]) < TOL for p in points)):
                    i += 1
                    continue
                n = unit(cross(sub(a["start"], a["center"]), sub(a["mid"], a["center"])))
                m = unit(cross(sub(b["start"], b["center"]), sub(b["mid"], b["center"])))
                if dot(n, m) < 0.99:
                    i += 1
                    continue
                u = unit(sub(a["start"], a["center"]))
                w = cross(n, u)
                e = sub(b["end"], a["center"])
                half = (math.atan2(dot(e, w), dot(e, u)) % (2.0 * math.pi)) / 2.0
                k = a["radius"]
                mid = add(add(a["center"], u, k * math.cos(half)), w, k * math.sin(half))
                loop[i] = dict(a, end=b["end"], mid=mid)
                same[b["id"]] = a["id"]
                loop.remove(b)
                i = min(i, len(loop) - 1)
    for k in data["locks"] + data["dimensions"]:
        for r in k["refs"]:
            while r["kind"] == "curve" and r.get("id") in same:
                r["id"] = same[r["id"]]
    return set(same) | set(same.values())


def box_of(m):
    """Lowest and highest corner of a measured shape, from an old or a new file."""
    return (m[5:8], m[8:11]) if len(m) > 7 else (m[1:4], m[4:7])


MASK_FILE = os.path.join(os.path.dirname(__file__), "masking_region.rfa")
MASK = [None]                # the opened helper family
MASK_COPIED = [False]        # a region was copied from it, which upsets the ribbon


def mask_source():
    """A helper family with one masking region. Revit before 2024 cannot create a masking region by script,
    but it can copy one and change its lines."""
    if MASK[0] is None or not MASK[0].IsValidObject:
        if not os.path.exists(MASK_FILE):
            raise ValueError("masking_region.rfa is missing from the button's folder")
        MASK[0] = app.OpenDocumentFile(MASK_FILE)
    return MASK[0]


def close_mask():
    if MASK[0] is not None:
        quiet(lambda: MASK[0].Close(False))
        MASK[0] = None


def restore_ribbon():
    """Revit switches its ribbon to the kind of file that receives a copy from another file. Copying the masking
    region into the hidden family leaves a project with the Family Editor tabs. A small copy inside a hidden
    project switches it back."""
    ui = uiapp.ActiveUIDocument
    if not MASK_COPIED[0] or ui is None or ui.Document.IsFamilyDocument:
        return
    MASK_COPIED[0] = False
    tmp = app.NewProjectDocument(DB.UnitSystem.Metric)
    try:
        ids = List[DB.ElementId]()
        ids.Add(DB.FilteredElementCollector(tmp).OfClass(DB.Material).FirstElementId())
        t = DB.Transaction(tmp, "Restore ribbon")
        t.Start()
        try:
            DB.ElementTransformUtils.CopyElements(tmp, ids, tmp, DB.Transform.Identity, DB.CopyPasteOptions())
        finally:
            t.RollBack()
    finally:
        tmp.Close(False)


class MessageLog(DB.IFailuresPreprocessor):
    """Copies Revit's warnings and errors into the report. Revit still shows them."""
    def __init__(self, stage, describe, out):
        self.stage, self.describe, self.out = stage, describe, out

    def PreprocessFailures(self, accessor):
        for m in accessor.GetFailureMessages():
            who = quiet(lambda: [self.describe(i) for i in m.GetFailingElementIds()], [])
            line = u"{0}: {1} [{2}]".format(self.stage, quiet(lambda: m.GetDescriptionText(), "?"), u"; ".join(who))
            if line not in self.out:
                self.out.append(line)
        return DB.FailureProcessingResult.Continue


class Judge(DB.IFailuresPreprocessor):
    """Used only while trying different ways to build one shape. An error undoes that try,
    and its text goes into the report."""
    def __init__(self, hush=False):
        self.errors, self.hush = [], hush

    def PreprocessFailures(self, accessor):
        for m in accessor.GetFailureMessages():
            if m.GetSeverity() == DB.FailureSeverity.Warning:
                if self.hush:
                    accessor.DeleteWarning(m)       # only for changes that are undone right after
            else:
                self.errors.append(quiet(lambda: m.GetDescriptionText()) or "unknown error")
        if self.errors:
            return DB.FailureProcessingResult.ProceedWithRollBack
        return DB.FailureProcessingResult.Continue


# ---------------------------------------------------------------------------
# Builder: one family, one new family document
# ---------------------------------------------------------------------------

class Builder(object):
    def __init__(self, data, fd, child_paths):
        self.data = data
        self.fd = fd
        self.fm = fd.FamilyManager
        self.make = fd.FamilyCreate
        self.child_paths = child_paths      # nested family name -> .rfa path
        self.new = {}                       # id in the file -> new element
        self.curve_owner = {}               # sketch line id in the file -> new form
        self.params = {}                    # name -> FamilyParameter
        self.fixed = {}                     # parameters that hold a plain value
        self.tally = []                     # [label, done, total]
        self.problems = []
        self.flex = []
        self.views = []
        self.messages = []                  # what Revit itself complained about
        self.notes = []                     # left out on purpose
        self.alias = {}                     # parameter names that had to change
        for d in data["forms"]:
            if d["class"] == "Revolution" and d["sketch"] is not None:      # older files list the axis as an outline
                d["sketch"]["loops"] = [k for k in d["sketch"]["loops"] if not (len(k) == 1 and k[0]["class"] == "Line")]
        self.merged = merge_arcs(data)      # lines whose ends are elsewhere now
        self.wanted = []                    # per flex step, how far each line end has to move
        self.point_lines = set()            # lines watched by settle
        self.region_ids = set()             # regions that failed, with their lines: their locks cannot exist either
        self.mask_lines = set()             # lines of real masking regions
        self.turning = {}                   # turned line -> masks that turn with it
        self.guided = []                    # (region, [(line id of its guide, edge)])
        self.outlines = {}                  # region drawn as lines -> its line ids
        self.extra = []                     # template items Revit would not delete at first
        self.to_hide = []                   # dimensions that are invisible in the original

    # -- bookkeeping --------------------------------------------------------

    def fail(self, what, why):
        self.problems.append(u"{0}: {1}".format(what, why))

    def step(self, title, func):
        """One transaction per stage, so a failed stage does not undo the others."""
        t = DB.Transaction(self.fd, title)
        t.Start()
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(MessageLog(title, self.describe, self.messages))
        t.SetFailureHandlingOptions(opts)
        ok = False
        try:
            func()
            self.fd.Regenerate()
        except Exception as ex:
            t.RollBack()
            self.fail(title, u"the whole stage was undone. {0}".format(ex))
        else:
            ok = t.Commit() == DB.TransactionStatus.Committed
            if not ok:
                self.fail(title, "Revit refused the result, so the whole stage was undone")
        self.forget_dead()
        return ok

    def forget_dead(self):
        """Anything undone, or deleted from one of Revit's messages, is gone."""
        self.new = dict((k, e) for k, e in self.new.items() if e.IsValidObject)
        self.curve_owner = dict((k, e) for k, e in self.curve_owner.items() if e.IsValidObject)

    def describe(self, eid):
        e = self.fd.GetElement(eid)
        return u"{0} {1} {2}".format(e.GetType().Name, el_name(e) or "", eid_int(eid))

    def attempt(self, func):
        """Runs func in a sub-transaction. Returns (result, error)."""
        st = DB.SubTransaction(self.fd)
        st.Start()
        try:
            res = func()
            self.fd.Regenerate()
        except Exception as ex:
            st.RollBack()
            return None, ex
        st.Commit()
        return res, None

    def each(self, label, items, func):
        done = 0
        for it in items:
            res, err = self.attempt(lambda: func(it))
            if err is None:
                done += 1
            else:
                self.fail(u"{0} {1}".format(label, it.get("name") or it.get("id") or ""), err)
        if items:
            self.tally.append([label, done, len(items)])

    def collect(self, *names):
        return [e for e in DB.FilteredElementCollector(self.fd).WhereElementIsNotElementType().ToElements()
                if is_a(e, *names)]

    # -- 1. template --------------------------------------------------------

    def setup(self):
        fd, data = self.fd, self.data
        fam = fd.OwnerFamily
        bic = builtin(DB.BuiltInCategory, data["category"]["builtin"])
        if bic is not None and eid_int(fam.FamilyCategory.Id) != int(bic):
            fam.FamilyCategory = fd.Settings.Categories.get_Item(bic)

        units = fd.GetUnits()
        for spec, type_id in data["units"].items():
            if spec in ("Number", "Currency"):
                continue                    # their format has no effect on the family
            u = getattr(DB.UnitTypeId, cap(short_id(type_id)), None)
            s = getattr(DB.SpecTypeId, spec, None)
            if u is None or s is None:
                self.fail("Units", u"{0} not available here".format(type_id))
                continue
            try:
                units.SetFormatOptions(s, DB.FormatOptions(u))
            except Exception as ex:
                self.fail(u"Units for {0}".format(spec), ex)
        fd.SetUnits(units)
        self.restore(fam, data["parameters"], set())

    def clean_template(self):
        """Removes the template's own shapes, labels and locks. Its wall, opening and planes stay."""
        doomed = []
        for e in self.collect("GenericForm", "GeomCombination", "FamilyInstance", "Dimension", "CurveElement"):
            cat = quiet(lambda: e.Category)
            cid = eid_int(cat.Id) if cat is not None else None
            if is_a(e, "Dimension"):
                if cid == int(DB.BuiltInCategory.OST_Constraints):
                    # Locks on the opening's lines are needed. The others are rebuilt from the file
                    if any(is_a(self.fd.GetElement(r.ElementId), "CurveElement") for r in e.References):
                        continue
                elif cid != int(DB.BuiltInCategory.OST_Dimensions):
                    continue
            elif is_a(e, "CurveElement") and (cid == int(DB.BuiltInCategory.OST_SketchLines)
                                              or el_name(cat) == "<Sketch>"):
                continue
            doomed.append(e.Id)

        # First let go of everything, so nothing pulls back while the planes move
        for i in doomed:
            e = self.fd.GetElement(i)
            if is_a(e, "Dimension"):
                if quiet(lambda: e.FamilyLabel) is not None:
                    self.attempt(lambda: setattr(e, "FamilyLabel", None))
                if quiet(lambda: e.IsLocked):
                    self.attempt(lambda: setattr(e, "IsLocked", False))
        for i in doomed:
            e = self.fd.GetElement(i)
            if e is None:
                continue
            what = self.describe(i)
            quiet(lambda: setattr(e, "Pinned", False))
            res, err = self.attempt(lambda: self.fd.Delete(i))
            if err is not None:
                if is_a(e, "Dimension"):
                    self.extra.append((i, what))
                else:
                    self.fail(u"Template item {0}".format(what), "Revit does not allow deleting it, so it is still in the family")

    def find_views(self):
        for v in self.collect("View"):
            if not v.IsTemplate and is_a(v, "ViewPlan", "ViewSection"):
                self.views.append(v)
        if not self.views:
            raise ValueError("the template has no plan or elevation view")

    # -- 2. parameters ------------------------------------------------------

    def add_parameter(self, p):
        fm = self.fm
        is_family_type = p["data_type"].startswith("autodesk.revit.category")
        cat = None
        if is_family_type:
            bic = builtin(DB.BuiltInCategory, ((p["value"] or {}).get("category")))
            if bic is None:
                raise ValueError("family type parameter without a known category")
            cat = self.fd.Settings.Categories.get_Item(bic)

        old_api = getattr(DB, "ParameterType", None)
        if old_api is None:
            group = DB.ForgeTypeId(p["group"])
            kind = cat if is_family_type else DB.ForgeTypeId(p["data_type"])
        else:
            g = PARAM_GROUPS.get(short_id(p["group"]), "INVALID")
            group = getattr(DB.BuiltInParameterGroup, g, DB.BuiltInParameterGroup.INVALID)
            s = short_id(p["data_type"])
            kind = cat or getattr(old_api, PARAM_TYPES.get(s) or cap(s), None)
            if kind is None:
                kind = {"Double": old_api.Number, "Integer": old_api.Integer,
                        "String": old_api.Text}.get(p["storage"])
                if kind is None:
                    raise ValueError(u"data type {0} does not exist in this version".format(s))
                self.fail(u"Parameter {0}".format(p["name"]),
                          u"type {0} not found here, made as a plain {1}".format(s, kind))
        if p["is_shared"]:
            return self.add_shared(p, group, kind)
        return fm.AddParameter(p["name"], group, kind, p["is_instance"])

    def add_shared(self, p, group, kind):
        previous = app.SharedParametersFilename
        path = os.path.join(tempfile.gettempdir(), "bdfam_shared.txt")
        with io.open(path, "w", encoding="utf-16") as fh:
            fh.write(u"")
        try:
            app.SharedParametersFilename = path
            opts = DB.ExternalDefinitionCreationOptions(p["name"], kind)
            opts.GUID = Guid(p["guid"])
            grp = app.OpenSharedParameterFile().Groups.Create("bdfam")
            return self.fm.AddParameter(grp.Definitions.Create(opts), group, p["is_instance"])
        finally:
            app.SharedParametersFilename = previous

    def build_parameters(self):
        fm = self.fm
        name = self.data["current_type"]
        if not (name or "").strip():
            # Revit gives a family without types one type with the family's own name when it is loaded
            name = self.data["types"][0]["name"] if self.data["types"] else self.data["name"]
        self.base_type = name
        self.use_type(name)

        by_bip, by_name = {}, {}
        for fp in fm.Parameters:
            by_name[fp.Definition.Name] = fp
            b = quiet(lambda: str(fp.Definition.BuiltInParameter))
            if b and b != "INVALID":
                by_bip[b] = fp
        # The template's own formulas would block the values from the file
        for fp in fm.Parameters:
            if fp.Formula:
                self.attempt(lambda: fm.SetFormula(fp, None))

        def one(p):
            fp = by_bip.get(p["builtin"]) or by_name.get(p["name"])
            if fp is None:
                fp = self.add_parameter(p)
            elif fp.IsInstance != p["is_instance"]:
                res, err = self.attempt(lambda: fm.MakeInstance(fp) if p["is_instance"] else fm.MakeType(fp))
                if err is not None:
                    fp = self.replace_parameter(p, fp)
            self.params[p["name"]] = fp

        mine = self.data["family_parameters"]
        self.each("Parameter", mine, one)
        wanted = set(eid_int(fp.Id) for fp in self.params.values())
        for n, fp in by_name.items():
            if quiet(lambda: eid_int(fp.Id), -1) not in wanted and quiet(lambda: str(fp.Definition.BuiltInParameter)) in (None, "INVALID"):
                self.attempt(lambda: fm.RemoveParameter(fp))

        self.fixed = dict((p["name"], p) for p in mine if not p["formula"])
        self.set_values(dict((n, p["value"]) for n, p in self.fixed.items()), "current type", False)

        # A formula can use another one, so keep trying while there is progress
        left = [p for p in mine if p["formula"] and p["name"] in self.params]
        total = len(left)
        errors = {}
        while left:
            stuck = []
            for p in left:
                res, err = self.attempt(lambda: fm.SetFormula(self.params[p["name"]], self.formula(p["formula"])))
                if err is not None:
                    errors[p["name"]] = err
                    stuck.append(p)
            if len(stuck) == len(left):
                break
            left = stuck
        for p in left:
            self.fail(u"Formula {0} = {1}".format(p["name"], p["formula"]), errors[p["name"]])
        if total:
            self.tally.append(["Formula", total - len(left), total])

    def replace_parameter(self, p, fp):
        """A fixed template parameter that is type instead of instance, or the reverse."""
        res, err = self.attempt(lambda: self.fm.RemoveParameter(fp))
        if err is None:
            return self.add_parameter(p)
        name = u"{0} {1}".format(p["name"], "Instance" if p["is_instance"] else "Type")
        new = self.add_parameter(dict(p, name=name))
        self.alias[p["name"]] = name
        self.notes.append(u"Parameter {0} is fixed as {1} by the template, so \"{2}\" does its job. The template's own {0} is not used".format(
            p["name"], "type" if p["is_instance"] else "instance", name))
        return new

    def formula(self, text):
        for old in sorted(self.alias, key=lambda n: -len(n)):
            text = re.sub(r"(?<!\w)" + re.escape(old) + r"(?!\w)", lambda m: self.alias[old], text)
        return text

    def use_type(self, name):
        for ft in self.fm.Types:
            if ft.Name == name:
                self.fm.CurrentType = ft
                return
        self.fm.NewType(name)

    def find_symbol(self, family, name):
        for s in DB.FilteredElementCollector(self.fd).OfClass(DB.FamilySymbol):
            if s.Family.Name == family and el_name(s) == name:
                return s
        return None

    def target_id(self, v):
        """Element id for a stored material or family type."""
        if v["kind"] == "material":
            m = self.material(v["name"])
            return m.Id if m is not None else None
        if v["kind"] == "symbol":
            s = self.find_symbol(v["family"], v["name"])
            return s.Id if s is not None else None
        return None

    def has_value(self, fp, v):
        """True when the current type already has this value. Every write makes Revit work out the whole family."""
        ft = self.fm.CurrentType
        if ft is None or not ft.HasValue(fp):
            return False
        kind = str(fp.StorageType)
        if kind == "Double":
            now = ft.AsDouble(fp)
            return now is not None and abs(now - float(v)) < 1e-9
        if kind == "Integer":
            return ft.AsInteger(fp) == int(v)
        if kind == "String":
            return ft.AsString(fp) == v
        return kind == "ElementId" and eid_int(ft.AsElementId(fp)) == eid_int(v)

    def set_values(self, values, where, with_symbols=True):
        """Returns how many values had to be written."""
        wrote = 0
        for n, v in values.items():
            fp = self.params.get(n)
            if fp is None or v is None or n not in self.fixed:
                continue
            if isinstance(v, dict):
                if v["kind"] == "symbol" and not with_symbols:
                    continue
                v = self.target_id(v)
                if v is None:
                    self.fail(u"{0} in {1}".format(n, where), "the material or nested type was not found")
                    continue
            if quiet(lambda: self.has_value(fp, v), False):
                continue
            wrote += 1
            res, err = self.attempt(lambda: self.fm.Set(fp, v))
            if err is not None and not (v == 0 or v == ""):
                self.fail(u"{0} in {1}".format(n, where), err)
        return wrote

    def material(self, name):
        for m in DB.FilteredElementCollector(self.fd).OfClass(DB.Material):
            if m.Name == name:
                return m
        d = self.data["materials"].get(name)
        if d is None:
            return None
        m = self.fd.GetElement(DB.Material.Create(self.fd, name))
        def rgb(c):
            return DB.Color(c[0], c[1], c[2])
        for attr, val in (("Color", d["color"] and rgb(d["color"])), ("Transparency", d["transparency"]),
                          ("Shininess", d["shininess"]), ("Smoothness", d["smoothness"]),
                          ("MaterialClass", d["class"]),
                          ("SurfaceForegroundPatternColor", d["surface_color"] and rgb(d["surface_color"])),
                          ("CutForegroundPatternColor", d["cut_color"] and rgb(d["cut_color"]))):
            if val is not None:
                try:
                    setattr(m, attr, val)
                except Exception as ex:
                    self.fail(u"Material {0} / {1}".format(name, attr), ex)
        for attr, key in (("SurfaceForegroundPatternId", "surface_fill"), ("CutForegroundPatternId", "cut_fill")):
            if d.get(key):
                res, err = self.attempt(lambda: setattr(m, attr, self.pattern(d[key])))
                if err is not None:
                    self.fail(u"Material {0} / hatch {1}".format(name, d[key]["name"]), err)
        return m

    def pattern(self, d):
        """A hatch with the same name is used, otherwise it is drawn again."""
        target = getattr(DB.FillPatternTarget, d["target"])
        for x in DB.FilteredElementCollector(self.fd).OfClass(DB.FillPatternElement):
            f = x.GetFillPattern()
            if (d["solid"] and f.IsSolidFill) or (f.Name == d["name"] and f.Target == target):
                return x.Id
        f = DB.FillPattern(d["name"], target, getattr(DB.FillPatternHostOrientation, d["orientation"]))
        grids = List[DB.FillGrid]()
        for g in d["grids"]:
            k = DB.FillGrid()
            k.Angle, k.Origin, k.Offset, k.Shift = g["angle"], DB.UV(g["origin"][0], g["origin"][1]), g["offset"], g["shift"]
            seg = List[float]()
            for v in g["segments"]:
                seg.Add(v)
            k.SetSegments(seg)
            grids.Add(k)
        f.SetFillGrids(grids)
        return DB.FillPatternElement.Create(self.fd, f).Id

    # -- 3. subcategories and planes ----------------------------------------

    def subcategory(self, name):
        for c in self.fd.OwnerFamily.FamilyCategory.SubCategories:
            if c.Name == name:
                return c
        return None

    def build_subcategories(self):
        def one(d):
            c = self.subcategory(d["name"])
            if c is None:
                c = self.fd.Settings.Categories.NewSubcategory(self.fd.OwnerFamily.FamilyCategory, d["name"])
            if d["color"]:
                c.LineColor = DB.Color(d["color"][0], d["color"][1], d["color"][2])
            if d["projection_weight"]:
                c.SetLineWeight(d["projection_weight"], DB.GraphicsStyleType.Projection)
            if d["cut_weight"]:
                quiet(lambda: c.SetLineWeight(d["cut_weight"], DB.GraphicsStyleType.Cut))
        self.each("Subcategory", [s for s in self.data["subcategories"] if not s["name"].startswith("<")], one)

    def offset_from(self, rp, d):
        """Distance from a plane to the stored one, or None when they are not parallel."""
        n = L(rp.Normal)
        if abs(abs(dot(n, d["normal"])) - 1.0) > 1e-6:
            return None
        return dot(sub(d["bubble"], L(rp.BubbleEnd)), n)

    def build_planes(self):
        levels = sorted(self.collect("Level"), key=lambda x: x.Elevation)
        for d, lv in zip(sorted(self.data["levels"], key=lambda x: x["elevation"]), levels):
            self.new[d["id"]] = lv

        wall = self.data.get("wall")
        walls = self.collect("Wall")
        if wall and walls:
            self.new[wall["id"]] = walls[0]
            self.fit_wall(walls[0], wall["width"])
            self.place_wall(walls[0], wall["id"])

        free = self.collect("ReferencePlane")
        used = set()

        def claim(d):
            for rp in free:
                if eid_int(rp.Id) in used:
                    continue
                off = self.offset_from(rp, d)
                if off is None:
                    continue
                if (d["named"] and rp.Name == d["name"]) or (not d["named"] and abs(off) < TOL):
                    used.add(eid_int(rp.Id))
                    return rp, off
            return None, None

        def one(d):
            rp, off = claim(d)
            if rp is None:
                rp = self.new_plane(d)
            elif abs(off) > 1e-9:
                if rp.Pinned:
                    rp.Pinned = False
                DB.ElementTransformUtils.MoveElement(self.fd, rp.Id, P([c * off for c in L(rp.Normal)]))
            if d["named"] and rp.Name != d["name"]:
                # The template can have a plane with this name that faces another way
                for other in free:
                    if eid_int(other.Id) not in used and other.IsValidObject and other.Name == d["name"]:
                        other.Name = u"{0} (template)".format(d["name"])
                rp.Name = d["name"]
            self.restore(rp, d["parameters"], set())
            if d["id"] in still:
                rp.Pinned = True
            self.new[d["id"]] = rp

        still = self.still_planes()
        # Named planes first, so an unnamed one never takes a template plane by accident
        self.each("Reference plane", [d for d in self.data["planes"] if d["named"]]
                  + [d for d in self.data["planes"] if not d["named"]], one)
        for rp in free:
            if eid_int(rp.Id) not in used:
                name = rp.Name
                res, err = self.attempt(lambda: self.fd.Delete(rp.Id))
                if err is not None:
                    self.park(rp, name)

    def still_planes(self):
        """Origin planes that stayed where they are in every flex step. In the original they are pinned, which
        decides which side moves when a size changes."""
        flex = self.data.get("flex") or {}
        base = flex.get("base") or {}
        steps = self.flex_steps()
        out = set()
        for d in self.data["planes"]:
            k = "plane {0}".format(d["id"])
            if k in base and steps and any(p["builtin"] == "DATUM_PLANE_DEFINES_ORIGIN" and p["value"] for p in d["parameters"]) \
                    and all(abs(s["result"].get(k, base[k])[0] - base[k][0]) < 1e-6 for s in steps):
                out.add(d["id"])
        return out

    def park(self, rp, name):
        """A template plane that cannot be deleted. Revit would tie loose lines to it, and it never moves. So it
        goes on top of the nearest real plane and is locked to it: then it moves the way it should."""
        n = L(rp.Normal)
        near = sorted((abs(self.offset_from(rp, d)), d["id"]) for d in self.data["planes"]
                      if d["id"] in self.new and self.offset_from(rp, d) is not None)
        def go():
            d = [x for x in self.data["planes"] if x["id"] == near[0][1]][0]
            if rp.Pinned:
                rp.Pinned = False
            DB.ElementTransformUtils.MoveElement(self.fd, rp.Id, P([c * self.offset_from(rp, d) for c in n]))
            self.fd.Regenerate()
            last = None
            for v in self.views_for({"view": None}, [n]):
                res, last = self.attempt(lambda: setattr(self.make.NewAlignment(
                    v, self.new[d["id"]].GetReference(), rp.GetReference()), "IsLocked", True))
                if last is None:
                    return
            raise last or ValueError("no view shows it")
        res, err = self.attempt(go) if near else (None, "there is no other plane in that direction")
        self.notes.append(u"Template plane {0}: Revit does not allow deleting it. {1}".format(
            name, "It lies on another plane and moves with it" if err is None else u"It stays where it was ({0})".format(err)))

    def set_origin(self):
        """Which plane is the insertion point from left to right. Some families have no plane marked for it, and
        Revit uses their centre. The template always has a marked plane, usually somewhere else."""
        ways = [[1.0, 0.0, 0.0]] if self.data.get("wall") else [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        at = self.data.get("origin")
        boxes = [v for k, v in ((self.data.get("flex") or {}).get("base") or {}).items() if k.startswith("form") and len(v) > 10]
        for n in ways:
            here = [d for d in self.data["planes"] if abs(abs(dot(d["normal"], n)) - 1.0) < 1e-6 and d["id"] in self.new]
            if any(p["value"] for d in here for p in d["parameters"] if p["builtin"] == "DATUM_PLANE_DEFINES_ORIGIN"):
                continue
            if at is not None:
                want, near = dot(at, n), 0.0017
            elif boxes:
                low, high = min(dot(v[5:8], n) for v in boxes), max(dot(v[8:11], n) for v in boxes)
                want, near = (low + high) / 2.0, max(0.0017, (high - low) * 0.02)
            else:
                continue
            here = sorted((abs(dot(d["bubble"], n) - want), d["id"]) for d in here)
            if not here or here[0][0] > near:
                self.notes.append("No plane in the original marks the insertion point, and none lies where Revit puts it. "
                                  "The family may be placed to the side of the point you pick")
                continue
            rp = self.new[here[0][1]]
            res, err = self.attempt(lambda: rp.get_Parameter(DB.BuiltInParameter.DATUM_PLANE_DEFINES_ORIGIN).Set(1))
            if err is not None:
                self.fail("Insertion point", err)

    def new_plane(self, d):
        line = unit(sub(d["free"], d["bubble"]))
        cut = cross(d["normal"], line)
        view = self.views[0]
        for v in self.views:
            vd = L(v.ViewDirection)
            if abs(dot(vd, d["normal"])) < 1e-6 and abs(dot(vd, line)) < 1e-6:
                view = v
                break
        rp = self.make.NewReferencePlane(P(d["bubble"]), P(d["free"]), P(cut), view)
        if dot(L(rp.Normal), d["normal"]) < 0:
            self.fd.Delete(rp.Id)
            rp = self.make.NewReferencePlane(P(d["bubble"]), P(d["free"]), P([-c for c in cut]), view)
        return rp

    def fit_wall(self, wall, width):
        """The template's wall must be as thick as the original one."""
        diff = width - wall.Width
        if abs(diff) < TOL:
            return
        def go():
            wt = wall.WallType
            cs = wt.GetCompoundStructure()
            i = cs.GetFirstCoreLayerIndex()
            cs.SetLayerWidth(i, cs.GetLayerWidth(i) + diff)
            wt.SetCompoundStructure(cs)
        res, err = self.attempt(go)
        if err is not None:
            self.fail("Template wall thickness", err)

    def place_wall(self, wall, old_id):
        """The original wall may sit off centre, so line up one of its faces."""
        for d in self.data["locks"] + self.data["dimensions"]:
            for r in d["refs"]:
                if r.get("id") != old_id or "normal" not in r:
                    continue
                self.fd.Regenerate()
                for f in self.faces_of(wall):
                    if not is_a(f, "PlanarFace") or dot(L(f.FaceNormal), r["normal"]) < 1.0 - 1e-6:
                        continue
                    off = dot(sub(r["origin"], L(f.Origin)), r["normal"])
                    if abs(off) > 1e-9:
                        def go():
                            if wall.Pinned:
                                wall.Pinned = False
                            DB.ElementTransformUtils.MoveElement(self.fd, wall.Id, P([c * off for c in r["normal"]]))
                        res, err = self.attempt(go)
                        if err is not None:
                            self.fail("Template wall position", err)
                    return

    # -- 4. shapes ----------------------------------------------------------

    def shift(self, step, key, normal):
        """How far something moved along a direction in one flex step of the original."""
        base, now = self.data["flex"]["base"].get(key), step.get("result", {}).get(key)
        if base is None or now is None:
            return 0.0
        if key.startswith("form"):
            (a0, a1), (b0, b1) = box_of(base), box_of(now)
            return (dot(sub(b0, a0), normal) + dot(sub(b1, a1), normal)) / 2.0
        return abs(now[0] - base[0])

    def host_id(self, d, owner):
        """Planes can share one place. The right one is the one that moves together with the shape."""
        first = d["host"]["id"]
        if d["host"]["kind"] != "plane" or owner is None or not self.data.get("flex"):
            return first
        same = [p["id"] for p in self.data["planes"] if p["name"] == d["name"]
                and abs(abs(dot(p["normal"], d["normal"])) - 1.0) < 1e-6
                and abs(dot(sub(p["bubble"], d["origin"]), d["normal"])) < 1e-6]
        if len(same) < 2:
            return first
        def error(pid):
            total = 0.0
            for st in self.data["flex"]["steps"]:
                total += abs(self.shift(st, "plane {0}".format(pid), d["normal"])
                             - abs(self.shift(st, "form {0}".format(owner), d["normal"])))
            return round(total, 6)
        return min(same, key=error)

    def sketch_plane(self, d, owner=None, facing=None):
        """Returns (sketch plane, True when it faces the other way). facing: which way it should face,
        when that is not the sketch's own normal."""
        facing = facing or d["normal"]
        host = self.new.get(self.host_id(d, owner)) if d["host"] else None
        if host is not None:
            sp = DB.SketchPlane.Create(self.fd, host.Id)
        else:
            sp = self.face_plane(d, owner)
            if sp is not None:
                return sp, dot(L(sp.GetPlane().Normal), facing) < 0
            y = d["y"] if dot(cross(d["x"], d["y"]), facing) > 0 else [-c for c in d["y"]]
            sp = DB.SketchPlane.Create(self.fd, DB.Plane.CreateByOriginAndBasis(P(d["origin"]), P(d["x"]), P(y)))
        return sp, dot(L(sp.GetPlane().Normal), facing) < 0

    def face_plane(self, d, owner):
        """A sketch drawn on another shape is named after the kind of that shape. It has to sit on the same
        face again, or it stays behind when that shape moves."""
        near = []
        for x in self.data["forms"]:
            e = self.new.get(x["id"])
            if x["class"] != d["name"] or x["id"] == owner or e is None:
                continue
            for f in self.flat_face(e, d["origin"], d["normal"]):
                hit = quiet(lambda: f.Project(P(d["origin"])))
                near.append((hit.Distance if hit is not None else 1e6, x["id"], f))
        for gap, i, f in sorted(near, key=lambda z: z[:2]):
            if f.Reference is None:
                continue
            res, err = self.attempt(lambda: DB.SketchPlane.Create(self.fd, f.Reference))
            if err is None:
                return res
        if d["name"] in ("Extrusion", "Sweep", "Blend", "Revolution", "SweptBlend"):
            note = u"A sketch sits on a {0} in the original, but its face was not found. It may not move with it".format(d["name"])
            if note not in self.notes:
                self.notes.append(note)
        return None

    def direction(self, d):
        """Which way a shape grows from its sketch. The sketch plane's normal does not tell.
        New files say it. For older files it is read from the measured size of the original."""
        if d.get("direction"):
            return d["direction"]
        pl = (d.get("sketch") or d.get("bottom_sketch"))["plane"]
        n = pl["normal"]
        m = ((self.data.get("flex") or {}).get("base") or {}).get("form {0}".format(d["id"]))
        if m is None or d["class"] not in ("Extrusion", "Blend"):
            return n
        a, b = (d["start"], d["end"]) if d["class"] == "Extrusion" else (d["bottom"], d["top"])
        lo, hi = box_of(m)
        middle = dot(sub([(x + y) / 2.0 for x, y in zip(lo, hi)], pl["origin"]), n)
        return n if abs(middle - (a + b) / 2.0) <= abs(middle + (a + b) / 2.0) else [-c for c in n]

    def spans(self, form, origin, n, a, b):
        """True when the finished shape reaches from a to b along n."""
        self.fd.Regenerate()
        opt = DB.Options()
        opt.IncludeNonVisibleObjects = True
        at = [dot(sub(L(p), origin), n) for g in quiet(lambda: list(form.get_Geometry(opt)), [])
              if is_a(g, "Solid") for ed in g.Edges for p in ed.Tessellate()]
        return bool(at) and abs(min(at) - min(a, b)) < FLEX_TOL and abs(max(at) - max(a, b)) < FLEX_TOL

    def set_offsets(self, f, names, values):
        """The two ends may never meet on the way, so both orders are tried."""
        def order(i, j):
            def go():
                for k in (i, j):
                    setattr(f, names[k], values[k])
            return go
        res, err = self.attempt(order(0, 1))
        if err is not None:
            res, err = self.attempt(order(1, 0))
        return err

    def loops(self, sketch):
        out = DB.CurveArrArray()
        for loop in sketch["loops"]:
            arr = DB.CurveArray()
            for c in loop:
                arr.Append(make_curve(c))
            out.Append(arr)
        return out

    def flat(self, sketch):
        arr = DB.CurveArray()
        for loop in sketch["loops"]:
            for c in loop:
                arr.Append(make_curve(c))
        return arr

    def curve_ids(self):
        return set(eid_int(e.Id) for e in self.collect("CurveElement"))

    def adopt(self, sketch, before, owner, flat=False):
        """Links the stored sketch lines to the ones Revit just made. Returns how many are missing."""
        fresh = [e for e in self.collect("CurveElement") if before is None or eid_int(e.Id) not in before]
        missing = 0
        for loop in sketch["loops"]:
            for d in loop:
                hit = None
                for e in fresh:
                    if same_curve(self.slide(d, e.GeometryCurve, sketch["plane"]["normal"]) if flat else d, e.GeometryCurve):
                        hit = e
                        break
                if hit is None:
                    missing += 1
                    continue
                fresh.remove(hit)
                if d["id"] is not None:
                    self.new[d["id"]] = hit
                    if owner is not None:
                        self.curve_owner[d["id"]] = owner
        return missing

    def slide(self, d, c, n):
        """The stored line moved along the sketch's normal to the depth of a Revit line."""
        if not d["bound"] or not c.IsBound:
            return d
        k = dot(sub(L(c.GetEndPoint(0)), d["start"]), n)
        return dict(d, start=add(d["start"], n, k), end=add(d["end"], n, k), mid=add(d["mid"], n, k))

    def finish_form(self, d, form, sketches, before):
        self.fd.Regenerate()
        for s in sketches:
            n = self.adopt(s, before, form, s is d.get("profile_sketch") or d["class"] == "Blend")
            if n:
                self.fail(u"{0} {1}".format(d["class"], d["id"]), "{0} sketch lines not matched, their locks will be missing".format(n))
        self.new[d["id"]] = form
        if d["subcategory"]:
            c = self.subcategory(d["subcategory"])
            if c is not None:
                form.Subcategory = c
        self.set_visibility(form, d["visibility"], "Model")
        self.restore(form, [p for p in d["parameters"] if p["storage"] in ("Integer", "ElementId")
                            and p["builtin"] in ("IS_VISIBLE_PARAM", "MATERIAL_ID_PARAM")], self.linked(d["id"]))

    def linked(self, old_id):
        """Names of element parameters that a family parameter controls."""
        out = set()
        for p in self.data["family_parameters"]:
            for k in p.get("links") or []:
                if k["id"] == old_id:
                    out.add(k["parameter"])
        return out

    def set_visibility(self, e, v, kind):
        if not v:
            return
        def go():
            k = DB.FamilyElementVisibilityType
            fv = DB.FamilyElementVisibility(getattr(k, v.get("type") or kind, getattr(k, kind)))
            for n in v:
                if n != "type":
                    quiet(lambda: setattr(fv, n, v[n]))
            e.SetVisibility(fv)
        res, err = self.attempt(go)
        if err is not None:
            self.fail("Visibility of {0}".format(eid_int(e.Id)), err)

    def restore(self, e, stored, skip):
        """Writes stored element parameters back where Revit allows it."""
        for s in stored:
            if s["name"] in skip or s["value"] is None:
                continue
            bip = builtin(DB.BuiltInParameter, s["builtin"])
            p = quiet(lambda: e.get_Parameter(bip)) if bip is not None else quiet(lambda: e.LookupParameter(s["name"]))
            if p is None or p.IsReadOnly or str(p.StorageType) != s["storage"]:
                continue
            v = s["value"]
            if isinstance(v, dict):
                v = self.target_id(v)
                if v is None:
                    continue
            now = {"Integer": p.AsInteger, "Double": p.AsDouble, "String": p.AsString,
                   "ElementId": p.AsElementId}[s["storage"]]()
            if now == v:
                continue
            res, err = self.attempt(lambda: p.Set(v))
            if err is not None:
                self.fail(u"{0} on element {1}".format(s["name"], eid_int(e.Id)), err)

    def build_form(self, d):
        before = self.curve_ids()
        c = d["class"]
        if c == "Extrusion":
            n = self.direction(d)
            pl = d["sketch"]["plane"]
            sp, turned = self.sketch_plane(pl, d["id"], n)
            a, b = (-d["start"], -d["end"]) if turned else (d["start"], d["end"])
            f = self.make.NewExtrusion(d["is_solid"], self.loops(d["sketch"]), sp, b if abs(b) > 0.01 else 1.0)
            names = ("StartOffset", "EndOffset")
            err = self.set_offsets(f, names, (a, b))
            if err is None and not self.spans(f, pl["origin"], n, d["start"], d["end"]):
                turned = not turned
                err = self.set_offsets(f, names, (-a, -b))
                if err is None and not self.spans(f, pl["origin"], n, d["start"], d["end"]):
                    self.fail(u"Extrusion {0}".format(d["id"]), "it does not start and end where the original does")
            if err is not None:
                raise err
            if turned and self.linked(d["id"]) & set(["Extrusion Start", "Extrusion End"]):
                self.fail(u"Extrusion {0}".format(d["id"]), "a parameter controls its depth, but its sketch plane faces "
                                                            "the other way here, so it may grow to the wrong side")
            self.finish_form(d, f, [d["sketch"]], before)
        elif c == "Revolution":
            sp, turned = self.sketch_plane(d["sketch"]["plane"], d["id"])
            ax = d["axis"]
            line = DB.Line.CreateBound(P(ax["start"]), P(ax["end"]))
            a, b = d["start"], d["end"]
            if dot(L(sp.GetPlane().Normal), self.direction(d)) < 0 and abs(b - a) < 2.0 * math.pi - 1e-6:
                a, b = -b, -a
            f = self.make.NewRevolution(d["is_solid"], self.loops(d["sketch"]), sp, line, a, b)
            base = ((self.data.get("flex") or {}).get("base") or {}).get("form {0}".format(d["id"]))
            if abs(b - a) < 2.0 * math.pi - 1e-6 and base is not None and len(base) > 7:
                def off():
                    self.fd.Regenerate()
                    m = self.measure_one(f)
                    return 1e6 if m is None else dist(m[2:5], base[2:5])
                if off() > 0.017:
                    if self.set_offsets(f, ("StartAngle", "EndAngle"), (-b, -a)) is not None or off() > 0.017:
                        self.fail(u"Revolution {0}".format(d["id"]), "it may be turned to the wrong side")
            self.finish_form(d, f, [d["sketch"]], before)
            self.new[ax["id"]] = f.Axis
        else:
            raise ValueError("{0} is not supported yet".format(c))

    def profile_spot(self, path, plane):
        """Which path line, and where on it, the profile sits."""
        L3 = DB.ProfilePlaneLocation
        for i, d in enumerate(path):
            c = make_curve(d)
            for t, loc in ((0.0, L3.Start), (0.5, L3.MidPoint), (1.0, L3.End)):
                pt = L(c.Evaluate(t, True))
                tan = unit(L(c.ComputeDerivatives(t, True).BasisX))
                if abs(dot(sub(pt, plane["origin"]), plane["normal"])) < TOL and \
                        abs(abs(dot(tan, plane["normal"])) - 1.0) < 1e-6:
                    return i, loc, pt
        return 0, L3.Start, path[0]["start"]

    def reverse(self, c):
        return dict(c, start=c["end"], end=c["start"])

    def has_solid(self, e):
        opt = DB.Options()
        opt.IncludeNonVisibleObjects = True
        return any(is_a(g, "Solid") and g.Edges.Size > 0 for g in quiet(lambda: list(e.get_Geometry(opt)), []))

    def build_shapes(self):
        """One transaction per shape: a refused shape does not take the others with it."""
        done = 0
        for d in self.data["forms"]:
            if d["class"] in ("Sweep", "Blend"):
                try:
                    ok = self.build_sweep(d) if d["class"] == "Sweep" else self.build_blend(d)
                except Exception as ex:
                    self.fail(u"Shape {0} {1}".format(d["class"], d["id"]), ex)
                    continue
                if ok and d["id"] in self.new:
                    done += 1
                continue
            ok = self.step(u"Shape {0} {1}".format(d["class"], d["id"]), lambda: self.build_form(d))
            if ok and d["id"] in self.new:
                done += 1
        if self.data["forms"]:
            self.tally.append(["Shape", done, len(self.data["forms"])])

    def make_blend(self, d, swap, free):
        """Revit saves both outlines of a blend at the same height, but wants them apart when making one."""
        n = self.direction(d)
        low, high = d["bottom_sketch"], d["top_sketch"]
        pl = low["plane"]

        def outline(sketch, height):
            k = height - dot(sub(sketch["plane"]["origin"], pl["origin"]), n)
            arr = DB.CurveArray()
            for loop in sketch["loops"]:
                for c in loop:
                    arr.Append(make_curve(map_curve(c, lambda p: add(p, n, k))))
            return arr

        sp, turned = self.sketch_plane(dict(pl, host=None) if free else pl, d["id"], n)
        base, top = outline(low, 0.0), outline(high, d["top"] - d["bottom"])
        f = self.make.NewBlend(d["is_solid"], base if swap else top, top if swap else base, sp)
        self.fd.Regenerate()
        a, b = d["bottom"], d["top"]
        if not self.spans(f, pl["origin"], n, a, b):
            names = ("BottomOffset", "TopOffset")
            for values in ((a, b), (-a, -b), (b, a), (-b, -a)):
                if self.set_offsets(f, names, values) is None and self.spans(f, pl["origin"], n, a, b):
                    break
            else:
                raise ValueError("it does not start and end where the original does")
        m = ((self.data.get("flex") or {}).get("base") or {}).get("form {0}".format(d["id"]))
        if m is not None:
            opt = DB.Options()
            opt.IncludeNonVisibleObjects = True
            vol = sum(abs(g.Volume) for g in f.get_Geometry(opt) if is_a(g, "Solid"))
            if abs(vol - m[0]) > max(1e-6, m[0] * 0.001):
                raise ValueError("its volume is {0:.5f} instead of {1:.5f}".format(vol, m[0]))
        return f

    def build_blend(self, d):
        tried = []
        for swap in (False, True):
            for free in (False, True):
                before = self.curve_ids()
                made = []
                why = self.try_commit("Shape Blend", lambda: made.append(self.make_blend(d, swap, free)))
                if why is None:
                    if tried:
                        self.notes.append(u"Blend {0} was built on try {1}. Refused before that: {2}".format(
                            d["id"], len(tried) + 1, u" | ".join(tried)))
                    return self.step(u"Settings of Blend {0}".format(d["id"]), lambda: self.finish_form(
                        d, made[0], [d["bottom_sketch"], d["top_sketch"]], before))
                tried.append(u"{0}{1}: {2}".format("outlines swapped" if swap else "outlines as drawn",
                                                   ", free sketch plane" if free else "", why))
        raise ValueError(u"Revit refused every way to build it. " + u" | ".join(tried))

    def make_sweep(self, d, way, index, loc, turn, free, roll, before):
        """way: path lines in order, turn: how the flat profile is laid out, free: path not tied to a plane,
        roll: which profile line comes first."""
        swap, su, sv = turn
        prof = d["profile_sketch"]
        pl = prof["plane"]
        origin = L(make_curve(way[index]).Evaluate({"Start": 0.0, "MidPoint": 0.5, "End": 1.0}[loc], True))

        def clean(p):
            return [round(c, 12) for c in p]          # drops rounding dust left by the original

        def local(p):
            v = sub(p, origin)
            u, w = dot(v, pl["x"]) * su, dot(v, pl["y"]) * sv
            return clean([w, u, 0.0] if swap else [u, w, 0.0])

        plane = d["path_sketch"]["plane"]
        sp, turned = self.sketch_plane(dict(plane, host=None) if free else plane, d["id"])
        path = DB.CurveArray()
        for c in way:
            path.Append(make_curve(map_curve(c, clean)))
        loops = DB.CurveArrArray()
        for loop in prof["loops"]:
            arr = DB.CurveArray()
            for c in loop[roll:] + loop[:roll]:
                arr.Append(make_curve(map_curve(c, local)))
            loops.Append(arr)
        f = self.make.NewSweep(d["is_solid"], path, sp, app.Create.NewCurveLoopsProfile(loops), index,
                               getattr(DB.ProfilePlaneLocation, loc))
        self.fd.Regenerate()
        # The profile may sit elsewhere along its own path line: that gives the same shape
        if self.adopt(prof, before, f, True):
            raise ValueError("no position matched the original profile")
        if not self.has_solid(f):
            raise ValueError("Revit made the lines but no solid")
        return f

    def find_turn(self, d, way, index, loc):
        """Revit lays the profile onto the path by its own rules, so the right turn is found by trying.
        Every try is thrown away."""
        for swap in (False, True):
            for su in (1.0, -1.0):
                for sv in (1.0, -1.0):
                    t = DB.Transaction(self.fd, "Try profile")
                    t.Start()
                    opts = t.GetFailureHandlingOptions()
                    opts.SetClearAfterRollback(True)
                    t.SetFailureHandlingOptions(opts)
                    try:
                        self.make_sweep(d, way, index, loc, (swap, su, sv), False, 0, self.curve_ids())
                        good = True
                    except Exception:
                        good = False
                    t.RollBack()
                    self.forget_dead()
                    if good:
                        return swap, su, sv
        return None

    def try_commit(self, title, func, hush=False):
        """Commits for real. Returns None when Revit accepts it, or the reason it did not."""
        judge = Judge(hush)
        t = DB.Transaction(self.fd, title)
        t.Start()
        opts = t.GetFailureHandlingOptions()
        opts.SetClearAfterRollback(True)
        opts.SetFailuresPreprocessor(judge)
        t.SetFailureHandlingOptions(opts)
        why = None
        try:
            func()
            self.fd.Regenerate()
        except Exception as ex:
            t.RollBack()
            why = str(ex)
        else:
            if t.Commit() != DB.TransactionStatus.Committed:
                why = "; ".join(judge.errors) or "refused without a reason"
        self.forget_dead()
        return why

    def build_sweep(self, d):
        """Tries different ways to build the same sweep until Revit accepts one."""
        if d["path_sketch"] is None or d["profile_sketch"] is None:
            raise ValueError("picked paths and loaded profiles are not supported yet")
        pl = d["profile_sketch"]["plane"]
        path = [c for loop in d["path_sketch"]["loops"] for c in loop]
        back = [self.reverse(c) for c in reversed(path)]
        tried = []
        for way, way_name in (((path, "path as drawn"), (back, "path reversed")) if len(path) > 1
                              else ((path, "path as drawn"),)):
            index, first, spot = self.profile_spot(way, pl)
            first = str(first)
            for loc in [first] + [x for x in ("Start", "End", "MidPoint") if x != first]:
                turn = self.find_turn(d, way, index, loc)
                if turn is None:
                    tried.append("{0}, profile at {1}: no position matched".format(way_name, loc))
                    continue
                for free, roll in ((False, 0), (True, 0), (False, 1)):
                    name = "{0}, profile at {1}{2}{3}".format(
                        way_name, loc, ", free path plane" if free else "", ", other first line" if roll else "")
                    before = self.curve_ids()
                    made = []
                    why = self.try_commit("Shape Sweep", lambda: made.append(
                        self.make_sweep(d, way, index, loc, turn, free, roll, before)))
                    if why is not None:
                        tried.append("{0}: {1}".format(name, why))
                        continue
                    if tried:
                        self.notes.append(u"Sweep {0} was built on try {1} ({2}). Refused before that: {3}".format(
                            d["id"], len(tried) + 1, name, " | ".join(tried)))
                    def finish():
                        if d.get("segmented"):
                            made[0].IsTrajectorySegmentationEnabled = True
                            made[0].MaxSegmentAngle = d["segment_angle"]
                        self.finish_form(d, made[0], [d["path_sketch"], d["profile_sketch"]], before)
                    # Kept apart, so the report shows if the settings are what Revit dislikes
                    return self.step(u"Settings of Sweep {0}".format(d["id"]), finish)
        raise ValueError(u"Revit refused every way to build it. " + u" | ".join(tried))

    def build_joins(self):
        def one(d):
            arr = DB.CombinableElementArray()
            for i in d["members"]:
                if i not in self.new:
                    raise ValueError("one of the joined shapes was not rebuilt")
                arr.Append(self.new[i])
            self.new[d["id"]] = self.fd.CombineElements(arr)
        self.each("Join", self.data["joins"], one)

    def build_opening(self):
        """Hosted templates come with their own opening. It is used when it fits, or replaced."""
        def one(d):
            if d["sketch"] is None:
                raise ValueError("its outline is not in the file")
            old = self.collect("Opening")
            if old:
                self.new[d["id"]] = old[0]
                if not self.adopt(d["sketch"], None, None, True):
                    return
                self.fd.Delete(old[0].Id)
            before = self.curve_ids()
            self.new[d["id"]] = self.make.NewOpening(self.new[d["host"]], self.flat(d["sketch"]))
            self.fd.Regenerate()
            missing = self.adopt(d["sketch"], before, None, True)
            if missing:
                got = [e.GeometryCurve for e in self.collect("CurveElement") if eid_int(e.Id) not in before]
                raise ValueError("{0} of its lines are not where the original ones were. Revit made: {1}".format(
                    missing, "; ".join("{0} to {1}".format([round(x, 4) for x in L(c.GetEndPoint(0))],
                                                           [round(x, 4) for x in L(c.GetEndPoint(1))]) for c in got)))
        self.each("Opening", self.data["openings"], one)

    def line_style(self, name):
        if (name or "").startswith("<"):             # Revit's own styles, such as <Invisible lines>
            for g in DB.FilteredElementCollector(self.fd).OfClass(DB.GraphicsStyle):
                if g.Name == name and g.GraphicsStyleType == DB.GraphicsStyleType.Projection:
                    return g
            return None
        c = self.subcategory(name)
        return None if c is None else c.GetGraphicsStyle(DB.GraphicsStyleType.Projection)

    def copy_region(self, d):
        """A real masking region: a copy of the one in the helper family, with its lines moved into place."""
        pl = d["sketch"]["plane"]
        if abs(abs(pl["normal"][2]) - 1.0) > 1e-6:
            raise ValueError("it is not horizontal")
        want = [c for loop in d["sketch"]["loops"] for c in loop]
        if any(c["class"] not in ("Line", "Arc") or not c["bound"] for c in want):
            raise ValueError("it has an edge that is not a line or an arc")
        turning = self.turning_line(d)
        guided = turning is None and self.needs_guide(d)
        if guided:
            self.draw_region(d, True)
        src = mask_source()
        ids = List[DB.ElementId]()
        # The helper family holds three: always visible, Coarse only at x = 10, Medium and Fine at x = 20.
        # A copy keeps this setting, and it cannot be written any other way
        place = 0 if any(c["class"] == "Arc" for c in want) else self.detail_place(d)
        for r in DB.FilteredElementCollector(src).OfClass(DB.FilledRegion):
            x = sum(c.Evaluate(0.5, True).X for b in r.GetBoundaries() for c in b) / sum(1 for b in r.GetBoundaries() for c in b)
            if abs(x - place) < 5.0:
                ids.Add(r.Id)
        MASK_COPIED[0] = True
        got = DB.ElementTransformUtils.CopyElements(
            src, ids, self.fd, DB.Transform.CreateTranslation(P([0.0, 0.0, pl["origin"][2]])), DB.CopyPasteOptions())
        self.fd.Regenerate()
        e = [x for x in [self.fd.GetElement(i) for i in got] if is_a(x, "FilledRegion")][0]
        sk = self.fd.GetElement(list(e.GetDependentElements(DB.ElementClassFilter(DB.Sketch)))[0])
        pool = {"Line": [], "Arc": []}
        for loop in sk.Profile:
            for c in loop:
                pool["Line" if is_a(c, "Line") else "Arc"].append(self.fd.GetElement(c.Reference.ElementId))
        for kind in pool:
            for k in range(len([c for c in want if c["class"] == kind]) - len(pool[kind])):
                new = DB.ElementTransformUtils.CopyElement(self.fd, pool[kind][0].Id, P([5.0, 5.0, 0.0]))
                pool[kind].append(self.fd.GetElement(list(new)[0]))
        edge = {}
        for c in want:
            x = edge[c["id"]] = pool[c["class"]].pop(0)
            x.SetGeometryCurve(make_curve(c), True)
            gs = quiet(lambda: self.line_style(c["style"])) if c.get("style") else None
            if gs is not None:
                quiet(lambda: setattr(x, "LineStyle", gs))
            if not guided:
                self.new[c["id"]] = x
                self.mask_lines.add(c["id"])
        for x in pool["Line"] + pool["Arc"]:
            self.fd.Delete(x.Id)
        self.fd.Regenerate()
        self.restore(e, [p for p in d.get("parameters") or [] if p["builtin"] in (
            "HEAD_ON_PLACEMENT_METHOD", "IS_VISIBLE_PARAM")], self.linked(d["id"]))
        # Edges moved by script let go of each other, so every corner is locked both ways
        view = [v for v in self.views if is_a(v, "ViewPlan")][0]
        if turning is not None:
            self.turning.setdefault(turning, []).append(d)
        for loop in d["sketch"]["loops"] if turning is None else []:
            for i, c in enumerate(loop):
                n = loop[(i + 1) % len(loop)]
                for a, b in ((c, n), (n, c)):
                    x, y = edge[a["id"]].GeometryCurve, edge[b["id"]].GeometryCurve
                    end = min((0, 1), key=lambda k: dist(L(y.GetEndPoint(k)), c["end"]))
                    self.attempt(lambda: setattr(self.make.NewAlignment(
                        view, x.Reference, y.GetEndPointReference(end)), "IsLocked", True))
        if guided:
            for c in want:
                self.make.NewAlignment(view, self.new[c["id"]].GeometryCurve.Reference,
                                       edge[c["id"]].GeometryCurve.Reference).IsLocked = True
            self.guided.append((d["id"], [(c["id"], edge[c["id"]]) for c in want]))
            for c in want:
                self.new[-c["id"]] = edge[c["id"]]      # the edge itself, next to its line in the outline
        self.new[d["id"]] = e

    def turning_line(self, d):
        """The line that carries this mask, when an angle parameter turns that line."""
        mine = set(c["id"] for loop in d["sketch"]["loops"] for c in loop)
        turned = set(r["id"] for x in self.data["dimensions"] if self.turns_line(x) for r in x["refs"] if r["kind"] == "curve")
        for k in self.data["locks"]:
            ids = [r.get("id") for r in k["refs"]]
            if len(ids) == 2:
                for a, b in (ids, ids[::-1]):
                    if a in mine and b in turned:
                        return b
        return None

    def needs_guide(self, d):
        """An edge that is not locked along its whole length to a plane or a face has to be turned by its
        neighbours. The edges of a copied mask do not do that, but lines drawn by script do. So such a mask
        follows an invisible outline."""
        held = set()
        for k in self.data["locks"]:
            if any(r["kind"] in ("plane", "face") for r in k["refs"]):
                held.update(r.get("id") for r in k["refs"] if r["kind"] == "curve" and not r.get("point"))
        return any(c["id"] not in held for loop in d["sketch"]["loops"] for c in loop)

    def detail_place(self, d):
        """Coarse, medium and fine. A simple and a detailed mask in the same place, switched by the same
        parameter, are taken as the coarse one and the medium and fine one."""
        def about(r):
            pts = [c[k] for loop in r["sketch"]["loops"] for c in loop for k in ("start", "end")]
            box = [f(p[i] for p in pts) for f in (min, max) for i in (0, 1)]
            owner = sorted(p["name"] for p in self.data["family_parameters"] for k in p.get("links") or [] if k["id"] == r["id"])
            return box, owner, len(pts)
        box, owner, size = about(d)
        for r in self.data["regions"]:
            if r["id"] == d["id"] or r["sketch"] is None:
                continue
            b, o, n = about(r)
            wide = max(box[2] - box[0], box[3] - box[1])
            if o == owner and n != size and max(abs(p - q) for p, q in zip(b, box)) < 0.1 * wide:
                note = "Masking regions in the same place: the simple one shows at Coarse, the detailed one at Medium and Fine. " \
                       "Revit does not tell the original setting"
                if note not in self.notes:
                    self.notes.append(note)
                return 10 if size < n else 20
        return 0

    def build_regions(self):
        """One transaction each: Revit only says at the end whether it accepts an outline."""
        done = 0
        for d in self.data["regions"]:
            if d["sketch"] is None:
                self.fail(u"Masking region {0}".format(d["id"]), "its outline is not in the file")
                continue
            native = getattr(DB.FilledRegion, "CreateMaskingRegion", None) is not None and d["masking"]
            why = self.try_commit("Masking region", lambda: self.make_region(d) if native else self.copy_region(d))
            if why is None and d["id"] in self.new:
                done += 1
                continue
            self.outlines.pop(d["id"], None)
            self.guided = [x for x in self.guided if x[0] != d["id"]]
            self.fail(u"Masking region {0}".format(d["id"]), u"drawn as plain lines, so it hides nothing. {0}".format(why))
            for loop in d["sketch"]["loops"]:
                for c in loop:
                    self.mask_lines.discard(c["id"])
            self.step("Masking region outline", lambda: self.draw_region(d))
        for d in self.data["regions"]:
            if d["id"] not in self.outlines and d["id"] not in self.new:
                self.region_ids.add(d["id"])
                for loop in (d["sketch"] or {}).get("loops", []):
                    self.region_ids.update(c["id"] for c in loop if c["id"] is not None)
        if self.data["regions"]:
            self.tally.append(["Masking region", done, len(self.data["regions"])])

    def draw_region(self, d, guide=False):
        """Second best: the outline as symbolic lines, with the same locks, dimensions and visibility."""
        pl = d["sketch"]["plane"]
        for lv in self.data["levels"]:
            if abs(abs(pl["normal"][2]) - 1.0) < 1e-6 and abs(pl["origin"][2] - lv["elevation"]) < TOL:
                pl = dict(pl, host={"kind": "level", "id": lv["id"]})
                break
        sp, turned = self.sketch_plane(pl)
        look = [p["value"] for p in d.get("parameters") or [] if (p["builtin"] or "").endswith("VISIBILITY_PARAM")]
        ids = []
        for loop in d["sketch"]["loops"]:
            for c in loop:
                e = self.make.NewSymbolicCurve(make_curve(c), sp)
                style = "<Invisible lines>" if guide else c.get("style")
                gs = quiet(lambda: self.line_style(style)) if style else None
                if gs is not None:
                    e.Subcategory = gs
                self.set_visibility(e, d["visibility"], "ViewSpecific")
                if look and look[0] & 57344:
                    # Coarse, medium and fine use the same three bits on every kind of element
                    q = e.get_Parameter(DB.BuiltInParameter.CURVE_VISIBILITY_PARAM)
                    if q is not None and not q.IsReadOnly:
                        q.Set(look[0] & 57344)
                self.new[c["id"]] = e
                ids.append(c["id"])
        self.outlines[d["id"]] = ids

    def open_corners(self):
        """How many region outlines have come apart, for the flex check."""
        bad = []
        for i, pairs in self.guided:
            off = 0.0
            for line, edge in pairs:
                if line in self.new and edge.IsValidObject:
                    a, b = line_ends(self.new[line]), line_ends(edge)
                    off = max(off, min(max(dist(a[0], b[0]), dist(a[1], b[1])), max(dist(a[0], b[1]), dist(a[1], b[0]))))
            if off > 0.0017:
                bad.append(u"masking region {0} is {1:.2f} mm away from its outline".format(i, off * 304.8))
        for d in self.data["regions"]:
            if d["id"] not in self.outlines:
                continue
            for loop in d["sketch"]["loops"]:
                ends = []
                for c in loop:
                    e = self.new.get(c["id"])
                    if e is not None and e.GeometryCurve.IsBound:
                        ends += [L(e.GeometryCurve.GetEndPoint(0)), L(e.GeometryCurve.GetEndPoint(1))]
                loose = [p for i, p in enumerate(ends)
                         if not any(dist(p, q) < FLEX_TOL for j, q in enumerate(ends) if j != i)]
                if loose:
                    bad.append(u"the outline of masking region {0} comes apart at {1} line ends".format(d["id"], len(loose)))
        return bad

    def build_lines(self):
        def one(d):
            sp, turned = self.sketch_plane(d["plane"])
            c = make_curve(d["curve"])
            e = self.make.NewSymbolicCurve(c, sp) if d["symbolic"] else self.make.NewModelCurve(c, sp)
            if d["reference_line"]:
                e.ChangeToReferenceLine()
            elif d["subcategory"]:
                gs = quiet(lambda: self.line_style(d["subcategory"]))
                if gs is not None:
                    e.Subcategory = gs
            if not d["reference_line"]:
                self.set_visibility(e, d["visibility"], "ViewSpecific" if d["symbolic"] else "Model")
            self.restore(e, d["parameters"], self.linked(d["id"]))
            self.new[d["id"]] = e
        self.each("Line", self.data["lines"], one)

    def make_region(self, d):
        """Revit 2024 and newer can do it directly."""
        sp, turned = self.sketch_plane(d["sketch"]["plane"])
        before = self.curve_ids()
        loops = List[DB.CurveLoop]()
        for loop in d["sketch"]["loops"]:
            cl = DB.CurveLoop()
            for c in loop:
                cl.Append(make_curve(c))
            loops.Add(cl)
        e = DB.FilledRegion.CreateMaskingRegion(self.fd, sp, loops)
        self.fd.Regenerate()
        self.adopt(d["sketch"], before, None)
        self.set_visibility(e, d["visibility"], "ViewSpecific")
        self.new[d["id"]] = e

    def tidy(self):
        """Dimensions Revit keeps from the template, and those that are invisible in the original."""
        used = set(eid_int(i) for i in self.to_hide)
        for i, what in self.extra:
            e = self.fd.GetElement(i)
            if e is None or eid_int(i) in used or quiet(lambda: e.FamilyLabel) is not None or \
                    quiet(lambda: e.AreSegmentsEqual, False) or quiet(lambda: e.IsLocked, False):
                continue                    # gone, or in use again
            res, err = self.attempt(lambda: self.fd.Delete(i))
            if err is not None:
                self.to_hide.append(i)
                self.notes.append(u"{0}: Revit keeps this template dimension ({1}). It controls nothing".format(what, err))
        styles, faint = {}, 0
        for i in self.to_hide:
            e = self.fd.GetElement(i)
            if e is None:
                continue
            res, err = self.attempt(lambda: e.ChangeTypeId(self.faint_style(e, styles)))
            if err is None:
                faint += 1
        if faint:
            self.notes.append("{0} dimensions that the original does not show use a white hairline style called "
                              "Hidden constraint. Families ignore Hide in View".format(faint))
        if faint < len(self.to_hide):
            self.notes.append("{0} dimensions that the original does not show are still visible".format(len(self.to_hide) - faint))

    def faint_style(self, dm, styles):
        """Families ignore Hide in View, so these dimensions get tiny white text and lines instead."""
        old = dm.GetTypeId()
        k = eid_int(old)
        if k not in styles:
            t = self.fd.GetElement(old).Duplicate("Hidden constraint {0}".format(k))
            b = DB.BuiltInParameter
            for n, v in ((b.TEXT_SIZE, 0.0005), (b.LINE_COLOR, 16777215), (b.DIM_TEXT_BACKGROUND, 1), (b.LINE_PEN, 1),
                         (b.DIM_LEADER_ARROWHEAD, DB.ElementId.InvalidElementId), (b.WITNS_LINE_EXTENSION, 0.0)):
                quiet(lambda: t.get_Parameter(n).Set(v))
            styles[k] = t.Id
        return styles[k]

    def text_view(self, d):
        """The same view by name, or else the one that looks the same way."""
        same = [v for v in self.views if v.Name == d["view"]]
        if d.get("direction"):
            same = [v for v in same if dot(L(v.ViewDirection), d["direction"]) > 0.999] or \
                   [v for v in self.views if dot(L(v.ViewDirection), d["direction"]) > 0.999]
        elif not same:
            same = [v for v in self.views if is_a(v, "ViewPlan")]
        if not same:
            raise ValueError(u"no view looks the same way as {0}".format(d["view"]))
        kind = d.get("view_type") or "FloorPlan"
        return sorted(same, key=lambda v: 0 if str(quiet(lambda: v.ViewType)) == kind else 1)[0]

    def build_texts(self):
        """The template's own notes get the text and place of the original ones. The rest are deleted."""
        if "texts" not in self.data:
            return
        free = self.collect("TextNote")
        kind = quiet(lambda: self.fd.GetDefaultElementTypeId(DB.ElementTypeGroup.TextNoteType))

        def one(d):
            view, text = self.text_view(d), d["text"].strip()
            mine = [e for e in free if eid_int(e.OwnerViewId) == eid_int(view.Id)]
            mine.sort(key=lambda e: (0 if e.Text.strip() == text else 1, dist(L(e.Coord), d["origin"])))
            for e in mine:
                def reuse():
                    quiet(lambda: setattr(e, "Pinned", False))
                    if e.Text.strip() != text:
                        e.Text = text
                    if dist(L(e.Coord), d["origin"]) > TOL:
                        e.Coord = P(d["origin"])
                res, err = self.attempt(reuse)
                if err is None:
                    free.remove(e)
                    return
            DB.TextNote.Create(self.fd, view.Id, P(d["origin"]), text, kind)
        self.each("Text note", self.data["texts"], one)
        for e in free:
            text = e.Text.strip()
            quiet(lambda: setattr(e, "Pinned", False))
            res, err = self.attempt(lambda: self.fd.Delete(e.Id))
            if err is not None:
                self.notes.append(u"Template note '{0}': Revit does not allow deleting it ({1})".format(text, err))

    # -- 5. nested families -------------------------------------------------

    def flip(self, fi, side):
        """Families without a flip arrow cannot be flipped directly, but they can be mirrored."""
        facing = side == "facing"
        res = quiet(fi.flipFacing if facing else fi.flipHand, False)
        self.fd.Regenerate()
        if not res:
            n = L(fi.FacingOrientation if facing else fi.HandOrientation)
            o = L(fi.GetTransform().Origin)
            ids = List[DB.ElementId]()
            ids.Add(fi.Id)
            DB.ElementTransformUtils.MirrorElements(self.fd, ids, DB.Plane.CreateByNormalAndOrigin(P(n), P(o)), False)
            self.fd.Regenerate()
        if not (fi.FacingFlipped if facing else fi.HandFlipped):
            raise ValueError("it could not be flipped {0}".format("front to back" if facing else "left to right"))

    def turned_right(self, fi, d):
        t = fi.GetTransform()
        return max(dist(L(t.BasisX), d["x"]), dist(L(t.BasisY), d["y"]), dist(L(t.BasisZ), d["z"])) < 1e-6

    def place_tilted(self, d, s):
        """A nested family that does not stand upright. It is placed on a reference plane that faces the same way,
        then flipped and turned until all three directions match."""
        # The file has no name of the plane it was placed on, but it does have the distance to it
        far = [abs(p["value"]) for p in d["parameters"] if p["builtin"] == "INSTANCE_FREE_HOST_OFFSET_PARAM" and p["value"]]
        planes = sorted((abs(abs(dot(sub(q["bubble"], d["origin"]), d["z"])) - (far[0] if far else 0.0)), q["id"])
                        for q in self.data["planes"]
                        if q["id"] in self.new and abs(abs(dot(q["normal"], d["z"])) - 1.0) < 1e-6)
        if not planes:
            raise ValueError("it is tilted and no reference plane faces the same way")
        last = None
        for gap, pid in planes[:3]:
            for facing in (False, True):
                for hand in (False, True):
                    for under in (False, True):
                        st = DB.SubTransaction(self.fd)
                        st.Start()
                        try:
                            fi = self.make.NewFamilyInstance(self.new[pid].GetReference(), P(d["origin"]), P(d["x"]), s)
                            self.fd.Regenerate()
                            if under:
                                fi.IsWorkPlaneFlipped = not fi.IsWorkPlaneFlipped
                            if facing and not fi.flipFacing() or hand and not fi.flipHand():
                                raise ValueError("it cannot be flipped")
                            self.fd.Regenerate()
                            t = fi.GetTransform()
                            z = L(t.BasisZ)
                            a = math.atan2(dot(cross(L(t.BasisX), d["x"]), z), dot(L(t.BasisX), d["x"]))
                            if abs(math.sin(a / 2.0)) > 1e-9:
                                o = L(t.Origin)
                                DB.ElementTransformUtils.RotateElement(self.fd, fi.Id, DB.Line.CreateBound(P(o), P(add(o, z))), a)
                                self.fd.Regenerate()
                            if not self.turned_right(fi, d):
                                raise ValueError("its direction could not be matched")
                            st.Commit()
                            return fi
                        except Exception as ex:
                            st.RollBack()
                            last = ex
        raise last

    def build_instances(self):
        loaded = set()
        for n in self.data["nested"]:
            path = self.child_paths.get(n)
            if path is None:
                self.fail(u"Nested family {0}".format(n), "it was not rebuilt")
                continue
            res, err = self.attempt(lambda: self.fd.LoadFamily(path))
            if err is not None:
                self.fail(u"Nested family {0}".format(n), err)
            elif not any(f.Name == n for f in self.collect("Family")):
                self.fail(u"Nested family {0}".format(n), "Revit did not load it")
            else:
                loaded.add(n)

        def one(d):
            s = self.find_symbol(d["family"], d["type"])
            if s is None:
                raise ValueError(u"{0} : {1} is not loaded".format(d["family"], d["type"]))
            if not s.IsActive:
                s.Activate()
                self.fd.Regenerate()
            if abs(d["z"][2] - 1.0) > 1e-6:
                fi = self.place_tilted(d, s)
            else:
                fi = place_flat(d, s)
            finish(d, fi)

        def place_flat(d, s):
            fi = self.make.NewFamilyInstance(P(d["origin"]), s, StructuralType.NonStructural)
            self.fd.Regenerate()
            if bool(d["facing_flipped"]) != bool(fi.FacingFlipped):
                self.flip(fi, "facing")
            if bool(d["hand_flipped"]) != bool(fi.HandFlipped):
                self.flip(fi, "hand")
            t = fi.GetTransform()
            a = math.atan2(d["x"][1], d["x"][0]) - math.atan2(t.BasisX.Y, t.BasisX.X)
            if abs(math.sin(a / 2.0)) > 1e-9:
                o = L(t.Origin)
                axis = DB.Line.CreateBound(P(o), P(add(o, [0.0, 0.0, 1.0])))
                DB.ElementTransformUtils.RotateElement(self.fd, fi.Id, axis, a)
            return fi

        def finish(d, fi):
            self.restore(fi, [p for p in d["parameters"] if p["storage"] in ("Integer", "Double", "String")
                              and (p["builtin"] == "INVALID" or (p["builtin"] == "GEOM_VISIBILITY_PARAM" and p["value"]))],
                         self.linked(d["id"]))
            self.fd.Regenerate()
            off = sub(d["origin"], L(fi.GetTransform().Origin))
            if dist(off, [0.0, 0.0, 0.0]) > 1e-9:
                DB.ElementTransformUtils.MoveElement(self.fd, fi.Id, P(off))
            self.set_visibility(fi, d["visibility"], "Model")
            self.new[d["id"]] = fi
        self.each("Nested instance", self.data["instances"], one)
        self.set_values(dict((n, p["value"]) for n, p in self.fixed.items()
                             if isinstance(p["value"], dict) and p["value"]["kind"] == "symbol"), "current type")

    def build_links(self):
        items = []
        for p in self.data["family_parameters"]:
            for k in p.get("links") or []:
                if k["id"] in self.region_ids:
                    continue
                it = dict(k, name=u"{0} -> {1}".format(p["name"], k["parameter"]), source=p["name"])
                if k["id"] in self.outlines and k["id"] not in self.new:
                    items.extend(dict(it, id=i, builtin="IS_VISIBLE_PARAM") for i in self.outlines[k["id"]])
                else:
                    items.append(it)

        def one(k):
            if k.get("symbol"):
                e = self.find_symbol(k["symbol"]["family"], k["symbol"]["name"])
            else:
                e = self.new.get(k["id"])
            fp = self.params.get(k["source"])
            if e is None or fp is None:
                raise ValueError("the {0} it controls was not rebuilt".format(k["class"]))
            bip = builtin(DB.BuiltInParameter, k["builtin"])
            p = quiet(lambda: e.get_Parameter(bip)) if bip is not None else None
            p = p or quiet(lambda: e.LookupParameter(k["parameter"]))
            if p is None:
                raise ValueError("the new element has no such parameter")
            already = quiet(lambda: self.fm.GetAssociatedFamilyParameter(p))
            if already is not None and already.Definition.Name == k["source"]:
                return
            self.fm.AssociateElementParameterToFamilyParameter(p, fp)
        self.each("Parameter link", items, one)
        self.reseat()

    def reseat(self):
        """Linked sizes arrive after the nested families are placed, and a new size can shift them a little."""
        self.fd.Regenerate()
        for d in self.data["instances"]:
            fi = self.new.get(d["id"])
            off = sub(d["origin"], L(fi.GetTransform().Origin)) if fi is not None else [0.0, 0.0, 0.0]
            if dist(off, [0.0, 0.0, 0.0]) > 1e-9:
                res, err = self.attempt(lambda: DB.ElementTransformUtils.MoveElement(self.fd, fi.Id, P(off)))
                if err is not None:
                    self.fail(u"Position of {0} {1}".format(d["family"], d["id"]), err)

    # -- 6. references ------------------------------------------------------

    def faces_of(self, e):
        opt = DB.Options()
        opt.ComputeReferences = True
        opt.IncludeNonVisibleObjects = True
        out = []
        for g in quiet(lambda: list(e.get_Geometry(opt)), []):
            if is_a(g, "Solid"):
                out.extend(list(g.Faces))
        return out

    def edges_of(self, e):
        opt = DB.Options()
        opt.ComputeReferences = True
        opt.IncludeNonVisibleObjects = True
        return [ed for g in quiet(lambda: list(e.get_Geometry(opt)), []) if is_a(g, "Solid") for ed in g.Edges]

    def flat_face(self, e, origin, normal):
        """Faces of e lying in the given plane."""
        return [f for f in self.faces_of(e) if is_a(f, "PlanarFace")
                and abs(abs(dot(L(f.FaceNormal), normal)) - 1.0) < 1e-6
                and abs(dot(sub(L(f.Origin), origin), normal)) < TOL]

    def surface_of(self, r):
        """(point, direction) of the flat thing a lock points at, or None."""
        e = self.new.get(r.get("id"))
        if e is None:
            return None
        if r["kind"] == "plane":
            return L(e.BubbleEnd), L(e.Normal)
        if r["kind"] == "level":
            return [0.0, 0.0, e.Elevation], [0.0, 0.0, 1.0]
        if r["kind"] == "face" and "normal" in r:
            return r["origin"], r["normal"]
        return None

    def nested_faces(self, fi, other):
        """Faces of a nested family that lie on the other side of the lock."""
        at = self.surface_of(other) if other is not None else None
        if at is None:
            return []
        opt = DB.Options()
        opt.ComputeReferences = True
        opt.IncludeNonVisibleObjects = True
        out = []
        def look(geometry, t):
            for g in geometry:
                if is_a(g, "GeometryInstance"):
                    look(g.GetSymbolGeometry(), t.Multiply(g.Transform))
                elif is_a(g, "Solid"):
                    for f in g.Faces:
                        if is_a(f, "PlanarFace") and f.Reference is not None \
                                and abs(abs(dot(L(t.OfVector(f.FaceNormal)), at[1])) - 1.0) < 1e-6 \
                                and abs(dot(sub(L(t.OfPoint(f.Origin)), at[0]), at[1])) < TOL:
                            out.append((-f.Area, len(out), f.Reference))
        look(fi.get_Geometry(opt), DB.Transform.Identity)
        return [x[2] for x in sorted(out, key=lambda x: x[:2])]

    def references(self, r, other):
        """Every way to point at the stored target, best one first."""
        kind = r["kind"]
        e = self.new.get(r.get("id"))
        if e is None:
            raise ValueError(u"the {0} it holds was not rebuilt".format(r.get("class", "element")))
        if kind == "plane":
            return [e.GetReference()]
        if kind == "level":
            return [e.GetPlaneReference()]
        if kind == "curve":
            c = e.GeometryCurve
            if r.get("special"):
                return [DB.Reference.ParseFromStableRepresentation(self.fd, e.UniqueId + r["suffix"])]
            if r.get("point"):
                ends = sorted((0, 1), key=lambda i: dist(L(c.GetEndPoint(i)), r["point"]))
                return [c.GetEndPointReference(ends[0])]
            out = [c.Reference]
            form = self.curve_owner.get(r["id"])
            if form is not None and other is not None and other["kind"] == "plane":
                rp = self.new.get(other["id"])
                if rp is not None:
                    n, o = L(rp.Normal), L(rp.BubbleEnd)
                    if abs(dot(sub(L(c.GetEndPoint(0)), o), n)) < TOL and abs(dot(sub(L(c.GetEndPoint(1)), o), n)) < TOL:
                        out.extend(f.Reference for f in self.flat_face(form, o, n))
            return out
        if kind == "instance":
            out = []
            if r.get("ref_name"):
                x = quiet(lambda: e.GetReferenceByName(r["ref_name"]))
                if x is not None:
                    out.append(x)
            t = getattr(DB.FamilyInstanceReferenceType, r.get("ref_type") or "", None)
            if t is not None:
                out.extend(quiet(lambda: list(e.GetReferences(t)), []))
            if not out:
                out = self.nested_faces(e, other)
            if not out:
                raise ValueError("no matching plane or face inside the nested family")
            return out
        if kind == "face":
            if "normal" in r:
                out = [f.Reference for f in self.flat_face(e, r["origin"], r["normal"])]
            else:
                out = [f.Reference for f in self.faces_of(e) if is_a(f, "CylindricalFace")
                       and dist(cross(sub(L(f.Origin), r["origin"]), r["axis"]), [0.0, 0.0, 0.0]) < TOL
                       and (r["radius"] is None or abs(f.get_Radius(0).GetLength() - r["radius"]) < TOL)]
            if not out:
                raise ValueError("the matching face was not found on the new shape")
            return out
        # Files made before edges were saved only have the line on the other side of the lock
        target = r.get("curve") or ((other or {}).get("curve") if kind == "unknown" else None)
        if target is not None:
            edges = [g for g in self.edges_of(e) if g.Reference is not None]
            out = [g.Reference for g in edges if same_curve(target, g.AsCurve())]
            out += [g.Reference for g in edges if on_same_track(target, g.AsCurve()) and g.Reference not in out]
            if not out:
                raise ValueError("the matching edge was not found on the new shape")
            return out
        raise ValueError("its target type is not supported")

    def views_for(self, d, normals):
        """The original view first, then every view that sees the targets as lines."""
        name = (d.get("view") or {}).get("name")
        kind = (d.get("view") or {}).get("type") or ("FloorPlan" if name else "CeilingPlan")
        good = [v for v in self.views if all(abs(dot(L(v.ViewDirection), n)) < 1e-6 for n in normals)]
        rest = [v for v in self.views if v not in good]
        # The floor and the ceiling plan can have the same name
        good.sort(key=lambda v: (0 if v.Name == name else 1, 0 if str(quiet(lambda: v.ViewType)) == kind else 1))
        return good + rest

    def normals_of(self, d):
        out = []
        for r in d["refs"]:
            e = self.new.get(r.get("id"))
            if r["kind"] == "plane" and e is not None:
                out.append(L(e.Normal))
            elif r["kind"] == "level":
                out.append([0.0, 0.0, 1.0])
            elif r["kind"] == "face" and "normal" in r:
                out.append(r["normal"])
        return out

    # -- 7. locks and dimensions --------------------------------------------

    def on_region(self, d):
        return any(r.get("id") in self.region_ids for r in d["refs"])

    def plane_key(self, refs):
        return tuple(sorted(eid_int(r.ElementId) for r in refs))

    def lock_key(self, refs):
        return tuple(sorted(quiet(lambda: r.ConvertToStableRepresentation(self.fd), "?") for r in refs))

    def build_locks(self, outline=False):
        """Outlines of masking regions get their own stage, so they cannot take the other locks down."""
        lines = set(i for ids in self.outlines.values() for i in ids) | self.mask_lines
        # The corners of a mask that turns with a line are placed by planes, see drive_line
        by_plane = set(c["id"] for ds in self.turning.values() for d in ds for loop in d["sketch"]["loops"] for c in loop)
        locks = [d for d in self.data["locks"] if not self.on_region(d)
                 and not any(r.get("id") in by_plane for r in d["refs"])
                 and any(r.get("id") in lines for r in d["refs"]) == outline]
        lost = len([d for d in self.data["locks"] if self.on_region(d)])
        if lost and not outline:
            self.notes.append("{0} locks belong to masking regions that could not be made".format(lost))
        have = set()
        for dm in self.collect("Dimension"):
            have.add(self.lock_key(list(dm.References)))

        done = 0
        for d in locks:
            label = u"Lock {0} ({1})".format(d["id"], u" to ".join(r.get("class", "?") for r in d["refs"]))
            try:
                one = self.references(d["refs"][0], d["refs"][1])
                two = self.references(d["refs"][1], d["refs"][0])
            except Exception as ex:
                self.fail(label, ex)
                continue
            err = first = None
            ok = False
            for a in one:
                for b in two:
                    if self.lock_key([a, b]) in have:      # the template already has it
                        ok = True
                        break
                    for v in self.views_for(d, self.normals_of(d)):
                        res, err = self.attempt(lambda: self.make.NewAlignment(v, a, b))
                        if err is None:
                            ok = True
                            break
                        first = first or err        # the best view comes first, so its answer says the most
                    if ok:
                        break
                if ok:
                    break
            if ok:
                done += 1
            else:
                self.fail(label, first)
        if locks:
            self.tally.append(["Outline lock" if outline else "Lock", done, len(locks)])

    def arc_ray(self, r, center, axis):
        """Direction from the centre of an angle towards one of its sides."""
        e = self.new.get(r["id"])
        if r.get("point"):
            return unit(sub(r["point"], center))
        if r["kind"] == "curve":
            c = e.GeometryCurve
            a, b = L(c.GetEndPoint(0)), L(c.GetEndPoint(1))
            return unit(sub(a if dist(a, center) > dist(b, center) else b, center))
        return unit(cross(L(e.Normal), axis))

    def make_dimension(self, d, view, refs):
        shape = d["shape"] or "Linear"
        c = d["curve"]
        if shape.startswith("Linear"):
            if not c or c["class"] != "Line":
                raise ValueError("its line is not in the file")
            vd = L(view.ViewDirection)
            o = add(c["origin"], vd, -dot(sub(c["origin"], L(view.Origin)), vd))
            arr = DB.ReferenceArray()
            for r in refs:
                arr.Append(r)
            line = DB.Line.CreateBound(P(o), P(add(o, c["direction"], 10.0)))
            return self.make.NewLinearDimension(view, line, arr)
        if shape.startswith("Angular"):
            axis = unit(cross(c["x"], c["y"]))
            u = self.arc_ray(d["refs"][0], c["center"], axis)
            w = self.arc_ray(d["refs"][1], c["center"], axis)
            best = None
            for k in (1.0, -1.0):
                ww = [x * k for x in w]
                a = math.acos(max(-1.0, min(1.0, dot(u, ww))))
                if best is None or abs(a - d["value"]) < abs(best[0] - d["value"]):
                    best = (a, ww)
            mid = unit(add(u, best[1]))
            arc = DB.Arc.Create(P(add(c["center"], u, c["radius"])), P(add(c["center"], best[1], c["radius"])),
                                P(add(c["center"], mid, c["radius"])))
            return self.make.NewAngularDimension(view, arc, refs[0], refs[1])
        ref = d["refs"][0]
        at = P(ref["curve"]["mid"]) if ref.get("curve") else P(c["origin"])
        if shape.startswith("Radial"):
            return self.make.NewRadialDimension(view, refs[0], at)
        if shape.startswith("Diameter"):
            return self.make.NewDiameterDimension(view, refs[0], at)
        raise ValueError("{0} dimensions are not supported yet".format(shape))

    def twins(self, d):
        """The same dimension for every other line that ends where a measured line ends."""
        if d["label"] or not (d["shape"] or "").startswith("Linear"):
            return []
        held = [r for k in self.data["dimensions"] + self.data["locks"] for r in k["refs"] if r.get("point")]
        out = []
        for i, r in enumerate(d["refs"]):
            if r["kind"] != "curve" or not r.get("point"):
                continue
            for x in self.data["lines"]:
                c = x["curve"]
                if x["id"] == r["id"] or not c["bound"] or c["class"] != "Line":
                    continue
                at = [c[k] for k in ("start", "end") if dist(c[k], r["point"]) < TOL]
                if at and not any(h.get("id") == x["id"] and dist(h["point"], at[0]) < TOL for h in held):
                    refs = list(d["refs"])
                    refs[i] = dict(r, id=x["id"], curve=c, point=at[0])
                    out.append(dict(d, refs=refs, view=None))
        return out

    def turns_line(self, d):
        """An angle parameter between a plane and a straight line."""
        if not d["label"] or not (d["shape"] or "").startswith("Angular") or len(d["refs"]) != 2:
            return False
        kinds = sorted(r["kind"] for r in d["refs"])
        return kinds == ["curve", "plane"] and all(
            r["curve"]["class"] == "Line" and not r.get("point") for r in d["refs"] if r["kind"] == "curve")

    def helper(self, name, kind, instance, formula):
        """A parameter of our own that the original does not have."""
        old = getattr(DB, "ParameterType", None)
        if old is not None:
            fp = self.fm.AddParameter(name, DB.BuiltInParameterGroup.PG_CONSTRAINTS, getattr(old, kind), instance)
        else:
            fp = self.fm.AddParameter(name, DB.GroupTypeId.Constraints, getattr(DB.SpecTypeId, kind), instance)
        if formula:
            self.fm.SetFormula(fp, formula)
        return fp

    def drive_line(self, d):
        """An angle dimension made by script does not turn a line in Revit 2021: the line stays where it is and
        the family stops flexing. So the free end of the line is held by two planes that are placed with
        cosine and sine. They are measured from planes two lengths away, so no distance can become zero.
        Returns the ids of the dimensions this replaces."""
        line = [r for r in d["refs"] if r["kind"] == "curve"][0]
        flat = [r for r in d["refs"] if r["kind"] == "plane"][0]
        e, rp = self.new.get(line["id"]), self.new.get(flat["id"])
        if e is None or rp is None:
            raise ValueError("the line or the plane it measures was not rebuilt")
        c = e.GeometryCurve
        ends = [L(c.GetEndPoint(0)), L(c.GetEndPoint(1))]
        n = L(rp.Normal)
        i = min((0, 1), key=lambda k: abs(dot(sub(ends[k], L(rp.BubbleEnd)), n)))
        pivot, tip = ends[i], ends[1 - i]
        size = dist(pivot, tip)
        t = unit(sub(tip, pivot))
        if abs(dot(sub(pivot, L(rp.BubbleEnd)), n)) > TOL:
            raise ValueError("the line does not start on the plane it turns away from")
        u = unit(add(t, n, -dot(t, n)))                       # along the plane, towards the line
        if math.cos(d["value"]) * dot(t, u) < 0:
            u = [-x for x in u]
        w = n if dot(t, n) > 0 else [-x for x in n]           # away from the plane
        up = cross(u, w)
        cross_plane = None
        for x in self.collect("ReferencePlane"):
            if abs(abs(dot(L(x.Normal), u)) - 1.0) < 1e-6 and abs(dot(sub(L(x.BubbleEnd), pivot), u)) < TOL:
                cross_plane = x
                break
        if cross_plane is None:
            raise ValueError("no plane runs through the point the line turns around")
        view = self.views_for(d, [n, u])[0]
        label = d["label"]
        # The parameter that sets the length of the line
        used, long_name = [d["id"]], None
        for x in self.data["dimensions"]:
            if len(x["refs"]) == 2 and all(r.get("id") == line["id"] and r.get("point") for r in x["refs"]):
                used.append(x["id"])
                long_name = long_name or x["label"]
        inst = self.params[label].IsInstance or bool(long_name and self.params[long_name].IsInstance)
        if long_name is None:
            long_name = label + " Length"
            self.fm.Set(self.helper(long_name, "Length", inst, None), size)
        names = [label + x for x in (" Base", " Along", " Away")]
        ps = [self.helper(names[0], "Length", inst, "2 * {0}".format(long_name)),
              self.helper(names[1], "Length", inst, "2 * {0} + {0} * cos({1})".format(long_name, label)),
              self.helper(names[2], "Length", inst, "2 * {0} + {0} * sin({1})".format(long_name, label))]
        far = 3.0 * size

        def plane(at, along):
            a, b = add(at, along, far), add(at, along, -far)
            x = self.make.NewReferencePlane(P(a), P(b), P(up), view)
            x.get_Parameter(DB.BuiltInParameter.ELEM_REFERENCE_NAME).Set(12)       # not a reference
            return x

        def measure(a, b, at, along, fp):
            arr = DB.ReferenceArray()
            arr.Append(a.GetReference())
            arr.Append(b.GetReference())
            dm = self.make.NewLinearDimension(view, DB.Line.CreateBound(P(add(at, along, -far)), P(add(at, along, far))), arr)
            dm.FamilyLabel = fp
            self.to_hide.append(dm.Id)

        bases, tips = [], []
        for along, away, start, fp in ((u, w, cross_plane, ps[1]), (w, u, rp, ps[2])):
            base = plane(add(pivot, along, -2.0 * size), away)
            end = plane(add(pivot, along, dot(sub(tip, pivot), along)), away)
            self.fd.Regenerate()
            measure(start, base, add(pivot, away, -2.6 * size), along, ps[0])
            measure(base, end, add(pivot, away, -2.8 * size), along, fp)
            self.make.NewAlignment(view, end.GetReference(), e.GeometryCurve.GetEndPointReference(1 - i)).IsLocked = True
            bases.append(base)
            tips.append(end)
        v = d["value"]
        side = add([-math.sin(v) * x for x in u], w, math.cos(v))        # square to the line
        spots = [(0.0, 0.0, [cross_plane, rp]), (size, 0.0, tips)]       # along, across, planes through that point
        for mask in self.turning.get(line["id"], []):
            edges = [c["id"] for loop in mask["sketch"]["loops"] for c in loop]
            for loop in mask["sketch"]["loops"]:
                for q, c in enumerate(loop):
                    n = loop[(q + 1) % len(loop)]
                    rel = sub(c["end"], pivot)
                    al, ac = dot(rel, t), dot(rel, side)
                    held = [x[2] for x in spots if abs(x[0] - al) < TOL and abs(x[1] - ac) < TOL]
                    if not held:
                        if min(abs(al), abs(al - size)) > TOL:
                            raise ValueError("a corner of its mask is not at an end of the line it turns with")
                        thick = [x for x in self.data["dimensions"] if x["label"] and x["value"] is not None
                                 and abs(x["value"] - abs(ac)) < TOL and all(r.get("id") in edges for r in x["refs"])]
                        if not thick:
                            raise ValueError("no parameter gives the thickness of its mask")
                        used.append(thick[0]["id"])
                        long_part = "" if abs(al) < TOL else " + {0} * {{0}}({1})".format(long_name, label)
                        sign = "+" if ac > 0 else "-"
                        k = len(spots) - 1
                        pair = []
                        for m, (along, away, name, f, g, sg) in enumerate((
                                (u, w, "Along", "cos", "sin", "-" if ac > 0 else "+"),
                                (w, u, "Away", "sin", "cos", sign))):
                            fp = self.helper("{0} Corner {1} {2}".format(label, k, name), "Length", inst,
                                             "2 * {0}{1} {2} {3} * {4}({5})".format(
                                                 long_name, long_part.format(f), sg, thick[0]["label"], g, label))
                            x = plane(add(pivot, along, dot(rel, along)), away)
                            self.fd.Regenerate()
                            measure(bases[m], x, add(pivot, away, -(2.8 + 0.1 * k) * size), along, fp)
                            pair.append(x)
                        spots.append((al, ac, pair))
                        held = [pair]
                    for a in (c, n):
                        g = self.new[a["id"]].GeometryCurve
                        end = min((0, 1), key=lambda z: dist(L(g.GetEndPoint(z)), c["end"]))
                        for x in held[0]:
                            self.make.NewAlignment(view, x.GetReference(), g.GetEndPointReference(end)).IsLocked = True
        self.notes.append(u"{0} turns line {1} with hidden planes and helper parameters called {0} Base, Along, Away and Corner, "
                          u"because an angle dimension made by script cannot turn a line here".format(label, line["id"]))
        return used

    def tie_corners(self):
        """Revit ties free line ends to the nearest plane by itself. When two planes share one place it can pick
        the wrong one, which then fights the real lock of the next line. Such corners get tied to the right plane."""
        held = {}                   # sketch line id -> planes it is locked to
        for k in self.data["locks"]:
            a = [r for r in k["refs"] if r["kind"] == "plane"]
            b = [r for r in k["refs"] if r["kind"] == "curve" and not r.get("point")]
            if len(a) == 1 and len(b) == 1 and a[0]["id"] in self.new:
                held.setdefault(b[0]["id"], []).append(self.new[a[0]["id"]])
        rings = []
        for f in self.data["forms"]:
            for key in ("sketch", "bottom_sketch", "top_sketch", "path_sketch", "profile_sketch"):
                rings += [[c["id"] for c in loop if c["id"] in self.new] for loop in (f.get(key) or {}).get("loops", [])]
        weak = {}                   # (line, end) -> planes chosen by Revit
        for dm in self.collect("Dimension"):
            if eid_int(dm.Category.Id) != int(DB.BuiltInCategory.OST_WeakDims):
                continue
            refs = list(dm.References)
            if len(refs) != 2:
                continue
            for a, b in ((refs[0], refs[1]), (refs[1], refs[0])):
                m = re.search(r"LINEAR/([01])$", a.ConvertToStableRepresentation(self.fd))
                x = self.fd.GetElement(b.ElementId)
                if m and is_a(x, "ReferencePlane"):
                    weak.setdefault((eid_int(a.ElementId), int(m.group(1))), []).append(x)
        done = 0
        for ring in rings:
            for i in ring:
                e = self.new[i]
                for end in (0, 1):
                    for bad in weak.get((eid_int(e.Id), end), []):
                        at = L(e.GeometryCurve.GetEndPoint(end))
                        good = None
                        for j in ring:
                            g = self.new[j].GeometryCurve
                            if j == i or not g.IsBound or not any(dist(L(g.GetEndPoint(q)), at) < TOL for q in (0, 1)):
                                continue
                            same = [q for q in held.get(j, []) if abs(abs(dot(L(q.Normal), L(bad.Normal))) - 1.0) < 1e-6]
                            if any(eid_int(q.Id) == eid_int(bad.Id) for q in same):
                                good = None
                                break
                            good = same[0] if same else good
                        if good is None:
                            continue
                        n = L(good.Normal)
                        for v in self.views_for({"view": None}, [n]):
                            res, err = self.attempt(lambda: setattr(self.make.NewAlignment(
                                v, good.GetReference(), e.GeometryCurve.GetEndPointReference(end)), "IsLocked", True))
                            if err is None:
                                done += 1
                                break
        if done:
            self.notes.append("{0} sketch corners were tied to the plane of the line next to them. Revit had picked another "
                              "plane in the same place".format(done))

    def on_skeleton(self, d):
        return all(r["kind"] in ("plane", "level") for r in d["refs"])

    def is_zero(self, d):
        return (d["value"] is not None and abs(d["value"]) < 1e-6 and len(d["refs"]) == 2
                and (d["shape"] or "Linear").startswith("Linear"))

    def plane_spots(self):
        """Where every plane is now, measured along its normal."""
        return dict((d["id"], dot(L(self.new[d["id"]].BubbleEnd), L(self.new[d["id"]].Normal)))
                    for d in self.data["planes"] if d["id"] in self.new)

    def put_back(self, spots):
        """After a plane was pulled away for a moment: every plane and every size must be what it was. Revit is
        free to move the plane on the other side instead, or to change a size that is not locked."""
        plain = dict((n, p["value"]) for n, p in self.fixed.items()
                     if isinstance(p["value"], float) and n in self.params)
        off = []
        for turn in range(4):
            wrote = self.set_values(plain, "size after a zero dimension")
            self.fd.Regenerate()
            now = self.plane_spots()
            off = [(i, spots[i] - now[i]) for i in spots if i in now and abs(spots[i] - now[i]) > TOL]
            if not off and not wrote:
                return
            together = {}               # planes that shifted the same way go back in one move
            for i, d in off:
                way = tuple(round(c * d, 7) for c in L(self.new[i].Normal))
                together.setdefault(way, []).append((i, d))
            for group in together.values():
                ids = List[DB.ElementId]()
                for i, d in group:
                    ids.Add(self.new[i].Id)
                i, d = group[0]
                step = P([c * d for c in L(self.new[i].Normal)])
                self.attempt(lambda: DB.ElementTransformUtils.MoveElements(self.fd, ids, step))
        if off:
            raise ValueError("its plane did not return to zero")

    def side_of(self, param, plane_id, normal):
        """Which way the plane goes when the parameter grows, read from the original's shapes."""
        for st in (self.data.get("flex") or {}).get("steps", []):
            if st.get("param") != param:
                continue
            for f in self.data["forms"]:
                m = self.shift(st, "form {0}".format(f["id"]), normal)
                if abs(m) > 1e-6:
                    return 1.0 if m > 0 else -1.0
        return 1.0

    def build_dimensions(self, skeleton):
        """Dimensions between planes come before the shapes, the others after them."""
        # Template dimensions Revit would not delete are used again when they fit
        # (Revit writes a reference to the same plane in two ways, so they are compared by plane.)
        kept = {}
        for x in self.collect("Dimension"):
            if skeleton and eid_int(x.Category.Id) == int(DB.BuiltInCategory.OST_Dimensions):
                kept.setdefault(self.plane_key(list(x.References)), []).append(x)
        done = set()                # lengths that the planes of a turning line already give
        def one(d):
            if d["id"] in done:
                return
            build(d)
            if not skeleton:
                for twin in self.twins(d):
                    # Lines drawn by hand stay joined at their ends. Lines made by script do not
                    self.attempt(lambda: build(twin))

        def build(d):
            if not skeleton and self.turns_line(d):
                done.update(self.drive_line(d))
                return
            refs = [self.references(r, None)[0] for r in d["refs"]]
            if self.is_zero(d) and not d["label"]:
                # A locked zero distance is the same thing as a locked alignment
                err = None
                for v in self.views_for(d, self.normals_of(d)):
                    res, err = self.attempt(lambda: self.make.NewAlignment(v, refs[0], refs[1]))
                    if err is None:
                        return
                raise ValueError(str(err))
            moved = None
            fits = kept.get(self.plane_key(refs)) if skeleton and d["view"] else None
            dm, err = fits.pop() if fits else None, None
            if dm is not None and d["curve"] and quiet(lambda: dm.Curve.Origin) is not None:
                n = d["curve"]["direction"]
                gap = sub(d["curve"]["origin"], L(dm.Curve.Origin))
                self.attempt(lambda: DB.ElementTransformUtils.MoveElement(self.fd, dm.Id, P(add(gap, n, -dot(gap, n)))))
            if self.is_zero(d):
                # Revit needs a real distance to draw a dimension, and a label with the value 0 would
                # take over that distance. So pull one plane away, give the parameter the same distance,
                # label it, then set the parameter back.
                planes = [r["id"] for r in d["refs"] if r["kind"] == "plane"]
                planes.sort(key=lambda i: 1 if self.new[i].Pinned or self.new[i].Name.startswith("Center") else 0)
                if not planes or d["label"] not in self.fixed:
                    raise ValueError("it measures zero and cannot be recreated")
                moved = self.new[planes[0]]
                spots = self.plane_spots()
                n = L(moved.Normal)
                gap = 0.1 * self.side_of(d["label"], planes[0], n)
                DB.ElementTransformUtils.MoveElement(self.fd, moved.Id, P([c * gap for c in n]))
                self.fm.Set(self.params[d["label"]], 0.1)
                self.fd.Regenerate()
                refs = [self.references(r, None)[0] for r in d["refs"]]
            if dm is None:
                for v in self.views_for(d, self.normals_of(d)):
                    dm, err = self.attempt(lambda: self.make_dimension(d, v, refs))
                    if err is None:
                        break
            if dm is None:
                raise ValueError(str(err))
            if not d["view"]:
                self.to_hide.append(dm.Id)
            if d["equal"]:
                dm.AreSegmentsEqual = True
            if d["label"]:
                if d["label"] not in self.params:
                    raise ValueError(u"its parameter {0} was not rebuilt".format(d["label"]))
                dm.FamilyLabel = self.params[d["label"]]
            elif d.get("segments_locked"):
                for s, k in zip(dm.Segments, d["segments_locked"]):
                    if k:
                        s.IsLocked = True
            elif d["locked"]:
                dm.IsLocked = True
            if moved is not None:
                self.fd.Regenerate()
                self.fm.Set(self.params[d["label"]], self.fixed[d["label"]]["value"])
                self.fd.Regenerate()
                self.put_back(spots)
        items = []
        for d in self.data["dimensions"]:
            if self.on_skeleton(d) != skeleton:
                continue
            if self.on_region(d):
                self.notes.append("Dimension {0} belongs to a masking region".format(d["id"]))
            elif self.is_zero(d) and not d["label"] and not d["locked"]:
                self.notes.append("Dimension {0} measures zero and controls nothing".format(d["id"]))
            else:
                items.append(d)
        # Sizes of zero come first: making one pulls a plane away, and then nothing else hangs on that plane yet
        items.sort(key=lambda d: 0 if self.turns_line(d) or (skeleton and self.is_zero(d) and d["label"]) else 1)
        self.each("Plane dimension" if skeleton else "Dimension", items, one)

    # -- 8. controls and types ----------------------------------------------

    def build_controls(self):
        if self.collect("Control"):
            return                      # the template brings its own
        plans = [v for v in self.views if is_a(v, "ViewPlan")]
        def one(d):
            self.make.NewControl(getattr(DB.ControlShape, d["shape"]), plans[0], P(d["origin"]))
        self.each("Flip arrow", self.data["controls"], one)

    def build_types(self):
        fm = self.fm
        def one(t):
            self.use_type(t["name"])
            # A size that is not locked can give way when the next one is written, so look again
            if self.set_values(t["values"], u"type {0}".format(t["name"])):
                self.set_values(t["values"], u"type {0}".format(t["name"]))
        self.each("Type", self.data["types"], one)
        keep = set([self.base_type] + [t["name"] for t in self.data["types"]])
        for n in [ft.Name for ft in fm.Types]:
            if n not in keep:
                self.use_type(n)
                self.attempt(lambda: fm.DeleteCurrentType())
        self.use_type(self.base_type)

    # -- 9. check -----------------------------------------------------------

    def measure_one(self, e):
        opt = DB.Options()
        opt.IncludeNonVisibleObjects = True
        return measure_solids([g for g in quiet(lambda: list(e.get_Geometry(opt)), [])
                               if is_a(g, "Solid") and g.Edges.Size > 0])

    def measure(self):
        """The same measurement Family Export made."""
        out = {}
        for i in [d["id"] for d in self.data["lines"]] + [i for ids in self.outlines.values() for i in ids] + sorted(self.mask_lines):
            m = line_ends(self.new[i]) if i in self.new else None
            if m is not None:
                out["line {0}".format(i)] = m
        opt = DB.Options()
        opt.IncludeNonVisibleObjects = True
        for d in self.data["forms"]:
            e = self.new.get(d["id"])
            if e is None:
                continue
            m = self.measure_one(e)
            if m is not None:
                out["form {0}".format(d["id"])] = m
        for d in self.data["planes"]:
            e = self.new.get(d["id"])
            if e is not None:
                out["plane {0}".format(d["id"])] = [abs(dot(L(e.Normal), L(e.BubbleEnd)))]
        for d in self.data["instances"]:
            e = self.new.get(d["id"])
            if e is not None:
                out["instance {0}".format(d["id"])] = L(e.GetTransform().Origin)
        return out

    def compare(self, expected, gone):
        """Returns a list of differences between the new family and the original."""
        now = self.measure()
        bad = []
        for k in sorted(expected):
            if k in gone or (k.startswith("line") and int(k.split()[1]) in self.merged):
                continue
            if k not in now:
                there = self.new.get(int(k.split()[1])) is not None
                bad.append(u"{0} {1}".format(k, "loses its solid" if there else "is missing"))
                continue
            want, got = expected[k], now[k]
            allowed = FLEX_TOL
            if k.startswith("line"):
                # A line may run the other way round
                ways = [[got[0], got[1], got[2]], [got[1], got[0], got[2]]]
                worst = min(max(dist(p, q) for p, q in zip(want, x)) for x in ways)
                if worst > 0.0017:
                    bad.append(u"{0} is off by up to {1:.2f} mm".format(k, worst * 304.8))
                continue
            if k.startswith("form"):
                if abs(want[0] - got[0]) > max(2e-6, abs(want[0]) * 0.001):
                    bad.append(u"{0} has a different volume".format(k))
                if len(want) > 7:
                    if abs(want[1] - got[1]) > max(1e-5, want[1] * 0.003):
                        bad.append(u"{0} has a surface area of {1:.4f} instead of {2:.4f} square feet".format(k, got[1], want[1]))
                    # Half a millimetre. Older files hold Revit's own centre, which is less exact on round shapes
                    allowed = 0.0017 if self.data["flex"].get("exact") else 0.017
                    if self.data["flex"].get("exact"):
                        want, got = [same_place(want, got)], [0.0]
                    else:
                        want, got = want[2:5], got[2:5]
                else:
                    want, got = want[1:], got[5:]
            worst = max(abs(a - b) for a, b in zip(want, got))
            if worst > allowed:
                bad.append(u"{0} is off by up to {1:.2f} mm".format(k, worst * 304.8))
        return bad + self.open_corners()

    def lock_parameters(self):
        """A dimension parameter that is not locked gives way when something else moves, such as a thicker wall."""
        for name in sorted(set(d["label"] for d in self.data["dimensions"] if d["label"] and d["locked"])):
            fp = self.params.get(name)
            if fp is None or fp.IsDeterminedByFormula or fp.IsReporting or quiet(lambda: self.fm.IsParameterLocked(fp), True):
                continue
            res, err = self.attempt(lambda: self.fm.SetParameterLocked(fp, True))
            if err is not None:
                self.notes.append(u"Parameter {0} could not be locked, so it may change when the wall does ({1})".format(name, err))

    def step_change(self, s):
        """(title, function that makes the change) of one flex step."""
        if "type" in s:
            return u"Type {0}".format(s["type"]), lambda: self.use_type(s["type"])
        if "wall" in s:
            walls = self.collect("Wall")
            return u"Wall {0:.0f} mm thick".format(s["wall"] * 304.8), lambda: self.fit_wall(walls[0], s["wall"])
        return u"{0} = {1:.4f}".format(s["param"], float(s["value"])), \
            lambda: self.fm.Set(self.params[s["param"]], s["value"])

    def trial(self, s, look):
        """Makes one change for real, looks, and undoes it. Returns (why Revit refused it, what look returned)."""
        alive = dict(self.new)
        g = DB.TransactionGroup(self.fd, "Check")
        g.Start()
        try:
            why = self.try_commit("Check", self.step_change(s)[1], True)
            return why, look() if why is None else None
        finally:
            g.RollBack()
            self.new = alive        # everything is back after the undo

    def flex_steps(self):
        return [s for s in ((self.data.get("flex") or {}).get("steps") or []) if "failed" not in s]

    def line_points(self):
        """Current ends of every rebuilt line, also those inside sketches."""
        out = {}
        for i in self.point_lines:
            m = line_ends(self.new[i]) if i in self.new else None
            if m is not None:
                out[i] = m
        return out

    def expected_moves(self, s):
        """How far both ends of each line moved in the original: {line id: [move of end 1, move of end 2]}.
        Lines inside a sketch are not in the file, but when the shape only moved, they moved with it."""
        base, res = self.data["flex"]["base"], s["result"]
        out = {}
        for d in self.data["lines"] + [c for r in self.data["regions"] for k in (r["sketch"] or {}).get("loops", []) for c in k]:
            k = "line {0}".format(d["id"])
            if k in base and d["id"] not in self.merged and k not in s["gone"]:
                now = res.get(k, base[k])
                out[d["id"]] = [(base[k][e], sub(now[e], base[k][e])) for e in (0, 1)]
                if -d["id"] in self.new:
                    out[-d["id"]] = out[d["id"]]
        for f in self.data["forms"]:
            k = "form {0}".format(f["id"])
            a, b = base.get(k), res.get(k, base.get(k))
            if a is None or b is None or len(a) < 11 or k in s["gone"] or abs(a[0] - b[0]) > max(2e-6, a[0] * 0.001):
                continue
            u, w = sub(b[5:8], a[5:8]), sub(b[8:11], a[8:11])
            if dist(u, w) > 1e-4:
                continue
            for key in ("sketch", "bottom_sketch", "top_sketch", "path_sketch", "profile_sketch"):
                for loop in (f.get(key) or {}).get("loops", []):
                    for c in loop:
                        if c.get("bound") and c["id"] in self.new:
                            out[c["id"]] = [(c["start"], u), (c["end"], u)]
        return out

    def sample(self):
        """Which flex steps to try while looking for loose parts. A family with hundreds of sizes would take hours,
        so then every type and an even spread of the sizes. The check at the end does more."""
        steps = self.flex_steps()
        types = [k for k, s in enumerate(steps) if "type" in s]
        rest = [k for k, s in enumerate(steps) if "type" not in s]
        room = max(10, MOST_STEPS - len(types))
        if len(steps) <= MOST_STEPS:
            return set(range(len(steps)))
        return set(types[:MOST_STEPS]) | set(rest[(i * len(rest)) // room] for i in range(room))

    def stragglers(self, only=None):
        """Line ends that stay behind in the flex steps. Returns ({(line id, end, direction): distance},
        steps that go wrong, steps that Revit refuses)."""
        steps = self.flex_steps()
        base = self.line_points()
        late, wrong, broken = {}, [], []
        if only is None:
            only = self.sample()
        for k, s in enumerate(steps):
            if only is not None and k not in only:
                continue
            why, now = self.trial(s, self.line_points)
            if why is not None:
                broken.append(k)
                continue
            before = len(late)
            for i in self.wanted[k]:
                if i not in base or i not in now:
                    continue
                for e in (0, 1):
                    off = sub(self.wanted_move(k, i, base[i][e]), sub(now[i][e], base[i][e]))
                    for n in (0, 1, 2):
                        if abs(off[n]) > 0.0017:
                            late[(i, e, n)] = max(abs(off[n]), late.get((i, e, n), 0.0))
            if len(late) > before:
                wrong.append(k)
        return late, wrong, broken

    def wanted_move(self, k, i, at):
        ends = self.wanted[k][i]
        return min(ends, key=lambda q: dist(q[0], at))[1]

    def settle(self):
        """Ends of lines that nothing holds stay behind when the family changes. Revit holds them with automatic
        dimensions, but it does not always pick the same ones as in the original. Here such an end gets a locked
        dimension to a plane that moved together with it in every flex step of the original. One at a time, because
        one lock often puts its neighbours right as well, and too many of them fight each other."""
        steps = self.flex_steps()
        if not steps:
            return
        self.wanted = [self.expected_moves(s) for s in steps]
        self.point_lines = set(i for w in self.wanted for i in w)
        late, wrong, broken = self.stragglers()
        if not late:
            return
        tied, tried = 0, set()
        stop = datetime.datetime.now() + datetime.timedelta(seconds=SETTLE_SECONDS)
        rings = {}                      # line -> all lines of its sketch
        for d in self.data["forms"]:
            for key in ("sketch", "bottom_sketch", "top_sketch", "path_sketch", "profile_sketch"):
                ids = [c["id"] for loop in (d.get(key) or {}).get("loops", []) for c in loop]
                rings.update((i, ids) for i in ids)
        for d in self.data["regions"]:
            ids = [c["id"] for loop in (d["sketch"] or {}).get("loops", []) for c in loop]
            rings.update((i, ids) for i in ids)
            rings.update((-i, [-j for j in ids]) for i in ids)
        # Whole outlines: first the automatic dimensions that hold them to the wrong plane are replaced, then the
        # loose corners that are left get their own locks
        for change in (self.retie, self.pin_corners):
            for ring in sorted(set(tuple(rings.get(q[0], [q[0]])) for q in late)):
                mine = [q for q in late if q[0] in ring]
                if not mine or datetime.datetime.now() > stop:
                    continue
                g = DB.TransactionGroup(self.fd, "Settle")
                g.Start()
                hide, made = list(self.to_hide), []
                good = self.try_commit("Settle", lambda: made.append(change(ring, steps, mine))) is None and bool(made and made[0])
                if good:
                    now, w2, b2 = self.stragglers(wrong)        # quick look first, then all steps
                    good = len(b2) == 0 and sum(now.values()) < sum(late.values()) - 1e-6
                if good:
                    every = self.stragglers()
                    good = len(every[2]) <= len(broken) and sum(every[0].values()) < sum(late.values()) - 1e-6
                if good:
                    g.Assimilate()
                    late, wrong, broken = every
                    tied += made[0]
                else:
                    g.RollBack()
                    self.to_hide = hide
        while late and datetime.datetime.now() < stop:
            pick = None
            for key in sorted(late, key=lambda q: (-round(late[q], 4), q)):
                i, e, axis = key
                n = [1.0 if q == axis else 0.0 for q in (0, 1, 2)]
                at = L(self.new[i].GeometryCurve.GetEndPoint(e))
                moves = [self.wanted_move(k, i, at) if i in w else None for k, w in enumerate(self.wanted)]
                for p in self.partners(moves, n, steps, at):
                    if key + (p,) not in tried:
                        pick = key + (p,)
                        break
                if pick:
                    break
            if pick is None:
                break
            tried.add(pick)
            g = DB.TransactionGroup(self.fd, "Settle")
            g.Start()
            hide = list(self.to_hide)
            good = False
            def swap():
                for dm in self.loose_ties([i], e):
                    self.fd.Delete(dm)
                self.hold(self.new[i].GeometryCurve.GetEndPointReference(e), at, p, n)
            if self.try_commit("Settle", swap) is None:
                now, w2, b2 = self.stragglers(wrong)
                good = not b2 and sum(now.values()) < sum(late.values()) - 1e-6
                if good:
                    every = self.stragglers()       # the steps that were right must stay right
                    good = len(every[2]) <= len(broken) and sum(every[0].values()) < sum(late.values()) - 1e-6
            if good:
                g.Assimilate()
                late, wrong, broken = every
                tied += 1
            else:
                g.RollBack()
                self.to_hide = hide
        if tied:                # what is still wrong shows up in the check
            self.notes.append("{0} locks were added to line ends that did not follow when the family changed".format(tied))

    def loose_instances(self, only=None, seen=None):
        """Nested families that do not move like the original: ({(id, axis): distance}, wrong steps, refused steps).
        A big family can have hundreds of steps, so a look ends when the time is up; seen gets the steps it did."""
        stop = datetime.datetime.now() + datetime.timedelta(seconds=LOOK_SECONDS)
        steps, base = self.flex_steps(), self.data["flex"]["base"]
        mine = [d["id"] for d in self.data["instances"] if d["id"] in self.new]
        def look():
            return dict((i, L(self.new[i].GetTransform().Origin)) for i in mine if i in self.new)
        start = look()
        late, wrong, broken = {}, [], []
        for k, s in enumerate(steps):
            if only is not None and k not in only:
                continue
            if seen is not None:
                if datetime.datetime.now() > stop:
                    break
                seen.add(k)
            why, now = self.trial(s, look)
            if why is not None:
                broken.append(k)
                continue
            hit = False
            for i in mine:
                name = "instance {0}".format(i)
                if name not in base or i not in now or name in s["gone"]:
                    continue
                want = sub(s["result"].get(name, base[name]), base[name])
                off = sub(want, sub(now[i], start[i]))
                for axis in (0, 1, 2):
                    if abs(off[axis]) > 0.0017:
                        late[(i, axis)] = max(abs(off[axis]), late.get((i, axis), 0.0))
                        hit = True
            if hit:
                wrong.append(k)
        return late, wrong, broken

    def settle_instances(self):
        """In the original some nested families sit on a plane or face, which the file does not say. They have to move
        with it. Such a family is locked to a plane that moved together with it in every flex step."""
        if not self.data["instances"] or not self.flex_steps():
            return
        tied = 0
        seen = set()
        late, wrong, broken = self.loose_instances(None, seen)
        waiting = [sorted(late)] if late else []
        stop = datetime.datetime.now() + datetime.timedelta(seconds=3 * SETTLE_SECONDS)
        while waiting and datetime.datetime.now() < stop:
            group = [k for k in waiting.pop(0) if k in late]
            if not group:
                continue
            g = DB.TransactionGroup(self.fd, "Settle")
            g.Start()
            hide, done, alive = list(self.to_hide), [], dict(self.new)
            def tie():                          # all in one go: every commit takes seconds in a big family
                for i, axis in group:
                    if datetime.datetime.now() > stop:
                        break
                    if quiet(lambda: self.ride(i, axis) or True, False):
                        done.append(i)
            made = len(done) if self.try_commit("Settle", tie) is None else 0
            good = False
            if made:
                now, w2, b2 = self.loose_instances(set(wrong) | set(broken))
                good = len(b2) <= len(broken) and sum(now.values()) < sum(late.values()) - 1e-6
                if good:
                    every = self.loose_instances(seen)
                    good = len(every[2]) <= len(broken) and sum(every[0].values()) < sum(late.values()) - 1e-6
            if good:
                g.Assimilate()
                late, wrong, broken = every
                tied += made
            else:
                g.RollBack()
                self.to_hide, self.new = hide, alive
                if done and len(group) > 1:         # one of them spoils it for the others
                    half = len(group) // 2
                    waiting += [group[:half], group[half:]]
        if tied:
            self.notes.append("{0} locks were added to nested families that did not follow when the family changed".format(tied))

    def ride(self, i, axis):
        """Locks a nested family to the plane it moves with, in one direction."""
        steps, base = self.flex_steps(), self.data["flex"]["base"]
        name = "instance {0}".format(i)
        n = [1.0 if q == axis else 0.0 for q in (0, 1, 2)]
        fi = self.new[i]
        t = fi.GetTransform()
        at = L(t.Origin)
        moves = [None if name in s["gone"] else sub(s["result"].get(name, base[name]), base[name]) for s in steps]
        kinds = None
        for way, names in ((t.BasisX, ("CenterLeftRight", "Left", "Right")), (t.BasisY, ("CenterFrontBack", "Front", "Back")),
                           (t.BasisZ, ("CenterElevation", "Bottom", "Top"))):
            if abs(abs(dot(L(way), n)) - 1.0) < 1e-6:
                kinds = names
        if kinds is None:
            raise ValueError("it stands at an angle")
        refs = [r for k in kinds for r in quiet(lambda: list(fi.GetReferences(getattr(DB.FamilyInstanceReferenceType, k))), [])]
        last = None
        for pid in self.partners(moves, n, steps, at):
            b = self.new[pid].GetReference()
            for a in refs:
                for v in self.views_for({"view": None}, [n])[:2]:
                    res, last = self.attempt(lambda: setattr(self.make.NewAlignment(v, b, a), "IsLocked", True))
                    if last is None:
                        return
                    def measure():
                        vd = L(v.ViewDirection)
                        o = add(at, vd, -dot(sub(at, L(v.Origin)), vd))
                        arr = DB.ReferenceArray()
                        arr.Append(a)
                        arr.Append(b)
                        dm = self.make.NewLinearDimension(v, DB.Line.CreateBound(P(o), P(add(o, n, 1.0))), arr)
                        dm.IsLocked = True
                        self.to_hide.append(dm.Id)
                    res, last = self.attempt(measure)
                    if last is None:
                        return
        raise ValueError(str(last) if last else "no plane moves the same way")

    def partners(self, moves, n, steps, at, most=3):
        """Planes across direction n that moved exactly like the point, nearest first."""
        base = self.data["flex"]["base"]
        out = []
        for d in self.data["planes"]:
            k = "plane {0}".format(d["id"])
            side = dot(d["normal"], n)
            if abs(abs(side) - 1.0) > 1e-6 or k not in base or d["id"] not in self.new:
                continue
            level = dot(d["bubble"], n)
            ok = True
            for s, m in zip(steps, moves):
                if m is None:
                    continue
                go = (s["result"].get(k, base[k])[0] - base[k][0]) * (1.0 if level >= 0 else -1.0)
                if abs(go - dot(m, n)) > 0.0005:
                    ok = False
                    break
            if ok:
                out.append((abs(level - dot(at, n)), d["id"]))
        return [i for gap, i in sorted(out)][:most]

    def loose_ties(self, ids, end=None):
        """Ids of Revit's automatic dimensions that hold these lines, or one end of them."""
        mine = set(eid_int(self.new[i].Id) for i in ids if i in self.new)
        out = []
        for dm in self.collect("Dimension"):
            if eid_int(dm.Category.Id) != int(DB.BuiltInCategory.OST_WeakDims):
                continue
            for r in dm.References:
                if eid_int(r.ElementId) in mine and (end is None or r.ConvertToStableRepresentation(self.fd).endswith(
                        "LINEAR/{0}".format(end))):
                    out.append(dm.Id)
                    break
        return out

    def pin_corners(self, ring, steps, late):
        """Locks every loose corner of an outline in each direction in which it goes wrong."""
        spots = {}
        for i, e, axis in late:
            at = L(self.new[i].GeometryCurve.GetEndPoint(e))
            spots.setdefault(tuple(round(x, 4) for x in at), []).append((i, e, axis))
        for keys in spots.values():
            for i, e, axis in keys:
                for dm in self.loose_ties([i], e):
                    self.fd.Delete(dm)
        made = 0
        for keys in spots.values():
            i, e = min(keys)[:2]
            for axis in sorted(set(k[2] for k in keys)):
                n = [1.0 if q == axis else 0.0 for q in (0, 1, 2)]
                c = self.new[i].GeometryCurve
                at = L(c.GetEndPoint(e))
                moves = [self.wanted_move(k, i, at) if i in w else None for k, w in enumerate(self.wanted)]
                right = self.partners(moves, n, steps, at)
                if right:
                    self.hold(c.GetEndPointReference(e), at, right[0], n)
                    made += 1
        return made

    def retie(self, ring, steps, late):
        """Replaces the automatic dimensions between an outline and planes that move differently."""
        old = dict((eid_int(self.new[i].Id), i) for i in ring if i in self.new)
        planes = dict((eid_int(self.new[d["id"]].Id), d["id"]) for d in self.data["planes"] if d["id"] in self.new)
        made = 0
        for dm_id in self.loose_ties(ring):
            dm = self.fd.GetElement(dm_id)
            refs = list(dm.References) if dm is not None else []
            if len(refs) != 2 or not isinstance(dm.Curve, DB.Line):
                continue
            for a, b in ((refs[0], refs[1]), (refs[1], refs[0])):
                i, x = old.get(eid_int(a.ElementId)), self.fd.GetElement(b.ElementId)
                if i is None or not is_a(x, "ReferencePlane", "Wall"):
                    continue
                text = a.ConvertToStableRepresentation(self.fd)
                c = self.new[i].GeometryCurve
                if text.endswith("LINEAR/0") or text.endswith("LINEAR/1"):
                    at = L(c.GetEndPoint(int(text[-1])))
                elif text.endswith(":1:LINEAR") and is_a(c, "Arc"):
                    at = L(c.Center)
                else:
                    continue
                n = [abs(q) for q in L(dm.Curve.Direction)] if is_a(x, "Wall") else [abs(q) for q in L(x.Normal)]
                if max(n) < 0.999999:
                    continue
                n = [float(round(q)) for q in n]
                moves = [self.wanted_move(k, i, at) if i in w else None for k, w in enumerate(self.wanted)]
                right = self.partners(moves, n, steps, at)
                if not right or planes.get(eid_int(x.Id)) in self.partners(moves, n, steps, at, 1000) or \
                        (is_a(x, "ReferencePlane") and eid_int(x.Id) not in planes):
                    continue
                self.fd.Delete(dm_id)
                self.hold(a, at, right[0], n)
                made += 1
                break
        return made

    def hold(self, a, at, plane, n):
        """Locks one point of a line to a plane, at the distance it has now."""
        rp = self.new[plane]
        b = rp.GetReference()
        gap = dot(sub(L(rp.BubbleEnd), at), n)
        last = None
        for v in self.views_for({"view": None}, [n]):
            st = DB.SubTransaction(self.fd)
            st.Start()
            try:
                if abs(gap) < TOL:
                    self.make.NewAlignment(v, b, a).IsLocked = True
                else:
                    vd = L(v.ViewDirection)
                    o = add(at, vd, -dot(sub(at, L(v.Origin)), vd))
                    arr = DB.ReferenceArray()
                    arr.Append(a)
                    arr.Append(b)
                    dm = self.make.NewLinearDimension(v, DB.Line.CreateBound(P(o), P(add(o, n, gap))), arr)
                    dm.IsLocked = True
                    self.to_hide.append(dm.Id)
                self.fd.Regenerate()
                st.Commit()
                return
            except Exception as ex:
                st.RollBack()
                last = ex
        raise last or ValueError("no view shows it")

    def check(self):
        """Repeats every flex step of the original as a real change, because some conflicts only show when
        Revit accepts the change. Every step is undone again."""
        fx = self.data.get("flex")
        if not fx:
            self.fail("Check", "the file has no flex record, so the result was not compared")
            return
        self.flex.append([u"As built", self.compare(fx["base"], [])])
        stop = datetime.datetime.now() + datetime.timedelta(seconds=CHECK_SECONDS)
        skipped = 0
        for s in sorted(fx["steps"], key=lambda x: 0 if "type" in x else 1):
            if "failed" in s:
                continue            # the original could not do it either
            if datetime.datetime.now() > stop:
                skipped += 1
                continue
            title = self.step_change(s)[0]
            def look():
                want = dict(fx["base"])
                want.update(s["result"])
                return self.compare(want, s["gone"])
            try:
                why, bad = self.trial(s, look)
                if why is not None:
                    bad = [u"Revit refuses this change: {0}".format(why)]
            except Exception as ex:
                bad = [u"stopped: {0}".format(ex)]
            self.flex.append([title, bad])
        if skipped:
            self.notes.append("{0} size changes were not checked, because the check stops after {1} minutes".format(
                skipped, CHECK_SECONDS // 60))
        self.check_wall(fx)

    def check_wall(self, fx):
        """A project's walls are rarely as thick as the one in the family. Files made before this was recorded
        only get a simple test: Revit accepts it and every shape is still there."""
        wall = self.data.get("wall")
        if not wall or not self.collect("Wall") or any("wall" in s for s in fx["steps"]):
            return
        s = {"wall": wall["width"] + 0.3}
        base = self.measure()
        def look():
            now = self.measure()
            return [u"{0} loses its solid".format(k) for k in sorted(base) if k.startswith("form") and k not in now]
        why, bad = self.trial(s, look)
        self.flex.append([self.step_change(s)[0] + " (not in the file, export again for the full test)",
                          [u"Revit refuses this change: {0}".format(why)] if why is not None else bad])

    # -- all ----------------------------------------------------------------

    def run(self):
        self.find_views()
        if not self.step("Family setup", self.setup):
            return False
        self.step("Clean template", self.clean_template)
        if not self.step("Parameters", self.build_parameters):
            return False
        self.step("Subcategories", self.build_subcategories)
        if not self.step("Reference planes", self.build_planes):
            return False
        self.step("Plane dimensions", lambda: self.build_dimensions(True))
        self.step("Opening", self.build_opening)
        self.build_shapes()
        self.step("Joins", self.build_joins)
        self.step("Lines", self.build_lines)
        self.build_regions()
        self.step("Nested families", self.build_instances)
        self.step("Parameter links", self.build_links)
        self.step("Locks", self.build_locks)
        self.step("Outline locks", lambda: self.build_locks(True))
        self.step("Sketch corners", self.tie_corners)
        self.step("Dimensions", lambda: self.build_dimensions(False))
        self.step("Flip arrows", self.build_controls)
        self.step("Text notes", self.build_texts)
        self.step("Types", self.build_types)
        self.step("Parameter locks", self.lock_parameters)
        try:
            self.settle_instances()
        except Exception as ex:
            self.fail("Loose nested families", ex)
        try:
            self.settle()
        except Exception as ex:
            self.fail("Loose line ends", ex)
        # Late, because it also changes which planes Revit ties loose lines to
        self.step("Insertion point", self.set_origin)
        self.step("Tidy up", self.tidy)
        self.check()
        self.step("Current type", lambda: self.use_type(self.base_type))
        return True


# ---------------------------------------------------------------------------
# Templates and the whole tree
# ---------------------------------------------------------------------------

def template_names(data):
    host = data.get("hosting") or 0
    cat = data["category"]["builtin"]
    if host == 1 and cat == "OST_Doors":
        base = ["Door"]
    elif host == 1 and cat == "OST_Windows":
        base = ["Window"]
    elif host in HOST_WORDS:
        base = ["Generic Model " + HOST_WORDS[host]]
    else:
        base = ["Generic Model"]
    return ["Metric {0}.rft".format(b).lower() for b in base] + ["{0}.rft".format(b).lower() for b in base]


TEMPLATES = {}              # kind of family -> template, so it is looked up once per run


def find_template(data):
    key = tuple(template_names(data))
    if key not in TEMPLATES:
        path = look_for_template(data)
        if path is None:
            return None
        TEMPLATES[key] = path
    return TEMPLATES[key]


def look_for_template(data):
    wanted = template_names(data)
    found = {}
    root = quiet(lambda: app.FamilyTemplatePath) or ""
    if os.path.isdir(root):
        for folder, subs, files in os.walk(root):
            for f in files:
                if f.lower() in wanted:
                    found.setdefault(f.lower(), os.path.join(folder, f))
    for w in wanted:
        if w in found:
            return found[w]
    dlg = OpenFileDialog()
    dlg.Title = u"Choose a family template for {0} (usually {1})".format(data["name"], wanted[0])
    dlg.Filter = "Family templates (*.rft)|*.rft"
    if os.path.isdir(root):
        dlg.InitialDirectory = root
    return dlg.FileName if dlg.ShowDialog() == DialogResult.OK else None


def safe_filename(text):
    return re.sub(r'[\\/:*?"<>|]+', "_", text or "Family").strip() or "Family"


def rebuild(name, families, folder, built, results):
    """Nested families first, then the family itself. Returns the new path or None."""
    if name in built:
        return built[name]
    built[name] = None
    data = families.get(name)
    if data is None:
        results.append({"name": name, "error": "it is not in the file"})
        return None
    paths = {}
    for child in data["nested"]:
        p = rebuild(child, families, folder, built, results)
        if p:
            paths[child] = p
    res = {"name": name, "template": None, "error": None, "builder": None, "path": None,
           "not_captured": data["not_captured"]}
    results.append(res)
    template = find_template(data)
    if template is None:
        res["error"] = "no family template was chosen"
        return None
    res["template"] = template
    fd = app.NewFamilyDocument(template)
    try:
        b = Builder(data, fd, paths)
        res["builder"] = b
        if not b.run():
            res["error"] = "a basic stage failed, so the family was not saved"
            return None
        path = os.path.join(folder, safe_filename(name) + ".rfa")
        opts = DB.SaveAsOptions()
        opts.OverwriteExistingFile = True
        fd.SaveAs(path, opts)
        res["path"] = path
        built[name] = path
        return path
    except Exception as ex:
        res["error"] = str(ex)
        return None
    finally:
        fd.Close(False)


def report_text(results, source, meta):
    out = [u"FAMILY REBUILD", u"From: {0} (Revit {1})".format(source, meta.get("revit")),
           u"Rebuilt in: Revit {0} ({1})".format(app.VersionNumber, app.VersionBuild),
           datetime.datetime.now().strftime("%Y-%m-%d %H:%M")]
    for r in results:
        out += [u"", u"=" * 78, r["name"], u"=" * 78]
        if r["error"]:
            out.append(u"NOT FINISHED: {0}".format(r["error"]))
        b = r.get("builder")
        if b is None:
            continue
        out += [u"Template: {0}".format(r["template"]), u"Saved to: {0}".format(r["path"]), u"",
                u"{0:<30}{1:>8}{2:>8}".format("ITEM", "BUILT", "OF")]
        for label, done, total in b.tally:
            out.append(u"{0:<30}{1:>8}{2:>8}{3}".format(label, done, total, "" if done == total else "   !"))
        good = len([f for f in b.flex if not f[1]])
        out += [u"", u"CHECK AGAINST THE ORIGINAL: {0} of {1} steps match".format(good, len(b.flex))]
        for title, bad in b.flex:
            out.append(u"    {0} {1}".format("OK " if not bad else "BAD", title))
            for m in bad[:8]:
                out.append(u"          {0}".format(m))
        if b.notes:
            out += [u"", u"WORTH KNOWING"]
            out += [u"    {0}".format(p) for p in b.notes]
        if b.messages:
            out += [u"", u"MESSAGES FROM REVIT"]
            out += [u"    {0}".format(p) for p in b.messages]
        if b.problems:
            out += [u"", u"PROBLEMS"]
            out += [u"    {0}".format(p) for p in b.problems]
        if r["not_captured"]:
            out += [u"", u"NEVER EXPORTED"]
            out += [u"    {0}".format(p) for p in r["not_captured"]]
    return u"\r\n".join(out)


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Family Rebuild" Width="480" SizeToContent="Height"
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
                <Path x:Name="mark" Data="M0,3.5 L3.5,7 L10,0" Stroke="#161616" StrokeThickness="2"
                      Visibility="Collapsed" VerticalAlignment="Center" HorizontalAlignment="Center"/>
              </Border>
              <ContentPresenter Margin="9,0,0,0" VerticalAlignment="Center"/>
            </StackPanel>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="box" Property="Background" Value="#F1C21B"/>
                <Setter TargetName="box" Property="BorderBrush" Value="#F1C21B"/>
                <Setter TargetName="mark" Property="Visibility" Value="Visible"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter Property="Opacity" Value="0.4"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style TargetType="ComboBoxItem">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ComboBoxItem">
            <Border x:Name="b" Background="Transparent" Padding="8,6">
              <ContentPresenter/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsHighlighted" Value="True">
                <Setter TargetName="b" Property="Background" Value="#525252"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style TargetType="ComboBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ComboBox">
            <Grid>
              <ToggleButton Focusable="False" ClickMode="Press"
                            IsChecked="{Binding IsDropDownOpen, Mode=TwoWay, RelativeSource={RelativeSource TemplatedParent}}">
                <ToggleButton.Template>
                  <ControlTemplate TargetType="ToggleButton">
                    <Border Background="#393939" BorderBrush="#525252" BorderThickness="1" CornerRadius="4">
                      <Path Data="M0,0 L4,4 L8,0" Stroke="#A8A8A8" StrokeThickness="1.5" Margin="0,0,10,0"
                            HorizontalAlignment="Right" VerticalAlignment="Center"/>
                    </Border>
                  </ControlTemplate>
                </ToggleButton.Template>
              </ToggleButton>
              <ContentPresenter Content="{TemplateBinding SelectionBoxItem}" Margin="8,6,28,6"
                                VerticalAlignment="Center" IsHitTestVisible="False"/>
              <Popup Placement="Bottom" AllowsTransparency="True"
                     IsOpen="{Binding IsDropDownOpen, RelativeSource={RelativeSource TemplatedParent}}">
                <Border Background="#393939" BorderBrush="#525252" BorderThickness="1" MaxHeight="220"
                        MinWidth="{Binding ActualWidth, RelativeSource={RelativeSource TemplatedParent}}">
                  <ScrollViewer VerticalScrollBarVisibility="Auto"><ItemsPresenter/></ScrollViewer>
                </Border>
              </Popup>
            </Grid>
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
  </Window.Resources>
  <StackPanel Margin="18">
    <TextBlock Text="Family Rebuild" FontSize="18" FontWeight="SemiBold"/>
    <TextBlock Text="Rebuild families exported from a newer Revit version."
               Foreground="#A8A8A8" Margin="0,2,0,14" TextWrapping="Wrap"/>
    <Border Style="{StaticResource Card}">
      <StackPanel>
        <Grid Margin="0,0,0,8">
          <TextBlock Text="FAMILIES TO REBUILD" Style="{StaticResource Head}" Margin="0" VerticalAlignment="Center"/>
          <Button x:Name="btnFile" Style="{StaticResource Btn}" Content="Add .fam files" Padding="12,5"
                  HorizontalAlignment="Right"/>
        </Grid>
        <Grid Margin="0,0,0,6">
          <TextBox x:Name="tbSearch"/>
          <TextBlock x:Name="txtHint" Text="Search families" Foreground="#8D8D8D" Margin="10,0,0,0"
                     VerticalAlignment="Center" IsHitTestVisible="False"/>
        </Grid>
        <Border Background="#393939" BorderBrush="#525252" BorderThickness="1" CornerRadius="4">
          <ScrollViewer x:Name="scroll" Height="190" VerticalScrollBarVisibility="Auto" Padding="10,8,4,8">
            <StackPanel x:Name="list"/>
          </ScrollViewer>
        </Border>
        <Grid Margin="0,8,0,0">
          <TextBlock x:Name="txtCount" Foreground="#A8A8A8" VerticalAlignment="Center"/>
          <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
            <Button x:Name="btnAll" Style="{StaticResource Btn}" Content="Check all" Padding="10,4"
                    ToolTip="Checks everything the list shows now"/>
            <Button x:Name="btnNone" Style="{StaticResource Btn}" Content="Clear list" Padding="10,4" Margin="6,0,0,0"/>
          </StackPanel>
        </Grid>
        <TextBlock Text="Families nested inside them are rebuilt too."
                   Foreground="#A8A8A8" FontSize="11" Margin="0,8,0,0" TextWrapping="Wrap"/>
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
        <TextBlock Text="Files with the same name in this folder are replaced."
                   Foreground="#A8A8A8" FontSize="11" Margin="0,8,0,0" TextWrapping="Wrap"/>
      </StackPanel>
    </Border>
    <Border Style="{StaticResource Card}">
      <StackPanel>
        <TextBlock Text="WHEN IT IS DONE" Style="{StaticResource Head}"/>
        <CheckBox x:Name="cbLoad" Content="Load into project"/>
        <ComboBox x:Name="cmbProject" Margin="27,8,0,0"/>
        <CheckBox x:Name="cbReport" Content="Save a text report for each family" Margin="0,10,0,0"/>
      </StackPanel>
    </Border>
    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,4,0,0">
      <Button x:Name="btnCancel" Style="{StaticResource Btn}" Content="Cancel" Margin="0,0,8,0"/>
      <Button x:Name="btnRun" Style="{StaticResource Primary}" Content="Rebuild" IsEnabled="False"/>
    </StackPanel>
  </StackPanel>
</Window>
"""


def read_file(path):
    """Returns (data, error message)."""
    try:
        with io.open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as ex:
        return None, u"The file could not be read: {0}".format(ex)
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return None, "This is not a Family Export file."
    if data.get("version", 0) > FORMAT_VERSION:
        return None, "This file was made by a newer version of Family Export. Update Family Rebuild first."
    return data, None


def option(name, value=None, default=True):
    """Reads a setting of this button, or saves it when a value is given."""
    cfg = script.get_config()
    if value is None:
        return bool(cfg.get_option(name, default))
    cfg.set_option(name, value)
    script.save_config()


class LoadOptions(DB.IFamilyLoadOptions):
    """How to treat a family the project already has. Shared nested families in the project stay as they are."""
    def __init__(self, with_values):
        self.with_values = with_values

    def OnFamilyFound(self, in_use, overwrite):
        overwrite.Value = self.with_values
        return True

    def OnSharedFamilyFound(self, family, in_use, source, overwrite):
        source.Value = DB.FamilySource.Project
        overwrite.Value = False
        return True


def open_projects():
    """Projects the family can go into, the active one first."""
    ui = uiapp.ActiveUIDocument
    active = ui.Document if ui is not None else None
    out = [d for d in app.Documents if not d.IsFamilyDocument and not d.IsLinked and not d.IsReadOnly]
    return sorted(out, key=lambda d: (0 if active is not None and d.Equals(active) else 1, d.Title.lower()))


def ask_replace(project, names):
    """What to do with families the project already has. Returns (names to leave alone, take over type values),
    or None to go back."""
    have = set(x.Name for x in DB.FilteredElementCollector(project).OfClass(DB.Family))
    both = [n for n in names if n in have]
    if not both:
        return set(), False
    one = len(both) == 1
    td = TaskDialog(TOOL)
    td.MainInstruction = u"{0} already has {1}".format(
        project.Title, u"a family called {0}".format(both[0]) if one else "{0} of these families".format(len(both)))
    listed = u"" if one else u"\n".join(both[:10]) + (u"\nand {0} more".format(len(both) - 10) if len(both) > 10 else u"") + u"\n\n"
    td.MainContent = listed + u"Replacing also changes every one already placed in the project."
    td.AddCommandLink(TaskDialogCommandLinkId.CommandLink1, "Replace it" if one else "Replace them",
                      "Types in the project keep their own values")
    td.AddCommandLink(TaskDialogCommandLinkId.CommandLink2,
                      "Replace it and its type values" if one else "Replace them and their type values")
    td.AddCommandLink(TaskDialogCommandLinkId.CommandLink3, "Leave it as it is" if one else "Leave them as they are",
                      "Still rebuilt and saved in the folder, but not loaded")
    td.CommonButtons = TaskDialogCommonButtons.Cancel
    return {TaskDialogResult.CommandLink1: (set(), False), TaskDialogResult.CommandLink2: (set(), True),
            TaskDialogResult.CommandLink3: (set(both), False)}.get(td.Show())


def load_into(project, path, with_values):
    """Returns one line for the summary."""
    t = DB.Transaction(project, "Load rebuilt family")
    t.Start()
    try:
        fam = clr.Reference[DB.Family]()
        changed = project.LoadFamily(path, LoadOptions(with_values), fam)
        status = t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        return u"Not loaded into {0}: {1}".format(project.Title, ex)
    if status != DB.TransactionStatus.Committed:
        return u"Not loaded into {0}: Revit refused it".format(project.Title)
    if not changed:
        return u"{0} already had this exact version, so nothing was loaded".format(project.Title)
    return u"Loaded into {0}".format(project.Title)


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


def read_head(path):
    """Name and origin of an exported file, without reading all of it: they are at its end.
    Returns ({"root", "meta"}, error message)."""
    try:
        with io.open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 4096))
            text = fh.read().decode("utf-8", "ignore")
        i = text.rfind('\n "format"')
        if i >= 0:
            d = json.loads("{" + text[i:])
            if d.get("format") == FORMAT and d.get("version", 0) <= FORMAT_VERSION and d.get("root") and d.get("meta"):
                return d, None
    except Exception:
        pass                        # read all of it, which also tells what is wrong
    return read_file(path)


def show_window():
    """Returns None, or a dictionary with the files to rebuild and what to do with them."""
    win = XamlReader.Parse(XAML)
    f = win.FindName
    state = {"result": None}
    grey = BrushConverter().ConvertFromString("#A8A8A8")
    base = os.path.join(Environment.GetFolderPath(Environment.SpecialFolder.Desktop), FOLDER)
    setting = "folder_{0}".format(app.VersionNumber)
    default = os.path.join(base, "Rebuilt R{0}".format(app.VersionNumber))
    tb_folder, tb_search = f("tbFolder"), f("tbSearch")
    cb_load, cb_report, cmb = f("cbLoad"), f("cbReport"), f("cmbProject")
    tb_folder.Text = text_option(setting, default)
    rows = []
    projects = open_projects()
    for d in projects:
        cmb.Items.Add(d.Title)
    cb_report.IsChecked = option("save_report")
    if projects:
        cmb.SelectedIndex = 0
        cb_load.IsChecked = option("load_family", default=False)
    else:
        cb_load.IsEnabled = False
        cb_load.Content = "Load into project (no project is open)"

    def on_load(sender=None, args=None):
        cmb.Visibility = Visibility.Visible if cb_load.IsChecked and projects else Visibility.Collapsed

    def refresh(sender=None, args=None):
        n = len([r for r in rows if r["box"].IsChecked])
        f("txtCount").Text = u"{0} of {1} checked".format(n, len(rows)) if rows else "No files added yet"
        f("btnRun").IsEnabled = n > 0

    def show_rows(sender=None, args=None):
        key = (tb_search.Text or "").strip().lower()
        f("txtHint").Visibility = Visibility.Collapsed if tb_search.Text else Visibility.Visible
        for r in rows:
            r["shown"] = key in r["name"].lower()
            r["panel"].Visibility = Visibility.Visible if r["shown"] else Visibility.Collapsed

    def add_row(path, head):
        r = {"path": path, "name": head["root"], "made": head["meta"].get("created") or "", "shown": True,
             "box": CheckBox(), "panel": StackPanel()}
        r["box"].Content = r["name"]
        r["box"].IsChecked = True
        r["box"].Click += RoutedEventHandler(refresh)
        note = TextBlock()
        note.Text = u"Revit {0}, exported {1}".format(head["meta"].get("revit"), r["made"][:16].replace("T", " "))
        note.ToolTip = path
        note.Foreground = grey
        note.FontSize = 11
        note.Margin = Thickness(27, 0, 0, 0)
        r["panel"].Margin = Thickness(0, 0, 0, 8)
        r["panel"].Children.Add(r["box"])
        r["panel"].Children.Add(note)
        # Two exports of the same family: only the newest stays checked
        same = [q for q in rows if q["name"].lower() == r["name"].lower()] + [r]
        newest = max(same, key=lambda q: q["made"])
        for q in same:
            q["box"].IsChecked = q is newest
        rows.append(r)
        f("list").Children.Add(r["panel"])

    def on_file(sender, args):
        dlg = OpenFileDialog()
        dlg.Multiselect = True
        dlg.Title = "Add families exported by Family Export"
        dlg.Filter = "Exported family (*.fam;*.bdfam)|*.fam;*.bdfam"
        last = text_option("last_files", base)
        if os.path.isdir(last):
            dlg.InitialDirectory = last
        if dlg.ShowDialog() != DialogResult.OK:
            return
        add_files(list(dlg.FileNames))

    def add_files(paths):
        bad = []
        for path in paths:
            if any(r["path"].lower() == path.lower() for r in rows):
                continue
            head, err = read_head(path)
            if err:
                bad.append(u"{0}: {1}".format(os.path.basename(path), err))
            else:
                add_row(path, head)
        if paths:
            text_option("last_files", base, os.path.dirname(paths[0]))
        refresh()
        show_rows()
        if bad:
            TaskDialog.Show(TOOL, u"These files were not added:\n\n{0}".format(u"\n".join(bad[:15])))

    def on_all(sender, args):
        for r in rows:
            if r["shown"]:
                r["box"].IsChecked = True
        refresh()

    def on_clear(sender, args):
        del rows[:]
        f("list").Children.Clear()
        refresh()

    def on_folder(sender, args):
        got = ask_folder(tb_folder.Text)
        if got:
            tb_folder.Text = got

    def on_run(sender, args):
        chosen = [r for r in rows if r["box"].IsChecked]
        names = [r["name"].lower() for r in chosen]
        twice = sorted(set(r["name"] for r in chosen if names.count(r["name"].lower()) > 1))
        if twice:
            TaskDialog.Show(TOOL, u"These are checked more than once and would replace each other. Leave one of each "
                                  u"checked:\n\n{0}".format(u"\n".join(twice[:15])))
            return
        folder = (tb_folder.Text or "").strip()
        if not ready_folder(folder):
            return
        project, answer = None, (set(), False)
        if cb_load.IsChecked and projects:
            project = projects[cmb.SelectedIndex]
            answer = ask_replace(project, [r["name"] for r in chosen])
            if answer is None:
                return
        text_option(setting, default, folder)
        option("save_report", bool(cb_report.IsChecked))
        if projects:
            option("load_family", bool(cb_load.IsChecked))
        state["result"] = {"files": [(r["name"], r["path"]) for r in chosen], "folder": folder,
                           "report": bool(cb_report.IsChecked), "project": project,
                           "leave": answer[0], "values": answer[1]}
        win.Close()

    f("btnFile").Click += RoutedEventHandler(on_file)
    f("btnAll").Click += RoutedEventHandler(on_all)
    f("btnNone").Click += RoutedEventHandler(on_clear)
    f("btnFolder").Click += RoutedEventHandler(on_folder)
    f("btnCancel").Click += RoutedEventHandler(lambda s, a: win.Close())
    f("btnRun").Click += RoutedEventHandler(on_run)
    cb_load.Click += RoutedEventHandler(on_load)
    tb_search.TextChanged += TextChangedEventHandler(show_rows)
    on_load()
    refresh()

    frame = DispatcherFrame()

    def on_closed(sender, args):
        frame.Continue = False

    win.Closed += EventHandler(on_closed)
    win.Show()
    Dispatcher.PushFrame(frame)
    return state["result"]


def rebuild_file(name, source, choice):
    """Rebuilds the main family of one file. Returns what the summary needs."""
    out = {"name": name, "path": None, "log": None, "rows": [], "wrong": [], "loaded": None}
    data, err = read_file(source)
    if err:
        out["rows"].append(u"{0}: not rebuilt. {1}".format(name, err))
        return out
    folder, results = choice["folder"], []
    out["path"] = rebuild(name, data["families"], folder, {}, results)

    if choice["report"]:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out["log"] = os.path.join(folder, u"{0}_report_{1}.txt".format(safe_filename(name), stamp))
        text = report_text(results, os.path.basename(source), data["meta"])
        if not isinstance(text, unicode):
            text = text.decode("utf-8")
        with io.open(out["log"], "w", encoding="utf-8") as fh:
            fh.write(text)

    built = total = good = steps = 0
    for r in results:
        b = r.get("builder")
        if b is None or r["error"]:
            out["rows"].append(u"{0}: not finished. {1}".format(r["name"], r["error"] or ""))
            continue
        built += sum(t[1] for t in b.tally)
        total += sum(t[2] for t in b.tally)
        good += len([x for x in b.flex if not x[1]])
        steps += len(b.flex)
        out["wrong"] += [u"{0}: {1}".format(r["name"], x) for x in b.problems]
        out["wrong"] += [u"{0}, {1}: {2}".format(r["name"], x[0], x[1][0]) for x in b.flex if x[1]]
    if out["path"]:
        out["rows"].append(u"{0}: {1} of {2} items built, {3} of {4} flex steps match the original".format(
            name, built, total, good, steps))
        if choice["project"] is not None and name not in choice["leave"]:
            out["loaded"] = load_into(choice["project"], out["path"], choice["values"])
    return out


def show_summary(done, left, choice):
    made = [d for d in done if d["path"]]
    single = len(done) == 1 and not left
    td = TaskDialog(TOOL)
    if single:
        td.MainInstruction = u"Rebuilt {0}".format(done[0]["name"]) if made else u"{0} was not rebuilt".format(done[0]["name"])
    else:
        td.MainInstruction = u"Rebuilt {0} of {1} families".format(len(made), len(done) + len(left))
    rows = [x for d in done if not d["path"] for x in d["rows"]] + [x for d in made for x in d["rows"]]
    text = rows[:12]
    if len(rows) > 12:
        text.append("The rest is under Show details")
    if left:
        text.append(u"Cancelled before: {0}".format(u", ".join(left[:10]) + (u" and more" if len(left) > 10 else "")))
    if choice["project"] is not None:
        good = u"Loaded into {0}".format(choice["project"].Title)
        tried = [d for d in made if d["loaded"]]
        text.append(u"")
        if single and tried:
            text.append(tried[0]["loaded"])
        else:
            text.append(u"{0}: {1} of {2}".format(good, len([d for d in tried if d["loaded"] == good]), len(made)))
            text += [u"{0}: {1}".format(d["name"], d["loaded"]) for d in tried if d["loaded"] != good][:6]
            kept = [d["name"] for d in made if d["name"] in choice["leave"]]
            if kept:
                text.append(u"Left as they are in the project: {0}".format(u", ".join(kept[:10])))
    td.MainContent = u"\n".join(text + [u"", u"Folder:", choice["folder"]])
    more = (rows[12:] + [u""] if len(rows) > 12 else []) + [x for d in done for x in d["wrong"]]
    if more:
        td.ExpandedContent = u"\n".join(more[:60])
    if single and done[0]["log"]:
        td.AddCommandLink(TaskDialogCommandLinkId.CommandLink1, "Open the report")
    if single and made:
        td.AddCommandLink(TaskDialogCommandLinkId.CommandLink2, "Open the new family")
    else:
        td.AddCommandLink(TaskDialogCommandLinkId.CommandLink3, "Open the folder")
    td.CommonButtons = TaskDialogCommonButtons.Close
    answer = td.Show()
    if answer == TaskDialogResult.CommandLink1:
        Process.Start("notepad.exe", u'"{0}"'.format(done[0]["log"]))
    elif answer == TaskDialogResult.CommandLink2:
        uiapp.OpenAndActivateDocument(done[0]["path"])
    elif answer == TaskDialogResult.CommandLink3:
        Process.Start("explorer.exe", u'"{0}"'.format(choice["folder"]))


def main():
    choice = show_window()
    if not choice:
        return
    done = []

    def work(item):
        name, source = item
        try:
            done.append(rebuild_file(name, source, choice))
        except Exception as ex:             # one family may not stop the others
            done.append({"name": name, "path": None, "log": None, "wrong": [], "loaded": None,
                         "rows": [u"{0}: not rebuilt. {1}".format(name, ex)]})

    try:
        left = with_progress(choice["files"], "Rebuilding families", work)
    finally:
        close_mask()
        quiet(restore_ribbon)               # it may never cost the user the result
    show_summary(done, [n for n, p in left], choice)


main()
