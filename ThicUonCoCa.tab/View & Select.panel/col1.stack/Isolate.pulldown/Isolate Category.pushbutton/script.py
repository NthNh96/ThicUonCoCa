# -*- coding: utf-8 -*-
import System
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    Category,
    CategoryType,
    ElementId,
    FilteredElementCollector,
    ImportInstance,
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


TOOL_TITLE = u"Isolate Category"
STATE_DOMAIN_KEY = "ThicUonCoCa_IsolateCategory_ActiveViews"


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


def get_view_state_key(doc, view):
    try:
        doc_key = doc.PathName or doc.Title or u""
    except Exception:
        doc_key = u""
    return u"{}|{}".format(doc_key, get_id_val(view.Id))


def _get_active_view_keys():
    try:
        raw = System.AppDomain.CurrentDomain.GetData(STATE_DOMAIN_KEY)
        if raw:
            return set(str(raw).split(";;"))
    except Exception:
        pass
    return set()


def _save_active_view_keys(keys):
    try:
        clean = [k for k in keys if k]
        System.AppDomain.CurrentDomain.SetData(STATE_DOMAIN_KEY, ";;".join(clean))
    except Exception:
        pass


def mark_view_isolated(doc, view):
    keys = _get_active_view_keys()
    keys.add(get_view_state_key(doc, view))
    _save_active_view_keys(keys)


def unmark_view_isolated(doc, view):
    keys = _get_active_view_keys()
    keys.discard(get_view_state_key(doc, view))
    _save_active_view_keys(keys)


def is_view_marked_isolated(doc, view):
    return get_view_state_key(doc, view) in _get_active_view_keys()


def is_supported_view(view):
    """Kiểm tra view hiện hành có hỗ trợ cô lập Category không."""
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


def get_preselected_items(uidoc, host_doc):
    """Đọc các đối tượng đang được chọn sẵn (hỗ trợ cả Host và Tab-select trong Link)."""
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

    return items


def pick_one_source_item(uidoc, host_doc):
    picked_ref = uidoc.Selection.PickObject(
        ObjectType.PointOnElement,
        HostOrLinkCategoryFilter(host_doc),
        u"Chọn 1 đối tượng (Host hoặc Revit Link) để Isolate Category (Nhấn ESC để thoát)...",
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
    để các Category bên trong file Link (kể cả Link đang đặt Custom / By Linked View)
    đều được ẩn/hiện chính xác theo Host View. Khi Restore View Properties sẽ tự khôi phục.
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


def restore_temp_view_properties(doc, uidoc, active_view):
    """Tắt Temporary View Properties để khôi phục hiển thị ban đầu của View."""
    t = Transaction(doc, u"Restore Isolate Category")
    try:
        t.Start()
        active_view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryViewProperties)
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể khôi phục hiển thị view '{}':\n{}".format(active_view.Name, ex),
        )
        return

    unmark_view_isolated(doc, active_view)
    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def isolate_with_temp_view_properties(doc, uidoc, active_view, keep_cats, has_import, has_links):
    """
    Cô lập Category xuyên qua cả Host và Revit Link bằng Temporary View Properties + V/G Overrides:
    - Giữ nguyên View Template và cài đặt V/G gốc của View.
    - Ẩn toàn bộ các Category không được chọn (áp dụng xuyên vào bên trong các file Revit Link).
    - Chỉ giữ hiển thị các Category đã chọn (+ OST_RvtLinks để chứa đối tượng của Link).
    """
    keep_vals = set(get_id_val(c.Id) for c in keep_cats)

    has_annotation = False
    has_analytical = False
    has_point_cloud = False
    point_cloud_val = int(BuiltInCategory.OST_PointClouds)

    for c in keep_cats:
        try:
            if c.CategoryType == CategoryType.Annotation:
                has_annotation = True
            elif c.CategoryType == CategoryType.AnalyticalModel:
                has_analytical = True
        except Exception:
            pass
        if get_id_val(c.Id) == point_cloud_val:
            has_point_cloud = True

    rvt_links_cat = None
    if has_links:
        rvt_links_cat = Category.GetCategory(doc, BuiltInCategory.OST_RvtLinks)
        if rvt_links_cat is not None and is_valid_id(rvt_links_cat.Id):
            keep_vals.add(get_id_val(rvt_links_cat.Id))

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        # Tắt Temporary Hide/Isolate cũ nếu đang bật để tránh xung đột hiển thị
        try:
            if active_view.IsInTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate):
                active_view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate)
        except Exception:
            pass

        # Bật Temporary View Properties trên chính view hiện hành (không sửa View Template gốc)
        if not is_in_temp_view_props(active_view):
            active_view.EnableTemporaryViewPropertiesMode(active_view.Id)
            doc.Regenerate()

        # Đưa tạm tất cả Revit Link về By Host View để V/G lọc được cả Category bên trong Link
        if has_links:
            reset_links_to_by_host_view(doc, active_view)

        # Master switches:
        # Lưu ý: KHÔNG BAO GIỜ tắt AreModelCategoriesHidden vì OST_RvtLinks thuộc nhóm Model.
        try:
            if active_view.AreModelCategoriesHidden:
                active_view.AreModelCategoriesHidden = False
        except Exception:
            pass

        try:
            active_view.AreAnnotationCategoriesHidden = not has_annotation
        except Exception:
            pass

        try:
            active_view.AreAnalyticalModelCategoriesHidden = not has_analytical
        except Exception:
            pass

        try:
            active_view.AreImportCategoriesHidden = not has_import
        except Exception:
            pass

        try:
            if hasattr(active_view, "ArePointCloudsHidden"):
                active_view.ArePointCloudsHidden = not has_point_cloud
        except Exception:
            pass

        # Ẩn toàn bộ Category không nằm trong keep_vals, bật các Category thuộc keep_vals
        for cat in doc.Settings.Categories:
            if cat is None:
                continue
            cid = cat.Id
            if not can_hide_category(active_view, cid):
                continue
            should_hide = get_id_val(cid) not in keep_vals
            try:
                if active_view.GetCategoryHidden(cid) != should_hide:
                    active_view.SetCategoryHidden(cid, should_hide)
            except Exception:
                continue

        # Đảm bảo chắc chắn các category đích và OST_RvtLinks được bật hiện
        for c in keep_cats:
            if can_hide_category(active_view, c.Id):
                try:
                    if active_view.GetCategoryHidden(c.Id):
                        active_view.SetCategoryHidden(c.Id, False)
                except Exception:
                    pass

        if rvt_links_cat is not None and can_hide_category(active_view, rvt_links_cat.Id):
            try:
                if active_view.GetCategoryHidden(rvt_links_cat.Id):
                    active_view.SetCategoryHidden(rvt_links_cat.Id, False)
            except Exception:
                pass

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể Isolate Category trên view '{}':\n{}".format(
                active_view.Name, ex
            ),
        )
        return

    mark_view_isolated(doc, active_view)
    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def isolate_with_temporary_hide_isolate(doc, uidoc, active_view, cat_ids):
    """Fallback dùng IsolateCategoriesTemporary (cho Sheet/Legend hoặc chọn nguyên RevitLinkInstance)."""
    valid_ids = [cid for cid in cat_ids if can_hide_category(active_view, cid)]
    if not valid_ids:
        valid_ids = cat_ids

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()
        active_view.IsolateCategoriesTemporary(List[ElementId](valid_ids))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể Isolate Category trên view '{}':\n{}".format(
                active_view.Name, ex
            ),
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
            u"View hiện hành không hỗ trợ Isolate Category.\n"
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...).",
        )
        return

    try:
        source_items = get_preselected_items(uidoc, doc)

        # Nếu view đang được cô lập bởi tool này và người dùng không chọn đối tượng nào -> khôi phục lại view
        if (
            not source_items
            and is_in_temp_view_props(active_view)
            and is_view_marked_isolated(doc, active_view)
        ):
            restore_temp_view_properties(doc, uidoc, active_view)
            return

        if not source_items:
            source_items = pick_one_source_item(uidoc, doc)
            if not source_items:
                return

        # Trường hợp chọn nguyên đối tượng RevitLinkInstance (ở Host, không Tab vào trong):
        # Dùng IsolateCategoriesTemporary cho OST_RvtLinks giống lệnh IC gốc.
        all_whole_links = all(
            (not is_linked) and isinstance(elem, RevitLinkInstance)
            for elem, is_linked, _ in source_items
        )
        if all_whole_links:
            rvt_links_cat = Category.GetCategory(doc, BuiltInCategory.OST_RvtLinks)
            if rvt_links_cat is not None and is_valid_id(rvt_links_cat.Id):
                isolate_with_temporary_hide_isolate(doc, uidoc, active_view, [rvt_links_cat.Id])
            return

        keep_cats = []
        seen_cat_vals = set()
        any_from_link = False
        has_import = False

        for elem, is_linked, _ in source_items:
            if is_linked:
                any_from_link = True
            if isinstance(elem, ImportInstance):
                has_import = True
            host_cat = map_category_to_host(doc, elem, is_linked)
            if host_cat is None or not is_valid_id(host_cat.Id):
                continue
            val = get_id_val(host_cat.Id)
            if val not in seen_cat_vals:
                seen_cat_vals.add(val)
                keep_cats.append(host_cat)

        if not keep_cats:
            TaskDialog.Show(
                TOOL_TITLE,
                u"Không xác định được Category hợp lệ từ đối tượng đã chọn.",
            )
            return

        has_links = any_from_link or has_any_revit_link(doc)

        if can_use_temp_view_props(active_view):
            isolate_with_temp_view_properties(
                doc=doc,
                uidoc=uidoc,
                active_view=active_view,
                keep_cats=keep_cats,
                has_import=has_import,
                has_links=has_links,
            )
        else:
            cat_ids = [c.Id for c in keep_cats]
            isolate_with_temporary_hide_isolate(doc, uidoc, active_view, cat_ids)

    except OperationCanceledException:
        pass
    except Exception as ex:
        TaskDialog.Show(TOOL_TITLE, u"Lỗi thực thi:\n{}".format(ex))


if __name__ == "__main__":
    main()
