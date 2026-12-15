# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Joins the geometry of touching elements for the category pairs you check in a matrix:
walls, floors, roofs, ceilings, columns, structural columns, framing and foundations,
toposolids and generic models.
The stronger category cuts the other: structural columns, then framing, foundations,
floors, walls, roofs, ceilings, columns, generic models and toposolids.
Unjoin mode does the opposite: it unjoins the checked pairs.
In-place families, curtain walls, stacked walls and linked models are left out.
__________________________________________________
How-to:

-> Click on the button
-> Pick Join or Unjoin
-> Pick where to look: the whole model, the active view or the current selection
-> Check category pairs in the matrix
   (click a category name to check or uncheck all its pairs)
-> Click Review..., then Preview to see what would happen, or Join / Unjoin geometry
-> Everything is one Undo step
__________________________________________________
Author: Mohamed Bedair"""

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from System import EventHandler
from System.Windows import (CornerRadius, HorizontalAlignment, RoutedEventHandler, TextAlignment,
                            TextTrimming, Thickness, VerticalAlignment, Visibility)
from System.Windows.Controls import Border, Button, Dock, DockPanel, Orientation, StackPanel
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Input import Cursors, MouseButtonEventHandler, MouseEventHandler
from System.Windows.Media import RotateTransform

from Autodesk.Revit.DB import (BoundingBoxIntersectsFilter, BuiltInCategory, BuiltInFailures,
                               ElementId, ElementMulticategoryFilter, FailureProcessingResult,
                               FailureSeverity, FamilyInstance, FilteredElementCollector,
                               IFailuresPreprocessor, JoinGeometryUtils, Outline, Transaction,
                               TransactionGroup, TransactionStatus, Wall, WallKind)
from pyrevit import script

import bd_core as bd
import bd_ui

TOOL = u"Auto Join Geometry"

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
if doc.IsFamilyDocument:
    bd.alert(u"Auto Join Geometry works in project models, not in the Family Editor.", TOOL, exit=True)

TOL = 1.0 / 304.8           # 1 mm: boxes this close count as touching
NAME_W = 150                # matrix: width of the category names
COUNT_W = 52                # matrix: width of the element counts
CELL_W = 26                 # matrix: one cell with its margin
HEAD_H = 150                # matrix: height of the turned column names

C_TEXT = "#F4F4F4"
C_SUB = "#A8A8A8"
C_MUTED = "#8D8D8D"
C_FAINT = "#6F6F6F"
C_OK = "#42BE65"
C_BAD = "#FA4D56"
C_WARN = "#FDDC69"

# Matrix order: grouped like Clash Detective. (key = BuiltInCategory name, label, group)
CATS = [
    ("OST_Walls",                u"Walls",                  u"ARCHITECTURE"),
    ("OST_Floors",               u"Floors",                 u"ARCHITECTURE"),
    ("OST_Roofs",                u"Roofs",                  u"ARCHITECTURE"),
    ("OST_Ceilings",             u"Ceilings",               u"ARCHITECTURE"),
    ("OST_Columns",              u"Columns",                u"ARCHITECTURE"),
    ("OST_GenericModel",         u"Generic Models",         u"ARCHITECTURE"),
    ("OST_StructuralColumns",    u"Structural Columns",     u"STRUCTURE"),
    ("OST_StructuralFraming",    u"Structural Framing",     u"STRUCTURE"),
    ("OST_StructuralFoundation", u"Structural Foundations", u"STRUCTURE"),
    ("OST_Toposolid",            u"Toposolids",             u"SITE"),
]
N = len(CATS)
KEYS = [c[0] for c in CATS]

# Who cuts whom: earlier in this list cuts later.
CUT_ORDER = ["OST_StructuralColumns", "OST_StructuralFraming", "OST_StructuralFoundation",
             "OST_Floors", "OST_Walls", "OST_Roofs", "OST_Ceilings", "OST_Columns",
             "OST_GenericModel", "OST_Toposolid"]
RANK = dict((KEYS.index(k), n) for n, k in enumerate(CUT_ORDER))

# Pairs Revit can't join. Every pair of this list was tested and joins, so it is empty.
NOT_JOINABLE = set()

SCOPES = ("model", "view", "selection")
SCOPE_TEXT = {"model": u"Whole model", "view": u"Active view", "selection": u"Selection"}


def bic(i):
    """BuiltInCategory of category i, or None when this Revit has no such category."""
    return getattr(BuiltInCategory, CATS[i][0], None)


def label(i):
    return CATS[i][1]


def pair_key(r, c):
    return u"{0}|{1}".format(KEYS[r], KEYS[c])


def cutter_first(r, c):
    """(cutter, cut) indexes of a pair: the stronger category first."""
    return (r, c) if RANK[r] <= RANK[c] else (c, r)


# ---------------------------------------------------------------- reading the model
def is_joinable(el):
    """In-place families, curtain walls and stacked walls are left out."""
    if el is None or el.Category is None:
        return False
    if isinstance(el, FamilyInstance):
        try:
            if el.Symbol.Family.IsInPlace:
                return False
        except Exception:
            return False
    if isinstance(el, Wall):
        try:
            if el.WallType.Kind in (WallKind.Curtain, WallKind.Stacked):
                return False
        except Exception:
            return False
    return el.get_BoundingBox(None) is not None


def view_can_hold_model(view):
    try:
        FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType().GetElementCount()
        return not view.IsTemplate
    except Exception:
        return False


def collect(scope, selection_ids):
    """{category index: [elements]} for every category of the matrix."""
    found = dict((i, []) for i in range(N))
    by_cat = {}
    bics = List[BuiltInCategory]()
    for i in range(N):
        b = bic(i)
        if b is not None:
            by_cat[bd.eid_int(ElementId(b))] = i
            bics.Add(b)
    if scope == "selection":
        elems = [doc.GetElement(eid) for eid in selection_ids]
    else:
        col = (FilteredElementCollector(doc, doc.ActiveView.Id) if scope == "view"
               else FilteredElementCollector(doc))
        elems = col.WherePasses(ElementMulticategoryFilter(bics)).WhereElementIsNotElementType().ToElements()
    for el in elems:
        if el is None or el.Category is None:
            continue
        i = by_cat.get(bd.eid_int(el.Category.Id))
        if i is not None and is_joinable(el):
            found[i].append(el)
    return found


def touching(el, ids):
    """Elements of ids whose box touches the box of el."""
    box = el.get_BoundingBox(None)
    near = BoundingBoxIntersectsFilter(Outline(box.Min, box.Max), TOL)
    return FilteredElementCollector(doc, ids).WherePasses(near).ToElements()


# ---------------------------------------------------------------- Revit messages
DISJOINT = set()
for _name in ("JoiningDisjoint", "JoiningDisjointWarn"):
    _f = getattr(BuiltInFailures.JoinElementsFailures, _name, None)
    if _f is not None:
        DISJOINT.add(_f.Guid)


class JoinFailures(IFailuresPreprocessor):
    """Answers Revit's messages like bd_core.SilentFailures, and keeps the
    'joined but do not intersect' pairs aside so they can be unjoined."""

    def __init__(self, log, disjoint):
        self.log = log
        self.disjoint = disjoint

    def PreprocessFailures(self, accessor):
        resolved = False
        for fm in accessor.GetFailureMessages():
            severity = fm.GetSeverity()
            if severity == FailureSeverity.Warning and fm.GetFailureDefinitionId().Guid in DISJOINT:
                self.disjoint.append(set(bd.eid_int(i) for i in fm.GetFailingElementIds()))
                accessor.DeleteWarning(fm)
                continue
            try:
                text = fm.GetDescriptionText()
            except Exception:
                text = u"Revit message"
            if severity == FailureSeverity.Warning:
                accessor.DeleteWarning(fm)
                action = u"OK"
            elif severity == FailureSeverity.Error and fm.HasResolutions():
                try:
                    action = fm.GetDefaultResolutionCaption()
                except Exception:
                    action = u"resolved"
                accessor.ResolveFailure(fm)
                resolved = True
            else:
                self.log.fatal.append(text)
                continue
            key = (text, action)
            self.log.handled[key] = self.log.handled.get(key, 0) + 1
        if self.log.fatal:
            return FailureProcessingResult.ProceedWithRollBack
        if resolved:
            return FailureProcessingResult.ProceedWithCommit
        return FailureProcessingResult.Continue


def start(name, log, disjoint):
    t = Transaction(doc, name)
    t.Start()
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(JoinFailures(log, disjoint))
    opts.SetClearAfterRollback(True)
    t.SetFailureHandlingOptions(opts)
    return t


# ---------------------------------------------------------------- the join
def run_join(found, pairs, cut_order, skip_joined, preview):
    """pairs = [(row, col)]. Joins inside one TransactionGroup (one Undo step);
    preview rolls the group back. Returns a result dict."""
    res = {"joined": 0, "already": 0, "switched": 0, "failed": 0, "removed": 0,
           "per_pair": {}, "log": bd.FailureLog(), "preview": preview, "mode": "join"}
    made = []                           # (id a, id b, pair) joined in this run
    seen = set()
    disjoint = []

    tg = TransactionGroup(doc, TOOL)
    tg.Start()
    t = None
    try:
        # 1. join
        t = start(u"Auto Join - join", res["log"], disjoint)
        for (r, c) in pairs:
            stats = {"joined": 0, "already": 0, "switched": 0, "failed": 0}
            res["per_pair"][(r, c)] = stats
            if not found[r] or not found[c]:
                continue
            ids_c = List[ElementId]([e.Id for e in found[c]])
            same = (r == c)
            for a in found[r]:
                for b in touching(a, ids_c):
                    ia, ib = bd.eid_int(a.Id), bd.eid_int(b.Id)
                    if ia == ib:
                        continue
                    key = (min(ia, ib), max(ia, ib))
                    if key in seen:
                        continue
                    seen.add(key)
                    cutter, cut = (a, b) if RANK[r] <= RANK[c] else (b, a)
                    try:
                        if JoinGeometryUtils.AreElementsJoined(doc, a, b):
                            stats["already"] += 1
                            if skip_joined:
                                continue
                        else:
                            JoinGeometryUtils.JoinGeometry(doc, cutter, cut)
                            stats["joined"] += 1
                            made.append((ia, ib, (r, c)))
                        if cut_order and not same and \
                                not JoinGeometryUtils.IsCuttingElementInJoin(doc, cutter, cut):
                            JoinGeometryUtils.SwitchJoinOrder(doc, cutter, cut)
                            stats["switched"] += 1
                    except Exception:
                        stats["failed"] += 1
        status = t.Commit()
        if status != TransactionStatus.Committed:
            tg.RollBack()
            raise Exception(u"Revit rolled the joins back. {0}".format(u" ".join(res["log"].fatal)))

        # 2. unjoin what Revit says doesn't really touch
        if disjoint and made:
            t = start(u"Auto Join - clean up", res["log"], [])
            for (ia, ib, pair) in made:
                if not any(ia in s and ib in s for s in disjoint):
                    continue
                try:
                    JoinGeometryUtils.UnjoinGeometry(doc, doc.GetElement(bd.to_eid(ia)),
                                                     doc.GetElement(bd.to_eid(ib)))
                    res["per_pair"][pair]["joined"] -= 1
                    res["removed"] += 1
                except Exception:
                    pass
            t.Commit()

        if preview:
            tg.RollBack()
        else:
            tg.Assimilate()
    except Exception:
        if t is not None and t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        raise

    for stats in res["per_pair"].values():
        for k in ("joined", "already", "switched", "failed"):
            res[k] += stats[k]
    return res


def run_unjoin(found, pairs, preview):
    """Unjoins every joined pair of elements of the checked category pairs, both
    in scope. One TransactionGroup (one Undo step); preview rolls it back."""
    res = {"unjoined": 0, "failed": 0, "per_pair": {}, "log": bd.FailureLog(),
           "preview": preview, "mode": "unjoin"}
    seen = set()
    tg = TransactionGroup(doc, TOOL + u" - Unjoin")
    tg.Start()
    t = None
    try:
        t = start(u"Auto Join - unjoin", res["log"], [])
        for (r, c) in pairs:
            stats = {"unjoined": 0, "failed": 0}
            res["per_pair"][(r, c)] = stats
            in_c = set(bd.eid_int(e.Id) for e in found[c])
            if not found[r] or not in_c:
                continue
            for a in found[r]:
                ia = bd.eid_int(a.Id)
                try:
                    joined = list(JoinGeometryUtils.GetJoinedElements(doc, a))
                except Exception:
                    continue
                for jid in joined:
                    ib = bd.eid_int(jid)
                    if ib == ia or ib not in in_c:
                        continue
                    key = (min(ia, ib), max(ia, ib))
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        JoinGeometryUtils.UnjoinGeometry(doc, a, doc.GetElement(jid))
                        stats["unjoined"] += 1
                    except Exception:
                        stats["failed"] += 1
        status = t.Commit()
        if status != TransactionStatus.Committed:
            tg.RollBack()
            raise Exception(u"Revit rolled the unjoin back. {0}".format(u" ".join(res["log"].fatal)))
        if preview:
            tg.RollBack()
        else:
            tg.Assimilate()
    except Exception:
        if t is not None and t.GetStatus() == TransactionStatus.Started:
            t.RollBack()
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        raise

    for stats in res["per_pair"].values():
        res["unjoined"] += stats["unjoined"]
        res["failed"] += stats["failed"]
    return res


# ---------------------------------------------------------------- window
cfg = script.get_config()
selection_ids = list(uidoc.Selection.GetElementIds())
view_ok = view_can_hold_model(doc.ActiveView)

window = bd.load_window(__file__)
ui = dict((name, window.FindName(name)) for name in (
    "tglJoin", "tglUnjoin", "tbSub", "bdOptions", "tglModel", "tglView", "tglSel", "tbScope", "btnAll", "btnNone", "gridMx",
    "tbPairsN", "spPairs", "tbNoPairs", "chkOrder", "chkSkip",
    "bdMsg", "tbMsg", "btnReview", "btnClose", "tbSummary",
    "bdOverlay", "tbOvTitle", "tbOvSub", "tbOvFoot", "spOverlay",
    "btnOvGo", "btnOvTry", "btnOvClose", "btnOvBack"))
SCOPE_TGL = {"model": ui["tglModel"], "view": ui["tglView"], "selection": ui["tglSel"]}
MODE_TGL = {"join": ui["tglJoin"], "unjoin": ui["tglUnjoin"]}
SUB_TEXT = {
    "join": u"Joins the geometry of touching elements for the category pairs you check in the matrix. "
            u"The stronger category cuts the other.",
    "unjoin": u"Unjoins the geometry of joined elements for the category pairs you check in the matrix.",
}


def _saved_scope():
    s = cfg.get_option("scope", "view")
    if s == "view" and not view_ok:
        s = "model"
    if s == "selection" and not selection_ids:
        s = "view" if view_ok else "model"
    return s if s in SCOPES else "model"


def _saved_pairs():
    # pyRevit's get_option raises when the default is None and nothing is saved
    # yet (first run on a machine), so a marker stands for "never saved".
    saved = cfg.get_option("pairs", "never saved")
    if saved == "never saved":
        saved = None
    out = set()
    for r in range(N):
        for c in range(r + 1):
            if bic(r) is None or bic(c) is None or (r, c) in NOT_JOINABLE:
                continue
            if saved is None or pair_key(r, c) in saved:
                out.add((r, c))
    return out


state = {"scope": _saved_scope(), "pairs": _saved_pairs(), "found": {}, "counts": {},
         "mode": "unjoin" if cfg.get_option("mode", "join") == "unjoin" else "join"}
cells = {}                              # (row, col) -> ToggleButton
row_names = {}                          # index -> TextBlock (row name)
col_names = {}                          # index -> TextBlock (column head)
counts_tb = {}                          # index -> TextBlock (element count)


def scope_text():
    if state["scope"] == "view":
        return u'View "{0}"'.format(doc.ActiveView.Name)
    if state["scope"] == "selection":
        return bd.plural(len(selection_ids), u"element") + u" selected"
    return u"Whole model"


def load_scope():
    window.Cursor = Cursors.Wait
    try:
        state["found"] = collect(state["scope"], selection_ids)
    finally:
        window.Cursor = None
    state["counts"] = dict((i, len(state["found"][i])) for i in range(N))


def name_brush(i, hot=False):
    if hot:
        return bd.brush(C_TEXT)
    return bd.brush(C_SUB if state["counts"].get(i) else C_FAINT)


def line_of(i):
    """Every pair of category i: its row up to the diagonal, its column below it."""
    return [(i, c) for c in range(i + 1)] + [(r, i) for r in range(i + 1, N)]


def toggle_line(i):
    keys = [k for k in line_of(i) if k in cells]
    if not keys:
        return
    on = not all(k in state["pairs"] for k in keys)
    for k in keys:
        if on:
            state["pairs"].add(k)
        else:
            state["pairs"].discard(k)
    refresh()


def hover(r, c, hot):
    for i, names in ((r, row_names), (c, col_names)):
        if i in names:
            names[i].Foreground = name_brush(i, hot)


def pair_tip(r, c):
    if r == c or state["mode"] == "unjoin" or not ui["chkOrder"].IsChecked:
        return u"{0} × {0}".format(label(r))
    cut, other = cutter_first(r, c)
    return u"{0} × {1}\n{2} cut {3}".format(label(r), label(c), label(cut), label(other))


def axis_name(i, rotate):
    tb = bd_ui.text(label(i), 12, C_SUB)
    tb.Style = window.FindResource("AxisName")
    tb.ToolTip = u"Click to check or uncheck every pair of {0}".format(label(i))

    def on_click(s, e, _i=i):
        toggle_line(_i)
        e.Handled = True
    tb.MouseLeftButtonUp += MouseButtonEventHandler(on_click)
    if rotate:
        tb.LayoutTransform = RotateTransform(-90)
        tb.TextTrimming = getattr(TextTrimming, "None")   # no "..." on the turned names
        tb.HorizontalAlignment = HorizontalAlignment.Center
        tb.VerticalAlignment = VerticalAlignment.Bottom
        tb.Margin = Thickness(0, 0, 0, 6)
    else:
        tb.TextAlignment = TextAlignment.Right
        tb.Width = NAME_W - 10
        tb.Margin = Thickness(0, 0, 10, 0)
    return tb


def make_cell(r, c):
    if bic(r) is None or bic(c) is None or (r, c) in NOT_JOINABLE:
        dead = Border()
        dead.Width = dead.Height = CELL_W - 2
        dead.Margin = Thickness(1)
        dead.CornerRadius = CornerRadius(3)
        dead.Background = bd.brush("#161616")
        dead.BorderBrush = bd.brush("#262626")
        dead.BorderThickness = Thickness(1)
        dead.ToolTip = u"{0} × {1}: {2}".format(
            label(r), label(c), u"not in this Revit version" if (bic(r) is None or bic(c) is None)
            else u"Revit can't join these")
        return dead
    cell = ToggleButton()
    cell.Style = window.FindResource("CellDia" if r == c else "Cell")
    cell.ToolTip = pair_tip(r, c)

    def on_click(s, e, _k=(r, c)):
        if s.IsChecked:
            state["pairs"].add(_k)
        else:
            state["pairs"].discard(_k)
        refresh(False)

    def on_enter(s, e, _r=r, _c=c):
        hover(_r, _c, True)

    def on_leave(s, e, _r=r, _c=c):
        hover(_r, _c, False)
    cell.Click += RoutedEventHandler(on_click)
    cell.MouseEnter += MouseEventHandler(on_enter)
    cell.MouseLeave += MouseEventHandler(on_leave)
    cells[(r, c)] = cell
    return cell


def build_matrix():
    """Half matrix like Clash Detective: rows down the left, the same categories
    across the top, a cell for each pair at or below the diagonal."""
    host = ui["gridMx"]
    root = StackPanel()
    head = StackPanel()
    head.Orientation = Orientation.Horizontal
    spacer = Border()
    spacer.Width = NAME_W + COUNT_W
    head.Children.Add(spacer)
    for c in range(N):
        tb = axis_name(c, True)
        col_names[c] = tb
        holder = Border()
        holder.Width = CELL_W
        holder.Height = HEAD_H           # room for the whole name once it's turned
        holder.VerticalAlignment = VerticalAlignment.Bottom
        holder.Child = tb
        head.Children.Add(holder)
    root.Children.Add(head)

    group = None
    for r in range(N):
        if CATS[r][2] != group:
            group = CATS[r][2]
            gh = bd_ui.text(group, 10, C_FAINT, bold=True, margin=(0, 10 if r else 4, 0, 3))
            gh.Width = NAME_W - 10
            gh.TextAlignment = TextAlignment.Right
            gh.HorizontalAlignment = HorizontalAlignment.Left
            root.Children.Add(gh)
        row = StackPanel()
        row.Orientation = Orientation.Horizontal
        name = axis_name(r, False)
        row_names[r] = name
        row.Children.Add(name)
        count = bd_ui.text(u"", 11, C_FAINT)
        count.Width = COUNT_W - 8
        count.Margin = Thickness(0, 0, 8, 0)
        count.VerticalAlignment = VerticalAlignment.Center
        row.Children.Add(count)
        counts_tb[r] = count
        for c in range(r + 1):
            row.Children.Add(make_cell(r, c))
        root.Children.Add(row)
    host.Children.Add(root)


def render_counts():
    for i in range(N):
        n = state["counts"].get(i, 0)
        counts_tb[i].Text = u"{0:,}".format(n) if bic(i) is not None else u"–"
        counts_tb[i].ToolTip = bd.plural(n, u"element") + u" in scope"
        row_names[i].Foreground = name_brush(i)
        col_names[i].Foreground = name_brush(i)
    ui["tbScope"].Text = u"" if state["scope"] == "model" else scope_text()


def pair_row(r, c):
    n_r, n_c = state["counts"].get(r, 0), state["counts"].get(c, 0)
    row = Border()
    row.Padding = Thickness(8, 4, 4, 4)
    row.CornerRadius = CornerRadius(4)
    row.Background = bd.brush("Transparent")
    row.Cursor = Cursors.Hand
    dock = DockPanel()

    x = Button()
    x.Content = u"✕"
    x.Width = x.Height = 22
    x.Padding = Thickness(0)
    x.FontSize = 11
    x.Background = bd.brush("Transparent")
    x.BorderBrush = bd.brush("Transparent")
    x.Foreground = bd.brush(C_MUTED)
    x.ToolTip = u"Uncheck this pair"
    x.VerticalAlignment = VerticalAlignment.Center

    def on_x(s, e, _k=(r, c)):
        state["pairs"].discard(_k)
        refresh()
    x.Click += RoutedEventHandler(on_x)
    DockPanel.SetDock(x, Dock.Right)
    dock.Children.Add(x)

    if not n_r or not n_c:
        tag = bd_ui.chip(u"NO ELEMENTS", "#2E2E2E", C_MUTED, size=9, bold=True, radius=3,
                         padding=(6, 1, 6, 1), margin=(6, 0, 4, 0))
        tag.VerticalAlignment = VerticalAlignment.Center
        tag.ToolTip = u"Nothing to join in this scope"
        DockPanel.SetDock(tag, Dock.Right)
        dock.Children.Add(tag)

    text = StackPanel()
    text.Children.Add(bd_ui.text(u"{0} × {1}".format(label(r), label(c)), 12,
                                 C_TEXT if (n_r and n_c) else C_MUTED))
    if r != c and state["mode"] == "join" and ui["chkOrder"].IsChecked:
        cut, other = cutter_first(r, c)
        text.Children.Add(bd_ui.text(u"{0} cut {1}".format(label(cut), label(other)), 11, C_MUTED))
    dock.Children.Add(text)
    row.Child = dock

    def on_enter(s, e, _r=r, _c=c):
        s.Background = window.FindResource("SurfaceBrush")
        hover(_r, _c, True)

    def on_leave(s, e, _r=r, _c=c):
        s.Background = bd.brush("Transparent")
        hover(_r, _c, False)

    def on_down(s, e, _k=(r, c)):
        cells[_k].BringIntoView()
    row.MouseEnter += MouseEventHandler(on_enter)
    row.MouseLeave += MouseEventHandler(on_leave)
    row.MouseLeftButtonUp += MouseButtonEventHandler(on_down)
    return row


def checked_pairs():
    return sorted(state["pairs"], key=lambda k: (k[0], k[1]))


def live_pairs():
    return [k for k in checked_pairs() if state["counts"].get(k[0]) and state["counts"].get(k[1])]


def refresh(sync_cells=True):
    if sync_cells:
        for k, cell in cells.items():
            cell.IsChecked = k in state["pairs"]
    sp = ui["spPairs"]
    sp.Children.Clear()
    pairs = checked_pairs()
    for (r, c) in pairs:
        sp.Children.Add(pair_row(r, c))
    ui["tbNoPairs"].Visibility = Visibility.Collapsed if pairs else Visibility.Visible
    live = live_pairs()
    ui["tbPairsN"].Text = (u"{0} of {1} have elements".format(len(live), len(pairs))
                           if len(live) != len(pairs) else (str(len(pairs)) if pairs else u""))
    cats = set()
    for r, c in live:
        cats.update((r, c))
    n_el = sum(state["counts"].get(i, 0) for i in cats)
    ui["tbSummary"].Text = (u"{0} · {1} to check".format(bd.plural(len(live), u"pair"), bd.plural(n_el, u"element"))
                            if live else u"No pair to {0} in this scope".format(state["mode"]))
    ui["btnReview"].IsEnabled = bool(live)


def set_scope(scope):
    state["scope"] = scope
    for s, tgl in SCOPE_TGL.items():
        tgl.IsChecked = (s == scope)
    try:
        load_scope()
    except Exception as ex:
        bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], u"Couldn't read the elements: {0}".format(ex), "error")
        state["found"], state["counts"] = dict((i, []) for i in range(N)), {}
    else:
        bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], u"")
    render_counts()
    refresh()


def set_mode(mode):
    state["mode"] = mode
    for m, tgl in MODE_TGL.items():
        tgl.IsChecked = (m == mode)
    ui["tbSub"].Text = SUB_TEXT[mode]
    ui["bdOptions"].Visibility = Visibility.Visible if mode == "join" else Visibility.Collapsed
    ui["btnOvGo"].Content = u"Join geometry" if mode == "join" else u"Unjoin geometry"
    on_option(None, None)


def on_mode(sender, args):
    for m, tgl in MODE_TGL.items():
        if tgl is sender:
            set_mode(m)
            return


def on_scope(sender, args):
    for s, tgl in SCOPE_TGL.items():
        if tgl is sender:
            set_scope(s)
            return


# ---------------------------------------------------------------- review / result overlay
def line(text, color=C_TEXT, size=12, bold=False, margin=(12, 1, 0, 1)):
    ui["spOverlay"].Children.Add(bd_ui.text(text, size, color, bold, wrap=True, margin=margin))


def head(text, color):
    line(text, color, 12, True, (0, 8, 0, 2))


def show_overlay(mode):
    vis = lambda on: Visibility.Visible if on else Visibility.Collapsed
    ui["btnOvGo"].Visibility = vis(mode in ("review", "preview"))
    ui["btnOvTry"].Visibility = vis(mode == "review")
    ui["btnOvBack"].Visibility = vis(mode in ("review", "preview"))
    ui["btnOvClose"].Visibility = vis(mode == "result")
    ui["bdOverlay"].Visibility = Visibility.Visible


def options_text():
    parts = []
    parts.append(u"stronger category cuts" if ui["chkOrder"].IsChecked else u"cut order left to Revit")
    parts.append(u"joined pairs skipped" if ui["chkSkip"].IsChecked
                 else u"cut order also fixed on joined pairs")
    return u" · ".join(parts)


def on_review(sender, args):
    save_config()
    ui["spOverlay"].Children.Clear()
    ui["tbOvTitle"].Text = u"Review"
    ui["tbOvSub"].Text = scope_text()
    ui["tbOvFoot"].Text = u"Nothing has changed yet."
    live = live_pairs()
    join = state["mode"] == "join"
    head(u"Pairs to {0} ({1})".format(state["mode"], len(live)), C_OK if join else C_WARN)
    for r, c in live:
        what = u"{0:,} {1}".format(state["counts"][r], label(r).lower())
        if r != c:
            what += u" · {0:,} {1}".format(state["counts"][c], label(c).lower())
        line(u"•  {0} × {1}: {2}".format(label(r), label(c), what))
    idle = [k for k in checked_pairs() if k not in live]
    if idle:
        head(u"Skipped: no elements in this scope ({0})".format(len(idle)), C_MUTED)
        for r, c in idle:
            line(u"•  {0} × {1}".format(label(r), label(c)), C_SUB)
    if join:
        line(u"Options: " + options_text() + u".", C_SUB, 11, margin=(0, 10, 0, 0))
        line(u"In-place families, curtain walls, stacked walls and linked models are left out. "
             u"Joins Revit reports as not really touching are undone.", C_SUB, 11, margin=(0, 4, 0, 0))
    else:
        line(u"Every join between two elements of a checked pair is removed, when both elements are in scope. "
             u"In-place families, curtain walls, stacked walls and linked models are left out.",
             C_SUB, 11, margin=(0, 10, 0, 0))
    show_overlay("review")


def run(preview):
    window.Cursor = Cursors.Wait
    try:
        if state["mode"] == "unjoin":
            res = run_unjoin(state["found"], live_pairs(), preview)
        else:
            res = run_join(state["found"], live_pairs(), bool(ui["chkOrder"].IsChecked),
                           bool(ui["chkSkip"].IsChecked), preview)
    except Exception as ex:
        window.Cursor = None
        bd.alert(u"Nothing was changed.", TOOL, details=u"{0}".format(ex),
                 heading=u"Joining failed" if state["mode"] == "join" else u"Unjoining failed")
        return
    window.Cursor = None
    show_result(res)


def show_unjoin_result(res):
    preview = res["preview"]
    ui["spOverlay"].Children.Clear()
    ui["tbOvTitle"].Text = u"Preview" if preview else u"Geometry unjoined"
    ui["tbOvSub"].Text = scope_text()
    ui["tbOvFoot"].Text = (u"Preview only: everything was undone, nothing was kept."
                           if preview else u"One Undo step: {0} - Unjoin.".format(TOOL))
    verb = u"to remove" if preview else u"removed"
    word = lambda n: u"join" if n == 1 else u"joins"
    line(u"✔  {0:,} {1} {2}".format(res["unjoined"], word(res["unjoined"]), verb), C_OK, 13, True, (0, 2, 0, 4))
    head(u"By category pair", C_TEXT)
    for (r, c) in live_pairs():
        s = res["per_pair"].get((r, c))
        if not s:
            continue
        text = u"•  {0} × {1}: {2:,} {3} {4}".format(label(r), label(c), s["unjoined"], word(s["unjoined"]), verb)
        if s["failed"]:
            text += u" · {0:,} failed".format(s["failed"])
        line(text, C_TEXT if s["unjoined"] else C_SUB)
    if res["failed"]:
        head(u"✖  {0:,} element {1} Revit couldn't unjoin".format(
            res["failed"], u"pair" if res["failed"] == 1 else u"pairs"), C_BAD)
        line(u"They were left joined.", C_SUB, 11)
    warn = res["log"].summary_lines()
    if warn:
        head(u"Revit messages answered", C_SUB)
        for w in warn[:20]:
            line(u"•  " + w, C_MUTED, 11)
    show_overlay("preview" if preview else "result")


def show_result(res):
    if res["mode"] == "unjoin":
        return show_unjoin_result(res)
    preview = res["preview"]
    ui["spOverlay"].Children.Clear()
    ui["tbOvTitle"].Text = u"Preview" if preview else u"Geometry joined"
    ui["tbOvSub"].Text = scope_text()
    ui["tbOvFoot"].Text = (u"Preview only: everything was undone, nothing was kept."
                           if preview else u"One Undo step: {0}.".format(TOOL))
    verb = u"to make" if preview else u"made"
    summary = u"✔  {0:,} {1} {2} · {3:,} already joined".format(
        res["joined"], u"join" if res["joined"] == 1 else u"joins", verb, res["already"])
    if res["switched"]:
        summary += u" · {0:,} cut order switched".format(res["switched"])
    line(summary, C_OK, 13, True, (0, 2, 0, 4))
    if res["removed"]:
        line(u"{0} undone again: Revit said those elements don't really touch.".format(
            bd.plural(res["removed"], u"join")), C_SUB, 11, margin=(0, 0, 0, 4))
    head(u"By category pair", C_TEXT)
    for (r, c) in live_pairs():
        s = res["per_pair"].get((r, c))
        if not s:
            continue
        text = u"•  {0} × {1}: {2:,} {3} {4} · {5:,} already joined".format(
            label(r), label(c), s["joined"], u"join" if s["joined"] == 1 else u"joins", verb, s["already"])
        if s["switched"]:
            text += u" · {0:,} switched".format(s["switched"])
        if s["failed"]:
            text += u" · {0:,} failed".format(s["failed"])
        line(text, C_SUB if not (s["joined"] or s["switched"]) else C_TEXT)
    if res["failed"]:
        head(u"✖  {0:,} element {1} Revit couldn't join".format(
            res["failed"], u"pair" if res["failed"] == 1 else u"pairs"), C_BAD)
        line(u"Usually elements that only touch at an edge, or that Revit won't join "
             u"(e.g. some family types). They were left as they are.", C_SUB, 11)
    warn = res["log"].summary_lines()
    if warn:
        head(u"Revit messages answered", C_SUB)
        for w in warn[:20]:
            line(u"•  " + w, C_MUTED, 11)
    show_overlay("preview" if preview else "result")


def on_go(sender, args):
    run(False)


def on_try(sender, args):
    run(True)


def on_back(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed


def on_overlay_close(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed
    set_scope(state["scope"])           # read again: elements may have changed


# ---------------------------------------------------------------- settings
def save_config():
    cfg.scope = state["scope"]
    cfg.pairs = [pair_key(r, c) for r, c in checked_pairs()]
    cfg.cut_order = bool(ui["chkOrder"].IsChecked)
    cfg.skip_joined = bool(ui["chkSkip"].IsChecked)
    cfg.mode = state["mode"]
    script.save_config()


def on_all(sender, args):
    state["pairs"] = set(cells.keys())
    refresh()


def on_none(sender, args):
    state["pairs"] = set()
    refresh()


def on_option(sender, args):
    refresh(False)
    for (r, c), cell in cells.items():
        cell.ToolTip = pair_tip(r, c)


def on_closed(sender, args):
    try:
        save_config()
    except Exception:
        pass


# ---------------------------------------------------------------- start
ui["chkOrder"].IsChecked = bool(cfg.get_option("cut_order", True))
ui["chkSkip"].IsChecked = bool(cfg.get_option("skip_joined", True))
ui["chkOrder"].ToolTip = u"Cut order: " + u" › ".join(label(KEYS.index(k)) for k in CUT_ORDER)
ui["chkSkip"].ToolTip = u"Unchecked: pairs that are already joined get the cut order fixed too"
ui["tglView"].IsEnabled = view_ok
ui["tglView"].ToolTip = (None if view_ok else u"The active view can't show model elements (sheet, schedule...)")
ui["tglSel"].IsEnabled = bool(selection_ids)
ui["tglSel"].ToolTip = (None if selection_ids else u"Select elements in Revit first, then run the tool")

build_matrix()
for tgl in SCOPE_TGL.values():
    tgl.Click += RoutedEventHandler(on_scope)
for tgl in MODE_TGL.values():
    tgl.Click += RoutedEventHandler(on_mode)
for chk in (ui["chkOrder"], ui["chkSkip"]):
    chk.Click += RoutedEventHandler(on_option)
ui["btnAll"].Click += RoutedEventHandler(on_all)
ui["btnNone"].Click += RoutedEventHandler(on_none)
ui["btnReview"].Click += RoutedEventHandler(on_review)
ui["btnClose"].Click += RoutedEventHandler(lambda s, e: window.Close())
ui["btnOvGo"].Click += RoutedEventHandler(on_go)
ui["btnOvTry"].Click += RoutedEventHandler(on_try)
ui["btnOvBack"].Click += RoutedEventHandler(on_back)
ui["btnOvClose"].Click += RoutedEventHandler(on_overlay_close)
window.Closed += EventHandler(on_closed)

set_scope(state["scope"])
set_mode(state["mode"])
bd.show_modal(window, __revit__)
