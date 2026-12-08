# -*- coding: utf-8 -*-

TOOL_NAME   = "MEP Filters"
__doc__ = """__________________________________________________
Description:

Colours the MEP systems in the active view, so supply, return, drainage, fire and electrical services are easy to tell apart.
Pipes and ducts are matched by System Classification, cable trays and conduits by text in their type name.
__________________________________________________
How-to:

-> Open the view you want to colour
-> Click on the button
-> Rename, recolour, add or remove filters in each group
-> Turn on "Highlight MEP after applying" to fade the building out as well
-> Click Apply Filters
-> Filters that already exist with the same name are reused
__________________________________________________
Author: Mohamed Bedair"""

# ── Imports ───────────────────────────────────────────────────────────────────
import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

# Revit DB first, so the WPF names below are never shadowed by DB classes.
from Autodesk.Revit.DB import *
from System.Collections.Generic import List
from System.Windows import HorizontalAlignment, Thickness, Visibility
from System.Windows import RoutedEventHandler, SystemParameters
from System.Windows.Controls import (Border, Button, ComboBox, Orientation, StackPanel,
                                     TextBlock, TextBox, TextChangedEventHandler)
from System.Windows.Input import MouseButtonEventHandler
from System.Windows.Media import Color as MediaColor, SolidColorBrush

from pyrevit import script
from bd_combo_search import enable_combo_search
import bd_core as bd
import bd_view_frame   # Highlight MEP on (amber frame drawn by startup.py)

# ── Revit Variables ───────────────────────────────────────────────────────────
uidoc       = __revit__.ActiveUIDocument
doc         = __revit__.ActiveUIDocument.Document
app         = __revit__.Application
active_view = doc.ActiveView
output      = script.get_output()

# ── Layout ────────────────────────────────────────────────────────────────────
NAME_W   = 230     # filter name column
VALUE_W  = 230     # classification / match text column
SWATCH_W = 56      # colour swatch column
NEW_ROW_COLOR = "#6E6E6E"

# Preset colours offered by the colour picker (filter colours are data
# colours, not theme colours).
PICKER_PRESETS = [
    "#0000FF", "#0080FF", "#8080FF", "#80FFFF", "#00BFFF", "#004080", "#3498DB", "#1A5276",
    "#FF0000", "#FF732F", "#FF8040", "#E8542A", "#C0392B", "#9E031E", "#FADBD8", "#F39C12",
    "#FFFF00", "#FFFF80", "#FFC800", "#808000", "#008000", "#27AE60", "#7DCEA0", "#00FF80",
    "#400040", "#7D2181", "#FF00FF", "#C080FF", "#6E6E6E", "#A6A6A6", "#000000", "#FFFFFF",
]

# ── Revit Parameter IDs ───────────────────────────────────────────────────────
MP_PARAM_ID   = ElementId(BuiltInParameter.RBS_SYSTEM_CLASSIFICATION_PARAM)
ELEC_PARAM_ID = ElementId(BuiltInParameter.SYMBOL_NAME_PARAM)

# ── Category Groups ───────────────────────────────────────────────────────────
HVAC_CATS = [
    BuiltInCategory.OST_DuctSystem,
    BuiltInCategory.OST_DuctAccessory,
    BuiltInCategory.OST_DuctCurves,
    BuiltInCategory.OST_DuctFitting,
    BuiltInCategory.OST_FlexDuctCurves,
    BuiltInCategory.OST_DuctTerminal,
]
PIPE_CATS = [
    BuiltInCategory.OST_PipeCurves,
    BuiltInCategory.OST_PipeFitting,
    BuiltInCategory.OST_PipeAccessory,
    BuiltInCategory.OST_FlexPipeCurves,
    BuiltInCategory.OST_PipingSystem,
]
ELEC_CATS = [
    BuiltInCategory.OST_CableTray,
    BuiltInCategory.OST_CableTrayFitting,
    BuiltInCategory.OST_Conduit,
    BuiltInCategory.OST_ConduitFitting,
]

# ── Section Definitions ───────────────────────────────────────────────────────
# Each section: key, display title, column-2 label, whether it uses the
# classification combo (True) or a free-text match box (False),
# the Revit categories to filter, the parameter to match on,
# and the initial default rows (name, value, colour).
SECTIONS_CONFIG = [
    {
        "key":               "hvac",
        "title":             "HVAC",
        "subtitle":          "Ducts, matched by System Classification.",
        "col2_label":        "System Classification",
        "is_classification": True,
        "categories":        HVAC_CATS,
        "param_id":          MP_PARAM_ID,
        "show_warn":         True,
        "default_rows": [
            ("COORD_SUPPLY DUCTS",  "Supply Air",  "#0080FF"),
            ("COORD_RETURN DUCTS",  "Return Air",  "#FF8040"),
            ("COORD_EXHAUST DUCTS", "Exhaust Air", "#008000"),
        ],
    },
    {
        "key":               "plumbing",
        "title":             "Plumbing",
        "subtitle":          "Pipes, matched by System Classification.",
        "col2_label":        "System Classification",
        "is_classification": True,
        "categories":        PIPE_CATS,
        "param_id":          MP_PARAM_ID,
        "show_warn":         False,
        "default_rows": [
            ("COORD_COLD WATER PIPES",     "Domestic Cold Water", "#0000FF"),
            ("COORD_HOT WATER PIPES",      "Domestic Hot Water",  "#FF732F"),
            ("COORD_SUPPLY CHILLED WATER", "Hydronic Supply",     "#8080FF"),
            ("COORD_RETURN CHILLED WATER", "Hydronic Return",     "#FFFF80"),
            ("COORD_DRAINAGE",             "Sanitary",            "#400040"),
        ],
    },
    {
        "key":               "fire",
        "title":             "Fire Protection",
        "subtitle":          "Fire pipes, matched by System Classification.",
        "col2_label":        "System Classification",
        "is_classification": True,
        "categories":        PIPE_CATS,
        "param_id":          MP_PARAM_ID,
        "show_warn":         False,
        "default_rows": [
            ("COORD_FIRE PIPES",  "Fire Protection Wet",   "#FF0000"),
            ("COORD_NOVEC PIPES", "Fire Protection Other", "#808000"),
        ],
    },
    {
        "key":               "electric",
        "title":             "Electrical",
        "subtitle":          "Cable trays and conduits, matched by text in their type name.",
        "col2_label":        "Type name contains",
        "is_classification": False,
        "categories":        ELEC_CATS,
        "param_id":          ELEC_PARAM_ID,
        "show_warn":         False,
        "default_rows": [
            ("COORD_ELECTRIC TRAYS", "_E_", "#FFFF00"),
            ("COORD_ICT TRAYS",      "_T_", "#80FFFF"),
        ],
    },
]


# ── Linked-File Scanner ───────────────────────────────────────────────────────
def get_linked_system_classifications():
    values = set()
    link_instances = FilteredElementCollector(doc).OfClass(RevitLinkInstance).ToElements()
    for link_inst in link_instances:
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            continue
        for bic in [BuiltInCategory.OST_DuctSystem, BuiltInCategory.OST_PipingSystem]:
            try:
                collector = (FilteredElementCollector(link_doc)
                             .OfCategory(bic)
                             .WhereElementIsNotElementType())
                for elem in collector:
                    param = elem.get_Parameter(BuiltInParameter.RBS_SYSTEM_CLASSIFICATION_PARAM)
                    if param and param.HasValue:
                        val = param.AsString()
                        if val and val.strip():
                            values.add(val.strip())
            except Exception:
                pass
    return sorted(values)


# ── Revit Filter Helpers ──────────────────────────────────────────────────────
def get_existing_filter(filter_name):
    for f in FilteredElementCollector(doc).OfClass(ParameterFilterElement).ToElements():
        if f.Name == filter_name:
            return f
    return None


def is_filter_applied_to_view(view, filter_id):
    return filter_id in view.GetFilters()


def _get_pattern_elements():
    all_fill = FilteredElementCollector(doc).OfClass(FillPatternElement).ToElements()
    solid_fp = next(p for p in all_fill if p.GetFillPattern().IsSolidFill)
    all_line = FilteredElementCollector(doc).OfClass(LinePatternElement).ToElements()
    solid_lp_id = all_line[0].GetSolidPatternId()
    return solid_fp, solid_lp_id


def _build_overrides(rgb):
    solid_fp, solid_lp_id = _get_pattern_elements()
    rv_color = Color(rgb[0], rgb[1], rgb[2])
    ogs = OverrideGraphicSettings()
    ogs.SetSurfaceForegroundPatternId(solid_fp.Id)
    ogs.SetSurfaceForegroundPatternColor(rv_color)
    ogs.SetSurfaceBackgroundPatternId(solid_fp.Id)
    ogs.SetSurfaceBackgroundPatternColor(rv_color)
    ogs.SetProjectionLinePatternId(solid_lp_id)
    ogs.SetProjectionLineColor(rv_color)
    ogs.SetProjectionLineWeight(1)
    return ogs


def create_view_filter(filter_name, cats, param_id, param_value, rgb):
    overrides       = _build_overrides(rgb)
    existing_filter = get_existing_filter(filter_name)

    if existing_filter is not None:
        if is_filter_applied_to_view(active_view, existing_filter.Id):
            output.print_md("**Skipped (already applied):** {}".format(filter_name))
        else:
            active_view.AddFilter(existing_filter.Id)
            active_view.SetFilterOverrides(existing_filter.Id, overrides)
            output.print_md("**Applied existing filter:** {}".format(filter_name))
    else:
        cats_ids    = [ElementId(c) for c in cats]
        pvp         = ParameterValueProvider(param_id)
        if app.VersionNumber <= "2021":
            rule = FilterStringRule(pvp, FilterStringContains(), param_value, True)
        else:
            rule = FilterStringRule(pvp, FilterStringContains(), param_value)
        elem_filter = ElementParameterFilter(rule)
        view_filter = ParameterFilterElement.Create(
            doc, filter_name, List[ElementId](cats_ids), elem_filter
        )
        active_view.AddFilter(view_filter.Id)
        active_view.SetFilterOverrides(view_filter.Id, overrides)
        output.print_md("**Created new filter:** {}".format(filter_name))



# ── Colours ───────────────────────────────────────────────────────────────────
def hex_to_rgb(value):
    """'#RRGGBB' -> (r, g, b), or None if it is not a colour."""
    h = (value or "").strip().lstrip("#")
    if len(h) != 6:
        return None
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return None


def color_brush(value):
    rgb = hex_to_rgb(value) or (110, 110, 110)
    return SolidColorBrush(MediaColor.FromRgb(rgb[0], rgb[1], rgb[2]))


def pick_color(owner, start_hex):
    """Themed colour picker. Returns '#RRGGBB', or None when cancelled."""
    win = bd.load_window(__file__, "picker.xaml")
    win.Owner = owner
    chips = win.FindName("pnlChips")
    preview = win.FindName("bdPreview")
    hexbox = win.FindName("txtHex")
    bad = win.FindName("txtBad")
    chip_style = win.FindResource("Chip")
    state = {"result": None}

    def show(value):
        ok = hex_to_rgb(value) is not None
        bad.Visibility = Visibility.Collapsed if ok else Visibility.Visible
        if ok:
            preview.Background = color_brush(value)
        return ok

    def on_chip(sender, args):
        hexbox.Text = sender.Tag

    for value in PICKER_PRESETS:
        chip = Border()
        chip.Style = chip_style
        chip.Background = color_brush(value)
        chip.Tag = value
        chip.ToolTip = value
        chip.MouseLeftButtonDown += MouseButtonEventHandler(on_chip)
        chips.Children.Add(chip)

    hexbox.TextChanged += TextChangedEventHandler(lambda s, e: show(hexbox.Text))
    hexbox.Text = start_hex
    show(start_hex)

    def on_ok(sender, args):
        value = hexbox.Text.strip()
        if not show(value):
            return
        rgb = hex_to_rgb(value)
        state["result"] = "#{0:02X}{1:02X}{2:02X}".format(*rgb)
        win.Close()

    win.FindName("btnOk").Click += RoutedEventHandler(on_ok)
    win.FindName("btnCancel").Click += RoutedEventHandler(lambda s, e: win.Close())

    owner.IsEnabled = False
    try:
        bd.show_modal(win)
    finally:
        owner.IsEnabled = True
        owner.Activate()
    return state["result"]


# ── Main Dialog ───────────────────────────────────────────────────────────────
# Column widths and the gap after each column: name, value, colour, remove.
COLUMNS = ((NAME_W, 8), (VALUE_W, 8), (SWATCH_W, 4), (28, 0))


def _line():
    line = StackPanel()
    line.Orientation = Orientation.Horizontal
    return line


def _place(line, element, column):
    width, gap = COLUMNS[column]
    element.Width = width
    element.Margin = Thickness(0, 0, gap, 0)
    line.Children.Add(element)
    return element


HIGHLIGHT_AFTER = [False]   # "Highlight MEP after applying" toggle


def show_filter_dialog(classifications, fallback_used):
    win = bd.load_window(__file__)
    try:
        win.MaxHeight = SystemParameters.WorkArea.Height * 0.92
    except Exception:
        pass
    host = win.FindName("pnlSections")
    msg = win.FindName("txtMsg")
    if fallback_used:
        win.FindName("pnlNoLinks").Visibility = Visibility.Visible

    card_style = win.FindResource("Card")
    section_style = win.FindResource("Section")
    sub_style = win.FindResource("Sub")
    swatch_style = win.FindResource("Swatch")
    icon_style = win.FindResource("IconBtn")
    ghost_style = win.FindResource("GhostBtn")

    sections = []
    confirmed = [False]

    def add_row(sec, name, value, color):
        row = {"color": [color]}
        grid = _line()
        grid.Margin = Thickness(0, 0, 0, 6)

        name_tb = _place(grid, TextBox(), 0)
        name_tb.Text = name

        if sec["is_classification"]:
            widget = ComboBox()
            for item in classifications:
                widget.Items.Add(item)
            if value in classifications:
                widget.SelectedItem = value
            elif widget.Items.Count > 0:
                widget.SelectedIndex = 0
        else:
            widget = TextBox()
            widget.Text = value
        _place(grid, widget, 1)

        swatch = _place(grid, Button(), 2)
        swatch.Style = swatch_style
        swatch.Background = color_brush(color)
        swatch.ToolTip = color

        remove = _place(grid, Button(), 3)
        remove.Style = icon_style
        remove.Content = u"\uE711"          # Cancel glyph (Segoe MDL2 Assets)
        remove.ToolTip = "Remove this filter"

        def on_swatch(s, e, _row=row, _btn=swatch):
            picked = pick_color(win, _row["color"][0])
            if picked:
                _row["color"][0] = picked
                _btn.Background = color_brush(picked)
                _btn.ToolTip = picked

        def on_remove(s, e, _sec=sec, _row=row):
            _sec["rows"].remove(_row)
            _sec["rows_panel"].Children.Remove(_row["grid"])

        swatch.Click += RoutedEventHandler(on_swatch)
        remove.Click += RoutedEventHandler(on_remove)

        row.update({"grid": grid, "name": name_tb, "value": widget})
        sec["rows"].append(row)
        sec["rows_panel"].Children.Add(grid)

    for cfg in SECTIONS_CONFIG:
        sec = dict(cfg)
        sec["rows"] = []

        card = Border()
        card.Style = card_style
        card.Margin = Thickness(0, 0, 0, 10)
        body = StackPanel()
        card.Child = body

        title = TextBlock()
        title.Style = section_style
        title.Text = cfg["title"].upper()
        title.Margin = Thickness(0, 0, 0, 2)
        body.Children.Add(title)

        sub = TextBlock()
        sub.Style = sub_style
        sub.FontSize = 11
        sub.Text = cfg.get("subtitle", "")
        sub.Margin = Thickness(0, 0, 0, 10)
        body.Children.Add(sub)

        heads = _line()
        heads.Margin = Thickness(0, 0, 0, 4)
        for text, column in (("Filter name", 0), (cfg["col2_label"], 1), ("Colour", 2)):
            head = _place(heads, TextBlock(), column)
            head.Style = sub_style
            head.FontSize = 11
            head.Text = text
        body.Children.Add(heads)

        rows_panel = StackPanel()
        body.Children.Add(rows_panel)
        sec["rows_panel"] = rows_panel

        for (def_name, def_value, def_color) in cfg["default_rows"]:
            add_row(sec, def_name, def_value, def_color)

        add_btn = Button()
        add_btn.Style = ghost_style
        add_btn.Content = "+ Add filter"
        add_btn.HorizontalAlignment = HorizontalAlignment.Left
        add_btn.Margin = Thickness(0, 4, 0, 0)

        def on_add(s, e, _sec=sec):
            add_row(_sec, "COORD_NEW FILTER", "", NEW_ROW_COLOR)
        add_btn.Click += RoutedEventHandler(on_add)
        body.Children.Add(add_btn)

        host.Children.Add(card)
        sections.append(sec)

    def on_apply(sender, args):
        for sec in sections:
            for i, row in enumerate(sec["rows"]):
                where = "{0}, row {1}".format(sec["title"], i + 1)
                if not row["name"].Text.strip():
                    msg.Text = "Give the filter a name ({0}).".format(where)
                    row["name"].Focus()
                    return
                if sec["is_classification"]:
                    if row["value"].SelectedIndex < 0:
                        msg.Text = "Choose a System Classification ({0}).".format(where)
                        return
                elif not row["value"].Text.strip():
                    msg.Text = "Enter the text to look for in the type name ({0}).".format(where)
                    row["value"].Focus()
                    return
        confirmed[0] = True
        HIGHLIGHT_AFTER[0] = bool(win.FindName("chkHighlight").IsChecked)
        win.Close()

    win.FindName("btnApply").Click += RoutedEventHandler(on_apply)
    win.FindName("btnCancel").Click += RoutedEventHandler(lambda s, e: win.Close())

    enable_combo_search(win)
    bd.show_modal(win, __revit__)

    if not confirmed[0]:
        return None

    result = []
    for sec in sections:
        filters = []
        for row in sec["rows"]:
            if sec["is_classification"]:
                value = str(row["value"].SelectedItem)
            else:
                value = row["value"].Text.strip()
            filters.append({
                "name":  row["name"].Text.strip(),
                "value": value,
                "color": hex_to_rgb(row["color"][0]) or (110, 110, 110),
            })
        result.append({
            "categories": sec["categories"],
            "param_id":   sec["param_id"],
            "filters":    filters,
        })
    return result


# ── Entry Point ───────────────────────────────────────────────────────────────

# 1. Scan linked files for System Classification values
linked_classifications = get_linked_system_classifications()
fallback_used          = len(linked_classifications) == 0

if fallback_used:
    # Build a deduplicated, sorted list from all classification default rows
    defaults = set()
    for cfg in SECTIONS_CONFIG:
        if cfg["is_classification"]:
            for (_, col2, _) in cfg["default_rows"]:
                defaults.add(col2)
    linked_classifications = sorted(defaults)

# 2. Show dialog
result_sections = show_filter_dialog(linked_classifications, fallback_used)

if result_sections is None:
    script.exit()

# 3. Create / apply all filters in one transaction
t = Transaction(doc, TOOL_NAME)
t.Start()
try:
    for sec in result_sections:
        for f in sec["filters"]:
            create_view_filter(
                f["name"],
                sec["categories"],
                sec["param_id"],
                f["value"],
                f["color"],
            )
    if HIGHLIGHT_AFTER[0]:
        bd_view_frame.apply_mep_highlight(active_view)   # no-op if already on
    t.Commit()
except Exception as err:
    t.RollBack()
    bd.alert("The filters could not be applied, nothing was changed.\n\n{0}".format(err), TOOL_NAME)
