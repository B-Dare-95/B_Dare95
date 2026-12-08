# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Makes MEP stand out in the active view by turning walls, floors, doors, structure, furniture and similar categories almost fully transparent.
Pipes, ducts, cable trays, equipment and fixtures stay as they are.
__________________________________________________
How-to:

-> Open the view (3D views work best)
-> Click on the button
-> The view switches to Shaded and the building fades out
-> An amber "Highlight MEP" frame marks every view that is in this mode
-> Click again in the same view to turn it off (this also clears the view's category overrides)
-> Each view keeps its own state
__________________________________________________
Author: Mohamed Bedair"""

#Imports
import os
from Autodesk.Revit.DB import (BuiltInCategory, Category, DisplayStyle,
                               OverrideGraphicSettings, Transaction)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import script
from pyrevit.script import toggle_icon
import bd_view_frame

#Revit Variables
uidoc       = __revit__.ActiveUIDocument
doc         = uidoc.Document
active_view = doc.ActiveView

PATH_SCRIPT = os.path.dirname(__file__)

# Each view keeps its own state: highlighted views are switched off, others on.
TOGGLE = not bd_view_frame.is_mep_highlighted(active_view)

category_names_to_hide = [
    'Walls',
    'Columns',
    'Floors',
    'Ceilings',
    'Doors',
    'Furniture',
    'Parking',
    'Parts',
    'Casework',
    'Curtain',
    'Planting',
    'Railing',
    'Ramps',
    'Roads',
    'Roofs',
    'Site',
    'Stairs',
    'Structural',
    'Specialty Equipment',
    'Topography',
    'Windows',
    'Generic Models',
    'Entourage'
    ]

all_categories = doc.Settings.Categories
line_category = Category.GetCategory(doc, BuiltInCategory.OST_Lines)


def highlight_on():
    categories_to_hide = [category for category in all_categories
                          if any(keyword.lower() in category.Name.lower()
                                 for keyword in category_names_to_hide)]
    override_settings = OverrideGraphicSettings()
    override_settings.SetSurfaceTransparency(bd_view_frame.MARKER_TRANSPARENCY)

    t = Transaction(doc, "MEP Highlight")
    t.Start()
    try:
        active_view.DisplayStyle = DisplayStyle.Shading
        active_view.SetCategoryHidden(line_category.Id, True)
        for category in categories_to_hide:
            try:
                active_view.SetCategoryOverrides(category.Id, override_settings)
            except Exception:
                continue
        if bd_view_frame.is_xray_by_category(active_view):
            # X-Ray by Category is on too: frame reads "X-Ray Mode + Highlight MEP"
            bd_view_frame.mark_xray(active_view, True, with_mep=True)
        t.Commit()
    except Exception as err:
        t.RollBack()
        TaskDialog.Show("Highlight MEP", "Could not highlight MEP in this view.\n\n{0}".format(err))
        return False
    return True


def highlight_off():
    reset_override = OverrideGraphicSettings()
    t = Transaction(doc, "Reset MEP Highlight")
    t.Start()
    try:
        active_view.DisplayStyle = DisplayStyle.ShadingWithEdges
        try:
            active_view.SetCategoryHidden(line_category.Id, False)
        except Exception:
            pass
        for category in all_categories:
            try:
                active_view.SetCategoryOverrides(category.Id, reset_override)
            except Exception:
                pass
        # all overrides are cleared, so any X-Ray by Category marker goes too
        bd_view_frame.mark_xray(active_view, False)
        t.Commit()
    except Exception as err:
        t.RollBack()
        TaskDialog.Show("Highlight MEP", "Could not switch Highlight MEP off in this view.\n\n{0}".format(err))
        return False
    return True


done = highlight_on() if TOGGLE else highlight_off()
state_now = TOGGLE if done else not TOGGLE

# Button icon shows the active view's state.
icon_on = bd_view_frame.icon_path(PATH_SCRIPT, True)
icon_off = bd_view_frame.icon_path(PATH_SCRIPT, False)
toggle_icon(state_now, icon_on, icon_off)

# Let the view frame keep this icon in step when switching views.
try:
    bd_view_frame.remember_button(script.get_button(), PATH_SCRIPT)
except Exception:
    pass
