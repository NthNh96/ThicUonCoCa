# -*- coding: utf-8 -*-
"""Match Wall — Sao chép có chọn lọc thuộc tính từ tường nguồn sang tường đích (Revit 2024)."""
from __future__ import division, unicode_literals

import codecs
import json
import os
import tempfile

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.IO import File as NetFile
from System.Text import Encoding as NetEncoding
from System.Windows import (
    CornerRadius,
    FontWeights,
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    TextTrimming,
    Thickness,
    VerticalAlignment,
)
from System.Windows.Controls import (
    Border,
    CheckBox,
    ColumnDefinition,
    Grid,
    Orientation,
    StackPanel,
    TextBlock,
)
from System.Windows.Input import Cursors
from System.Windows.Media import ColorConverter, SolidColorBrush

from Autodesk.Revit import DB
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

from pyrevit import forms, revit

try:
    _unicode = unicode
except NameError:
    _unicode = str

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView


def to_unicode(val):
    if val is None:
        return u""
    if isinstance(val, _unicode):
        return val
    try:
        return val.decode("utf-8")
    except Exception:
        try:
            return _unicode(val)
        except Exception:
            return u""


def get_id_val(elem_id):
    if elem_id is None:
        return -1
    return int(elem_id.Value)


def is_invalid_id(elem_id):
    if elem_id is None:
        return True
    return elem_id == DB.ElementId.InvalidElementId or int(elem_id.Value) < 0


def is_valid_elem(el):
    return el is not None and getattr(el, "IsValidObject", True)


def get_elem_name(el):
    if not is_valid_elem(el):
        return u""
    try:
        val = DB.Element.Name.GetValue(el)
        if val:
            return to_unicode(val)
    except Exception:
        pass
    try:
        val = DB.Element.Name.__get__(el)
        if val:
            return to_unicode(val)
    except Exception:
        pass
    for bip_name in ("ALL_MODEL_TYPE_NAME", "SYMBOL_NAME_PARAM", "DATUM_TEXT"):
        bip = getattr(DB.BuiltInParameter, bip_name, None)
        if bip is not None:
            try:
                p = el.get_Parameter(bip)
                if p is not None and p.AsString():
                    return to_unicode(p.AsString())
            except Exception:
                pass
    try:
        if el.Name:
            return to_unicode(el.Name)
    except Exception:
        pass
    return u""


def get_wall_type_label(wall):
    if not is_valid_elem(wall):
        return u""
    wtype = None
    try:
        wtype = wall.WallType
    except Exception:
        pass
    if not is_valid_elem(wtype):
        try:
            wtype = doc.GetElement(wall.GetTypeId())
        except Exception:
            wtype = None
    if not is_valid_elem(wtype):
        return u""

    fam = u""
    try:
        fam = to_unicode(wtype.FamilyName).strip()
    except Exception:
        fam = u""
    tname = get_elem_name(wtype).strip()
    if fam and tname:
        return u"{} : {}".format(fam, tname)
    return tname or fam


# ============================================================================
# CONFIG PERSISTENCE (REMEMBER LAST SELECTED OPTIONS)
# ============================================================================
def _get_config_path():
    base_dir = (
        os.environ.get("APPDATA")
        or os.path.expanduser("~")
        or tempfile.gettempdir()
    )
    cfg_dir = os.path.join(base_dir, "ThicUonCoCa")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
        return os.path.join(cfg_dir, "MatchWall_Config.json")
    except Exception:
        return os.path.join(
            tempfile.gettempdir(), "ThicUonCoCa_MatchWall_Config.json"
        )


CONFIG_PATH = _get_config_path()

DEFAULT_CONFIG = {
    "checked_map": {
        "CORE:WALL_TYPE": True,
    },
    "only_checked": False,
    "last_mode": "single",
}


def load_config():
    cfg = {
        "checked_map": dict(DEFAULT_CONFIG["checked_map"]),
        "only_checked": False,
        "last_mode": "single",
    }
    if not CONFIG_PATH or not os.path.exists(CONFIG_PATH):
        return cfg

    data = None
    try:
        raw = NetFile.ReadAllText(CONFIG_PATH, NetEncoding.UTF8)
        if raw:
            data = json.loads(to_unicode(raw))
    except Exception:
        data = None

    if data is None:
        try:
            with codecs.open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = None

    if isinstance(data, dict):
        saved_map = data.get("checked_map")
        if isinstance(saved_map, dict):
            cleaned_map = {}
            for k, v in saved_map.items():
                cleaned_map[to_unicode(k)] = bool(v)
            cfg["checked_map"] = cleaned_map
        if "only_checked" in data:
            cfg["only_checked"] = bool(data.get("only_checked"))
        if data.get("last_mode") in ("single", "multi"):
            cfg["last_mode"] = to_unicode(data.get("last_mode"))
    return cfg


def save_config(cfg):
    clean = {
        "checked_map": dict(cfg.get("checked_map", {})),
        "only_checked": bool(cfg.get("only_checked", False)),
        "last_mode": to_unicode(cfg.get("last_mode", "single")),
    }
    try:
        parent = os.path.dirname(CONFIG_PATH)
        if parent and not os.path.exists(parent):
            os.makedirs(parent)
    except Exception:
        pass

    try:
        raw = json.dumps(clean, ensure_ascii=False, indent=2)
    except Exception:
        raw = json.dumps(clean, ensure_ascii=True, indent=2)
    raw_u = to_unicode(raw)

    try:
        NetFile.WriteAllText(CONFIG_PATH, raw_u, NetEncoding.UTF8)
        return True
    except Exception:
        pass

    try:
        with codecs.open(CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(raw_u)
        return True
    except Exception:
        return False


# ============================================================================
# SELECTION FILTERS & SOURCE HIGHLIGHTING
# ============================================================================
def is_editable_host_wall(elem):
    if not isinstance(elem, DB.Wall) or not is_valid_elem(elem):
        return False
    try:
        if elem.IsStackedWallMember:
            return False
    except Exception:
        pass
    return True


class SourceWallFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return is_editable_host_wall(elem)

    def AllowReference(self, reference, position):
        return False


class TargetWallFilter(ISelectionFilter):
    def __init__(self, source_wall_id_val):
        self.source_id_val = int(source_wall_id_val)

    def AllowElement(self, elem):
        if not is_editable_host_wall(elem):
            return False
        if get_id_val(elem.Id) == self.source_id_val:
            return False
        try:
            if (
                elem.GroupId is not None
                and elem.GroupId != DB.ElementId.InvalidElementId
            ):
                return False
        except Exception:
            pass
        return True

    def AllowReference(self, reference, position):
        return False


def get_preselected_single_wall():
    try:
        sel_ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        return None
    if len(sel_ids) != 1:
        return None
    el = doc.GetElement(sel_ids[0])
    if is_editable_host_wall(el):
        return el
    return None


def pick_source_wall(prompt_text=None):
    prompt = prompt_text or (
        u"Match Wall: Chọn tường nguồn (Source Wall) để lấy thuộc tính — Nhấn ESC để thoát"
    )
    try:
        ref = uidoc.Selection.PickObject(
            ObjectType.Element, SourceWallFilter(), prompt
        )
        if ref is not None:
            el = doc.GetElement(ref.ElementId)
            if is_editable_host_wall(el):
                return el
    except OperationCanceledException:
        return None
    except Exception:
        return None
    return None


def highlight_source_wall(view, wall_id):
    if not is_valid_elem(view) or getattr(view, "IsTemplate", False):
        return None
    if not hasattr(view, "SetElementOverrides"):
        return None

    old_ogs = None
    t = DB.Transaction(doc, "Highlight Source Wall")
    t.Start()
    try:
        old_ogs = view.GetElementOverrides(wall_id)
        accent = DB.Color(225, 29, 116)  # #E11D74
        ogs = DB.OverrideGraphicSettings()
        ogs.SetProjectionLineColor(accent)
        ogs.SetProjectionLineWeight(6)
        ogs.SetCutLineColor(accent)
        ogs.SetCutLineWeight(6)
        view.SetElementOverrides(wall_id, ogs)
        t.Commit()
        uidoc.RefreshActiveView()
        return (wall_id, old_ogs)
    except Exception:
        if t.HasStarted():
            t.RollBack()
        return None


def restore_source_wall_highlight(view, saved_override):
    if not saved_override or not is_valid_elem(view):
        return
    if not doc.IsValidObject or doc.IsModifiable:
        return
    wall_id, old_ogs = saved_override
    el = doc.GetElement(wall_id)
    if not is_valid_elem(el):
        return
    t = DB.Transaction(doc, "Restore Source Wall Highlight")
    t.Start()
    try:
        view.SetElementOverrides(wall_id, old_ogs)
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()


# ============================================================================
# WALL PROPERTY EXTRACTION & VALUE FORMATTING (REVIT 2024 FORGETYPEID)
# ============================================================================
GROUP_1_TITLE = u"1. LOẠI TƯỜNG & RÀNG BUỘC CAO ĐỘ (TYPE & CONSTRAINTS)"
GROUP_2_TITLE = u"2. KẾT CẤU, MẶT CẮT & QUẢN LÝ (STRUCTURAL, SECTION & PHASING)"
GROUP_3_TITLE = u"3. INSTANCE PARAMETERS KHÁC (IDENTITY, PROJECT & SHARED)"

# Các BuiltInParameter đã xử lý riêng ở Group 1 & 2 hoặc là tham số nội bộ/tính toán
HANDLED_OR_INTERNAL_BIP_NAMES = (
    # Group 1
    "WALL_KEY_REF_PARAM",
    "WALL_BASE_CONSTRAINT",
    "WALL_BASE_OFFSET",
    "WALL_HEIGHT_TYPE",
    "WALL_TOP_OFFSET",
    "WALL_USER_HEIGHT_PARAM",
    "WALL_ATTR_ROOM_BOUNDING",
    "WALL_BOTTOM_EXTENSION_DIST_PARAM",
    "WALL_TOP_EXTENSION_DIST_PARAM",
    # Group 2
    "WALL_CROSS_SECTION",
    "WALL_SINGLE_SLANT_ANGLE_FROM_VERTICAL",
    "WALL_TAPERED_OVERRIDE",
    "WALL_TAPERED_EXTERIOR_INWARD_ANGLE",
    "WALL_TAPERED_INTERIOR_INWARD_ANGLE",
    "WALL_STRUCTURAL_SIGNIFICANT",
    "WALL_STRUCTURAL_USAGE_PARAM",
    "PHASE_CREATED",
    "PHASE_DEMOLISHED",
    "ELEM_PARTITION_PARAM",
    # Internal / Type selector / Computed geometry
    "ELEM_FAMILY_PARAM",
    "ELEM_TYPE_PARAM",
    "ELEM_FAMILY_AND_TYPE_PARAM",
    "SYMBOL_ID_PARAM",
    "ELEM_CATEGORY_PARAM",
    "ELEM_CATEGORY_PARAM_MT",
    "CURVE_ELEM_LENGTH",
    "HOST_AREA_COMPUTED",
    "HOST_VOLUME_COMPUTED",
    "WALL_BASE_IS_ATTACHED",
    "WALL_TOP_IS_ATTACHED",
    "RELATED_TO_MASS",
    "DESIGN_OPTION_ID",
    "DESIGN_OPTION_PARAM",
    "EDITED_BY",
    "LEVEL_PARAM",
)


def _get_excluded_bip_set():
    res = set()
    for name in HANDLED_OR_INTERNAL_BIP_NAMES:
        bip = getattr(DB.BuiltInParameter, name, None)
        if bip is not None:
            res.add(bip)
    return res


EXCLUDED_BIPS = _get_excluded_bip_set()


def _get_bip(bip_name):
    return getattr(DB.BuiltInParameter, bip_name, None)


def _get_param_by_bip_name(elem, bip_name):
    bip = _get_bip(bip_name)
    if bip is None or not is_valid_elem(elem):
        return None
    try:
        return elem.get_Parameter(bip)
    except Exception:
        return None


def _is_yesno_param(param):
    try:
        dtype = param.Definition.GetDataType()
        return dtype == DB.SpecTypeId.Boolean.YesNo
    except Exception:
        return False


def _read_raw_param_value(param):
    """Đọc giá trị gốc của DB.Parameter theo StorageType (không làm tròn sai số)."""
    if param is None:
        return (None, False)
    st = param.StorageType
    has_val = bool(param.HasValue)
    if st == DB.StorageType.String:
        val = param.AsString()
        return (to_unicode(val) if val is not None else u"", True)
    elif st == DB.StorageType.Integer:
        return (int(param.AsInteger()), has_val)
    elif st == DB.StorageType.Double:
        return (float(param.AsDouble()), has_val)
    elif st == DB.StorageType.ElementId:
        return (param.AsElementId(), True)
    return (None, False)


def _format_param_preview(param, special_bip_name=None):
    if param is None:
        return u"—"
    st = param.StorageType

    if st == DB.StorageType.String:
        s = param.AsString()
        if s is None or s == u"":
            return u"(Trống)"
        return to_unicode(s)

    if st == DB.StorageType.ElementId:
        eid = param.AsElementId()
        vs = u""
        try:
            vs = to_unicode(param.AsValueString()).strip()
        except Exception:
            vs = u""
        if is_invalid_id(eid):
            if special_bip_name == "WALL_HEIGHT_TYPE":
                return vs or u"Unconnected (Chiều cao tự do)"
            return vs or u"None"
        if vs:
            return vs
        target_el = doc.GetElement(eid)
        return get_elem_name(target_el) or u"ID {}".format(get_id_val(eid))

    if st == DB.StorageType.Integer:
        if _is_yesno_param(param):
            return u"Yes (Có)" if param.AsInteger() == 1 else u"No (Không)"
        vs = u""
        try:
            vs = to_unicode(param.AsValueString()).strip()
        except Exception:
            vs = u""
        return vs if vs else to_unicode(param.AsInteger())

    if st == DB.StorageType.Double:
        vs = u""
        try:
            vs = to_unicode(param.AsValueString()).strip()
        except Exception:
            vs = u""
        if vs:
            return vs
        return u"{:.4f}".format(param.AsDouble())

    return u"—"


def _normalize_param_name(name):
    if not name:
        return u""
    return u" ".join(to_unicode(name).replace(u"\u3000", u" ").split())


class MatchOptionItem(object):
    def __init__(
        self,
        key,
        group_title,
        label,
        preview_text,
        kind,
        storage_type=None,
        raw_value=None,
        has_value=True,
        bip_name=None,
        guid=None,
        param_id_val=-1,
        param_name=u"",
        is_checked=False,
        is_muted=False,
    ):
        self.key = to_unicode(key)
        self.group_title = to_unicode(group_title)
        self.label = to_unicode(label)
        self.preview_text = to_unicode(preview_text)
        self.kind = kind  # "wall_type" | "bip" | "shared" | "project"
        self.storage_type = storage_type
        self.raw_value = raw_value
        self.has_value = bool(has_value)
        self.bip_name = bip_name
        self.guid = guid
        self.param_id_val = int(param_id_val)
        self.param_name = to_unicode(param_name)
        self.is_checked = bool(is_checked)
        self.is_muted = bool(is_muted)


def extract_wall_match_items(source_wall, checked_map):
    """Trích xuất toàn bộ danh sách mục có thể Match từ tường nguồn, khôi phục trạng thái tick."""
    items = []

    def _saved_check(k, default_val=False):
        return bool(checked_map.get(to_unicode(k), default_val))

    # ------------------------------------------------------------------
    # GROUP 1: TYPE & CONSTRAINTS
    # ------------------------------------------------------------------
    wtype_id = source_wall.GetTypeId()
    wtype_lbl = get_wall_type_label(source_wall) or u"ID {}".format(
        get_id_val(wtype_id)
    )
    items.append(
        MatchOptionItem(
            key="CORE:WALL_TYPE",
            group_title=GROUP_1_TITLE,
            label=u"Wall Type (Loại tường)",
            preview_text=wtype_lbl,
            kind="wall_type",
            raw_value=wtype_id,
            has_value=True,
            is_checked=_saved_check("CORE:WALL_TYPE", True),
        )
    )

    top_param = _get_param_by_bip_name(source_wall, "WALL_HEIGHT_TYPE")
    src_is_unconnected = True
    if top_param is not None:
        src_is_unconnected = is_invalid_id(top_param.AsElementId())

    g1_defs = (
        ("WALL_KEY_REF_PARAM", u"Location Line (Đường định vị)", False),
        ("WALL_BASE_CONSTRAINT", u"Base Constraint (Tầng chân tường)", False),
        ("WALL_BASE_OFFSET", u"Base Offset (Offset chân tường)", False),
        ("WALL_HEIGHT_TYPE", u"Top Constraint (Tầng đỉnh tường)", False),
        ("WALL_TOP_OFFSET", u"Top Offset (Offset đỉnh tường)", False),
        ("WALL_USER_HEIGHT_PARAM", u"Unconnected Height (Chiều cao tự do)", False),
        ("WALL_ATTR_ROOM_BOUNDING", u"Room Bounding (Giới hạn phòng)", False),
        ("WALL_BOTTOM_EXTENSION_DIST_PARAM", u"Base Extension Distance", True),
        ("WALL_TOP_EXTENSION_DIST_PARAM", u"Top Extension Distance", True),
    )

    for bip_name, label, only_if_unlocked in g1_defs:
        p = _get_param_by_bip_name(source_wall, bip_name)
        if p is None:
            continue
        if only_if_unlocked and p.IsReadOnly and abs(p.AsDouble()) < 1e-7:
            continue

        raw_v, has_v = _read_raw_param_value(p)
        preview = _format_param_preview(p, special_bip_name=bip_name)
        muted = False
        if bip_name == "WALL_TOP_OFFSET" and src_is_unconnected:
            preview = u"{} (Tường nguồn đang Unconnected)".format(preview)
            muted = True
        elif bip_name == "WALL_USER_HEIGHT_PARAM" and not src_is_unconnected:
            preview = u"{} (Chiều cao hiện tại)".format(preview)

        key = u"BIP:{}".format(bip_name)
        items.append(
            MatchOptionItem(
                key=key,
                group_title=GROUP_1_TITLE,
                label=label,
                preview_text=preview,
                kind="bip",
                storage_type=p.StorageType,
                raw_value=raw_v,
                has_value=has_v,
                bip_name=bip_name,
                is_checked=_saved_check(key, False),
                is_muted=muted,
            )
        )

    # ------------------------------------------------------------------
    # GROUP 2: STRUCTURAL, CROSS-SECTION, PHASING & WORKSET
    # ------------------------------------------------------------------
    cs_param = _get_param_by_bip_name(source_wall, "WALL_CROSS_SECTION")
    cs_val = cs_param.AsInteger() if cs_param is not None else 0

    g2_defs = (
        ("WALL_CROSS_SECTION", u"Cross-Section (Kiểu mặt cắt dọc)", "always"),
        (
            "WALL_SINGLE_SLANT_ANGLE_FROM_VERTICAL",
            u"Angle From Vertical (Góc nghiêng tường)",
            "slant",
        ),
        (
            "WALL_TAPERED_OVERRIDE",
            u"Override Type Tapered Angles",
            "taper",
        ),
        (
            "WALL_TAPERED_EXTERIOR_INWARD_ANGLE",
            u"Exterior Inward Angle (Tapered)",
            "taper",
        ),
        (
            "WALL_TAPERED_INTERIOR_INWARD_ANGLE",
            u"Interior Inward Angle (Tapered)",
            "taper",
        ),
        ("WALL_STRUCTURAL_SIGNIFICANT", u"Structural (Tường kết cấu)", "always"),
        (
            "WALL_STRUCTURAL_USAGE_PARAM",
            u"Structural Usage (Công năng kết cấu)",
            "always",
        ),
        ("PHASE_CREATED", u"Phase Created (Giai đoạn tạo)", "writable"),
        ("PHASE_DEMOLISHED", u"Phase Demolished (Giai đoạn phá dỡ)", "writable"),
        ("ELEM_PARTITION_PARAM", u"Workset", "workset"),
    )

    for bip_name, label, rule in g2_defs:
        if rule == "workset" and not getattr(doc, "IsWorkshared", False):
            continue
        p = _get_param_by_bip_name(source_wall, bip_name)
        if p is None:
            continue
        if rule in ("writable", "workset") and p.IsReadOnly:
            continue
        if rule == "taper" and cs_val != 2 and p.IsReadOnly:
            continue

        raw_v, has_v = _read_raw_param_value(p)
        preview = _format_param_preview(p, special_bip_name=bip_name)
        muted = bool(p.IsReadOnly)
        key = u"BIP:{}".format(bip_name)
        items.append(
            MatchOptionItem(
                key=key,
                group_title=GROUP_2_TITLE,
                label=label,
                preview_text=preview,
                kind="bip",
                storage_type=p.StorageType,
                raw_value=raw_v,
                has_value=has_v,
                bip_name=bip_name,
                is_checked=_saved_check(key, False),
                is_muted=muted,
            )
        )

    # ------------------------------------------------------------------
    # GROUP 3: ALL OTHER WRITABLE INSTANCE PARAMETERS ON SOURCE WALL
    # ------------------------------------------------------------------
    seen_param_ids = set()

    STORAGE_NONE = getattr(DB.StorageType, "None", None)

    def _collect_dynamic_param(p, allow_builtin=True):
        if p is None or p.IsReadOnly:
            return
        if p.StorageType == STORAGE_NONE:
            return
        defn = p.Definition
        if defn is None:
            return
        pname = to_unicode(defn.Name).strip()
        if not pname:
            return

        pid_val = get_id_val(p.Id)
        if pid_val in seen_param_ids:
            return

        bip = getattr(defn, "BuiltInParameter", DB.BuiltInParameter.INVALID)
        is_builtin = bip != DB.BuiltInParameter.INVALID
        if is_builtin:
            if not allow_builtin or bip in EXCLUDED_BIPS:
                return

        seen_param_ids.add(pid_val)
        raw_v, has_v = _read_raw_param_value(p)
        preview = _format_param_preview(p)

        is_shared = False
        p_guid = None
        try:
            is_shared = bool(p.IsShared)
            if is_shared:
                p_guid = p.GUID
        except Exception:
            is_shared = False

        if is_shared and p_guid is not None:
            key = u"GUID:{}".format(to_unicode(str(p_guid)).lower())
            disp_label = u"{}  [Shared]".format(pname)
            kind = "shared"
            bip_name_str = None
        elif is_builtin:
            bip_name_str = to_unicode(str(bip))
            key = u"BIP:{}".format(bip_name_str)
            disp_label = pname
            kind = "bip"
        else:
            st_str = to_unicode(str(p.StorageType))
            key = u"PROJ:{}:{}".format(st_str, _normalize_param_name(pname))
            disp_label = pname
            kind = "project"
            bip_name_str = None

        items.append(
            MatchOptionItem(
                key=key,
                group_title=GROUP_3_TITLE,
                label=disp_label,
                preview_text=preview,
                kind=kind,
                storage_type=p.StorageType,
                raw_value=raw_v,
                has_value=has_v,
                bip_name=bip_name_str,
                guid=p_guid,
                param_id_val=pid_val,
                param_name=pname,
                is_checked=_saved_check(key, False),
                is_muted=(
                    p.StorageType == DB.StorageType.String
                    and (raw_v is None or raw_v == u"")
                ),
            )
        )

    try:
        for p in source_wall.OrderedParameters:
            _collect_dynamic_param(p, allow_builtin=True)
    except Exception:
        pass

    try:
        for p in source_wall.Parameters:
            _collect_dynamic_param(p, allow_builtin=False)
    except Exception:
        pass

    return items


# ============================================================================
# TARGET WALL PROPERTY APPLICATION ENGINE
# ============================================================================
def _set_param_value(dst_param, item):
    if dst_param is None or dst_param.IsReadOnly:
        return False
    if dst_param.StorageType != item.storage_type:
        return False
    if not item.has_value and item.storage_type in (
        DB.StorageType.Double,
        DB.StorageType.Integer,
    ):
        return False

    st = item.storage_type
    val = item.raw_value
    if st == DB.StorageType.String:
        dst_param.Set(to_unicode(val) if val is not None else u"")
        return True
    elif st == DB.StorageType.Integer:
        if dst_param.AsInteger() != int(val):
            dst_param.Set(int(val))
        return True
    elif st == DB.StorageType.Double:
        if abs(dst_param.AsDouble() - float(val)) > 1e-8:
            dst_param.Set(float(val))
        return True
    elif st == DB.StorageType.ElementId:
        cur_id = dst_param.AsElementId()
        if get_id_val(cur_id) != get_id_val(val):
            dst_param.Set(val)
        return True
    return False


def _set_bip_item(target_wall, item):
    if item is None or not item.bip_name:
        return False
    p = _get_param_by_bip_name(target_wall, item.bip_name)
    if p is None or p.IsReadOnly:
        return False
    try:
        return _set_param_value(p, item)
    except Exception:
        return False


def _get_level_elev(level_id):
    if is_invalid_id(level_id):
        return None
    lvl = doc.GetElement(level_id)
    if isinstance(lvl, DB.Level):
        return float(lvl.Elevation)
    return None


def _apply_constraints_and_heights(target_wall, item_map):
    """
    Áp dụng thông minh Base Constraint, Base Offset, Top Constraint, Top Offset
    và Unconnected Height theo đúng thứ tự cao độ để không bao giờ bị lỗi Base >= Top,
    đồng thời ưu tiên giữ nguyên Top/Base Attachment khi có thể.
    """
    it_base_c = item_map.get("BIP:WALL_BASE_CONSTRAINT")
    it_base_o = item_map.get("BIP:WALL_BASE_OFFSET")
    it_top_c = item_map.get("BIP:WALL_HEIGHT_TYPE")
    it_top_o = item_map.get("BIP:WALL_TOP_OFFSET")
    it_unc_h = item_map.get("BIP:WALL_USER_HEIGHT_PARAM")

    if not any((it_base_c, it_base_o, it_top_c, it_top_o, it_unc_h)):
        return

    p_bc = _get_param_by_bip_name(target_wall, "WALL_BASE_CONSTRAINT")
    p_bo = _get_param_by_bip_name(target_wall, "WALL_BASE_OFFSET")
    p_tc = _get_param_by_bip_name(target_wall, "WALL_HEIGHT_TYPE")
    p_to = _get_param_by_bip_name(target_wall, "WALL_TOP_OFFSET")
    p_uh = _get_param_by_bip_name(target_wall, "WALL_USER_HEIGHT_PARAM")

    orig_bc_id = p_bc.AsElementId() if p_bc is not None else DB.ElementId.InvalidElementId
    orig_bo = p_bo.AsDouble() if p_bo is not None else 0.0
    orig_tc_id = p_tc.AsElementId() if p_tc is not None else DB.ElementId.InvalidElementId
    orig_to = (
        p_to.AsDouble()
        if (p_to is not None and not is_invalid_id(orig_tc_id))
        else 0.0
    )
    orig_uh = p_uh.AsDouble() if p_uh is not None else 10.0

    final_bc_id = it_base_c.raw_value if it_base_c is not None else orig_bc_id
    final_bo = float(it_base_o.raw_value) if it_base_o is not None else orig_bo
    final_tc_id = it_top_c.raw_value if it_top_c is not None else orig_tc_id
    final_to = float(it_top_o.raw_value) if it_top_o is not None else orig_to
    final_uh = float(it_unc_h.raw_value) if it_unc_h is not None else orig_uh

    cur_base_z = (_get_level_elev(orig_bc_id) or 0.0) + orig_bo
    if not is_invalid_id(orig_tc_id):
        cur_top_z = (_get_level_elev(orig_tc_id) or cur_base_z) + orig_to
    else:
        cur_top_z = cur_base_z + orig_uh

    final_base_z = (_get_level_elev(final_bc_id) or 0.0) + final_bo
    if not is_invalid_id(final_tc_id):
        final_top_z = (_get_level_elev(final_tc_id) or final_base_z) + final_to
    else:
        final_top_z = final_base_z + max(final_uh, 0.1)

    def _apply_base_direct():
        if it_base_c is not None and it_base_o is not None:
            if final_bo < orig_bo:
                _set_bip_item(target_wall, it_base_o)
                _set_bip_item(target_wall, it_base_c)
            else:
                _set_bip_item(target_wall, it_base_c)
                _set_bip_item(target_wall, it_base_o)
        else:
            if it_base_c is not None:
                _set_bip_item(target_wall, it_base_c)
            if it_base_o is not None:
                _set_bip_item(target_wall, it_base_o)

    def _apply_top_direct():
        if it_top_c is not None:
            _set_bip_item(target_wall, it_top_c)
        cur_top_after = (
            p_tc.AsElementId() if p_tc is not None else DB.ElementId.InvalidElementId
        )
        if is_invalid_id(cur_top_after):
            if it_unc_h is not None:
                _set_bip_item(target_wall, it_unc_h)
        else:
            if it_top_o is not None:
                _set_bip_item(target_wall, it_top_o)

    # Bước 1: Thử áp dụng trực tiếp theo thứ tự cao độ (giữ nguyên Attachment)
    st = DB.SubTransaction(doc)
    st.Start()
    direct_ok = False
    try:
        if final_base_z >= cur_top_z - 1e-4:
            _apply_top_direct()
            _apply_base_direct()
        else:
            _apply_base_direct()
            _apply_top_direct()
        st.Commit()
        direct_ok = True
    except Exception:
        if st.HasStarted():
            st.RollBack()
        direct_ok = False

    if direct_ok:
        return

    # Bước 2: Fallback cầu nối Unconnected tạm thời cho trường hợp nhảy nhiều tầng / tường lửng cùng Level
    st2 = DB.SubTransaction(doc)
    st2.Start()
    try:
        if p_tc is not None and not p_tc.IsReadOnly:
            p_tc.Set(DB.ElementId.InvalidElementId)
        safe_h = max(final_top_z - final_base_z, orig_uh, 10.0)
        if p_uh is not None and not p_uh.IsReadOnly and safe_h > 0.05:
            p_uh.Set(float(safe_h))

        if not is_invalid_id(final_tc_id):
            if final_top_z > final_base_z + 1e-4:
                eb = _get_level_elev(final_bc_id) or 0.0
                et = _get_level_elev(final_tc_id) or eb
                temp_bo = min(
                    float(final_bo),
                    (et - eb) + min(0.0, float(final_to), float(orig_to)) - 3.0,
                )
                if it_base_c is not None and p_bc is not None and not p_bc.IsReadOnly:
                    p_bc.Set(final_bc_id)
                if p_bo is not None and not p_bo.IsReadOnly:
                    p_bo.Set(float(temp_bo))
                if p_tc is not None and not p_tc.IsReadOnly:
                    p_tc.Set(final_tc_id)
                if p_to is not None and not p_to.IsReadOnly:
                    p_to.Set(float(final_to))
                if p_bo is not None and not p_bo.IsReadOnly:
                    p_bo.Set(float(final_bo))
        else:
            if it_base_c is not None and p_bc is not None and not p_bc.IsReadOnly:
                p_bc.Set(final_bc_id)
            if it_base_o is not None and p_bo is not None and not p_bo.IsReadOnly:
                p_bo.Set(float(final_bo))
            if p_tc is not None and not p_tc.IsReadOnly:
                p_tc.Set(DB.ElementId.InvalidElementId)
            if p_uh is not None and not p_uh.IsReadOnly and final_uh > 1e-4:
                p_uh.Set(float(final_uh))

        st2.Commit()
    except Exception:
        if st2.HasStarted():
            st2.RollBack()


def _resolve_dynamic_target_param(target_wall, item):
    if item.kind == "shared" and item.guid is not None:
        try:
            p = target_wall.get_Parameter(item.guid)
            if p is not None:
                return p
        except Exception:
            pass

    if item.kind == "bip" and item.bip_name:
        p = _get_param_by_bip_name(target_wall, item.bip_name)
        if p is not None:
            return p

    if item.param_id_val > 0:
        try:
            for p in target_wall.Parameters:
                if (
                    get_id_val(p.Id) == item.param_id_val
                    and p.StorageType == item.storage_type
                ):
                    return p
        except Exception:
            pass

    if item.param_name:
        try:
            for p in target_wall.GetParameters(item.param_name):
                if p.StorageType == item.storage_type and not p.IsReadOnly:
                    return p
        except Exception:
            pass

        norm_target = _normalize_param_name(item.param_name)
        try:
            for p in target_wall.Parameters:
                if p.Definition is None or p.StorageType != item.storage_type:
                    continue
                if _normalize_param_name(p.Definition.Name) == norm_target:
                    return p
        except Exception:
            pass

    return None


def apply_selected_options_to_wall(target_wall, selected_items):
    """Áp dụng toàn bộ các mục đã tick lên 1 tường đích trong 1 Transaction độc lập."""
    if not is_editable_host_wall(target_wall) or not selected_items:
        return False

    item_map = dict((it.key, it) for it in selected_items)

    t = DB.Transaction(doc, "Match Wall")
    t.Start()
    try:
        # 1. Location Line (trước khi đổi Wall Type để neo đúng mặt tham chiếu)
        it_loc = item_map.get("BIP:WALL_KEY_REF_PARAM")
        if it_loc is not None:
            _set_bip_item(target_wall, it_loc)

        # 2. Wall Type
        it_type = item_map.get("CORE:WALL_TYPE")
        if it_type is not None and not is_invalid_id(it_type.raw_value):
            src_tid = it_type.raw_value
            if get_id_val(target_wall.GetTypeId()) != get_id_val(src_tid):
                if target_wall.IsValidType(src_tid):
                    target_wall.ChangeTypeId(src_tid)
                    if it_loc is not None:
                        _set_bip_item(target_wall, it_loc)

        # 3. Base / Top Constraints, Offsets & Unconnected Height
        _apply_constraints_and_heights(target_wall, item_map)

        # 4. Room Bounding & Base/Top Extensions
        for k in (
            "BIP:WALL_ATTR_ROOM_BOUNDING",
            "BIP:WALL_BOTTOM_EXTENSION_DIST_PARAM",
            "BIP:WALL_TOP_EXTENSION_DIST_PARAM",
        ):
            if k in item_map:
                _set_bip_item(target_wall, item_map[k])

        # 5. Cross-Section -> Slanted Angle / Tapered Angles
        for k in (
            "BIP:WALL_CROSS_SECTION",
            "BIP:WALL_SINGLE_SLANT_ANGLE_FROM_VERTICAL",
            "BIP:WALL_TAPERED_OVERRIDE",
            "BIP:WALL_TAPERED_EXTERIOR_INWARD_ANGLE",
            "BIP:WALL_TAPERED_INTERIOR_INWARD_ANGLE",
        ):
            if k in item_map:
                _set_bip_item(target_wall, item_map[k])

        # 6. Structural -> Structural Usage
        for k in (
            "BIP:WALL_STRUCTURAL_SIGNIFICANT",
            "BIP:WALL_STRUCTURAL_USAGE_PARAM",
        ):
            if k in item_map:
                _set_bip_item(target_wall, item_map[k])

        # 7. Phase Created & Phase Demolished (tránh xung đột thứ tự Phase)
        it_pc = item_map.get("BIP:PHASE_CREATED")
        it_pd = item_map.get("BIP:PHASE_DEMOLISHED")
        if it_pc is not None or it_pd is not None:
            p_pd = _get_param_by_bip_name(target_wall, "PHASE_DEMOLISHED")
            orig_pd_id = (
                p_pd.AsElementId()
                if p_pd is not None
                else DB.ElementId.InvalidElementId
            )
            if it_pc is not None and p_pd is not None and not p_pd.IsReadOnly:
                if not is_invalid_id(orig_pd_id):
                    try:
                        p_pd.Set(DB.ElementId.InvalidElementId)
                    except Exception:
                        pass
            if it_pc is not None:
                _set_bip_item(target_wall, it_pc)
            if it_pd is not None:
                _set_bip_item(target_wall, it_pd)
            elif (
                it_pc is not None
                and not is_invalid_id(orig_pd_id)
                and p_pd is not None
                and not p_pd.IsReadOnly
            ):
                try:
                    p_pd.Set(orig_pd_id)
                except Exception:
                    pass

        # 8. Workset
        if "BIP:ELEM_PARTITION_PARAM" in item_map:
            _set_bip_item(target_wall, item_map["BIP:ELEM_PARTITION_PARAM"])

        # 9. Các Instance Parameters khác (Group 3)
        for it in selected_items:
            if it.group_title != GROUP_3_TITLE:
                continue
            dst_p = _resolve_dynamic_target_param(target_wall, it)
            if dst_p is not None and not dst_p.IsReadOnly:
                try:
                    _set_param_value(dst_p, it)
                except Exception:
                    pass

        t.Commit()
        return True
    except Exception:
        if t.HasStarted():
            t.RollBack()
        return False


# ============================================================================
# WPF DIALOG WINDOW
# ============================================================================
def _brush(hex_str):
    return SolidColorBrush(ColorConverter.ConvertFromString(hex_str))


BRUSH_WHITE = _brush("#FFFFFF")
BRUSH_ROW_ALT = _brush("#FAFBFC")
BRUSH_ROW_CHECKED = _brush("#FDF2F8")
BRUSH_ROW_HOVER = _brush("#FCE7F3")
BRUSH_BORDER_ROW = _brush("#F1F5F9")
BRUSH_ACCENT_PINK = _brush("#E11D74")
BRUSH_TRANSPARENT = _brush("#00FFFFFF")

BRUSH_GRP_BG = _brush("#ECFDF5")
BRUSH_GRP_BORDER = _brush("#A7F3D0")
BRUSH_GRP_TEXT = _brush("#1B6E5E")

BRUSH_TEXT_MAIN = _brush("#1E293B")
BRUSH_TEXT_CHECKED = _brush("#9D174D")
BRUSH_TEXT_VAL = _brush("#334155")
BRUSH_TEXT_MUTED = _brush("#94A3B8")


class MatchWallWindow(forms.WPFWindow):
    def __init__(self, xaml_path, source_wall, items, cfg):
        super(MatchWallWindow, self).__init__(xaml_path)
        self.source_wall = source_wall
        self.items = items
        self.cfg = cfg
        self.action = None  # "single" | "multi" | "repick_source" | None
        self._suppress_events = False
        self._row_refs = {}
        self._group_chk_refs = {}

        self._populate_header()
        self.chk_only_checked.IsChecked = bool(cfg.get("only_checked", False))
        is_multi_last = cfg.get("last_mode") == "multi"
        self.btn_pick_single.IsDefault = not is_multi_last
        self.btn_pick_multi.IsDefault = is_multi_last

        self.tb_search.TextChanged += self._on_filter_changed
        self.btn_clear_search.Click += self._on_clear_search
        self.chk_only_checked.Checked += self._on_filter_changed
        self.chk_only_checked.Unchecked += self._on_filter_changed

        self.btn_select_all.Click += self._on_select_all
        self.btn_unselect_all.Click += self._on_unselect_all
        self.btn_only_type.Click += self._on_only_type

        self.btn_repick_source.Click += self._on_repick_source
        self.btn_pick_single.Click += self._on_pick_single
        self.btn_pick_multi.Click += self._on_pick_multi
        self.btn_cancel.Click += self._on_cancel

        self._rebuild_list()

    def _populate_header(self):
        wtype_lbl = get_wall_type_label(self.source_wall) or u"Wall"
        wid = get_id_val(self.source_wall.Id)
        base_p = _get_param_by_bip_name(
            self.source_wall, "WALL_BASE_CONSTRAINT"
        )
        top_p = _get_param_by_bip_name(self.source_wall, "WALL_HEIGHT_TYPE")
        base_str = _format_param_preview(base_p) if base_p else u"—"
        top_str = (
            _format_param_preview(top_p, special_bip_name="WALL_HEIGHT_TYPE")
            if top_p
            else u"—"
        )

        self.txt_source_info.Text = u"Tường nguồn: {}".format(wtype_lbl)
        self.txt_source_sub.Text = u"ID: {}   •   Base: {}   •   Top: {}".format(
            wid, base_str, top_str
        )

    def _get_visible_items(self):
        kw = to_unicode(self.tb_search.Text).strip().lower()
        only_chk = bool(self.chk_only_checked.IsChecked)
        visible = []
        for it in self.items:
            if only_chk and not it.is_checked:
                continue
            if kw:
                hay = u"{} {} {}".format(
                    it.label, it.preview_text, it.group_title
                ).lower()
                if kw not in hay:
                    continue
            visible.append(it)
        return visible

    def _rebuild_list(self):
        self.sp_items.Children.Clear()
        self._row_refs = {}
        self._group_chk_refs = {}

        visible_items = self._get_visible_items()
        if not visible_items:
            empty_tb = TextBlock()
            empty_tb.Text = (
                u"Không có mục nào khớp với điều kiện lọc hiện tại."
            )
            empty_tb.Foreground = BRUSH_TEXT_MUTED
            empty_tb.Margin = Thickness(14, 18, 14, 18)
            empty_tb.HorizontalAlignment = HorizontalAlignment.Center
            self.sp_items.Children.Add(empty_tb)
            self._update_counters_and_groups()
            return

        grouped = []
        group_order = []
        by_grp = {}
        for it in visible_items:
            if it.group_title not in by_grp:
                by_grp[it.group_title] = []
                group_order.append(it.group_title)
            by_grp[it.group_title].append(it)

        for gtitle in group_order:
            grouped.append((gtitle, by_grp[gtitle]))

        for gtitle, gitems in grouped:
            grp_header = self._create_group_header(gtitle, gitems)
            self.sp_items.Children.Add(grp_header)

            for idx, item in enumerate(gitems):
                row_border = self._create_item_row(item, idx)
                self.sp_items.Children.Add(row_border)

        self._update_counters_and_groups()

    def _create_group_header(self, gtitle, gitems):
        border = Border()
        border.Background = BRUSH_GRP_BG
        border.BorderBrush = BRUSH_GRP_BORDER
        border.BorderThickness = Thickness(0, 1, 0, 1)
        border.Padding = Thickness(10, 5, 12, 5)
        border.Margin = Thickness(0, 4, 0, 0)

        grid = Grid()
        c0 = ColumnDefinition()
        c0.Width = GridLength(1.0, GridUnitType.Star)
        c1 = ColumnDefinition()
        c1.Width = GridLength.Auto
        grid.ColumnDefinitions.Add(c0)
        grid.ColumnDefinitions.Add(c1)

        chk = CheckBox()
        chk.IsThreeState = False
        chk.VerticalAlignment = VerticalAlignment.Center
        chk.Cursor = Cursors.Hand

        tb = TextBlock()
        tb.Text = u"{} ({})".format(gtitle, len(gitems))
        tb.FontSize = 11.2
        tb.FontWeight = FontWeights.Bold
        tb.Foreground = BRUSH_GRP_TEXT
        tb.Margin = Thickness(4, 0, 0, 0)
        chk.Content = tb

        def _on_grp_click(sender, args):
            if self._suppress_events:
                return
            target_state = bool(sender.IsChecked)
            self._suppress_events = True
            try:
                for it in gitems:
                    it.is_checked = target_state
                    ref = self._row_refs.get(it.key)
                    if ref is not None:
                        ref["chk"].IsChecked = target_state
                        self._apply_row_visual(ref, it)
            finally:
                self._suppress_events = False
            self._update_counters_and_groups()
            if bool(self.chk_only_checked.IsChecked) and not target_state:
                self._rebuild_list()

        chk.Click += _on_grp_click
        Grid.SetColumn(chk, 0)
        grid.Children.Add(chk)

        self._group_chk_refs[gtitle] = (chk, gitems)
        border.Child = grid
        return border

    def _create_item_row(self, item, idx_in_group):
        row_border = Border()
        row_border.BorderBrush = BRUSH_BORDER_ROW
        row_border.BorderThickness = Thickness(3, 0, 0, 1)
        row_border.Padding = Thickness(10, 6, 12, 6)
        row_border.Cursor = Cursors.Hand
        row_border.ToolTip = u"{}\nGiá trị nguồn: {}".format(
            item.label, item.preview_text
        )

        grid = Grid()
        col_left = ColumnDefinition()
        col_left.Width = GridLength(3.0, GridUnitType.Star)
        col_gap = ColumnDefinition()
        col_gap.Width = GridLength(10.0, GridUnitType.Pixel)
        col_right = ColumnDefinition()
        col_right.Width = GridLength(2.3, GridUnitType.Star)
        grid.ColumnDefinitions.Add(col_left)
        grid.ColumnDefinitions.Add(col_gap)
        grid.ColumnDefinitions.Add(col_right)

        left_sp = StackPanel()
        left_sp.Orientation = Orientation.Horizontal
        left_sp.VerticalAlignment = VerticalAlignment.Center

        chk = CheckBox()
        chk.IsChecked = item.is_checked
        chk.VerticalAlignment = VerticalAlignment.Center
        chk.Margin = Thickness(0, 0, 8, 0)
        chk.Cursor = Cursors.Hand

        lbl_tb = TextBlock()
        lbl_tb.Text = item.label
        lbl_tb.FontSize = 12
        lbl_tb.VerticalAlignment = VerticalAlignment.Center
        lbl_tb.TextTrimming = TextTrimming.CharacterEllipsis

        left_sp.Children.Add(chk)
        left_sp.Children.Add(lbl_tb)
        Grid.SetColumn(left_sp, 0)
        grid.Children.Add(left_sp)

        val_tb = TextBlock()
        val_tb.Text = item.preview_text
        val_tb.FontSize = 11.8
        val_tb.VerticalAlignment = VerticalAlignment.Center
        val_tb.TextTrimming = TextTrimming.CharacterEllipsis
        val_tb.Foreground = (
            BRUSH_TEXT_MUTED if item.is_muted else BRUSH_TEXT_VAL
        )
        Grid.SetColumn(val_tb, 2)
        grid.Children.Add(val_tb)

        row_border.Child = grid

        ref = {
            "border": row_border,
            "chk": chk,
            "lbl": lbl_tb,
            "val": val_tb,
            "alt": (idx_in_group % 2 == 1),
            "hover": False,
        }
        self._row_refs[item.key] = ref
        self._apply_row_visual(ref, item)

        def _sync_item_toggle(new_state):
            item.is_checked = bool(new_state)
            self._suppress_events = True
            try:
                chk.IsChecked = item.is_checked
            finally:
                self._suppress_events = False
            self._apply_row_visual(ref, item)
            self._update_counters_and_groups()
            if bool(self.chk_only_checked.IsChecked) and not item.is_checked:
                self._rebuild_list()

        def _on_chk_click(sender, args):
            args.Handled = True
            if self._suppress_events:
                return
            _sync_item_toggle(bool(sender.IsChecked))

        def _on_row_mouse_up(sender, args):
            if args.OriginalSource is chk:
                return
            _sync_item_toggle(not item.is_checked)

        def _on_mouse_enter(sender, args):
            ref["hover"] = True
            self._apply_row_visual(ref, item)

        def _on_mouse_leave(sender, args):
            ref["hover"] = False
            self._apply_row_visual(ref, item)

        chk.Click += _on_chk_click
        row_border.MouseLeftButtonUp += _on_row_mouse_up
        row_border.MouseEnter += _on_mouse_enter
        row_border.MouseLeave += _on_mouse_leave

        return row_border

    def _apply_row_visual(self, ref, item):
        border = ref["border"]
        lbl_tb = ref["lbl"]
        if item.is_checked:
            border.Background = (
                BRUSH_ROW_HOVER if ref["hover"] else BRUSH_ROW_CHECKED
            )
            border.BorderBrush = BRUSH_ACCENT_PINK
            lbl_tb.FontWeight = FontWeights.SemiBold
            lbl_tb.Foreground = BRUSH_TEXT_CHECKED
        else:
            if ref["hover"]:
                border.Background = BRUSH_ROW_HOVER
            else:
                border.Background = (
                    BRUSH_ROW_ALT if ref["alt"] else BRUSH_WHITE
                )
            border.BorderBrush = BRUSH_BORDER_ROW
            lbl_tb.FontWeight = FontWeights.Normal
            lbl_tb.Foreground = BRUSH_TEXT_MAIN

    def _update_counters_and_groups(self):
        total_checked = sum(1 for it in self.items if it.is_checked)
        self.txt_selected_count.Text = u"Đã chọn: {} mục".format(total_checked)

        self._suppress_events = True
        try:
            for _, (gchk, gitems) in self._group_chk_refs.items():
                if not gitems:
                    gchk.IsChecked = False
                else:
                    gchk.IsChecked = all(it.is_checked for it in gitems)
        finally:
            self._suppress_events = False

    def sync_to_config(self, mode=None):
        cmap = dict(self.cfg.get("checked_map", {}))
        for it in self.items:
            cmap[it.key] = bool(it.is_checked)
        self.cfg["checked_map"] = cmap
        self.cfg["only_checked"] = bool(self.chk_only_checked.IsChecked)
        if mode in ("single", "multi"):
            self.cfg["last_mode"] = mode
        save_config(self.cfg)

    def get_selected_items(self):
        return [it for it in self.items if it.is_checked]

    # ------------------------------------------------------------------
    # UI EVENT HANDLERS
    # ------------------------------------------------------------------
    def _on_filter_changed(self, sender, args):
        if self._suppress_events:
            return
        self._rebuild_list()

    def _on_clear_search(self, sender, args):
        if self.tb_search.Text:
            self.tb_search.Text = u""
        self.tb_search.Focus()

    def _on_select_all(self, sender, args):
        vis = self._get_visible_items()
        for it in vis:
            it.is_checked = True
        self._rebuild_list()

    def _on_unselect_all(self, sender, args):
        vis = self._get_visible_items()
        for it in vis:
            it.is_checked = False
        self._rebuild_list()

    def _on_only_type(self, sender, args):
        for it in self.items:
            it.is_checked = it.key == "CORE:WALL_TYPE"
        self._rebuild_list()

    def _on_repick_source(self, sender, args):
        self.sync_to_config()
        self.action = "repick_source"
        self.Close()

    def _validate_before_run(self):
        selected = self.get_selected_items()
        if not selected:
            forms.alert(
                u"Vui lòng tick chọn ít nhất 1 mục cần Match trước khi chọn tường đích.",
                title="Match Wall",
            )
            return False
        return True

    def _on_pick_single(self, sender, args):
        if not self._validate_before_run():
            return
        self.sync_to_config(mode="single")
        self.action = "single"
        self.Close()

    def _on_pick_multi(self, sender, args):
        if not self._validate_before_run():
            return
        self.sync_to_config(mode="multi")
        self.action = "multi"
        self.Close()

    def _on_cancel(self, sender, args):
        self.action = None
        self.Close()


# ============================================================================
# TARGET WALL PICKING WORKFLOWS
# ============================================================================
def run_single_click_mode(source_wall, selected_items):
    """Click chọn từng tường liên tục giống lệnh MA của Revit (ESC để kết thúc)."""
    src_id_val = get_id_val(source_wall.Id)
    tfilter = TargetWallFilter(src_id_val)
    matched_count = 0
    failed_count = 0

    while True:
        if matched_count == 0:
            prompt = u"Match Wall: Click từng tường đích để áp dụng ({} mục) — Nhấn ESC để kết thúc".format(
                len(selected_items)
            )
        else:
            prompt = u"Match Wall [Đã match: {} tường] — Click tường tiếp theo để áp dụng (ESC để kết thúc)".format(
                matched_count
            )

        try:
            ref = uidoc.Selection.PickObject(
                ObjectType.Element, tfilter, prompt
            )
        except OperationCanceledException:
            break
        except Exception:
            break

        if ref is None:
            break

        target_wall = doc.GetElement(ref.ElementId)
        if not is_editable_host_wall(target_wall):
            continue

        if apply_selected_options_to_wall(target_wall, selected_items):
            matched_count += 1
            uidoc.RefreshActiveView()
        else:
            failed_count += 1

    return matched_count, failed_count


def run_multi_select_mode(source_wall, selected_items):
    """Quét hoặc click chọn nhiều tường đích rồi nhấn Finish trên thanh Options."""
    src_id_val = get_id_val(source_wall.Id)
    tfilter = TargetWallFilter(src_id_val)
    prompt = u"Match Wall: Quét chọn các tường đích cần áp dụng ({} mục) rồi nhấn Finish trên thanh Options — ESC để hủy".format(
        len(selected_items)
    )

    try:
        refs = uidoc.Selection.PickObjects(ObjectType.Element, tfilter, prompt)
    except OperationCanceledException:
        return 0, 0
    except Exception:
        return 0, 0

    if not refs:
        return 0, 0

    matched_count = 0
    failed_count = 0
    seen_ids = set()

    for r in refs:
        if r is None:
            continue
        tid = get_id_val(r.ElementId)
        if tid in seen_ids or tid == src_id_val:
            continue
        seen_ids.add(tid)

        target_wall = doc.GetElement(r.ElementId)
        if not is_editable_host_wall(target_wall):
            continue

        if apply_selected_options_to_wall(target_wall, selected_items):
            matched_count += 1
        else:
            failed_count += 1

    uidoc.RefreshActiveView()
    return matched_count, failed_count


# ============================================================================
# MAIN ENTRY POINT
# ============================================================================
def main():
    if doc is None or uidoc is None:
        return

    if doc.IsFamilyDocument:
        forms.alert(
            u"Tool Match Wall chỉ hoạt động trong môi trường Project (.rvt).",
            title="Match Wall",
        )
        return

    source_wall = get_preselected_single_wall()
    if source_wall is None:
        source_wall = pick_source_wall()
    if source_wall is None:
        return

    cfg = load_config()
    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")

    tg = DB.TransactionGroup(doc, "Match Wall")
    tg.Start()
    saved_highlight = None
    matched_count = 0
    failed_count = 0

    try:
        saved_highlight = highlight_source_wall(active_view, source_wall.Id)

        while True:
            items = extract_wall_match_items(
                source_wall, cfg.get("checked_map", {})
            )
            win = MatchWallWindow(xaml_path, source_wall, items, cfg)
            win.ShowDialog()

            if win.action == "repick_source":
                restore_source_wall_highlight(active_view, saved_highlight)
                saved_highlight = None
                uidoc.RefreshActiveView()

                new_src = pick_source_wall(
                    u"Match Wall: Chọn tường nguồn mới — Nhấn ESC để giữ lại tường nguồn cũ"
                )
                if new_src is not None:
                    source_wall = new_src
                saved_highlight = highlight_source_wall(
                    active_view, source_wall.Id
                )
                continue

            if win.action == "single":
                selected_items = win.get_selected_items()
                matched_count, failed_count = run_single_click_mode(
                    source_wall, selected_items
                )
                break

            if win.action == "multi":
                selected_items = win.get_selected_items()
                matched_count, failed_count = run_multi_select_mode(
                    source_wall, selected_items
                )
                break

            break

    finally:
        restore_source_wall_highlight(active_view, saved_highlight)
        try:
            if matched_count > 0:
                if tg.HasStarted():
                    tg.Assimilate()
            else:
                if tg.HasStarted():
                    tg.RollBack()
        except Exception:
            pass
        try:
            tg.Dispose()
        except Exception:
            pass
        uidoc.RefreshActiveView()

    if failed_count > 0:
        forms.alert(
            u"Đã match thành công: {} tường.\nKhông thể áp dụng đầy đủ cho: {} tường (kiểm tra ràng buộc cao độ hoặc khoá hình học).".format(
                matched_count, failed_count
            ),
            title="Match Wall",
        )


if __name__ == "__main__":
    main()
