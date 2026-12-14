# -*- coding: utf-8 -*-
"""Floor / Ceiling Peeler - shared engine for the 'Floor Peeler' and
'Ceiling Peeler' buttons.

Splits a layered floor or ceiling into separate floors / ceilings, one per
layer or group of layers, each sitting exactly where its layers were.

The layer picker window is the same one Wall Peeler uses (copied from
Wall Peeler.pushbutton, with floor / ceiling wording). Layers run from TOP to
BOTTOM for floors and ceilings (CompoundStructure order).

How the split works (different from Wall Peeler):
  - The ORIGINAL element becomes the host group: it keeps its Id, hosted
    families, openings, tags, dimensions and joins. Only its type and height
    offset change.
  - Every other group is an in-place copy of the original (so the boundary
    sketch, holes, slope and shape edits come along), given its own type and
    moved down to where its layers were.

Entry point: run(kind, revit) with kind = "floor" or "ceiling".
"""

from Autodesk.Revit.DB import *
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

# Set by run() - the window code below reads them as module globals.
doc   = None
uidoc = None
app   = None

KIND        = "floor"        # "floor", "ceiling" or "roof"
TITLE       = u"Floor Peeler"
NOUN        = u"floor"       # wording used in the window and messages
NOUNS       = u"floors"
NOUN_CAP    = u"Floor"

EXISTING_TYPES    = []       # (name, id value, thickness) for the phase-3 dropdown
membrane_layers   = []
MEMBRANE_ANCHOR   = {}
dropped_membranes = []
types_this_run    = {}
renamed_types     = []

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


brush = bd.brush   # lib/bd_core.py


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
        self.Title                 = TITLE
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

        title_lbl = make_text(TITLE, 15, C_TEXT, bold=True)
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

        self.sec_lbl        = make_text(u"CROSS-SECTION  (TOP \u2192 BOTTOM)", 10, C_MUTED)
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
                    self.info_lbl.Text = u"Keep at least one layer - a {} needs something to build.".format(NOUN)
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
        btn_single = _make_scope_opt(u"Selected {} only".format(NOUN),    not is_all)
        btn_all    = _make_scope_opt(u"All {} of this type".format(NOUNS),    is_all)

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
                grp_txt = u"Grouped {}  ({} layers, {:.1f} cm)".format(NOUN, len(lyrs), total_cm)
                grp_col = C_GROUP
            elif is_split_group:
                grp_txt = u"Split {}  ({:.1f} cm)".format(NOUN, total_cm)
                grp_col = C_SPLIT_BORDER
            else:
                grp_txt = u"Combined {}  ({} layer{}, {:.1f} cm)".format(NOUN, 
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
            name_lbl = make_text(u"{} Type Name".format(NOUN_CAP), 11, C_SUBTEXT)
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
                u"\nWhen two adjacent split layers appear, use the \U0001F517 connector to group them into one " + NOUN + u"."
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
                self.info_lbl.Text = (u"{} layer{} removed \u2192 {} output " + NOUN + u"{}.").format(
                    removed_count, 's' if removed_count != 1 else '',
                    len(self._get_groups()), 's' if len(self._get_groups()) != 1 else '')
            elif split_count == 0:
                self.info_lbl.Text = u"No layers selected \u2014 all layers will be kept as one " + NOUN + u"."
            else:
                groups  = [g for g in self._get_groups() if g['type'] == 'split']
                linked  = [g for g in groups if len(g['indices']) > 1]
                msg = (u"{} layer{} \u2192 {} output " + NOUN + u"{}.").format(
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
                HOST_HINT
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
                        self.info_lbl.Text = u"Host: grouped {} ({} linked layers, {:.1f} cm).".format(NOUN, len(lyrs), total)
                    elif g['type'] == 'split':
                        self.info_lbl.Text = 'Host: "{}" ({}).'.format(lyrs[0].label, lyrs[0].func_label())
                    elif len(lyrs) > 1:
                        self.info_lbl.Text = u"Host: combined kept {} ({} layers, {:.1f} cm).".format(NOUN, len(lyrs), total)
                    else:
                        self.info_lbl.Text = 'Host: "{}" ({}).'.format(lyrs[0].label, lyrs[0].func_label())

        else:  # phase 3
            self.phase_badge.Background      = brush(C_SURFACE)
            self.phase_badge_text.Text       = u"Phase 3 \u2014 name resulting " + NOUNS
            self.phase_badge_text.Foreground = brush(C_ACCENT)
            self.instr_lbl.Text = (
                u"Edit the {0} type name for each resulting {0}. ".format(NOUN) +
                u"Names must be unique. Press Confirm to create the {}.".format(NOUNS)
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
                (u"{} " + NOUN + u"{} will be created. Edit names above, then click Confirm.").format(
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
                u"These names are used for {} with DIFFERENT layers:\n\n".format(NOUNS)
                + u"\n".join(u"  - " + nm for nm in clashes),
                TITLE,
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



# ╔═╗╦  ╔═╗╔╗   ╔═╗╔═╗╔═╗╦  ╔═╗╦═╗
# ╚═╗║  ╠═╣╠╩╗  ╠═╝║╣ ║╣ ║  ║╣ ╠╦╝
# ╚═╝╩═╝╩ ╩╚═╝  ╩  ╚═╝╚═╝╩═╝╚═╝╩╚═  FLOORS / CEILINGS
#====================================================================================================
HOST_HINT = u""              # phase-2 instruction, set by run()
LEVEL_TOL = 0.5 / 304.8      # ft (0.5 mm) - "the top face landed where it should"


def _host_class():
    # Roofs: footprint roofs only. An extrusion roof's layers follow its
    # profile curve, so its pieces cannot be placed by a vertical shift.
    return {"floor": Floor, "ceiling": Ceiling, "roof": FootPrintRoof}[KIND]


def _type_class():
    return {"floor": FloorType, "ceiling": CeilingType, "roof": RoofType}[KIND]


def _offset_bip():
    # The parameter that moves the element up/down:
    # floors / ceilings "Height Offset From Level", roofs "Base Offset From Level"
    return {"floor": BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM,
            "ceiling": BuiltInParameter.CEILING_HEIGHTABOVELEVEL_PARAM,
            "roof": BuiltInParameter.ROOF_LEVEL_OFFSET_PARAM}[KIND]


SLOPE_TOL = 1e-6


def vertical_factor(el):
    """How much one unit of layer thickness moves the top surface vertically.

    Floors, ceilings and flat roofs: 1. A sloped roof's layers are measured
    square to the slope, so on a slope s (rise / run) they stack up
    sqrt(1 + s^2) times higher. Returns (factor, None) or (None, reason) when
    the roof has slopes this tool cannot place exactly."""
    if not isinstance(el, FootPrintRoof):
        return 1.0, None
    slopes = []
    try:
        for loop in el.GetProfiles():
            for mc in loop:
                if el.get_DefinesSlope(mc):
                    s = abs(el.get_SlopeAngle(mc))
                    if not any(abs(s - x) < SLOPE_TOL for x in slopes):
                        slopes.append(s)
    except Exception:
        return None, u"its footprint could not be read"
    if len(slopes) > 1:
        return None, (u"it has edges with different slopes - each slope needs "
                      u"its own vertical shift")
    if slopes:
        return (1.0 + slopes[0] ** 2) ** 0.5, None
    # No slope-defining edge. Shape-edited roofs (e.g. flat roofs with
    # drainage points) are handled like shape-edited floors: the copies keep
    # the same points and shift straight down (the user was warned).
    if has_shape_edits(el):
        return 1.0, None
    # Otherwise the roof is flat unless a slope arrow tilts it. Look at the
    # real top faces - the bounding box is not tight enough to tell.
    if has_tilted_top(el):
        return None, u"its top is sloped by a slope arrow"
    return 1.0, None


def has_tilted_top(el):
    """True when an upward-facing face of the roof is not horizontal."""
    opts = Options()
    opts.ComputeReferences = False
    geo = el.get_Geometry(opts)
    if geo is None:
        return False
    for obj in geo:
        if not isinstance(obj, Solid) or obj.Volume <= 0:
            continue
        for face in obj.Faces:
            if isinstance(face, PlanarFace):
                z = face.FaceNormal.Z
                if 0.01 < z < 0.99999:        # faces up, but not level
                    return True
            elif face.ComputeNormal(UV(0.5, 0.5)).Z > 0.01:
                return True                   # curved top surface
    return False


def type_of(el):
    return doc.GetElement(el.GetTypeId())


def layered_structure(el):
    """The element's compound structure, or None when it has no layers to
    peel (e.g. a basic ceiling, or a floor type without a structure)."""
    try:
        cs = type_of(el).GetCompoundStructure()
    except Exception:
        return None
    if cs is None or cs.LayerCount < 2:
        return None
    return cs


class HostFilter(ISelectionFilter):
    """Only floors / ceilings whose type has 2+ layers."""

    def AllowElement(self, el):
        return isinstance(el, _host_class()) and layered_structure(el) is not None

    def AllowReference(self, ref, point):
        return False


def pick_host():
    pre = [doc.GetElement(i) for i in uidoc.Selection.GetElementIds()]
    pre = [e for e in pre if HostFilter().AllowElement(e)]
    if len(pre) == 1:
        return pre[0]
    try:
        ref = uidoc.Selection.PickObject(
            ObjectType.Element, HostFilter(),
            u"{}: pick a layered {} - Esc to cancel".format(TITLE, NOUN))
    except Exception:
        return None
    return doc.GetElement(ref.ElementId)


def build_layer_data(el):
    result = []
    for i, layer in enumerate(layered_structure(el).GetLayers()):
        ld = LayerData(i, layer, doc)
        ld.is_cb = (layer.Width == 0)
        result.append(ld)
    return result


# ── Types ────────────────────────────────────────────────────────────────
def get_type_by_name(name):
    low = name.lower()
    for t in FilteredElementCollector(doc).OfClass(_type_class()):
        try:
            if Element.Name.GetValue(t).lower() == low:
                return t
        except Exception:
            pass
    return None


def make_type_for_group(base_type, group_layers, type_name):
    """Existing type with this name and thickness is reused (on purpose).
    Same name used earlier in this run: reused only for identical layers,
    otherwise a numbered name. Same name, other thickness: '(NNNmm)' added."""
    expected = sum(ld.width for ld in group_layers)
    full     = full_group_layers(group_layers)
    sig      = layer_signature(full)

    made = types_this_run.setdefault(type_name.lower(), [])
    for made_sig, made_type in made:
        if made_sig == sig:
            return made_type
    if made:
        requested = type_name
        counter = len(made) + 1
        while True:
            type_name = u'{} {}'.format(requested, counter)
            if get_type_by_name(type_name) is None:
                break
            counter += 1
        renamed_types.append(u'{} -> {}'.format(requested, type_name))
        new_type = _create_type(base_type, group_layers, full, type_name)
        made.append((sig, new_type))
        return new_type

    result = _get_or_create_by_name(base_type, group_layers, full, type_name, expected)
    made.append((sig, result))
    return result


def _get_or_create_by_name(base_type, group_layers, full, type_name, expected):
    existing = get_type_by_name(type_name)
    if existing:
        cs = existing.GetCompoundStructure()
        if cs is not None and abs(cs.GetWidth() - expected) < SAME_WIDTH:
            return existing
        # Parentheses, not [ ]: ElementType.Duplicate rejects { } [ ] | ; < > ? ` ~
        mm = UnitUtils.ConvertFromInternalUnits(expected, UnitTypeId.Millimeters)
        base_name = u'{} ({:.0f}mm)'.format(type_name, mm)
        type_name = base_name
        counter = 2
        while True:
            again = get_type_by_name(type_name)
            if again is None:
                break
            cs2 = again.GetCompoundStructure()
            if cs2 is not None and abs(cs2.GetWidth() - expected) < SAME_WIDTH:
                return again
            type_name = u'{} {}'.format(base_name, counter)
            counter += 1
    return _create_type(base_type, group_layers, full, type_name)


def _structure_from(base_type, layers):
    """A compound structure for a floor / ceiling type holding these layers.

    Built from the base type's OWN structure (GetCompoundStructure returns a
    copy) with its layers replaced. CreateSimpleCompoundStructure makes a
    wall-style structure whose EndCap condition floor and ceiling types
    refuse ("wrong EndCap condition for this element type"). SetLayers makes
    every layer core, so there are no shell layers left to end-cap."""
    cs = base_type.GetCompoundStructure()
    cs.SetLayers(List[CompoundStructureLayer](layers))
    return cs


def _create_type(base_type, group_layers, full, type_name):
    new_type = base_type.Duplicate(type_name)
    # 'full' = the group's layers plus the membranes riding along with them.
    # If Revit refuses that structure, fall back to the plain layers.
    try:
        new_type.SetCompoundStructure(
            _structure_from(base_type, [ld.layer for ld in full]))
    except Exception:
        new_type.SetCompoundStructure(
            _structure_from(base_type, [ld.layer for ld in group_layers]))
        for m in full:
            if m.layer.Width == 0:
                dropped_membranes.append(u'{} -> {}'.format(m.mat_name, type_name))
    return new_type


def validate_groups(groups, real_layers):
    """Groups plus removed layers must add up to the full thickness."""
    total   = sum(ld.width for ld in real_layers)
    covered = sum(ld.width for ld in real_layers if ld.removed)
    for g in groups:
        covered += sum(ld.width for ld in real_layers if ld.index in g['indices'])
    return abs(covered - total) < 1e-6


def default_name_for_key(key, group_lds):
    parts = []
    for ld in group_lds:
        cm = '{:.1f}'.format(ld.width_cm).rstrip('0').rstrip('.')
        parts.append(u'{} ({}cm)'.format(ld.label, cm))
    name = u' - '.join(parts) or (TITLE + u' ' + key)
    return name[:100]


# ── Geometry ─────────────────────────────────────────────────────────────
def top_z(el):
    """Highest point of the element (its top face for a flat floor/ceiling)."""
    bb = el.get_BoundingBox(None)
    return bb.Max.Z if bb is not None else None


def place_top_at(el, wanted_top, notes, label):
    """Shift 'Height Offset From Level' so the element's top lands on
    wanted_top. Measured, not assumed: whether the offset refers to the top
    or the bottom face, and any slope or shape edit, are taken as they are."""
    p = el.get_Parameter(_offset_bip())
    if p is None or p.IsReadOnly:
        notes.append(u"{}: 'Height Offset From Level' is not editable - left where it is.".format(label))
        return
    for _ in range(2):               # second pass only if Revit rounded the first
        doc.Regenerate()
        now = top_z(el)
        if now is None:
            notes.append(u"{}: its height could not be measured - check it.".format(label))
            return
        delta = wanted_top - now
        if abs(delta) < LEVEL_TOL:
            return
        p.Set(p.AsDouble() + delta)
    doc.Regenerate()
    now = top_z(el)
    if now is None or abs(wanted_top - now) >= LEVEL_TOL:
        notes.append(u"{}: could not be placed exactly - check its height.".format(label))


def copy_in_place(el):
    """Copy the element where it is. The copy keeps the boundary sketch,
    holes, slope and shape edits. Families hosted on the original are copied
    along by Revit - they are deleted from the copy (they stay on the host)."""
    new_ids = list(ElementTransformUtils.CopyElements(
        doc, List[ElementId]([el.Id]), XYZ(0, 0, 0)))
    copy = None
    for nid in new_ids:
        e = doc.GetElement(nid)
        if copy is None and isinstance(e, _host_class()):
            copy = e
    if copy is None:
        return None
    junk = [i for i in copy.GetDependentElements(ElementClassFilter(FamilyInstance))
            if i != copy.Id]
    for nid in new_ids:
        e = doc.GetElement(nid)
        if isinstance(e, FamilyInstance) and nid not in junk:
            junk.append(nid)
    if junk:
        doc.Delete(List[ElementId](junk))
    return copy


def joined_ids(el):
    try:
        return list(JoinGeometryUtils.GetJoinedElements(doc, el))
    except Exception:
        return []


def rejoin(piece, others, stats):
    """Join a new piece to what the original was joined to - only where they
    really overlap, so Revit raises no 'joined but not intersecting' warning."""
    for oid in others:
        other = doc.GetElement(oid)
        if other is None or not other.IsValidObject:
            continue
        try:
            hit = FilteredElementCollector(doc, List[ElementId]([oid])) \
                .WherePasses(ElementIntersectsElementFilter(piece)).GetElementCount()
            if not hit or JoinGeometryUtils.AreElementsJoined(doc, piece, other):
                continue
            JoinGeometryUtils.JoinGeometry(doc, other, piece)
            stats['joined'] += 1
        except Exception:
            stats['failed'] += 1


def has_shape_edits(el):
    if not isinstance(el, (Floor, RoofBase)):
        return False
    try:
        editor = el.GetSlabShapeEditor()
    except Exception:
        return False
    return editor is not None and editor.IsEnabled


def element_label(el):
    return u"{} {}".format(NOUN_CAP, get_id_value(el.Id))


def peel_one(el, plan, real_layers, host_key, base_type, notes, stats):
    """Peel one element. plan = [(key, group_layers, new_type)] top to bottom.
    Returns how many pieces it ends up as (host included)."""
    label    = element_label(el)
    orig_top = top_z(el)
    if orig_top is None:
        raise Exception(u"its height could not be measured")
    factor, why = vertical_factor(el)
    if factor is None:
        raise Exception(why)
    others = joined_ids(el)

    # 1. Copies first, while the original still has its full type.
    pieces = []
    for key, group_lds, new_type in plan:
        if key == host_key:
            pieces.append((el, group_lds, new_type, True))
            continue
        copy = copy_in_place(el)
        if copy is None:
            raise Exception(u"Revit did not copy it")
        pieces.append((copy, group_lds, new_type, False))

    # 2. Each piece gets its type, then its top goes where its top layer was:
    #    original top minus everything above it (removed layers included),
    #    scaled up on a sloped roof (layers are measured square to the slope).
    for piece, group_lds, new_type, is_host in pieces:
        first = min(ld.index for ld in group_lds)
        above = sum(ld.width for ld in real_layers if ld.index < first)
        piece.ChangeTypeId(new_type.Id)
        place_top_at(piece, orig_top - above * factor, notes,
                     label + (u" (host)" if is_host else u""))

    # 3. The original's joins carry over to the new pieces where they overlap.
    doc.Regenerate()
    for piece, _, _, is_host in pieces:
        if not is_host:
            rejoin(piece, others, stats)
    return len(pieces)


# ╦═╗╦ ╦╔╗╔
# ╠╦╝║ ║║║║
# ╩╚═╚═╝╝╚╝
#====================================================================================================
def run(kind, revit):
    """Entry point for the Floor Peeler / Ceiling Peeler buttons."""
    global doc, uidoc, app, KIND, TITLE, NOUN, NOUNS, NOUN_CAP, HOST_HINT
    global EXISTING_TYPES, membrane_layers, MEMBRANE_ANCHOR

    uidoc = revit.ActiveUIDocument
    doc   = uidoc.Document
    app   = revit.Application
    KIND  = kind
    if kind == "floor":
        TITLE, NOUN, NOUNS, NOUN_CAP = u"Floor Peeler", u"floor", u"floors", u"Floor"
    elif kind == "roof":
        TITLE, NOUN, NOUNS, NOUN_CAP = u"Roof Peeler", u"roof", u"roofs", u"Roof"
    else:
        TITLE, NOUN, NOUNS, NOUN_CAP = u"Ceiling Peeler", u"ceiling", u"ceilings", u"Ceiling"
    HOST_HINT = (u"Click the {0} that stays the ORIGINAL element: it keeps its hosted "
                 u"families, openings, tags, dimensions and joins.".format(NOUN))
    del dropped_membranes[:]
    del renamed_types[:]
    types_this_run.clear()

    # 1. Pick
    host = pick_host()
    if host is None:
        return

    # 2. Layers - membranes ride with the nearest real layer above them
    layer_data  = build_layer_data(host)
    real_layers = [ld for ld in layer_data if not ld.is_cb]
    if len(real_layers) < 2:
        bd.alert(u"This {} has fewer than two layers with thickness - nothing to peel."
                 .format(NOUN), TITLE)
        return
    membrane_layers = [ld for ld in layer_data if ld.is_cb]
    MEMBRANE_ANCHOR = {}
    for m in membrane_layers:
        before = [ld.index for ld in real_layers if ld.index < m.index]
        after  = [ld.index for ld in real_layers if ld.index > m.index]
        MEMBRANE_ANCHOR[m.index] = before[-1] if before else after[0]

    # Existing layered types for the phase-3 dropdown
    EXISTING_TYPES = []
    for t in FilteredElementCollector(doc).OfClass(_type_class()):
        try:
            cs = t.GetCompoundStructure()
            if cs is not None:
                EXISTING_TYPES.append((Element.Name.GetValue(t), get_id_value(t.Id), cs.GetWidth()))
        except Exception:
            pass
    EXISTING_TYPES.sort(key=lambda x: x[0].lower())

    # 3. Window (modeless + PushFrame so Revit stays responsive)
    win   = LayerPickerWindow(host, layer_data)
    frame = [DispatcherFrame()]

    def on_closed(s, e):
        frame[0].Continue = False

    win.Closed += on_closed
    win.Show()
    Dispatcher.PushFrame(frame[0])
    if not win.confirmed[0]:
        return

    groups, host_key, name_map, apply_to_all, type_choice = win.get_result()
    removed_layers = [ld for ld in real_layers if ld.removed]
    if not groups or (len(groups) == 1 and groups[0]['type'] == 'kept' and not removed_layers):
        bd.alert(u"No layers were selected for splitting. Nothing to do.", TITLE)
        return
    keys = [','.join(str(i) for i in g['indices']) for g in groups]
    if host_key not in keys:
        bd.alert(u"No host {} was picked in phase 2. Nothing was changed.".format(NOUN), TITLE)
        return
    if not validate_groups(groups, real_layers):
        bd.alert(u"The layer groups do not add up to the {} thickness. Nothing was changed."
                 .format(NOUN), TITLE)
        return

    # 4. Targets
    base_type = type_of(host)
    if apply_to_all:
        targets = [e for e in FilteredElementCollector(doc).OfClass(_host_class())
                   .WhereElementIsNotElementType()
                   if get_id_value(e.GetTypeId()) == get_id_value(base_type.Id)]
    else:
        targets = [host]

    skipped = []
    usable  = []
    for e in targets:
        if get_id_value(e.GroupId) != get_id_value(ElementId.InvalidElementId):
            skipped.append(u"{}: in a group - edit the group to peel it".format(element_label(e)))
        else:
            usable.append(e)
    if not usable:
        bd.alert(u"Nothing to peel.", TITLE, details=u"\n".join(skipped) or None)
        return

    shaped = [e for e in usable if has_shape_edits(e)]
    if shaped:
        # Copies keep the same shape points, so every piece follows the same
        # surface - but a variable-thickness layer does not carry over.
        if not bd.confirm(
                u"{} have shape edits (modified sub-elements).\n\nThe peeled {} keep "
                u"the same shape points, but a variable-thickness layer is not kept. "
                u"Continue?".format(bd.plural(len(shaped), NOUN, NOUNS), NOUNS),
                TITLE, default_yes=False):
            return

    # 5. Peel - one undo step, each element on its own (a failure leaves it untouched)
    notes = []
    stats = {'joined': 0, 'failed': 0}
    done  = []
    failed = list(skipped)

    t = Transaction(doc, u"{} - Split Layers".format(TITLE))
    t.Start()
    try:
        # Types are made once, outside the per-element sub-transactions, so a
        # failed element does not take a shared new type away from the others.
        plan = []
        for g, key in zip(groups, keys):
            group_lds = [next(ld for ld in real_layers if ld.index == i) for i in g['indices']]
            chosen = type_choice.get(key)
            new_type = doc.GetElement(bd.to_eid(chosen)) if chosen is not None else None
            if new_type is None:
                name = clean_type_name(name_map.get(key, u'') or default_name_for_key(key, group_lds))
                new_type = make_type_for_group(base_type, group_lds, name)
            plan.append((key, group_lds, new_type))

        for e in usable:
            st = SubTransaction(doc)
            st.Start()
            try:
                n = peel_one(e, plan, real_layers, host_key, base_type, notes, stats)
                st.Commit()
                done.append((element_label(e), n))
            except Exception as ex:
                if st.HasStarted() and not st.HasEnded():
                    st.RollBack()
                failed.append(u"{}: {}".format(element_label(e), ex))
        status = t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise

    if status != TransactionStatus.Committed:
        bd.alert(u"Revit rolled back the change ({}). Nothing was changed.".format(status), TITLE)
        return

    # 6. Report
    made = sum(n for _, n in done)
    if done:
        msg = u"Peeled {} into {} {}.".format(
            bd.plural(len(done), NOUN, NOUNS), made, NOUNS if made != 1 else NOUN)
    else:
        msg = u"No {} were peeled - nothing was changed.".format(NOUNS)
    if done:
        msg += u"\nThe original {} kept its hosted elements and openings.".format(
            NOUN if len(done) == 1 else NOUNS)
    lines = []
    if removed_layers:
        lines.append(u"Removed layers (not built, space left empty): " +
                     u", ".join(ld.label for ld in removed_layers))
    if stats['joined'] or stats['failed']:
        lines.append(u"Joins carried over to the new {}: {} ({} could not be joined)".format(
            NOUNS, stats['joined'], stats['failed']))
    if renamed_types:
        lines.append(u"Same name, different layers - numbered names used:\n  " +
                     u"\n  ".join(renamed_types))
    if dropped_membranes:
        lines.append(u"Membranes Revit refused in the new types (re-add by hand):\n  " +
                     u"\n  ".join(dropped_membranes))
    if notes:
        lines.append(u"Notes:\n  " + u"\n  ".join(notes))
    if failed:
        msg += u"\n{} skipped or failed - see details.".format(bd.plural(len(failed), NOUN, NOUNS))
        lines.append(u"Skipped / failed:\n  " + u"\n  ".join(failed))
    bd.alert(msg, TITLE, details=u"\n\n".join(lines) or None)
