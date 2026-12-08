# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Splits a multi-layer wall into separate walls, one per layer or group of layers you choose. Each new wall sits exactly where its layers were.
Doors and windows move onto the one wall you pick as host, and each new wall gets its own wall type
(or an existing type of the same thickness). Layers can be removed, leaving their space empty.
Joins with other elements and dimensions to the wall are restored on the new walls where possible.
__________________________________________________
How-to:

-> Click on the button and pick a wall
-> Click the layers to split, link neighbours to keep them together,
   click the x on a layer to remove it (it is not built and its space stays empty)
-> Pick which new wall hosts the doors and windows
-> Name the new wall types, or pick an existing type of the same thickness,
   choose this wall or all of its type
-> Click Confirm to create the walls
__________________________________________________
Author: Mohamed Bedair
Co-authored with Erik Frits and Joven Mark Gumana"""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝
#====================================================================================================
from Autodesk.Revit.DB import *
from Autodesk.Revit.DB.Structure import StructuralType
from Autodesk.Revit.UI.Selection import *


import clr
clr.AddReference('System')
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

import System
from System.Collections.Generic import List
from System.Windows import (Window, WindowStartupLocation, SizeToContent,
                             Thickness, VerticalAlignment, HorizontalAlignment,
                             Visibility, GridLength, GridUnitType, FontWeights,
                             Rect as WpfRect, Point as WpfPoint)
from System.Windows.Controls import (Grid, ColumnDefinition, Border, StackPanel,
                                      Button, Orientation, TextBlock, ScrollViewer,
                                      TextBox, ComboBox, ComboBoxItem)
from System.Windows.Media import (SolidColorBrush, Color,
                                   DrawingBrush, DrawingGroup, GeometryDrawing,
                                   Pen, TileMode, BrushMappingMode,
                                   LineGeometry, EllipseGeometry, GeometryGroup,
                                   RectangleGeometry)
from System.Windows.Threading import Dispatcher, DispatcherFrame
import System.Windows.Markup as Markup
import bd_core as bd

# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝
#====================================================================================================
doc   = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument
app   = __revit__.Application

# ╦ ╦╔═╗╦  ╔═╗╔═╗╦═╗╔═╗
# ╠═╣║╣ ║  ╠═╝║╣ ╠╦╝╚═╗
# ╩ ╩╚═╝╩═╝╩  ╚═╝╩╚═╚═╝
#====================================================================================================
TOL       = 1e-9    # internal-unit tolerance for width comparisons
POS_TOL   = 0.001   # ft (~0.3 mm) - "is this element where it should be?"
MATCH_TOL = 0.0033  # ft (~1 mm)   - pairing a copied insert with its original
SAME_WIDTH = 0.01 / 304.8   # ft (0.01 mm) - "the same thickness" for existing types
FACE_TOL  = 0.0033  # ft (~1 mm)   - a new wall face lying where the old face was
DEBUG     = False   # True -> print per-group span report to the pyRevit console


get_id_value = bd.eid_int

# Characters ElementType.Duplicate refuses in a type name.
FORBIDDEN_NAME_CHARS = u'{}[]|;<>?`~'


def clean_type_name(text):
    """Typed type name with Revit-forbidden characters removed and trimmed."""
    return u''.join(c for c in (text or u'')
                    if c not in FORBIDDEN_NAME_CHARS).strip()


def full_group_layers(group_layers):
    """The group's real layers plus the membranes that ride along with them
    (see MEMBRANE_ANCHOR), in the wall's exterior-to-interior order."""
    real_idx = set(ld.index for ld in group_layers)
    return sorted(list(group_layers) +
                  [m for m in membrane_layers
                   if MEMBRANE_ANCHOR.get(m.index) in real_idx],
                  key=lambda ld: ld.index)


def layer_signature(layers):
    """What makes two peeled walls 'identical': same material, thickness
    (to 0.01 mm) and function for every layer, in the same order."""
    return tuple((get_id_value(ld.layer.MaterialId),
                  round(UnitUtils.ConvertFromInternalUnits(
                      ld.width, UnitTypeId.Millimeters), 2),
                  str(ld.func_enum))
                 for ld in layers)


# ╔═╗╦  ╔═╗╔═╗╔═╗╔═╗╔═╗
# ║  ║  ╠═╣╚═╗╚═╗║╣ ╚═╗
# ╚═╝╩═╝╩ ╩╚═╝╚═╝╚═╝╚═╝  DATA
#====================================================================================================

FUNC_PATTERN = {
    MaterialFunctionAssignment.Finish1       : 'diagonal',
    MaterialFunctionAssignment.Finish2       : 'diagonal',
    MaterialFunctionAssignment.Substrate     : 'dots',
    MaterialFunctionAssignment.Insulation    : 'waves',
    MaterialFunctionAssignment.Membrane      : 'solid',
    MaterialFunctionAssignment.Structure     : 'crosshatch',
    MaterialFunctionAssignment.StructuralDeck: 'crosshatch',
}

FUNC_LABEL = {
    MaterialFunctionAssignment.Structure     : 'Structure',
    MaterialFunctionAssignment.Substrate     : 'Substrate',
    MaterialFunctionAssignment.Insulation    : 'Thermal / Air',
    MaterialFunctionAssignment.Finish1       : 'Finish 1',
    MaterialFunctionAssignment.Finish2       : 'Finish 2',
    MaterialFunctionAssignment.Membrane      : 'Membrane',
    MaterialFunctionAssignment.StructuralDeck: 'Structural Deck',
}


class LayerData(object):
    def __init__(self, index, layer, doc):
        self.index     = index
        self.layer     = layer
        self.is_cb     = (layer.Width == 0)
        self.width     = layer.Width
        self.func_enum = layer.Function
        self.mat_name  = 'Empty'
        self.color     = Color.FromRgb(180, 180, 180)
        self.is_split  = False
        self.removed   = False   # x clicked: not built, its space stays empty
        self.pattern   = FUNC_PATTERN.get(layer.Function, 'diagonal')

        if get_id_value(layer.MaterialId) != get_id_value(ElementId.InvalidElementId):
            mat = doc.GetElement(layer.MaterialId)
            if mat:
                self.mat_name = mat.Name
                c = mat.Color
                if c.IsValid:
                    self.color = Color.FromRgb(c.Red, c.Green, c.Blue)

        self.width_cm = UnitUtils.ConvertFromInternalUnits(self.width, UnitTypeId.Centimeters)
        self.label    = self.mat_name

    def func_label(self):
        return FUNC_LABEL.get(self.func_enum, str(self.func_enum))


# ╔═╗╔═╗╦  ╔═╗╦ ╦╦═╗╔═╗  ╔═╗╔═╗╦  ╔═╗╔╦╗╔╦╗╔═╗
# ║  ║ ║║  ║ ║║ ║╠╦╝╚═╗  ╠═╝╠═╣║  ║╣  ║  ║ ║╣
# ╚═╝╚═╝╩═╝╚═╝╚═╝╩╚═╚═╝  ╩  ╩ ╩╩═╝╚═╝ ╩  ╩ ╚═╝  PALETTE
#====================================================================================================
C_BG           = Color.FromRgb(0x16, 0x16, 0x16)   # IBM Carbon (lib/bd_theme.xaml)
C_CARD         = Color.FromRgb(0x26, 0x26, 0x26)
C_SURFACE      = Color.FromRgb(0x39, 0x39, 0x39)
C_MUTED        = Color.FromRgb(0x52, 0x52, 0x52)
C_TEXT         = Color.FromRgb(0xF4, 0xF4, 0xF4)
C_SUBTEXT      = Color.FromRgb(0xA8, 0xA8, 0xA8)
C_ACCENT       = Color.FromRgb(0xF1, 0xC2, 0x1B)
# The four layer states keep their own colours (set in code, not from the
# theme): kept grey, split blue, grouped orange, host green.
C_KEEP         = Color.FromRgb(0x6C, 0x70, 0x86)  # kept layers - grey
C_SPLIT_BG     = Color.FromRgb(0x37, 0x8A, 0xDD)  # split out - blue
C_SPLIT_BORDER = Color.FromRgb(0x37, 0x8A, 0xDD)
C_GROUP        = Color.FromRgb(0xF0, 0xA5, 0x00)  # grouped split - orange
C_HOST_BG      = Color.FromRgb(0x1D, 0x9E, 0x75)  # host elements - green
C_HOST_BORDER  = Color.FromRgb(0x1D, 0x9E, 0x75)
C_BADGE_1      = Color.FromRgb(0xA8, 0xA8, 0xA8)   # phase badges stay grey
C_BADGE_2      = Color.FromRgb(0x52, 0x52, 0x52)
C_CB_BG        = Color.FromRgb(0x26, 0x26, 0x26)
C_PILL_BG      = Color.FromArgb(0xD0, 0x16, 0x16, 0x16)

MIN_H = 28
MAX_H = 64
CB_H  = 13


def brush(color):
    return SolidColorBrush(color)


def blend(base, tint, t=0.5):
    return Color.FromRgb(
        int(base.R * (1 - t) + tint.R * t),
        int(base.G * (1 - t) + tint.G * t),
        int(base.B * (1 - t) + tint.B * t),
    )


def layer_height(w, min_t, max_t):
    if w == 0:    return CB_H
    if max_t == min_t: return 38
    return int(MIN_H + (w - min_t) / float(max_t - min_t) * (MAX_H - MIN_H))


# ── Hatch DrawingBrush factory ────────────────────────────────────────────
def _darker(color, factor=0.45):
    return Color.FromRgb(int(color.R * factor),
                         int(color.G * factor),
                         int(color.B * factor))


def draw_hatch_brush(pattern, base_color):
    line_color = _darker(base_color, 0.45)
    line_pen   = Pen(brush(line_color), 0.8)
    line_pen.Freeze()

    dg = DrawingGroup()

    bg = GeometryDrawing()
    bg.Brush    = brush(base_color)
    bg.Geometry = RectangleGeometry(WpfRect(0, 0, 8, 8))
    dg.Children.Add(bg)

    if pattern == 'diagonal':
        fg = GeometryDrawing(); fg.Pen = line_pen
        gg = GeometryGroup()
        gg.Children.Add(LineGeometry(WpfPoint(0, 8), WpfPoint(8, 0)))
        fg.Geometry = gg; dg.Children.Add(fg)

    elif pattern == 'crosshatch':
        fg = GeometryDrawing(); fg.Pen = line_pen
        gg = GeometryGroup()
        gg.Children.Add(LineGeometry(WpfPoint(0, 8), WpfPoint(8, 0)))
        gg.Children.Add(LineGeometry(WpfPoint(0, 0), WpfPoint(8, 8)))
        fg.Geometry = gg; dg.Children.Add(fg)

    elif pattern == 'dots':
        fg = GeometryDrawing()
        fg.Brush    = brush(line_color)
        fg.Geometry = EllipseGeometry(WpfPoint(4, 4), 1.0, 1.0)
        dg.Children.Add(fg)

    elif pattern == 'waves':
        fg = GeometryDrawing(); fg.Pen = line_pen
        gg = GeometryGroup()
        gg.Children.Add(LineGeometry(WpfPoint(0, 4), WpfPoint(4, 0)))
        gg.Children.Add(LineGeometry(WpfPoint(4, 8), WpfPoint(8, 4)))
        fg.Geometry = gg; dg.Children.Add(fg)

    # 'solid' → background only
    dg.Freeze()

    db = DrawingBrush()
    db.Drawing       = dg
    db.TileMode      = TileMode.Tile
    db.ViewportUnits = BrushMappingMode.Absolute
    db.ViewboxUnits  = BrushMappingMode.Absolute
    db.Viewbox       = WpfRect(0, 0, 8, 8)
    db.Viewport      = WpfRect(0, 0, 8, 8)
    db.Freeze()
    return db


# ── Small UI helpers ──────────────────────────────────────────────────────
def make_text(text, size=12, color=None, bold=False):
    t = TextBlock()
    t.Text              = text
    t.FontSize          = size
    t.Foreground        = brush(color if color else C_TEXT)
    t.VerticalAlignment = VerticalAlignment.Center
    if bold: t.FontWeight = FontWeights.SemiBold
    return t


def make_swatch(color, size=11):
    b = Border()
    b.Width             = size
    b.Height            = size
    b.Background        = brush(color)
    b.CornerRadius      = System.Windows.CornerRadius(2)
    b.BorderBrush       = brush(Color.FromArgb(80, 0x16, 0x16, 0x16))
    b.BorderThickness   = Thickness(1)
    b.Margin            = Thickness(0, 0, 5, 0)
    b.VerticalAlignment = VerticalAlignment.Center
    return b


def make_pill(children_list):
    """Semi-opaque dark pill — text always readable over hatch backgrounds."""
    pill = Border()
    pill.Background        = brush(C_PILL_BG)
    pill.CornerRadius      = System.Windows.CornerRadius(4)
    pill.Padding           = Thickness(6, 2, 6, 2)
    pill.VerticalAlignment = VerticalAlignment.Center
    pill.IsHitTestVisible  = False
    sp = StackPanel()
    sp.Orientation = Orientation.Horizontal
    for child in children_list:
        sp.Children.Add(child)
    pill.Child = sp
    return pill


# ╦ ╦╔═╗╔═╗
# ║║║╠═╝╠╣
# ╚╩╝╩  ╚   WPF Window
#====================================================================================================

class LayerPickerWindow(Window):

    def __init__(self, wall, layer_data_list):
        self.wall        = wall
        self.all_layers  = layer_data_list
        self.real_layers = [l for l in layer_data_list if not l.is_cb]
        self.phase       = 1    # 1 = split selection, 2 = host pick, 3 = rename
        self.host_key    = None
        self.confirmed   = [False]
        self.link_set    = set()   # "i,j" pairs of linked adjacent split layers
        # phase-3 state: group_key -> TextBox widget  (populated in _render_phase3)
        self._name_boxes = {}
        # cached auto-names per group key, built when entering phase 3
        self._auto_names = {}
        self.apply_to_all = [False]  # mutable container; [True] = all walls of type
        # phase-3 choice per group key: an existing WallType id, or None = new type
        self._type_choice = {}

        ws = [l.width for l in self.real_layers]
        self.min_t = min(ws) if ws else 0
        self.max_t = max(ws) if ws else 0

        self._tb_style = None        # TextBoxes use the theme's own TextBox style
        self._build_window()

    # ─────────────────────────────────────────────────────────────────────
    # Window shell
    # ─────────────────────────────────────────────────────────────────────
    def _build_window(self):
        self.Title                 = "Wall Peeler"
        self.Width                 = 560
        self.SizeToContent         = SizeToContent.Height
        self.WindowStartupLocation = WindowStartupLocation.CenterScreen
        bd.apply_theme(self)                  # shared Carbon brushes, styles and font
        self.ResizeMode            = System.Windows.ResizeMode.NoResize

        outer = StackPanel()
        outer.Margin = Thickness(16)

        # Title row
        title_row = Grid()
        title_row.Margin = Thickness(0, 0, 0, 4)
        title_row.ColumnDefinitions.Add(ColumnDefinition())
        auto_cd = ColumnDefinition(); auto_cd.Width = GridLength(1, GridUnitType.Auto)
        title_row.ColumnDefinitions.Add(auto_cd)

        title_lbl = make_text("Wall Peeler", 15, C_TEXT, bold=True)
        Grid.SetColumn(title_lbl, 0)
        title_row.Children.Add(title_lbl)

        self.phase_badge      = Border()
        self.phase_badge.CornerRadius      = System.Windows.CornerRadius(6)
        self.phase_badge.Padding           = Thickness(10, 3, 10, 3)
        self.phase_badge.VerticalAlignment = VerticalAlignment.Center
        self.phase_badge_text              = make_text("", 11)
        self.phase_badge.Child             = self.phase_badge_text
        Grid.SetColumn(self.phase_badge, 1)
        title_row.Children.Add(self.phase_badge)
        outer.Children.Add(title_row)

        self.instr_lbl             = make_text("", 12, C_SUBTEXT)
        self.instr_lbl.Margin      = Thickness(0, 0, 0, 10)
        self.instr_lbl.TextWrapping = System.Windows.TextWrapping.Wrap
        outer.Children.Add(self.instr_lbl)

        # Legend (hidden in phase 3)
        self.legend_panel = StackPanel()
        self.legend_panel.Orientation = Orientation.Horizontal
        self.legend_panel.Margin      = Thickness(0, 0, 0, 10)
        for col, txt in [
            (C_KEEP,                           "Keep"),
            (C_SPLIT_BORDER,                   "Split out"),
            (C_GROUP,                          "Grouped split"),
            (C_HOST_BORDER,                    "Host elements"),
        ]:
            item = StackPanel(); item.Orientation = Orientation.Horizontal
            item.Margin = Thickness(0, 0, 12, 0)
            dot = Border()
            dot.Width = 10; dot.Height = 10
            dot.Background = brush(col)
            dot.CornerRadius = System.Windows.CornerRadius(2)
            dot.Margin = Thickness(0, 0, 4, 0)
            dot.VerticalAlignment = VerticalAlignment.Center
            item.Children.Add(dot)
            item.Children.Add(make_text(txt, 11, C_SUBTEXT))
            self.legend_panel.Children.Add(item)
        outer.Children.Add(self.legend_panel)

        self.sec_lbl        = make_text("CROSS-SECTION — PLAN VIEW  (EXTERIOR → INTERIOR)", 10, C_MUTED)
        self.sec_lbl.Margin = Thickness(0, 0, 0, 6)
        outer.Children.Add(self.sec_lbl)

        # Scrollable canvas
        scroll = ScrollViewer()
        scroll.MaxHeight = 460
        scroll.VerticalScrollBarVisibility   = System.Windows.Controls.ScrollBarVisibility.Auto
        scroll.HorizontalScrollBarVisibility = System.Windows.Controls.ScrollBarVisibility.Disabled
        scroll.Margin = Thickness(0, 0, 0, 10)

        canvas_border = Border()
        canvas_border.Style        = self.FindResource("Card")
        canvas_border.Padding      = Thickness(10)

        self.layer_stack             = StackPanel()
        self.layer_stack.Orientation = Orientation.Vertical
        canvas_border.Child          = self.layer_stack
        scroll.Content               = canvas_border
        outer.Children.Add(scroll)

        # Info box
        self.info_border = Border()
        self.info_border.CornerRadius    = System.Windows.CornerRadius(6)
        self.info_border.Padding         = Thickness(10, 7, 10, 7)
        self.info_border.Margin          = Thickness(0, 0, 0, 12)
        self.info_border.BorderThickness = Thickness(0)
        self.info_lbl                    = make_text("", 12, C_SUBTEXT)
        self.info_lbl.TextWrapping       = System.Windows.TextWrapping.Wrap
        self.info_border.Child           = self.info_lbl
        outer.Children.Add(self.info_border)

        # Buttons
        btn_row = StackPanel()
        btn_row.Orientation         = Orientation.Horizontal
        btn_row.HorizontalAlignment = HorizontalAlignment.Right

        self.reset_btn   = self._make_btn("Reset",    self._on_reset,   accent=False)
        self.next_btn    = self._make_btn("Next  →",  self._on_next,    accent=True)
        self.confirm_btn = self._make_btn("Confirm",  self._on_confirm, accent=True)
        self.confirm_btn.Visibility = Visibility.Collapsed

        for b in [self.reset_btn, self.next_btn, self.confirm_btn]:
            btn_row.Children.Add(b)
        outer.Children.Add(btn_row)

        self.Content = outer
        self._refresh()

    def _make_btn(self, text, handler, accent=False):
        """Shared theme buttons (lib/bd_theme.xaml: Btn / AccentBtn)."""
        btn = Button()
        btn.Content   = text
        btn.Style     = self.FindResource("AccentBtn" if accent else "Btn")
        btn.MinWidth  = 80
        btn.Margin    = Thickness(8, 0, 0, 0)
        btn.Click    += handler
        return btn

    # ─────────────────────────────────────────────────────────────────────
    # Group / link helpers
    # ─────────────────────────────────────────────────────────────────────
    def _get_groups(self):
        """
        Ordered list of {type, indices} dicts.
        Linked adjacent split layers are merged (union-find).
        """
        split_indices = [ld.index for ld in self.real_layers if ld.is_split]
        parent = {i: i for i in split_indices}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            parent[find(a)] = find(b)

        for key in self.link_set:
            parts = key.split(',')
            a, b = int(parts[0]), int(parts[1])
            if a in parent and b in parent:
                union(a, b)

        groups          = []
        kept_buf        = []
        open_split_roots = {}

        for ld in self.real_layers:
            if ld.removed:
                # not built - and the kept layers either side no longer touch
                if kept_buf:
                    groups.append({'type': 'kept', 'indices': list(kept_buf)})
                    kept_buf = []
                continue
            if not ld.is_split:
                kept_buf.append(ld.index)
            else:
                if kept_buf:
                    groups.append({'type': 'kept', 'indices': list(kept_buf)})
                    kept_buf = []
                root = find(ld.index)
                if root in open_split_roots:
                    open_split_roots[root]['indices'].append(ld.index)
                else:
                    g = {'type': 'split', 'indices': [ld.index]}
                    groups.append(g)
                    open_split_roots[root] = g

        if kept_buf:
            groups.append({'type': 'kept', 'indices': list(kept_buf)})
        return groups

    def _group_key(self, group):
        return ','.join(str(i) for i in group['indices'])

    def _layer_by_index(self, idx):
        for ld in self.all_layers:
            if ld.index == idx:
                return ld
        return None

    def _get_link_zones(self):
        zones     = []
        split_set = set(ld.index for ld in self.real_layers if ld.is_split)
        for k in range(len(self.real_layers) - 1):
            a_ld = self.real_layers[k]
            b_ld = self.real_layers[k + 1]
            if a_ld.index in split_set and b_ld.index in split_set:
                key = '{},{}'.format(a_ld.index, b_ld.index)
                zones.append({'a': a_ld.index, 'b': b_ld.index,
                               'key': key, 'active': key in self.link_set})
        return zones

    def _auto_name_for_group(self, group):
        """Build the default type name for a group from its layers."""
        lyrs = [self._layer_by_index(i) for i in group['indices'] if self._layer_by_index(i)]
        parts = []
        for ld in lyrs:
            cm = '{:.1f}'.format(ld.width_cm).rstrip('0').rstrip('.')
            parts.append('{} ({}cm)'.format(ld.label, cm))
        name = ' - '.join(parts)
        return name[:100] + ('...' if len(name) > 100 else '')

    # ─────────────────────────────────────────────────────────────────────
    # Rendering dispatcher
    # ─────────────────────────────────────────────────────────────────────
    def _refresh(self):
        self.layer_stack.Children.Clear()
        if   self.phase == 1: self._render_phase1()
        elif self.phase == 2: self._render_phase2()
        else:                 self._render_phase3()
        self._refresh_header()

    # ─────────────────────────────────────────────────────────────────────
    # Phase 1 – split / link selection
    # ─────────────────────────────────────────────────────────────────────
    def _render_phase1(self):
        link_zones = self._get_link_zones()
        link_map   = {z['key']: z for z in link_zones}
        linked_top = set()
        linked_bot = set()
        for z in link_zones:
            if z['active']:
                linked_bot.add(z['a'])
                linked_top.add(z['b'])

        for ld in self.all_layers:
            if ld.is_cb:
                self.layer_stack.Children.Add(self._make_cb_divider())
                continue

            is_linked = ld.index in linked_top or ld.index in linked_bot
            row = self._make_p1_layer_row(ld, is_linked,
                                           ld.index in linked_top,
                                           ld.index in linked_bot)
            self.layer_stack.Children.Add(row)

            real_idx = self.real_layers.index(ld)
            if real_idx < len(self.real_layers) - 1:
                next_ld  = self.real_layers[real_idx + 1]
                zone_key = '{},{}'.format(ld.index, next_ld.index)
                zone     = link_map.get(zone_key)
                if zone:
                    self.layer_stack.Children.Add(self._make_link_connector(zone))
                else:
                    sp = Border(); sp.Height = 2
                    self.layer_stack.Children.Add(sp)

    def _make_cb_divider(self):
        row = Grid(); row.Height = 14; row.Margin = Thickness(0, 1, 0, 1)
        cd1 = ColumnDefinition()
        cd2 = ColumnDefinition(); cd2.Width = GridLength(1, GridUnitType.Auto)
        cd3 = ColumnDefinition()
        row.ColumnDefinitions.Add(cd1)
        row.ColumnDefinitions.Add(cd2)
        row.ColumnDefinitions.Add(cd3)

        def make_line():
            b = Border(); b.Height = 1; b.Background = brush(C_MUTED)
            b.VerticalAlignment = VerticalAlignment.Center; b.Opacity = 0.5
            return b

        # Zero-width rows are membranes - kept with the layer above them.
        lbl = make_text("Membrane (kept with layer above)", 9, C_MUTED); lbl.Margin = Thickness(6, 0, 6, 0)
        l1 = make_line(); l2 = make_line()
        Grid.SetColumn(l1, 0); Grid.SetColumn(lbl, 1); Grid.SetColumn(l2, 2)
        row.Children.Add(l1); row.Children.Add(lbl); row.Children.Add(l2)
        return row

    def _make_remove_button(self, ld):
        """The x at the right of a phase-1 row: removes the layer (not built,
        its space left empty), or brings a removed layer back."""
        b = Border()
        b.Width = 22; b.Height = 22
        b.CornerRadius = System.Windows.CornerRadius(4)
        b.Background = brush(C_PILL_BG)
        b.Margin = Thickness(0, 0, 6, 0)
        b.VerticalAlignment = VerticalAlignment.Center
        b.Cursor = System.Windows.Input.Cursors.Hand
        b.ToolTip = ("Bring this layer back" if ld.removed else
                     "Remove this layer - it is not built and its space stays empty")
        glyph = make_text(u"\uE7A7" if ld.removed else u"\uE711", 10, C_TEXT)
        glyph.FontFamily = System.Windows.Media.FontFamily("Segoe MDL2 Assets")
        glyph.HorizontalAlignment = HorizontalAlignment.Center
        b.Child = glyph

        def on_remove(s, e, _ld=ld):
            e.Handled = True
            if not _ld.removed:
                left = [l for l in self.real_layers if not l.removed and l is not _ld]
                if not left:
                    self.info_lbl.Text = "Keep at least one layer - a wall needs something to build."
                    return
                _ld.removed  = True
                _ld.is_split = False
                for k in [k for k in self.link_set if str(_ld.index) in k.split(',')]:
                    self.link_set.discard(k)
            else:
                _ld.removed = False
            self._refresh()

        b.MouseLeftButtonUp += on_remove
        return b

    def _make_removed_row(self, ld, clickable_x=True):
        """A removed layer: faded hatch, struck-through name."""
        h = layer_height(ld.width, self.min_t, self.max_t)
        outer = Border()
        outer.Height = h; outer.Margin = Thickness(0, 1, 0, 1)
        outer.CornerRadius = System.Windows.CornerRadius(5)
        outer.BorderThickness = Thickness(1); outer.BorderBrush = brush(C_MUTED)
        outer.ClipToBounds = True
        outer.Background = draw_hatch_brush(ld.pattern, ld.color)

        root = Grid()
        root.ColumnDefinitions.Add(ColumnDefinition())
        auto_cd = ColumnDefinition(); auto_cd.Width = GridLength(1, GridUnitType.Auto)
        root.ColumnDefinitions.Add(auto_cd)

        veil = Border(); veil.Background = brush(Color.FromArgb(200, C_BG.R, C_BG.G, C_BG.B))
        Grid.SetColumnSpan(veil, 2); root.Children.Add(veil)

        name = make_text(ld.label, 12, C_SUBTEXT, bold=True)
        name.TextDecorations = System.Windows.TextDecorations.Strikethrough
        pill = make_pill([
            make_swatch(ld.color),
            name,
            make_text(u"  removed - space left empty", 11, C_SUBTEXT),
            make_text("  {:.1f} cm".format(ld.width_cm), 11, C_SUBTEXT),
        ])
        pill.HorizontalAlignment = HorizontalAlignment.Right
        pill.Margin = Thickness(0, 0, 8, 0)
        Grid.SetColumn(pill, 0); root.Children.Add(pill)

        if clickable_x:
            x = self._make_remove_button(ld)
            Grid.SetColumn(x, 1); root.Children.Add(x)

        outer.Child = root
        return outer

    def _make_p1_layer_row(self, ld, is_linked, linked_top, linked_bot):
        if ld.removed:
            return self._make_removed_row(ld)
        h = layer_height(ld.width, self.min_t, self.max_t)

        if ld.is_split and is_linked: border_col = C_GROUP
        elif ld.is_split:              border_col = C_SPLIT_BORDER
        else:                          border_col = C_MUTED

        outer = Border()
        outer.Height = h; outer.Margin = Thickness(0, 1, 0, 1)
        outer.CornerRadius = System.Windows.CornerRadius(5)
        outer.BorderThickness = Thickness(2); outer.BorderBrush = brush(border_col)
        outer.Cursor = System.Windows.Input.Cursors.Hand; outer.ClipToBounds = True
        outer.Background = draw_hatch_brush(ld.pattern, ld.color)

        if   ld.is_split and is_linked: tint_col = Color.FromArgb(100, C_GROUP.R,    C_GROUP.G,    C_GROUP.B)
        elif ld.is_split:               tint_col = Color.FromArgb(90,  C_SPLIT_BG.R,  C_SPLIT_BG.G,  C_SPLIT_BG.B)
        else:                           tint_col = Color.FromArgb(0,   0,             0,             0)

        root = Grid()
        col_r = ColumnDefinition(); col_r.Width = GridLength(4)
        root.ColumnDefinitions.Add(col_r)
        root.ColumnDefinitions.Add(ColumnDefinition())
        col_x = ColumnDefinition(); col_x.Width = GridLength(1, GridUnitType.Auto)
        root.ColumnDefinitions.Add(col_x)

        if tint_col.A > 0:
            tint = Border(); tint.Background = brush(tint_col)
            Grid.SetColumnSpan(tint, 3); root.Children.Add(tint)

        if linked_top:
            tl = Border(); tl.Height = 2; tl.Background = brush(C_GROUP)
            tl.VerticalAlignment = VerticalAlignment.Top
            Grid.SetColumnSpan(tl, 3); root.Children.Add(tl)

        if linked_bot:
            bl = Border(); bl.Height = 2; bl.Background = brush(C_GROUP)
            bl.VerticalAlignment = VerticalAlignment.Bottom
            Grid.SetColumnSpan(bl, 3); root.Children.Add(bl)

        ribbon = Border()
        if   ld.is_split and is_linked: ribbon.Background = brush(C_GROUP)
        elif ld.is_split:               ribbon.Background = brush(C_SPLIT_BORDER)
        else:                           ribbon.Background = brush(Color.FromArgb(0, 0, 0, 0))
        ribbon.CornerRadius = System.Windows.CornerRadius(3, 0, 0, 3)
        Grid.SetColumn(ribbon, 0); root.Children.Add(ribbon)

        pill = make_pill([
            make_swatch(ld.color),
            make_text(ld.label, 12, C_TEXT, bold=True),
            make_text("  " + ld.func_label(), 11, C_SUBTEXT),
            make_text("  {:.1f} cm".format(ld.width_cm), 11, C_SUBTEXT),
        ])
        pill.HorizontalAlignment = HorizontalAlignment.Right
        pill.Margin = Thickness(0, 0, 8, 0)
        Grid.SetColumn(pill, 1); root.Children.Add(pill)

        x = self._make_remove_button(ld)
        Grid.SetColumn(x, 2); root.Children.Add(x)

        outer.Child = root

        def on_click(s, e, _ld=ld):
            _ld.is_split = not _ld.is_split
            if not _ld.is_split:
                to_rm = [k for k in self.link_set if str(_ld.index) in k.split(',')]
                for k in to_rm: self.link_set.discard(k)
            self._refresh()

        outer.MouseLeftButtonUp += on_click
        return outer

    def _make_link_connector(self, zone):
        is_active = zone['active']

        container = Grid(); container.Height = 20

        line = Border(); line.Width = 2
        line.Background = brush(C_GROUP if is_active else C_MUTED)
        line.HorizontalAlignment = HorizontalAlignment.Center; line.Opacity = 0.6
        container.Children.Add(line)

        btn_b = Border()
        btn_b.Width = 22; btn_b.Height = 22
        btn_b.CornerRadius = System.Windows.CornerRadius(6)
        btn_b.BorderThickness = Thickness(1.5)
        btn_b.HorizontalAlignment = HorizontalAlignment.Center
        btn_b.VerticalAlignment   = VerticalAlignment.Center
        btn_b.Cursor = System.Windows.Input.Cursors.Hand
        if is_active:
            btn_b.Background  = brush(Color.FromArgb(70, C_GROUP.R, C_GROUP.G, C_GROUP.B))
            btn_b.BorderBrush = brush(C_GROUP)
        else:
            btn_b.Background  = brush(C_SURFACE)
            btn_b.BorderBrush = brush(C_MUTED)

        icon = make_text(u"\uE71B", 11)              # Segoe MDL2 "Link" glyph (monochrome)
        icon.FontFamily = System.Windows.Media.FontFamily("Segoe MDL2 Assets")
        icon.HorizontalAlignment = HorizontalAlignment.Center
        icon.VerticalAlignment   = VerticalAlignment.Center
        btn_b.Child = icon
        container.Children.Add(btn_b)

        def on_link(s, e, _zone=zone):
            e.Handled = True
            if _zone['key'] in self.link_set: self.link_set.discard(_zone['key'])
            else:                             self.link_set.add(_zone['key'])
            self._refresh()

        btn_b.MouseLeftButtonUp += on_link
        return container

    # ─────────────────────────────────────────────────────────────────────
    # Phase 2 – host selection
    # ─────────────────────────────────────────────────────────────────────
    def _render_phase2(self):
        items = [(g['indices'][0], 'group', g) for g in self._get_groups()]
        items += [(ld.index, 'removed', ld) for ld in self.real_layers if ld.removed]
        items.sort(key=lambda it: it[0])
        for _, kind, obj in items:
            if kind == 'group':
                self.layer_stack.Children.Add(self._make_p2_row(obj))
            else:
                self.layer_stack.Children.Add(self._make_removed_row(obj, clickable_x=False))
            sp = Border(); sp.Height = 2
            self.layer_stack.Children.Add(sp)

    def _make_p2_row(self, group):
        key     = self._group_key(group)
        is_host = (self.host_key == key)
        lyrs    = [self._layer_by_index(i) for i in group['indices']
                   if self._layer_by_index(i)]
        if not lyrs: return Border()

        is_split_group  = (group['type'] == 'split')
        is_linked_group = is_split_group and len(lyrs) > 1
        total_w  = sum(l.width for l in lyrs)
        total_cm = UnitUtils.ConvertFromInternalUnits(total_w, UnitTypeId.Centimeters)

        def click_handler(s, e, _key=key):
            self.host_key = _key; self._refresh()

        if is_split_group and not is_linked_group:
            ld = lyrs[0]
            h  = layer_height(ld.width, self.min_t, self.max_t)
            outer = self._make_hatch_row_border(h, ld,
                        C_HOST_BORDER if is_host else C_SPLIT_BORDER,
                        C_HOST_BG     if is_host else C_SPLIT_BG)
            outer.MouseLeftButtonUp += click_handler
            return outer

        elif is_linked_group:
            border_col = C_HOST_BORDER if is_host else C_GROUP
            outer = Border()
            outer.Margin = Thickness(0, 1, 0, 1)
            outer.CornerRadius = System.Windows.CornerRadius(5)
            outer.BorderThickness = Thickness(2); outer.BorderBrush = brush(border_col)
            outer.Cursor = System.Windows.Input.Cursors.Hand; outer.ClipToBounds = True

            inner_stack = StackPanel(); inner_stack.Orientation = Orientation.Vertical
            for li, ld in enumerate(lyrs):
                h = layer_height(ld.width, self.min_t, self.max_t)
                seg = self._make_hatch_row_border(h, ld, border_col,
                          C_HOST_BG if is_host else C_GROUP,
                          margin=False)
                inner_stack.Children.Add(seg)
                if li < len(lyrs) - 1:
                    div = Border(); div.Height = 1
                    div.Background = brush(Color.FromArgb(120, border_col.R, border_col.G, border_col.B))
                    inner_stack.Children.Add(div)

            badge_txt = "Grouped — {} layers  ({:.1f} cm)".format(len(lyrs), total_cm)
            badge = make_pill([make_text(badge_txt, 10,
                                C_HOST_BORDER if is_host else C_GROUP, bold=True)])
            badge.HorizontalAlignment = HorizontalAlignment.Center
            badge.VerticalAlignment   = VerticalAlignment.Top
            badge.Margin = Thickness(0, 4, 0, 0)

            wrapper = Grid()
            wrapper.Children.Add(inner_stack); wrapper.Children.Add(badge)
            outer.Child = wrapper
            outer.MouseLeftButtonUp += click_handler
            return outer

        else:
            # Kept combined group – proportional segmented bar
            total_h = max(layer_height(l.width, self.min_t, self.max_t) for l in lyrs)
            if len(lyrs) > 1: total_h = min(int(total_h * 1.1) + 4, MAX_H + 16)

            outer = Border()
            outer.Height = total_h; outer.Margin = Thickness(0, 1, 0, 1)
            outer.CornerRadius = System.Windows.CornerRadius(5)
            outer.BorderThickness = Thickness(2)
            outer.BorderBrush = brush(C_HOST_BORDER if is_host else C_MUTED)
            outer.Cursor = System.Windows.Input.Cursors.Hand; outer.ClipToBounds = True

            seg_grid = Grid()
            for l in lyrs:
                cd = ColumnDefinition(); cd.Width = GridLength(l.width, GridUnitType.Star)
                seg_grid.ColumnDefinitions.Add(cd)
            for ci, l in enumerate(lyrs):
                seg = Border()
                seg.Background = draw_hatch_brush(l.pattern, l.color)
                if   ci == 0:             seg.CornerRadius = System.Windows.CornerRadius(3, 0, 0, 3)
                elif ci == len(lyrs) - 1: seg.CornerRadius = System.Windows.CornerRadius(0, 3, 3, 0)
                Grid.SetColumn(seg, ci); seg_grid.Children.Add(seg)

            if is_host:
                host_tint = Border()
                host_tint.Background = brush(Color.FromArgb(70, C_HOST_BG.R, C_HOST_BG.G, C_HOST_BG.B))
                Grid.SetColumnSpan(host_tint, max(len(lyrs), 1))
                seg_grid.Children.Add(host_tint)

            overlay = Grid()
            col_r = ColumnDefinition(); col_r.Width = GridLength(4)
            overlay.ColumnDefinitions.Add(col_r)
            overlay.ColumnDefinitions.Add(ColumnDefinition())

            ribbon = Border()
            ribbon.Background   = brush(C_HOST_BORDER if is_host else Color.FromArgb(0,0,0,0))
            ribbon.CornerRadius = System.Windows.CornerRadius(3, 0, 0, 3)
            Grid.SetColumn(ribbon, 0); overlay.Children.Add(ribbon)

            lbl_txt = "{} layers combined".format(len(lyrs)) if len(lyrs) > 1 else lyrs[0].label
            pill = make_pill([
                make_swatch(C_HOST_BORDER if is_host else C_MUTED),
                make_text(lbl_txt, 12, C_TEXT, bold=True),
                make_text("  {:.1f} cm".format(total_cm), 11, C_SUBTEXT),
            ])
            pill.HorizontalAlignment = HorizontalAlignment.Right
            pill.Margin = Thickness(0, 0, 8, 0)
            Grid.SetColumn(pill, 1); overlay.Children.Add(pill)

            root_grid = Grid()
            root_grid.Children.Add(seg_grid); root_grid.Children.Add(overlay)
            outer.Child = root_grid
            outer.MouseLeftButtonUp += click_handler
            return outer

    def _make_hatch_row_border(self, h, ld, border_col, tint_bg, margin=True):
        """Single-layer hatch row used in phase 2 and phase 3 previews."""
        outer = Border()
        outer.Height = h
        if margin: outer.Margin = Thickness(0, 1, 0, 1)
        outer.CornerRadius    = System.Windows.CornerRadius(5)
        outer.BorderThickness = Thickness(2); outer.BorderBrush = brush(border_col)
        outer.Cursor = System.Windows.Input.Cursors.Hand; outer.ClipToBounds = True
        outer.Background = draw_hatch_brush(ld.pattern, ld.color)

        root = Grid()
        col_r = ColumnDefinition(); col_r.Width = GridLength(4)
        root.ColumnDefinitions.Add(col_r)
        root.ColumnDefinitions.Add(ColumnDefinition())

        tint = Border()
        tint.Background = brush(Color.FromArgb(90, tint_bg.R, tint_bg.G, tint_bg.B))
        Grid.SetColumnSpan(tint, 2); root.Children.Add(tint)

        ribbon = Border(); ribbon.Background = brush(border_col)
        ribbon.CornerRadius = System.Windows.CornerRadius(3, 0, 0, 3)
        Grid.SetColumn(ribbon, 0); root.Children.Add(ribbon)

        pill = make_pill([
            make_swatch(ld.color),
            make_text(ld.label, 12, C_TEXT, bold=True),
            make_text("  " + ld.func_label(), 11, C_SUBTEXT),
            make_text("  {:.1f} cm".format(ld.width_cm), 11, C_SUBTEXT),
        ])
        pill.HorizontalAlignment = HorizontalAlignment.Right
        pill.Margin = Thickness(0, 0, 8, 0)
        Grid.SetColumn(pill, 1); root.Children.Add(pill)

        outer.Child = root
        return outer

    # ─────────────────────────────────────────────────────────────────────
    # Phase 3 – rename resulting walls
    # ─────────────────────────────────────────────────────────────────────
    def _render_phase3(self):
        """
        For each output group show:
          - a compact read-only hatch preview (same visual language as phases 1/2)
          - a host badge if this is the host group
          - a TextBox pre-filled with the auto-generated type name
        """
        self._name_boxes = {}

        # ── Scope toggle ─────────────────────────────────────────────────
        toggle_card = Border()
        toggle_card.Style           = self.FindResource("Card")
        toggle_card.Padding         = Thickness(10, 8, 10, 8)
        toggle_card.Margin          = Thickness(0, 0, 0, 10)

        toggle_inner = StackPanel()
        toggle_inner.Orientation = Orientation.Vertical

        scope_lbl        = make_text("Apply to", 11, C_SUBTEXT, bold=True)
        scope_lbl.Margin = Thickness(0, 0, 0, 6)
        toggle_inner.Children.Add(scope_lbl)

        opts_row             = StackPanel()
        opts_row.Orientation = Orientation.Horizontal

        def _make_scope_opt(label, is_active):
            b = Border()                          # same size / shape as the theme's Seg
            b.Height          = 30
            b.Padding         = Thickness(12, 0, 12, 0)
            b.CornerRadius    = System.Windows.CornerRadius(6)
            b.Cursor          = System.Windows.Input.Cursors.Hand
            b.Background      = brush(C_ACCENT  if is_active else C_CARD)
            b.BorderBrush     = brush(C_ACCENT  if is_active else C_MUTED)
            b.BorderThickness = Thickness(1)
            b.Margin          = Thickness(0, 0, 6, 0)
            b.Child           = make_text(label, 12,
                                          C_BG      if is_active else C_SUBTEXT,
                                          bold=is_active)
            return b

        is_all = self.apply_to_all[0]
        btn_single = _make_scope_opt("Selected wall only",    not is_all)
        btn_all    = _make_scope_opt("All walls of this type",    is_all)

        def on_scope_single(s, e):
            self.apply_to_all[0] = False
            self._refresh()

        def on_scope_all(s, e):
            self.apply_to_all[0] = True
            self._refresh()

        btn_single.MouseLeftButtonUp += on_scope_single
        btn_all.MouseLeftButtonUp    += on_scope_all

        opts_row.Children.Add(btn_single)
        opts_row.Children.Add(btn_all)
        toggle_inner.Children.Add(opts_row)
        toggle_card.Child = toggle_inner
        self.layer_stack.Children.Add(toggle_card)
        # ── end scope toggle ─────────────────────────────────────────────

        groups = self._get_groups()

        for gi, group in enumerate(groups):
            key     = self._group_key(group)
            is_host = (self.host_key == key)
            lyrs    = [self._layer_by_index(i) for i in group['indices']
                       if self._layer_by_index(i)]
            if not lyrs: continue

            is_split_group = (group['type'] == 'split')
            total_w  = sum(l.width for l in lyrs)
            total_cm = UnitUtils.ConvertFromInternalUnits(total_w, UnitTypeId.Centimeters)

            # Outer card for this group
            card = Border()
            card.Background     = brush(C_SURFACE)
            card.CornerRadius   = System.Windows.CornerRadius(8)
            card.Padding        = Thickness(10, 8, 10, 10)
            card.Margin         = Thickness(0, 0, 0, 8)
            card.BorderThickness = Thickness(1)
            if is_host:
                card.BorderBrush = brush(C_HOST_BORDER)
            elif is_split_group and len(lyrs) > 1:
                card.BorderBrush = brush(C_GROUP)
            elif is_split_group:
                card.BorderBrush = brush(C_SPLIT_BORDER)
            else:
                card.BorderBrush = brush(C_MUTED)

            card_inner = StackPanel(); card_inner.Orientation = Orientation.Vertical

            # ── header row: label + host badge ──
            hdr = Grid()
            hdr.Margin = Thickness(0, 0, 0, 6)
            hdr.ColumnDefinitions.Add(ColumnDefinition())
            auto_c = ColumnDefinition(); auto_c.Width = GridLength(1, GridUnitType.Auto)
            hdr.ColumnDefinitions.Add(auto_c)

            if is_split_group and len(lyrs) > 1:
                grp_txt = "Grouped wall  ({} layers, {:.1f} cm)".format(len(lyrs), total_cm)
                grp_col = C_GROUP
            elif is_split_group:
                grp_txt = "Split wall  ({:.1f} cm)".format(total_cm)
                grp_col = C_SPLIT_BORDER
            else:
                grp_txt = "Combined wall  ({} layer{}, {:.1f} cm)".format(
                    len(lyrs), 's' if len(lyrs) != 1 else '', total_cm)
                grp_col = C_SUBTEXT

            grp_lbl = make_text(grp_txt, 11, grp_col, bold=True)
            Grid.SetColumn(grp_lbl, 0); hdr.Children.Add(grp_lbl)

            if is_host:
                host_badge = Border()
                host_badge.Background   = brush(Color.FromArgb(60, C_HOST_BG.R, C_HOST_BG.G, C_HOST_BG.B))
                host_badge.BorderBrush  = brush(C_HOST_BORDER)
                host_badge.BorderThickness = Thickness(1)
                host_badge.CornerRadius = System.Windows.CornerRadius(6)
                host_badge.Padding      = Thickness(8, 2, 8, 2)
                host_badge.VerticalAlignment = VerticalAlignment.Center
                host_badge_txt = make_text(u"\u2693 Host", 10, C_HOST_BORDER, bold=True)
                host_badge.Child = host_badge_txt
                Grid.SetColumn(host_badge, 1); hdr.Children.Add(host_badge)

            card_inner.Children.Add(hdr)

            # ── compact hatch preview ──
            if len(lyrs) == 1:
                ld = lyrs[0]
                h  = max(layer_height(ld.width, self.min_t, self.max_t), MIN_H)
                border_col = C_HOST_BORDER if is_host else (C_SPLIT_BORDER if is_split_group else C_MUTED)
                tint_bg    = C_HOST_BG     if is_host else (C_SPLIT_BG     if is_split_group else C_CARD)
                preview = self._make_hatch_row_border(h, ld, border_col, tint_bg, margin=False)
                preview.Cursor = System.Windows.Input.Cursors.Arrow
                preview.Margin = Thickness(0, 0, 0, 8)
                card_inner.Children.Add(preview)
            else:
                # Horizontal segmented preview strip
                strip_h = 36
                border_col = C_HOST_BORDER if is_host else (C_GROUP if is_split_group else C_MUTED)

                strip_outer = Border()
                strip_outer.Height = strip_h
                strip_outer.CornerRadius = System.Windows.CornerRadius(4)
                strip_outer.BorderThickness = Thickness(2); strip_outer.BorderBrush = brush(border_col)
                strip_outer.ClipToBounds = True; strip_outer.Margin = Thickness(0, 0, 0, 8)

                seg_grid = Grid()
                for l in lyrs:
                    cd = ColumnDefinition(); cd.Width = GridLength(l.width, GridUnitType.Star)
                    seg_grid.ColumnDefinitions.Add(cd)
                for ci, l in enumerate(lyrs):
                    seg = Border(); seg.Background = draw_hatch_brush(l.pattern, l.color)
                    Grid.SetColumn(seg, ci); seg_grid.Children.Add(seg)

                # Label overlay
                lbl_overlay = StackPanel()
                lbl_overlay.Orientation = Orientation.Horizontal
                lbl_overlay.VerticalAlignment = VerticalAlignment.Center
                lbl_overlay.Margin = Thickness(8, 0, 8, 0)
                lbl_overlay.IsHitTestVisible = False

                for l in lyrs:
                    lbl_overlay.Children.Add(make_swatch(l.color, 9))

                total_lbl_txt = "{} layers  |  {:.1f} cm total".format(len(lyrs), total_cm)
                lbl_overlay.Children.Add(make_pill([make_text(total_lbl_txt, 10, C_TEXT)]))

                strip_root = Grid()
                strip_root.Children.Add(seg_grid); strip_root.Children.Add(lbl_overlay)
                strip_outer.Child = strip_root
                card_inner.Children.Add(strip_outer)

            # ── name label + TextBox ──
            name_lbl = make_text("Wall Type Name", 11, C_SUBTEXT)
            name_lbl.Margin = Thickness(0, 0, 0, 4)
            card_inner.Children.Add(name_lbl)

            auto_name = self._auto_names.get(key, self._auto_name_for_group(group))
            self._auto_names[key] = auto_name

            name_row = Grid()
            name_row.ColumnDefinitions.Add(ColumnDefinition())
            cb_cd = ColumnDefinition(); cb_cd.Width = GridLength(250)
            name_row.ColumnDefinitions.Add(cb_cd)

            tb = TextBox()
            tb.Text                    = auto_name
            tb.AcceptsReturn           = False
            tb.VerticalContentAlignment = VerticalAlignment.Center
            if self._tb_style: tb.Style = self._tb_style
            tb.Margin = Thickness(0)

            def on_name(s, e, _key=key):
                # keep what was typed when the screen is redrawn
                self._auto_names[_key] = s.Text
            tb.TextChanged += on_name
            self._name_boxes[key] = tb
            Grid.SetColumn(tb, 0); name_row.Children.Add(tb)

            combo = self._make_type_combo(key, total_w, tb)
            Grid.SetColumn(combo, 1); name_row.Children.Add(combo)
            card_inner.Children.Add(name_row)

            card.Child = card_inner
            self.layer_stack.Children.Add(card)

    def _make_type_combo(self, key, width_ft, name_box):
        """New type (the name on the left), or an existing wall type whose total
        thickness matches this wall exactly - whatever its layers."""
        combo = ComboBox()
        combo.Height = 30
        combo.Margin = Thickness(8, 0, 0, 0)
        combo.VerticalContentAlignment = VerticalAlignment.Center
        # plain ComboBoxes keep the light Windows look: black text
        combo.Foreground = brush(Color.FromRgb(0, 0, 0))
        combo.ToolTip = "Use the name on the left for a new type, or pick an existing type of the same thickness"

        first = ComboBoxItem()
        first.Content = u"New type (name on the left)"
        first.Tag = None
        combo.Items.Add(first)
        selected = first
        chosen = self._type_choice.get(key)
        for name, tid, w in EXISTING_TYPES:
            if abs(w - width_ft) > SAME_WIDTH:
                continue
            item = ComboBoxItem()
            item.Content = name
            item.Tag = tid
            combo.Items.Add(item)
            if chosen is not None and tid == chosen:
                selected = item
        if combo.Items.Count == 1:
            first.Content = u"New type (no existing type is this thick)"
        combo.SelectedItem = selected
        name_box.IsEnabled = selected.Tag is None

        def on_pick(s, e, _key=key, _box=name_box):
            item = s.SelectedItem
            tid = item.Tag if item is not None else None
            self._type_choice[_key] = tid
            _box.IsEnabled = tid is None
        combo.SelectionChanged += on_pick
        return combo

    # ─────────────────────────────────────────────────────────────────────
    # Header / info refresh
    # ─────────────────────────────────────────────────────────────────────
    def _refresh_header(self):
        split_count = sum(1 for l in self.real_layers if l.is_split)

        if self.phase == 1:
            self.phase_badge.Background      = brush(C_SURFACE)
            self.phase_badge_text.Text       = "Phase 1 — select layers to split"
            self.phase_badge_text.Foreground = brush(C_BADGE_1)
            self.instr_lbl.Text = (
                "Click layers to mark them for splitting. Make sure to select all layers \neven the layers you don't intend to split"
                u"\nWhen two adjacent split layers appear, use the \U0001F517 connector to group them into one wall."
                u"\nClick the x on a layer to remove it: it is not built and its space stays empty."
            )
            self.legend_panel.Visibility = Visibility.Visible
            self.sec_lbl.Visibility      = Visibility.Visible
            self.next_btn.Visibility     = Visibility.Visible
            self.confirm_btn.Visibility  = Visibility.Collapsed
            self.next_btn.Content        = u"Next  \u2192"
            removed_count = sum(1 for l in self.real_layers if l.removed)
            self.next_btn.IsEnabled      = split_count > 0 or removed_count > 0

            self.info_border.Background = brush(C_SURFACE)
            self.info_lbl.Foreground    = brush(C_SUBTEXT)
            if split_count == 0 and removed_count:
                self.info_lbl.Text = u"{} layer{} removed \u2192 {} output wall{}.".format(
                    removed_count, 's' if removed_count != 1 else '',
                    len(self._get_groups()), 's' if len(self._get_groups()) != 1 else '')
            elif split_count == 0:
                self.info_lbl.Text = "No layers selected — all layers will be kept as one wall."
            else:
                groups  = [g for g in self._get_groups() if g['type'] == 'split']
                linked  = [g for g in groups if len(g['indices']) > 1]
                msg = u"{} layer{} \u2192 {} output wall{}.".format(
                    split_count, 's' if split_count != 1 else '',
                    len(groups),  's' if len(groups)  != 1 else '')
                if linked:
                    msg += "  {} linked group{}.".format(
                        len(linked), 's' if len(linked) != 1 else '')
                if removed_count:
                    msg += "  {} removed.".format(removed_count)
                self.info_lbl.Text = msg

        elif self.phase == 2:
            self.phase_badge.Background      = brush(C_SURFACE)
            self.phase_badge_text.Text       = "Phase 2 — pick the host layer"
            self.phase_badge_text.Foreground = brush(C_BADGE_2)
            self.instr_lbl.Text = (
                "Click any wall to designate it as the host for doors, windows, and openings."
            )
            self.legend_panel.Visibility = Visibility.Collapsed
            self.sec_lbl.Visibility      = Visibility.Visible
            self.next_btn.Visibility     = Visibility.Visible
            self.confirm_btn.Visibility  = Visibility.Collapsed
            self.next_btn.Content        = u"Next  \u2192"
            self.next_btn.IsEnabled      = self.host_key is not None

            self.info_border.Background = brush(C_BG)
            self.info_lbl.Foreground    = brush(C_SUBTEXT)
            if not self.host_key:
                self.info_lbl.Text = "No host selected yet."
            else:
                groups = self._get_groups()
                g = next((x for x in groups if self._group_key(x) == self.host_key), None)
                if g:
                    lyrs = [self._layer_by_index(i) for i in g['indices'] if self._layer_by_index(i)]
                    total = UnitUtils.ConvertFromInternalUnits(
                        sum(l.width for l in lyrs), UnitTypeId.Centimeters)
                    if   g['type'] == 'split' and len(lyrs) > 1:
                        self.info_lbl.Text = "Host: grouped wall ({} linked layers, {:.1f} cm).".format(len(lyrs), total)
                    elif g['type'] == 'split':
                        self.info_lbl.Text = 'Host: "{}" ({}).'.format(lyrs[0].label, lyrs[0].func_label())
                    elif len(lyrs) > 1:
                        self.info_lbl.Text = "Host: combined kept wall ({} layers, {:.1f} cm).".format(len(lyrs), total)
                    else:
                        self.info_lbl.Text = 'Host: "{}" ({}).'.format(lyrs[0].label, lyrs[0].func_label())

        else:  # phase 3
            self.phase_badge.Background      = brush(C_SURFACE)
            self.phase_badge_text.Text       = "Phase 3 — name resulting walls"
            self.phase_badge_text.Foreground = brush(C_ACCENT)
            self.instr_lbl.Text = (
                "Edit the wall type name for each resulting wall. "
                "Names must be unique. Press Confirm to create the walls."
            )
            self.legend_panel.Visibility = Visibility.Collapsed
            self.sec_lbl.Visibility      = Visibility.Collapsed
            self.next_btn.Visibility     = Visibility.Collapsed
            self.confirm_btn.Visibility  = Visibility.Visible
            self.confirm_btn.IsEnabled   = True

            self.info_border.Background = brush(C_SURFACE)
            self.info_lbl.Foreground    = brush(C_SUBTEXT)
            groups = self._get_groups()
            self.info_lbl.Text = (
                "{} wall{} will be created. Edit names above, then click Confirm.".format(
                    len(groups), 's' if len(groups) != 1 else '')
            )

    # ─────────────────────────────────────────────────────────────────────
    # Button handlers
    # ─────────────────────────────────────────────────────────────────────
    def _on_reset(self, s, e):
        for ld in self.real_layers:
            ld.is_split = False
            ld.removed  = False
        self.link_set.clear()
        self._type_choice.clear()
        self.phase    = 1
        self.host_key = None
        self._name_boxes.clear()
        self._auto_names.clear()
        self._refresh()

    def _on_next(self, s, e):
        if self.phase == 1:
            self.phase    = 2
            self.host_key = None
        elif self.phase == 2:
            # Pre-populate auto-names when entering phase 3
            for group in self._get_groups():
                key = self._group_key(group)
                if key not in self._auto_names:
                    self._auto_names[key] = self._auto_name_for_group(group)
            self.phase = 3
        self._refresh()

    def _on_confirm(self, s, e):
        # Several resulting walls may share a name:
        #   - identical layers  -> fine, they simply share one wall type
        #   - different layers  -> ask first; if the user goes on, each extra
        #     layer build gets a numbered name ("Name 2") so no wall ends up
        #     with the wrong layers.
        # Names matching an EXISTING project type are fine - that type is
        # reused on purpose (see make_wall_type_for_group).
        groups, _, name_map, _, type_choice = self.get_result()
        by_name = {}
        for group in groups:
            key = self._group_key(group)
            if type_choice.get(key) is not None:
                continue                  # an existing type is used as it is
            nm  = name_map.get(key, u'')
            lds = [self._layer_by_index(i) for i in group['indices']]
            sig = layer_signature(full_group_layers([ld for ld in lds if ld]))
            by_name.setdefault(nm.lower(), (nm, set()))[1].add(sig)
        clashes = sorted(nm for nm, sigs in by_name.values() if len(sigs) > 1)
        if clashes:
            choice = bd.choose_option(
                u"These names are used for walls with DIFFERENT layers:\n\n"
                + u"\n".join(u"  - " + nm for nm in clashes),
                u"Wall Peeler",
                [(u"Continue",
                  u"Each different layer build gets a numbered name, "
                  u"e.g. \"{} 2\"".format(clashes[0])),
                 (u"Go back and rename", u"Return to the window")],
                heading=u"Same name, different layers")
            if choice != u"Continue":
                return
        self.confirmed[0] = True
        self.Close()

    # ─────────────────────────────────────────────────────────────────────
    # Result
    # ─────────────────────────────────────────────────────────────────────
    def get_result(self):
        groups = self._get_groups()
        name_map = {}
        for group in groups:
            key = self._group_key(group)
            tb = self._name_boxes.get(key)
            typed = clean_type_name(tb.Text) if tb else u''
            if typed:
                name_map[key] = typed
            else:
                name_map[key] = self._auto_names.get(key, self._auto_name_for_group(group))
        type_choice = dict((self._group_key(g), self._type_choice.get(self._group_key(g)))
                           for g in groups)
        return groups, self.host_key, name_map, self.apply_to_all[0], type_choice


# ╦ ╦╔═╗╦  ╦     ╔═╗╔═╗╦  ╦╦╔╦╗
# ║║║╠═╣║  ║     ╚═╗╠═╝║  ║ ║
# ╚╩╝╩ ╩╩═╝╩═╝  ╚═╝╩  ╩═╝╩ ╩
#====================================================================================================

def pick_wall():
    class WallFilter(ISelectionFilter):
        def AllowElement(self, elem):
            # Class check instead of the category name: works in every Revit
            # language, and rules out in-place walls (FamilyInstance, no
            # WallType). Only Basic walls have a layered compound structure -
            # curtain and stacked walls return None and cannot be peeled.
            if not isinstance(elem, Wall):
                return False
            try:
                return (elem.WallType.Kind == WallKind.Basic and
                        elem.WallType.GetCompoundStructure() is not None)
            except Exception:
                return False
        def AllowReference(self, ref, point):
            return False
    try:
        ref = uidoc.Selection.PickObject(ObjectType.Element, WallFilter(), "Select Wall to Peel")
        return doc.GetElement(ref)
    except:
        bd.alert("No wall selected. Exiting.", u"Wall Peeler", exit=True)


def build_layer_data(wall):
    raw = wall.WallType.GetCompoundStructure().GetLayers()
    result = []
    for i, layer in enumerate(raw):
        ld       = LayerData(i, layer, doc)
        ld.is_cb = (layer.Width == 0)
        result.append(ld)
    return result


def get_wall_type_by_name(name):
    rvt_year = int(app.VersionNumber)
    pvp      = ParameterValueProvider(ElementId(BuiltInParameter.ALL_MODEL_TYPE_NAME))
    cond     = FilterStringEquals()
    rule     = FilterStringRule(pvp, cond, name, True) if rvt_year < 2022 \
          else FilterStringRule(pvp, cond, name)
    return FilteredElementCollector(doc).OfClass(WallType) \
               .WherePasses(ElementParameterFilter(rule)).FirstElement()


def make_wall_type_for_group(base_wall_type, group_layers, type_name):
    """
    Get an existing WallType by name, or create a new one.

    A name match alone is NOT enough. If a type with this name already exists
    but its thickness does not match the group, reusing it would give the new
    wall a different width than the centreline maths assumed - the wall would
    land in the wrong place. In that case a disambiguated name is used instead.
    """
    expected = sum(ld.width for ld in group_layers)
    full     = full_group_layers(group_layers)
    sig      = layer_signature(full)

    # Same name already used earlier in THIS run (another group, or the same
    # group on another wall when applying to all): reuse that type only when
    # the layers are identical. Otherwise the user was warned in the window -
    # give this layer build the next free numbered name.
    made = types_this_run.setdefault(type_name.lower(), [])
    for made_sig, made_type in made:
        if made_sig == sig:
            return made_type
    if made:
        requested = type_name
        counter = len(made) + 1
        while True:
            type_name = u'{} {}'.format(requested, counter)
            if get_wall_type_by_name(type_name) is None:
                break
            counter += 1
        renamed_types.append(u'{} -> {}'.format(requested, type_name))
        new_type = _create_wall_type(base_wall_type, group_layers, full,
                                     type_name)
        made.append((sig, new_type))
        return new_type

    result = _get_or_create_by_name(base_wall_type, group_layers, full,
                                    type_name, expected)
    made.append((sig, result))
    return result


def _get_or_create_by_name(base_wall_type, group_layers, full, type_name,
                           expected):
    """Existing project type with this name and thickness is reused (on
    purpose); a name taken with another thickness gets '(NNNmm)' added."""
    existing = get_wall_type_by_name(type_name)
    if existing:
        cs = existing.GetCompoundStructure()
        if cs is not None and abs(cs.GetWidth() - expected) < TOL:
            return existing
        # Name collision with a different thickness - disambiguate.
        # Parentheses, not [ ]: ElementType.Duplicate rejects { } [ ] | ; < > ? ` ~
        mm = UnitUtils.ConvertFromInternalUnits(expected, UnitTypeId.Millimeters)
        base_name = u'{} ({:.0f}mm)'.format(type_name, mm)
        type_name = base_name
        counter = 2
        while True:
            again = get_wall_type_by_name(type_name)
            if again is None:
                break                      # free name - create below
            cs2 = again.GetCompoundStructure()
            if cs2 is not None and abs(cs2.GetWidth() - expected) < TOL:
                return again               # same name + thickness - reuse
            type_name = u'{} {}'.format(base_name, counter)
            counter += 1

    return _create_wall_type(base_wall_type, group_layers, full, type_name)


def _create_wall_type(base_wall_type, group_layers, full, type_name):
    new_type = base_wall_type.Duplicate(type_name)

    # Membranes have zero width, so they never appear in group_layers (those
    # drive the geometry). 'full' puts back the ones assigned to this group so
    # the new type keeps its vapour barriers etc. If Revit refuses the
    # structure with them, fall back to the plain layers and report it.
    try:
        new_type.SetCompoundStructure(
            CompoundStructure.CreateSimpleCompoundStructure(
                [ld.layer for ld in full]))
    except Exception:
        new_type.SetCompoundStructure(
            CompoundStructure.CreateSimpleCompoundStructure(
                [ld.layer for ld in group_layers]))
        for m in full:
            if m.layer.Width == 0:
                dropped_membranes.append(u'{} -> {}'.format(m.mat_name, type_name))
    return new_type


# ║║║║╚═╗║╣ ╠╦╝ ║ ╚═╗
# ╩╝╚╝╚═╝╚═╝╩╚═ ╩ ╚═╝  HOSTED ELEMENTS  (doors / windows / openings)
#====================================================================================================
#
#  WHY THIS SECTION EXISTS
#  -----------------------
#  v5 handled hosted elements with two lines of code and both were wrong:
#
#    1) get_hosted_elements() used wall.GetDependentElements(None), which
#       returns EVERY dependent - sketches, analytical members, wall sweeps,
#       tags, dimensions - not just the wall's inserts. Deleting all of them
#       destroyed unrelated data and still never proved the real doors were
#       caught.
#
#    2) duplicate_wall() took new_ids[0] as "the copied wall". When a wall
#       carries inserts, CopyElements returns the copied inserts in that same
#       collection and the wall is NOT guaranteed to be first, so the script
#       could silently start treating a door as if it were the new wall.
#
#    3) The host wall was repositioned with `Location.Curve = new_crv`. That
#       REDEFINES the wall rather than moving it: Revit rebuilds the wall body
#       on the new curve but leaves every insert at its old model coordinates.
#       The door then no longer intersects its host, which is exactly the
#       "cannot cut its host / delete the element?" warning, and on screen the
#       door is left floating beside the wall.
#
#  The functions below replace all of that with an explicit capture -> move ->
#  verify -> rebuild pipeline, so the inserts land correctly whether Revit
#  drags them along, leaves them behind, or never copies them at all.


def _bip(name):
    """BuiltInParameter lookup that tolerates version-to-version renames."""
    return getattr(BuiltInParameter, name, None)


# Parameters that must NOT be copied onto a rebuilt insert: they are set by
# the placement itself, or they fight with the ones that are.
PARAM_SKIP = set(p for p in [
    _bip('INSTANCE_HEAD_HEIGHT_PARAM'),      # derived from sill height
    _bip('FAMILY_LEVEL_PARAM'),
    _bip('SCHEDULE_LEVEL_PARAM'),
    _bip('FAMILY_BASE_LEVEL_PARAM'),
    _bip('INSTANCE_FREE_HOST_PARAM'),
    _bip('INSTANCE_FREE_HOST_OFFSET_PARAM'),
    _bip('ELEM_FAMILY_PARAM'),
    _bip('ELEM_TYPE_PARAM'),
    _bip('ELEM_FAMILY_AND_TYPE_PARAM'),
    _bip('HOST_ID_PARAM'),
] if p is not None)


def _host_id_value(el):
    """Id value of the element this element is hosted BY, or None."""
    try:
        h = el.Host
    except Exception:
        return None
    if h is None:
        return None
    try:
        return get_id_value(h.Id)
    except Exception:
        return None


def get_hosted_inserts(wall):
    """
    Elements genuinely hosted BY this wall - doors, windows, rectangular
    openings, shafts cutting it, and face-hosted families.

    Wall.FindInserts is the documented way to ask a wall for its inserts.
    Every candidate is then re-checked against .Host so a coincident wall
    (there are several while the split runs) can never donate its doors to
    the wrong copy.
    """
    out  = []
    seen = set()
    wid  = get_id_value(wall.Id)

    def _add(el):
        if el is None:
            return
        try:
            k = get_id_value(el.Id)
        except Exception:
            return
        if k in seen or k == wid:
            return
        if _host_id_value(el) != wid:
            return
        seen.add(k)
        out.append(el)

    try:
        # addRectOpenings, includeShadows, includeEmbeddedWalls, includeSharedEmbeddedInserts
        for eid in wall.FindInserts(True, False, True, True):
            _add(doc.GetElement(eid))
    except Exception:
        pass

    # Face-hosted families (lights, panels, casework) are not "inserts" and
    # never come back from FindInserts, but they are still hosted by the wall.
    try:
        for eid in wall.GetDependentElements(ElementClassFilter(FamilyInstance)):
            _add(doc.GetElement(eid))
    except Exception:
        pass

    return out


def capture_writable_params(el):
    """Snapshot every writable instance parameter so a rebuild loses nothing."""
    out = []
    for p in el.Parameters:
        try:
            if p.IsReadOnly:
                continue
            d = p.Definition
            if d is None:
                continue
            bip = None
            try:
                if isinstance(d, InternalDefinition):
                    b = d.BuiltInParameter
                    if b != BuiltInParameter.INVALID:
                        bip = b
            except Exception:
                bip = None
            if bip is not None and bip in PARAM_SKIP:
                continue

            st = p.StorageType
            if st == StorageType.Double:
                val = p.AsDouble()
            elif st == StorageType.Integer:
                val = p.AsInteger()
            elif st == StorageType.String:
                val = p.AsString()
            elif st == StorageType.ElementId:
                val = p.AsElementId()
            else:
                continue
            if val is None:
                continue
            out.append((bip, d.Name, val))
        except Exception:
            continue
    return out


def apply_captured_params(state, el):
    for bip, name, val in state.params:
        p = None
        if bip is not None:
            try:
                p = el.get_Parameter(bip)
            except Exception:
                p = None
        if p is None:
            try:
                p = el.LookupParameter(name)
            except Exception:
                p = None
        if p is None:
            continue
        try:
            if not p.IsReadOnly:
                p.Set(val)
        except Exception:
            pass


class InsertState(object):
    """
    Everything needed to put one hosted element back exactly where it was,
    captured BEFORE anything in the model moves.
    """
    def __init__(self, el, with_params=True):
        self.id         = el.Id
        self.is_opening = isinstance(el, Opening)
        self.symbol_id  = None
        self.level_id   = None
        self.point      = None
        self.bb_min     = None
        self.bb_max     = None
        self.facing     = None
        self.hand       = None
        self.params     = []
        self.name       = 'Id {}'.format(get_id_value(el.Id))

        try:
            cat = el.Category.Name if el.Category is not None else 'Element'
            self.name = '{} : {}'.format(cat, el.Name)
        except Exception:
            pass

        loc = el.Location
        if isinstance(loc, LocationPoint):
            self.point = loc.Point

        if isinstance(el, FamilyInstance):
            try:
                self.symbol_id = el.Symbol.Id
            except Exception:
                pass
            try:
                self.facing = el.FacingOrientation
                self.hand   = el.HandOrientation
            except Exception:
                pass
            try:
                lid = el.LevelId
                if lid is not None and \
                   get_id_value(lid) != get_id_value(ElementId.InvalidElementId):
                    self.level_id = lid
            except Exception:
                pass
            if with_params:
                self.params = capture_writable_params(el)

        # Openings have no LocationPoint - fall back to the bounding box so the
        # element still has a reference point to be matched and moved by.
        bb = None
        if self.point is None or self.is_opening:
            try:
                bb = el.get_BoundingBox(None)
            except Exception:
                bb = None
        if bb is not None:
            self.bb_min = bb.Min
            self.bb_max = bb.Max
            if self.point is None:
                self.point = bb.Min.Add(bb.Max).Multiply(0.5)


def capture_inserts(wall, with_params=True):
    states = []
    for el in get_hosted_inserts(wall):
        try:
            states.append(InsertState(el, with_params))
        except Exception:
            pass
    return states


def delete_hosted_inserts(wall):
    """Strip inserts from a non-host wall copy - and ONLY from that copy."""
    doc.Regenerate()          # a fresh copy will not report its inserts before this
    for el in get_hosted_inserts(wall):
        if isinstance(el, Wall):
            continue                      # embedded curtain wall - leave alone
        try:
            doc.Delete(el.Id)
        except Exception:
            pass


def duplicate_wall(wall):
    """
    Copy the wall in place and return the COPIED WALL.

    CopyElements returns the copied inserts alongside the copied wall, so the
    collection is scanned for the Wall instead of trusting index 0 (the v5
    bug). Inserts are handled by the caller, not here.
    """
    new_ids = list(ElementTransformUtils.CopyElements(
        doc, List[ElementId]([wall.Id]), XYZ(0, 0, 0)))

    for nid in new_ids:
        el = doc.GetElement(nid)
        if isinstance(el, Wall):
            return el
    if new_ids:
        return doc.GetElement(new_ids[0])
    return None


def match_copied_inserts(new_wall, orig_states):
    """
    Pair each insert of the fresh copy with the original it came from.

    The copy is made with a zero translation, so a copied insert sits exactly
    on top of its source: family symbol + location point is a safe key.
    Returns a list of (original_state, copied_state_or_None). A None partner
    means Revit did not copy that insert at all - it will be rebuilt.
    """
    doc.Regenerate()          # a fresh copy will not report its inserts before this
    copies = capture_inserts(new_wall, with_params=False)
    used   = set()
    pairs  = []

    for st in orig_states:
        match = None
        for c in copies:
            k = get_id_value(c.id)
            if k in used:
                continue
            s1 = get_id_value(st.symbol_id) if st.symbol_id is not None else None
            s2 = get_id_value(c.symbol_id)  if c.symbol_id  is not None else None
            if s1 != s2:
                continue
            if st.point is not None and c.point is not None:
                if st.point.DistanceTo(c.point) > MATCH_TOL:
                    continue
            match = c
            used.add(k)
            break
        pairs.append((st, match))
    return pairs


def restore_orientation(el, state):
    """Re-apply the original swing / hand after a copy, flip or rebuild."""
    try:
        if state.facing is not None:
            f = el.FacingOrientation
            if f is not None and f.DotProduct(state.facing) < 0:
                el.flipFacing()
                doc.Regenerate()
        if state.hand is not None:
            h = el.HandOrientation
            if h is not None and h.DotProduct(state.hand) < 0:
                el.flipHand()
                doc.Regenerate()
    except Exception:
        pass


def reposition_insert(el, host_id, state, shift):
    """
    Bring one surviving insert to its target position on the new host wall.

    Target = original position + the exact vector the wall body travelled.
    Returns False when the insert cannot be trusted (wrong host, or it refused
    to move because it is no longer really attached), which tells the caller to
    rebuild it from scratch.
    """
    try:
        if not el.IsValidObject:
            return False
        if _host_id_value(el) != host_id:
            return False                    # got re-hosted to a coincident wall
        if state.point is None:
            restore_orientation(el, state)
            return True

        target = state.point.Add(shift)
        loc    = el.Location

        if isinstance(loc, LocationPoint):
            if loc.Point.DistanceTo(target) > POS_TOL:
                ElementTransformUtils.MoveElement(
                    doc, el.Id, target.Subtract(loc.Point))
                doc.Regenerate()
                if el.Location.Point.DistanceTo(target) > POS_TOL:
                    return False            # host will not accept it - rebuild
        else:
            bb = el.get_BoundingBox(None)
            if bb is not None:
                cur = bb.Min.Add(bb.Max).Multiply(0.5)
                if cur.DistanceTo(target) > POS_TOL:
                    ElementTransformUtils.MoveElement(
                        doc, el.Id, target.Subtract(cur))
                    doc.Regenerate()

        restore_orientation(el, state)
        return True
    except Exception:
        return False


def rebuild_insert(state, host_wall, shift):
    """
    Last-resort recreation of an insert that was never copied, landed in the
    wrong host, or refused to move.

    NewFamilyInstance projects the supplied point onto the host, so the insert
    lands centred in the new (thinner) wall while keeping its exact position
    along the wall's length.
    """
    if state.point is None:
        return None
    target = state.point.Add(shift)
    try:
        if state.is_opening:
            if state.bb_min is None or state.bb_max is None:
                return None
            return doc.Create.NewOpening(host_wall,
                                         state.bb_min.Add(shift),
                                         state.bb_max.Add(shift))

        if state.symbol_id is None:
            return None
        sym = doc.GetElement(state.symbol_id)
        if sym is None:
            return None
        if not sym.IsActive:
            sym.Activate()
            doc.Regenerate()

        lvl = doc.GetElement(state.level_id) if state.level_id is not None else None
        if lvl is None:
            try:
                lvl = doc.GetElement(host_wall.LevelId)
            except Exception:
                lvl = None

        if lvl is not None:
            new_el = doc.Create.NewFamilyInstance(
                target, sym, host_wall, lvl, StructuralType.NonStructural)
        else:
            new_el = doc.Create.NewFamilyInstance(
                target, sym, host_wall, StructuralType.NonStructural)
        doc.Regenerate()
        restore_orientation(new_el, state)
        apply_captured_params(state, new_el)
        doc.Regenerate()
        return new_el
    except Exception:
        return None


def restore_inserts(host_wall, pairs, shift):
    """
    Put every hosted element back on the host wall.
    Returns (kept, rebuilt, failed_names).
    """
    kept    = 0
    rebuilt = 0
    failed  = []
    hid     = get_id_value(host_wall.Id)

    for state, copy_state in pairs:
        el = None
        if copy_state is not None:
            el = doc.GetElement(copy_state.id)
            try:
                if el is not None and not el.IsValidObject:
                    el = None
            except Exception:
                el = None

        if el is not None and reposition_insert(el, hid, state, shift):
            kept += 1
            continue

        if el is not None:
            try:
                doc.Delete(el.Id)
                doc.Regenerate()
            except Exception:
                pass

        if rebuild_insert(state, host_wall, shift) is not None:
            rebuilt += 1
        else:
            failed.append(state.name)

    return kept, rebuilt, failed


def move_wall_to_curve(wall, target_curve):
    """
    Translate the wall so its centreline lands on target_curve.

    v5 did `wall.Location.Curve = new_crv`, which redefines the wall and
    strands its inserts. ElementTransformUtils.MoveElement is a real transform,
    so Revit carries doors, windows and openings along with the host - the same
    way dragging a wall in the UI does. Direct curve assignment is kept only as
    a fallback for walls Revit refuses to move (constraints, pins, joins).
    """
    doc.Regenerate()
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return

    cur   = loc.Curve
    delta = target_curve.GetEndPoint(0).Subtract(cur.GetEndPoint(0))

    if delta.GetLength() > POS_TOL:
        try:
            ElementTransformUtils.MoveElement(doc, wall.Id, delta)
        except Exception:
            pass

    doc.Regenerate()
    after = wall.Location.Curve
    if after.GetEndPoint(0).DistanceTo(target_curve.GetEndPoint(0)) > POS_TOL:
        wall.Location.Curve = target_curve      # fallback - inserts repaired later


def get_wall_exterior_frame(wall):
    """
    Return (origin, normal, interior_dir) describing the wall's PHYSICAL
    exterior face, or None if the geometry cannot be read.

    ShellLayerType.Exterior is defined as the outward surface of compound
    layer 0. Revit tracks that face through flips, so this frame is already
    flip-aware - never apply a second Wall.Flipped correction on top of it.

    The largest planar face is chosen rather than refs[0]: walls carrying
    sweeps, reveals or an edited profile return several references, and a
    sweep face sits proud of the true layer-0 plane.
    """
    try:
        refs  = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        faces = []
        for r in refs:
            f = wall.GetGeometryObjectFromReference(r)
            if f is not None and hasattr(f, 'FaceNormal'):
                faces.append(f)
        if not faces:
            return None
        face = max(faces, key=lambda f: f.Area)
        return (face.Origin, face.FaceNormal, face.FaceNormal.Negate())
    except Exception:
        return None


def group_center_offset(group_layers, all_real_layers):
    """
    Distance from the wall's PHYSICAL EXTERIOR FACE to the centreline of this
    group - the midpoint of the group's span, not the mean of the member layer
    centres. Used both to place the new wall and to work out exactly how far
    the host wall's body (and therefore its doors) has to travel.
    """
    first_idx    = all_real_layers.index(group_layers[0])
    start_offset = sum(ld.width for ld in all_real_layers[:first_idx])
    return start_offset + sum(ld.width for ld in group_layers) / 2.0


def compute_group_curve_absolute(original_curve, interior_dir,
                                 ext_face_origin, ext_face_normal,
                                 group_layers, all_real_layers):
    """
    Compute the ABSOLUTE centreline curve for a new wall group.

    Nothing is offset from the original location curve. Everything is
    anchored to the physical exterior face of the original wall.

    Group centre
    ------------
    The centre is the MIDPOINT OF THE GROUP'S SPAN:

        start  = sum of widths of all real layers before the group
        centre = start + group_width / 2

    NOT the mean of the member layers' individual centres. The two are only
    equal when every layer in the group has the same width, so single-layer
    groups always agreed and mixed-width linked groups drifted. That was the
    v4 bug that displaced linked groups even on unflipped walls.

    Flip handling
    -------------
    None needed. ext_face_* comes from ShellLayerType.Exterior, which already
    follows the wall through flips. v4 mirrored the offsets for flipped walls
    on top of that, producing a mirrored layer stack.

    Curve construction
    ------------------
      1. Project the original curve's endpoints onto the exterior face plane.
      2. Translate them inward by group_centre along interior_dir.
      3. Build an absolute Line.CreateBound(pt0, pt1). Direction is preserved
         so the new wall keeps the original's orientation convention.
    """
    group_center = group_center_offset(group_layers, all_real_layers)

    # Plane: (pt - ext_face_origin) . ext_face_normal = 0
    def proj(pt):
        d = (pt - ext_face_origin).DotProduct(ext_face_normal)
        return pt - ext_face_normal.Multiply(d)

    pt0_ext = proj(original_curve.GetEndPoint(0))
    pt1_ext = proj(original_curve.GetEndPoint(1))

    v       = interior_dir.Multiply(group_center)
    new_pt0 = XYZ(pt0_ext.X + v.X, pt0_ext.Y + v.Y, pt0_ext.Z + v.Z)
    new_pt1 = XYZ(pt1_ext.X + v.X, pt1_ext.Y + v.Y, pt1_ext.Z + v.Z)

    return Line.CreateBound(new_pt0, new_pt1)


def align_wall_orientation(new_wall, target_ext_normal):
    """
    Safety net for flipped walls.

    The new wall is a copy of the original, so it should inherit its flip
    state - but assigning a new WallType and a new Location.Curve can reset
    it. If the exterior side ends up facing the wrong way, the compound
    layers stack in reverse.

    With the location line set to Centerline, Wall.Flip() reverses the layer
    order about the centreline without moving the wall body, so this is safe
    to apply. Call doc.Regenerate() before this so Orientation is current.

    Returns True if a flip was applied.
    """
    try:
        if new_wall.Orientation.DotProduct(target_ext_normal) < 0:
            new_wall.Flip()
            return True
    except Exception:
        pass
    return False


def validate_groups(groups, real_layers):
    """
    Every real layer belongs to exactly one contiguous group, or was removed,
    so the group spans plus the removed layers must tile the wall thickness
    edge to edge. Returns (ok, report).
    """
    lines   = []
    running = 0.0
    for group in groups:
        g_lds = [next((ld for ld in real_layers if ld.index == i), None)
                 for i in group['indices']]
        g_lds = [ld for ld in g_lds if ld is not None]
        g_w   = sum(ld.width for ld in g_lds)
        lines.append('  {:<10} {:>8.2f} -> {:>8.2f} cm   centre {:>8.2f} cm'.format(
            ','.join(str(i) for i in group['indices']),
            UnitUtils.ConvertFromInternalUnits(running, UnitTypeId.Centimeters),
            UnitUtils.ConvertFromInternalUnits(running + g_w, UnitTypeId.Centimeters),
            UnitUtils.ConvertFromInternalUnits(running + g_w / 2.0,
                                               UnitTypeId.Centimeters)))
        running += g_w

    removed = [ld for ld in real_layers if ld.removed]
    for ld in removed:
        lines.append('  removed {:<6} {:>8.2f} cm  (left empty)'.format(
            ld.index, UnitUtils.ConvertFromInternalUnits(ld.width, UnitTypeId.Centimeters)))
    running += sum(ld.width for ld in removed)
    total = sum(ld.width for ld in real_layers)
    ok    = abs(running - total) < TOL
    if not ok:
        lines.append('  MISMATCH: groups sum to {:.4f}, wall is {:.4f}'.format(
            running, total))
    return ok, '\n'.join(lines)


def default_name_for_key(key, group_lds):
    """Fallback type name when the phase-3 textbox was left empty."""
    parts = []
    for ld in group_lds:
        cm = '{:.1f}'.format(ld.width_cm).rstrip('0').rstrip('.')
        parts.append('{} ({}cm)'.format(ld.label, cm))
    name = ' - '.join(parts) or ('Wall Peeler ' + key)
    return name[:100]


def isolate_wall(wall, failed):
    """Cut the wall loose from everything before it is peeled:
       - wall joins disallowed at BOTH ends (this also disconnects any wall
         already joined there, and stops new joins when the copies move)
       - every geometry join (floors, columns, roofs, other walls...) removed
    Anything Revit refuses is added to 'failed' as a readable line."""
    for end in (0, 1):
        try:
            WallUtils.DisallowWallJoinAtEnd(wall, end)
        except Exception as ex:
            failed.append(u'Wall {} end {}: {}'.format(
                get_id_value(wall.Id), end, ex))
    for jid in list(JoinGeometryUtils.GetJoinedElements(doc, wall)):
        other = doc.GetElement(jid)
        if other is None:
            continue
        try:
            JoinGeometryUtils.UnjoinGeometry(doc, wall, other)
        except Exception as ex:
            failed.append(u'Wall {} / {} {}: {}'.format(
                get_id_value(wall.Id), other.Name, get_id_value(jid), ex))


def join_walls(wall_list):
    for w1 in wall_list:
        for w2 in wall_list:
            if w1.Id != w2.Id:
                try:
                    JoinGeometryUtils.JoinGeometry(doc, w1, w2)
                except:
                    pass


# ╦╔═╗╦╔╗╔╔═╗  ┬  ╔╦╗╦╔╦╗╔═╗╔╗╔╔═╗╦╔═╗╔╗╔╔═╗
# ║║ ║║║║║╚═╗ ┌┼─  ║║║║║║║╣ ║║║╚═╗║║ ║║║║╚═╗
# ╚╝╚═╝╩╝╚╝╚═╝ └┘  ═╩╝╩╩ ╩╚═╝╝╚╝╚═╝╩╚═╝╝╚╝╚═╝  restored on the new walls
#====================================================================================================

def _eid(value):
    return bd.to_eid(value)


def _alive(el):
    try:
        return el is not None and el.IsValidObject
    except Exception:
        return False


def capture_joins(wall):
    """Everything the wall is joined to, read BEFORE it is cut loose:
       geo    - Join Geometry partners (floors, columns, roofs, walls...) and
                whether the wall was the cutting element
       ends   - per end: joins were allowed and the end met other walls
       others - walls whose END joins this wall (corners and T-junctions
                seen from their side): (wall id, end)"""
    info = {'geo': [], 'ends': [False, False], 'others': []}
    wid = get_id_value(wall.Id)

    try:
        for jid in JoinGeometryUtils.GetJoinedElements(doc, wall):
            other = doc.GetElement(jid)
            if other is None:
                continue
            try:
                cutting = JoinGeometryUtils.IsCuttingElementInJoin(doc, wall, other)
            except Exception:
                cutting = None
            info['geo'].append((get_id_value(jid), cutting))
    except Exception:
        pass

    loc = wall.Location
    for end in (0, 1):
        try:
            if not WallUtils.IsWallJoinAllowedAtEnd(wall, end):
                continue
            met = [e for e in loc.get_ElementsAtJoin(end)
                   if e is not None and get_id_value(e.Id) != wid]
            info['ends'][end] = bool(met)
        except Exception:
            pass

    try:
        bb = wall.get_BoundingBox(None)
        pad = XYZ(1.0, 1.0, 1.0)
        near = FilteredElementCollector(doc).OfClass(Wall).WherePasses(
            BoundingBoxIntersectsFilter(Outline(bb.Min.Subtract(pad), bb.Max.Add(pad))))
        for other in near:
            if get_id_value(other.Id) == wid or not isinstance(other.Location, LocationCurve):
                continue
            for end in (0, 1):
                try:
                    met = other.Location.get_ElementsAtJoin(end)
                    if any(e is not None and get_id_value(e.Id) == wid for e in met):
                        info['others'].append((get_id_value(other.Id), end))
                except Exception:
                    pass
    except Exception:
        pass
    return info


def _planar_faces(el):
    """[PlanarFace] of an element's solids (instance geometry, model space)."""
    opts = Options()
    opts.ComputeReferences = False
    opts.IncludeNonVisibleObjects = False
    out = []

    def walk(geom):
        for obj in geom:
            if isinstance(obj, Solid):
                if obj.Volume > 1e-9:
                    out.extend(f for f in obj.Faces if isinstance(f, PlanarFace))
            elif isinstance(obj, GeometryInstance):
                walk(obj.GetInstanceGeometry())
    try:
        geom = el.get_Geometry(opts)
        if geom is not None:
            walk(geom)
    except Exception:
        pass
    return out


def _touches(a, b):
    """True when a face of a lies flat against a face of b: same plane,
    facing each other, and sharing some area - e.g. two walls face to face,
    which share a surface but no volume."""
    faces_b = _planar_faces(b)
    if not faces_b:
        return False
    for fa in _planar_faces(a):
        na = fa.FaceNormal
        for fb in faces_b:
            if na.DotProduct(fb.FaceNormal) > -0.9999:
                continue                        # not facing each other
            if abs(fb.Origin.Subtract(fa.Origin).DotProduct(na)) > FACE_TOL:
                continue                        # not in the same plane
            try:
                mesh = fa.Triangulate()
            except Exception:
                continue
            for i in range(mesh.NumTriangles):
                tri = mesh.get_Triangle(i)
                p = XYZ((tri.get_Vertex(0).X + tri.get_Vertex(1).X + tri.get_Vertex(2).X) / 3.0,
                        (tri.get_Vertex(0).Y + tri.get_Vertex(1).Y + tri.get_Vertex(2).Y) / 3.0,
                        (tri.get_Vertex(0).Z + tri.get_Vertex(1).Z + tri.get_Vertex(2).Z) / 3.0)
                hit = fb.Project(p)
                if hit is not None and hit.Distance < FACE_TOL:
                    return True                 # a point of a's face lies on b's face
    return False


def _intersects(a, b):
    """The new wall overlaps the element, or touches it face to face."""
    try:
        hits = FilteredElementCollector(doc, List[ElementId]([b.Id])) \
            .WherePasses(ElementIntersectsElementFilter(a)).GetElementCount()
        if hits > 0:
            return True
    except Exception:
        pass
    return _touches(a, b)


def restore_joins(info, new_walls, stats):
    """Rejoin the new walls to what the old wall was joined to. A new wall
    that cannot join (it does not touch the element, or Revit refuses) is
    skipped and counted."""
    doc.Regenerate()

    # Join Geometry partners, with the same cut order as before
    for oid, cutting in info['geo']:
        other = doc.GetElement(_eid(oid))
        if not _alive(other):
            continue                       # e.g. another wall split in this run
        for nw in new_walls:
            try:
                if JoinGeometryUtils.AreElementsJoined(doc, nw, other):
                    continue
            except Exception:
                pass
            if not _intersects(nw, other):
                stats['geo_skipped'] += 1
                continue
            try:
                JoinGeometryUtils.JoinGeometry(doc, nw, other)
                if cutting is not None and \
                        JoinGeometryUtils.IsCuttingElementInJoin(doc, nw, other) != cutting:
                    JoinGeometryUtils.SwitchJoinOrder(doc, nw, other)
                stats['geo_joined'] += 1
            except Exception:
                stats['geo_skipped'] += 1

    # wall end joins: allow them again where the old wall had them
    for end in (0, 1):
        if not info['ends'][end]:
            continue
        for nw in new_walls:
            try:
                WallUtils.AllowWallJoinAtEnd(nw, end)
            except Exception:
                stats['end_skipped'] += 1

    # walls whose end met the old wall: re-evaluate that end so it finds
    # the new walls
    for oid, end in info['others']:
        other = doc.GetElement(_eid(oid))
        if not _alive(other):
            continue
        try:
            WallUtils.DisallowWallJoinAtEnd(other, end)
            WallUtils.AllowWallJoinAtEnd(other, end)
        except Exception:
            stats['end_skipped'] += 1

    doc.Regenerate()
    for end in (0, 1):
        if not info['ends'][end]:
            continue
        for nw in new_walls:
            try:
                met = [e for e in nw.Location.get_ElementsAtJoin(end)
                       if e is not None and e.Id != nw.Id]
            except Exception:
                met = []
            if met:
                stats['end_joined'] += 1
            else:
                stats['end_skipped'] += 1


# -- dimensions -------------------------------------------------------------

def build_dimension_index():
    """element id -> set of ids of the linear dimensions that reference it."""
    index = {}
    for d in FilteredElementCollector(doc).OfClass(Dimension):
        if isinstance(d, SpotDimension) or not is_user_dimension(d):
            continue
        try:
            refs = d.References
        except Exception:
            continue
        if refs is None:
            continue
        for r in refs:
            index.setdefault(get_id_value(r.ElementId), set()).add(get_id_value(d.Id))
    return index


_SKETCH_DIM_CATS = set(
    int(c) for c in (getattr(BuiltInCategory, n, None)
                     for n in ('OST_SketchDimensions', 'OST_AutomaticSketchDimensions'))
    if c is not None)


def is_user_dimension(d):
    """A dimension someone placed in a view. Revit's own internal ones
    (automatic sketch dimensions and the like) belong to no view and are
    left alone - they are not restored, and not reported."""
    try:
        if d.OwnerViewId is None or d.OwnerViewId == ElementId.InvalidElementId:
            return False
    except Exception:
        return False
    try:
        if d.Category is not None and get_id_value(d.Category.Id) in _SKETCH_DIM_CATS:
            return False
    except Exception:
        pass
    return True


TEXT_PROPS = ('Prefix', 'Suffix', 'Above', 'Below', 'ValueOverride')


def _read_texts(obj):
    out = {}
    for p in TEXT_PROPS:
        try:
            out[p] = getattr(obj, p)
        except Exception:
            pass
    return out


def _write_texts(obj, texts):
    for p, v in texts.items():
        if v:
            try:
                setattr(obj, p, v)
            except Exception:
                pass


def _view_name(view_id):
    v = doc.GetElement(view_id)
    try:
        return v.Name
    except Exception:
        return u'view {}'.format(get_id_value(view_id))


class DimRecord(object):
    """A dimension that references a wall being split, read before anything
    changes. refs: [(Reference, element id, (origin, normal) or None)] - the
    plane is only read for references to the split wall."""

    def __init__(self, dim, wall):
        self.dim_id   = dim.Id
        self.view_id  = dim.OwnerViewId
        self.type_id  = dim.GetTypeId()
        self.problem  = None
        self.refs     = []
        self.texts    = _read_texts(dim)
        self.segments = []
        self.equal    = None
        wid = get_id_value(wall.Id)

        try:
            if dim.DimensionShape != DimensionShape.Linear:
                self.problem = "not a linear dimension"
                return
        except Exception:
            pass
        crv = dim.Curve
        if not isinstance(crv, Line):
            self.problem = "not a straight dimension line"
            return
        self.origin    = crv.Origin
        self.direction = crv.Direction

        for r in dim.References:
            if get_id_value(r.ElementId) != wid:
                self.refs.append((r, get_id_value(r.ElementId), None))
                continue
            plane = None
            try:
                face = wall.GetGeometryObjectFromReference(r)
                if isinstance(face, PlanarFace):
                    plane = (face.Origin, face.FaceNormal)
            except Exception:
                plane = None
            if plane is None:
                self.problem = "it points at the wall's centreline, core or an edge"
            self.refs.append((r, wid, plane))

        try:
            if dim.NumberOfSegments > 0:
                self.segments = [_read_texts(seg) for seg in dim.Segments]
        except Exception:
            self.segments = []
        try:
            self.equal = dim.AreSegmentsEqual
        except Exception:
            self.equal = None


def new_wall_faces(new_walls, host_wall):
    """[(origin, normal, Reference, area, is_host)] for the planar faces of
    the new walls."""
    opts = Options()
    opts.ComputeReferences = True
    opts.IncludeNonVisibleObjects = False
    out = []
    for nw in new_walls:
        geom = nw.get_Geometry(opts)
        if geom is None:
            continue
        is_host = host_wall is not None and nw.Id == host_wall.Id
        for obj in geom:
            if not isinstance(obj, Solid) or obj.Faces.Size == 0:
                continue
            for f in obj.Faces:
                if isinstance(f, PlanarFace) and f.Reference is not None:
                    out.append((f.Origin, f.FaceNormal, f.Reference, f.Area, is_host))
    return out


def match_face(plane, faces):
    """The new wall face lying in the old face's plane and facing the same
    way. Side faces match one wall only; end faces are shared by every new
    wall - the host wall, then the biggest face, is used then."""
    origin, normal = plane
    hits = [f for f in faces
            if f[1].DotProduct(normal) > 0.9999
            and abs(f[0].Subtract(origin).DotProduct(normal)) < FACE_TOL]
    if not hits:
        return None
    hits.sort(key=lambda f: (not f[4], -f[3]))
    return hits[0][2]


def restore_dimensions(records, wall, faces, index, stats):
    """Recreate each recorded dimension on the new walls, then delete the old
    one. A dimension whose wall reference has no matching new face is left
    to Revit (it goes when the wall goes) and reported."""
    wid = get_id_value(wall.Id)
    for rec in records:
        view_name = _view_name(rec.view_id)
        if rec.problem:
            stats['dims_failed'].append(u'{}: {}'.format(view_name, rec.problem))
            continue
        old = doc.GetElement(rec.dim_id)
        if not _alive(old):
            continue
        refs = ReferenceArray()
        missing = False
        for r, eid, plane in rec.refs:
            if eid != wid:
                refs.Append(r)
                continue
            hit = match_face(plane, faces) if plane is not None else None
            if hit is None:
                missing = True
                break
            refs.Append(hit)
        if missing:
            stats['dims_failed'].append(
                u'{}: no new wall face where the old one was (a removed layer?)'.format(view_name))
            continue
        try:
            view = doc.GetElement(rec.view_id)
            line = Line.CreateBound(rec.origin.Subtract(rec.direction),
                                    rec.origin.Add(rec.direction))
            dim_type = doc.GetElement(rec.type_id)
            if dim_type is not None:
                new_dim = doc.Create.NewDimension(view, line, refs, dim_type)
            else:
                new_dim = doc.Create.NewDimension(view, line, refs)
            if new_dim is None:
                raise Exception("Revit returned nothing")
        except Exception as ex:
            stats['dims_failed'].append(u'{}: Revit refused it ({})'.format(view_name, ex))
            continue

        _write_texts(new_dim, rec.texts)
        try:
            if rec.segments and new_dim.NumberOfSegments == len(rec.segments):
                for seg, texts in zip(list(new_dim.Segments), rec.segments):
                    _write_texts(seg, texts)
        except Exception:
            pass
        if rec.equal:
            try:
                new_dim.AreSegmentsEqual = True
            except Exception:
                pass

        old_id = get_id_value(rec.dim_id)
        try:
            doc.Delete(rec.dim_id)
        except Exception:
            pass
        for ids in index.values():
            ids.discard(old_id)
        for r in new_dim.References:
            index.setdefault(get_id_value(r.ElementId), set()).add(get_id_value(new_dim.Id))
        stats['dims_restored'] += 1


def capture_dimensions(wall, index):
    records = []
    for did in sorted(index.get(get_id_value(wall.Id), ())):
        d = doc.GetElement(_eid(did))
        if isinstance(d, Dimension) and not isinstance(d, SpotDimension) \
                and is_user_dimension(d):
            try:
                records.append(DimRecord(d, wall))
            except Exception as ex:
                pass
    return records


# Existing basic wall types, for the phase-3 dropdown: (name, id, thickness)
EXISTING_TYPES = []
for _wt in FilteredElementCollector(doc).OfClass(WallType):
    try:
        if _wt.Kind != WallKind.Basic:
            continue
        _cs = _wt.GetCompoundStructure()
        if _cs is None:
            continue
        EXISTING_TYPES.append((Element.Name.GetValue(_wt), get_id_value(_wt.Id), _cs.GetWidth()))
    except Exception:
        pass
EXISTING_TYPES.sort(key=lambda t: t[0].lower())


# ╔╦╗╔═╗╦╔╗╔
# ║║║╠═╣║║║║
# ╩ ╩╩ ╩╩╝╚╝
#====================================================================================================

# 1. Pick wall (before transaction — needs UI interaction)
sel_wall = pick_wall()

# 2. Build layer data
layer_data  = build_layer_data(sel_wall)
real_layers = [ld for ld in layer_data if not ld.is_cb]

if not real_layers:
    bd.alert("Wall has no real layers to split.", u"Wall Peeler", exit=True)

# Zero-width layers are membranes (vapour barriers etc.). GetLayers() never
# returns core boundaries. They can't be split on their own, so each membrane
# rides along with the nearest real layer on its exterior side (or the next
# one inward when it is the outermost layer) and is written into that
# layer's new wall type in make_wall_type_for_group().
membrane_layers   = [ld for ld in layer_data if ld.is_cb]
MEMBRANE_ANCHOR   = {}
dropped_membranes = []
types_this_run    = {}   # lower-case name -> [(layer signature, WallType)]
renamed_types     = []   # "requested -> actual" for same-name, different layers
for _m in membrane_layers:
    _before = [ld.index for ld in real_layers if ld.index < _m.index]
    _after  = [ld.index for ld in real_layers if ld.index > _m.index]
    MEMBRANE_ANCHOR[_m.index] = _before[-1] if _before else _after[0]

# 3. Show WPF picker (modeless + PushFrame so Revit stays responsive)
win   = LayerPickerWindow(sel_wall, layer_data)
frame = [DispatcherFrame()]

def on_closed(s, e):
    frame[0].Continue = False

win.Closed += on_closed
win.Show()
Dispatcher.PushFrame(frame[0])

# 4. Check confirmation
if not win.confirmed[0]:
    import sys
    sys.exit(0)

groups, host_key, name_map, apply_to_all, type_choice = win.get_result()
removed_layers = [ld for ld in real_layers if ld.removed]

if not groups:
    bd.alert("Nothing to do.", u"Wall Peeler", exit=True)

if len(groups) == 1 and groups[0]['type'] == 'kept' and not removed_layers:
    bd.alert("No layers were selected for splitting. Nothing to do.", u"Wall Peeler", exit=True)

# ── Collect target walls ──────────────────────────────────────────────────
base_type = sel_wall.WallType

if apply_to_all:
    all_walls    = FilteredElementCollector(doc)\
                       .OfClass(Wall)\
                       .WhereElementIsNotElementType()\
                       .ToElements()
    target_walls = [w for w in all_walls
                    if get_id_value(w.WallType.Id) == get_id_value(base_type.Id)]
else:
    target_walls = [sel_wall]

# ── A host group is mandatory ─────────────────────────────────────────────
# Without one, every copy would have its inserts stripped and the original
# wall would then be deleted - silently destroying every door and window.
group_keys = [','.join(str(i) for i in g['indices']) for g in groups]
if host_key not in group_keys:
    bd.alert("No host wall was designated.\n\n"
             "Every door, window and opening in the wall would be lost. "
             "Re-run the tool and pick a host layer in phase 2.\n\n"
             "Aborted - nothing was changed.",
             u"Wall Peeler",
             exit=True)

# ── Sanity-check the grouping before touching the model ───────────────────
ok, report = validate_groups(groups, real_layers)
if DEBUG:
    print('Group layout (measured from the physical exterior face):')
    print(report)
if not ok:
    bd.alert("Group widths do not add up to the wall thickness.\n\n"
             + report + "\n\nAborted - nothing was changed.",
             u"Wall Peeler",
             exit=True)

# ── Cache geometry for every target wall BEFORE the transaction ───────────
# Geometry queries (face normals, curves) must happen outside the transaction.
wall_geom_cache = {}
skipped_ids     = []

for w in target_walls:
    frame = get_wall_exterior_frame(w)
    loc   = w.Location
    if frame is None or not isinstance(loc, LocationCurve):
        skipped_ids.append(get_id_value(w.Id))
        continue

    origin, normal, i_dir = frame
    crv = loc.Curve

    # This tool builds straight Lines only - arcs and splines cannot be
    # reconstructed by Line.CreateBound and would be silently straightened.
    if not isinstance(crv, Line):
        skipped_ids.append(get_id_value(w.Id))
        continue

    wall_geom_cache[get_id_value(w.Id)] = {
        'curve'          : crv,
        'flipped'        : w.Flipped,      # kept for reference only
        'interior_dir'   : i_dir,
        'ext_face_origin': origin,
        'ext_face_normal': normal,
    }

if skipped_ids:
    bd.alert("{} wall(s) will be skipped - curved, or the exterior face "
             "could not be read.\n\nIDs: {}".format(
                 len(skipped_ids),
                 ', '.join(str(i) for i in skipped_ids[:25])
                 + (' ...' if len(skipped_ids) > 25 else '')),
             u"Wall Peeler")

if not wall_geom_cache:
    bd.alert("No usable walls. Nothing was changed.", u"Wall Peeler", exit=True)

# ── Execute ───────────────────────────────────────────────────────────────
t = Transaction(doc, "Wall Peeler — Split Layers")
t.Start()

created_total    = 0
flipped_fixes    = 0
inserts_kept     = 0
inserts_rebuilt  = 0
inserts_failed   = []
unjoin_failed    = []
join_stats       = {'geo_joined': 0, 'geo_skipped': 0, 'end_joined': 0, 'end_skipped': 0}
dim_stats        = {'dims_restored': 0, 'dims_failed': []}
dim_index        = build_dimension_index()

try:
    for w in target_walls:
        geom = wall_geom_cache.get(get_id_value(w.Id))
        if not geom:
            continue                          # unreadable or curved — already reported

        # What the wall is joined to and which dimensions point at it - read
        # before anything changes, restored on the new walls at the end.
        joins_before = capture_joins(w)
        dims_before  = capture_dimensions(w, dim_index)

        # Unjoin the wall from everything and disallow joins at both ends
        # BEFORE copying, so the peeled copies start out unjoined too.
        isolate_wall(w, unjoin_failed)
        doc.Regenerate()

        i_dir   = geom['interior_dir']
        total_w = sum(ld.width for ld in real_layers)

        # Everything hosted BY this wall, captured before a single thing moves.
        orig_inserts = capture_inserts(w)

        new_walls  = []
        host_wall  = None
        host_pairs = []
        host_shift = XYZ(0, 0, 0)

        for group in groups:
            key       = ','.join(str(i) for i in group['indices'])
            group_lds = [next(ld for ld in real_layers if ld.index == i)
                         for i in group['indices']]
            is_host   = (host_key == key)
            # Auto names come from material names, which may contain
            # characters Revit refuses in a type name - clean those too.
            type_name = clean_type_name(
                name_map.get(key, '') or default_name_for_key(key, group_lds))

            chosen_id = type_choice.get(key)
            new_type  = doc.GetElement(bd.to_eid(chosen_id)) if chosen_id is not None else None
            if new_type is None:
                new_type = make_wall_type_for_group(base_type, group_lds, type_name)
            new_crv  = compute_group_curve_absolute(
                geom['curve'],           i_dir,
                geom['ext_face_origin'], geom['ext_face_normal'],
                group_lds, real_layers)

            new_wall = duplicate_wall(w)
            if new_wall is None:
                continue
            # Make sure the copy is just as loose, before it moves - a moving
            # wall with allowed ends would grab any wall it lands next to.
            isolate_wall(new_wall, unjoin_failed)

            if is_host:
                host_wall = new_wall
                # Pair copied inserts with their originals while the copy is
                # still sitting exactly on top of the wall it came from.
                host_pairs = match_copied_inserts(new_wall, orig_inserts)
                # The wall body travels from the ORIGINAL centreline to this
                # group's centreline. Inserts must travel by exactly the same
                # vector, so it is computed analytically rather than inferred
                # from whatever Revit did to the geometry.
                host_shift = i_dir.Multiply(
                    group_center_offset(group_lds, real_layers) - total_w / 2.0)
            else:
                delete_hosted_inserts(new_wall)

            # Centerline first, so the later type/curve changes stay symmetric
            # about the curve and Flip() does not translate the wall body.
            new_wall.get_Parameter(BuiltInParameter.WALL_KEY_REF_PARAM).Set(
                int(WallLocationLine.WallCenterline))
            new_wall.WallType = new_type
            move_wall_to_curve(new_wall, new_crv)
            new_walls.append(new_wall)

        # Orientation must be current before it can be compared.
        doc.Regenerate()
        for nw in new_walls:
            if align_wall_orientation(nw, geom['ext_face_normal']):
                flipped_fixes += 1

        # Dimensions move onto the new walls while the old wall still exists
        # (its faces are needed to know where each reference was).
        doc.Regenerate()
        if dims_before:
            restore_dimensions(dims_before, w, new_wall_faces(new_walls, host_wall),
                               dim_index, dim_stats)

        # The original wall - and with it its own copy of every door - has to
        # go BEFORE the inserts are repaired. Otherwise a repaired door sits on
        # top of the original one for the rest of the transaction and Revit
        # raises "there are identical instances in the same place" at commit.
        doc.Delete(w.Id)
        doc.Regenerate()

        if host_wall is not None and host_pairs:
            kept, rebuilt, failed = restore_inserts(host_wall, host_pairs, host_shift)
            inserts_kept    += kept
            inserts_rebuilt += rebuilt
            inserts_failed.extend(failed)

        join_walls(new_walls)
        restore_joins(joins_before, new_walls, join_stats)
        created_total += len(new_walls)

    commit_status = t.Commit()

except Exception:
    if t.HasStarted() and not t.HasEnded():
        t.RollBack()
    raise

# Commit() does not raise when Revit's failure handling rolls the
# transaction back - it returns RolledBack. Never report a false success.
if commit_status != TransactionStatus.Committed:
    bd.alert("Revit rolled back the changes ({}). No walls were created."
             .format(commit_status), u"Wall Peeler", exit=True)

msg = "Created {} wall(s) from {} original wall(s).".format(
    created_total, len(wall_geom_cache))

total_inserts = inserts_kept + inserts_rebuilt + len(inserts_failed)
if total_inserts:
    msg += "\n\n{} hosted element(s) handled:".format(total_inserts)
    msg += u"\n  \u2022 {} moved with the host wall".format(inserts_kept)
    if inserts_rebuilt:
        msg += u"\n  \u2022 {} rebuilt on the host wall".format(inserts_rebuilt)
    if inserts_failed:
        msg += u"\n  \u2022 {} could NOT be restored:".format(len(inserts_failed))
        for nm in inserts_failed[:10]:
            msg += "\n      - {}".format(nm)
        if len(inserts_failed) > 10:
            msg += "\n      ..."

if removed_layers:
    msg += "\n\nRemoved layers (not built, space left empty): {}".format(
        ", ".join(ld.label for ld in removed_layers))

joined_any = join_stats['geo_joined'] + join_stats['end_joined']
skipped_any = join_stats['geo_skipped'] + join_stats['end_skipped']
if joined_any or skipped_any:
    msg += "\n\nJoins restored on the new walls:"
    msg += u"\n  \u2022 {} geometry join(s), {} wall end join(s)".format(
        join_stats['geo_joined'], join_stats['end_joined'])
    if skipped_any:
        msg += u"\n  \u2022 {} skipped - that new wall neither overlaps nor touches the element".format(skipped_any)

if dim_stats['dims_restored'] or dim_stats['dims_failed']:
    msg += "\n\nDimensions: {} restored on the new walls".format(dim_stats['dims_restored'])
    if dim_stats['dims_failed']:
        msg += ", {} not restored:".format(len(dim_stats['dims_failed']))
        for nm in dim_stats['dims_failed'][:10]:
            msg += u"\n  - {}".format(nm)
        if len(dim_stats['dims_failed']) > 10:
            msg += "\n  ..."

if unjoin_failed:
    msg += "\n\nCould not unjoin (check these by hand):"
    for nm in unjoin_failed[:10]:
        msg += u"\n  - {}".format(nm)
    if len(unjoin_failed) > 10:
        msg += "\n  ..."

if renamed_types:
    msg += "\n\nSame name, different layers - numbered names were used:"
    for nm in renamed_types[:10]:
        msg += u"\n  - {}".format(nm)

if dropped_membranes:
    msg += "\n\nRevit refused these membranes in the new types (re-add by hand):"
    for nm in dropped_membranes[:10]:
        msg += u"\n  - {}".format(nm)

if DEBUG and flipped_fixes:
    msg += "\nRe-aligned orientation on {} wall(s).".format(flipped_fixes)
bd.alert(msg, u"Wall Peeler")