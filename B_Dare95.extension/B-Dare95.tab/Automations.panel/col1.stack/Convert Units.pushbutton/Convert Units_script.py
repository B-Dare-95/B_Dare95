# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Switches the model's Project Units between Metric and Imperial in one click, for every discipline at once.
Office standards are applied (e.g. millimetres for length, m2 for area). Elements keep their true size; only how numbers are shown changes.
__________________________________________________
How-to:

-> Open the model you want to convert
-> Make sure the model is not read-only
-> Click on the button
-> The units switch to the opposite system (Metric <-> Imperial)
-> The button icon shows the current system
-> Click again to switch back
-> Works in Revit 2021 and later (newer unit API) and in older versions (classic unit API)
__________________________________________________
Author: Mohamed Bedair"""


import os

from Autodesk.Revit.DB import (FormatOptions, RoundingMethod, Transaction,
                               UnitSystem, UnitUtils, Units)
from pyrevit import script
from pyrevit.script import toggle_icon
import bd_core as bd


# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------

# Office overrides applied on top of the UnitSystem defaults.
# Every spec NOT listed here is still converted - it simply takes the stock
# Revit default for the target system. Only list a spec here when you want
# something other than that default.
#
#   spec name: {"metric": (unit name, accuracy), "imperial": (unit name, accuracy)}
#
# accuracy = None keeps whatever accuracy the UnitSystem default supplied.
# That is the correct choice for imperial fractional units, where accuracy is
# expressed as a fraction of a foot and is easy to get wrong by hand.
#
# Names are plain strings and are resolved with getattr() at runtime, so a
# member that does not exist in a given Revit release is reported and skipped
# instead of raising AttributeError and killing the whole script.

OVERRIDES = {
    "Length":        {"metric": ("Millimeters", 1.0),
                      "imperial": ("FeetFractionalInches", None)},

    "Distance":      {"metric": ("Meters", 0.001),
                      "imperial": ("FeetFractionalInches", None)},

    "Area":          {"metric": ("SquareMeters", 0.01),
                      "imperial": ("SquareFeet", None)},

    "Volume":        {"metric": ("CubicMeters", 0.01),
                      "imperial": ("CubicFeet", None)},

    "Angle":         {"metric": ("Degrees", 0.01),
                      "imperial": ("Degrees", 0.01)},

    "RotationAngle": {"metric": ("Degrees", 0.01),
                      "imperial": ("Degrees", 0.01)},

    "Slope":         {"metric": ("SlopeDegrees", 0.01),
                      "imperial": ("RiseDividedBy12Inches", None)},

    "Speed":         {"metric": ("MetersPerSecond", 0.1),
                      "imperial": ("FeetPerSecond", None)},

    "Time":          {"metric": ("Seconds", 1.0),
                      "imperial": ("Seconds", 1.0)},

    "MassDensity":   {"metric": ("KilogramsPerCubicMeter", 0.01),
                      "imperial": ("PoundsMassPerCubicFoot", None)},

    "CostPerArea":   {"metric": ("CurrencyPerSquareMeter", 0.01),
                      "imperial": ("CurrencyPerSquareFoot", None)},

    "Currency":      {"metric": ("Currency", 0.01),
                      "imperial": ("Currency", 0.01)},
}

# Length units that identify a document as Imperial. Anything else is Metric.
IMPERIAL_LENGTH_UNITS = ("Feet",
                         "FeetFractionalInches",
                         "Inches",
                         "FractionalInches",
                         "UsSurveyFeet")

# ---------------------------------------------------------------------------
# OLDER REVIT VERSIONS
# ---------------------------------------------------------------------------
# Units are read and set with ForgeTypeIds (SpecTypeId / UnitTypeId) from
# Revit 2021 on. Before that, the classic UnitType / DisplayUnitType enums are
# the only way. Some ForgeTypeId helpers came later than 2021 (for example
# UnitUtils.IsMeasurableSpec, Revit 2022), so every helper is looked up and
# only used when this Revit has it. Features are detected, not version numbers.

try:
    from Autodesk.Revit.DB import SpecTypeId, UnitTypeId
except ImportError:
    SpecTypeId = UnitTypeId = None

USE_FORGE = SpecTypeId is not None and hasattr(FormatOptions, "GetUnitTypeId")

if not USE_FORGE:
    from Autodesk.Revit.DB import DisplayUnitType, UnitType

# The same office overrides in the classic enum names (Revit 2020 and older).
# Specs with no classic equivalent (Distance, Rotation Angle...) are left out.
LEGACY_OVERRIDES = {
    "UT_Length":      {"metric": ("DUT_MILLIMETERS", 1.0),
                       "imperial": ("DUT_FEET_FRACTIONAL_INCHES", None)},
    "UT_Area":        {"metric": ("DUT_SQUARE_METERS", 0.01),
                       "imperial": ("DUT_SQUARE_FEET", None)},
    "UT_Volume":      {"metric": ("DUT_CUBIC_METERS", 0.01),
                       "imperial": ("DUT_CUBIC_FEET", None)},
    "UT_Angle":       {"metric": ("DUT_DECIMAL_DEGREES", 0.01),
                       "imperial": ("DUT_DECIMAL_DEGREES", 0.01)},
    "UT_Slope":       {"metric": ("DUT_SLOPE_DEGREES", 0.01),
                       "imperial": ("DUT_RISE_OVER_FOOT", None)},
    "UT_MassDensity": {"metric": ("DUT_KILOGRAMS_PER_CUBIC_METER", 0.01),
                       "imperial": ("DUT_POUNDS_MASS_PER_CUBIC_FOOT", None)},
    "UT_Currency":    {"metric": ("DUT_CURRENCY", 0.01),
                       "imperial": ("DUT_CURRENCY", 0.01)},
}

LEGACY_IMPERIAL_LENGTH_UNITS = ("DUT_DECIMAL_FEET",
                                "DUT_FEET_FRACTIONAL_INCHES",
                                "DUT_DECIMAL_INCHES",
                                "DUT_FRACTIONAL_INCHES")


def spec_is_measurable(spec):
    """UnitUtils.IsMeasurableSpec (Revit 2022+). Without it, every spec is
    tried and Revit's own refusal is reported as a skipped override."""
    check = getattr(UnitUtils, "IsMeasurableSpec", None)
    return True if check is None else check(spec)


def unit_is_valid(spec, unit):
    """UnitUtils.IsValidUnit when this Revit has it, otherwise assume yes:
    SetUnitTypeId still rejects a wrong unit and that is reported."""
    check = getattr(UnitUtils, "IsValidUnit", None)
    return True if check is None else check(spec, unit)


# Which system the "on" icon represents. Flip to False if you want on.png to
# mean Imperial instead.
ICON_ON_MEANS_METRIC = True


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def resolve(container, name):
    """Return a ForgeTypeId member by name, or None if this build lacks it."""
    return getattr(container, name, None)


def get_current_system(document):
    """Read the document's own Length unit and derive the active system.

    ForgeTypeId instances are compared by their .TypeId string rather than by
    the == operator, which is the reliable route under IronPython.
    """
    if not USE_FORGE:
        return get_current_system_legacy(document)

    fmt = document.GetUnits().GetFormatOptions(SpecTypeId.Length)
    current_id = fmt.GetUnitTypeId().TypeId

    for unit_name in IMPERIAL_LENGTH_UNITS:
        unit = resolve(UnitTypeId, unit_name)
        if unit is not None and unit.TypeId == current_id:
            return UnitSystem.Imperial

    return UnitSystem.Metric


def get_current_system_legacy(document):
    """get_current_system for Revit 2020 and older (DisplayUnitType enum)."""
    current = document.GetUnits().GetFormatOptions(UnitType.UT_Length).DisplayUnits
    for unit_name in LEGACY_IMPERIAL_LENGTH_UNITS:
        unit = resolve(DisplayUnitType, unit_name)
        if unit is not None and unit == current:
            return UnitSystem.Imperial
    return UnitSystem.Metric


def build_units(target_system, current_units, skipped):
    """Build a complete Units object for target_system, then apply overrides.

    Anything that cannot be applied is appended to 'skipped' and reported
    afterwards rather than being swallowed.
    """
    units = Units(target_system)
    key = "metric" if target_system == UnitSystem.Metric else "imperial"

    # Units(system) resets the number-formatting settings to Revit's defaults.
    # Carry the project's own decimal / digit-grouping choices across so that,
    # e.g., a comma-decimal project stays comma-decimal after converting.
    for prop in ("DigitGroupingSymbol", "DigitGroupingAmount", "DecimalSymbol"):
        try:
            setattr(units, prop, getattr(current_units, prop))
        except Exception as e:
            skipped.append("{0}: could not keep project setting - {1}"
                           .format(prop, e))

    if not USE_FORGE:
        apply_legacy_overrides(units, key, skipped)
        return units

    for spec_name in sorted(OVERRIDES.keys()):
        unit_name, accuracy = OVERRIDES[spec_name][key]

        spec = resolve(SpecTypeId, spec_name)
        if spec is None:
            skipped.append("{0}: SpecTypeId.{0} does not exist in this Revit "
                           "version".format(spec_name))
            continue

        if not spec_is_measurable(spec):
            skipped.append("{0}: not a measurable spec in this Revit "
                           "version".format(spec_name))
            continue

        unit = resolve(UnitTypeId, unit_name)
        if unit is None:
            skipped.append("{0}: UnitTypeId.{1} does not exist in this Revit "
                           "version".format(spec_name, unit_name))
            continue

        if not unit_is_valid(spec, unit):
            skipped.append("{0}: {1} is not a valid unit for this spec"
                           .format(spec_name, unit_name))
            continue

        try:
            fmt = units.GetFormatOptions(spec)
            fmt.UseDefault = False
            fmt.SetUnitTypeId(unit)
            if accuracy is not None:
                fmt.Accuracy = accuracy
            fmt.RoundingMethod = RoundingMethod.Nearest
            units.SetFormatOptions(spec, fmt)
        except Exception as e:
            skipped.append("{0}: override rejected by Revit - {1}"
                           .format(spec_name, e))

    return units


def apply_legacy_overrides(units, key, skipped):
    """The office overrides for Revit 2020 and older (UnitType /
    DisplayUnitType enums). Same reporting as the ForgeTypeId route."""
    for type_name in sorted(LEGACY_OVERRIDES.keys()):
        unit_name, accuracy = LEGACY_OVERRIDES[type_name][key]

        unit_type = resolve(UnitType, type_name)
        if unit_type is None:
            skipped.append("{0}: UnitType.{0} does not exist in this Revit "
                           "version".format(type_name))
            continue

        unit = resolve(DisplayUnitType, unit_name)
        if unit is None:
            skipped.append("{0}: DisplayUnitType.{1} does not exist in this "
                           "Revit version".format(type_name, unit_name))
            continue

        try:
            if not UnitUtils.IsValidDisplayUnit(unit_type, unit):
                skipped.append("{0}: {1} is not a valid unit for this type"
                               .format(type_name, unit_name))
                continue
            fmt = units.GetFormatOptions(unit_type)
            fmt.UseDefault = False
            fmt.DisplayUnits = unit
            if accuracy is not None:
                fmt.Accuracy = accuracy
            fmt.RoundingMethod = RoundingMethod.Nearest
            units.SetFormatOptions(unit_type, fmt)
        except Exception as e:
            skipped.append("{0}: override rejected by Revit - {1}"
                           .format(type_name, e))


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

uidoc = __revit__.ActiveUIDocument

if uidoc is None:
    bd.alert("No active document. Open a model before running this tool.",
             "Convert Units",
             exit=True)

doc = uidoc.Document

if doc.IsReadOnly:
    bd.alert("This document is read-only. Project Units cannot be changed.",
             "Convert Units",
             exit=True)

current_system = get_current_system(doc)

if current_system == UnitSystem.Metric:
    target_system = UnitSystem.Imperial
    target_label = "Imperial"
else:
    target_system = UnitSystem.Metric
    target_label = "Metric"

# Built outside the transaction - nothing here touches the document.
skipped = []
new_units = build_units(target_system, doc.GetUnits(), skipped)

t = Transaction(doc, "Convert Project Units to {0}".format(target_label))
t.Start()

try:
    doc.SetUnits(new_units)
    t.Commit()
except Exception as e:
    t.RollBack()
    bd.alert("Unit conversion failed and was rolled back.\n\n{0}".format(e),
             "Convert Units",
             exit=True)

# Icon is set from the committed result, never from a stored flag.
PATH_SCRIPT = os.path.dirname(__file__)
icon_on = os.path.join(PATH_SCRIPT, "on.png")
icon_off = os.path.join(PATH_SCRIPT, "off.png")

if os.path.exists(icon_on) and os.path.exists(icon_off):
    is_metric_now = (target_system == UnitSystem.Metric)
    icon_state = is_metric_now if ICON_ON_MEANS_METRIC else not is_metric_now
    toggle_icon(icon_state, icon_on, icon_off)

# Silent on a clean run - the icon is the feedback. The output window opens
# only when something in the override table could not be applied.
if skipped:
    output = script.get_output()
    output.print_md("### Convert Units - now {0}".format(target_label))
    output.print_md("Conversion committed. These overrides were skipped, so "
                    "those specs kept the Revit {0} default:"
                    .format(target_label))
    for item in skipped:
        output.print_md("- {0}".format(item))