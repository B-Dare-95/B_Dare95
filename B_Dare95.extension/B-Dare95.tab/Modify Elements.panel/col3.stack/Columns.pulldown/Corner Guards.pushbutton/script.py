# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Places a corner guard family at every outside corner of the columns you pick, turned to face outwards.
Columns can be in your model or a linked model; guards go on the level of the open plan view.
Pick a guard from Built-in Guards (the B-Dare95 guard library) or My Guards (your own, from family files or the project), with a preview of its outline. A guard is loaded into your project only when you place it.
__________________________________________________
How-to:

-> Open the plan view of the level you want the guards on
-> Click on the button and choose Active document or Linked model
-> Pick a guard from Built-in Guards or My Guards
-> Click Add guard to put your own guards in My Guards
-> Click Pick columns and place, then pick the columns
-> Click Finish to place the guards
__________________________________________________
Author: Mohamed Bedair"""

import clr
import json
import math
import os
import sys

clr.AddReference('RevitAPI')
clr.AddReference('RevitAPIUI')
clr.AddReference('PresentationCore')
clr.AddReference('PresentationFramework')
clr.AddReference('WindowsBase')
clr.AddReference('System.Xml')

import System

from Autodesk.Revit.DB import (FamilySymbol, ViewPlan, Level,
                               FilteredElementCollector, BuiltInCategory,
                               Options, ViewDetailLevel, GeometryInstance,
                               Solid, PlanarFace, Line, Plane,
                               ExtrusionAnalyzer, SolidUtils, Transaction,
                               TransactionGroup, SubTransaction, XYZ,
                               ElementTransformUtils, RevitLinkInstance,
                               TransactionStatus, BooleanOperationsUtils,
                               BooleanOperationsType, ModelPathUtils,
                               OpenOptions, DetachFromCentralOption,
                               BasicFileInfo, IFamilyLoadOptions, FamilySource,
                               Family)
from Autodesk.Revit.DB.Structure import StructuralType
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

from System import EventHandler
from System.Windows import RoutedEventHandler, Point as WpfPoint
from System.Windows.Controls import (ListBoxItem, TextBlock, StackPanel,
                                     Orientation, Canvas,
                                     SelectionChangedEventHandler)
from System.Windows.Media import PointCollection, DoubleCollection
from System.Windows.Shapes import Polygon, Line as WpfLine, Ellipse
from System.Windows.Threading import Dispatcher, DispatcherFrame

from pyrevit import forms
import bd_core as bd
import bd_ui

doc = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument
app = __revit__.Application

TITLE = "Corner Guard Placer"

# ─── Constants ────────────────────────────────────────────────────────────────

# Fallback when a guard's direction cannot be read from its outline: the
# original calibration - at rotation 0 the guard occupies the top-left corner,
# so its outward bisector points up-left (135 degrees).
HOME_BISECTOR = XYZ(-1.0, 1.0, 0.0).Normalize()

DEFAULT_ANGLE_TOL_DEG = 5.0

# How far from 90 degrees the inner corner of a guard's outline may be.
INNER_CORNER_TOL_DEG = 10.0

VEC_TOL = 1.0e-9
MIN_VOLUME = 1.0e-6

COLUMN_BICS = [BuiltInCategory.OST_Columns,
               BuiltInCategory.OST_StructuralColumns]

DEFAULT_SYMBOL_BICS = [BuiltInCategory.OST_SpecialityEquipment,
                       BuiltInCategory.OST_GenericModel]

PROGRESS_THRESHOLD = 10   # show a progress bar above this many columns
MAX_REPORT_ITEMS = 10

# ─── Built-in guard library ───────────────────────────────────────────────────

# The library project, looked for next to this script, then in the pulldown.
LIBRARY_FILE = "B-Dare95 Corner Guards.rvt"

# Only these categories in the library are offered as guards.
LIBRARY_BICS = DEFAULT_SYMBOL_BICS

# The cache lives with the user's pyRevit data, so it works when the
# extension folder is read-only. Bump CACHE_VERSION whenever the way outlines
# are read changes, so old caches are rebuilt.
CACHE_VERSION = 4

CACHE_FOLDER = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                            "pyRevit", "B-Dare95")
CACHE_FILE = os.path.join(CACHE_FOLDER, "Corner Guards library cache.json")

# Two types with the same family and type name count as the same type when
# their plan outlines also match this closely.
SAME_SIZE_TOL_FT = 1.0 / 304.8     # 1 mm
SAME_AREA_TOL = 0.02               # 2 %

# The user's own guards (My Guards), saved per user next to the cache.
MY_GUARDS_FILE = os.path.join(CACHE_FOLDER, "Corner Guards my guards.json")
MY_GUARDS_VERSION = 1

METHOD_TEXT = {
    "inner corner": u"Direction read from the guard's inner corner.",
    "centroid": u"Direction estimated from the outline (no sharp inner corner).",
    "default": u"Direction not found - uses the default (faces top-left).",
}

# ─── Revit messages answered silently (same behaviour as Split at Beams) ─────


def make_silent(t, handled, fatal):
    """Answer Revit's warnings silently (bd_core.SilentFailures)."""
    log = bd.FailureLog()
    log.handled = handled
    log.fatal = fatal
    bd.make_silent(t, log)


def handled_lines(handled):
    """Report lines for the messages SilentFailures answered."""
    if not handled:
        return []
    lines = ["Revit messages answered automatically:"]
    ranked = sorted(handled.items(), key=lambda kv: -kv[1])
    for (text, action), count in ranked[:MAX_REPORT_ITEMS]:
        if len(text) > 70:
            text = text[:67] + "..."
        lines.append("  {} x {} -> {}".format(count, text, action))
    if len(ranked) > MAX_REPORT_ITEMS:
        lines.append("  ... and {} more kinds".format(len(ranked) - MAX_REPORT_ITEMS))
    return lines


class _NoProgress(object):
    """Stand-in for forms.ProgressBar on short runs (no window)."""
    cancelled = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def update_progress(self, *args):
        pass


def progress_for(count, title):
    """A cancellable progress bar above PROGRESS_THRESHOLD items."""
    if count > PROGRESS_THRESHOLD:
        return forms.ProgressBar(title=title, cancellable=True)
    return _NoProgress()


# ─── Compatibility helpers ────────────────────────────────────────────────────


eid_value = bd.eid_int


element_name = bd.element_name


def notify(title, message):
    TaskDialog.Show(title, message)


def family_name(symbol):
    try:
        return symbol.Family.Name
    except Exception:
        try:
            return symbol.FamilyName
        except Exception:
            return u""


def category_id(element):
    try:
        return eid_value(element.Category.Id)
    except Exception:
        return None


# ─── Vector helpers ───────────────────────────────────────────────────────────


def flatten(vec):
    """Drop Z and normalize. Returns None if the XY part is degenerate."""
    v = XYZ(vec.X, vec.Y, 0.0)
    if v.GetLength() < VEC_TOL:
        return None
    return v.Normalize()


def outward_normal_ccw(tangent):
    """Outward normal of an edge belonging to a counter-clockwise loop."""
    return XYZ(tangent.Y, -tangent.X, 0.0).Normalize()


def signed_angle_deg(from_vec, to_vec):
    """Signed CCW angle about +Z, in degrees, range 0-360."""
    return math.degrees(from_vec.AngleOnPlaneTo(to_vec, XYZ.BasisZ)) % 360.0


def angular_distance_deg(a, b):
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def rotate_xy(vec, angle_deg):
    """vec turned about +Z by angle_deg (Z dropped)."""
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    return XYZ(vec.X * c - vec.Y * s, vec.X * s + vec.Y * c, 0.0)


# ─── Geometry extraction ──────────────────────────────────────────────────────


def geometry_options():
    opt = Options()
    opt.DetailLevel = ViewDetailLevel.Fine
    opt.ComputeReferences = False
    opt.IncludeNonVisibleObjects = False
    return opt


def collect_solids(geom_obj, found):
    """Recursively gather Solids, handling arbitrarily nested GeometryInstances."""
    for obj in geom_obj:
        if isinstance(obj, Solid):
            if obj.Volume > MIN_VOLUME and obj.Faces.Size > 0:
                found.append(obj)
        elif isinstance(obj, GeometryInstance):
            collect_solids(obj.GetInstanceGeometry(), found)


def element_solids(element, transform):
    """All solids of the element, expressed in host-document coordinates."""
    geom = element.get_Geometry(geometry_options())
    if geom is None:
        return []

    solids = []
    collect_solids(geom, solids)

    if transform is not None and not transform.IsIdentity:
        moved = []
        for solid in solids:
            try:
                moved.append(SolidUtils.CreateTransformed(solid, transform))
            except Exception:
                continue
        return moved

    return solids


def largest_solid(element, transform):
    solids = element_solids(element, transform)
    if not solids:
        return None
    solids.sort(key=lambda s: s.Volume, reverse=True)
    return solids[0]


def solid_min_z(solid):
    """Lowest Z of a solid's bounding box, in model coordinates."""
    bbox = solid.GetBoundingBox()
    return bbox.Transform.OfPoint(bbox.Min).Z


def bottom_planar_face(solid):
    """Lowest downward-facing planar face of the solid, or None."""
    candidates = []
    for face in solid.Faces:
        if not isinstance(face, PlanarFace):
            continue
        if face.FaceNormal.Z < -0.99:
            candidates.append(face)

    if not candidates:
        return None

    candidates.sort(key=lambda f: (round(f.Origin.Z, 6), -f.Area))
    return candidates[0]


def loop_to_segments(curve_loop):
    """Flatten a CurveLoop into ordered (start, end, is_line) tuples."""
    segments = []
    for curve in curve_loop:
        segments.append((curve.GetEndPoint(0),
                         curve.GetEndPoint(1),
                         isinstance(curve, Line)))
    return segments


def signed_area(segments):
    """Shoelace area of the segment start points, projected to XY."""
    area = 0.0
    for p0, p1, _ in segments:
        area += (p0.X * p1.Y) - (p1.X * p0.Y)
    return area * 0.5


def orient_ccw(segments):
    """Return the segment list running counter-clockwise about +Z."""
    if signed_area(segments) >= 0.0:
        return segments
    return [(p1, p0, is_line) for p0, p1, is_line in reversed(segments)]


def outer_loop_segments(face):
    """Largest edge loop of a face, as CCW-oriented segments."""
    loops = face.GetEdgesAsCurveLoops()
    if loops is None or loops.Count == 0:
        return None

    best = None
    best_area = 0.0
    for loop in loops:
        segs = loop_to_segments(loop)
        area = abs(signed_area(segs))
        if area > best_area:
            best_area = area
            best = segs

    if best is None:
        return None
    return orient_ccw(best)


def footprint_segments(solid):
    """
    Plan footprint of a column solid, as CCW segments, plus the method used.

    Tier 1: bottom planar face edge loops.
    Tier 2: ExtrusionAnalyzer silhouette.
    """
    face = bottom_planar_face(solid)
    if face is not None:
        segs = outer_loop_segments(face)
        if segs:
            return segs, "bottom face"

    try:
        base_z = solid_min_z(solid)
        plane = Plane.CreateByNormalAndOrigin(XYZ.BasisZ, XYZ(0.0, 0.0, base_z))
        analyzer = ExtrusionAnalyzer.Create(solid, plane, XYZ.BasisZ)
        segs = outer_loop_segments(analyzer.GetExtrusionBase())
        if segs:
            return segs, "extrusion analyzer"
    except Exception:
        pass

    return None, None


# ─── Corner detection ─────────────────────────────────────────────────────────


def find_corners(segments, angle_tol_deg):
    """
    Classify every vertex of a CCW footprint loop.

    Returns the convex, near-90-degree corners in loop order, each carrying
    the corner point and its outward bisector - the bisector is what drives
    both the numbering and the placement rotation.
    """
    corners = []
    count = len(segments)

    for i in range(count):
        seg_in = segments[i - 1]
        seg_out = segments[i]
        point = seg_out[0]

        # Fillets and round columns have no usable corner at the tangent point.
        if not seg_in[2] or not seg_out[2]:
            continue

        t_in = flatten(seg_in[1] - seg_in[0])
        t_out = flatten(seg_out[1] - seg_out[0])
        if t_in is None or t_out is None:
            continue

        cross_z = (t_in.X * t_out.Y) - (t_in.Y * t_out.X)
        if cross_z <= 0.0:
            continue  # re-entrant corner of an L / T / cross column

        interior_deg = 180.0 - math.degrees(t_in.AngleTo(t_out))
        if abs(interior_deg - 90.0) > angle_tol_deg:
            continue  # chamfer, near-collinear vertex, or odd profile

        n_in = outward_normal_ccw(t_in)
        n_out = outward_normal_ccw(t_out)
        bisector = flatten(n_in + n_out)
        if bisector is None:
            continue

        corners.append({"point": point,
                        "bisector": bisector,
                        "interior": interior_deg})

    return corners


def column_local_frame(element, transform):
    """
    Plan axes of the column in host coordinates, corrected for mirroring.

    Used only for corner numbering, never for rotation.
    """
    ex, ey = XYZ.BasisX, XYZ.BasisY

    try:
        local = element.GetTransform()
        ex, ey = local.BasisX, local.BasisY
    except Exception:
        pass

    if transform is not None and not transform.IsIdentity:
        ex = transform.OfVector(ex)
        ey = transform.OfVector(ey)

    ex = flatten(ex)
    ey = flatten(ey)
    if ex is None or ey is None:
        return XYZ.BasisX, XYZ.BasisY

    # A mirrored link flips handedness; restore a right-handed frame so the
    # quadrant signs used for numbering stay meaningful.
    if ex.CrossProduct(ey).Z < 0.0:
        ey = ey.Negate()

    return ex, ey


def number_corners(corners, ex, ey):
    """
    Assign indices 1..n starting from the corner nearest local 135 degrees,
    walking the loop counter-clockwise.

    On a rectangle this reproduces: 1 top-left, 2 bottom-left,
    3 bottom-right, 4 top-right, in the column's own frame.
    """
    if not corners:
        return

    best_i, best_gap = 0, 1.0e9
    for i, corner in enumerate(corners):
        b = corner["bisector"]
        local_deg = math.degrees(math.atan2(b.DotProduct(ey),
                                            b.DotProduct(ex))) % 360.0
        corner["local_deg"] = local_deg

        gap = angular_distance_deg(local_deg, 135.0)
        if gap < best_gap:
            best_gap, best_i = gap, i

    count = len(corners)
    for step in range(count):
        corners[(best_i + step) % count]["index"] = step + 1


# ─── Guard outlines (plan profile) and direction ──────────────────────────────
#
# A guard's outline is read in its own family coordinates: a temporary
# instance is placed at the origin with no rotation inside a transaction that
# is always rolled back, its solids are united and projected to plan.
#
# Its direction comes from the outline's inner corner - the concave ~90 degree
# vertex where the guard wraps the column corner. The two edges meeting there
# point their outward normals into the column; the guard faces the opposite
# way. That vertex is also the point that has to land on the column corner,
# so families whose insertion point is elsewhere still land correctly.


def _pt_close(a, b, tol=1.0e-6):
    return abs(a[0] - b[0]) < tol and abs(a[1] - b[1]) < tol


def loop_area(pts):
    """Signed shoelace area of a list of (x, y); positive when CCW."""
    area = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        area += x0 * y1 - x1 * y0
    return area * 0.5


def loop_centroid(pts):
    """Area centroid of a polygon given as (x, y) points, or None."""
    area = loop_area(pts)
    if abs(area) < 1.0e-12:
        return None
    cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        f = x0 * y1 - x1 * y0
        cx += (x0 + x1) * f
        cy += (y0 + y1) * f
    return (cx / (6.0 * area), cy / (6.0 * area))


def clean_loop(pts):
    """Drop repeated and collinear points; returns a CCW list of (x, y)."""
    out = []
    for p in pts:
        if out and _pt_close(p, out[-1]):
            continue
        out.append(p)
    if len(out) > 1 and _pt_close(out[0], out[-1]):
        out.pop()

    changed = True
    while changed and len(out) > 3:
        changed = False
        n = len(out)
        for i in range(n):
            ax, ay = out[i - 1]
            bx, by = out[i]
            cx, cy = out[(i + 1) % n]
            ux, uy = bx - ax, by - ay
            vx, vy = cx - bx, cy - by
            lu = math.hypot(ux, uy)
            lv = math.hypot(vx, vy)
            if lu < 1.0e-9 or lv < 1.0e-9:
                out.pop(i)
                changed = True
                break
            cross = (ux * vy - uy * vx) / (lu * lv)
            dot = (ux * vx + uy * vy) / (lu * lv)
            if abs(cross) < 1.0e-6 and dot > 0.0:
                out.pop(i)
                changed = True
                break

    if len(out) >= 3 and loop_area(out) < 0.0:
        out.reverse()
    return out


def union_solids(solids):
    """One solid where Revit can unite them; the rest are kept separate."""
    merged = None
    extra = []
    for solid in solids:
        if merged is None:
            merged = solid
            continue
        try:
            merged = BooleanOperationsUtils.ExecuteBooleanOperation(
                merged, solid, BooleanOperationsType.Union)
        except Exception:
            extra.append(solid)
    if merged is None:
        return []
    return [merged] + extra


def plan_loops(solids):
    """Plan outline of the solids as a list of loops of (x, y) points."""
    loops = []
    for solid in union_solids(solids):
        face = None
        try:
            plane = Plane.CreateByNormalAndOrigin(
                XYZ.BasisZ, XYZ(0.0, 0.0, solid_min_z(solid)))
            face = ExtrusionAnalyzer.Create(solid, plane,
                                            XYZ.BasisZ).GetExtrusionBase()
        except Exception:
            face = None
        if face is None:
            face = bottom_planar_face(solid)
        if face is None:
            continue

        for curve_loop in face.GetEdgesAsCurveLoops():
            pts = []
            for curve in curve_loop:
                tess = list(curve.Tessellate())
                for p in tess[:-1]:
                    pts.append((p.X, p.Y))
            pts = clean_loop(pts)
            if len(pts) >= 3:
                loops.append(pts)
    return loops


def guard_direction(main_loop):
    """
    Outward direction and inner corner of a guard from its main plan loop.

    Returns (home (x, y), inner (x, y), method).
    """
    pts = main_loop
    n = len(pts)
    best = None
    for i in range(n):
        px, py = pts[i - 1]
        cx, cy = pts[i]
        nx, ny = pts[(i + 1) % n]
        ix, iy = cx - px, cy - py
        ox, oy = nx - cx, ny - cy
        li, lo = math.hypot(ix, iy), math.hypot(ox, oy)
        if li < VEC_TOL or lo < VEC_TOL:
            continue
        ix, iy, ox, oy = ix / li, iy / li, ox / lo, oy / lo

        cross = ix * oy - iy * ox
        if cross >= 0.0:
            continue  # convex vertex
        turn = math.degrees(math.acos(max(-1.0, min(1.0, ix * ox + iy * oy))))
        if abs(turn - 90.0) > INNER_CORNER_TOL_DEG:
            continue

        # Outward normals (CCW loop) of both edges point into the notch,
        # i.e. into the column. The guard faces the other way.
        sx = iy + oy
        sy = -ix - ox
        length = math.hypot(sx, sy)
        if length < VEC_TOL:
            continue
        home = (-sx / length, -sy / length)
        dist = math.hypot(cx, cy)
        if best is None or dist < best[0]:
            best = (dist, home, (cx, cy))

    if best is not None:
        return best[1], best[2], "inner corner"

    centroid = loop_centroid(pts)
    if centroid is not None and math.hypot(centroid[0], centroid[1]) > 1.0e-4:
        length = math.hypot(centroid[0], centroid[1])
        return ((-centroid[0] / length, -centroid[1] / length),
                (0.0, 0.0), "centroid")

    return (HOME_BISECTOR.X, HOME_BISECTOR.Y), (0.0, 0.0), "default"


def build_profile(solids):
    """Outline, size and direction of a guard, as a JSON-friendly dict."""
    loops = plan_loops(solids)
    if not loops:
        return None

    main = max(loops, key=lambda lp: abs(loop_area(lp)))
    home, inner, method = guard_direction(main)

    xs = [p[0] for lp in loops for p in lp]
    ys = [p[1] for lp in loops for p in lp]

    def r(v):
        return round(v, 6)

    return {"loops": [[[r(x), r(y)] for x, y in lp] for lp in loops],
            "extent": [r(min(xs)), r(min(ys)), r(max(xs)), r(max(ys))],
            "area": r(abs(loop_area(main))),
            "home": [r(home[0]), r(home[1])],
            "inner": [r(inner[0]), r(inner[1])],
            "method": method}


def same_profile(a, b):
    """True when two outlines have the same plan size and area."""
    if not a or not b:
        return False
    ea, eb = a["extent"], b["extent"]
    for i, j in ((0, 2), (1, 3)):
        if abs((ea[j] - ea[i]) - (eb[j] - eb[i])) > SAME_SIZE_TOL_FT:
            return False
    big = max(a["area"], b["area"], 1.0e-9)
    return abs(a["area"] - b["area"]) / big <= SAME_AREA_TOL


def temp_instance(document, symbol, level):
    """A throw-away instance at the origin, rotation 0, or None."""
    try:
        return document.Create.NewFamilyInstance(XYZ.Zero, symbol,
                                                 StructuralType.NonStructural)
    except Exception:
        pass
    if level is not None:
        try:
            return document.Create.NewFamilyInstance(XYZ.Zero, symbol, level,
                                                     StructuralType.NonStructural)
        except Exception:
            pass
    return None


def symbol_solids(symbol, instance):
    """Solids of a guard in its own family coordinates."""
    if instance is not None:
        try:
            inverse = instance.GetTransform().Inverse
        except Exception:
            inverse = None
        solids = element_solids(instance, inverse)
        if solids:
            return solids
    return element_solids(symbol, None)


def profiles_in_transaction(document, symbols):
    """
    {symbol id number: (profile or None, error text)} for the given symbols.

    Call inside an open transaction that the caller rolls back: it activates
    the types and places throw-away instances at the origin.
    """
    results = {}
    if not symbols:
        return results

    level = FilteredElementCollector(document).OfClass(Level).FirstElement()

    for symbol in symbols:
        try:
            if not symbol.IsActive:
                symbol.Activate()
        except Exception:
            pass
    document.Regenerate()

    instances = {}
    for symbol in symbols:
        instances[eid_value(symbol.Id)] = temp_instance(document, symbol, level)
    document.Regenerate()

    for symbol in symbols:
        key = eid_value(symbol.Id)
        try:
            profile = build_profile(symbol_solids(symbol, instances.get(key)))
            results[key] = (profile, None if profile else "no 3D outline")
        except Exception as ex:
            results[key] = (None, "outline failed: {}".format(ex))
    return results


def analyze_symbols(document, symbols):
    """
    {symbol id number: (profile or None, error text)} for the given symbols.

    Runs in a transaction that is always rolled back - nothing is kept.
    Needs a document with no transaction open.
    """
    if not symbols:
        return {}

    t = Transaction(document, "Read corner guard outlines")
    t.Start()
    handled, fatal = {}, []
    make_silent(t, handled, fatal)
    try:
        results = profiles_in_transaction(document, symbols)
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        raise

    if t.GetStatus() == TransactionStatus.Started:
        t.RollBack()
    return results


def probe_profile(symbol):
    """Outline of a type in the active project, or None."""
    try:
        profile, _ = analyze_symbols(doc, [symbol]).get(eid_value(symbol.Id),
                                                         (None, None))
        return profile
    except Exception:
        return None


# ─── Library file and cache ───────────────────────────────────────────────────


def library_path():
    here = os.path.dirname(os.path.abspath(__file__))
    for folder in (here, os.path.dirname(here)):
        path = os.path.join(folder, LIBRARY_FILE)
        if os.path.isfile(path):
            return path
    return None


def library_stamp(path):
    """What identifies one version of the library file."""
    return {"path": os.path.normcase(os.path.abspath(path)),
            "size": os.path.getsize(path),
            "mtime": round(os.path.getmtime(path), 2)}


def read_cache(path):
    """Cached guards for this exact library file, or None."""
    if not os.path.isfile(CACHE_FILE):
        return None
    try:
        data = json.loads(System.IO.File.ReadAllText(CACHE_FILE))
    except Exception:
        return None
    if data.get("version") != CACHE_VERSION:
        return None
    stamp, cached = library_stamp(path), data.get("source") or {}
    if cached.get("path") != stamp["path"] or cached.get("size") != stamp["size"]:
        return None
    try:
        if abs(float(cached.get("mtime")) - stamp["mtime"]) > 0.01:
            return None
    except Exception:
        return None
    return data.get("guards") or [], data.get("skipped") or []


def write_cache(path, guards, skipped):
    """Save the catalog. A failure only means it is read again next time."""
    try:
        if not os.path.isdir(CACHE_FOLDER):
            os.makedirs(CACHE_FOLDER)
        data = {"version": CACHE_VERSION, "source": library_stamp(path),
                "guards": guards, "skipped": skipped}
        System.IO.File.WriteAllText(CACHE_FILE, json.dumps(data))
    except Exception:
        pass


class LibraryDoc(object):
    """Opens the library project in the background and closes it again.
    A copy the user already has open is used as it is and left open."""

    def __init__(self, path):
        self.path = path
        self.doc = None
        self.owned = False

    def __enter__(self):
        wanted = os.path.normcase(os.path.abspath(self.path))
        for open_doc in app.Documents:
            try:
                if (not open_doc.IsFamilyDocument and open_doc.PathName and
                        os.path.normcase(os.path.abspath(open_doc.PathName)) == wanted):
                    self.doc = open_doc
                    return open_doc
            except Exception:
                continue

        options = OpenOptions()
        try:
            if BasicFileInfo.Extract(self.path).IsWorkshared:
                options.DetachFromCentralOption = \
                    DetachFromCentralOption.DetachAndDiscardWorksets
        except Exception:
            pass
        model_path = ModelPathUtils.ConvertUserVisiblePathToModelPath(self.path)
        self.doc = app.OpenDocumentFile(model_path, options)
        self.owned = True
        return self.doc

    def __exit__(self, *args):
        if self.owned and self.doc is not None:
            try:
                self.doc.Close(False)
            except Exception:
                pass
        return False


def library_symbols(lib_doc):
    allowed = [int(bic) for bic in LIBRARY_BICS]
    found = []
    for symbol in FilteredElementCollector(lib_doc).OfClass(FamilySymbol):
        if category_id(symbol) in allowed:
            found.append(symbol)
    return found


def build_catalog(path):
    """Read every guard in the library: (guards, skipped labels)."""
    guards, skipped = [], []
    with LibraryDoc(path) as lib_doc:
        symbols = library_symbols(lib_doc)
        results = analyze_symbols(lib_doc, symbols)
        for symbol in symbols:
            label = u"{} : {}".format(family_name(symbol), element_name(symbol))
            profile, error = results.get(eid_value(symbol.Id), (None, "not read"))
            if profile is None:
                skipped.append(u"{} ({})".format(label, error))
                continue
            guards.append({"family": family_name(symbol),
                           "type": element_name(symbol),
                           "category": category_id(symbol),
                           "profile": profile})
    guards.sort(key=lambda g: (g["family"].lower(), g["type"].lower()))
    return guards, skipped


def load_catalog():
    """(guards, status text) - from the cache when the library is unchanged."""
    path = library_path()
    if path is None:
        return [], u"Built-in guard library not found ({}).".format(LIBRARY_FILE)

    cached = read_cache(path)
    if cached is None:
        try:
            with forms.ProgressBar(title="Reading the built-in guard library...") as pb:
                pb.update_progress(1, 2)
                guards, skipped = build_catalog(path)
                pb.update_progress(2, 2)
        except Exception as ex:
            return [], u"Could not read the built-in guard library: {}".format(ex)
        write_cache(path, guards, skipped)
    else:
        guards, skipped = cached

    status = u"{} from the guard library.".format(bd.plural(len(guards), u"built-in guard"))
    if skipped:
        status += u" {} skipped (no 3D outline).".format(bd.plural(len(skipped), u"type"))
    return guards, status


# ─── My Guards (the user's own guards) ────────────────────────────────────────
#
# Saved per user in MY_GUARDS_FILE. Each guard remembers where it comes from:
#   source "rfa"     - a family file on disk (path); loaded when placed
#   source "project" - a type that must already be loaded in the project
# plus its family / type / category names and its outline (profile), so the
# preview works in any project. Outlines of family files are read by loading
# the file into the active project inside a transaction that is rolled back.


def source_of(entry):
    return entry.get("source", "library")


def guard_key(entry):
    """What makes one My Guards entry unique."""
    path = entry.get("path") or u""
    if path:
        path = os.path.normcase(os.path.abspath(path))
    return u"{}|{}|{}|{}|{}".format(source_of(entry), path, entry["family"],
                                    entry["type"], entry["category"])


def file_stamp(path):
    return {"size": os.path.getsize(path),
            "mtime": round(os.path.getmtime(path), 2)}


def same_stamp(a, b):
    try:
        return (a["size"] == b["size"] and
                abs(float(a["mtime"]) - float(b["mtime"])) <= 0.01)
    except Exception:
        return False


def read_my_guards():
    if not os.path.isfile(MY_GUARDS_FILE):
        return []
    try:
        data = json.loads(System.IO.File.ReadAllText(MY_GUARDS_FILE))
    except Exception:
        return []
    if data.get("version") != MY_GUARDS_VERSION:
        return []
    return [g for g in (data.get("guards") or [])
            if source_of(g) in ("rfa", "project")]


def write_my_guards(guards):
    """Save My Guards. Returns False when the file could not be written."""
    keep = []
    for g in guards:
        item = dict(g)
        item.pop("missing", None)       # worked out again on every run
        keep.append(item)
    try:
        if not os.path.isdir(CACHE_FOLDER):
            os.makedirs(CACHE_FOLDER)
        System.IO.File.WriteAllText(
            MY_GUARDS_FILE,
            json.dumps({"version": MY_GUARDS_VERSION, "guards": keep}))
        return True
    except Exception:
        return False


def find_family_by_name(name):
    for family in FilteredElementCollector(doc).OfClass(Family):
        if family.Name == name:
            return family
    return None


def load_family_file(path):
    """Load an .rfa over any project copy; returns the Family.
    Call inside an open transaction."""
    family_ref = clr.Reference[Family]()
    doc.LoadFamily(path, GuardLoadOptions(), family_ref)
    family = family_ref.Value
    if family is None:
        family = find_family_by_name(os.path.splitext(os.path.basename(path))[0])
    if family is None:
        raise Exception(u"Revit could not load the family")
    return family


def read_rfa_guards(path):
    """
    One My Guards entry per type in a family file, with its outline.

    The file is loaded into the active project inside a transaction that is
    always rolled back, so the project is left exactly as it was.
    """
    entries = []
    t = Transaction(doc, "Read corner guard family")
    t.Start()
    handled, fatal = {}, []
    make_silent(t, handled, fatal)
    try:
        family = load_family_file(path)
        symbols = [doc.GetElement(i) for i in family.GetFamilySymbolIds()]
        symbols = [s for s in symbols if s is not None]
        results = profiles_in_transaction(doc, symbols)
        stamp = file_stamp(path)
        for symbol in symbols:
            profile, _ = results.get(eid_value(symbol.Id), (None, None))
            entries.append({"source": "rfa",
                            "path": os.path.abspath(path),
                            "stamp": stamp,
                            "family": family_name(symbol),
                            "type": element_name(symbol),
                            "category": category_id(symbol),
                            "profile": profile})
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        raise

    if t.GetStatus() == TransactionStatus.Started:
        t.RollBack()
    entries.sort(key=lambda g: g["type"].lower())
    return entries


def project_type_guards(symbols):
    """My Guards entries for family types already in the project."""
    results = analyze_symbols(doc, symbols)
    entries = []
    for symbol in symbols:
        profile, _ = results.get(eid_value(symbol.Id), (None, None))
        entries.append({"source": "project",
                        "family": family_name(symbol),
                        "type": element_name(symbol),
                        "category": category_id(symbol),
                        "profile": profile})
    return entries


def refresh_my_guards(guards):
    """
    Bring saved guards up to date before the window opens: a family file
    that is gone is marked missing, one that changed since it was added has
    its outlines read again (keeping only the types that were in the list).
    """
    changed = False
    by_path = {}
    for g in guards:
        if source_of(g) == "rfa":
            by_path.setdefault(g.get("path") or u"", []).append(g)

    for path, entries in by_path.items():
        if not path or not os.path.isfile(path):
            for g in entries:
                g["missing"] = True
            continue
        if all(same_stamp(g.get("stamp") or {}, file_stamp(path)) for g in entries):
            continue
        try:
            fresh = dict((guard_key(f), f) for f in read_rfa_guards(path))
        except Exception:
            continue
        for g in entries:
            new = fresh.get(guard_key(g))
            if new is not None:
                g["profile"] = new["profile"]
                g["stamp"] = new["stamp"]
                changed = True

    if changed:
        write_my_guards(guards)
    return guards


# ─── Guard vs. the project ────────────────────────────────────────────────────


class GuardLoadOptions(IFamilyLoadOptions):
    """Loads the library family over a project copy of the same name."""

    def OnFamilyFound(self, familyInUse, overwriteParameterValues):
        overwriteParameterValues.Value = True
        return True

    def OnSharedFamilyFound(self, sharedFamily, familyInUse, source,
                            overwriteParameterValues):
        source.Value = FamilySource.Family
        overwriteParameterValues.Value = True
        return True


def entry_label(entry):
    return u"{} : {}".format(entry["family"], entry["type"])


def project_keys():
    """(family, type, category) of every family type in the project."""
    keys = set()
    for symbol in FilteredElementCollector(doc).OfClass(FamilySymbol):
        keys.add((family_name(symbol), element_name(symbol), category_id(symbol)))
    return keys


def project_match(entry):
    """(the project's type with the same names or None, family is present)."""
    family_present = False
    for symbol in FilteredElementCollector(doc).OfClass(FamilySymbol):
        if family_name(symbol) != entry["family"]:
            continue
        if category_id(symbol) != entry["category"]:
            continue
        family_present = True
        if element_name(symbol) == entry["type"]:
            return symbol, True
    return None, family_present


def plan_guard(entry):
    """
    Decide where a built-in guard or a guard from a family file comes from,
    before anything changes.

    Returns {"action": "use", "symbol", "profile", "note"} to place the
    project's own type, {"action": "load", ...} to load it from the library
    or the file, or None when the user cancels.
    """
    label = entry_label(entry)
    from_file = source_of(entry) == "rfa"
    origin = (os.path.basename(entry.get("path") or u"") if from_file
              else u"the guard library")
    family_word = u"the family file" if from_file else u"the built-in family"
    file_missing = from_file and not os.path.isfile(entry.get("path") or u"")
    symbol, family_present = project_match(entry)

    if symbol is not None:
        live = probe_profile(symbol)
        if file_missing:
            return {"action": "use", "symbol": symbol,
                    "profile": live or entry.get("profile"),
                    "note": u"project's copy used - the family file is missing"}
        if live is not None and same_profile(live, entry.get("profile")):
            return {"action": "use", "symbol": symbol, "profile": live,
                    "note": u"already in the project - the project's copy was used"}

        why = (u"Its outline could not be read, so it cannot be confirmed "
               u"as the same guard." if live is None else
               u"Its outline is a different size from the one in {}.".format(origin))
        choice = bd.choose(
            u"The project already has a type called {}.\n\n{}".format(label, why),
            TITLE,
            [(u"Use the project's type",
              u"Places the type that is already in the project."),
             (u"Replace with {}".format(family_word),
              u"Reloads the family from {}. Other types of this family in "
              u"the project are updated too.".format(origin))],
            heading=u"Same name, not confirmed as the same guard")
        if choice is None:
            return None
        if choice == 0:
            return {"action": "use", "symbol": symbol,
                    "profile": live or entry.get("profile"),
                    "note": u"project's type used (not confirmed as the same guard)"}
        return {"action": "load", "entry": entry,
                "note": u"reloaded from {} over the project's copy".format(origin)}

    if file_missing:
        notify(TITLE, u"The family file of {} is missing:\n\n{}".format(
            label, entry.get("path")))
        return None

    if family_present:
        choice = bd.choose(
            u"The family {} is in the project, but without the type {}.\n\n"
            u"Loading {} adds the type and updates the family's other types "
            u"in the project.".format(entry["family"], entry["type"], family_word),
            TITLE,
            [(u"Load {}".format(family_word), u"Loads it from {}.".format(origin))],
            heading=u"Family already in the project")
        if choice is None:
            return None

    return {"action": "load", "entry": entry,
            "note": u"loaded from {}".format(origin)}


def plan_project_type(entry):
    """A My Guards entry that must already be loaded in the project."""
    symbol, _ = project_match(entry)
    if symbol is None:
        notify(TITLE, u"{} is not loaded in this project.".format(entry_label(entry)))
        return None
    return {"action": "use", "symbol": symbol,
            "profile": probe_profile(symbol) or entry.get("profile"),
            "note": u"your guard - type in the project"}


def find_library_symbol(lib_doc, entry):
    for symbol in library_symbols(lib_doc):
        if (family_name(symbol) == entry["family"] and
                element_name(symbol) == entry["type"] and
                category_id(symbol) == entry["category"]):
            return symbol
    return None


def load_built_in(entry):
    """Load the built-in guard's family into the project; returns its type.
    Call with no transaction open (a transaction group is fine)."""
    path = library_path()
    if path is None:
        raise Exception(u"The guard library {} is missing.".format(LIBRARY_FILE))

    family = None
    with LibraryDoc(path) as lib_doc:
        lib_symbol = find_library_symbol(lib_doc, entry)
        if lib_symbol is None:
            raise Exception(u"{} is no longer in the guard library.".format(
                entry_label(entry)))
        family_doc = lib_doc.EditFamily(lib_symbol.Family)
        try:
            family = family_doc.LoadFamily(doc, GuardLoadOptions())
        finally:
            family_doc.Close(False)

    symbol, _ = project_match(entry)
    if symbol is None and family is not None:
        for symbol_id in family.GetFamilySymbolIds():
            candidate = doc.GetElement(symbol_id)
            if element_name(candidate) == entry["type"]:
                symbol = candidate
                break
    if symbol is None:
        raise Exception(u"{} did not load into the project.".format(entry_label(entry)))
    return symbol


def load_rfa(entry):
    """Load a My Guards family file into the project; returns its type.
    Call with no transaction open (a transaction group is fine)."""
    path = entry.get("path") or u""
    if not os.path.isfile(path):
        raise Exception(u"The family file is missing: {}".format(path))

    t = Transaction(doc, "Load corner guard family")
    t.Start()
    try:
        family = load_family_file(path)
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        raise
    t.Commit()

    symbol, _ = project_match(entry)
    if symbol is None:
        for symbol_id in family.GetFamilySymbolIds():
            candidate = doc.GetElement(symbol_id)
            if element_name(candidate) == entry["type"]:
                symbol = candidate
                break
    if symbol is None:
        raise Exception(u"{} is not in {}.".format(entry_label(entry),
                                                  os.path.basename(path)))
    return symbol


def load_guard(entry):
    """Get a built-in guard or a guard from a family file into the project."""
    if source_of(entry) == "rfa":
        return load_rfa(entry)
    return load_built_in(entry)


def orientation_from(profile):
    """(home bisector XYZ, inner corner XYZ, method) for placement."""
    if not profile:
        return HOME_BISECTOR, XYZ.Zero, "default"
    home = flatten(XYZ(profile["home"][0], profile["home"][1], 0.0))
    if home is None:
        return HOME_BISECTOR, XYZ.Zero, "default"
    inner = XYZ(profile["inner"][0], profile["inner"][1], 0.0)
    return home, inner, profile.get("method", "default")


# ─── Column gathering ─────────────────────────────────────────────────────────


class HostColumnFilter(ISelectionFilter):
    """Active-document architectural and structural columns."""

    def __init__(self, allowed_ids):
        self.allowed_ids = allowed_ids

    def AllowElement(self, element):
        try:
            if element.Category is None:
                return False
            return eid_value(element.Category.Id) in self.allowed_ids
        except Exception:
            return False

    def AllowReference(self, reference, point):
        return False


class LinkedColumnFilter(ISelectionFilter):
    """Columns living inside a loaded Revit link."""

    def __init__(self, allowed_ids):
        self.allowed_ids = allowed_ids

    def AllowElement(self, element):
        return isinstance(element, RevitLinkInstance)

    def AllowReference(self, reference, point):
        try:
            link_instance = doc.GetElement(reference.ElementId)
            if not isinstance(link_instance, RevitLinkInstance):
                return False
            link_doc = link_instance.GetLinkDocument()
            if link_doc is None:
                return False
            linked_element = link_doc.GetElement(reference.LinkedElementId)
            if linked_element is None or linked_element.Category is None:
                return False
            return eid_value(linked_element.Category.Id) in self.allowed_ids
        except Exception:
            return False


def column_category_ids():
    return [int(bic) for bic in COLUMN_BICS]


def pick_host_columns():
    """Returns a list of (element, transform, label) tuples."""
    refs = uidoc.Selection.PickObjects(
        ObjectType.Element,
        HostColumnFilter(column_category_ids()),
        "Pick columns in the active document, then Finish")

    picked, seen = [], set()
    for ref in refs:
        elem = doc.GetElement(ref.ElementId)
        if elem is None:
            continue
        key = eid_value(elem.Id)
        if key in seen:
            continue
        seen.add(key)
        picked.append((elem, None, "Host {}".format(key)))
    return picked


def pick_linked_columns():
    """Returns a list of (element, transform, label) tuples."""
    refs = uidoc.Selection.PickObjects(
        ObjectType.LinkedElement,
        LinkedColumnFilter(column_category_ids()),
        "Pick columns in a link, then Finish")

    picked, seen = [], set()
    for ref in refs:
        link_instance = doc.GetElement(ref.ElementId)
        if not isinstance(link_instance, RevitLinkInstance):
            continue
        link_doc = link_instance.GetLinkDocument()
        if link_doc is None:
            continue
        elem = link_doc.GetElement(ref.LinkedElementId)
        if elem is None:
            continue

        key = (eid_value(link_instance.Id), eid_value(elem.Id))
        if key in seen:
            continue
        seen.add(key)

        picked.append((elem,
                       link_instance.GetTotalTransform(),
                       "Link {} / {}".format(eid_value(link_instance.Id),
                                             eid_value(elem.Id))))
    return picked


# ─── Active view / level ──────────────────────────────────────────────────────


def view_level(view):
    """
    The level a plan view is generated from.

    GenLevel is the authoritative source for every ViewPlan flavour
    (floor, ceiling, structural, area); LevelId is the fallback.
    """
    level = None

    try:
        level = view.GenLevel
    except Exception:
        level = None

    if level is None:
        try:
            level = doc.GetElement(view.LevelId)
        except Exception:
            level = None

    return level


def validate_active_view():
    """
    Enforce the 2D plan-view restriction.

    Returns (view, level) on success, or (None, message) on refusal.
    """
    view = doc.ActiveView

    if view is None:
        return None, "There is no active view."

    if view.IsTemplate:
        return None, ("The active view is a view template.\n\n"
                      "Open a real 2D plan view and run again.")

    if not isinstance(view, ViewPlan):
        return None, ("Corner Guard Placer only runs in a 2D plan view "
                      "(floor, ceiling, structural or area plan).\n\n"
                      "Active view: {} ({})\n\n"
                      "Guards are placed on the active view's level, so the "
                      "view has to have one. Open the plan of the level you "
                      "want the guards on, then run again."
                      .format(element_name(view), view.ViewType))

    level = view_level(view)
    if level is None:
        return None, ("The active plan view '{}' has no associated level, "
                      "so there is nothing to place the guards on."
                      .format(element_name(view)))

    return (view, level), None


# ─── Placement ────────────────────────────────────────────────────────────────


def place_instance(symbol, point, level):
    """
    Create the family instance at rotation 0.

    The level overload is preferred so the instance reports a sensible host
    level; the three-argument form is the fallback for families that reject it.
    """
    try:
        return doc.Create.NewFamilyInstance(point, symbol, level,
                                            StructuralType.NonStructural)
    except Exception:
        return doc.Create.NewFamilyInstance(point, symbol,
                                            StructuralType.NonStructural)


def snap_to_point(instance, target):
    """
    The level overload does not always honour the supplied Z, so correct the
    instance onto the exact target before rotating about it.
    """
    try:
        location = instance.Location
        current = location.Point
    except Exception:
        return
    delta = target - current
    if delta.GetLength() > 1.0e-9:
        ElementTransformUtils.MoveElement(doc, instance.Id, delta)


def rotate_instance(instance_id, point, angle_deg):
    axis = Line.CreateBound(point, point + XYZ.BasisZ)
    ElementTransformUtils.RotateElement(doc, instance_id, axis,
                                        math.radians(angle_deg))


# ─── UI ───────────────────────────────────────────────────────────────────────

# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)


def collect_symbols(all_categories):
    """Family symbols offered in the picker, as (label, symbol) pairs."""
    allowed = [int(bic) for bic in DEFAULT_SYMBOL_BICS]
    pairs = []

    for symbol in FilteredElementCollector(doc).OfClass(FamilySymbol).ToElements():
        try:
            category = symbol.Category
            if category is None:
                continue
            if not all_categories and eid_value(category.Id) not in allowed:
                continue
            pairs.append(("{} : {}".format(symbol.Family.Name,
                                           element_name(symbol)), symbol))
        except Exception:
            continue

    pairs.sort(key=lambda pair: pair[0].lower())
    return pairs


def ask_source():
    """Front door: active document or linked model. None when cancelled."""
    choice = bd.choose(
        u"Corner guards are placed in the active document either way - this "
        u"only decides where the columns are picked from.",
        TITLE,
        [(u"Active document", u"Pick columns modelled in this project"),
         (u"Linked model", u"Pick columns inside a loaded Revit link")],
        heading=u"Where are the columns?")
    if choice is None:
        return None
    return choice == 1


def draw_preview(window, canvas, profile):
    """Draw a guard's plan outline, its inner corner and the way it faces."""
    canvas.Children.Clear()
    if not profile or not profile.get("loops"):
        return

    accent = window.FindResource("AccentBrush")
    text_brush = window.FindResource("TextBrush")
    muted = window.FindResource("StrokeBrush")
    fill = bd.brush("#33F1C21B")

    loops = profile["loops"]
    ext = profile["extent"]
    size = max(ext[2] - ext[0], ext[3] - ext[1], 1.0e-6)
    home = profile["home"]
    inner = profile["inner"]
    method = profile.get("method", "default")

    # A dashed column corner tucked into the guard, to show which way it sits.
    ghost = []
    if method != "default":
        ghost_size = size * 0.55
        back = (-home[0], -home[1])
        c45 = math.cos(math.radians(45.0))
        e1 = ((back[0] - back[1]) * c45, (back[0] + back[1]) * c45)
        e2 = ((back[0] + back[1]) * c45, (-back[0] + back[1]) * c45)
        ghost = [(inner[0], inner[1]),
                 (inner[0] + e1[0] * ghost_size, inner[1] + e1[1] * ghost_size),
                 (inner[0] + (e1[0] + e2[0]) * ghost_size,
                  inner[1] + (e1[1] + e2[1]) * ghost_size),
                 (inner[0] + e2[0] * ghost_size, inner[1] + e2[1] * ghost_size)]

    arrow_len = size * 0.45
    tip = (inner[0] + home[0] * arrow_len, inner[1] + home[1] * arrow_len)

    xs = [p[0] for lp in loops for p in lp] + [p[0] for p in ghost] + [0.0, tip[0]]
    ys = [p[1] for lp in loops for p in lp] + [p[1] for p in ghost] + [0.0, tip[1]]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)

    width, height, margin = canvas.Width, canvas.Height, 18.0
    span = max(max_x - min_x, max_y - min_y, 1.0e-6)
    scale = min(width, height) - 2.0 * margin
    scale = scale / span
    off_x = (width - (max_x - min_x) * scale) / 2.0
    off_y = (height - (max_y - min_y) * scale) / 2.0

    def to_canvas(x, y):
        return WpfPoint(off_x + (x - min_x) * scale,
                        height - (off_y + (y - min_y) * scale))

    def polygon(points, stroke, thickness, fill_brush=None, dashed=False):
        shape = Polygon()
        collection = PointCollection()
        for x, y in points:
            collection.Add(to_canvas(x, y))
        shape.Points = collection
        shape.Stroke = stroke
        shape.StrokeThickness = thickness
        if fill_brush is not None:
            shape.Fill = fill_brush
        if dashed:
            dashes = DoubleCollection()
            dashes.Add(4.0)
            dashes.Add(3.0)
            shape.StrokeDashArray = dashes
        canvas.Children.Add(shape)

    def line(a, b, stroke, thickness):
        pa, pb = to_canvas(a[0], a[1]), to_canvas(b[0], b[1])
        shape = WpfLine()
        shape.X1, shape.Y1, shape.X2, shape.Y2 = pa.X, pa.Y, pb.X, pb.Y
        shape.Stroke = stroke
        shape.StrokeThickness = thickness
        canvas.Children.Add(shape)

    if ghost:
        polygon(ghost, muted, 1.0, dashed=True)

    for lp in loops:
        polygon(lp, accent, 1.6, fill)

    # Facing arrow from the inner corner.
    line(inner, tip, text_brush, 1.4)
    head = size * 0.08
    left = rotate_xy(XYZ(-home[0], -home[1], 0.0), 30.0)
    right = rotate_xy(XYZ(-home[0], -home[1], 0.0), -30.0)
    polygon([tip,
             (tip[0] + left.X * head, tip[1] + left.Y * head),
             (tip[0] + right.X * head, tip[1] + right.Y * head)],
            text_brush, 1.0, text_brush)

    # Insertion point of the family.
    dot = Ellipse()
    dot.Width = dot.Height = 6.0
    dot.Fill = text_brush
    origin = to_canvas(0.0, 0.0)
    Canvas.SetLeft(dot, origin.X - 3.0)
    Canvas.SetTop(dot, origin.Y - 3.0)
    canvas.Children.Add(dot)


def pick_project_types(owner):
    """Picker for family types already in the project, to add to My Guards.
    Returns the chosen FamilySymbols (an empty list when cancelled)."""
    win = bd.load_window(__file__, "pick.xaml")
    txt_search = win.FindName("TxtSearch")
    txt_hint = win.FindName("TxtSearchHint")
    lst = win.FindName("LstPick")
    chk_all = win.FindName("ChkAllCats")
    txt_count = win.FindName("TxtCount")
    btn_add = win.FindName("BtnAdd")
    btn_cancel = win.FindName("BtnCancel")
    try:
        win.Owner = owner
    except Exception:
        pass

    state = {"pairs": [], "chosen": set(), "filling": False, "result": []}
    frame = DispatcherFrame()

    def update_count():
        count = len([1 for _, sym in state["pairs"]
                     if eid_value(sym.Id) in state["chosen"]])
        txt_count.Text = u"{} selected".format(count) if count else u""
        btn_add.IsEnabled = count > 0

    def populate(text=None):
        needle = (txt_search.Text or u"").strip().lower()
        state["filling"] = True
        lst.Items.Clear()
        for label, sym in state["pairs"]:
            if needle and needle not in label.lower():
                continue
            item = ListBoxItem()
            item.Content = label
            item.Tag = eid_value(sym.Id)
            lst.Items.Add(item)
            if item.Tag in state["chosen"]:
                lst.SelectedItems.Add(item)
        state["filling"] = False
        update_count()

    def refill():
        state["pairs"] = collect_symbols(bool(chk_all.IsChecked))
        populate()

    def on_selection(sender, args):
        if state["filling"]:
            return
        for item in args.AddedItems:
            state["chosen"].add(item.Tag)
        for item in args.RemovedItems:
            state["chosen"].discard(item.Tag)
        update_count()

    def on_all(sender, args):
        refill()

    def on_add(sender, args):
        state["result"] = [sym for _, sym in state["pairs"]
                           if eid_value(sym.Id) in state["chosen"]]
        win.Close()

    def on_cancel(sender, args):
        win.Close()

    def on_closed(sender, args):
        frame.Continue = False

    bd_ui.watch_search(txt_search, txt_hint, populate)
    lst.SelectionChanged += SelectionChangedEventHandler(on_selection)
    chk_all.Click += RoutedEventHandler(on_all)
    btn_add.Click += RoutedEventHandler(on_add)
    btn_cancel.Click += RoutedEventHandler(on_cancel)
    win.Closed += EventHandler(on_closed)

    refill()
    win.Show()
    Dispatcher.PushFrame(frame)
    return state["result"]


def show_ui(from_link, view, level, catalog, library_status, my_guards):
    """
    Modal window listing Built-in Guards and My Guards.
    Returns {"entry": ...} for the chosen guard, or None.
    my_guards is edited in place (and saved) when guards are added or removed.
    """
    window = bd.load_window(__file__)

    txt_source = window.FindName("TxtSource")
    txt_target = window.FindName("TxtTarget")
    txt_search = window.FindName("TxtSearch")
    txt_hint = window.FindName("TxtSearchHint")
    lst_types = window.FindName("LstTypes")
    btn_add = window.FindName("BtnAdd")
    btn_remove = window.FindName("BtnRemove")
    txt_library = window.FindName("TxtLibrary")
    txt_name = window.FindName("TxtPreviewName")
    txt_size = window.FindName("TxtPreviewSize")
    txt_dir = window.FindName("TxtPreviewDir")
    txt_note = window.FindName("TxtPreviewNote")
    canvas = window.FindName("PreviewCanvas")
    txt_error = window.FindName("TxtError")
    btn_run = window.FindName("BtnRun")
    btn_cancel = window.FindName("BtnCancel")

    txt_source.Text = ("Source: linked model" if from_link
                       else "Source: active document")
    txt_target.Text = "Placing on {} (from view {})".format(
        element_name(level), element_name(view))
    txt_library.Text = library_status or u""

    in_project = project_keys()
    section_style = window.FindResource("Section")
    sub_brush = window.FindResource("SubtextBrush")

    state = {"result": None, "frame": None, "payload": {}, "selected": None}

    def is_in_project(entry):
        return (entry["family"], entry["type"], entry["category"]) in in_project

    def header(text):
        item = ListBoxItem()
        block = TextBlock()
        block.Text = text
        block.Style = section_style
        block.Margin = System.Windows.Thickness(0, 6, 0, 2)
        item.Content = block
        item.IsEnabled = False
        item.Focusable = False
        return item

    def hint(text):
        item = ListBoxItem()
        block = TextBlock()
        block.Text = text
        block.Foreground = sub_brush
        block.FontSize = 11
        block.TextWrapping = System.Windows.TextWrapping.Wrap
        item.Content = block
        item.IsEnabled = False
        item.Focusable = False
        return item

    def entry_item(key, label, note):
        item = ListBoxItem()
        row = StackPanel()
        row.Orientation = Orientation.Horizontal
        name = TextBlock()
        name.Text = label
        row.Children.Add(name)
        if note:
            tag = TextBlock()
            tag.Text = u"   " + note
            tag.Foreground = sub_brush
            tag.FontSize = 11
            tag.VerticalAlignment = System.Windows.VerticalAlignment.Center
            row.Children.Add(tag)
        item.Content = row
        item.Tag = key
        return item

    def mine_note(entry):
        if source_of(entry) == "project":
            return u"project type" if is_in_project(entry) else u"not in this project"
        if is_in_project(entry):
            return u"in project"
        if entry.get("missing"):
            return u"file missing"
        return u"from file"

    def apply_filter(text=None):
        needle = (txt_search.Text or u"").strip().lower()
        lst_types.Items.Clear()
        state["payload"] = {}
        reselect = None

        builtins = [e for e in catalog
                    if not needle or needle in entry_label(e).lower()]
        if builtins:
            lst_types.Items.Add(header(u"BUILT-IN GUARDS"))
            for entry in builtins:
                key = u"b|{}|{}|{}".format(entry["family"], entry["type"],
                                           entry["category"])
                state["payload"][key] = ("builtin", entry)
                item = entry_item(key, entry_label(entry),
                                  u"in project" if is_in_project(entry) else u"")
                lst_types.Items.Add(item)
                if key == state["selected"]:
                    reselect = item

        mine = sorted([e for e in my_guards
                       if not needle or needle in entry_label(e).lower()],
                      key=lambda e: entry_label(e).lower())
        if mine or not needle:
            lst_types.Items.Add(header(u"MY GUARDS"))
        if not mine and not needle:
            lst_types.Items.Add(hint(u"Click Add guard to put your own guards here."))
        for entry in mine:
            key = u"m|" + guard_key(entry)
            state["payload"][key] = ("mine", entry)
            item = entry_item(key, entry_label(entry), mine_note(entry))
            lst_types.Items.Add(item)
            if key == state["selected"]:
                reselect = item

        if reselect is not None:
            lst_types.SelectedItem = reselect

    def select_key(key):
        for item in lst_types.Items:
            if item.Tag == key:
                lst_types.SelectedItem = item
                lst_types.ScrollIntoView(item)
                return True
        return False

    def select_first():
        """Select the first guard in the list when nothing is selected."""
        if lst_types.SelectedItem is not None:
            return
        for item in lst_types.Items:
            if item.IsEnabled and item.Tag is not None:
                lst_types.SelectedItem = item
                return

    def current_payload():
        item = lst_types.SelectedItem
        if item is None or item.Tag is None:
            return None
        return state["payload"].get(item.Tag)

    def update_preview():
        payload = current_payload()
        canvas.Children.Clear()
        txt_size.Text = txt_dir.Text = txt_note.Text = u""
        btn_remove.IsEnabled = payload is not None and payload[0] == "mine"
        if payload is None:
            txt_name.Text = u"No guard selected"
            return

        kind, entry = payload
        profile = entry.get("profile")
        txt_name.Text = entry_label(entry)
        if profile:
            draw_preview(window, canvas, profile)
            ext = profile["extent"]
            txt_size.Text = u"Plan size {} \u00d7 {}".format(
                bd.fmt_mm(ext[2] - ext[0], 1, unit=False),
                bd.fmt_mm(ext[3] - ext[1], 1))
            txt_dir.Text = METHOD_TEXT.get(profile.get("method"), u"")
        else:
            txt_dir.Text = (u"No 3D outline could be read - it is placed "
                            u"facing the default direction (top-left).")

        found = is_in_project(entry)
        source = source_of(entry)
        if source == "library":
            note = (u"Already in this project - its copy is used if it "
                    u"matches the built-in guard." if found
                    else u"Loaded into the project when you place it.")
        elif source == "rfa":
            filename = os.path.basename(entry.get("path") or u"")
            if found:
                note = (u"From {}. Already in this project - its copy is used "
                        u"if it matches the file.".format(filename))
            elif entry.get("missing"):
                note = u"The family file is missing:\n{}".format(entry.get("path"))
            else:
                note = u"From {}. Loaded into the project when you place it.".format(
                    filename)
        else:
            note = (u"Family type in this project." if found else
                    u"Not loaded in this project - load its family to place it.")
        txt_note.Text = note

    def on_selection(sender, args):
        item = lst_types.SelectedItem
        state["selected"] = item.Tag if item is not None else None
        txt_error.Text = u""
        update_preview()

    def on_add(sender, args):
        txt_error.Text = u""
        choice = bd.choose(
            u"Your guards are saved to My Guards and kept for next time.",
            TITLE,
            [(u"Family file (.rfa)",
              u"Browse to one or more family files. Every type in them is added."),
             (u"Type in this project",
              u"Pick family types already loaded in this project.")],
            heading=u"Where is the guard?")
        if choice is None:
            return

        added, failed = [], []
        if choice == 0:
            paths = forms.pick_file(file_ext="rfa", multi_file=True,
                                    title="Pick guard families")
            if not paths:
                return
            if not isinstance(paths, (list, tuple)):
                paths = [paths]
            for path in paths:
                try:
                    added.extend(read_rfa_guards(path))
                except Exception as ex:
                    failed.append(u"{} ({})".format(os.path.basename(path), ex))
        else:
            symbols = pick_project_types(window)
            if not symbols:
                return
            added = project_type_guards(symbols)

        index = dict((guard_key(g), i) for i, g in enumerate(my_guards))
        for entry in added:
            key = guard_key(entry)
            if key in index:
                my_guards[index[key]] = entry        # re-added: fresh outline
            else:
                index[key] = len(my_guards)
                my_guards.append(entry)

        if added and not write_my_guards(my_guards):
            failed.append(u"My Guards could not be saved to {}".format(MY_GUARDS_FILE))

        txt_search.Text = u""
        apply_filter()
        if added:
            select_key(u"m|" + guard_key(sorted(added, key=entry_label)[0]))
        if failed:
            txt_error.Text = u"Could not add: " + u"; ".join(failed)

    def on_remove(sender, args):
        payload = current_payload()
        if payload is None or payload[0] != "mine":
            return
        key = guard_key(payload[1])
        my_guards[:] = [g for g in my_guards if guard_key(g) != key]
        if not write_my_guards(my_guards):
            txt_error.Text = u"My Guards could not be saved to {}".format(MY_GUARDS_FILE)
        state["selected"] = None
        apply_filter()
        select_first()

    def on_run(sender, args):
        payload = current_payload()
        if payload is None:
            txt_error.Text = u"Pick a guard before running."
            return
        kind, entry = payload
        if kind == "mine" and not is_in_project(entry):
            if source_of(entry) == "project":
                txt_error.Text = (u"{} is not loaded in this project."
                                  .format(entry_label(entry)))
                return
            if entry.get("missing"):
                txt_error.Text = u"The family file of {} is missing.".format(
                    entry_label(entry))
                return
        state["result"] = {"entry": entry}
        window.Close()

    def on_cancel(sender, args):
        state["result"] = None
        window.Close()

    def on_closed(sender, args):
        if state["frame"] is not None:
            state["frame"].Continue = False

    bd_ui.watch_search(txt_search, txt_hint, apply_filter)
    lst_types.SelectionChanged += SelectionChangedEventHandler(on_selection)
    btn_add.Click += RoutedEventHandler(on_add)
    btn_remove.Click += RoutedEventHandler(on_remove)
    btn_run.Click += RoutedEventHandler(on_run)
    btn_cancel.Click += RoutedEventHandler(on_cancel)
    window.Closed += EventHandler(on_closed)

    apply_filter()
    select_first()
    update_preview()

    window.Show()
    frame = DispatcherFrame()
    state["frame"] = frame
    Dispatcher.PushFrame(frame)

    return state["result"]


# ─── Main ─────────────────────────────────────────────────────────────────────

# The active view decides the target level, so it is checked before anything
# else - no point picking columns in a view that cannot host the guards.
view_info, refusal = validate_active_view()
if view_info is None:
    notify(TITLE, refusal)
    sys.exit()

active_view, target_level = view_info

from_link = ask_source()
if from_link is None:
    sys.exit()

catalog, library_status = load_catalog()
my_guards = refresh_my_guards(read_my_guards())

settings = show_ui(from_link, active_view, target_level, catalog,
                   library_status, my_guards)
if settings is None:
    sys.exit()

# Decide where the guard type comes from before any column is picked, so
# every question is asked up front. Nothing is loaded yet.
entry = settings["entry"]
if source_of(entry) == "project":
    guard_plan = plan_project_type(entry)
else:
    guard_plan = plan_guard(entry)
if guard_plan is None:
    sys.exit()
guard_label = entry_label(entry)

angle_tol = DEFAULT_ANGLE_TOL_DEG
target_z = target_level.Elevation

# Pick the columns after the window is gone so the pick prompt is visible.
try:
    columns = pick_linked_columns() if from_link else pick_host_columns()
except Exception:
    columns = []

if not columns:
    notify(TITLE, "No columns picked. Script cancelled.")
    sys.exit()

# ─── Detection ────────────────────────────────────────────────────────────────

records = []
skipped_columns = []

detect_stopped = [False]
with progress_for(len(columns),
                  "Finding column corners ({value} of {max_value})") as pb:
    for col_i, (element, transform, label) in enumerate(columns):
        if pb.cancelled:
            detect_stopped[0] = True
            break
        pb.update_progress(col_i + 1, len(columns))
        try:
            solid = largest_solid(element, transform)
        except Exception as ex:
            skipped_columns.append((label, "geometry failed: {}".format(ex)))
            continue

        if solid is None:
            skipped_columns.append((label, "no solid geometry"))
            continue

        segments, method = footprint_segments(solid)
        if not segments:
            skipped_columns.append((label, "no usable footprint (round column, or cut base)"))
            continue

        corners = find_corners(segments, angle_tol)
        if not corners:
            skipped_columns.append((label, "no convex 90-degree corners ({})".format(method)))
            continue

        ex, ey = column_local_frame(element, transform)
        number_corners(corners, ex, ey)

        for corner in corners:
            records.append({"label": label,
                            "method": method,
                            "index": corner["index"],
                            "local_deg": corner["local_deg"],
                            "interior": corner["interior"],
                            "corner": corner,
                            "level": target_level,
                            "bisector": corner["bisector"],
                            "instance": None,
                            "status": "pending",
                            "note": ""})

if detect_stopped[0]:
    notify(TITLE, "Stopped by you - nothing was placed.")
    sys.exit()

if not records:
    reasons = "\n".join(["{} - {}".format(label, reason)
                         for label, reason in skipped_columns])
    notify(TITLE, "No placeable corners found.\n\n{}".format(reasons))
    sys.exit()

placeable = records

by_column = {}
for record in placeable:
    by_column.setdefault(record["label"], []).append(record)

# ─── Transactions ─────────────────────────────────────────────────────────────
#
# One transaction group, so loading a built-in family and placing the guards
# undo as a single step - and a failed run takes the loaded family back out.

group = TransactionGroup(doc, "Place Corner Guards")
group.Start()
handled, fatal = {}, []
place_stopped = [0]
commit_status = None
direction_method = "default"

try:
    # Get the guard type into the project.
    if guard_plan["action"] == "load":
        symbol = load_guard(entry)
        profile = probe_profile(symbol) or entry.get("profile")
    else:
        symbol = guard_plan["symbol"]
        profile = guard_plan["profile"] or entry.get("profile")

    home_bisector, inner_corner, direction_method = orientation_from(profile)

    # The guard's inner corner must land on the column corner, in plan, on the
    # elevation of the ACTIVE VIEW's level - deliberately ignoring the
    # column's own base, which may sit on a different level entirely. When the
    # family's insertion point is not its inner corner, the insertion point
    # is shifted by the turned offset so the inner corner still lands there.
    for record in records:
        angle = signed_angle_deg(home_bisector, record["bisector"])
        shift = rotate_xy(inner_corner, angle)
        corner_pt = record["corner"]["point"]
        record["angle"] = angle
        record["point"] = XYZ(corner_pt.X - shift.X, corner_pt.Y - shift.Y, target_z)

    t = Transaction(doc, "Place Corner Guards")
    t.Start()
    make_silent(t, handled, fatal)
    try:
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        # Pass 1 - place at rotation 0, isolated per column so one bad column
        # cannot take the rest of the run down with it.
        labels = list(by_column)
        with progress_for(len(labels),
                          "Placing corner guards ({value} of {max_value})") as pb:
            for lab_i, label in enumerate(labels):
                if pb.cancelled:
                    # Columns not reached are left out; the ones already placed
                    # still get snapped and rotated below.
                    for rest in labels[lab_i:]:
                        for record in by_column[rest]:
                            record["status"] = "stopped"
                    place_stopped[0] = len(labels) - lab_i
                    break
                pb.update_progress(lab_i + 1, len(labels))
                sub = SubTransaction(doc)
                sub.Start()
                try:
                    for record in by_column[label]:
                        instance = place_instance(symbol, record["point"],
                                                  record["level"])
                        if instance is None:
                            record["status"] = "failed"
                            record["note"] = "NewFamilyInstance returned null"
                            continue
                        record["instance"] = instance
                        record["status"] = "placed"
                    sub.Commit()
                except Exception as ex:
                    sub.RollBack()
                    for record in by_column[label]:
                        record["instance"] = None
                        record["status"] = "failed"
                        record["note"] = "placement: {}".format(ex)

        # One regeneration for the whole run, not one per element.
        doc.Regenerate()

        # Pass 2 - snap onto the exact insertion point. The level overload does
        # not always honour the supplied Z, so this is what actually pins the
        # guard to the active view's elevation.
        for record in placeable:
            if record["instance"] is None:
                continue
            try:
                snap_to_point(record["instance"], record["point"])
            except Exception as ex:
                record["note"] = "snap: {}".format(ex)

        doc.Regenerate()

        # Pass 3 - rotate about the insertion point.
        for record in placeable:
            if record["instance"] is None:
                continue
            try:
                rotate_instance(record["instance"].Id, record["point"],
                                record["angle"])
                record["status"] = "rotated"
            except Exception as ex:
                record["status"] = "failed"
                record["note"] = "rotation: {}".format(ex)

        doc.Regenerate()
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        raise

    commit_status = t.Commit()
    if commit_status == TransactionStatus.Committed:
        group.Assimilate()
    else:
        # Revit refused the run as a whole: nothing was placed, and a family
        # loaded for this run is taken back out too.
        group.RollBack()
        for record in records:
            record["instance"] = None
            record["status"] = "failed"
            record["note"] = fatal[0] if fatal else "rejected by Revit"

except Exception as ex:
    if group.GetStatus() == TransactionStatus.Started:
        group.RollBack()
    notify(TITLE, "Run failed and was rolled back:\n\n{}".format(ex))
    raise

# ─── Summary ──────────────────────────────────────────────────────────────────

placed = len([r for r in records if r["instance"] is not None])
bad = len([r for r in records if r["status"] == "failed"])

lines = ["{} guards placed on {} columns.".format(placed, len(by_column)),
         "Level: {} (from view {}).".format(element_name(target_level),
                                            element_name(active_view)),
         u"Guard: {} ({}).".format(guard_label, guard_plan["note"]),
         METHOD_TEXT.get(direction_method, u"")]
if skipped_columns:
    lines.append("{} columns skipped entirely.".format(len(skipped_columns)))
if bad:
    lines.append("{} guards failed.".format(bad))
if commit_status != TransactionStatus.Committed:
    lines.append("")
    lines.append("Revit rejected the run, so nothing was placed:")
    for msg in (fatal[:MAX_REPORT_ITEMS] or ["(no reason given)"]):
        lines.append("  - {}".format(msg))
if place_stopped[0]:
    lines.append("Stopped by you - {} column(s) were not processed.".format(
        place_stopped[0]))
answered = handled_lines(handled)
if answered:
    lines.append("")
    lines.extend(answered)

notify(TITLE, "\n".join(lines))
