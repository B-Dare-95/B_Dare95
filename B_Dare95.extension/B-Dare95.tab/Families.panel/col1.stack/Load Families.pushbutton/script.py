# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Loads .rfa files from a folder on your machine into the project.
The files are listed by category (read from each file, without opening it) or by folder.
Families already in the project are reloaded or skipped. Everything loaded is one Undo step.
__________________________________________________
How-to:

-> Click on the button
-> Click Browse... and pick the folder to load from
-> Choose what happens when a family is already in the project
-> Check the families to load (check a category or folder to check all its files)
-> Click Load families
__________________________________________________
Author: Mohamed Bedair"""

import codecs
import os
import re
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")

from System.Windows import (GridLength, GridUnitType, HorizontalAlignment, RoutedEventHandler,
                            TextWrapping, Thickness, VerticalAlignment, Visibility)
from System.Windows.Controls import Border, CheckBox, ColumnDefinition, DockPanel, Grid, TextBlock
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Documents import Run
from System.Windows.Forms import DialogResult, FolderBrowserDialog
from System.Windows.Input import Cursors, Key, KeyEventHandler

from Autodesk.Revit.DB import (Family, FamilySource, FilteredElementCollector, IFamilyLoadOptions,
                               Transaction, TransactionGroup)
from pyrevit import forms, script
import bd_core as bd
import bd_ui

app = __revit__.Application
doc = __revit__.ActiveUIDocument.Document
TOOL = "Load Families"

if doc.IsFamilyDocument:
    bd.alert(u"Open a project first. This tool loads families into a project.", TOOL, exit=True)

BACKUP = re.compile(r"\.\d{4}\.rfa$", re.I)         # Revit's backup copies: Name.0001.rfa
NO_CAT = u"(category not read)"
TOP_DIR = u"(top folder)"
STATUS = {"ok": (u"Loaded", "#42BE65"), "re": (u"Reloaded", "#42BE65"),
          "same": (u"Unchanged", "#A8A8A8"), "skip": (u"Skipped", "#FDDC69"),
          "fail": (u"Failed", "#FA4D56")}
CHIPS = {"new": (u"New", "#0E2A18", "#A7F0BA"), "re": (u"In project, reload", "#3A2E06", "#FDDC69"),
         "skip": (u"In project, skip", "#2A2A2A", "#8D8D8D")}
COLS = (None, 240, 80, 140)

cfg = script.get_config()


def saved_option(name, default):
    try:
        value = cfg.get_option(name, default)
    except Exception:
        return default
    return default if value is None else value


def as_bool(value):
    return value in (True, 1, "1", "True", "true")


def why(ex):
    return getattr(ex, "Message", None) or u"{0}".format(ex)


def size_text(n):
    kb = n / 1024.0
    return u"{0:.1f} MB".format(kb / 1024.0) if kb >= 1000 else u"{0:.0f} KB".format(max(kb, 1))


# =============================================================================
#  files
# =============================================================================

class FileItem(object):
    def __init__(self, path, rel_dir):
        self.path = path
        self.key = os.path.normcase(path)
        self.rel_dir = rel_dir
        self.name = os.path.splitext(os.path.basename(path))[0]
        try:
            self.size = os.path.getsize(path)
        except Exception:
            self.size = 0
        self.cat = None
        self.checked = False


CAT_CACHE = {}          # normcase path -> (modified time, category)


def category_of(path):
    """The family's Revit category, from the summary (part atom) stored in the
    .rfa. The family isn't opened. None when it can't be read."""
    key = os.path.normcase(path)
    try:
        stamp = os.path.getmtime(path)
    except Exception:
        stamp = None
    hit = CAT_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    tmp = os.path.join(os.environ.get("TEMP") or os.path.expanduser("~"), u"bd_load_families_atom.xml")
    cat = None
    try:
        app.ExtractPartAtomFromFamilyFile(path, tmp)
        with codecs.open(tmp, "r", "utf-8", "replace") as f:
            xml = f.read()
        for block in re.findall(r"<category>(.*?)</category>", xml, re.S):
            if "adsk:revit:grouping" in block:
                m = re.search(r"<term>(.*?)</term>", block, re.S)
                if m:
                    cat = (m.group(1).replace(u"&lt;", u"<").replace(u"&gt;", u">").replace(u"&quot;", u'"')
                           .replace(u"&apos;", u"'").replace(u"&amp;", u"&").strip()) or None
                break
    except Exception:
        cat = None
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass
    CAT_CACHE[key] = (stamp, cat)
    return cat


def list_files(root, sub):
    """FileItems for the .rfa files in root (backup copies left out)."""
    out = []
    if not root or not os.path.isdir(root):
        return out
    if sub:
        for folder, dirs, names in os.walk(root):
            dirs.sort(key=lambda d: d.lower())
            rel = os.path.relpath(folder, root)
            rel = u"" if rel in (".", u".") else rel
            for n in sorted(names, key=lambda x: x.lower()):
                if n.lower().endswith(".rfa") and not BACKUP.search(n):
                    out.append(FileItem(os.path.join(folder, n), rel))
    else:
        for n in sorted(os.listdir(root), key=lambda x: x.lower()):
            p = os.path.join(root, n)
            if n.lower().endswith(".rfa") and not BACKUP.search(n) and os.path.isfile(p):
                out.append(FileItem(p, u""))
    return out


def read_categories(items):
    """Fill item.cat. A cancellable progress bar for more than a few files.
    Returns False when stopped."""
    todo = [i for i in items if i.cat is None]
    if len(todo) <= 15:
        for it in todo:
            it.cat = category_of(it.path)
        return True
    with forms.ProgressBar(title=u"Reading family categories... ({value} of {max_value})",
                           cancellable=True) as pb:
        for n, it in enumerate(todo):
            if pb.cancelled:
                return False
            if n % 5 == 0:
                pb.update_progress(n, len(todo))
            it.cat = category_of(it.path)
        pb.update_progress(len(todo), len(todo))
    return True


def project_families():
    names = set()
    for f in FilteredElementCollector(doc).OfClass(Family):
        names.add(bd.element_name(f, u"").lower())
    return names


# =============================================================================
#  loading
# =============================================================================

class LoadOptions(IFamilyLoadOptions):
    """Answers Revit's 'family already exists' questions without a dialog."""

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


def load_all(items, reload_existing, overwrite, shared):
    """Load the files, one Undo step. Returns (results, stopped); stopped
    means cancelled, and nothing was kept."""
    results = []
    in_project = project_families()
    opts = LoadOptions(overwrite, shared)
    tg = TransactionGroup(doc, TOOL)
    tg.Start()
    try:
        with forms.ProgressBar(title=u"Loading families... ({value} of {max_value})", cancellable=True) as pb:
            for n, it in enumerate(items):
                if pb.cancelled:
                    tg.RollBack()
                    return [], True
                pb.update_progress(n, len(items))
                rel = os.path.join(it.rel_dir, it.name + u".rfa") if it.rel_dir else it.name + u".rfa"
                existed = it.name.lower() in in_project
                if existed and not reload_existing:
                    results.append(("skip", rel, u""))
                    continue
                if not os.path.isfile(it.path):
                    results.append(("fail", rel, u"The file is no longer there."))
                    continue
                t = Transaction(doc, u"{0}: {1}".format(TOOL, it.name))
                t.Start()
                try:
                    fam = clr.Reference[Family]()
                    ok = doc.LoadFamily(it.path, opts, fam)
                    t.Commit()
                    if ok:
                        results.append(("re" if existed else "ok", rel, u""))
                        in_project.add(it.name.lower())
                    elif existed:
                        results.append(("same", rel, u"Revit didn't reload it: the project's version may be the same"))
                    else:
                        results.append(("fail", rel, u"Revit didn't load it."))
                except Exception as ex:
                    if t.HasStarted() and not t.HasEnded():
                        t.RollBack()
                    results.append(("fail", rel, why(ex)))
            pb.update_progress(len(items), len(items))
        if any(r[0] in ("ok", "re") for r in results):
            tg.Assimilate()
        else:
            tg.RollBack()
    except Exception:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        raise
    return results, False


# =============================================================================
#  window
# =============================================================================

window = bd.load_window(__file__)
ui = {}
for _n in ["txtPath", "tbPathPlaceholder", "btnBrowse", "chkSub", "tglReload", "tglSkip",
           "chkOverwrite", "chkShared", "txtSearch", "tbPlaceholder", "tglByCat", "tglByDir", "tglShowAll",
           "tglShowNew", "tglShowIn", "tglShowChecked", "btnAll", "btnNone", "tbHead1", "tbHead2", "svList",
           "spList", "tbEmpty", "bdMsg", "tbMsg", "tbSummary", "btnLoad", "btnClose", "bdOverlay", "tbOvTitle",
           "tbOvSub", "spOverlay", "btnOvDone"]:
    ui[_n] = window.FindName(_n)

SHOW_TGL = {"all": ui["tglShowAll"], "new": ui["tglShowNew"], "in": ui["tglShowIn"],
            "checked": ui["tglShowChecked"]}
state = {"q": u"", "show": "all", "group": "cat", "open": set(), "grp_rows": {}, "root": u"",
         "items": [], "in_project": project_families()}


def show_msg(value, kind="info"):
    bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], value, kind)


def text(value, size=12, color=None, bold=False, margin=None):
    return bd_ui.text(value, size, color, bold, margin=margin)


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


def reloading():
    return bool(ui["tglReload"].IsChecked)


# --- what is checked / shown -------------------------------------------------

def in_project(it):
    return it.name.lower() in state["in_project"]


def group_of(it):
    if state["group"] == "cat":
        return it.cat or NO_CAT
    return it.rel_dir or TOP_DIR


def matches(it):
    words = state["q"].strip().lower().split()
    if words:
        hay = u" ".join([it.name, it.rel_dir, it.cat or u""]).lower()
        if not all(w in hay for w in words):
            return False
    show = state["show"]
    if show == "new":
        return not in_project(it)
    if show == "in":
        return in_project(it)
    if show == "checked":
        return it.checked
    return True


def checked_items():
    return [i for i in state["items"] if i.checked]


def grp_state(items):
    k = len([i for i in items if i.checked])
    return True if k == len(items) else (False if k == 0 else None)


def grp_count_text(items):
    k = len([i for i in items if i.checked])
    label = bd.plural(len(items), u"file")
    return u"{0} \u00b7 {1} checked".format(label, k) if k else label


def chip_for(it):
    if not in_project(it):
        return CHIPS["new"]
    return CHIPS["re"] if reloading() else CHIPS["skip"]


# --- list ----------------------------------------------------------------------

def grp_row(name, items, opened):
    row = Border()
    row.Style = window.FindResource("CatRow")
    dock = DockPanel()
    exp = ToggleButton()
    exp.Style = window.FindResource("Exp")
    exp.IsChecked = opened
    exp.VerticalAlignment = VerticalAlignment.Center

    def on_exp(s, e, name=name):
        if name in state["open"]:
            state["open"].discard(name)
        else:
            state["open"].add(name)
        render(keep_scroll=True)

    exp.Click += RoutedEventHandler(on_exp)
    dock.Children.Add(exp)
    cb = CheckBox()
    cb.IsChecked = grp_state(items)
    cb.Content = text(name, 13, bold=True)
    cb.VerticalAlignment = VerticalAlignment.Center
    cb.ToolTip = u"Check or uncheck every file in {0}".format(name)

    def on_check(s, e, items=items):
        on = grp_state(items) is not True
        for it in items:
            it.checked = on
        show_msg(None)
        render(keep_scroll=True)

    cb.Click += RoutedEventHandler(on_check)
    dock.Children.Add(cb)
    count = text(grp_count_text(items), 11, "#8D8D8D", margin=Thickness(10, 0, 0, 0))
    dock.Children.Add(count)
    row.Child = dock
    state["grp_rows"][name] = (cb, count, items)
    return row


def file_row(it):
    row = Border()
    row.Style = window.FindResource("Row")
    g = grid_cols()
    cb = CheckBox()
    cb.IsChecked = it.checked
    cb.Content = text(it.name, 13)
    cb.VerticalAlignment = VerticalAlignment.Center
    cb.Margin = Thickness(26, 0, 10, 0)
    cb.ToolTip = it.path

    def on_check(s, e, it=it, cb=cb):
        it.checked = bool(cb.IsChecked)
        show_msg(None)
        if state["show"] == "checked":
            render(keep_scroll=True)
            return
        gcb, count, items = state["grp_rows"][group_of(it)]
        gcb.IsChecked = grp_state(items)
        count.Text = grp_count_text(items)
        refresh_summary()

    cb.Click += RoutedEventHandler(on_check)
    put(g, cb, 0)
    second = (it.rel_dir or TOP_DIR) if state["group"] == "cat" else (it.cat or NO_CAT)
    cell = put(g, text(second, 12, "#A8A8A8", margin=Thickness(0, 0, 10, 0)), 1)
    cell.ToolTip = second
    put(g, text(size_text(it.size), 12, "#A8A8A8"), 2)
    label, back, fore = chip_for(it)
    chip = put(g, bd_ui.chip(label, back, fore, margin=(0, 0, 0, 0), center=True), 3)
    chip.HorizontalAlignment = HorizontalAlignment.Left
    row.Child = g
    return row


def render(keep_scroll=False):
    offset = ui["svList"].VerticalOffset if keep_scroll else 0
    by_cat = state["group"] == "cat"
    ui["tbHead1"].Text = u"CATEGORY / FAMILY" if by_cat else u"FOLDER / FAMILY"
    ui["tbHead2"].Text = u"FOLDER" if by_cat else u"CATEGORY"
    n_new = len([i for i in state["items"] if not in_project(i)])
    n_in = len(state["items"]) - n_new
    for key, label, n in (("all", u"All", len(state["items"])), ("new", u"New", n_new),
                          ("in", u"In project", n_in), ("checked", u"Checked", len(checked_items()))):
        SHOW_TGL[key].Content = u"{0} ({1})".format(label, n)
        SHOW_TGL[key].IsChecked = key == state["show"]
    ui["tglByCat"].IsChecked = by_cat
    ui["tglByDir"].IsChecked = not by_cat
    sp = ui["spList"]
    sp.Children.Clear()
    state["grp_rows"] = {}
    groups = {}
    for it in state["items"]:
        groups.setdefault(group_of(it), []).append(it)
    searching = bool(state["q"].strip())
    shown = 0
    for name in sorted(groups, key=lambda g: (g in (NO_CAT, TOP_DIR), g.lower())):
        items = groups[name]
        vis = [i for i in items if matches(i)]
        if not vis:
            continue
        shown += 1
        opened = searching or name in state["open"]
        sp.Children.Add(grp_row(name, items, opened))
        if opened:
            for it in vis:
                sp.Children.Add(file_row(it))
    if shown:
        ui["tbEmpty"].Visibility = Visibility.Collapsed
    else:
        if not state["root"]:
            ui["tbEmpty"].Text = u"Pick a folder to list its families."
        elif not state["items"]:
            ui["tbEmpty"].Text = u"No .rfa files in this folder."
        else:
            ui["tbEmpty"].Text = u"Nothing matches."
        ui["tbEmpty"].Visibility = Visibility.Visible
    ui["svList"].ScrollToVerticalOffset(offset)
    refresh_summary()


def refresh_summary():
    items = checked_items()
    ui["btnLoad"].IsEnabled = bool(items)
    if not items:
        ui["tbSummary"].Text = u"Nothing checked" if state["items"] else u""
        return
    n_in = len([i for i in items if in_project(i)])
    parts = [u"{0} new".format(len(items) - n_in)]
    if n_in:
        parts.append(u"{0} reloaded".format(n_in) if reloading()
                     else u"{0} skipped (already in the project)".format(n_in))
    ui["tbSummary"].Text = u"{0} checked: {1}".format(bd.plural(len(items), u"file"), u", ".join(parts))
    SHOW_TGL["checked"].Content = u"Checked ({0})".format(len(items))


# --- folder ------------------------------------------------------------------

def scan(force=False):
    """List the .rfa files of the folder in the path box."""
    root = (ui["txtPath"].Text or u"").strip()
    if root == state["root"] and not force:
        return
    if root and not os.path.isdir(root):
        state["root"], state["items"] = u"", []
        show_msg(u"This folder doesn't exist: {0}".format(root), "error")
        render()
        return
    was = set(i.key for i in checked_items())
    state["root"] = root
    window.Cursor = Cursors.Wait
    try:
        items = list_files(root, bool(ui["chkSub"].IsChecked))
    finally:
        window.Cursor = None
    for it in items:
        it.checked = it.key in was
    window.Cursor = Cursors.Wait
    try:
        done = read_categories(items)
    finally:
        window.Cursor = None
    state["items"] = items
    if not done:
        show_msg(u"Stopped reading categories: the rest are listed under {0}.".format(NO_CAT), "warn")
    elif root:
        show_msg(None)
    render()


def on_browse(sender, args):
    dialog = FolderBrowserDialog()
    dialog.Description = u"Folder to load the families from"
    current = (ui["txtPath"].Text or u"").strip()
    if current and os.path.isdir(current):
        dialog.SelectedPath = current
    if dialog.ShowDialog() == DialogResult.OK:
        ui["txtPath"].Text = dialog.SelectedPath
        scan()


def on_path_key(sender, args):
    if args.Key == Key.Enter:
        scan(force=True)


def on_path_lost(sender, args):
    scan()


# --- events ------------------------------------------------------------------

def on_search(value):
    state["q"] = value
    render()


def set_show(mode):
    state["show"] = mode
    render()


def set_group(mode):
    if mode != state["group"]:
        state["group"] = mode
        state["open"] = set()
    render()


def set_reload(on):
    ui["tglReload"].IsChecked = on
    ui["tglSkip"].IsChecked = not on
    ui["chkOverwrite"].IsEnabled = on
    ui["chkShared"].IsEnabled = on
    render(keep_scroll=True)


def set_visible(on):
    for it in state["items"]:
        if matches(it):
            it.checked = on
    show_msg(None)
    render(keep_scroll=True)


def remember():
    try:
        cfg.path = (ui["txtPath"].Text or u"").strip()
        cfg.subfolders = bool(ui["chkSub"].IsChecked)
        cfg.reload = reloading()
        cfg.overwrite = bool(ui["chkOverwrite"].IsChecked)
        cfg.shared = bool(ui["chkShared"].IsChecked)
        cfg.group = state["group"]
        script.save_config()
    except Exception:
        pass


def on_load(sender, args):
    items = checked_items()
    if not items:
        return
    remember()
    show_msg(None)
    try:
        results, stopped = load_all(items, reloading(), bool(ui["chkOverwrite"].IsChecked),
                                    bool(ui["chkShared"].IsChecked))
    except Exception as ex:
        bd.alert(u"Nothing was loaded.", TOOL, heading=u"Loading failed", details=why(ex))
        return
    if stopped:
        show_msg(u"Stopped: nothing was loaded.", "warn")
        return
    state["in_project"] = project_families()
    show_result(results)
    render(keep_scroll=True)


def show_result(results):
    count = dict((k, len([r for r in results if r[0] == k])) for k in STATUS)
    loaded = count["ok"] + count["re"]
    ui["tbOvTitle"].Text = u"Loaded {0}".format(bd.plural(loaded, u"family", u"families"))
    bits = []
    if count["ok"]:
        bits.append(u"{0} new".format(count["ok"]))
    if count["re"]:
        bits.append(u"{0} reloaded".format(count["re"]))
    if count["same"]:
        bits.append(u"{0} unchanged".format(count["same"]))
    if count["skip"]:
        bits.append(u"{0} skipped (already in the project)".format(count["skip"]))
    if count["fail"]:
        bits.append(u"{0} failed".format(count["fail"]))
    if loaded:
        bits.append(u"One Undo step: {0}".format(TOOL))
    ui["tbOvSub"].Text = u" \u00b7 ".join(bits)
    sp = ui["spOverlay"]
    sp.Children.Clear()
    for status, rel, reason in results:
        label, color = STATUS[status]
        line = DockPanel()
        line.Margin = Thickness(0, 2, 0, 2)
        tag = text(label, 12, color, bold=True)
        tag.Width = 80
        tag.VerticalAlignment = VerticalAlignment.Top
        line.Children.Add(tag)
        body = TextBlock()
        body.TextWrapping = TextWrapping.Wrap
        body.FontSize = 12
        r = Run(rel)
        r.Foreground = bd.brush("#F4F4F4")
        body.Inlines.Add(r)
        if reason:
            r2 = Run(u": " + reason)
            r2.Foreground = bd.brush("#FA4D56" if status == "fail" else "#8D8D8D")
            body.Inlines.Add(r2)
        line.Children.Add(body)
        sp.Children.Add(line)
    ui["bdOverlay"].Visibility = Visibility.Visible


def on_done(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed


def on_closing(sender, args):
    remember()


# --- start -------------------------------------------------------------------

ui["txtPath"].Text = saved_option("path", u"") or u""
ui["chkSub"].IsChecked = as_bool(saved_option("subfolders", True))
ui["chkOverwrite"].IsChecked = as_bool(saved_option("overwrite", False))
ui["chkShared"].IsChecked = as_bool(saved_option("shared", False))
state["group"] = "dir" if saved_option("group", "cat") == "dir" else "cat"
ui["tglReload"].IsChecked = as_bool(saved_option("reload", True))
ui["tglSkip"].IsChecked = not ui["tglReload"].IsChecked
ui["chkOverwrite"].IsEnabled = ui["chkShared"].IsEnabled = bool(ui["tglReload"].IsChecked)

bd_ui.watch_search(ui["txtSearch"], ui["tbPlaceholder"], on_search)
bd_ui.watch_search(ui["txtPath"], ui["tbPathPlaceholder"])
ui["txtPath"].KeyDown += KeyEventHandler(on_path_key)
ui["txtPath"].LostFocus += RoutedEventHandler(on_path_lost)
ui["btnBrowse"].Click += RoutedEventHandler(on_browse)
ui["chkSub"].Click += RoutedEventHandler(lambda s, e: scan(force=True))
ui["tglReload"].Click += RoutedEventHandler(lambda s, e: set_reload(True))
ui["tglSkip"].Click += RoutedEventHandler(lambda s, e: set_reload(False))
ui["tglByCat"].Click += RoutedEventHandler(lambda s, e: set_group("cat"))
ui["tglByDir"].Click += RoutedEventHandler(lambda s, e: set_group("dir"))
for _key, _tgl in SHOW_TGL.items():
    _tgl.Click += RoutedEventHandler(lambda s, e, k=_key: set_show(k))
ui["btnAll"].Click += RoutedEventHandler(lambda s, e: set_visible(True))
ui["btnNone"].Click += RoutedEventHandler(lambda s, e: set_visible(False))
ui["btnLoad"].Click += RoutedEventHandler(on_load)
ui["btnClose"].Click += RoutedEventHandler(lambda s, e: window.Close())
ui["btnOvDone"].Click += RoutedEventHandler(on_done)
window.Closing += on_closing

window.Title = u"{0}  -  {1}".format(TOOL, doc.Title)
if os.path.isdir(ui["txtPath"].Text):
    scan(force=True)
else:
    render()
bd.show_modal(window, __revit__)
