# -*- coding: utf-8 -*-
"""Revit 2024 & pyRevit 7.0 compatibility utilities (IronPython & CPython safe)."""
from __future__ import division, print_function

from pyrevit import DB, UI, EXEC_PARAMS


def get_id_val(element_id):
    """Return integer value of an ElementId (Revit 2024+ Int64 .Value safe)."""
    if element_id is None:
        return -1
    if hasattr(element_id, 'Value'):
        return element_id.Value
    return element_id.IntegerValue


def is_category(element, built_in_category):
    """Check if element belongs to the given BuiltInCategory."""
    if element is None:
        return False
    cat = getattr(element, 'Category', None)
    if cat is None:
        return False
    if hasattr(cat, 'BuiltInCategory'):
        try:
            return cat.BuiltInCategory == built_in_category
        except Exception:
            pass
    return get_id_val(cat.Id) == int(built_in_category)


def mm_to_feet(mm_value):
    """Convert millimeters to Revit internal units (feet)."""
    val = float(mm_value)
    if hasattr(DB, 'UnitTypeId'):
        return DB.UnitUtils.ConvertToInternalUnits(val, DB.UnitTypeId.Millimeters)
    return val / 304.8


def feet_to_mm(feet_value):
    """Convert Revit internal units (feet) to millimeters."""
    val = float(feet_value)
    if hasattr(DB, 'UnitTypeId'):
        return DB.UnitUtils.ConvertFromInternalUnits(val, DB.UnitTypeId.Millimeters)
    return val * 304.8


def get_element_name(elem):
    """Safely read Element or ElementType name across IronPython and CPython."""
    if elem is None:
        return ''
    try:
        return DB.Element.Name.__get__(elem)
    except Exception:
        try:
            return elem.Name
        except Exception:
            param = elem.get_Parameter(DB.BuiltInParameter.ALL_MODEL_TYPE_NAME)
            if param and param.HasValue:
                return param.AsString() or ''
            return str(get_id_val(elem.Id))


def is_valid_plan_view(view):
    """Validate that the active view is a 2D horizontal plan view suitable for dimming."""
    if view is None or view.IsTemplate:
        return False
    valid_types = (
        DB.ViewType.FloorPlan,
        DB.ViewType.CeilingPlan,
        DB.ViewType.AreaPlan,
        DB.ViewType.EngineeringPlan,
        DB.ViewType.Detail,
    )
    if view.ViewType not in valid_types:
        return False
    try:
        view_dir = view.ViewDirection
        if abs(view_dir.Z) < 0.99:
            return False
    except Exception:
        return False
    return True


def get_view_elevation(view):
    """Return a clean Z elevation on the active plan view plane."""
    try:
        if view.GenLevel is not None:
            return view.GenLevel.Elevation
    except Exception:
        pass
    try:
        return view.Origin.Z
    except Exception:
        return 0.0


def get_linear_dimension_types(doc):
    """Return sorted list of linear DimensionType objects in the document."""
    collector = (
        DB.FilteredElementCollector(doc)
        .OfClass(DB.DimensionType)
        .ToElements()
    )
    linear_types = []
    for dt in collector:
        try:
            if dt.StyleType == DB.DimensionStyleType.Linear:
                name = get_element_name(dt)
                if name:
                    linear_types.append((name, dt))
        except Exception:
            continue
    linear_types.sort(key=lambda item: item[0].lower())
    return linear_types


def get_selected_elements_by_category(uidoc, doc, built_in_category):
    """Return currently selected elements matching built_in_category."""
    results = []
    try:
        sel_ids = uidoc.Selection.GetElementIds()
    except Exception:
        return results
    for eid in sel_ids:
        elem = doc.GetElement(eid)
        if is_category(elem, built_in_category):
            results.append(elem)
    return results


class CategorySelectionFilter(UI.Selection.ISelectionFilter):
    """Selection filter compatible with both IronPython and CPython in pyRevit 7.0."""
    __namespace__ = 'AutoDim_' + str(EXEC_PARAMS.exec_id).replace('-', '_')

    def __init__(self, built_in_category):
        self._bic = built_in_category

    def AllowElement(self, elem):
        return is_category(elem, self._bic)

    def AllowReference(self, reference, position):
        return False
