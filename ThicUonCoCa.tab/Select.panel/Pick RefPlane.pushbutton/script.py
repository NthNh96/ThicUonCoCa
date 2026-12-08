# -*- coding: utf-8 -*-
from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    BuiltInParameter,
    ElementId,
    FilteredElementCollector,
    ReferencePlane,
    StorageType,
    ViewSchedule,
)
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException


class RefPlaneSelectionFilter(ISelectionFilter):
    """Chỉ cho phép chọn đối tượng Reference Plane."""

    def AllowElement(self, elem):
        return isinstance(elem, ReferencePlane)

    def AllowReference(self, reference, position):
        return False


def get_id_val(elem_id):
    """Lấy giá trị số của ElementId tương thích Revit cũ và Revit 2024+."""
    if hasattr(elem_id, "Value"):
        return elem_id.Value
    return elem_id.IntegerValue


def is_supported_view(view):
    """Kiểm tra view hiện hành có hỗ trợ chọn Reference Plane không."""
    if view is None or not view.IsValidObject:
        return False
    if view.IsTemplate:
        return False
    if isinstance(view, ViewSchedule):
        return False
    return True


def get_refplane_subcategory_key(rp):
    """Lấy khóa định danh Subcategory của Reference Plane (theo ElementId của CLINE_SUBCATEGORY)."""
    if rp is None or not rp.IsValidObject:
        return None
    try:
        param = rp.get_Parameter(BuiltInParameter.CLINE_SUBCATEGORY)
        if param is not None:
            if param.StorageType == StorageType.ElementId:
                subcat_id = param.AsElementId()
                if subcat_id is not None:
                    return ("id", get_id_val(subcat_id))
            val_str = param.AsValueString()
            if val_str is not None:
                return ("str", val_str)
    except Exception:
        pass
    try:
        # Fallback theo tên parameter nếu phiên bản Revit không trả về CLINE_SUBCATEGORY
        for param in rp.Parameters:
            defn = param.Definition
            if defn is None:
                continue
            pname = defn.Name or u""
            if pname in (u"Subcategory", u"サブカテゴリ"):
                if param.StorageType == StorageType.ElementId:
                    subcat_id = param.AsElementId()
                    if subcat_id is not None:
                        return ("id", get_id_val(subcat_id))
                val_str = param.AsValueString()
                if val_str is not None:
                    return ("str", val_str)
    except Exception:
        pass
    return ("none", None)


def get_source_refplanes(uidoc, doc):
    """
    Lấy các Reference Plane mẫu:
    - Nếu người dùng đã chọn sẵn Reference Plane thì dùng luôn.
    - Nếu chưa chọn sẵn thì nhắc chọn 1 Reference Plane trong view.
    """
    preselected = []
    for eid in uidoc.Selection.GetElementIds():
        elem = doc.GetElement(eid)
        if isinstance(elem, ReferencePlane) and elem.IsValidObject:
            preselected.append(elem)

    if preselected:
        return preselected

    ref = uidoc.Selection.PickObject(
        ObjectType.Element,
        RefPlaneSelectionFilter(),
        u"Chọn 1 Reference Plane mẫu (Nhấn ESC để thoát)...",
    )
    picked = doc.GetElement(ref.ElementId)
    if isinstance(picked, ReferencePlane) and picked.IsValidObject:
        return [picked]
    return []


def find_matching_refplane_ids(doc, active_view, target_subcats):
    """Tìm toàn bộ Reference Plane trong view hiện hành có Subcategory thuộc target_subcats."""
    matched_ids = []
    seen = set()

    collector = (
        FilteredElementCollector(doc, active_view.Id)
        .OfClass(ReferencePlane)
        .WhereElementIsNotElementType()
    )

    for rp in collector:
        if rp is None or not rp.IsValidObject:
            continue
        if get_refplane_subcategory_key(rp) in target_subcats:
            key = get_id_val(rp.Id)
            if key not in seen:
                seen.add(key)
                matched_ids.append(rp.Id)

    return matched_ids


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if not is_supported_view(active_view):
        TaskDialog.Show(
            u"Pick RefPlane",
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...) để sử dụng lệnh.",
        )
        return

    try:
        source_rps = get_source_refplanes(uidoc, doc)
        if not source_rps:
            return

        target_subcats = set(get_refplane_subcategory_key(rp) for rp in source_rps)
        matched_ids = find_matching_refplane_ids(doc, active_view, target_subcats)

        if not matched_ids:
            TaskDialog.Show(
                u"Pick RefPlane",
                u"Không tìm thấy Reference Plane nào có cùng Subcategory trong view hiện hành.",
            )
            return

        uidoc.Selection.SetElementIds(List[ElementId](matched_ids))

    except OperationCanceledException:
        # Người dùng nhấn ESC để hủy chọn
        pass
    except Exception as ex:
        TaskDialog.Show(u"Lỗi thực thi", str(ex))


if __name__ == "__main__":
    main()
