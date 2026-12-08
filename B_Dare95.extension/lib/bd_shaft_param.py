# -*- coding: utf-8 -*-
"""BD_Shaft Function - the shaft function parameter shared by every shaft tool.

One place for the parameter's name and settings, the check that it exists,
the prompt that offers to create it, and reading / writing its value.

    import bd_shaft_param as shaft_param

    if not shaft_param.ensure(doc, u"Shaft Tag"):       # asks to create it
        script.exit()
    value = shaft_param.get_value(shaft)                 # u"" when empty
    shaft_param.get_param(shaft)                         # the Parameter

Settings (unchanged from the old Create Shaft Function button):
    Shaft Openings, instance, text, under Identity Data,
    values can vary by group instance.

The parameter is a shared parameter with a fixed GUID, so it is the same
parameter in every B-Dare95 project (schedules, filters and tags work across
projects and links).

Reading falls back to the old "Shaft Function" name and to SDC Tools'
SDC_Shaft Function, so values in older and company models and links
still show; writing always uses BD_Shaft Function.

Author: Mohamed Bedair
"""

import os

import System
from Autodesk.Revit.DB import BuiltInCategory, ForgeTypeId, StorageType, Transaction

import bd_core as bd

PARAM_NAME = u"BD_Shaft Function"
LEGACY_NAMES = (u"Shaft Function", u"SDC_Shaft Function")
PARAM_GUID = u"d5936caa-7187-47d2-87d0-855d226898c7"

_GROUP_IN_FILE = u"B-Dare95 Shafts"
_TEMP_FILE = u"_bd_shaft_function_spf.txt"
_IDENTITY_DATA = u"autodesk.parameter.group:identityData-1.0.0"

SETTINGS_TEXT = (u"Category: Shaft Openings\n"
                 u"Type: Instance, Text\n"
                 u"Group: Identity Data\n"
                 u"Values can vary by group instance: Yes")


# ---------------------------------------------------------------------------
# Reading / writing values
# ---------------------------------------------------------------------------
def get_param(elem, include_legacy=True):
    """The shaft's BD_Shaft Function parameter (or, for older models, its
    old 'Shaft Function' one when include_legacy). None when it has neither."""
    if elem is None:
        return None
    names = (PARAM_NAME,) + (LEGACY_NAMES if include_legacy else ())
    for name in names:
        try:
            p = elem.LookupParameter(name)
        except Exception:
            p = None
        if p is not None:
            return p
    return None


def get_value(elem, include_legacy=True):
    """The shaft function as text (u"" when empty), or None when the shaft
    has no such parameter at all."""
    p = get_param(elem, include_legacy)
    if p is None:
        return None
    try:
        if p.StorageType == StorageType.String:
            return p.AsString() or u""
        return p.AsValueString() or u""
    except Exception:
        return u""


def set_value(elem, text):
    """Write the shaft function (inside a transaction). Always the new
    parameter. False when the shaft doesn't have it or it is read-only."""
    p = get_param(elem, include_legacy=False)
    if p is None or p.IsReadOnly:
        return False
    try:
        return bool(p.Set(text or u""))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Project check and creation
# ---------------------------------------------------------------------------
def is_bound(doc):
    """True when the project has BD_Shaft Function bound to a category."""
    it = doc.ParameterBindings.ForwardIterator()
    while it.MoveNext():
        try:
            if it.Key.Name == PARAM_NAME:
                return True
        except Exception:
            pass
    return False


def _write_temp_file(path):
    lines = [
        u"# This is a Revit shared parameter file.",
        u"# Do not edit manually.",
        u"*META\tVERSION\tMINVERSION",
        u"META\t2\t1",
        u"*GROUP\tID\tNAME",
        u"GROUP\t1\t" + _GROUP_IN_FILE,
        u"*PARAM\tGUID\tNAME\tDATATYPE\tDATACATEGORY\tGROUP\tVISIBLE"
        u"\tDESCRIPTION\tUSERMODIFIABLE\tHIDEWHENNOVALUE",
        u"PARAM\t{0}\t{1}\tTEXT\t\t1\t1\t\t1\t0".format(PARAM_GUID, PARAM_NAME),
    ]
    System.IO.File.WriteAllText(path, u"\n".join(lines))


def create(doc):
    """Add BD_Shaft Function to the project. Returns True when it was added,
    False when it was already there. Raises on failure. Must be called with
    no transaction open."""
    if is_bound(doc):
        return False

    app = doc.Application
    temp_dir = os.environ.get("TEMP") or os.environ.get("TMP") or u"C:\\Temp"
    temp_file = os.path.join(temp_dir, _TEMP_FILE)
    original = app.SharedParametersFilename      # put back afterwards

    try:
        _write_temp_file(temp_file)
        app.SharedParametersFilename = temp_file
        sp_file = app.OpenSharedParameterFile()
        if sp_file is None:
            raise Exception(u"Revit couldn't open the temporary shared parameter file.")
        definition = sp_file.Groups.get_Item(_GROUP_IN_FILE).Definitions.get_Item(PARAM_NAME)
        if definition is None:
            raise Exception(u"The parameter definition couldn't be read back.")

        shaft_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_ShaftOpening)
        if shaft_cat is None:
            raise Exception(u"This project has no Shaft Openings category.")
        cats = app.Create.NewCategorySet()
        cats.Insert(shaft_cat)
        binding = app.Create.NewInstanceBinding(cats)

        t = Transaction(doc, u"Create BD_Shaft Function Parameter")
        t.Start()
        try:
            if not doc.ParameterBindings.Insert(definition, binding,
                                                ForgeTypeId(_IDENTITY_DATA)):
                raise Exception(u"Revit refused to add the parameter "
                                u"(a parameter with this name or GUID may already exist).")
            it = doc.ParameterBindings.ForwardIterator()
            while it.MoveNext():
                if it.Key.Name == PARAM_NAME:
                    try:
                        it.Key.SetAllowVaryBetweenGroups(doc, True)
                    except Exception:
                        pass
                    break
            t.Commit()
        except Exception:
            t.RollBack()
            raise
        return True
    finally:
        try:
            app.SharedParametersFilename = original
        except Exception:
            pass
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass


def ensure(doc, tool_title):
    """Make sure the project has BD_Shaft Function, offering to create it
    when it's missing. True when the parameter is there (now or already)."""
    if is_bound(doc):
        return True
    if not bd.confirm(
            u"Create it now? It's added to every shaft opening in this project.",
            tool_title,
            heading=u"This project has no {0} parameter.".format(PARAM_NAME),
            details=SETTINGS_TEXT):
        return False
    try:
        create(doc)
    except Exception as ex:
        bd.alert(u"{0}".format(ex), tool_title,
                 heading=u"{0} couldn't be created.".format(PARAM_NAME))
        return False
    return True
