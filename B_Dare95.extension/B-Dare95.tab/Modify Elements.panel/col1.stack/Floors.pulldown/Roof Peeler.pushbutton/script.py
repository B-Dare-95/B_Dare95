# -*- coding: utf-8 -*-
__title__ = "Roof Peeler"
__doc__ = """__________________________________________________
Description:

Splits a layered footprint roof into separate roofs, one per layer or group of
layers you choose. Each new roof sits exactly where its layers were and gets
its own roof type (or an existing type of the same thickness).
The roof you pick as host stays the ORIGINAL element, so its hosted families,
openings, tags, dimensions and wall attachments are kept. The others are
copies of it, so they keep the same footprint, slopes and holes.
Layers can be removed, leaving their space empty.

Works on flat roofs and on roofs whose sloped edges all share one slope.
Extrusion roofs, roofs with different slopes and slope-arrow roofs are not
supported.
__________________________________________________
How-to:

-> Click on the button and pick a layered footprint roof
-> Click the layers to split, link neighbours to keep them together,
   click the x on a layer to remove it (its space stays empty)
-> Pick which new roof stays the original (host)
-> Name the new roof types, or pick an existing type of the same thickness,
   choose this roof or all of its type
-> Click Confirm to create the roofs
__________________________________________________
Author: Mohamed Bedair"""

import bd_layer_peeler

bd_layer_peeler.run("roof", __revit__)
