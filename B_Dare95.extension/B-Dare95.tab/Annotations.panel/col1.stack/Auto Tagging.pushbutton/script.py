# -*- coding: utf-8 -*-
__doc__ = """Tags elements by category in the active view, in chosen views, or in every view on chosen sheets. Each tag looks for a clear spot, away from everything already drawn in the view, including linked models, dimensions and other annotations. Door tags stay in the door centre and room tags stay inside their room unless the room has no space for them. Elements that already have a tag are skipped.

How to:
-> Choose the scope: the active view or sheet, a list of views, or a list of sheets
-> Check the categories to tag and pick a tag type for each
-> Set the placement and tag options, and add rules if only some elements should be tagged
-> Click Tag

Author: Mohamed Bedair"""

import re
import math
import clr
import System
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Drawing")

from System import EventHandler
from System.Windows.Threading import Dispatcher, DispatcherFrame
from System.Drawing import Bitmap, Graphics, Rectangle, Pen, GraphicsUnit
from System.Drawing import Color as DrawColor
from System.Drawing.Drawing2D import InterpolationMode
from System.Drawing.Imaging import ImageLockMode, PixelFormat, ImageAttributes, ColorMatrix
from System.Runtime.InteropServices import Marshal
from System.IO import Path, Directory, File

from System.Windows import Thickness, Visibility, RoutedEventHandler, VerticalAlignment, HorizontalAlignment
from System.Windows.Controls import (CheckBox, ComboBox, StackPanel, Orientation, Button, TextBox,
                                     TextChangedEventHandler)
from System.Windows.Markup import XamlReader

# Optional: used only to parent the dialog to the Revit window.
# On .NET 8 builds (Revit 2025+) Process is in a separate assembly, so never hard-fail on it.
try:
    from System.Windows.Interop import WindowInteropHelper
except Exception:
    WindowInteropHelper = None
try:
    clr.AddReference("System.Diagnostics.Process")
except Exception:
    pass
try:
    from System.Diagnostics import Process
except Exception:
    Process = None

from Autodesk.Revit.DB import (
    FilteredElementCollector, BuiltInCategory, Category, CategoryType, Element,
    FamilySymbol, View, ViewSheet, ViewPlan, ViewType, Transaction, StorageType,
    IndependentTag, TagOrientation, LeaderEndCondition, Reference, XYZ, UV, TextNote,
    LinkElementId, RevitLinkInstance, PlanViewPlane, LocationPoint, LocationCurve,
    BuiltInParameter, Options, Arc, GeometryInstance, UnitUtils, ElementId, BoundingBoxXYZ,
    TransactionGroup, ImageExportOptions, ExportRange, ZoomFitType, FitDirectionType, ImageFileType,
    ImageResolution, FillPatternElement, FillPatternTarget,
    Line, OverrideGraphicSettings, Wall, ElementMulticategoryFilter, Dimension)
from Autodesk.Revit.DB import Color as RvtColor
from Autodesk.Revit.UI import TaskDialog
from System.Collections.Generic import List

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document

TITLE = "Auto Tag"

# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def eid_int(eid):
    """ElementId -> int. .Value (2024+), .IntegerValue fallback."""
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


TAGGABLE_VIEW_TYPES = (ViewType.FloorPlan, ViewType.CeilingPlan, ViewType.EngineeringPlan,
                       ViewType.AreaPlan, ViewType.Elevation, ViewType.Section, ViewType.Detail)
LINK_PLAN_TYPES = (ViewType.FloorPlan, ViewType.CeilingPlan, ViewType.EngineeringPlan)

# Tag categories that must not be offered (need other tag classes or have no instances)
EXCLUDED_MODEL_CATS = ("OST_Areas", "OST_MEPSpaces", "OST_Materials")
# Tag category -> model category where simple name stripping fails
SPECIAL_TAG_MAP = {
    "OST_PipeTags": "OST_PipeCurves",
    "OST_DuctTags": "OST_DuctCurves",
    "OST_FlexPipeTags": "OST_FlexPipeCurves",
    "OST_FlexDuctTags": "OST_FlexDuctCurves",
}

SIDES = ["Auto", "Right", "Above", "Left", "Below"]
SIDE_ANGLE = {"Auto": 45, "Right": 0, "Above": 90, "Left": 180, "Below": 270}

RULE_OPS = ["equals", "does not equal", "contains", "does not contain", "starts with",
            "greater than", "less than", "at least", "at most", "equals (number)",
            "has a value", "is empty"]
VIRTUAL_PARAMS = ["Type Name", "Family Name", "Family and Type", "Category", "Level"]
NTH_VALUES = [2, 3, 4, 5]

# A room tag stays on the room's location point unless it would be unreadable there:
ROOM_BLOCK_TAG = 0.03     # share of the tag covered by other tags / text / annotations
ROOM_BLOCK_GEO = 0.10     # share of the tag covered by solid model elements (walls, furniture, ...)
# A room tag is "clash-free" (no need to look further) when it is at most this covered:
ROOM_CLASH_TAG = 0.005    # practically no overlap with other tags / text / annotations
ROOM_CLASH_GEO = 0.04     # a wall or furniture line just touching an edge is tolerated
ROOM_MAX_CANDIDATES = 600  # spots tried inside one room before giving up on a leader-free spot

# Model categories whose geometry tag heads should stay clear of
OBSTACLE_BIC_NAMES = [
    "OST_Walls", "OST_StairsRailing", "OST_Columns", "OST_StructuralColumns", "OST_StructuralFraming",
    "OST_Stairs", "OST_Ramps", "OST_Furniture", "OST_FurnitureSystems", "OST_Casework",
    "OST_PlumbingFixtures", "OST_SpecialityEquipment", "OST_MechanicalEquipment",
    "OST_ElectricalEquipment", "OST_ElectricalFixtures", "OST_LightingFixtures", "OST_GenericModel",
    "OST_Doors", "OST_Windows", "OST_CurtainWallPanels", "OST_CurtainWallMullions",
    "OST_Parking", "OST_Entourage", "OST_Planting"]
_obstacle_filter = [None]

# Existing annotations tag heads should avoid (view-specific, drawn on top of the model)
ANNOT_COMPACT_NAMES = ["OST_GenericAnnotation", "OST_SpotElevations", "OST_SpotCoordinates",
                       "OST_SpotSlopes", "OST_Elev", "OST_AreaTags", "OST_MEPSpaceTags"]
ANNOT_VIEWER_NAMES = ["OST_Viewers", "OST_Callouts"]       # section / callout heads
_multicat_cache = {}


# Drawing check ("ink map"): what the view already shows, read from an image export of the view.
# The export is taken inside a TransactionGroup that is rolled back, so the model never changes.
INK_CELL_MM = 1.0              # one grid cell = this many mm on the sheet
INK_EXPORT_PX_PER_MM = 4.0     # the export is sharper than the grid, then shrunk (grey = part covered)
INK_MAX_EXPORT_PX = 4000       # longest side of the exported image
INK_BLACK = 0.25               # a pixel is ink only when its grey level is at most this (0 black, 1 white):
                               # colour fills, grey tones and halftone are not ink
INK_MAX_CELLS = 900000         # bigger views get coarser cells so the check stays quick
INK_NOISE = 0.04               # cells with less than this share of black pixels count as white
INK_IGNORE = 0.01              # a tag with less than 1% of its area on ink counts as clear
INK_TOUCH = 1.0                # cost of a tag touching any linework at all (like one element hit before)
INK_WEIGHT = 20.0              # extra cost of a tag fully on ink
ANNOT_CROP_MIN = 0.0104166667  # annotation crop offset used for the snapshot
INK_DEBUG = False              # True: keep each view's grid image with the placed tags outlined
MARK_MM = 3.0                  # arm of the magenta alignment crosses drawn for the snapshot (sheet mm)
MARK_WEIGHT = 10               # their line weight

# Categories drawn with a solid cut pattern in the snapshot, so a cut wall reads as a solid band.
# Plans: walls and columns only - a floor cut by the plan's cut plane would turn a whole room black.
SOLID_CUT_PLAN = ["OST_Walls", "OST_Columns", "OST_StructuralColumns"]
# Sections and elevations: slabs, roofs and beams are cut as bands too
SOLID_CUT_SECTION = SOLID_CUT_PLAN + ["OST_StructuralFraming", "OST_Floors", "OST_Roofs"]
# Colour fills that would paint whole rooms / areas / spaces solid in the snapshot
COLOR_FILL_NAMES = ["OST_Rooms", "OST_Areas", "OST_MEPSpaces"]
# Tags and text stay exact rectangles (strict limit) and are hidden from the snapshot
VECTOR_TAG_NAMES = ["OST_RoomTags", "OST_AreaTags", "OST_MEPSpaceTags"]

# Tags on walls, pipes, ducts, beams ... (plan views) may move their point along the element and sit
# straight out from it, with a short leader square to the element
CURVE_STATIONS_MAX = 40        # points tried along one element

def is_taggable_view(v):
    try:
        return (isinstance(v, View) and not v.IsTemplate and v.ViewType in TAGGABLE_VIEW_TYPES)
    except Exception:
        return False


def enum_parse_bic(name):
    try:
        return System.Enum.Parse(clr.GetClrType(BuiltInCategory), name)
    except Exception:
        return None


def model_bic_from_tag_bic(tag_bic):
    name = str(tag_bic)
    if not (name.startswith("OST_") and name.endswith("Tags")):
        return None
    if name in SPECIAL_TAG_MAP:
        return enum_parse_bic(SPECIAL_TAG_MAP[name])
    base = name[:-4]
    for cand in (base, base + "s"):
        val = enum_parse_bic(cand)
        if val is not None:
            return val
    return None


def type_label(sym):
    try:
        fam = sym.FamilyName
    except Exception:
        fam = ""
    try:
        tname = Element.Name.GetValue(sym)
    except Exception:
        tname = "?"
    return u"{0} : {1}".format(fam, tname)


def link_key(lid):
    """LinkElementId -> (link instance id or -1, element id)."""
    li = eid_int(lid.LinkInstanceId)
    if li != -1:
        return (li, eid_int(lid.LinkedElementId))
    return (-1, eid_int(lid.HostElementId))


def views_from_sheet(sheet):
    out = []
    try:
        for vid in sheet.GetAllPlacedViews():
            v = doc.GetElement(vid)
            if is_taggable_view(v):
                out.append(v)
    except Exception:
        pass
    return out


# ----------------------------------------------------------------------------
# Data discovery: tag types per model category, views, sheets
# ----------------------------------------------------------------------------
def collect_tag_categories():
    """Returns list of dicts: {bic, name, types:[(label, ElementId)]} for model categories
    that have at least one loaded tag type."""
    syms = {}
    for s in FilteredElementCollector(doc).OfClass(FamilySymbol):
        syms[eid_int(s.Id)] = s
    try:
        for s in FilteredElementCollector(doc).OfCategory(
                BuiltInCategory.OST_RoomTags).WhereElementIsElementType():
            syms[eid_int(s.Id)] = s
    except Exception:
        pass

    result = {}
    for s in syms.values():
        try:
            cat = s.Category
            if cat is None or cat.CategoryType != CategoryType.Annotation:
                continue
            tag_bic = cat.BuiltInCategory
        except Exception:
            continue
        model_bic = model_bic_from_tag_bic(tag_bic)
        if model_bic is None or str(model_bic) in EXCLUDED_MODEL_CATS:
            continue
        mcat = Category.GetCategory(doc, model_bic)
        if mcat is None:
            continue
        key = str(model_bic)
        if key not in result:
            result[key] = {"bic": model_bic, "name": mcat.Name, "types": []}
        result[key]["types"].append((type_label(s), s.Id))
    cats = list(result.values())
    for c in cats:
        c["types"].sort(key=lambda t: t[0].lower())
    cats.sort(key=lambda c: c["name"].lower())
    return cats


def collect_views():
    sheet_of = {}
    for sh in FilteredElementCollector(doc).OfClass(ViewSheet):
        for vid in sh.GetAllPlacedViews():
            sheet_of[eid_int(vid)] = sh.SheetNumber
    views = [v for v in FilteredElementCollector(doc).OfClass(View) if is_taggable_view(v)]
    views.sort(key=lambda v: (str(v.ViewType), v.Name.lower()))
    items = []
    for v in views:
        sn = sheet_of.get(eid_int(v.Id))
        label = u"{0}   [{1} | {2}]".format(v.Name, v.ViewType, sn if sn else u"not on sheet")
        items.append((label, v))
    return items


def collect_sheets():
    items = []
    sheets = [s for s in FilteredElementCollector(doc).OfClass(ViewSheet)]
    sheets.sort(key=lambda s: s.SheetNumber)
    for s in sheets:
        n = len(views_from_sheet(s))
        label = u"{0} - {1}   ({2} taggable views)".format(s.SheetNumber, s.Name, n)
        items.append((label, s))
    return items


# ----------------------------------------------------------------------------
# Rule-based filtering
# ----------------------------------------------------------------------------
_pname_cache = {}


def param_names_for_bic(bic):
    """Parameter names seen on a sample of host elements (and their types) of a category."""
    key = str(bic)
    if key in _pname_cache:
        return _pname_cache[key]
    names = set()
    n = 0
    try:
        for e in FilteredElementCollector(doc).OfCategory(bic).WhereElementIsNotElementType():
            try:
                for p in e.Parameters:
                    names.add(p.Definition.Name)
                t = doc.GetElement(e.GetTypeId())
                if t is not None:
                    for p in t.Parameters:
                        names.add(p.Definition.Name)
            except Exception:
                pass
            n += 1
            if n >= 40:
                break
    except Exception:
        pass
    _pname_cache[key] = names
    return names


def p_to_text(p):
    try:
        if not p.HasValue:
            return u""
        st = p.StorageType
        if st == StorageType.String:
            return p.AsString() or u""
        s = p.AsValueString()
        if s is not None:
            return s
        if st == StorageType.Integer:
            return u"{0}".format(p.AsInteger())
        if st == StorageType.Double:
            return u"{0}".format(p.AsDouble())
    except Exception:
        pass
    return u""


NUM_OPS = ("greater than", "less than", "at least", "at most", "equals (number)")
NUM_TOL = 1e-6                      # relative tolerance for "equals (number)"
_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})+$")


def find_param(e, name):
    """Instance parameter first, then the type parameter. None if neither exists."""
    p = e.LookupParameter(name)
    if p is None:
        t = e.Document.GetElement(e.GetTypeId())
        if t is not None:
            p = t.LookupParameter(name)
    return p


def param_text(e, name):
    """Display text of a parameter (instance first, then type). None if the parameter is missing."""
    d = e.Document
    if name in VIRTUAL_PARAMS:
        if name == "Category":
            return e.Category.Name if e.Category is not None else u""
        if name == "Level":
            lvl = d.GetElement(e.LevelId)
            return lvl.Name if lvl is not None else u""
        t = d.GetElement(e.GetTypeId())
        if t is None:
            return u""
        tname = Element.Name.GetValue(t)
        try:
            fam = t.FamilyName
        except Exception:
            fam = u""
        if name == "Type Name":
            return tname
        if name == "Family Name":
            return fam
        return u"{0} : {1}".format(fam, tname)
    p = find_param(e, name)
    if p is None:
        return None
    return p_to_text(p)


def to_num(s):
    """First number in a text. Reads 1200 / 1,200 / 1,200.5 / 1.200,5 / 2,5 (decimal comma).
    A lone dot is always a decimal point (1.200 = 1.2)."""
    if s is None:
        return None
    m = re.search(r"-?\d[\d.,]*", s.strip())
    if not m:
        return None
    t = m.group(0).rstrip(".,")
    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")      # 1.200,5
        else:
            t = t.replace(",", "")                        # 1,200.5
    elif "," in t:
        if _THOUSANDS_RE.match(t):
            t = t.replace(",", "")                        # 1,200
        else:
            t = t.replace(",", ".")                       # 2,5
    try:
        return float(t)
    except Exception:
        return None


def param_number(e, name):
    """Numeric value of a parameter in the project's display units (mm, m2, degrees, ...), read from
    the stored number instead of the display text. Text parameters are parsed. None if missing."""
    if name in VIRTUAL_PARAMS:
        return to_num(param_text(e, name))
    p = find_param(e, name)
    if p is None:
        return None
    try:
        if not p.HasValue:
            return None
        st = p.StorageType
        if st == StorageType.Double:
            raw = p.AsDouble()
            try:
                return UnitUtils.ConvertFromInternalUnits(raw, p.GetUnitTypeId())
            except Exception:
                return raw                                # unitless Number parameters
        if st == StorageType.Integer:
            return float(p.AsInteger())
        if st == StorageType.String:
            return to_num(p.AsString())
    except Exception:
        pass
    return None


def text_match(text, op, val):
    t = (text or u"").strip()
    tl = t.lower()
    vl = (val or u"").strip().lower()
    if op == "has a value":
        return t != u""
    if op == "is empty":
        return t == u""
    if op == "equals":
        return tl == vl
    if op == "does not equal":
        return tl != vl
    if op == "contains":
        return vl in tl
    if op == "does not contain":
        return vl not in tl
    if op == "starts with":
        return tl.startswith(vl)
    return False


def num_match(a, op, b):
    if a is None or b is None:
        return False
    if op == "greater than":
        return a > b
    if op == "less than":
        return a < b
    if op == "at least":
        return a >= b
    if op == "at most":
        return a <= b
    if op == "equals (number)":
        return abs(a - b) <= NUM_TOL * max(1.0, abs(b))
    return False


def rule_match(e, r):
    op = r["op"]
    if op in NUM_OPS:
        return num_match(param_number(e, r["param"]), op, to_num(r["value"]))
    return text_match(param_text(e, r["param"]), op, r["value"])


def elem_passes(e, rules, match_all):
    if not rules:
        return True
    results = []
    for r in rules:
        try:
            results.append(rule_match(e, r))
        except Exception:
            results.append(False)
    return all(results) if match_all else any(results)


# ----------------------------------------------------------------------------
# Smart placement geometry (all in view-plane u,v coordinates)
# ----------------------------------------------------------------------------
def dot_uv(pt, R, U):
    return (pt.X * R.X + pt.Y * R.Y + pt.Z * R.Z,
            pt.X * U.X + pt.Y * U.Y + pt.Z * U.Z)


def bbox_rect(bb, R, U, xf2=None):
    xf = None
    try:
        xf = bb.Transform
    except Exception:
        xf = None
    us, vs = [], []
    for x in (bb.Min.X, bb.Max.X):
        for y in (bb.Min.Y, bb.Max.Y):
            for z in (bb.Min.Z, bb.Max.Z):
                pt = XYZ(x, y, z)
                if xf is not None:
                    pt = xf.OfPoint(pt)
                if xf2 is not None:
                    pt = xf2.OfPoint(pt)
                u, v = dot_uv(pt, R, U)
                us.append(u)
                vs.append(v)
    return (min(us), min(vs), max(us), max(vs))


class RectIndex(object):
    """Uniform-grid index of rectangles (u0, v0, u1, v1) for fast overlap queries."""

    def __init__(self, cell):
        self.cs = cell if cell > 1e-6 else 0.05
        self.cells = {}
        self.rects = []

    def _cell_keys(self, r):
        cs = self.cs
        i0 = int(math.floor(r[0] / cs))
        i1 = int(math.floor(r[2] / cs))
        j0 = int(math.floor(r[1] / cs))
        j1 = int(math.floor(r[3] / cs))
        keys = []
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                keys.append((i, j))
        return keys

    def add(self, r):
        idx = len(self.rects)
        self.rects.append(r)
        for k in self._cell_keys(r):
            self.cells.setdefault(k, []).append(idx)

    def overlap(self, r):
        """Total intersection area of r with indexed rectangles (0.0 = free)."""
        seen = set()
        total = 0.0
        for k in self._cell_keys(r):
            for idx in self.cells.get(k, ()):
                if idx in seen:
                    continue
                seen.add(idx)
                o = self.rects[idx]
                w = min(r[2], o[2]) - max(r[0], o[0])
                h = min(r[3], o[3]) - max(r[1], o[1])
                if w > 0 and h > 0:
                    total += w * h
        return total

    def query(self, r):
        """Indices of rectangles sharing a grid cell with r (broad phase)."""
        seen = set()
        out = []
        for k in self._cell_keys(r):
            for idx in self.cells.get(k, ()):
                if idx not in seen:
                    seen.add(idx)
                    out.append(idx)
        return out


def obb_hits_aabb(s, qx, qy, hx, hy):
    """Separating-axis test: oriented box s = (cx, cy, ax, ay, ha, hb, owner) vs an axis-aligned box
    centred (qx, qy) with half sizes (hx, hy)."""
    cx, cy, ax, ay, ha, hb = s[0], s[1], s[2], s[3], s[4], s[5]
    bx, by = -ay, ax
    dx = cx - qx
    dy = cy - qy
    if abs(dx) > hx + abs(ax) * ha + abs(bx) * hb:
        return False
    if abs(dy) > hy + abs(ay) * ha + abs(by) * hb:
        return False
    if abs(dx * ax + dy * ay) > ha + hx * abs(ax) + hy * abs(ay):
        return False
    if abs(dx * bx + dy * by) > hb + hx * abs(bx) + hy * abs(by):
        return False
    return True


class ShapeIndex(object):
    """Oriented rectangles with a grid broad phase, used for door swings. Revit draws a swing as a thin
    arc, so the ink map sees an open area there; this keeps tags out of it as a soft rule.
    Shape = (cx, cy, ax, ay, ha, hb, owner, weight)."""

    def __init__(self, cell):
        self.grid = RectIndex(cell)
        self.shapes = []

    def add(self, shape):
        cx, cy, ax, ay, ha, hb = shape[0], shape[1], shape[2], shape[3], shape[4], shape[5]
        bx, by = -ay, ax
        ex = abs(ax) * ha + abs(bx) * hb
        ey = abs(ay) * ha + abs(by) * hb
        self.grid.add((cx - ex, cy - ey, cx + ex, cy + ey))
        self.shapes.append(shape)

    def hits(self, r, ignore=None):
        """Weighted number of shapes intersecting rectangle r. Shapes whose owner is in `ignore`
        (a set of owner keys) are skipped."""
        qx = (r[0] + r[2]) / 2.0
        qy = (r[1] + r[3]) / 2.0
        hx = (r[2] - r[0]) / 2.0
        hy = (r[3] - r[1]) / 2.0
        n = 0.0
        for idx in self.grid.query(r):
            sh = self.shapes[idx]
            if ignore and sh[6] in ignore:
                continue
            if obb_hits_aabb(sh, qx, qy, hx, hy):
                n += sh[7]
        return n

    def cover(self, r, ignore=None, nx=10, ny=5):
        """Approximate share (0..1) of rectangle r covered by SOLID shapes (weight >= 1; door swings
        and other soft shapes are not counted), measured on an nx-by-ny sample grid."""
        cands = [self.shapes[i] for i in self.grid.query(r)
                 if self.shapes[i][7] >= 1.0 and not (ignore and self.shapes[i][6] in ignore)]
        if not cands:
            return 0.0
        du = (r[2] - r[0]) / float(nx)
        dv = (r[3] - r[1]) / float(ny)
        hit = 0
        for i in range(nx):
            px = r[0] + (i + 0.5) * du
            for j in range(ny):
                py = r[1] + (j + 0.5) * dv
                for sh in cands:
                    bx, by = -sh[3], sh[2]
                    dx = px - sh[0]
                    dy = py - sh[1]
                    if abs(dx * sh[2] + dy * sh[3]) <= sh[4] and abs(dx * bx + dy * by) <= sh[5]:
                        hit += 1
                        break
        return hit / float(nx * ny)


def ang_dist(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)


# ----------------------------------------------------------------------------
# Crop clipping and leader geometry (view-plane u,v coordinates)
# ----------------------------------------------------------------------------
CLIP_INSET_MM = 3.0          # keep tag points this far (mm on sheet) inside the crop edge
TAG_ON_LEADER = 2.0          # cost: a tag body sitting on a leader placed earlier in this run
LEADER_THROUGH_TAG = 4.0     # cost: a leader running through another tag / text / annotation
LEADER_CROSS_LEADER = 1.0    # cost: two leaders crossing


def rect_has(r, u, v):
    return r[0] <= u <= r[2] and r[1] <= v <= r[3]


def lerp_xyz(a, b, t):
    return XYZ(a.X + (b.X - a.X) * t, a.Y + (b.Y - a.Y) * t, a.Z + (b.Z - a.Z) * t)


def clip_segment(a, b, r):
    """Liang-Barsky: part of segment a->b ((u, v) tuples) inside rectangle r.
    Returns (t0, t1) along the segment, or None when it misses r."""
    t0, t1 = 0.0, 1.0
    du = b[0] - a[0]
    dv = b[1] - a[1]
    for p, q in ((-du, a[0] - r[0]), (du, r[2] - a[0]), (-dv, a[1] - r[1]), (dv, r[3] - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return None
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return None
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return None
                if t < t1:
                    t1 = t
    return (t0, t1)


def seg_cross(a, b, c, d):
    """True when segments a-b and c-d properly cross (touching ends do not count)."""
    def orient(p, q, s):
        return (q[0] - p[0]) * (s[1] - p[1]) - (q[1] - p[1]) * (s[0] - p[0])
    return (orient(a, b, c) * orient(a, b, d) < 0) and (orient(c, d, a) * orient(c, d, b) < 0)


def rects_on_segment(index, a, b):
    """Number of rectangles in a RectIndex that the segment a->b passes through."""
    box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    n = 0
    for i in index.query(box):
        if clip_segment(a, b, index.rects[i]) is not None:
            n += 1
    return n


class LeaderIndex(object):
    """Straight leader segments ((u0, v0), (u1, v1)) of the tags placed in this run."""

    def __init__(self, cell):
        self.grid = RectIndex(cell)
        self.segs = []

    def add(self, a, b):
        self.grid.add((min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))
        self.segs.append((a, b))

    def through_rect(self, r):
        n = 0
        for i in self.grid.query(r):
            a, b = self.segs[i]
            if clip_segment(a, b, r) is not None:
                n += 1
        return n

    def crossings(self, a, b):
        box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        n = 0
        for i in self.grid.query(box):
            c, d = self.segs[i]
            if seg_cross(a, b, c, d):
                n += 1
        return n


def view_clip_rect(view, R, U, scale):
    """Crop region of the view as a (u0, v0, u1, v1) rectangle, pulled in a little so tag points never
    sit on the crop edge. None when the view is not cropped. Non-rectangular crops use their box."""
    try:
        if not view.CropBoxActive:
            return None
        cb = view.CropBox
        xf = cb.Transform
        us, vs = [], []
        for x in (cb.Min.X, cb.Max.X):
            for y in (cb.Min.Y, cb.Max.Y):
                u, v = dot_uv(xf.OfPoint(XYZ(x, y, cb.Min.Z)), R, U)
                us.append(u)
                vs.append(v)
        inset = scale * CLIP_INSET_MM / 304.8
        r = (min(us) + inset, min(vs) + inset, max(us) - inset, max(vs) - inset)
        if r[2] <= r[0] or r[3] <= r[1]:
            r = (min(us), min(vs), max(us), max(vs))
        return r
    except Exception:
        return None


def visible_curve_point(pts, R, U, clip):
    """pts: XYZ points along a curve (host coordinates). Returns the XYZ in the middle of the longest
    stretch of the curve that lies inside clip, or None if no part is inside."""
    pieces = []
    cur = None
    for i in range(len(pts) - 1):
        a3 = pts[i]
        b3 = pts[i + 1]
        a = dot_uv(a3, R, U)
        b = dot_uv(b3, R, U)
        res = clip_segment(a, b, clip)
        if res is None:
            cur = None
            continue
        t0, t1 = res
        seg = (lerp_xyz(a3, b3, t0), lerp_xyz(a3, b3, t1),
               math.hypot(b[0] - a[0], b[1] - a[1]) * (t1 - t0))
        if cur is not None and t0 <= 1e-9:
            cur.append(seg)
        else:
            cur = [seg]
            pieces.append(cur)
        if t1 < 1.0 - 1e-9:
            cur = None
    if not pieces:
        return None
    best = max(pieces, key=lambda pc: sum([s[2] for s in pc]))
    total = sum([s[2] for s in best])
    if total <= 1e-9:
        return best[0][0]
    half = total / 2.0
    run = 0.0
    for pa, pb, L in best:
        if L > 0 and run + L >= half:
            return lerp_xyz(pa, pb, (half - run) / L)
        run += L
    return best[-1][1]


def visible_box_point(elem, R, U, xf, clip, p):
    """Point in the part of the element's box that the crop shows. The depth (distance into the view)
    is kept from p. Rooms also need the point inside the room itself, since an L-shaped room's box
    covers space outside the room."""
    bb = elem.get_BoundingBox(None)
    if bb is None:
        return None
    r = bbox_rect(bb, R, U, xf)
    i = (max(r[0], clip[0]), max(r[1], clip[1]), min(r[2], clip[2]), min(r[3], clip[3]))
    if i[2] < i[0] or i[3] < i[1]:
        return None
    is_room = False
    try:
        is_room = (elem.Category is not None and
                   elem.Category.BuiltInCategory == BuiltInCategory.OST_Rooms)
    except Exception:
        is_room = False
    pu, pv = dot_uv(p, R, U)
    cu = (i[0] + i[2]) / 2.0
    cv = (i[1] + i[3]) / 2.0
    cands = [(cu, cv)]
    inv = None
    zmid = 0.0
    if is_room:
        n = 6
        grid = []
        for a in range(n + 1):
            for b in range(n + 1):
                grid.append((i[0] + (i[2] - i[0]) * a / float(n), i[1] + (i[3] - i[1]) * b / float(n)))
        grid.sort(key=lambda q: (q[0] - cu) ** 2 + (q[1] - cv) ** 2)
        cands += grid
        zmid = (bb.Min.Z + bb.Max.Z) / 2.0               # in the room's own document
        inv = xf.Inverse if xf is not None else None
    for (u, v) in cands:
        q = XYZ(p.X + R.X * (u - pu) + U.X * (v - pv),
                p.Y + R.Y * (u - pu) + U.Y * (v - pv),
                p.Z + R.Z * (u - pu) + U.Z * (v - pv))
        if not is_room:
            return q
        try:
            qq = inv.OfPoint(q) if inv is not None else q
            if elem.IsPointInRoom(XYZ(qq.X, qq.Y, zmid)):
                return q
        except Exception:
            pass
    return None


def candidate_offsets(pref, r0, step, rmax):
    """Head offsets (du, dv) from the element point, nearest/preferred first."""
    dirs = sorted(set(list(range(0, 360, 30)) + [pref]), key=lambda a: (ang_dist(a, pref), a))
    radii = []
    if r0 > 0:
        radii.append(r0)
    k = 1
    while k <= 40:
        r = r0 + k * step
        if r > rmax + 1e-9:
            break
        radii.append(r)
        k += 1
    out = []
    if r0 <= 0:
        out.append((0.0, 0.0))
    for r in radii:
        for a in dirs:
            rad = math.radians(a)
            out.append((r * math.cos(rad), r * math.sin(rad)))
    return out


def collect_obstacles(view, R, U):
    """Tags and text notes already in the view. Returns (rects, ids): their boxes, kept as exact
    rectangles with the strict tag limit, and their ids, which are hidden from the drawing snapshot
    so they are not counted twice. Everything else drawn in the view is read from the ink map."""
    rects = []
    ids = []
    colls = []
    try:
        colls.append(FilteredElementCollector(doc, view.Id).OfClass(IndependentTag))
    except Exception:
        pass
    for n in VECTOR_TAG_NAMES:
        b = enum_parse_bic(n)
        if b is None:
            continue
        try:
            colls.append(FilteredElementCollector(doc, view.Id).OfCategory(b).WhereElementIsNotElementType())
        except Exception:
            pass
    try:
        colls.append(FilteredElementCollector(doc, view.Id).OfClass(TextNote))
    except Exception:
        pass
    for coll in colls:
        try:
            for e in coll:
                try:
                    ids.append(e.Id)
                    bb = e.get_BoundingBox(view)
                    if bb is not None:
                        rects.append(bbox_rect(bb, R, U))
                except Exception:
                    pass
        except Exception:
            pass
    return rects, ids


# ----------------------------------------------------------------------------
# Door swings: a soft rule on top of the ink map
# ----------------------------------------------------------------------------
def host_key_of(e, link_inst):
    try:
        h = e.Host
        if h is not None:
            return (-1 if link_inst is None else eid_int(link_inst.Id), eid_int(h.Id))
    except Exception:
        pass
    return None


def sector_obb(c, pts, m):
    """Oriented box around an arc sector. c = centre (u, v), m = arc mid-point (u, v),
    pts = [(u, v), ...] points along the arc. Returns (cx, cy, ax, ay, ha, hb) or None."""
    ax = m[0] - c[0]
    ay = m[1] - c[1]
    L = math.sqrt(ax * ax + ay * ay)
    if L < 1e-9:
        return None
    ax, ay = ax / L, ay / L
    bx, by = -ay, ax
    amin = amax = bmin = bmax = 0.0            # the centre itself belongs to the sector
    for (u, v) in pts:
        du = u - c[0]
        dv = v - c[1]
        pa = du * ax + dv * ay
        pb = du * bx + dv * by
        amin = min(amin, pa)
        amax = max(amax, pa)
        bmin = min(bmin, pb)
        bmax = max(bmax, pb)
    ca = (amin + amax) / 2.0
    cb = (bmin + bmax) / 2.0
    return (c[0] + ax * ca + bx * cb, c[1] + ay * ca + by * cb, ax, ay,
            (amax - amin) / 2.0, (bmax - bmin) / 2.0)


def add_door_swing(e, view, R, U, geo, owner):
    """Door swing area: oriented box around each symbolic swing arc of the door family
    (host doors in plan views). Weighted 0.5 - a softer rule than ink."""
    try:
        opt = Options()
        opt.View = view
        opt.ComputeReferences = False
        geom = e.get_Geometry(opt)
        if geom is None:
            return
        arcs = []

        def walk(g):
            for obj in g:
                if isinstance(obj, Arc):
                    arcs.append(obj)
                elif isinstance(obj, GeometryInstance):
                    walk(obj.GetInstanceGeometry())

        walk(geom)
        for arc in arcs:
            if arc.Radius < 0.5:
                continue
            c = dot_uv(arc.Center, R, U)
            m = dot_uv(arc.Evaluate(0.5, True), R, U)
            pts = [dot_uv(pt, R, U) for pt in arc.Tessellate()]
            sh = sector_obb(c, pts, m)
            if sh is not None:
                geo.add(sh + (owner, 0.5))
    except Exception:
        pass


def collect_door_swings(view, R, U, scale):
    """Swing areas of the host doors shown in a plan view, or None when there are none."""
    swings = ShapeIndex(scale * 10.0 / 304.8)
    try:
        for e in FilteredElementCollector(doc, view.Id).OfCategory(
                BuiltInCategory.OST_Doors).WhereElementIsNotElementType():
            add_door_swing(e, view, R, U, swings, (-1, eid_int(e.Id)))
    except Exception:
        pass
    return swings if swings.shapes else None


def own_rect(elem, R, U, xf):
    """The element's own box in the view plane (for 'Allow a tag head to sit on its own element')."""
    try:
        bb = elem.get_BoundingBox(None)
        if bb is not None:
            return bbox_rect(bb, R, U, xf)
    except Exception:
        pass
    return None


# ----------------------------------------------------------------------------
# Room tags: the original element shapes (walls as thick lines, other elements as boxes)
# ----------------------------------------------------------------------------
def obstacle_filter():
    if _obstacle_filter[0] is None:
        lst = List[BuiltInCategory]()
        for n in OBSTACLE_BIC_NAMES:
            b = enum_parse_bic(n)
            if b is not None:
                lst.Add(b)
        _obstacle_filter[0] = ElementMulticategoryFilter(lst)
    return _obstacle_filter[0]


def multicat_filter(names, key):
    """ElementMulticategoryFilter for the given BuiltInCategory names (unknown names are skipped)."""
    if key not in _multicat_cache:
        lst = List[BuiltInCategory]()
        for n in names:
            b = enum_parse_bic(n)
            if b is not None:
                lst.Add(b)
        _multicat_cache[key] = ElementMulticategoryFilter(lst) if lst.Count > 0 else None
    return _multicat_cache[key]


def dim_text_shape(pos, direction, nchars, th, wf):
    """Estimated oriented box of a dimension text: pos = centre (u, v), direction = run of the
    dimension line (u, v), nchars = characters shown, th = text height (model ft), wf = width factor."""
    L = math.sqrt(direction[0] ** 2 + direction[1] ** 2)
    if L < 1e-9:
        ax, ay = 1.0, 0.0
    else:
        ax, ay = direction[0] / L, direction[1] / L
    width = max(nchars, 3) * th * 0.65 * wf * 1.2
    height = th * 1.4
    return (pos[0], pos[1], ax, ay, width / 2.0, height / 2.0)


def add_segment_shape(geo, p0, p1, hw, R, U, xf, owner, weight=1.0):
    if xf is not None:
        p0 = xf.OfPoint(p0)
        p1 = xf.OfPoint(p1)
    u0, v0 = dot_uv(p0, R, U)
    u1, v1 = dot_uv(p1, R, U)
    dx = u1 - u0
    dy = v1 - v0
    L = math.sqrt(dx * dx + dy * dy)
    if L < 1e-9:
        ax, ay = 1.0, 0.0
    else:
        ax, ay = dx / L, dy / L
    geo.add(((u0 + u1) / 2.0, (v0 + v1) / 2.0, ax, ay, L / 2.0 + hw, hw, owner, weight))


def add_element_shapes(e, R, U, xf, is_plan, geo, link_inst, view):
    """Walls and railings become thickened centre-lines in plan views (so a diagonal wall does not
    block a huge box); everything else uses its bounding box. Host doors also add their swing."""
    owner = (-1 if link_inst is None else eid_int(link_inst.Id), eid_int(e.Id))
    if is_plan:
        try:
            if isinstance(e, Wall):
                loc = e.Location
                if isinstance(loc, LocationCurve):
                    pts = list(loc.Curve.Tessellate())
                    hw = max(e.Width / 2.0, 0.03)
                    for i in range(len(pts) - 1):
                        add_segment_shape(geo, pts[i], pts[i + 1], hw, R, U, xf, owner)
                    return
            elif e.Category is not None and str(e.Category.BuiltInCategory) == "OST_StairsRailing":
                added = False
                for crv in e.GetPath():
                    pts = list(crv.Tessellate())
                    for i in range(len(pts) - 1):
                        add_segment_shape(geo, pts[i], pts[i + 1], 0.1, R, U, xf, owner)
                        added = True
                if added:
                    return
        except Exception:
            pass
    try:
        bb = e.get_BoundingBox(None)
        if bb is None:
            return
        rect = bbox_rect(bb, R, U, xf)
        w = rect[2] - rect[0]
        h = rect[3] - rect[1]
        if w > 200.0 or h > 200.0:
            return
        geo.add(((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0, 1.0, 0.0,
                 w / 2.0, h / 2.0, owner, 1.0))
    except Exception:
        return
    try:
        if (is_plan and xf is None and e.Category is not None
                and str(e.Category.BuiltInCategory) == "OST_Doors"):
            add_door_swing(e, view, R, U, geo, owner)
    except Exception:
        pass


def collect_dimension_text(view, R, U, scale, geo):
    """Estimated boxes of the dimension TEXT in the view (the dimension lines themselves are ignored)."""
    def slen(obj, name):
        try:
            v = getattr(obj, name)
            return len(v) if v else 0
        except Exception:
            return 0

    try:
        for dim in FilteredElementCollector(doc, view.Id).OfClass(Dimension):
            try:
                th = 0.0104
                wf = 1.0
                try:
                    dt = doc.GetElement(dim.GetTypeId())
                    p = dt.get_Parameter(BuiltInParameter.TEXT_SIZE)
                    if p is not None:
                        th = p.AsDouble()
                    p = dt.get_Parameter(BuiltInParameter.TEXT_WIDTH_SCALE)
                    if p is not None:
                        wf = p.AsDouble()
                except Exception:
                    pass
                th *= scale
                d = (1.0, 0.0)
                try:
                    crv = dim.Curve
                    a = dot_uv(crv.GetEndPoint(0), R, U)
                    b = dot_uv(crv.GetEndPoint(1), R, U)
                    d = (b[0] - a[0], b[1] - a[1])
                except Exception:
                    pass
                segs = []
                try:
                    if dim.NumberOfSegments > 0:
                        for sg in dim.Segments:
                            segs.append(sg)
                except Exception:
                    pass
                if not segs:
                    segs = [dim]
                for sg in segs:
                    try:
                        pos = dot_uv(sg.TextPosition, R, U)
                    except Exception:
                        continue
                    body = slen(sg, "ValueOverride") or slen(sg, "ValueString")
                    n = body + slen(sg, "Prefix") + slen(sg, "Suffix") + slen(sg, "Above") + slen(sg, "Below")
                    if n <= 0:
                        n = 6
                    geo.add(dim_text_shape(pos, d, n, th, wf) + (None, 1.0))
            except Exception:
                continue
    except Exception:
        pass


def collect_geometry(view, R, U, obs_links, geo, zr, scale):
    is_plan = isinstance(view, ViewPlan)
    flt = obstacle_filter()
    try:
        for e in FilteredElementCollector(doc, view.Id).WherePasses(flt).WhereElementIsNotElementType():
            add_element_shapes(e, R, U, None, is_plan, geo, None, view)
    except Exception:
        pass
    if is_plan:
        for li, ld, xf in obs_links:
            try:
                if li.IsHidden(view):
                    continue
            except Exception:
                pass
            try:
                for e in FilteredElementCollector(ld).WherePasses(flt).WhereElementIsNotElementType():
                    if linked_in_view(e, view, xf, zr):
                        add_element_shapes(e, R, U, xf, is_plan, geo, li, view)
            except Exception:
                pass
    collect_dimension_text(view, R, U, scale, geo)


def room_annotation_rects(view, R, U, scale):
    """The annotations the original version also kept room tags away from, besides tags and text:
    generic annotations, spot dimensions, elevation marks, area / space tags and section / callout
    heads (only the heads of a long section line)."""
    index = RectIndex(scale * 10.0 / 304.8)
    flt = multicat_filter(ANNOT_COMPACT_NAMES, "compact")
    if flt is not None:
        try:
            for e in FilteredElementCollector(doc, view.Id).WherePasses(flt).WhereElementIsNotElementType():
                try:
                    bb = e.get_BoundingBox(view)
                    if bb is not None:
                        index.add(bbox_rect(bb, R, U))
                except Exception:
                    pass
        except Exception:
            pass
    flt = multicat_filter(ANNOT_VIEWER_NAMES, "viewer")
    if flt is not None:
        compact = scale * 40.0 / 304.8
        cap = scale * 16.0 / 304.8
        try:
            for e in FilteredElementCollector(doc, view.Id).WherePasses(flt).WhereElementIsNotElementType():
                try:
                    bb = e.get_BoundingBox(view)
                    if bb is None:
                        continue
                    r = bbox_rect(bb, R, U)
                    if (r[2] - r[0]) <= compact and (r[3] - r[1]) <= compact:
                        index.add(r)
                    else:
                        index.add((r[0], r[1], r[0] + cap, r[1] + cap))
                        index.add((r[2] - cap, r[1], r[2], r[1] + cap))
                        index.add((r[0], r[3] - cap, r[0] + cap, r[3]))
                        index.add((r[2] - cap, r[3] - cap, r[2], r[3]))
                except Exception:
                    pass
        except Exception:
            pass
    return index


# ----------------------------------------------------------------------------
# Drawing check: ink map from an image export of the view
# ----------------------------------------------------------------------------
_solid_fill = [None]


def solid_fill_id():
    if _solid_fill[0] is None:
        for fp in FilteredElementCollector(doc).OfClass(FillPatternElement):
            try:
                pat = fp.GetFillPattern()
                if pat.IsSolidFill and pat.Target == FillPatternTarget.Drafting:
                    _solid_fill[0] = fp.Id
                    break
            except Exception:
                continue
    return _solid_fill[0]


class InkMap(object):
    """How much the view already shows, per sheet cell (darkness 0..1), stored as a summed-area table:
    the ink under any rectangle costs four lookups. Cells off the image (outside the crop) count as
    full ink, so tag bodies stay inside the view."""

    def __init__(self, sat, cols, rows, u0, v1, cu, cv, debug_path=None):
        self.sat = sat
        self.cols = cols
        self.rows = rows
        self.u0 = u0              # left edge of the image (view u)
        self.v1 = v1              # top edge of the image (view v); image rows run downward
        self.cu = cu              # cell width (model ft)
        self.cv = cv              # cell height (model ft)
        self.debug_path = debug_path
        self.debug_rects = []

    def _span(self, r):
        i0 = int(math.floor((r[0] - self.u0) / self.cu))
        i1 = int(math.ceil((r[2] - self.u0) / self.cu))
        j0 = int(math.floor((self.v1 - r[3]) / self.cv))
        j1 = int(math.ceil((self.v1 - r[1]) / self.cv))
        return i0, j0, max(i1, i0 + 1), max(j1, j0 + 1)

    def _sum(self, i0, j0, i1, j1):
        """(ink, cells) inside the cell range, clamped to the image."""
        i0 = min(max(i0, 0), self.cols)
        i1 = min(max(i1, 0), self.cols)
        j0 = min(max(j0, 0), self.rows)
        j1 = min(max(j1, 0), self.rows)
        if i1 <= i0 or j1 <= j0:
            return 0.0, 0
        W = self.cols + 1
        s = self.sat
        ink = s[j1 * W + i1] - s[j0 * W + i1] - s[j1 * W + i0] + s[j0 * W + i0]
        return ink, (i1 - i0) * (j1 - j0)

    def cover(self, r, own=None):
        """Share (0..1) of rectangle r = (u0, v0, u1, v1) already inked. With `own` (the tagged
        element's own box) the ink inside that box is ignored."""
        i0, j0, i1, j1 = self._span(r)
        total = (i1 - i0) * (j1 - j0)
        ink, inside = self._sum(i0, j0, i1, j1)
        ink += total - inside                      # off the image = outside the crop = blocked
        if own is not None:
            a0, b0, a1, b1 = self._span(own)
            o, n = self._sum(max(i0, a0), max(j0, b0), min(i1, a1), min(j1, b1))
            ink -= o
        return max(0.0, ink / float(total))


def ink_frame(crop, w, h, offs=None, scale=1.0):
    """Lines the exported image up with the view. crop = (u0, v0, u1, v1) of the crop box; w, h = image
    size in pixels; offs = the annotation crop offsets read back from the view (left, right, top,
    bottom), or None. The image is the crop plus a thin margin on each side. Tried: no margin, the
    offsets as sheet units (x scale) and as model units, and an equal margin solved from the image
    proportions, (Wc + 2m) / (Hc + 2m) = w / h. The closest match wins.
    Returns (u0, v1, Wi, Hi) - the image's left edge, top edge, width and height in view units - or
    None when nothing matches the image."""
    Wc = crop[2] - crop[0]
    Hc = crop[3] - crop[1]
    if Wc <= 1e-6 or Hc <= 1e-6 or w < 2 or h < 2:
        return None
    want = w / float(h)
    cands = []                                     # most trusted first
    if offs is not None:
        for k in (float(scale), 1.0):
            cands.append(tuple([max(0.0, o) * k for o in offs]))
    if abs(h - w) > 2:
        m = (w * Hc - h * Wc) / (2.0 * (h - w))
        if 0.0 < m <= 0.1 * max(Wc, Hc):
            cands.append((m, m, m, m))
    cands.append((0.0, 0.0, 0.0, 0.0))
    scored = []
    for (l, r, t, b) in cands:
        Wi = Wc + l + r
        Hi = Hc + t + b
        scored.append((abs(Wi / Hi - want) / want, crop[0] - l, crop[3] + t, Wi, Hi))
    low = min([x[0] for x in scored])
    if low > 0.015:
        return None
    for x in scored:                               # pixel rounding: near-ties go to the trusted one
        if x[0] <= low + 0.002:
            return x[1:]
    return None


def sat_from_bytes(buf, stride, cols, rows):
    """Summed-area table ((cols + 1) * (rows + 1) floats) from 24-bit BGR pixel bytes.
    Cell value = darkness 0..1; cells lighter than INK_NOISE count as white."""
    W = cols + 1
    sat = [0.0] * (W * (rows + 1))
    noise = INK_NOISE
    for j in range(rows):
        run = 0.0
        base = j * stride
        above = j * W
        here = above + W
        for i in range(cols):
            k = base + 3 * i
            d = 1.0 - (buf[k] + buf[k + 1] + buf[k + 2]) / 765.0
            if d > noise:
                run += d
            sat[here + i + 1] = sat[above + i + 1] + run
    return sat


def crop_rect_uv(view, R, U):
    """Crop box of the view as a (u0, v0, u1, v1) rectangle (no inset)."""
    cb = view.CropBox
    xf = cb.Transform
    us, vs = [], []
    for x in (cb.Min.X, cb.Max.X):
        for y in (cb.Min.Y, cb.Max.Y):
            u, v = dot_uv(xf.OfPoint(XYZ(x, y, cb.Min.Z)), R, U)
            us.append(u)
            vs.append(v)
    return (min(us), min(vs), max(us), max(vs))


def fit_crop_to_contents(view):
    """Uncropped view: turn the crop on, fitted around everything the view shows (snapshot only).
    Returns False when the contents could not be measured."""
    cb = view.CropBox
    xf = cb.Transform
    inv = xf.Inverse
    lo = [1e18, 1e18]
    hi = [-1e18, -1e18]
    for e in FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType():
        try:
            bb = e.get_BoundingBox(view)
            if bb is None:
                continue
            bxf = bb.Transform
            pts = []
            for x in (bb.Min.X, bb.Max.X):
                for y in (bb.Min.Y, bb.Max.Y):
                    for z in (bb.Min.Z, bb.Max.Z):
                        pts.append(inv.OfPoint(bxf.OfPoint(XYZ(x, y, z))))
            xs = [q.X for q in pts]
            ys = [q.Y for q in pts]
            if max(xs) - min(xs) > 5000.0 or max(ys) - min(ys) > 5000.0:
                continue                                # something far off or endless: ignore it
            lo[0] = min(lo[0], min(xs))
            lo[1] = min(lo[1], min(ys))
            hi[0] = max(hi[0], max(xs))
            hi[1] = max(hi[1], max(ys))
        except Exception:
            continue
    if hi[0] <= lo[0] or hi[1] <= lo[1]:
        return False
    nb = BoundingBoxXYZ()
    nb.Transform = xf
    nb.Min = XYZ(lo[0], lo[1], cb.Min.Z)
    nb.Max = XYZ(hi[0], hi[1], cb.Max.Z)
    view.CropBox = nb
    view.CropBoxActive = True
    return True


def set_annotation_crop(view):
    try:
        p = view.get_Parameter(BuiltInParameter.VIEWER_ANNOTATION_CROP_ACTIVE)
        if p is not None and not p.IsReadOnly:
            p.Set(1)
    except Exception:
        pass
    try:
        m = view.GetCropRegionShapeManager()
        if not m.CanHaveAnnotationCrop:
            return
    except Exception:
        return
    for side in ("Left", "Right", "Top", "Bottom"):
        try:
            setattr(m, side + "AnnotationCropOffset", ANNOT_CROP_MIN)
        except Exception:
            pass


def annotation_offsets(view):
    """(left, right, top, bottom) annotation crop offsets as the view now has them, or None when the
    annotation crop is off."""
    try:
        p = view.get_Parameter(BuiltInParameter.VIEWER_ANNOTATION_CROP_ACTIVE)
        if p is not None and p.AsInteger() != 1:
            return None
        m = view.GetCropRegionShapeManager()
        if not m.CanHaveAnnotationCrop:
            return None
        return (m.LeftAnnotationCropOffset, m.RightAnnotationCropOffset,
                m.TopAnnotationCropOffset, m.BottomAnnotationCropOffset)
    except Exception:
        return None


def hide_in_snapshot(view, ids):
    lst = List[ElementId]()
    for i in ids:
        try:
            e = doc.GetElement(i)
            if e is not None and e.CanBeHidden(view):
                lst.Add(i)
        except Exception:
            pass
    if lst.Count > 0:
        view.HideElements(lst)


def snapshot_targets(view):
    """The view itself and its template (overrides may be controlled by either)."""
    out = [view]
    try:
        if view.ViewTemplateId != ElementId.InvalidElementId:
            tpl = doc.GetElement(view.ViewTemplateId)
            if tpl is not None:
                out.append(tpl)
    except Exception:
        pass
    return out


def solid_cut_overrides(view):
    """Cut walls and columns (plus slabs, roofs and beams outside plans) drawn with a solid black cut
    pattern, so they read as solid bands."""
    sid = solid_fill_id()
    if sid is None:
        return
    names = SOLID_CUT_PLAN if isinstance(view, ViewPlan) else SOLID_CUT_SECTION
    for n in names:
        b = enum_parse_bic(n)
        if b is None:
            continue
        cat = Category.GetCategory(doc, b)
        if cat is None:
            continue
        for target in snapshot_targets(view):
            try:
                ogs = target.GetCategoryOverrides(cat.Id)
                ogs.SetCutForegroundPatternId(sid)
                ogs.SetCutForegroundPatternColor(RvtColor(0, 0, 0))
                ogs.SetCutForegroundPatternVisible(True)
                target.SetCategoryOverrides(cat.Id, ogs)
            except Exception:
                pass


def surface_patterns_off(view):
    """Surface patterns (floor tiles, ceiling grids, brick, material hatches) are black lines that
    would read as ink over whole rooms. Turned off for every model category and every view filter."""
    cat_ids = []
    try:
        for cat in doc.Settings.Categories:
            try:
                if cat.CategoryType == CategoryType.Model:
                    cat_ids.append(cat.Id)
            except Exception:
                continue
    except Exception:
        pass
    for target in snapshot_targets(view):
        for cid in cat_ids:
            try:
                ogs = target.GetCategoryOverrides(cid)
                ogs.SetSurfaceForegroundPatternVisible(False)
                ogs.SetSurfaceBackgroundPatternVisible(False)
                target.SetCategoryOverrides(cid, ogs)
            except Exception:
                pass
        try:
            fids = list(target.GetFilters())
        except Exception:
            fids = []
        for fid in fids:
            try:
                ogs = target.GetFilterOverrides(fid)
                ogs.SetSurfaceForegroundPatternVisible(False)
                ogs.SetSurfaceBackgroundPatternVisible(False)
                target.SetFilterOverrides(fid, ogs)
            except Exception:
                pass


def color_fills_off(view):
    """A colour scheme would paint whole rooms / areas / spaces as solid ink."""
    for n in COLOR_FILL_NAMES:
        b = enum_parse_bic(n)
        if b is None:
            continue
        cat = Category.GetCategory(doc, b)
        if cat is None:
            continue
        for target in snapshot_targets(view):
            try:
                if target.GetColorFillSchemeId(cat.Id) != ElementId.InvalidElementId:
                    target.SetColorFillSchemeId(cat.Id, ElementId.InvalidElementId)
            except Exception:
                pass


def prepare_snapshot(view, hide_ids):
    if not view.CropBoxActive:
        if not fit_crop_to_contents(view):
            raise Exception("the view has no crop and its contents could not be measured")
    try:
        view.CropBoxVisible = False
    except Exception:
        pass
    set_annotation_crop(view)
    hide_in_snapshot(view, hide_ids)
    surface_patterns_off(view)
    solid_cut_overrides(view)
    color_fills_off(view)


def export_view_png(view, scale, crop, tmp_dir):
    """Exports the view as a PNG sized from its crop (about INK_EXPORT_PX_PER_MM pixels per sheet mm).
    Returns the file path or None."""
    w_mm = (crop[2] - crop[0]) * 304.8 / float(scale)
    h_mm = (crop[3] - crop[1]) * 304.8 / float(scale)
    long_mm = max(w_mm, h_mm)
    px = int(min(INK_MAX_EXPORT_PX, max(600, long_mm * INK_EXPORT_PX_PER_MM)))
    stem = "ink_{0}".format(eid_int(view.Id))
    opt = ImageExportOptions()
    opt.ExportRange = ExportRange.SetOfViews
    ids = List[ElementId]()
    ids.Add(view.Id)
    opt.SetViewsAndSheets(ids)
    opt.ZoomType = ZoomFitType.FitToPage
    opt.FitDirection = FitDirectionType.Horizontal if w_mm >= h_mm else FitDirectionType.Vertical
    opt.PixelSize = px
    opt.ImageResolution = ImageResolution.DPI_150
    opt.HLRandWFViewsFileType = ImageFileType.PNG
    opt.ShadowViewsFileType = ImageFileType.PNG
    opt.FilePath = Path.Combine(tmp_dir, stem)
    doc.ExportImage(opt)
    files = list(Directory.GetFiles(tmp_dir, stem + "*.png"))
    if not files:
        return None
    return max(files, key=lambda f: File.GetLastWriteTime(f).Ticks)


def black_mask(big):
    """Full-size copy of the export where only near-black pixels stay black (lines, text and the solid
    black cut fills). Colour fills, grey tones and halftone turn white. Two native GDI+ passes:
    average the colour to grey, then threshold at INK_BLACK."""
    w = big.Width
    h = big.Height
    rect = Rectangle(0, 0, w, h)
    gray = Bitmap(w, h, PixelFormat.Format24bppRgb)
    try:
        g = Graphics.FromImage(gray)
        ia = ImageAttributes()
        try:
            cm = ColorMatrix()
            third = 1.0 / 3.0
            for name in ("Matrix00", "Matrix01", "Matrix02", "Matrix10", "Matrix11", "Matrix12",
                         "Matrix20", "Matrix21", "Matrix22"):
                setattr(cm, name, third)
            ia.SetColorMatrix(cm)
            g.Clear(DrawColor.White)
            g.DrawImage(big, rect, 0, 0, w, h, GraphicsUnit.Pixel, ia)
        finally:
            ia.Dispose()
            g.Dispose()
        mask = Bitmap(w, h, PixelFormat.Format24bppRgb)
        g = Graphics.FromImage(mask)
        ia = ImageAttributes()
        try:
            ia.SetThreshold(INK_BLACK)
            g.Clear(DrawColor.White)
            g.DrawImage(gray, rect, 0, 0, w, h, GraphicsUnit.Pixel, ia)
        finally:
            ia.Dispose()
            g.Dispose()
    finally:
        gray.Dispose()
    return mask


def load_ink_map(path, crop, scale, offs=None, markers=None, debug_path=None):
    """Reads the exported image into an InkMap: keep only near-black pixels, shrink to the cell grid
    (grey = share of black pixels in the cell), copy the pixels out in one go and build the
    summed-area table."""
    big = Bitmap(path)
    mask = None
    try:
        frame = None
        aligned = "estimated"
        if markers:
            try:
                frame = marker_frame(markers, find_marker_pixels(big), big.Width, big.Height)
            except Exception:
                frame = None
            if frame is not None:
                aligned = "marks"
        if frame is None:
            frame = ink_frame(crop, big.Width, big.Height, offs, scale)
        if frame is None:
            return None
        mask = black_mask(big)
    finally:
        big.Dispose()
    small = None
    try:
        u0, v1, Wi, Hi = frame
        cell = scale * INK_CELL_MM / 304.8
        n = (Wi / cell) * (Hi / cell)
        if n > INK_MAX_CELLS:
            cell *= math.sqrt(n / float(INK_MAX_CELLS))
        cols = max(1, int(round(Wi / cell)))
        rows = max(1, int(round(Hi / cell)))
        small = Bitmap(cols, rows, PixelFormat.Format24bppRgb)
        g = Graphics.FromImage(small)
        try:
            g.Clear(DrawColor.White)
            g.InterpolationMode = InterpolationMode.HighQualityBilinear
            g.DrawImage(mask, Rectangle(0, 0, cols, rows))
        finally:
            g.Dispose()
    finally:
        mask.Dispose()
    try:
        data = small.LockBits(Rectangle(0, 0, cols, rows), ImageLockMode.ReadOnly, PixelFormat.Format24bppRgb)
        try:
            stride = data.Stride
            buf = System.Array.CreateInstance(System.Byte, stride * rows)
            Marshal.Copy(data.Scan0, buf, 0, stride * rows)
        finally:
            small.UnlockBits(data)
        if debug_path is not None:
            small.Save(debug_path)
    finally:
        small.Dispose()
    sat = sat_from_bytes(buf, stride, cols, rows)
    ink = InkMap(sat, cols, rows, u0, v1, Wi / cols, Hi / rows, debug_path)
    ink.aligned = aligned
    return ink


def snapshot_markers(view, R, U, crop, scale):
    """Draws four magenta crosses at known points of the crop (15% / 85% across and up) for the
    snapshot only. Finding them in the image gives its exact position and scale.
    Returns [(u, v, image column half, image row half)] for the crosses that could be drawn."""
    N = view.ViewDirection
    base = view.Origin
    try:
        sp = view.SketchPlane
        if sp is not None:
            base = sp.GetPlane().Origin
    except Exception:
        pass
    w0 = base.X * N.X + base.Y * N.Y + base.Z * N.Z
    arm = scale * MARK_MM / 304.8
    W = crop[2] - crop[0]
    H = crop[3] - crop[1]
    ogs = OverrideGraphicSettings()
    ogs.SetProjectionLineColor(RvtColor(255, 0, 255))
    ogs.SetProjectionLineWeight(MARK_WEIGHT)

    def world(u, v):
        return XYZ(R.X * u + U.X * v + N.X * w0, R.Y * u + U.Y * v + N.Y * w0, R.Z * u + U.Z * v + N.Z * w0)

    placed = []
    for fu, fv in ((0.15, 0.15), (0.85, 0.15), (0.15, 0.85), (0.85, 0.85)):
        u = crop[0] + fu * W
        v = crop[1] + fv * H
        ok = True
        for (a, b) in ((world(u - arm, v), world(u + arm, v)), (world(u, v - arm), world(u, v + arm))):
            try:
                dc = doc.Create.NewDetailCurve(view, Line.CreateBound(a, b))
                view.SetElementOverrides(dc.Id, ogs)
            except Exception:
                ok = False
        if ok:
            placed.append((u, v, 0 if fu < 0.5 else 1, 0 if fv > 0.5 else 1))
    return placed


def find_marker_pixels(big):
    """Centre (column, row) in full-size pixels of the magenta crosses in each quarter of the image:
    {(column half, row half): (px, py)}. Read from a nearest-pixel shrink, so pure colours survive."""
    w = big.Width
    h = big.Height
    f = max(1, int(math.ceil(math.sqrt(w * h / 250000.0))))
    pw = max(1, w // f)
    ph = max(1, h // f)
    probe = Bitmap(pw, ph, PixelFormat.Format24bppRgb)
    try:
        g = Graphics.FromImage(probe)
        try:
            g.Clear(DrawColor.White)
            g.InterpolationMode = InterpolationMode.NearestNeighbor
            g.DrawImage(big, Rectangle(0, 0, pw, ph))
        finally:
            g.Dispose()
        data = probe.LockBits(Rectangle(0, 0, pw, ph), ImageLockMode.ReadOnly, PixelFormat.Format24bppRgb)
        try:
            stride = data.Stride
            buf = System.Array.CreateInstance(System.Byte, stride * ph)
            Marshal.Copy(data.Scan0, buf, 0, stride * ph)
        finally:
            probe.UnlockBits(data)
    finally:
        probe.Dispose()
    acc = {}
    half_w = pw / 2.0
    half_h = ph / 2.0
    for j in range(ph):
        base = j * stride
        for i in range(pw):
            k = base + 3 * i
            if buf[k + 2] > 200 and buf[k] > 200 and buf[k + 1] < 90:      # B, G, R bytes: magenta
                key = (0 if i < half_w else 1, 0 if j < half_h else 1)
                a = acc.setdefault(key, [0.0, 0.0, 0])
                a[0] += i
                a[1] += j
                a[2] += 1
    out = {}
    sx = w / float(pw)
    sy = h / float(ph)
    for key, a in acc.items():
        if a[2] >= 3:
            out[key] = ((a[0] / a[2] + 0.5) * sx, (a[1] / a[2] + 0.5) * sy)
    return out


def marker_frame(markers, found, w, h):
    """Image position and scale from the crosses: px = au * u + bu, py = av * v + bv (rows run down).
    markers = [(u, v, column half, row half)], found = find_marker_pixels() result.
    Returns (u0, v1, Wi, Hi) like ink_frame, or None when too few crosses were found."""
    pairs = []
    for (u, v, qx, qy) in markers:
        hit = found.get((qx, qy))
        if hit is not None:
            pairs.append((u, v, hit[0], hit[1]))
    if len(pairs) < 2:
        return None

    def fit(xs, ys):
        n = float(len(xs))
        mx = sum(xs) / n
        my = sum(ys) / n
        sxx = sum([(x - mx) ** 2 for x in xs])
        if sxx < 1e-12:
            return None
        a = sum([(x - mx) * (y - my) for x, y in zip(xs, ys)]) / sxx
        return a, my - a * mx

    fu = fit([p[0] for p in pairs], [p[2] for p in pairs])
    fv = fit([p[1] for p in pairs], [p[3] for p in pairs])
    if fu is None or fv is None:
        return None
    au, bu = fu
    av, bv = fv
    if au <= 0 or av >= 0 or abs(-av / au - 1.0) > 0.03:     # pixels must be square, rows run down
        return None
    return (-bu / au, -bv / av, w / au, h / -av)


def build_ink_map(view, R, U, scale, hide_ids, tmp_dir):
    """Snapshot of the view as it prints, without the tags and text in hide_ids. Every change made for
    the snapshot sits in a TransactionGroup that is rolled back, so the model is left as it was.
    Returns an InkMap, or None when the image could not be lined up with the view."""
    tg = TransactionGroup(doc, "Auto Tag - drawing snapshot")
    tg.Start()
    path = None
    crop = None
    offs = None
    markers = []
    try:
        t = Transaction(doc, "Auto Tag - prepare snapshot")
        t.Start()
        try:
            prepare_snapshot(view, hide_ids)
            t.Commit()
        except Exception:
            t.RollBack()
            raise
        crop = crop_rect_uv(view, R, U)
        offs = annotation_offsets(view)
        t = Transaction(doc, "Auto Tag - alignment marks")
        t.Start()
        try:
            markers = snapshot_markers(view, R, U, crop, scale)
            t.Commit()
        except Exception:
            t.RollBack()
            markers = []
        path = export_view_png(view, scale, crop, tmp_dir)
    finally:
        tg.RollBack()
    if path is None:
        return None
    dbg = None
    if INK_DEBUG:
        dbg = Path.Combine(tmp_dir, "grid_{0}.png".format(eid_int(view.Id)))
    return load_ink_map(path, crop, scale, offs, markers, dbg)


def write_ink_debug(ink):
    """INK_DEBUG: the view's grid image with every placed tag outlined in red."""
    src_bmp = Bitmap(ink.debug_path)
    out = Bitmap(src_bmp)
    src_bmp.Dispose()
    g = Graphics.FromImage(out)
    pen = Pen(DrawColor.Red, 1)
    try:
        for r in ink.debug_rects:
            x0 = (r[0] - ink.u0) / ink.cu
            x1 = (r[2] - ink.u0) / ink.cu
            y0 = (ink.v1 - r[3]) / ink.cv
            y1 = (ink.v1 - r[1]) / ink.cv
            g.DrawRectangle(pen, int(x0), int(y0), max(1, int(x1 - x0)), max(1, int(y1 - y0)))
    finally:
        pen.Dispose()
        g.Dispose()
    out.Save(ink.debug_path.replace(".png", "_tags.png"))
    out.Dispose()


# ----------------------------------------------------------------------------
# Context awareness: thin out connected walls of the same type
# ----------------------------------------------------------------------------
def thin_walls(targets, tagged, rules_c, match_all, nth):
    """Walls that touch end-to-end form one chain (direction changes allowed). Walking along the
    chain, the first wall is tagged, then every Nth wall. Whenever the wall type changes, the new
    wall is tagged and the count starts again. Walls that are already tagged also restart the count.
    Returns the set of wall keys that should be skipped."""
    nodes = {}
    for e, li, xf in targets:
        key = (-1 if li is None else eid_int(li.Id), eid_int(e.Id))
        is_tagged = key in tagged
        try:
            if not is_tagged and rules_c and not elem_passes(e, rules_c, match_all):
                continue
            loc = e.Location
            if not isinstance(loc, LocationCurve):
                continue
            crv = loc.Curve
            p0 = crv.GetEndPoint(0)
            p1 = crv.GetEndPoint(1)
            if xf is not None:
                p0 = xf.OfPoint(p0)
                p1 = xf.OfPoint(p1)
            joins = set()
            for end in (0, 1):
                try:
                    for o in loc.get_ElementsAtJoin(end):
                        joins.add((key[0], eid_int(o.Id)))
                except Exception:
                    pass
            nodes[key] = {"type": (key[0], eid_int(e.GetTypeId())), "p": (p0, p1),
                          "tagged": is_tagged, "joins": joins}
        except Exception:
            continue
    if len(nodes) < 2:
        return set()

    # walls whose end points touch are connected even when Revit has no explicit join
    cell = 0.5
    buckets = {}
    for k, nd in nodes.items():
        for pt in nd["p"]:
            buckets.setdefault((int(math.floor(pt.X / cell)), int(math.floor(pt.Y / cell))), []).append((k, pt))
    for k, nd in nodes.items():
        for pt in nd["p"]:
            ci = int(math.floor(pt.X / cell))
            cj = int(math.floor(pt.Y / cell))
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    for (k2, pt2) in buckets.get((ci + di, cj + dj), ()):
                        if k2 == k or k2[0] != k[0]:
                            continue
                        d = math.sqrt((pt.X - pt2.X) ** 2 + (pt.Y - pt2.Y) ** 2 + (pt.Z - pt2.Z) ** 2)
                        if d < 0.1:
                            nd["joins"].add(k2)

    adj = {}
    for k, nd in nodes.items():
        adj[k] = set([j for j in nd["joins"] if j in nodes])
    for k in list(adj.keys()):
        for j in list(adj[k]):
            adj[j].add(k)

    def pos(k):
        return (nodes[k]["p"][0].X, nodes[k]["p"][0].Y)

    keep = set()
    seen = set()
    for k0 in sorted(nodes.keys()):
        if k0 in seen:
            continue
        comp = set([k0])
        stack = [k0]
        while stack:
            k = stack.pop()
            for j in adj[k]:
                if j not in comp:
                    comp.add(j)
                    stack.append(j)
        seen |= comp
        start = min(comp, key=lambda kk: (len(adj[kk]), pos(kk)))
        order = []
        visited = set()
        stack = [start]
        while stack:
            k = stack.pop()
            if k in visited:
                continue
            visited.add(k)
            order.append(k)
            nxt = sorted([j for j in adj[k] if j not in visited], key=pos, reverse=True)
            stack.extend(nxt)
        gap = nth - 1
        prev_type = None
        for k in order:
            if nodes[k]["type"] != prev_type:
                gap = nth - 1          # new wall type: tag this wall and start counting again
            prev_type = nodes[k]["type"]
            if nodes[k]["tagged"]:
                gap = 0
                keep.add(k)
            elif gap >= nth - 1:
                keep.add(k)
                gap = 0
            else:
                gap += 1
    return set([k for k in nodes if k not in keep])


# ----------------------------------------------------------------------------
# Tagging engine
# ----------------------------------------------------------------------------
def existing_tagged_keys(view):
    keys = set()
    try:
        for tag in FilteredElementCollector(doc, view.Id).OfClass(IndependentTag):
            try:
                for lid in tag.GetTaggedElementIds():
                    keys.add(link_key(lid))
            except Exception:
                try:
                    keys.add(link_key(tag.TaggedElementId))
                except Exception:
                    pass
    except Exception:
        pass
    try:
        for rt in FilteredElementCollector(doc, view.Id).OfCategory(
                BuiltInCategory.OST_RoomTags).WhereElementIsNotElementType():
            try:
                keys.add(link_key(rt.TaggedRoomId))
            except Exception:
                pass
    except Exception:
        pass
    return keys


def plan_z_range(view):
    try:
        vr = view.GetViewRange()

        def zl(plane):
            lvl = doc.GetElement(vr.GetLevelId(plane))
            if lvl is None:
                return None
            return lvl.Elevation + vr.GetOffset(plane)

        top = zl(PlanViewPlane.TopClipPlane)
        bot = zl(PlanViewPlane.ViewDepthPlane)
        if top is None:
            top = 1e9
        if bot is None:
            bot = -1e9
        return (bot, top)
    except Exception:
        return None


def linked_in_view(elem, view, xf, zr):
    """Linked element is at least partly inside the view: its box overlaps the plan's view range and,
    when the view is cropped, the crop region. Partly visible elements (long pipes, ducts, walls) count."""
    bb = elem.get_BoundingBox(None)
    if bb is None:
        return False
    pts = []
    for x in (bb.Min.X, bb.Max.X):
        for y in (bb.Min.Y, bb.Max.Y):
            for z in (bb.Min.Z, bb.Max.Z):
                pts.append(xf.OfPoint(XYZ(x, y, z)))
    zmin = min([q.Z for q in pts])
    zmax = max([q.Z for q in pts])
    if zr is not None and (zmax < zr[0] or zmin > zr[1]):
        return False
    try:
        if view.CropBoxActive:
            cb = view.CropBox
            inv = cb.Transform.Inverse
            lps = [inv.OfPoint(q) for q in pts]
            if (max([q.X for q in lps]) < cb.Min.X or min([q.X for q in lps]) > cb.Max.X or
                    max([q.Y for q in lps]) < cb.Min.Y or min([q.Y for q in lps]) > cb.Max.Y):
                return False
    except Exception:
        pass
    return True


def element_point(elem, view, xf, R, U, clip):
    """Point the tag belongs to: the location point or the middle of the location curve. When that point
    is outside the view's crop, it moves to the middle of the longest visible stretch of the curve, or
    to the visible part of the element's box. Linked curve elements with no visible stretch return None."""
    p = None
    curve = None
    loc = elem.Location
    if loc is not None:
        if isinstance(loc, LocationPoint):
            p = loc.Point
        elif isinstance(loc, LocationCurve):
            curve = loc.Curve
            p = curve.Evaluate(0.5, True)
    if p is None:
        bb = None
        if xf is None:
            bb = elem.get_BoundingBox(view)
        if bb is None:
            bb = elem.get_BoundingBox(None)
        if bb is None:
            return None
        p = XYZ((bb.Min.X + bb.Max.X) / 2.0, (bb.Min.Y + bb.Max.Y) / 2.0, (bb.Min.Z + bb.Max.Z) / 2.0)
    if xf is not None:
        p = xf.OfPoint(p)
    if clip is None:
        return p
    u, v = dot_uv(p, R, U)
    if rect_has(clip, u, v):
        return p
    if curve is not None:
        q = None
        try:
            pts = [xf.OfPoint(c) if xf is not None else c for c in curve.Tessellate()]
            q = visible_curve_point(pts, R, U, clip)
        except Exception:
            q = None
        if q is not None:
            return q
        if xf is not None:
            return None
    try:
        q = visible_box_point(elem, R, U, xf, clip, p)
        if q is not None:
            return q
    except Exception:
        pass
    return p


def set_leader_condition(rec, opts):
    """Set Attached/Free on an IndependentTag that already has a leader. A tag whose point was slid
    along its element (see separate_anchors) always gets a Free end at that point."""
    if rec["is_room"]:
        return
    tag = rec["tag"]
    try:
        if opts["cond"] == "Free" or rec.get("force_free"):
            tag.LeaderEndCondition = LeaderEndCondition.Free
            try:
                tag.SetLeaderEnd(rec["ref"], rec["p"])
            except Exception:
                pass
        else:
            tag.LeaderEndCondition = LeaderEndCondition.Attached
    except Exception:
        pass


def enable_leader(rec, opts):
    try:
        rec["tag"].HasLeader = True
    except Exception:
        return
    set_leader_condition(rec, opts)
    if rec.get("elbow") is not None and not rec["is_room"]:
        try:
            rec["tag"].SetLeaderElbow(rec["ref"], rec["elbow"])     # elbow on the line: straight leader
        except Exception:
            pass


def create_tag(view, cat, elem, link_inst, xf, opts, primary, R, U, smart, clip=None):
    """Creates one tag and returns a record dict (or None if the element can't be tagged here).
    In smart mode tags are created WITHOUT a leader so their bounding box is just the tag body;
    leaders are switched on afterwards (see run_tagging).
    Door tags start at the door centre and room tags at the room point; neither ever takes the
    global leader setting (rec["leader_mode"] = "none" until placement decides otherwise)."""
    p = element_point(elem, view, xf, R, U, clip)
    if p is None:
        return None
    is_door = bool(opts.get("door_center")) and cat["bic"] == BuiltInCategory.OST_Doors
    room_nat = bool(opts.get("room_inside")) and cat["bic"] == BuiltInCategory.OST_Rooms
    ou, ov = (0.0, 0.0) if (is_door or room_nat) else primary
    head = XYZ(p.X + R.X * ou + U.X * ov,
               p.Y + R.Y * ou + U.Y * ov,
               p.Z + R.Z * ou + U.Z * ov)
    add_leader = bool(opts["leader"]) and not smart and not is_door and not room_nat
    au, av = dot_uv(p, R, U)
    rec = {"p": p, "au": au, "av": av, "is_room": False, "is_door": is_door, "room_nat": room_nat,
           "moved": False, "elem": elem, "xf": xf,
           "leader_mode": "none" if (is_door or room_nat) else None}

    # Rooms use RoomTag (plan views only)
    if cat["bic"] == BuiltInCategory.OST_Rooms:
        if elem.Area <= 0:
            return None
        if link_inst is None:
            lid = LinkElementId(elem.Id)
        else:
            lid = LinkElementId(link_inst.Id, elem.Id)
        rt = doc.Create.NewRoomTag(lid, UV(head.X, head.Y), view.Id)
        rt.RoomTagType = doc.GetElement(cat["type_id"])
        try:
            rt.HasLeader = add_leader
        except Exception:
            pass
        rec["tag"] = rt
        rec["is_room"] = True
        return rec

    ref = Reference(elem)
    if link_inst is not None:
        ref = ref.CreateLinkReference(link_inst)
    tag = IndependentTag.Create(doc, cat["type_id"], view.Id, ref, add_leader, opts["orient"], head)
    rec["tag"] = tag
    rec["ref"] = ref
    if opts.get("own_ok"):
        rec["own"] = own_rect(elem, R, U, xf)
    if add_leader:
        set_leader_condition(rec, opts)
    return rec


# ----------------------------------------------------------------------------
# Empty tags: tags whose label has no value to show
# ----------------------------------------------------------------------------
_type_shows_text = {}         # tag type id (int) -> True once any tag of that type showed text
_existing_text_scanned = set()


def tag_text(tag):
    """Text the tag displays, or None when Revit cannot report it (e.g. some room tags)."""
    try:
        t = tag.TagText
    except Exception:
        return None
    return t if t is not None else u""


def is_blank_text(t):
    """A tag reads as empty when it shows nothing, or only Revit's '?' placeholders."""
    return t.replace(u"?", u"").strip() == u""


def scan_existing_tag_text(type_ids):
    """Look at tags already in the project for proof that a tag type has a label that shows text.
    Without that proof, an empty-looking tag may be a symbol-only tag and is kept."""
    todo = set([i for i in type_ids if i not in _type_shows_text and i not in _existing_text_scanned])
    if not todo:
        return
    _existing_text_scanned.update(todo)
    try:
        for t in FilteredElementCollector(doc).OfClass(IndependentTag):
            try:
                tid = eid_int(t.GetTypeId())
                if tid not in todo or tid in _type_shows_text:
                    continue
                txt = tag_text(t)
                if txt is not None and not is_blank_text(txt):
                    _type_shows_text[tid] = True
                    todo.discard(tid)
                    if not todo:
                        break
            except Exception:
                continue
    except Exception:
        pass


def delete_tag_record(rec, tally, per_cat):
    doc.Delete(rec["tag"].Id)
    tally["created"] -= 1
    tally["empty"] += 1
    name = rec.get("cat_name")
    if name in per_cat:
        per_cat[name] -= 1
        if per_cat[name] <= 0:
            del per_cat[name]


def drop_empty_tags(records, tally, per_cat, pending):
    """Deletes the new tags that show no value (parameter blank or missing). A tag type that has never
    shown text anywhere (this run or existing tags) might be a symbol-only tag: its empty tags go to
    `pending` and are decided at the end of the run. Returns the records that stay."""
    empty = []
    for rec in records:
        txt = tag_text(rec["tag"])
        if txt is None:
            continue
        if is_blank_text(txt):
            empty.append(rec)
        else:
            try:
                _type_shows_text[eid_int(rec["tag"].GetTypeId())] = True
            except Exception:
                pass
    if not empty:
        return records
    scan_existing_tag_text([eid_int(r["tag"].GetTypeId()) for r in empty])
    gone = set()
    for rec in empty:
        if _type_shows_text.get(eid_int(rec["tag"].GetTypeId())):
            try:
                delete_tag_record(rec, tally, per_cat)
                gone.add(id(rec))
            except Exception:
                pass
        else:
            pending.append(rec)
    return [r for r in records if id(r) not in gone]


def resolve_pending_empty(pending, tally, per_cat):
    """End of run: delete the undecided empty tags whose type showed text in a later view."""
    for rec in pending:
        try:
            if _type_shows_text.get(eid_int(rec["tag"].GetTypeId())):
                delete_tag_record(rec, tally, per_cat)
            else:
                tally["empty_kept"] += 1
        except Exception:
            continue


# ----------------------------------------------------------------------------
# Leader ends: two tags must not point at the same spot
# ----------------------------------------------------------------------------
ANCHOR_CLEAR_MM = 4.0      # two tag points closer than this (mm on sheet) count as "the same place"
ANCHOR_STEP_MM = 2.0       # step when sliding a tag point along its element
ANCHOR_END_MM = 4.0        # keep a slid tag point at least this far from the element's ends


def anchor_rank(rec):
    """Who keeps its tag point when two tags point at the same place (lower wins):
    0 doors (door tags stay centred), 1 rooms, 2 point-based elements, 3 curve-based elements.
    Only rank 3 can slide its point along its own element."""
    elem = rec["elem"]
    try:
        if rec["is_door"] or (elem.Category is not None and
                              elem.Category.BuiltInCategory == BuiltInCategory.OST_Doors):
            return 0
    except Exception:
        pass
    if rec["is_room"]:
        return 1
    try:
        if isinstance(elem.Location, LocationCurve):
            return 3
    except Exception:
        pass
    return 2


def curve_track(rec, R, U):
    """The element's location curve as a polyline: (points XYZ, points (u, v), cumulative lengths)."""
    crv = rec["elem"].Location.Curve
    xf = rec["xf"]
    pts = [xf.OfPoint(q) if xf is not None else q for q in crv.Tessellate()]
    uvs = [dot_uv(q, R, U) for q in pts]
    cum = [0.0]
    for i in range(len(uvs) - 1):
        cum.append(cum[-1] + math.hypot(uvs[i + 1][0] - uvs[i][0], uvs[i + 1][1] - uvs[i][1]))
    return pts, uvs, cum


def track_station(uvs, cum, u, v):
    """Distance along the polyline of the point nearest (u, v)."""
    best = None
    for i in range(len(uvs) - 1):
        a = uvs[i]
        b = uvs[i + 1]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((u - a[0]) * dx + (v - a[1]) * dy) / L2))
        px = a[0] + dx * t
        py = a[1] + dy * t
        d = (px - u) ** 2 + (py - v) ** 2
        if best is None or d < best[0]:
            best = (d, cum[i] + t * (cum[i + 1] - cum[i]))
    return best[1] if best is not None else 0.0


def track_point(pts, uvs, cum, s):
    """XYZ and (u, v) at distance s along the polyline."""
    for i in range(len(cum) - 1):
        if cum[i + 1] >= s or i == len(cum) - 2:
            L = cum[i + 1] - cum[i]
            t = 0.0 if L < 1e-12 else max(0.0, min(1.0, (s - cum[i]) / L))
            return (lerp_xyz(pts[i], pts[i + 1], t),
                    (uvs[i][0] + (uvs[i + 1][0] - uvs[i][0]) * t, uvs[i][1] + (uvs[i + 1][1] - uvs[i][1]) * t))
    return pts[0], uvs[0]


def leaderless_tag_rects(view, new_ids, R, U, margin):
    """Boxes (grown by margin) of the existing tags in the view that sit on their element without a
    leader: their body marks that spot as taken for other tags' points."""
    out = []
    colls = []
    try:
        colls.append(FilteredElementCollector(doc, view.Id).OfClass(IndependentTag))
    except Exception:
        pass
    try:
        colls.append(FilteredElementCollector(doc, view.Id).OfCategory(
            BuiltInCategory.OST_RoomTags).WhereElementIsNotElementType())
    except Exception:
        pass
    for coll in colls:
        for t in coll:
            try:
                if eid_int(t.Id) in new_ids or t.HasLeader:
                    continue
                bb = t.get_BoundingBox(view)
                if bb is not None:
                    r = bbox_rect(bb, R, U)
                    out.append((r[0] - margin, r[1] - margin, r[2] + margin, r[3] + margin))
            except Exception:
                continue
    return out


class AnchorIndex(object):
    """Tag points (the spot a tag belongs to) of this run, plus fixed blocked boxes. A point can move;
    its old entry is then ignored."""

    def __init__(self, cell, radius):
        self.grid = RectIndex(cell)
        self.owner = []
        self.dead = set()
        self.where = {}
        self.r = radius

    def add_static(self, rect):
        self.grid.add(rect)
        self.owner.append(None)

    def put(self, owner, u, v):
        old = self.where.get(owner)
        if old is not None:
            self.dead.add(old)
        self.where[owner] = len(self.owner)
        r = self.r
        self.grid.add((u - r, v - r, u + r, v + r))
        self.owner.append(owner)

    def busy(self, u, v, owner):
        for i in self.grid.query((u - 1e-4, v - 1e-4, u + 1e-4, v + 1e-4)):
            if i in self.dead or (owner is not None and self.owner[i] == owner):
                continue
            if rect_has(self.grid.rects[i], u, v):
                return True
        return False


def track_tangent(uvs, cum, s):
    """Unit direction (u, v) of the polyline at distance s."""
    n = len(cum) - 1
    for i in range(n):
        if cum[i + 1] >= s or i == n - 1:
            for k in list(range(i, n)) + list(range(i - 1, -1, -1)):
                du = uvs[k + 1][0] - uvs[k][0]
                dv = uvs[k + 1][1] - uvs[k][1]
                L = math.hypot(du, dv)
                if L > 1e-12:
                    return (du / L, dv / L)
            break
    return (1.0, 0.0)


def wall_half_width(elem):
    try:
        if elem.Category is not None and elem.Category.BuiltInCategory == BuiltInCategory.OST_Walls:
            return max(0.0, elem.Width / 2.0)
    except Exception:
        pass
    return 0.0


def curve_candidates(rec, R, U, w, h, r_start, step, rmax, pref, clip, anchors):
    """Tag spots for a curve element (wall, pipe, duct, beam ...): any point along the visible part of
    its location curve, with the tag straight out on either side, so the leader is short and square
    to the element. Order: shortest leader first, then the point nearest the tag's current point,
    preferred side first. Returns [(anchor u, anchor v, anchor XYZ, tag centre u, tag centre v)]."""
    try:
        pts, uvs, cum = curve_track(rec, R, U)
    except Exception:
        return []
    L = cum[-1]
    if L < 1e-9:
        return []
    end = min(L * 0.15, step)
    if L <= 2.0 * end:
        return []
    span = L - 2.0 * end
    ds = step
    if span / ds + 1 > CURVE_STATIONS_MAX:
        ds = span / float(CURVE_STATIONS_MAX - 1)
    stations = []
    s = end
    while s <= L - end + 1e-9:
        stations.append(s)
        s += ds
    s0 = track_station(uvs, cum, rec["au"], rec["av"])
    stations.sort(key=lambda st: abs(st - s0))
    owner = id(rec)
    spots = []
    for s in stations:
        q, (u, v) = track_point(pts, uvs, cum, s)
        if clip is not None and not rect_has(clip, u, v):
            continue
        if anchors.busy(u, v, owner):
            continue
        tu, tv = track_tangent(uvs, cum, s)
        a = math.degrees(math.atan2(tu, -tv)) % 360.0       # direction of the normal (-tv, tu)
        sides = [(-tv, tu, a), (tv, -tu, (a + 180.0) % 360.0)]
        sides.sort(key=lambda sd: ang_dist(sd[2], pref))
        spots.append((q, u, v, sides))
    dists = []
    d = r_start
    while d <= rmax + 1e-9 and len(dists) < 40:
        dists.append(d)
        d += step
    out = []
    for d in dists:
        for (q, u, v, sides) in spots:
            for (nu, nv, a) in sides:
                e = d + abs(nu) * w / 2.0 + abs(nv) * h / 2.0      # tag edge d away from the curve
                out.append((u, v, q, u + nu * e, v + nv * e))
    return out


def separate_anchors(view, records, opts, R, U, scale, clip):
    """When a new tag would point at the same place as another tag (a new one, or an existing tag
    without a leader such as a door tag in the door centre), the lower-priority tag's point slides
    along its own element (walls, pipes, ducts, beams ...) to the nearest free spot. Doors never move.
    The tag head moves with its point, and a leader on a slid tag uses a Free end at the new point.
    Returns the number of tags whose point was moved."""
    r_pt = scale * ANCHOR_CLEAR_MM / 304.8
    margin = scale * 2.0 / 304.8                       # breathing room around tag bodies
    zone = RectIndex(scale * 10.0 / 304.8)

    def add_point(u, v):
        zone.add((u - r_pt, v - r_pt, u + r_pt, v + r_pt))

    def busy(u, v):
        return zone.overlap((u - 1e-4, v - 1e-4, u + 1e-4, v + 1e-4)) > 0.0

    # existing tags that sit on their element (no leader): their body marks the spot as taken
    new_ids = set([eid_int(r["tag"].Id) for r in records])
    for r in leaderless_tag_rects(view, new_ids, R, U, margin):
        zone.add(r)

    # new tags that keep their point: doors, rooms, point-based elements
    sliders = []
    for rec in records:
        rank = anchor_rank(rec)
        if rank == 3:
            sliders.append(rec)
            continue
        add_point(rec["au"], rec["av"])
        if rec.get("is_door") or rec.get("room_nat"):          # tag body sits on its own point
            try:
                bb = rec["tag"].get_BoundingBox(view)
                if bb is not None:
                    r = bbox_rect(bb, R, U)
                    zone.add((r[0] - margin, r[1] - margin, r[2] + margin, r[3] + margin))
            except Exception:
                pass

    shifted = 0
    ds = scale * ANCHOR_STEP_MM / 304.8
    for rec in sliders:
        au = rec["au"]
        av = rec["av"]
        if not busy(au, av):
            add_point(au, av)
            continue
        found = None
        try:
            pts, uvs, cum = curve_track(rec, R, U)
            L = cum[-1]
            end = min(L * 0.15, scale * ANCHOR_END_MM / 304.8)
            if L > 2 * end + 1e-6:
                s0 = track_station(uvs, cum, au, av)
                n = min(int(L / ds) + 1, 400)
                for k in range(1, n + 1):
                    for sign in (1.0, -1.0):
                        s = s0 + sign * k * ds
                        if s < end or s > L - end:
                            continue
                        q, (u, v) = track_point(pts, uvs, cum, s)
                        if clip is not None and not rect_has(clip, u, v):
                            continue
                        if not busy(u, v):
                            found = (q, u, v)
                            break
                    if found is not None:
                        break
        except Exception:
            found = None
        if found is None:
            add_point(au, av)                                   # nowhere better on the element
            continue
        q, u, v = found
        du = u - au
        dv = v - av
        try:
            head = rec["tag"].TagHeadPosition
            rec["tag"].TagHeadPosition = XYZ(head.X + R.X * du + U.X * dv,
                                             head.Y + R.Y * du + U.Y * dv,
                                             head.Z + R.Z * du + U.Z * dv)
        except Exception:
            pass
        rec["p"] = q
        rec["au"] = u
        rec["av"] = v
        rec["force_free"] = True
        try:
            if rec["tag"].HasLeader:
                set_leader_condition(rec, opts)
        except Exception:
            pass
        add_point(u, v)
        shifted += 1
    return shifted


def room_label(room):
    try:
        num = room.Number or u""
    except Exception:
        num = u""
    try:
        p = room.get_Parameter(BuiltInParameter.ROOM_NAME)
        name = p.AsString() if p is not None else u""
    except Exception:
        name = u""
    return (u"{0} {1}".format(num, name or u"")).strip() or u"(unnamed room)"


def room_inside_spot(rec, w, h, du, dv, pad, index, geo, leaders, R, U, clip, step, extra=None):
    """Leader-free spot for a room tag, inside its own room. Candidates are the location point first,
    then a grid over the visible part of the room, nearest first. Every candidate other than the
    location point must have the whole tag inside the room.
    - The nearest clash-free spot wins (no tags / text on it, solid elements at most touching it).
    - Without one, the spot with the least clutter that is still readable is used.
    Returns (cu, cv, body_cost) for the tag CENTRE, or None when nothing readable fits in the room
    (the caller then pulls the tag out with a leader)."""
    room = rec["elem"]
    xf = rec["xf"]
    p = rec["p"]
    au = rec["au"]
    av = rec["av"]
    tag_area = max(w * h, 1e-9)
    rbb = room.get_BoundingBox(None)
    if rbb is None:
        return None
    zmid = (rbb.Min.Z + rbb.Max.Z) / 2.0                 # in the room's own document
    inv = xf.Inverse if xf is not None else None
    area = bbox_rect(rbb, R, U, xf)
    if clip is not None:
        area = (max(area[0], clip[0]), max(area[1], clip[1]), min(area[2], clip[2]), min(area[3], clip[3]))

    c0u = au + du
    c0v = av + dv
    cands = []
    lo_u = area[0] + w / 2.0
    hi_u = area[2] - w / 2.0
    lo_v = area[1] + h / 2.0
    hi_v = area[3] - h / 2.0
    if hi_u >= lo_u and hi_v >= lo_v:
        span = (hi_u - lo_u) * (hi_v - lo_v)
        sp = max(step, math.sqrt(span / float(ROOM_MAX_CANDIDATES))) if span > 0 else step
        nu = int(math.floor((hi_u - lo_u) / sp)) + 1
        nv = int(math.floor((hi_v - lo_v) / sp)) + 1
        ou0 = lo_u + ((hi_u - lo_u) - (nu - 1) * sp) / 2.0  # centre the grid in the room
        ov0 = lo_v + ((hi_v - lo_v) - (nv - 1) * sp) / 2.0
        for i in range(nu):
            for j in range(nv):
                cands.append((ou0 + i * sp, ov0 + j * sp))
        cands.sort(key=lambda c: (c[0] - c0u) ** 2 + (c[1] - c0v) ** 2)
    cands.insert(0, (c0u, c0v))

    def to_room_doc(u, v):
        q = XYZ(p.X + R.X * (u - au) + U.X * (v - av),
                p.Y + R.Y * (u - au) + U.Y * (v - av),
                p.Z + R.Z * (u - au) + U.Z * (v - av))
        if inv is not None:
            q = inv.OfPoint(q)
        return XYZ(q.X, q.Y, zmid)

    def inside_room(cu, cv):
        iu = w * 0.4
        iv = h * 0.4
        for (u, v) in ((cu, cv), (cu - iu, cv - iv), (cu + iu, cv - iv), (cu - iu, cv + iv), (cu + iu, cv + iv)):
            try:
                if not room.IsPointInRoom(to_room_doc(u, v)):
                    return False
            except Exception:
                return False
        return True

    why = {"tried": 0, "outside": 0, "tags": 0, "ink": 0}
    rec["room_why"] = why
    best = None
    for k, (cu, cv) in enumerate(cands):
        r = (cu - w / 2.0, cv - h / 2.0, cu + w / 2.0, cv + h / 2.0)
        rp = (r[0] - pad, r[1] - pad, r[2] + pad, r[3] + pad)
        why["tried"] += 1
        tcov = index.overlap(rp)
        if extra is not None:
            tcov += extra.overlap(rp)
        tcov /= tag_area
        if tcov >= ROOM_BLOCK_TAG:
            why["tags"] += 1
            continue
        gcov = geo.cover(r) if geo is not None else 0.0
        if gcov >= ROOM_BLOCK_GEO:
            why["ink"] += 1
            continue
        lhit = leaders.through_rect(r)
        if k > 0 and not inside_room(cu, cv):
            why["outside"] += 1
            continue
        body = tcov * 1000.0 + gcov + lhit * TAG_ON_LEADER
        if tcov <= ROOM_CLASH_TAG and gcov <= ROOM_CLASH_GEO and lhit == 0:
            return (cu, cv, body)                         # nearest clash-free spot
        score = tcov * 10.0 + gcov + lhit * 0.5
        if best is None or score < best[0]:
            best = (score, cu, cv, body)
    if best is not None:
        return best[1:]
    return None


def place_records(view, records, index, ink, swings, opts, R, U, scale, tally, clip=None,
                  room_geo=None, room_extra=None):
    """Greedy overlap avoidance. Tags are measured at their created positions, then moved to the
    best candidate position (rings around the element, preferred side first).
    - Door tags are processed first. At the door centre only other TAGS / TEXT count (the drawing
      is ignored there). Only if that spot is blocked do they search for clear space, and
      then they get a leader.
    - Room tags (processed right after doors, before the flexible tags) never get a leader while they
      fit inside their room: on the location point if nothing clashes there, otherwise on the
      nearest clash-free spot inside the room, otherwise on the least cluttered readable spot inside
      the room. Only when no readable spot exists in the room (small or packed room) is the tag
      pulled out with a leader. Door swings do not count for these decisions.
    - Everything else avoids the ink map (everything already drawn in the view) and door swings.
    - Tags on walls, pipes, ducts, beams and other curve elements (plan views) are not tied to the
      element's middle: the tag may sit next to any point along the element, straight out from it,
      shortest leader first. A moved point gets a Free leader end there and a straight leader.
    - Leaders: every leader placed in this run is kept as a straight segment. A tag sitting on an
      earlier leader, a leader running through another tag or annotation, and two leaders crossing
      all add cost, so the search prefers spots with clean leaders.
    A tag counts as "moved" only when a candidate other than its first position was chosen, and as
    "crowded" only when its body still overlaps something (leader crossings alone do not count)."""
    pad = scale * opts["pad_mm"] / 304.8
    pref = SIDE_ANGLE.get(opts["side"], 45)
    rmax_user = scale * opts["search_mm"] / 304.8
    r0_global = (scale * opts["leader_mm"] / 304.8) if opts["leader"] else 0.0
    always_lead = bool(opts["leader"])
    auto_lead = bool(opts["auto_leader"])
    leaders = LeaderIndex(scale * 10.0 / 304.8)
    curve_ok = isinstance(view, ViewPlan)
    anchors = AnchorIndex(scale * 10.0 / 304.8, scale * ANCHOR_CLEAR_MM / 304.8)
    new_ids = set([eid_int(r["tag"].Id) for r in records])
    for r in leaderless_tag_rects(view, new_ids, R, U, scale * 2.0 / 304.8):
        anchors.add_static(r)
    for r in records:
        anchors.put(id(r), r["au"], r["av"])
    records.sort(key=lambda r: (0 if r["is_door"] else (1 if r.get("room_nat") else 2),
                                -round(r["av"], 3), r["au"]))

    for rec in records:
        tag = rec["tag"]
        try:
            bb = tag.get_BoundingBox(view)
            if bb is None:
                continue
            rect = bbox_rect(bb, R, U)
            head = tag.TagHeadPosition
            hu, hv = dot_uv(head, R, U)
            w = rect[2] - rect[0]
            h = rect[3] - rect[1]
            du = (rect[0] + rect[2]) / 2.0 - hu      # tag centre relative to its head
            dv = (rect[1] + rect[3]) / 2.0 - hv
            step = max(scale * 4.0 / 304.8, 0.5 * min(w, h))
            tag_area = max(w * h, 1e-9)
            au = rec["au"]
            av = rec["av"]
            key = rec.get("key")
            ign = set([key]) if (opts["own_ok"] and key is not None and not rec["is_door"]) else None
            own = rec.get("own") if ign else None

            def cost_xy(a_u, a_v, cu, cv, use_geo, lead):
                """Cost of the tag centred at (cu, cv) with its point at (a_u, a_v)."""
                test = (cu - w / 2.0 - pad, cv - h / 2.0 - pad, cu + w / 2.0 + pad, cv + h / 2.0 + pad)
                body = (index.overlap(test) / tag_area) * 1000.0
                if use_geo:
                    if ink is not None:
                        cov = ink.cover(test, own)
                        if cov > INK_IGNORE:
                            body += INK_TOUCH + cov * INK_WEIGHT
                    if swings is not None:
                        body += swings.hits(test, ign)
                body += leaders.through_rect(test) * TAG_ON_LEADER
                c = body
                if lead:
                    c += rects_on_segment(index, (a_u, a_v), (cu, cv)) * LEADER_THROUGH_TAG
                    c += leaders.crossings((a_u, a_v), (cu, cv)) * LEADER_CROSS_LEADER
                return c, body

            def cost_at(ou, ov, use_geo, lead):
                cu = au + ou + du
                cv = av + ov + dv
                c, body = cost_xy(au, av, cu, cv, use_geo, lead)
                return c, cu, cv, body

            def search(cands, first_ignores_geo, lead_of):
                best = None
                for i, (ou, ov) in enumerate(cands):
                    c, cu, cv, body = cost_at(ou, ov, not (first_ignores_geo and i == 0), lead_of(i))
                    if best is None or c < best[5] - 1e-12:
                        best = (i, ou, ov, cu, cv, c, body)
                    if c <= 1e-12:
                        break
                return best

            moved_flag = False
            will_lead = False
            if rec.get("room_nat"):
                spot = None
                try:
                    spot = room_inside_spot(rec, w, h, du, dv, pad, index, room_geo, leaders, R, U, clip,
                                            step, room_extra)
                except Exception:
                    spot = None
                if spot is not None:
                    cu, cv, body = spot                             # inside the room, no leader
                    ou = cu - du - au
                    ov = cv - dv - av
                    chosen = (0, ou, ov, cu, cv, body, body)
                    rec["leader_mode"] = "none"
                    rec["room_moved"] = (ou * ou + ov * ov) > 1e-8
                    moved_flag = rec["room_moved"]
                else:
                    rec["leader_mode"] = "force"                    # unreadable: pull out with a leader
                    why = rec.get("room_why")
                    if why is not None and len(tally["room_notes"]) < 8:
                        tally["room_notes"].append(
                            u"  {0} ({1}): {2} spots tried - {3} outside the room, {4} on tags/text, "
                            u"{5} on model elements".format(room_label(rec["elem"]), view.Name, why["tried"],
                                                      why["outside"], why["tags"], why["ink"]))
                    r0b = max(r0_global, step)
                    chosen = search(candidate_offsets(pref, r0b, step, max(rmax_user, r0b)), False,
                                    lambda i: True)
                    moved_flag = True
                    will_lead = True
            elif rec["is_door"]:
                chosen = search(candidate_offsets(pref, 0.0, step, rmax_user), True, lambda i: i > 0)
                moved_flag = chosen[0] > 0
                rec["leader_mode"] = "force" if moved_flag else "none"
                will_lead = moved_flag
            elif curve_ok and anchor_rank(rec) == 3:
                r_start = r0_global if always_lead else scale * 2.0 / 304.8
                r_start += wall_half_width(rec["elem"])
                cands = [(au, av, None, (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)]
                cands += curve_candidates(rec, R, U, w, h, r_start, step, max(rmax_user, r_start + step),
                                          pref, clip, anchors)
                best = None
                for i, (a_u, a_v, a_p, c_u, c_v) in enumerate(cands):
                    lead = always_lead or (i > 0 and auto_lead)
                    c, body_c = cost_xy(a_u, a_v, c_u, c_v, True, lead)
                    if best is None or c < best[0] - 1e-12:
                        best = (c, i, a_u, a_v, a_p, c_u, c_v, body_c)
                    if c <= 1e-12:
                        break
                c, i_c, a_u, a_v, a_p, c_u, c_v, body_c = best
                if a_p is not None and (a_u - au) ** 2 + (a_v - av) ** 2 > 1e-10:
                    rec["p"] = a_p
                    rec["au"] = a_u
                    rec["av"] = a_v
                    rec["force_free"] = True
                    au = a_u
                    av = a_v
                    tally["curve_slid"] += 1
                anchors.put(id(rec), au, av)
                moved_flag = i_c > 0
                will_lead = always_lead or (moved_flag and auto_lead)
                if will_lead and a_p is not None:
                    p = rec["p"]
                    mu = (c_u - au) * 0.5
                    mv = (c_v - av) * 0.5
                    rec["elbow"] = XYZ(p.X + R.X * mu + U.X * mv,
                                       p.Y + R.Y * mu + U.Y * mv,
                                       p.Z + R.Z * mu + U.Z * mv)
                chosen = (i_c, c_u - du - au, c_v - dv - av, c_u, c_v, c, body_c)
            else:
                chosen = search(candidate_offsets(pref, r0_global, step, max(rmax_user, r0_global)), False,
                                lambda i: always_lead or (i > 0 and auto_lead))
                moved_flag = chosen[0] > 0
                will_lead = always_lead or (moved_flag and auto_lead)

            i_best, ou, ov, cu, cv, cost, body = chosen
            dhu = (au + ou) - hu
            dhv = (av + ov) - hv
            if dhu * dhu + dhv * dhv > 1e-8:
                tag.TagHeadPosition = XYZ(head.X + R.X * dhu + U.X * dhv,
                                          head.Y + R.Y * dhu + U.Y * dhv,
                                          head.Z + R.Z * dhu + U.Z * dhv)
            if moved_flag:
                tally["moved"] += 1
            rec["moved"] = moved_flag
            if body > 1e-9:
                tally["crowded"] += 1
            index.add((cu - w / 2.0, cv - h / 2.0, cu + w / 2.0, cv + h / 2.0))
            if (rec["is_door"] or rec.get("room_nat")) and not will_lead:
                anchors.add_static((cu - w / 2.0, cv - h / 2.0, cu + w / 2.0, cv + h / 2.0))
            if ink is not None and ink.debug_path is not None:
                ink.debug_rects.append((cu - w / 2.0, cv - h / 2.0, cu + w / 2.0, cv + h / 2.0))
            if will_lead:
                leaders.add((au, av), (cu, cv))
        except Exception:
            continue


def tag_view(view, cats, opts, links, cat_rules, tally, per_cat, errs, pending_empty, tmp_dir,
             obs_links=None):
    """Tags one view. The drawing snapshot runs first (in its own rolled-back TransactionGroup), then
    every tag of the view is created and placed in one transaction."""
    smart = bool(opts["smart"])
    tagged = existing_tagged_keys(view)
    is_plan = isinstance(view, ViewPlan)
    scale = view.Scale if view.Scale > 0 else 1
    R = view.RightDirection
    U = view.UpDirection
    clip = view_clip_rect(view, R, U, scale)
    pref = SIDE_ANGLE.get(opts["side"], 45)
    if opts["leader"]:
        r0 = scale * opts["leader_mm"] / 304.8
        rad = math.radians(pref)
        primary = (r0 * math.cos(rad), r0 * math.sin(rad))
    else:
        primary = (0.0, 0.0)
    use_links = bool(links) and view.ViewType in LINK_PLAN_TYPES
    zr = plan_z_range(view) if use_links else None

    index = None
    ink = None
    swings = None
    if smart:
        index = RectIndex(scale * 10.0 / 304.8)
        rects, hide_ids = collect_obstacles(view, R, U)
        for r in rects:
            index.add(r)
        try:
            ink = build_ink_map(view, R, U, scale, hide_ids, tmp_dir)
        except Exception as ex:
            ink = None
            msg = u"Drawing check skipped: {0}".format(str(ex).split("\n")[0][:90])
            errs[msg] = errs.get(msg, 0) + 1
        if ink is None:
            tally["no_ink"] += 1
        elif ink.aligned == "marks":
            tally["ink_marks"] += 1
        else:
            tally["ink_estimated"] += 1
        if is_plan:
            swings = collect_door_swings(view, R, U, scale)

    # Room tags keep the original placement logic: element shapes and annotation boxes, not the ink map
    room_geo = None
    room_extra = None
    if smart and is_plan and opts.get("room_inside") and \
            any([c["bic"] == BuiltInCategory.OST_Rooms for c in cats]):
        room_geo = ShapeIndex(scale * 10.0 / 304.8)
        collect_geometry(view, R, U, obs_links or [], room_geo, plan_z_range(view), scale)
        room_extra = room_annotation_rects(view, R, U, scale)

    t = Transaction(doc, "Auto Tag")
    t.Start()
    try:
        records = []
        for c in cats:
            is_room = (c["bic"] == BuiltInCategory.OST_Rooms)
            if is_room and not is_plan:
                continue
            rules_c = cat_rules[c["name"]]
            targets = []
            for e in FilteredElementCollector(doc, view.Id).OfCategory(
                    c["bic"]).WhereElementIsNotElementType():
                targets.append((e, None, None))
            if use_links:
                for li, ld, xf in links:
                    try:
                        if li.IsHidden(view):
                            continue
                    except Exception:
                        pass
                    for e in FilteredElementCollector(ld).OfCategory(
                            c["bic"]).WhereElementIsNotElementType():
                        if linked_in_view(e, view, xf, zr):
                            targets.append((e, li, xf))

            thinned = set()
            if c["bic"] == BuiltInCategory.OST_Walls and opts["thin"] and opts["nth"] >= 2:
                thinned = thin_walls(targets, tagged, rules_c, opts["match_all"], opts["nth"])

            for e, li, xf in targets:
                if li is None:
                    key = (-1, eid_int(e.Id))
                else:
                    key = (eid_int(li.Id), eid_int(e.Id))
                if key in tagged:
                    tally["skipped"] += 1
                    continue
                if key in thinned:
                    tally["thinned"] += 1
                    continue
                if rules_c and not elem_passes(e, rules_c, opts["match_all"]):
                    tally["excluded"] += 1
                    continue
                try:
                    rec = create_tag(view, c, e, li, xf, opts, primary, R, U, smart, clip)
                    if rec is not None:
                        rec["key"] = key
                        rec["cat_name"] = c["name"]
                        if rec["is_door"]:
                            rec["host"] = host_key_of(e, li)
                        tagged.add(key)
                        records.append(rec)
                        tally["created"] += 1
                        per_cat[c["name"]] = per_cat.get(c["name"], 0) + 1
                except Exception as ex:
                    tally["failed"] += 1
                    msg = str(ex).split("\n")[0][:110]
                    errs[msg] = errs.get(msg, 0) + 1

        if records:
            try:
                doc.Regenerate()
            except Exception:
                pass
            if opts["skip_empty"]:
                records = drop_empty_tags(records, tally, per_cat, pending_empty)
            tally["anchors"] += separate_anchors(view, records, opts, R, U, scale, clip)

        if smart and records:
            try:
                doc.Regenerate()
            except Exception:
                pass
            place_records(view, records, index, ink, swings, opts, R, U, scale, tally, clip,
                          room_geo, room_extra)
            for rec in records:
                mode = rec.get("leader_mode")
                if mode == "force":
                    enable_leader(rec, opts)
                elif mode == "none":
                    pass
                elif opts["leader"] or (rec["moved"] and opts["auto_leader"]):
                    enable_leader(rec, opts)
                if rec["is_door"]:
                    tally["doors_moved" if mode == "force" else "doors_center"] += 1
                elif rec["room_nat"]:
                    if mode == "force":
                        tally["rooms_leader"] += 1
                    elif rec.get("room_moved"):
                        tally["rooms_moved"] += 1
                    else:
                        tally["rooms_inside"] += 1
        t.Commit()
    except Exception:
        t.RollBack()
        raise

    if ink is not None and ink.debug_path is not None:
        try:
            write_ink_debug(ink)
        except Exception:
            pass


def run_tagging(views, cats, opts):
    """All views in one TransactionGroup, so the whole run is a single undo. A view that fails is
    rolled back on its own and the run carries on with the next view."""
    tally = {"created": 0, "skipped": 0, "failed": 0, "views": 0,
             "excluded": 0, "moved": 0, "crowded": 0, "thinned": 0, "doors_center": 0, "doors_moved": 0,
             "rooms_inside": 0, "rooms_moved": 0, "rooms_leader": 0,
             "empty": 0, "empty_kept": 0, "anchors": 0, "no_ink": 0, "curve_slid": 0,
             "room_notes": [], "ink_marks": 0, "ink_estimated": 0}
    per_cat = {}
    errs = {}
    pending_empty = []

    cat_rules = {}
    for c in cats:
        cat_rules[c["name"]] = [r for r in opts["rules"] if r["cat"] is None or r["cat"] == c["name"]]

    links = []
    if opts["linked"]:
        for li in FilteredElementCollector(doc).OfClass(RevitLinkInstance):
            ld = li.GetLinkDocument()
            if ld is not None:
                links.append((li, ld, li.GetTotalTransform()))

    # every loaded link counts as an obstacle source for room tags (plan views), as in the original
    obs_links = []
    if opts["smart"] and opts.get("room_inside"):
        for li in FilteredElementCollector(doc).OfClass(RevitLinkInstance):
            ld = li.GetLinkDocument()
            if ld is not None:
                obs_links.append((li, ld, li.GetTotalTransform()))

    tmp_dir = None
    if opts["smart"]:
        tmp_dir = Path.Combine(Path.GetTempPath(), "B95_AutoTag_" + System.Guid.NewGuid().ToString("N")[:8])
        Directory.CreateDirectory(tmp_dir)

    tg = TransactionGroup(doc, "Auto Tag")
    tg.Start()
    try:
        for view in views:
            tally["views"] += 1
            keep_tally = dict(tally)
            keep_cat = dict(per_cat)
            keep_pending = len(pending_empty)
            keep_notes = len(tally["room_notes"])
            try:
                tag_view(view, cats, opts, links, cat_rules, tally, per_cat, errs, pending_empty, tmp_dir,
                         obs_links)
            except Exception as vex:
                tally.clear()
                tally.update(keep_tally)
                per_cat.clear()
                per_cat.update(keep_cat)
                del pending_empty[keep_pending:]
                del tally["room_notes"][keep_notes:]
                msg = u"View '{0}' not tagged: {1}".format(view.Name, str(vex).split("\n")[0][:90])
                errs[msg] = errs.get(msg, 0) + 1
        if opts["skip_empty"] and pending_empty:
            t = Transaction(doc, "Auto Tag - empty tags")
            t.Start()
            try:
                resolve_pending_empty(pending_empty, tally, per_cat)
                t.Commit()
            except Exception:
                t.RollBack()
                raise
        tg.Assimilate()
    except Exception:
        tg.RollBack()
        raise
    finally:
        if tmp_dir is not None and not INK_DEBUG:
            try:
                Directory.Delete(tmp_dir, True)
            except Exception:
                pass
    return tally, per_cat, errs, (tmp_dir if INK_DEBUG else None)


# ----------------------------------------------------------------------------
# UI (WPF, inline XAML) - IBM Carbon palette
# ----------------------------------------------------------------------------
STYLES = r"""
    <Style TargetType="Button">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Background" Value="#393939"/>
      <Setter Property="Padding" Value="14,7"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" CornerRadius="4" Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="{TemplateBinding HorizontalContentAlignment}" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True"><Setter TargetName="bd" Property="Opacity" Value="0.85"/></Trigger>
              <Trigger Property="IsEnabled" Value="False"><Setter TargetName="bd" Property="Opacity" Value="0.4"/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <Style x:Key="RadioToggle" TargetType="ToggleButton">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ToggleButton">
            <Border x:Name="bd" Background="#393939" CornerRadius="4" Padding="14,7" Margin="0,0,6,0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#F1C21B"/>
                <Setter Property="Foreground" Value="#161616"/>
              </Trigger>
              <Trigger Property="IsMouseOver" Value="True"><Setter TargetName="bd" Property="Opacity" Value="0.85"/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <Style TargetType="TextBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="CaretBrush" Value="#F4F4F4"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="TextBox">
            <Border x:Name="bd" Background="#393939" BorderBrush="#525252" BorderThickness="1" CornerRadius="4" Padding="8,5">
              <ScrollViewer x:Name="PART_ContentHost"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsEnabled" Value="False"><Setter TargetName="bd" Property="Opacity" Value="0.45"/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <Style TargetType="CheckBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="CheckBox">
            <StackPanel x:Name="sp" Orientation="Horizontal" Background="Transparent">
              <Border x:Name="bx" Width="16" Height="16" CornerRadius="4" Background="#393939"
                      BorderBrush="#525252" BorderThickness="1" VerticalAlignment="Center">
                <Path x:Name="ck" Data="M3,7.5 L6,10.5 L12,3.5" Stroke="#161616" StrokeThickness="2"
                      Stretch="None" Visibility="Collapsed"/>
              </Border>
              <ContentPresenter Margin="8,0,0,0" VerticalAlignment="Center"/>
            </StackPanel>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="bx" Property="Background" Value="#F1C21B"/>
                <Setter TargetName="bx" Property="BorderBrush" Value="#F1C21B"/>
                <Setter TargetName="ck" Property="Visibility" Value="Visible"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False"><Setter TargetName="sp" Property="Opacity" Value="0.45"/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <Style TargetType="ComboBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="MinHeight" Value="28"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ComboBox">
            <Grid x:Name="gr">
              <ToggleButton IsChecked="{Binding Path=IsDropDownOpen, Mode=TwoWay, RelativeSource={RelativeSource TemplatedParent}}"
                            ClickMode="Press" Focusable="False">
                <ToggleButton.Template>
                  <ControlTemplate TargetType="ToggleButton">
                    <Border Background="#393939" BorderBrush="#525252" BorderThickness="1" CornerRadius="4"/>
                  </ControlTemplate>
                </ToggleButton.Template>
              </ToggleButton>
              <ContentPresenter Margin="10,0,26,0" VerticalAlignment="Center" HorizontalAlignment="Left"
                                IsHitTestVisible="False" Content="{TemplateBinding SelectionBoxItem}"/>
              <Path Data="M0,0 L4,4 L8,0" Stroke="#A8A8A8" StrokeThickness="1.5" HorizontalAlignment="Right"
                    VerticalAlignment="Center" Margin="0,0,10,0" IsHitTestVisible="False"/>
              <Popup IsOpen="{TemplateBinding IsDropDownOpen}" Placement="Bottom" AllowsTransparency="True" Focusable="False">
                <Border Background="#262626" BorderBrush="#525252" BorderThickness="1" CornerRadius="4"
                        MinWidth="{Binding Path=ActualWidth, RelativeSource={RelativeSource TemplatedParent}}" MaxHeight="280">
                  <ScrollViewer><StackPanel IsItemsHost="True"/></ScrollViewer>
                </Border>
              </Popup>
            </Grid>
            <ControlTemplate.Triggers>
              <Trigger Property="IsEnabled" Value="False"><Setter TargetName="gr" Property="Opacity" Value="0.45"/></Trigger>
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
            <Border x:Name="bd" Background="Transparent" Padding="8,5" CornerRadius="4" Margin="2">
              <ContentPresenter/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsHighlighted" Value="True"><Setter TargetName="bd" Property="Background" Value="#525252"/></Trigger>
              <Trigger Property="IsSelected" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#F1C21B"/>
                <Setter Property="Foreground" Value="#161616"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <Style TargetType="ScrollBar">
      <Setter Property="Width" Value="8"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ScrollBar">
            <Track x:Name="PART_Track" IsDirectionReversed="True">
              <Track.Thumb>
                <Thumb>
                  <Thumb.Template>
                    <ControlTemplate TargetType="Thumb"><Border Background="#525252" CornerRadius="4"/></ControlTemplate>
                  </Thumb.Template>
                </Thumb>
              </Track.Thumb>
            </Track>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
"""

MAIN_XAML = r"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Auto Tag" Width="1020" Height="890" MinWidth="900" MinHeight="740"
        WindowStartupLocation="CenterScreen" Background="#161616" Foreground="#F4F4F4"
        FontFamily="Segoe UI" FontSize="13" ShowInTaskbar="False">
  <Window.Resources>
<!--STYLES-->
  </Window.Resources>

  <Grid Margin="18">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <StackPanel Grid.Row="0" Margin="0,0,0,14">
      <TextBlock Text="Auto Tag" FontSize="22" FontWeight="SemiBold"/>
      <TextBlock Text="Tag elements by category across views or whole sheets. Already-tagged elements are skipped."
                 Foreground="#A8A8A8" Margin="0,2,0,0"/>
    </StackPanel>

    <Grid Grid.Row="1">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="14"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>

      <!-- LEFT: scope + smart placement -->
      <Grid Grid.Column="0">
        <Grid.RowDefinitions>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" Background="#262626" CornerRadius="6" Padding="14" Margin="0,0,0,14">
          <Grid>
            <Grid.RowDefinitions>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="*"/>
            </Grid.RowDefinitions>
            <TextBlock Grid.Row="0" Text="SCOPE" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold" Margin="0,0,0,8"/>
            <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,0,0,10">
              <ToggleButton x:Name="tbActive" Content="Active view / sheet" Style="{StaticResource RadioToggle}"/>
              <ToggleButton x:Name="tbViews" Content="Views" Style="{StaticResource RadioToggle}"/>
              <ToggleButton x:Name="tbSheets" Content="Sheets" Style="{StaticResource RadioToggle}"/>
            </StackPanel>
            <Grid Grid.Row="2" Margin="0,0,0,8">
              <Grid.ColumnDefinitions>
                <ColumnDefinition Width="Auto"/>
                <ColumnDefinition Width="*"/>
                <ColumnDefinition Width="Auto"/>
                <ColumnDefinition Width="Auto"/>
              </Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="Filter" VerticalAlignment="Center" Foreground="#A8A8A8" Margin="0,0,8,0"/>
              <TextBox x:Name="txtFilter" Grid.Column="1"/>
              <Button x:Name="btnAllScope" Grid.Column="2" Content="All" Margin="8,0,0,0" Padding="12,5"/>
              <Button x:Name="btnNoneScope" Grid.Column="3" Content="None" Margin="6,0,0,0" Padding="12,5"/>
            </Grid>
            <Grid Grid.Row="3">
              <ScrollViewer x:Name="svViews" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled">
                <StackPanel x:Name="pnlViews"/>
              </ScrollViewer>
              <ScrollViewer x:Name="svSheets" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled" Visibility="Collapsed">
                <StackPanel x:Name="pnlSheets"/>
              </ScrollViewer>
              <TextBlock x:Name="txtActive" TextWrapping="Wrap" Foreground="#A8A8A8" Margin="2,6,0,0" Visibility="Collapsed"/>
            </Grid>
          </Grid>
        </Border>

        <Border Grid.Row="1" Background="#262626" CornerRadius="6" Padding="14">
          <Grid>
            <Grid.ColumnDefinitions>
              <ColumnDefinition Width="210"/>
              <ColumnDefinition Width="*"/>
            </Grid.ColumnDefinitions>
            <Grid.RowDefinitions>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
            </Grid.RowDefinitions>
            <TextBlock Grid.Row="0" Grid.ColumnSpan="2" Text="SMART PLACEMENT" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold" Margin="0,0,0,8"/>
            <CheckBox x:Name="chkSmart" Grid.Row="1" Grid.ColumnSpan="2" IsChecked="True" Margin="0,2,0,6">
              <TextBlock TextWrapping="Wrap" Text="Avoid everything already drawn in the view: tags, text, model and linked elements, dimensions and annotations"/>
            </CheckBox>
            <CheckBox x:Name="chkOwn" Grid.Row="2" Grid.ColumnSpan="2" Content="Allow a tag head to sit on its own element" Margin="0,2,0,6"/>
            <CheckBox x:Name="chkDoor" Grid.Row="3" Grid.ColumnSpan="2" IsChecked="True" Margin="0,2,0,6">
              <TextBlock TextWrapping="Wrap" Text="Door and room tags: no leader by default (doors stay centred, room tags stay inside their room)"/>
            </CheckBox>
            <TextBlock Grid.Row="4" Grid.Column="0" Text="Search distance (mm on sheet)" VerticalAlignment="Center" Margin="0,4"/>
            <TextBox x:Name="txtSearch" Grid.Row="4" Grid.Column="1" Text="40" Margin="0,4"/>
            <TextBlock Grid.Row="5" Grid.Column="0" Text="Clearance / spacing (mm)" VerticalAlignment="Center" Margin="0,4"/>
            <TextBox x:Name="txtPad" Grid.Row="5" Grid.Column="1" Text="1.5" Margin="0,4"/>
            <CheckBox x:Name="chkAutoLeader" Grid.Row="6" Grid.ColumnSpan="2" Content="Add a leader automatically when a tag has to move" IsChecked="True" Margin="0,8,0,0"/>
          </Grid>
        </Border>
      </Grid>

      <!-- RIGHT: categories + options -->
      <Grid Grid.Column="2">
        <Grid.RowDefinitions>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" Background="#262626" CornerRadius="6" Padding="14" Margin="0,0,0,14">
          <Grid>
            <Grid.RowDefinitions>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="*"/>
            </Grid.RowDefinitions>
            <TextBlock Grid.Row="0" Text="CATEGORIES AND TAG TYPES" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold" Margin="0,0,0,8"/>
            <Grid Grid.Row="1" Margin="0,0,0,8">
              <Grid.ColumnDefinitions>
                <ColumnDefinition Width="Auto"/>
                <ColumnDefinition Width="*"/>
                <ColumnDefinition Width="Auto"/>
                <ColumnDefinition Width="Auto"/>
              </Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="Filter" VerticalAlignment="Center" Foreground="#A8A8A8" Margin="0,0,8,0"/>
              <TextBox x:Name="txtCatFilter" Grid.Column="1"/>
              <Button x:Name="btnAllCat" Grid.Column="2" Content="All" Margin="8,0,0,0" Padding="12,5"/>
              <Button x:Name="btnNoneCat" Grid.Column="3" Content="None" Margin="6,0,0,0" Padding="12,5"/>
            </Grid>
            <ScrollViewer Grid.Row="2" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled">
              <StackPanel x:Name="pnlCats"/>
            </ScrollViewer>
          </Grid>
        </Border>

        <Border Grid.Row="1" Background="#262626" CornerRadius="6" Padding="14">
          <Grid>
            <Grid.ColumnDefinitions>
              <ColumnDefinition Width="200"/>
              <ColumnDefinition Width="*"/>
            </Grid.ColumnDefinitions>
            <Grid.RowDefinitions>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
              <RowDefinition Height="Auto"/>
            </Grid.RowDefinitions>
            <TextBlock Grid.Row="0" Grid.ColumnSpan="2" Text="TAG OPTIONS" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold" Margin="0,0,0,8"/>
            <TextBlock Grid.Row="1" Grid.Column="0" Text="Orientation" VerticalAlignment="Center" Margin="0,4"/>
            <ComboBox x:Name="cmbOrient" Grid.Row="1" Grid.Column="1" Margin="0,4"/>
            <TextBlock Grid.Row="2" Grid.Column="0" Text="Preferred side" VerticalAlignment="Center" Margin="0,4"/>
            <ComboBox x:Name="cmbSide" Grid.Row="2" Grid.Column="1" Margin="0,4"/>
            <TextBlock Grid.Row="3" Grid.Column="0" Text="Leader" VerticalAlignment="Center" Margin="0,4"/>
            <CheckBox x:Name="chkLeader" Grid.Row="3" Grid.Column="1" Content="Add leader" Margin="0,4"/>
            <TextBlock Grid.Row="4" Grid.Column="0" Text="Leader condition" VerticalAlignment="Center" Margin="0,4"/>
            <ComboBox x:Name="cmbCond" Grid.Row="4" Grid.Column="1" Margin="0,4"/>
            <TextBlock Grid.Row="5" Grid.Column="0" Text="Leader length (mm on sheet)" VerticalAlignment="Center" Margin="0,4"/>
            <TextBox x:Name="txtLeader" Grid.Row="5" Grid.Column="1" Text="8" Margin="0,4"/>
            <TextBlock Grid.Row="6" Grid.Column="0" Text="Linked models" VerticalAlignment="Center" Margin="0,4"/>
            <CheckBox x:Name="chkLinked" Grid.Row="6" Grid.Column="1" Content="Include linked models (plan views)" Margin="0,4"/>
            <TextBlock Grid.Row="7" Grid.Column="0" Text="Rules" VerticalAlignment="Center" Margin="0,4"/>
            <StackPanel Grid.Row="7" Grid.Column="1" Orientation="Horizontal" Margin="0,4">
              <Button x:Name="btnRules" Content="Edit rules..." Padding="14,5"/>
              <TextBlock x:Name="txtRules" VerticalAlignment="Center" Foreground="#A8A8A8" Margin="10,0,0,0"/>
            </StackPanel>
            <TextBlock Grid.Row="8" Grid.Column="0" Text="Connected walls" VerticalAlignment="Center" Margin="0,4"/>
            <StackPanel Grid.Row="8" Grid.Column="1" Orientation="Horizontal" Margin="0,4">
              <CheckBox x:Name="chkThin" Content="Tag every" IsChecked="True" VerticalAlignment="Center"/>
              <ComboBox x:Name="cmbNth" Width="64" Margin="10,0,8,0"/>
              <TextBlock Text="wall of a same-type run" VerticalAlignment="Center" Foreground="#A8A8A8"/>
            </StackPanel>
            <TextBlock Grid.Row="9" Grid.Column="0" Text="Empty tags" VerticalAlignment="Center" Margin="0,4"/>
            <CheckBox x:Name="chkEmpty" Grid.Row="9" Grid.Column="1" Content="Don't place tags that show no value" IsChecked="True" Margin="0,4"/>
          </Grid>
        </Border>
      </Grid>
    </Grid>

    <Grid Grid.Row="2" Margin="0,14,0,0">
      <TextBlock x:Name="txtStatus" Foreground="#A8A8A8" VerticalAlignment="Center"/>
      <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
        <Button x:Name="btnCancel" Content="Cancel" Margin="0,0,8,0" Padding="20,9"/>
        <Button x:Name="btnRun" Content="Tag" Background="#F1C21B" Foreground="#161616" FontWeight="SemiBold" Padding="28,9"/>
      </StackPanel>
    </Grid>
  </Grid>
</Window>
"""

RULES_XAML = r"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Tagging Rules" Width="900" Height="540" MinWidth="800" MinHeight="420"
        WindowStartupLocation="CenterOwner" Background="#161616" Foreground="#F4F4F4"
        FontFamily="Segoe UI" FontSize="13" ShowInTaskbar="False">
  <Window.Resources>
<!--STYLES-->
  </Window.Resources>
  <Grid Margin="18">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <StackPanel Grid.Row="0" Margin="0,0,0,12">
      <TextBlock Text="Tagging rules" FontSize="20" FontWeight="SemiBold"/>
      <TextBlock Text="Only elements that match the rules are tagged. A category with no rule is tagged normally. Text comparisons ignore case; number comparisons use the stored value in the project's units (mm, m2, ...)."
                 TextWrapping="Wrap" Foreground="#A8A8A8" Margin="0,2,0,0"/>
    </StackPanel>
    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,0,0,10">
      <TextBlock Text="Within each category, match" VerticalAlignment="Center" Foreground="#A8A8A8" Margin="0,0,10,0"/>
      <ToggleButton x:Name="tbAll" Content="All rules" Style="{StaticResource RadioToggle}"/>
      <ToggleButton x:Name="tbAny" Content="Any rule" Style="{StaticResource RadioToggle}"/>
    </StackPanel>
    <StackPanel Grid.Row="2" Orientation="Horizontal" Margin="12,0,0,4">
      <TextBlock Text="Category" Width="168" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold"/>
      <TextBlock Text="Parameter (type a name or use ...)" Width="216" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold"/>
      <TextBlock Text="Condition" Width="148" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold"/>
      <TextBlock Text="Value" Width="150" Foreground="#A8A8A8" FontSize="11" FontWeight="SemiBold"/>
    </StackPanel>
    <Border Grid.Row="3" Background="#262626" CornerRadius="6" Padding="12">
      <ScrollViewer VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled">
        <StackPanel x:Name="pnlRules"/>
      </ScrollViewer>
    </Border>
    <Grid Grid.Row="4" Margin="0,12,0,0">
      <StackPanel Orientation="Horizontal">
        <Button x:Name="btnAdd" Content="+ Add rule" Padding="16,8"/>
        <Button x:Name="btnClear" Content="Clear all" Margin="8,0,0,0" Padding="16,8"/>
      </StackPanel>
      <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
        <Button x:Name="btnCancel" Content="Cancel" Margin="0,0,8,0" Padding="20,9"/>
        <Button x:Name="btnOK" Content="OK" Background="#F1C21B" Foreground="#161616" FontWeight="SemiBold" Padding="28,9"/>
      </StackPanel>
    </Grid>
  </Grid>
</Window>
"""

PICK_XAML = r"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Pick parameter" Width="420" Height="540" MinWidth="360" MinHeight="360"
        WindowStartupLocation="CenterOwner" Background="#161616" Foreground="#F4F4F4"
        FontFamily="Segoe UI" FontSize="13" ShowInTaskbar="False">
  <Window.Resources>
<!--STYLES-->
  </Window.Resources>
  <Grid Margin="16">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <Grid Grid.Row="0" Margin="0,0,0,10">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <TextBlock Grid.Column="0" Text="Filter" VerticalAlignment="Center" Foreground="#A8A8A8" Margin="0,0,8,0"/>
      <TextBox x:Name="txtFilter" Grid.Column="1"/>
    </Grid>
    <Border Grid.Row="1" Background="#262626" CornerRadius="6" Padding="10">
      <ScrollViewer VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled">
        <StackPanel x:Name="pnlItems"/>
      </ScrollViewer>
    </Border>
    <Button x:Name="btnCancel" Grid.Row="2" Content="Cancel" HorizontalAlignment="Right" Margin="0,12,0,0" Padding="20,8"/>
  </Grid>
</Window>
"""


def parse_xaml(template):
    return XamlReader.Parse(template.replace("<!--STYLES-->", STYLES))


def show_modal(win, owner=None):
    """Shows a window and waits until it closes (Dispatcher.PushFrame instead of ShowDialog). A child
    window disables its owner meanwhile, so it behaves like a dialog."""
    frame = DispatcherFrame()

    def on_closed(sender, args):
        if owner is not None:
            try:
                owner.IsEnabled = True
                owner.Activate()
            except Exception:
                pass
        frame.Continue = False

    win.Closed += EventHandler(on_closed)
    if owner is not None:
        owner.IsEnabled = False
    win.Show()
    Dispatcher.PushFrame(frame)


def pick_parameter(owner, names):
    """Small dialog with a live filter. Returns the chosen parameter name or None."""
    w = parse_xaml(PICK_XAML)
    try:
        w.Owner = owner
    except Exception:
        pass
    txtFilter = w.FindName("txtFilter")
    pnl = w.FindName("pnlItems")
    result = [None]
    recs = []

    def make_handler(n):
        def h(sender, args):
            result[0] = n
            w.Close()
        return h

    for n in names:
        b = Button()
        b.Content = n
        b.HorizontalContentAlignment = HorizontalAlignment.Left
        b.Margin = Thickness(0, 2, 0, 2)
        b.Padding = Thickness(10, 6, 10, 6)
        b.Click += RoutedEventHandler(make_handler(n))
        pnl.Children.Add(b)
        recs.append((b, n.lower()))

    def on_filter(sender, args):
        t = txtFilter.Text.strip().lower()
        for b, hay in recs:
            b.Visibility = Visibility.Visible if (not t or t in hay) else Visibility.Collapsed

    txtFilter.TextChanged += TextChangedEventHandler(on_filter)
    w.FindName("btnCancel").Click += RoutedEventHandler(lambda s, a: w.Close())
    try:
        txtFilter.Focus()
    except Exception:
        pass
    show_modal(w, owner)
    return result[0]


def edit_rules(owner, rules, match_all, cat_infos, selected_names):
    """Rule editor dialog. Returns (rules, match_all) or None if cancelled."""
    w = parse_xaml(RULES_XAML)
    try:
        w.Owner = owner
    except Exception:
        pass
    F = w.FindName
    pnl = F("pnlRules")
    tbAll, tbAny = F("tbAll"), F("tbAny")
    cat_names = [i["name"] for i in cat_infos]
    box = {"all": bool(match_all), "ok": False}
    rows = []

    def set_match(v):
        box["all"] = v
        tbAll.IsChecked = v
        tbAny.IsChecked = not v

    tbAll.Click += RoutedEventHandler(lambda s, a: set_match(True))
    tbAny.Click += RoutedEventHandler(lambda s, a: set_match(False))
    set_match(box["all"])

    def names_for(cmbC):
        idx = cmbC.SelectedIndex
        if idx > 0:
            bics = [cat_infos[idx - 1]["bic"]]
        else:
            bics = [i["bic"] for i in cat_infos if i["name"] in selected_names]
            if not bics:
                bics = [i["bic"] for i in cat_infos]
        found = set()
        for b in bics:
            found |= param_names_for_bic(b)
        rest = sorted([n for n in found if n not in VIRTUAL_PARAMS], key=lambda s: s.lower())
        return list(VIRTUAL_PARAMS) + rest

    def add_row(rule=None):
        row = StackPanel()
        row.Orientation = Orientation.Horizontal
        row.Margin = Thickness(0, 3, 0, 3)

        cmbC = ComboBox()
        cmbC.Width = 160
        cmbC.Margin = Thickness(0, 0, 8, 0)
        cmbC.Items.Add("All categories")
        for n in cat_names:
            cmbC.Items.Add(n)
        cmbC.SelectedIndex = 0

        txtP = TextBox()
        txtP.Width = 170
        txtP.Margin = Thickness(0, 0, 4, 0)

        btnP = Button()
        btnP.Content = "..."
        btnP.Width = 34
        btnP.Padding = Thickness(0, 5, 0, 5)
        btnP.Margin = Thickness(0, 0, 8, 0)
        btnP.ToolTip = "Pick from the parameters found on this category"

        cmbO = ComboBox()
        cmbO.Width = 140
        cmbO.Margin = Thickness(0, 0, 8, 0)
        for o in RULE_OPS:
            cmbO.Items.Add(o)
        cmbO.SelectedIndex = 0

        txtV = TextBox()
        txtV.Width = 150
        txtV.Margin = Thickness(0, 0, 8, 0)

        btnX = Button()
        btnX.Content = "x"
        btnX.Width = 34
        btnX.Padding = Thickness(0, 5, 0, 5)
        btnX.ToolTip = "Remove this rule"

        rec = {"row": row, "cat": cmbC, "param": txtP, "op": cmbO, "val": txtV}

        def on_pick(sender, args):
            chosen = pick_parameter(w, names_for(cmbC))
            if chosen:
                txtP.Text = chosen

        def on_remove(sender, args):
            pnl.Children.Remove(row)
            rows.remove(rec)

        btnP.Click += RoutedEventHandler(on_pick)
        btnX.Click += RoutedEventHandler(on_remove)

        for c in (cmbC, txtP, btnP, cmbO, txtV, btnX):
            row.Children.Add(c)
        pnl.Children.Add(row)
        rows.append(rec)

        if rule is not None:
            if rule["cat"] in cat_names:
                cmbC.SelectedIndex = cat_names.index(rule["cat"]) + 1
            txtP.Text = rule["param"]
            if rule["op"] in RULE_OPS:
                cmbO.SelectedIndex = RULE_OPS.index(rule["op"])
            txtV.Text = rule["value"]

    for r in rules:
        add_row(r)
    if not rules:
        add_row()

    F("btnAdd").Click += RoutedEventHandler(lambda s, a: add_row())

    def on_clear(sender, args):
        del rows[:]
        pnl.Children.Clear()
        add_row()

    F("btnClear").Click += RoutedEventHandler(on_clear)

    def on_ok(sender, args):
        box["ok"] = True
        w.Close()

    F("btnOK").Click += RoutedEventHandler(on_ok)
    F("btnCancel").Click += RoutedEventHandler(lambda s, a: w.Close())
    show_modal(w, owner)

    if not box["ok"]:
        return None
    out = []
    for rec in rows:
        p = rec["param"].Text.strip()
        if not p:
            continue
        ci = rec["cat"].SelectedIndex
        out.append({"cat": None if ci <= 0 else cat_names[ci - 1],
                    "param": p,
                    "op": RULE_OPS[rec["op"].SelectedIndex],
                    "value": rec["val"].Text})
    return out, box["all"]


def main():
    if doc.IsFamilyDocument:
        TaskDialog.Show(TITLE, "Open a project (not a family) to use Auto Tag.")
        return

    cat_infos = collect_tag_categories()
    if not cat_infos:
        TaskDialog.Show(TITLE, "No tag families are loaded for any taggable model category.")
        return

    view_items = collect_views()
    sheet_items = collect_sheets()

    win = parse_xaml(MAIN_XAML)
    F = win.FindName
    tbActive, tbViews, tbSheets = F("tbActive"), F("tbViews"), F("tbSheets")
    txtFilter, txtCatFilter = F("txtFilter"), F("txtCatFilter")
    svViews, svSheets = F("svViews"), F("svSheets")
    pnlViews, pnlSheets, pnlCats = F("pnlViews"), F("pnlSheets"), F("pnlCats")
    txtActive, txtStatus, txtLeader = F("txtActive"), F("txtStatus"), F("txtLeader")
    cmbOrient, cmbCond = F("cmbOrient"), F("cmbCond")
    chkLeader, chkLinked = F("chkLeader"), F("chkLinked")
    chkSmart, cmbSide = F("chkSmart"), F("cmbSide")
    txtSearch, txtPad, chkAutoLeader = F("txtSearch"), F("txtPad"), F("chkAutoLeader")
    chkOwn = F("chkOwn")
    chkDoor = F("chkDoor")
    chkThin, cmbNth = F("chkThin"), F("cmbNth")
    chkEmpty = F("chkEmpty")
    txtRules = F("txtRules")

    try:
        if WindowInteropHelper is not None and Process is not None:
            WindowInteropHelper(win).Owner = Process.GetCurrentProcess().MainWindowHandle
        else:
            WindowInteropHelper(win).Owner = uidoc.Application.MainWindowHandle
    except Exception:
        pass

    state = {"mode": "views", "go": False, "views": [], "cats": [], "opts": None,
             "rules": [], "match_all": True}
    view_recs, sheet_recs, cat_recs = [], [], []

    # ---- status / filtering ------------------------------------------------
    def count_checked(recs):
        n = 0
        for r in recs:
            if bool(r["cb"].IsChecked):
                n += 1
        return n

    def update_status(sender=None, args=None):
        m = state["mode"]
        if m == "active":
            scope = "active view/sheet"
        elif m == "views":
            scope = "{0} view(s)".format(count_checked(view_recs))
        else:
            scope = "{0} sheet(s)".format(count_checked(sheet_recs))
        txtStatus.Text = "Scope: {0}   |   Categories: {1}".format(scope, count_checked(cat_recs))

    def apply_filter(recs, text):
        t = text.strip().lower()
        for r in recs:
            show = (not t) or (t in r["hay"])
            r["row"].Visibility = Visibility.Visible if show else Visibility.Collapsed

    def make_check(label):
        cb = CheckBox()
        cb.Content = label
        cb.Margin = Thickness(2, 3, 2, 3)
        cb.Checked += RoutedEventHandler(update_status)
        cb.Unchecked += RoutedEventHandler(update_status)
        return cb

    # ---- build lists -------------------------------------------------------
    for label, v in view_items:
        cb = make_check(label)
        pnlViews.Children.Add(cb)
        view_recs.append({"row": cb, "cb": cb, "hay": label.lower(), "payload": v})

    for label, s in sheet_items:
        cb = make_check(label)
        pnlSheets.Children.Add(cb)
        sheet_recs.append({"row": cb, "cb": cb, "hay": label.lower(), "payload": s})

    for info in cat_infos:
        row = StackPanel()
        row.Orientation = Orientation.Horizontal
        row.Margin = Thickness(0, 2, 0, 2)
        cb = make_check(info["name"])
        cb.Width = 190
        cb.ToolTip = info["name"]
        cb.VerticalAlignment = VerticalAlignment.Center
        combo = ComboBox()
        combo.Width = 310
        for lbl, tid in info["types"]:
            combo.Items.Add(lbl)
        combo.SelectedIndex = 0
        row.Children.Add(cb)
        row.Children.Add(combo)
        pnlCats.Children.Add(row)
        cat_recs.append({"row": row, "cb": cb, "combo": combo, "info": info,
                         "hay": info["name"].lower()})

    cmbOrient.Items.Add("Horizontal")
    cmbOrient.Items.Add("Vertical")
    cmbOrient.SelectedIndex = 0
    cmbCond.Items.Add("Attached")
    cmbCond.Items.Add("Free")
    cmbCond.SelectedIndex = 0
    for s in SIDES:
        cmbSide.Items.Add(s)
    cmbSide.SelectedIndex = 0
    for n in NTH_VALUES:
        cmbNth.Items.Add(str(n))
    cmbNth.SelectedIndex = 0

    # ---- active view text --------------------------------------------------
    av = uidoc.ActiveView
    if isinstance(av, ViewSheet):
        active_ok = True
        active_text = u"Active sheet: {0} - {1}\n{2} taggable view(s) on this sheet will be processed.".format(
            av.SheetNumber, av.Name, len(views_from_sheet(av)))
    elif is_taggable_view(av):
        active_ok = True
        active_text = u"Active view: {0}  ({1})".format(av.Name, av.ViewType)
    else:
        active_ok = False
        active_text = (u"The active view ({0}) cannot be tagged. Open a plan, section, elevation "
                       u"or detail view, or use the Views / Sheets scope.").format(av.Name)
    txtActive.Text = active_text

    # ---- mode switching ----------------------------------------------------
    def set_mode(m):
        state["mode"] = m
        tbActive.IsChecked = (m == "active")
        tbViews.IsChecked = (m == "views")
        tbSheets.IsChecked = (m == "sheets")
        svViews.Visibility = Visibility.Visible if m == "views" else Visibility.Collapsed
        svSheets.Visibility = Visibility.Visible if m == "sheets" else Visibility.Collapsed
        txtActive.Visibility = Visibility.Visible if m == "active" else Visibility.Collapsed
        txtFilter.IsEnabled = (m != "active")
        update_status()

    tbActive.Click += RoutedEventHandler(lambda s, a: set_mode("active"))
    tbViews.Click += RoutedEventHandler(lambda s, a: set_mode("views"))
    tbSheets.Click += RoutedEventHandler(lambda s, a: set_mode("sheets"))

    def on_filter(sender, args):
        apply_filter(view_recs, txtFilter.Text)
        apply_filter(sheet_recs, txtFilter.Text)

    def on_cat_filter(sender, args):
        apply_filter(cat_recs, txtCatFilter.Text)

    txtFilter.TextChanged += TextChangedEventHandler(on_filter)
    txtCatFilter.TextChanged += TextChangedEventHandler(on_cat_filter)

    def set_visible_checked(recs, value):
        for r in recs:
            if r["row"].Visibility == Visibility.Visible:
                r["cb"].IsChecked = value
        update_status()

    def scope_recs():
        return view_recs if state["mode"] == "views" else (sheet_recs if state["mode"] == "sheets" else [])

    F("btnAllScope").Click += RoutedEventHandler(lambda s, a: set_visible_checked(scope_recs(), True))
    F("btnNoneScope").Click += RoutedEventHandler(lambda s, a: set_visible_checked(scope_recs(), False))
    F("btnAllCat").Click += RoutedEventHandler(lambda s, a: set_visible_checked(cat_recs, True))
    F("btnNoneCat").Click += RoutedEventHandler(lambda s, a: set_visible_checked(cat_recs, False))

    def sync_leader(sender=None, args=None):
        on = bool(chkLeader.IsChecked)
        cmbCond.IsEnabled = on
        txtLeader.IsEnabled = on

    def sync_smart(sender=None, args=None):
        on = bool(chkSmart.IsChecked)
        txtSearch.IsEnabled = on
        txtPad.IsEnabled = on
        chkAutoLeader.IsEnabled = on
        chkOwn.IsEnabled = on

    def sync_thin(sender=None, args=None):
        cmbNth.IsEnabled = bool(chkThin.IsChecked)

    chkLeader.Checked += RoutedEventHandler(sync_leader)
    chkLeader.Unchecked += RoutedEventHandler(sync_leader)
    chkSmart.Checked += RoutedEventHandler(sync_smart)
    chkSmart.Unchecked += RoutedEventHandler(sync_smart)
    chkThin.Checked += RoutedEventHandler(sync_thin)
    chkThin.Unchecked += RoutedEventHandler(sync_thin)
    sync_leader()
    sync_smart()
    sync_thin()

    # ---- rules -------------------------------------------------------------
    def update_rules_text():
        n = len(state["rules"])
        if n == 0:
            txtRules.Text = "No rules - tag everything"
        else:
            txtRules.Text = "{0} rule(s) - match {1}".format(n, "ALL" if state["match_all"] else "ANY")

    def on_rules(sender, args):
        selected = [r["info"]["name"] for r in cat_recs if bool(r["cb"].IsChecked)]
        res = edit_rules(win, state["rules"], state["match_all"], cat_infos, selected)
        if res is not None:
            state["rules"], state["match_all"] = res
            update_rules_text()

    F("btnRules").Click += RoutedEventHandler(on_rules)
    update_rules_text()

    # ---- gather + run ------------------------------------------------------
    def gather_views():
        views, seen = [], set()

        def add(v):
            i = eid_int(v.Id)
            if i not in seen and is_taggable_view(v):
                seen.add(i)
                views.append(v)

        m = state["mode"]
        if m == "active":
            if isinstance(av, ViewSheet):
                for v in views_from_sheet(av):
                    add(v)
            else:
                add(av)
        elif m == "views":
            for r in view_recs:
                if bool(r["cb"].IsChecked):
                    add(r["payload"])
        else:
            for r in sheet_recs:
                if bool(r["cb"].IsChecked):
                    for v in views_from_sheet(r["payload"]):
                        add(v)
        return views

    def read_float(tb, label):
        try:
            v = float(tb.Text.replace(",", "."))
            if v < 0:
                raise ValueError()
            return v
        except Exception:
            TaskDialog.Show(TITLE, "{0} must be a positive number (mm).".format(label))
            return None

    def on_run(sender, args):
        leader_mm = read_float(txtLeader, "Leader length")
        if leader_mm is None:
            return
        search_mm = read_float(txtSearch, "Search distance")
        if search_mm is None:
            return
        pad_mm = read_float(txtPad, "Spacing between tags")
        if pad_mm is None:
            return
        smart = bool(chkSmart.IsChecked)
        if smart and not bool(chkLeader.IsChecked) and not bool(chkAutoLeader.IsChecked):
            TaskDialog.Show(TITLE, "Smart placement moves tags away from their elements, so turn on "
                                   "'Add leader' or 'Add a leader automatically when a tag has to move'.")
            return
        views = gather_views()
        if not views:
            TaskDialog.Show(TITLE, "No taggable views selected.")
            return
        cats = []
        for r in cat_recs:
            if bool(r["cb"].IsChecked):
                idx = r["combo"].SelectedIndex
                cats.append({"bic": r["info"]["bic"], "name": r["info"]["name"],
                             "type_id": r["info"]["types"][idx][1]})
        if not cats:
            TaskDialog.Show(TITLE, "Select at least one category.")
            return
        state["views"] = views
        state["cats"] = cats
        state["opts"] = {
            "orient": TagOrientation.Vertical if cmbOrient.SelectedIndex == 1 else TagOrientation.Horizontal,
            "leader": bool(chkLeader.IsChecked),
            "cond": "Free" if cmbCond.SelectedIndex == 1 else "Attached",
            "leader_mm": leader_mm,
            "linked": bool(chkLinked.IsChecked),
            "smart": smart,
            "side": SIDES[cmbSide.SelectedIndex if cmbSide.SelectedIndex >= 0 else 0],
            "search_mm": search_mm,
            "pad_mm": pad_mm,
            "auto_leader": bool(chkAutoLeader.IsChecked),
            "own_ok": bool(chkOwn.IsChecked),
            "door_center": bool(chkDoor.IsChecked),
            "room_inside": bool(chkDoor.IsChecked),
            "thin": bool(chkThin.IsChecked),
            "skip_empty": bool(chkEmpty.IsChecked),
            "nth": NTH_VALUES[cmbNth.SelectedIndex if cmbNth.SelectedIndex >= 0 else 0],
            "rules": list(state["rules"]),
            "match_all": state["match_all"],
        }
        state["go"] = True
        win.Close()

    F("btnRun").Click += RoutedEventHandler(on_run)
    F("btnCancel").Click += RoutedEventHandler(lambda s, a: win.Close())

    set_mode("active" if active_ok else "views")
    show_modal(win)

    if not state["go"]:
        return

    tally, per_cat, errs, debug_dir = run_tagging(state["views"], state["cats"], state["opts"])

    lines = [
        "Views processed: {0}".format(tally["views"]),
        "Tags created: {0}".format(tally["created"]),
        "Already tagged (skipped): {0}".format(tally["skipped"]),
        "Failed: {0}".format(tally["failed"]),
    ]
    if state["rules"]:
        lines.append("Excluded by rules: {0}".format(tally["excluded"]))
    if state["opts"]["thin"]:
        lines.append("Skipped by wall thinning: {0}".format(tally["thinned"]))
    if state["opts"]["skip_empty"] and (tally["empty"] or tally["empty_kept"]):
        lines.append("Empty tags not placed (no value to show): {0}".format(tally["empty"]))
        if tally["empty_kept"]:
            lines.append("Empty-looking tags kept (tag type never shows text, may be a symbol tag): {0}".format(
                tally["empty_kept"]))
    if tally["anchors"]:
        lines.append("Tags moved along their element so they don't point where another tag does: {0}".format(
            tally["anchors"]))
    if state["opts"]["door_center"] and (tally["doors_center"] or tally["doors_moved"]):
        lines.append("Door tags at the door centre: {0}  |  moved away with a leader: {1}".format(
            tally["doors_center"], tally["doors_moved"]))
    if state["opts"]["room_inside"] and (tally["rooms_inside"] or tally["rooms_moved"] or tally["rooms_leader"]):
        lines.append("Room tags on the location point: {0}  |  moved inside the room: {1}  |  "
                     "pulled out with a leader: {2}".format(
                         tally["rooms_inside"], tally["rooms_moved"], tally["rooms_leader"]))
        if tally["room_notes"]:
            lines.append("Why these room tags got a leader:")
            lines.extend(tally["room_notes"])
    if tally["curve_slid"]:
        lines.append("Tags on walls, pipes and ducts placed along their element with a straight leader: {0}".format(
            tally["curve_slid"]))
    if state["opts"]["smart"]:
        lines.append("Moved to avoid overlaps: {0}".format(tally["moved"]))
        lines.append("Still overlapping (no free spot in range): {0}".format(tally["crowded"]))
        if tally["ink_marks"] or tally["ink_estimated"]:
            lines.append("Drawing check lined up by alignment marks: {0} view(s)  |  estimated: {1}".format(
                tally["ink_marks"], tally["ink_estimated"]))
        if tally["no_ink"]:
            lines.append("Views where the drawing check could not run (only tags and text were avoided): {0}".format(
                tally["no_ink"]))
    if debug_dir:
        lines.append(u"Drawing check images: {0}".format(debug_dir))
    if per_cat:
        lines.append("")
        for name in sorted(per_cat.keys()):
            lines.append(u"  {0}: {1}".format(name, per_cat[name]))
    if errs:
        lines.append("")
        lines.append("Most common issues:")
        for msg, n in sorted(errs.items(), key=lambda kv: -kv[1])[:5]:
            lines.append(u"  ({0}x) {1}".format(n, msg))
    TaskDialog.Show(TITLE, u"\n".join(lines))


main()