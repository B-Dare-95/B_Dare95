# -*- coding: utf-8 -*-
__author__  = "Mohamed Bedair"
__version__ = "1.0.0"
__doc__ = """__________________________________________________
Description:

Lists every shaft opening in the project in one editable table: base and top level, offsets and Shaft Function.
Edit values, delete shafts or jump to one in the model, then save everything in one go.
__________________________________________________
How-to:

-> If the project has no BD_Shaft Function parameter, you're offered to create it
-> Click on the button (Revit waits while the window is open; close it to keep working)
-> Edit levels, offsets or Shaft Function right in the table
-> Click a row to select that shaft in Revit and draw it in the Section pane
-> Turn on "Find in 3D" at the top to zoom to shafts in a 3D view; off, they're shown in a plan
-> Click an ID to select the shaft and zoom to it; click the copy icon next to it to copy the ID
-> Click x on a row to mark that shaft for deletion (its fields lock); click it again to keep the shaft
-> Click Apply Changes to save everything; the window stays open
-> The Section pane also shows the names of the rooms around the shaft on each floor
__________________________________________________
Author: Mohamed Bedair"""

# ─── IMPORTS ───────────────────────────────────────────────────────────────────
import math
import System
import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    FilteredElementCollector, ElementCategoryFilter,
    BuiltInCategory, BuiltInParameter,
    ElementId, Transaction, Level, UnitFormatUtils, SpecTypeId, XYZ, UnitUtils,
    View3D, ViewPlan, ViewType
)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import script

import System.Windows
import System.Windows.Controls as Controls
import System.Windows.Media as Media
import System.Windows.Input as WinInput
import System.Windows.Threading as Threading
import System.Windows.Shapes as Shapes
from System.Windows import (
    Thickness, CornerRadius, GridLength, GridUnitType, Visibility,
    VerticalAlignment, HorizontalAlignment, TextTrimming
)
from bd_combo_search import enable_combo_search
import bd_core as bd
import bd_shaft_param as shaft_param

# ─── REVIT HANDLES ─────────────────────────────────────────────────────────────
doc   = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument


GLYPH_COPY = u"\uE8C8"
GLYPH_DONE = u"\uE73E"

# ─── THEME ─────────────────────────────────────────────────────────────────────
BG      = "#161616"
CARD    = "#262626"
SURFACE = "#393939"
MUTED   = "#525252"
TEXT    = "#F4F4F4"
SUBTEXT = "#A8A8A8"
ACCENT  = "#F1C21B"
ROW_A   = "#262626"   # even-indexed rows
ROW_B   = "#252535"   # odd-indexed rows (zebra stripe)
HDR_BG  = "#1A1A28"   # column header row background

_brush = bd.brush   # lib/bd_core.py

SURFACE_BRUSH = _brush(SURFACE)
MUTED_BRUSH   = _brush(MUTED)
TEXT_BRUSH    = _brush(TEXT)
SUBTEXT_BRUSH = _brush(SUBTEXT)
ACCENT_BRUSH  = _brush(ACCENT)
ROW_A_BRUSH   = _brush(ROW_A)
ROW_B_BRUSH   = _brush(ROW_B)
HDR_BRUSH     = _brush(HDR_BG)
# Dropdown text: always black. The dropdown boxes and their lists stay light.
DARK_BRUSH    = Media.SolidColorBrush(Media.Color.FromRgb(20, 20, 20))
TRANS_BRUSH   = Media.Brushes.Transparent

# ─── COLUMN LAYOUT ─────────────────────────────────────────────────────────────
# 11 slots total: controls at even indices (0, 2, 4, 6, 8, 10),
# fixed-width gap spacers at odd indices (1, 3, 5, 7, 9).
COL_SPECS = [
    GridLength(92),                        # 0  – ID + copy button (fixed px)
    GridLength(8),                         # 1  – gap
    GridLength(1.35, GridUnitType.Star),   # 2  – Base Constraint (ComboBox)
    GridLength(8),                         # 3  – gap
    GridLength(80),                        # 4  – Base Offset (TextBox, fixed px)
    GridLength(8),                         # 5  – gap
    GridLength(1.35, GridUnitType.Star),   # 6  – Top Constraint (ComboBox)
    GridLength(8),                         # 7  – gap
    GridLength(80),                        # 8  – Top Offset (TextBox, fixed px)
    GridLength(8),                         # 9  – gap
    GridLength(1.8,  GridUnitType.Star),   # 10 – Shaft Function (TextBox)
    GridLength(8),                         # 11 – gap
    GridLength(28),                        # 12 – Delete button (fixed px)
]
CTRL_COLS  = [0, 2, 4, 6, 8, 10, 12]
HDR_LABELS = [
    "ID", "Base Constraint", "Base Offset",
    "Top Constraint", "Top Offset", "Shaft Function", "",
]

# ─── XAML ──────────────────────────────────────────────────────────────────────
# Colour tokens: {BG}, {CARD}, etc.
# WPF markup extensions: {{StaticResource X}}, {{TemplateBinding X}} —
# the double-braces are collapsed to single after colour substitution.
# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)


# ─── REVIT HELPERS ─────────────────────────────────────────────────────────────

_eid_int = bd.eid_int

def _invalid_eid():
    """Return an invalid ElementId compatible with all Revit versions."""
    try:
        return ElementId.InvalidElementId
    except AttributeError:
        return ElementId(-1)

def _get_param(elem, bip, name_fallback):
    """
    Try BuiltInParameter first (fast, version-stable), fall back to
    LookupParameter by display name for custom / renamed params.
    """
    try:
        p = elem.get_Parameter(bip)
        if p is not None:
            return p
    except Exception:
        pass
    return elem.LookupParameter(name_fallback)


def get_all_levels():
    """All Level elements in the document, sorted by elevation (bottom → top)."""
    return sorted(
        FilteredElementCollector(doc).OfClass(Level).ToElements(),
        key=lambda l: l.Elevation
    )


def collect_shafts():
    """All non-type Shaft Opening elements using the OST_ShaftOpening category."""
    try:
        return list(
            FilteredElementCollector(doc)
            .WherePasses(ElementCategoryFilter(BuiltInCategory.OST_ShaftOpening))
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return []


def has_shaft_function_param(shafts):
    """
    Return True if the 'Shaft Function' parameter is bound in this document
    (i.e., at least one shaft element exposes the parameter definition).
    """
    for shaft in shafts:
        if shaft_param.get_param(shaft) is not None:
            return True
    return False


def _level_name_for_id(eid, levels_by_id):
    """Resolve a level ElementId to its display name, or '(Unconnected)'."""
    if eid is None:
        return u"(Unconnected)"
    val = _eid_int(eid)
    if val < 0:
        return u"(Unconnected)"
    return levels_by_id.get(val, u"(Unknown \u2014 ID {0})".format(val))


def _param_offset_display(elem, bip, name_fallback):
    """
    Get an offset parameter's value as a human-readable project-unit string.
    Falls back to the raw internal double if AsValueString() is unavailable.
    """
    p = _get_param(elem, bip, name_fallback)
    if p is None:
        return u"0"
    plain = _length_as_number(p.AsDouble())
    if plain is not None:
        return plain
    try:
        vs = p.AsValueString()
        return vs if vs else str(round(p.AsDouble(), 6))
    except Exception:
        return u"0"


def _length_as_number(value_ft):
    """Length in feet -> plain number in the project's length unit, rounded to
    the project's accuracy, e.g. u"-1200" or u"0.15". None if it can't."""
    try:
        fo = doc.GetUnits().GetFormatOptions(SpecTypeId.Length)
        value = UnitUtils.ConvertFromInternalUnits(value_ft, fo.GetUnitTypeId())
        acc = fo.Accuracy
        places = 0
        if acc > 0 and acc < 1:
            places = min(6, int(math.ceil(-math.log10(acc) - 1e-9)))
        text = u"{0:.{1}f}".format(value, places)
        if u"." in text:
            text = text.rstrip(u"0").rstrip(u".")
        if text in (u"-0", u""):
            text = u"0"
        return text
    except Exception:
        return None


def _get_shaft_fields(elem, levels_by_id):
    """
    Extract the six display values for one shaft element.
    Returns: (bc_name, bo_str, tc_name, to_str, sf_val)
    """
    p_bc    = _get_param(elem, BuiltInParameter.WALL_BASE_CONSTRAINT, "Base Constraint")
    bc_name = _level_name_for_id(p_bc.AsElementId() if p_bc else None, levels_by_id)

    bo_str  = _param_offset_display(elem, BuiltInParameter.WALL_BASE_OFFSET, "Base Offset")

    p_tc    = _get_param(elem, BuiltInParameter.WALL_HEIGHT_TYPE,  "Top Constraint")
    tc_name = _level_name_for_id(p_tc.AsElementId() if p_tc else None, levels_by_id)

    to_str  = _param_offset_display(elem, BuiltInParameter.WALL_TOP_OFFSET, "Top Offset")

    sf_val  = shaft_param.get_value(elem) or u""

    return bc_name, bo_str, tc_name, to_str, sf_val


# ─── APPLY CHANGES (module-level, used inside transaction) ─────────────────────

def _apply_row_changes(row_data, elem, levels_by_name, errors):
    """
    Read current control values from *row_data* and write them to the
    Revit element's parameters. Errors are appended to *errors* (mutable list)
    rather than raised, so the transaction continues for other rows.
    """
    eid_tag = u"ID {0}".format(_eid_int(row_data['eid']))

    # ── Level ComboBox → ElementId parameter ──────────────────────────────
    def _set_level_param(bip, fallback_name, combo):
        sel = combo.SelectedItem
        if sel is None:
            return
        lvl_name = str(sel.Content) if hasattr(sel, 'Content') else str(sel)
        p = _get_param(elem, bip, fallback_name)
        if p is None or p.IsReadOnly:
            return
        try:
            if lvl_name == u"(Unconnected)":
                p.Set(_invalid_eid())
            elif lvl_name in levels_by_name:
                p.Set(levels_by_name[lvl_name].Id)
        except Exception as ex:
            errors.append(u"{0} \u2014 {1}: {2}".format(eid_tag, fallback_name, str(ex)[:80]))

    # ── TextBox → Double parameter (project units via SetValueString) ──────
    def _set_offset_param(bip, fallback_name, tb):
        text = tb.Text.strip()
        p = _get_param(elem, bip, fallback_name)
        if p is None or p.IsReadOnly:
            return
        try:
            # SetValueString interprets the string in current project units
            p.SetValueString(text)
        except Exception:
            try:
                # Last resort: treat as a bare number in internal (feet) units
                p.Set(float(text))
            except Exception as ex:
                errors.append(u"{0} \u2014 {1}: {2}".format(eid_tag, fallback_name, str(ex)[:80]))

    _set_level_param(BuiltInParameter.WALL_BASE_CONSTRAINT, "Base Constraint", row_data['bc_combo'])
    _set_offset_param(BuiltInParameter.WALL_BASE_OFFSET,    "Base Offset",     row_data['bo_tb'])
    _set_level_param(BuiltInParameter.WALL_HEIGHT_TYPE,  "Top Constraint",  row_data['tc_combo'])
    _set_offset_param(BuiltInParameter.WALL_TOP_OFFSET,     "Top Offset",      row_data['to_tb'])
    if not shaft_param.set_value(elem, row_data['sf_tb'].Text):
        errors.append(u"{0} \u2014 {1}: could not be set".format(eid_tag, shaft_param.PARAM_NAME))


# ─── UI ROW BUILDERS ───────────────────────────────────────────────────────────

def _make_col_grid():
    """Return a Grid pre-loaded with the shared 11-column layout."""
    g = Controls.Grid()
    for w in COL_SPECS:
        cd = Controls.ColumnDefinition()
        cd.Width = w
        g.ColumnDefinitions.Add(cd)
    return g


def _make_header_row():
    """
    Sticky-looking column header row (first child of RowsPanel, scrolls with
    content — shaft counts are typically small so this is fine in practice).
    """
    grid = _make_col_grid()
    grid.Background = HDR_BRUSH
    grid.Height     = 28
    grid.Margin     = Thickness(0, 0, 0, 0)

    for col_idx, label in zip(CTRL_COLS, HDR_LABELS):
        tb = Controls.TextBlock()
        tb.Text              = label.upper()
        tb.Foreground        = SUBTEXT_BRUSH
        tb.FontSize          = 10
        tb.FontWeight        = System.Windows.FontWeights.SemiBold
        tb.VerticalAlignment = VerticalAlignment.Center
        tb.Padding           = Thickness(5, 0, 0, 0)
        Controls.Grid.SetColumn(tb, col_idx)
        grid.Children.Add(tb)

    return grid


def _make_combo_in_border(items, selected_text):
    """
    Dark-themed ComboBox (transparent bg, white popup items) wrapped in a
    styled Border that provides the visible container.
    Returns (border, combo_box).
    """
    cb = Controls.ComboBox()
    cb.Background               = TRANS_BRUSH
    cb.Foreground               = DARK_BRUSH   # white popup needs dark text
    cb.BorderThickness          = Thickness(0)
    cb.Height                   = 26
    cb.FontSize                 = 12
    cb.Padding                  = Thickness(4, 0, 2, 0)
    cb.VerticalContentAlignment = VerticalAlignment.Center

    sel_idx = 0
    for i, name in enumerate(items):
        cbi = Controls.ComboBoxItem()
        cbi.Content    = name
        cbi.Foreground = DARK_BRUSH
        cbi.Padding    = Thickness(6, 3, 6, 3)
        cb.Items.Add(cbi)
        if name == selected_text:
            sel_idx = i
    cb.SelectedIndex = sel_idx

    border = Controls.Border()
    border.Background      = SURFACE_BRUSH
    border.CornerRadius    = CornerRadius(4)
    border.BorderBrush     = MUTED_BRUSH
    border.BorderThickness = Thickness(1)
    border.Child           = cb
    return border, cb


def _make_textbox_in_border(text):
    """
    Dark-themed TextBox wrapped in a styled Border.
    Returns (border, text_box).
    """
    tb = Controls.TextBox()
    tb.Text                     = text or u""
    tb.Background               = TRANS_BRUSH
    tb.Foreground               = TEXT_BRUSH
    tb.CaretBrush               = ACCENT_BRUSH
    tb.BorderThickness          = Thickness(0)
    tb.Padding                  = Thickness(5, 2, 5, 2)
    tb.FontSize                 = 12
    tb.VerticalAlignment        = VerticalAlignment.Center
    tb.VerticalContentAlignment = VerticalAlignment.Center

    border = Controls.Border()
    border.Background      = SURFACE_BRUSH
    border.CornerRadius    = CornerRadius(4)
    border.BorderBrush     = MUTED_BRUSH
    border.BorderThickness = Thickness(1)
    border.Height          = 26
    border.Child           = tb
    return border, tb


_NUMBER_CHARS = u"0123456789.-"


def _is_number_draft(text):
    """True for text on its way to a number: optional leading minus,
    digits, at most one decimal point ("", "-", "12.", "-0.5" pass)."""
    if any(c not in _NUMBER_CHARS for c in text):
        return False
    if text.count(u"-") > 1 or (u"-" in text and not text.startswith(u"-")):
        return False
    return text.count(u".") <= 1


def _numbers_only(tb):
    """Let *tb* take only numbers: typing, pasting and the space key."""
    def proposed(insert):
        start, length = tb.SelectionStart, tb.SelectionLength
        return tb.Text[:start] + insert + tb.Text[start + length:]

    def on_text_input(s, e):
        if not _is_number_draft(proposed(e.Text)):
            e.Handled = True

    def on_key_down(s, e):
        if e.Key == WinInput.Key.Space:
            e.Handled = True

    def on_paste(s, e):
        try:
            pasted = e.DataObject.GetData(System.Windows.DataFormats.UnicodeText)
        except Exception:
            pasted = None
        pasted = (u"{0}".format(pasted) if pasted is not None else u"").strip()
        if not pasted or not _is_number_draft(proposed(pasted)):
            e.CancelCommand()

    tb.PreviewTextInput += on_text_input
    tb.PreviewKeyDown += on_key_down
    System.Windows.DataObject.AddPastingHandler(
        tb, System.Windows.DataObjectPastingEventHandler(on_paste))
    tb.ToolTip = u"Numbers only, in project units"


def _make_data_row(elem, row_idx, level_options, levels_by_id):
    """
    Build one editable data row for *elem*.

    Returns (grid, row_data) where row_data carries:
      'eid'        – ElementId for transaction use
      'bc_combo'   – Base Constraint ComboBox
      'bo_tb'      – Base Offset TextBox
      'tc_combo'   – Top Constraint ComboBox
      'to_tb'      – Top Offset TextBox
      'sf_tb'      – Shaft Function TextBox
      'search_key' – lower-cased concatenation for the search bar
    """
    bc_name, bo_str, tc_name, to_str, sf_val = _get_shaft_fields(elem, levels_by_id)
    id_str = str(_eid_int(elem.Id))

    grid = _make_col_grid()
    grid.Margin    = Thickness(0, 2, 0, 2)
    grid.Background = ROW_A_BRUSH if row_idx % 2 == 0 else ROW_B_BRUSH
    grid.MinHeight = 32

    # ── Col 0: ID (read-only, click navigates to element) ─────────────────
    id_block = Controls.TextBlock()
    id_block.Text              = id_str
    id_block.Foreground        = SUBTEXT_BRUSH
    id_block.FontFamily        = Media.FontFamily("Consolas, Courier New")
    id_block.FontSize          = 11
    id_block.VerticalAlignment = VerticalAlignment.Center
    id_block.TextTrimming      = TextTrimming.CharacterEllipsis
    id_block.Padding           = Thickness(5, 0, 2, 0)
    id_block.Cursor            = WinInput.Cursors.Hand
    id_block.ToolTip           = (u"Element ID: {0}\n"
                                  u"Click to select this shaft in Revit and zoom to it").format(id_str)

    copy_btn = Controls.Button()
    copy_btn.Content             = GLYPH_COPY
    copy_btn.FontFamily          = Media.FontFamily("Segoe MDL2 Assets")
    copy_btn.FontSize            = 11
    copy_btn.Width               = 22
    copy_btn.Height              = 22
    copy_btn.Padding             = Thickness(0)
    copy_btn.Background          = TRANS_BRUSH
    copy_btn.Foreground          = SUBTEXT_BRUSH
    copy_btn.BorderThickness     = Thickness(0)
    copy_btn.Cursor              = WinInput.Cursors.Hand
    copy_btn.VerticalAlignment   = VerticalAlignment.Center
    copy_btn.ToolTip             = u"Copy the shaft ID"
    copy_btn.Focusable           = False

    def _copy_enter(s, e, b=copy_btn):
        b.Foreground = TEXT_BRUSH

    def _copy_leave(s, e, b=copy_btn):
        if b.Content == GLYPH_COPY:
            b.Foreground = SUBTEXT_BRUSH

    copy_btn.MouseEnter += _copy_enter
    copy_btn.MouseLeave += _copy_leave

    id_cell = Controls.DockPanel()
    id_cell.LastChildFill = True
    Controls.DockPanel.SetDock(copy_btn, Controls.Dock.Right)
    id_cell.Children.Add(copy_btn)
    id_cell.Children.Add(id_block)
    Controls.Grid.SetColumn(id_cell, 0)
    grid.Children.Add(id_cell)

    # ── Col 2: Base Constraint (ComboBox) ──────────────────────────────────
    bc_border, bc_combo = _make_combo_in_border(level_options, bc_name)
    Controls.Grid.SetColumn(bc_border, 2)
    grid.Children.Add(bc_border)

    # ── Col 4: Base Offset (TextBox) ───────────────────────────────────────
    bo_border, bo_tb = _make_textbox_in_border(bo_str)
    _numbers_only(bo_tb)
    Controls.Grid.SetColumn(bo_border, 4)
    grid.Children.Add(bo_border)

    # ── Col 6: Top Constraint (ComboBox) ───────────────────────────────────
    tc_border, tc_combo = _make_combo_in_border(level_options, tc_name)
    Controls.Grid.SetColumn(tc_border, 6)
    grid.Children.Add(tc_border)

    # ── Col 8: Top Offset (TextBox) ────────────────────────────────────────
    to_border, to_tb = _make_textbox_in_border(to_str)
    _numbers_only(to_tb)
    Controls.Grid.SetColumn(to_border, 8)
    grid.Children.Add(to_border)

    # ── Col 10: Shaft Function (TextBox) ───────────────────────────────────
    sf_border, sf_tb = _make_textbox_in_border(sf_val)
    Controls.Grid.SetColumn(sf_border, 10)
    grid.Children.Add(sf_border)

    # ── Col 12: Delete button ──────────────────────────────────────────────
    del_btn = Controls.Button()
    del_btn.Content         = u"\u2715"   # ✕
    del_btn.Width           = 24
    del_btn.Height          = 24
    del_btn.FontSize        = 11
    del_btn.FontWeight      = System.Windows.FontWeights.Bold
    del_btn.Cursor          = WinInput.Cursors.Hand
    del_btn.BorderThickness = Thickness(0)
    del_btn.ToolTip         = u"Mark this shaft for deletion (applied with Apply Changes)"
    del_btn.VerticalAlignment   = VerticalAlignment.Center
    del_btn.HorizontalAlignment = HorizontalAlignment.Center

    # Red tint background — hover/press via code-behind to avoid x: namespace
    # issues that occur when XamlReader.Parse is called for per-row snippets
    # without a full xmlns:x declaration context.
    DEL_NORMAL_BRUSH = _brush("#3D2020")
    DEL_HOVER_BRUSH  = _brush("#6B2020")
    del_btn.Background = DEL_NORMAL_BRUSH
    del_btn.Foreground = _brush("#FF6B6B")

    deleted_flag = [False]

    def _del_mouse_enter(s, e, b=del_btn, hov=DEL_HOVER_BRUSH, flag=deleted_flag):
        if not flag[0]:
            b.Background = hov
    def _del_mouse_leave(s, e, b=del_btn, nor=DEL_NORMAL_BRUSH, flag=deleted_flag):
        if not flag[0]:
            b.Background = nor

    del_btn.MouseEnter += _del_mouse_enter
    del_btn.MouseLeave += _del_mouse_leave

    Controls.Grid.SetColumn(del_btn, 12)
    grid.Children.Add(del_btn)

    row_data = {
        'eid':          elem.Id,
        'id_str':       id_str,
        'id_block':     id_block,
        'copy_btn':     copy_btn,
        'dirty':        [False],      # edited in this window since the last Apply
        'bc_combo':     bc_combo,
        'bo_tb':        bo_tb,
        'tc_combo':     tc_combo,
        'to_tb':        to_tb,
        'sf_tb':        sf_tb,
        'deleted':      deleted_flag,
        'grid_ref':     grid,
        'del_btn':      del_btn,
        'del_normal':   DEL_NORMAL_BRUSH,
        # Combined search key: id + level names + shaft function value
        'search_key': u" ".join([id_str, bc_name, tc_name, sf_val]).lower(),
    }

    def _on_delete(sender, e, rd=row_data):
        # Toggle: the first click marks the shaft for deletion, the next
        # click keeps it again. Nothing is deleted until Apply Changes.
        rd['deleted'][0] = not rd['deleted'][0]
        # A marked shaft is locked: no edits until it is unmarked
        locked = rd['deleted'][0]
        for key in ('bc_combo', 'bo_tb', 'tc_combo', 'to_tb', 'sf_tb'):
            rd[key].IsEnabled = not locked
            box = rd[key].Parent
            if box is not None:
                box.Opacity = 0.45 if locked else 1.0
        btn = rd['del_btn']
        if rd['deleted'][0]:
            btn.Background = ACCENT_BRUSH
            btn.Foreground = _brush(BG)
            btn.ToolTip = u"Marked for deletion \u2014 click again to keep this shaft"
        else:
            btn.Background = rd['del_normal']
            btn.Foreground = _brush("#FF6B6B")
            btn.ToolTip = u"Mark this shaft for deletion (applied with Apply Changes)"
        if rd.get('on_deleted'):
            rd['on_deleted']()

    del_btn.Click += _on_delete

    return grid, row_data


# ─── SECTION PANE ──────────────────────────────────────────────────────────────
# Draws the selected shaft as a small section: the shaft between its base and
# top, the levels from one below the base to one above the top, and the offsets
# as dimensions. Redrawn when the row, its levels/offsets or the pane size change.

FT_TO_M = 0.3048
_UNCONNECTED = u"(Unconnected)"


def _combo_text(combo):
    sel = combo.SelectedItem
    if sel is None:
        return u""
    return u"{0}".format(sel.Content if hasattr(sel, 'Content') else sel)


def _parse_length(text):
    """Offset text as typed (project units) -> feet, or None if not a number."""
    text = (text or u"").strip()
    if not text:
        return 0.0
    try:
        ok, value = UnitFormatUtils.TryParse(doc.GetUnits(), SpecTypeId.Length, text)
        if ok:
            return value
    except Exception:
        pass
    mm = bd.parse_mm(text, allow_negative=True)
    return None if mm is None else bd.mm_to_ft(mm)


def _unconnected_height(elem):
    p = _get_param(elem, BuiltInParameter.WALL_USER_HEIGHT_PARAM, "Unconnected Height")
    try:
        return p.AsDouble() if p is not None else None
    except Exception:
        return None


def _elev_text(ft):
    m = ft * FT_TO_M
    return (u"+" if m > 0.0005 else (u"\u2212" if m < -0.0005 else u"")) + u"{0:.2f}".format(abs(m))


class SectionPane(object):
    """Owns the Section card: caption, canvas drawing and height line."""

    LEVEL_COL = 54      # px on the right for level heads and names
    DIM_X = 32          # x of the offset dimension line
    SHAFT_X = (40, 64)  # left / right of the shaft bar
    ROOM_X = 68         # room names start here, right of the shaft
    ROOM_LINE = 11      # px per room name line
    ROOM_MAX = 2        # names shown per floor
    ROOM_MARGIN = 0.5 / FT_TO_M   # look this far around the shaft (0.5 m)
    ROOM_PROBE_Z = 1.0 / FT_TO_M  # probe height above the level (1 m)
    LABEL_GAP = 22      # min px between two level names

    def __init__(self, window, levels):
        self.canvas = window.FindName("SecCanvas")
        self.caption = window.FindName("SecCaption")
        self.height_lbl = window.FindName("SecHeight")
        self.levels = levels                       # sorted bottom -> top
        self.index = dict((l.Name, i) for i, l in enumerate(levels))
        self.ink = window.FindResource("TextBrush")
        self.sub = window.FindResource("SubtextBrush")
        self.faint = window.FindResource("PlaceholderBrush")
        self.row = None
        self.room_cache = {}
        self.canvas.SizeChanged += lambda s, e: self.draw()

    # -- rooms around the shaft ----------------------------------------------
    def rooms_near(self, eid, level):
        """Names of the rooms right around the shaft on *level* (host model),
        most-touching first. Rough: probes points just outside the shaft's
        plan bounding box, 1 m above the level."""
        key = (_eid_int(eid), _eid_int(level.Id))
        if key in self.room_cache:
            return self.room_cache[key]
        names = []
        try:
            box = doc.GetElement(eid).get_BoundingBox(None)
        except Exception:
            box = None
        if box is not None:
            m = self.ROOM_MARGIN
            x0, x1 = box.Min.X - m, box.Max.X + m
            y0, y1 = box.Min.Y - m, box.Max.Y + m
            xm, ym = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            z = level.ProjectElevation + self.ROOM_PROBE_Z
            hits = {}
            order = []
            for px, py in ((x0, y0), (xm, y0), (x1, y0), (x1, ym),
                           (x1, y1), (xm, y1), (x0, y1), (x0, ym)):
                try:
                    room = doc.GetRoomAtPoint(XYZ(px, py, z))
                except Exception:
                    room = None
                if room is None:
                    continue
                p = room.get_Parameter(BuiltInParameter.ROOM_NAME)
                name = (p.AsString() if p is not None else None) or u""
                name = name.strip()
                if not name:
                    continue
                if name not in hits:
                    hits[name] = 0
                    order.append(name)
                hits[name] += 1
            names = sorted(order, key=lambda n: -hits[n])
        self.room_cache[key] = names
        return names

    # -- shapes --------------------------------------------------------------
    def _line(self, x1, y1, x2, y2, brush, thick=1.0, dash=None):
        ln = Shapes.Line()
        ln.X1, ln.Y1, ln.X2, ln.Y2 = x1, y1, x2, y2
        ln.Stroke = brush
        ln.StrokeThickness = thick
        if dash:
            dc = Media.DoubleCollection()
            for d in dash:
                dc.Add(d)
            ln.StrokeDashArray = dc
        self.canvas.Children.Add(ln)
        return ln

    def _text(self, text, x, y, brush, size=10, width=None, right=False):
        tb = Controls.TextBlock()
        tb.Text = text
        tb.FontSize = size
        tb.Foreground = brush
        if width:
            tb.Width = width
            tb.TextTrimming = TextTrimming.CharacterEllipsis
        if right:
            tb.TextAlignment = System.Windows.TextAlignment.Right
        Controls.Canvas.SetLeft(tb, x)
        Controls.Canvas.SetTop(tb, y)
        self.canvas.Children.Add(tb)
        return tb

    def _message(self, text):
        self.canvas.Children.Clear()
        self.height_lbl.Text = u""
        self._text(text, 0, 4, self.sub, 11, max(20.0, self.canvas.ActualWidth))

    # -- public --------------------------------------------------------------
    def show(self, row_data):
        self.row = row_data
        self.draw()

    def draw(self):
        rd = self.row
        if rd is None:
            self.caption.Text = u""
            self._message(u"Click a row to see its section.")
            return
        sf = rd['sf_tb'].Text.strip()
        self.caption.Text = u"{0}{1}{2}".format(
            _eid_int(rd['eid']), (u"  \u00b7  " + sf) if sf else u"",
            u"  \u00b7  marked for deletion" if rd['deleted'][0] else u"")

        w, h = self.canvas.ActualWidth, self.canvas.ActualHeight
        if w < 60 or h < 60:
            return
        base_name, top_name = _combo_text(rd['bc_combo']), _combo_text(rd['tc_combo'])
        if base_name not in self.index:
            self._message(u"This shaft has no base level.")
            return
        bo = _parse_length(rd['bo_tb'].Text)
        to = _parse_length(rd['to_tb'].Text)
        if bo is None or to is None:
            self._message(u"Check the offsets: they must be numbers.")
            return

        bi = self.index[base_name]
        zb = self.levels[bi].Elevation + bo
        if top_name in self.index:
            ti = self.index[top_name]
            zt = self.levels[ti].Elevation + to
        else:                                       # top unconnected: base + height
            uh = _unconnected_height(doc.GetElement(rd['eid']))
            if uh is None:
                self._message(u"This shaft has no top level.")
                return
            zt = zb + uh
            ti = bi
            while ti + 1 < len(self.levels) and self.levels[ti + 1].Elevation <= zt:
                ti += 1
        if zt < zb:
            zb, zt = zt, zb

        lo, hi = max(0, min(bi, ti) - 1), min(len(self.levels) - 1, max(bi, ti) + 1)
        shown = self.levels[lo:hi + 1]
        zmin = min([l.Elevation for l in shown] + [zb])
        zmax = max([l.Elevation for l in shown] + [zt])
        pad = max((zmax - zmin) * 0.06, 0.5)
        zmin, zmax = zmin - pad, zmax + pad
        top_y, bot_y = 8.0, h - 8.0

        def y(z):
            return top_y + (zmax - z) / (zmax - zmin) * (bot_y - top_y)

        self.canvas.Children.Clear()
        line_end = w - self.LEVEL_COL
        head_x = line_end + 5

        # levels, top first so the label spacing check works downwards
        last_label_y = [-1e9]
        for i in range(hi, lo - 1, -1):
            lvl = self.levels[i]
            yy = y(lvl.Elevation)
            key = i in (bi, ti)
            brush = self.ink if key else self.faint
            self._line(4, yy, line_end, yy, brush, 1.2 if key else 0.8, (5, 3))
            ring = Shapes.Ellipse()
            ring.Width = ring.Height = 7
            ring.Stroke = brush
            ring.StrokeThickness = 1
            Controls.Canvas.SetLeft(ring, head_x - 3.5)
            Controls.Canvas.SetTop(ring, yy - 3.5)
            self.canvas.Children.Add(ring)
            if key or i in (lo, hi) or (yy - last_label_y[0]) >= self.LABEL_GAP:
                self._text(lvl.Name, head_x + 7, yy - 13, self.ink if key else self.sub, 10, self.LEVEL_COL - 12)
                self._text(_elev_text(lvl.Elevation), head_x + 7, yy, self.faint, 9, self.LEVEL_COL - 12)
                last_label_y[0] = yy

        # shaft bar with a hatch
        x1, x2 = self.SHAFT_X
        yt, yb = y(zt), y(zb)
        bar = Controls.Canvas()
        bar.Width, bar.Height = x2 - x1, max(1.0, yb - yt)
        bar.ClipToBounds = True
        Controls.Canvas.SetLeft(bar, x1)
        Controls.Canvas.SetTop(bar, yt)
        step = 6.0
        k = -bar.Height
        while k < bar.Width:
            hl = Shapes.Line()
            hl.X1, hl.Y1, hl.X2, hl.Y2 = k, bar.Height, k + bar.Height, 0
            hl.Stroke = self.sub
            hl.StrokeThickness = 0.8
            bar.Children.Add(hl)
            k += step
        self.canvas.Children.Add(bar)
        frame = Shapes.Rectangle()
        frame.Width, frame.Height = bar.Width, bar.Height
        frame.Stroke = self.ink
        frame.StrokeThickness = 1.6
        Controls.Canvas.SetLeft(frame, x1)
        Controls.Canvas.SetTop(frame, yt)
        self.canvas.Children.Add(frame)

        # offset dimensions (none when the offset is zero)
        def dim(z_level, z_end, off):
            if abs(off) < 1e-6:
                return
            a, b = y(z_level), y(z_end)
            self._line(self.DIM_X, a, self.DIM_X, b, self.ink, 1)
            self._line(self.DIM_X - 4, a, self.DIM_X + 4, a, self.ink, 1)
            self._line(self.DIM_X - 4, b, self.DIM_X + 4, b, self.ink, 1)
            self._text(bd.fmt_signed_mm(off).replace(u" mm", u""),
                       0, (a + b) / 2 - 7, self.ink, 9, self.DIM_X - 4, right=True)

        dim(self.levels[bi].Elevation, self.levels[bi].Elevation + bo, bo)
        if top_name in self.index:
            top_lvl = self.levels[self.index[top_name]].Elevation
            dim(top_lvl, top_lvl + to, to)

        # room names on each floor the shaft passes through (rough)
        room_w = max(10.0, line_end - self.ROOM_X - 2)
        for k in range(lo, hi + 1):
            band_lo = self.levels[k].Elevation
            band_hi = self.levels[k + 1].Elevation if k + 1 < len(self.levels) else zmax
            if band_hi <= zb or band_lo >= zt:
                continue
            names = self.rooms_near(rd['eid'], self.levels[k])
            if not names:
                continue
            room_px = y(max(band_lo, zmin)) - y(min(band_hi, zmax))
            fit = int(max(0, room_px - 4) // self.ROOM_LINE)
            shown_names = names[:min(self.ROOM_MAX, fit)]
            base_y = y(max(band_lo, zb)) - 3
            for n, name in enumerate(shown_names):
                tb = self._text(name, self.ROOM_X, base_y - (n + 1) * self.ROOM_LINE,
                                self.sub, 9, room_w)
                tb.ToolTip = u"\n".join(names)

        self.height_lbl.Text = u"Height {0:.2f} m".format((zt - zb) * FT_TO_M)


# ─── FINDING A SHAFT IN A VIEW ──────────────────────────────────────────────────────
# The zoom stays in the kind of view asked for: a 3D view when "Find in 3D" is
# on, a plan, section or elevation when it is off. Revit's own ShowElements
# may jump to any view, so the view is picked here and zoomed directly.

FLAT_TYPES = (ViewType.FloorPlan, ViewType.CeilingPlan, ViewType.EngineeringPlan,
              ViewType.AreaPlan, ViewType.Section, ViewType.Elevation, ViewType.Detail)
ZOOM_MARGIN = 3.0   # feet around the shaft's box


def _is_3d(view):
    return isinstance(view, View3D) and not view.IsTemplate


def _is_flat(view):
    return (view is not None and not view.IsTemplate and view.ViewType in FLAT_TYPES)


def _pick_view(ui, elem, want_3d):
    """The view to find the shaft in: the active one if it is the right kind,
    then an open view of the right kind, then one from the model."""
    ok = _is_3d if want_3d else _is_flat
    active = ui.ActiveView
    if ok(active):
        return active
    for uv in ui.GetOpenUIViews():
        v = doc.GetElement(uv.ViewId)
        if ok(v):
            return v
    if want_3d:
        views = [v for v in FilteredElementCollector(doc).OfClass(View3D) if _is_3d(v)]
        views.sort(key=lambda v: (v.Name != u"{3D}", v.IsPerspective, v.Name))
        return views[0] if views else None
    # a floor plan of the shaft's base level first, then any floor plan
    base = _get_param(elem, BuiltInParameter.WALL_BASE_CONSTRAINT, "Base Constraint")
    base_id = base.AsElementId() if base is not None else None
    plans = [v for v in FilteredElementCollector(doc).OfClass(ViewPlan)
             if _is_flat(v) and v.ViewType == ViewType.FloorPlan]
    for v in plans:
        try:
            if base_id is not None and v.GenLevel is not None and v.GenLevel.Id == base_id:
                return v
        except Exception:
            pass
    return plans[0] if plans else None


def _zoom_to(ui, view, elem):
    """Make *view* active and zoom it to the shaft."""
    if ui.ActiveView.Id != view.Id:
        ui.ActiveView = view
    box = elem.get_BoundingBox(None)
    if box is None:
        ui.ShowElements(elem.Id)
        return
    m = XYZ(ZOOM_MARGIN, ZOOM_MARGIN, ZOOM_MARGIN)
    for uv in ui.GetOpenUIViews():
        if uv.ViewId == view.Id:
            uv.ZoomAndCenterRectangle(box.Min - m, box.Max + m)
            return


# ─── BROWSER WINDOW ────────────────────────────────────────────────────────────

def show_shaft_browser(shafts, levels):
    """
    Open the Shaft Opening Editor. The window is modal: the command keeps
    running until it is closed, so every Revit call made from the window
    (selecting, the Section pane, Apply) runs in a valid API context.
    """
    window     = bd.load_window(__file__)
    title_lbl  = window.FindName("TitleLabel")
    search_box = window.FindName("SearchBox")
    status_lbl = window.FindName("StatusLabel")
    cancel_btn = window.FindName("CancelButton")
    save_btn   = window.FindName("SaveButton")
    rows_panel = window.FindName("RowsPanel")
    find3d_tgl = window.FindName("Find3DToggle")

    # "Find in 3D" is remembered between runs
    cfg = script.get_config()
    find3d_tgl.IsChecked = bool(cfg.get_option("find_in_3d", False))

    def on_find3d(s, e):
        cfg.find_in_3d = bool(find3d_tgl.IsChecked)
        try:
            script.save_config()
        except Exception:
            pass
        status_lbl.Text = (u"Clicking an ID now zooms to the shaft in a 3D view" if find3d_tgl.IsChecked
                           else u"Clicking an ID now zooms to the shaft in a plan view")
    find3d_tgl.Click += on_find3d

    def api(job, done=None):
        """Run job(uiapp) now (the window is modal, so Revit is in a valid API
        context), then done(result). A failing job hands done() the exception."""
        try:
            result = job(__revit__)
        except Exception as ex:
            result = ex
        if done is not None:
            done(result)

    def select_in_revit(eid, zoom=False):
        """Select one shaft in Revit (and zoom to it)."""
        def job(uiapp):
            ui = uiapp.ActiveUIDocument
            if ui is None or not ui.Document.Equals(doc):
                return u"other"
            if doc.GetElement(eid) is None:
                return u"gone"
            ids = List[ElementId]()
            ids.Add(eid)
            ui.Selection.SetElementIds(ids)
            shown = None
            if zoom:
                want_3d = bool(find3d_tgl.IsChecked)
                view = _pick_view(ui, doc.GetElement(eid), want_3d)
                if view is None:
                    return u"no3d" if want_3d else u"noflat"
                _zoom_to(ui, view, doc.GetElement(eid))
                shown = view.Name
            try:
                ui.RefreshActiveView()      # show the selection behind the window
            except Exception:
                pass
            return (u"shown", shown) if shown else None

        def done(result):
            if result == u"other":
                status_lbl.Text = u"Switch to {0} in Revit to select its shafts.".format(doc.Title)
            elif result == u"gone":
                status_lbl.Text = u"Shaft {0} is no longer in the model.".format(_eid_int(eid))
            elif result == u"no3d":
                status_lbl.Text = u"Shaft {0} is selected, but this model has no 3D view to show it in.".format(_eid_int(eid))
            elif result == u"noflat":
                status_lbl.Text = u"Shaft {0} is selected, but this model has no plan view to show it in.".format(_eid_int(eid))
            elif isinstance(result, tuple):
                status_lbl.Text = u"Shaft {0} shown in {1}".format(_eid_int(eid), result[1])
            elif isinstance(result, Exception):
                status_lbl.Text = u"Couldn't select the shaft: {0}".format(result)
        api(job, done)

    # ── Level data structures ──────────────────────────────────────────────
    # "(Unconnected)" is the first option so it appears at the top of each
    # level ComboBox; it maps to an invalid ElementId when saved.
    level_options  = [u"(Unconnected)"] + [l.Name for l in levels]
    levels_by_name = {l.Name: l          for l in levels}
    levels_by_id   = {_eid_int(l.Id): l.Name for l in levels}

    # ── Header labels ──────────────────────────────────────────────────────
    title_lbl.Text  = (u"Shaft Opening Editor  \u00b7  "
                       u"{0} shaft(s) found".format(len(shafts)))
    status_lbl.Text = (u"Click a row to select the shaft in Revit  \u00b7  "
                       u"Click an ID to zoom to it  \u00b7  "
                       u"Edit cells directly  \u00b7  "
                       u"\u2715 to mark or unmark for deletion  \u00b7  "
                       u"Apply Changes saves everything and keeps the window open")

    # ── Build column headers + divider (both scroll with content) ─────────
    rows_panel.Children.Add(_make_header_row())

    divider = Controls.Border()
    divider.Height     = 1
    divider.Background = MUTED_BRUSH
    divider.Opacity    = 0.4
    divider.Margin     = Thickness(0, 4, 0, 4)
    rows_panel.Children.Add(divider)

    # ── Build one editable row per shaft ───────────────────────────────────
    all_row_data  = []   # list of dicts (controls + metadata)
    all_row_grids = []   # parallel list of Grid widgets (for search visibility)

    section = SectionPane(window, levels)
    selected_bg = window.FindResource("HoverBrush")
    marked_bg = _brush("#3D2020")   # same red tone as the delete button
    current = {'row': None}

    def paint_row(rd):
        if rd['deleted'][0]:
            rd['grid_ref'].Background = marked_bg
        elif current['row'] is rd:
            rd['grid_ref'].Background = selected_bg
        else:
            rd['grid_ref'].Background = rd['row_bg']

    def select_row(rd, in_revit=False):
        prev = current['row']
        current['row'] = rd
        if prev is not None and prev is not rd:
            paint_row(prev)
        if rd is not None:
            paint_row(rd)
            if in_revit and not rd['deleted'][0]:
                select_in_revit(rd['eid'])
        section.show(rd)

    copy_timer = {'t': None}

    def copy_id(rd):
        try:
            System.Windows.Clipboard.SetText(rd['id_str'])
        except Exception as ex:
            status_lbl.Text = u"Couldn't copy the ID: {0}".format(ex)
            return
        status_lbl.Text = u"Copied shaft ID {0}".format(rd['id_str'])
        btn = rd['copy_btn']
        btn.Content = GLYPH_DONE
        btn.Foreground = ACCENT_BRUSH
        old = copy_timer['t']
        if old is not None:
            old.Stop()
        timer = Threading.DispatcherTimer()
        timer.Interval = System.TimeSpan.FromSeconds(1.2)

        def back(s, e, b=btn, t=timer):
            t.Stop()
            b.Content = GLYPH_COPY
            b.Foreground = SUBTEXT_BRUSH
        timer.Tick += back
        copy_timer['t'] = timer
        timer.Start()

    def wire_row(rd):
        # Clicking anywhere in the row shows its section and selects the
        # shaft in Revit; clicking the ID also zooms to it.
        def on_row_down(s, e, _rd=rd):
            select_row(_rd, in_revit=True)

        def on_id_click(s, e, _rd=rd):
            if not _rd['deleted'][0]:
                select_in_revit(_rd['eid'], zoom=True)

        def on_copy(s, e, _rd=rd):
            copy_id(_rd)

        def on_edit(s, e, _rd=rd):
            _rd['dirty'][0] = True
            if current['row'] is _rd:
                section.draw()

        rd['grid_ref'].PreviewMouseLeftButtonDown += on_row_down
        rd['id_block'].MouseLeftButtonUp += on_id_click
        rd['copy_btn'].Click += on_copy
        rd['bc_combo'].SelectionChanged += on_edit
        rd['tc_combo'].SelectionChanged += on_edit
        rd['bo_tb'].TextChanged += on_edit
        rd['to_tb'].TextChanged += on_edit
        rd['sf_tb'].TextChanged += on_edit
        def on_deleted(_rd=rd):
            paint_row(_rd)
            if current['row'] is _rd:
                section.draw()
        rd['on_deleted'] = on_deleted

    for i, shaft in enumerate(shafts):
        grid, row_data = _make_data_row(shaft, i, level_options, levels_by_id)
        row_data['row_bg'] = grid.Background
        rows_panel.Children.Add(grid)
        all_row_data.append(row_data)
        all_row_grids.append(grid)
        wire_row(row_data)

    if all_row_data:
        select_row(all_row_data[0])

    # ── Search handler ─────────────────────────────────────────────────────
    def on_search_changed(s, e):
        query = search_box.Text.strip().lower()
        for rd, rg in zip(all_row_data, all_row_grids):
            visible = (not query) or (query in rd['search_key'])
            rg.Visibility = Visibility.Visible if visible else Visibility.Collapsed

    def refresh_row(rd, elem):
        """Show the model's values again after Apply (units as Revit writes them)."""
        bc_name, bo_str, tc_name, to_str, sf_val = _get_shaft_fields(elem, levels_by_id)
        for combo, name in ((rd['bc_combo'], bc_name), (rd['tc_combo'], tc_name)):
            for i in range(combo.Items.Count):
                if u"{0}".format(combo.Items[i].Content) == name:
                    combo.SelectedIndex = i
                    break
        rd['bo_tb'].Text = bo_str
        rd['to_tb'].Text = to_str
        rd['sf_tb'].Text = sf_val
        rd['search_key'] = u" ".join([str(_eid_int(elem.Id)), bc_name, tc_name, sf_val]).lower()
        rd['dirty'][0] = False

    def update_title():
        title_lbl.Text = (u"Shaft Opening Editor  \u00b7  "
                          u"{0} shaft(s) found".format(len(all_row_data)))

    # ── Apply handler (keeps the window open) ──────────────────────────────
    # Only rows edited in this window are written, so changes made in Revit
    # while the window was open are not overwritten by stale table values.
    def apply_job(uiapp):
        errors = []
        changed = [rd for rd in all_row_data if rd['deleted'][0] or rd['dirty'][0]]
        if not changed:
            return errors, 0
        t = Transaction(doc, u"Edit Shaft Opening Properties")
        try:
            t.Start()
            for rd in changed:
                elem = doc.GetElement(rd['eid'])
                if elem is None:
                    continue
                if rd['deleted'][0]:
                    try:
                        doc.Delete(rd['eid'])
                    except Exception as del_ex:
                        errors.append(u"ID {0} \u2014 delete failed: {1}".format(
                            _eid_int(rd['eid']), str(del_ex)[:80]))
                else:
                    _apply_row_changes(rd, elem, levels_by_name, errors)
            t.Commit()
        except Exception as tx_ex:
            try:
                t.RollBack()
            except Exception:
                pass
            errors.insert(0, u"Transaction failed: " + str(tx_ex)[:100])
        if errors:
            TaskDialog.Show(
                u"Shaft Editor \u2014 Warnings",
                u"Some changes could not be applied:\n\n"
                + u"\n".join(errors[:20])
            )
        return errors, len(changed)

    def apply_done(result):
        save_btn.IsEnabled = True
        if isinstance(result, Exception):
            status_lbl.Text = u"Apply failed: {0}".format(result)
            return
        errors, n_changed = result
        if not n_changed:
            status_lbl.Text = u"Nothing to apply: no shaft was edited or marked for deletion."
            return
        # Drop the rows of shafts that are gone; show the rest as saved
        removed = 0
        for rd in list(all_row_data):
            elem = doc.GetElement(rd['eid'])
            if elem is None or not elem.IsValidObject:
                rows_panel.Children.Remove(rd['grid_ref'])
                idx = all_row_data.index(rd)
                all_row_data.pop(idx)
                all_row_grids.pop(idx)
                removed += 1
                if current['row'] is rd:
                    select_row(None)
                continue
            if rd['deleted'][0]:        # deletion failed: keep the mark
                continue
            if rd['dirty'][0]:
                try:
                    refresh_row(rd, elem)
                except Exception:
                    pass
        update_title()
        status_lbl.Text = u"Changes applied at {0}{1}".format(
            System.DateTime.Now.ToString(u"HH:mm"),
            (u"  \u00b7  {0} shaft(s) deleted".format(removed)) if removed else u"")

    def on_save(s, e):
        save_btn.IsEnabled = False
        status_lbl.Text = u"Applying\u2026"
        api(apply_job, apply_done)

    # ── Close handler (unapplied edits are dropped) ────────────────────────
    def on_cancel(s, e):
        window.Close()

    # ── Window closed (Close, X, Alt-F4) ───────────────────────────────────
    def on_closed(s, e):
        if copy_timer['t'] is not None:
            copy_timer['t'].Stop()

    # ── Wire events ────────────────────────────────────────────────────────
    search_box.TextChanged += on_search_changed
    save_btn.Click         += on_save
    cancel_btn.Click       += on_cancel
    window.Closed          += on_closed

    # Modal: the command waits here until the window is closed, so the
    # window's Revit calls never run outside Revit's API context.
    window.Title = u"Shaft Opening Editor  -  {0}".format(doc.Title)
    enable_combo_search(window)
    bd.show_modal(window, __revit__)


# ─── MAIN ──────────────────────────────────────────────────────────────────────

shafts = collect_shafts()

if not shafts:
    TaskDialog.Show(
        u"Shaft Opening Editor",
        u"No Shaft Openings were found in the current document."
    )
    script.exit()

if not shaft_param.ensure(doc, u"Shaft Manager"):
    script.exit()

levels = get_all_levels()

show_shaft_browser(shafts, levels)
