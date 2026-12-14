# -*- coding: utf-8 -*-
__doc__ = """Replaces Multi-Category tags with each element's own category tag: door tags on doors, wall tags on walls, window tags on windows and so on.

The new tags keep the same position, leader (on or off, attached or free end, elbow) and orientation. A Multi-Category tag that points at elements of several categories is split into one tag per category. For a category with no tag loaded you can keep its Multi-Category tags, delete them, or browse for a tag family; a family of the wrong category is refused.

How-to:
-> Pick where to look: the whole project or the active view
-> Next to each category, pick the tag type to use instead
   (or keep the Multi-Category tags, delete them, or browse for a tag family)
-> Uncheck a category to leave its tags as they are
-> Click Review..., then Replace tags

Author: Mohamed Bedair"""

import os
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

import System
from System.Collections.Generic import List
from System.Windows import (CornerRadius, GridLength, GridUnitType, RoutedEventHandler,
                            Thickness, VerticalAlignment, Visibility)
from System.Windows.Input import Cursors
from System.Windows.Controls import (Border, CheckBox, ColumnDefinition, ComboBox, ComboBoxItem,
                                     Grid, SelectionChangedEventHandler, StackPanel)

from Autodesk.Revit.DB import (BuiltInCategory, Category, ElementId, Family, FamilySymbol,
                               FilteredElementCollector, IndependentTag, LeaderEndCondition,
                               Reference, RevitLinkInstance, SubTransaction, TagOrientation, XYZ)
import bd_core as bd
import bd_ui
from bd_combo_search import enable_combo_search

uiapp = __revit__
app = uiapp.Application
uidoc = uiapp.ActiveUIDocument
doc = uidoc.Document

TOOL_NAME = "Swap Multi-Category Tags"
KEEP, DELETE, BROWSE = "keep", "delete", "browse"
SPLIT_GAP_MM = 7.0      # paper distance between the tags a split tag turns into

# Model categories whose tag category isn't simply "<name>Tags" / "<singular>Tags"
TAG_CATEGORY_OVERRIDES = {
    "OST_DuctCurves": "OST_DuctTags",
    "OST_PipeCurves": "OST_PipeTags",
    "OST_FlexDuctCurves": "OST_FlexDuctTags",
    "OST_FlexPipeCurves": "OST_FlexPipeTags",
    "OST_Sprinklers": "OST_SprinklerTags",
    "OST_Stairs": "OST_StairsTags",
    "OST_StairsRailing": "OST_StairsRailingTags",
    "OST_CurtainWallPanels": "OST_CurtainWallPanelTags",
    "OST_CurtainWallMullions": "OST_CurtainWallMullionTags",
    "OST_FurnitureSystems": "OST_FurnitureSystemTags",
    "OST_SpecialityEquipment": "OST_SpecialityEquipmentTags",
}

C_TEXT, C_SUB, C_MUTED = "#F4F4F4", "#A8A8A8", "#8D8D8D"
C_OK, C_WARN, C_BAD = "#42BE65", "#FDDC69", "#FFB3B8"


# =============================================================================
#  categories and tag types
# =============================================================================

def bic_name(category):
    """'OST_Doors' for the Doors category, or None for a non built-in category."""
    try:
        return str(category.BuiltInCategory)
    except Exception:
        pass
    try:
        return str(System.Enum.ToObject(BuiltInCategory, bd.eid_int(category.Id)))
    except Exception:
        return None


def tag_category_for(category):
    """The BuiltInCategory of the tags that belong to a model category, or None."""
    name = bic_name(category)
    if not name or not name.startswith("OST_"):
        return None
    cands = []
    if name in TAG_CATEGORY_OVERRIDES:
        cands.append(TAG_CATEGORY_OVERRIDES[name])
    cands.append(name + "Tags")
    if name.endswith("ies"):
        cands.append(name[:-3] + "yTags")
    if name.endswith("s"):
        cands.append(name[:-1] + "Tags")
    for c in cands:
        try:
            return System.Enum.Parse(BuiltInCategory, c)
        except Exception:
            pass
    return None


def category_name(bic, fallback):
    try:
        return Category.GetCategory(doc, bic).Name
    except Exception:
        return fallback


def tag_types(tag_bic):
    """[(type id int, 'Family : Type')] of the loaded tags of one tag category."""
    out = []
    for sym in FilteredElementCollector(doc).OfClass(FamilySymbol).OfCategory(tag_bic):
        try:
            label = u"{0} : {1}".format(sym.FamilyName, bd.element_name(sym))
        except Exception:
            label = bd.element_name(sym)
        out.append((bd.eid_int(sym.Id), label))
    out.sort(key=lambda t: t[1].lower())
    return out


def referenced_element(ref):
    """The element a tag reference points at, in this model or in a Revit link."""
    try:
        if ref.LinkedElementId is not None and ref.LinkedElementId != ElementId.InvalidElementId:
            link = doc.GetElement(ref.ElementId)
            if isinstance(link, RevitLinkInstance):
                ldoc = link.GetLinkDocument()
                return ldoc.GetElement(ref.LinkedElementId) if ldoc is not None else None
            return None
        return doc.GetElement(ref.ElementId)
    except Exception:
        return None


# =============================================================================
#  data
# =============================================================================

class TagInfo(object):
    """One Multi-Category tag and what it points at, grouped by category."""

    def __init__(self, tag):
        self.tag = tag
        self.id = bd.eid_int(tag.Id)
        self.view_id = bd.eid_int(tag.OwnerViewId)
        self.in_group = tag.GroupId is not None and tag.GroupId != ElementId.InvalidElementId
        self.groups = []            # [(category id int, [Reference])] in tagged order
        by_cat = {}
        try:
            refs = list(tag.GetTaggedReferences())
        except Exception:
            refs = []
        for r in refs:
            el = referenced_element(r)
            if el is None or el.Category is None:
                continue
            cid = bd.eid_int(el.Category.Id)
            if cid not in by_cat:
                by_cat[cid] = []
                self.groups.append((cid, by_cat[cid]))
                CATEGORY_OF[cid] = el.Category
            by_cat[cid].append(r)

    @property
    def cats(self):
        return [cid for cid, _ in self.groups]


class CatInfo(object):
    def __init__(self, category):
        self.id = bd.eid_int(category.Id)
        self.name = category.Name
        self.tag_bic = tag_category_for(category)
        self.tag_name = category_name(self.tag_bic, u"{0} tags".format(self.name)) if self.tag_bic else None
        self.types = tag_types(self.tag_bic) if self.tag_bic is not None else []
        self.pick = self.types[0][0] if self.types else KEEP
        self.on = True
        self.msg = None             # (kind, text) under the dropdown

    def action(self):
        """A tag type id (int), KEEP or DELETE."""
        if not self.on:
            return KEEP
        return self.pick

    def label_of(self, pick):
        for tid, label in self.types:
            if tid == pick:
                return label
        return {KEEP: u"Keep the Multi-Category tag", DELETE: u"Delete the tags"}.get(pick, u"?")


CATEGORY_OF = {}


def collect():
    tags = []
    for t in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_MultiCategoryTags) \
            .WhereElementIsNotElementType():
        if not isinstance(t, IndependentTag):
            continue
        info = TagInfo(t)
        if info.groups:
            tags.append(info)
    return tags


# =============================================================================
#  swapping
# =============================================================================

def copy_look(old, new, refs, head, primary):
    """Give the new tag the old tag's orientation, head position and leader."""
    try:
        new.TagOrientation = old.TagOrientation
        if old.TagOrientation == TagOrientation.AnyModelDirection:
            new.RotationAngle = old.RotationAngle
    except Exception:
        pass
    new.TagHeadPosition = head
    try:
        new.HasLeader = old.HasLeader
    except Exception:
        pass
    if old.HasLeader:
        try:
            new.LeaderEndCondition = old.LeaderEndCondition
        except Exception:
            pass
        free = old.LeaderEndCondition == LeaderEndCondition.Free
        for r in refs:
            if free:
                try:
                    new.SetLeaderEnd(r, old.GetLeaderEnd(r))
                except Exception:
                    pass
            if primary:
                try:
                    if old.HasLeaderElbow(r):
                        new.SetLeaderElbow(r, old.GetLeaderElbow(r))
                except Exception:
                    pass
        try:
            new.MergeElbows = old.MergeElbows
        except Exception:
            pass
    new.TagHeadPosition = head
    try:
        new.Pinned = old.Pinned
    except Exception:
        pass


def swap_one(info, cats, res):
    """Replace one Multi-Category tag following the picks of its categories."""
    old = info.tag
    swap, keep_refs, drop_refs = [], [], []
    for cid, refs in info.groups:
        act = cats[cid].action()
        if act == KEEP:
            keep_refs.extend(refs)
        elif act == DELETE:
            drop_refs.extend(refs)
        else:
            swap.append((cid, refs, act))
    if not swap and not drop_refs:
        return None
    view = doc.GetElement(old.OwnerViewId)
    head = old.TagHeadPosition
    try:
        step = view.UpDirection.Multiply(-SPLIT_GAP_MM / 304.8 * max(1, view.Scale))
    except Exception:
        step = XYZ(0, -SPLIT_GAP_MM / 304.8 * 100, 0)
    made = []
    for i, (cid, refs, type_id) in enumerate(swap):
        slot = i + (1 if keep_refs else 0)
        pos = head.Add(step.Multiply(slot)) if slot else head
        sym = doc.GetElement(bd.to_eid(type_id))
        if sym is not None and not sym.IsActive:
            sym.Activate()
        new = IndependentTag.Create(doc, bd.to_eid(type_id), old.OwnerViewId, refs[0],
                                    old.HasLeader, old.TagOrientation, pos)
        if len(refs) > 1:
            new.AddReferences(List[Reference](refs[1:]))
        copy_look(old, new, refs, pos, slot == 0)
        made.append((cid, len(refs)))
    if keep_refs:
        old.RemoveReferences(List[Reference](drop_refs + [r for _c, refs, _t in swap for r in refs]))
    else:
        doc.Delete(old.Id)
    return made, bool(keep_refs)


def run_swap(tags, cats):
    res = {"swapped": 0, "deleted": 0, "split": 0, "trimmed": 0, "created": {}, "failed": [], "groups": []}
    log = bd.FailureLog()

    def action():
        for info in tags:
            acts = [cats[c].action() for c in info.cats]
            if all(a == KEEP for a in acts):
                continue
            if info.in_group:
                res["groups"].append(info)
                continue
            st = SubTransaction(doc)
            st.Start()
            try:
                out = swap_one(info, cats, res)
                st.Commit()
            except Exception as ex:
                if st.HasStarted() and not st.HasEnded():
                    st.RollBack()
                res["failed"].append((info, u"{0}".format(ex)))
                continue
            if out is None:
                continue
            made, kept = out
            if made:
                res["swapped"] += 1
                if len(made) + (1 if kept else 0) > 1:
                    res["split"] += 1
                for cid, _n in made:
                    res["created"][cid] = res["created"].get(cid, 0) + 1
            elif not kept:
                res["deleted"] += 1
            if kept and (made or any(a == DELETE for a in acts)):
                res["trimmed"] += 1

    bd.run_transaction(doc, TOOL_NAME, action, failure_log=log)
    res["log"] = log
    return res


def view_name(view_id):
    v = doc.GetElement(bd.to_eid(view_id))
    return bd.element_name(v, u"a view") if v is not None else u"a view"


# =============================================================================
#  window
# =============================================================================

tags_all = collect()
if not tags_all:
    bd.alert(u"There are no Multi-Category tags in this project.", TOOL_NAME, exit=True)

active_view_id = bd.eid_int(uidoc.ActiveView.Id)
cats = {}
for _t in tags_all:
    for _c in _t.cats:
        if _c not in cats:
            cats[_c] = CatInfo(CATEGORY_OF[_c])

window = bd.load_window(__file__)
ui = {}
for _n in ["tglProject", "tglView", "txtSearch", "tbPlaceholder", "chkAll", "spRows", "tbEmpty",
           "bdMsg", "tbMsg", "btnReview", "btnClose", "tbSummary", "bdOverlay", "tbOvTitle", "tbOvSub",
           "spOverlay", "tbOvFoot", "btnOvGo", "btnOvClose", "btnOvBack"]:
    ui[_n] = window.FindName(_n)

state = {"scope": "project", "q": u"", "busy": False}


def scoped_tags():
    if state["scope"] == "view":
        return [t for t in tags_all if t.view_id == active_view_id]
    return tags_all


def counts():
    """{category id: (tags, tags that also point at other categories, views)}."""
    out = {}
    for t in scoped_tags():
        for c in t.cats:
            n, mixed, views = out.get(c, (0, 0, set()))
            views.add(t.view_id)
            out[c] = (n + 1, mixed + (1 if len(t.cats) > 1 else 0), views)
    return out


def shown_cats():
    cnt = counts()
    q = state["q"].strip().lower()
    out = [cats[c] for c in cnt if not q or q in cats[c].name.lower()]
    out.sort(key=lambda c: c.name.lower())
    return out, cnt


def message_box(kind, text):
    colors = {"bad": ("#3A1416", C_BAD), "ok": ("#0E2A18", "#A7F0BA"), "warn": ("#3A2E06", C_WARN)}
    back, fore = colors[kind]
    b = Border()
    b.Background = bd.brush(back)
    b.CornerRadius = CornerRadius(5)
    b.Padding = Thickness(8, 5, 8, 5)
    b.Margin = Thickness(0, 4, 0, 0)
    b.Child = bd_ui.text(text, 11, fore, wrap=True)
    return b


def make_combo(cat):
    cmb = ComboBox()
    cmb.Height = 28
    items = []
    for tid, label in cat.types:
        it = ComboBoxItem()
        it.Content = label
        it.Tag = str(tid)
        items.append(it)
    if cat.types:
        sep = ComboBoxItem()
        sep.Content = u"─" * 18
        sep.IsEnabled = False
        sep.Tag = u""
        items.append(sep)
    for key, label in ((KEEP, u"Keep the Multi-Category tag"), (DELETE, u"Delete the tags"),
                       (BROWSE, u"Browse for a tag family…")):
        if key == BROWSE and cat.tag_bic is None:
            continue
        it = ComboBoxItem()
        it.Content = label
        it.Tag = key
        items.append(it)
    for it in items:
        cmb.Items.Add(it)
    want = str(cat.pick)
    for i, it in enumerate(items):
        if it.Tag == want:
            cmb.SelectedIndex = i
            break
    cmb.IsEnabled = cat.on

    def on_pick(s, e, cat=cat, cmb=cmb):
        if state["busy"]:
            return
        it = cmb.SelectedItem
        if it is None or not it.Tag:
            return
        if it.Tag == BROWSE:
            state["busy"] = True
            try:
                for i in range(cmb.Items.Count):
                    if cmb.Items[i].Tag == str(cat.pick):
                        cmb.SelectedIndex = i
                        break
            finally:
                state["busy"] = False
            browse_for(cat)
            return
        cat.pick = it.Tag if it.Tag in (KEEP, DELETE) else int(it.Tag)
        cat.msg = None
        render()

    cmb.SelectionChanged += SelectionChangedEventHandler(on_pick)
    return cmb


def make_row(cat, cnt):
    n, mixed, views = cnt[cat.id]
    row = Border()
    row.Style = window.FindResource("Row")
    g = Grid()
    for w in (30, "1*", 150, "2*"):
        cd = ColumnDefinition()
        if isinstance(w, str):
            cd.Width = GridLength(float(w[:-1]), GridUnitType.Star)
        else:
            cd.Width = GridLength(w)
        g.ColumnDefinitions.Add(cd)

    cb = CheckBox()
    cb.IsChecked = cat.on
    cb.VerticalAlignment = VerticalAlignment.Center
    cb.ToolTip = u"Uncheck to leave this category's tags as they are"

    def on_check(s, e, cat=cat, cb=cb):
        cat.on = bool(cb.IsChecked)
        render()

    cb.Click += RoutedEventHandler(on_check)
    g.Children.Add(cb)

    name = StackPanel()
    name.VerticalAlignment = VerticalAlignment.Center
    name.Margin = Thickness(0, 0, 10, 0)
    name.Children.Add(bd_ui.text(cat.name, 13))
    if cat.tag_bic is None:
        name.Children.Add(bd_ui.text(u"Revit has no tag category for {0}".format(cat.name), 11, C_WARN))
    elif cat.types:
        name.Children.Add(bd_ui.text(bd.plural(len(cat.types), u"tag type") + u" loaded", 11, C_SUB))
    else:
        name.Children.Add(bd_ui.text(u"No {0} loaded".format(cat.tag_name.lower()), 11, C_WARN))
    Grid.SetColumn(name, 1)
    g.Children.Add(name)

    info = StackPanel()
    info.VerticalAlignment = VerticalAlignment.Center
    info.Children.Add(bd_ui.chip(bd.plural(n, u"tag"), "#2E2E2E", C_SUB, margin=(0, 0, 0, 2)))
    if state["scope"] == "project":
        info.Children.Add(bd_ui.text(u"in " + bd.plural(len(views), u"view"), 11, C_MUTED))
    if mixed:
        sub = bd_ui.text(u"{0} also tag{1} other categories".format(mixed, u"s" if mixed == 1 else u""), 11, C_MUTED)
        sub.ToolTip = u"These tags point at elements of several categories: each one is split into one tag per category."
        info.Children.Add(sub)
    Grid.SetColumn(info, 2)
    g.Children.Add(info)

    pick = StackPanel()
    pick.VerticalAlignment = VerticalAlignment.Center
    pick.Children.Add(make_combo(cat))
    if cat.on and cat.pick == DELETE:
        pick.Children.Add(message_box("bad", u"These tags will be removed and not replaced."))
    if cat.msg:
        pick.Children.Add(message_box(cat.msg[0], cat.msg[1]))
    Grid.SetColumn(pick, 3)
    g.Children.Add(pick)
    row.Child = g
    return row


def render():
    sp = ui["spRows"]
    sp.Children.Clear()
    shown, cnt = shown_cats()
    for c in shown:
        sp.Children.Add(make_row(c, cnt))
    if shown:
        ui["tbEmpty"].Visibility = Visibility.Collapsed
    else:
        ui["tbEmpty"].Text = (u"Nothing matches." if state["q"].strip()
                              else u"There are no Multi-Category tags in the active view.")
        ui["tbEmpty"].Visibility = Visibility.Visible
    ui["chkAll"].IsChecked = bool(shown) and all(c.on for c in shown)
    ui["tglProject"].IsChecked = state["scope"] == "project"
    ui["tglView"].IsChecked = state["scope"] == "view"
    refresh_summary()


def outcome():
    """Tags in scope by what happens to them: swap / delete / split / keep."""
    swap = delete = split = keep = 0
    for t in scoped_tags():
        acts = [cats[c].action() for c in t.cats]
        n_swap = len([a for a in acts if a not in (KEEP, DELETE)])
        n_keep = len([a for a in acts if a == KEEP])
        if n_keep == len(acts):
            keep += 1
        elif n_swap == 0 and n_keep == 0:
            delete += 1
        else:
            swap += 1
            if n_swap + (1 if n_keep else 0) > 1:
                split += 1
    return swap, delete, split, keep


def refresh_summary():
    swap, delete, split, keep = outcome()
    ui["tbSummary"].Text = u"{0} to swap{1} · {2} to delete · {3} left as they are".format(
        swap, u" ({0} split)".format(split) if split else u"", delete, keep)
    ui["btnReview"].IsEnabled = bool(swap or delete)


# --- browsing for a tag family -------------------------------------------------

def browse_for(cat):
    from Microsoft.Win32 import OpenFileDialog
    dlg = OpenFileDialog()
    dlg.Title = u"Pick a {0} family".format(cat.tag_name)
    dlg.Filter = u"Revit families (*.rfa)|*.rfa"
    if not dlg.ShowDialog(window):
        return
    path = dlg.FileName
    fname = os.path.basename(path)
    fam_name = os.path.splitext(fname)[0]

    # read the family's category before loading anything
    fcat_id, fcat_name = None, u"?"
    try:
        fdoc = app.OpenDocumentFile(path)
    except Exception as ex:
        cat.msg = ("bad", u"Couldn't open {0}: {1}".format(fname, ex))
        render()
        return
    try:
        if not fdoc.IsFamilyDocument:
            raise Exception(u"it isn't a family")
        fcat = fdoc.OwnerFamily.FamilyCategory
        if fcat is not None:
            fcat_id, fcat_name = bd.eid_int(fcat.Id), fcat.Name
    except Exception as ex:
        cat.msg = ("bad", u"Couldn't read {0}: {1}".format(fname, ex))
        render()
        return
    finally:
        try:
            fdoc.Close(False)
        except Exception:
            pass

    if fcat_id != int(cat.tag_bic):
        cat.msg = ("bad", u"{0} is a {1} family, not a {2} family. Pick another file.".format(
            fname, fcat_name, cat.tag_name))
        render()
        return

    before = set(t[0] for t in cat.types)

    def load():
        ref = clr.Reference[Family]()
        doc.LoadFamily(path, ref)
        return ref.Value

    try:
        fam = bd.run_transaction(doc, u"Load {0}".format(fam_name), load)
    except Exception as ex:
        cat.msg = ("bad", u"Couldn't load {0}: {1}".format(fname, ex))
        render()
        return
    cat.types = tag_types(cat.tag_bic)
    new = [t for t in cat.types if t[0] not in before]
    if fam is None and not new:
        mine = [t for t in cat.types if t[1].startswith(fam_name + u" : ")]
        if mine:
            cat.pick = mine[0][0]
            cat.msg = ("ok", u"{0} was already loaded, so its types are used.".format(fam_name))
        else:
            cat.msg = ("bad", u"Revit didn't load {0}.".format(fname))
        render()
        return
    if new:
        cat.pick = new[0][0]
    cat.msg = ("ok", u"Loaded {0} ({1}).".format(fname, bd.plural(len(new) or 1, u"type")))
    render()


# --- review and result -----------------------------------------------------------

def line(panel, text, color=C_TEXT, size=12, bold=False, margin=(12, 1, 0, 1)):
    panel.Children.Add(bd_ui.text(text, size, color, bold, wrap=True, margin=margin))


def head(panel, text, color):
    line(panel, text, color, 12, True, (0, 8, 0, 2))


def show_overlay(mode):
    ui["btnOvGo"].Visibility = Visibility.Visible if mode == "review" else Visibility.Collapsed
    ui["btnOvBack"].Visibility = Visibility.Visible if mode == "review" else Visibility.Collapsed
    ui["btnOvClose"].Visibility = Visibility.Visible if mode == "result" else Visibility.Collapsed
    ui["bdOverlay"].Visibility = Visibility.Visible


def on_review(sender, args):
    allc = [cats[c] for c in counts()]
    allc.sort(key=lambda c: c.name.lower())
    sp = ui["spOverlay"]
    sp.Children.Clear()
    ui["tbOvTitle"].Text = u"Review"
    ui["tbOvSub"].Text = u"Whole project" if state["scope"] == "project" else u"Active view only"
    ui["tbOvFoot"].Text = u"Nothing has changed yet."
    cnt = counts()
    swaps = [c for c in allc if c.action() not in (KEEP, DELETE)]
    dels = [c for c in allc if c.action() == DELETE]
    keeps = [c for c in allc if c.action() == KEEP]
    if swaps:
        head(sp, u"Swap", C_OK)
        for c in swaps:
            line(sp, u"•  {0}: {1} → {2}".format(c.name, bd.plural(cnt[c.id][0], u"tag"), c.label_of(c.pick)))
    if dels:
        head(sp, u"Delete", C_BAD)
        for c in dels:
            line(sp, u"•  {0}: {1}".format(c.name, bd.plural(cnt[c.id][0], u"tag")))
    if keeps:
        head(sp, u"Left as they are", C_MUTED)
        for c in keeps:
            line(sp, u"•  {0}: {1}".format(c.name, bd.plural(cnt[c.id][0], u"tag")), C_SUB)
    swap, delete, split, keep = outcome()
    if split:
        line(sp, u"{0} point at several categories: each is split into one tag per category, "
                 u"placed one under the other.".format(bd.plural(split, u"tag")), C_SUB, 11, margin=(0, 8, 0, 0))
    grouped = len([t for t in scoped_tags() if t.in_group])
    if grouped:
        line(sp, u"{0} inside groups can't be swapped and will be listed in the result.".format(
            bd.plural(grouped, u"tag")), C_WARN, 11, margin=(0, 4, 0, 0))
    line(sp, u"Each new tag goes on the same elements, in the same view, with the same head position, "
             u"leader and orientation.", C_SUB, 11, margin=(0, 8, 0, 0))
    show_overlay("review")


def on_go(sender, args):
    window.Cursor = Cursors.Wait
    try:
        res = run_swap(scoped_tags(), cats)
    except Exception as ex:
        window.Cursor = None
        bd.alert(u"Nothing was changed.", TOOL_NAME, heading=u"Swapping the tags failed", details=u"{0}".format(ex))
        return
    window.Cursor = None
    sp = ui["spOverlay"]
    sp.Children.Clear()
    ui["tbOvTitle"].Text = u"Tags swapped"
    ui["tbOvSub"].Text = u"Whole project" if state["scope"] == "project" else u"Active view only"
    ui["tbOvFoot"].Text = u"One Undo step: {0}.".format(TOOL_NAME)
    line(sp, u"✔  {0} swapped · {1} deleted{2}".format(
        bd.plural(res["swapped"], u"tag"), res["deleted"],
        u" · {0} split".format(res["split"]) if res["split"] else u""), C_OK, 13, True, (0, 2, 0, 4))
    if res["created"]:
        head(sp, u"New tags", C_TEXT)
        for cid in sorted(res["created"], key=lambda c: cats[c].name.lower()):
            c = cats[cid]
            line(sp, u"•  {0}: {1} ({2})".format(c.name, bd.plural(res["created"][cid], u"tag"), c.label_of(c.pick)), C_SUB)
    if res["trimmed"]:
        line(sp, u"{0} kept as Multi-Category tags for the categories set to keep.".format(
            bd.plural(res["trimmed"], u"tag")), C_SUB, 11, margin=(0, 6, 0, 0))
    if res["groups"]:
        head(sp, u"✖  Inside groups, not swapped ({0})".format(len(res["groups"])), C_BAD)
        for t in res["groups"][:30]:
            line(sp, u"•  Tag {0} in {1}".format(t.id, view_name(t.view_id)), C_BAD)
        line(sp, u"Edit the group, then run the tool again.", C_SUB, 11)
    if res["failed"]:
        head(sp, u"✖  Not swapped ({0})".format(len(res["failed"])), C_BAD)
        for t, why in res["failed"][:30]:
            line(sp, u"•  Tag {0} in {1}: {2}".format(t.id, view_name(t.view_id), why), C_BAD)
    warn = res["log"].summary_lines()
    if warn:
        head(sp, u"Revit messages answered", C_SUB)
        for w in warn:
            line(sp, u"•  " + w, C_MUTED, 11)
    show_overlay("result")


def on_result_close(sender, args):
    global tags_all
    ui["bdOverlay"].Visibility = Visibility.Collapsed
    CATEGORY_OF.clear()
    tags_all = collect()
    for t in tags_all:
        for c in t.cats:
            if c not in cats:
                cats[c] = CatInfo(CATEGORY_OF[c])
    render()


def on_back(sender, args):
    ui["bdOverlay"].Visibility = Visibility.Collapsed


def set_scope(scope):
    state["scope"] = scope
    render()


def on_check_all(sender, args):
    value = bool(ui["chkAll"].IsChecked)
    for c in shown_cats()[0]:
        c.on = value
    render()


def on_search(value):
    state["q"] = value
    render()


ui["tglProject"].Click += RoutedEventHandler(lambda s, e: set_scope("project"))
ui["tglView"].Click += RoutedEventHandler(lambda s, e: set_scope("view"))
ui["chkAll"].Click += RoutedEventHandler(on_check_all)
ui["btnReview"].Click += RoutedEventHandler(on_review)
ui["btnClose"].Click += RoutedEventHandler(lambda s, e: window.Close())
ui["btnOvGo"].Click += RoutedEventHandler(on_go)
ui["btnOvBack"].Click += RoutedEventHandler(on_back)
ui["btnOvClose"].Click += RoutedEventHandler(on_result_close)
bd_ui.watch_search(ui["txtSearch"], ui["tbPlaceholder"], on_search)

render()
enable_combo_search(window)
bd.show_modal(window, uiapp)
