# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Draws a rectangular guard railing - or a wrap of walls - around each column you pick from a linked model, set out from the column faces by the distance you choose.
Railings and walls are made in your model on the level of the open plan view. A preview shows how they will sit around the column.
__________________________________________________
How-to:

-> Open the plan view of the level you want the guards on
-> Click on the button
-> Choose Railings or Walls at the top
-> Choose a type, the offsets (mm) and the direction - the preview shows the result
-> Click Select Columns and pick columns in the link
-> Click Finish to create the railings or walls
__________________________________________________
Author: Mohamed Bedair"""

import clr
import math

clr.AddReference('RevitAPI')
clr.AddReference('RevitAPIUI')
clr.AddReference('PresentationCore')
clr.AddReference('PresentationFramework')
clr.AddReference('WindowsBase')
clr.AddReference('System.Xml')

from Autodesk.Revit.DB import (Level, FilteredElementCollector,
                               BuiltInParameter, BuiltInCategory, Options,
                               ViewDetailLevel, GeometryInstance, Solid,
                               CurveLoop, Line, Transaction, Transform, XYZ,
                               RevitLinkInstance, TransactionStatus,
                               SubTransaction, Wall, WallType, WallKind,
                               FillPatternTarget)
from Autodesk.Revit.DB.Architecture import Railing, RailingType
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

from System import EventHandler, TimeSpan
from System.Windows import RoutedEventHandler, Visibility
from System.Windows.Controls import (ListBoxItem, TextChangedEventHandler,
                                     SelectionChangedEventHandler, Canvas,
                                     TextBlock)
from System.Windows.Media import (PointCollection, DoubleCollection,
                                  GeometryGroup, RectangleGeometry, FillRule)
from System.Windows.Shapes import Polygon, Polyline, Line as WpfLine, Ellipse, Rectangle
from System.Windows import Point as WpfPoint, Size, Rect
from System.Windows.Threading import Dispatcher, DispatcherFrame, DispatcherTimer

from pyrevit import forms
import bd_core as bd
import bd_ui

doc   = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument

# ─── Constants ────────────────────────────────────────────────────────────────

# Preview: a sample column, drawn before any column is picked.
SAMPLE_COLUMN_MM = (600.0, 400.0)

# Side check: a straight test railing this long, and how far its material has
# to sit off the line to count as one side rather than centred on it.
PROBE_LENGTH_MM = 1000.0
PROBE_SIDE_TOL_MM = 2.0

# Revit rejects sketch curves shorter than roughly 1/256 ft (~1.2 mm).
SHORT_CURVE_FT = 1.0 / 256.0

# A footprint rectangle smaller than this is treated as garbage geometry.
MIN_SIDE_FT = 50.0 / 304.8          # 50 mm

# If the oriented rectangle is more than this many times the bounding box
# plan size, the extraction picked up joined geometry - fall back.
BBOX_SANITY_RATIO = 1.25

# Railing.Create refuses some levels outright and returns None without
# throwing. When the view level is refused, optionally walk to nearby levels
# and compensate with Base Offset. Every fallback is reported, never silent.
ALLOW_LEVEL_FALLBACK = True
LEVEL_FALLBACK_LIMIT = 4

COLUMN_CATEGORIES = [int(BuiltInCategory.OST_StructuralColumns),
                     int(BuiltInCategory.OST_Columns)]

# Walls go up to the level above the view's level; with no level above they
# get this unconnected height.
DEFAULT_WALL_HEIGHT_MM = 3000.0

# Preview hatching: drafting patterns are sized for paper, so they are drawn
# at this many preview pixels per paper mm; model patterns at their real size.
# Hatch lines are never closer than MIN_HATCH_PX.
PAPER_PX_PER_MM = 2.0
MIN_HATCH_PX = 3.0
MAX_HATCH_LINES = 400

# Balusters are read from a test railing around the sample loop, once the
# inputs have been still for this long (typing in the offset box stays smooth).
BALUSTER_DELAY_MS = 350

# Remembers Railings / Walls for the rest of the Revit session.
MODE_KEY = "BD_COLUMN_GUARD_MODE"
TITLE = "Column Guard Generator"

PROGRESS_THRESHOLD = 10   # show a progress bar above this many columns
MAX_REPORT_ITEMS = 10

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


# ─── Reporting ────────────────────────────────────────────────────────────────


def notify(title, message, heading=None, details=None):
    """Revit TaskDialog. details go in its expandable 'Show details' part."""
    try:
        bd.alert(message, title, heading=heading, details=details)
    except Exception:
        pass


# ─── Compatibility Helpers ────────────────────────────────────────────────────


eid_value = bd.eid_int


element_name = bd.element_name


# ─── Railing Type Collection ──────────────────────────────────────────────────

# Category filter as well as class: OfClass alone can return rail types that
# Railing.Create silently refuses.
all_rail_types = (FilteredElementCollector(doc)
                  .OfCategory(BuiltInCategory.OST_StairsRailing)
                  .OfClass(RailingType)
                  .ToElements())

rail_dict_name_id = {}
for rail in all_rail_types:
    rail_name = element_name(rail)
    if not rail_name:
        continue
    if rail_name in rail_dict_name_id:
        rail_name = "{} [{}]".format(rail_name, eid_value(rail.Id))
    rail_dict_name_id[rail_name] = rail.Id

all_rail_names = sorted(rail_dict_name_id.keys())

# ─── Wall Type Collection ─────────────────────────────────────────────────────

# Basic and stacked walls; curtain walls make no sense as a column wrap.
wall_dict_name_id = {}
for wall_type in FilteredElementCollector(doc).OfClass(WallType).ToElements():
    try:
        if wall_type.Kind not in (WallKind.Basic, WallKind.Stacked):
            continue
    except Exception:
        continue
    wall_name = element_name(wall_type)
    if not wall_name:
        continue
    if wall_name in wall_dict_name_id:
        wall_name = "{} [{}]".format(wall_name, eid_value(wall_type.Id))
    wall_dict_name_id[wall_name] = wall_type.Id

all_wall_names = sorted(wall_dict_name_id.keys())


def wall_width_ft(wall_type_id):
    """Thickness of a wall type, or 200 mm when Revit can't tell."""
    try:
        width = doc.GetElement(wall_type_id).Width
        if width and width > 0:
            return width
    except Exception:
        pass
    return bd.mm_to_ft(200.0)


_layer_cache = {}


def _cut_pattern(material_id):
    """Hatch of a material's cut pattern for the preview:
    {"solid": True}, {"grids": [...], "model": bool} or None."""
    try:
        material = doc.GetElement(material_id)
    except Exception:
        material = None
    if material is None:
        return None
    pattern_id = None
    for attr in ("CutForegroundPatternId", "CutBackgroundPatternId"):
        try:
            candidate = getattr(material, attr)
        except Exception:
            continue
        if bd.is_valid_eid(candidate):
            pattern_id = candidate
            break
    if pattern_id is None:
        return None
    try:
        pattern = doc.GetElement(pattern_id).GetFillPattern()
    except Exception:
        return None
    if pattern.IsSolidFill:
        return {"solid": True}
    grids = []
    try:
        for grid in pattern.GetFillGrids():
            try:
                dashes = [abs(v) for v in grid.GetSegments()]
            except Exception:
                dashes = []
            if grid.Offset > 1.0e-9:
                grids.append({"angle": grid.Angle, "offset_ft": grid.Offset,
                              "dashes_ft": dashes})
    except Exception:
        return None
    if not grids:
        return None
    return {"grids": grids, "model": pattern.Target == FillPatternTarget.Model}


def wall_layers(wall_type_id):
    """
    Layers of a wall type, exterior first: [{"width_mm", "hatch"}].
    Stacked walls and types without a structure give one plain layer of the
    full thickness.
    """
    key = eid_value(wall_type_id)
    if key in _layer_cache:
        return _layer_cache[key]

    layers = []
    try:
        structure = doc.GetElement(wall_type_id).GetCompoundStructure()
    except Exception:
        structure = None
    if structure is not None:
        try:
            for layer in structure.GetLayers():
                width = layer.Width
                if width <= 1.0e-9:
                    continue          # membranes have no thickness to draw
                layers.append({"width_mm": bd.ft_to_mm(width),
                               "hatch": _cut_pattern(layer.MaterialId)})
        except Exception:
            layers = []
    if not layers:
        layers = [{"width_mm": bd.ft_to_mm(wall_width_ft(wall_type_id)),
                   "hatch": None}]
    _layer_cache[key] = layers
    return layers

# ─── IBM Carbon WPF UI ────────────────────────────────────────────────────────

# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)


def mm_text(value):
    """1250 -> u"1,250", 12.5 -> u"12.5"."""
    if abs(value - round(value)) < 0.05:
        return u"{0:,}".format(int(round(value)))
    return u"{0:,.1f}".format(value)


def draw_loop_preview(win, canvas, offset_mm, side, layers=None, balusters=None):
    """
    Plan preview around the sample column.

    Railings (wall_mm None): the railing path as one line (the column faces
    pushed out by offset_mm, as build_footprint does), with ticks on the side
    the rail sits on ("outer" / "inner"; anything else draws no ticks).

    Walls (layers = wall_layers(...), exterior first): the wall's layers as
    yellow lines, each filled with its material's cut pattern in faint grey,
    the inner face offset_mm from the column. The exterior face ("outer" /
    "inner") gets the heavier line. Both show the path direction.

    balusters (railings): [(x_mm, y_mm)] around the sample column's centre,
    drawn as dots snapped onto the railing line. Without them the corner
    points are drawn instead.
    """
    canvas.Children.Clear()
    accent = win.FindResource("AccentBrush")
    text_brush = win.FindResource("TextBrush")
    sub_brush = win.FindResource("SubtextBrush")
    column_brush = bd.brush("#8D8D8D")

    col_w, col_d = SAMPLE_COLUMN_MM
    wall_mm = sum(l["width_mm"] for l in layers) if layers else None
    thick = wall_mm or 0.0
    line_off = offset_mm + thick / 2.0           # where the path / centreline runs
    out_w = col_w + 2.0 * (offset_mm + thick)
    out_d = col_d + 2.0 * (offset_mm + thick)
    width, height = canvas.Width, canvas.Height
    scale = min((width - 90.0) / out_w, (height - 70.0) / out_d)
    cx, cy = width / 2.0, height / 2.0 + 6.0

    def box(w, d):
        return (cx - w * scale / 2.0, cy - d * scale / 2.0,
                cx + w * scale / 2.0, cy + d * scale / 2.0)

    def seg(x1, y1, x2, y2, brush, thickness):
        shape = WpfLine()
        shape.X1, shape.Y1, shape.X2, shape.Y2 = x1, y1, x2, y2
        shape.Stroke = brush
        shape.StrokeThickness = thickness
        canvas.Children.Add(shape)

    def rect(b, fill=None, stroke=None, thickness=0.0):
        shape = Rectangle()
        shape.Width, shape.Height = b[2] - b[0], b[3] - b[1]
        if fill is not None:
            shape.Fill = fill
        if stroke is not None:
            shape.Stroke = stroke
            shape.StrokeThickness = thickness
        Canvas.SetLeft(shape, b[0])
        Canvas.SetTop(shape, b[1])
        canvas.Children.Add(shape)

    def label(text, x, y, brush, align):
        block = TextBlock()
        block.Text = text
        block.FontSize = 11
        block.Foreground = brush
        block.Measure(Size(1000.0, 1000.0))
        w, h = block.DesiredSize.Width, block.DesiredSize.Height
        left = {"center": x - w / 2.0, "right": x - w, "left": x}[align]
        Canvas.SetLeft(block, left)
        Canvas.SetTop(block, y - h / 2.0)
        canvas.Children.Add(block)

    column_box = box(col_w, col_d)
    inner_box = box(col_w + 2.0 * offset_mm, col_d + 2.0 * offset_mm)
    outer_box = box(out_w, out_d)
    path_box = box(col_w + 2.0 * line_off, col_d + 2.0 * line_off)

    if wall_mm:
        rect(column_box, fill=column_brush)
        hatch_brush = bd.brush("#555555")
        solid_brush = bd.brush("#262626")

        # Layers from the column side outward: the exterior layer is outermost
        # when the exterior faces out, innermost when it faces the column.
        ordered = list(layers) if side == "inner" else list(reversed(layers))
        boxes = []
        reach = offset_mm
        for layer in ordered:
            a = box(col_w + 2.0 * reach, col_d + 2.0 * reach)
            reach += layer["width_mm"]
            b = box(col_w + 2.0 * reach, col_d + 2.0 * reach)
            boxes.append((a, b, layer))

        for a, b, layer in boxes:
            ring = GeometryGroup()
            ring.FillRule = FillRule.EvenOdd
            ring.Children.Add(RectangleGeometry(Rect(b[0], b[1], b[2] - b[0], b[3] - b[1])))
            ring.Children.Add(RectangleGeometry(Rect(a[0], a[1], a[2] - a[0], a[3] - a[1])))
            hatch = layer.get("hatch")
            if not hatch:
                continue
            holder = Canvas()
            holder.Clip = ring
            if hatch.get("solid"):
                fill = Rectangle()
                fill.Width, fill.Height = b[2] - b[0], b[3] - b[1]
                fill.Fill = solid_brush
                Canvas.SetLeft(fill, b[0])
                Canvas.SetTop(fill, b[1])
                holder.Children.Add(fill)
            else:
                px_per_ft = (scale if hatch.get("model") else PAPER_PX_PER_MM) * 304.8
                corners = ((b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3]))
                span = math.hypot(b[2] - b[0], b[3] - b[1])
                drawn = 0
                for grid in hatch["grids"]:
                    gap = max(grid["offset_ft"] * px_per_ft, MIN_HATCH_PX)
                    angle = -grid["angle"]              # canvas Y points down
                    ux, uy = math.cos(angle), math.sin(angle)
                    nx, ny = -uy, ux
                    proj = [x * nx + y * ny for x, y in corners]
                    first = int(math.floor(min(proj) / gap))
                    last = int(math.ceil(max(proj) / gap))
                    dashes = None
                    if grid["dashes_ft"]:
                        dashes = DoubleCollection()
                        for value in grid["dashes_ft"]:
                            dashes.Add(max(value * px_per_ft, 1.0) / 0.8)
                    for k in range(first, last + 1):
                        if drawn >= MAX_HATCH_LINES:
                            break
                        mx, my = nx * k * gap, ny * k * gap
                        # centre the line on the ring's middle along its direction
                        cxr, cyr = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
                        t0 = (cxr - mx) * ux + (cyr - my) * uy
                        px, py = mx + ux * t0, my + uy * t0
                        shape = WpfLine()
                        shape.X1, shape.Y1 = px - ux * span, py - uy * span
                        shape.X2, shape.Y2 = px + ux * span, py + uy * span
                        shape.Stroke = hatch_brush
                        shape.StrokeThickness = 0.8
                        if dashes is not None:
                            shape.StrokeDashArray = dashes
                        holder.Children.Add(shape)
                        drawn += 1
            canvas.Children.Add(holder)

        # Layer lines; the exterior face is drawn heavier.
        outer_face = boxes[-1][1]
        inner_face = boxes[0][0]
        for a, b, layer in boxes:
            rect(a, stroke=accent, thickness=1.0)
        rect(outer_face, stroke=accent, thickness=1.0)
        exterior = outer_face if side != "inner" else inner_face
        if side in ("outer", "inner"):
            rect(exterior, stroke=accent, thickness=2.2)
    else:
        rect(column_box, fill=column_brush)
        path = Polygon()
        points = PointCollection()
        x0, y0, x1, y1 = path_box
        for x, y in ((x0, y1), (x1, y1), (x1, y0), (x0, y0)):
            points.Add(WpfPoint(x, y))
        path.Points = points
        path.Stroke = accent
        path.StrokeThickness = 2.5
        canvas.Children.Add(path)

        sign = {"outer": 1.0, "inner": -1.0}.get(side, 0.0)
        if sign:
            tick = 6.0 * sign
            for i in range(1, 6):
                x = x0 + (x1 - x0) * i / 6.0
                seg(x, y0, x, y0 - tick, accent, 1.4)
                seg(x, y1, x, y1 + tick, accent, 1.4)
            for i in range(1, 4):
                y = y0 + (y1 - y0) * i / 4.0
                seg(x0, y, x0 - tick, y, accent, 1.4)
                seg(x1, y, x1 + tick, y, accent, 1.4)

    def dot(x, y, size):
        mark = Ellipse()
        mark.Width = mark.Height = size
        mark.Fill = text_brush
        Canvas.SetLeft(mark, x - size / 2.0)
        Canvas.SetTop(mark, y - size / 2.0)
        canvas.Children.Add(mark)

    x0, y0, x1, y1 = path_box
    if not wall_mm and balusters:
        # Balusters and posts, each snapped to the nearest side of the line.
        hx = col_w / 2.0 + line_off
        hy = col_d / 2.0 + line_off
        for bx, by in balusters:
            sides = [(abs(by + hy), (max(-hx, min(hx, bx)), -hy)),
                     (abs(by - hy), (max(-hx, min(hx, bx)), hy)),
                     (abs(bx + hx), (-hx, max(-hy, min(hy, by)))),
                     (abs(bx - hx), (hx, max(-hy, min(hy, by))))]
            sx, sy = min(sides, key=lambda item: item[0])[1]
            dot(cx + sx * scale, cy - sy * scale, 5.0)
    else:
        # Corner points of the path / wall centreline
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            dot(x, y, 6.0)

    # Path direction: the loop is built counter-clockwise in plan, so the
    # bottom side runs left to right.
    arrow = Polyline()
    arrow_points = PointCollection()
    for x, y in ((cx - 6.0, y1 - 5.0), (cx + 5.0, y1), (cx - 6.0, y1 + 5.0)):
        arrow_points.Add(WpfPoint(x, y))
    arrow.Points = arrow_points
    arrow.Stroke = text_brush
    arrow.StrokeThickness = 1.5
    canvas.Children.Add(arrow)

    # Face offset dimension: column face to the path / the wall's inner face
    face_y = path_box[3] if not wall_mm else inner_box[3]
    if offset_mm > 0.0 and (face_y - column_box[3]) > 4.0:
        dx = column_box[2] - 14.0
        seg(dx, column_box[3], dx, face_y, sub_brush, 1.0)
        seg(dx - 4.0, column_box[3] + 4.0, dx + 4.0, column_box[3] - 4.0, sub_brush, 1.3)
        seg(dx - 4.0, face_y + 4.0, dx + 4.0, face_y - 4.0, sub_brush, 1.3)
        label(u"{} mm".format(mm_text(offset_mm)), dx - 6.0,
              (column_box[3] + face_y) / 2.0, sub_brush, "right")

    top_box = outer_box if wall_mm else path_box
    label(u"{} \u00d7 {} mm".format(mm_text((top_box[2] - top_box[0]) / scale),
                                    mm_text((top_box[3] - top_box[1]) / scale)),
          cx, top_box[1] - 14.0, accent, "center")


def show_picker(rail_names, wall_names):
    """
    The railing / wall picker with a live preview.

    Returns {"mode": "railings" | "walls", "name", "offset_mm",
    "base_offset_mm", "flip"}, or None when cancelled.
    """
    win = bd.load_window(__file__)

    mode_rail       = win.FindName("ModeRailings")
    mode_wall       = win.FindName("ModeWalls")
    type_label      = win.FindName("TypeLabel")
    rail_list       = win.FindName("RailList")
    search_box      = win.FindName("SearchBox")
    placeholder     = win.FindName("Placeholder")
    selected_label  = win.FindName("SelectedLabel")
    offset_box      = win.FindName("OffsetBox")
    base_panel      = win.FindName("BasePanel")
    base_offset_box = win.FindName("BaseOffsetBox")
    direction_label = win.FindName("DirectionLabel")
    normal_toggle   = win.FindName("NormalToggle")
    flip_toggle     = win.FindName("FlipToggle")
    error_label     = win.FindName("ErrorLabel")
    ok_btn          = win.FindName("OkBtn")
    cancel_btn      = win.FindName("CancelBtn")
    canvas          = win.FindName("PreviewCanvas")
    txt_title       = win.FindName("TxtPreviewTitle")
    txt_loop        = win.FindName("TxtLoop")
    txt_side        = win.FindName("TxtSide")
    txt_sample      = win.FindName("TxtSample")

    state = {"result": None, "offset": 0.0, "mode": "railings"}
    frame = DispatcherFrame()

    # Reading balusters means building a test railing, so it waits until the
    # inputs have been still for BALUSTER_DELAY_MS.
    baluster_timer = DispatcherTimer()
    baluster_timer.Interval = TimeSpan.FromMilliseconds(BALUSTER_DELAY_MS)

    txt_sample.Text = (u"Sample {} \u00d7 {} mm column - your columns are picked "
                       u"next. Rotated columns get a loop turned with "
                       u"them.".format(mm_text(SAMPLE_COLUMN_MM[0]),
                                       mm_text(SAMPLE_COLUMN_MM[1])))

    def walls():
        return state["mode"] == "walls"

    def names():
        return wall_names if walls() else rail_names

    def type_id(name):
        lookup = wall_dict_name_id if walls() else rail_dict_name_id
        return lookup.get(name)

    def selected_name():
        name = selected_label.Text
        return None if name in (None, u"", "None") else name

    # ── List ───────────────────────────────────────────────────────────────────
    def populate(filter_text=""):
        rail_list.Items.Clear()
        for name in names():
            if filter_text.lower() in name.lower():
                item = ListBoxItem()
                item.Content = name
                rail_list.Items.Add(item)

    # ── Numbers (mm) ───────────────────────────────────────────────────────────
    def read_number(textbox, label, allow_negative):
        raw = (textbox.Text or u"").strip()
        if not raw:
            return 0.0, None
        value = bd.parse_mm(raw, allow_negative=True)
        if value is None:
            return None, "{} must be a number (mm).".format(label)
        if value < 0 and not allow_negative:
            return None, "{} must be zero or positive.".format(label)
        return value, None

    # ── Preview ────────────────────────────────────────────────────────────────
    def refresh_preview():
        offset_mm, err = read_number(offset_box, "Face offset", False)
        if err is None:
            state["offset"] = offset_mm
        offset_mm = state["offset"]
        flipped = bool(flip_toggle.IsChecked)
        name = selected_name()
        tid = type_id(name) if name else None

        side, thick_mm, layers = None, None, None
        balusters, baluster_state = None, None
        if walls():
            layers = (wall_layers(tid) if tid is not None
                      else [{"width_mm": 200.0, "hatch": None}])
            thick_mm = sum(l["width_mm"] for l in layers)
            sides = probe_wall_side(tid) if tid is not None else None
        else:
            sides = probe_rail_side(tid) if tid is not None else None
            if tid is not None:
                key = (eid_value(tid), round(offset_mm, 1), flipped)
                if key in _baluster_cache:
                    balusters = _baluster_cache[key]
                    baluster_state = "done" if balusters is not None else "failed"
                else:
                    baluster_state = "pending"
                    baluster_timer.Stop()
                    baluster_timer.Start()
        if sides is not None:
            side = sides["flipped" if flipped else "normal"]

        draw_loop_preview(win, canvas, offset_mm, side, layers, balusters)

        if walls():
            txt_title.Text = u"Wall around a column (plan)"
            txt_loop.Text = u"Wall {} mm thick, {} - {}.".format(
                mm_text(thick_mm), bd.plural(len(layers), u"layer"),
                u"inner face {} mm from every column face".format(mm_text(offset_mm))
                if offset_mm > 0 else u"against the column faces")
            if name is None:
                side_text = u"Pick a wall type to see which way its exterior faces"
            elif side == "outer":
                side_text = u"Exterior face outward (heavy yellow line)"
            elif side == "inner":
                side_text = u"Exterior face toward the column (heavy yellow line)"
            else:
                side_text = u"Exterior side could not be checked for this type"
            txt_side.Text = u"{} \u00b7 {}.".format(side_text, wall_height_text())
        else:
            txt_title.Text = u"Railing path around a column (plan)"
            loop_w = SAMPLE_COLUMN_MM[0] + 2.0 * offset_mm
            loop_d = SAMPLE_COLUMN_MM[1] + 2.0 * offset_mm
            txt_loop.Text = u"Rail loop {} \u00d7 {} mm - {}.".format(
                mm_text(loop_w), mm_text(loop_d),
                u"{} mm out from every column face".format(mm_text(offset_mm))
                if offset_mm > 0 else u"on the column faces")
            if baluster_state == "pending":
                txt_loop.Text += u" Reading balusters..."
            elif baluster_state == "done":
                txt_loop.Text += (u" {} (dots).".format(
                    bd.plural(len(balusters), u"baluster or post",
                              u"balusters and posts"))
                    if balusters else u" No balusters.")
            elif baluster_state == "failed":
                txt_loop.Text += u" Balusters could not be read for this type."
            base_mm, base_err = read_number(base_offset_box, "Base offset", True)
            base_text = (u"base offset {} mm from the level".format(mm_text(base_mm))
                         if base_err is None else u"base offset not a number yet")
            if name is None:
                side_text = u"Pick a railing type to see which side the rail sits on"
            elif side == "outer":
                side_text = u"Rail on the outer side of the line (ticks)"
            elif side == "inner":
                side_text = u"Rail on the inner side of the line (ticks)"
            elif side == "on":
                side_text = u"Rail centred on the line"
            else:
                side_text = u"Rail side could not be checked for this type"
            txt_side.Text = u"{} \u00b7 {}.".format(side_text, base_text)

    # ── Mode ───────────────────────────────────────────────────────────────────
    def apply_mode(mode):
        state["mode"] = mode
        bd_ui.set_session(MODE_KEY, mode)
        is_wall = mode == "walls"
        type_label.Text = "WALL TYPE" if is_wall else "RAILING TYPE"
        placeholder.Text = ("Filter wall types..." if is_wall
                            else "Filter railing types...")
        direction_label.Text = "WALL EXTERIOR" if is_wall else "RAILING DIRECTION"
        base_panel.IsEnabled = not is_wall
        base_panel.Opacity = 0.4 if is_wall else 1.0
        ok_btn.ToolTip = ("Pick columns, then walls are made around them" if is_wall
                          else "Pick columns, then railings are made around them")
        selected_label.Text = "None"
        ok_btn.IsEnabled = False
        error_label.Visibility = Visibility.Collapsed
        search_box.Text = ""
        populate()
        if not names():
            error_label.Text = ("No wall types found in this project." if is_wall
                                else "No railing types found in this project.")
            error_label.Visibility = Visibility.Visible
        refresh_preview()

    def on_mode(sender, args):
        apply_mode("walls" if mode_wall.IsChecked else "railings")

    # ── Search handler ─────────────────────────────────────────────────────────
    def on_search_changed(sender, args):
        txt = search_box.Text
        placeholder.Visibility = Visibility.Collapsed if txt else Visibility.Visible
        populate(txt)
        if selected_label.Text != "None":
            for item in rail_list.Items:
                if item.Content == selected_label.Text:
                    rail_list.SelectedItem = item
                    break

    search_box.TextChanged += TextChangedEventHandler(on_search_changed)

    # ── Selection handler ──────────────────────────────────────────────────────
    def on_selection_changed(sender, args):
        sel = rail_list.SelectedItem
        if sel is not None:
            selected_label.Text = sel.Content
            ok_btn.IsEnabled    = True
            refresh_preview()
        elif not search_box.Text:
            selected_label.Text = "None"
            ok_btn.IsEnabled    = False
            refresh_preview()

    rail_list.SelectionChanged += SelectionChangedEventHandler(on_selection_changed)

    def on_preview_input(sender, args):
        refresh_preview()

    offset_box.TextChanged      += TextChangedEventHandler(on_preview_input)
    base_offset_box.TextChanged += TextChangedEventHandler(on_preview_input)
    normal_toggle.Checked       += RoutedEventHandler(on_preview_input)
    flip_toggle.Checked         += RoutedEventHandler(on_preview_input)

    # ── Button handlers ────────────────────────────────────────────────────────
    def show_error(text):
        error_label.Text       = text
        error_label.Visibility = Visibility.Visible

    def on_ok(sender, args):
        offset_mm, err = read_number(offset_box, "Face offset", False)
        if err:
            show_error(err)
            return

        base_offset_mm = 0.0
        if not walls():
            base_offset_mm, err = read_number(base_offset_box, "Base offset", True)
            if err:
                show_error(err)
                return

        error_label.Visibility = Visibility.Collapsed
        state["result"] = {"mode": state["mode"],
                           "name": selected_label.Text,
                           "offset_mm": offset_mm,
                           "base_offset_mm": base_offset_mm,
                           "flip": bool(flip_toggle.IsChecked)}
        win.Close()

    def on_cancel(sender, args):
        win.Close()

    def on_baluster_tick(sender, args):
        baluster_timer.Stop()
        if walls():
            return
        name = selected_name()
        tid = type_id(name) if name else None
        if tid is None:
            return
        probe_balusters(tid, state["offset"], bool(flip_toggle.IsChecked))
        refresh_preview()

    baluster_timer.Tick += EventHandler(on_baluster_tick)

    def on_closed(sender, args):
        baluster_timer.Stop()
        frame.Continue = False

    ok_btn.Click     += RoutedEventHandler(on_ok)
    cancel_btn.Click += RoutedEventHandler(on_cancel)
    win.Closed       += EventHandler(on_closed)

    # Start in the mode used last in this session (Railings by default).
    start = "walls" if bd_ui.get_session(MODE_KEY) == "walls" else "railings"
    if start == "walls":
        mode_wall.IsChecked = True
    else:
        mode_rail.IsChecked = True
    apply_mode(start)
    mode_rail.Checked += RoutedEventHandler(on_mode)
    mode_wall.Checked += RoutedEventHandler(on_mode)

    win.Show()
    Dispatcher.PushFrame(frame)

    return state["result"]


# ─── Active View Level ────────────────────────────────────────────────────────


def get_view_level(view):
    """
    The level the railings will be hosted on. GenLevel first, then LevelId.
    Returns None for views that have no associated level (3D, drafting).
    """
    try:
        gen_level = view.GenLevel
        if gen_level is not None:
            return gen_level
    except Exception:
        pass

    try:
        level = doc.GetElement(view.LevelId)
        if isinstance(level, Level):
            return level
    except Exception:
        pass

    return None


def is_building_story(level):
    """
    Level-hosted sketch elements can be refused by non-story levels, and
    Railing.Create signals that by returning None rather than throwing.
    """
    try:
        param = level.get_Parameter(BuiltInParameter.LEVEL_IS_BUILDING_STORY)
        if param is None:
            return True
        return param.AsInteger() == 1
    except Exception:
        return True


active_view = doc.ActiveView
view_level  = get_view_level(active_view)

if view_level is None:
    notify("Column Guard Generator",
           "The active view has no associated level.\n\n"
           "Open a plan view and run again.")
    import sys; sys.exit()

view_level_name = element_name(view_level)
view_level_z    = view_level.Elevation

# ─── Selection Filter ─────────────────────────────────────────────────────────


class LinkedColumnFilter(ISelectionFilter):
    """Allows selection of structural or architectural columns from links."""

    def AllowElement(self, element):
        return isinstance(element, RevitLinkInstance)

    def AllowReference(self, reference, point):
        try:
            link_instance = doc.GetElement(reference.ElementId)
            if not isinstance(link_instance, RevitLinkInstance):
                return False
            linked_doc = link_instance.GetLinkDocument()
            if linked_doc is None:
                return False
            linked_element = linked_doc.GetElement(reference.LinkedElementId)
            if linked_element is None or linked_element.Category is None:
                return False
            return eid_value(linked_element.Category.Id) in COLUMN_CATEGORIES
        except Exception:
            return False


# ─── Geometry ─────────────────────────────────────────────────────────────────


def _collect_solids(geom_obj):
    """Recursively collect Solids, handling arbitrarily nested GeometryInstances."""
    solids = []
    if isinstance(geom_obj, Solid):
        if geom_obj.Volume > 1e-9:
            solids.append(geom_obj)
    elif isinstance(geom_obj, GeometryInstance):
        for child in geom_obj.GetInstanceGeometry():
            solids.extend(_collect_solids(child))
    return solids


def _solid_points(solid):
    """
    Every tessellated edge point of the solid. Works for planar, curved and
    mixed geometry alike - no face hunting, no normal tests, no edge loops.
    """
    pts = []
    try:
        for edge in solid.Edges:
            for p in edge.Tessellate():
                pts.append(p)
    except Exception:
        pass
    return pts


def _get_solids(column):
    options = Options()
    options.ComputeReferences = False
    options.DetailLevel       = ViewDetailLevel.Fine

    geom_element = column.get_Geometry(options)
    if geom_element is None:
        return []

    solids = []
    for geom_obj in geom_element:
        solids.extend(_collect_solids(geom_obj))
    return solids


def get_instance_transform(column):
    """The column's own coordinate system. Identity for in-place families."""
    try:
        tf = column.GetTransform()
        if tf is not None:
            return tf
    except Exception:
        pass
    return Transform.Identity


def oriented_rect(column):
    """
    Bounding rectangle in the COLUMN'S local coordinate system.

    This is the generic replacement for bottom-face extraction: it never
    touches faces, so chamfers, arcs, inner loops, micro-edges, joined
    geometry and sloped columns cannot break it, and it still respects the
    column's rotation.

    Returns (local_min_x, local_max_x, local_min_y, local_max_y,
             local_min_z, instance_transform) or None.
    """
    solids = _get_solids(column)
    if not solids:
        return None

    main_solid = max(solids, key=lambda s: s.Volume)
    pts = _solid_points(main_solid)
    if len(pts) < 4:
        return None

    inst_tf = get_instance_transform(column)
    try:
        inverse = inst_tf.Inverse
    except Exception:
        return None

    local = [inverse.OfPoint(p) for p in pts]

    return (min(p.X for p in local), max(p.X for p in local),
            min(p.Y for p in local), max(p.Y for p in local),
            min(p.Z for p in local), inst_tf)


def bbox_plan_size(column):
    """Plan size of the model-space bounding box, used as a sanity reference."""
    bbox = column.get_BoundingBox(None)
    if bbox is None:
        return None, None
    return (bbox.Max.X - bbox.Min.X), (bbox.Max.Y - bbox.Min.Y)


def bbox_rect_corners(column, expand_ft):
    """Axis-aligned fallback rectangle, in linked document coordinates."""
    bbox = column.get_BoundingBox(None)
    if bbox is None:
        return None, 0.0, 0.0

    mn, mx = bbox.Min, bbox.Max
    width  = mx.X - mn.X
    depth  = mx.Y - mn.Y

    min_x = mn.X - expand_ft
    max_x = mx.X + expand_ft
    min_y = mn.Y - expand_ft
    max_y = mx.Y + expand_ft
    z     = mn.Z

    corners = [XYZ(min_x, min_y, z), XYZ(max_x, min_y, z),
               XYZ(max_x, max_y, z), XYZ(min_x, max_y, z)]
    return corners, width, depth


def build_footprint(column, expand_ft):
    """
    Returns (corners_in_linked_coords, width_ft, depth_ft, source, reason).
    Tries the oriented rectangle first, validates it against the bounding
    box, and falls back to the axis-aligned box when it looks wrong.
    """
    bbox_w, bbox_d = bbox_plan_size(column)

    rect = oriented_rect(column)
    if rect is not None:
        min_x, max_x, min_y, max_y, min_z, inst_tf = rect
        width = max_x - min_x
        depth = max_y - min_y

        plausible = width >= MIN_SIDE_FT and depth >= MIN_SIDE_FT

        # The oriented rectangle can never legitimately exceed the axis-aligned
        # bounding box by much. If it does, joined geometry leaked in.
        if plausible and bbox_w is not None:
            bbox_span = max(bbox_w, bbox_d)
            rect_span = max(width, depth)
            if bbox_span > 1e-9 and rect_span > bbox_span * BBOX_SANITY_RATIO:
                plausible = False

        if plausible:
            corners_local = [
                XYZ(min_x - expand_ft, min_y - expand_ft, min_z),
                XYZ(max_x + expand_ft, min_y - expand_ft, min_z),
                XYZ(max_x + expand_ft, max_y + expand_ft, min_z),
                XYZ(min_x - expand_ft, max_y + expand_ft, min_z),
            ]
            corners = [inst_tf.OfPoint(p) for p in corners_local]
            return corners, width, depth, "oriented", None

    corners, width, depth = bbox_rect_corners(column, expand_ft)
    if corners is None:
        return None, 0.0, 0.0, None, "no geometry and no bounding box"

    if width < MIN_SIDE_FT or depth < MIN_SIDE_FT:
        return None, width, depth, None, "footprint too small to rail"

    return corners, width, depth, "bbox", None


def rect_loop(corners, target_z):
    """Closed CurveLoop of four straight segments, flattened onto target_z."""
    pts = [XYZ(p.X, p.Y, target_z) for p in corners]

    # Always counter-clockwise in plan: a mirrored column or link would turn
    # the loop round, and the side the rail sits on (shown in the preview)
    # would flip with it.
    area = 0.0
    for i in range(4):
        a, b = pts[i], pts[(i + 1) % 4]
        area += a.X * b.Y - b.X * a.Y
    if area < 0.0:
        pts.reverse()

    for i in range(4):
        if pts[i].DistanceTo(pts[(i + 1) % 4]) < SHORT_CURVE_FT:
            return None

    loop = CurveLoop()
    for i in range(4):
        loop.Append(Line.CreateBound(pts[i], pts[(i + 1) % 4]))
    return loop


def apply_base_offset(railing, delta):
    """Move the railing to the intended elevation when a fallback level was used."""
    if abs(delta) < 1e-9:
        return True
    try:
        param = railing.LookupParameter("Base Offset")
        if param is None:
            param = railing.get_Parameter(BuiltInParameter.STAIRS_RAILING_HEIGHT_OFFSET)
        if param is not None and not param.IsReadOnly:
            param.Set(delta)
            return True
    except Exception:
        pass
    return False


def flip_railing(railing):
    """
    Flip the railing to the other side of its path. Needs the document
    regenerated first, otherwise the fresh element has no geometry to flip.
    """
    try:
        railing.Flip()
        return True
    except Exception:
        return False


def create_railings(loop, rail_type_id, level_id, errors):
    """
    Closed loop first, two open chains as fallback.
    Returns the list of railing elements created.
    """
    try:
        railing = Railing.Create(doc, loop, rail_type_id, level_id)
        if railing is not None:
            return [railing]
        errors.append("closed loop: returned None")
    except Exception as ex:
        errors.append("closed loop: {}".format(ex))

    curves = list(loop)
    if len(curves) < 2:
        return []

    half = len(curves) // 2
    made = []

    for idx, chunk in enumerate((curves[:half], curves[half:])):
        if not chunk:
            continue
        try:
            open_loop = CurveLoop()
            for curve in chunk:
                open_loop.Append(curve)
            railing = Railing.Create(doc, open_loop, rail_type_id, level_id)
            if railing is not None:
                made.append(railing)
            else:
                errors.append("open chain {}: returned None".format(idx))
        except Exception as ex:
            errors.append("open chain {}: {}".format(idx, ex))

    return made


def levels_to_try():
    """
    The view level first. Fallback levels only if enabled, ordered by
    distance from the view level, and every use is reported.
    """
    ordered = [view_level]
    if not ALLOW_LEVEL_FALLBACK:
        return ordered

    others = [l for l in FilteredElementCollector(doc).OfClass(Level).ToElements()
              if eid_value(l.Id) != eid_value(view_level.Id)]
    others.sort(key=lambda l: abs(l.Elevation - view_level_z))
    return ordered + others[:LEVEL_FALLBACK_LIMIT]


# ─── Rail side check (for the preview) ────────────────────────────────────────
#
# Which side of its path a railing sits on comes from the railing type (rail
# and baluster offsets), so it is measured instead of guessed: a straight test
# railing is made along +X in a transaction that is always rolled back, and
# the middle of its bounding box (in Y) tells the side - left of +X is inside
# the counter-clockwise loop built for each column. Done once per type, for
# Normal and Flipped.

_side_cache = {}


def _probe_side(railings, tol_ft):
    """ "inner" / "outer" / "on" from where the railings sit across +X."""
    min_y, max_y = None, None
    for railing in railings:
        bbox = railing.get_BoundingBox(None)
        if bbox is None:
            continue
        min_y = bbox.Min.Y if min_y is None else min(min_y, bbox.Min.Y)
        max_y = bbox.Max.Y if max_y is None else max(max_y, bbox.Max.Y)
    if min_y is None:
        return None
    middle = (min_y + max_y) / 2.0
    if middle > tol_ft:
        return "inner"
    if middle < -tol_ft:
        return "outer"
    return "on"


def probe_rail_side(rail_type_id):
    """{"normal": side, "flipped": side} for a railing type, or None."""
    key = eid_value(rail_type_id)
    if key in _side_cache:
        return _side_cache[key]

    result = None
    length = bd.mm_to_ft(PROBE_LENGTH_MM)
    tol = bd.mm_to_ft(PROBE_SIDE_TOL_MM)

    t = Transaction(doc, "Check railing side")
    t.Start()
    handled, fatal = {}, []
    make_silent(t, handled, fatal)
    try:
        railings = []
        for lvl in levels_to_try():
            z = lvl.Elevation
            loop = CurveLoop()
            loop.Append(Line.CreateBound(XYZ(0.0, 0.0, z), XYZ(length, 0.0, z)))
            try:
                railing = Railing.Create(doc, loop, rail_type_id, lvl.Id)
            except Exception:
                railing = None
            if railing is not None:
                railings = [railing]
                break

        if railings:
            doc.Regenerate()
            normal = _probe_side(railings, tol)
            flipped = None
            if all(flip_railing(r) for r in railings):
                doc.Regenerate()
                flipped = _probe_side(railings, tol)
            if normal is not None and flipped is not None:
                result = {"normal": normal, "flipped": flipped}
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        result = None

    if t.GetStatus() == TransactionStatus.Started:
        t.RollBack()
    _side_cache[key] = result
    return result


_baluster_cache = {}


def _baluster_points(railing):
    """Plan positions (feet) of the balusters and posts in a railing: every
    family placed inside the railing's geometry, by its origin."""
    points = []
    options = Options()
    options.DetailLevel = ViewDetailLevel.Fine
    geom = railing.get_Geometry(options)
    if geom is None:
        return points
    nested = []
    for obj in geom:
        if isinstance(obj, GeometryInstance):
            origin = obj.Transform.Origin
            points.append((origin.X, origin.Y))
            nested.append(obj)
    if not points:
        return points
    # One instance holding everything means the balusters sit one level down.
    if len(nested) == 1:
        inner = [o for o in nested[0].GetInstanceGeometry()
                 if isinstance(o, GeometryInstance)]
        if len(inner) > 1:
            points = [(o.Transform.Origin.X, o.Transform.Origin.Y) for o in inner]
    return points


def probe_balusters(rail_type_id, offset_mm, flipped):
    """
    [(x_mm, y_mm)] of the balusters a railing type gets around the sample
    loop (centred on the origin), or None when it cannot be read.

    A test railing is made along the same counter-clockwise rectangle the
    tool builds, in a transaction that is always rolled back.
    """
    key = (eid_value(rail_type_id), round(offset_mm, 1), bool(flipped))
    if key in _baluster_cache:
        return _baluster_cache[key]

    result = None
    half_w = bd.mm_to_ft(SAMPLE_COLUMN_MM[0] / 2.0 + offset_mm)
    half_d = bd.mm_to_ft(SAMPLE_COLUMN_MM[1] / 2.0 + offset_mm)

    t = Transaction(doc, "Read railing balusters")
    t.Start()
    handled, fatal = {}, []
    make_silent(t, handled, fatal)
    try:
        railings = []
        for lvl in levels_to_try():
            z = lvl.Elevation
            corners = [XYZ(-half_w, -half_d, z), XYZ(half_w, -half_d, z),
                       XYZ(half_w, half_d, z), XYZ(-half_w, half_d, z)]
            loop = rect_loop(corners, z)
            if loop is None:
                break
            railings = create_railings(loop, rail_type_id, lvl.Id, [])
            if railings:
                break
        if railings:
            doc.Regenerate()
            if flipped:
                for railing in railings:
                    flip_railing(railing)
                doc.Regenerate()
            points = []
            for railing in railings:
                points.extend(_baluster_points(railing))
            result = [(bd.ft_to_mm(x), bd.ft_to_mm(y)) for x, y in points]
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        result = None

    if t.GetStatus() == TransactionStatus.Started:
        t.RollBack()
    _baluster_cache[key] = result
    return result


# ─── Walls ────────────────────────────────────────────────────────────────────
#
# Wall mode wraps each column in four walls, one per side, joined at the
# corners. The face offset is the gap between the column and the wall's inner
# face, so the wall centreline runs offset + half the thickness out. Walls go
# from the view's level up to the level above (or DEFAULT_WALL_HEIGHT_MM).
# Which way the exterior faces is measured like the railing side: a straight
# test wall along +X in a rolled-back transaction, read from Wall.Orientation
# (the exterior direction) - left of +X is inside the counter-clockwise loop.


def level_above(level):
    """The nearest level above, or None."""
    above = [l for l in FilteredElementCollector(doc).OfClass(Level).ToElements()
             if l.Elevation > level.Elevation + bd.mm_to_ft(1.0)]
    if not above:
        return None
    return min(above, key=lambda l: l.Elevation)


wall_top_level = level_above(view_level)


def wall_height_text():
    if wall_top_level is not None:
        return u"walls up to {}".format(element_name(wall_top_level))
    return u"walls {} mm high (no level above)".format(mm_text(DEFAULT_WALL_HEIGHT_MM))


def _exterior_side(wall):
    """ "inner" / "outer" from the wall's exterior direction across +X."""
    try:
        y = wall.Orientation.Y
    except Exception:
        return None
    if y > 1.0e-6:
        return "inner"
    if y < -1.0e-6:
        return "outer"
    return None


def probe_wall_side(wall_type_id):
    """{"normal": side, "flipped": side} for a wall type's exterior, or None."""
    key = ("wall", eid_value(wall_type_id))
    if key in _side_cache:
        return _side_cache[key]

    result = None
    length = bd.mm_to_ft(PROBE_LENGTH_MM)
    z = view_level_z

    t = Transaction(doc, "Check wall exterior side")
    t.Start()
    handled, fatal = {}, []
    make_silent(t, handled, fatal)
    try:
        wall = Wall.Create(doc, Line.CreateBound(XYZ(0.0, 0.0, z), XYZ(length, 0.0, z)),
                           wall_type_id, view_level.Id, bd.mm_to_ft(1000.0), 0.0,
                           False, False)
        doc.Regenerate()
        normal = _exterior_side(wall)
        wall.Flip()
        doc.Regenerate()
        flipped = _exterior_side(wall)
        if normal is not None and flipped is not None:
            result = {"normal": normal, "flipped": flipped}
    except Exception:
        if t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        result = None

    if t.GetStatus() == TransactionStatus.Started:
        t.RollBack()
    _side_cache[key] = result
    return result


def create_guard_walls(host_corners, wall_type_id, flip):
    """Four walls on the view's level along a counter-clockwise rectangle.
    Returns the walls; raises when Revit refuses any of them."""
    loop = rect_loop(host_corners, view_level_z)
    if loop is None:
        raise Exception("rectangle sides too short")

    walls = []
    for curve in loop:
        wall = Wall.Create(doc, curve, wall_type_id, view_level.Id,
                           bd.mm_to_ft(DEFAULT_WALL_HEIGHT_MM), 0.0, False, False)
        if wall is None:
            raise Exception("Wall.Create returned nothing")
        walls.append(wall)

    if wall_top_level is not None:
        for wall in walls:
            param = wall.get_Parameter(BuiltInParameter.WALL_HEIGHT_TYPE)
            if param is not None and not param.IsReadOnly:
                param.Set(wall_top_level.Id)

    if flip:
        doc.Regenerate()
        for wall in walls:
            wall.Flip()
    return walls


# ── Show UI ───────────────────────────────────────────────────────────────────

if not all_rail_names and not all_wall_names:
    notify(TITLE, "There are no railing types or wall types in this project.")
    import sys; sys.exit()

choice = show_picker(all_rail_names, all_wall_names)
if choice is None:
    import sys; sys.exit()

wall_mode      = choice["mode"] == "walls"
selected_name  = choice["name"]
offset_mm      = choice["offset_mm"] or 0.0
base_offset_mm = choice["base_offset_mm"] or 0.0
flip_choice    = choice["flip"]
offset_ft      = bd.mm_to_ft(offset_mm)
base_offset_ft = bd.mm_to_ft(base_offset_mm)

if wall_mode:
    selected_type_id = wall_dict_name_id.get(selected_name)
    thickness_ft     = wall_width_ft(selected_type_id)
    # The wall centreline sits half a thickness beyond the gap.
    expand_ft        = offset_ft + thickness_ft / 2.0
else:
    selected_type_id = rail_dict_name_id.get(selected_name)
    thickness_ft     = 0.0
    expand_ft        = offset_ft

kind_word = "walls" if wall_mode else "railings"

# ─── Main ─────────────────────────────────────────────────────────────────────

try:
    references = uidoc.Selection.PickObjects(
        ObjectType.LinkedElement,
        LinkedColumnFilter(),
        "Select columns from a Revit link (Finish when done)"
    )
    references = list(references) if references else []
except Exception:
    references = []

# PickObjects can return the same linked element more than once.
seen        = set()
unique_refs = []
for ref in references:
    key = (eid_value(ref.ElementId), eid_value(ref.LinkedElementId))
    if key in seen:
        continue
    seen.add(key)
    unique_refs.append(ref)
references = unique_refs

if wall_mode:
    settings = [u"Wall type: {}".format(selected_name),
                u"Wall thickness: {} mm".format(mm_text(bd.ft_to_mm(thickness_ft))),
                u"Gap to column faces: {} mm".format(mm_text(offset_mm)),
                u"Exterior: {}".format("Flipped" if flip_choice else "Normal"),
                u"Level: {} - {}".format(view_level_name, wall_height_text())]
else:
    settings = [u"Railing type: {}".format(selected_name),
                u"Face offset: {} mm".format(mm_text(offset_mm)),
                u"Base offset: {} mm".format(mm_text(base_offset_mm)),
                u"Direction: {}".format("Flipped" if flip_choice else "Normal"),
                u"Level: {}".format(view_level_name)]

if not references:
    import sys; sys.exit()

candidate_levels = levels_to_try()
created          = 0
columns_done     = 0
skipped          = []
fallback_notes   = []
bbox_fallbacks   = 0
flip_failures    = 0
offset_failures  = 0
commit_status    = None
handled, fatal   = {}, []
stopped_at       = [None]

t = Transaction(doc, "Generate Column Guard Walls" if wall_mode
                else "Generate Column Guardrails")
t.Start()
make_silent(t, handled, fatal)
try:
    with progress_for(len(references),
                      "Building guards ({value} of {max_value})") as pb:
        for i, ref in enumerate(references):
            if pb.cancelled:
                stopped_at[0] = i
                break
            pb.update_progress(i + 1, len(references))
            # Per-column isolation: one bad column must not stop the rest.
            try:
                link_instance = doc.GetElement(ref.ElementId)
                linked_doc    = link_instance.GetLinkDocument()
                link_tf       = link_instance.GetTotalTransform()
                column        = linked_doc.GetElement(ref.LinkedElementId)

                if column is None:
                    skipped.append("Unresolved linked element.")
                    continue

                col_label = "Column {}".format(eid_value(column.Id))

                corners, width, depth, source, reason = build_footprint(
                    column, expand_ft)
                if corners is None:
                    skipped.append("{}: {}".format(col_label, reason))
                    continue
                if source == "bbox":
                    bbox_fallbacks += 1

                host_corners = ([link_tf.OfPoint(p) for p in corners]
                                if link_tf else corners)

                # ── Walls ──
                if wall_mode:
                    sub = SubTransaction(doc)
                    sub.Start()
                    try:
                        made = create_guard_walls(host_corners, selected_type_id,
                                                  flip_choice)
                        sub.Commit()
                    except Exception as ex:
                        sub.RollBack()
                        skipped.append("{}: walls refused ({})".format(col_label, ex))
                        continue
                    created      += len(made)
                    columns_done += 1
                    continue

                # ── Railings ──
                made_rails  = []
                used_level  = None
                rail_errors = []

                for lvl in candidate_levels:
                    loop = rect_loop(host_corners, lvl.Elevation)
                    if loop is None:
                        rail_errors.append("{} -> rectangle sides too short"
                                           .format(element_name(lvl)))
                        break

                    attempt_errors = []
                    made_rails = create_railings(loop, selected_type_id,
                                                 lvl.Id, attempt_errors)
                    if made_rails:
                        used_level = lvl
                        break

                    rail_errors.append("{} -> {}".format(
                        element_name(lvl),
                        " | ".join(attempt_errors) or "unknown"))

                if not made_rails:
                    skipped.append("{}: refused. {}".format(
                        col_label, " || ".join(rail_errors)))
                    continue

                # The user's base offset, plus whatever is needed to undo a
                # level fallback, are the same parameter - set them together.
                level_delta  = view_level_z - used_level.Elevation
                total_offset = base_offset_ft + level_delta
                fell_back    = eid_value(used_level.Id) != eid_value(view_level.Id)

                offset_ok = True
                if abs(total_offset) > 1e-9:
                    for railing in made_rails:
                        if not apply_base_offset(railing, total_offset):
                            offset_ok = False
                if not offset_ok:
                    offset_failures += 1

                if fell_back:
                    fallback_notes.append("{}: {} refused, hosted on {}{}".format(
                        col_label, view_level_name, element_name(used_level),
                        "" if offset_ok else " - base offset not set, check height"))

                if flip_choice:
                    doc.Regenerate()
                    for railing in made_rails:
                        if not flip_railing(railing):
                            flip_failures += 1

                created      += len(made_rails)
                columns_done += 1

            except Exception as ex:
                skipped.append("Column error: {}".format(ex))
                continue

    commit_status = t.Commit()

except Exception as e:
    if t.GetStatus() == TransactionStatus.Started:
        t.RollBack()
    notify(TITLE, u"Nothing was created - the run failed and was rolled back.",
           heading=u"Run failed", details=u"{}".format(e))
    import sys; sys.exit()

# ─── Report (TaskDialog, no console) ──────────────────────────────────────────

committed = commit_status == TransactionStatus.Committed
if not committed:
    created = 0
    columns_done = 0

lines = list(settings)
if committed:
    heading = u"{} {} made around {}".format(
        created, kind_word, bd.plural(columns_done, u"column"))
else:
    heading = u"Revit rejected the result, so nothing was created"
    lines.append(u"")
    for msg in (fatal[:MAX_REPORT_ITEMS] or [u"(no reason given)"]):
        lines.append(u"- {}".format(msg))

notes = []
if stopped_at[0] is not None:
    notes.append(u"Stopped by you - the last {} were not processed.".format(
        bd.plural(len(references) - stopped_at[0], u"column")))
if skipped:
    notes.append(u"{} skipped - see details.".format(bd.plural(len(skipped), u"column")))
if bbox_fallbacks:
    notes.append(u"{} used the column's bounding box.".format(
        bd.plural(bbox_fallbacks, u"column")))
if fallback_notes:
    notes.append(u"Another level was used {} - see details.".format(
        bd.plural(len(fallback_notes), u"time")))
if offset_failures:
    notes.append(u"Base offset could not be set on {}.".format(
        bd.plural(offset_failures, u"column")))
if flip_failures:
    notes.append(u"{} could not be flipped.".format(
        bd.plural(flip_failures, u"railing")))
if not wall_mode and not is_building_story(view_level):
    notes.append(u"'{}' is not a Building Story - a common reason Revit "
                 u"refuses to host railings.".format(view_level_name))
if notes:
    lines.append(u"")
    lines.extend(notes)

details = []
if skipped:
    details.append(u"Skipped columns:")
    details.extend(u"- {}".format(msg) for msg in skipped)
if fallback_notes:
    if details:
        details.append(u"")
    details.append(u"Level fallback:")
    details.extend(u"- {}".format(msg) for msg in fallback_notes)
answered = handled_lines(handled)
if answered:
    if details:
        details.append(u"")
    details.extend(answered)

notify(TITLE, u"\n".join(lines), heading=heading,
       details=u"\n".join(details) if details else None)
