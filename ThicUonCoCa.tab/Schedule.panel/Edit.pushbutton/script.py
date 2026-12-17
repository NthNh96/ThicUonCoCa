# -*- coding: utf-8 -*-
__persistentengine__ = True

import clr
import re
import sys
import unicodedata

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System")
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

import System
from System.Collections.Generic import List as NetList
from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System.Diagnostics import Process
from System.Windows import (
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    MessageBox,
    MessageBoxButton,
    MessageBoxImage,
    MessageBoxResult,
    RoutedEventHandler,
    Thickness,
    VerticalAlignment,
    Visibility,
    WindowState,
)
from System.Windows.Controls import (
    Border,
    Button,
    ColumnDefinition,
    DataGridCellInfo,
    DataGridLength,
    DataGridTemplateColumn,
    Grid,
    RowDefinition,
    ScrollViewer,
    TextBlock,
    TextBox,
)
from System.Windows.Controls.Primitives import DataGridColumnHeader
from System.Windows.Data import CollectionViewSource
from System.Windows.Input import Cursors, Key, Keyboard, ModifierKeys
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Markup import XamlReader
from System.Windows.Media import BrushConverter, VisualTreeHelper

from Autodesk.Revit.DB import (
    BuiltInParameter,
    CellType,
    ElementId,
    FailureProcessingResult,
    FailureSeverity,
    FilteredElementCollector,
    IFailuresPreprocessor,
    Level,
    Material,
    ScheduleFieldType,
    ScheduleSheetInstance,
    ScheduleSortOrder,
    SectionType,
    StorageType,
    Transaction,
    ViewSchedule,
    ViewSheet,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from pyrevit import revit

TOOL_TITLE = u"Edit Schedule"
_SINGLETON_ATTR = "_THICUONCOCA_EDIT_SCHEDULE_WIN"
_NAT_SPLIT_RE = re.compile(u"([0-9]+)")
_BRUSH_CONV = BrushConverter()


def make_brush(hex_str):
    return _BRUSH_CONV.ConvertFromString(hex_str)


def eid_int(eid):
    if eid is None:
        return -1
    try:
        return int(eid.Value)
    except Exception:
        try:
            return int(eid.IntegerValue)
        except Exception:
            return -1


def make_element_id(id_int):
    try:
        return ElementId(System.Int64(id_int))
    except Exception:
        return ElementId(int(id_int))


def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def normalize_newlines(val):
    if not val:
        return u""
    return to_unicode(val).replace(u"\r\n", u"\n").replace(u"\r", u"\n").replace(u"\n", u"\r\n")


def normalize_search(val):
    if not val:
        return u""
    txt = to_unicode(val)
    try:
        return unicodedata.normalize("NFKC", txt).lower()
    except Exception:
        return txt.lower()


def normalize_compare(val):
    if not val:
        return u""
    txt = normalize_newlines(val).strip()
    try:
        txt = unicodedata.normalize("NFKC", txt)
    except Exception:
        pass
    return u" ".join(txt.split())


def normalize_num_compare(val):
    s = normalize_compare(val)
    if not s:
        return u""
    s_no_comma = s.replace(u",", u"")
    try:
        return u"{:.4f}".format(float(s_no_comma))
    except Exception:
        return s.lower()


def natural_sort_key(text):
    if not text:
        return ((0, u""),)
    parts = _NAT_SPLIT_RE.split(to_unicode(text).lower())
    key = []
    for p in parts:
        if not p:
            continue
        if p.isdigit():
            key.append((0, int(p)))
        else:
            key.append((1, p))
    return tuple(key)


class _DescKey(object):
    def __init__(self, val):
        self.val = val

    def __lt__(self, other):
        return self.val > other.val

    def __gt__(self, other):
        return self.val < other.val

    def __eq__(self, other):
        return self.val == other.val

    def __le__(self, other):
        return self.val >= other.val

    def __ge__(self, other):
        return self.val <= other.val

    def __ne__(self, other):
        return self.val != other.val

    def __cmp__(self, other):
        if self.val > other.val:
            return -1
        if self.val < other.val:
            return 1
        return 0


def _build_bip_int_set(names):
    result = set()
    for name in names:
        val = getattr(BuiltInParameter, name, None)
        if val is not None:
            try:
                result.add(int(val))
            except Exception:
                pass
    return result


PROTECTED_BIP_INTS = _build_bip_int_set([
    "SYMBOL_NAME_PARAM",
    "ALL_MODEL_TYPE_NAME",
    "MATERIAL_NAME",
    "REF_TABLE_ELEM_NAME",
    "ELEM_FAMILY_PARAM",
    "ELEM_TYPE_PARAM",
    "ELEM_FAMILY_AND_TYPE_PARAM",
    "SYMBOL_FAMILY_NAME_PARAM",
    "SYMBOL_FAMILY_AND_TYPE_NAMES_PARAM",
])

LEVEL_BIP_NAMES = (
    "ROOM_LEVEL_ID",
    "LEVEL_NAME",
    "SCHEDULE_LEVEL_PARAM",
    "FAMILY_LEVEL_PARAM",
    "INSTANCE_REFERENCE_LEVEL_PARAM",
    "FAMILY_BASE_LEVEL_PARAM",
    "WALL_BASE_CONSTRAINT",
)
LEVEL_BIP_INTS = _build_bip_int_set(LEVEL_BIP_NAMES)


class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for msg in list(failuresAccessor.GetFailureMessages()):
                if msg.GetSeverity() == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(msg)
        except Exception:
            pass
        return FailureProcessingResult.Continue


class SheetScheduleFilter(ISelectionFilter):
    def __init__(self, doc, sheet_id_int=None):
        self.doc = doc
        self.sheet_id_int = sheet_id_int

    def AllowElement(self, elem):
        if not isinstance(elem, ScheduleSheetInstance):
            return False
        try:
            if elem.IsTitleblockRevisionSchedule:
                return False
        except Exception:
            pass
        if self.sheet_id_int is not None:
            try:
                if eid_int(elem.OwnerViewId) != self.sheet_id_int:
                    return False
            except Exception:
                pass
        try:
            vs = self.doc.GetElement(elem.ScheduleId)
            return is_valid_schedule(vs)
        except Exception:
            return False

    def AllowReference(self, reference, position):
        return False


def is_valid_schedule(vs):
    if not isinstance(vs, ViewSchedule):
        return False
    try:
        if vs.IsTemplate or vs.IsTitleblockRevisionSchedule:
            return False
    except Exception:
        return False
    return True


def get_schedule_category_name(doc, schedule):
    try:
        cat_id = schedule.Definition.CategoryId
        if cat_id is not None and eid_int(cat_id) != -1:
            cat = doc.Settings.Categories.get_Item(cat_id)
            if cat is not None and cat.Name:
                return to_unicode(cat.Name)
    except Exception:
        pass
    try:
        if schedule.Definition.IsMaterialTakeoff:
            return u"Material Takeoff"
    except Exception:
        pass
    return u"Multi-Category"


def get_schedule_phase(doc, schedule):
    try:
        p = schedule.get_Parameter(BuiltInParameter.VIEW_PHASE)
        if p is not None and p.StorageType == StorageType.ElementId:
            pid = p.AsElementId()
            if pid is not None and eid_int(pid) != -1:
                return doc.GetElement(pid)
    except Exception:
        pass
    return None


def build_level_cache(doc):
    by_id = {}
    by_name = {}
    try:
        for lvl in FilteredElementCollector(doc).OfClass(Level):
            lid = eid_int(lvl.Id)
            elev = float(lvl.Elevation)
            lname = to_unicode(lvl.Name).strip()
            by_id[lid] = (lname, elev)
            if lname and lname not in by_name:
                by_name[lname] = elev
    except Exception:
        pass
    return by_id, by_name


def get_element_level_info(doc, elem, level_by_id, level_by_name):
    if elem is None:
        return u"", 0.0
    try:
        lvl = getattr(elem, "Level", None)
        if lvl is not None:
            lname = to_unicode(lvl.Name).strip()
            if lname:
                return lname, float(lvl.Elevation)
    except Exception:
        pass
    try:
        lvl_id = getattr(elem, "LevelId", None)
        lid = eid_int(lvl_id)
        if lid != -1:
            if lid in level_by_id:
                return level_by_id[lid]
            lvl = doc.GetElement(lvl_id)
            if lvl is not None and getattr(lvl, "Name", None):
                return to_unicode(lvl.Name).strip(), float(getattr(lvl, "Elevation", 0.0))
    except Exception:
        pass
    for bip_name in LEVEL_BIP_NAMES:
        bip = getattr(BuiltInParameter, bip_name, None)
        if bip is None:
            continue
        try:
            p = elem.get_Parameter(bip)
            if p is None or not p.HasValue:
                continue
            if p.StorageType == StorageType.ElementId:
                eid = p.AsElementId()
                lid = eid_int(eid)
                if lid != -1:
                    if lid in level_by_id:
                        return level_by_id[lid]
                    lvl = doc.GetElement(eid)
                    if lvl is not None and getattr(lvl, "Name", None):
                        return to_unicode(lvl.Name).strip(), float(getattr(lvl, "Elevation", 0.0))
            elif p.StorageType == StorageType.String:
                val = to_unicode(p.AsString()).strip()
                if val:
                    return val, level_by_name.get(val, 0.0)
            else:
                val = to_unicode(p.AsValueString()).strip()
                if val:
                    return val, level_by_name.get(val, 0.0)
        except Exception:
            pass
    return u"", 0.0


def get_param_fast(element, param_id, param_name_hint=u""):
    if element is None or param_id is None:
        return None
    pid_int = eid_int(param_id)
    if pid_int == -1:
        return None

    if pid_int < 0:
        try:
            bip = System.Enum.ToObject(BuiltInParameter, System.Int32(pid_int))
            p = element.get_Parameter(bip)
            if p is not None:
                return p
        except Exception:
            pass
    else:
        if param_name_hint:
            try:
                p = element.LookupParameter(param_name_hint)
                if p is not None and eid_int(p.Id) == pid_int:
                    return p
            except Exception:
                pass
        try:
            for p in element.Parameters:
                if eid_int(p.Id) == pid_int:
                    return p
        except Exception:
            pass
    return None


def get_room_from_element(element, attr_name, phase):
    if element is None:
        return None
    if phase is not None:
        try:
            indexer = getattr(element, attr_name, None)
            if indexer is not None:
                room = indexer[phase]
                if room is not None:
                    return room
        except Exception:
            pass
    try:
        room = getattr(element, attr_name, None)
        if room is not None and hasattr(room, "Id"):
            return room
    except Exception:
        pass
    return None


def get_element_type_cached(doc, el, type_cache):
    if el is None:
        return None
    try:
        tid = el.GetTypeId()
    except Exception:
        return None
    tid_i = eid_int(tid)
    if tid_i == -1:
        return None
    if tid_i not in type_cache:
        type_cache[tid_i] = doc.GetElement(tid)
    return type_cache[tid_i]


def get_element_materials_cached(doc, el, mat_cache):
    if el is None:
        return []
    if isinstance(el, Material):
        return [el]
    el_i = eid_int(el.Id)
    if el_i in mat_cache:
        return mat_cache[el_i]
    mats = []
    seen = set()
    for is_paint in (False, True):
        try:
            for mid in el.GetMaterialIds(is_paint):
                mid_i = eid_int(mid)
                if mid_i != -1 and mid_i not in seen:
                    m = doc.GetElement(mid)
                    if isinstance(m, Material):
                        seen.add(mid_i)
                        mats.append(m)
        except Exception:
            pass
    mat_cache[el_i] = mats
    return mats


def resolve_element_params_for_field(doc, el, field_type, param_id, param_name, phase, type_cache, mat_cache):
    """
    Tìm chính xác danh sách (Parameter, target_element, scope_name) cho 1 phần tử & 1 field.
    Tự động kiểm tra cả Instance lẫn ElementType (cực quan trọng cho Multi-Category Schedule!).
    """
    if el is None or param_id is None or eid_int(param_id) == -1:
        return []

    if field_type == ScheduleFieldType.ProjectInfo:
        pi = getattr(doc, "ProjectInformation", None)
        if pi is not None:
            p = get_param_fast(pi, param_id, param_name)
            if p is not None:
                return [(p, pi, "Project Info")]
        return []

    for attr_ft, attr_rm, label_rm in (
        ("Room", "Room", "Room"),
        ("FromRoom", "FromRoom", "From Room"),
        ("ToRoom", "ToRoom", "To Room"),
    ):
        ft_val = getattr(ScheduleFieldType, attr_ft, None)
        if ft_val is not None and field_type == ft_val:
            rm = get_room_from_element(el, attr_rm, phase)
            if rm is not None:
                p = get_param_fast(rm, param_id, param_name)
                if p is not None:
                    return [(p, rm, label_rm)]
            return []

    if field_type == ScheduleFieldType.Material:
        res = []
        for mat in get_element_materials_cached(doc, el, mat_cache):
            p = get_param_fast(mat, param_id, param_name)
            if p is not None:
                res.append((p, mat, "Material"))
        if res:
            return res

    if field_type == ScheduleFieldType.ElementType:
        t_el = get_element_type_cached(doc, el, type_cache)
        if t_el is not None:
            p = get_param_fast(t_el, param_id, param_name)
            if p is not None:
                return [(p, t_el, "Type")]
        p_inst = get_param_fast(el, param_id, param_name)
        if p_inst is not None:
            return [(p_inst, el, "Instance")]
        return []

    # Default (Instance hoặc Multi-Category: kiểm tra Instance trước, fallback Type, rồi Material!)
    p_inst = get_param_fast(el, param_id, param_name)
    if p_inst is not None:
        return [(p_inst, el, "Instance")]

    t_el = get_element_type_cached(doc, el, type_cache)
    if t_el is not None:
        p_type = get_param_fast(t_el, param_id, param_name)
        if p_type is not None:
            return [(p_type, t_el, "Type")]

    res_m = []
    for mat in get_element_materials_cached(doc, el, mat_cache):
        p_m = get_param_fast(mat, param_id, param_name)
        if p_m is not None:
            res_m.append((p_m, mat, "Material"))
    return res_m


def read_param_display_and_sort(doc, p, level_by_id):
    if p is None:
        return u"", None, (0, ((0, u""),))
    try:
        st = p.StorageType
    except Exception:
        return u"", None, (0, ((0, u""),))

    if st == StorageType.String:
        raw = p.AsString()
        txt = to_unicode(raw) if raw is not None else u""
        clean = txt.strip()
        return txt, clean, (1 if clean else 0, natural_sort_key(clean))

    if not p.HasValue:
        return u"", u"", (0, ((0, u""),))

    if st == StorageType.Integer:
        iv = int(p.AsInteger())
        disp = to_unicode(p.AsValueString()).strip() or to_unicode(iv)
        return disp, iv, (1, float(iv))

    if st == StorageType.Double:
        dv = float(p.AsDouble())
        disp = to_unicode(p.AsValueString()).strip() or to_unicode(round(dv, 4))
        return disp, round(dv, 6), (1, dv)

    if st == StorageType.ElementId:
        eid = p.AsElementId()
        eid_i = eid_int(eid)
        if eid_i == -1:
            return u"", u"", (0, ((0, u""),))
        if eid_i in level_by_id:
            lname, elev = level_by_id[eid_i]
            return lname, lname, (1, elev, natural_sort_key(lname))
        ref_el = doc.GetElement(eid)
        name = to_unicode(getattr(ref_el, "Name", None)).strip() if ref_el is not None else u""
        if not name:
            name = to_unicode(p.AsValueString()).strip()
        return name, eid_i, (1, natural_sort_key(name))

    return u"", u"", (0, ((0, u""),))


def _is_level_field(field):
    if field is None:
        return False
    if eid_int(field.ParameterId) in LEVEL_BIP_INTS:
        return True
    fname = to_unicode(field.GetName()).strip()
    if fname in (u"レベル", u"Level", u"参照レベル", u"基準レベル"):
        return True
    return False


def get_body_cell_text(schedule, body, r, c):
    try:
        txt = schedule.GetCellText(SectionType.Body, r, c)
        if txt is not None:
            return to_unicode(txt)
    except Exception:
        pass
    try:
        txt = body.GetCellText(r, c)
        if txt is not None:
            return to_unicode(txt)
    except Exception:
        pass
    return u""


def get_merged_span(section, r, c):
    """Trả về (top, bottom, left, right) cho ô (r, c)."""
    try:
        mc = section.GetMergedCell(r, c)
        if mc is not None:
            return int(mc.Top), int(mc.Bottom), int(mc.Left), int(mc.Right)
    except Exception:
        pass
    return r, r, c, c


def collect_context_schedules(uidoc, doc):
    active_view = doc.ActiveView
    preselected_map = {}

    try:
        for eid in list(uidoc.Selection.GetElementIds()):
            el = doc.GetElement(eid)
            if isinstance(el, ScheduleSheetInstance):
                try:
                    if not el.IsTitleblockRevisionSchedule:
                        vs = doc.GetElement(el.ScheduleId)
                        if is_valid_schedule(vs):
                            preselected_map[eid_int(vs.Id)] = vs
                except Exception:
                    pass
            elif is_valid_schedule(el):
                preselected_map[eid_int(el.Id)] = el
    except Exception:
        pass

    if isinstance(active_view, ViewSheet):
        ssi_list = (
            FilteredElementCollector(doc, active_view.Id)
            .OfClass(ScheduleSheetInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        schedules = []
        seen = set()
        for ssi in ssi_list:
            try:
                if ssi.IsTitleblockRevisionSchedule:
                    continue
                vs = doc.GetElement(ssi.ScheduleId)
            except Exception:
                continue
            if not is_valid_schedule(vs):
                continue
            sid = eid_int(vs.Id)
            if sid not in seen:
                seen.add(sid)
                schedules.append(vs)

        schedules.sort(key=lambda s: natural_sort_key(s.Name))
        return {
            "mode": "sheet",
            "sheet_id_int": eid_int(active_view.Id),
            "context_label": u"Sheet: {} - {}".format(
                to_unicode(active_view.SheetNumber),
                to_unicode(active_view.Name),
            ),
            "schedules": schedules,
            "preselected_ids": set(preselected_map.keys()) & seen,
        }

    if is_valid_schedule(active_view):
        sid = eid_int(active_view.Id)
        return {
            "mode": "schedule",
            "sheet_id_int": None,
            "context_label": u"Schedule hiện hành: {}".format(to_unicode(active_view.Name)),
            "schedules": [active_view],
            "preselected_ids": set([sid]),
        }

    if preselected_map:
        schedules = list(preselected_map.values())
        schedules.sort(key=lambda s: natural_sort_key(s.Name))
        return {
            "mode": "selection",
            "sheet_id_int": None,
            "context_label": u"Schedule đang chọn ({})".format(len(schedules)),
            "schedules": schedules,
            "preselected_ids": set(preselected_map.keys()),
        }

    return {
        "mode": "other",
        "sheet_id_int": None,
        "context_label": u"View hiện hành: {} (Hãy mở Sheet chứa Schedule rồi bấm 'Tải lại Sheet')".format(
            to_unicode(active_view.Name) if active_view else u""
        ),
        "schedules": [],
        "preselected_ids": set(),
    }


# ============================================================================
# DATA MODELS
# ============================================================================
class ScheduleCell(INotifyPropertyChanged):
    def __init__(
        self,
        row_index,
        col_index,
        orig_text,
        is_editable=False,
        is_varying=False,
        row_kind=u"data",
        write_spec=None,
        on_dirty_changed=None,
    ):
        self.RowIndex = row_index
        self.ColIndex = col_index
        self.IsEditable = bool(is_editable) and (row_kind == u"data")
        self.IsVarying = bool(is_varying)
        self.RowKind = row_kind
        self.WriteSpec = write_spec
        self._on_dirty_changed = on_dirty_changed

        self._orig_text = normalize_newlines(orig_text) if self.IsEditable else to_unicode(orig_text)
        self._edit_text = u"" if self.IsVarying else self._orig_text
        self._is_dirty = False
        self._handlers = []

    def add_PropertyChanged(self, handler):
        self._handlers.append(handler)

    def remove_PropertyChanged(self, handler):
        if handler in self._handlers:
            self._handlers.remove(handler)

    def _notify(self, prop_name):
        args = PropertyChangedEventArgs(prop_name)
        for h in list(self._handlers):
            h(self, args)

    @property
    def IsDirty(self):
        return self._is_dirty

    @property
    def EditText(self):
        return self._edit_text

    @EditText.setter
    def EditText(self, value):
        if not self.IsEditable:
            return
        new_val = normalize_newlines(value)
        if not self._is_dirty and self.IsVarying and new_val == u"":
            return
        self.set_value(new_val)

    @property
    def DisplayText(self):
        if not self.IsEditable:
            return self._orig_text
        if self._is_dirty:
            if self._edit_text == u"":
                return u"(xóa)"
            return self._edit_text
        if self.IsVarying:
            return u"<Nhiều giá trị>"
        return self._orig_text

    @property
    def CellState(self):
        if self.RowKind == u"group":
            return u"group"
        if self.RowKind == u"blank":
            return u"blank"
        if self.RowKind == u"footer":
            return u"footer"
        if not self.IsEditable:
            return u"readonly"
        if self._is_dirty:
            return u"deleted" if self._edit_text == u"" else u"edited"
        if self.IsVarying:
            return u"varying"
        return u"clean"

    def set_value(self, new_text):
        if not self.IsEditable:
            return False
        norm = normalize_newlines(new_text)
        new_dirty = True if self.IsVarying else (norm != self._orig_text)
        if self._edit_text == norm and self._is_dirty == new_dirty:
            return False
        old_dirty = self._is_dirty
        self._edit_text = norm
        self._is_dirty = new_dirty
        self._notify("EditText")
        self._notify("DisplayText")
        self._notify("CellState")
        self._notify("IsDirty")
        if self._on_dirty_changed is not None:
            self._on_dirty_changed(self, old_dirty, new_dirty)
        return True

    def clear_value(self):
        if not self.IsEditable:
            return False
        if not self.IsVarying and self._orig_text == u"":
            return self.revert()
        return self.set_value(u"")

    def revert(self):
        if not self.IsEditable or not self._is_dirty:
            return False
        old_dirty = self._is_dirty
        self._edit_text = u"" if self.IsVarying else self._orig_text
        self._is_dirty = False
        self._notify("EditText")
        self._notify("DisplayText")
        self._notify("CellState")
        self._notify("IsDirty")
        if self._on_dirty_changed is not None:
            self._on_dirty_changed(self, old_dirty, False)
        return True


class ScheduleRowItem(object):
    def __init__(self, row_header_label, row_kind, cells, elements=None):
        self.RowHeaderLabel = to_unicode(row_header_label)
        self.RowKind = row_kind  # "data", "group", "blank", "footer"
        self.Elements = list(elements) if elements else []
        self.Cells = NetList[object]()
        for c in cells:
            self.Cells.Add(c)
        self._rebuild_search_blob()

    def _rebuild_search_blob(self):
        parts = []
        for c in self.Cells:
            if c.DisplayText:
                parts.append(c.DisplayText)
        self._search_blob = normalize_search(u" ".join(parts))

    @property
    def HasDirty(self):
        for c in self.Cells:
            if c.IsDirty:
                return True
        return False


# ============================================================================
# EXACT REVIT SCHEDULE BUILDER (EXACT ROWS + MULTI-TIER HEADERS + GROUP ROWS)
# ============================================================================
def _detect_body_header_structure(schedule, body, visible_fields):
    """
    Phát hiện chính xác cấu trúc header nhiều tầng của SectionType.Body:
      - group_header_rows: list các dòng group header phía trên dòng column heading,
        mỗi dòng là list tuple: (start_col, col_span, text, is_vert_merged_to_bottom)
      - col_heading_row: index dòng tiêu đề cột cuối cùng (hoặc -1 nếu ShowHeaders=False)
      - first_data_row: index dòng dữ liệu đầu tiên trong SectionType.Body
    """
    num_rows = body.NumberOfRows
    num_cols = body.NumberOfColumns
    if num_rows <= 0 or num_cols <= 0:
        return [], -1, 0

    try:
        show_headers = bool(schedule.Definition.ShowHeaders)
    except Exception:
        show_headers = True

    if not show_headers:
        return [], -1, 0

    expected_headings = []
    for f in visible_fields:
        try:
            h = normalize_compare(f.ColumnHeading)
        except Exception:
            h = u""
        expected_headings.append(h)

    # Mở rộng header_end_row dựa vào ô merge dọc & ô group header merge ngang trong Revit Body
    header_end_row = 0
    r = 0
    max_header_scan = min(num_rows - 1, 5)
    while r <= header_end_row and r < max_header_scan:
        # Bỏ qua nếu toàn bộ dòng bị merge thành 1 ô duy nhất (trường hợp bất thường)
        _, _, m_l0, m_r0 = get_merged_span(body, r, 0)
        if num_cols > 1 and m_l0 == 0 and m_r0 >= num_cols - 1:
            r += 1
            continue

        row_has_group_merge = False
        for c in range(num_cols):
            m_top, m_bottom, m_left, m_right = get_merged_span(body, r, c)
            # Nếu ô ở dòng header này bị merge dọc xuống các dòng dưới -> tất cả các dòng đó đều là header!
            if m_bottom > header_end_row and m_bottom <= max_header_scan:
                header_end_row = m_bottom
            # Nếu có ô merge ngang nhiều cột (VD: サッシ符号, 寸法, 本体...) -> chắc chắn dưới nó có dòng tiêu đề cột con
            if m_right > m_left and (m_right - m_left + 1) < num_cols:
                row_has_group_merge = True

        if row_has_group_merge and (r + 1) > header_end_row and (r + 1) <= max_header_scan:
            header_end_row = r + 1

        # Kiểm tra bổ sung: nếu dòng tiếp theo chứa các ColumnHeading chưa xuất hiện ở dòng hiện tại
        next_r = r + 1
        if next_r > header_end_row and next_r <= max_header_scan:
            _, _, nl0, nr0 = get_merged_span(body, next_r, 0)
            if not (num_cols > 1 and nl0 == 0 and nr0 >= num_cols - 1):
                new_heading_matches = 0
                for c in range(min(num_cols, len(expected_headings))):
                    exp_h = expected_headings[c]
                    if not exp_h:
                        continue
                    cur_t = normalize_compare(get_body_cell_text(schedule, body, r, c))
                    nxt_t = normalize_compare(get_body_cell_text(schedule, body, next_r, c))
                    if nxt_t == exp_h and cur_t != exp_h:
                        new_heading_matches += 1
                if new_heading_matches >= 2:
                    header_end_row = next_r

        r += 1

    col_heading_row = header_end_row
    first_data_row = col_heading_row + 1

    # Thu thập các dòng Group Header nằm phía trên col_heading_row (0 .. col_heading_row - 1)
    group_header_rows = []
    for hr in range(0, col_heading_row):
        spans = []
        c = 0
        while c < num_cols:
            _, m_bottom, m_left, m_right = get_merged_span(body, hr, c)
            if m_left < c:
                c += 1
                continue
            span = max(1, min(num_cols - c, m_right - c + 1))
            is_vert_merged = (span == 1 and m_bottom >= col_heading_row)
            txt = u"" if is_vert_merged else get_body_cell_text(schedule, body, hr, c).strip()
            spans.append((c, span, txt, is_vert_merged))
            c += span
        group_header_rows.append(spans)

    return group_header_rows, col_heading_row, first_data_row


def _estimate_col_width(heading, sample_texts, is_editable):
    # Tính độ rộng hiển thị gọn gàng giống bảng Schedule Revit (ký tự CJK tính ~1.65x)
    def visual_len(s):
        if not s:
            return 0
        lines = to_unicode(s).splitlines()
        if not lines:
            return 0
        best = 0.0
        for line in lines:
            total = 0.0
            for ch in line:
                total += 1.65 if ord(ch) > 127 else 1.0
            if total > best:
                best = total
        return best

    max_v = visual_len(heading)
    for t in sample_texts[:40]:
        v = visual_len(t)
        if v > max_v:
            max_v = v

    px = int(max_v * 7.8 + 24)
    min_w = 54 if not is_editable else 64
    max_w = 220
    return max(min_w, min(max_w, px))


def build_schedule_grid_data(doc, schedule, include_hidden=False, on_cell_dirty=None):
    """
    Dựng lưới bảng Y HỆT Schedule trong Revit:
      - Multi-tier Group Headers (khi không bật cột ẩn, hoặc gắn kèm cho các cột hiện)
      - Đúng thứ tự các dòng Group Header (1F, 2F, 3F...), dòng trống, dòng dữ liệu, dòng tổng
      - Đúng giá trị hiển thị 100% từ Revit Body + liên kết chính xác từng Element/Type/Material để sửa/xóa!
    """
    sched_def = schedule.Definition
    is_itemized = bool(sched_def.IsItemized)
    phase = get_schedule_phase(doc, schedule)
    level_by_id, level_by_name = build_level_cache(doc)
    type_cache = {}
    mat_cache = {}

    try:
        elems = list(
            FilteredElementCollector(doc, schedule.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        elems = []

    if not elems:
        header_data = _build_header_only_grid(schedule, on_cell_dirty)
        if header_data is not None:
            return header_data

    combined_ft = getattr(ScheduleFieldType, "CombinedParameter", None)
    count_ft = getattr(ScheduleFieldType, "Count", None)

    try:
        field_order = list(sched_def.GetFieldOrder())
    except Exception:
        field_order = []

    all_fields = []
    visible_fields = []
    for fid in field_order:
        try:
            f = sched_def.GetField(fid)
        except Exception:
            continue
        if f is None:
            continue
        all_fields.append(f)
        if not bool(getattr(f, "IsHidden", False)):
            visible_fields.append(f)

    active_fields = all_fields if include_hidden else visible_fields

    # Đọc SectionType.Body từ Revit
    table_data = schedule.GetTableData()
    body = table_data.GetSectionData(SectionType.Body) if table_data else None
    body_num_rows = body.NumberOfRows if body is not None else 0
    body_num_cols = body.NumberOfColumns if body is not None else 0

    group_header_rows = []
    first_data_row = 0
    body_matches_visible = (body is not None and body_num_cols == len(visible_fields) and body_num_cols > 0)
    if body_matches_visible:
        group_header_rows, _, first_data_row = _detect_body_header_structure(
            schedule, body, visible_fields
        )
        # Nếu đang hiện cả cột ẩn -> remap chỉ số cột của group_header_rows sang active_fields
        if include_hidden and group_header_rows:
            vis_to_active = {}
            v_i = 0
            for a_i, f in enumerate(active_fields):
                if not bool(getattr(f, "IsHidden", False)):
                    vis_to_active[v_i] = a_i
                    v_i += 1
            remapped = []
            for hr_spans in group_header_rows:
                # Chuyển từng vị trí sang cột active (cột ẩn để trống span 1)
                slot_texts = [None] * len(active_fields)
                for st_c, sp, txt, is_vm in hr_spans:
                    a_start = vis_to_active.get(st_c)
                    a_end = vis_to_active.get(st_c + sp - 1)
                    if a_start is not None and a_end is not None:
                        slot_texts[a_start] = (a_end - a_start + 1, txt, is_vm)
                        for k in range(a_start + 1, a_end + 1):
                            slot_texts[k] = "SKIP"
                out_spans = []
                idx_s = 0
                while idx_s < len(active_fields):
                    item = slot_texts[idx_s]
                    if item == "SKIP":
                        idx_s += 1
                    elif item is None:
                        out_spans.append((idx_s, 1, u"", True))
                        idx_s += 1
                    else:
                        out_spans.append((idx_s, item[0], item[1], item[2]))
                        idx_s += item[0]
                remapped.append(out_spans)
            group_header_rows = remapped

    # Ánh xạ active_col_idx -> body_col_idx (None nếu là cột ẩn)
    active_to_body_col = []
    v_counter = 0
    for f in active_fields:
        if not bool(getattr(f, "IsHidden", False)) and body_matches_visible:
            active_to_body_col.append(v_counter)
            v_counter += 1
        else:
            active_to_body_col.append(None)

    # Phân tích metadata từng cột (editable hay readonly) trên mẫu phần tử
    sample_elems = elems[:min(len(elems), 40)]
    columns = []
    for c_idx, field in enumerate(active_fields):
        ftype = field.FieldType
        try:
            heading = to_unicode(field.ColumnHeading).strip()
        except Exception:
            heading = u""
        try:
            param_name = to_unicode(field.GetName()).strip()
        except Exception:
            param_name = u""
        if not heading:
            heading = param_name or u""
        is_hidden = bool(getattr(field, "IsHidden", False))
        pid = field.ParameterId
        pid_i = eid_int(pid)

        is_editable = False
        scope_tags = set()
        combined_items = []
        editable_combined_ids = []
        editable_only_clear = False

        if count_ft is not None and ftype == count_ft:
            scope_tags.add("Count")
        elif combined_ft is not None and ftype == combined_ft:
            try:
                combined_items = list(field.GetCombinedParameters())
            except Exception:
                combined_items = []
            for ci in combined_items:
                cp_id = getattr(ci, "ParamId", None)
                cp_i = eid_int(cp_id)
                if cp_i == -1 or cp_i in PROTECTED_BIP_INTS:
                    continue
                for sel in sample_elems:
                    found = resolve_element_params_for_field(
                        doc, sel, ScheduleFieldType.Instance, cp_id, u"", phase, type_cache, mat_cache
                    )
                    if any(not p.IsReadOnly and p.StorageType == StorageType.String for p, _, _ in found):
                        editable_combined_ids.append(cp_id)
                        for _, _, sc_n in found:
                            scope_tags.add(sc_n)
                        break
            if len(editable_combined_ids) == 1:
                is_editable = True
            elif len(editable_combined_ids) > 1:
                is_editable = True
                editable_only_clear = True
        elif pid_i != -1:
            for sel in sample_elems:
                found = resolve_element_params_for_field(
                    doc, sel, ftype, pid, param_name, phase, type_cache, mat_cache
                )
                for p, _, sc_n in found:
                    scope_tags.add(sc_n)
                    if (
                        pid_i not in PROTECTED_BIP_INTS
                        and not p.IsReadOnly
                        and p.StorageType == StorageType.String
                    ):
                        is_editable = True
                if is_editable:
                    break

        scope_label = u", ".join(sorted(scope_tags)) if scope_tags else u"Chỉ đọc"
        full_tag = u"Text ({})".format(scope_label) if is_editable else u"Chỉ đọc ({})".format(scope_label)

        tip_lines = [u"Cột: {}".format(heading or param_name)]
        if param_name and param_name != heading:
            tip_lines.append(u"Parameter: {}".format(param_name))
        tip_lines.append(u"Loại: {}".format(full_tag))
        if is_hidden:
            tip_lines.append(u"(Cột ẩn trong Schedule)")
        if is_editable:
            tip_lines.append(u"Click tiêu đề để chọn cả cột • Double-click ô để sửa • Delete để xóa")

        columns.append({
            "index": c_idx,
            "body_col": active_to_body_col[c_idx],
            "field": field,
            "field_type": ftype,
            "param_id": pid,
            "param_id_int": pid_i,
            "heading": heading,
            "param_name": param_name,
            "is_hidden": is_hidden,
            "is_editable": is_editable,
            "scope_tag": full_tag,
            "combined_items": combined_items,
            "editable_combined_ids": editable_combined_ids,
            "editable_only_clear": editable_only_clear,
            "tooltip": u"\n".join(tip_lines),
            "width_hint": 90,
        })

    if not elems:
        return {
            "mode": "body",
            "group_header_rows": group_header_rows,
            "columns": columns,
            "rows": [],
            "element_count": 0,
            "is_itemized": is_itemized,
        }

    # --- Bước 1: Gom nhóm & sắp xếp các Element theo ĐÚNG SortGroupFields của Schedule ---
    sg_field_objs = []
    try:
        for sgf in list(sched_def.GetSortGroupFields()):
            try:
                f = sched_def.GetField(sgf.FieldId)
                is_desc = (sgf.SortOrder == ScheduleSortOrder.Descending)
                sg_field_objs.append((f, is_desc))
            except Exception:
                pass
    except Exception:
        pass

    def _eval_field_for_elem(el, f):
        if _is_level_field(f):
            lname, elev = get_element_level_info(doc, el, level_by_id, level_by_name)
            if lname:
                return lname, lname, (1, elev, natural_sort_key(lname))
        pid = f.ParameterId
        fname = to_unicode(f.GetName()).strip()
        found = resolve_element_params_for_field(
            doc, el, f.FieldType, pid, fname, phase, type_cache, mat_cache
        )
        if found:
            return read_param_display_and_sort(doc, found[0][0], level_by_id)
        return u"", u"", (0, ((0, u""),))

    raw_groups = []
    if is_itemized:
        for idx, el in enumerate(elems):
            raw_groups.append(([el], idx))
    else:
        grouped_map = {}
        grouped_order = []
        for idx, el in enumerate(elems):
            if sg_field_objs:
                g_key_parts = []
                for f, _ in sg_field_objs:
                    _, g_val, _ = _eval_field_for_elem(el, f)
                    g_key_parts.append(g_val)
                g_key = tuple(g_key_parts)
            else:
                g_key = ("__ALL__",)
            if g_key not in grouped_map:
                grouped_map[g_key] = ([], idx)
                grouped_order.append(g_key)
            grouped_map[g_key][0].append(el)
        for g_key in grouped_order:
            raw_groups.append(grouped_map[g_key])

    # Pre-compute expected visible texts & sort key for each group
    groups = []
    vis_col_metas = [c for c in columns if c["body_col"] is not None]

    for el_list, orig_idx in raw_groups:
        first_el = el_list[0]
        sort_parts = []
        for f, is_desc in sg_field_objs:
            _, _, s_val = _eval_field_for_elem(first_el, f)
            sort_parts.append(_DescKey(s_val) if is_desc else s_val)
        sort_parts.append(eid_int(first_el.Id))
        sort_parts.append(orig_idx)

        # Tính text mong đợi trên từng cột visible để match chính xác với SectionType.Body
        expected_vis = {}
        for c_meta in vis_col_metas:
            b_col = c_meta["body_col"]
            ftype = c_meta["field_type"]
            if count_ft is not None and ftype == count_ft:
                expected_vis[b_col] = to_unicode(len(el_list))
                continue
            if combined_ft is not None and ftype == combined_ft:
                continue
            pid = c_meta["param_id"]
            fname = c_meta["param_name"]
            vals = []
            for el in el_list:
                if _is_level_field(c_meta["field"]):
                    ln, _ = get_element_level_info(doc, el, level_by_id, level_by_name)
                    if ln:
                        vals.append(normalize_compare(ln))
                        continue
                found = resolve_element_params_for_field(
                    doc, el, ftype, pid, fname, phase, type_cache, mat_cache
                )
                if found:
                    d_txt, _, _ = read_param_display_and_sort(doc, found[0][0], level_by_id)
                    vals.append(normalize_compare(d_txt))
                else:
                    vals.append(u"")
            if vals:
                v0 = vals[0]
                expected_vis[b_col] = v0 if all(v == v0 for v in vals[1:]) else u""

        groups.append({
            "elements": el_list,
            "sort_key": tuple(sort_parts),
            "expected_vis": expected_vis,
        })

    groups.sort(key=lambda g: g["sort_key"])

    # --- Helper tạo ScheduleRowItem từ 1 group & 1 dòng Body (nếu có) ---
    col_sample_texts = [[] for _ in range(len(columns))]

    def _make_data_row(row_idx_in_grid, data_seq_num, el_list, body_row_texts=None):
        row_cells = []
        for c_meta in columns:
            c_idx = c_meta["index"]
            b_col = c_meta["body_col"]
            body_txt = body_row_texts[b_col] if (body_row_texts is not None and b_col is not None) else None
            ftype = c_meta["field_type"]

            # Count field
            if count_ft is not None and ftype == count_ft:
                disp = body_txt if body_txt is not None else to_unicode(len(el_list))
                col_sample_texts[c_idx].append(disp)
                row_cells.append(ScheduleCell(row_idx_in_grid, c_idx, disp, is_editable=False))
                continue

            # CombinedParameter field
            if combined_ft is not None and ftype == combined_ft:
                disp = body_txt if body_txt is not None else u""
                col_sample_texts[c_idx].append(disp)
                ed_ids = c_meta["editable_combined_ids"]
                write_spec = None
                if c_meta["is_editable"] and ed_ids:
                    write_spec = {
                        "kind": "combined",
                        "elements": el_list,
                        "param_ids": ed_ids,
                        "only_clear": c_meta["editable_only_clear"],
                        "phase": phase,
                    }
                row_cells.append(
                    ScheduleCell(
                        row_idx_in_grid,
                        c_idx,
                        disp,
                        is_editable=bool(write_spec is not None),
                        is_varying=False,
                        row_kind=u"data",
                        write_spec=write_spec,
                        on_dirty_changed=on_cell_dirty,
                    )
                )
                continue

            # Standard Parameter field
            pid = c_meta["param_id"]
            fname = c_meta["param_name"]
            if not c_meta["is_editable"]:
                # Cột chỉ đọc: ưu tiên 100% text hiển thị thật từ Revit Body (W=1,000, H=2,000...)
                if body_txt is not None:
                    disp = body_txt
                else:
                    vals = []
                    for el in el_list:
                        found = resolve_element_params_for_field(
                            doc, el, ftype, pid, fname, phase, type_cache, mat_cache
                        )
                        if found:
                            d_txt, _, _ = read_param_display_and_sort(doc, found[0][0], level_by_id)
                            vals.append(d_txt.strip())
                    uniq = set(vals)
                    disp = vals[0] if (len(uniq) == 1 and vals) else u""
                col_sample_texts[c_idx].append(disp)
                row_cells.append(ScheduleCell(row_idx_in_grid, c_idx, disp, is_editable=False))
                continue

            # Cột Text Editable: thu thập chính xác từng (target_el, pid, fname) trên từng phần tử
            param_targets = []
            seen_pt = set()
            vals = []
            for el in el_list:
                found = resolve_element_params_for_field(
                    doc, el, ftype, pid, fname, phase, type_cache, mat_cache
                )
                for p, t_el, _ in found:
                    if not p.IsReadOnly and p.StorageType == StorageType.String:
                        t_key = (eid_int(t_el.Id), c_meta["param_id_int"])
                        if t_key not in seen_pt:
                            seen_pt.add(t_key)
                            param_targets.append((t_el, pid, fname))
                        vals.append(normalize_newlines(p.AsString()))

            if not param_targets:
                disp = body_txt if body_txt is not None else u""
                col_sample_texts[c_idx].append(disp)
                row_cells.append(ScheduleCell(row_idx_in_grid, c_idx, disp, is_editable=False))
                continue

            v0 = vals[0]
            is_var = any(v != v0 for v in vals[1:])
            disp = u"" if is_var else v0
            col_sample_texts[c_idx].append(u"<Nhiều giá trị>" if is_var else disp)

            write_spec = {
                "kind": "param_targets",
                "targets": param_targets,
            }
            row_cells.append(
                ScheduleCell(
                    row_idx_in_grid,
                    c_idx,
                    disp,
                    is_editable=True,
                    is_varying=is_var,
                    row_kind=u"data",
                    write_spec=write_spec,
                    on_dirty_changed=on_cell_dirty,
                )
            )

        return ScheduleRowItem(to_unicode(data_seq_num), u"data", row_cells, elements=el_list)

    def _make_special_row(row_idx_in_grid, row_kind, body_row_texts):
        row_cells = []
        for c_meta in columns:
            c_idx = c_meta["index"]
            b_col = c_meta["body_col"]
            txt = body_row_texts[b_col] if (b_col is not None and b_col < len(body_row_texts)) else u""
            row_cells.append(
                ScheduleCell(row_idx_in_grid, c_idx, txt, is_editable=False, row_kind=row_kind)
            )
        return ScheduleRowItem(u"", row_kind, row_cells)

    # --- Bước 2: Duyệt SectionType.Body thực tế của Revit để dựng đúng mọi dòng (Group, Blank, Data, Footer) ---
    rows = []
    data_seq = 0

    if body_matches_visible and body_num_rows > first_data_row:
        remaining_groups = list(groups)

        def _score_group(g, row_texts):
            score = 0
            mismatches = 0
            compared = 0
            exp_map = g["expected_vis"]
            for b_col, exp_val in exp_map.items():
                if b_col >= len(row_texts):
                    continue
                act_val = normalize_compare(row_texts[b_col])
                if not exp_val and not act_val:
                    continue
                compared += 1
                if act_val == exp_val:
                    score += 4
                elif normalize_num_compare(act_val) == normalize_num_compare(exp_val):
                    score += 3
                elif exp_val and act_val and (exp_val in act_val or act_val in exp_val):
                    score += 1
                else:
                    mismatches += 1
            return score, mismatches, compared

        for r in range(first_data_row, body_num_rows):
            row_texts = [get_body_cell_text(schedule, body, r, c) for c in range(body_num_cols)]

            # 1) Dòng trống (Blank line)
            if all(not t.strip() for t in row_texts):
                rows.append(_make_special_row(len(rows), u"blank", row_texts))
                continue

            # 2) Kiểm tra ô (r, 0) có bị merge ngang (Group Header / Footer trong Revit luôn merge ngang!)
            _, _, m_left, m_right = get_merged_span(body, r, 0)
            is_merged_horiz = (body_num_cols > 1 and m_right > m_left)

            # Kiểm tra dòng Grand Total / Footer ở cuối bảng khi đã ghép hết group
            if is_merged_horiz:
                # Nếu toàn bộ text đều nằm ở ô đầu -> Group Header (1F, 2F, 3F...) hoặc Footer
                r_kind = u"group"
                first_t = row_texts[0].strip()
                if any(kw in first_t.lower() for kw in (u"grand total", u"total", u"合計", u"小計")):
                    r_kind = u"footer"
                rows.append(_make_special_row(len(rows), r_kind, row_texts))
                continue

            # 3) Khớp với group tốt nhất trong remaining_groups
            if not remaining_groups:
                rows.append(_make_special_row(len(rows), u"footer", row_texts))
                continue

            best_g_idx = -1
            best_key = (-1, -999999)
            for gi, g in enumerate(remaining_groups):
                sc, mis, comp = _score_group(g, row_texts)
                # Ưu tiên khớp tuyệt đối ít sai lệch, tie-break theo thứ tự xuất hiện (-gi)
                rank = (sc - mis * 5, -mis, -gi)
                if best_g_idx == -1 or rank > best_key:
                    best_key = rank
                    best_g_idx = gi

            # Kiểm tra phòng trường hợp dòng Group Header KHÔNG merge (chỉ có 1 ô ở cột 0 và không khớp group nào)
            non_empty_cols = [c for c, t in enumerate(row_texts) if t.strip()]
            best_sc, best_mis, best_comp = _score_group(remaining_groups[best_g_idx], row_texts)
            if (
                len(non_empty_cols) == 1
                and non_empty_cols[0] == 0
                and best_comp > 0
                and best_sc == 0
                and best_mis > 0
            ):
                rows.append(_make_special_row(len(rows), u"group", row_texts))
                continue

            matched_group = remaining_groups.pop(best_g_idx)
            data_seq += 1
            rows.append(_make_data_row(len(rows), data_seq, matched_group["elements"], row_texts))

        # Nếu vẫn còn dư group nào (hiếm gặp) thì nối thêm cuối
        for g in remaining_groups:
            data_seq += 1
            rows.append(_make_data_row(len(rows), data_seq, g["elements"], None))
    else:
        for g in groups:
            data_seq += 1
            rows.append(_make_data_row(len(rows), data_seq, g["elements"], None))

    # Tính độ rộng cột gọn gàng theo đúng nội dung thực tế
    for c_meta in columns:
        c_idx = c_meta["index"]
        c_meta["width_hint"] = _estimate_col_width(
            c_meta["heading"], col_sample_texts[c_idx], c_meta["is_editable"]
        )

    return {
        "mode": "body",
        "group_header_rows": group_header_rows,
        "columns": columns,
        "rows": rows,
        "data_row_count": data_seq,
        "element_count": len(elems),
        "is_itemized": is_itemized,
    }


def _build_header_only_grid(schedule, on_cell_dirty):
    """Hỗ trợ bảng Dummy / Note Schedule chứa text nhập trong SectionType.Header."""
    try:
        table_data = schedule.GetTableData()
        header = table_data.GetSectionData(SectionType.Header) if table_data else None
    except Exception:
        return None
    if header is None or header.NumberOfRows <= 1 or header.NumberOfColumns <= 0:
        return None

    n_rows = header.NumberOfRows
    n_cols = header.NumberOfColumns
    has_any_text = False
    for r in range(1, n_rows):
        for c in range(n_cols):
            try:
                if header.GetCellType(r, c) == CellType.Text:
                    has_any_text = True
                    break
            except Exception:
                pass
        if has_any_text:
            break
    if not has_any_text:
        return None

    columns = []
    for c in range(n_cols):
        columns.append({
            "index": c,
            "body_col": c,
            "heading": u"Cột {}".format(c + 1),
            "param_name": u"Header",
            "is_hidden": False,
            "is_editable": True,
            "scope_tag": u"Header Text",
            "width_hint": 180,
            "tooltip": u"Cột Header {} — Click tiêu đề để chọn cả cột • Double-click để sửa".format(c + 1),
        })

    rows = []
    for r in range(1, n_rows):
        row_cells = []
        for c in range(n_cols):
            try:
                is_ed = (header.GetCellType(r, c) == CellType.Text)
            except Exception:
                is_ed = False
            try:
                txt = to_unicode(header.GetCellText(r, c))
            except Exception:
                txt = u""
            write_spec = {"kind": "header_cell", "schedule": schedule, "row": r, "col": c} if is_ed else None
            row_cells.append(
                ScheduleCell(
                    r - 1,
                    c,
                    txt,
                    is_editable=is_ed,
                    is_varying=False,
                    row_kind=u"data",
                    write_spec=write_spec,
                    on_dirty_changed=on_cell_dirty,
                )
            )
        rows.append(ScheduleRowItem(to_unicode(r), u"data", row_cells))

    return {
        "mode": "header",
        "group_header_rows": [],
        "columns": columns,
        "rows": rows,
        "data_row_count": len(rows),
        "element_count": 0,
        "is_itemized": True,
    }


# ============================================================================
# EXTERNAL EVENT HANDLER (MODELESS REVIT OPERATIONS)
# ============================================================================
class ScheduleEditorEventHandler(IExternalEventHandler):
    def __init__(self):
        self.window = None
        self._action = None
        self._payload = None

    def request(self, action, payload=None):
        self._action = action
        self._payload = payload

    def GetName(self):
        return "ThicUonCoCa_EditSchedule_Handler"

    def Execute(self, uiapp):
        action = self._action
        payload = self._payload
        self._action = None
        self._payload = None

        win = self.window
        if win is None or not win.is_alive:
            return

        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or uidoc.Document is None:
            win.set_busy(False, u"Không có tài liệu Revit đang mở.")
            return
        doc = uidoc.Document

        try:
            if action == "reload_sheet":
                ctx = collect_context_schedules(uidoc, doc)
                prefer_id = payload.get("prefer_schedule_id") if payload else None
                win.apply_context_and_load(doc, ctx, prefer_schedule_id=prefer_id)

            elif action == "pick_on_sheet":
                active_view = doc.ActiveView
                if not isinstance(active_view, ViewSheet):
                    win.set_busy(False, u"Hãy chuyển sang một Sheet trong Revit trước khi bấm 'Chọn trên Sheet'.")
                    return
                sheet_id_int = eid_int(active_view.Id)
                try:
                    ref = uidoc.Selection.PickObject(
                        ObjectType.Element,
                        SheetScheduleFilter(doc, sheet_id_int),
                        u"Click chọn 1 Schedule trên Sheet (ESC để hủy)",
                    )
                    el = doc.GetElement(ref.ElementId)
                    vs = doc.GetElement(el.ScheduleId) if isinstance(el, ScheduleSheetInstance) else None
                    if is_valid_schedule(vs):
                        ctx = collect_context_schedules(uidoc, doc)
                        win.apply_context_and_load(doc, ctx, prefer_schedule_id=eid_int(vs.Id))
                    else:
                        win.set_busy(False, u"Đối tượng đã chọn không phải Schedule hợp lệ.")
                except OperationCanceledException:
                    win.set_busy(False, u"Đã hủy chọn trên Sheet.")

            elif action == "load_schedule":
                sched_id_int = payload.get("schedule_id_int") if payload else None
                include_hidden = bool(payload.get("include_hidden", False)) if payload else False
                win.load_schedule_by_id(doc, sched_id_int, include_hidden)

            elif action == "apply_changes":
                dirty_cells = payload.get("dirty_cells", []) if payload else []
                sched_id_int = payload.get("schedule_id_int") if payload else None
                include_hidden = bool(payload.get("include_hidden", False)) if payload else False
                self._apply_changes_to_revit(doc, win, dirty_cells, sched_id_int, include_hidden)

        except Exception as ex:
            win.set_busy(False, u"Lỗi: {}".format(to_unicode(ex)))

    def _apply_changes_to_revit(self, doc, win, dirty_cells, sched_id_int, include_hidden):
        if not dirty_cells:
            win.set_busy(False, u"Không có thay đổi nào để lưu.")
            return

        updated_cnt = 0
        deleted_cnt = 0
        failed_cnt = 0
        skipped_comb_nonempty = 0
        type_cache = {}
        mat_cache = {}

        t = Transaction(doc, "Edit Schedule")
        try:
            t.Start()
            fail_opts = t.GetFailureHandlingOptions()
            fail_opts.SetFailuresPreprocessor(WarningSwallower())
            t.SetFailureHandlingOptions(fail_opts)

            for cell in dirty_cells:
                spec = cell.WriteSpec
                if not spec:
                    continue
                new_val = cell.EditText
                is_clear = (new_val == u"")
                kind = spec.get("kind")

                if kind == "param_targets":
                    for target_el, pid, fname in spec["targets"]:
                        if target_el is None or not target_el.IsValidObject:
                            continue
                        p = get_param_fast(target_el, pid, fname)
                        if p is None or p.IsReadOnly or p.StorageType != StorageType.String:
                            failed_cnt += 1
                            continue
                        cur_val = normalize_newlines(p.AsString())
                        if cur_val == new_val:
                            continue
                        try:
                            p.Set(new_val)
                            if is_clear:
                                deleted_cnt += 1
                            else:
                                updated_cnt += 1
                        except Exception:
                            failed_cnt += 1

                elif kind == "combined":
                    if spec.get("only_clear") and not is_clear:
                        skipped_comb_nonempty += 1
                        continue
                    phase = spec.get("phase")
                    for el in spec["elements"]:
                        if el is None or not el.IsValidObject:
                            continue
                        for cp_id in spec["param_ids"]:
                            found = resolve_element_params_for_field(
                                doc, el, ScheduleFieldType.Instance, cp_id, u"", phase, type_cache, mat_cache
                            )
                            for p, _, _ in found:
                                if p.IsReadOnly or p.StorageType != StorageType.String:
                                    continue
                                cur_val = normalize_newlines(p.AsString())
                                if cur_val == new_val:
                                    continue
                                try:
                                    p.Set(new_val)
                                    if is_clear:
                                        deleted_cnt += 1
                                    else:
                                        updated_cnt += 1
                                except Exception:
                                    failed_cnt += 1

                elif kind == "header_cell":
                    sc = spec["schedule"]
                    r = spec["row"]
                    c = spec["col"]
                    try:
                        header = sc.GetTableData().GetSectionData(SectionType.Header)
                        cur_txt = normalize_newlines(header.GetCellText(r, c))
                        if cur_txt != new_val:
                            header.SetCellText(r, c, new_val)
                            if is_clear:
                                deleted_cnt += 1
                            else:
                                updated_cnt += 1
                    except Exception:
                        failed_cnt += 1

            if updated_cnt > 0 or deleted_cnt > 0:
                doc.Regenerate()
            t.Commit()
        except Exception as ex:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            win.set_busy(False, u"Lỗi khi lưu vào Revit: {}".format(to_unicode(ex)))
            return
        finally:
            t.Dispose()

        msg_parts = []
        if deleted_cnt > 0:
            msg_parts.append(u"đã xóa {} giá trị".format(deleted_cnt))
        if updated_cnt > 0:
            msg_parts.append(u"đã cập nhật {} giá trị".format(updated_cnt))
        if not msg_parts:
            msg_parts.append(u"không có giá trị nào thay đổi trong Revit")
        if failed_cnt > 0:
            msg_parts.append(u"bỏ qua {} ô bị khóa/Group".format(failed_cnt))
        if skipped_comb_nonempty > 0:
            msg_parts.append(u"bỏ qua {} ô Combined chỉ hỗ trợ xóa".format(skipped_comb_nonempty))
        status_msg = u"Lưu thành công: " + u", ".join(msg_parts) + u" (Ctrl+Z trong Revit để hoàn tác)."

        win.load_schedule_by_id(doc, sched_id_int, include_hidden, after_status=status_msg)


# ============================================================================
# WPF UI (MODELESS SCHEDULE-LIKE GRID WITH GROUPED HEADERS)
# ============================================================================
XAML_UI = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Edit Schedule"
        Height="700" Width="1240"
        MinHeight="480" MinWidth="880"
        WindowStartupLocation="CenterScreen"
        Background="#F8FAFC">
    <Window.Resources>
        <Style TargetType="Button" x:Key="SubtleBtn">
            <Setter Property="Background" Value="#FFFFFF"/>
            <Setter Property="Foreground" Value="#1E293B"/>
            <Setter Property="BorderBrush" Value="#CBD5E1"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="10,4"/>
            <Setter Property="Height" Value="28"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontSize" Value="11.5"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Style.Triggers>
                <Trigger Property="IsEnabled" Value="False">
                    <Setter Property="Opacity" Value="0.45"/>
                    <Setter Property="Cursor" Value="Arrow"/>
                </Trigger>
            </Style.Triggers>
        </Style>

        <Style TargetType="Button" x:Key="TealBtn">
            <Setter Property="Background" Value="#1B6E5E"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="#145649"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="11,4"/>
            <Setter Property="Height" Value="28"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontSize" Value="11.5"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Style.Triggers>
                <Trigger Property="IsEnabled" Value="False">
                    <Setter Property="Opacity" Value="0.45"/>
                    <Setter Property="Cursor" Value="Arrow"/>
                </Trigger>
            </Style.Triggers>
        </Style>

        <Style TargetType="Button" x:Key="PinkBtn">
            <Setter Property="Background" Value="#E11D74"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="#B80D57"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="12,4"/>
            <Setter Property="Height" Value="28"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontSize" Value="11.5"/>
            <Setter Property="FontWeight" Value="Bold"/>
            <Style.Triggers>
                <Trigger Property="IsEnabled" Value="False">
                    <Setter Property="Background" Value="#F3B8D2"/>
                    <Setter Property="BorderBrush" Value="#E8A2C0"/>
                    <Setter Property="Cursor" Value="Arrow"/>
                </Trigger>
            </Style.Triggers>
        </Style>

        <Style TargetType="Button" x:Key="SaveBtn">
            <Setter Property="Background" Value="#E11D74"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="#B80D57"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="18,6"/>
            <Setter Property="Height" Value="34"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontSize" Value="12.5"/>
            <Setter Property="FontWeight" Value="Bold"/>
            <Style.Triggers>
                <Trigger Property="IsEnabled" Value="False">
                    <Setter Property="Background" Value="#F3B8D2"/>
                    <Setter Property="BorderBrush" Value="#E8A2C0"/>
                    <Setter Property="Cursor" Value="Arrow"/>
                </Trigger>
            </Style.Triggers>
        </Style>
    </Window.Resources>

    <Grid Margin="12">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <!-- Row 0: Sheet & Schedule selector -->
        <Border Grid.Row="0" Background="#FFFFFF" CornerRadius="6" Padding="10,8"
                Margin="0,0,0,8" BorderBrush="#E2E8F0" BorderThickness="1">
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                </Grid.RowDefinitions>
                <DockPanel Grid.Row="0" Margin="0,0,0,6" LastChildFill="True">
                    <TextBlock DockPanel.Dock="Right" VerticalAlignment="Center" FontSize="11"
                               Foreground="#64748B" Text="Chế độ Modeless: Vẫn thao tác Revit bình thường • Bấm X để đóng"/>
                    <TextBlock x:Name="txtContext" FontSize="12.5" FontWeight="Bold" Foreground="#0F172A"
                               VerticalAlignment="Center"/>
                </DockPanel>
                <DockPanel Grid.Row="1" LastChildFill="True">
                    <StackPanel DockPanel.Dock="Right" Orientation="Horizontal" Margin="8,0,0,0">
                        <Button x:Name="btnPickOnSheet" Content="Chọn trên Sheet"
                                Style="{StaticResource TealBtn}" Margin="0,0,6,0"
                                ToolTip="Click chọn trực tiếp 1 Schedule trên Sheet hiện hành trong Revit"/>
                        <Button x:Name="btnReloadSheet" Content="Tải lại Sheet"
                                Style="{StaticResource SubtleBtn}"
                                ToolTip="Cập nhật danh sách Schedule từ Sheet / View đang mở trong Revit"/>
                    </StackPanel>
                    <DockPanel LastChildFill="True">
                        <TextBlock DockPanel.Dock="Left" Text="Schedule:" VerticalAlignment="Center"
                                   FontSize="12" FontWeight="SemiBold" Foreground="#1B6E5E" Margin="0,0,8,0"/>
                        <ComboBox x:Name="cmbSchedules" Height="28" VerticalContentAlignment="Center"
                                  FontSize="12" FontWeight="SemiBold"/>
                    </DockPanel>
                </DockPanel>
            </Grid>
        </Border>

        <!-- Row 1: Batch Edit / Delete & Filter bar -->
        <Border Grid.Row="1" Background="#FFFFFF" CornerRadius="6" Padding="10,8"
                Margin="0,0,0,8" BorderBrush="#E2E8F0" BorderThickness="1">
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                </Grid.RowDefinitions>

                <DockPanel Grid.Row="0" Margin="0,0,0,6" LastChildFill="True">
                    <StackPanel DockPanel.Dock="Right" Orientation="Horizontal" VerticalAlignment="Top" Margin="8,0,0,0">
                        <Button x:Name="btnApplyBatch" Content="Áp dụng cho ô chọn"
                                Style="{StaticResource TealBtn}" Margin="0,0,6,0"
                                ToolTip="Gán giá trị ở ô bên trái vào toàn bộ các ô Text đang chọn (để trống = xóa)"/>
                        <Button x:Name="btnClearSelected" Content="Xóa ô chọn (Del)"
                                Style="{StaticResource PinkBtn}" Margin="0,0,6,0"
                                ToolTip="Xóa nội dung của tất cả các ô Text đang chọn"/>
                        <Button x:Name="btnRevertSelected" Content="Hoàn tác ô chọn"
                                Style="{StaticResource SubtleBtn}"
                                ToolTip="Khôi phục các ô đang chọn về giá trị ban đầu trong Revit"/>
                    </StackPanel>
                    <DockPanel LastChildFill="True">
                        <TextBlock DockPanel.Dock="Left" Text="Sửa đồng loạt:" VerticalAlignment="Top" Margin="0,6,8,0"
                                   FontSize="12" FontWeight="SemiBold" Foreground="#334155"/>
                        <Grid>
                            <TextBox x:Name="txtBatchValue" MinHeight="28" MaxHeight="96"
                                     VerticalContentAlignment="Top" Padding="8,5" FontSize="12"
                                     TextWrapping="Wrap" AcceptsReturn="False"
                                     VerticalScrollBarVisibility="Auto"
                                     BorderBrush="#CBD5E1" BorderThickness="1"/>
                            <TextBlock x:Name="lblBatchPlaceholder"
                                       Text="Nhập nội dung mới để điền đồng loạt các ô đang chọn (Shift+Enter xuống dòng • Enter áp dụng • trống = xóa)..."
                                       Foreground="#94A3B8" FontSize="11.5" Margin="10,6,0,0"
                                       VerticalAlignment="Top" IsHitTestVisible="False"/>
                        </Grid>
                    </DockPanel>
                </DockPanel>

                <DockPanel Grid.Row="1" LastChildFill="True">
                    <StackPanel DockPanel.Dock="Right" Orientation="Horizontal" VerticalAlignment="Center">
                        <CheckBox x:Name="chkOnlyDirty" Content="Chỉ dòng đã sửa" VerticalAlignment="Center"
                                  FontSize="11.5" Foreground="#334155" Margin="10,0,12,0"/>
                        <CheckBox x:Name="chkShowHidden" Content="Hiện cột ẩn" VerticalAlignment="Center"
                                  FontSize="11.5" Foreground="#334155" Margin="0,0,10,0"/>
                        <TextBlock x:Name="txtGridStats" VerticalAlignment="Center" FontSize="11.5"
                                   FontWeight="SemiBold" Foreground="#1B6E5E"/>
                    </StackPanel>
                    <DockPanel LastChildFill="True">
                        <Grid Width="230" DockPanel.Dock="Left" Margin="0,0,12,0">
                            <TextBox x:Name="txtRowSearch" Height="26" VerticalContentAlignment="Center"
                                     Padding="8,2" FontSize="11.5" BorderBrush="#CBD5E1" BorderThickness="1"/>
                            <TextBlock x:Name="lblRowPlaceholder" Text="Lọc nhanh dòng..."
                                       Foreground="#94A3B8" FontSize="11" Margin="10,0,0,0"
                                       VerticalAlignment="Center" IsHitTestVisible="False"/>
                        </Grid>
                        <TextBlock VerticalAlignment="Center" FontSize="11" Foreground="#64748B"
                                   TextTrimming="CharacterEllipsis"
                                   Text="Double-click ô để sửa (Shift+Enter xuống dòng) • Kéo / Ctrl / Shift chọn nhiều ô • Click tiêu đề cột/nhóm chọn cả cột"/>
                    </DockPanel>
                </DockPanel>
            </Grid>
        </Border>

        <!-- Row 2: Schedule-like Grid (Synced Group Header + DataGrid) -->
        <Border Grid.Row="2" Background="#FFFFFF" CornerRadius="6" BorderBrush="#94A3B8" BorderThickness="1">
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                </Grid.RowDefinitions>

                        <!-- Synced Multi-tier Group Header Bar -->
                <Border x:Name="pnlGroupHeader" Grid.Row="0" Background="#F1F5F9"
                        BorderBrush="#94A3B8" BorderThickness="0" Visibility="Collapsed">
                    <ScrollViewer x:Name="svGroupHeader"
                                  HorizontalScrollBarVisibility="Hidden"
                                  VerticalScrollBarVisibility="Disabled">
                        <Grid x:Name="grdGroupHeader"/>
                    </ScrollViewer>
                </Border>

                <!-- Schedule Body DataGrid -->
                <DataGrid x:Name="dgSchedule" Grid.Row="1"
                          AutoGenerateColumns="False"
                          CanUserAddRows="False"
                          CanUserDeleteRows="False"
                          CanUserReorderColumns="False"
                          CanUserSortColumns="False"
                          CanUserResizeRows="False"
                          SelectionMode="Extended"
                          SelectionUnit="CellOrRowHeader"
                          HeadersVisibility="All"
                          RowHeaderWidth="36"
                          GridLinesVisibility="All"
                          HorizontalGridLinesBrush="#CBD5E1"
                          VerticalGridLinesBrush="#CBD5E1"
                          Background="#FFFFFF"
                          BorderThickness="0"
                          EnableRowVirtualization="True"
                          EnableColumnVirtualization="False"
                          VirtualizingStackPanel.IsVirtualizing="True"
                          VirtualizingStackPanel.VirtualizationMode="Standard"
                          ScrollViewer.CanContentScroll="True"
                          ScrollViewer.HorizontalScrollBarVisibility="Auto"
                          ScrollViewer.VerticalScrollBarVisibility="Auto">
                    <DataGrid.RowStyle>
                        <Style TargetType="DataGridRow">
                            <Setter Property="Background" Value="#FFFFFF"/>
                            <Style.Triggers>
                                <DataTrigger Binding="{Binding RowKind}" Value="group">
                                    <Setter Property="Background" Value="#E6F4F0"/>
                                    <Setter Property="FontWeight" Value="Bold"/>
                                </DataTrigger>
                                <DataTrigger Binding="{Binding RowKind}" Value="blank">
                                    <Setter Property="Background" Value="#F8FAFC"/>
                                    <Setter Property="Height" Value="14"/>
                                </DataTrigger>
                                <DataTrigger Binding="{Binding RowKind}" Value="footer">
                                    <Setter Property="Background" Value="#F1F5F9"/>
                                    <Setter Property="FontWeight" Value="Bold"/>
                                </DataTrigger>
                            </Style.Triggers>
                        </Style>
                    </DataGrid.RowStyle>
                    <DataGrid.RowHeaderStyle>
                        <Style TargetType="DataGridRowHeader">
                            <Setter Property="Background" Value="#F1F5F9"/>
                            <Setter Property="Foreground" Value="#475569"/>
                            <Setter Property="FontSize" Value="10.5"/>
                            <Setter Property="FontWeight" Value="SemiBold"/>
                            <Setter Property="HorizontalContentAlignment" Value="Center"/>
                            <Setter Property="VerticalContentAlignment" Value="Center"/>
                            <Setter Property="BorderBrush" Value="#CBD5E1"/>
                            <Setter Property="BorderThickness" Value="0,0,1,1"/>
                            <Setter Property="Content" Value="{Binding RowHeaderLabel}"/>
                            <Setter Property="ToolTip" Value="Click để chọn toàn bộ dòng (giữ Ctrl/Shift để chọn nhiều dòng)"/>
                        </Style>
                    </DataGrid.RowHeaderStyle>
                    <DataGrid.CellStyle>
                        <Style TargetType="DataGridCell">
                            <Setter Property="Padding" Value="0"/>
                            <Setter Property="BorderThickness" Value="0"/>
                            <Setter Property="FocusVisualStyle" Value="{x:Null}"/>
                            <Style.Triggers>
                                <Trigger Property="IsSelected" Value="True">
                                    <Setter Property="Background" Value="#FFE0EE"/>
                                    <Setter Property="Foreground" Value="#0F172A"/>
                                    <Setter Property="BorderBrush" Value="#E11D74"/>
                                    <Setter Property="BorderThickness" Value="1.5"/>
                                </Trigger>
                            </Style.Triggers>
                        </Style>
                    </DataGrid.CellStyle>
                </DataGrid>

                <Border x:Name="pnlEmpty" Grid.Row="0" Grid.RowSpan="2" Background="#FFFFFF" Visibility="Collapsed">
                    <TextBlock x:Name="txtEmptyMsg" HorizontalAlignment="Center" VerticalAlignment="Center"
                               FontSize="13" Foreground="#64748B" TextAlignment="Center"
                               Text="Không có dữ liệu Schedule để hiển thị."/>
                </Border>
            </Grid>
        </Border>

        <!-- Row 3: Footer -->
        <DockPanel Grid.Row="3" Margin="0,10,0,0" LastChildFill="False">
            <StackPanel DockPanel.Dock="Left" VerticalAlignment="Center">
                <TextBlock x:Name="txtSelectionInfo" FontSize="11.5" FontWeight="SemiBold" Foreground="#1B6E5E"/>
                <TextBlock x:Name="txtStatus" FontSize="11.5" Foreground="#475569" Margin="0,2,0,0"/>
            </StackPanel>
            <StackPanel DockPanel.Dock="Right" Orientation="Horizontal" VerticalAlignment="Center">
                <Button x:Name="btnRevertAll" Content="Hoàn tác tất cả" Height="34" Padding="12,4"
                        Margin="0,0,8,0" Style="{StaticResource SubtleBtn}" IsEnabled="False"/>
                <Button x:Name="btnSaveRevit" Content="Lưu vào Revit"
                        Style="{StaticResource SaveBtn}" IsEnabled="False"/>
            </StackPanel>
        </DockPanel>
    </Grid>
</Window>
"""


def _xml_escape(text):
    return (
        to_unicode(text)
        .replace(u"&", u"&amp;")
        .replace(u"<", u"&lt;")
        .replace(u">", u"&gt;")
        .replace(u'"', u"&quot;")
        .replace(u"'", u"&apos;")
    )


def _create_editable_cell_template(col_idx):
    xaml = u"""
<DataTemplate xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
              xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
    <Border Padding="5,3" MinHeight="24">
        <Border.Style>
            <Style TargetType="Border">
                <Setter Property="Background" Value="Transparent"/>
                <Style.Triggers>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="deleted">
                        <Setter Property="Background" Value="#FCE3EE"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="edited">
                        <Setter Property="Background" Value="#DCFCE7"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="varying">
                        <Setter Property="Background" Value="#FEF9C3"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="group">
                        <Setter Property="Background" Value="#E6F4F0"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="blank">
                        <Setter Property="Background" Value="#F8FAFC"/>
                        <Setter Property="MinHeight" Value="12"/>
                        <Setter Property="Padding" Value="0"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="footer">
                        <Setter Property="Background" Value="#F1F5F9"/>
                    </DataTrigger>
                </Style.Triggers>
            </Style>
        </Border.Style>
        <TextBlock Text="{{Binding Cells[{i}].DisplayText}}" VerticalAlignment="Center"
                   TextWrapping="NoWrap" TextTrimming="CharacterEllipsis" FontSize="11.5">
            <TextBlock.Style>
                <Style TargetType="TextBlock">
                    <Setter Property="Foreground" Value="#0F172A"/>
                    <Style.Triggers>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="deleted">
                            <Setter Property="Foreground" Value="#B80D57"/>
                            <Setter Property="FontStyle" Value="Italic"/>
                            <Setter Property="FontWeight" Value="SemiBold"/>
                        </DataTrigger>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="edited">
                            <Setter Property="Foreground" Value="#14532D"/>
                            <Setter Property="FontWeight" Value="SemiBold"/>
                        </DataTrigger>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="varying">
                            <Setter Property="Foreground" Value="#92400E"/>
                            <Setter Property="FontStyle" Value="Italic"/>
                        </DataTrigger>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="group">
                            <Setter Property="Foreground" Value="#145649"/>
                            <Setter Property="FontWeight" Value="Bold"/>
                        </DataTrigger>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="footer">
                            <Setter Property="Foreground" Value="#334155"/>
                            <Setter Property="FontWeight" Value="Bold"/>
                        </DataTrigger>
                    </Style.Triggers>
                </Style>
            </TextBlock.Style>
        </TextBlock>
    </Border>
</DataTemplate>
""".format(i=col_idx)
    return XamlReader.Parse(xaml)


def _create_editable_cell_editing_template(col_idx):
    xaml = u"""
<DataTemplate xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
              xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
    <TextBox Text="{{Binding Cells[{i}].EditText, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}}"
             Padding="4,3" MinHeight="24" MaxHeight="140" FontSize="11.5"
             Background="#FFFFFF" Foreground="#0F172A"
             BorderBrush="#1B6E5E" BorderThickness="1.5"
             VerticalContentAlignment="Top"
             TextWrapping="NoWrap"
             VerticalScrollBarVisibility="Auto"
             AcceptsReturn="False"/>
</DataTemplate>
""".format(i=col_idx)
    return XamlReader.Parse(xaml)


def _create_readonly_cell_template(col_idx):
    xaml = u"""
<DataTemplate xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
              xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
    <Border Padding="5,3" MinHeight="24">
        <Border.Style>
            <Style TargetType="Border">
                <Setter Property="Background" Value="#F8FAFC"/>
                <Style.Triggers>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="group">
                        <Setter Property="Background" Value="#E6F4F0"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="blank">
                        <Setter Property="Background" Value="#F8FAFC"/>
                        <Setter Property="MinHeight" Value="12"/>
                        <Setter Property="Padding" Value="0"/>
                    </DataTrigger>
                    <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="footer">
                        <Setter Property="Background" Value="#F1F5F9"/>
                    </DataTrigger>
                </Style.Triggers>
            </Style>
        </Border.Style>
        <TextBlock Text="{{Binding Cells[{i}].DisplayText}}" VerticalAlignment="Center"
                   TextWrapping="NoWrap" TextTrimming="CharacterEllipsis" FontSize="11.5">
            <TextBlock.Style>
                <Style TargetType="TextBlock">
                    <Setter Property="Foreground" Value="#475569"/>
                    <Style.Triggers>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="group">
                            <Setter Property="Foreground" Value="#145649"/>
                            <Setter Property="FontWeight" Value="Bold"/>
                        </DataTrigger>
                        <DataTrigger Binding="{{Binding Cells[{i}].CellState}}" Value="footer">
                            <Setter Property="Foreground" Value="#334155"/>
                            <Setter Property="FontWeight" Value="Bold"/>
                        </DataTrigger>
                    </Style.Triggers>
                </Style>
            </TextBlock.Style>
        </TextBlock>
    </Border>
</DataTemplate>
""".format(i=col_idx)
    return XamlReader.Parse(xaml)


def _create_column_header_style(is_editable, tooltip_text):
    bg = u"#FCE3EE" if is_editable else u"#E2E8F0"
    fg = u"#831843" if is_editable else u"#334155"
    bb = u"#E11D74" if is_editable else u"#94A3B8"
    bthick = u"0,0,1,2" if is_editable else u"0,0,1,1"
    tip_escaped = _xml_escape(tooltip_text)
    xaml = u"""
<Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
       TargetType="DataGridColumnHeader">
    <Setter Property="Background" Value="{bg}"/>
    <Setter Property="Foreground" Value="{fg}"/>
    <Setter Property="FontWeight" Value="Bold"/>
    <Setter Property="FontSize" Value="11"/>
    <Setter Property="Padding" Value="5,5"/>
    <Setter Property="BorderBrush" Value="{bb}"/>
    <Setter Property="BorderThickness" Value="{bthick}"/>
    <Setter Property="HorizontalContentAlignment" Value="Center"/>
    <Setter Property="Cursor" Value="Hand"/>
    <Setter Property="ToolTip" Value="{tip}"/>
</Style>
""".format(bg=bg, fg=fg, bb=bb, bthick=bthick, tip=tip_escaped)
    return XamlReader.Parse(xaml)


def _find_ancestor(dep_obj, target_type):
    cur = dep_obj
    while cur is not None:
        if isinstance(cur, target_type):
            return cur
        try:
            cur = VisualTreeHelper.GetParent(cur)
        except Exception:
            break
    return None


def _find_visual_child(parent, target_type):
    if parent is None:
        return None
    if isinstance(parent, target_type):
        return parent
    try:
        count = VisualTreeHelper.GetChildrenCount(parent)
    except Exception:
        return None
    for i in range(count):
        child = VisualTreeHelper.GetChild(parent, i)
        res = _find_visual_child(child, target_type)
        if res is not None:
            return res
    return None


class ScheduleEditorWindow(object):
    def __init__(self, handler, ext_event):
        self.handler = handler
        self.ext_event = ext_event
        self.is_alive = True
        self._suppress_combo = False
        self._schedules = []
        self._schedule_id_map = {}
        self._current_schedule_id = None
        self._col_to_index = {}
        self._index_to_col = {}
        self._col_metas = []
        self._dirty_cells = set()
        self._grid_scroll_viewer = None

        self.window = XamlReader.Parse(XAML_UI)
        self._set_revit_owner()

        self.txtContext = self.window.FindName("txtContext")
        self.cmbSchedules = self.window.FindName("cmbSchedules")
        self.btnPickOnSheet = self.window.FindName("btnPickOnSheet")
        self.btnReloadSheet = self.window.FindName("btnReloadSheet")

        self.txtBatchValue = self.window.FindName("txtBatchValue")
        self.lblBatchPlaceholder = self.window.FindName("lblBatchPlaceholder")
        self.btnApplyBatch = self.window.FindName("btnApplyBatch")
        self.btnClearSelected = self.window.FindName("btnClearSelected")
        self.btnRevertSelected = self.window.FindName("btnRevertSelected")

        self.txtRowSearch = self.window.FindName("txtRowSearch")
        self.lblRowPlaceholder = self.window.FindName("lblRowPlaceholder")
        self.chkOnlyDirty = self.window.FindName("chkOnlyDirty")
        self.chkShowHidden = self.window.FindName("chkShowHidden")
        self.txtGridStats = self.window.FindName("txtGridStats")

        self.pnlGroupHeader = self.window.FindName("pnlGroupHeader")
        self.svGroupHeader = self.window.FindName("svGroupHeader")
        self.grdGroupHeader = self.window.FindName("grdGroupHeader")

        self.dgSchedule = self.window.FindName("dgSchedule")
        self.pnlEmpty = self.window.FindName("pnlEmpty")
        self.txtEmptyMsg = self.window.FindName("txtEmptyMsg")

        self.txtSelectionInfo = self.window.FindName("txtSelectionInfo")
        self.txtStatus = self.window.FindName("txtStatus")
        self.btnRevertAll = self.window.FindName("btnRevertAll")
        self.btnSaveRevit = self.window.FindName("btnSaveRevit")

        self.rows_collection = ObservableCollection[object]()
        self.rows_view = CollectionViewSource.GetDefaultView(self.rows_collection)
        self.rows_view.Filter = System.Predicate[object](self._filter_row)
        self.dgSchedule.ItemsSource = self.rows_view

        # Wire events
        self.cmbSchedules.SelectionChanged += self._on_schedule_changed
        self.btnPickOnSheet.Click += self._on_pick_on_sheet
        self.btnReloadSheet.Click += self._on_reload_sheet

        self.txtBatchValue.TextChanged += self._on_batch_text_changed
        self.txtBatchValue.PreviewKeyDown += self._on_batch_preview_key_down
        self.btnApplyBatch.Click += self._on_apply_batch
        self.btnClearSelected.Click += self._on_clear_selected
        self.btnRevertSelected.Click += self._on_revert_selected

        self.txtRowSearch.TextChanged += self._on_row_search_changed
        self.chkOnlyDirty.Checked += self._on_row_filter_changed
        self.chkOnlyDirty.Unchecked += self._on_row_filter_changed
        self.chkShowHidden.Checked += self._on_show_hidden_changed
        self.chkShowHidden.Unchecked += self._on_show_hidden_changed

        self.dgSchedule.SelectedCellsChanged += self._on_selected_cells_changed
        self.dgSchedule.PreviewKeyDown += self._on_grid_preview_key_down
        self.dgSchedule.AddHandler(
            DataGridColumnHeader.ClickEvent,
            RoutedEventHandler(self._on_column_header_click),
        )
        self.dgSchedule.PreparingCellForEdit += self._on_preparing_cell_for_edit
        self.dgSchedule.CellEditEnding += self._on_cell_edit_ending
        self.dgSchedule.BeginningEdit += self._on_beginning_edit
        self.dgSchedule.Loaded += self._on_grid_loaded
        self.dgSchedule.LayoutUpdated += self._on_grid_layout_updated

        self.btnRevertAll.Click += self._on_revert_all
        self.btnSaveRevit.Click += self._on_save_revit
        self.window.Closed += self._on_window_closed

    def _set_revit_owner(self):
        try:
            helper = WindowInteropHelper(self.window)
            helper.Owner = Process.GetCurrentProcess().MainWindowHandle
        except Exception:
            pass

    def show(self):
        self.window.Show()

    def activate(self):
        try:
            if self.window.WindowState == WindowState.Minimized:
                self.window.WindowState = WindowState.Normal
            self.window.Activate()
        except Exception:
            pass

    def _on_grid_loaded(self, sender, args):
        self._hook_grid_scroll_viewer()

    def _hook_grid_scroll_viewer(self):
        if self._grid_scroll_viewer is not None:
            return
        sv = _find_visual_child(self.dgSchedule, ScrollViewer)
        if sv is not None:
            self._grid_scroll_viewer = sv
            sv.ScrollChanged += self._on_grid_scroll_changed

    def _on_grid_scroll_changed(self, sender, args):
        try:
            if self.pnlGroupHeader.Visibility == Visibility.Visible:
                self.svGroupHeader.ScrollToHorizontalOffset(args.HorizontalOffset)
        except Exception:
            pass

    def _on_grid_layout_updated(self, sender, args):
        self._hook_grid_scroll_viewer()
        if self.pnlGroupHeader.Visibility != Visibility.Visible:
            return
        col_defs = self.grdGroupHeader.ColumnDefinitions
        if col_defs.Count != len(self.dgSchedule.Columns) + 2:
            return
        for idx, col in enumerate(self.dgSchedule.Columns):
            actual_w = col.ActualWidth
            if actual_w > 0:
                cur_w = col_defs[idx + 1].Width.Value
                if abs(cur_w - actual_w) > 0.5:
                    col_defs[idx + 1].Width = GridLength(actual_w, GridUnitType.Pixel)

    def _build_group_header_bar(self, group_header_rows, columns):
        self.grdGroupHeader.Children.Clear()
        self.grdGroupHeader.RowDefinitions.Clear()
        self.grdGroupHeader.ColumnDefinitions.Clear()

        if not group_header_rows or not columns:
            self.pnlGroupHeader.Visibility = Visibility.Collapsed
            return

        # Col 0 = RowHeader spacer (36px)
        cd0 = ColumnDefinition()
        cd0.Width = GridLength(36.0, GridUnitType.Pixel)
        self.grdGroupHeader.ColumnDefinitions.Add(cd0)

        for c_meta in columns:
            cd = ColumnDefinition()
            cd.Width = GridLength(float(c_meta["width_hint"]), GridUnitType.Pixel)
            self.grdGroupHeader.ColumnDefinitions.Add(cd)

        # Extra spacer for vertical scrollbar
        cd_end = ColumnDefinition()
        cd_end.Width = GridLength(24.0, GridUnitType.Pixel)
        self.grdGroupHeader.ColumnDefinitions.Add(cd_end)

        for r_idx, spans in enumerate(group_header_rows):
            rd = RowDefinition()
            rd.Height = GridLength(25.0, GridUnitType.Pixel)
            self.grdGroupHeader.RowDefinitions.Add(rd)

            # RowHeader corner cell
            corner = Border()
            corner.Background = make_brush("#E2E8F0")
            corner.BorderBrush = make_brush("#94A3B8")
            corner.BorderThickness = Thickness(0, 0, 1, 1 if r_idx < len(group_header_rows) - 1 else 0)
            Grid.SetRow(corner, r_idx)
            Grid.SetColumn(corner, 0)
            self.grdGroupHeader.Children.Add(corner)

            for start_c, span, txt, is_vert_merged in spans:
                has_editable_child = any(
                    columns[k]["is_editable"]
                    for k in range(start_c, min(len(columns), start_c + span))
                )
                cell_bd = Border()
                cell_bd.Tag = (start_c, span)
                cell_bd.Cursor = Cursors.Hand
                cell_bd.Padding = Thickness(4, 2, 4, 2)

                if is_vert_merged:
                    is_ed = columns[start_c]["is_editable"] if start_c < len(columns) else False
                    cell_bd.Background = make_brush("#FCE3EE" if is_ed else "#E2E8F0")
                    cell_bd.BorderBrush = make_brush("#E11D74" if is_ed else "#94A3B8")
                    cell_bd.BorderThickness = Thickness(0, 0, 1, 0)
                    fg_hex = "#831843" if is_ed else "#334155"
                else:
                    cell_bd.Background = make_brush("#FAD2E4" if (txt and has_editable_child) else "#E2E8F0")
                    cell_bd.BorderBrush = make_brush("#94A3B8")
                    cell_bd.BorderThickness = Thickness(0, 0, 1, 1)
                    fg_hex = "#831843" if (txt and has_editable_child) else "#1E293B"

                tb = TextBlock()
                tb.Text = txt
                tb.FontSize = 11.0
                tb.FontWeight = System.Windows.FontWeights.Bold
                tb.Foreground = make_brush(fg_hex)
                tb.HorizontalAlignment = HorizontalAlignment.Center
                tb.VerticalAlignment = VerticalAlignment.Center
                tb.TextTrimming = System.Windows.TextTrimming.CharacterEllipsis
                cell_bd.Child = tb

                cell_bd.ToolTip = (
                    u"Click để chọn toàn bộ các cột thuộc nhóm '{}' (giữ Ctrl chọn nhiều nhóm)".format(txt)
                    if txt
                    else u"Click để chọn cột bên dưới"
                )
                cell_bd.MouseLeftButtonUp += self._on_group_header_click

                Grid.SetRow(cell_bd, r_idx)
                Grid.SetColumn(cell_bd, start_c + 1)
                Grid.SetColumnSpan(cell_bd, span)
                self.grdGroupHeader.Children.Add(cell_bd)

        self.pnlGroupHeader.Visibility = Visibility.Visible

    def _on_group_header_click(self, sender, args):
        tag = getattr(sender, "Tag", None)
        if not tag:
            return
        start_c, span = tag
        try:
            self.dgSchedule.CommitEdit()
            self.dgSchedule.CommitEdit()
        except Exception:
            pass

        ctrl_down = (Keyboard.Modifiers & ModifierKeys.Control) == ModifierKeys.Control
        if not ctrl_down:
            self.dgSchedule.SelectedCells.Clear()

        target_cols = [
            self._index_to_col[c_i]
            for c_i in range(start_c, start_c + span)
            if c_i in self._index_to_col
        ]
        for row_item in list(self.rows_view):
            if row_item.RowKind != u"data":
                continue
            for col in target_cols:
                cell_info = DataGridCellInfo(row_item, col)
                if not self.dgSchedule.SelectedCells.Contains(cell_info):
                    self.dgSchedule.SelectedCells.Add(cell_info)

        self._update_selection_info()

    def set_busy(self, is_busy, status_text=None):
        try:
            self.cmbSchedules.IsEnabled = not is_busy
            self.btnPickOnSheet.IsEnabled = not is_busy
            self.btnReloadSheet.IsEnabled = not is_busy
            self.btnApplyBatch.IsEnabled = not is_busy
            self.btnClearSelected.IsEnabled = not is_busy
            self.btnRevertSelected.IsEnabled = not is_busy
            if is_busy:
                self.btnSaveRevit.IsEnabled = False
                self.btnRevertAll.IsEnabled = False
            else:
                self._update_footer()
            if status_text is not None:
                self.txtStatus.Text = to_unicode(status_text)
        except Exception:
            pass

    def apply_context_and_load(self, doc, ctx, prefer_schedule_id=None):
        self.txtContext.Text = ctx["context_label"]
        self._schedules = list(ctx["schedules"])
        self._schedule_id_map = {}

        self._suppress_combo = True
        try:
            self.cmbSchedules.Items.Clear()
            selected_idx = -1
            pre_ids = ctx.get("preselected_ids", set())

            for idx, sc in enumerate(self._schedules):
                sid = eid_int(sc.Id)
                self._schedule_id_map[sid] = sc
                cat = get_schedule_category_name(doc, sc)
                self.cmbSchedules.Items.Add(u"{}   [{}]".format(to_unicode(sc.Name), cat))
                if prefer_schedule_id is not None and sid == prefer_schedule_id:
                    selected_idx = idx
                elif selected_idx == -1 and sid in pre_ids:
                    selected_idx = idx

            if selected_idx == -1 and len(self._schedules) > 0:
                selected_idx = 0

            self.cmbSchedules.SelectedIndex = selected_idx
        finally:
            self._suppress_combo = False

        if 0 <= self.cmbSchedules.SelectedIndex < len(self._schedules):
            target_sc = self._schedules[self.cmbSchedules.SelectedIndex]
            self._load_schedule_grid(doc, target_sc, bool(self.chkShowHidden.IsChecked))
        else:
            self._clear_grid(
                u"Sheet/View hiện hành không có Schedule nào.\nHãy chuyển sang một Sheet chứa Schedule trong Revit rồi bấm 'Tải lại Sheet'."
            )
            self.set_busy(False, u"Chưa có Schedule trên Sheet hiện hành.")

    def load_schedule_by_id(self, doc, sched_id_int, include_hidden, after_status=None):
        sc = self._schedule_id_map.get(sched_id_int)
        if sc is None or not sc.IsValidObject:
            try:
                el = doc.GetElement(make_element_id(sched_id_int))
                if is_valid_schedule(el):
                    sc = el
            except Exception:
                sc = None
        if sc is None:
            self._clear_grid(u"Schedule không còn tồn tại. Hãy bấm 'Tải lại Sheet'.")
            self.set_busy(False, u"Schedule không còn hợp lệ.")
            return
        self._load_schedule_grid(doc, sc, include_hidden, after_status=after_status)

    def _clear_grid(self, empty_msg):
        self._current_schedule_id = None
        self._dirty_cells.clear()
        self._col_to_index.clear()
        self._index_to_col.clear()
        self._col_metas = []
        self.dgSchedule.Columns.Clear()
        self.rows_collection.Clear()
        self.pnlGroupHeader.Visibility = Visibility.Collapsed
        self.txtGridStats.Text = u""
        self.txtEmptyMsg.Text = empty_msg
        self.pnlEmpty.Visibility = Visibility.Visible
        self._update_footer()

    def _load_schedule_grid(self, doc, schedule, include_hidden, after_status=None):
        self._current_schedule_id = eid_int(schedule.Id)
        self._dirty_cells.clear()
        self._col_to_index.clear()
        self._index_to_col.clear()

        grid_data = build_schedule_grid_data(
            doc,
            schedule,
            include_hidden=include_hidden,
            on_cell_dirty=self._on_cell_dirty_changed,
        )
        self._col_metas = grid_data["columns"]
        rows = grid_data["rows"]
        group_header_rows = grid_data.get("group_header_rows", [])

        self.dgSchedule.Columns.Clear()
        for c_meta in self._col_metas:
            c_idx = c_meta["index"]
            col = DataGridTemplateColumn()
            col.Header = c_meta["heading"]
            col.Width = DataGridLength(float(c_meta["width_hint"]))
            col.IsReadOnly = not c_meta["is_editable"]
            col.HeaderStyle = _create_column_header_style(
                c_meta["is_editable"], c_meta["tooltip"]
            )
            if c_meta["is_editable"]:
                col.CellTemplate = _create_editable_cell_template(c_idx)
                col.CellEditingTemplate = _create_editable_cell_editing_template(c_idx)
            else:
                col.CellTemplate = _create_readonly_cell_template(c_idx)

            self.dgSchedule.Columns.Add(col)
            self._col_to_index[col] = c_idx
            self._index_to_col[c_idx] = col

        self._build_group_header_bar(group_header_rows, self._col_metas)

        self.rows_collection.Clear()
        for row_item in rows:
            self.rows_collection.Add(row_item)

        self.rows_view.Refresh()

        ed_cols = sum(1 for c in self._col_metas if c["is_editable"])
        data_rows = grid_data.get("data_row_count", len(rows))
        if not rows:
            self.txtEmptyMsg.Text = u"Schedule '{}' hiện không có dòng dữ liệu nào.".format(
                to_unicode(schedule.Name)
            )
            self.pnlEmpty.Visibility = Visibility.Visible
        else:
            self.pnlEmpty.Visibility = Visibility.Collapsed

        self.txtGridStats.Text = u"{} dòng dữ liệu  •  {} cột ({} cột Text sửa được)".format(
            data_rows, len(self._col_metas), ed_cols
        )

        default_status = after_status or u"Đã tải Schedule '{}'. Chọn 1 hoặc nhiều ô để sửa / xóa.".format(
            to_unicode(schedule.Name)
        )
        self.set_busy(False, default_status)
        self._update_selection_info()

    def _filter_row(self, obj):
        only_dirty = bool(self.chkOnlyDirty.IsChecked)
        kw = normalize_search(self.txtRowSearch.Text)
        if only_dirty:
            return obj.RowKind == u"data" and obj.HasDirty
        if kw:
            if obj.RowKind == u"blank":
                return False
            return kw in obj._search_blob
        return True

    def _on_cell_dirty_changed(self, cell, old_dirty, new_dirty):
        if new_dirty:
            self._dirty_cells.add(cell)
        else:
            self._dirty_cells.discard(cell)
        self._update_footer()

    def _get_selected_editable_cells(self):
        cells = []
        seen = set()
        for cell_info in list(self.dgSchedule.SelectedCells):
            row_item = cell_info.Item
            col = cell_info.Column
            if row_item is None or col is None or col not in self._col_to_index:
                continue
            if row_item.RowKind != u"data":
                continue
            c_idx = self._col_to_index[col]
            if c_idx < 0 or c_idx >= row_item.Cells.Count:
                continue
            cell = row_item.Cells[c_idx]
            key = (cell.RowIndex, cell.ColIndex)
            if key not in seen:
                seen.add(key)
                if cell.IsEditable:
                    cells.append(cell)
        return cells

    def _update_selection_info(self):
        total_sel = self.dgSchedule.SelectedCells.Count
        ed_cells = self._get_selected_editable_cells()
        if total_sel == 0:
            self.txtSelectionInfo.Text = u"Chưa chọn ô nào trên bảng."
        else:
            self.txtSelectionInfo.Text = u"Đang chọn: {} ô ({} ô Text có thể sửa/xóa)".format(
                total_sel, len(ed_cells)
            )

    def _update_footer(self):
        dirty_cnt = len(self._dirty_cells)
        del_cnt = sum(1 for c in self._dirty_cells if c.EditText == u"")
        edit_cnt = dirty_cnt - del_cnt

        self.btnRevertAll.IsEnabled = dirty_cnt > 0
        self.btnSaveRevit.IsEnabled = dirty_cnt > 0
        if dirty_cnt > 0:
            self.btnSaveRevit.Content = u"Lưu vào Revit ({} ô)".format(dirty_cnt)
            parts = []
            if del_cnt > 0:
                parts.append(u"{} ô xóa".format(del_cnt))
            if edit_cnt > 0:
                parts.append(u"{} ô sửa".format(edit_cnt))
            self.txtStatus.Text = u"Đang chờ lưu: " + u", ".join(parts) + u" • Bấm 'Lưu vào Revit' để áp dụng."
        else:
            self.btnSaveRevit.Content = u"Lưu vào Revit"

    # ---- UI Event Handlers ----
    def _on_beginning_edit(self, sender, args):
        try:
            row_item = args.Row.Item
            col = args.Column
            if row_item is None or row_item.RowKind != u"data":
                args.Cancel = True
                return
            c_idx = self._col_to_index.get(col)
            if c_idx is None or not row_item.Cells[c_idx].IsEditable:
                args.Cancel = True
        except Exception:
            pass

    def _on_schedule_changed(self, sender, args):
        if self._suppress_combo:
            return
        idx = self.cmbSchedules.SelectedIndex
        if idx < 0 or idx >= len(self._schedules):
            return
        if self._dirty_cells:
            res = MessageBox.Show(
                self.window,
                u"Bạn đang có {} ô chưa lưu vào Revit.\nChuyển Schedule khác sẽ bỏ các thay đổi chưa lưu. Tiếp tục?".format(
                    len(self._dirty_cells)
                ),
                TOOL_TITLE,
                MessageBoxButton.YesNo,
                MessageBoxImage.Warning,
            )
            if res != MessageBoxResult.Yes:
                self._suppress_combo = True
                try:
                    for i, s in enumerate(self._schedules):
                        if eid_int(s.Id) == self._current_schedule_id:
                            self.cmbSchedules.SelectedIndex = i
                            break
                finally:
                    self._suppress_combo = False
                return

        sc = self._schedules[idx]
        self.set_busy(True, u"Đang tải Schedule '{}'...".format(to_unicode(sc.Name)))
        self.handler.request(
            "load_schedule",
            {
                "schedule_id_int": eid_int(sc.Id),
                "include_hidden": bool(self.chkShowHidden.IsChecked),
            },
        )
        self.ext_event.Raise()

    def _on_pick_on_sheet(self, sender, args):
        self.set_busy(True, u"Click chọn 1 Schedule trên Sheet trong Revit (nhấn ESC để hủy)...")
        self.handler.request("pick_on_sheet", None)
        self.ext_event.Raise()

    def _on_reload_sheet(self, sender, args):
        if self._dirty_cells:
            res = MessageBox.Show(
                self.window,
                u"Đang có {} ô chưa lưu. Tải lại Sheet sẽ hủy các thay đổi chưa lưu. Tiếp tục?".format(
                    len(self._dirty_cells)
                ),
                TOOL_TITLE,
                MessageBoxButton.YesNo,
                MessageBoxImage.Warning,
            )
            if res != MessageBoxResult.Yes:
                return
        self.set_busy(True, u"Đang tải lại danh sách Schedule từ Sheet hiện hành...")
        self.handler.request("reload_sheet", {"prefer_schedule_id": self._current_schedule_id})
        self.ext_event.Raise()

    def _on_show_hidden_changed(self, sender, args):
        if self._current_schedule_id is None:
            return
        self.set_busy(True, u"Đang cập nhật danh sách cột...")
        self.handler.request(
            "load_schedule",
            {
                "schedule_id_int": self._current_schedule_id,
                "include_hidden": bool(self.chkShowHidden.IsChecked),
            },
        )
        self.ext_event.Raise()

    def _on_batch_text_changed(self, sender, args):
        self.lblBatchPlaceholder.Visibility = (
            Visibility.Collapsed if self.txtBatchValue.Text else Visibility.Visible
        )

    def _insert_newline_in_textbox(self, tb):
        if tb is None:
            return
        caret = tb.SelectionStart
        sel_len = tb.SelectionLength
        cur = to_unicode(tb.Text)
        tb.Text = cur[:caret] + u"\r\n" + cur[caret + sel_len:]
        tb.SelectionStart = caret + 2

    def _on_batch_preview_key_down(self, sender, args):
        if args.Key == Key.Return:
            shift_down = (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift
            if shift_down:
                self._insert_newline_in_textbox(self.txtBatchValue)
                args.Handled = True
            else:
                self._apply_batch_value()
                args.Handled = True

    def _on_row_search_changed(self, sender, args):
        self.lblRowPlaceholder.Visibility = (
            Visibility.Collapsed if self.txtRowSearch.Text else Visibility.Visible
        )
        self.rows_view.Refresh()

    def _on_row_filter_changed(self, sender, args):
        self.rows_view.Refresh()

    def _on_selected_cells_changed(self, sender, args):
        self._update_selection_info()

    def _on_column_header_click(self, sender, args):
        header = _find_ancestor(args.OriginalSource, DataGridColumnHeader)
        if header is None or header.Column is None:
            return
        col = header.Column
        if col not in self._col_to_index:
            return

        try:
            self.dgSchedule.CommitEdit()
            self.dgSchedule.CommitEdit()
        except Exception:
            pass

        ctrl_down = (Keyboard.Modifiers & ModifierKeys.Control) == ModifierKeys.Control
        if not ctrl_down:
            self.dgSchedule.SelectedCells.Clear()

        for row_item in list(self.rows_view):
            if row_item.RowKind != u"data":
                continue
            cell_info = DataGridCellInfo(row_item, col)
            if not self.dgSchedule.SelectedCells.Contains(cell_info):
                self.dgSchedule.SelectedCells.Add(cell_info)

        self._update_selection_info()

    def _on_cell_edit_ending(self, sender, args):
        try:
            row_item = args.Row.Item
            if row_item is not None and hasattr(row_item, "_rebuild_search_blob"):
                row_item._rebuild_search_blob()
        except Exception:
            pass

    def _on_preparing_cell_for_edit(self, sender, args):
        try:
            tb = _find_visual_child(args.EditingElement, TextBox)
            if tb is not None:
                tb.Focus()
                tb.SelectAll()
        except Exception:
            pass

    def _on_grid_preview_key_down(self, sender, args):
        if isinstance(args.OriginalSource, TextBox):
            if args.Key == Key.Return:
                shift_down = (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift
                if shift_down:
                    self._insert_newline_in_textbox(args.OriginalSource)
                    args.Handled = True
            return
        if args.Key == Key.Delete:
            self._clear_selected_cells()
            args.Handled = True

    def _apply_batch_value(self):
        ed_cells = self._get_selected_editable_cells()
        if not ed_cells:
            self.txtStatus.Text = u"Hãy chọn ít nhất 1 ô Text có thể sửa trên bảng (hoặc click tiêu đề cột)."
            return

        new_val = to_unicode(self.txtBatchValue.Text)
        changed = 0
        for cell in ed_cells:
            if new_val == u"":
                if cell.clear_value():
                    changed += 1
            else:
                if cell.set_value(new_val):
                    changed += 1

        self._refresh_row_search_blobs(ed_cells)
        if bool(self.chkOnlyDirty.IsChecked):
            self.rows_view.Refresh()
        if changed == 0:
            self.txtStatus.Text = u"Các ô đang chọn đã có sẵn giá trị đó."

    def _clear_selected_cells(self):
        ed_cells = self._get_selected_editable_cells()
        if not ed_cells:
            self.txtStatus.Text = u"Hãy chọn ít nhất 1 ô Text có thể sửa/xóa trên bảng."
            return

        changed = 0
        for cell in ed_cells:
            if cell.clear_value():
                changed += 1

        self._refresh_row_search_blobs(ed_cells)
        if bool(self.chkOnlyDirty.IsChecked):
            self.rows_view.Refresh()
        if changed == 0:
            self.txtStatus.Text = u"Các ô đang chọn đều đang trống."

    def _refresh_row_search_blobs(self, cells):
        touched_rows = set(c.RowIndex for c in cells)
        for r_idx in touched_rows:
            if 0 <= r_idx < self.rows_collection.Count:
                self.rows_collection[r_idx]._rebuild_search_blob()

    def _on_apply_batch(self, sender, args):
        self._apply_batch_value()

    def _on_clear_selected(self, sender, args):
        self._clear_selected_cells()

    def _on_revert_selected(self, sender, args):
        ed_cells = self._get_selected_editable_cells()
        if not ed_cells:
            return
        for cell in ed_cells:
            cell.revert()
        self._refresh_row_search_blobs(ed_cells)
        if bool(self.chkOnlyDirty.IsChecked):
            self.rows_view.Refresh()

    def _on_revert_all(self, sender, args):
        for cell in list(self._dirty_cells):
            cell.revert()
        for row in self.rows_collection:
            row._rebuild_search_blob()
        if bool(self.chkOnlyDirty.IsChecked):
            self.rows_view.Refresh()
        self.txtStatus.Text = u"Đã hoàn tác toàn bộ thay đổi chưa lưu."

    def _on_save_revit(self, sender, args):
        try:
            self.dgSchedule.CommitEdit()
            self.dgSchedule.CommitEdit()
        except Exception:
            pass

        dirty_list = list(self._dirty_cells)
        if not dirty_list:
            return

        self.set_busy(True, u"Đang lưu {} ô thay đổi vào Revit...".format(len(dirty_list)))
        self.handler.request(
            "apply_changes",
            {
                "dirty_cells": dirty_list,
                "schedule_id_int": self._current_schedule_id,
                "include_hidden": bool(self.chkShowHidden.IsChecked),
            },
        )
        self.ext_event.Raise()

    def _on_window_closed(self, sender, args):
        self.is_alive = False
        if getattr(sys, _SINGLETON_ATTR, None) is self:
            setattr(sys, _SINGLETON_ATTR, None)
        try:
            self.handler.window = None
            if self.ext_event is not None:
                self.ext_event.Dispose()
        except Exception:
            pass


# ============================================================================
# ENTRY POINT
# ============================================================================
def main():
    uidoc = revit.uidoc
    doc = revit.doc
    if uidoc is None or doc is None:
        return

    existing = getattr(sys, _SINGLETON_ATTR, None)
    if existing is not None:
        try:
            if existing.is_alive and existing.window.IsLoaded:
                existing.activate()
                return
        except Exception:
            setattr(sys, _SINGLETON_ATTR, None)

    ctx = collect_context_schedules(uidoc, doc)

    handler = ScheduleEditorEventHandler()
    ext_event = ExternalEvent.Create(handler)
    win = ScheduleEditorWindow(handler, ext_event)
    handler.window = win
    setattr(sys, _SINGLETON_ATTR, win)

    win.apply_context_and_load(doc, ctx)
    win.show()


if __name__ == "__main__":
    main()
