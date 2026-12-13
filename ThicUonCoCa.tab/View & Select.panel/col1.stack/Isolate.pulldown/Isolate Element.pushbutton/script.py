# -*- coding: utf-8 -*-
import System
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Category,
    CategoryType,
    Element,
    ElementFilter,
    ElementId,
    ElementParameterFilter,
    FilteredElementCollector,
    ImportInstance,
    LogicalAndFilter,
    LogicalOrFilter,
    ParameterFilterElement,
    ParameterFilterRuleFactory,
    ParameterFilterUtilities,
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


TOOL_TITLE = u"Isolate Element"
STATE_DOMAIN_KEY = "ThicUonCoCa_IsolateElement_ActiveViews"
FILTER_PREFIX_FMT = u"_TUC_IsoLink_{}_"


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


def is_in_temp_hide_isolate(view):
    try:
        return bool(view.IsInTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate))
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
    """Phân giải 1 Reference thành tuple (elem, source_doc, is_linked, link_instance)."""
    if ref is None or not is_valid_id(ref.ElementId):
        return (None, None, False, None)

    if is_valid_id(ref.LinkedElementId):
        link_inst = host_doc.GetElement(ref.ElementId)
        if not isinstance(link_inst, RevitLinkInstance) or not link_inst.IsValidObject:
            return (None, None, False, None)
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            return (None, None, False, None)
        linked_elem = link_doc.GetElement(ref.LinkedElementId)
        if linked_elem is None or not linked_elem.IsValidObject:
            return (None, None, False, None)
        return (linked_elem, link_doc, True, link_inst)

    host_elem = host_doc.GetElement(ref.ElementId)
    if host_elem is None or not host_elem.IsValidObject:
        return (None, None, False, None)
    return (host_elem, host_doc, False, None)


class HostOrLinkElementFilter(ISelectionFilter):
    """Cho phép chọn đối tượng thuộc Host hoặc bên trong Revit Link."""

    def __init__(self, host_doc):
        self._doc = host_doc

    def AllowElement(self, elem):
        if elem is None or not elem.IsValidObject:
            return False
        if isinstance(elem, RevitLinkInstance):
            return True
        return elem.Category is not None

    def AllowReference(self, reference, position):
        elem, _, _, _ = resolve_reference(self._doc, reference)
        return elem is not None and elem.Category is not None


def get_preselected_items(uidoc, host_doc):
    """Đọc các đối tượng đang chọn sẵn (hỗ trợ cả Host và Tab-chọn trong Link)."""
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
            elem, src_doc, is_linked, link_inst = resolve_reference(host_doc, ref)
            if elem is None:
                continue
            key = (
                is_linked,
                get_id_val(link_inst.Id) if link_inst is not None else -1,
                get_id_val(elem.Id),
            )
            if key not in seen:
                seen.add(key)
                items.append((elem, src_doc, is_linked, link_inst))
    else:
        for eid in uidoc.Selection.GetElementIds():
            elem = host_doc.GetElement(eid)
            if elem is None or not elem.IsValidObject:
                continue
            key = (False, -1, get_id_val(elem.Id))
            if key not in seen:
                seen.add(key)
                items.append((elem, host_doc, False, None))

    return items


def pick_one_source_item(uidoc, host_doc):
    picked_ref = uidoc.Selection.PickObject(
        ObjectType.PointOnElement,
        HostOrLinkElementFilter(host_doc),
        u"Chọn 1 đối tượng (Host hoặc Revit Link) để Isolate Element (Nhấn ESC để thoát)...",
    )
    elem, src_doc, is_linked, link_inst = resolve_reference(host_doc, picked_ref)
    if elem is not None:
        return [(elem, src_doc, is_linked, link_inst)]
    return []


def get_top_level_category(cat):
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


def get_element_name_safe(elem):
    if elem is None:
        return None
    try:
        return Element.Name.__get__(elem)
    except Exception:
        pass
    try:
        p = elem.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if p is not None and p.AsString():
            return p.AsString()
    except Exception:
        pass
    try:
        return elem.Name
    except Exception:
        return None


def get_param_string_value(elem, elem_type, bip):
    for obj in (elem, elem_type):
        if obj is None:
            continue
        try:
            p = obj.get_Parameter(bip)
            if p is None:
                continue
            val = p.AsString()
            if val is not None and val != u"":
                return val
            vstr = p.AsValueString()
            if vstr is not None and vstr != u"":
                return vstr
        except Exception:
            pass
    return None


def get_family_and_type_names(elem, src_doc):
    """Lấy cặp (family_name, type_name) khớp với tham số View Filter của Revit."""
    elem_type = None
    try:
        tid = elem.GetTypeId()
        if is_valid_id(tid) and src_doc is not None:
            elem_type = src_doc.GetElement(tid)
    except Exception:
        elem_type = None

    family_name = get_param_string_value(elem, elem_type, BuiltInParameter.ALL_MODEL_FAMILY_NAME)
    if not family_name and elem_type is not None:
        try:
            family_name = elem_type.FamilyName
        except Exception:
            family_name = None

    type_name = get_param_string_value(elem, elem_type, BuiltInParameter.ALL_MODEL_TYPE_NAME)
    if not type_name and elem_type is not None:
        type_name = get_element_name_safe(elem_type)

    return (family_name, type_name)


def create_string_not_equals_rule(param_id, value):
    try:
        return ParameterFilterRuleFactory.CreateNotEqualsRule(param_id, value)
    except TypeError:
        return ParameterFilterRuleFactory.CreateNotEqualsRule(param_id, value, True)


def build_exclude_other_types_filter(host_doc, cat_id, family_type_pairs):
    """
    Tạo ElementFilter ẩn mọi phần tử KHÔNG thuộc tập family_type_pairs:
    Theo De Morgan:
      NOT (OR_i (Family == F_i AND Type == T_i))
      == AND_i ((Family != F_i) OR (Type != T_i))
    """
    try:
        filterable_cats = ParameterFilterUtilities.GetAllFilterableCategories()
        filterable_cat_vals = set(get_id_val(cid) for cid in filterable_cats)
        if get_id_val(cat_id) not in filterable_cat_vals:
            return None
    except Exception:
        return None

    try:
        cat_list = List[ElementId]([cat_id])
        common_params = ParameterFilterUtilities.GetFilterableParametersInCommon(host_doc, cat_list)
        common_param_vals = set(get_id_val(pid) for pid in common_params)
    except Exception:
        return None

    fam_param_id = ElementId(BuiltInParameter.ALL_MODEL_FAMILY_NAME)
    type_param_id = ElementId(BuiltInParameter.ALL_MODEL_TYPE_NAME)
    can_filter_fam = get_id_val(fam_param_id) in common_param_vals
    can_filter_type = get_id_val(type_param_id) in common_param_vals

    if not can_filter_fam and not can_filter_type:
        return None

    and_clauses = List[ElementFilter]()

    for fam_name, type_name in family_type_pairs:
        or_clauses = List[ElementFilter]()
        if can_filter_fam and fam_name:
            rule = create_string_not_equals_rule(fam_param_id, fam_name)
            or_clauses.Add(ElementParameterFilter(rule))
        if can_filter_type and type_name:
            rule = create_string_not_equals_rule(type_param_id, type_name)
            or_clauses.Add(ElementParameterFilter(rule))

        if or_clauses.Count == 1:
            and_clauses.Add(or_clauses[0])
        elif or_clauses.Count > 1:
            and_clauses.Add(LogicalOrFilter(or_clauses))

    if and_clauses.Count == 0:
        return None
    if and_clauses.Count == 1:
        return and_clauses[0]
    return LogicalAndFilter(and_clauses)


def find_existing_param_filter_by_name(doc, filter_name):
    for pfe in FilteredElementCollector(doc).OfClass(ParameterFilterElement):
        try:
            if pfe.Name == filter_name:
                return pfe
        except Exception:
            continue
    return None


def upsert_view_filter(doc, active_view, filter_name, cat_id, elem_filter):
    """Tạo mới hoặc cập nhật ParameterFilterElement tạm, gắn vào active_view và ẩn đi."""
    cat_list = List[ElementId]([cat_id])
    pfe = find_existing_param_filter_by_name(doc, filter_name)

    if pfe is None:
        pfe = ParameterFilterElement.Create(doc, filter_name, cat_list, elem_filter)
    else:
        pfe.SetCategories(cat_list)
        pfe.SetElementFilter(elem_filter)

    try:
        if not active_view.IsFilterApplied(pfe.Id):
            active_view.AddFilter(pfe.Id)
    except Exception:
        try:
            active_view.AddFilter(pfe.Id)
        except Exception:
            pass

    active_view.SetFilterVisibility(pfe.Id, False)
    return pfe.Id


def cleanup_temp_filters_for_view(doc, active_view, keep_filter_names=None):
    """Xóa các ParameterFilterElement tạm của view không còn dùng để giữ dự án sạch sẽ."""
    prefix = FILTER_PREFIX_FMT.format(get_id_val(active_view.Id))
    keep_set = set(keep_filter_names) if keep_filter_names else set()

    to_delete = []
    for pfe in FilteredElementCollector(doc).OfClass(ParameterFilterElement):
        try:
            fname = pfe.Name or u""
        except Exception:
            continue
        if fname.startswith(prefix) and fname not in keep_set:
            to_delete.append(pfe.Id)

    for fid in to_delete:
        try:
            if active_view.IsFilterApplied(fid):
                active_view.RemoveFilter(fid)
        except Exception:
            pass
        try:
            doc.Delete(fid)
        except Exception:
            pass


def reset_links_to_by_host_view(host_doc, active_view):
    """Đưa tạm các Revit Link về chế độ By Host View trong Temporary View Properties (Revit 2024+)."""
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


def restore_view_isolation(doc, uidoc, active_view):
    """Khôi phục view về trạng thái ban đầu và xóa toàn bộ filter tạm đã tạo."""
    t = Transaction(doc, u"Restore Isolate Element")
    try:
        t.Start()
        if is_in_temp_hide_isolate(active_view):
            active_view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate)
        if is_in_temp_view_props(active_view):
            active_view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryViewProperties)
            doc.Regenerate()
        cleanup_temp_filters_for_view(doc, active_view, keep_filter_names=None)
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


def isolate_host_only(doc, uidoc, active_view, host_ids):
    """Chỉ có đối tượng Host -> dùng trực tiếp IsolateElementsTemporary giống lệnh HI gốc."""
    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()
        if is_in_temp_view_props(active_view) and is_view_marked_isolated(doc, active_view):
            active_view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryViewProperties)
            doc.Regenerate()
            cleanup_temp_filters_for_view(doc, active_view, keep_filter_names=None)
        active_view.IsolateElementsTemporary(List[ElementId](host_ids))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể Isolate Element trên view '{}':\n{}".format(active_view.Name, ex),
        )
        return

    mark_view_isolated(doc, active_view)
    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def isolate_with_links(doc, uidoc, active_view, source_items):
    """
    Cô lập kết hợp khi có đối tượng trong Revit Link:
    1. Bật Temporary View Properties -> ẩn mọi Category khác (giữ Category đích + OST_RvtLinks).
    2. Trong từng Category đích: tạo View Filter tạm ẩn mọi đối tượng khác Family & Type.
    3. Ở phía Host: ẩn tạm các đối tượng Host không được chọn và các RevitLinkInstance không chứa đối tượng được chọn.
    """
    keep_cats = []
    keep_cat_map = {}
    pairs_by_cat = {}
    selected_host_id_vals = set()
    selected_link_inst_vals = set()
    has_import = False

    for elem, src_doc, is_linked, link_inst in source_items:
        if isinstance(elem, ImportInstance):
            has_import = True
        if is_linked and link_inst is not None:
            selected_link_inst_vals.add(get_id_val(link_inst.Id))
        else:
            selected_host_id_vals.add(get_id_val(elem.Id))

        host_cat = map_category_to_host(doc, elem, is_linked)
        if host_cat is None or not is_valid_id(host_cat.Id):
            continue
        cval = get_id_val(host_cat.Id)
        if cval not in keep_cat_map:
            keep_cat_map[cval] = host_cat
            keep_cats.append(host_cat)
            pairs_by_cat[cval] = set()

        fam_name, type_name = get_family_and_type_names(elem, src_doc)
        if fam_name or type_name:
            pairs_by_cat[cval].add((fam_name, type_name))

    if not keep_cats:
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không xác định được Category hợp lệ từ đối tượng đã chọn.",
        )
        return

    keep_vals = set(keep_cat_map.keys())
    rvt_links_cat = Category.GetCategory(doc, BuiltInCategory.OST_RvtLinks)
    if rvt_links_cat is not None and is_valid_id(rvt_links_cat.Id):
        keep_vals.add(get_id_val(rvt_links_cat.Id))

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

    prefix = FILTER_PREFIX_FMT.format(get_id_val(active_view.Id))
    used_filter_names = set()

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        if is_in_temp_hide_isolate(active_view):
            active_view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate)

        if not is_in_temp_view_props(active_view):
            active_view.EnableTemporaryViewPropertiesMode(active_view.Id)
            doc.Regenerate()

        reset_links_to_by_host_view(doc, active_view)

        # Master switches (giữ AreModelCategoriesHidden = False vì OST_RvtLinks là Model Category)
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

        # Ẩn toàn bộ Category khác, chỉ bật các Category đích + OST_RvtLinks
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

        # Tạo/cập nhật View Filter ẩn mọi Family & Type khác trong các Category đích
        for cval, host_cat in keep_cat_map.items():
            pairs = pairs_by_cat.get(cval)
            if not pairs:
                continue
            elem_filter = build_exclude_other_types_filter(doc, host_cat.Id, pairs)
            if elem_filter is None:
                continue
            fname = u"{}{}".format(prefix, abs(cval))
            upsert_view_filter(doc, active_view, fname, host_cat.Id, elem_filter)
            used_filter_names.add(fname)

        # Dọn các filter tạm thừa từ lần chạy trước trên cùng view
        cleanup_temp_filters_for_view(doc, active_view, keep_filter_names=used_filter_names)
        doc.Regenerate()

        # Ẩn tạm các đối tượng Host không được chọn (và các RevitLinkInstance không có đối tượng được chọn)
        host_ids_to_hide = []
        seen_hide = set()
        for el in FilteredElementCollector(doc, active_view.Id).WhereElementIsNotElementType():
            if el is None or not el.IsValidObject:
                continue
            el_val = get_id_val(el.Id)
            if el_val in seen_hide:
                continue
            if isinstance(el, RevitLinkInstance):
                if el_val not in selected_link_inst_vals:
                    try:
                        if el.CanBeHidden(active_view):
                            seen_hide.add(el_val)
                            host_ids_to_hide.append(el.Id)
                    except Exception:
                        pass
            else:
                if el_val not in selected_host_id_vals:
                    try:
                        if el.CanBeHidden(active_view):
                            seen_hide.add(el_val)
                            host_ids_to_hide.append(el.Id)
                    except Exception:
                        pass

        if host_ids_to_hide:
            active_view.HideElementsTemporary(List[ElementId](host_ids_to_hide))

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể Isolate Element trên view '{}':\n{}".format(active_view.Name, ex),
        )
        return

    mark_view_isolated(doc, active_view)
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
            u"View hiện hành không hỗ trợ Isolate Element.\n"
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...).",
        )
        return

    try:
        source_items = get_preselected_items(uidoc, doc)

        # Bấm lại nút khi không chọn gì trên view đang được cô lập -> khôi phục hiển thị
        if (
            not source_items
            and is_view_marked_isolated(doc, active_view)
            and (is_in_temp_view_props(active_view) or is_in_temp_hide_isolate(active_view))
        ):
            restore_view_isolation(doc, uidoc, active_view)
            return

        if not source_items:
            source_items = pick_one_source_item(uidoc, doc)
            if not source_items:
                return

        has_linked = any(is_linked for _, _, is_linked, _ in source_items)

        if not has_linked:
            host_ids = [elem.Id for elem, _, _, _ in source_items]
            isolate_host_only(doc, uidoc, active_view, host_ids)
            return

        if not can_use_temp_view_props(active_view):
            TaskDialog.Show(
                TOOL_TITLE,
                u"View hiện hành ('{}') không hỗ trợ Temporary View Properties để cô lập đối tượng trong Revit Link.".format(
                    active_view.Name
                ),
            )
            return

        isolate_with_links(doc, uidoc, active_view, source_items)

    except OperationCanceledException:
        pass
    except Exception as ex:
        TaskDialog.Show(TOOL_TITLE, u"Lỗi thực thi:\n{}".format(ex))


if __name__ == "__main__":
    main()
