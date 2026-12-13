# -*- coding: utf-8 -*-
import System
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    Category,
    ElementId,
    FilteredElementCollector,
    RevitLinkInstance,
    RevitLinkType,
    TemporaryViewMode,
    Transaction,
    ViewSchedule,
)
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException

try:
    from Autodesk.Revit.DB import LinkVisibility, RevitLinkGraphicsSettings
except Exception:
    LinkVisibility = None
    RevitLinkGraphicsSettings = None


TOOL_TITLE = u"Hide Category"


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
    """Kiểm tra view hiện hành có hỗ trợ ẩn Category không."""
    if view is None or not view.IsValidObject:
        return False
    if view.IsTemplate:
        return False
    if isinstance(view, ViewSchedule):
        return False
    return True


def is_in_temp_view_props(view):
    try:
        return bool(view.IsInTemporaryViewMode(TemporaryViewMode.TemporaryViewProperties))
    except Exception:
        return False


def can_use_temp_view_props(view):
    if is_in_temp_view_props(view):
        return True
    try:
        return bool(view.CanEnableTemporaryViewPropertiesMode())
    except Exception:
        return False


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


class HostOrLinkCategoryFilter(ISelectionFilter):
    """Cho phép chọn đối tượng thuộc Host hoặc bên trong Revit Link có Category hợp lệ."""

    def __init__(self, host_doc):
        self._doc = host_doc

    def AllowElement(self, elem):
        if elem is None or not elem.IsValidObject:
            return False
        if isinstance(elem, RevitLinkInstance):
            return True
        return elem.Category is not None

    def AllowReference(self, reference, position):
        elem, _, _ = resolve_reference(self._doc, reference)
        if elem is None:
            return False
        return elem.Category is not None


def get_source_items(uidoc, host_doc):
    """
    Lấy danh sách đối tượng nguồn từ pre-selection (hỗ trợ cả Host và Tab-chọn trong Link),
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
        HostOrLinkCategoryFilter(host_doc),
        u"Chọn 1 đối tượng (Host hoặc Revit Link) để Hide Category (Nhấn ESC để thoát)...",
    )
    elem, is_linked, link_inst = resolve_reference(host_doc, picked_ref)
    if elem is not None:
        return [(elem, is_linked, link_inst)]
    return []


def get_top_level_category(cat):
    """Lấy Category cấp cao nhất trong cây Category."""
    cur = cat
    while cur is not None:
        try:
            parent = cur.Parent
        except Exception:
            parent = None
        if parent is None:
            return cur
        cur = parent
    return cat


def can_hide_category(view, cat_id):
    if not is_valid_id(cat_id):
        return False
    try:
        return bool(view.CanCategoryBeHidden(cat_id))
    except Exception:
        return False


def map_category_to_host(host_doc, elem, is_linked):
    """Ánh xạ Category của đối tượng Host hoặc Link sang Category hợp lệ trong Host."""
    cat = elem.Category
    if cat is None:
        return None

    top_cat = get_top_level_category(cat)
    if top_cat is None:
        return None

    if not is_linked:
        return top_cat

    cat_val = get_id_val(top_cat.Id)
    if cat_val < 0:
        host_cat = None
        try:
            bic = System.Enum.ToObject(BuiltInCategory, System.Int32(cat_val))
            host_cat = Category.GetCategory(host_doc, bic)
        except Exception:
            host_cat = None

        if host_cat is None:
            try:
                host_cat = Category.GetCategory(host_doc, top_cat.Id)
            except Exception:
                host_cat = None

        if host_cat is not None:
            return host_cat

    target_name = getattr(top_cat, "Name", None)
    if target_name:
        try:
            for host_cat in host_doc.Settings.Categories:
                if host_cat.Name == target_name:
                    return host_cat
        except Exception:
            pass

    return None


def has_any_revit_link(host_doc):
    try:
        link_el = (
            FilteredElementCollector(host_doc)
            .OfClass(RevitLinkInstance)
            .FirstElement()
        )
        return link_el is not None
    except Exception:
        return False


def reset_links_to_by_host_view(host_doc, active_view):
    """
    Trong Temporary View Properties Mode, đưa tạm tất cả Revit Link về chế độ By Host View
    để việc ẩn Category áp dụng xuyên vào bên trong cả những Link đang đặt Custom / By Linked View.
    Khi Restore View Properties sẽ tự động khôi phục cài đặt gốc.
    """
    if RevitLinkGraphicsSettings is None or LinkVisibility is None:
        return
    if not hasattr(active_view, "SetLinkOverrides"):
        return

    link_ids = []
    seen = set()
    for cls in (RevitLinkType, RevitLinkInstance):
        try:
            for el in FilteredElementCollector(host_doc).OfClass(cls):
                if el is None or not el.IsValidObject:
                    continue
                val = get_id_val(el.Id)
                if val not in seen:
                    seen.add(val)
                    link_ids.append(el.Id)
        except Exception:
            pass

    for lid in link_ids:
        try:
            current = active_view.GetLinkOverrides(lid)
            if current is not None and current.LinkVisibilityType == LinkVisibility.ByHostView:
                continue
        except Exception:
            pass
        try:
            settings = RevitLinkGraphicsSettings()
            settings.LinkVisibilityType = LinkVisibility.ByHostView
            active_view.SetLinkOverrides(lid, settings)
        except Exception:
            pass


def hide_categories_with_temp_view_properties(doc, uidoc, active_view, hide_cats, need_sync_links):
    """
    Ẩn các Category đã chọn cho cả Host và Revit Link bằng Temporary View Properties + V/G Overrides:
    - Không làm thay đổi View Template hay cài đặt V/G gốc của View.
    - Cộng dồn tự nhiên qua nhiều lần bấm lệnh.
    """
    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        if not is_in_temp_view_props(active_view):
            active_view.EnableTemporaryViewPropertiesMode(active_view.Id)
            doc.Regenerate()

        if need_sync_links:
            reset_links_to_by_host_view(doc, active_view)

        hidden_any = False
        for cat in hide_cats:
            cid = cat.Id
            if not can_hide_category(active_view, cid):
                continue
            try:
                if not active_view.GetCategoryHidden(cid):
                    active_view.SetCategoryHidden(cid, True)
                hidden_any = True
            except Exception:
                continue

        if not hidden_any:
            t.RollBack()
            TaskDialog.Show(
                TOOL_TITLE,
                u"Category của đối tượng đã chọn không thể ẩn trên view '{}'.".format(
                    active_view.Name
                ),
            )
            return

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể Hide Category trên view '{}':\n{}".format(active_view.Name, ex),
        )
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def hide_categories_temporary_fallback(doc, uidoc, active_view, cat_ids):
    """Fallback dùng HideCategoriesTemporary cho view không hỗ trợ Temporary View Properties (Sheet/Legend)."""
    valid_ids = [cid for cid in cat_ids if can_hide_category(active_view, cid)]
    if not valid_ids:
        valid_ids = cat_ids

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()
        active_view.HideCategoriesTemporary(List[ElementId](valid_ids))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể Hide Category trên view '{}':\n{}".format(active_view.Name, ex),
        )
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if not is_supported_view(active_view):
        TaskDialog.Show(
            TOOL_TITLE,
            u"View hiện hành không hỗ trợ Hide Category.\n"
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...).",
        )
        return

    try:
        source_items = get_source_items(uidoc, doc)
        if not source_items:
            return

        hide_cats = []
        seen_cat_vals = set()
        any_from_link = False

        for elem, is_linked, _ in source_items:
            if is_linked:
                any_from_link = True
            host_cat = map_category_to_host(doc, elem, is_linked)
            if host_cat is None or not is_valid_id(host_cat.Id):
                continue
            val = get_id_val(host_cat.Id)
            if val not in seen_cat_vals:
                seen_cat_vals.add(val)
                hide_cats.append(host_cat)

        if not hide_cats:
            TaskDialog.Show(
                TOOL_TITLE,
                u"Không xác định được Category hợp lệ từ đối tượng đã chọn.",
            )
            return

        rvt_links_val = int(BuiltInCategory.OST_RvtLinks)
        hiding_only_rvt_links = len(seen_cat_vals) == 1 and rvt_links_val in seen_cat_vals
        need_sync_links = (not hiding_only_rvt_links) and (any_from_link or has_any_revit_link(doc))

        if can_use_temp_view_props(active_view):
            hide_categories_with_temp_view_properties(
                doc=doc,
                uidoc=uidoc,
                active_view=active_view,
                hide_cats=hide_cats,
                need_sync_links=need_sync_links,
            )
        else:
            cat_ids = [c.Id for c in hide_cats]
            hide_categories_temporary_fallback(doc, uidoc, active_view, cat_ids)

    except OperationCanceledException:
        pass
    except Exception as ex:
        TaskDialog.Show(TOOL_TITLE, u"Lỗi thực thi:\n{}".format(ex))


if __name__ == "__main__":
    main()
