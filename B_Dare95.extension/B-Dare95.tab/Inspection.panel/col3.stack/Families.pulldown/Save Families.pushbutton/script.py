# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Saves loadable families from the project as .rfa files in a folder on your machine.
Families are listed by category: check the ones to save and pick a folder.
Options: a folder for each category, and nested families saved as families of their own
(a family with nested families then gets its own folder, with them in a "Nested" folder inside it).
System families and in-place families can't be saved, so they aren't listed.
__________________________________________________
How-to:

-> Click on the button
-> Click Browse... and pick the folder to save to
-> Choose what happens when a file already exists, and check the options you want
-> Check the families to save (check a category to check all its families)
-> Click Save families
__________________________________________________
Author: Mohamed Bedair"""

import os
import re
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")

from System.Windows import (GridLength, GridUnitType, RoutedEventHandler, TextDecorations,
                            TextWrapping, Thickness, VerticalAlignment, Visibility)
from System.Windows.Input import Cursors
from System.Windows.Controls import (Border, CheckBox, ColumnDefinition, DockPanel, Grid,
                                     StackPanel, TextBlock)
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Documents import Run
from System.Windows.Forms import DialogResult, FolderBrowserDialog

from Autodesk.Revit.DB import Family, FilteredElementCollector, SaveAsOptions
from pyrevit import forms, script
import bd_core as bd
import bd_ui

doc = __revit__.ActiveUIDocument.Document
TOOL = "Save Families"

if doc.IsFamilyDocument:
    bd.alert(u"Open a project first. This tool saves the families loaded in a project.", TOOL, exit=True)

NESTED_DIR = u"Nested"
BAD_CHARS = re.compile(r'[\\/:*?"<>|]')
STATUS = {"ok": (u"Saved", "#42BE65"), "over": (u"Replaced", "#42BE65"),
          "skip": (u"Skipped", "#FDDC69"), "fail": (u"Failed", "#FA4D56")}
MAX_TREE_LINES = 400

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


def safe_name(name):
    """A family or category name that Windows accepts as a file or folder name."""
    clean = BAD_CHARS.sub(u"_", name or u"").strip().rstrip(u".")
    return clean or u"_"


# =============================================================================
#  data
# =============================================================================

class FamItem(object):
    def __init__(self, fam, cat):
        self.fam = fam
        self.name = bd.element_name(fam)
        self.cat = cat
        try:
            self.types = len(list(fam.GetFamilySymbolIds()))
        except Exception:
            self.types = 0
        self.checked = False
        self.nested = None          # None = not read yet, else the names of its nested families


def read_families():
    """{category name: [FamItem]} for every loadable family that can be saved."""
    cats = {}
    for fam in FilteredElementCollector(doc).OfClass(Family):
        try:
            if fam.IsInPlace or not fam.IsEditable:
                continue
            cat = fam.FamilyCategory
            if cat is None:
                continue
            cats.setdefault(cat.Name, []).append(FamItem(fam, cat.Name))
        except Exception:
            pass
    for items in cats.values():
        items.sort(key=lambda i: i.name.lower())
    return cats


def nested_families(fdoc):
    """The editable families loaded into family document fdoc, by name."""
    owner_id = None
    try:
        owner_id = bd.eid_int(fdoc.OwnerFamily.Id)
    except Exception:
        pass
    out = []
    for f in FilteredElementCollector(fdoc).OfClass(Family):
        try:
            if bd.eid_int(f.Id) == owner_id or f.IsInPlace or not f.IsEditable:
                continue
            out.append(f)
        except Exception:
            pass
    out.sort(key=lambda f: bd.element_name(f).lower())
    return out


def read_nested(item):
    fdoc = doc.EditFamily(item.fam)
    try:
        item.nested = [bd.element_name(f) for f in nested_families(fdoc)]
    finally:
        fdoc.Close(False)


# =============================================================================
#  saving
# =============================================================================

def backups(folder, file_name):
    """Names of Revit's backup copies (Name.0001.rfa) of file_name in folder."""
    if not os.path.isdir(folder):
        return set()
    pat = re.compile(u"^" + re.escape(file_name) + u"\\.\\d{4}\\.rfa$", re.I)
    return set(n for n in os.listdir(folder) if pat.match(n))


class Saver(object):
    def __init__(self, root, overwrite):
        self.root = root
        self.overwrite = overwrite
        self.results = []           # (status, path relative to root, reason)

    def rel(self, path):
        try:
            return os.path.relpath(path, self.root)
        except Exception:
            return path

    def save_doc(self, fdoc, folder, name):
        """SaveAs folder/name.rfa. Revit's own backup copies made by the save are removed."""
        file_name = safe_name(name)
        path = os.path.join(folder, file_name + u".rfa")
        existed = os.path.exists(path)
        if existed and not self.overwrite:
            self.results.append(("skip", self.rel(path), u""))
            return
        try:
            if not os.path.isdir(folder):
                os.makedirs(folder)
            before = backups(folder, file_name)
            opts = SaveAsOptions()
            opts.OverwriteExistingFile = True
            opts.MaximumBackups = 1
            fdoc.SaveAs(path, opts)
            for extra in backups(folder, file_name) - before:
                try:
                    os.remove(os.path.join(folder, extra))
                except Exception:
                    pass
            self.results.append(("over" if existed else "ok", self.rel(path), u""))
        except Exception as ex:
            self.results.append(("fail", self.rel(path), why(ex)))

    def save_nested(self, fdoc, folder, seen, depth=0):
        """Every family nested in fdoc, and the ones nested in those, into folder."""
        for nf in nested_families(fdoc):
            name = bd.element_name(nf)
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            try:
                ndoc = fdoc.EditFamily(nf)
            except Exception as ex:
                self.results.append(("fail", self.rel(os.path.join(folder, safe_name(name) + u".rfa")),
                                     u"Couldn't open it: {0}".format(why(ex))))
                continue
            try:
                self.save_doc(ndoc, folder, name)
                if depth < 20:
                    self.save_nested(ndoc, folder, seen, depth + 1)
            finally:
                ndoc.Close(False)

    def save_family(self, item, base, with_nested):
        try:
            fdoc = doc.EditFamily(item.fam)
        except Exception as ex:
            self.results.append(("fail", self.rel(os.path.join(base, safe_name(item.name) + u".rfa")),
                                 u"Couldn't open it: {0}".format(why(ex))))
            return
        try:
            nested = nested_families(fdoc)
            item.nested = [bd.element_name(f) for f in nested]
            if with_nested and nested:
                folder = os.path.join(base, safe_name(item.name))
                self.save_doc(fdoc, folder, item.name)
                self.save_nested(fdoc, os.path.join(folder, NESTED_DIR), set())
            else:
                self.save_doc(fdoc, base, item.name)
        finally:
            fdoc.Close(False)


def save_all(items, root, cat_folder, with_nested, overwrite):
    """(Saver, stopped early)."""
    saver = Saver(root, overwrite)
    stopped = False
    n = len(items)
    with forms.ProgressBar(title=u"Saving families... ({value} of {max_value})", cancellable=True) as pb:
        for i, it in enumerate(items):
            if pb.cancelled:
                stopped = True
                break
            pb.update_progress(i, n)
            base = os.path.join(root, safe_name(it.cat)) if cat_folder else root
            saver.save_family(it, base, with_nested)
        pb.update_progress(n, n)
    return saver, stopped


# =============================================================================
#  window
# =============================================================================

CATS = read_families()
if not CATS:
    bd.alert(u"This project has no loadable families that can be saved.", TOOL, exit=True)

window = bd.load_window(__file__)
ui = {}
for _n in ["txtPath", "tbPathPlaceholder", "btnBrowse", "tglOverwrite", "tglSkip", "chkCatFolder",
           "chkNested", "txtSearch", "tbPlaceholder", "tglShowAll", "tglShowChecked", "btnAll", "btnNone",
           "svList", "spList", "tbEmpty", "spTree", "bdMsg", "tbMsg", "tbSummary",
           "btnSave", "btnClose", "bdOverlay", "tbOvTitle", "tbOvSub", "spOverlay", "btnOvOpen", "btnOvDone"]:
    ui[_n] = window.FindName(_n)

state = {"q": u"", "show": "all", "open": set(), "cat_rows": {}, "root": u""}


def show_msg(value, kind="info"):
    bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], value, kind)


def text(value, size=12, color=None, bold=False, margin=None):
    return bd_ui.text(value, size, color, bold, margin=margin)


def grid_cols():
    g = Grid()
    for w in (None, 80, 120):
        cd = ColumnDefinition()
        cd.Width = GridLength(1, GridUnitType.Star) if w is None else GridLength(w)
        g.ColumnDefinitions.Add(cd)
    return g


def put(g, child, col):
    Grid.SetColumn(child, col)
    g.Children.Add(child)
    return child


# --- what is checked / shown -------------------------------------------------

def all_items():
    for cat in CATS:
        for it in CATS[cat]:
            yield it


def checked_items():
    out = [it for it in all_items() if it.checked]
    out.sort(key=lambda i: (i.cat.lower(), i.name.lower()))
    return out


def matches(it):
    words = state["q"].strip().lower().split()
    if words:
        hay = u" ".join([it.cat, it.name] + (it.nested or [])).lower()
        if not all(w in hay for w in words):
            return False
    return state["show"] == "all" or it.checked


def cat_state(items):
    k = len([i for i in items if i.checked])
    return True if k == len(items) else (False if k == 0 else None)


def cat_count_text(items):
    k = len([i for i in items if i.checked])
    label = bd.plural(len(items), u"family", u"families")
    return u"{0} \u00b7 {1} checked".format(label, k) if k else label


def nested_text(it):
    if it.nested is None:
        return (u"Not read" if ui["chkNested"].IsChecked else u""), "#6F6F6F"
    if not it.nested:
        return u"\u2014", "#6F6F6F"
    return u"{0} nested".format(len(it.nested)), "#A8A8A8"


# --- list ----------------------------------------------------------------------

def cat_row(cat, items, opened):
    row = Border()
    row.Style = window.FindResource("CatRow")
    dock = DockPanel()
    exp = ToggleButton()
    exp.Style = window.FindResource("Exp")
    exp.IsChecked = opened
    exp.VerticalAlignment = VerticalAlignment.Center

    def on_exp(s, e, cat=cat):
        if cat in state["open"]:
            state["open"].discard(cat)
        else:
            state["open"].add(cat)
        render(keep_scroll=True)

    exp.Click += RoutedEventHandler(on_exp)
    dock.Children.Add(exp)
    cb = CheckBox()
    cb.IsChecked = cat_state(items)
    cb.Content = text(cat, 13, bold=True)
    cb.VerticalAlignment = VerticalAlignment.Center
    cb.ToolTip = u"Check or uncheck every family in {0}".format(cat)

    def on_check(s, e, items=items):
        on = cat_state(items) is not True
        for it in items:
            it.checked = on
        show_msg(None)
        if on:
            ensure_nested(items)
        render(keep_scroll=True)

    cb.Click += RoutedEventHandler(on_check)
    dock.Children.Add(cb)
    count = text(cat_count_text(items), 11, "#8D8D8D", margin=Thickness(10, 0, 0, 0))
    dock.Children.Add(count)
    row.Child = dock
    state["cat_rows"][cat] = (cb, count)
    return row


def fam_row(it):
    row = Border()
    row.Style = window.FindResource("Row")
    g = grid_cols()
    names = StackPanel()
    names.Margin = Thickness(26, 0, 10, 0)
    cb = CheckBox()
    cb.IsChecked = it.checked
    cb.Content = text(it.name, 13)
    cb.VerticalAlignment = VerticalAlignment.Center

    def on_check(s, e, it=it, cb=cb):
        it.checked = bool(cb.IsChecked)
        show_msg(None)
        if it.checked and ui["chkNested"].IsChecked and it.nested is None:
            ensure_nested([it])
            render(keep_scroll=True)
            return
        if state["show"] == "checked":
            render(keep_scroll=True)
            return
        cat_cb, count = state["cat_rows"][it.cat]
        cat_cb.IsChecked = cat_state(CATS[it.cat])
        count.Text = cat_count_text(CATS[it.cat])
        refresh_tree()
        refresh_summary()

    cb.Click += RoutedEventHandler(on_check)
    names.Children.Add(cb)
    if it.nested:
        sub = text(u", ".join(it.nested), 11, "#8D8D8D", margin=Thickness(26, 0, 0, 2))
        sub.ToolTip = u"\n".join(it.nested)
        names.Children.Add(sub)
    put(g, names, 0)
    put(g, text(bd.plural(it.types, u"type"), 12, "#A8A8A8"), 1)
    label, color = nested_text(it)
    nt = put(g, text(label, 12, color), 2)
    if it.nested is None and ui["chkNested"].IsChecked:
        nt.ToolTip = u"Not read yet: its nested families are worked out while saving."
    row.Child = g
    return row


def render(keep_scroll=False):
    offset = ui["svList"].VerticalOffset if keep_scroll else 0
    sp = ui["spList"]
    sp.Children.Clear()
    state["cat_rows"] = {}
    searching = bool(state["q"].strip())
    shown = 0
    for cat in sorted(CATS, key=lambda c: c.lower()):
        items = CATS[cat]
        vis = [i for i in items if matches(i)]
        if not vis:
            continue
        shown += 1
        opened = searching or cat in state["open"]
        sp.Children.Add(cat_row(cat, items, opened))
        if opened:
            for it in vis:
                sp.Children.Add(fam_row(it))
    if shown:
        ui["tbEmpty"].Visibility = Visibility.Collapsed
    else:
        ui["tbEmpty"].Text = (u"Nothing checked yet." if state["show"] == "checked" and not searching
                              else u"No family or category matches.")
        ui["tbEmpty"].Visibility = Visibility.Visible
    ui["svList"].ScrollToVerticalOffset(offset)
    refresh_tree()
    refresh_summary()


# --- folder preview ------------------------------------------------------------

def plan():
    """[(folder parts, file name, family name, note)] for the checked families."""
    cat_folder = bool(ui["chkCatFolder"].IsChecked)
    with_nested = bool(ui["chkNested"].IsChecked)
    out = []
    for it in checked_items():
        base = [safe_name(it.cat)] if cat_folder else []
        fname = safe_name(it.name) + u".rfa"
        if with_nested and it.nested:
            own = base + [safe_name(it.name)]
            out.append((own, fname, None))
            seen = set()
            for n in it.nested:
                if n.lower() not in seen:
                    seen.add(n.lower())
                    out.append((own + [NESTED_DIR], safe_name(n) + u".rfa", None))
        else:
            note = u"nested not read yet" if with_nested and it.nested is None else None
            out.append((base, fname, note))
    out.sort(key=lambda e: ([p.lower() for p in e[0]], e[1].lower()))
    return out


def tree_line(depth, parts):
    """parts: [(text, color, strike)]."""
    tb = TextBlock()
    tb.Margin = Thickness(depth * 14, 0, 0, 0)
    for value, color, strike in parts:
        r = Run(value)
        r.Foreground = bd.brush(color)
        if strike:
            r.TextDecorations = TextDecorations.Strikethrough
        tb.Inlines.Add(r)
    return tb


def refresh_tree():
    sp = ui["spTree"]
    sp.Children.Clear()
    entries = plan()
    root = (ui["txtPath"].Text or u"").strip()
    if not entries:
        sp.Children.Add(tree_line(0, [(u"Check families to see where they go.", "#6F6F6F", False)]))
        return
    overwrite = bool(ui["tglOverwrite"].IsChecked)
    sp.Children.Add(tree_line(0, [((root or u"<folder>").rstrip(u"\\") + u"\\", "#F4F4F4", False)]))
    prev = []
    lines = 1
    for parts, fname, note in entries:
        if lines >= MAX_TREE_LINES:
            sp.Children.Add(tree_line(0, [(u"... and more", "#6F6F6F", False)]))
            break
        i = 0
        while i < len(prev) and i < len(parts) and prev[i] == parts[i]:
            i += 1
        for j in range(i, len(parts)):
            sp.Children.Add(tree_line(j + 1, [(parts[j] + u"\\", "#F4F4F4", False)]))
            lines += 1
        prev = parts
        exists = bool(root) and os.path.exists(os.path.join(root, *(parts + [fname])))
        bits = [(fname, "#A8A8A8", exists and not overwrite)]
        if exists:
            bits.append((u"  (exists, skipped)" if not overwrite else u"  (overwrite)", "#6F6F6F", False))
        if note:
            bits.append((u"  ({0})".format(note), "#6F6F6F", False))
        sp.Children.Add(tree_line(len(parts) + 1, bits))
        lines += 1


def refresh_summary():
    items = checked_items()
    ui["btnSave"].IsEnabled = bool(items)
    if not items:
        ui["tbSummary"].Text = u"Nothing checked"
        return
    n_cats = len(set(i.cat for i in items))
    entries = plan()
    files = bd.plural(len(entries), u"file")
    if ui["chkNested"].IsChecked and any(i.nested is None for i in items):
        files += u" + nested families not read yet"
    ui["tbSummary"].Text = u"{0} from {1} \u2192 {2}".format(
        bd.plural(len(items), u"family", u"families"), bd.plural(n_cats, u"category", u"categories"), files)


# --- events ------------------------------------------------------------------

def on_search(value):
    state["q"] = value
    render()


def set_show(mode):
    state["show"] = mode
    ui["tglShowAll"].IsChecked = mode == "all"
    ui["tglShowChecked"].IsChecked = mode == "checked"
    render()


def set_overwrite(on):
    ui["tglOverwrite"].IsChecked = on
    ui["tglSkip"].IsChecked = not on
    refresh_tree()


def set_visible(on):
    shown = [it for it in all_items() if matches(it)]
    for it in shown:
        it.checked = on
    show_msg(None)
    if on:
        ensure_nested(shown)
    render(keep_scroll=True)


def on_path(value):
    show_msg(None)
    refresh_tree()


def on_browse(sender, args):
    dialog = FolderBrowserDialog()
    dialog.Description = u"Folder to save the families in"
    current = (ui["txtPath"].Text or u"").strip()
    if current and os.path.isdir(current):
        dialog.SelectedPath = current
    if dialog.ShowDialog() == DialogResult.OK:
        ui["txtPath"].Text = dialog.SelectedPath


def on_options(sender, args):
    show_msg(None)
    if sender is ui["chkNested"] and ui["chkNested"].IsChecked:
        ensure_nested(checked_items())
    render(keep_scroll=True)


def ensure_nested(items):
    """With 'Save nested families' on, open the checked families whose nested
    families aren't known yet and list them (a progress bar for more than a few)."""
    if not ui["chkNested"].IsChecked:
        return
    todo = [i for i in items if i.checked and i.nested is None]
    if not todo:
        return
    failed = []
    stopped = [False]

    def read_all(pb=None):
        for n, it in enumerate(todo):
            if pb is not None:
                if pb.cancelled:
                    stopped[0] = True
                    return
                pb.update_progress(n, len(todo))
            try:
                read_nested(it)
            except Exception as ex:
                failed.append(u"{0}: {1}".format(it.name, why(ex)))

    window.Cursor = Cursors.Wait
    try:
        if len(todo) > 3:
            with forms.ProgressBar(title=u"Reading nested families... ({value} of {max_value})",
                                   cancellable=True) as pb:
                read_all(pb)
        else:
            read_all()
    finally:
        window.Cursor = None
    if stopped[0]:
        show_msg(u"Stopped reading nested families. The rest are worked out while saving.", "warn")
    elif failed:
        show_msg(u"{0} couldn't be opened to read its nested families: {1}".format(
            bd.plural(len(failed), u"family", u"families"), u"; ".join(failed)), "warn")


def remember():
    try:
        cfg.path = (ui["txtPath"].Text or u"").strip()
        cfg.overwrite = bool(ui["tglOverwrite"].IsChecked)
        cfg.cat_folder = bool(ui["chkCatFolder"].IsChecked)
        cfg.save_nested = bool(ui["chkNested"].IsChecked)
        script.save_config()
    except Exception:
        pass


def on_save(sender, args):
    root = (ui["txtPath"].Text or u"").strip()
    if not root:
        show_msg(u"Pick a folder to save to first.", "error")
        return
    if not os.path.isabs(root):
        show_msg(u"Use a full folder path, like D:\\Families.", "error")
        return
    try:
        if not os.path.isdir(root):
            os.makedirs(root)
    except Exception as ex:
        show_msg(u"Couldn't create the folder: {0}".format(why(ex)), "error")
        return
    items = checked_items()
    if not items:
        return
    remember()
    show_msg(None)
    saver, stopped = save_all(items, root, bool(ui["chkCatFolder"].IsChecked),
                              bool(ui["chkNested"].IsChecked), bool(ui["tglOverwrite"].IsChecked))
    state["root"] = root
    show_result(saver.results, stopped, root)
    render(keep_scroll=True)


def show_result(results, stopped, root):
    count = dict((k, len([r for r in results if r[0] == k])) for k in STATUS)
    saved = count["ok"] + count["over"]
    ui["tbOvTitle"].Text = u"Saved {0}".format(bd.plural(saved, u"file"))
    bits = []
    if stopped:
        bits.append(u"Stopped early")
    if count["over"]:
        bits.append(u"{0} replaced".format(count["over"]))
    if count["skip"]:
        bits.append(u"{0} skipped (already there)".format(count["skip"]))
    if count["fail"]:
        bits.append(u"{0} failed".format(count["fail"]))
    ui["tbOvSub"].Text = u" \u00b7 ".join(bits) if bits else root
    sp = ui["spOverlay"]
    sp.Children.Clear()
    for status, rel, reason in results:
        label, color = STATUS[status]
        line = DockPanel()
        line.Margin = Thickness(0, 2, 0, 2)
        tag = text(label, 12, color, bold=True)
        tag.Width = 70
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
            r2.Foreground = bd.brush("#FA4D56")
            body.Inlines.Add(r2)
        line.Children.Add(body)
        sp.Children.Add(line)
    if not results:
        sp.Children.Add(text(u"Nothing was saved.", 12, "#A8A8A8"))
    ui["bdOverlay"].Visibility = Visibility.Visible


def open_in_explorer(path):
    """Show a folder in File Explorer. Process lives in a different assembly
    before and after Revit 2025 (.NET 4.8 / .NET 8), so it is loaded here."""
    try:
        os.startfile(path)
        return
    except Exception:
        pass
    for assembly in ("System.Diagnostics.Process", "System"):
        try:
            clr.AddReference(assembly)
        except Exception:
            pass
    from System.Diagnostics import Process
    Process.Start("explorer.exe", u'"{0}"'.format(path))


def on_open_folder(sender, args):
    try:
        open_in_explorer(state["root"])
    except Exception as ex:
        bd.alert(u"Couldn't open the folder.", TOOL, details=why(ex))


def on_done(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed


def on_closing(sender, args):
    remember()


# --- start -------------------------------------------------------------------

ui["txtPath"].Text = saved_option("path", u"") or u""
ui["chkCatFolder"].IsChecked = as_bool(saved_option("cat_folder", True))
ui["chkNested"].IsChecked = as_bool(saved_option("save_nested", False))
set_overwrite(as_bool(saved_option("overwrite", True)))

bd_ui.watch_search(ui["txtSearch"], ui["tbPlaceholder"], on_search)
bd_ui.watch_search(ui["txtPath"], ui["tbPathPlaceholder"], on_path)
ui["btnBrowse"].Click += RoutedEventHandler(on_browse)
ui["tglOverwrite"].Click += RoutedEventHandler(lambda s, e: set_overwrite(True))
ui["tglSkip"].Click += RoutedEventHandler(lambda s, e: set_overwrite(False))
ui["chkCatFolder"].Click += RoutedEventHandler(on_options)
ui["chkNested"].Click += RoutedEventHandler(on_options)
ui["tglShowAll"].Click += RoutedEventHandler(lambda s, e: set_show("all"))
ui["tglShowChecked"].Click += RoutedEventHandler(lambda s, e: set_show("checked"))
ui["btnAll"].Click += RoutedEventHandler(lambda s, e: set_visible(True))
ui["btnNone"].Click += RoutedEventHandler(lambda s, e: set_visible(False))
ui["btnSave"].Click += RoutedEventHandler(on_save)
ui["btnClose"].Click += RoutedEventHandler(lambda s, e: window.Close())
ui["btnOvOpen"].Click += RoutedEventHandler(on_open_folder)
ui["btnOvDone"].Click += RoutedEventHandler(on_done)
window.Closing += on_closing

window.Title = u"{0}  -  {1}".format(TOOL, doc.Title)
ui["tglShowAll"].IsChecked = True
render()
bd.show_modal(window, __revit__)
