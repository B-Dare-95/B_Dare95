# -*- coding: utf-8 -*-
__doc__ = """Copies loadable families from one model into one or more other models, whole or type by type.

The source can be any open project, or a closed .rvt file that is read in the background (read-only, never shown and never changed). Pick the categories to work with: each one opens a tab listing its families, and each family can be opened to check single types. When a family already exists in a target: Replace reloads it (types already in the target stay, nothing is deleted), Keep both brings it in as "Name (2)", Skip leaves it alone.

How-to:
-> Pick the source model, or click Browse... for a closed file
-> Check the models to send to
-> Click Pick Categories and check one or more categories
-> On each tab, check whole families, or open a family to check single types
-> Choose what happens when a family already exists
-> Click Review..., then Transfer

Author: Mohamed Bedair"""

import os
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import DateTime, EventHandler
from System.Collections.Generic import List
from System.Windows import (CornerRadius, FontWeights, GridLength, GridUnitType,
                            RoutedEventHandler, TextTrimming, TextWrapping, Thickness,
                            VerticalAlignment, Visibility)
from System.Windows.Controls import (Border, Button, CheckBox, ColumnDefinition, ComboBox,
                                     Dock, DockPanel, Grid, Orientation, SelectionChangedEventHandler,
                                     StackPanel, TextBlock, TextChangedEventHandler, WrapPanel)
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Input import Cursors

from Autodesk.Revit.DB import (BasicFileInfo, CategoryType, CheckoutStatus,
                               DetachFromCentralOption, Family, FamilyInstance, FamilySource,
                               FilteredElementCollector, IFamilyLoadOptions, ModelPathUtils,
                               OpenOptions, Transaction, TransactionGroup, WorksetConfiguration,
                               WorksetConfigurationOption, WorksharingUtils)
from bd_combo_search import make_combo_searchable
import bd_core as bd

uiapp = __revit__
app = uiapp.Application
active_doc = uiapp.ActiveUIDocument.Document

TOOL_NAME = "Family Bridge"

REPLACE, KEEP, SKIP, ADD = "replace", "keep", "skip", "add"
ACTIONS = [(REPLACE, u"Replace"), (KEEP, u"Keep both"), (SKIP, u"Skip")]

SAME, PART = "same", "part"         # family exists with all its types / with some missing
TEMP_TAG = u" ~bd-transfer"
GROUPS = [(CategoryType.Model, u"MODEL"), (CategoryType.Annotation, u"ANNOTATION")]
GROUP_ORDER = [u"MODEL", u"ANNOTATION", u"OTHER"]

CHIP_COLORS = {None: ("#0E2A18", "#A7F0BA"), SAME: ("#3A2E06", "#FDDC69"),
               PART: ("#3A1416", "#FFB3B8")}
MSG_COLORS = {"error": ("#3A1416", "#FFB3B8"), "info": ("#262626", "#A8A8A8"),
              "ok": ("#0E2A18", "#A7F0BA")}
COLS = (30, None, 90, 270, 140)     # family / type rows: check, name, types, targets, action

brush = bd.brush   # lib/bd_core.py


def plural(n, word, word_pl=None):
    return u"{0} {1}".format(n, word if n == 1 else (word_pl or word + u"s"))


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


def ename(el):
    return bd.element_name(el, u"")


# =============================================================================
#  Revit helpers
# =============================================================================

class LoadOptions(IFamilyLoadOptions):
    """Answers Revit's 'family already exists' questions without a dialog.
    overwrite: also overwrite the parameter values of existing types.
    shared: shared nested families that already exist come from the loaded
    family (True) or stay as they are in the target (False)."""

    def __init__(self, overwrite, shared):
        self.overwrite = overwrite
        self.shared = shared

    def OnFamilyFound(self, familyInUse, overwriteParameterValues):
        overwriteParameterValues.Value = self.overwrite
        return True

    def OnSharedFamilyFound(self, sharedFamily, familyInUse, source, overwriteParameterValues):
        source.Value = FamilySource.Family if self.shared else FamilySource.Project
        overwriteParameterValues.Value = self.overwrite
        return True


def open_background(path):
    """Open a closed .rvt in the background, read-only use only. Workshared
    files are detached (the central is never touched) with their worksets closed."""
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


def owned_by_other(d, eid):
    if not d.IsWorkshared:
        return False
    try:
        return WorksharingUtils.GetCheckoutStatus(d, eid) == CheckoutStatus.OwnedByOtherUser
    except Exception:
        return False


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


def family_names(d):
    return set(ename(f) for f in FilteredElementCollector(d).OfClass(Family))


def unique_family_name(d, base):
    taken = family_names(d)
    n = 2
    while True:
        cand = u"{0} ({1})".format(base, n)
        if cand not in taken:
            return cand
        n += 1


# =============================================================================
#  data
# =============================================================================

class TypeItem(object):
    def __init__(self, name):
        self.name = name
        self.checked = False


class FamItem(object):
    def __init__(self, fam, cat_name, placed):
        self.family = fam
        self.name = ename(fam)
        self.cat = cat_name
        self.placed = placed
        names = []
        for sid in fam.GetFamilySymbolIds():
            s = fam.Document.GetElement(sid)
            if s is not None:
                names.append(ename(s))
        self.types = [TypeItem(n) for n in sorted(names, key=lambda x: x.lower())]
        self.open = False
        self.action = None
        self.model = True

    def checked_types(self):
        return [t for t in self.types if t.checked]

    def state(self):
        """True = every type checked, False = none, None = some."""
        k = len(self.checked_types())
        return True if k == len(self.types) else (False if k == 0 else None)


class Target(object):
    def __init__(self, d):
        self.doc = d
        self.title = d.Title
        self.short = short_title(d)
        self.checked = False
        self.refresh()

    def refresh(self):
        self.families = {}
        for fam in FilteredElementCollector(self.doc).OfClass(Family):
            names = set()
            try:
                for sid in fam.GetFamilySymbolIds():
                    s = self.doc.GetElement(sid)
                    if s is not None:
                        names.add(ename(s))
            except Exception:
                pass
            self.families[ename(fam)] = (fam, names)

    def match(self, item):
        """(status, existing family): None = new, SAME = every type of it is
        already there, PART = loaded but some of its types are not."""
        found = self.families.get(item.name)
        if found is None:
            return None, None
        fam, names = found
        missing = [t for t in item.types if t.name not in names]
        return (PART if missing else SAME), fam

    def has_type(self, item, type_name):
        found = self.families.get(item.name)
        return found is not None and type_name in found[1]

    def missing(self, item, types):
        return [t for t in types if not self.has_type(item, t.name)]


def read_source(d):
    """{category name: {"group": ..., "items": [FamItem]}} for every loadable,
    editable family of d that has at least one type."""
    placed = {}
    try:
        for inst in FilteredElementCollector(d).OfClass(FamilyInstance):
            try:
                fid = bd.eid_int(inst.Symbol.Family.Id)
                placed[fid] = placed.get(fid, 0) + 1
            except Exception:
                pass
    except Exception:
        pass
    cats = {}
    for fam in FilteredElementCollector(d).OfClass(Family):
        try:
            if fam.IsInPlace or not fam.IsEditable:
                continue
            cat = fam.FamilyCategory
            if cat is None or not list(fam.GetFamilySymbolIds()):
                continue
            group = u"OTHER"
            for ctype, label in GROUPS:
                if cat.CategoryType == ctype:
                    group = label
            entry = cats.setdefault(cat.Name, {"group": group, "items": []})
            item = FamItem(fam, cat.Name, placed.get(bd.eid_int(fam.Id), 0))
            item.model = (group == u"MODEL")
            entry["items"].append(item)
        except Exception:
            pass
    for entry in cats.values():
        entry["items"].sort(key=lambda it: it.name.lower())
    return cats


# =============================================================================
#  transfer
# =============================================================================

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


def keep_checked_types(fdoc, item, res):
    """In the opened family, delete the types that weren't checked."""
    keep = set(t.name for t in item.checked_types())
    if len(keep) == len(item.types):
        return
    fm = fdoc.FamilyManager
    ftypes = list(fm.Types)
    drop = [ft for ft in ftypes if ft.Name not in keep]
    if not drop:
        return
    if len(drop) == len(ftypes):
        res.notes.append(u"{0}: its types couldn't be picked one by one, so all of them "
                         u"were brought in.".format(item.name))
        return
    t = Transaction(fdoc, u"Keep checked types")
    t.Start()
    try:
        for ft in drop:
            fm.CurrentType = ft
            fm.DeleteCurrentType()
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise


def rename_families(tdoc, pairs, res):
    """pairs = [(family, new name)] in one transaction."""
    t = Transaction(tdoc, u"Family Bridge - rename")
    t.Start()
    bd.make_silent(t, res.log)
    try:
        for fam, name in pairs:
            fam.Name = name
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise


def types_label(item):
    k = len(item.checked_types())
    if k == len(item.types):
        return plural(k, u"type")
    return u"{0} of {1} types".format(k, len(item.types))


def load_one(sdoc, item, tdoc, action, existing, opts, res):
    """Load one family (only its checked types) into tdoc. Returns the label
    for the result list."""
    fdoc = sdoc.EditFamily(item.family)
    try:
        keep_checked_types(fdoc, item, res)
        if action != KEEP:
            fam = fdoc.LoadFamily(tdoc, opts)
            if fam is None:
                raise Exception(u"Revit didn't load it")
            return u"{0}  ({1} \u00b7 {2})".format(item.name, item.cat, types_label(item))
        # Keep both: the existing family steps aside while the new one loads,
        # then the new one gets the "(2)" name and the old one its name back.
        temp = item.name + TEMP_TAG
        rename_families(tdoc, [(existing, temp)], res)
        try:
            fam = fdoc.LoadFamily(tdoc, opts)
            if fam is None:
                raise Exception(u"Revit didn't load it")
        except Exception:
            rename_families(tdoc, [(existing, item.name)], res)
            raise
        new_name = unique_family_name(tdoc, item.name)
        rename_families(tdoc, [(fam, new_name), (existing, item.name)], res)
        return u"{0} \u2192 {1}  ({2} \u00b7 {3})".format(item.name, new_name, item.cat,
                                                         types_label(item))
    finally:
        try:
            fdoc.Close(False)
        except Exception:
            pass


def transfer(sdoc, target, items, overwrite, shared):
    res = TargetResult(target)
    tdoc = target.doc
    if tdoc.IsReadOnly:
        for it in items:
            res.failed.append((it, u"this model is read-only"))
        return res
    opts = LoadOptions(overwrite, shared)
    tg = TransactionGroup(tdoc, TOOL_NAME)
    tg.Start()
    try:
        for it in items:
            status, existing = target.match(it)
            action = ADD if status is None else resolved_action(it)
            if action == SKIP:
                res.skipped.append(u"{0}  ({1})".format(it.name, it.cat))
                continue
            if existing is not None and owned_by_other(tdoc, existing.Id):
                res.failed.append((it, u"the existing family is being edited by another user"))
                continue
            try:
                label = load_one(sdoc, it, tdoc, action, existing, opts, res)
                {ADD: res.added, REPLACE: res.replaced, KEEP: res.kept}[action].append(label)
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
    "source": None,
    "bg_doc": None,         # background document opened by the tool
    "cats": {},             # category name -> {"group", "items"}
    "picked": [],           # category names that have a tab, in order
    "tab": None,
    "targets": [],
    "q": u"",
    "existing_only": False,
    "overwrite": True,
    "shared": False,
    "busy": False,
    "pop_closed": DateTime.MinValue,
    "rows": {},             # FamItem -> {"cb", "types", "type_cbs"}
}


def resolved_action(item):
    return item.action or ui_default_action()


def checked_targets():
    return [t for t in state["targets"] if t.checked]


def item_status(item):
    return [(t, t.match(item)[0]) for t in checked_targets()]


def has_clash(item):
    return any(s for _, s in item_status(item))


def all_items():
    out = []
    for c in state["picked"]:
        out.extend(state["cats"].get(c, {}).get("items", []))
    return out


def checked_items():
    return [it for it in all_items() if it.checked_types()]


def cat_sort_key(name):
    g = state["cats"].get(name, {}).get("group", u"OTHER")
    return (GROUP_ORDER.index(g), name.lower())


# =============================================================================
#  window
# =============================================================================

if not project_docs():
    bd.alert(u"Open a project first.", TOOL_NAME, exit=True)

window = bd.load_window(__file__)
ui = {}
for _n in ["cmbSource", "btnBrowse", "tbSourceInfo", "spTargets", "spTabs", "btnPickCats",
           "popCats", "txtCatSearch", "tbCatPlaceholder", "spCats", "btnCatDone", "btnCatNone",
           "tbCatN", "txtSearch", "tbPlaceholder", "btnAll", "btnNone", "chkExisting",
           "cmbDefault", "btnApplyAll", "chkAll", "svList", "spList", "tbEmpty", "spOptions",
           "bdMsg", "tbMsg", "tbSummary", "btnCancel", "btnReview", "bdOverlay", "tbOvTitle",
           "tbOvSub", "spOverlay", "tbOvFoot", "btnOvGo", "btnOvClose", "btnOvBack"]:
    ui[_n] = window.FindName(_n)


def ui_default_action():
    i = ui["cmbDefault"].SelectedIndex
    return ACTIONS[i][0] if 0 <= i < len(ACTIONS) else REPLACE


def show_msg(value, kind="info"):
    if not value:
        ui["bdMsg"].Visibility = Visibility.Collapsed
        return
    bg, fg = MSG_COLORS[kind]
    ui["bdMsg"].Background = brush(bg)
    ui["tbMsg"].Foreground = brush(fg)
    ui["tbMsg"].Text = value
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


def chip(label, status, size=11, tip=None):
    bg, fg = CHIP_COLORS[status]
    b = Border()
    b.Background = brush(bg)
    b.CornerRadius = CornerRadius(9)
    b.Padding = Thickness(7, 1, 7, 2) if size > 10 else Thickness(6, 0, 6, 1)
    b.Margin = Thickness(0, 1, 4, 1)
    b.Child = text(label, size, fg, wrap=False)
    if tip:
        b.ToolTip = tip
    return b


def grid_cols():
    g = Grid()
    for w in COLS:
        cd = ColumnDefinition()
        cd.Width = GridLength(1, GridUnitType.Star) if w is None else GridLength(w)
        g.ColumnDefinitions.Add(cd)
    return g


def put(g, child, col):
    Grid.SetColumn(child, col)
    g.Children.Add(child)
    return child


# --- source -------------------------------------------------------------------

def build_sources(select=None):
    bg = state["bg_doc"]
    sources = []
    for d in project_docs():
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
    info = u"Pick an open project, or click Browse... to read a closed .rvt file."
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
                    load_source(None, info)
                    return
                window.Cursor = None
            d = state["bg_doc"]
            info = u"Closed file: read in the background, read-only. It isn't shown and isn't changed."
        else:
            d = src["doc"]
            info = u"Open project: only read, never changed."
    show_msg(None)
    load_source(d, info)


def load_source(d, info):
    window.Cursor = Cursors.Wait
    try:
        state["cats"] = read_source(d) if d is not None else {}
    finally:
        window.Cursor = None
    n_fam = sum(len(c["items"]) for c in state["cats"].values())
    if d is not None:
        info = u"{0} in {1}. In-place and system families are not listed.  {2}".format(
            plural(n_fam, u"loadable family", u"loadable families"),
            plural(len(state["cats"]), u"category", u"categories"), info)
    ui["tbSourceInfo"].Text = info
    # keep the tabs whose category the new source also has
    state["picked"] = [c for c in state["picked"] if c in state["cats"]]
    if state["tab"] not in state["picked"]:
        state["tab"] = state["picked"][0] if state["picked"] else None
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
    dlg.Title = u"Pick the model to copy families from"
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
    show_tab()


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
        show_tab(keep_scroll=True)

    cb.Click += RoutedEventHandler(on_click)
    g.Children.Add(cb)
    meta = text(plural(len(t.families), u"family", u"families"), 11, "#A8A8A8", wrap=False)
    meta.Margin = Thickness(8, 0, 0, 0)
    Grid.SetColumn(meta, 1)
    g.Children.Add(meta)
    return g


# --- categories (Pick Categories popup) -----------------------------------------

def build_cat_list():
    sp = ui["spCats"]
    sp.Children.Clear()
    q = (ui["txtCatSearch"].Text or u"").strip().lower()
    names = sorted(state["cats"].keys(), key=cat_sort_key)
    group = None
    shown = 0
    for name in names:
        if q and q not in name.lower():
            continue
        g = state["cats"][name]["group"]
        if g != group:
            group = g
            sp.Children.Add(text(g, 10, "#8D8D8D", bold=True, margin=Thickness(0, 8 if shown else 0, 0, 2)))
        row = DockPanel()
        row.Margin = Thickness(0, 1, 0, 1)
        n = text(str(len(state["cats"][name]["items"])), 11, "#A8A8A8", wrap=False)
        DockPanel.SetDock(n, Dock.Right)
        row.Children.Add(n)
        cb = CheckBox()
        cb.Content = name
        cb.IsChecked = name in state["picked"]
        cb.VerticalAlignment = VerticalAlignment.Center

        def on_cat(s, e, name=name, cb=cb):
            if cb.IsChecked:
                if name not in state["picked"]:
                    state["picked"].append(name)
                    state["picked"].sort(key=cat_sort_key)
                state["tab"] = name
            else:
                drop_category(name)
            ui["tbCatN"].Text = u"{0} checked".format(len(state["picked"]))
            build_tabs()
            show_tab()

        cb.Click += RoutedEventHandler(on_cat)
        row.Children.Add(cb)
        sp.Children.Add(row)
        shown += 1
    if not shown:
        sp.Children.Add(text(u"No category matches." if names else
                             u"The source model has no loadable families.", 12, "#A8A8A8"))
    ui["tbCatN"].Text = u"{0} checked".format(len(state["picked"]))


def drop_category(name):
    """Remove a category's tab and uncheck its families."""
    if name in state["picked"]:
        state["picked"].remove(name)
    for it in state["cats"].get(name, {}).get("items", []):
        for t in it.types:
            t.checked = False
    if state["tab"] == name:
        state["tab"] = state["picked"][0] if state["picked"] else None


def on_pick_cats(sender, args):
    # a click on the button while the popup is open closes it (StaysOpen=False)
    # just before this runs; don't open it again straight away
    if (DateTime.Now - state["pop_closed"]).TotalMilliseconds < 250:
        return
    ui["txtCatSearch"].Text = u""
    build_cat_list()
    ui["popCats"].IsOpen = True
    ui["txtCatSearch"].Focus()


def on_pop_closed(sender, args):
    state["pop_closed"] = DateTime.Now


def on_cat_search(sender, args):
    ui["tbCatPlaceholder"].Visibility = Visibility.Collapsed if ui["txtCatSearch"].Text else Visibility.Visible
    build_cat_list()


def on_cat_none(sender, args):
    for name in list(state["picked"]):
        drop_category(name)
    build_cat_list()
    build_tabs()
    show_tab()


def on_cat_done(sender, args):
    ui["popCats"].IsOpen = False


# --- tabs ---------------------------------------------------------------------

def build_tabs():
    sp = ui["spTabs"]
    sp.Children.Clear()
    for name in state["picked"]:
        items = state["cats"][name]["items"]
        n = len([i for i in items if i.checked_types()])
        tb = ToggleButton()
        tb.Style = window.FindResource("Tab")
        tb.Padding = Thickness(14, 0, 6, 0)
        panel = StackPanel()
        panel.Orientation = Orientation.Horizontal
        panel.Children.Add(text(name, 13, wrap=False))
        panel.Children.Add(text(u"  {0}/{1}".format(n, len(items)), 11,
                                "#F1C21B" if n else "#8D8D8D", wrap=False))
        x = Button()
        x.Content = u"\u2715"
        x.Width = x.Height = 20
        x.Padding = Thickness(0)
        x.FontSize = 10
        x.Margin = Thickness(8, 0, 0, 0)
        x.Background = brush("Transparent")
        x.BorderBrush = brush("Transparent")
        x.Foreground = brush("#8D8D8D")
        x.ToolTip = u"Remove this tab (unchecks its families)"

        def on_x(s, e, name=name):
            drop_category(name)
            build_tabs()
            show_tab()
            e.Handled = True

        x.Click += RoutedEventHandler(on_x)
        panel.Children.Add(x)
        tb.Content = panel
        tb.IsChecked = (state["tab"] == name)

        def on_tab(s, e, name=name):
            state["tab"] = name
            ui["txtSearch"].Text = u""
            build_tabs()
            show_tab()

        tb.Click += RoutedEventHandler(on_tab)
        sp.Children.Add(tb)


# --- rows ---------------------------------------------------------------------

def family_chips(item, statuses):
    wp = WrapPanel()
    wp.VerticalAlignment = VerticalAlignment.Center
    if not statuses:
        wp.Children.Add(text(u"No target checked", 11, "#8D8D8D", wrap=False))
    for t, s in statuses:
        if s is None:
            lab, tip = u"New", u"Not loaded in {0} yet.".format(t.title)
        elif s == SAME:
            lab, tip = u"Exists", u"Already loaded in {0} with all its types.".format(t.title)
        else:
            miss = len(t.missing(item, item.types))
            lab = u"Exists, {0}".format(plural(miss, u"new type"))
            tip = u"Loaded in {0}, but {1} of its types {2} not there yet.".format(
                t.title, miss, u"is" if miss == 1 else u"are")
        wp.Children.Add(chip(u"{0}: {1}".format(t.short, lab), s, tip=tip))
    return wp


def sync_family(item):
    """Update the family checkbox and its 'k of n' after its types changed."""
    r = state["rows"].get(item)
    if r is None:
        return
    r["cb"].IsChecked = item.state()
    k = len(item.checked_types())
    r["types"].Text = u"{0} of {1}".format(k, len(item.types)) if 0 < k < len(item.types) \
        else str(len(item.types))
    for tcb, t in r["type_cbs"]:
        tcb.IsChecked = t.checked


def family_row(item, show_types):
    statuses = item_status(item)
    clash = any(s for _, s in statuses)
    row = Border()
    row.Style = window.FindResource("Row")
    g = grid_cols()

    cb = CheckBox()
    cb.IsChecked = item.state()
    cb.VerticalAlignment = VerticalAlignment.Center
    cb.ToolTip = u"Check or uncheck every type"

    def on_check(s, e, item=item):
        on = item.state() is not True          # some or none checked -> check all
        for t in item.types:
            t.checked = on
        sync_family(item)
        refresh_summary()

    cb.Click += RoutedEventHandler(on_check)
    put(g, cb, 0)

    name_dock = DockPanel()
    name_dock.Margin = Thickness(0, 0, 10, 0)
    exp = ToggleButton()
    exp.Style = window.FindResource("Exp")
    exp.IsChecked = show_types
    exp.VerticalAlignment = VerticalAlignment.Top
    exp.Margin = Thickness(0, 1, 4, 0)

    def on_exp(s, e, item=item):
        item.open = not show_types
        show_tab(keep_scroll=True)

    exp.Click += RoutedEventHandler(on_exp)
    name_dock.Children.Add(exp)
    names = StackPanel()
    names.Children.Add(text(item.name, 13, wrap=False))
    if item.placed:
        sub = u"placed {0}".format(plural(item.placed, u"time"))
    else:
        sub = u"not placed in the source" if item.model else u""
    if sub:
        names.Children.Add(text(sub, 11, "#8D8D8D", wrap=False))
    name_dock.Children.Add(names)
    put(g, name_dock, 1)

    k = len(item.checked_types())
    types_tb = text(u"{0} of {1}".format(k, len(item.types)) if 0 < k < len(item.types)
                    else str(len(item.types)), 12, "#A8A8A8", wrap=False)
    put(g, types_tb, 2)
    put(g, family_chips(item, statuses), 3)

    if clash:
        if not item.action:
            item.action = ui_default_action()
        cmb = ComboBox()
        cmb.Height = 26
        cmb.VerticalAlignment = VerticalAlignment.Center
        labels = List[str]()
        for _, lab in ACTIONS:
            labels.Add(lab)
        cmb.ItemsSource = labels
        cmb.SelectedIndex = [a for a, _ in ACTIONS].index(item.action)
        cmb.ToolTip = (u"Replace: reload it (types already in the target stay)\n"
                       u"Keep both: bring it in as \"{0} (2)\"\nSkip: leave it alone".format(item.name))

        def on_action(s, e, item=item, cmb=cmb):
            if cmb.SelectedIndex >= 0:
                item.action = ACTIONS[cmb.SelectedIndex][0]

        cmb.SelectionChanged += SelectionChangedEventHandler(on_action)
        put(g, cmb, 4)
    else:
        put(g, text(u"\u2014", 12, "#6F6F6F", wrap=False), 4)
    row.Child = g
    state["rows"][item] = {"cb": cb, "types": types_tb, "type_cbs": []}
    return row


def type_row(item, t, targets):
    row = Border()
    row.Style = window.FindResource("TypeRow")
    g = grid_cols()
    holder = StackPanel()
    holder.Orientation = Orientation.Horizontal
    holder.Margin = Thickness(24, 0, 10, 0)
    cb = CheckBox()
    cb.IsChecked = t.checked
    cb.VerticalAlignment = VerticalAlignment.Center

    def on_check(s, e, item=item, t=t, cb=cb):
        t.checked = bool(cb.IsChecked)
        sync_family(item)
        refresh_summary()

    cb.Click += RoutedEventHandler(on_check)
    holder.Children.Add(cb)
    holder.Children.Add(text(t.name, 12, "#C6C6C6", wrap=False, margin=Thickness(6, 0, 0, 0)))
    put(g, holder, 1)
    wp = WrapPanel()
    wp.VerticalAlignment = VerticalAlignment.Center
    for tg in targets:
        there = tg.has_type(item, t.name)
        wp.Children.Add(chip(u"{0}: {1}".format(tg.short, u"Exists" if there else u"New"),
                             SAME if there else None, size=10,
                             tip=(u"This type is already in {0}." if there else
                                  u"New type for {0}.").format(tg.title)))
    put(g, wp, 3)
    row.Child = g
    state["rows"][item]["type_cbs"].append((cb, t))
    return row


def matches(item):
    """(shown, matched only by a type name)."""
    words = state["q"].strip().lower().split()
    if not words:
        return True, False
    if all(w in item.name.lower() for w in words):
        return True, False
    if any(all(w in t.name.lower() for w in words) for t in item.types):
        return True, True
    return False, False


def visible_items():
    out = []
    if state["tab"] is None:
        return out
    for it in state["cats"].get(state["tab"], {}).get("items", []):
        shown, _ = matches(it)
        if shown and (not state["existing_only"] or has_clash(it)):
            out.append(it)
    return out


def show_tab(keep_scroll=False):
    offset = ui["svList"].VerticalOffset if keep_scroll else 0
    sp = ui["spList"]
    sp.Children.Clear()
    state["rows"] = {}
    targets = checked_targets()
    items = visible_items()
    for it in items:
        by_type = matches(it)[1]
        opened = it.open or by_type
        sp.Children.Add(family_row(it, opened))
        if opened:
            for t in it.types:
                sp.Children.Add(type_row(it, t, targets))
    if items:
        ui["tbEmpty"].Visibility = Visibility.Collapsed
    else:
        if source_doc() is None:
            msg = u"Pick a source model first."
        elif not state["picked"]:
            msg = u"Click Pick Categories and check one or more categories. Each one opens a tab listing its families."
        elif state["existing_only"] and not state["q"].strip():
            msg = u"None of these families exist in the checked targets."
        else:
            msg = u"No family or type matches."
        ui["tbEmpty"].Text = msg
        ui["tbEmpty"].Visibility = Visibility.Visible
    ui["svList"].ScrollToVerticalOffset(offset)
    refresh_summary()


def refresh_summary():
    items = checked_items()
    n_types = sum(len(i.checked_types()) for i in items)
    n = len(checked_targets())
    if items:
        ui["tbSummary"].Text = u"{0} ({1}) checked \u2192 {2}".format(
            plural(len(items), u"family", u"families"), plural(n_types, u"type"), plural(n, u"target"))
    else:
        ui["tbSummary"].Text = u"Nothing checked \u2192 {0}".format(plural(n, u"target"))
    ui["btnReview"].IsEnabled = bool(items and n)
    vis = visible_items()
    ui["chkAll"].IsChecked = bool(vis) and all(i.state() is True for i in vis)
    build_tabs()


# --- toolbar ------------------------------------------------------------------

def on_search(sender, args):
    state["q"] = ui["txtSearch"].Text or u""
    ui["tbPlaceholder"].Visibility = Visibility.Collapsed if state["q"] else Visibility.Visible
    show_tab()


def set_visible_checked(value):
    for it in visible_items():
        for t in it.types:
            t.checked = value
    show_tab(keep_scroll=True)


def on_all(sender, args):
    set_visible_checked(True)


def on_none(sender, args):
    set_visible_checked(False)


def on_check_all(sender, args):
    set_visible_checked(bool(ui["chkAll"].IsChecked))


def on_existing_only(sender, args):
    state["existing_only"] = bool(ui["chkExisting"].IsChecked)
    show_tab()


def on_apply_all(sender, args):
    a = ui_default_action()
    for it in state["cats"].get(state["tab"], {}).get("items", []):
        if has_clash(it):
            it.action = a
    show_tab(keep_scroll=True)


def build_options():
    sp = ui["spOptions"]
    sp.Children.Clear()
    row = WrapPanel()
    for key, label, tip in (
            ("overwrite", u"Replace: also overwrite the parameter values of existing types",
             u"Unchecked: types that already exist in the target keep their own parameter values."),
            ("shared", u"Replace shared nested families too",
             u"Unchecked: shared nested families that already exist in the target stay as they are.")):
        cb = CheckBox()
        cb.Content = label
        cb.ToolTip = tip
        cb.IsChecked = state[key]
        cb.Margin = Thickness(0, 0, 24, 0)

        def on_opt(s, e, key=key, cb=cb):
            state[key] = bool(cb.IsChecked)

        cb.Click += RoutedEventHandler(on_opt)
        row.Children.Add(cb)
    sp.Children.Add(row)
    sp.Children.Add(text(u"Nested families come along with their host. Types already in a target "
                         u"stay, and nothing is deleted. Unchecked types are not brought in.",
                         11, "#8D8D8D", margin=Thickness(0, 4, 0, 0)))


# --- review / transfer --------------------------------------------------------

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


def review_label(item, t=None):
    chosen = item.checked_types()
    if len(chosen) == len(item.types):
        what = u"all {0}".format(plural(len(chosen), u"type"))
    else:
        what = u"{0} of {1} types: {2}".format(len(chosen), len(item.types),
                                               u", ".join(x.name for x in chosen))
    extra = u""
    if t is not None:
        new = len(t.missing(item, chosen))
        if new:
            extra = u", {0}".format(plural(new, u"new type"))
    return u"{0}  ({1} \u00b7 {2}{3})".format(item.name, item.cat, what, extra)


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
        add, rep, keep, skip = [], [], [], []
        for it in items:
            status, _ = t.match(it)
            a = ADD if status is None else resolved_action(it)
            if a == ADD:
                add.append(review_label(it))
            elif a == REPLACE:
                rep.append(review_label(it, t))
            elif a == KEEP:
                keep.append(u"{0} \u2192 {1}".format(review_label(it),
                                                    unique_family_name(t.doc, it.name)))
            else:
                skip.append(u"{0}  ({1})".format(it.name, it.cat))
        if t.doc.IsReadOnly:
            sp.Children.Add(text(u"This model is read-only: nothing can be added.", 12, "#FFB3B8"))
        group_head(sp, u"New ({0})".format(len(add)), "#42BE65")
        bullet_list(sp, add)
        if rep:
            group_head(sp, u"Replace ({0})".format(len(rep)), "#F1C21B")
            bullet_list(sp, rep)
        if keep:
            group_head(sp, u"Keep both ({0})".format(len(keep)), "#F1C21B")
            bullet_list(sp, keep)
        if skip:
            group_head(sp, u"Skip ({0})".format(len(skip)), "#8D8D8D")
            bullet_list(sp, skip, "#A8A8A8")
    sp.Children.Add(text(u"Replace {0} the parameter values of existing types{1}. Types already in a "
                         u"target stay, and nothing is deleted."
                         .format(u"also overwrites" if state["overwrite"] else u"keeps",
                                 u", and replaces shared nested families" if state["shared"] else u""),
                         11, "#A8A8A8", margin=Thickness(0, 10, 0, 0)))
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
                results.append(transfer(sdoc, t, items, state["overwrite"], state["shared"]))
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
    for it in all_items():
        for t in it.types:
            t.checked = False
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
build_options()

state["busy"] = True
try:
    build_sources()
finally:
    state["busy"] = False
_i = ui["cmbSource"].SelectedIndex
set_source(state["sources"][_i] if 0 <= _i < len(state["sources"]) else None)

ui["cmbSource"].SelectionChanged += SelectionChangedEventHandler(on_source_changed)
ui["btnBrowse"].Click += RoutedEventHandler(on_browse)
ui["btnPickCats"].Click += RoutedEventHandler(on_pick_cats)
ui["popCats"].Closed += EventHandler(on_pop_closed)
ui["txtCatSearch"].TextChanged += TextChangedEventHandler(on_cat_search)
ui["btnCatNone"].Click += RoutedEventHandler(on_cat_none)
ui["btnCatDone"].Click += RoutedEventHandler(on_cat_done)
ui["txtSearch"].TextChanged += TextChangedEventHandler(on_search)
ui["btnAll"].Click += RoutedEventHandler(on_all)
ui["btnNone"].Click += RoutedEventHandler(on_none)
ui["chkAll"].Click += RoutedEventHandler(on_check_all)
ui["chkExisting"].Click += RoutedEventHandler(on_existing_only)
ui["btnApplyAll"].Click += RoutedEventHandler(on_apply_all)
ui["btnReview"].Click += RoutedEventHandler(on_review)
ui["btnOvGo"].Click += RoutedEventHandler(on_go)
ui["btnOvBack"].Click += RoutedEventHandler(on_back)
ui["btnOvClose"].Click += RoutedEventHandler(on_result_close)
ui["btnCancel"].Click += RoutedEventHandler(on_cancel)
window.Closed += EventHandler(on_closed)
window.Loaded += RoutedEventHandler(on_loaded)

bd.show_modal(window, uiapp)
