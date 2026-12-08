# -*- coding: utf-8 -*-

__doc__ = """__________________________________________________
Description:

Copies the BD_Shaft Function value from one shaft to as many other shafts as you click.
If the project doesn't have the parameter yet, you're offered to create it.
__________________________________________________
How-to:

-> Click on the button
-> Pick the source shaft
-> Click each shaft to match; it updates straight away
-> Press Esc when you're done
__________________________________________________
Author: Mohamed Bedair"""

from Autodesk.Revit.DB import BuiltInCategory
from pyrevit import script

import bd_core as bd
import bd_shaft_param as shaft_param

TOOL = u"Match Shaft Function"

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
only_shaft = bd.CategoryFilter(BuiltInCategory.OST_ShaftOpening)

if not shaft_param.ensure(doc, TOOL):
    script.exit()

source = bd.pick_element(uidoc, u"Pick the source shaft", only_shaft)
if source is None:
    bd.alert(u"No source shaft was picked.", TOOL, exit=True)

value = shaft_param.get_value(source) or u""
skipped = [0]


def match(target):
    ok = [False]

    def apply():
        ok[0] = shaft_param.set_value(target, value)

    bd.run_transaction(doc, TOOL, apply)
    if not ok[0]:
        skipped[0] += 1


bd.pick_repeat(uidoc, u"Pick a shaft to match (Esc to finish)", match,
               only_shaft, bar_title=u"Pick shafts to match the Shaft Function:")

if skipped[0]:
    bd.alert(u"{0} couldn't take every value (read-only or missing).".format(
        bd.plural(skipped[0], u"shaft")), TOOL)
