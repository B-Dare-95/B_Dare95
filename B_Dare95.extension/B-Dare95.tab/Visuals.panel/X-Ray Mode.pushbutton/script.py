# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Makes the categories you choose see-through in the active view, or everything except them with Negate mode.
The window stays open and follows the active view, and your existing colours, patterns and halftone are kept.
__________________________________________________
How-to:

-> Open a view without a view template
-> Click on the button
-> Check the categories and set the transparency
-> Check Negate mode to X-ray everything except the checked ones
-> Click Apply; Show Edges is turned off while X-rayed, like X-Ray Model
-> A yellow "X-Ray Mode" frame shows around the view while it is X-rayed
-> Click Restore View to undo the X-ray and turn Show Edges back on
-> Closing the window restores every view it X-rayed
-> Every model category is listed, also in models that only hold links
-> With Highlight MEP on, the MEP categories it keeps solid are locked; the frame then reads "X-Ray Mode + Highlight MEP"
-> Shift+Click the button to open with Negate mode on
__________________________________________________
Author: Mohamed Bedair"""

__persistentengine__ = True

# ── Imports ────────────────────────────────────────────────────────────────────
import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

from Autodesk.Revit.DB import (Transaction, OverrideGraphicSettings,
                               FilteredElementCollector, CategoryType,
                               DisplayStyle)
from Autodesk.Revit.UI import TaskDialog, IExternalEventHandler, ExternalEvent
import bd_view_frame
from Autodesk.Revit.UI.Events import ViewActivatedEventArgs

from System import EventHandler
from System.Windows import (Visibility, Thickness, TextAlignment,
                            VerticalAlignment, RoutedEventHandler, WindowState)
from System.Windows.Controls import Border, DockPanel, Dock, TextBlock, CheckBox
from System.Windows.Input import Key
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Media import BrushConverter

from pyrevit import script, EXEC_PARAMS
from pyrevit.coreutils import envvars
import bd_core as bd

# ── Globals ────────────────────────────────────────────────────────────────────
UIAPP       = __revit__
SHIFT_CLICK = bool(EXEC_PARAMS.config_mode)   # keep config.py OUT of this bundle
ENV_KEY     = 'B_DARE95_XRAY_BY_CATEGORY'

DEFAULT_TRANSPARENCY = 95
SHADED_NEEDED = (DisplayStyle.Wireframe, DisplayStyle.HLR)
# Show Edges off while X-rayed (like X-Ray Model), back on with Restore View
EDGES_OFF = {DisplayStyle.ShadingWithEdges: DisplayStyle.Shading,
             DisplayStyle.RealisticWithEdges: DisplayStyle.Rendering}
EDGES_ON  = dict((off, on) for on, off in EDGES_OFF.items())

# ── Second press: re-focus the open window instead of opening another ──────────
_existing  = envvars.get_pyrevit_env_var(ENV_KEY)
_refocused = False
if _existing is not None:
    try:
        # A window closed while its engine was dead never cleared this entry,
        # so check the window itself before trusting it
        if _existing['window'].IsVisible:
            _existing['focus'](SHIFT_CLICK)
            _refocused = True
    except Exception:
        try:
            _existing['window'].Close()   # dead window from a broken session
        except Exception:
            pass
    if not _refocused:
        envvars.set_pyrevit_env_var(ENV_KEY, None)
if _refocused:
    script.exit()

# ── IBM Carbon palette ─────────────────────────────────────────────────────────
C_TEXT    = '#F4F4F4'
C_SUBTEXT = '#A8A8A8'
C_ACCENT  = '#F1C21B'
C_LINE    = '#393939'
C_ERROR   = '#FA4D56'
C_OK      = '#42BE65'

_brush_conv = BrushConverter()
def brush(hex_code):
    return _brush_conv.ConvertFromString(hex_code)

# ── ElementId Compatibility ────────────────────────────────────────────────────
eid_value = bd.eid_int

# ── Revit Helpers (API context only) ───────────────────────────────────────────
def view_problem(view):
    """Reason this view can't be X-rayed, or None if it can."""
    if view is None:
        return "No active view."
    if eid_value(view.ViewTemplateId) != -1:
        return "This view has a View Template. Turn it off to X-ray categories."
    try:
        if not view.AreGraphicsOverridesAllowed():
            return "This view type does not support graphic overrides."
    except Exception:
        return "This view type does not support graphic overrides."
    return None

def collect_rows(doc, view):
    """Every overridable model category, with its element count in the view
    and its current surface transparency."""
    counts = {}
    for el in FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType():
        cat = el.Category
        if cat is None:
            continue
        if cat.Parent is not None:
            cat = cat.Parent
        key = eid_value(cat.Id)
        counts[key] = counts.get(key, 0) + 1

    rows = []
    for cat in doc.Settings.Categories:
        try:
            if cat.CategoryType != CategoryType.Model:
                continue
            if not cat.get_AllowsVisibilityControl(view):
                continue
            if not view.IsCategoryOverridable(cat.Id):
                continue
            current = view.GetCategoryOverrides(cat.Id).Transparency
        except Exception:
            continue
        key = eid_value(cat.Id)
        rows.append({'id': cat.Id, 'key': key, 'name': cat.Name,
                     'count': counts.get(key, 0), 'now': current})

    rows.sort(key=lambda r: r['name'].lower())
    return rows

def set_transparency(view, row, value, report):
    """Change ONLY surface transparency; every other override on the
    category (colours, patterns, halftone, line weights) is kept."""
    try:
        current = view.GetCategoryOverrides(row['id'])
        if current.Transparency == value:
            return
        ogs = OverrideGraphicSettings(current)
        ogs.SetSurfaceTransparency(value)
        view.SetCategoryOverrides(row['id'], ogs)
        report['changed'] += 1
    except Exception as ex:
        report['failed'].append(u"{}: {}".format(row['name'], ex))

# ── XAML ───────────────────────────────────────────────────────────────────────
# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)

# ── Build Window ───────────────────────────────────────────────────────────────
window = bd.load_window(__file__)
find   = window.FindName

txt_view     = find('ViewName')
chk_negate   = find('ChkNegate')
search_box   = find('SearchBox')
search_hint  = find('SearchHint')
list_header  = find('ListHeader')
list_panel   = find('ListPanel')
chk_show_all = find('ShowAll')
btn_all      = find('BtnAll')
btn_none     = find('BtnNone')
btn_flip     = find('BtnFlip')
btn_refresh  = find('BtnRefresh')
trans_value  = find('TransValue')
trans_slider = find('TransSlider')
chk_reset    = find('ChkReset')
chk_shade    = find('ChkShade')
status_text  = find('Status')
feedback     = find('Feedback')
btn_restore  = find('BtnRestore')
btn_close    = find('BtnClose')
btn_apply    = find('BtnApply')

# Mutable containers instead of nonlocal (IronPython 2.7)
state = {
    'doc'        : None,    # Document the list was loaded from
    'view_id'    : None,    # View the list was loaded from
    'token'      : 0,       # bumps on every reload request (identity check)
    'problem'    : None,    # why the current view can't be X-rayed
    'checked'    : set(),   # checked category keys, carried across views
    'loaded_once': False,
    'closed'     : False,
    'xrayed'     : [],      # (doc, view id) X-rayed while this window is open
    'mep_on'     : False,   # Highlight MEP is on in the listed view
}
rows_ui = []

chk_negate.IsChecked = SHIFT_CLICK
trans_slider.Value   = DEFAULT_TRANSPARENCY
trans_value.Text     = "{}%".format(DEFAULT_TRANSPARENCY)
chk_reset.IsChecked  = True

# ── External Event: queued Revit API calls ─────────────────────────────────────
class JobQueueHandler(IExternalEventHandler):
    """Every Revit API call from the window goes through this queue."""
    def __init__(self):
        self.jobs = []

    def Execute(self, uiapp):
        while self.jobs:
            job = self.jobs.pop(0)
            if state['closed'] and not getattr(job, 'after_close', False):
                continue                     # window gone: only the closing restore runs
            try:
                job(uiapp)
            except Exception as ex:
                if not state['closed']:
                    set_feedback(u"Error: {}".format(ex), C_ERROR)
        if state['closed']:
            dispose_event()

    def GetName(self):
        return "X-Ray by Category"

handler   = JobQueueHandler()
ext_event = ExternalEvent.Create(handler)

def queue_job(job):
    handler.jobs.append(job)
    ext_event.Raise()

def dispose_event():
    try:
        ext_event.Dispose()
    except Exception:
        pass

def remember_xray(doc, view_id, on):
    """Keep the list of views this window has X-rayed, for the closing restore."""
    key = eid_value(view_id)
    state['xrayed'] = [(d, v) for d, v in state['xrayed']
                       if not (d.Equals(doc) and eid_value(v) == key)]
    if on:
        state['xrayed'].append((doc, view_id))

def request_load():
    state['token'] += 1
    token = state['token']
    queue_job(lambda uiapp: job_load(uiapp, token))

# ── UI Helpers ─────────────────────────────────────────────────────────────────
def set_feedback(text, color=C_SUBTEXT):
    feedback.Text       = text
    feedback.Foreground = brush(color)

def update_status():
    if state['problem']:
        list_header.Text       = "Categories"
        status_text.Text       = state['problem']
        status_text.Foreground = brush(C_ERROR)
        return
    status_text.Foreground = brush(C_SUBTEXT)
    n_checked = len([r for r in rows_ui if r['cb'].IsChecked])
    n_free = len([r for r in rows_ui if not r.get('locked')])
    if chk_negate.IsChecked:
        list_header.Text = "Categories to keep SOLID"
        status_text.Text = u"{} kept solid  \u2192  {} categories will be X-rayed".format(
            n_checked, n_free - n_checked)
    else:
        list_header.Text = "Categories to X-ray"
        status_text.Text = u"{} selected  \u2192  {} categories will be X-rayed".format(
            n_checked, n_checked)

def apply_filter():
    # Every model category is listed (models that only hold links have no
    # elements of their own to count); the search box narrows the list.
    query = search_box.Text.strip().lower()
    for r in rows_ui:
        matches = query in r['name'].lower()
        r['row'].Visibility = Visibility.Visible if matches else Visibility.Collapsed
    search_hint.Visibility = Visibility.Collapsed if search_box.Text \
                             else Visibility.Visible

def visible_rows():
    return [r for r in rows_ui if r['row'].Visibility == Visibility.Visible
            and not r.get('locked')]

def make_row(data, checked):
    border = Border()
    border.Padding         = Thickness(10, 6, 10, 6)
    border.BorderThickness = Thickness(0, 0, 0, 1)
    border.BorderBrush     = brush(C_LINE)

    dock = DockPanel()
    dock.LastChildFill = True

    now_tb = TextBlock()
    now_tb.Width             = 48
    now_tb.TextAlignment     = TextAlignment.Right
    now_tb.VerticalAlignment = VerticalAlignment.Center
    if data['now'] > 0:
        now_tb.Text       = "{}%".format(data['now'])
        now_tb.Foreground = brush(C_ACCENT)
    DockPanel.SetDock(now_tb, Dock.Right)

    cnt_tb = TextBlock()
    cnt_tb.Width             = 56
    cnt_tb.TextAlignment     = TextAlignment.Right
    cnt_tb.VerticalAlignment = VerticalAlignment.Center
    cnt_tb.Foreground        = brush(C_SUBTEXT)
    cnt_tb.Text              = str(data['count']) if data['count'] else u"\u2013"
    DockPanel.SetDock(cnt_tb, Dock.Right)

    if data.get('locked'):
        now_tb.Text       = "MEP"
        now_tb.Foreground = brush(C_SUBTEXT)
        now_tb.ToolTip    = "Kept solid by Highlight MEP"

    cb = CheckBox()
    cb.Content           = data['name']
    cb.Tag               = data['key']
    cb.VerticalAlignment = VerticalAlignment.Center
    cb.IsChecked         = checked and not data.get('locked')
    if data.get('locked'):
        cb.IsEnabled = False
        cb.ToolTip   = "Highlight MEP is on: this category stays solid"
    cb.Checked   += RoutedEventHandler(safe(on_row_checked))
    cb.Unchecked += RoutedEventHandler(safe(on_row_checked))

    dock.Children.Add(now_tb)
    dock.Children.Add(cnt_tb)
    dock.Children.Add(cb)
    border.Child = dock
    return border, cb

def rebuild_list(rows):
    if rows and not state['loaded_once']:
        # First real load: pre-check what is already X-rayed in this view
        if not chk_negate.IsChecked:
            state['checked'] = set(r['key'] for r in rows
                                   if r['now'] > 0 and not r.get('locked')
                                   and not (state['mep_on'] and r.get('faded')
                                            and r['now'] == bd_view_frame.MARKER_TRANSPARENCY))
        state['loaded_once'] = True

    list_panel.Children.Clear()
    del rows_ui[:]
    for data in rows:
        row_border, row_cb = make_row(data, data['key'] in state['checked'])
        list_panel.Children.Add(row_border)
        entry = dict(data)
        entry['row'] = row_border
        entry['cb']  = row_cb
        rows_ui.append(entry)

    apply_filter()
    update_status()

def refresh_controls(view):
    ok = state['problem'] is None
    btn_apply.IsEnabled   = ok
    btn_restore.IsEnabled = ok
    if ok and view is not None and view.DisplayStyle in SHADED_NEEDED:
        chk_shade.Visibility = Visibility.Visible
        chk_shade.IsChecked  = True
    else:
        chk_shade.Visibility = Visibility.Collapsed

# ── Jobs (run inside the External Event = valid API context) ──────────────────
def job_load(uiapp, token):
    if token != state['token']:
        return   # a newer reload was requested, skip this stale one

    uidoc = uiapp.ActiveUIDocument
    if uidoc is None:
        state['doc'], state['view_id'] = None, None
        state['problem'] = "No document is open."
        txt_view.Text = u"View: -"
        rebuild_list([])
        refresh_controls(None)
        return

    doc  = uidoc.Document
    view = doc.ActiveView
    state['doc']     = doc
    state['view_id'] = view.Id if view is not None else None
    state['problem'] = view_problem(view)
    txt_view.Text    = u"View: {}".format(view.Name) if view is not None else u"View: -"

    rows = [] if state['problem'] else collect_rows(doc, view)
    state['mep_on'] = (not state['problem']) and bd_view_frame.is_mep_highlighted(view)
    mark_mep_rows(doc, rows, state['mep_on'])
    rebuild_list(rows)
    refresh_controls(view)
    if state['mep_on']:
        set_feedback(u"Highlight MEP is on: the MEP categories it keeps solid are locked.")

def mark_mep_rows(doc, rows, mep_on):
    """Flag rows Highlight MEP fades ('faded') and, when it is on, the MEP
    categories it keeps solid ('locked': X-Ray leaves those alone)."""
    fade = bd_view_frame.mep_fade_keys(doc)
    for r in rows:
        r['faded']  = r['key'] in fade
        r['locked'] = bool(mep_on) and not r['faded']

def base_value(row, mep_on):
    """Transparency a category goes back to: Highlight MEP's fade for the
    categories it fades while it is on, otherwise none."""
    if mep_on and row.get('faded'):
        return bd_view_frame.MARKER_TRANSPARENCY
    return 0

def is_same_target(doc, view, params):
    """Identity check: is the active view still the one the list was built for?"""
    try:
        return (params['doc'] is not None and doc.Equals(params['doc'])
                and view is not None and params['view_id'] is not None
                and eid_value(view.Id) == eid_value(params['view_id']))
    except Exception:
        return False

def job_overrides(uiapp, params):
    uidoc = uiapp.ActiveUIDocument
    if uidoc is None:
        set_feedback("No document is open.", C_ERROR)
        return
    doc  = uidoc.Document
    view = doc.ActiveView

    if not is_same_target(doc, view, params):
        set_feedback("The active view changed - list reloaded. Review it and Apply again.",
                     C_ERROR)
        request_load()
        return

    problem = view_problem(view)
    if problem:
        set_feedback(problem, C_ERROR)
        return

    rows = collect_rows(doc, view)
    mep_on = bd_view_frame.is_mep_highlighted(view)
    mark_mep_rows(doc, rows, mep_on)
    locked = set(r['key'] for r in rows if r['locked'])
    if params['action'] == 'restore':
        targets, keep_solid, reset = set(), set(), True
        tx_name = "X-Ray by Category - Restore"
    else:
        all_keys = set(r['key'] for r in rows) - locked
        if params['negate']:
            targets    = all_keys - params['checked']
            keep_solid = set(params['checked'])
            tx_name    = "X-Ray by Category - Negate"
        else:
            targets    = set(params['checked']) - locked
            keep_solid = set()
            tx_name    = "X-Ray by Category"
        reset = params['reset']

    report = {'changed': 0, 'failed': []}

    t = Transaction(doc, tx_name)
    t.Start()
    try:
        if params['action'] == 'apply' and targets:
            if params['shade'] and view.DisplayStyle in SHADED_NEEDED:
                view.DisplayStyle = DisplayStyle.Shading       # shaded, edges off
            elif view.DisplayStyle in EDGES_OFF:
                view.DisplayStyle = EDGES_OFF[view.DisplayStyle]
        elif (params['action'] == 'restore' and not mep_on
              and view.DisplayStyle in EDGES_ON):
            view.DisplayStyle = EDGES_ON[view.DisplayStyle]    # Show Edges back on

        for row in rows:
            if row['locked']:
                continue                        # Highlight MEP keeps it solid
            if row['key'] in targets:
                set_transparency(view, row, params['transparency'], report)
            elif row['key'] in keep_solid:
                set_transparency(view, row, 0, report)
            elif reset:
                set_transparency(view, row, base_value(row, mep_on), report)

        # yellow frame while X-rayed: "X-Ray Mode", or "X-Ray Mode + Highlight MEP"
        bd_view_frame.mark_xray(view, params['action'] == 'apply' and bool(targets),
                                 with_mep=mep_on)

        t.Commit()
    except Exception as e:
        t.RollBack()
        set_feedback(u"Failed: {}".format(e), C_ERROR)
        return

    remember_xray(doc, view.Id, params['action'] == 'apply' and bool(targets))

    if params['action'] == 'restore':
        msg = u"View restored - {} categories updated.".format(report['changed'])
    else:
        msg = u"Done - {} categories X-rayed at {}%, {} updated.".format(
            len(targets), params['transparency'], report['changed'])

    if report['failed']:
        msg += u" {} skipped.".format(len(report['failed']))
        shown = report['failed'][:15]
        more  = len(report['failed']) - len(shown)
        detail = u"\n".join(shown)
        if more:
            detail += u"\n... and {} more".format(more)
        TaskDialog.Show("X-Ray by Category", u"Skipped categories:\n\n" + detail)
        set_feedback(msg, C_ACCENT)
    else:
        set_feedback(msg, C_OK)

    request_load()   # refresh the "Now" column

# ── Event Handlers ─────────────────────────────────────────────────────────────
def safe(fn):
    """Wrap a WPF handler so an exception shows on the feedback line instead
    of escaping into WPF input processing."""
    def wrapper(sender, args):
        try:
            fn(sender, args)
        except Exception as ex:
            try:
                set_feedback(u"UI error in {}: {}".format(fn.__name__, ex), C_ERROR)
            except Exception:
                pass
    return wrapper

def on_row_checked(sender, args):
    if sender.IsChecked:
        state['checked'].add(sender.Tag)
    else:
        state['checked'].discard(sender.Tag)
    update_status()

def on_negate_changed(sender, args):
    update_status()

def on_search(sender, args):
    apply_filter()

def on_show_all(sender, args):
    apply_filter()

def on_select_all(sender, args):
    for r in visible_rows():
        r['cb'].IsChecked = True

def on_clear(sender, args):
    for r in visible_rows():
        r['cb'].IsChecked = False

def on_flip(sender, args):
    for r in visible_rows():
        r['cb'].IsChecked = not r['cb'].IsChecked

def on_refresh(sender, args):
    set_feedback("")
    request_load()

def on_slider(sender, args):
    trans_value.Text = "{}%".format(int(trans_slider.Value))

def on_apply(sender, args):
    params = {
        'action'      : 'apply',
        'negate'      : bool(chk_negate.IsChecked),
        'checked'     : set(r['key'] for r in rows_ui if r['cb'].IsChecked),
        'transparency': int(trans_slider.Value),
        'reset'       : bool(chk_reset.IsChecked),
        'shade'       : (chk_shade.Visibility == Visibility.Visible
                         and bool(chk_shade.IsChecked)),
        'doc'         : state['doc'],
        'view_id'     : state['view_id'],
    }
    set_feedback("Working...")
    queue_job(lambda uiapp: job_overrides(uiapp, params))

def on_restore(sender, args):
    params = {'action': 'restore', 'doc': state['doc'], 'view_id': state['view_id']}
    set_feedback("Working...")
    queue_job(lambda uiapp: job_overrides(uiapp, params))

def restore_on_close(uiapp):
    """Runs after the window closes: puts back every view this window
    X-rayed (transparency off, Show Edges on, frame gone)."""
    for doc, view_id in list(state['xrayed']):
        try:
            if not doc.IsValidObject:
                continue
            view = doc.GetElement(view_id)
            if view is None or not bd_view_frame.is_xray_by_category(view):
                continue
            rows = collect_rows(doc, view)
            mep_on = bd_view_frame.is_mep_highlighted(view)
            mark_mep_rows(doc, rows, mep_on)
            report = {'changed': 0, 'failed': []}
            t = Transaction(doc, "X-Ray by Category - Restore on close")
            t.Start()
            try:
                if not mep_on and view.DisplayStyle in EDGES_ON:
                    view.DisplayStyle = EDGES_ON[view.DisplayStyle]
                for row in rows:
                    if not row['locked']:
                        set_transparency(view, row, base_value(row, mep_on), report)
                bd_view_frame.mark_xray(view, False)
                t.Commit()
            except Exception:
                t.RollBack()
        except Exception:
            continue
    state['xrayed'] = []

restore_on_close.after_close = True

def on_close_click(sender, args):
    window.Close()

def on_key(sender, args):
    if args.Key == Key.Escape:
        window.Close()

def on_view_activated(sender, args):
    if state['closed']:
        return
    set_feedback("")
    request_load()

view_activated_delegate = EventHandler[ViewActivatedEventArgs](safe(on_view_activated))

def on_closed(sender, args):
    state['closed'] = True
    try:
        UIAPP.ViewActivated -= view_activated_delegate
    except Exception:
        pass
    envvars.set_pyrevit_env_var(ENV_KEY, None)
    if state['xrayed']:
        queue_job(restore_on_close)          # the event is disposed once it has run
    else:
        dispose_event()

def focus_window(shift):
    """Called when the button is pressed while the window is already open."""
    if state['closed']:
        raise RuntimeError("window already closed")
    if window.WindowState == WindowState.Minimized:
        window.WindowState = WindowState.Normal
    window.Activate()
    if shift:
        chk_negate.IsChecked = True
    request_load()

# ── Wire Events ────────────────────────────────────────────────────────────────
chk_negate.Checked     += RoutedEventHandler(safe(on_negate_changed))
chk_negate.Unchecked   += RoutedEventHandler(safe(on_negate_changed))
chk_show_all.Checked   += RoutedEventHandler(safe(on_show_all))
chk_show_all.Unchecked += RoutedEventHandler(safe(on_show_all))
btn_all.Click          += RoutedEventHandler(safe(on_select_all))
btn_none.Click         += RoutedEventHandler(safe(on_clear))
btn_flip.Click         += RoutedEventHandler(safe(on_flip))
btn_refresh.Click      += RoutedEventHandler(safe(on_refresh))
btn_apply.Click        += RoutedEventHandler(safe(on_apply))
btn_restore.Click      += RoutedEventHandler(safe(on_restore))
btn_close.Click        += RoutedEventHandler(safe(on_close_click))
search_box.TextChanged    += safe(on_search)
trans_slider.ValueChanged += safe(on_slider)
window.KeyDown            += safe(on_key)
window.Closed             += EventHandler(safe(on_closed))
UIAPP.ViewActivated       += view_activated_delegate

# ── First load (script run = valid API context, no event needed) ───────────────
job_load(UIAPP, state['token'])

# ── Park everything so it survives the script scope, then show modeless ────────
envvars.set_pyrevit_env_var(ENV_KEY, {
    'window' : window,
    'handler': handler,
    'event'  : ext_event,
    'focus'  : focus_window,
})

try:
    WindowInteropHelper(window).Owner = UIAPP.MainWindowHandle
except Exception:
    pass
window.Show()
search_box.Focus()