# -*- coding: utf-8 -*-
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    CurveElement,
    ElementId,
    FilteredElementCollector,
    Level,
    PlanViewPlane,
    Reference,
    ReferencePlane,
    RevitLinkInstance,
    View3D,
    ViewPlan,
    ViewSchedule,
    XYZ,
)
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException


TOOL_TITLE = u"Select in View"


def get_id_val(elem_id):
    """Lấy giá trị số của ElementId tương thích cả Revit cũ và Revit 2024+."""
    if elem_id is None:
        return -1
    if hasattr(elem_id, "Value"):
        return elem_id.Value
    return elem_id.IntegerValue


def is_valid_id(elem_id):
    if elem_id is None:
        return False
    return elem_id != ElementId.InvalidElementId and get_id_val(elem_id) != -1


def is_supported_view(view):
    """Kiểm tra view hiện hành có hỗ trợ chọn đối tượng đồ họa không."""
    if view is None or not view.IsValidObject:
        return False
    if view.IsTemplate:
        return False
    if isinstance(view, ViewSchedule):
        return False
    return True


def get_cat_id_val(elem):
    try:
        cat = elem.Category
        if cat is not None:
            return get_id_val(cat.Id)
    except Exception:
        pass
    return -1


def get_match_signature(elem):
    """
    Trả về khóa định danh 'cùng loại' giống Select All Instances của Revit:
    - Phần lớn đối tượng (FamilyInstance, Wall, Floor, Grid, Text, Tag...): theo TypeId.
    - CurveElement (DetailLine, ModelLine...): theo CurveElementType + LineStyle.
    - ReferencePlane: toàn bộ ReferencePlane trong view.
    - Đối tượng khác không có ElementType (Room, Area, Space...): theo Category + Class.
    """
    if elem is None or not elem.IsValidObject:
        return None

    try:
        type_id = elem.GetTypeId()
        if is_valid_id(type_id):
            return ("type", get_id_val(type_id))
    except Exception:
        pass

    if isinstance(elem, CurveElement):
        try:
            curve_type = int(elem.CurveElementType)
        except Exception:
            curve_type = -1
        try:
            line_style = elem.LineStyle
            if line_style is not None:
                return ("curve_style", curve_type, get_id_val(line_style.Id))
        except Exception:
            pass
        return ("curve_type", curve_type, get_cat_id_val(elem))

    if isinstance(elem, ReferencePlane):
        return ("ref_plane", get_cat_id_val(elem))

    try:
        type_name = elem.GetType().FullName
    except Exception:
        type_name = str(type(elem))
    return ("cat_class", get_cat_id_val(elem), type_name)


def resolve_reference(host_doc, ref):
    """
    Phân giải 1 Reference thành tuple (elem, is_linked, link_instance).
    Hỗ trợ cả đối tượng Host và đối tượng bên trong Revit Link.
    """
    if ref is None or not is_valid_id(ref.ElementId):
        return (None, False, None)

    if is_valid_id(ref.LinkedElementId):
        link_inst = host_doc.GetElement(ref.ElementId)
        if not isinstance(link_inst, RevitLinkInstance) or not link_inst.IsValidObject:
            return (None, False, None)
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            return (None, False, None)
        linked_elem = link_doc.GetElement(ref.LinkedElementId)
        if linked_elem is None or not linked_elem.IsValidObject:
            return (None, False, None)
        return (linked_elem, True, link_inst)

    host_elem = host_doc.GetElement(ref.ElementId)
    if host_elem is None or not host_elem.IsValidObject:
        return (None, False, None)
    return (host_elem, False, None)


class HostOrLinkElementFilter(ISelectionFilter):
    """Cho phép chọn đối tượng thuộc Host hoặc bên trong Revit Link."""

    def __init__(self, host_doc):
        self._doc = host_doc

    def AllowElement(self, elem):
        if elem is None or not elem.IsValidObject:
            return False
        return True

    def AllowReference(self, reference, position):
        elem, _, _ = resolve_reference(self._doc, reference)
        return elem is not None


def get_source_items(uidoc, host_doc):
    """
    Lấy danh sách đối tượng mẫu từ pre-selection (hỗ trợ cả Host và Link),
    hoặc nhắc người dùng click trực tiếp 1 đối tượng trên màn hình.
    """
    items = []
    seen = set()

    refs = None
    if hasattr(uidoc.Selection, "GetReferences"):
        try:
            refs = uidoc.Selection.GetReferences()
        except Exception:
            refs = None

    if refs and len(refs) > 0:
        for ref in refs:
            elem, is_linked, link_inst = resolve_reference(host_doc, ref)
            if elem is None:
                continue
            key = (
                is_linked,
                get_id_val(link_inst.Id) if link_inst is not None else -1,
                get_id_val(elem.Id),
            )
            if key not in seen:
                seen.add(key)
                items.append((elem, is_linked, link_inst))
    else:
        for eid in uidoc.Selection.GetElementIds():
            elem = host_doc.GetElement(eid)
            if elem is None or not elem.IsValidObject:
                continue
            key = (False, -1, get_id_val(elem.Id))
            if key not in seen:
                seen.add(key)
                items.append((elem, False, None))

    if items:
        return items

    picked_ref = uidoc.Selection.PickObject(
        ObjectType.PointOnElement,
        HostOrLinkElementFilter(host_doc),
        u"Chọn 1 đối tượng mẫu (Host hoặc Revit Link) để Select in View (Nhấn ESC để thoát)...",
    )
    elem, is_linked, link_inst = resolve_reference(host_doc, picked_ref)
    if elem is not None:
        return [(elem, is_linked, link_inst)]
    return []


def collect_matching_host_elements(host_doc, active_view, target_sigs):
    """Tìm toàn bộ đối tượng Host khớp signature đang hiển thị trong active_view."""
    matched = []
    seen = set()

    collector = (
        FilteredElementCollector(host_doc, active_view.Id)
        .WhereElementIsNotElementType()
    )

    for el in collector:
        if el is None or not el.IsValidObject:
            continue
        sig = get_match_signature(el)
        if sig in target_sigs:
            eid_val = get_id_val(el.Id)
            if eid_val not in seen:
                seen.add(eid_val)
                matched.append(el)

    return matched


def get_bbox_corners(bbox):
    mn = bbox.Min
    mx = bbox.Max
    return [
        XYZ(mn.X, mn.Y, mn.Z),
        XYZ(mx.X, mn.Y, mn.Z),
        XYZ(mn.X, mx.Y, mn.Z),
        XYZ(mx.X, mx.Y, mn.Z),
        XYZ(mn.X, mn.Y, mx.Z),
        XYZ(mx.X, mn.Y, mx.Z),
        XYZ(mn.X, mx.Y, mx.Z),
        XYZ(mx.X, mx.Y, mx.Z),
    ]


def bbox_intersects_box_in_local_space(host_corners, box):
    """Kiểm tra tập đỉnh tọa độ Host có giao cắt với 1 BoundingBoxXYZ có Transform không."""
    if box is None:
        return True
    try:
        inv_tf = box.Transform.Inverse
        xs, ys, zs = [], [], []
        for pt in host_corners:
            lpt = inv_tf.OfPoint(pt)
            xs.append(lpt.X)
            ys.append(lpt.Y)
            zs.append(lpt.Z)
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        min_z, max_z = min(zs), max(zs)

        tol = 1e-4
        if max_x < box.Min.X - tol or min_x > box.Max.X + tol:
            return False
        if max_y < box.Min.Y - tol or min_y > box.Max.Y + tol:
            return False
        # Với CropBox của ViewPlan, giới hạn Z được kiểm soát riêng bởi View Range
        if box.Max.Z > box.Min.Z + tol:
            if max_z < box.Min.Z - tol or min_z > box.Max.Z + tol:
                return False
        return True
    except Exception:
        return True


def get_plan_view_z_bounds(host_doc, view_plan):
    """Tính khoảng cao độ Z (min_z, max_z) theo View Range của ViewPlan (fallback Revit <= 2023)."""
    try:
        vr = view_plan.GetViewRange()
        if vr is None:
            return (None, None)

        def resolve_plane_z(plane):
            lvl_id = vr.GetLevelId(plane)
            if not is_valid_id(lvl_id):
                return None
            lvl = host_doc.GetElement(lvl_id)
            if not isinstance(lvl, Level):
                return None
            return lvl.ProjectElevation + vr.GetOffset(plane)

        z_top = resolve_plane_z(PlanViewPlane.TopClipPlane)
        z_cut = resolve_plane_z(PlanViewPlane.CutPlane)
        z_bot = resolve_plane_z(PlanViewPlane.BottomClipPlane)
        z_depth = resolve_plane_z(PlanViewPlane.ViewDepthPlane)

        lows = [z for z in (z_depth, z_bot) if z is not None]
        highs = [z for z in (z_top, z_cut) if z is not None]
        min_z = min(lows) if lows else None
        max_z = max(highs) if highs else None
        return (min_z, max_z)
    except Exception:
        return (None, None)


def is_linked_elem_in_view_fallback(host_doc, active_view, link_tf, linked_elem, plan_z_bounds):
    """Lọc tương đối phần tử Link nằm trong vùng nhìn của view cho Revit <= 2023."""
    try:
        bbox = linked_elem.get_BoundingBox(None)
        if bbox is None:
            return True
        host_corners = [link_tf.OfPoint(pt) for pt in get_bbox_corners(bbox)]

        # Kiểm tra CropBox (mặt bằng, mặt đứng, mặt cắt, 3D có bật crop)
        if getattr(active_view, "CropBoxActive", False):
            crop_box = active_view.CropBox
            if crop_box is not None:
                if isinstance(active_view, ViewPlan):
                    inv_tf = crop_box.Transform.Inverse
                    xs = [inv_tf.OfPoint(p).X for p in host_corners]
                    ys = [inv_tf.OfPoint(p).Y for p in host_corners]
                    tol = 1e-4
                    if max(xs) < crop_box.Min.X - tol or min(xs) > crop_box.Max.X + tol:
                        return False
                    if max(ys) < crop_box.Min.Y - tol or min(ys) > crop_box.Max.Y + tol:
                        return False
                else:
                    if not bbox_intersects_box_in_local_space(host_corners, crop_box):
                        return False

        # Kiểm tra SectionBox của View3D
        if isinstance(active_view, View3D) and active_view.IsSectionBoxActive:
            sec_box = active_view.GetSectionBox()
            if not bbox_intersects_box_in_local_space(host_corners, sec_box):
                return False

        # Kiểm tra View Range theo cao độ Z của ViewPlan
        if isinstance(active_view, ViewPlan) and plan_z_bounds is not None:
            min_z, max_z = plan_z_bounds
            zs = [p.Z for p in host_corners]
            tol = 1e-4
            if min_z is not None and max(zs) < min_z - tol:
                return False
            if max_z is not None and min(zs) > max_z + tol:
                return False

        return True
    except Exception:
        return True


def collect_matching_link_references(host_doc, active_view, link_inst, target_sigs, seen_pairs):
    """
    Tìm toàn bộ đối tượng khớp signature trong 1 RevitLinkInstance đang hiển thị ở active_view.
    - Ưu tiên FilteredElementCollector(host_doc, active_view.Id, link_inst.Id) của Revit 2024+.
    - Tự động fallback sang lọc hình học View Range / CropBox / SectionBox cho Revit 2023.
    """
    refs = []
    link_doc = link_inst.GetLinkDocument()
    if link_doc is None:
        return refs

    link_inst_id_val = get_id_val(link_inst.Id)

    # Thử dùng API chuẩn Revit 2024+: FilteredElementCollector(hostDoc, viewId, linkId)
    used_native_view_collector = False
    try:
        collector = (
            FilteredElementCollector(host_doc, active_view.Id, link_inst.Id)
            .WhereElementIsNotElementType()
        )
        used_native_view_collector = True
    except TypeError:
        collector = None
    except Exception:
        collector = None

    if used_native_view_collector and collector is not None:
        for el in collector:
            if el is None or not el.IsValidObject:
                continue
            sig = get_match_signature(el)
            if sig not in target_sigs:
                continue
            pair = (link_inst_id_val, get_id_val(el.Id))
            if pair in seen_pairs:
                continue
            try:
                link_ref = Reference(el).CreateLinkReference(link_inst)
                if link_ref is not None:
                    seen_pairs.add(pair)
                    refs.append(link_ref)
            except Exception:
                continue
        return refs

    # Fallback cho Revit <= 2023
    link_tf = link_inst.GetTotalTransform()
    plan_z_bounds = (
        get_plan_view_z_bounds(host_doc, active_view)
        if isinstance(active_view, ViewPlan)
        else None
    )

    fallback_collector = (
        FilteredElementCollector(link_doc)
        .WhereElementIsNotElementType()
    )
    for el in fallback_collector:
        if el is None or not el.IsValidObject:
            continue
        sig = get_match_signature(el)
        if sig not in target_sigs:
            continue
        if not is_linked_elem_in_view_fallback(host_doc, active_view, link_tf, el, plan_z_bounds):
            continue
        pair = (link_inst_id_val, get_id_val(el.Id))
        if pair in seen_pairs:
            continue
        try:
            link_ref = Reference(el).CreateLinkReference(link_inst)
            if link_ref is not None:
                seen_pairs.add(pair)
                refs.append(link_ref)
        except Exception:
            continue

    return refs


def get_visible_link_instances_by_type(host_doc, active_view, target_link_type_vals, fallback_link_insts):
    """
    Lấy tất cả RevitLinkInstance đang hiển thị trong active_view
    thuộc cùng RevitLinkType với các đối tượng Link đã chọn.
    """
    result = []
    seen = set()

    try:
        vis_links = (
            FilteredElementCollector(host_doc, active_view.Id)
            .OfClass(RevitLinkInstance)
            .WhereElementIsNotElementType()
        )
        for li in vis_links:
            if li is None or not li.IsValidObject:
                continue
            lt_val = get_id_val(li.GetTypeId())
            if lt_val in target_link_type_vals:
                li_val = get_id_val(li.Id)
                if li_val not in seen:
                    seen.add(li_val)
                    result.append(li)
    except Exception:
        pass

    # Đảm bảo ít nhất chính RevitLinkInstance vừa chọn/pick luôn có mặt
    for li in fallback_link_insts:
        if li is None or not li.IsValidObject:
            continue
        li_val = get_id_val(li.Id)
        if li_val not in seen:
            seen.add(li_val)
            result.append(li)

    return result


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if not is_supported_view(active_view):
        TaskDialog.Show(
            TOOL_TITLE,
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...) để sử dụng lệnh.",
        )
        return

    try:
        source_items = get_source_items(uidoc, doc)
        if not source_items:
            return

        host_target_sigs = set()
        link_sigs_by_type = {}
        selected_link_insts = []

        for elem, is_linked, link_inst in source_items:
            sig = get_match_signature(elem)
            if sig is None:
                continue
            if is_linked and link_inst is not None:
                lt_val = get_id_val(link_inst.GetTypeId())
                if lt_val not in link_sigs_by_type:
                    link_sigs_by_type[lt_val] = set()
                link_sigs_by_type[lt_val].add(sig)
                selected_link_insts.append(link_inst)
            else:
                host_target_sigs.add(sig)

        matched_host_elems = []
        if host_target_sigs:
            matched_host_elems = collect_matching_host_elements(
                doc, active_view, host_target_sigs
            )

        matched_link_refs = []
        if link_sigs_by_type:
            target_link_insts = get_visible_link_instances_by_type(
                doc, active_view, set(link_sigs_by_type.keys()), selected_link_insts
            )
            seen_pairs = set()
            for li in target_link_insts:
                lt_val = get_id_val(li.GetTypeId())
                sigs = link_sigs_by_type.get(lt_val)
                if not sigs:
                    continue
                matched_link_refs.extend(
                    collect_matching_link_references(doc, active_view, li, sigs, seen_pairs)
                )

        if not matched_host_elems and not matched_link_refs:
            TaskDialog.Show(
                TOOL_TITLE,
                u"Không tìm thấy đối tượng cùng loại nào đang hiển thị trong view hiện hành.",
            )
            return

        # Nếu chỉ có đối tượng Host -> dùng SetElementIds để tương thích tối đa và giữ đầy đủ thao tác chỉnh sửa Host
        if not matched_link_refs:
            host_ids = List[ElementId]([el.Id for el in matched_host_elems])
            uidoc.Selection.SetElementIds(host_ids)
            return

        # Có đối tượng trong Revit Link -> dùng SetReferences (Revit 2023+)
        if not hasattr(uidoc.Selection, "SetReferences"):
            if matched_host_elems:
                uidoc.Selection.SetElementIds(
                    List[ElementId]([el.Id for el in matched_host_elems])
                )
            TaskDialog.Show(
                TOOL_TITLE,
                u"Tìm thấy {} đối tượng khớp trong file Revit Link, "
                u"nhưng phiên bản Revit hiện tại chưa hỗ trợ Selection.SetReferences (cần Revit 2023+).".format(
                    len(matched_link_refs)
                ),
            )
            return

        all_refs = List[Reference]()
        for el in matched_host_elems:
            try:
                all_refs.Add(Reference(el))
            except Exception:
                pass
        for lref in matched_link_refs:
            all_refs.Add(lref)

        if all_refs.Count == 0:
            TaskDialog.Show(
                TOOL_TITLE,
                u"Không thể tạo Reference hợp lệ cho các đối tượng tìm thấy.",
            )
            return

        uidoc.Selection.SetReferences(all_refs)

    except OperationCanceledException:
        pass
    except Exception as ex:
        TaskDialog.Show(TOOL_TITLE, u"Lỗi thực thi:\n{}".format(ex))


if __name__ == "__main__":
    main()
