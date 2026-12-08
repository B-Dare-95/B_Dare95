# -*- coding: utf-8 -*-
__doc__ = """Places dimension strings for you, the way Glyph does. It covers grids, the exterior walls with their corners and openings, the walls inside every room, doors and windows, columns, fixtures, MEP runs, floors and ceilings, levels, wall heights and curtain grids. Strings are stacked in tidy layers and kept clear of each other's text.

How to:
-> Open a plan, elevation or section, or pick several views or sheets in the list.
-> Check the dimension options you want and set each one on the right.
-> Click Run, look the result over, then keep it or undo it.
-> For one string across anything: switch Mode to By line, click Run and pick two points. Keep picking pairs and press Esc to finish.

Author: Mohamed Bedair"""

import os
import sys

_here = os.path.dirname(__file__)
if _here not in sys.path:
    sys.path.append(_here)

from Autodesk.Revit.DB import FilteredElementCollector, View, ViewSheet, ViewType
from Autodesk.Revit.UI import TaskDialog

import gd_settings as gs
import gd_revit as rv
import gd_ui
import gd_engine

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document

KIND_LABEL = {"plan": "Floor plan", "ceiling": "Ceiling plan", "elev": "Section / elevation"}


def preview_kind(v):
    """Which preview pane a view gets: 'plan', 'elev' or 'sect'."""
    if v is None:
        return None
    try:
        vt = v.ViewType
    except Exception:
        return None
    if vt in (ViewType.Section, ViewType.Detail):
        return "sect"
    if vt == ViewType.Elevation:
        return "elev"
    if rv.view_kind(v) in ("plan", "ceiling"):
        return "plan"
    return None


def collect_views():
    res = []
    for v in FilteredElementCollector(doc).OfClass(View):
        try:
            if v.IsTemplate:
                continue
        except Exception:
            continue
        k = rv.view_kind(v)
        if k is None:
            continue
        res.append((u"{0}: {1}".format(KIND_LABEL[k], v.Name), int(rv.eid_int(v.Id)), k,
                    preview_kind(v)))
    res.sort(key=lambda x: x[0].lower())
    return res


def collect_sheets():
    res = []
    for s in FilteredElementCollector(doc).OfClass(ViewSheet):
        try:
            if s.IsPlaceholder:
                continue
        except Exception:
            pass
        kinds = []
        try:
            for vid in s.GetAllPlacedViews():
                k = preview_kind(doc.GetElement(vid))
                if k and k not in kinds:
                    kinds.append(k)
        except Exception:
            pass
        res.append((u"{0} - {1}".format(s.SheetNumber, s.Name), int(rv.eid_int(s.Id)), kinds))
    res.sort(key=lambda x: x[0].lower())
    return res


def resolve_views(state):
    g = state["global"]
    scope = g.get("scope", "active")
    out = []
    seen = set()

    def add(v):
        if v is None or rv.view_kind(v) is None:
            return
        k = int(rv.eid_int(v.Id))
        if k in seen:
            return
        seen.add(k)
        out.append(v)

    if scope == "active":
        add(doc.ActiveView)
    elif scope == "views":
        for i in g.get("picked_views") or []:
            add(doc.GetElement(rv._id(i)))
    else:
        for i in g.get("picked_sheets") or []:
            sh = doc.GetElement(rv._id(i))
            if sh is None:
                continue
            for vid in sh.GetAllPlacedViews():
                add(doc.GetElement(vid))
    return out


def main():
    state, presets = gs.load()
    data = {
        "dim_types": [n for n, _t in rv.linear_dim_types(doc)],
        "views": collect_views(),
        "sheets": collect_sheets(),
        "active_kind": rv.view_kind(doc.ActiveView),
        "active_pkind": preview_kind(doc.ActiveView),
    }
    try:
        owner = __revit__.MainWindowHandle
    except Exception:
        owner = None
    win = gd_ui.AutoDimWindow(state, presets, data, owner)
    if not win.show():
        return
    state = win.state
    gs.save(state, win.presets)

    if state["global"].get("mode") == "line":
        gd_engine.run_by_line(doc, uidoc, state)
        return

    views = resolve_views(state)
    if not views:
        TaskDialog.Show("Auto Dimension",
                        "No plan, section or elevation to work in. Open one, or check "
                        "views or sheets in the list.")
        return
    gd_engine.run_views(doc, uidoc, views, state)


main()
