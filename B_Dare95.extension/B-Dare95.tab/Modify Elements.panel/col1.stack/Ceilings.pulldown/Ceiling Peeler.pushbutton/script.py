# -*- coding: utf-8 -*-
__title__ = "Ceiling Peeler"
__doc__ = """__________________________________________________
Description:

Splits a layered ceiling into separate ceilings, one per layer or group of
layers you choose. Each new ceiling sits exactly where its layers were and gets
its own ceiling type (or an existing type of the same thickness).
The ceiling you pick as host stays the ORIGINAL element, so its hosted families,
openings, tags and dimensions are kept. The others are copies of it, so they
keep the same boundary, holes and slope. Layers can be removed, leaving their
space empty.
__________________________________________________
How-to:

-> Click on the button and pick a layered ceiling
-> Click the layers to split, link neighbours to keep them together,
   click the x on a layer to remove it (its space stays empty)
-> Pick which new ceiling stays the original (host)
-> Name the new ceiling types, or pick an existing type of the same thickness,
   choose this ceiling or all of its type
-> Click Confirm to create the ceilings
__________________________________________________
Author: Mohamed Bedair"""

import bd_layer_peeler

bd_layer_peeler.run("ceiling", __revit__)
