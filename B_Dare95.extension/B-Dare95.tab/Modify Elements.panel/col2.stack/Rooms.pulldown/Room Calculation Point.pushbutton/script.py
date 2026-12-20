# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Lists every door family in the project with an on / off switch for its Room Calculation Point.
On, a door's From Room / To Room follow the family's arrow, whichever way the door is flipped.
Each changed family is opened, switched and loaded back; door types keep their parameter values.
__________________________________________________
How-to:

-> Click on the button
-> Flip the switch next to each door family (or use All on / All off for the families shown)
-> Click Apply changes. Everything is one Undo step
-> Click Refresh after loading or editing door families in Revit
__________________________________________________
Author: Mohamed Bedair"""

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Windows import (GridLength, GridUnitType, HorizontalAlignment, RoutedEventHandler,
                            VerticalAlignment, Visibility)
from System.Windows.Input import Cursors
from System.Windows.Controls import Border, ColumnDefinition, Grid, StackPanel
from System.Windows.Controls.Primitives import ToggleButton

from Autodesk.Revit.DB import (BuiltInCategory, BuiltInParameter, CheckoutStatus, Family,
                               FamilyInstance, FamilySource, FilteredElementCollector,
                               IFamilyLoadOptions, Transaction, TransactionGroup, WorksharingUtils)
from pyrevit import forms, script

import bd_core as bd
import bd_ui

TOOL = u"Room Calculation Point"

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
if doc.IsFamilyDocument:
    bd.alert(u"Room Calculation Point works in project models, not in the Family Editor.", TOOL, exit=True)

COLS = (60, None, 110, 70, 190)
C_TEXT = "#F4F4F4"
C_SUB = "#A8A8A8"
C_MUTED = "#8D8D8D"
C_OK = "#42BE65"
C_WARN = "#FDDC69"
C_BAD = "#FA4D56"
CALC_BIP = getattr(BuiltInParameter, "ROOM_CALCULATION_POINT", None)


# ---------------------------------------------------------------- Revit
class KeepProjectValues(IFamilyLoadOptions):
    """Reload over the family in the project: types keep their values,
    shared nested families stay as they are."""

    def OnFamilyFound(self, familyInUse, overwriteParameterValues):
        overwriteParameterValues.Value = False
        return True

    def OnSharedFamilyFound(self, sharedFamily, familyInUse, source, overwriteParameterValues):
        source.Value = FamilySource.Project
        overwriteParameterValues.Value = False
        return True


def calc_param(family):
    """The Room Calculation Point parameter of a family (in a family document)."""
    p = family.get_Parameter(CALC_BIP) if CALC_BIP is not None else None
    if p is None:
        p = family.LookupParameter(u"Room Calculation Point")
    return p


def read_in_family(fam):
    """Open a temporary copy of the family to read the setting. None = unknown."""
    famdoc = doc.EditFamily(fam)
    try:
        p = calc_param(famdoc.OwnerFamily)
        return None if p is None else p.AsInteger() == 1
    finally:
        famdoc.Close(False)


def switch_family(fam, on):
    """Set Room Calculation Point in the family and load it back. Returns the
    reloaded family: Revit replaces the element, so the old reference dies."""
    famdoc = doc.EditFamily(fam)
    try:
        p = calc_param(famdoc.OwnerFamily)
        if p is None or p.IsReadOnly:
            raise ValueError(u"this family has no Room Calculation Point setting")
        t = Transaction(famdoc, TOOL)
        t.Start()
        try:
            p.Set(1 if on else 0)
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise
        new = famdoc.LoadFamily(doc, KeepProjectValues())
        if new is None:
            raise ValueError(u"Revit didn't load it back")
        return new
    finally:
        famdoc.Close(False)


def live_family(it):
    """The family as it is in the model now. A reload invalidates the element
    we held, so look it up again (by id, then by name) when needed."""
    if it.fam is not None and it.fam.IsValidObject:
        return it.fam
    fam = doc.GetElement(bd.to_eid(it.id))
    if not isinstance(fam, Family):
        fam = None
        for f in FilteredElementCollector(doc).OfClass(Family):
            if bd.element_name(f) == it.name:
                fam = f
                break
    if fam is None:
        raise ValueError(u"the family is no longer in the project")
    it.fam, it.id = fam, bd.eid_int(fam.Id)
    return fam


class FamItem(object):
    def __init__(self, fam, placed, on_placed):
        self.fam = fam
        self.id = bd.eid_int(fam.Id)
        self.name = bd.element_name(fam)
        self.placed = placed
        self.types = len(list(fam.GetFamilySymbolIds()))
        self.on = on_placed             # current setting (None = unknown)
        self.want = on_placed           # what the switch says
        self.blocked = u""              # why it can't be changed
        if fam.IsInPlace:
            self.blocked = u"in-place family"
        elif not fam.IsEditable:
            self.blocked = u"can't be edited"
        elif doc.IsWorkshared and WorksharingUtils.GetCheckoutStatus(doc, fam.Id) == \
                CheckoutStatus.OwnedByOtherUser:
            self.blocked = u"another user is editing it"

    @property
    def changed(self):
        return not self.blocked and self.on is not None and self.want != self.on


def read_families():
    """[FamItem] for every door family. Placed families are read from their
    doors; the others are opened (with a progress bar). None = cancelled."""
    placed, on_placed = {}, {}
    for door in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Doors) \
            .WhereElementIsNotElementType():
        if not isinstance(door, FamilyInstance):
            continue
        try:
            fid = bd.eid_int(door.Symbol.Family.Id)
        except Exception:
            continue
        placed[fid] = placed.get(fid, 0) + 1
        try:
            if door.HasSpatialElementFromToCalculationPoints:
                on_placed[fid] = True
            else:
                on_placed.setdefault(fid, False)
        except Exception:
            pass
    door_cat = bd.eid_int(doc.Settings.Categories.get_Item(BuiltInCategory.OST_Doors).Id)
    items = []
    for fam in FilteredElementCollector(doc).OfClass(Family):
        try:
            cat = fam.FamilyCategory
            if cat is None or bd.eid_int(cat.Id) != door_cat:
                continue
        except Exception:
            continue
        fid = bd.eid_int(fam.Id)
        items.append(FamItem(fam, placed.get(fid, 0), on_placed.get(fid)))
    unknown = [i for i in items if i.on is None and not i.fam.IsInPlace and i.fam.IsEditable]
    if unknown:
        with forms.ProgressBar(title=u"Reading door families that aren't placed ({value} of {max_value})",
                               cancellable=True) as pb:
            for n, it in enumerate(unknown, 1):
                if pb.cancelled:
                    return None
                pb.update_progress(n, len(unknown))
                try:
                    it.on = it.want = read_in_family(it.fam)
                except Exception:
                    pass
    for it in items:
        if it.on is None and not it.blocked:
            it.blocked = u"couldn't read its setting"
    items.sort(key=lambda i: i.name.lower())
    return items


def apply_changes(items):
    """Switch every changed family, one Undo step. Returns (done, failed)
    or None when cancelled (nothing is kept then)."""
    done, failed = [], []
    tg = TransactionGroup(doc, TOOL)
    tg.Start()
    try:
        with forms.ProgressBar(title=u"Switching Room Calculation Point ({value} of {max_value})",
                               cancellable=True) as pb:
            for n, it in enumerate(items, 1):
                if pb.cancelled:
                    tg.RollBack()
                    return None
                pb.update_progress(n, len(items))
                try:
                    new = switch_family(live_family(it), it.want)
                    it.fam, it.id = new, bd.eid_int(new.Id)
                    done.append(it)
                except Exception as ex:
                    failed.append((it, u"{0}".format(ex)))
        if done:
            tg.Assimilate()
        else:
            tg.RollBack()
    except Exception:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        raise
    return done, failed


# ---------------------------------------------------------------- Revit calls from the window
def api(job, done=None):
    """Run job(uiapp) now (the window is modal, so Revit's API is available),
    then done(result). An exception raised by the job is passed to done."""
    window.Cursor = Cursors.Wait
    try:
        result = job(__revit__)
    except Exception as ex:
        result = ex
    window.Cursor = None
    if done is not None:
        done(result)


# ---------------------------------------------------------------- window
ITEMS = read_families()
if ITEMS is None:                 # progress bar cancelled
    script.exit()
if not ITEMS:
    bd.alert(u"There are no door families in this project.", TOOL, exit=True)

window = bd.load_window(__file__)
ui = dict((n, window.FindName(n)) for n in (
    "tglAll", "tglOn", "tglOff", "btnAllOn", "btnAllOff", "txtSearch", "tbPlaceholder", "svList",
    "spRows", "tbEmpty", "bdMsg", "tbMsg", "btnApply", "btnClose", "btnRefresh", "tbSummary"))
FILTER_TGL = {"all": ui["tglAll"], "on": ui["tglOn"], "off": ui["tglOff"]}
state = {"filter": "all", "q": u""}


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


def status_of(it):
    if it.blocked:
        return u"Can't change: " + it.blocked, C_MUTED
    if it.changed:
        return (u"Will turn on" if it.want else u"Will turn off"), C_WARN
    return (u"On" if it.on else u"Off"), (C_OK if it.on else C_SUB)


def make_row(it):
    row = Border()
    row.Style = window.FindResource("Row")
    g = grid_cols()
    sw = ToggleButton()
    sw.Style = window.FindResource("Switch")
    sw.IsChecked = bool(it.want)
    sw.IsEnabled = not it.blocked
    sw.HorizontalAlignment = HorizontalAlignment.Left
    sw.VerticalAlignment = VerticalAlignment.Center
    sw.ToolTip = (u"Room Calculation Point is {0}. Click to switch it {1}."
                  .format(u"on" if it.want else u"off", u"off" if it.want else u"on")
                  if not it.blocked else u"Can't change: " + it.blocked)
    status = bd_ui.text(u"", 12)

    def on_switch(s, e, it=it, status=status):
        it.want = bool(s.IsChecked)
        label, color = status_of(it)
        status.Text = label
        status.Foreground = bd.brush(color)
        refresh_summary()

    sw.Click += RoutedEventHandler(on_switch)
    put(g, sw, 0)
    names = StackPanel()
    names.VerticalAlignment = VerticalAlignment.Center
    names.Children.Add(bd_ui.text(it.name, 13, C_TEXT, margin=(0, 0, 10, 0)))
    put(g, names, 1)
    put(g, bd_ui.text(str(it.placed) if it.placed else u"not placed", 12,
                      C_SUB if it.placed else C_MUTED), 2)
    put(g, bd_ui.text(str(it.types), 12, C_SUB), 3)
    label, color = status_of(it)
    status.Text = label
    status.Foreground = bd.brush(color)
    put(g, status, 4)
    row.Child = g
    return row


def visible():
    words = state["q"].strip().lower().split()
    out = []
    for it in ITEMS:
        if words and not all(w in it.name.lower() for w in words):
            continue
        if state["filter"] == "on" and not it.on:
            continue
        if state["filter"] == "off" and it.on is not False:
            continue
        out.append(it)
    return out


def render(keep_scroll=False):
    offset = ui["svList"].VerticalOffset if keep_scroll else 0
    n_on = len([i for i in ITEMS if i.on])
    n_off = len([i for i in ITEMS if i.on is False])
    for key, label, n in (("all", u"All", len(ITEMS)), ("on", u"On", n_on), ("off", u"Off", n_off)):
        FILTER_TGL[key].Content = u"{0} ({1})".format(label, n)
        FILTER_TGL[key].IsChecked = (key == state["filter"])
    sp = ui["spRows"]
    sp.Children.Clear()
    shown = visible()
    for it in shown:
        sp.Children.Add(make_row(it))
    ui["tbEmpty"].Text = u"Nothing matches." if state["q"].strip() else u"No door family here."
    ui["tbEmpty"].Visibility = Visibility.Collapsed if shown else Visibility.Visible
    ui["svList"].ScrollToVerticalOffset(offset)
    refresh_summary()


def refresh_summary():
    changes = [i for i in ITEMS if i.changed]
    n_on = len([i for i in changes if i.want])
    n_off = len(changes) - n_on
    if changes:
        parts = []
        if n_on:
            parts.append(u"{0} to turn on".format(n_on))
        if n_off:
            parts.append(u"{0} to turn off".format(n_off))
        ui["tbSummary"].Text = u"{0}: {1}".format(bd.plural(len(changes), u"change"), u", ".join(parts))
    else:
        ui["tbSummary"].Text = u"No changes yet"
    ui["btnApply"].IsEnabled = bool(changes)


def set_shown(on):
    for it in visible():
        if not it.blocked and it.on is not None:
            it.want = on
    render(keep_scroll=True)


def on_filter(sender, args):
    for key, tgl in FILTER_TGL.items():
        if tgl is sender:
            state["filter"] = key
    render()


def on_search(value):
    state["q"] = value
    render()


def on_apply(sender, args):
    changes = [i for i in ITEMS if i.changed]
    if not changes:
        return
    ui["btnApply"].IsEnabled = False
    api(lambda uiapp: apply_changes(changes), applied)


def applied(result):
    if isinstance(result, Exception):
        refresh_summary()
        bd.alert(u"Nothing was changed.", TOOL, heading=u"Switching failed", details=u"{0}".format(result))
        return
    if result is None:
        bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], u"Stopped: nothing was changed.", "warn")
        refresh_summary()
        return
    done, failed = result
    for it in done:
        it.on = it.want
    for it, _ in failed:
        it.want = it.on
    n_on = len([i for i in done if i.on])
    msg = u"Switched {0}: {1} on, {2} off. One Undo step: {3}.".format(
        bd.plural(len(done), u"family", u"families"), n_on, len(done) - n_on, TOOL)
    bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], msg, "ok" if not failed else "warn")
    render(keep_scroll=True)
    if failed:
        bd.alert(u"{0} couldn't be switched.".format(bd.plural(len(failed), u"family", u"families")), TOOL,
                 details=u"\n".join(u"{0}: {1}".format(it.name, why) for it, why in failed))


def on_refresh(sender, args):
    api(lambda uiapp: read_families(), refreshed)


def refreshed(result):
    global ITEMS
    if isinstance(result, Exception):
        bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], u"Couldn't read the door families: {0}".format(result),
                           "error")
        return
    if result is None:              # progress bar cancelled: keep the list as it is
        return
    pending = dict((i.name, i.want) for i in ITEMS if i.changed)
    ITEMS = result
    for it in ITEMS:                # switches flipped but not applied stay flipped
        if it.name in pending and not it.blocked and it.on is not None:
            it.want = pending[it.name]
    bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], u"Read again: {0}.".format(
        bd.plural(len(ITEMS), u"door family", u"door families")), "info")
    render(keep_scroll=True)


def on_close(sender, args):
    window.Close()


def on_closing(sender, args):
    pending = [i for i in ITEMS if i.changed]
    if pending and not bd.confirm(u"{0} not applied yet. Close anyway?".format(
            bd.plural(len(pending), u"change")), TOOL, default_yes=False):
        args.Cancel = True


for tgl in FILTER_TGL.values():
    tgl.Click += RoutedEventHandler(on_filter)
bd_ui.watch_search(ui["txtSearch"], ui["tbPlaceholder"], on_search)
ui["btnAllOn"].Click += RoutedEventHandler(lambda s, e: set_shown(True))
ui["btnAllOff"].Click += RoutedEventHandler(lambda s, e: set_shown(False))
ui["btnApply"].Click += RoutedEventHandler(on_apply)
ui["btnClose"].Click += RoutedEventHandler(on_close)
ui["btnRefresh"].Click += RoutedEventHandler(on_refresh)
window.Closing += on_closing

window.Title = u"{0}  -  {1}".format(TOOL, doc.Title)    # it works on this project, whichever is active
render()
bd.show_modal(window, __revit__)
