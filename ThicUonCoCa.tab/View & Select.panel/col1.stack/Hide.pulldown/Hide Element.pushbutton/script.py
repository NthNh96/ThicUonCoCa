# -*- coding: utf-8 -*-
import json
import System
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Category,
    Element,
    ElementFilter,
    ElementId,
    ElementParameterFilter,
    FilteredElementCollector,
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


TOOL_TITLE = u"Hide Element"
STATE_DOMAIN_KEY = "ThicUonCoCa_HideElement_StateJson"
FILTER_PREFIX_FMT = u"_TUC_HideLink_{}_"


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


def _load_all_state():
    try:
        raw = System.AppDomain.CurrentDomain.GetData(STATE_DOMAIN_KEY)
        if raw:
            data = json.loads(str(raw))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_all_state(data):
    try:
        System.AppDomain.CurrentDomain.SetData(STATE_DOMAIN_KEY, json.dumps(data))
    except Exception:
        pass


def get_view_hidden_pairs(doc, view):
    """Trả về dict {cat_val_int: set((fam_name, type_name), ...)} đang ẩn cộng dồn trên view."""
    all_state = _load_all_state()
    vkey = get_view_state_key(doc, view)
    raw_map = all_state.get(vkey, {})
    result = {}
    if isinstance(raw_map, dict):
        for k, pairs in raw_map.items():
            try:
                cval = int(k)
            except Exception:
                continue
            pair_set = set()
            for item in pairs:
                if isinstance(item, list) and len(item) == 2:
                    pair_set.add((item[0], item[1]))
            if pair_set:
                result[cval] = pair_set
    return result


def save_view_hidden_pairs(doc, view, pairs_by_cat):
    all_state = _load_all_state()
    vkey = get_view_state_key(doc, view)
    serialized = {}
    for cval, pair_set in pairs_by_cat.items():
        if pair_set:
            serialized[str(cval)] = [[p[0], p[1]] for p in pair_set]
    if serialized:
        all_state[vkey] = serialized
    elif vkey in all_state:
        del all_state[vkey]
    _save_all_state(all_state)


def clear_view_hidden_pairs(doc, view):
    all_state = _load_all_state()
    vkey = get_view_state_key(doc, view)
    if vkey in all_state:
        del all_state[vkey]
        _save_all_state(all_state)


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
        return True

    def AllowReference(self, reference, position):
        elem, _, _, _ = resolve_reference(self._doc, reference)
        return elem is not None


def get_source_items(uidoc, host_doc):
    """
    Lấy danh sách đối tượng cần ẩn từ pre-selection (hỗ trợ cả Host và Tab-chọn trong Link),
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

    if items:
        return items

    picked_ref = uidoc.Selection.PickObject(
        ObjectType.PointOnElement,
        HostOrLinkElementFilter(host_doc),
        u"Chọn 1 đối tượng (Host hoặc Revit Link) để Hide Element (Nhấn ESC để thoát)...",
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


def create_string_equals_rule(param_id, value):
    try:
        return ParameterFilterRuleFactory.CreateEqualsRule(param_id, value)
    except TypeError:
        return ParameterFilterRuleFactory.CreateEqualsRule(param_id, value, True)


def build_match_types_filter(host_doc, cat_id, family_type_pairs):
    """
    Tạo ElementFilter khớp tất cả phần tử thuộc tập family_type_pairs:
      OR_i (Family == F_i AND Type == T_i)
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

    or_clauses = List[ElementFilter]()

    for fam_name, type_name in family_type_pairs:
        and_clauses = List[ElementFilter]()
        if can_filter_fam and fam_name:
            rule = create_string_equals_rule(fam_param_id, fam_name)
            and_clauses.Add(ElementParameterFilter(rule))
        if can_filter_type and type_name:
            rule = create_string_equals_rule(type_param_id, type_name)
            and_clauses.Add(ElementParameterFilter(rule))

        if and_clauses.Count == 1:
            or_clauses.Add(and_clauses[0])
        elif and_clauses.Count > 1:
            or_clauses.Add(LogicalAndFilter(and_clauses))

    if or_clauses.Count == 0:
        return None
    if or_clauses.Count == 1:
        return or_clauses[0]
    return LogicalOrFilter(or_clauses)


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


def cleanup_stale_hide_filters(doc, active_view):
    """Dọn các filter tạm cũ của view khi người dùng đã tắt Temporary View Properties từ trước."""
    prefix = FILTER_PREFIX_FMT.format(get_id_val(active_view.Id))
    to_delete = []
    for pfe in FilteredElementCollector(doc).OfClass(ParameterFilterElement):
        try:
            fname = pfe.Name or u""
        except Exception:
            continue
        if fname.startswith(prefix):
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
    """Đưa tạm các Revit Link về chế độ By Host View để View Filter áp dụng vào bên trong Link."""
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


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if not is_supported_view(active_view):
        TaskDialog.Show(
            TOOL_TITLE,
            u"View hiện hành không hỗ trợ Hide Element.\n"
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...).",
        )
        return

    try:
        source_items = get_source_items(uidoc, doc)
        if not source_items:
            return

        host_ids = []
        link_items = []
        for elem, src_doc, is_linked, link_inst in source_items:
            if is_linked:
                link_items.append((elem, src_doc, link_inst))
            else:
                host_ids.append(elem.Id)

        if link_items and not can_use_temp_view_props(active_view):
            TaskDialog.Show(
                TOOL_TITLE,
                u"View hiện hành ('{}') không hỗ trợ Temporary View Properties để ẩn đối tượng trong Revit Link.".format(
                    active_view.Name
                ),
            )
            return

        # Nếu view không còn ở TemporaryViewProperties (đã Restore trước đó) -> reset bộ nhớ cộng dồn
        was_temp_props_active = is_in_temp_view_props(active_view)
        if was_temp_props_active:
            accum_pairs_by_cat = get_view_hidden_pairs(doc, active_view)
        else:
            accum_pairs_by_cat = {}
            clear_view_hidden_pairs(doc, active_view)

        touched_cat_map = {}
        fallback_hide_cat_ids = []

        for elem, src_doc, _ in link_items:
            host_cat = map_category_to_host(doc, elem, True)
            if host_cat is None or not is_valid_id(host_cat.Id):
                continue
            cval = get_id_val(host_cat.Id)
            touched_cat_map[cval] = host_cat
            fam_name, type_name = get_family_and_type_names(elem, src_doc)
            if fam_name or type_name:
                if cval not in accum_pairs_by_cat:
                    accum_pairs_by_cat[cval] = set()
                accum_pairs_by_cat[cval].add((fam_name, type_name))
            else:
                fallback_hide_cat_ids.append(host_cat.Id)

        prefix = FILTER_PREFIX_FMT.format(get_id_val(active_view.Id))

        t = Transaction(doc, TOOL_TITLE)
        try:
            t.Start()

            # 1. Ẩn chính xác từng phần tử Host (Temporary Hide Element)
            if host_ids:
                valid_host_ids = []
                for eid in host_ids:
                    el = doc.GetElement(eid)
                    if el is not None and el.IsValidObject:
                        try:
                            if el.CanBeHidden(active_view):
                                valid_host_ids.append(eid)
                        except Exception:
                            valid_host_ids.append(eid)
                if valid_host_ids:
                    active_view.HideElementsTemporary(List[ElementId](valid_host_ids))

            # 2. Ẩn đối tượng Revit Link theo Family & Type bằng Temporary View Properties + View Filter tạm
            if link_items:
                if not was_temp_props_active:
                    cleanup_stale_hide_filters(doc, active_view)
                    active_view.EnableTemporaryViewPropertiesMode(active_view.Id)
                    doc.Regenerate()

                reset_links_to_by_host_view(doc, active_view)

                for cval, host_cat in touched_cat_map.items():
                    pairs = accum_pairs_by_cat.get(cval)
                    if pairs:
                        elem_filter = build_match_types_filter(doc, host_cat.Id, pairs)
                        if elem_filter is not None:
                            fname = u"{}{}".format(prefix, abs(cval))
                            upsert_view_filter(doc, active_view, fname, host_cat.Id, elem_filter)
                            continue
                    # Fallback nếu Category không hỗ trợ lọc Family/Type trong View Filter
                    if can_hide_category(active_view, host_cat.Id):
                        try:
                            active_view.SetCategoryHidden(host_cat.Id, True)
                        except Exception:
                            pass

                for cid in fallback_hide_cat_ids:
                    if can_hide_category(active_view, cid):
                        try:
                            active_view.SetCategoryHidden(cid, True)
                        except Exception:
                            pass

            t.Commit()
        except Exception as ex:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            TaskDialog.Show(
                TOOL_TITLE,
                u"Không thể Hide Element trên view '{}':\n{}".format(active_view.Name, ex),
            )
            return

        if link_items:
            save_view_hidden_pairs(doc, active_view, accum_pairs_by_cat)

        try:
            uidoc.RefreshActiveView()
        except Exception:
            pass

    except OperationCanceledException:
        pass
    except Exception as ex:
        TaskDialog.Show(TOOL_TITLE, u"Lỗi thực thi:\n{}".format(ex))


if __name__ == "__main__":
    main()
