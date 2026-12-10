# -*- coding: utf-8 -*-
__doc__ = """Copies view templates, drafting views, legends and schedules from one model into one or more other models.

The source can be any open project, or a closed .rvt file that is read in the background (read-only, never shown and never changed). Name clashes are handled per row: Replace, Keep both or Skip. Replace switches the target's views to the new template, and drafting views, legends and schedules go back on the same sheets.

How-to:
-> Pick the source model, or click Browse... for a closed file
-> Check the models to send to
-> Check the view templates, drafting views, legends and schedules to send
-> Choose what happens when a name already exists
-> Click Review..., then Transfer

Author: Mohamed Bedair"""

import os
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import EventHandler
from System.Collections.Generic import List
from System.Windows import (CornerRadius, RoutedEventHandler, TextTrimming,
                            TextWrapping, Thickness, VerticalAlignment, Visibility,
                            FontWeights)
from System.Windows.Controls import (Border, CheckBox, ColumnDefinition, ComboBox,
                                     Grid, Orientation, SelectionChangedEventHandler,
                                     StackPanel, TextBlock, TextChangedEventHandler,
                                     WrapPanel)
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Input import Cursors
from System.Windows.Media import BrushConverter
from System.Windows import GridLength, GridUnitType

from Autodesk.Revit.DB import (BasicFileInfo, BuiltInCategory, CheckoutStatus,
                               CopyPasteOptions, DetachFromCentralOption,
                               DuplicateTypeAction, ElementId,
                               ElementTransformUtils, FilteredElementCollector,
                               IDuplicateTypeNamesHandler, ModelPathUtils,
                               OpenOptions, ReferenceableViewUtils, SubTransaction,
                               Transaction, TransactionGroup, TransactionStatus,
                               Transform, View, ViewDrafting, ViewDuplicateOption,
                               ViewFamily, ViewFamilyType, ViewSchedule, ViewType, Viewport,
                               ScheduleSheetInstance, Category,
                               WorksetConfiguration, WorksetConfigurationOption,
                               WorksharingUtils)
from bd_combo_search import make_combo_searchable
import bd_core as bd

uiapp = __revit__
app = uiapp.Application
active_doc = uiapp.ActiveUIDocument.Document

TOOL_NAME = "View Bridge"
TEMPLATES, DRAFTING, LEGENDS, SCHEDULES = "templates", "drafting", "legends", "schedules"
KINDS = [TEMPLATES, DRAFTING, LEGENDS, SCHEDULES]
KIND_LABEL = {TEMPLATES: u"View Templates", DRAFTING: u"Drafting Views", LEGENDS: u"Legends",
              SCHEDULES: u"Schedules"}
KIND_ONE = {TEMPLATES: u"view template", DRAFTING: u"drafting view", LEGENDS: u"legend",
            SCHEDULES: u"schedule"}
KIND_COL = {TEMPLATES: u"VIEW TYPE", DRAFTING: u"SCALE", LEGENDS: u"SCALE",
            SCHEDULES: u"CATEGORY"}

REPLACE, KEEP, SKIP, ADD = "replace", "keep", "skip", "add"
ACTIONS = [(REPLACE, u"Replace"), (KEEP, u"Keep both"), (SKIP, u"Skip")]
ACTION_LABEL = dict(ACTIONS)

SAME, DIFF = "same", "diff"
TEMP_TAG = u" ~bd-transfer"

VIEW_TYPE_LABEL = {
    ViewType.FloorPlan: u"Floor Plan", ViewType.CeilingPlan: u"Ceiling Plan",
    ViewType.EngineeringPlan: u"Structural Plan", ViewType.AreaPlan: u"Area Plan",
    ViewType.Section: u"Section", ViewType.Elevation: u"Elevation",
    ViewType.Detail: u"Detail View", ViewType.ThreeD: u"3D View",
    ViewType.DraftingView: u"Drafting View", ViewType.Legend: u"Legend",
    ViewType.Schedule: u"Schedule", ViewType.Walkthrough: u"Walkthrough",
    ViewType.Rendering: u"Rendering", ViewType.DrawingSheet: u"Sheet",
    ViewType.PanelSchedule: u"Panel Schedule",
}

CHIP_COLORS = {None: ("#0E2A18", "#A7F0BA"), SAME: ("#3A2E06", "#FDDC69"),
               DIFF: ("#3A1416", "#FFB3B8")}
MSG_COLORS = {"error": ("#3A1416", "#FFB3B8"), "info": ("#262626", "#A8A8A8"),
              "ok": ("#0E2A18", "#A7F0BA")}

_bc = BrushConverter()


def brush(hex_value):
    return _bc.ConvertFromString(hex_value)


def plural(n, word):
    return u"{0} {1}{2}".format(n, word, u"" if n == 1 else u"s")


def short_title(d, limit=22):
    t = d.Title
    if t.lower().endswith(".rvt"):
        t = t[:-4]
    return t if len(t) <= limit else t[:limit - 1] + u"\u2026"


def norm_path(p):
    try:
        return os.path.normcase(os.path.abspath(p))
    except Exception:
        return (p or u"").lower()


# =============================================================================
#  Revit helpers
# =============================================================================

class UseDestinationTypes(IDuplicateTypeNamesHandler):
    """Same-name types (line styles, text types, families...) keep the
    target's version instead of showing Revit's Duplicate Types dialog."""

    def OnDuplicateTypeNamesFound(self, args):
        return DuplicateTypeAction.UseDestinationTypes


def copy_options():
    opts = CopyPasteOptions()
    opts.SetDuplicateTypeNamesHandler(UseDestinationTypes())
    return opts


def kind_of(view):
    if view.IsTemplate:
        return TEMPLATES
    if view.ViewType == ViewType.DraftingView:
        return DRAFTING
    if view.ViewType == ViewType.Legend:
        return LEGENDS
    if isinstance(view, ViewSchedule) and is_user_schedule(view):
        return SCHEDULES
    return None


def is_user_schedule(view):
    """Schedules, quantities, material takeoffs, key schedules, sheet / view
    lists and note blocks. Revision schedules inside title blocks and Revit's
    internal keynote schedule are left out."""
    for attr in ("IsTitleblockRevisionSchedule", "IsInternalKeynoteSchedule"):
        try:
            if getattr(view, attr):
                return False
        except Exception:
            pass
    return True


def schedule_info(d, view):
    """(category label, field count) for the schedule list."""
    label, fields = u"-", 0
    try:
        sd = view.Definition
        fields = sd.GetFieldCount()
        cid = sd.CategoryId
        if cid is None or cid == ElementId.InvalidElementId:
            label = u"Multi-Category"
        else:
            cat = Category.GetCategory(d, cid)
            label = cat.Name if cat is not None else u"-"
        try:
            if sd.IsKeySchedule:
                label = u"Key: " + label
            elif sd.IsMaterialTakeoff:
                label = u"Material: " + label
        except Exception:
            pass
    except Exception:
        pass
    return label, fields


def views_of_kind(d, kind):
    out = []
    for v in FilteredElementCollector(d).OfClass(View):
        try:
            if kind_of(v) == kind:
                out.append(v)
        except Exception:
            pass
    return out


def view_type_label(view):
    return VIEW_TYPE_LABEL.get(view.ViewType, str(view.ViewType))


def owned_ids(d, view):
    """Elements drawn in a drafting view / legend that can be copied to
    another view. Group members are left out (the group carries them)."""
    ids = List[ElementId]()
    vid = bd.eid_int(view.Id)
    try:
        col = FilteredElementCollector(d, view.Id).WhereElementIsNotElementType()
    except Exception:
        return ids
    for el in col:
        try:
            if el.OwnerViewId is None or bd.eid_int(el.OwnerViewId) != vid:
                continue
            if el.Category is None or isinstance(el, View):
                continue
            if el.GroupId is not None and el.GroupId != ElementId.InvalidElementId:
                continue
            ids.Add(el.Id)
        except Exception:
            pass
    return ids


def template_filter_names(d, view):
    names = []
    try:
        for fid in view.GetFilters():
            f = d.GetElement(fid)
            if f is not None:
                names.append(bd.element_name(f))
    except Exception:
        pass
    return names


def owned_by_other(d, eid):
    if not d.IsWorkshared:
        return False
    try:
        return WorksharingUtils.GetCheckoutStatus(d, eid) == CheckoutStatus.OwnedByOtherUser
    except Exception:
        return False


def names_in(d, kind):
    out = set()
    for v in views_of_kind(d, kind):
        out.add(bd.element_name(v, u""))
    return out


def unique_name(d, kind, base):
    taken = names_in(d, kind)
    n = 2
    while True:
        cand = u"{0} ({1})".format(base, n)
        if cand not in taken:
            return cand
        n += 1


def set_name(view, name, d, kind):
    """Rename; if Revit refuses (name taken elsewhere), use 'name (n)'."""
    try:
        view.Name = name
        return name
    except Exception:
        alt = unique_name(d, kind, name)
        view.Name = alt
        return alt


def temp_rename(view, d, kind):
    taken = names_in(d, kind)
    base = bd.element_name(view, u"view") + TEMP_TAG
    cand, n = base, 2
    while cand in taken:
        cand = u"{0}{1}".format(base, n)
        n += 1
    view.Name = cand


def views_using_template(d, template_id):
    tid = bd.eid_int(template_id)
    out = []
    for v in FilteredElementCollector(d).OfClass(View):
        try:
            if not v.IsTemplate and bd.eid_int(v.ViewTemplateId) == tid:
                out.append(v)
        except Exception:
            pass
    return out


def open_background(path):
    """Open a closed .rvt in the background, read-only use only. Workshared
    files are detached (the central is never touched) with their worksets
    closed: view-specific elements live on the view's own workset, which
    always opens, so drafting views and legends come through complete."""
    mp = ModelPathUtils.ConvertUserVisiblePathToModelPath(path)
    opts = OpenOptions()
    try:
        info = BasicFileInfo.Extract(path)
        if info.IsWorkshared:
            opts.DetachFromCentralOption = DetachFromCentralOption.DetachAndPreserveWorksets
            opts.SetOpenWorksetsConfiguration(
                WorksetConfiguration(WorksetConfigurationOption.CloseAllWorksets))
    except Exception:
        pass
    return app.OpenDocumentFile(mp, opts)


# =============================================================================
#  data
# =============================================================================

class Item(object):
    def __init__(self, d, view, kind):
        self.view = view
        self.id = view.Id
        self.kind = kind
        self.name = bd.element_name(view, u"<unnamed>")
        self.vtype = view.ViewType
        self.filters = []
        self.count = 0
        if kind == TEMPLATES:
            self.type_label = view_type_label(view)
            self.filters = template_filter_names(d, view)
        elif kind == SCHEDULES:
            self.type_label, self.count = schedule_info(d, view)
        else:
            try:
                self.type_label = u"1 : {0}".format(view.Scale)
            except Exception:
                self.type_label = u"-"
            self.count = owned_ids(d, view).Count
        self.checked = False
        self.action = None


class Target(object):
    def __init__(self, d):
        self.doc = d
        self.title = d.Title
        self.short = short_title(d)
        self.checked = False
        self.refresh()

    def refresh(self):
        self.index = {}
        for kind in KINDS:
            by_name = {}
            for v in views_of_kind(self.doc, kind):
                by_name.setdefault(bd.element_name(v, u""), []).append(v)
            self.index[kind] = by_name
        self.legend_count = sum(len(v) for v in self.index[LEGENDS].values())

    def match(self, item):
        """(status, existing view): status None = new, SAME, or DIFF (a
        template of another view type has the name)."""
        found = self.index[item.kind].get(item.name) or []
        if not found:
            return None, None
        if item.kind == TEMPLATES:
            for v in found:
                if v.ViewType == item.vtype:
                    return SAME, v
            return DIFF, found[0]
        return SAME, found[0]


def project_docs():
    out = []
    for d in app.Documents:
        try:
            if d.IsFamilyDocument or d.IsLinked:
                continue
        except Exception:
            continue
        out.append(d)
    return out


# =============================================================================
#  transfer
# =============================================================================

class SkipItem(Exception):
    pass


class TargetResult(object):
    def __init__(self, target):
        self.target = target
        self.added, self.replaced, self.kept, self.skipped = [], [], [], []
        self.failed = []        # (item, reason)
        self.notes = []
        self.log = bd.FailureLog()

    @property
    def changed(self):
        return bool(self.added or self.replaced or self.kept)


def copy_contents(sdoc, src_view, dst_view):
    ids = owned_ids(sdoc, src_view)
    if ids.Count:
        ElementTransformUtils.CopyElements(src_view, ids, dst_view, Transform.Identity,
                                           copy_options())


def copy_view(sdoc, item, tdoc, res):
    """Copy one view into tdoc and return the new View."""
    new_view, error = None, None
    st = SubTransaction(tdoc)
    st.Start()
    try:
        ids = List[ElementId]()
        ids.Add(item.id)
        copied = ElementTransformUtils.CopyElements(sdoc, ids, tdoc, Transform.Identity,
                                                    copy_options())
        for cid in copied:
            el = tdoc.GetElement(cid)
            if isinstance(el, View) and kind_of(el) == item.kind:
                new_view = el
                break
        if new_view is None:
            raise Exception(u"Revit copied nothing")
        st.Commit()
    except Exception as ex:
        error = ex
        new_view = None
        if st.HasStarted() and not st.HasEnded():
            st.RollBack()

    if item.kind in (TEMPLATES, SCHEDULES):
        if new_view is None:
            raise Exception(u"Revit would not copy it: {0}".format(error))
        return new_view

    if new_view is not None:
        # Some Revit versions copy the view but not what is drawn in it.
        try:
            tdoc.Regenerate()
        except Exception:
            pass
        if item.count and owned_ids(tdoc, new_view).Count == 0:
            copy_contents(sdoc, item.view, new_view)
        return new_view

    # Fallbacks: build the view in the target, then copy the drawing into it.
    if item.kind == DRAFTING:
        vft = None
        for t in FilteredElementCollector(tdoc).OfClass(ViewFamilyType):
            if t.ViewFamily == ViewFamily.Drafting:
                vft = t
                break
        if vft is None:
            raise Exception(u"no drafting view type in this model")
        new_view = ViewDrafting.Create(tdoc, vft.Id)
        res.notes.append(u"{0}: built as a new drafting view, drawing copied in.".format(item.name))
    else:
        base = None
        for v in views_of_kind(tdoc, LEGENDS):
            if v.CanViewBeDuplicated(ViewDuplicateOption.Duplicate):
                base = v
                break
        if base is None:
            raise Exception(u"Revit would not copy the legend, and this model has no legend "
                            u"to build one from. Create any legend here (View > Legends), "
                            u"then run the transfer again.")
        new_view = tdoc.GetElement(base.Duplicate(ViewDuplicateOption.Duplicate))
        res.notes.append(u"{0}: built from an empty copy of '{1}', drawing copied in."
                         .format(item.name, bd.element_name(base)))
    try:
        new_view.Scale = item.view.Scale
    except Exception:
        pass
    copy_contents(sdoc, item.view, new_view)
    return new_view


def sheet_placements(tdoc, view):
    out = []
    vid = bd.eid_int(view.Id)
    for vp in FilteredElementCollector(tdoc).OfClass(Viewport):
        try:
            if bd.eid_int(vp.ViewId) == vid:
                out.append((vp.SheetId, vp.GetBoxCenter(), vp.GetTypeId()))
        except Exception:
            pass
    return out


def schedule_placements(tdoc, schedule):
    out = []
    sid = bd.eid_int(schedule.Id)
    for ssi in FilteredElementCollector(tdoc).OfClass(ScheduleSheetInstance):
        try:
            if ssi.IsTitleblockRevisionSchedule or bd.eid_int(ssi.ScheduleId) != sid:
                continue
            seg = getattr(ssi, "SegmentIndex", None)
            out.append((ssi.OwnerViewId, ssi.Point, seg, ssi.Rotation))
        except Exception:
            pass
    return out


def place_schedule(tdoc, sheet_id, schedule_id, point, seg, rotation):
    ssi = None
    if seg is not None:
        try:
            ssi = ScheduleSheetInstance.Create(tdoc, sheet_id, schedule_id, point, seg)
        except Exception:
            ssi = None
    if ssi is None:
        ssi = ScheduleSheetInstance.Create(tdoc, sheet_id, schedule_id, point)
    try:
        if rotation is not None and ssi.Rotation != rotation:
            ssi.Rotation = rotation
    except Exception:
        pass
    return ssi


def repoint_references(tdoc, old_view, new_view):
    """Reference callouts / sections pointing at the old view move to the new one."""
    n = 0
    oid = bd.eid_int(old_view.Id)
    for el in FilteredElementCollector(tdoc).OfCategory(BuiltInCategory.OST_Viewers) \
            .WhereElementIsNotElementType():
        try:
            if bd.eid_int(ReferenceableViewUtils.GetReferencedViewId(tdoc, el.Id)) == oid:
                ReferenceableViewUtils.ChangeReferencedView(tdoc, el.Id, new_view.Id)
                n += 1
        except Exception:
            pass
    return n


def run_item(sdoc, target, item, action, existing, res, repoint):
    tdoc = target.doc
    t = Transaction(tdoc, u"Transfer {0}".format(item.name))
    t.Start()
    bd.make_silent(t, res.log)
    note = None
    try:
        if existing is not None:
            if owned_by_other(tdoc, existing.Id):
                raise SkipItem(u"the existing one is being edited by another user")
            temp_rename(existing, tdoc, item.kind)

        new_view = copy_view(sdoc, item, tdoc, res)

        if action == REPLACE:
            if item.kind == TEMPLATES:
                users = views_using_template(tdoc, existing.Id)
                if repoint:
                    busy = [v for v in users if owned_by_other(tdoc, v.Id)]
                    if busy:
                        raise SkipItem(u"{0} using it are being edited by another user"
                                       .format(plural(len(busy), u"view")))
                    for v in users:
                        v.ViewTemplateId = new_view.Id
                    for vft in FilteredElementCollector(tdoc).OfClass(ViewFamilyType):
                        try:
                            if bd.eid_int(vft.DefaultTemplateId) == bd.eid_int(existing.Id):
                                vft.DefaultTemplateId = new_view.Id
                        except Exception:
                            pass
                    if users:
                        note = u"{0} switched to the new template".format(plural(len(users), u"view"))
                elif users:
                    note = u"{0} lost their template".format(plural(len(users), u"view"))
                tdoc.Delete(existing.Id)
            elif item.kind == SCHEDULES:
                spots = schedule_placements(tdoc, existing)
                tdoc.Delete(existing.Id)
                placed = 0
                for sheet_id, point, seg, rot in spots:
                    try:
                        place_schedule(tdoc, sheet_id, new_view.Id, point, seg, rot)
                        placed += 1
                    except Exception:
                        pass
                if spots:
                    note = u"back on {0} of {1}".format(
                        placed, plural(len(set(bd.eid_int(x[0]) for x in spots)), u"sheet"))
                    if placed < len(spots):
                        note = u"placed {0} of {1}".format(placed, plural(len(spots), u"sheet placement"))
            else:
                spots = sheet_placements(tdoc, existing)
                refs = repoint_references(tdoc, existing, new_view)
                tdoc.Delete(existing.Id)
                placed = 0
                for sheet_id, center, type_id in spots:
                    try:
                        if Viewport.CanAddViewToSheet(tdoc, sheet_id, new_view.Id):
                            vp = Viewport.Create(tdoc, sheet_id, new_view.Id, center)
                            try:
                                vp.ChangeTypeId(type_id)
                            except Exception:
                                pass
                            placed += 1
                    except Exception:
                        pass
                bits = []
                if spots:
                    bits.append(u"back on {0} of {1}".format(placed, plural(len(spots), u"sheet")))
                if refs:
                    bits.append(u"{0} re-pointed".format(plural(refs, u"reference")))
                note = u", ".join(bits) or None
            final = set_name(new_view, item.name, tdoc, item.kind)
        elif action == KEEP:
            final = set_name(new_view, unique_name(tdoc, item.kind, item.name), tdoc, item.kind)
            existing.Name = item.name
        else:
            final = set_name(new_view, item.name, tdoc, item.kind)

        status = t.Commit()
        if status != TransactionStatus.Committed:
            raise Exception(u"Revit rolled it back" +
                            (u": " + res.log.fatal[-1] if res.log.fatal else u""))
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise

    label = item.name
    if final != item.name:
        label = u"{0} \u2192 {1}".format(item.name, final)
    label = u"{0}  ({1})".format(label, KIND_ONE[item.kind])
    if note:
        label = u"{0}: {1}".format(label, note)
    return label


def transfer(sdoc, target, items, repoint):
    res = TargetResult(target)
    tdoc = target.doc
    if tdoc.IsReadOnly:
        for it in items:
            res.failed.append((it, u"this model is read-only"))
        return res
    tg = TransactionGroup(tdoc, TOOL_NAME)
    tg.Start()
    try:
        for it in items:
            status, existing = target.match(it)
            action = ADD if status is None else resolved_action(it, status)
            if action == SKIP:
                res.skipped.append(u"{0}  ({1})".format(it.name, KIND_ONE[it.kind]))
                continue
            try:
                label = run_item(sdoc, target, it, action, existing if status else None,
                                 res, repoint)
                {ADD: res.added, REPLACE: res.replaced, KEEP: res.kept}[action].append(label)
            except SkipItem as ex:
                res.failed.append((it, u"{0}".format(ex)))
            except Exception as ex:
                res.failed.append((it, u"{0}".format(ex)))
            target.refresh()
        if res.changed:
            tg.Assimilate()
        else:
            tg.RollBack()
    except Exception:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        raise
    target.refresh()
    return res


# =============================================================================
#  state
# =============================================================================

state = {
    "sources": [],          # dicts: label, doc, path, closed
    "source": None,         # current source dict
    "bg_doc": None,         # background document opened by the tool
    "items": {k: [] for k in KINDS},
    "targets": [],
    "tab": TEMPLATES,
    "q": u"",
    "clash_only": False,
    "repoint": True,
    "rows": {},             # kind -> [(item, row element)]
    "busy": False,
}


def resolved_action(item, status):
    if status is None:
        return ADD
    a = item.action or ui_default_action()
    if status == DIFF and a == REPLACE:
        a = KEEP
    return a


def checked_targets():
    return [t for t in state["targets"] if t.checked]


def item_status(item):
    """[(target, status)] for the checked targets."""
    return [(t, t.match(item)[0]) for t in checked_targets()]


def has_clash(item):
    return any(s for _, s in item_status(item))


def has_diff(item):
    return any(s == DIFF for _, s in item_status(item))


# =============================================================================
#  window
# =============================================================================

if not project_docs():
    bd.alert(u"Open a project first.", TOOL_NAME, exit=True)

window = bd.load_window(__file__)
ui = {}
for _n in ["cmbSource", "btnBrowse", "tbSourceInfo", "spTargets", "spTabs", "txtSearch",
           "tbPlaceholder", "btnAll", "btnNone", "chkClashOnly", "cmbDefault", "btnApplyAll",
           "chkAll", "tbColType", "svList", "spList", "tbEmpty", "spOptions", "bdMsg", "tbMsg",
           "tbSummary", "btnCancel", "btnReview", "bdOverlay", "tbOvTitle", "tbOvSub",
           "spOverlay", "tbOvFoot", "btnOvGo", "btnOvClose", "btnOvBack"]:
    ui[_n] = window.FindName(_n)

tab_buttons = {}


def ui_default_action():
    i = ui["cmbDefault"].SelectedIndex
    return ACTIONS[i][0] if 0 <= i < len(ACTIONS) else REPLACE


def show_msg(text, kind="info"):
    if not text:
        ui["bdMsg"].Visibility = Visibility.Collapsed
        return
    bg, fg = MSG_COLORS[kind]
    ui["bdMsg"].Background = brush(bg)
    ui["tbMsg"].Foreground = brush(fg)
    ui["tbMsg"].Text = text
    ui["bdMsg"].Visibility = Visibility.Visible


def text(value, size=12, color=None, bold=False, wrap=True, margin=None):
    tb = TextBlock()
    tb.Text = value
    tb.FontSize = size
    if color:
        tb.Foreground = brush(color)
    if bold:
        tb.FontWeight = FontWeights.SemiBold
    tb.TextWrapping = TextWrapping.Wrap if wrap else TextWrapping.NoWrap
    if not wrap:
        tb.TextTrimming = TextTrimming.CharacterEllipsis
    tb.VerticalAlignment = VerticalAlignment.Center
    if margin is not None:
        tb.Margin = margin
    return tb


def chip(label, status):
    bg, fg = CHIP_COLORS[status]
    b = Border()
    b.Background = brush(bg)
    b.CornerRadius = CornerRadius(9)
    b.Padding = Thickness(7, 1, 7, 2)
    b.Margin = Thickness(0, 1, 4, 1)
    b.Child = text(label, 11, fg, wrap=False)
    return b


# --- source -------------------------------------------------------------------

def build_sources(select=None):
    open_docs = project_docs()
    bg = state["bg_doc"]
    sources = []
    for d in open_docs:
        if bg is not None and d.Equals(bg):
            continue
        tag = u"active" if d.Equals(active_doc) else u"open"
        sources.append({"label": u"{0}   ({1})".format(d.Title, tag), "doc": d,
                        "path": d.PathName, "closed": False})
    for s in state["sources"]:
        if s["closed"] and not any(norm_path(x["path"]) == norm_path(s["path"]) for x in sources):
            sources.append(s)
    state["sources"] = sources
    labels = List[str]()
    for s in sources:
        labels.Add(s["label"])
    ui["cmbSource"].ItemsSource = labels
    idx = -1
    if select is not None:
        for i, s in enumerate(sources):
            if s is select or (s["path"] and norm_path(s["path"]) == norm_path(select.get("path"))
                               and s["closed"] == select.get("closed")):
                idx = i
                break
    if idx < 0:
        for i, s in enumerate(sources):
            if not s["closed"] and not s["doc"].Equals(active_doc):
                idx = i
                break
    ui["cmbSource"].SelectedIndex = idx
    if idx < 0:
        set_source(None)


def close_background():
    bg = state["bg_doc"]
    state["bg_doc"] = None
    if bg is not None:
        try:
            bg.Close(False)
        except Exception:
            pass


def source_doc():
    s = state["source"]
    if s is None:
        return None
    return state["bg_doc"] if s["closed"] else s["doc"]


def set_source(src):
    if state["source"] is not None and state["source"]["closed"] and \
            (src is None or not src["closed"] or src["path"] != state["source"]["path"]):
        close_background()
    state["source"] = src
    d = None
    if src is not None:
        if src["closed"]:
            if state["bg_doc"] is None:
                window.Cursor = Cursors.Wait
                try:
                    state["bg_doc"] = open_background(src["path"])
                except Exception as ex:
                    window.Cursor = None
                    state["source"] = None
                    show_msg(u"Couldn't open {0}: {1}".format(os.path.basename(src["path"]), ex),
                             "error")
                    load_items(None)
                    return
                window.Cursor = None
            d = state["bg_doc"]
            ui["tbSourceInfo"].Text = (u"Closed file: read in the background, read-only. "
                                       u"It isn't shown on screen and isn't changed.")
        else:
            d = src["doc"]
            ui["tbSourceInfo"].Text = u"Open project: only read, never changed."
    else:
        ui["tbSourceInfo"].Text = (u"Pick an open project, or click Browse... "
                                   u"to read a closed .rvt file.")
    show_msg(None)
    load_items(d)


def load_items(d):
    for k in KINDS:
        state["items"][k] = []
    if d is not None:
        for v in FilteredElementCollector(d).OfClass(View):
            try:
                k = kind_of(v)
                if k is None:
                    continue
                state["items"][k].append(Item(d, v, k))
            except Exception:
                pass
        for k in KINDS:
            state["items"][k].sort(key=lambda it: it.name.lower())
    build_targets()


def on_source_changed(sender, args):
    if state["busy"]:
        return
    i = ui["cmbSource"].SelectedIndex
    src = state["sources"][i] if 0 <= i < len(state["sources"]) else None
    if src is state["source"]:
        return
    set_source(src)


def on_browse(sender, args):
    from Microsoft.Win32 import OpenFileDialog
    dlg = OpenFileDialog()
    dlg.Title = u"Pick the model to copy from"
    dlg.Filter = u"Revit projects (*.rvt)|*.rvt"
    if not dlg.ShowDialog(window):
        return
    path = dlg.FileName
    for s in state["sources"]:
        if not s["closed"] and s["path"] and norm_path(s["path"]) == norm_path(path):
            ui["cmbSource"].SelectedIndex = state["sources"].index(s)
            show_msg(u"That file is already open, so it's used directly.", "info")
            return
    src = {"label": u"{0}   (closed file)".format(os.path.basename(path)), "doc": None,
           "path": path, "closed": True}
    state["sources"] = [s for s in state["sources"] if not s["closed"]]
    state["sources"].append(src)
    state["busy"] = True
    try:
        build_sources(select=src)
    finally:
        state["busy"] = False
    set_source(src)


# --- targets ------------------------------------------------------------------

def build_targets():
    sdoc = source_doc()
    old = dict((t.doc.GetHashCode(), t.checked) for t in state["targets"])
    targets = []
    for d in project_docs():
        if sdoc is not None and d.Equals(sdoc):
            continue
        if state["bg_doc"] is not None and d.Equals(state["bg_doc"]):
            continue
        t = Target(d)
        t.checked = old.get(d.GetHashCode(), False)
        targets.append(t)
    if not any(t.checked for t in targets):
        for t in targets:
            if t.doc.Equals(active_doc):
                t.checked = True
        if len(targets) == 1:
            targets[0].checked = True
    state["targets"] = targets

    sp = ui["spTargets"]
    sp.Children.Clear()
    if not targets:
        sp.Children.Add(text(u"No other open projects. Open the models you want to send to, "
                             u"then run the tool again.", 12, "#A8A8A8"))
    for t in targets:
        sp.Children.Add(target_row(t))
    rebuild_rows()


def target_row(t):
    g = Grid()
    g.Margin = Thickness(0, 2, 0, 2)
    c1 = ColumnDefinition()
    c1.Width = GridLength(1, GridUnitType.Star)
    c2 = ColumnDefinition()
    c2.Width = GridLength.Auto
    g.ColumnDefinitions.Add(c1)
    g.ColumnDefinitions.Add(c2)
    cb = CheckBox()
    cb.IsChecked = t.checked
    cb.Content = t.title + (u"   (read-only)" if t.doc.IsReadOnly else u"")
    cb.IsEnabled = not t.doc.IsReadOnly
    cb.VerticalAlignment = VerticalAlignment.Center

    def on_click(s, e, t=t, cb=cb):
        t.checked = bool(cb.IsChecked)
        rebuild_rows()

    cb.Click += RoutedEventHandler(on_click)
    g.Children.Add(cb)
    if t.legend_count:
        meta = text(plural(t.legend_count, u"legend"), 11, "#A8A8A8", wrap=False)
    else:
        meta = text(u"No legends yet", 11, "#FDDC69", wrap=False)
        meta.ToolTip = (u"Legends are copied in directly, so this model gets its first legend "
                        u"from the source.")
    meta.Margin = Thickness(8, 0, 0, 0)
    Grid.SetColumn(meta, 1)
    g.Children.Add(meta)
    return g


# --- tabs and rows ------------------------------------------------------------

def build_tabs():
    sp = ui["spTabs"]
    sp.Children.Clear()
    for k in KINDS:
        tb = ToggleButton()
        tb.Style = window.FindResource("Tab")

        def on_tab(s, e, k=k):
            state["tab"] = k
            show_tab()

        tb.Click += RoutedEventHandler(on_tab)
        tab_buttons[k] = tb
        sp.Children.Add(tb)


def refresh_tab_labels():
    for k in KINDS:
        items = state["items"][k]
        n = len([i for i in items if i.checked])
        panel = StackPanel()
        panel.Orientation = Orientation.Horizontal
        panel.Children.Add(text(KIND_LABEL[k], 13, wrap=False))
        badge = text(u"  {0}/{1}".format(n, len(items)), 11,
                     "#F1C21B" if n else "#8D8D8D", wrap=False)
        panel.Children.Add(badge)
        tab_buttons[k].Content = panel
        tab_buttons[k].IsChecked = (state["tab"] == k)


def make_row(item):
    statuses = item_status(item)
    clash = any(s for _, s in statuses)
    diff = any(s == DIFF for _, s in statuses)

    row = Border()
    row.Style = window.FindResource("Row")
    g = Grid()
    for w in (30, None, 120, 250, 140):
        cd = ColumnDefinition()
        cd.Width = GridLength(1, GridUnitType.Star) if w is None else GridLength(w)
        g.ColumnDefinitions.Add(cd)

    cb = CheckBox()
    cb.IsChecked = item.checked
    cb.VerticalAlignment = VerticalAlignment.Center

    def on_check(s, e, item=item, cb=cb):
        item.checked = bool(cb.IsChecked)
        refresh_summary()

    cb.Click += RoutedEventHandler(on_check)
    g.Children.Add(cb)

    name_panel = StackPanel()
    name_panel.VerticalAlignment = VerticalAlignment.Center
    name_panel.Margin = Thickness(0, 0, 10, 0)
    name_panel.Children.Add(text(item.name, 13, wrap=False))
    if item.kind == TEMPLATES and item.filters:
        extra = text(u"Brings filters: " + u", ".join(item.filters), 11, "#A8A8A8", wrap=False)
        extra.ToolTip = u"\n".join(item.filters)
        name_panel.Children.Add(extra)
    elif item.kind == SCHEDULES:
        name_panel.Children.Add(text(plural(item.count, u"field"), 11, "#8D8D8D", wrap=False))
    elif item.kind != TEMPLATES:
        name_panel.Children.Add(text(plural(item.count, u"element"), 11, "#8D8D8D", wrap=False))
    Grid.SetColumn(name_panel, 1)
    g.Children.Add(name_panel)

    tl = text(item.type_label, 12, "#A8A8A8", wrap=False)
    Grid.SetColumn(tl, 2)
    g.Children.Add(tl)

    wp = WrapPanel()
    wp.VerticalAlignment = VerticalAlignment.Center
    if not statuses:
        wp.Children.Add(text(u"No target checked", 11, "#8D8D8D", wrap=False))
    for t, s in statuses:
        lab = {None: u"New", SAME: u"Exists", DIFF: u"Exists, other type"}[s]
        c = chip(u"{0}: {1}".format(t.short, lab), s)
        if s == DIFF:
            c.ToolTip = u"A template with this name but another view type is already there."
        wp.Children.Add(c)
    Grid.SetColumn(wp, 3)
    g.Children.Add(wp)

    if clash:
        if not item.action:
            item.action = ui_default_action()
        if diff and item.action == REPLACE:
            item.action = KEEP
        cmb = ComboBox()
        cmb.Height = 26
        cmb.VerticalAlignment = VerticalAlignment.Center
        labels = List[str]()
        for key, lab in ACTIONS:
            labels.Add(lab)
        cmb.ItemsSource = labels
        cmb.SelectedIndex = [a for a, _ in ACTIONS].index(item.action)
        if diff:
            cmb.ToolTip = u"Replace isn't possible: the existing template is another view type."

        def on_action(s, e, item=item, cmb=cmb, diff=diff):
            i = cmb.SelectedIndex
            if i < 0:
                return
            a = ACTIONS[i][0]
            if diff and a == REPLACE:
                cmb.SelectedIndex = 1
                return
            item.action = a

        cmb.SelectionChanged += SelectionChangedEventHandler(on_action)
        Grid.SetColumn(cmb, 4)
        g.Children.Add(cmb)
    else:
        dash = text(u"\u2014", 12, "#6F6F6F", wrap=False)
        Grid.SetColumn(dash, 4)
        g.Children.Add(dash)

    row.Child = g
    row.Tag = cb
    return row


def rebuild_rows():
    state["rows"] = {}
    for k in KINDS:
        state["rows"][k] = [(it, make_row(it)) for it in state["items"][k]]
    show_tab()


def row_visible(item):
    q = state["q"].strip().lower()
    if q and not all(w in item.name.lower() for w in q.split()):
        return False
    if state["clash_only"] and not has_clash(item):
        return False
    return True


def show_tab():
    k = state["tab"]
    ui["tbColType"].Text = KIND_COL[k]
    sp = ui["spList"]
    sp.Children.Clear()
    shown = 0
    for it, row in state["rows"].get(k, []):
        if row_visible(it):
            row.Tag.IsChecked = it.checked
            sp.Children.Add(row)
            shown += 1
    if shown:
        ui["tbEmpty"].Visibility = Visibility.Collapsed
    else:
        if source_doc() is None:
            msg = u"Pick a source model first."
        elif not state["items"][k]:
            msg = u"The source model has no {0}.".format(KIND_LABEL[k].lower())
        else:
            msg = u"Nothing matches."
        ui["tbEmpty"].Text = msg
        ui["tbEmpty"].Visibility = Visibility.Visible
    ui["svList"].ScrollToTop()
    build_options()
    refresh_summary()


def visible_items():
    return [it for it, _ in state["rows"].get(state["tab"], []) if row_visible(it)]


def build_options():
    sp = ui["spOptions"]
    sp.Children.Clear()
    k = state["tab"]
    if k == TEMPLATES:
        cb = CheckBox()
        cb.Content = u"Replace: switch the target's views to the new template"
        cb.IsChecked = state["repoint"]

        def on_rp(s, e, cb=cb):
            state["repoint"] = bool(cb.IsChecked)

        cb.Click += RoutedEventHandler(on_rp)
        sp.Children.Add(cb)
        sp.Children.Add(text(u"The new template is copied in first, the views using the old one "
                             u"are switched to it, then the old one is deleted. Unchecked, those "
                             u"views are left with no template.", 11, "#8D8D8D",
                             margin=Thickness(24, 2, 0, 0)))
    elif k == DRAFTING:
        sp.Children.Add(text(u"Each drafting view is copied with its drawing. Replace puts the new "
                             u"view back on the old one's sheet and re-points reference callouts.",
                             11, "#A8A8A8"))
    elif k == SCHEDULES:
        sp.Children.Add(text(u"Each schedule is copied with its fields, filters, sorting and "
                             u"formatting. Replace puts the new schedule back on every sheet the "
                             u"old one was on, segments included.", 11, "#A8A8A8"))
        sp.Children.Add(text(u"After the transfer, check fields that use project or shared "
                             u"parameters the target doesn't have yet. Schedule templates are on "
                             u"the View Templates tab.", 11, "#8D8D8D",
                             margin=Thickness(0, 2, 0, 0)))
    else:
        none = [t.short for t in checked_targets() if not t.legend_count]
        msg = (u"Legend components bring their family types with them. Replace puts the new "
               u"legend back on every sheet the old one was on.")
        sp.Children.Add(text(msg, 11, "#A8A8A8"))
        if none:
            sp.Children.Add(text(u"{0}: no legend yet. The legend view is copied in directly, "
                                 u"so the model gets its first legend from the source."
                                 .format(u", ".join(none)), 11, "#FDDC69",
                                 margin=Thickness(0, 2, 0, 0)))
    sp.Children.Add(text(u"Line styles, text types and family types that already exist in a "
                         u"target keep the target's version.", 11, "#8D8D8D",
                         margin=Thickness(0, 4, 0, 0)))


def refresh_summary():
    refresh_tab_labels()
    total = sum(len([i for i in state["items"][k] if i.checked]) for k in KINDS)
    n = len(checked_targets())
    ui["tbSummary"].Text = u"{0} checked \u2192 {1}".format(plural(total, u"item"),
                                                           plural(n, u"target"))
    ui["btnReview"].IsEnabled = bool(total and n)
    vis = visible_items()
    ui["chkAll"].IsChecked = bool(vis) and all(i.checked for i in vis)


# --- toolbar ------------------------------------------------------------------

def on_search(sender, args):
    state["q"] = ui["txtSearch"].Text or u""
    ui["tbPlaceholder"].Visibility = Visibility.Collapsed if state["q"] else Visibility.Visible
    show_tab()


def set_visible_checked(value):
    for it in visible_items():
        it.checked = value
    show_tab()


def on_all(sender, args):
    set_visible_checked(True)


def on_none(sender, args):
    set_visible_checked(False)


def on_check_all(sender, args):
    set_visible_checked(bool(ui["chkAll"].IsChecked))


def on_clash_only(sender, args):
    state["clash_only"] = bool(ui["chkClashOnly"].IsChecked)
    show_tab()


def on_apply_all(sender, args):
    a = ui_default_action()
    for it in state["items"][state["tab"]]:
        if has_clash(it):
            it.action = KEEP if (a == REPLACE and has_diff(it)) else a
    k = state["tab"]
    state["rows"][k] = [(it, make_row(it)) for it in state["items"][k]]
    show_tab()


# --- review / transfer --------------------------------------------------------

def checked_items():
    out = []
    for k in KINDS:
        out.extend([i for i in state["items"][k] if i.checked])
    return out


def bullet_list(panel, lines, color="#F4F4F4"):
    for ln in lines:
        panel.Children.Add(text(u"\u2022  " + ln, 12, color, margin=Thickness(12, 1, 0, 1)))


def group_head(panel, label, color):
    panel.Children.Add(text(label, 12, color, bold=True, margin=Thickness(0, 6, 0, 2)))


def target_head(panel, title):
    b = Border()
    b.BorderBrush = brush("#393939")
    b.BorderThickness = Thickness(0, 1, 0, 0)
    b.Margin = Thickness(0, 10, 0, 0)
    b.Padding = Thickness(0, 8, 0, 0)
    b.Child = text(title, 14, "#F4F4F4", bold=True)
    panel.Children.Add(b)


def show_overlay(mode):
    ui["btnOvGo"].Visibility = Visibility.Visible if mode == "review" else Visibility.Collapsed
    ui["btnOvBack"].Visibility = Visibility.Visible if mode == "review" else Visibility.Collapsed
    ui["btnOvClose"].Visibility = Visibility.Visible if mode == "result" else Visibility.Collapsed
    ui["bdOverlay"].Visibility = Visibility.Visible


def on_review(sender, args):
    items = checked_items()
    targets = checked_targets()
    if not items or not targets:
        return
    src = state["source"]
    ui["tbOvTitle"].Text = u"Review"
    ui["tbOvSub"].Text = u"From {0}{1}".format(
        source_doc().Title, u" (closed file, read-only)" if src["closed"] else u"")
    ui["tbOvFoot"].Text = u"Nothing has changed yet."
    sp = ui["spOverlay"]
    sp.Children.Clear()
    for t in targets:
        target_head(sp, t.title)
        add, rep, keep, skip, filters = [], [], [], [], []
        switched = 0
        for it in items:
            status, existing = t.match(it)
            lab = u"{0}  ({1})".format(it.name, KIND_ONE[it.kind])
            a = resolved_action(it, status)
            if a == ADD:
                add.append(lab)
            elif a == REPLACE:
                rep.append(lab)
                if it.kind == TEMPLATES and state["repoint"]:
                    switched += len(views_using_template(t.doc, existing.Id))
            elif a == KEEP:
                keep.append(u"{0} \u2192 {1}  ({2})".format(
                    it.name, unique_name(t.doc, it.kind, it.name), KIND_ONE[it.kind]))
            else:
                skip.append(lab)
            if it.kind == TEMPLATES and a != SKIP:
                for f in it.filters:
                    if f not in filters:
                        filters.append(f)
        if t.doc.IsReadOnly:
            sp.Children.Add(text(u"This model is read-only: nothing can be added.", 12, "#FFB3B8"))
        if not t.legend_count and any(i.kind == LEGENDS for i in items):
            sp.Children.Add(text(u"No legend in this model yet: the legend views are copied in "
                                 u"directly.", 12, "#FDDC69", margin=Thickness(0, 2, 0, 0)))
        group_head(sp, u"New ({0})".format(len(add)), "#42BE65")
        bullet_list(sp, add)
        if rep:
            group_head(sp, u"Replace ({0})".format(len(rep)), "#F1C21B")
            bullet_list(sp, rep)
            if switched:
                sp.Children.Add(text(u"{0} will be switched to the new templates."
                                     .format(plural(switched, u"view")), 11, "#A8A8A8",
                                     margin=Thickness(12, 2, 0, 0)))
        if keep:
            group_head(sp, u"Keep both ({0})".format(len(keep)), "#F1C21B")
            bullet_list(sp, keep)
        if skip:
            group_head(sp, u"Skip ({0})".format(len(skip)), "#8D8D8D")
            bullet_list(sp, skip, "#A8A8A8")
        if filters:
            sp.Children.Add(text(u"Filters that come along: " + u", ".join(filters), 11, "#A8A8A8",
                                 margin=Thickness(0, 6, 0, 0)))
    show_overlay("review")


def on_go(sender, args):
    items = checked_items()
    targets = checked_targets()
    sdoc = source_doc()
    results = []
    window.Cursor = Cursors.Wait
    try:
        for t in targets:
            try:
                results.append(transfer(sdoc, t, items, state["repoint"]))
            except Exception as ex:
                r = TargetResult(t)
                r.failed.append((None, u"{0}".format(ex)))
                results.append(r)
    finally:
        window.Cursor = None

    ui["tbOvTitle"].Text = u"Transfer complete"
    ui["tbOvSub"].Text = u"From {0}".format(sdoc.Title)
    ui["tbOvFoot"].Text = u"Each target is one Undo step: {0}.".format(TOOL_NAME)
    sp = ui["spOverlay"]
    sp.Children.Clear()
    for r in results:
        target_head(sp, r.target.title)
        sp.Children.Add(text(u"\u2714  {0} added \u00b7 {1} replaced \u00b7 {2} kept both \u00b7 "
                             u"{3} skipped".format(len(r.added), len(r.replaced), len(r.kept),
                                                   len(r.skipped)),
                             12, "#42BE65" if r.changed else "#A8A8A8",
                             margin=Thickness(0, 2, 0, 0)))
        if r.added:
            group_head(sp, u"Added", "#F4F4F4")
            bullet_list(sp, r.added, "#C6C6C6")
        if r.replaced:
            group_head(sp, u"Replaced", "#F4F4F4")
            bullet_list(sp, r.replaced, "#C6C6C6")
        if r.kept:
            group_head(sp, u"Kept both", "#F4F4F4")
            bullet_list(sp, r.kept, "#C6C6C6")
        if r.failed:
            group_head(sp, u"\u2716  Not transferred ({0})".format(len(r.failed)), "#FA4D56")
            bullet_list(sp, [u"{0}: {1}".format(it.name if it else u"Transfer", why)
                             for it, why in r.failed], "#FFB3B8")
        if r.notes:
            group_head(sp, u"Notes", "#A8A8A8")
            bullet_list(sp, r.notes, "#A8A8A8")
        warn = r.log.summary_lines()
        if warn:
            group_head(sp, u"Revit messages answered", "#A8A8A8")
            bullet_list(sp, warn, "#8D8D8D")
    show_overlay("result")


def on_back(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed


def on_result_close(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed
    for k in KINDS:
        for it in state["items"][k]:
            it.checked = False
    for t in state["targets"]:
        t.refresh()
    build_targets()


def on_cancel(sender, args):
    window.Close()


def on_closed(sender, args):
    close_background()


def on_loaded(sender, args):
    try:
        ui["cmbSource"].ApplyTemplate()
        make_combo_searchable(ui["cmbSource"])
    except Exception:
        pass


# =============================================================================
#  start
# =============================================================================

defaults = List[str]()
for _k, _lab in ACTIONS:
    defaults.Add(_lab)
ui["cmbDefault"].ItemsSource = defaults
ui["cmbDefault"].SelectedIndex = 0

build_tabs()
state["busy"] = True
try:
    build_sources()
finally:
    state["busy"] = False
_i = ui["cmbSource"].SelectedIndex
set_source(state["sources"][_i] if 0 <= _i < len(state["sources"]) else None)

ui["cmbSource"].SelectionChanged += SelectionChangedEventHandler(on_source_changed)
ui["btnBrowse"].Click += RoutedEventHandler(on_browse)
ui["txtSearch"].TextChanged += TextChangedEventHandler(on_search)
ui["btnAll"].Click += RoutedEventHandler(on_all)
ui["btnNone"].Click += RoutedEventHandler(on_none)
ui["chkAll"].Click += RoutedEventHandler(on_check_all)
ui["chkClashOnly"].Click += RoutedEventHandler(on_clash_only)
ui["btnApplyAll"].Click += RoutedEventHandler(on_apply_all)
ui["btnReview"].Click += RoutedEventHandler(on_review)
ui["btnOvGo"].Click += RoutedEventHandler(on_go)
ui["btnOvBack"].Click += RoutedEventHandler(on_back)
ui["btnOvClose"].Click += RoutedEventHandler(on_result_close)
ui["btnCancel"].Click += RoutedEventHandler(on_cancel)
window.Closed += EventHandler(on_closed)
window.Loaded += RoutedEventHandler(on_loaded)

bd.show_modal(window, uiapp)
