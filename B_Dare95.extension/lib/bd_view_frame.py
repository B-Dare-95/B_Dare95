# -*- coding: utf-8 -*-
"""View mode frames: Highlight MEP and X-Ray.

Draws a coloured frame with a label around every visible view that is in a
special display mode, the way Revit frames a view in Temporary Hide/Isolate:
  - amber "Highlight MEP" for Highlight MEP
  - yellow "X-Ray Mode" for X-Ray Model and X-Ray by Category
Also keeps the Highlight MEP button icon in step with the active view.

Highlight MEP and X-Ray Model are read from the view's own graphics (Walls at
the marker transparency and Lines hidden; X-Ray Model also makes Ducts and
Pipes see-through, Highlight MEP leaves them solid), so their frames survive
closing and reopening the model and disappear if someone clears the overrides
by hand. X-Ray by Category marks the view itself (a small data entity on the
view, set on Apply and removed on Restore View), since the categories it
makes see-through are the user's choice.

Armed once per session from startup.py (re-arm safe on pyRevit reload).
The frame is a separate see-through window owned by Revit's main window:
clicks pass through it to the view.
"""

import os

import clr
clr.AddReference("System")                 # System.Uri lives in System.dll
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Drawing")

from System import DateTime, EventHandler, Guid, IntPtr, String, Uri
from System.Collections.Generic import List
from System.Windows.Interop import HwndSource, WindowInteropHelper
from System.Windows.Markup import XamlReader
from System.Windows.Media.Imaging import BitmapCacheOption, BitmapImage

from Autodesk.Revit.DB import (BuiltInCategory, Category, DisplayStyle,
                               OverrideGraphicSettings, TemporaryViewMode)
from Autodesk.Revit.DB.ExtensibleStorage import (AccessLevel, Entity, Schema,
                                                 SchemaBuilder)
from Autodesk.Revit.UI.Events import IdlingEventArgs


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKER_TRANSPARENCY = 95          # Highlight MEP sets Walls to this surface transparency
FRAME_THICKNESS = 3
# mode -> (frame colour, label); Revit's own Temporary Hide/Isolate frame is cyan
MODES = {
    "mep":  ("#F5A000", "Highlight MEP"),     # amber
    "xray": ("#FFD60A", "X-Ray Mode"),        # yellow
    "xray_mep": ("#FFD60A", "X-Ray Mode + Highlight MEP"),
}
XRAY_SCHEMA_GUID = "743d8343-924d-45a5-8575-13b2b3c06b35"   # X-Ray by Category marker
XRAY_SCHEMA_NAME = "BD_XRayByCategory"
TEMP_MODE_INSET = 4               # sit inside Revit's own frame when that one is showing
THROTTLE_MS = 200

BUTTON_TEXT = "Highlight MEP"
_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_BUTTON_DIR = os.path.join(
    os.path.dirname(_HERE), "B-Dare95.tab", "Inspection.panel", "col2.stack",
    "Highlight MEP.pushbutton")

_ENV_KEY = "BDARE_VIEW_FRAME"            # [idling handler, open frame windows]
_ENV_BUTTON = "BDARE_HIGHLIGHT_MEP_BUTTON"  # [Revit ribbon button, bundle folder]

_FRAME_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        WindowStyle="None" AllowsTransparency="True" Background="Transparent"
        ShowInTaskbar="False" ShowActivated="False" ResizeMode="NoResize"
        Focusable="False" IsHitTestVisible="False" Topmost="False">
  <Grid>
    <Border BorderBrush="{color}" BorderThickness="{thickness}"/>
    <Border HorizontalAlignment="Right" VerticalAlignment="Top"
            Background="{color}" Padding="8,2,8,3">
      <TextBlock Text="{label}" FontFamily="Segoe UI" FontSize="12"
                 FontWeight="SemiBold" Foreground="#000000"/>
    </Border>
  </Grid>
</Window>
"""

_state = {"last": DateTime.MinValue, "windows": {}, "button_on": None}


# ---------------------------------------------------------------------------
# Highlight state of a view
# ---------------------------------------------------------------------------
def _marker_graphics(view):
    """Walls at the marker transparency and Lines hidden: set by both
    Highlight MEP and X-Ray Model."""
    if view is None or view.IsTemplate:
        return False
    doc = view.Document
    walls = Category.GetCategory(doc, BuiltInCategory.OST_Walls)
    lines = Category.GetCategory(doc, BuiltInCategory.OST_Lines)
    if walls is None:
        return False
    if view.GetCategoryOverrides(walls.Id).Transparency != MARKER_TRANSPARENCY:
        return False
    return lines is None or view.GetCategoryHidden(lines.Id)


def _mep_see_through(view):
    """X-Ray Model makes Ducts and Pipes see-through; Highlight MEP doesn't."""
    doc = view.Document
    for bic in (BuiltInCategory.OST_DuctCurves, BuiltInCategory.OST_PipeCurves):
        cat = Category.GetCategory(doc, bic)
        if cat is not None and view.GetCategoryOverrides(cat.Id).Transparency == MARKER_TRANSPARENCY:
            return True
    return False


def is_mep_highlighted(view):
    """True when the view is in Highlight MEP mode: read from its graphics, or
    from the X-Ray by Category marker when X-Ray was applied on top of it
    (X-Ray may change the faded categories the graphics check reads)."""
    try:
        if _marker_graphics(view) and not _mep_see_through(view):
            return True
    except Exception:
        pass
    return xray_with_mep(view)


def is_xray_model(view):
    """True when X-Ray Model has made the whole view see-through."""
    try:
        return _marker_graphics(view) and _mep_see_through(view)
    except Exception:
        return False


# -- Highlight MEP for other tools (MEP Filters, MEP Tracer) -----------------
# Same look as the Highlight MEP button: Shaded, Lines hidden, and these
# categories faded to the marker transparency. Unlike the button, it keeps
# each category's other overrides and can be undone exactly (snapshot).
MEP_FADE_NAMES = [
    'Walls', 'Columns', 'Floors', 'Ceilings', 'Doors', 'Furniture', 'Parking',
    'Parts', 'Casework', 'Curtain', 'Planting', 'Railing', 'Ramps', 'Roads',
    'Roofs', 'Site', 'Stairs', 'Structural', 'Specialty Equipment',
    'Topography', 'Windows', 'Generic Models', 'Entourage',
]


def _mep_fade_categories(doc):
    names = [n.lower() for n in MEP_FADE_NAMES]
    return [c for c in doc.Settings.Categories
            if any(n in c.Name.lower() for n in names)]


def mep_fade_keys(doc):
    """Category id numbers Highlight MEP fades; every other category is one it
    keeps solid (the MEP side)."""
    return set(_id_value(c.Id) for c in _mep_fade_categories(doc))


def apply_mep_highlight(view):
    """Turn Highlight MEP on in *view*. Call inside a transaction.
    Returns a snapshot for restore_mep_highlight, or None when the view was
    already highlighted (then nothing is changed)."""
    if is_mep_highlighted(view):
        return None
    doc = view.Document
    snap = {"style": view.DisplayStyle, "lines": None, "overrides": []}
    lines = Category.GetCategory(doc, BuiltInCategory.OST_Lines)
    try:
        view.DisplayStyle = DisplayStyle.Shading
    except Exception:
        pass
    if lines is not None:
        try:
            snap["lines"] = view.GetCategoryHidden(lines.Id)
            view.SetCategoryHidden(lines.Id, True)
        except Exception:
            snap["lines"] = None
    for cat in _mep_fade_categories(doc):
        try:
            current = view.GetCategoryOverrides(cat.Id)
            snap["overrides"].append((cat.Id, OverrideGraphicSettings(current)))
            ogs = OverrideGraphicSettings(current)
            ogs.SetSurfaceTransparency(MARKER_TRANSPARENCY)
            view.SetCategoryOverrides(cat.Id, ogs)
        except Exception:
            continue
    if is_xray_by_category(view):
        mark_xray(view, True, with_mep=True)    # frame: X-Ray Mode + Highlight MEP
    return snap


def restore_mep_highlight(view, snap):
    """Put back what apply_mep_highlight changed. Call inside a transaction."""
    if not snap:
        return
    doc = view.Document
    for cat_id, ogs in snap["overrides"]:
        try:
            view.SetCategoryOverrides(cat_id, ogs)
        except Exception:
            pass
    lines = Category.GetCategory(doc, BuiltInCategory.OST_Lines)
    if lines is not None and snap["lines"] is not None:
        try:
            view.SetCategoryHidden(lines.Id, snap["lines"])
        except Exception:
            pass
    try:
        view.DisplayStyle = snap["style"]
    except Exception:
        pass
    if xray_with_mep(view):
        mark_xray(view, True, with_mep=False)   # X-Ray stays, Highlight MEP is gone


# -- MEP Tracer mode ---------------------------------------------------------
# MEP Tracer ends after each trace with the branch selected and Highlight MEP
# on. The mode lasts until the selection is cleared (Esc or clicking empty
# space): an Idling check then puts the view back from its snapshot.
_ENV_TRACER = "BDARE_MEP_TRACER_MODE"     # [Idling handler, {doc key: entry}]
TRACER_THROTTLE_MS = 300
_tracer = {"last": DateTime.MinValue}


def _tracer_holder():
    from pyrevit.coreutils import envvars
    return envvars.get_pyrevit_env_var(_ENV_TRACER)


def _doc_key(doc):
    return doc.GetHashCode()


def tracer_entry(doc):
    """{'view_id', 'snap', 'doc'} while MEP Tracer mode is on in *doc*, else None."""
    holder = _tracer_holder()
    if holder is None:
        return None
    return holder[1].get(_doc_key(doc))


def tracer_begin(uiapp, view, snap):
    """Start MEP Tracer mode for *view* (snap from apply_mep_highlight)."""
    from pyrevit.coreutils import envvars
    holder = _tracer_holder()
    if holder is None:
        handler = EventHandler[IdlingEventArgs](_tracer_idle)
        uiapp.Idling += handler
        holder = List[object]()
        holder.Add(handler)
        holder.Add({})
        envvars.set_pyrevit_env_var(_ENV_TRACER, holder)
    holder[1][_doc_key(view.Document)] = {"view_id": view.Id, "snap": snap,
                                          "doc": view.Document}


def tracer_end(doc, uiapp=None):
    """Leave MEP Tracer mode in *doc*: put the view back. Needs an API context."""
    from Autodesk.Revit.DB import Transaction
    holder = _tracer_holder()
    if holder is None:
        return
    entry = holder[1].pop(_doc_key(doc), None)
    if entry is not None:
        try:
            view = doc.GetElement(entry["view_id"])
            if view is not None and doc.IsValidObject and not doc.IsReadOnly:
                t = Transaction(doc, "MEP Tracer - Exit Highlight MEP")
                t.Start()
                try:
                    restore_mep_highlight(view, entry["snap"])
                    t.Commit()
                except Exception:
                    t.RollBack()
        except Exception:
            pass
    if not holder[1] and uiapp is not None:
        _tracer_stop(uiapp)


def _tracer_stop(uiapp):
    from pyrevit.coreutils import envvars
    holder = _tracer_holder()
    if holder is None:
        return
    try:
        uiapp.Idling -= holder[0]
    except Exception:
        pass
    envvars.set_pyrevit_env_var(_ENV_TRACER, None)


def _selection_empty(uidoc):
    sel = uidoc.Selection
    try:
        if sel.GetReferences().Count:       # linked elements (Revit 2023+)
            return False
    except Exception:
        pass
    return sel.GetElementIds().Count == 0


def _tracer_idle(sender, args):
    try:
        now = DateTime.Now
        if (now - _tracer["last"]).TotalMilliseconds < TRACER_THROTTLE_MS:
            return
        _tracer["last"] = now
        holder = _tracer_holder()
        if holder is None:
            return
        for key, entry in list(holder[1].items()):
            doc = entry["doc"]
            if not doc.IsValidObject:
                holder[1].pop(key, None)
        uidoc = sender.ActiveUIDocument
        if uidoc is not None:
            doc = uidoc.Document
            if _doc_key(doc) in holder[1] and _selection_empty(uidoc):
                tracer_end(doc)
        if not holder[1]:
            _tracer_stop(sender)
    except Exception:
        pass


# -- X-Ray by Category marker (data entity on the view) ----------------------
def _xray_schema(create=False):
    guid = Guid(XRAY_SCHEMA_GUID)
    schema = Schema.Lookup(guid)
    if schema is None and create:
        builder = SchemaBuilder(guid)
        builder.SetSchemaName(XRAY_SCHEMA_NAME)
        builder.SetReadAccessLevel(AccessLevel.Public)
        builder.SetWriteAccessLevel(AccessLevel.Public)
        builder.SetDocumentation("Marks a view X-rayed by B-Dare95 X-Ray by Category.")
        builder.AddSimpleField("Tool", String)
        schema = builder.Finish()
    return schema


XRAY_TOOL = "X-Ray by Category"
XRAY_TOOL_MEP = "X-Ray by Category + Highlight MEP"


def mark_xray(view, on, with_mep=False):
    """Set or clear the X-Ray by Category marker. Call inside a transaction.
    with_mep: X-Ray sits on top of Highlight MEP in this view."""
    try:
        if on:
            schema = _xray_schema(create=True)
            entity = Entity(schema)
            entity.Set[String]("Tool", XRAY_TOOL_MEP if with_mep else XRAY_TOOL)
            view.SetEntity(entity)
        else:
            schema = _xray_schema()
            if schema is not None:
                view.DeleteEntity(schema)
        return True
    except Exception:
        return False


def is_xray_by_category(view):
    try:
        if view is None or view.IsTemplate:
            return False
        schema = _xray_schema()
        if schema is None:
            return False
        return view.GetEntity(schema).IsValid()
    except Exception:
        return False


def xray_with_mep(view):
    """True when X-Ray by Category was applied on top of Highlight MEP."""
    try:
        if view is None or view.IsTemplate:
            return False
        schema = _xray_schema()
        if schema is None:
            return False
        entity = view.GetEntity(schema)
        if not entity.IsValid():
            return False
        return entity.Get[String]("Tool") == XRAY_TOOL_MEP
    except Exception:
        return False


def view_mode(view):
    """'xray_mep', 'xray', 'mep' or None for a view."""
    if is_xray_by_category(view):
        return "xray_mep" if xray_with_mep(view) else "xray"
    if is_xray_model(view):
        return "xray"
    if is_mep_highlighted(view):
        return "mep"
    return None


def _temp_mode_active(view):
    """True while Revit draws its own frame on the view."""
    try:
        if view.IsTemporaryHideIsolateActive():
            return True
    except Exception:
        pass
    try:
        if view.IsTemporaryViewPropertiesModeEnabled():
            return True
    except Exception:
        pass
    try:
        return view.IsInTemporaryViewMode(TemporaryViewMode.RevealHiddenElements)
    except Exception:
        return False


def _id_value(element_id):
    try:
        return element_id.Value
    except AttributeError:
        return element_id.IntegerValue


# ---------------------------------------------------------------------------
# Which views are on screen
# ---------------------------------------------------------------------------
def _rect_ok(r):
    return (r.Right - r.Left) > 80 and (r.Bottom - r.Top) > 80 and r.Left > -10000


def _overlap(a, b):
    return not (a.Right <= b.Left or b.Right <= a.Left or
                a.Bottom <= b.Top or b.Bottom <= a.Top)


def _visible_views(uidoc):
    """(UIView, rectangle) for the active view plus any tiled views beside it.
    Background tabs share the active view's rectangle, so they are skipped."""
    active = uidoc.ActiveView
    if active is None:
        return []
    uiviews = list(uidoc.GetOpenUIViews())
    first = [u for u in uiviews if u.ViewId == active.Id]
    if not first:
        return []
    result = []
    rect = first[0].GetWindowRectangle()
    if _rect_ok(rect):
        result.append((first[0], rect))
    for uiview in uiviews:
        if uiview.ViewId == active.Id:
            continue
        try:
            r = uiview.GetWindowRectangle()
        except Exception:
            continue
        if not _rect_ok(r):
            continue
        if any(_overlap(r, taken) for _, taken in result):
            continue
        result.append((uiview, r))
    return result


# ---------------------------------------------------------------------------
# Frame windows
# ---------------------------------------------------------------------------
def _click_through(hwnd):
    """Let clicks fall through to Revit and never take focus."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        handle = ctypes.c_void_p(hwnd.ToInt64())
        style = user32.GetWindowLongW(handle, -20)           # GWL_EXSTYLE
        style |= 0x20 | 0x80 | 0x80000 | 0x08000000          # TRANSPARENT, TOOLWINDOW, LAYERED, NOACTIVATE
        user32.SetWindowLongW(handle, -20, style)
    except Exception:
        pass


def _new_frame(uiapp, mode):
    color, label = MODES[mode]
    xaml = _FRAME_XAML.replace("{color}", color)\
                      .replace("{thickness}", str(FRAME_THICKNESS))\
                      .replace("{label}", label)
    win = XamlReader.Parse(xaml)
    helper = WindowInteropHelper(win)
    try:
        helper.Owner = uiapp.MainWindowHandle
    except Exception:
        pass
    hwnd = helper.EnsureHandle()
    _click_through(hwnd)
    return win


def _place(win, rect, inset):
    """Position the frame over a view rectangle given in screen pixels."""
    sx = sy = 1.0
    try:
        src = HwndSource.FromHwnd(WindowInteropHelper(win).Handle)
        m = src.CompositionTarget.TransformFromDevice
        sx, sy = m.M11, m.M22
    except Exception:
        pass
    left = (rect.Left + inset) * sx
    top = (rect.Top + inset) * sy
    width = max(0.0, (rect.Right - rect.Left - 2 * inset) * sx)
    height = max(0.0, (rect.Bottom - rect.Top - 2 * inset) * sy)
    if (win.Left, win.Top, win.Width, win.Height) != (left, top, width, height):
        win.Left, win.Top, win.Width, win.Height = left, top, width, height


def _close(win):
    try:
        win.Close()
    except Exception:
        pass


def _window_of(entry):
    """Frame window from a windows-dict value ((window, mode), or a bare
    window left by an older version before a pyRevit reload)."""
    return entry[0] if isinstance(entry, tuple) else entry


def close_all():
    for entry in list(_state["windows"].values()):
        _close(_window_of(entry))
    _state["windows"].clear()


# ---------------------------------------------------------------------------
# Ribbon button icon
# ---------------------------------------------------------------------------
def remember_button(pyrevit_button, bundle_dir):
    """Called by Highlight MEP so the icon can follow the active view."""
    try:
        from pyrevit.coreutils import envvars
        holder = List[object]()
        holder.Add(pyrevit_button.get_rvtapi_object())
        holder.Add(bundle_dir)
        envvars.set_pyrevit_env_var(_ENV_BUTTON, holder)
    except Exception:
        pass


def _find_button(uiapp):
    try:
        from pyrevit.coreutils import envvars
        held = envvars.get_pyrevit_env_var(_ENV_BUTTON)
        if held is not None and held[0] is not None:
            return held[0], held[1]
    except Exception:
        pass
    try:
        for panel in uiapp.GetRibbonPanels("B-Dare95"):
            for item in panel.GetItems():
                if item.ItemText == BUTTON_TEXT:
                    return item, _DEFAULT_BUTTON_DIR
    except Exception:
        pass
    return None, None


def _dpi_scale():
    try:
        from System.Drawing import Graphics
        g = Graphics.FromHwnd(IntPtr.Zero)
        try:
            return g.DpiX / 96.0
        finally:
            g.Dispose()
    except Exception:
        return 1.0


def _bitmap(path, size):
    bmp = BitmapImage()
    bmp.BeginInit()
    bmp.UriSource = Uri(path)
    bmp.CacheOption = BitmapCacheOption.OnLoad
    bmp.DecodePixelWidth = int(round(size))
    bmp.EndInit()
    bmp.Freeze()
    return bmp


def icon_path(bundle_dir, on):
    """on/off icon of the Highlight MEP button."""
    return os.path.join(bundle_dir, ("on" if on else "off") + ".png")


def _update_button(uiapp, on):
    if _state["button_on"] == on:
        return
    button, bundle_dir = _find_button(uiapp)
    if button is None or not bundle_dir:
        return
    path = icon_path(bundle_dir, on)
    if not os.path.isfile(path):
        return
    try:
        s = _dpi_scale()
        button.Image = _bitmap(path, 16 * s)
        button.LargeImage = _bitmap(path, 24 * s)
        _state["button_on"] = on
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Sync on Idling
# ---------------------------------------------------------------------------
def sync(uiapp):
    desired = {}
    active_on = False
    uidoc = uiapp.ActiveUIDocument
    if uidoc is not None:
        doc = uidoc.Document
        active_on = is_mep_highlighted(uidoc.ActiveView)
        for uiview, rect in _visible_views(uidoc):
            view = doc.GetElement(uiview.ViewId)
            mode = view_mode(view)
            if mode is not None:
                key = "{0}:{1}".format(doc.GetHashCode(), _id_value(view.Id))
                inset = TEMP_MODE_INSET if _temp_mode_active(view) else 0
                desired[key] = (rect, inset, mode)

    windows = _state["windows"]
    for key in list(windows.keys()):
        entry = windows[key]
        if (key not in desired or not isinstance(entry, tuple)
                or entry[1] != desired[key][2]):
            _close(_window_of(windows.pop(key)))      # gone, or its mode changed
    for key, (rect, inset, mode) in desired.items():
        entry = windows.get(key)
        if entry is None:
            win = _new_frame(uiapp, mode)
            windows[key] = (win, mode)
            _place(win, rect, inset)
            win.Show()
        else:
            _place(entry[0], rect, inset)

    _update_button(uiapp, active_on)


def _on_idling(sender, args):
    try:
        now = DateTime.Now
        if (now - _state["last"]).TotalMilliseconds < THROTTLE_MS:
            return
        _state["last"] = now
        sync(sender)
    except Exception:
        pass


def arm(uiapp):
    """Subscribe the Idling handler once per session (re-arm safe)."""
    from pyrevit.coreutils import envvars
    old = envvars.get_pyrevit_env_var(_ENV_KEY)
    if old is not None:
        try:
            uiapp.Idling -= old[0]
        except Exception:
            pass
        try:
            for entry in list(old[1].values()):
                _close(_window_of(entry))
        except Exception:
            pass
    handler = EventHandler[IdlingEventArgs](_on_idling)
    uiapp.Idling += handler
    holder = List[object]()
    holder.Add(handler)
    holder.Add(_state["windows"])
    envvars.set_pyrevit_env_var(_ENV_KEY, holder)
