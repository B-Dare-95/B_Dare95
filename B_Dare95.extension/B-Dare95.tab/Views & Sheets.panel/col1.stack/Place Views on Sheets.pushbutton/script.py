# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Places views on new or existing sheets, arranged inside the title block's drawing area.
The drawing area is read from the title block family's own lines (nested families such as
graphic scales and stamps are ignored), and views that are already on an existing sheet are
kept clear of. Views are spread evenly over the free space; drag any view to pin it where you
want and the rest arrange around it. Each view gets an editable detail number.
Work in sets: fill a board of sheets, save it as a set, build the next one, then place every
set at once.
__________________________________________________
How-to:

-> Click on the button (the window stays open while you keep working in Revit)
-> Double-click a view in the list to open it
-> Click "+ New sheet" (pick the title block, number and name), or pick an existing sheet
   and click "Add existing sheet"
-> Drag views from the list onto the sheet or onto a sheet tab
   (or select them and click "Add selected to sheet")
-> Pick how to arrange them: From center, Left to right or Right to left
-> Drag a view to pin it; arrow keys nudge the selected view 5 mm (Shift for 1 mm)
-> Type the detail number in the small box on each view
-> A view that doesn't fit stays where you dropped it, in red (hover it to see why), and is
   listed under the sheet: drag it to a free spot, move it to another sheet or remove it
-> Saving a sheet with red views asks first; they are placed where they sit
-> Click "Save Sheet", build the next set, then click "Place all Sheets"
__________________________________________________
Author: Mohamed Bedair"""

__author__ = "Mohamed Bedair"
__persistentengine__ = True

import math
import os
import re
import time

_T_START = time.time()

import clr
clr.AddReference("System")
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")

from System import String, TimeSpan, EventHandler
from System.Windows.Threading import DispatcherTimer
from System.Windows.Interop import WindowInteropHelper
from System.Windows import (Thickness, Visibility, HorizontalAlignment, VerticalAlignment,
                            DragDrop, DragDropEffects, DataObject, FontWeights, TextWrapping,
                            TextTrimming, Point, LogicalTreeHelper, CornerRadius)
from System.Windows.Controls import (Control, Canvas, Grid, DockPanel, Dock, StackPanel, TextBlock, TextBox,
                                     Button, ComboBox, ComboBoxItem, ListBoxItem, Border,
                                     Orientation)
from System.Windows.Input import Key, Keyboard, ModifierKeys, Cursors, Mouse, MouseButtonState
from System.Windows.Media import (SolidColorBrush, Color, DoubleCollection, StreamGeometry,
                                  ScaleTransform, VisualTreeHelper, Visual, FontFamily, Geometry)
from System.Windows.Shapes import Rectangle, Path

from Autodesk.Revit.DB import (BuiltInCategory, BuiltInParameter, CurveElement, Curve,
                               FamilyInstance, FamilySymbol, FilteredElementCollector,
                               GeometryInstance, Line, Options, PolyLine, ScheduleSheetInstance,
                               Transform, View, ViewSheet, ViewSchedule, Viewport, XYZ)

from Autodesk.Revit.DB.Events import DocumentChangedEventArgs, DocumentClosingEventArgs
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent

from pyrevit import script
from pyrevit.coreutils import envvars
from bd_combo_search import enable_combo_search
import bd_core as bd

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document

TITLE = "Place Views on Sheets"
MM = 304.8
EPS = 0.01
STEP = 5.0                    # drag / nudge grid, mm
MIN_RECT = 20.0               # free rectangles thinner than this are ignored, mm
BOX_PAD = 0.02 * 304.8        # a viewport box is View.Outline plus 0.02 ft (6.1 mm)
IDLE_BEFORE_READ = 1.0        # seconds without mouse / keyboard before reading a size
READ_TICK_MS = 250
DIAGONAL_STEP_MM = 2.0
MAX_GRID_CELLS = 1500000
MAX_DRAWN_SEGMENTS = 20000
FORBIDDEN = u'\\:{}[]|;<>?`~'
DRAG_FORMAT = "BDarePlaceViewIds"

MODES = ("center", "ltr", "rtl")

ENV_WINDOW = "BDARE_PLACEVIEWS_WINDOW"
ENV_HANDLER = "BDARE_PLACEVIEWS_HANDLER"
ENV_EVENT = "BDARE_PLACEVIEWS_EVENT"


# =============================================================================
# REVIT API QUEUE (the window is modeless: every Revit call runs from here)
# =============================================================================
class ApiQueue(IExternalEventHandler):
    """Jobs are (job, done, fail): job(uiapp) runs in Revit's API context,
    then done(result) on the same thread, so it can update the window."""

    def __init__(self):
        self.jobs = []

    def Execute(self, uiapp):
        while self.jobs:
            job, done, fail = self.jobs.pop(0)
            try:
                result = job(uiapp)
            except Exception as ex:
                import traceback
                TLOG.write(u"  job failed: {0}\n{1}".format(ex, traceback.format_exc()))
                if fail is not None:
                    try:
                        fail(ex)
                    except Exception:
                        pass
                continue
            if done is not None:
                try:
                    done(result)
                except Exception as ex:
                    import traceback
                    TLOG.write(u"  window update failed: {0}\n{1}".format(ex, traceback.format_exc()))

    def GetName(self):
        return "B_Dare95 Place Views on Sheets"

TYPE_LABELS = {
    "FloorPlan": u"Floor Plan", "CeilingPlan": u"Ceiling Plan",
    "EngineeringPlan": u"Structural Plan", "AreaPlan": u"Area Plan",
    "Section": u"Section", "Elevation": u"Elevation", "Detail": u"Detail",
    "DraftingView": u"Drafting", "Legend": u"Legend", "ThreeD": u"3D",
    "Rendering": u"Rendering", "Walkthrough": u"Walkthrough",
}

GLYPH_PIN = u"\uE718"
GLYPH_PINNED = u"\uE840"
GLYPH_CLOSE = u"\uE711"
GLYPH_WARN = u"\uE7BA"
UNFIT_MSG = u"Views in red don't fit. Hover one to see why, then move it or remove it."

MODS_NONE = getattr(ModifierKeys, "None")
DROP_NONE = getattr(DragDropEffects, "None")


# =============================================================================
# TIMING LOG (temporary: finds what makes the first open slow)
# %LOCALAPPDATA%\B_Dare95\logs\place_views_timing.log
# =============================================================================
class TimingLog(object):

    def __init__(self):
        folder = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                              "B_Dare95", "logs")
        self.path = os.path.join(folder, "place_views_timing.log")
        try:
            if not os.path.isdir(folder):
                os.makedirs(folder)
        except Exception:
            pass
        self.acc = {}       # label -> [seconds, count]
        self.slow = []      # slowest outline reads: (seconds, name, kind)

    def write(self, text):
        try:
            with open(self.path, "a") as fh:
                fh.write((text + u"\n").encode("utf-8"))
        except Exception:
            pass

    def step(self, label, start, extra=u""):
        dt = time.time() - start
        self.write(u"  {0:>8.3f} s  {1}{2}".format(dt, label, (u"   [" + extra + u"]") if extra else u""))
        return dt

    def add(self, label, dt):
        a = self.acc.setdefault(label, [0.0, 0])
        a[0] += dt
        a[1] += 1

    def flush_acc(self, title):
        for label in sorted(self.acc):
            sec, n = self.acc[label]
            self.write(u"      {0:>8.3f} s  {1} ({2} calls, {3:.1f} ms each)".format(
                sec, label, n, 1000.0 * sec / max(n, 1)))
        self.acc = {}

    def note_slow(self, dt, name, kind):
        self.slow.append((dt, name, kind))
        if len(self.slow) > 40:
            self.slow.sort(reverse=True)
            del self.slow[10:]

    def flush_slow(self):
        self.slow.sort(reverse=True)
        if self.slow:
            self.write(u"      slowest outline reads:")
        for dt, name, kind in self.slow[:10]:
            self.write(u"        {0:>8.3f} s  {1}  ({2})".format(dt, name, kind))
        self.slow = []


TLOG = TimingLog()


def dashes(a, b):
    dc = DoubleCollection()
    dc.Add(float(a))
    dc.Add(float(b))
    return dc


# =============================================================================
# TITLE BLOCK DRAWING AREA
# (logic from Mohamed's "find Drawing Area" tool: only the title block family's
#  own lines count; nested families, text and images are ignored)
# =============================================================================
def to_mm(pt):
    return (pt.X * MM, pt.Y * MM)


class Obstacles(object):
    """Everything the title block draws, in sheet millimetres."""

    def __init__(self):
        self.boxes = []      # (x1, x2, y1, y2); a line is a box with no thickness
        self.segs = []       # raw segments, for drawing the preview

    def add_segment(self, a, b):
        ax, ay = a
        bx, by = b
        dx, dy = bx - ax, by - ay
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            return
        self.segs.append((ax, ay, bx, by))
        if abs(dy) <= 0.01:
            y = (ay + by) / 2.0
            self.boxes.append((min(ax, bx), max(ax, bx), y, y))
            return
        if abs(dx) <= 0.01:
            x = (ax + bx) / 2.0
            self.boxes.append((x, x, min(ay, by), max(ay, by)))
            return
        pieces = max(1, int(math.ceil(math.hypot(dx, dy) / DIAGONAL_STEP_MM)))
        for i in range(pieces):
            t0 = float(i) / pieces
            t1 = float(i + 1) / pieces
            x0, y0 = ax + dx * t0, ay + dy * t0
            x1, y1 = ax + dx * t1, ay + dy * t1
            self.boxes.append((min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)))

    def add_chain(self, points):
        for i in range(len(points) - 1):
            self.add_segment(points[i], points[i + 1])


def curve_points(curve):
    if isinstance(curve, Line):
        return [curve.GetEndPoint(0), curve.GetEndPoint(1)]
    return list(curve.Tessellate())


_FAMILY_LINES = {}


def family_lines(family):
    """The family's own lines in family coordinates, read once per family:
    [(points, visibility parameter name or None, visible by default)].
    None when the family can't be opened."""
    fid = bd.eid_int(family.Id)
    if fid in _FAMILY_LINES:
        return _FAMILY_LINES[fid]
    items = None
    t0 = time.time()
    if family.IsEditable:
        fam_doc = doc.EditFamily(family)
        TLOG.step(u"title block: EditFamily (open in memory)", t0, family.Name)
        t0 = time.time()
        items = []
        try:
            fm = fam_doc.FamilyManager
            for el in FilteredElementCollector(fam_doc).WhereElementIsNotElementType():
                if not isinstance(el, CurveElement):
                    continue
                try:
                    if getattr(el, "IsReferenceLine", False):
                        continue
                    curve = el.GeometryCurve
                    if curve is None or not curve.IsBound:
                        continue
                    pname, default = None, True
                    p = el.get_Parameter(BuiltInParameter.IS_VISIBLE_PARAM)
                    if p is not None:
                        default = p.AsInteger() == 1
                        fp = fm.GetAssociatedFamilyParameter(p)
                        if fp is not None:
                            pname = fp.Definition.Name
                    items.append((curve_points(curve), pname, default))
                except Exception:
                    pass
        finally:
            fam_doc.Close(False)
        TLOG.step(u"title block: read lines + close family", t0,
                  u"{0} lines".format(len(items)))
    _FAMILY_LINES[fid] = items
    return items


def obstacles_from_family(items, tf, lookup):
    obs = Obstacles()
    for pts, pname, default in items:
        visible = default
        if pname:
            prm = lookup(pname)
            if prm is not None and prm.HasValue:
                visible = prm.AsInteger() == 1
        if visible:
            obs.add_chain([to_mm(tf.OfPoint(p)) for p in pts])
    return obs


def collect_own_lines(geometry, tf, obs, depth=0, instance_mode=False, base=None):
    """Title block lines from sheet geometry; anything nested deeper is skipped."""
    if geometry is None:
        return
    for g in geometry:
        if isinstance(g, GeometryInstance):
            if depth > 0:
                continue
            if instance_mode:
                collect_own_lines(g.GetInstanceGeometry(), base or Transform.Identity, obs, 1, True, base)
            else:
                collect_own_lines(g.GetSymbolGeometry(), tf.Multiply(g.Transform), obs, 1, False, base)
        elif isinstance(g, Curve):
            if g.IsBound:
                obs.add_chain([to_mm(p) for p in curve_points(g.CreateTransformed(tf))])
        elif isinstance(g, PolyLine):
            obs.add_chain([to_mm(p) for p in g.GetTransformed(tf).GetCoordinates()])


def obstacles_from_sheet(title_block, sheet, base=None):
    """Fallback when the family can't be opened. base moves the result back
    into family coordinates (used for title block types)."""
    start = base or Transform.Identity
    for mode in (False, True):
        options = Options()
        options.View = sheet
        obs = Obstacles()
        collect_own_lines(title_block.get_Geometry(options), start, obs, 0, mode, base)
        if obs.boxes:
            return obs
    return None


def snapped_axes(boxes):
    for digits in (1, 0):
        xs = sorted(set([round(b[0], digits) for b in boxes] + [round(b[1], digits) for b in boxes]))
        ys = sorted(set([round(b[2], digits) for b in boxes] + [round(b[3], digits) for b in boxes]))
        if len(xs) * len(ys) <= MAX_GRID_CELLS or digits == 0:
            return xs, ys, digits


def largest_empty_rectangle(boxes):
    """Largest axis-aligned rectangle whose inside touches no line."""
    xs, ys, digits = snapped_axes(boxes)
    if len(xs) < 2 or len(ys) < 2:
        return None
    x_index = dict((v, i) for i, v in enumerate(xs))
    y_index = dict((v, i) for i, v in enumerate(ys))
    cols = 2 * len(xs) - 1
    rows = 2 * len(ys) - 1
    blocked = [bytearray(cols) for _ in range(rows)]
    for x1, x2, y1, y2 in boxes:
        c1 = 2 * x_index[round(x1, digits)]
        c2 = 2 * x_index[round(x2, digits)]
        r1 = 2 * y_index[round(y1, digits)]
        r2 = 2 * y_index[round(y2, digits)]
        fill = bytearray([1]) * (c2 - c1 + 1)
        for r in range(r1, r2 + 1):
            blocked[r][c1:c2 + 1] = fill
    widths = [0.0] * cols
    for c in range(1, cols, 2):
        widths[c] = xs[(c + 1) // 2] - xs[(c - 1) // 2]
    prefix = [0.0] * (cols + 1)
    for c in range(cols):
        prefix[c + 1] = prefix[c] + widths[c]
    heights = [0.0] * cols
    best = [0.0, None]
    for r in range(1, rows, 2):
        row_height = ys[(r + 1) // 2] - ys[(r - 1) // 2]
        current = blocked[r]
        below = blocked[r - 1]
        for c in range(cols):
            if current[c]:
                heights[c] = 0.0
            elif below[c]:
                heights[c] = row_height
            else:
                heights[c] += row_height
        top = ys[(r + 1) // 2]
        stack = []
        for i in range(cols + 1):
            h = heights[i] if i < cols else -1.0
            while stack and heights[stack[-1]] >= h:
                tallest = stack.pop()
                left = stack[-1] + 1 if stack else 0
                area = heights[tallest] * (prefix[i] - prefix[left])
                if area > best[0]:
                    best[0] = area
                    best[1] = (xs[0] + prefix[left], xs[0] + prefix[i],
                               top - heights[tallest], top)
            stack.append(i)
    return best[1]


class SheetGeo(object):
    """A title block on a sheet, in the window's coordinates: millimetres from
    the sheet's top-left corner, y pointing down."""

    def __init__(self, obs):
        xs = [b[0] for b in obs.boxes] + [b[1] for b in obs.boxes]
        ys = [b[2] for b in obs.boxes] + [b[3] for b in obs.boxes]
        self.sx1, self.sx2 = min(xs), max(xs)
        self.sy1, self.sy2 = min(ys), max(ys)
        self.w = self.sx2 - self.sx1
        self.h = self.sy2 - self.sy1
        t0 = time.time()
        xs_, ys_, d_ = snapped_axes(obs.boxes)
        clear = largest_empty_rectangle(obs.boxes)
        TLOG.step(u"title block: largest empty rectangle", t0,
                  u"{0} boxes, grid {1} x {2} = {3:,} cells, rounding {4} dp".format(
                      len(obs.boxes), len(xs_), len(ys_), len(xs_) * len(ys_), d_))
        if clear is None:
            raise ValueError("no clear area")
        x1, x2, y1, y2 = clear
        self.da = (x1 - self.sx1, self.sy2 - y2, x2 - x1, y2 - y1)
        self.segs = [(a - self.sx1, self.sy2 - b, c - self.sx1, self.sy2 - d)
                     for a, b, c, d in obs.segs[:MAX_DRAWN_SEGMENTS]]
        self._geometry = None

    def ui_rect(self, x1, y1, x2, y2):
        """Sheet millimetres (y up) -> window rectangle (x, y, w, h)."""
        return (min(x1, x2) - self.sx1, self.sy2 - max(y1, y2), abs(x2 - x1), abs(y2 - y1))

    def to_sheet(self, ux, uy):
        """Window point -> sheet point in feet."""
        return XYZ((self.sx1 + ux) / MM, (self.sy2 - uy) / MM, 0.0)

    def geometry(self):
        if self._geometry is None:
            sg = StreamGeometry()
            ctx = sg.Open()
            for a, b, c, d in self.segs:
                ctx.BeginFigure(Point(a, b), False, False)
                ctx.LineTo(Point(c, d), True, False)
            ctx.Close()
            sg.Freeze()
            self._geometry = sg
        return self._geometry


_TYPE_GEO = {}
_SHEET_GEO = {}


def type_geo(symbol):
    """Drawing area of a title block type, as ViewSheet.Create places it."""
    sid = bd.eid_int(symbol.Id)
    if sid in _TYPE_GEO:
        return _TYPE_GEO[sid]
    geo = None
    try:
        TLOG.write(u"-- title block type: {0} : {1}".format(symbol.Family.Name, bd.element_name(symbol)))
        items = family_lines(symbol.Family)
        obs = None
        if items:
            t0 = time.time()
            obs = obstacles_from_family(items, Transform.Identity, symbol.LookupParameter)
            TLOG.step(u"title block: build obstacles", t0, u"{0} segments".format(len(obs.segs)))
        if obs is None or not obs.boxes:
            for tb in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks) \
                    .WhereElementIsNotElementType():
                if isinstance(tb, FamilyInstance) and bd.eid_int(tb.Symbol.Id) == sid:
                    sheet = doc.GetElement(tb.OwnerViewId)
                    if isinstance(sheet, ViewSheet):
                        obs = obstacles_from_sheet(tb, sheet, tb.GetTransform().Inverse)
                        break
        if obs is not None and obs.boxes:
            t0 = time.time()
            geo = SheetGeo(obs)
            TLOG.step(u"title block: drawing area total (SheetGeo)", t0)
    except Exception as ex:
        TLOG.write(u"  title block failed: {0}".format(ex))
        geo = None
    _TYPE_GEO[sid] = geo
    return geo


def sheet_title_block(sheet):
    best, area = None, -1.0
    for tb in FilteredElementCollector(doc, sheet.Id).OfCategory(BuiltInCategory.OST_TitleBlocks) \
            .WhereElementIsNotElementType():
        if not isinstance(tb, FamilyInstance):
            continue
        bb = tb.get_BoundingBox(sheet)
        a = (bb.Max.X - bb.Min.X) * (bb.Max.Y - bb.Min.Y) if bb else 0.0
        if a > area:
            best, area = tb, a
    return best


def sheet_geo(sheet):
    """Drawing area of the title block on an existing sheet."""
    key = bd.eid_int(sheet.Id)
    if key in _SHEET_GEO:
        return _SHEET_GEO[key]
    geo = None
    tb = sheet_title_block(sheet)
    if tb is not None:
        TLOG.write(u"-- existing sheet {0}: {1} : {2}".format(sheet.SheetNumber, tb.Symbol.Family.Name,
                                                              bd.element_name(tb.Symbol)))
        try:
            items = family_lines(tb.Symbol.Family)
            obs = None
            if items:
                def lookup(name):
                    p = tb.LookupParameter(name)
                    return p if p is not None else tb.Symbol.LookupParameter(name)
                obs = obstacles_from_family(items, tb.GetTransform(), lookup)
            if obs is None or not obs.boxes:
                obs = obstacles_from_sheet(tb, sheet)
            if obs is not None and obs.boxes:
                t0 = time.time()
                geo = SheetGeo(obs)
                TLOG.step(u"title block: drawing area total (SheetGeo)", t0)
        except Exception as ex:
            TLOG.write(u"  title block failed: {0}".format(ex))
            geo = None
    _SHEET_GEO[key] = (geo, tb)
    return geo, tb


# =============================================================================
# MODEL
# =============================================================================
class Occ(object):
    """Something already on an existing sheet (viewport or schedule)."""

    def __init__(self, x, y, w, h, det, name):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.det = det
        self.name = name


class ViewInfo(object):
    """A view in the list.

    The real size on paper (the viewport box, including grid bubbles, level
    heads and other annotations that stick out of the crop) only comes from
    View.Outline, which makes Revit process the whole view: up to a second or
    two per view. So it is read only when the view is dropped on a sheet.
    The crop box size is shown in the list meanwhile, as a rough guide."""

    def __init__(self, view):
        self.vid = bd.eid_int(view.Id)
        self.name = view.Name
        vt = str(view.ViewType)
        self.vtype = TYPE_LABELS.get(vt, vt)
        self.is_legend = vt == "Legend"
        try:
            self.perspective = bool(view.IsPerspective) if vt == "ThreeD" else False
        except Exception:
            self.perspective = False
        try:
            scale = int(view.Scale)
        except Exception:
            scale = 0
        self.scale = u"" if self.perspective or not scale else u"1:{0}".format(scale)
        self.w = self.h = None
        self.crop = None
        t0 = time.time()
        if scale > 0 and not self.perspective:
            self.crop = crop_size(view, scale)
        TLOG.add(u"crop box size", time.time() - t0)

    @property
    def known(self):
        return self.w is not None

    def ensure_size(self):
        """Read the real size on paper (once per view)."""
        if self.w is not None:
            return
        w = h = 0.0
        t0 = time.time()
        try:
            o = doc.GetElement(bd.to_eid(self.vid)).Outline
            w = (o.Max.U - o.Min.U) * MM
            h = (o.Max.V - o.Min.V) * MM
        except Exception:
            pass
        TLOG.step(u"View.Outline", t0, self.name)
        self.w = (w + BOX_PAD) if w > 1.0 else 50.0
        self.h = (h + BOX_PAD) if h > 1.0 else 50.0


def crop_size(view, scale):
    """Paper size (mm) of a cropped view from its crop box, or None."""
    try:
        if not view.CropBoxActive:
            return None
        bb = view.CropBox
        w = (bb.Max.X - bb.Min.X) * MM / scale
        h = (bb.Max.Y - bb.Min.Y) * MM / scale
        if w <= 1.0 or h <= 1.0:
            return None
        p = view.get_Parameter(BuiltInParameter.VIEWER_ANNOTATION_CROP_ACTIVE)
        if p is not None and p.AsInteger() == 1:
            m = view.GetCropRegionShapeManager()
            # annotation crop offsets are paper distances
            w += (m.LeftAnnotationCropOffset + m.RightAnnotationCropOffset) * MM
            h += (m.TopAnnotationCropOffset + m.BottomAnnotationCropOffset) * MM
        return w, h
    except Exception:
        return None


class Entry(object):
    """A view dropped on a sheet."""

    def __init__(self, info, det):
        self.info = info
        self.det = det
        self.pin = False
        self.pin_seq = 0            # when it was pinned: a later pin is the one that turns red
        self.fit = False
        self.x = self.y = 0.0
        self.has_xy = False         # False until it is dropped at a point or arranged
        info.ensure_size()
        self.w, self.h = info.w, info.h


_PIN_SEQ = [0]


def pin_here(e):
    """Pin a view where it is, as the most recent pin."""
    _PIN_SEQ[0] += 1
    e.pin = True
    e.pin_seq = _PIN_SEQ[0]


class Card(object):
    """A sheet on the board."""

    def __init__(self):
        self.existing = False
        self.sheet_id = None
        self.num = u""
        self.name = u""
        self.tb_id = None
        self.tb_name = u""
        self.geo = None
        self.occ = []
        self.views = []
        self.mode = "center"


class Rect(object):
    __slots__ = ("x", "y", "w", "h")

    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h


# =============================================================================
# ARRANGING
# =============================================================================
def overlaps(a, b, gap):
    return (a.x < b.x + b.w + gap - EPS and a.x + a.w + gap > b.x + EPS and
            a.y < b.y + b.h + gap - EPS and a.y + a.h + gap > b.y + EPS)


def inside(da, r):
    ax, ay, aw, ah = da
    return (r.x >= ax - EPS and r.y >= ay - EPS and
            r.x + r.w <= ax + aw + EPS and r.y + r.h <= ay + ah + EPS)


def empty_rects(da, boxes, gap):
    """Free rectangles in the drawing area, largest first. Every pair of x
    edges is tried, with the tallest free strips between the boxes in it."""
    ax, ay, aw, ah = da

    def cx(v):
        return min(max(v, ax), ax + aw)

    def cy(v):
        return min(max(v, ay), ay + ah)

    xs = sorted(set([ax, ax + aw] + [cx(b.x - gap) for b in boxes] + [cx(b.x + b.w + gap) for b in boxes]))
    out = []
    for i in range(len(xs)):
        for j in range(i + 1, len(xs)):
            x1, x2 = xs[i], xs[j]
            if x2 - x1 < MIN_RECT:
                continue
            spans = sorted((cy(b.y - gap), cy(b.y + b.h + gap)) for b in boxes
                           if x1 < b.x + b.w + gap - EPS and x2 > b.x - gap + EPS)
            y = ay
            for lo, hi in spans + [(ay + ah, ay + ah)]:
                if lo - y >= MIN_RECT:
                    out.append(Rect(x1, y, x2 - x1, lo - y))
                y = max(y, hi)
    out.sort(key=lambda r: -r.w * r.h)
    return out[:40]


def spread(sizes, start, length, mode, gap):
    """Positions that share the spare length out evenly.
    center: equal space at both ends and between; ltr: from the start;
    rtl: from the end."""
    n = len(sizes)
    spare = length - sum(sizes)
    if mode == "center":
        if n == 1:
            s, edge = 0.0, spare / 2.0
        else:
            s = spare / (n + 1.0)
            edge = s
            if s < gap:
                s, edge = spare / (n - 1.0), 0.0
    else:
        s = spare / float(n) if n > 1 else 0.0
        if n > 1 and s < gap:
            s = spare / (n - 1.0)
        edge = 0.0
    pos = []
    if mode == "rtl":
        p = start + length
        for z in sizes:
            pos.append(p - z)
            p -= z + s
    else:
        p = start + edge
        for z in sizes:
            pos.append(p)
            p += z + s
    return pos


def pack(items, r, mode, by_col, gap):
    """Columns (or rows) of views spread over the free rectangle r.
    Returns [(entry, x, y)] for the views that fit."""
    if by_col:
        a_of, b_of, ra, rb = (lambda e: e.w), (lambda e: e.h), r.w, r.h
    else:
        a_of, b_of, ra, rb = (lambda e: e.h), (lambda e: e.w), r.h, r.w
    lines = []
    for e in sorted(items, key=lambda e: -a_of(e)):
        if e.w > r.w + EPS or e.h > r.h + EPS:
            continue
        target = None
        for ln in lines:
            if ln["b"] + gap + b_of(e) <= rb + EPS:
                target = ln
                break
        if target:
            target["it"].append(e)
            target["b"] += gap + b_of(e)
            target["a"] = max(target["a"], a_of(e))
        else:
            lines.append({"it": [e], "a": a_of(e), "b": b_of(e)})
    keep, total = [], 0.0
    for ln in lines:
        t = total + (gap if keep else 0.0) + ln["a"]
        if t > ra + EPS:
            break
        keep.append(ln)
        total = t
    if not keep:
        return []
    out = []
    line_pos = spread([ln["a"] for ln in keep], r.x if by_col else r.y, ra,
                      mode if by_col else "center", gap)
    for i, ln in enumerate(keep):
        item_pos = spread([b_of(e) for e in ln["it"]], r.y if by_col else r.x, rb,
                          "center" if by_col else mode, gap)
        for j, e in enumerate(ln["it"]):
            off = (ln["a"] - a_of(e)) / 2.0
            if by_col:
                out.append((e, line_pos[i] + off, item_pos[j]))
            else:
                out.append((e, item_pos[j], line_pos[i] + off))
    return out


def layout(card, gap):
    """Keep pinned views where they are; spread the rest over the free space."""
    if card.geo is None:
        for e in card.views:
            e.fit = False
        return
    da = card.geo.da
    boxes = list(card.occ)
    for e in card.views:
        e.w, e.h = e.info.w, e.info.h
        e.fit = False
    # pinned views stay exactly where they were put. One that sticks out of the
    # drawing area or overlaps something pinned before it is shown in red.
    # Every pinned view is kept clear of by the views that are arranged.
    for e in sorted([v for v in card.views if v.pin], key=lambda v: v.pin_seq):
        e.fit = inside(da, e) and not any(overlaps(e, b, gap) for b in boxes)
        boxes.append(e)
    queue = [e for e in card.views if not e.pin]
    for _ in range(8):
        if not queue:
            break
        best = None
        for r in empty_rects(da, boxes, gap):
            a = pack(queue, r, card.mode, True, gap)
            b = pack(queue, r, card.mode, False, gap)
            p = b if len(b) > len(a) else a
            if p and (best is None or len(p) > len(best)):
                best = p
            if best and len(best) == len(queue):
                break
        if not best:
            break
        for e, x, y in best:
            e.x, e.y, e.fit, e.has_xy = x, y, True, True
            boxes.append(e)
        queue = [e for e in queue if not e.fit]
    # views that don't fit stay where they were dropped (shown in red);
    # one added without a drop point starts at the drawing area's corner
    for e in card.views:
        if not e.fit:
            if not e.has_xy:
                e.x, e.y, e.has_xy = da[0], da[1], True
            # keep it on the sheet (e.g. after a switch to a smaller title block)
            e.x, e.y = clamp_to_sheet(card.geo, e.x, e.y, e.w, e.h)


def clamp_to_sheet(geo, x, y, w, h):
    """Keep a box on the sheet: inside it when it is smaller, covering as
    much of it as possible when it is bigger."""
    return (min(max(x, min(0.0, geo.w - w)), max(0.0, geo.w - w)),
            min(max(y, min(0.0, geo.h - h)), max(0.0, geo.h - h)))


def unfit_reason(card, e, gap=0.0):
    """Why a view doesn't fit its sheet, in words."""
    ax, ay, aw, ah = card.geo.da
    if e.w > aw + EPS or e.h > ah + EPS:
        return u"It is bigger than the drawing area ({0:.0f} \u00D7 {1:.0f} mm, the area is {2:.0f} \u00D7 {3:.0f} mm)".format(
            e.w, e.h, aw, ah)
    if e.pin:
        if not inside(card.geo.da, e):
            return u"It sticks out of the drawing area"
        hit = [o for o in list(card.occ) + [v for v in card.views if v is not e and (v.fit or v.pin)]
               if overlaps(e, o, gap)]
        if hit:
            names = [getattr(o, "info", None) and o.info.name or o.name for o in hit[:2]]
            return u"It overlaps {0}{1}".format(u", ".join(names), u" and more" if len(hit) > 2 else u"")
    return u"There is no free space this big left on the sheet ({0:.0f} \u00D7 {1:.0f} mm)".format(e.w, e.h)


def duplicate_checker(card):
    counts = {}
    for o in list(card.occ) + list(card.views):
        k = (o.det or u"").strip().lower()
        if k:
            counts[k] = counts.get(k, 0) + 1

    def bad(o):
        k = (o.det or u"").strip().lower()
        return (not k) or counts.get(k, 0) > 1
    return bad


def next_detail(card):
    taken = set((o.det or u"").strip().lower() for o in list(card.occ) + list(card.views))
    n = 1
    while str(n) in taken:
        n += 1
    return unicode(n)


# =============================================================================
# PROJECT DATA
# =============================================================================
def collect_views():
    out = []
    t0 = time.time()
    all_views = list(FilteredElementCollector(doc).OfClass(View))
    TLOG.step(u"collect views: collector", t0, u"{0} views in the project".format(len(all_views)))
    for v in all_views:
        try:
            if v.IsTemplate or isinstance(v, (ViewSheet, ViewSchedule)):
                continue
            if str(v.ViewType) not in TYPE_LABELS:
                continue
            p = v.get_Parameter(BuiltInParameter.VIEWPORT_SHEET_NUMBER)
            on_sheet = p is not None and (p.AsString() or u"").strip() != u""
            if on_sheet and str(v.ViewType) != "Legend":
                continue
            t1 = time.time()
            info = ViewInfo(v)
            TLOG.add(u"ViewInfo total (name, scale, crop box)", time.time() - t1)
            out.append(info)
        except Exception:
            pass
    out.sort(key=lambda i: (i.vtype.lower(), i.name.lower()))
    return out


def natural_key(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text or u"")]


def collect_sheets():
    sheets = [s for s in FilteredElementCollector(doc).OfClass(ViewSheet)]
    real = [s for s in sheets if not s.IsPlaceholder]
    real.sort(key=lambda s: natural_key(s.SheetNumber))
    numbers = set((s.SheetNumber or u"").strip().lower() for s in sheets)
    return real, numbers


def collect_title_blocks():
    types = [t for t in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks)
             .WhereElementIsElementType() if isinstance(t, FamilySymbol)]
    use = {}
    for tb in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks) \
            .WhereElementIsNotElementType():
        if isinstance(tb, FamilyInstance):
            k = bd.eid_int(tb.Symbol.Id)
            use[k] = use.get(k, 0) + 1
    rows = []
    for t in types:
        rows.append((bd.eid_int(t.Id), u"{0} : {1}".format(t.Family.Name, bd.element_name(t)),
                     use.get(bd.eid_int(t.Id), 0)))
    rows.sort(key=lambda r: r[1].lower())
    return rows


def existing_occupants(sheet, geo):
    occ = []
    for vid in sheet.GetAllViewports():
        vp = doc.GetElement(vid)
        try:
            o = vp.GetBoxOutline()
            x, y, w, h = geo.ui_rect(o.MinimumPoint.X * MM, o.MinimumPoint.Y * MM,
                                     o.MaximumPoint.X * MM, o.MaximumPoint.Y * MM)
            p = vp.get_Parameter(BuiltInParameter.VIEWPORT_DETAIL_NUMBER)
            v = doc.GetElement(vp.ViewId)
            occ.append(Occ(x, y, w, h, (p.AsString() if p else u"") or u"", v.Name if v else u"View"))
        except Exception:
            pass
    for si in FilteredElementCollector(doc, sheet.Id).OfClass(ScheduleSheetInstance):
        try:
            if si.IsTitleblockRevisionSchedule:
                continue
            bb = si.get_BoundingBox(sheet)
            x, y, w, h = geo.ui_rect(bb.Min.X * MM, bb.Min.Y * MM, bb.Max.X * MM, bb.Max.Y * MM)
            occ.append(Occ(x, y, w, h, u"", si.Name))
        except Exception:
            pass
    return occ


# =============================================================================
# WINDOW
# =============================================================================
def ancestor(obj, kind):
    while obj is not None:
        if isinstance(obj, kind):
            return obj
        try:
            parent = VisualTreeHelper.GetParent(obj) if isinstance(obj, Visual) else None
        except Exception:
            parent = None
        if parent is None:
            try:
                parent = LogicalTreeHelper.GetParent(obj)
            except Exception:
                parent = None
        obj = parent
    return None


class PlaceViewsWindow(object):

    def __init__(self):
        import datetime
        TLOG.write(u"")
        TLOG.write(u"=== {0}  |  {1}  |  Revit {2}".format(
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), doc.Title,
            __revit__.Application.VersionNumber))
        TLOG.step(u"script start -> window code (imports, definitions)", _T_START)
        t0 = time.time()
        self.win = bd.load_window(__file__)
        TLOG.step(u"load_window (XAML + theme)", t0)
        t0 = time.time()
        f = self.win.FindName
        for name in ("txtSearch", "txtSearchHint", "cmbType", "btnAddSel", "txtViewCount", "lstViews",
                     "btnNewSheet", "btnAddExisting", "cmbExisting", "pnlTabs",
                     "pnlNewHead", "txtNum", "cmbTb", "txtName", "pnlExistHead", "txtExistTb",
                     "txtExistNum", "txtExistName", "txtNoSheet", "pnlTools",
                     "tglCenter", "tglLtr", "tglRtl", "chkSnap", "txtGap",
                     "host", "cnv", "txtCanvasHint", "cardUnfit", "txtUnfitHead", "pnlUnfit",
                     "btnSaveSet", "txtMsg", "btnClose", "btnPlace", "txtSetInfo", "pnlSets"):
            setattr(self, name, f(name))

        # B-Dare95 windows are always dark (bd_theme.xaml)
        self.red = SolidColorBrush(Color.FromRgb(255, 107, 107))
        self.red_fill = SolidColorBrush(Color.FromArgb(56, 255, 107, 107))
        self.red_fill_sel = SolidColorBrush(Color.FromArgb(96, 255, 107, 107))
        self.clear = SolidColorBrush(Color.FromArgb(0, 0, 0, 0))   # hit-testable, unlike None
        self.txtMsg.Foreground = self.red

        self.cfg = script.get_config()
        try:
            self.gap = max(0.0, float(self.cfg.get_option("place_views_gap", 10)))
        except Exception:
            self.gap = 10.0
        self.snap = True

        t0 = time.time()
        self.views = collect_views()
        TLOG.step(u"collect views: total", t0, u"{0} unplaced views listed".format(len(self.views)))
        TLOG.flush_acc(u"views")
        TLOG.flush_slow()
        self.views_by_id = dict((v.vid, v) for v in self.views)
        t0 = time.time()
        self.sheets, self.sheet_numbers = collect_sheets()
        TLOG.step(u"collect sheets", t0, u"{0} sheets".format(len(self.sheets)))
        t0 = time.time()
        self.title_blocks = collect_title_blocks()
        TLOG.step(u"collect title block types", t0, u"{0} types".format(len(self.title_blocks)))
        self.last_tb = None
        if self.title_blocks:
            self.last_tb = max(self.title_blocks, key=lambda r: r[2])[0]

        self.cards = []
        self.sets = []
        self.act = -1
        self.sel_block = None
        self.drag = None
        self.canvas_active = False
        self.busy = False
        self.result = None
        self.det_boxes = []
        self.block_rects = {}
        self.list_down = None
        self.list_pending = None
        self._list_key = None
        self._list_used = set()
        self._existing_key = None
        self.row_size = {}            # view id -> TextBlock with its size
        self.last_input = time.time()
        self.reader = None
        self.reading = False
        self.pending = 0
        self.dirty = False
        self.changed_ids = set()
        self.queue = None             # ApiQueue
        self.event = None             # ExternalEvent
        self._on_changed = None
        self._on_closing = None

        t0 = time.time()
        self.wire()
        self.fill_types()
        self.fill_tb_combo()
        self.txtGap.Text = self.fmt(self.gap)
        TLOG.step(u"wire events + fill dropdowns", t0)
        t0 = time.time()
        enable_combo_search(self.win)
        TLOG.step(u"enable_combo_search", t0)
        t0 = time.time()
        self.render_views()
        TLOG.step(u"first render: view list", t0, u"{0} rows".format(self.lstViews.Items.Count))
        t0 = time.time()
        self.render()
        TLOG.step(u"first render: rest", t0)

    # ---------------------------------------------------------------- helpers
    def br(self, key):
        return self.win.FindResource(key)

    @staticmethod
    def fmt(v):
        return (u"%.1f" % v).rstrip(u"0").rstrip(u".")

    def card(self):
        if 0 <= self.act < len(self.cards):
            return self.cards[self.act]
        return None

    def msg(self, text=u""):
        self.txtMsg.Text = text or u""

    def used_ids(self):
        s = set()
        for c in self.cards + [c for st in self.sets for c in st]:
            for e in c.views:
                if not e.info.is_legend:
                    s.add(e.info.vid)
        return s

    def relayout(self, card=None):
        for c in ([card] if card else self.cards):
            layout(c, self.gap)

    def all_numbers(self, skip=None):
        nums = set(self.sheet_numbers)
        for c in self.cards + [c for st in self.sets for c in st]:
            if c is not skip and not c.existing:
                nums.add(c.num.strip().lower())
        return nums

    def next_number(self):
        base = None
        for c in reversed(self.cards + [c for st in self.sets for c in st]):
            if not c.existing:
                base = c.num
                break
        if base is None and self.sheets:
            base = self.sheets[-1].SheetNumber
        taken = self.all_numbers()
        m = re.match(r"^(.*?)(\d+)$", base or u"")
        prefix, digits = (m.group(1), m.group(2)) if m else ((base or u"A-") + u"-" if base else u"A-", u"100")
        n = int(digits)
        while True:
            n += 1
            cand = u"{0}{1}".format(prefix, str(n).zfill(len(digits)))
            if cand.lower() not in taken:
                return cand

    # ---------------------------------------------------------------- wiring
    def wire(self):
        self.txtSearch.TextChanged += lambda s, e: self.render_views()
        self.cmbType.SelectionChanged += lambda s, e: None if self.busy else self.render_views()
        self.btnAddSel.Click += self.on_add_selected
        self.lstViews.PreviewMouseLeftButtonDown += self.on_list_down
        self.lstViews.PreviewMouseMove += self.on_list_move
        self.lstViews.PreviewMouseLeftButtonUp += self.on_list_up
        self.lstViews.MouseDoubleClick += self.on_list_double
        self.btnNewSheet.Click += self.on_new_sheet
        self.btnAddExisting.Click += self.on_add_existing
        self.txtNum.TextChanged += self.on_num_changed
        self.txtName.TextChanged += self.on_name_changed
        self.cmbTb.SelectionChanged += self.on_tb_changed
        self.tglCenter.Click += lambda s, e: self.on_mode("center")
        self.tglLtr.Click += lambda s, e: self.on_mode("ltr")
        self.tglRtl.Click += lambda s, e: self.on_mode("rtl")
        self.chkSnap.Checked += lambda s, e: setattr(self, "snap", True)
        self.chkSnap.Unchecked += lambda s, e: setattr(self, "snap", False)
        self.txtGap.LostFocus += self.on_gap
        self.txtGap.KeyDown += self.on_gap_key
        self.host.SizeChanged += lambda s, e: self.draw_canvas()
        self.host.DragOver += self.on_drag_over
        self.host.Drop += self.on_drop_sheet
        self.host.MouseLeftButtonDown += self.on_host_down
        self.btnSaveSet.Click += self.on_save_set
        self.btnPlace.Click += self.on_place
        self.btnClose.Click += lambda s, e: self.win.Close()
        self.win.PreviewKeyDown += self.on_key
        self.win.Closed += self.on_closed
        self.win.PreviewMouseMove += self.on_input
        self.win.PreviewMouseDown += self.on_input
        self.win.PreviewMouseUp += self.on_input
        self.win.PreviewMouseWheel += self.on_input
        self.win.PreviewKeyDown += self.on_input

    def on_closed(self, s, e):
        try:
            if self.reader is not None:
                self.reader.Stop()
        except Exception:
            pass
        envvars.set_pyrevit_env_var(ENV_WINDOW, None)
        on_changed, on_closing = self._on_changed, self._on_closing

        def unhook(uiapp):
            app = uiapp.Application
            if on_changed is not None:
                app.DocumentChanged -= on_changed
            if on_closing is not None:
                app.DocumentClosing -= on_closing
        if self.queue is not None:
            self.queue.jobs.append((unhook, None, None))
            self.event.Raise()
        try:
            self.cfg.place_views_gap = self.gap
            script.save_config()
        except Exception:
            pass

    # ---------------------------------------------------------------- view list
    def fill_types(self):
        self.busy = True
        self.cmbType.Items.Clear()
        for label in [u"All view types"] + sorted(set(v.vtype for v in self.views)):
            item = ComboBoxItem()
            item.Content = label
            self.cmbType.Items.Add(item)
        self.cmbType.SelectedIndex = 0
        self.busy = False

    def render_views(self, force=False):
        text = (self.txtSearch.Text or u"").strip().lower()
        self.txtSearchHint.Visibility = Visibility.Collapsed if text else Visibility.Visible
        sel_type = None
        if self.cmbType.SelectedIndex > 0:
            sel_type = self.cmbType.SelectedItem.Content
        used = self.used_ids()
        key = (text, sel_type)
        if not force and key == self._list_key and used >= self._list_used:
            # views were only taken: drop them from the list and keep the scroll position
            for item in [it for it in self.lstViews.Items if int(it.Tag) in used]:
                self.lstViews.Items.Remove(item)
            self._list_used = set(used)
            self.update_count()
            return
        self._list_key = key
        self._list_used = set(used)
        words = text.split()
        self.lstViews.Items.Clear()
        self.row_size = {}
        for v in self.views:
            if v.vid in used:
                continue
            if sel_type and v.vtype != sel_type:
                continue
            hay = (v.name + u" " + v.vtype).lower()
            if words and not all(w in hay for w in words):
                continue
            item = ListBoxItem()
            item.Tag = v.vid
            sp = StackPanel()
            t1 = TextBlock()
            t1.Text = v.name
            t1.TextTrimming = TextTrimming.CharacterEllipsis
            t2 = TextBlock()
            t2.Text = self.row_text(v)
            self.row_size[v.vid] = t2
            t2.FontSize = 11
            t2.Foreground = self.br("SubtextBrush")
            sp.Children.Add(t1)
            sp.Children.Add(t2)
            item.Content = sp
            item.ToolTip = v.name
            self.lstViews.Items.Add(item)
        self.update_count()

    @staticmethod
    def row_text(v):
        if v.known:
            size = u"{0:.0f} \u00d7 {1:.0f} mm".format(v.w, v.h)
        elif v.crop:
            size = u"crop {0:.0f} \u00d7 {1:.0f} mm".format(v.crop[0], v.crop[1])
        else:
            size = u"size not read yet"
        return u"{0}{1}  \u00b7  {2}".format(v.vtype, (u" \u00b7 " + v.scale) if v.scale else u"", size)

    # ---------------------------------------------------------------- background size reading
    def on_input(self, s, e):
        self.last_input = time.time()

    def start_reader(self):
        self.reader = DispatcherTimer()
        self.reader.Interval = TimeSpan.FromMilliseconds(READ_TICK_MS)
        self.reader.Tick += EventHandler(self.on_reader_tick)
        self.reader.Start()

    def next_unread(self):
        """Views showing in the list first (in list order), then the rest."""
        for item in self.lstViews.Items:
            v = self.views_by_id.get(int(item.Tag))
            if v is not None and not v.known:
                return v
        for v in self.views:
            if not v.known:
                return v
        return None

    def on_reader_tick(self, s, e):
        # only while this window is the active one and left alone, so Revit
        # never pauses while you work in it
        if self.reading or self.pending or not self.win.IsActive:
            return
        if self.drag is not None or Mouse.LeftButton == MouseButtonState.Pressed:
            return
        if time.time() - self.last_input < IDLE_BEFORE_READ:
            return
        v = self.next_unread()
        if v is None:
            self.reader.Stop()
            self.update_count()
            TLOG.write(u"  all view sizes read in the background")
            return
        self.reading = True

        def job(uiapp):
            try:
                v.ensure_size()
            except Exception:
                v.w, v.h = 50.0, 50.0

        def done(r):
            self.reading = False
            tb = self.row_size.get(v.vid)
            if tb is not None:
                tb.Text = self.row_text(v)
            self.update_count()

        def fail(ex):
            self.reading = False
        self.queue.jobs.append((job, done, fail))
        self.event.Raise()

    def restart_reader(self):
        if self.reader is not None and not self.reader.IsEnabled and self.next_unread() is not None:
            self.reader.Start()

    def update_count(self):
        n = self.lstViews.Items.Count
        left = len([v for v in self.views if not v.known])
        text = bd.plural(n, u"view")
        if left:
            text += u"  \u00b7  reading sizes, {0} left".format(left)
        self.txtViewCount.Text = text

    def selected_view_ids(self):
        return [int(i.Tag) for i in self.lstViews.SelectedItems]

    def on_add_selected(self, s, e):
        ids = self.selected_view_ids()
        if not ids:
            self.msg(u"Select views in the list first")
            return
        if self.card() is None:
            self.msg(u"Add a sheet first")
            return
        self.add_views(self.act, ids)

    def on_list_down(self, s, e):
        self.canvas_active = False
        self.list_down = e.GetPosition(self.lstViews)
        self.list_pending = None
        item = ancestor(e.OriginalSource, ListBoxItem)
        mods = Keyboard.Modifiers
        if item is not None and item.IsSelected and self.lstViews.SelectedItems.Count > 1 \
                and mods == MODS_NONE:
            # keep the multi-selection for a drag; collapse it on mouse up
            self.list_pending = item
            e.Handled = True

    def on_list_up(self, s, e):
        if self.list_pending is not None:
            item = self.list_pending
            self.list_pending = None
            self.lstViews.SelectedItems.Clear()
            item.IsSelected = True
        self.list_down = None

    def on_list_move(self, s, e):
        if self.list_down is None or e.LeftButton != MouseButtonState.Pressed:
            return
        p = e.GetPosition(self.lstViews)
        if abs(p.X - self.list_down.X) < 4 and abs(p.Y - self.list_down.Y) < 4:
            return
        item = ancestor(e.OriginalSource, ListBoxItem)
        if item is None:
            return
        if not item.IsSelected:
            self.lstViews.SelectedItems.Clear()
            item.IsSelected = True
        ids = self.selected_view_ids()
        self.list_down = None
        self.list_pending = None
        if ids:
            DragDrop.DoDragDrop(self.lstViews, DataObject(DRAG_FORMAT, u",".join(str(i) for i in ids)),
                                DragDropEffects.Copy)

    @staticmethod
    def dropped_ids(e):
        if not e.Data.GetDataPresent(DRAG_FORMAT):
            return []
        raw = e.Data.GetData(DRAG_FORMAT) or u""
        return [int(x) for x in raw.split(u",") if x.strip()]

    def on_drag_over(self, s, e):
        e.Effects = DragDropEffects.Copy if e.Data.GetDataPresent(DRAG_FORMAT) else DROP_NONE
        e.Handled = True

    def on_drop_sheet(self, s, e):
        ids = self.dropped_ids(e)
        if not ids:
            return
        if self.card() is None:
            self.msg(u"Add a sheet first")
            return
        at = None
        if getattr(self, "k", 0):
            p = e.GetPosition(self.cnv)
            at = (p.X / self.k, p.Y / self.k)
        self.add_views(self.act, ids, at)

    def add_views(self, index, ids, at=None):
        """at: the drop point on the sheet (mm). Views that don't fit are
        left there; views that fit are arranged as usual."""
        need = [self.views_by_id[v] for v in ids if v in self.views_by_id and not self.views_by_id[v].known]
        if need:
            def job(uiapp):
                for i in need:
                    i.ensure_size()
            self.api(job, lambda r: self._add_views(index, ids, at))
            return
        self._add_views(index, ids, at)

    def _add_views(self, index, ids, at=None):
        if index >= len(self.cards):
            return
        card = self.cards[index]
        used = self.used_ids()
        added = 0
        for vid in ids:
            info = self.views_by_id.get(vid)
            if info is None:
                continue
            if not info.is_legend and vid in used:
                continue
            if any(x.info.vid == vid for x in card.views):
                continue
            ent = Entry(info, next_detail(card))
            if at is not None and card.geo is not None:
                # centred on the drop point; several views step down-right
                ent.x, ent.y = clamp_to_sheet(card.geo, at[0] - ent.w / 2.0 + added * 10.0,
                                              at[1] - ent.h / 2.0 + added * 10.0, ent.w, ent.h)
                ent.has_xy = True
            card.views.append(ent)
            added += 1
        self.act = index
        self.sel_block = len(card.views) - 1 if added else None
        self.msg()
        self.relayout(card)
        self.render()

    # ---------------------------------------------------------------- sheets
    def fill_tb_combo(self):
        self.busy = True
        self.cmbTb.Items.Clear()
        for tid, label, _ in self.title_blocks:
            item = ComboBoxItem()
            item.Content = label
            item.Tag = tid
            self.cmbTb.Items.Add(item)
        self.busy = False

    def fill_existing_combo(self):
        taken = set(c.sheet_id for c in self.cards + [c for st in self.sets for c in st] if c.existing)
        if taken == self._existing_key:
            return
        self._existing_key = taken
        self.cmbExisting.Items.Clear()
        for s in self.sheets:
            sid = bd.eid_int(s.Id)
            if sid in taken:
                continue
            item = ComboBoxItem()
            item.Content = u"{0} - {1}".format(s.SheetNumber, s.Name)
            item.Tag = sid
            self.cmbExisting.Items.Add(item)
        if self.cmbExisting.Items.Count:
            self.cmbExisting.SelectedIndex = 0

    # ---------------------------------------------------------------- Revit calls
    def api(self, job, done=None, wait=True):
        """Run job(uiapp) in Revit's API context (when Revit is free), then
        done(result). wait shows a busy cursor on the window meanwhile."""
        if wait:
            self.pending += 1
            self.win.Cursor = Cursors.Wait

        def _finish():
            if wait:
                self.pending = max(0, self.pending - 1)
                if not self.pending:
                    self.win.Cursor = None

        def _job(uiapp):
            if not doc.IsValidObject:
                raise Exception(u"the project was closed")
            return job(uiapp)

        def _done(result):
            _finish()
            if done is not None:
                done(result)

        def _fail(ex):
            _finish()
            self.msg(u"Revit couldn't do that: {0}".format(ex))

        self.queue.jobs.append((_job, _done, _fail))
        self.event.Raise()

    def on_new_sheet(self, s, e):
        if not self.title_blocks:
            self.msg(u"This project has no title blocks loaded")
            return
        tid = self.last_tb or self.title_blocks[0][0]
        self.api(lambda uiapp: type_geo(doc.GetElement(bd.to_eid(tid))),
                 lambda geo: self._new_sheet(tid, geo))

    def _new_sheet(self, tid, geo):
        if geo is None:
            self.msg(u"Couldn't read the drawing area of that title block. Pick another one.")
        c = Card()
        c.num = self.next_number()
        c.name = u"Unnamed"
        c.tb_id = tid
        c.tb_name = dict((r[0], r[1]) for r in self.title_blocks).get(tid, u"")
        c.geo = geo
        self.cards.append(c)
        self.act = len(self.cards) - 1
        self.sel_block = None
        self.render()

    def on_add_existing(self, s, e):
        item = self.cmbExisting.SelectedItem
        if item is None:
            self.msg(u"No more sheets to add")
            return
        sid = int(item.Tag)

        def job(uiapp):
            sheet = doc.GetElement(bd.to_eid(sid))
            if sheet is None:
                return None
            geo, tb = sheet_geo(sheet)
            occ = existing_occupants(sheet, geo) if geo is not None else []
            info = (sheet.SheetNumber, sheet.Name,
                    bd.eid_int(tb.Symbol.Id) if tb else None,
                    u"{0} : {1}".format(tb.Symbol.Family.Name, bd.element_name(tb.Symbol)) if tb else u"")
            return sid, geo, tb, occ, info
        self.api(job, self._add_existing)

    def _add_existing(self, result):
        if result is None:
            self.msg(u"That sheet no longer exists")
            self.refresh_now()
            return
        sid, geo, tb, occ, info = result
        number, name, tb_id, tb_name = info
        if any(c.existing and c.sheet_id == sid for c in self.cards + [c for st in self.sets for c in st]):
            return
        if tb is None:
            self.msg(u"{0} has no title block, so there is no drawing area to fill".format(number))
            return
        if geo is None:
            self.msg(u"Couldn't read the drawing area of the title block on {0}".format(number))
            return
        c = Card()
        c.existing = True
        c.sheet_id = sid
        c.num = number
        c.name = name
        c.tb_id = tb_id
        c.tb_name = tb_name
        c.geo = geo
        c.occ = occ
        self.cards.append(c)
        self.act = len(self.cards) - 1
        self.sel_block = None
        self.msg()
        self.render()

    def on_num_changed(self, s, e):
        c = self.card()
        if self.busy or c is None or c.existing:
            return
        c.num = self.txtNum.Text or u""
        self.render_tabs()

    def on_name_changed(self, s, e):
        c = self.card()
        if self.busy or c is None or c.existing:
            return
        c.name = self.txtName.Text or u""

    def on_tb_changed(self, s, e):
        c = self.card()
        if self.busy or c is None or c.existing or self.cmbTb.SelectedItem is None:
            return
        tid = int(self.cmbTb.SelectedItem.Tag)
        if tid == c.tb_id:
            return
        label = self.cmbTb.SelectedItem.Content
        self.api(lambda uiapp: type_geo(doc.GetElement(bd.to_eid(tid))),
                 lambda geo: self._tb_changed(c, tid, label, geo))

    def _tb_changed(self, c, tid, label, geo):
        if geo is None:
            self.msg(u"Couldn't read the drawing area of that title block. Pick another one.")
            self.render_editor()
            return
        c.tb_id = tid
        c.tb_name = label
        c.geo = geo
        self.last_tb = tid
        for v in c.views:
            v.pin = False
        self.msg()
        self.relayout(c)
        self.render()

    def remove_card(self, index):
        del self.cards[index]
        self.act = min(self.act, len(self.cards) - 1)
        self.sel_block = None
        self.render()

    def select_card(self, index):
        self.act = index
        self.sel_block = None
        self.render()

    # ---------------------------------------------------------------- tabs
    def render_tabs(self):
        self.pnlTabs.Children.Clear()
        for i, c in enumerate(self.cards):
            on = i == self.act
            b = Border()
            b.CornerRadius = CornerRadius(6)
            b.Padding = Thickness(10, 4, 4, 4)
            b.Margin = Thickness(0, 0, 6, 6)
            b.BorderThickness = Thickness(1)
            b.BorderBrush = self.br("StrokeBrush") if on else self.br("MutedBrush")
            b.Background = self.br("SurfaceBrush") if on else self.br("CardBrush")
            b.Cursor = Cursors.Hand
            b.AllowDrop = True
            sp = StackPanel()
            sp.Orientation = Orientation.Horizontal
            t = TextBlock()
            t.Text = c.num or u"(no number)"
            t.FontWeight = FontWeights.SemiBold
            t.Foreground = self.br("TextBrush")
            t.VerticalAlignment = VerticalAlignment.Center
            sp.Children.Add(t)
            n = TextBlock()
            n.Text = u"  {0}".format(len(c.views))
            n.FontSize = 11
            n.Foreground = self.br("SubtextBrush")
            n.VerticalAlignment = VerticalAlignment.Center
            sp.Children.Add(n)
            if any(not v.fit for v in c.views):
                w = TextBlock()
                w.Text = GLYPH_WARN
                w.FontFamily = FontFamily("Segoe MDL2 Assets")
                w.Foreground = self.red
                w.Margin = Thickness(6, 0, 0, 0)
                w.VerticalAlignment = VerticalAlignment.Center
                w.ToolTip = u"Some views don't fit (shown in red)"
                sp.Children.Add(w)
            x = self.icon_button(GLYPH_CLOSE, u"Remove this sheet from the board")
            x.Margin = Thickness(4, 0, 0, 0)
            x.Click += (lambda idx: (lambda s, e: self.remove_card(idx)))(i)
            sp.Children.Add(x)
            b.Child = sp
            b.MouseLeftButtonUp += (lambda idx: (lambda s, e: self.select_card(idx)))(i)
            b.DragOver += self.on_drag_over
            b.Drop += (lambda idx: (lambda s, e: self.add_views(idx, self.dropped_ids(e))))(i)
            self.pnlTabs.Children.Add(b)

    def icon_button(self, glyph, tip):
        b = Button()
        b.Style = self.br("IconBtn")
        b.Content = glyph
        b.ToolTip = tip
        return b

    # ---------------------------------------------------------------- editor
    def render_editor(self):
        c = self.card()
        self.busy = True
        try:
            has = c is not None
            self.pnlNewHead.Visibility = Visibility.Visible if has and not c.existing else Visibility.Collapsed
            self.pnlExistHead.Visibility = Visibility.Visible if has and c.existing else Visibility.Collapsed
            self.txtNoSheet.Visibility = Visibility.Collapsed if has else Visibility.Visible
            self.pnlTools.IsEnabled = has
            if has and not c.existing:
                if self.txtNum.Text != c.num:
                    self.txtNum.Text = c.num
                if self.txtName.Text != c.name:
                    self.txtName.Text = c.name
                for item in self.cmbTb.Items:
                    if int(item.Tag) == c.tb_id:
                        self.cmbTb.SelectedItem = item
                        break
            if has and c.existing:
                self.txtExistNum.Text = c.num
                self.txtExistName.Text = c.name
                self.txtExistTb.Text = c.tb_name
            mode = c.mode if has else None
            self.tglCenter.IsChecked = mode == "center"
            self.tglLtr.IsChecked = mode == "ltr"
            self.tglRtl.IsChecked = mode == "rtl"
        finally:
            self.busy = False
        self.draw_canvas()
        self.render_unfit()

    def on_mode(self, mode):
        c = self.card()
        if c is None:
            return
        c.mode = mode
        for v in c.views:
            v.pin = False
        self.msg()
        self.relayout(c)
        self.render_editor()
        self.render_tabs()

    def apply_gap(self):
        try:
            g = float((self.txtGap.Text or u"").strip().replace(u",", u"."))
            if g < 0 or g > 200:
                raise ValueError()
        except Exception:
            self.txtGap.Text = self.fmt(self.gap)
            self.msg(u"Gap is a number of millimetres from 0 to 200")
            return
        if abs(g - self.gap) > 1e-6:
            self.gap = g
            self.relayout()
            self.render()
        self.txtGap.Text = self.fmt(self.gap)

    def on_gap(self, s, e):
        self.apply_gap()

    def on_gap_key(self, s, e):
        if e.Key == Key.Enter:
            self.apply_gap()

    def draw_canvas(self):
        cnv = self.cnv
        cnv.Children.Clear()
        self.det_boxes = []
        self.block_rects = {}
        c = self.card()
        if c is None or c.geo is None:
            cnv.Width = 0
            cnv.Height = 0
            return
        geo = c.geo
        W = self.host.ActualWidth - 4
        H = self.host.ActualHeight - 4
        if W < 20 or H < 20:
            return
        k = min(W / geo.w, H / geo.h)
        self.k = k
        cnv.Width = geo.w * k
        cnv.Height = geo.h * k

        sheet = Rectangle()
        sheet.Width = geo.w * k
        sheet.Height = geo.h * k
        sheet.Fill = self.br("BgBrush")
        cnv.Children.Add(sheet)

        lines = Path()
        lines.Data = geo.geometry()
        lines.Stroke = self.br("StrokeBrush")
        lines.StrokeThickness = 1.0 / k
        lines.RenderTransform = ScaleTransform(k, k)
        lines.IsHitTestVisible = False
        cnv.Children.Add(lines)

        ax, ay, aw, ah = geo.da
        da = Rectangle()
        da.Width = aw * k
        da.Height = ah * k
        da.Stroke = self.br("SubtextBrush")
        da.StrokeThickness = 1
        da.StrokeDashArray = dashes(4, 3)
        da.IsHitTestVisible = False
        Canvas.SetLeft(da, ax * k)
        Canvas.SetTop(da, ay * k)
        cnv.Children.Add(da)

        if c.mode == "center":
            cx, cy = (ax + aw / 2.0) * k, (ay + ah / 2.0) * k
            for (x1, y1, x2, y2) in ((cx - 8, cy, cx + 8, cy), (cx, cy - 8, cx, cy + 8)):
                ln = Path()
                ln.Data = Geometry.Parse(u"M {0},{1} L {2},{3}".format(x1, y1, x2, y2))
                ln.Stroke = self.br("PlaceholderBrush")
                ln.StrokeThickness = 1
                ln.IsHitTestVisible = False
                cnv.Children.Add(ln)

        bad = duplicate_checker(c)
        for o in c.occ:
            g = Grid()
            g.Width = max(2.0, o.w * k)
            g.Height = max(2.0, o.h * k)
            g.ClipToBounds = True
            r = Rectangle()
            r.Fill = self.br("SurfaceBrush")
            r.Stroke = self.br("MutedBrush")
            r.StrokeDashArray = dashes(3, 3)
            r.RadiusX = r.RadiusY = 3
            g.Children.Add(r)
            t = TextBlock()
            t.Text = u"{0}{1} (already placed)".format(o.name, (u"  #" + o.det) if o.det else u"")
            t.FontSize = 10
            t.Margin = Thickness(5, 3, 5, 3)
            t.Foreground = self.br("PlaceholderBrush")
            t.TextTrimming = TextTrimming.CharacterEllipsis
            g.Children.Add(t)
            g.ToolTip = t.Text
            Canvas.SetLeft(g, o.x * k)
            Canvas.SetTop(g, o.y * k)
            cnv.Children.Add(g)

        for i, e in enumerate(c.views):
            if e.fit:
                cnv.Children.Add(self.make_block(c, i, e, k, bad))
        # views that don't fit go on top, in red, at their real size
        for i, e in enumerate(c.views):
            if not e.fit:
                cnv.Children.Add(self.make_block(c, i, e, k, bad))
        self.refresh_duplicates()

    def block_fill(self, e, selected):
        if not e.fit:
            return self.red_fill_sel if selected else self.red_fill
        return self.br("HoverBrush") if selected else self.br("SurfaceBrush")

    def make_block(self, card, i, e, k, bad):
        sel = self.sel_block == i
        g = Grid()
        g.Width = e.w * k
        g.Height = e.h * k
        g.ClipToBounds = True
        g.Cursor = Cursors.SizeAll
        why = (u"\n\nDoesn't fit: " + unfit_reason(card, e, self.gap) +
               u"\nDrag it to a free spot, or remove it.") if not e.fit else u""
        g.ToolTip = u"{0}\n{1}{2}\n{3:.0f} \u00D7 {4:.0f} mm{5}{6}".format(
            e.info.name, e.info.vtype, (u" \u00B7 " + e.info.scale) if e.info.scale else u"",
            e.w, e.h, u"\nPinned" if e.pin else u"", why)
        r = Rectangle()
        r.Fill = self.block_fill(e, sel)
        if not e.fit:
            r.Stroke = self.red
            r.StrokeThickness = 2
        else:
            r.Stroke = self.br("TextBrush") if e.pin else self.br("SubtextBrush")
            r.StrokeThickness = 2 if sel else 1
            if not e.pin:
                r.StrokeDashArray = dashes(5, 3)
        r.RadiusX = r.RadiusY = 3
        g.Children.Add(r)
        self.block_rects[i] = r

        dock = DockPanel()
        dock.Margin = Thickness(5, 3, 3, 4)
        dock.LastChildFill = False

        top = DockPanel()
        DockPanel.SetDock(top, Dock.Top)
        pin = self.icon_button(GLYPH_PINNED if e.pin else GLYPH_PIN,
                               u"Unpin (let auto arrange move it)" if e.pin else u"Pin where it is")
        if e.pin:
            pin.Foreground = self.br("TextBrush")
        pin.Click += (lambda idx: (lambda s, a: self.toggle_pin(idx)))(i)
        x = self.icon_button(GLYPH_CLOSE, u"Remove from this sheet")
        x.Click += (lambda idx: (lambda s, a: self.remove_view(idx)))(i)
        DockPanel.SetDock(x, Dock.Right)
        DockPanel.SetDock(pin, Dock.Right)
        top.Children.Add(x)
        top.Children.Add(pin)
        name = TextBlock()
        name.Text = e.info.name
        name.FontSize = 11
        name.Foreground = self.br("TextBrush")
        name.TextTrimming = TextTrimming.CharacterEllipsis
        name.VerticalAlignment = VerticalAlignment.Center
        top.Children.Add(name)
        dock.Children.Add(top)

        bottom = StackPanel()
        bottom.Orientation = Orientation.Horizontal
        DockPanel.SetDock(bottom, Dock.Bottom)
        det = TextBox()
        det.Text = e.det
        det.Width = 36
        det.Height = 22
        det.MinHeight = 0
        det.Padding = Thickness(0)
        det.FontSize = 11
        det.HorizontalContentAlignment = HorizontalAlignment.Center
        det.VerticalContentAlignment = VerticalAlignment.Center
        det.ToolTip = u"Detail number"
        det.Tag = i
        det.TextChanged += (lambda idx, box: (lambda s, a: self.on_det(idx, box)))(i, det)
        det.KeyDown += self.on_det_key
        bottom.Children.Add(det)
        self.det_boxes.append((det, e))
        if not e.fit:
            nf = TextBlock()
            nf.Text = u"Doesn't fit"
            nf.FontSize = 10
            nf.FontWeight = FontWeights.SemiBold
            nf.Margin = Thickness(6, 0, 0, 0)
            nf.Foreground = self.red
            nf.VerticalAlignment = VerticalAlignment.Center
            bottom.Children.Add(nf)
        if e.info.scale:
            sc = TextBlock()
            sc.Text = e.info.scale
            sc.FontSize = 10
            sc.Margin = Thickness(6, 0, 0, 0)
            sc.Foreground = self.br("SubtextBrush")
            sc.VerticalAlignment = VerticalAlignment.Center
            bottom.Children.Add(sc)
        dock.Children.Add(bottom)
        g.Children.Add(dock)

        Canvas.SetLeft(g, e.x * k)
        Canvas.SetTop(g, e.y * k)
        g.MouseLeftButtonDown += (lambda idx, blk: (lambda s, a: self.on_block_down(idx, blk, a)))(i, g)
        g.MouseMove += (lambda idx, blk: (lambda s, a: self.on_block_move(idx, blk, a)))(i, g)
        g.MouseLeftButtonUp += (lambda idx, blk: (lambda s, a: self.on_block_up(idx, blk, a)))(i, g)
        return g

    def refresh_duplicates(self):
        c = self.card()
        if c is None:
            return
        bad = duplicate_checker(c)
        any_bad = False
        for box, e in self.det_boxes:
            if bad(e):
                any_bad = True
                box.BorderBrush = self.red
                box.Foreground = self.red
            else:
                box.ClearValue(Control.BorderBrushProperty)
                box.ClearValue(Control.ForegroundProperty)
        if any(bad(e) for e in c.views):
            any_bad = True
        if any_bad:
            self.msg(u"Detail numbers must be filled in and unique on each sheet")
        elif any(not v.fit for v in c.views):
            self.msg(UNFIT_MSG)
        elif self.txtMsg.Text.startswith(u"Detail numbers") or self.txtMsg.Text == UNFIT_MSG:
            self.msg()

    def on_det(self, idx, box):
        c = self.card()
        if c is None or idx >= len(c.views):
            return
        c.views[idx].det = (box.Text or u"").strip()
        self.refresh_duplicates()

    def on_det_key(self, s, e):
        if e.Key == Key.Enter:
            Keyboard.ClearFocus()
            self.host.Focus()
            e.Handled = True

    def toggle_pin(self, idx):
        c = self.card()
        if c is None:
            return
        if c.views[idx].pin:
            c.views[idx].pin = False
        else:
            pin_here(c.views[idx])
        self.relayout(c)
        self.render_editor()

    def remove_view(self, idx):
        c = self.card()
        if c is None:
            return
        del c.views[idx]
        self.sel_block = None
        self.relayout(c)
        self.render()

    # dragging a view on the sheet
    def on_host_down(self, s, e):
        self.canvas_active = True
        if self.sel_block is not None:
            self.sel_block = None
            self.draw_canvas()
            self.render_unfit()

    def on_block_down(self, idx, blk, e):
        if ancestor(e.OriginalSource, TextBox) or ancestor(e.OriginalSource, Button):
            return
        c = self.card()
        self.canvas_active = True
        Keyboard.ClearFocus()
        old = self.sel_block
        self.sel_block = idx
        for j, r in self.block_rects.items():
            if j < len(c.views) and not c.views[j].fit:
                r.Fill = self.block_fill(c.views[j], j == idx)
                continue
            r.StrokeThickness = 2 if j == idx else 1
            r.Fill = self.br("HoverBrush") if j == idx else self.br("SurfaceBrush")
        ent = c.views[idx]
        p = e.GetPosition(self.cnv)
        self.drag = {"idx": idx, "px": p.X, "py": p.Y, "x0": ent.x, "y0": ent.y,
                     "nx": ent.x, "ny": ent.y, "bad": False, "moved": False}
        blk.CaptureMouse()
        e.Handled = True

    def on_block_move(self, idx, blk, e):
        d = self.drag
        if d is None or d["idx"] != idx or not blk.IsMouseCaptured:
            return
        c = self.card()
        ent = c.views[idx]
        p = e.GetPosition(self.cnv)
        if not d["moved"] and abs(p.X - d["px"]) < 3 and abs(p.Y - d["py"]) < 3:
            return
        k = self.k
        rx = d["x0"] + (p.X - d["px"]) / k
        ry = d["y0"] + (p.Y - d["py"]) / k
        nx = round(rx / STEP) * STEP
        ny = round(ry / STEP) * STEP
        ax, ay, aw, ah = c.geo.da
        others = list(c.occ) + [o for j, o in enumerate(c.views) if j != idx and o.fit]
        gap = self.gap
        if self.snap:
            tol = 12.0 / k
            cxs = [ax, ax + aw - ent.w, ax + (aw - ent.w) / 2.0]
            cys = [ay, ay + ah - ent.h, ay + (ah - ent.h) / 2.0]
            for b in others:
                cxs += [b.x, b.x + b.w + gap, b.x - gap - ent.w, b.x + b.w - ent.w]
                cys += [b.y, b.y + b.h + gap, b.y - gap - ent.h, b.y + b.h - ent.h]
            bx, by = tol, tol
            for v in cxs:
                if abs(rx - v) < bx:
                    bx, nx = abs(rx - v), v
            for v in cys:
                if abs(ry - v) < by:
                    by, ny = abs(ry - v), v
        if ent.w <= aw + EPS and ent.h <= ah + EPS:
            nx = min(max(nx, ax), ax + aw - ent.w)
            ny = min(max(ny, ay), ay + ah - ent.h)
        else:
            # bigger than the drawing area: it can go anywhere on the sheet
            nx, ny = clamp_to_sheet(c.geo, nx, ny, ent.w, ent.h)
        probe = Rect(nx, ny, ent.w, ent.h)
        # arranged views make room when it is dropped, so only already placed
        # and pinned views count as a collision
        fixed = list(c.occ) + [o for j, o in enumerate(c.views) if j != idx and o.pin]
        d["bad"] = not inside(c.geo.da, probe) or any(overlaps(probe, b, gap) for b in fixed)
        d["nx"], d["ny"], d["moved"] = nx, ny, True
        Canvas.SetLeft(blk, nx * k)
        Canvas.SetTop(blk, ny * k)
        r = self.block_rects.get(idx)
        if r is not None:
            r.Stroke = self.red if d["bad"] else self.br("TextBrush")
            r.StrokeDashArray = None
            r.Fill = self.red_fill_sel if d["bad"] else self.br("HoverBrush")

    def on_block_up(self, idx, blk, e):
        d = self.drag
        if d is None:
            return
        self.drag = None
        blk.ReleaseMouseCapture()
        c = self.card()
        if d["moved"]:
            # it stays where it was dropped and is pinned there; if it collides
            # with a pinned view it is shown in red until it is moved clear
            ent = c.views[idx]
            ent.x, ent.y = d["nx"], d["ny"]
            pin_here(ent)
            self.msg()
            self.relayout(c)
            self.render_editor()
            self.render_tabs()
        elif idx < len(c.views) and not c.views[idx].fit:
            self.render_unfit()     # highlight its row in the list
        e.Handled = True

    def on_key(self, s, e):
        if not self.canvas_active or self.sel_block is None:
            return
        if isinstance(Keyboard.FocusedElement, (TextBox, ComboBox)):
            return
        moves = {Key.Left: (-1, 0), Key.Right: (1, 0), Key.Up: (0, -1), Key.Down: (0, 1)}
        if e.Key not in moves:
            return
        c = self.card()
        if c is None or self.sel_block >= len(c.views):
            return
        ent = c.views[self.sel_block]
        step = 1.0 if (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift else STEP
        dx, dy = moves[e.Key]
        ax, ay, aw, ah = c.geo.da
        nx, ny = ent.x + dx * step, ent.y + dy * step
        if ent.w <= aw + EPS and ent.h <= ah + EPS:
            nx = min(max(nx, ax), ax + aw - ent.w)
            ny = min(max(ny, ay), ay + ah - ent.h)
        else:
            nx, ny = clamp_to_sheet(c.geo, nx, ny, ent.w, ent.h)
        ent.x, ent.y = nx, ny
        pin_here(ent)
        self.relayout(c)
        self.draw_canvas()
        self.render_tabs()
        self.render_unfit()
        e.Handled = True

    # ---------------------------------------------------------------- views that don't fit
    def render_unfit(self):
        """The list under the sheet: every view in red on this sheet, to find,
        move to another sheet or remove. The views stay on the sheet."""
        self.pnlUnfit.Children.Clear()
        c = self.card()
        rows = [(i, e) for i, e in enumerate(c.views) if not e.fit] if c and c.geo else []
        self.cardUnfit.Visibility = Visibility.Visible if rows else Visibility.Collapsed
        if not rows:
            return
        self.txtUnfitHead.Text = u"VIEWS THAT DON'T FIT ({0})".format(len(rows))
        for i, e in rows:
            dp = DockPanel()
            dp.Margin = Thickness(0, 2, 0, 2)
            dp.Background = self.br("HoverBrush") if self.sel_block == i else self.clear
            dp.Cursor = Cursors.Hand
            dp.ToolTip = u"{0}\n{1}\nClick to select it on the sheet.".format(e.info.name, unfit_reason(c, e, self.gap))
            x = self.icon_button(GLYPH_CLOSE, u"Remove from this sheet")
            x.Click += (lambda idx: (lambda s, a: self.remove_view(idx)))(i)
            DockPanel.SetDock(x, Dock.Right)
            dp.Children.Add(x)
            mv = ComboBox()
            mv.Style = self.br("Combo")
            mv.Width = 150
            mv.Height = 26
            mv.Margin = Thickness(8, 0, 4, 0)
            first = ComboBoxItem()
            first.Content = u"Move to\u2026"
            first.Tag = u""
            mv.Items.Add(first)
            for j, other in enumerate(self.cards):
                if j == self.act:
                    continue
                it = ComboBoxItem()
                it.Content = other.num or u"(no number)"
                it.Tag = str(j)
                mv.Items.Add(it)
            it = ComboBoxItem()
            it.Content = u"New sheet"
            it.Tag = u"new"
            mv.Items.Add(it)
            mv.SelectedIndex = 0
            mv.SelectionChanged += (lambda idx, box: (lambda s, a: self.move_unfit(idx, box)))(i, mv)
            DockPanel.SetDock(mv, Dock.Right)
            dp.Children.Add(mv)
            size = TextBlock()
            size.Text = u"{0:.0f} \u00D7 {1:.0f} mm".format(e.w, e.h)
            size.Foreground = self.br("SubtextBrush")
            size.FontSize = 11
            size.VerticalAlignment = VerticalAlignment.Center
            size.Margin = Thickness(8, 0, 0, 0)
            DockPanel.SetDock(size, Dock.Right)
            dp.Children.Add(size)
            t = TextBlock()
            t.Text = e.info.name
            t.Foreground = self.red
            t.TextTrimming = TextTrimming.CharacterEllipsis
            t.VerticalAlignment = VerticalAlignment.Center
            t.Margin = Thickness(4, 0, 0, 0)
            dp.Children.Add(t)
            dp.MouseLeftButtonUp += (lambda idx: (lambda s, a: self.select_unfit(idx, a)))(i)
            self.pnlUnfit.Children.Add(dp)

    def select_unfit(self, idx, e):
        if ancestor(e.OriginalSource, ComboBox) or ancestor(e.OriginalSource, Button):
            return
        self.sel_block = idx
        self.canvas_active = True
        self.draw_canvas()
        self.render_unfit()

    def move_unfit(self, idx, box):
        item = box.SelectedItem
        if item is None or not item.Tag:
            return
        c = self.card()
        ent = c.views[idx]
        if item.Tag == u"new":
            if c.existing:
                tid = c.tb_id
                self.api(lambda uiapp: type_geo(doc.GetElement(bd.to_eid(tid))),
                         lambda geo: self._move_to_new(c, ent, geo))
            else:
                self._move_to_new(c, ent, c.geo)
            return
        self._move_to(c, ent, self.cards[int(item.Tag)])

    def _move_to_new(self, c, ent, geo):
        target = Card()
        target.num = self.next_number()
        target.name = u"Unnamed"
        target.tb_id = c.tb_id
        target.tb_name = c.tb_name
        target.geo = geo
        self.cards.append(target)
        self._move_to(c, ent, target)

    def _move_to(self, c, ent, target):
        if ent not in c.views:
            return
        if any(x.info.vid == ent.info.vid for x in target.views):
            self.msg(u"{0} already has this view".format(target.num))
            self.render_unfit()
            return
        c.views.remove(ent)
        target.views.append(Entry(ent.info, next_detail(target)))
        self.relayout(c)
        self.relayout(target)
        self.sel_block = None
        self.msg()
        self.render()

    # ---------------------------------------------------------------- sets
    def on_save_set(self, s, e):
        if not self.cards:
            self.msg(u"Add a sheet first")
            return
        for c in self.cards:
            if c.geo is None:
                self.msg(u"{0}: pick a title block whose drawing area can be read".format(c.num))
                return
            if not c.views:
                self.msg(u"{0} has no views. Add views or remove the sheet.".format(c.num or u"A sheet"))
                return
            bad = duplicate_checker(c)
            if any(bad(v) for v in c.views):
                self.msg(u"{0}: fix the detail numbers first".format(c.num))
                return
            if not c.existing:
                num = c.num.strip()
                if not num:
                    self.msg(u"Every new sheet needs a number")
                    return
                if any(ch in FORBIDDEN for ch in num + c.name):
                    self.msg(u"{0}: sheet numbers and names can't use {1}".format(num, u" ".join(FORBIDDEN)))
                    return
                if num.lower() in self.all_numbers(skip=c):
                    self.msg(u"Sheet number {0} is already used".format(num))
                    return
                c.num = num
                c.name = c.name.strip() or u"Unnamed"
        unfit = [(c, v) for c in self.cards for v in c.views if not v.fit]
        if not unfit:
            self._save_set()
            return
        one = len(unfit) == 1
        heading = u"{0} {1} fit".format(bd.plural(len(unfit), u"view"), u"doesn't" if one else u"don't")
        text = (u"{0} the drawing area of {1} sheet or {2} another view. "
                u"If you save, {3} will be placed exactly where {3} {4} now, "
                u"so {3} may stick out of the title block or cover other views.\n\n"
                u"Save the sheet anyway?").format(
            u"It doesn't fit" if one else u"They don't fit", u"its" if one else u"their",
            u"overlaps" if one else u"overlap", u"it" if one else u"they", u"sits" if one else u"sit")
        details = u"\n".join(u"{0}: {1}  ({2:.0f} \u00D7 {3:.0f} mm)".format(c.num, v.info.name, v.w, v.h)
                              for c, v in unfit)

        def job(uiapp):
            return bd.confirm(text, TITLE, heading=heading, details=details, default_yes=False)

        def done(ok):
            if ok:
                self._save_set()
            else:
                self.msg(UNFIT_MSG)
        self.api(job, done)

    def _save_set(self):
        for c in self.cards:
            for v in c.views:
                if not v.pin:
                    pin_here(v)
        self.sets.append(list(self.cards))
        self.cards = []
        self.act = -1
        self.sel_block = None
        self.msg()
        self.render()

    def edit_set(self, index):
        if self.cards:
            self.msg(u"Save or clear the sheets on the board first")
            return
        self.cards = self.sets.pop(index)
        self.act = 0
        self.relayout()
        self.render()

    def delete_set(self, index):
        del self.sets[index]
        self.render()

    def render_sets(self):
        self.pnlSets.Children.Clear()
        if not self.sets:
            t = TextBlock()
            t.Text = u"No sets yet. Arrange the sheets and click Save Sheet."
            t.Foreground = self.br("SubtextBrush")
            t.TextWrapping = TextWrapping.Wrap
            self.pnlSets.Children.Add(t)
            self.txtSetInfo.Text = u""
            return
        n_sheets = sum(len(st) for st in self.sets)
        n_views = sum(len(c.views) for st in self.sets for c in st)
        self.txtSetInfo.Text = u"{0}  \u00b7  {1}  \u00b7  {2}".format(
            bd.plural(len(self.sets), u"set"), bd.plural(n_sheets, u"sheet"), bd.plural(n_views, u"view"))
        for k, st in enumerate(self.sets):
            card = Border()
            card.Background = self.br("SurfaceBrush")
            card.BorderBrush = self.br("MutedBrush")
            card.BorderThickness = Thickness(1)
            card.CornerRadius = CornerRadius(6)
            card.Padding = Thickness(10, 6, 6, 8)
            card.Margin = Thickness(0, 0, 0, 8)
            sp = StackPanel()
            head = DockPanel()
            dl = self.icon_button(GLYPH_CLOSE, u"Delete this set")
            dl.Click += (lambda idx: (lambda s, a: self.delete_set(idx)))(k)
            DockPanel.SetDock(dl, Dock.Right)
            head.Children.Add(dl)
            ed = Button()
            ed.Style = self.br("GhostBtn")
            ed.Content = u"Edit"
            ed.Margin = Thickness(0, 0, 8, 0)
            ed.VerticalAlignment = VerticalAlignment.Center
            ed.ToolTip = u"Bring this set back to the board"
            ed.Click += (lambda idx: (lambda s, a: self.edit_set(idx)))(k)
            DockPanel.SetDock(ed, Dock.Right)
            head.Children.Add(ed)
            t = TextBlock()
            t.Text = u"Set {0}".format(k + 1)
            t.FontWeight = FontWeights.SemiBold
            t.Foreground = self.br("TextBrush")
            t.VerticalAlignment = VerticalAlignment.Center
            head.Children.Add(t)
            sp.Children.Add(head)
            for c in st:
                row = TextBlock()
                row.Text = u"{0}  {1}  \u00b7  {2}".format(c.num, c.name, bd.plural(len(c.views), u"view"))
                row.FontSize = 11
                row.Margin = Thickness(0, 3, 0, 0)
                row.Foreground = self.br("SubtextBrush")
                row.TextTrimming = TextTrimming.CharacterEllipsis
                row.ToolTip = u"\n".join(u"{0}  {1}".format(v.det, v.info.name) for v in c.views)
                sp.Children.Add(row)
            card.Child = sp
            self.pnlSets.Children.Add(card)

    def on_place(self, s, e):
        if not self.sets:
            self.msg(u"Click Save Sheet first")
            return
        cards = [c for st in self.sets for c in st]
        n_views = sum(len(c.views) for c in cards)
        n_new = len([c for c in cards if not c.existing])
        lines = []
        for k, st in enumerate(self.sets):
            lines.append(u"Set {0}".format(k + 1))
            for c in st:
                lines.append(u"   {0} {1} ({2})".format(c.num, c.name, u"existing" if c.existing else u"new"))
                for v in c.views:
                    lines.append(u"      {0}  {1}{2}".format(v.det, v.info.name, u"  (doesn't fit)" if not v.fit else u""))
        note = u""
        if self.cards:
            note = u"\n\nThe {0} on the board {1} not saved as a set and won't be placed.".format(
                bd.plural(len(self.cards), u"sheet"), u"is" if len(self.cards) == 1 else u"are")
        text = u"{0} will be created. Each view goes where you arranged it, with its detail number.{1}".format(
            bd.plural(n_new, u"new sheet"), note)
        heading = u"Place {0} on {1}?".format(bd.plural(n_views, u"view"), bd.plural(len(cards), u"sheet"))
        sets = list(self.sets)

        def job(uiapp):
            if not bd.confirm(text, TITLE, heading=heading, details=u"\n".join(lines)):
                return None
            try:
                report = place(sets)
            except Exception:
                import traceback
                bd.alert(u"Nothing was changed.", TITLE, heading=u"Placing the views failed",
                         details=traceback.format_exc())
                return None
            details = list(report["sheets"])
            if report["problems"]:
                details += [u"", u"Not placed or changed:"] + report["problems"]
            bd.alert(u"{0} on {1}.".format(bd.plural(report["views"], u"view"),
                                            bd.plural(len(report["sheets"]), u"sheet")),
                     TITLE, heading=u"Views placed" if not report["problems"] else u"Views placed, with some problems",
                     details=u"\n".join(details))
            self.reload_project()
            return report

        def done(report):
            if report is None:
                return
            self.sets = [st for st in self.sets if st not in sets]
            self.msg()
            self.render()
        self.api(job, done)

    # ---------------------------------------------------------------- keeping up with the model
    def on_doc_changed(self, sender, args):
        try:
            if not args.GetDocument().Equals(doc):
                return
            self.dirty = True
            for eid in list(args.GetModifiedElementIds()) + list(args.GetDeletedElementIds()):
                self.changed_ids.add(bd.eid_int(eid))
        except Exception:
            pass

    def on_doc_closing(self, sender, args):
        try:
            if args.Document.Equals(doc):
                self.win.Close()
        except Exception:
            pass

    def on_activated(self, s, e):
        if self.dirty:
            self.refresh_now()

    def refresh_now(self):
        self.api(lambda uiapp: self.reload_project(), lambda r: self.render())

    def reload_project(self):
        """Read views, sheets and title blocks again (API context). Sizes
        already read are kept unless the view itself changed."""
        changed = self.changed_ids
        self.changed_ids = set()
        self.dirty = False
        old = self.views_by_id
        views = collect_views()
        for v in views:
            o = old.get(v.vid)
            if o is not None and o.known and v.vid not in changed:
                v.w, v.h = o.w, o.h
        self.views = views
        self.views_by_id = dict((v.vid, v) for v in views)
        self.sheets, self.sheet_numbers = collect_sheets()
        self.title_blocks = collect_title_blocks()
        for c in self.cards + [c for st in self.sets for c in st]:
            if c.existing and c.geo is not None:
                sheet = doc.GetElement(bd.to_eid(c.sheet_id))
                if isinstance(sheet, ViewSheet):
                    c.occ = existing_occupants(sheet, c.geo)
        self.busy = True
        keep = self.cmbType.SelectedItem.Content if self.cmbType.SelectedItem is not None else None
        self.cmbType.Items.Clear()
        for label in [u"All view types"] + sorted(set(v.vtype for v in self.views)):
            item = ComboBoxItem()
            item.Content = label
            self.cmbType.Items.Add(item)
            if label == keep:
                self.cmbType.SelectedItem = item
        if self.cmbType.SelectedItem is None:
            self.cmbType.SelectedIndex = 0
        self.busy = False
        self.fill_tb_combo()
        self._list_key = None
        self._existing_key = None
        self.relayout()
        self.restart_reader()

    # ---------------------------------------------------------------- opening views
    def on_list_double(self, s, e):
        item = ancestor(e.OriginalSource, ListBoxItem)
        if item is None:
            return
        vid = int(item.Tag)
        e.Handled = True

        def job(uiapp):
            uid = uiapp.ActiveUIDocument
            if uid is None or not uid.Document.Equals(doc):
                return u"Switch to {0} in Revit to open its views".format(doc.Title)
            view = doc.GetElement(bd.to_eid(vid))
            if view is None:
                return u"That view no longer exists"
            uid.RequestViewChange(view)
            return u""
        self.api(job, lambda m: self.msg(m), wait=False)

    # ---------------------------------------------------------------- render
    def render(self):
        self.render_views()
        self.fill_existing_combo()
        self.render_tabs()
        self.render_editor()
        self.render_sets()

    def show(self, queue, event):
        self.queue = queue
        self.event = event
        self.win.Title = u"{0}  -  {1}".format(TITLE, doc.Title)

        def _visible(s, e):
            TLOG.step(u"WINDOW VISIBLE - total from script start", _T_START)
            self.start_reader()
        self.win.ContentRendered += _visible
        self.win.Activated += self.on_activated
        app = __revit__.Application
        self._on_changed = EventHandler[DocumentChangedEventArgs](self.on_doc_changed)
        self._on_closing = EventHandler[DocumentClosingEventArgs](self.on_doc_closing)
        app.DocumentChanged += self._on_changed
        app.DocumentClosing += self._on_closing
        try:
            WindowInteropHelper(self.win).Owner = __revit__.MainWindowHandle
        except Exception:
            pass
        envvars.set_pyrevit_env_var(ENV_WINDOW, self.win)
        self.win.Show()


# =============================================================================
# PLACING
# =============================================================================
def place(sets):
    report = {"sheets": [], "views": 0, "problems": []}
    log = bd.FailureLog()

    def action():
        for st in sets:
            for c in st:
                if c.existing:
                    sheet = doc.GetElement(bd.to_eid(c.sheet_id))
                    if not isinstance(sheet, ViewSheet):
                        report["problems"].append(u"{0}: the sheet no longer exists, its views were skipped".format(c.num))
                        continue
                else:
                    sheet = ViewSheet.Create(doc, bd.to_eid(c.tb_id))
                    try:
                        sheet.SheetNumber = c.num
                    except Exception:
                        report["problems"].append(u"{0}: number already used, Revit kept {1}".format(
                            c.num, sheet.SheetNumber))
                    sheet.Name = c.name
                count = 0
                made = []
                for e in c.views:
                    vid = bd.to_eid(e.info.vid)
                    try:
                        if not Viewport.CanAddViewToSheet(doc, sheet.Id, vid):
                            report["problems"].append(u"{0}: {1} can't be placed (it may already be on a sheet)".format(
                                sheet.SheetNumber, e.info.name))
                            continue
                        point = c.geo.to_sheet(e.x + e.w / 2.0, e.y + e.h / 2.0)
                        vp = Viewport.Create(doc, sheet.Id, vid, point)
                        made.append((vp, e))
                        count += 1
                        if e.det:
                            p = vp.get_Parameter(BuiltInParameter.VIEWPORT_DETAIL_NUMBER)
                            try:
                                if p is not None and not p.IsReadOnly:
                                    p.Set(e.det)
                            except Exception:
                                report["problems"].append(u"{0}: detail number {1} for {2} is taken".format(
                                    sheet.SheetNumber, e.det, e.info.name))
                    except Exception as ex:
                        report["problems"].append(u"{0}: {1} - {2}".format(sheet.SheetNumber, e.info.name, ex))
                try:
                    doc.Regenerate()
                    TLOG.write(u"-- placed on {0}: estimated size vs real viewport box (mm)".format(sheet.SheetNumber))
                    for vp, e in made:
                        o = vp.GetBoxOutline()
                        rw = (o.MaximumPoint.X - o.MinimumPoint.X) * MM
                        rh = (o.MaximumPoint.Y - o.MinimumPoint.Y) * MM
                        TLOG.write(u"   {0:>7.1f} x {1:<7.1f} est   {2:>7.1f} x {3:<7.1f} real   diff {4:+.1f} / {5:+.1f}   {6} ({7})".format(
                            e.w, e.h, rw, rh, rw - e.w, rh - e.h, e.info.name,
                            u"crop {0:.0f} x {1:.0f}".format(*e.info.crop) if e.info.crop else u"no crop"))
                except Exception as ex:
                    TLOG.write(u"   size check failed: {0}".format(ex))
                report["views"] += count
                report["sheets"].append(u"{0} - {1}: {2}{3}".format(
                    sheet.SheetNumber, sheet.Name, bd.plural(count, u"view"),
                    u"" if c.existing else u" (new sheet)"))

    bd.run_transaction(doc, TITLE, action, failure_log=log)
    return report


def main():
    if doc.IsFamilyDocument:
        bd.alert(u"Open a project, not a family.", TITLE, exit=True)

    # one window at a time: bring the open one to the front
    existing = envvars.get_pyrevit_env_var(ENV_WINDOW)
    if existing is not None:
        try:
            if existing.IsLoaded:
                if existing.WindowState == System_WindowState().Minimized:
                    existing.WindowState = System_WindowState().Normal
                existing.Activate()
                return
        except Exception:
            pass
        envvars.set_pyrevit_env_var(ENV_WINDOW, None)

    # a fresh queue each run (an old one may belong to an engine pyRevit has
    # since reloaded); kept in env vars so it outlives this script
    queue = ApiQueue()
    event = ExternalEvent.Create(queue)
    envvars.set_pyrevit_env_var(ENV_HANDLER, queue)
    envvars.set_pyrevit_env_var(ENV_EVENT, event)

    ui = PlaceViewsWindow()
    ui.show(queue, event)


def System_WindowState():
    from System.Windows import WindowState
    return WindowState


main()
