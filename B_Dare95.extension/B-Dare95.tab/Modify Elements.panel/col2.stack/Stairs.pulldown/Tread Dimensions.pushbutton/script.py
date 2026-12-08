# -*- coding: utf-8 -*-
__author__ = "Mohamed Bedair"
__doc__ = """__________________________________________________
Description:

Dimensions the total length of a stair run in plan, with the length above the line and text like '10 EQ. TREADS @ 275 MM' below it.
Works with stairs in your model or in a link.
__________________________________________________
How-to:

-> Open a plan view
-> Click on the button
-> Choose the dimension type, offset, the text written under the dimension, and whether
   the stairs are in this model or a link, then click Start
-> Pick a stair run
-> Keep picking more runs with the same settings, Esc to finish
-> A summary shows how many dimensions were made, and which faces were used
   (if Revit refuses one kind of face, the tool tries the next and says why)
__________________________________________________
Author: Mohamed Bedair"""

import clr

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Xml")

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    DimensionType,
    Element,
    ElementId,
    FilteredElementCollector,
    GeometryInstance,
    Line,
    Options,
    PlanarFace,
    ReferenceArray,
    RevitLinkInstance,
    Solid,
    Transaction,
    TransactionGroup,
    TransactionStatus,
    Transform,
    ViewDetailLevel,
    ViewPlan,
    ViewType,
    XYZ,
)
from Autodesk.Revit.DB.Architecture import Stairs, StairsRun, StairsRunStyle
from Autodesk.Revit.UI import (
    TaskDialog,
    TaskDialogCommandLinkId,
    TaskDialogCommonButtons,
    TaskDialogResult,
)
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException

from System import EventHandler
from System.Windows import RoutedEventHandler
from System.Windows.Controls import SelectionChangedEventHandler, TextChangedEventHandler
from System.Windows.Input import MouseButtonEventHandler
from System.Windows.Threading import Dispatcher, DispatcherFrame
import bd_core as bd


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
active_view = doc.ActiveView

FT_TO_MM = bd.MM_PER_FT
TOL = 1.0e-9


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

eid_val = bd.eid_int


to_mm = bd.ft_to_mm


def fmt_mm(value_mm):
    """275.0 -> '275', 274.6 -> '274.6'."""
    if abs(value_mm - round(value_mm)) < 0.05:
        return "{0:.0f}".format(round(value_mm))
    return "{0:.1f}".format(value_mm)


def alert(title, message):
    td = TaskDialog(title)
    td.MainInstruction = title
    td.MainContent = message
    td.Show()


def type_name(element):
    """Read an element type's name three ways - .Name is unreliable in IronPython."""
    name = None
    try:
        name = Element.Name.GetValue(element)
    except Exception:
        name = None
    if not name:
        try:
            name = element.Name
        except Exception:
            name = None
    if not name:
        try:
            param = element.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if param is not None:
                name = param.AsString()
        except Exception:
            name = None
    if not name:
        name = "<unnamed id {0}>".format(eid_val(element.Id))
    return name


LINEAR_STYLE_NAMES = ("linear", "linearfixed")


def collect_dimension_types():
    """Returns (linear_types, all_types, problems).

    Each list holds (name, DimensionType) pairs sorted by name. Style is compared
    by string so a mismatched enum identity cannot wipe out the whole list, and
    a type whose StyleType cannot be read is kept rather than dropped.
    """
    linear = []
    every = []
    problems = []

    collector = FilteredElementCollector(doc).OfClass(DimensionType)

    for dim_type in collector:
        name = type_name(dim_type)

        style_text = None
        try:
            style_text = str(dim_type.StyleType)
        except Exception as ex:
            problems.append("{0}: StyleType unreadable -> {1}".format(name, ex))

        every.append((name, dim_type))

        if style_text is None:
            linear.append((name, dim_type))
        elif style_text.strip().lower() in LINEAR_STYLE_NAMES:
            linear.append((name, dim_type))

    linear.sort(key=lambda pair: pair[0].lower())
    every.sort(key=lambda pair: pair[0].lower())
    return linear, every, problems


def flatten(vector):
    """Project a vector onto the XY plane and normalise it."""
    flat = XYZ(vector.X, vector.Y, 0.0)
    if flat.GetLength() < 1.0e-7:
        return None
    return flat.Normalize()


# ---------------------------------------------------------------------------
# Selection filters
#
# ObjectType.Element can only ever return the RevitLinkInstance itself, never a
# element inside it, so linked stairs need ObjectType.LinkedElement - and that
# mode cannot pick host elements. Hence two filters and two pick modes.
# ---------------------------------------------------------------------------

def is_stair_element(element):
    if element is None:
        return False
    if isinstance(element, Stairs) or isinstance(element, StairsRun):
        return True
    cat = element.Category
    if cat is None:
        return False
    cat_id = eid_val(cat.Id)
    return cat_id in (int(BuiltInCategory.OST_Stairs),
                      int(BuiltInCategory.OST_StairsRuns))


class HostStairFilter(ISelectionFilter):
    """Stairs in the active document."""

    def AllowElement(self, element):
        return is_stair_element(element)

    def AllowReference(self, reference, point):
        return True


class LinkedStairFilter(ISelectionFilter):
    """Stairs inside Revit links.

    In LinkedElement mode Revit hands AllowElement the RevitLinkInstance in some
    versions and the linked element in others, so accept both and do the real
    category test in AllowReference, where the linked id is always available.
    """

    def __init__(self, host_doc):
        self.host_doc = host_doc

    def AllowElement(self, element):
        if isinstance(element, RevitLinkInstance):
            return True
        return is_stair_element(element)

    def AllowReference(self, reference, point):
        try:
            link = self.host_doc.GetElement(reference.ElementId)
            if not isinstance(link, RevitLinkInstance):
                return False
            link_doc = link.GetLinkDocument()
            if link_doc is None:
                return False
            linked_id = reference.LinkedElementId
            if linked_id is None or linked_id == ElementId.InvalidElementId:
                return False
            return is_stair_element(link_doc.GetElement(linked_id))
        except Exception:
            # never let a filter exception kill the pick loop
            return False


# ---------------------------------------------------------------------------
# Run data
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Value resolution
#
# The Stairs API scatters these values around and moves them between releases:
# ActualTreadDepth is on Stairs, not StairsRun, and the built-in parameter names
# differ across 2024-2027. Each value is chased through a chain of sources and
# the source that answered is recorded so it can be reported.
# ---------------------------------------------------------------------------

def read_property(element, names):
    for name in names:
        try:
            value = getattr(element, name)
        except Exception:
            continue
        if value is not None:
            return value, "property {0}".format(name)
    return None, None


def read_builtin_param(element, names, as_int=False):
    for name in names:
        bip = getattr(BuiltInParameter, name, None)
        if bip is None:
            continue
        try:
            param = element.get_Parameter(bip)
        except Exception:
            continue
        if param is None or not param.HasValue:
            continue
        try:
            value = param.AsInteger() if as_int else param.AsDouble()
        except Exception:
            continue
        if value:
            return value, "parameter {0}".format(name)
    return None, None


def read_named_param(element, names, as_int=False):
    for name in names:
        try:
            param = element.LookupParameter(name)
        except Exception:
            continue
        if param is None or not param.HasValue:
            continue
        try:
            value = param.AsInteger() if as_int else param.AsDouble()
        except Exception:
            continue
        if value:
            return value, "parameter '{0}'".format(name)
    return None, None


def resolve_value(sources, as_int=False):
    """sources = [(element, [prop names], [bip names], [param names]), ...]

    Returns (value, source_description) or (None, None).
    """
    for element, props, bips, named in sources:
        if element is None:
            continue

        value, src = read_property(element, props)
        if value:
            return value, src

        value, src = read_builtin_param(element, bips, as_int)
        if value:
            return value, src

        value, src = read_named_param(element, named, as_int)
        if value:
            return value, src

    return None, None


class RunInfo(object):
    """Everything the tool needs to know about one StairsRun."""

    def __init__(self, run, index, link_instance):
        self.run = run
        self.index = index
        self.link = link_instance
        self.error = None
        self.notes = []

        self.transform = None
        if link_instance is not None:
            self.transform = link_instance.GetTotalTransform()

        # parent Stairs - several values live there, not on the run
        self.stairs = None
        try:
            # StairsRun has no StairsId - GetStairs() returns the parent
            self.stairs = run.GetStairs()
        except Exception:
            self.stairs = None

        self.width_ft, width_src = resolve_value(
            [(run, ["ActualRunWidth"],
              ["STAIRS_RUN_ACTUAL_RUN_WIDTH", "STAIRS_ATTR_TREAD_WIDTH"],
              ["Actual Run Width", "Width"])])
        if self.width_ft is None:
            self.width_ft = 0.0
            self.notes.append("Run width unavailable - offset measured from the run centreline.")

        self.num_risers, riser_src = resolve_value(
            [(run, ["ActualRisersNumber", "ActualNumRisers"],
              ["STAIRS_RUN_ACTUAL_NUM_RISERS", "STAIRS_ACTUAL_NUM_RISERS"],
              ["Actual Number of Risers"]),
             (self.stairs, ["ActualRisersNumber", "ActualNumRisers"],
              ["STAIRS_ACTUAL_NUM_RISERS"],
              ["Actual Number of Risers"])],
            as_int=True)
        if self.num_risers is None:
            self.num_risers = 0

        self.tread_depth_ft, self.depth_source = resolve_value(
            [(run, ["ActualTreadDepth"],
              ["STAIRS_RUN_ACTUAL_TREAD_DEPTH", "STAIRS_ACTUAL_TREAD_DEPTH"],
              ["Actual Tread Depth", "Tread Depth"]),
             (self.stairs, ["ActualTreadDepth"],
              ["STAIRS_ACTUAL_TREAD_DEPTH"],
              ["Actual Tread Depth", "Tread Depth", "Minimum Tread Depth"])])

        # --- run path (local / link coordinates) -------------------------
        curves = None
        try:
            curves = list(run.GetStairsPath())
        except Exception:
            curves = None

        if not curves:
            self.error = "Could not read the run path (GetStairsPath returned nothing)."
            return

        for crv in curves:
            if not isinstance(crv, Line):
                self.error = "This run is curved / spiral - a single linear dimension does not apply."
                return

        # winder / L-shaped runs: several Line segments that turn a corner.
        # Every segment must run in the same flattened direction as the first.
        winder_msg = "This run has winders or turns - a single linear dimension does not apply."
        # Winder / spiral runs are rejected by style. Sketched runs are left to
        # the geometry test below, so a sketched run that is straight still works.
        try:
            if run.StairsRunStyle in (StairsRunStyle.Winder, StairsRunStyle.Spiral):
                self.error = winder_msg
                return
        except Exception:
            pass

        first_dir = None
        for crv in curves:
            seg_dir = flatten(crv.GetEndPoint(1) - crv.GetEndPoint(0))
            if seg_dir is None:
                continue  # zero-length / vertical segment - nothing to compare
            if first_dir is None:
                first_dir = seg_dir
                continue
            # dot > 0.9999 = parallel AND pointing the same way (no turn-back)
            if seg_dir.DotProduct(first_dir) < 0.9999:
                self.error = winder_msg
                return
        if first_dir is not None:
            for i in range(1, len(curves)):
                # consecutive segments must continue on the same line: the
                # sideways (perpendicular) part of any joint gap must be ~0 ft
                gap = curves[i].GetEndPoint(0) - curves[i - 1].GetEndPoint(1)
                gap = XYZ(gap.X, gap.Y, 0.0)
                if abs(gap.CrossProduct(first_dir).Z) > 1.0e-4:
                    self.error = winder_msg
                    return

        self.p_start_local = curves[0].GetEndPoint(0)
        self.p_end_local = curves[-1].GetEndPoint(1)

        direction = flatten(self.p_end_local - self.p_start_local)
        if direction is None:
            self.error = "The run path has no horizontal extent."
            return
        self.dir_local = direction

        self.going_ft = (self.p_end_local - self.p_start_local).DotProduct(self.dir_local)

        # last resort - derive the tread depth from the geometry itself
        if self.tread_depth_ft is None or self.tread_depth_ft < TOL:
            # ActualTreadsNumber respects BeginsWithRiser / EndsWithRiser;
            # risers - 1 is only the fallback when it cannot be read
            num_treads = 0
            try:
                num_treads = int(run.ActualTreadsNumber)
            except Exception:
                num_treads = 0
            if num_treads > 0:
                self.tread_depth_ft = self.going_ft / float(num_treads)
                self.depth_source = "derived from going / actual treads"
                self.notes.append(
                    "Tread depth was not published by the API - derived from the run "
                    "geometry, so the printed depth may be a rounding of the real value.")
            elif self.num_risers > 1:
                self.tread_depth_ft = self.going_ft / float(self.num_risers - 1)
                self.depth_source = "derived from going / (risers - 1)"
                self.notes.append(
                    "Tread depth was not published by the API - derived from the run "
                    "geometry, so the printed depth may be a rounding of the real value.")
            else:
                self.error = ("Tread depth could not be read from the run, the parent "
                              "stair, or derived from the geometry.")
                return

        self.tread_count = int(round(self.going_ft / self.tread_depth_ft))
        if self.tread_count < 1:
            self.error = "Calculated tread count is less than 1."
            return

        # --- host-space equivalents --------------------------------------
        if self.transform is not None:
            self.p_start = self.transform.OfPoint(self.p_start_local)
            self.p_end = self.transform.OfPoint(self.p_end_local)
        else:
            self.p_start = self.p_start_local
            self.p_end = self.p_end_local
        self.dir_host = flatten(self.p_end - self.p_start)

    # -- derived values ---------------------------------------------------

    @property
    def tread_depth_mm(self):
        return to_mm(self.tread_depth_ft)

    @property
    def going_mm(self):
        return to_mm(self.going_ft)

    @property
    def expected_mm(self):
        return self.tread_count * self.tread_depth_mm

    def label(self):
        if self.error:
            return "Run {0}  -  {1}".format(self.index, self.error)
        return "Run {0}   |   {1} treads @ {2} mm   =   {3} mm".format(
            self.index,
            self.tread_count,
            fmt_mm(self.tread_depth_mm),
            fmt_mm(self.expected_mm))


# ---------------------------------------------------------------------------
# Geometry - riser faces at the two ends of the run
# ---------------------------------------------------------------------------

def collect_solids(geometry_element, solids, mode="symbol", tf=None):
    """[(solid, transform)] from an element's geometry.

    mode "symbol": a GeometryInstance is read through GetSymbolGeometry(),
    whose face references are the ones Revit expects for dimensions; the
    instance transform is kept for real positions.
    mode "instance": GetInstanceGeometry(), already in model coordinates.
    Finish-only run types (e.g. marble treads and risers, no structure) come
    wrapped in such an instance, and Revit deletes dimensions made from their
    instance-geometry references.
    """
    if tf is None:
        tf = Transform.Identity
    for geo_obj in geometry_element:
        if isinstance(geo_obj, Solid):
            if geo_obj.Volume > 1.0e-6 and geo_obj.Faces.Size > 0:
                solids.append((geo_obj, tf))
        elif isinstance(geo_obj, GeometryInstance):
            if mode == "symbol":
                collect_solids(geo_obj.GetSymbolGeometry(), solids, mode,
                               tf.Multiply(geo_obj.Transform))
            else:
                collect_solids(geo_obj.GetInstanceGeometry(), solids, mode, tf)


# The kinds of faces to try, in order. (geometry source, geometry mode, report label)
STRATEGIES = [
    ("run", "symbol", "run faces (symbol geometry)"),
    ("run", "instance", "run faces (instance geometry)"),
    ("stairs", "symbol", "faces of the whole stair element"),
]


def get_end_references(run_info, source="run", mode="symbol"):
    """Return (start_ref, end_ref, start_gap_mm, end_gap_mm) in the run's own doc."""
    opts = Options()
    opts.ComputeReferences = True
    opts.IncludeNonVisibleObjects = False
    opts.DetailLevel = ViewDetailLevel.Fine

    element = run_info.run
    box = None
    if source == "stairs":
        try:
            box = run_info.run.get_BoundingBox(None)
            element = run_info.run.GetStairs()
        except Exception:
            element = None
        if element is None or box is None:
            return None, None, None, None

    solids = []
    geom = element.get_Geometry(opts)
    if geom is None:
        return None, None, None, None
    collect_solids(geom, solids, mode)

    p0 = run_info.p_start_local
    direction = run_info.dir_local
    length = run_info.going_ft
    pad = 1.0 / FT_TO_MM

    best_start = [None, 1.0e9]
    best_end = [None, 1.0e9]

    for solid, tf in solids:
        for face in solid.Faces:
            if not isinstance(face, PlanarFace):
                continue
            normal = tf.OfVector(face.FaceNormal)
            # riser / end faces are vertical planes square to the run direction
            if abs(normal.Z) > 0.01:
                continue
            if abs(normal.DotProduct(direction)) < 0.999:
                continue
            face_ref = face.Reference
            if face_ref is None:
                continue
            origin = tf.OfPoint(face.Origin)
            if box is not None:
                # whole-stair faces: keep the ones inside this run
                if not (box.Min.X - pad <= origin.X <= box.Max.X + pad and
                        box.Min.Y - pad <= origin.Y <= box.Max.Y + pad and
                        box.Min.Z - pad <= origin.Z <= box.Max.Z + pad):
                    continue
            dist = (origin - p0).DotProduct(direction)
            if abs(dist) < best_start[1]:
                best_start = [face_ref, abs(dist)]
            if abs(dist - length) < best_end[1]:
                best_end = [face_ref, abs(dist - length)]

    return (best_start[0],
            best_end[0],
            to_mm(best_start[1]) if best_start[0] is not None else None,
            to_mm(best_end[1]) if best_end[0] is not None else None)


# ---------------------------------------------------------------------------
# WPF window
# ---------------------------------------------------------------------------

# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)


class _Sample(object):
    """Example numbers for the preview - nothing is picked yet."""
    def __init__(self, **values):
        self.__dict__.update(values)
        self.error = None


DEFAULT_TEMPLATE = "{N} EQ. TREADS @ {D} MM"
PREVIEW_SAMPLE = _Sample(tread_count=10, tread_depth_mm=275.0, expected_mm=2750.0)
PICK_NOTE = "After Start, pick a run. Picking a whole stair dimensions the run nearest your click."


def below_text(template, run_info):
    """The text written under the dimension, e.g. '10 EQ. TREADS @ 280 MM'."""
    return (template
            .replace("{N}", str(run_info.tread_count))
            .replace("{D}", fmt_mm(run_info.tread_depth_mm))).strip()


def build_preview(run_info, template):
    """The dimension as it will read: the value above the line, the text below."""
    if run_info is None or run_info.error:
        return ""
    return "{0}\n{1}\n{2}".format(fmt_mm(run_info.expected_mm), "-" * 28,
                                  below_text(template, run_info))


def show_options_window(dim_types):
    """The settings window, shown before anything is picked.
    Returns a dict with the user's choices, or None if cancelled."""

    window = bd.load_window(__file__)

    sub_title = window.FindName("SubTitle")
    header_bar = window.FindName("HeaderBar")
    txt_search = window.FindName("TxtSearch")
    lst_types = window.FindName("LstTypes")
    tgl_host = window.FindName("TglHost")
    tgl_link = window.FindName("TglLink")
    txt_pick_note = window.FindName("TxtPickNote")
    txt_offset = window.FindName("TxtOffset")
    txt_prefix = window.FindName("TxtPrefix")
    txt_preview = window.FindName("TxtPreview")
    txt_status = window.FindName("TxtStatus")
    btn_ok = window.FindName("BtnOk")
    btn_cancel = window.FindName("BtnCancel")
    btn_close = window.FindName("BtnClose")

    sub_title.Text = doc.Title
    txt_prefix.Text = DEFAULT_TEMPLATE
    txt_pick_note.Text = PICK_NOTE

    state = {"result": None, "type_map": [], "mode": "host"}

    # -- dimension types ---------------------------------------------------
    def fill_types(needle):
        lst_types.Items.Clear()
        state["type_map"] = []
        needle = (needle or "").strip().lower()
        for name, dim_type in dim_types:
            if needle and needle not in name.lower():
                continue
            state["type_map"].append(dim_type)
            lst_types.Items.Add(name)
        if lst_types.Items.Count > 0:
            lst_types.SelectedIndex = 0

    fill_types(None)

    # -- host / linked model ----------------------------------------------
    def set_mode(mode):
        state["mode"] = mode
        tgl_host.IsChecked = mode == "host"
        tgl_link.IsChecked = mode == "link"

    tgl_host.Click += RoutedEventHandler(lambda s, a: set_mode("host"))
    tgl_link.Click += RoutedEventHandler(lambda s, a: set_mode("link"))
    set_mode("host")

    # -- preview (example numbers: nothing is picked yet) --------------------
    def refresh(sender=None, args=None):
        txt_preview.Text = "Example:\n" + build_preview(PREVIEW_SAMPLE, txt_prefix.Text)
        txt_status.Text = ("Click Start, then pick in the view. These settings apply "
                           "to everything you pick. Esc to finish.")

    # -- events ------------------------------------------------------------
    def on_search(sender, args):
        fill_types(txt_search.Text)

    txt_search.TextChanged += TextChangedEventHandler(on_search)
    txt_prefix.TextChanged += TextChangedEventHandler(refresh)

    def on_drag(sender, args):
        try:
            window.DragMove()
        except Exception:
            pass

    header_bar.MouseLeftButtonDown += MouseButtonEventHandler(on_drag)

    def on_ok(sender, args):
        if lst_types.SelectedIndex < 0:
            txt_status.Text = "Pick a dimension type."
            return
        try:
            offset_mm = float(txt_offset.Text)
        except ValueError:
            txt_status.Text = "Offset must be a number (mm)."
            return
        state["result"] = {
            "mode": state["mode"],
            "dim_type": state["type_map"][lst_types.SelectedIndex],
            "offset_mm": offset_mm,
            "below_template": txt_prefix.Text,
        }
        window.Close()

    def on_cancel(sender, args):
        state["result"] = None
        window.Close()

    btn_ok.Click += RoutedEventHandler(on_ok)
    btn_cancel.Click += RoutedEventHandler(on_cancel)
    btn_close.Click += RoutedEventHandler(on_cancel)

    refresh()

    frame = DispatcherFrame()

    def on_closed(sender, args):
        frame.Continue = False

    window.Closed += EventHandler(on_closed)
    window.Show()
    Dispatcher.PushFrame(frame)

    return state["result"]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():

    # -- view check - 2D plan views only -----------------------------------
    if active_view is None or active_view.IsTemplate:
        alert("Stair Run Dimension", "Open a 2D plan view and run the tool again.")
        return

    plan_types = (ViewType.FloorPlan, ViewType.CeilingPlan,
                  ViewType.EngineeringPlan, ViewType.AreaPlan)

    if not isinstance(active_view, ViewPlan) or active_view.ViewType not in plan_types:
        alert("Stair Run Dimension",
              "This tool only runs in a 2D plan view (floor, ceiling, structural or "
              "area plan).\n\nCurrent view is a {0}."
              .format(active_view.ViewType))
        return

    # -- dimension types ---------------------------------------------------
    dim_types, all_types, problems = collect_dimension_types()

    if not dim_types:
        if all_types:
            # nothing matched the style filter, but types do exist - show them all
            # rather than blocking the user, and say why.
            dim_types = all_types
            report = ("No type reported a Linear style, so every dimension type in the "
                      "project is listed instead. Pick a linear one.")
            if problems:
                report += "\n\nProblems reading types:\n" + "\n".join(problems[:10])
            alert("Stair Run Dimension", report)
        else:
            report = "No DimensionType elements were found in this document at all."
            if problems:
                report += "\n\n" + "\n".join(problems[:10])
            alert("Stair Run Dimension", report)
            return

    # -- settings first, then picking ---------------------------------------
    choice = show_options_window(dim_types)
    if choice is None:
        return
    mode = choice["mode"]
    settings = {
        "dim_type": choice["dim_type"],
        "offset_mm": choice["offset_mm"],
        "below_template": choice["below_template"],
    }

    if mode == "link":
        object_type = ObjectType.LinkedElement
        pick_filter = LinkedStairFilter(doc)
        prompt = "Select a stair run  -  Esc to finish"
    else:
        object_type = ObjectType.Element
        pick_filter = HostStairFilter()
        prompt = "Select a stair run  -  Esc to finish"

    created = 0
    log = []

    # -- pick / create loop, ends on Esc ------------------------------------
    while True:

        try:
            picked = uidoc.Selection.PickObject(object_type, pick_filter, prompt)
        except OperationCanceledException:
            break
        except Exception as ex:
            alert("Stair Run Dimension", "Selection failed:\n{0}".format(ex))
            break

        resolved = resolve_pick(picked, mode)
        if resolved["error"]:
            alert("Stair Run Dimension", resolved["error"])
            continue

        run_infos = resolved["run_infos"]
        preselect = resolved["preselect"]
        link_instance = resolved["link_instance"]

        run_info = run_infos[preselect]

        if run_info.error:
            alert("Stair Run Dimension",
                  "Run {0}: {1}".format(run_info.index, run_info.error))
            continue

        ok, message = create_dimension(run_info, settings, link_instance)
        if ok:
            created += 1
        if message:
            log.append(message)

    # -- session summary ----------------------------------------------------
    if created == 0 and not log:
        return

    lines = ["Dimensions created: {0}".format(created)]
    if log:
        lines.append("")
        lines.extend(log)

    alert("Stair Run Dimension", "\n".join(lines))


def resolve_pick(picked, mode):
    """Turn a picked reference into run data. Never raises."""
    out = {"error": None, "run_infos": None, "preselect": 0,
           "link_instance": None, "source_label": ""}

    host_element = doc.GetElement(picked.ElementId)
    link_instance = None
    source_doc = doc
    element = host_element

    if isinstance(host_element, RevitLinkInstance):
        link_instance = host_element
        source_doc = link_instance.GetLinkDocument()
        if source_doc is None:
            out["error"] = "That link is not loaded."
            return out
        linked_id = picked.LinkedElementId
        if linked_id is None or linked_id == ElementId.InvalidElementId:
            out["error"] = ("The pick returned the link instance rather than an element "
                            "inside it. Nested links are not supported.")
            return out
        element = source_doc.GetElement(linked_id)
    elif mode == "link":
        out["error"] = "That pick did not come from a Revit link."
        return out

    if element is None:
        out["error"] = "Nothing usable was selected."
        return out

    runs = []
    if isinstance(element, StairsRun):
        runs = [element]
    elif isinstance(element, Stairs):
        for run_id in element.GetStairsRuns():
            run_element = source_doc.GetElement(run_id)
            if run_element is not None:
                runs.append(run_element)
    else:
        out["error"] = "Selected element is a {0}, not a stair.".format(
            type(element).__name__)
        return out

    if not runs:
        out["error"] = "That stair has no runs."
        return out

    run_infos = []
    for i, run in enumerate(runs):
        run_infos.append(RunInfo(run, i + 1, link_instance))

    # which run did the click land on?
    preselect = 0
    try:
        click_point = picked.GlobalPoint
        if click_point is not None:
            if link_instance is not None:
                click_point = link_instance.GetTotalTransform().Inverse.OfPoint(click_point)
            best = [0, 1.0e12]
            for i, run_info in enumerate(run_infos):
                if run_info.error:
                    continue
                mid = (run_info.p_start_local + run_info.p_end_local).Multiply(0.5)
                dist = XYZ(mid.X - click_point.X, mid.Y - click_point.Y, 0.0).GetLength()
                if dist < best[1]:
                    best = [i, dist]
            preselect = best[0]
    except Exception:
        preselect = 0

    if link_instance is not None:
        out["source_label"] = "Linked model: {0}".format(source_doc.Title)
    else:
        out["source_label"] = "Host model: {0}".format(doc.Title)

    out["run_infos"] = run_infos
    out["preselect"] = preselect
    out["link_instance"] = link_instance
    return out


def create_dimension(run_info, settings, link_instance):
    """Place one dimension. Returns (created, message_or_None).

    Each kind of face in STRATEGIES is tried in turn. A dimension only counts
    once it has survived the commit: Revit can accept NewDimension and then
    delete it while committing (invalid references), and the transaction
    still reports Committed.
    """
    attempts = []
    group = TransactionGroup(doc, "Stair Run Dimension")
    group.Start()
    try:
        for source, mode, label in STRATEGIES:
            result = try_dimension(run_info, settings, link_instance, source, mode)
            if result["ok"]:
                group.Assimilate()
                lines = ["Run {0}: faces used - {1}".format(run_info.index, label)]
                for tried, why in attempts:
                    lines.append("   (tried {0} first: {1})".format(tried, why))
                lines.extend(result["messages"])
                if run_info.notes:
                    lines.append("Run {0}: {1}".format(run_info.index, " ".join(run_info.notes)))
                return True, "\n".join(lines)
            attempts.append((label, result["reason"]))
            if result.get("final"):
                break
    except Exception:
        if group.HasStarted() and not group.HasEnded():
            group.RollBack()
        raise

    if group.HasStarted() and not group.HasEnded():
        group.RollBack()
    lines = ["Run {0}: NO DIMENSION PLACED".format(run_info.index)]
    for tried, why in attempts:
        lines.append("   {0}: {1}".format(tried, why))
    return False, "\n".join(lines)


def try_dimension(run_info, settings, link_instance, source, mode):
    """One attempt in its own transaction.
    Returns {"ok", "messages", "reason", "final"}."""
    out = {"ok": False, "messages": [], "reason": "", "final": False}

    # -- references --------------------------------------------------------
    try:
        ref_start, ref_end, gap_start, gap_end = get_end_references(run_info, source, mode)
    except Exception as ex:
        out["reason"] = "geometry unreadable - {0}".format(ex)
        return out

    if ref_start is None or ref_end is None:
        out["reason"] = "no dimensionable riser faces at the run ends (sloped or non-planar risers)"
        return out

    slack = run_info.tread_depth_mm * 0.75
    if gap_start > slack or gap_end > slack:
        out["reason"] = ("end faces sit {0} mm / {1} mm off the run path ends - "
                         "skipped rather than dimensioned wrong"
                         .format(fmt_mm(gap_start), fmt_mm(gap_end)))
        return out

    if link_instance is not None:
        try:
            ref_start = ref_start.CreateLinkReference(link_instance)
            ref_end = ref_end.CreateLinkReference(link_instance)
        except Exception as ex:
            out["reason"] = "faces could not be referenced through the link ({0})".format(ex)
            return out

    # -- dimension line, always parallel to the run ------------------------
    direction = run_info.dir_host
    perp = XYZ(direction.Y, -direction.X, 0.0)

    offset_mm = settings["offset_mm"]
    sign = -1.0 if offset_mm < 0 else 1.0
    offset_ft = sign * ((run_info.width_ft * 0.5) + (abs(offset_mm) / FT_TO_MM))
    shift = perp.Multiply(offset_ft)

    z = run_info.p_start.Z
    pt_a = XYZ(run_info.p_start.X, run_info.p_start.Y, z).Add(shift)
    pt_b = XYZ(run_info.p_end.X, run_info.p_end.Y, z).Add(shift)

    if pt_a.DistanceTo(pt_b) < 1.0e-6:
        out["reason"] = "dimension line has zero length"
        out["final"] = True
        return out

    dim_line = Line.CreateBound(pt_a, pt_b)

    below = below_text(settings["below_template"], run_info)

    # -- create ------------------------------------------------------------
    log = bd.FailureLog()
    t = Transaction(doc, "Stair Run Dimension")
    t.Start()
    bd.make_silent(t, log)
    try:
        ref_array = ReferenceArray()
        ref_array.Append(ref_start)
        ref_array.Append(ref_end)

        dim = doc.Create.NewDimension(active_view, dim_line, ref_array,
                                      settings["dim_type"])
        if dim is None:
            raise Exception("NewDimension returned nothing")
        dim_id = dim.Id

        # the measured length stays above the line, the tread text goes under it
        dim.Below = below

        status = t.Commit()
    except Exception as ex:
        # only roll back a transaction that is still open
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        out["reason"] = "Revit would not create it - {0}".format(ex)
        return out

    revit_said = [text for (text, _action) in log.handled] + list(log.fatal)
    said = (" (Revit: " + " / ".join(revit_said) + ")") if revit_said else ""

    # Commit can return RolledBack (e.g. failure handling) without raising
    if status != TransactionStatus.Committed:
        out["reason"] = "Revit rolled it back{0}".format(said)
        return out

    kept = doc.GetElement(dim_id)
    if kept is None or not kept.IsValidObject:
        out["reason"] = "Revit deleted it while committing{0}".format(said)
        return out

    out["ok"] = True
    if revit_said:
        out["messages"].append("Run {0}: Revit messages answered - {1}".format(
            run_info.index, " / ".join(revit_said)))

    # -- warnings worth carrying to the summary ----------------------------
    try:
        measured = to_mm(kept.Value) if kept.Value is not None else None
    except Exception:
        measured = None
    if measured is not None and abs(measured - run_info.expected_mm) > 1.0:
        out["messages"].append(
            "Run {0}: reads {1} mm but {2} treads x {3} mm = {4} mm - "
            "check nosing or an extended top/bottom riser."
            .format(run_info.index, fmt_mm(measured), run_info.tread_count,
                    fmt_mm(run_info.tread_depth_mm), fmt_mm(run_info.expected_mm)))
    return out


main()