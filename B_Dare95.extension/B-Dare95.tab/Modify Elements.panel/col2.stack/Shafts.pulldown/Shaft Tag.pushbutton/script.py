# -*- coding: utf-8 -*-

__doc__ = """__________________________________________________
Description:

Writes each shaft's BD_Shaft Function value as a text note in its bottom-left corner, in all the plan views you check.
A shaft drawn with several separate outlines gets a note on every outline; holes inside an outline are not tagged.
Only shafts cut by the view's cut plane are tagged, from your model and from loaded links.
__________________________________________________
How-to:

-> Click on the button
-> If the project has no BD_Shaft Function parameter, you're offered to create it
-> Keep or uncheck Include shafts from linked models
-> Check the plan views to tag (search to filter)
-> Pick a text note type
-> Click Apply
-> A summary shows how many notes were placed
__________________________________________________
Author: Mohamed Bedair"""

# ─────────────────────────────────────────────────────────────────────
# Imports
# ─────────────────────────────────────────────────────────────────────
import clr
clr.AddReference('System')
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

from System.Windows  import Thickness, Visibility
from System.Windows.Controls import CheckBox, TextBox
from System.Windows.Media    import SolidColorBrush, Color

from Autodesk.Revit.DB import (
    FilteredElementCollector, ViewPlan, ViewType,
    BuiltInCategory, BuiltInParameter, ElementId,
    TextNote, TextNoteOptions, HorizontalTextAlignment,
    TextNoteType, Transaction, PlanViewPlane, Level, XYZ,
    RevitLinkInstance, Transform, ElementClassFilter, Sketch
)
from pyrevit import script
from bd_combo_search import enable_combo_search
import bd_core as bd
import bd_shaft_param as shaft_param

# ─────────────────────────────────────────────────────────────────────
# Revit handles
# ─────────────────────────────────────────────────────────────────────
uidoc  = __revit__.ActiveUIDocument
doc    = __revit__.ActiveUIDocument.Document
output = script.get_output()

# ─────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────
SHAFT_FUNCTION_PARAM = shaft_param.PARAM_NAME

# Small inset from the bounding-box corner so the text sits inside
# the shaft boundary rather than on its edge (in Revit feet).
INSET_FT = 0.25

# ═════════════════════════════════════════════════════════════════════
# HELPERS
# ═════════════════════════════════════════════════════════════════════

safe_id_int = bd.eid_int

# ═════════════════════════════════════════════════════════════════════
# DATA COLLECTION
# ═════════════════════════════════════════════════════════════════════

def get_plan_views():
    views = FilteredElementCollector(doc).OfClass(ViewPlan).ToElements()
    return sorted(
        [v for v in views
         if not v.IsTemplate
         and v.ViewType in [ViewType.FloorPlan, ViewType.EngineeringPlan]],
        key=lambda v: v.Name
    )


def get_text_note_types():
    types = FilteredElementCollector(doc).OfClass(TextNoteType).ToElements()
    return sorted(
        types,
        key=lambda t: t.get_Parameter(
            BuiltInParameter.ALL_MODEL_TYPE_NAME).AsString()
    )


def get_all_shafts():
    """
    Collects Shaft Opening elements from the ACTIVE document and from
    every loaded RevitLinkInstance in the model.

    Returns a list of dicts:
        {
            'element':   the Shaft Opening element
            'doc':       the Document the shaft actually lives in
                         (host doc, or the linked doc)
            'transform': Transform mapping the shaft's local (link)
                         coordinates into HOST coordinates.
                         Transform.Identity for host shafts.
            'link_name': "Host Model" or the RevitLinkInstance name
            'is_linked': bool
        }
    """
    results = []

    # ── Host (active) model shafts ───────────────────────────────────
    host_shafts = (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_ShaftOpening)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    for s in host_shafts:
        results.append({
            'element':   s,
            'doc':       doc,
            'transform': Transform.Identity,
            'link_name': 'Host Model',
            'is_linked': False
        })

    # ── Linked model shafts ───────────────────────────────────────────
    link_instances = (
        FilteredElementCollector(doc)
        .OfClass(RevitLinkInstance)
        .ToElements()
    )

    for li in link_instances:
        try:
            link_doc = li.GetLinkDocument()
        except Exception:
            link_doc = None

        if link_doc is None:
            continue  # link is unloaded / not resolved — skip it

        try:
            transform = li.GetTotalTransform()
        except Exception:
            continue

        link_name = li.Name

        try:
            link_shafts = (
                FilteredElementCollector(link_doc)
                .OfCategory(BuiltInCategory.OST_ShaftOpening)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        except Exception:
            continue

        for s in link_shafts:
            results.append({
                'element':   s,
                'doc':       link_doc,
                'transform': transform,
                'link_name': link_name,
                'is_linked': True
            })

    return results

# ═════════════════════════════════════════════════════════════════════
# PARAMETER READING
# ═════════════════════════════════════════════════════════════════════

def get_shaft_function(shaft):
    """
    Returns the string value of the 'Shaft Function' parameter,
    or None if the parameter does not exist on this shaft.
    Returns an empty string if the parameter exists but has no value.
    """
    # BD_Shaft Function, or the old 'Shaft Function' in older models/links
    return shaft_param.get_value(shaft)


def validate_shaft_function_param(all_shafts):
    """
    Checks that at least one shaft (host OR linked) carries the
    'Shaft Function' parameter.
    Returns True if the parameter exists on any shaft, False otherwise.
    """
    for shaft_info in all_shafts:
        if shaft_param.get_param(shaft_info['element']) is not None:
            return True
    return False

# ═════════════════════════════════════════════════════════════════════
# SHAFT ELEVATION / VISIBILITY
# ═════════════════════════════════════════════════════════════════════

def get_view_cut_elevation(view):
    """Absolute cut-plane elevation (ft) for a ViewPlan (host coordinates)."""
    try:
        vr         = view.GetViewRange()
        cut_lvl_id = vr.GetLevelId(PlanViewPlane.CutPlane)
        cut_offset = vr.GetOffset(PlanViewPlane.CutPlane)

        if cut_lvl_id != ElementId.InvalidElementId:
            cut_lvl = doc.GetElement(cut_lvl_id)
            if cut_lvl and isinstance(cut_lvl, Level):
                return cut_lvl.Elevation + cut_offset

        if view.GenLevel:
            return view.GenLevel.Elevation + cut_offset

        return cut_offset
    except Exception:
        try:
            return view.GenLevel.Elevation + 4.0
        except Exception:
            return 4.0


def shaft_elevations(shaft_info):
    """
    Returns (base_elev_ft, top_elev_ft) in HOST coordinates.
    top is None if unconnected.

    For linked shafts, the base/top levels live in the LINKED document,
    so we look them up there, then map the resulting elevation into
    host coordinates via the link's total transform. Revit link
    transforms only rotate about the vertical (Z) axis, so applying the
    transform to a (0, 0, elevation) point yields an exact host Z.
    """
    shaft     = shaft_info['element']
    sdoc      = shaft_info['doc']
    transform = shaft_info['transform']

    try:
        base_lvl_id = shaft.get_Parameter(
            BuiltInParameter.WALL_BASE_CONSTRAINT).AsElementId()
        base_offset = shaft.get_Parameter(
            BuiltInParameter.WALL_BASE_OFFSET).AsDouble()
        base_lvl    = sdoc.GetElement(base_lvl_id)
        if not base_lvl or not isinstance(base_lvl, Level):
            return None, None
        base_elev_local = base_lvl.Elevation + base_offset

        top_lvl_param = shaft.get_Parameter(BuiltInParameter.WALL_HEIGHT_TYPE)
        top_lvl_id    = (top_lvl_param.AsElementId()
                         if top_lvl_param else ElementId.InvalidElementId)

        top_elev_local = None
        if top_lvl_id != ElementId.InvalidElementId:
            top_lvl = sdoc.GetElement(top_lvl_id)
            if top_lvl and isinstance(top_lvl, Level):
                top_offset = shaft.get_Parameter(
                    BuiltInParameter.WALL_TOP_OFFSET).AsDouble()
                top_elev_local = top_lvl.Elevation + top_offset
        else:
            uncon = shaft.get_Parameter(BuiltInParameter.WALL_UNCONNECTED_HEIGHT)
            top_elev_local = (base_elev_local + uncon.AsDouble()) if uncon else None

        # Map local (link) elevations into host coordinates.
        base_elev = transform.OfPoint(XYZ(0, 0, base_elev_local)).Z
        top_elev  = (transform.OfPoint(XYZ(0, 0, top_elev_local)).Z
                     if top_elev_local is not None else None)

        return base_elev, top_elev
    except Exception:
        return None, None


def shaft_visible_in_view(shaft_info, cut_elev):
    """True if the shaft straddles the view's cut-plane elevation (host)."""
    base, top = shaft_elevations(shaft_info)
    if base is None:
        return False
    if top is None:
        return base < cut_elev
    return base < cut_elev < top

# ═════════════════════════════════════════════════════════════════════
# TEXT NOTE PLACEMENT
# ═════════════════════════════════════════════════════════════════════

# Points closer than this (feet) count as the same point when chaining
# boundary curves into loops.
JOIN_TOL_FT = 0.001


def _loops_from_sketch(shaft):
    """Boundary loops from the shaft's sketch, as lists of XYZ (shaft's own
    coordinates). Each separate outline and each hole is one loop."""
    loops = []
    try:
        sketch_ids = shaft.GetDependentElements(ElementClassFilter(Sketch))
    except Exception:
        return loops
    for sid in sketch_ids:
        sketch = shaft.Document.GetElement(sid)
        if sketch is None:
            continue
        try:
            for curve_array in sketch.Profile:
                pts = []
                for curve in curve_array:
                    pts.extend(list(curve.Tessellate()))
                if len(pts) >= 3:
                    loops.append(pts)
        except Exception:
            continue
        if loops:
            break
    return loops


def _same_point(a, b):
    return a.DistanceTo(b) < JOIN_TOL_FT


def _loops_from_boundary_curves(shaft):
    """Fallback: chain the shaft's BoundaryCurves into closed loops."""
    try:
        segments = [list(c.Tessellate()) for c in shaft.BoundaryCurves]
    except Exception:
        return []
    segments = [s for s in segments if len(s) >= 2]
    loops = []
    while segments:
        loop = segments.pop(0)
        grew = True
        while grew and not _same_point(loop[0], loop[-1]):
            grew = False
            for i, seg in enumerate(segments):
                if _same_point(loop[-1], seg[0]):
                    loop.extend(seg[1:])
                elif _same_point(loop[-1], seg[-1]):
                    loop.extend(list(reversed(seg))[1:])
                else:
                    continue
                segments.pop(i)
                grew = True
                break
        if len(loop) >= 3:
            loops.append(loop)
    return loops


def _inside(pt, poly):
    """Even-odd point-in-polygon test in plan (XY)."""
    x, y = pt.X, pt.Y
    inside = False
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        if (a.Y > y) != (b.Y > y):
            cross_x = a.X + (y - a.Y) * (b.X - a.X) / (b.Y - a.Y)
            if x < cross_x:
                inside = not inside
    return inside


def outer_loops(shaft):
    """The shaft's separate outlines (holes left out), each as a list of XYZ
    in the shaft's own coordinates. Empty when the outline can't be read."""
    loops = _loops_from_sketch(shaft) or _loops_from_boundary_curves(shaft)
    result = []
    for i, loop in enumerate(loops):
        probe = loop[0]
        depth = sum(1 for j, other in enumerate(loops)
                    if j != i and _inside(probe, other))
        if depth % 2 == 0:          # inside an even number of loops: an outline
            result.append(loop)
    return result


def _corner_in_view(points, view):
    """Inner bottom-left corner of *points* as seen in *view* (host XYZ),
    inset by INSET_FT, on the view's level."""
    right, up = view.RightDirection, view.UpDirection
    min_r = min(p.DotProduct(right) for p in points)
    min_u = min(p.DotProduct(up) for p in points)
    corner = right.Multiply(min_r + INSET_FT).Add(up.Multiply(min_u + INSET_FT))
    elev = view.GenLevel.Elevation if view.GenLevel else 0.0
    return XYZ(corner.X, corner.Y, elev)


def get_tag_positions(shaft_info, view):
    """
    One text note position per separate outline of the shaft: the inner
    bottom-left corner of that outline as seen in the view, in HOST
    coordinates. A single-outline shaft gets one position, as before.

    Falls back to the corner of the shaft's model bounding box when the
    outline can't be read.

    IMPORTANT: get_BoundingBox is called with None (not the view). Passing a
    non-active view forces Revit to regenerate that view's graphics on every
    call ('Generating Graphics for View' loop).
    """
    shaft     = shaft_info['element']
    transform = shaft_info['transform']

    positions = []
    for loop in outer_loops(shaft):
        host_pts = [transform.OfPoint(p) for p in loop]
        positions.append(_corner_in_view(host_pts, view))
    if positions:
        return positions

    bbox = shaft.get_BoundingBox(None)
    if not bbox:
        return []
    corners = [transform.OfPoint(XYZ(x, y, bbox.Min.Z))
               for x in (bbox.Min.X, bbox.Max.X) for y in (bbox.Min.Y, bbox.Max.Y)]
    return [_corner_in_view(corners, view)]

# ═════════════════════════════════════════════════════════════════════
# PER-VIEW PROCESSING  (called inside an active Transaction)
# ═════════════════════════════════════════════════════════════════════

def process_view(view, shafts_to_use, text_type_id):
    """
    For every shaft (host or linked) visible in this view that has a
    non-empty 'Shaft Function' parameter value, place a left-aligned
    Text Note at the inner bottom-left of each of its outlines.

    Returns a tuple (placed, skipped_no_value, skipped_no_bbox)
    """
    cut_elev         = get_view_cut_elevation(view)
    placed           = 0
    skipped_no_value = 0
    skipped_no_bbox  = 0

    for shaft_info in shafts_to_use:
        shaft = shaft_info['element']

        # 1. Must be visible at this view's cut plane
        if not shaft_visible_in_view(shaft_info, cut_elev):
            continue

        # 2. Read the Shaft Function parameter
        func_value = get_shaft_function(shaft)
        # func_value is None  → parameter doesn't exist (already validated globally)
        # func_value is ""    → exists but empty; skip gracefully
        if not func_value:
            skipped_no_value += 1
            continue

        # 3. Resolve one position per outline (host coordinates)
        positions = get_tag_positions(shaft_info, view)
        if not positions:
            skipped_no_bbox += 1
            continue

        # 4. Create one text note per outline
        for pos in positions:
            try:
                opts = TextNoteOptions(text_type_id)
                opts.HorizontalAlignment = HorizontalTextAlignment.Left
                TextNote.Create(doc, view.Id, pos, func_value, opts)
                placed += 1
            except Exception as tex:
                output.print_md(
                    "  ⚠ Text note failed — shaft `{}` ({}) in **{}**: {}".format(
                        safe_id_int(shaft.Id), shaft_info['link_name'],
                        view.Name, str(tex)))

    return placed, skipped_no_value, skipped_no_bbox

# ═════════════════════════════════════════════════════════════════════
# WPF FORM
# ═════════════════════════════════════════════════════════════════════

# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)

def show_form(plan_views, text_note_types, link_count, linked_shaft_count):
    window = bd.load_window(__file__)

    search_box       = window.FindName('SearchBox')
    views_panel      = window.FindName('ViewsPanel')
    tt_combo         = window.FindName('TextTypeCombo')
    apply_btn        = window.FindName('ApplyBtn')
    cancel_btn       = window.FindName('CancelBtn')
    select_all_btn   = window.FindName('SelectAllBtn')
    clear_all_btn    = window.FindName('ClearAllBtn')
    include_link_cb  = window.FindName('IncludeLinkedCheckBox')

    if link_count > 0:
        include_link_cb.Content = (
            "Include shafts from linked models "
            "({} link(s), {} shaft(s))".format(link_count, linked_shaft_count)
        )
        include_link_cb.IsEnabled = True
    else:
        include_link_cb.Content    = "Include shafts from linked models (none found)"
        include_link_cb.IsChecked  = False
        include_link_cb.IsEnabled  = False

    view_checkboxes = []
    for v in plan_views:
        cb = CheckBox()
        cb.Content = v.Name
        view_checkboxes.append(cb)
        views_panel.Children.Add(cb)

    def on_search_changed(s, e):
        search_text = search_box.Text.lower()
        for cb in view_checkboxes:
            cb.Visibility = (Visibility.Visible
                             if search_text in cb.Content.lower()
                             else Visibility.Collapsed)

    search_box.TextChanged += on_search_changed

    def on_select_all(s, e):
        for cb in view_checkboxes:
            if cb.Visibility == Visibility.Visible:
                cb.IsChecked = True

    def on_clear_all(s, e):
        for cb in view_checkboxes:
            cb.IsChecked = False

    for tt in text_note_types:
        name = tt.get_Parameter(BuiltInParameter.ALL_MODEL_TYPE_NAME).AsString()
        tt_combo.Items.Add(name)
    if tt_combo.Items.Count > 0:
        tt_combo.SelectedIndex = 0

    result = {'ok': False}

    def on_apply(s, e):
        selected = [plan_views[i] for i, cb in enumerate(view_checkboxes) if cb.IsChecked]
        if not selected:
            bd.alert("Please check at least one plan view.", u"Shaft Tag")
            return
        result['ok']             = True
        result['views']          = selected
        result['text_type_id']   = text_note_types[tt_combo.SelectedIndex].Id
        result['include_linked'] = bool(include_link_cb.IsChecked)
        window.Close()

    apply_btn.Click      += on_apply
    cancel_btn.Click     += lambda s, e: window.Close()
    select_all_btn.Click += on_select_all
    clear_all_btn.Click  += on_clear_all

    enable_combo_search(window)
    window.ShowDialog()
    return result

# ═════════════════════════════════════════════════════════════════════
# MAIN
# ═════════════════════════════════════════════════════════════════════

def main():

    # ── Pre-flight: collect data ─────────────────────────────────────
    plan_views      = get_plan_views()
    text_note_types = get_text_note_types()
    all_shafts      = get_all_shafts()

    host_shafts     = [s for s in all_shafts if not s['is_linked']]
    linked_shafts   = [s for s in all_shafts if s['is_linked']]
    link_names      = sorted(set(s['link_name'] for s in linked_shafts))
    link_count      = len(link_names)

    if not plan_views:
        bd.alert("No floor plan views found in the document.",
                 "Shaft Function Tag")
        return

    if not text_note_types:
        bd.alert("No text note types found in the document.",
                 "Shaft Function Tag")
        return

    if not all_shafts:
        bd.alert(
            "No shaft openings found in the active document or in any "
            "loaded linked model.",
            "Shaft Function Tag")
        return

    # ── Pre-flight: offer to add the parameter to this project, then make
    #    sure at least one shaft (host or linked) carries it
    shaft_param.ensure(doc, "Shaft Tag")
    if not validate_shaft_function_param(all_shafts):
        bd.alert(
            'The parameter "{}" was not found on any Shaft Opening '
            '(host or linked) in this document.\n\n'
            'Please ensure the parameter exists as an Instance parameter on '
            'the Shaft Opening category before running this script.'.format(
                SHAFT_FUNCTION_PARAM),
            "Parameter Not Found")
        return

    # ── Show dialog ──────────────────────────────────────────────────
    result = show_form(plan_views, text_note_types, link_count, len(linked_shafts))
    if not result.get('ok'):
        return

    selected_views  = result['views']
    text_type_id    = result['text_type_id']
    include_linked  = result['include_linked']

    shafts_to_use = all_shafts if include_linked else host_shafts

    # ── Process each view in its own transaction ─────────────────────
    output.print_md("## Shaft Function Tag — Results\n")

    if include_linked and link_names:
        output.print_md(
            "_Linked models included: {}_\n".format(", ".join(link_names)))
    elif linked_shafts:
        output.print_md("_Linked model shafts excluded (checkbox unchecked)._\n")

    total_placed = 0
    error_views  = []

    for view in selected_views:
        t = Transaction(doc, "Shaft Function Tag — {}".format(view.Name))
        t.Start()
        try:
            placed, no_val, no_bbox = process_view(view, shafts_to_use, text_type_id)
            t.Commit()
            total_placed += placed

            detail = "{}  tagged".format(placed)
            if no_val:
                detail += ",  {}  skipped (empty parameter)".format(no_val)
            if no_bbox:
                detail += ",  {}  skipped (no bounding box)".format(no_bbox)

            output.print_md("- ✅ **{}** — {}".format(view.Name, detail))

        except Exception as ex:
            try:
                t.RollBack()
            except Exception:
                pass
            error_views.append(view.Name)
            output.print_md(
                "- ❌ **{}** — Error: `{}`".format(view.Name, str(ex)))

    # ── Summary alert ────────────────────────────────────────────────
    summary = (
        "Done!\n\n"
        "Views processed : {}\n"
        "Text notes placed: {}"
    ).format(len(selected_views) - len(error_views), total_placed)

    if include_linked and link_names:
        summary += "\n\nLinked models included:\n" + "\n".join(
            "  • " + n for n in link_names)

    if error_views:
        summary += "\n\nFailed views:\n" + "\n".join("  • " + n for n in error_views)

    bd.alert(summary, "Shaft Function Tag")

main()