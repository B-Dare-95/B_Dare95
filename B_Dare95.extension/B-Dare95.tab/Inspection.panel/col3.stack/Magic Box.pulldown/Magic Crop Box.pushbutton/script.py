# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Draw a box around any area in a plan, section or elevation, and a copy of that view opens, cropped to just that area.
The copy keeps the view's annotations and detail lines, and uses the same view template as the view you started from.
Annotation Crop is turned on, so tags and text outside the box are hidden too.
The same copy is reused every time you run it from the same view, so your project doesn't fill up with extra views.
__________________________________________________
How-to:

-> Open a plan, ceiling plan, section, elevation or callout view
-> Click on the button
-> Drag a rectangle around the area you want to see
-> A copy of the view opens, cropped to that area
-> Shift+Click to change how the view is copied, the copy's name, or to make a new copy every time
__________________________________________________
Author: Mohamed Bedair"""

__author__ = "Mohamed Bedair"

import json
import traceback

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import EventHandler
from System.Windows import RoutedEventHandler, Visibility
from System.Windows.Threading import Dispatcher, DispatcherFrame

from Autodesk.Revit.DB import (
    BuiltInParameter,
    Element,
    ElementId,
    FilteredElementCollector,
    Transaction,
    TransactionStatus,
    View,
    Viewport,
    ViewDuplicateOption,
    ViewType,
    XYZ,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import PickBoxStyle

from pyrevit import script
import bd_core as bd

doc = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument

CMD_NAME = "Magic Crop Box"

# Flip to True to get stage-by-stage output in the pyRevit console.
DEBUG = False

MIN_PICK_DIAGONAL = 0.03
MIN_CROP_EDGE = 0.5

# View types that have a rectangular 2D crop this tool can set.
# 3D views are left to Magic 3D Box.
CROPPABLE_TYPES = (ViewType.FloorPlan, ViewType.CeilingPlan,
                   ViewType.EngineeringPlan, ViewType.AreaPlan,
                   ViewType.Section, ViewType.Elevation, ViewType.Detail)

VIEW_TOKEN = "{view}"
DEFAULT_NAME = "{view} - Magic Crop"

MODE_DUPLICATE = "duplicate"
MODE_DETAILING = "detailing"
MODE_DEPENDENT = "dependent"

MODE_OPTIONS = {
    MODE_DUPLICATE: ViewDuplicateOption.Duplicate,
    MODE_DETAILING: ViewDuplicateOption.WithDetailing,
    MODE_DEPENDENT: ViewDuplicateOption.AsDependent,
}

# Bumped whenever the saved-settings shape changes, so stale entries from
# an older build fall back to the defaults instead of being half-read.
SETTINGS_VERSION = 2

DEFAULTS = {
    "v": SETTINGS_VERSION,
    "mode": MODE_DETAILING,
    "name": DEFAULT_NAME,
    "reuse": True,
    "show_crop": True,
}


def log(msg):
    if DEBUG:
        print("[MCB] {0}".format(msg))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def eid_value(eid):
    return None if eid is None else bd.eid_int(eid)


def is_valid(eid):
    return eid is not None and eid_value(eid) > 0


def view_name(view):
    try:
        return Element.Name.__get__(view)
    except Exception:
        return view.Name


def set_view_name(view, name):
    Element.Name.__set__(view, name)


# ---------------------------------------------------------------------------
# Settings storage  (one JSON string, same for every project)
# ---------------------------------------------------------------------------

def load_settings():
    cfg = script.get_config("magiccropbox")
    raw = cfg.get_option("store", "{}")
    try:
        saved = json.loads(raw)
    except Exception:
        saved = {}
    settings = dict(DEFAULTS)
    if saved.get("v") == SETTINGS_VERSION:
        settings.update(saved)
    if settings.get("mode") not in MODE_OPTIONS:
        settings["mode"] = MODE_DETAILING
    if VIEW_TOKEN not in (settings.get("name") or ""):
        settings["name"] = DEFAULT_NAME
    return settings


def save_settings(settings):
    cfg = script.get_config("magiccropbox")
    cfg.store = json.dumps(settings)
    script.save_config()


# ---------------------------------------------------------------------------
# Settings window
# ---------------------------------------------------------------------------

# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)

def show_settings(settings):
    """Returns the edited settings, or None when cancelled."""
    window = bd.load_window(__file__)

    mode_btns = {
        MODE_DUPLICATE: window.FindName("ModeDuplicate"),
        MODE_DETAILING: window.FindName("ModeDetailing"),
        MODE_DEPENDENT: window.FindName("ModeDependent"),
    }
    name_box = window.FindName("CopyName")
    name_error = window.FindName("NameError")
    reuse_box = window.FindName("ReuseCopy")
    crop_box = window.FindName("ShowCrop")
    ok_btn = window.FindName("OkBtn")
    cancel_btn = window.FindName("CancelBtn")

    # IronPython 2.7 has no nonlocal - mutable containers instead.
    state = {"mode": settings["mode"], "result": None}
    frame = DispatcherFrame()

    def show_mode():
        for key, btn in mode_btns.items():
            btn.IsChecked = (key == state["mode"])

    def make_mode_handler(key):
        def handler(sender, args):
            state["mode"] = key
            show_mode()
        return handler

    for key, btn in mode_btns.items():
        btn.Click += RoutedEventHandler(make_mode_handler(key))

    show_mode()
    name_box.Text = settings["name"]
    reuse_box.IsChecked = bool(settings["reuse"])
    crop_box.IsChecked = bool(settings["show_crop"])

    def on_ok(sender, args):
        name = (name_box.Text or "").strip()
        if VIEW_TOKEN not in name:
            name_error.Visibility = Visibility.Visible
            return
        state["result"] = {
            "v": SETTINGS_VERSION,
            "mode": state["mode"],
            "name": name,
            "reuse": bool(reuse_box.IsChecked),
            "show_crop": bool(crop_box.IsChecked),
        }
        window.Close()

    def on_cancel(sender, args):
        state["result"] = None
        window.Close()

    def on_closed(sender, args):
        frame.Continue = False

    ok_btn.Click += RoutedEventHandler(on_ok)
    cancel_btn.Click += RoutedEventHandler(on_cancel)
    window.Closed += EventHandler(on_closed)

    window.Topmost = True
    window.Show()
    window.Activate()
    Dispatcher.PushFrame(frame)

    return state["result"]


# ---------------------------------------------------------------------------
# Finding / making the copy
# ---------------------------------------------------------------------------

def all_view_names(document):
    names = set()
    for v in FilteredElementCollector(document).OfClass(View):
        if not v.IsTemplate:
            names.add(view_name(v))
    return names


def unique_name(base, taken):
    if base not in taken:
        return base
    i = 2
    while "{0} {1}".format(base, i) in taken:
        i += 1
    return "{0} {1}".format(base, i)


def find_copy(document, name, source):
    """An existing copy to reuse: same name and same kind of view."""
    for v in FilteredElementCollector(document).OfClass(View):
        if v.IsTemplate or eid_value(v.Id) == eid_value(source.Id):
            continue
        if v.ViewType == source.ViewType and view_name(v) == name:
            return v
    return None


def duplicate_view(source, mode):
    """Duplicate the source view. Returns (new_view, mode_used).

    A dependent source can't be duplicated as dependent itself - its primary
    is used instead, so the copy ends up as a sibling dependent. If the
    chosen option still isn't allowed, a plain Duplicate is made.
    """
    option = MODE_OPTIONS[mode]
    base = source

    if mode == MODE_DEPENDENT:
        try:
            primary_id = source.GetPrimaryViewId()
        except Exception:
            primary_id = None
        if is_valid(primary_id):
            base = doc.GetElement(primary_id)

    if not base.CanViewBeDuplicated(option):
        log("{0} not allowed, falling back to Duplicate".format(mode))
        base, option, mode = source, ViewDuplicateOption.Duplicate, MODE_DUPLICATE
        if not base.CanViewBeDuplicated(option):
            raise Exception("Revit does not allow this view to be duplicated.")

    new_id = base.Duplicate(option)
    return doc.GetElement(new_id), mode


def is_on_sheet(document, view):
    for vp in FilteredElementCollector(document).OfClass(Viewport):
        if eid_value(vp.ViewId) == eid_value(view.Id):
            return True
    return False


def can_rebuild(document, view):
    """A reused copy is rebuilt (deleted and duplicated again) so it picks up
    annotations added to the parent since last time. Not when it sits on a
    sheet or has dependent views - deleting would take those with it."""
    if is_on_sheet(document, view):
        return False
    try:
        if view.GetDependentViewIds().Count:
            return False
    except Exception:
        pass
    return True


def follow_template(copy, source):
    """Give the copy the same view template as the parent view (or none).

    Set explicitly because a duplicate can pick up the view type's
    'template for new views' instead. Dependent views inherit the template
    from their primary, where the parameter is read-only - skipped.
    """
    param = copy.get_Parameter(BuiltInParameter.VIEW_TEMPLATE)
    if param is None or param.IsReadOnly:
        return
    wanted = source.ViewTemplateId
    if wanted is None:
        wanted = ElementId.InvalidElementId
    if eid_value(param.AsElementId()) != eid_value(wanted):
        param.Set(wanted)


# ---------------------------------------------------------------------------
# Cropping
# ---------------------------------------------------------------------------

def free_the_crop(view):
    """Remove anything that would stop the crop box from being set:
    a scope box, a non-rectangular crop shape, or a split crop."""
    param = view.get_Parameter(BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
    if param is not None and not param.IsReadOnly and is_valid(param.AsElementId()):
        param.Set(ElementId.InvalidElementId)

    mgr = view.GetCropRegionShapeManager()
    try:
        if mgr.Split:
            mgr.RemoveSplit()
    except Exception:
        log("could not remove split:\n" + traceback.format_exc())
    if mgr.ShapeSet:
        mgr.RemoveCropRegionShape()


def crop_to_pick(view, p1, p2):
    """Set the view's rectangular crop to the two picked corners.

    The corners are taken into the crop box's own frame, so corner order and
    rotated views don't matter. The crop depth (near / far) is kept.
    """
    box = view.CropBox
    inv = box.Transform.Inverse
    a = inv.OfPoint(p1)
    b = inv.OfPoint(p2)

    min_x, max_x = min(a.X, b.X), max(a.X, b.X)
    min_y, max_y = min(a.Y, b.Y), max(a.Y, b.Y)

    # Keep tiny picks usable: grow them around their centre.
    if max_x - min_x < MIN_CROP_EDGE:
        mid = (min_x + max_x) / 2.0
        min_x, max_x = mid - MIN_CROP_EDGE / 2.0, mid + MIN_CROP_EDGE / 2.0
    if max_y - min_y < MIN_CROP_EDGE:
        mid = (min_y + max_y) / 2.0
        min_y, max_y = mid - MIN_CROP_EDGE / 2.0, mid + MIN_CROP_EDGE / 2.0

    log("crop x {0:.2f}..{1:.2f}  y {2:.2f}..{3:.2f}".format(
        min_x, max_x, min_y, max_y))

    box.Min = XYZ(min_x, min_y, box.Min.Z)
    box.Max = XYZ(max_x, max_y, box.Max.Z)
    view.CropBox = box


def activate_annotation_crop(view):
    """Turn on Annotation Crop so tags / text outside the crop are hidden.
    The offsets are left as they are. Skipped where the view can't have one."""
    try:
        if not view.GetCropRegionShapeManager().CanHaveAnnotationCrop:
            return
    except Exception:
        return
    param = view.get_Parameter(BuiltInParameter.VIEWER_ANNOTATION_CROP_ACTIVE)
    if param is not None and not param.IsReadOnly and param.AsInteger() != 1:
        param.Set(1)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    source = uidoc.ActiveGraphicalView

    if (source is None or source.IsTemplate
            or source.ViewType not in CROPPABLE_TYPES):
        bd.alert("Run this tool from a plan, ceiling plan, section, "
                 "elevation or callout view.", CMD_NAME)
        return

    settings = load_settings()

    try:
        forced = bool(__shiftclick__)
    except NameError:
        forced = False

    if forced:
        edited = show_settings(settings)
        if edited is None:
            return
        settings = edited
        save_settings(settings)

    # --- pick -------------------------------------------------------------
    prompt = "Drag a rectangle around the area to crop (hold the left mouse button)"
    while True:
        try:
            picked = uidoc.Selection.PickBox(PickBoxStyle.Crossing, prompt)
        except OperationCanceledException:
            return

        if picked.Max.DistanceTo(picked.Min) >= MIN_PICK_DIAGONAL:
            break

        if not bd.confirm(
                "Hold the left mouse button down while dragging the rectangle.\n\n"
                "Try again?",
                CMD_NAME):
            return

    # --- find or make the copy ---------------------------------------------
    source_name = view_name(source)
    wanted_name = settings["name"].replace(VIEW_TOKEN, source_name)

    copy = find_copy(doc, wanted_name, source) if settings["reuse"] else None

    # With Detailing copies the annotations only once, when the copy is made.
    # Rebuild a reused copy so detail lines / tags added since then show up.
    rebuild = (copy is not None and settings["mode"] == MODE_DETAILING
               and can_rebuild(doc, copy))

    created = copy is None or rebuild
    mode_used = settings["mode"]

    t = Transaction(doc, CMD_NAME)
    t.Start()
    try:
        if rebuild:
            doc.Delete(copy.Id)
            copy = None

        if created:
            copy, mode_used = duplicate_view(source, settings["mode"])
            set_view_name(copy, unique_name(wanted_name, all_view_names(doc)))
            doc.Regenerate()

        # Template before the crop, so nothing the template sets can move it.
        follow_template(copy, source)
        free_the_crop(copy)
        copy.CropBoxActive = True
        crop_to_pick(copy, picked.Min, picked.Max)
        activate_annotation_crop(copy)
        copy.CropBoxVisible = bool(settings["show_crop"])

        status = t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        bd.alert("Could not crop the view copy.", CMD_NAME,
                 details=traceback.format_exc())
        return

    # Commit() returns RolledBack (it does not raise) when Revit's failure
    # handling undoes the change - never open a view that isn't there.
    if status != TransactionStatus.Committed:
        bd.alert("Revit rolled back the change ({0}). No view was made.".format(
            status), CMD_NAME)
        return

    if created and mode_used != settings["mode"]:
        bd.alert("This view can't be copied the way you chose, so a plain "
                 "Duplicate was made instead.", CMD_NAME)

    # --- show -------------------------------------------------------------
    uidoc.ActiveView = copy

    for uiview in uidoc.GetOpenUIViews():
        if eid_value(uiview.ViewId) == eid_value(copy.Id):
            uiview.ZoomToFit()
            break


try:
    main()
except Exception:
    bd.alert("{0} failed.".format(CMD_NAME), CMD_NAME,
             details=traceback.format_exc())
