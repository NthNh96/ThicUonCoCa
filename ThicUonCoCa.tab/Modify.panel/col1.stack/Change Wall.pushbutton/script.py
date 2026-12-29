# -*- coding: utf-8 -*-
"""Change Wall — Modeless WPF tool đổi nhanh Wall Type cho Basic Wall đang chọn (Revit 2024)."""
from __future__ import division, print_function, unicode_literals

__persistentengine__ = True

import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_SINGLETON_ATTR = "_THICUONCOCA_CHANGEWALL_ACTIVE_WIN"
_WINDOW_VERSION = 3
REQUIRED_TARGET_NAME_KEYWORD = u"内壁"

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Action, Int64
from System.Collections.Generic import List
from System.Diagnostics import Process
from System.Windows import (
    CornerRadius,
    FontWeights,
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    TextTrimming,
    Thickness,
    VerticalAlignment,
    Visibility,
)
from System.Windows.Controls import (
    Border,
    ColumnDefinition,
    Grid,
    Orientation,
    StackPanel,
    TextBlock,
)
from System.Windows.Input import Cursors, Key
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Media import ColorConverter, SolidColorBrush

from Autodesk.Revit import DB
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler

from pyrevit import forms, revit

try:
    _unicode = unicode
except NameError:
    _unicode = str

try:
    _unichr = unichr
except NameError:
    _unichr = chr


# ============================================================================
# CONSTANTS — WALL TAG PARAMETERS
# ============================================================================
PARAM_CORE = u"壁 構造体"
PARAM_SUB_OUT = u"壁 下地 外側"
PARAM_FIN_OUT = u"壁 仕上 外側"
PARAM_SUB_IN = u"壁 下地 内側"
PARAM_FIN_IN = u"壁 仕上 内側"
PARAM_GW = u"壁 GW文字"


# ============================================================================
# REVIT 2024 API & UNICODE HELPERS
# ============================================================================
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


def make_elem_id(id_val):
    return DB.ElementId(Int64(int(id_val)))


def is_invalid_id(elem_id):
    if elem_id is None:
        return True
    return elem_id == DB.ElementId.InvalidElementId or int(elem_id.Value) <= 0


def is_valid_elem(el):
    return el is not None and getattr(el, "IsValidObject", True)


def get_doc_identity(document):
    if not is_valid_elem(document):
        return u""
    try:
        p = to_unicode(document.PathName).strip()
        if p:
            return u"path:" + p.lower()
    except Exception:
        pass
    try:
        return u"title:{}:{}".format(
            to_unicode(document.Title), int(document.GetHashCode())
        )
    except Exception:
        return u""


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


def normalize_halfwidth(val):
    """Chuẩn hóa khoảng trắng full-width và ký tự ASCII full-width về half-width."""
    s = to_unicode(val)
    if not s:
        return u""
    chars = []
    for ch in s.strip():
        code = ord(ch)
        if code == 0x3000:
            chars.append(u" ")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(_unichr(code - 0xFEE0))
        elif ch in (
            u"\u2010",
            u"\u2011",
            u"\u2012",
            u"\u2013",
            u"\u2014",
            u"\u2015",
            u"\u2212",
        ):
            chars.append(u"-")
        else:
            chars.append(ch)
    return u" ".join(u"".join(chars).split())


def _normalize_param_name(name):
    return normalize_halfwidth(name)


def _extract_param_str(param):
    if param is None or not param.HasValue:
        return u""
    if param.StorageType == DB.StorageType.String:
        raw = param.AsString()
    else:
        raw = param.AsValueString()
        if not raw:
            raw = param.AsString()
    return normalize_halfwidth(raw) if raw else u""


def get_param_str(element, param_name):
    """Đọc giá trị chuỗi của Parameter theo tên (hỗ trợ cả khoảng trắng full/half-width)."""
    if not is_valid_elem(element):
        return u""

    try:
        params = element.GetParameters(param_name)
    except Exception:
        params = None

    if params:
        for p in params:
            val = _extract_param_str(p)
            if val:
                return val

    target_norm = _normalize_param_name(param_name)
    try:
        for p in element.Parameters:
            defn = p.Definition
            if defn is not None and _normalize_param_name(defn.Name) == target_norm:
                val = _extract_param_str(p)
                if val:
                    return val
    except Exception:
        pass

    return u""


def get_gw_param_str(element):
    """Đọc chữ trong parameter '壁 GW文字' (hoặc fallback parameter dạng chữ chứa 'GW')."""
    if not is_valid_elem(element):
        return u""

    has_exact_gw_def = False
    target_norm = _normalize_param_name(PARAM_GW)

    try:
        params = element.GetParameters(PARAM_GW)
        if params and len(params) > 0:
            has_exact_gw_def = True
            for p in params:
                val = _extract_param_str(p)
                if val:
                    return val
    except Exception:
        pass

    fallback_val = u""
    try:
        for p in element.Parameters:
            defn = p.Definition
            if defn is None:
                continue
            p_norm = _normalize_param_name(defn.Name)
            if p_norm == target_norm:
                has_exact_gw_def = True
                val = _extract_param_str(p)
                if val:
                    return val
            elif (
                not fallback_val
                and p.StorageType == DB.StorageType.String
                and u"gw" in p_norm.lower()
            ):
                val = _extract_param_str(p)
                if val:
                    fallback_val = val
    except Exception:
        pass

    if has_exact_gw_def:
        return u""
    return fallback_val


def build_wall_tag_text(core, sub_out, fin_out, sub_in, fin_in, gw_text):
    """Tạo chuỗi Tag tường: 'tag ngoài/tag trong + GW' (nếu có chữ trong parameter GW)."""
    out_parts = [x for x in (core, sub_out, fin_out) if x]
    in_parts = [x for x in (core, sub_in, fin_in) if x]

    tag_out = u" ".join(out_parts)
    tag_in = u" ".join(in_parts)

    if tag_out or tag_in:
        base_tag = u"{}/{}".format(tag_out, tag_in)
    else:
        base_tag = u""

    if gw_text:
        if base_tag:
            return u"{} + {}".format(base_tag, gw_text)
        return u"+ {}".format(gw_text)
    return base_tag


def extract_wall_type_tag(wall_type, wall_inst=None):
    """Trích xuất chuỗi Tag tường từ WallType (kèm fallback Instance Parameter nếu có)."""
    core = get_param_str(wall_type, PARAM_CORE)
    sub_out = get_param_str(wall_type, PARAM_SUB_OUT)
    fin_out = get_param_str(wall_type, PARAM_FIN_OUT)
    sub_in = get_param_str(wall_type, PARAM_SUB_IN)
    fin_in = get_param_str(wall_type, PARAM_FIN_IN)
    gw_text = get_gw_param_str(wall_type)

    if is_valid_elem(wall_inst):
        if not core:
            core = get_param_str(wall_inst, PARAM_CORE)
        if not sub_out:
            sub_out = get_param_str(wall_inst, PARAM_SUB_OUT)
        if not fin_out:
            fin_out = get_param_str(wall_inst, PARAM_FIN_OUT)
        if not sub_in:
            sub_in = get_param_str(wall_inst, PARAM_SUB_IN)
        if not fin_in:
            fin_in = get_param_str(wall_inst, PARAM_FIN_IN)
        if not gw_text:
            gw_text = get_gw_param_str(wall_inst)

    return build_wall_tag_text(core, sub_out, fin_out, sub_in, fin_in, gw_text)


def natural_sort_key(text):
    parts = re.split(r"(\d+)", to_unicode(text).lower())
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part), part))
        else:
            key.append((1, 0, part))
    return key


def normalize_search_query(text):
    return normalize_halfwidth(text).lower()


def matches_wall_search(item_dict, q_norm, q_compact, q_tokens):
    if not q_norm:
        return True
    if q_norm in item_dict["search_norm"]:
        return True
    if q_compact and q_compact in item_dict["search_compact"]:
        return True
    if len(q_tokens) >= 2:
        # Chỉ tách từ khóa rời khi không phải dãy chữ cái đơn (ví dụ tránh 'L C C' khớp nhầm 'L D A/L C A')
        all_single_ascii = all(
            len(tok) == 1 and ord(tok[0]) < 128 for tok in q_tokens
        )
        if not all_single_ascii:
            s_norm = item_dict["search_norm"]
            s_comp = item_dict["search_compact"]
            return all(
                (tok in s_norm) or (tok in s_comp) for tok in q_tokens
            )
    return False


# ============================================================================
# BASIC WALL VALIDATION & SNAPSHOT BUILDER
# ============================================================================
def is_basic_wall_instance(elem, document):
    if not isinstance(elem, DB.Wall) or not is_valid_elem(elem):
        return False
    try:
        if elem.IsStackedWall or elem.IsStackedWallMember:
            return False
    except Exception:
        pass
    try:
        wt = getattr(elem, "WallType", None)
        if not is_valid_elem(wt) and is_valid_elem(document):
            wt = document.GetElement(elem.GetTypeId())
        return is_valid_elem(wt) and wt.Kind == DB.WallKind.Basic
    except Exception:
        return False


def make_wall_item_dict(type_id_val, type_name, tag_text, count=0):
    t_name = to_unicode(type_name).strip()
    t_tag = to_unicode(tag_text).strip()
    tag_norm = normalize_search_query(t_tag)
    name_norm = normalize_search_query(t_name)
    return {
        "type_id": int(type_id_val),
        "type_name": t_name,
        "tag_text": t_tag,
        "display_tag": t_tag if t_tag else u"—",
        "count": int(count),
        "search_norm": u"{}  {}".format(tag_norm, name_norm),
        "search_compact": u"{}|{}".format(
            tag_norm.replace(u" ", u""), name_norm.replace(u" ", u"")
        ),
    }


def collect_project_basic_wall_types(document):
    """Thu thập các Basic Wall Type có tên chứa '内壁' trong dự án."""
    result = []
    if not is_valid_elem(document):
        return result

    collector = DB.FilteredElementCollector(document).OfClass(DB.WallType)
    for wt in collector:
        if not is_valid_elem(wt):
            continue
        try:
            if wt.Kind != DB.WallKind.Basic:
                continue
        except Exception:
            continue

        tname = get_elem_name(wt)
        if REQUIRED_TARGET_NAME_KEYWORD not in tname:
            continue

        tid = get_id_val(wt.Id)
        ttag = extract_wall_type_tag(wt)
        result.append(make_wall_item_dict(tid, tname, ttag))

    result.sort(key=lambda x: natural_sort_key(x["type_name"]))
    return result


def collect_selection_snapshot(document, sel_element_ids):
    """Đọc danh sách tường Basic Wall đang được chọn trên Revit."""
    basic_wall_ids = []
    non_basic_wall_count = 0
    other_elem_count = 0

    grouped_by_key = {}
    ordered_keys = []

    if is_valid_elem(document) and sel_element_ids is not None:
        for eid in sel_element_ids:
            el = document.GetElement(eid)
            if not is_valid_elem(el):
                continue
            if isinstance(el, DB.Wall):
                if is_basic_wall_instance(el, document):
                    wid = get_id_val(el.Id)
                    basic_wall_ids.append(wid)

                    wt = getattr(el, "WallType", None)
                    if not is_valid_elem(wt):
                        wt = document.GetElement(el.GetTypeId())
                    tid = get_id_val(wt.Id)
                    tname = get_elem_name(wt)
                    ttag = extract_wall_type_tag(wt, wall_inst=el)

                    gkey = (tid, ttag)
                    if gkey not in grouped_by_key:
                        grouped_by_key[gkey] = {
                            "type_id": tid,
                            "type_name": tname,
                            "tag_text": ttag,
                            "count": 1,
                        }
                        ordered_keys.append(gkey)
                    else:
                        grouped_by_key[gkey]["count"] += 1
                else:
                    non_basic_wall_count += 1
            else:
                other_elem_count += 1

    selected_rows = []
    selected_type_ids = set()
    for gkey in ordered_keys:
        info = grouped_by_key[gkey]
        selected_type_ids.add(info["type_id"])
        selected_rows.append(
            make_wall_item_dict(
                info["type_id"],
                info["type_name"],
                info["tag_text"],
                count=info["count"],
            )
        )

    return {
        "basic_wall_ids": basic_wall_ids,
        "selected_rows": selected_rows,
        "selected_type_ids": selected_type_ids,
        "non_basic_wall_count": non_basic_wall_count,
        "other_elem_count": other_elem_count,
    }


def build_full_snapshot(document, sel_element_ids):
    return {
        "doc_key": get_doc_identity(document),
        "all_types": collect_project_basic_wall_types(document),
        "selection": collect_selection_snapshot(document, sel_element_ids),
    }


# ============================================================================
# WPF BRUSHES (PALETTE C — MAGENTA & MONSTERA TEAL)
# ============================================================================
def make_brush(hex_str):
    color = ColorConverter.ConvertFromString(hex_str)
    brush = SolidColorBrush(color)
    if brush.CanFreeze:
        brush.Freeze()
    return brush


BRUSH_WHITE = make_brush("#FFFFFF")
BRUSH_ROW_ALT = make_brush("#F8FAFC")
BRUSH_ROW_SELECTED_BG = make_brush("#FCE3EE")
BRUSH_CURRENT_WALL_BG = make_brush("#FFF7FA")
BRUSH_GRID_LINE = make_brush("#E2E8F0")
BRUSH_ACCENT_PINK = make_brush("#E11D74")
BRUSH_ACCENT_DARK_PINK = make_brush("#B80D57")
BRUSH_ACCENT_TEAL = make_brush("#1B6E5E")
BRUSH_TEXT_MAIN = make_brush("#0F172A")
BRUSH_TEXT_TAG = make_brush("#177A66")
BRUSH_TEXT_SUB = make_brush("#64748B")
BRUSH_TEXT_MUTED = make_brush("#94A3B8")

BRUSH_BADGE_ACTIVE_BG = make_brush("#FCE3EE")
BRUSH_BADGE_ACTIVE_FG = make_brush("#B80D57")
BRUSH_BADGE_IDLE_BG = make_brush("#F1F5F9")
BRUSH_BADGE_IDLE_FG = make_brush("#64748B")
BRUSH_COUNT_PILL_BG = make_brush("#E6F7F2")
BRUSH_COUNT_PILL_FG = make_brush("#1B6E5E")

BRUSH_STATUS_INFO = make_brush("#475569")
BRUSH_STATUS_OK = make_brush("#1B6E5E")
BRUSH_STATUS_WARN = make_brush("#B80D57")


# ============================================================================
# EXTERNAL EVENT HANDLER FOR MODELESS OPERATIONS
# ============================================================================
class ChangeWallEventHandler(IExternalEventHandler):
    def __init__(self):
        self.window = None
        self.action = None
        self.payload = None

    def request(self, action, payload=None):
        self.action = action
        self.payload = payload

    def Execute(self, uiapp):
        if self.window is None or self.action is None:
            return
        act = self.action
        data = self.payload
        self.action = None
        self.payload = None

        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or uidoc.Document is None:
            return
        doc = uidoc.Document

        try:
            if act == "refresh":
                self.window.execute_refresh_in_revit(uidoc, doc)
            elif act == "change_wall":
                self.window.execute_change_wall_in_revit(uidoc, doc, data)
        except Exception as ex:
            self.window.set_status(
                u"Lỗi thực thi Revit API: {}".format(to_unicode(ex)),
                level="warn",
            )

    def GetName(self):
        return "ThicUonCoCa_ChangeWallExternalEventHandler"


# ============================================================================
# MODELESS WPF WINDOW — CHANGE WALL
# ============================================================================
class ChangeWallWindow(forms.WPFWindow):
    def __init__(self, xaml_path, handler, ext_event, uiapp, init_snapshot):
        super(ChangeWallWindow, self).__init__(xaml_path)
        self._window_version = _WINDOW_VERSION
        self.handler = handler
        self.ext_event = ext_event
        self.uiapp = uiapp
        self.handler.window = self

        self.doc_key = u""
        self.all_types = []
        self.all_type_id_set = set()
        self.selected_wall_ids = []
        self.selected_rows = []
        self.selected_type_ids = set()
        self.non_basic_wall_count = 0
        self.other_elem_count = 0

        self.active_target_type_id = None
        self.preferred_target_type_id = None
        self._other_row_refs = {}  # type_id -> {"border": Border, "item": dict}
        self._visible_target_ids = []

        self._selection_hooked = False
        self._doc_changed_hooked = False
        self._view_activated_hooked = False

        self._set_revit_owner()
        self._wire_ui_events()
        self._hook_revit_events()

        self.apply_full_snapshot(init_snapshot)

    def _set_revit_owner(self):
        try:
            helper = WindowInteropHelper(self)
            helper.Owner = Process.GetCurrentProcess().MainWindowHandle
        except Exception:
            pass

    def _wire_ui_events(self):
        self.tb_search.TextChanged += self._on_search_text_changed
        self.tb_search.PreviewKeyDown += self._on_search_preview_keydown
        self.btn_clear_search.Click += self._on_clear_search_click
        self.btn_refresh.Click += self._on_refresh_click
        self.btn_change.Click += self._on_change_click
        self.btn_close.Click += self._on_close_click
        self.Closed += self._on_window_closed

    def _hook_revit_events(self):
        if self.uiapp is None:
            return
        try:
            self.uiapp.SelectionChanged += self._on_revit_selection_changed
            self._selection_hooked = True
        except Exception:
            self._selection_hooked = False

        try:
            self.uiapp.ViewActivated += self._on_revit_view_activated
            self._view_activated_hooked = True
        except Exception:
            self._view_activated_hooked = False

        try:
            self.uiapp.Application.DocumentChanged += self._on_revit_document_changed
            self._doc_changed_hooked = True
        except Exception:
            self._doc_changed_hooked = False

    def _unhook_revit_events(self):
        if self.uiapp is None:
            return
        if self._selection_hooked:
            try:
                self.uiapp.SelectionChanged -= self._on_revit_selection_changed
            except Exception:
                pass
            self._selection_hooked = False

        if self._view_activated_hooked:
            try:
                self.uiapp.ViewActivated -= self._on_revit_view_activated
            except Exception:
                pass
            self._view_activated_hooked = False

        if self._doc_changed_hooked:
            try:
                self.uiapp.Application.DocumentChanged -= self._on_revit_document_changed
            except Exception:
                pass
            self._doc_changed_hooked = False

    # ------------------------------------------------------------------------
    # LIVE REVIT EVENT CALLBACKS
    # ------------------------------------------------------------------------
    def _on_revit_selection_changed(self, sender, args):
        try:
            doc = args.GetDocument()
            sel_ids = args.GetSelectedElements()
            if not is_valid_elem(doc):
                return
            dk = get_doc_identity(doc)
            if dk != self.doc_key:
                snap = build_full_snapshot(doc, sel_ids)
                def _apply_full():
                    self.apply_full_snapshot(snap)
                self.Dispatcher.BeginInvoke(Action(_apply_full))
            else:
                sel_snap = collect_selection_snapshot(doc, sel_ids)
                def _apply_sel():
                    self.apply_selection_snapshot(sel_snap)
                self.Dispatcher.BeginInvoke(Action(_apply_sel))
        except Exception:
            pass

    def _on_revit_view_activated(self, sender, args):
        try:
            doc = getattr(args, "CurrentActiveView", None)
            doc = doc.Document if is_valid_elem(doc) else None
            if not is_valid_elem(doc):
                return
            if getattr(doc, "IsFamilyDocument", False):
                return
            dk = get_doc_identity(doc)
            if dk != self.doc_key:
                uidoc = self.uiapp.ActiveUIDocument if self.uiapp else None
                sel_ids = (
                    uidoc.Selection.GetElementIds() if uidoc is not None else []
                )
                snap = build_full_snapshot(doc, sel_ids)
                def _apply_view_doc():
                    self.apply_full_snapshot(snap)
                self.Dispatcher.BeginInvoke(Action(_apply_view_doc))
        except Exception:
            pass

    def _on_revit_document_changed(self, sender, args):
        try:
            doc = args.GetDocument()
            if not is_valid_elem(doc):
                return
            if get_doc_identity(doc) != self.doc_key:
                return

            relevant = False
            sel_set = set(self.selected_wall_ids)

            for eid in args.GetDeletedElementIds():
                iv = get_id_val(eid)
                if iv in self.all_type_id_set or iv in sel_set:
                    relevant = True
                    break

            if not relevant:
                for eid in args.GetAddedElementIds():
                    el = doc.GetElement(eid)
                    if isinstance(el, DB.WallType):
                        relevant = True
                        break

            if not relevant:
                for eid in args.GetModifiedElementIds():
                    iv = get_id_val(eid)
                    if iv in self.all_type_id_set or iv in sel_set:
                        relevant = True
                        break
                    el = doc.GetElement(eid)
                    if isinstance(el, DB.WallType):
                        relevant = True
                        break

            if relevant:
                uidoc = self.uiapp.ActiveUIDocument if self.uiapp else None
                sel_ids = (
                    uidoc.Selection.GetElementIds() if uidoc is not None else []
                )
                snap = build_full_snapshot(doc, sel_ids)
                def _apply_doc_chg():
                    self.apply_full_snapshot(snap, keep_status=True)
                self.Dispatcher.BeginInvoke(Action(_apply_doc_chg))
        except Exception:
            pass

    # ------------------------------------------------------------------------
    # SNAPSHOT APPLICATION & UI RENDERING
    # ------------------------------------------------------------------------
    def apply_full_snapshot(self, snapshot, keep_status=False):
        if not snapshot:
            return
        self.doc_key = snapshot.get("doc_key", u"")
        self.all_types = snapshot.get("all_types", [])
        self.all_type_id_set = set(item["type_id"] for item in self.all_types)

        self._build_other_wall_row_controls()
        self.apply_selection_snapshot(
            snapshot.get("selection", {}), keep_status=keep_status
        )

    def apply_selection_snapshot(self, sel_snap, keep_status=False):
        if not sel_snap:
            sel_snap = {}
        self.selected_wall_ids = list(sel_snap.get("basic_wall_ids", []))
        self.selected_rows = list(sel_snap.get("selected_rows", []))
        self.selected_type_ids = set(sel_snap.get("selected_type_ids", set()))
        self.non_basic_wall_count = int(sel_snap.get("non_basic_wall_count", 0))
        self.other_elem_count = int(sel_snap.get("other_elem_count", 0))

        self._render_selected_walls_table()
        self._refresh_other_walls_visibility()
        self._update_action_state(keep_status=keep_status)

    def _create_two_col_row_grid(self, tag_str, name_str, is_tag_empty=False, count_badge=0):
        grid = Grid()
        c0 = ColumnDefinition()
        c0.Width = GridLength(0.95, GridUnitType.Star)
        c1 = ColumnDefinition()
        c1.Width = GridLength(1.0, GridUnitType.Pixel)
        c2 = ColumnDefinition()
        c2.Width = GridLength(1.25, GridUnitType.Star)
        grid.ColumnDefinitions.Add(c0)
        grid.ColumnDefinitions.Add(c1)
        grid.ColumnDefinitions.Add(c2)

        tb_tag = TextBlock()
        tb_tag.Text = tag_str
        tb_tag.Margin = Thickness(10, 7, 8, 7)
        tb_tag.VerticalAlignment = VerticalAlignment.Center
        tb_tag.TextTrimming = TextTrimming.CharacterEllipsis
        tb_tag.FontSize = 12.2
        if is_tag_empty:
            tb_tag.Foreground = BRUSH_TEXT_MUTED
        else:
            tb_tag.Foreground = BRUSH_TEXT_TAG
            tb_tag.FontWeight = FontWeights.SemiBold
        Grid.SetColumn(tb_tag, 0)
        grid.Children.Add(tb_tag)

        vline = Border()
        vline.Background = BRUSH_GRID_LINE
        Grid.SetColumn(vline, 1)
        grid.Children.Add(vline)

        if count_badge > 1:
            right_grid = Grid()
            rc0 = ColumnDefinition()
            rc0.Width = GridLength(1.0, GridUnitType.Star)
            rc1 = ColumnDefinition()
            rc1.Width = GridLength.Auto
            right_grid.ColumnDefinitions.Add(rc0)
            right_grid.ColumnDefinitions.Add(rc1)

            tb_name = TextBlock()
            tb_name.Text = name_str
            tb_name.Margin = Thickness(10, 7, 6, 7)
            tb_name.VerticalAlignment = VerticalAlignment.Center
            tb_name.TextTrimming = TextTrimming.CharacterEllipsis
            tb_name.Foreground = BRUSH_TEXT_MAIN
            tb_name.FontWeight = FontWeights.SemiBold
            tb_name.FontSize = 12.2
            Grid.SetColumn(tb_name, 0)
            right_grid.Children.Add(tb_name)

            pill = Border()
            pill.Background = BRUSH_COUNT_PILL_BG
            pill.CornerRadius = CornerRadius(3)
            pill.Padding = Thickness(6, 1, 6, 1)
            pill.Margin = Thickness(0, 0, 8, 0)
            pill.VerticalAlignment = VerticalAlignment.Center
            pill_tb = TextBlock()
            pill_tb.Text = u"×{}".format(count_badge)
            pill_tb.FontSize = 11
            pill_tb.FontWeight = FontWeights.Bold
            pill_tb.Foreground = BRUSH_COUNT_PILL_FG
            pill.Child = pill_tb
            Grid.SetColumn(pill, 1)
            right_grid.Children.Add(pill)

            Grid.SetColumn(right_grid, 2)
            grid.Children.Add(right_grid)
        else:
            tb_name = TextBlock()
            tb_name.Text = name_str
            tb_name.Margin = Thickness(10, 7, 8, 7)
            tb_name.VerticalAlignment = VerticalAlignment.Center
            tb_name.TextTrimming = TextTrimming.CharacterEllipsis
            tb_name.Foreground = BRUSH_TEXT_MAIN
            tb_name.FontSize = 12.2
            Grid.SetColumn(tb_name, 2)
            grid.Children.Add(tb_name)

        return grid

    def _render_selected_walls_table(self):
        self.sp_selected_walls.Children.Clear()
        n_walls = len(self.selected_wall_ids)

        if n_walls > 0:
            self.bd_selected_badge.Background = BRUSH_BADGE_ACTIVE_BG
            self.txt_selected_count.Foreground = BRUSH_BADGE_ACTIVE_FG
            if len(self.selected_type_ids) > 1:
                self.txt_selected_count.Text = u"{} tường • {} loại".format(
                    n_walls, len(self.selected_type_ids)
                )
            else:
                self.txt_selected_count.Text = u"{} tường".format(n_walls)

            total_rows = len(self.selected_rows)
            for idx, item in enumerate(self.selected_rows):
                row_bd = Border()
                row_bd.Background = (
                    BRUSH_CURRENT_WALL_BG if idx % 2 == 0 else BRUSH_WHITE
                )
                row_bd.BorderBrush = BRUSH_GRID_LINE
                row_bd.BorderThickness = Thickness(
                    0, 0, 0, 1 if idx < total_rows - 1 else 0
                )
                row_bd.ToolTip = u"Tag tường: {}\nTên tường: {}\nSố lượng đang chọn: {} tường".format(
                    item["display_tag"], item["type_name"], item["count"]
                )
                row_bd.Child = self._create_two_col_row_grid(
                    item["display_tag"],
                    item["type_name"],
                    is_tag_empty=(not item["tag_text"]),
                    count_badge=item["count"],
                )
                self.sp_selected_walls.Children.Add(row_bd)
            return

        # Không có Basic Wall nào được chọn
        self.bd_selected_badge.Background = BRUSH_BADGE_IDLE_BG
        self.txt_selected_count.Foreground = BRUSH_BADGE_IDLE_FG
        self.txt_selected_count.Text = u"0 tường"

        empty_bd = Border()
        empty_bd.Padding = Thickness(12, 11, 12, 11)
        empty_tb = TextBlock()
        if self.non_basic_wall_count > 0:
            empty_tb.Text = (
                u"Tường đang chọn không phải Basic Wall "
                u"(tool chỉ áp dụng cho Basic Wall)."
            )
            empty_tb.Foreground = BRUSH_ACCENT_DARK_PINK
            empty_tb.FontWeight = FontWeights.SemiBold
        else:
            empty_tb.Text = (
                u"Chưa chọn Basic Wall nào — Hãy click chọn tường trực tiếp trên Revit."
            )
            empty_tb.Foreground = BRUSH_TEXT_SUB
        empty_tb.FontSize = 11.8
        empty_bd.Child = empty_tb
        self.sp_selected_walls.Children.Add(empty_bd)

    def _build_other_wall_row_controls(self):
        self.sp_other_walls.Children.Clear()
        self._other_row_refs = {}

        for item in self.all_types:
            tid = item["type_id"]
            row_bd = Border()
            row_bd.Cursor = Cursors.Hand
            row_bd.BorderBrush = BRUSH_GRID_LINE
            row_bd.BorderThickness = Thickness(0, 0, 0, 1)
            row_bd.Tag = tid
            row_bd.ToolTip = u"Tag tường: {}\nTên tường: {}".format(
                item["display_tag"], item["type_name"]
            )
            row_bd.Child = self._create_two_col_row_grid(
                item["display_tag"],
                item["type_name"],
                is_tag_empty=(not item["tag_text"]),
            )
            row_bd.MouseLeftButtonDown += self._on_target_row_mouse_down
            self.sp_other_walls.Children.Add(row_bd)
            self._other_row_refs[tid] = {
                "border": row_bd,
                "item": item,
            }

        # Placeholder khi tìm kiếm không có kết quả
        self._empty_other_bd = Border()
        self._empty_other_bd.Padding = Thickness(14, 24, 14, 24)
        self._empty_other_bd.Visibility = Visibility.Collapsed
        self._empty_other_tb = TextBlock()
        self._empty_other_tb.Foreground = BRUSH_TEXT_SUB
        self._empty_other_tb.FontSize = 12
        self._empty_other_tb.HorizontalAlignment = HorizontalAlignment.Center
        self._empty_other_bd.Child = self._empty_other_tb
        self.sp_other_walls.Children.Add(self._empty_other_bd)

    def _refresh_other_walls_visibility(self):
        raw_q = to_unicode(self.tb_search.Text)
        self.txt_search_hint.Visibility = (
            Visibility.Collapsed if raw_q else Visibility.Visible
        )

        q_norm = normalize_search_query(raw_q)
        q_compact = q_norm.replace(u" ", u"")
        q_tokens = [tok for tok in q_norm.split(u" ") if tok]

        # Nếu đang chọn đúng 1 loại Basic Wall duy nhất, ẩn chính loại đó khỏi "Tường khác trong project"
        excluded_tid = None
        if len(self.selected_type_ids) == 1:
            excluded_tid = next(iter(self.selected_type_ids))

        total_other = 0
        visible_ids = []

        for item in self.all_types:
            tid = item["type_id"]
            ref = self._other_row_refs.get(tid)
            if ref is None:
                continue
            bd = ref["border"]

            if excluded_tid is not None and tid == excluded_tid:
                bd.Visibility = Visibility.Collapsed
                continue

            total_other += 1
            if matches_wall_search(item, q_norm, q_compact, q_tokens):
                bd.Visibility = Visibility.Visible
                visible_ids.append(tid)
            else:
                bd.Visibility = Visibility.Collapsed

        self._visible_target_ids = visible_ids

        if q_norm:
            self.txt_other_count.Text = u"{} / {} loại tường".format(
                len(visible_ids), total_other
            )
        else:
            self.txt_other_count.Text = u"{} loại tường".format(total_other)

        # Khôi phục loại tường đích ưu tiên hoặc tự động chọn dòng đầu khi đang gõ tìm kiếm
        visible_set = set(visible_ids)
        if (
            self.preferred_target_type_id is not None
            and self.preferred_target_type_id in visible_set
        ):
            self.active_target_type_id = self.preferred_target_type_id
        elif self.active_target_type_id not in visible_set:
            if q_norm and visible_ids:
                self.active_target_type_id = visible_ids[0]
            else:
                self.active_target_type_id = None

        self._apply_other_rows_visuals()

        if not visible_ids:
            if total_other == 0:
                self._empty_other_tb.Text = (
                    u'Dự án chưa có loại Basic Wall khác có tên chứa "{}".'.format(
                        REQUIRED_TARGET_NAME_KEYWORD
                    )
                )
            else:
                self._empty_other_tb.Text = (
                    u'Không tìm thấy tường "{}" nào khớp từ khóa "{}".'.format(
                        REQUIRED_TARGET_NAME_KEYWORD, raw_q.strip()
                    )
                )
            self._empty_other_bd.Visibility = Visibility.Visible
        else:
            self._empty_other_bd.Visibility = Visibility.Collapsed

    def _apply_other_rows_visuals(self):
        for vis_idx, tid in enumerate(self._visible_target_ids):
            ref = self._other_row_refs.get(tid)
            if ref is None:
                continue
            bd = ref["border"]
            if tid == self.active_target_type_id:
                bd.Background = BRUSH_ROW_SELECTED_BG
                bd.BorderBrush = BRUSH_ACCENT_PINK
                bd.BorderThickness = Thickness(3.5, 0, 0, 1)
            else:
                bd.Background = BRUSH_WHITE if vis_idx % 2 == 0 else BRUSH_ROW_ALT
                bd.BorderBrush = BRUSH_GRID_LINE
                bd.BorderThickness = Thickness(0, 0, 0, 1)

    def _select_target_type(self, type_id_val, bring_into_view=False):
        self.active_target_type_id = type_id_val
        self.preferred_target_type_id = type_id_val
        self._apply_other_rows_visuals()
        if bring_into_view and type_id_val is not None:
            ref = self._other_row_refs.get(type_id_val)
            if ref is not None:
                try:
                    ref["border"].BringIntoView()
                except Exception:
                    pass
        self._update_action_state(keep_status=False)

    def set_status(self, message, level="info", prefix=None, line2=None):
        if level == "ok":
            fg = BRUSH_STATUS_OK
            fw = FontWeights.SemiBold
        elif level == "warn":
            fg = BRUSH_STATUS_WARN
            fw = FontWeights.SemiBold
        else:
            fg = BRUSH_STATUS_INFO
            fw = FontWeights.Normal

        if prefix:
            self.txt_status_prefix.Text = to_unicode(prefix)
            self.txt_status_prefix.Foreground = fg
            self.txt_status_prefix.FontWeight = fw
            self.txt_status_prefix.Visibility = Visibility.Visible
        else:
            self.txt_status_prefix.Text = u""
            self.txt_status_prefix.Visibility = Visibility.Collapsed

        self.txt_status.Text = to_unicode(message)
        self.txt_status.Foreground = fg
        self.txt_status.FontWeight = fw

        if line2:
            self.txt_status_line2.Text = to_unicode(line2)
            self.txt_status_line2.Foreground = fg
            self.txt_status_line2.FontWeight = fw
            self.txt_status_line2.Visibility = Visibility.Visible
        else:
            self.txt_status_line2.Text = u""
            self.txt_status_line2.Visibility = Visibility.Collapsed

    def _update_action_state(self, keep_status=False):
        can_change = (
            len(self.selected_wall_ids) > 0
            and self.active_target_type_id is not None
            and self.active_target_type_id in set(self._visible_target_ids)
        )
        self.btn_change.IsEnabled = can_change
        self.btn_change.Opacity = 1.0 if can_change else 0.55

        if keep_status:
            return

        if len(self.selected_wall_ids) == 0:
            if self.non_basic_wall_count > 0:
                self.set_status(
                    u"Chỉ hỗ trợ Basic Wall (đang bỏ qua {} tường không phải Basic Wall).".format(
                        self.non_basic_wall_count
                    ),
                    level="warn",
                )
            else:
                self.set_status(
                    u"Hãy chọn 1 hoặc nhiều tường Basic Wall trên Revit.",
                    level="info",
                )
        elif self.active_target_type_id is None:
            self.set_status(
                u"Chọn loại tường đích ở bảng 'Tường khác trong project' để đổi.",
                level="info",
            )
        else:
            ref = self._other_row_refs.get(self.active_target_type_id)
            target_item = ref["item"] if ref is not None else None
            target_tag = target_item["display_tag"] if target_item else u"—"
            target_name = target_item["type_name"] if target_item else u""

            src_tags = []
            seen_tags = set()
            src_names = []
            seen_names = set()
            for r in self.selected_rows:
                stag = r["display_tag"]
                if stag not in seen_tags:
                    seen_tags.add(stag)
                    src_tags.append(stag)
                sname = r["type_name"]
                if sname not in seen_names:
                    seen_names.add(sname)
                    src_names.append(sname)

            src_tag_label = u", ".join(src_tags) if src_tags else u"—"
            src_name_label = u", ".join(src_names) if src_names else u"Basic Wall"
            self.set_status(
                u"{} -> {}".format(src_tag_label, target_tag),
                level="info",
                prefix=u"Đổi",
                line2=u"{} -> {}".format(src_name_label, target_name),
            )

    # ------------------------------------------------------------------------
    # UI INTERACTION HANDLERS
    # ------------------------------------------------------------------------
    def _on_target_row_mouse_down(self, sender, args):
        try:
            tid = int(sender.Tag)
            self._select_target_type(tid, bring_into_view=False)
        except Exception:
            pass

    def _on_search_text_changed(self, sender, args):
        self._refresh_other_walls_visibility()
        self._update_action_state(keep_status=False)

    def _on_search_preview_keydown(self, sender, args):
        if args.Key == Key.Escape:
            if to_unicode(self.tb_search.Text):
                self.tb_search.Text = u""
                args.Handled = True
            return

        if args.Key in (Key.Down, Key.Up):
            if not self._visible_target_ids:
                return
            args.Handled = True
            if self.active_target_type_id not in self._visible_target_ids:
                next_id = (
                    self._visible_target_ids[0]
                    if args.Key == Key.Down
                    else self._visible_target_ids[-1]
                )
            else:
                cur_idx = self._visible_target_ids.index(
                    self.active_target_type_id
                )
                step = 1 if args.Key == Key.Down else -1
                new_idx = max(
                    0, min(len(self._visible_target_ids) - 1, cur_idx + step)
                )
                next_id = self._visible_target_ids[new_idx]
            self._select_target_type(next_id, bring_into_view=True)
            return

        if args.Key == Key.Enter:
            if self.btn_change.IsEnabled:
                args.Handled = True
                self._trigger_change_wall()

    def _on_clear_search_click(self, sender, args):
        self.tb_search.Text = u""
        self.tb_search.Focus()

    def _on_refresh_click(self, sender, args):
        self.request_refresh()

    def request_refresh(self):
        self.handler.request("refresh")
        self.ext_event.Raise()

    def _on_change_click(self, sender, args):
        self._trigger_change_wall()

    def _trigger_change_wall(self):
        if not self.selected_wall_ids or self.active_target_type_id is None:
            return
        payload = {
            "target_type_id": int(self.active_target_type_id),
            "wall_ids": list(self.selected_wall_ids),
        }
        self.handler.request("change_wall", payload)
        self.ext_event.Raise()

    def _on_close_click(self, sender, args):
        self.Close()

    def _on_window_closed(self, sender, args):
        self._unhook_revit_events()
        if getattr(sys, _SINGLETON_ATTR, None) is self:
            setattr(sys, _SINGLETON_ATTR, None)
        try:
            self.handler.window = None
            if self.ext_event is not None:
                self.ext_event.Dispose()
        except Exception:
            pass

    # ------------------------------------------------------------------------
    # REVIT API EXECUTION (INSIDE EXTERNAL EVENT)
    # ------------------------------------------------------------------------
    def execute_refresh_in_revit(self, uidoc, doc):
        sel_ids = uidoc.Selection.GetElementIds()
        snap = build_full_snapshot(doc, sel_ids)
        self.apply_full_snapshot(snap)

    def execute_change_wall_in_revit(self, uidoc, doc, payload):
        if not payload:
            return
        target_tid = int(payload.get("target_type_id", -1))
        if target_tid < 0:
            return

        target_eid = make_elem_id(target_tid)
        target_wt = doc.GetElement(target_eid)
        if not isinstance(target_wt, DB.WallType) or not is_valid_elem(target_wt):
            self.set_status(
                u"Không tìm thấy Wall Type đích trong dự án.", level="warn"
            )
            self.execute_refresh_in_revit(uidoc, doc)
            return

        if target_wt.Kind != DB.WallKind.Basic:
            self.set_status(
                u"Loại tường đích không phải là Basic Wall.", level="warn"
            )
            return

        target_name = get_elem_name(target_wt)
        target_raw_tag = extract_wall_type_tag(target_wt)
        target_display_tag = target_raw_tag if target_raw_tag else u"—"

        # Lấy danh sách Basic Wall đang chọn thực tế trên Revit (fallback sang danh sách đang theo dõi)
        live_sel_ids = list(uidoc.Selection.GetElementIds())
        target_walls = []
        seen_ids = set()

        for eid in live_sel_ids:
            el = doc.GetElement(eid)
            if is_basic_wall_instance(el, doc):
                iv = get_id_val(el.Id)
                if iv not in seen_ids:
                    seen_ids.add(iv)
                    target_walls.append(el)

        if not target_walls:
            for wid in payload.get("wall_ids", []):
                el = doc.GetElement(make_elem_id(wid))
                if is_basic_wall_instance(el, doc):
                    iv = get_id_val(el.Id)
                    if iv not in seen_ids:
                        seen_ids.add(iv)
                        target_walls.append(el)

        if not target_walls:
            self.set_status(
                u"Không có tường Basic Wall hợp lệ nào đang được chọn để đổi.",
                level="warn",
            )
            self.execute_refresh_in_revit(uidoc, doc)
            return

        changed_count = 0
        unchanged_count = 0
        in_group_count = 0
        error_messages = []
        old_type_tags = []
        seen_old_tags = set()
        old_type_names = []
        seen_old_names = set()
        kept_ids = List[DB.ElementId]()

        t = DB.Transaction(doc, u"Change Wall Type")
        t.Start()
        try:
            for wall in target_walls:
                kept_ids.Add(wall.Id)
                cur_tid = get_id_val(wall.GetTypeId())
                if cur_tid == target_tid:
                    unchanged_count += 1
                    continue

                if not is_invalid_id(wall.GroupId):
                    in_group_count += 1
                    continue

                old_wt = doc.GetElement(wall.GetTypeId())
                old_name = get_elem_name(old_wt) if is_valid_elem(old_wt) else u""
                old_raw_tag = (
                    extract_wall_type_tag(old_wt, wall_inst=wall)
                    if is_valid_elem(old_wt)
                    else u""
                )
                old_disp_tag = old_raw_tag if old_raw_tag else u"—"

                try:
                    if not wall.IsValidType(target_eid):
                        error_messages.append(u"Type đích không hợp lệ cho tường này")
                        continue
                    wall.ChangeTypeId(target_eid)
                    changed_count += 1
                    if old_disp_tag not in seen_old_tags:
                        seen_old_tags.add(old_disp_tag)
                        old_type_tags.append(old_disp_tag)
                    if old_name and old_name not in seen_old_names:
                        seen_old_names.add(old_name)
                        old_type_names.append(old_name)
                except Exception as wall_ex:
                    error_messages.append(to_unicode(wall_ex))

            if changed_count > 0:
                t.Commit()
            else:
                t.RollBack()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            self.set_status(
                u"Không thể đổi loại tường: {}".format(to_unicode(ex)),
                level="warn",
            )
            return

        # Giữ nguyên vùng chọn trên Revit và làm mới hiển thị
        try:
            if kept_ids.Count > 0:
                uidoc.Selection.SetElementIds(kept_ids)
            uidoc.RefreshActiveView()
        except Exception:
            pass

        snap = build_full_snapshot(doc, uidoc.Selection.GetElementIds())
        self.apply_full_snapshot(snap, keep_status=True)

        if changed_count > 0:
            src_tag_label = u", ".join(old_type_tags) if old_type_tags else u"—"
            src_name_label = u", ".join(old_type_names) if old_type_names else u"Basic Wall"
            line1 = u"{} -> {}".format(src_tag_label, target_display_tag)
            line2 = u"{} -> {}".format(src_name_label, target_name)
            if in_group_count > 0:
                line2 += u" (bỏ qua {} tường trong Group)".format(in_group_count)
            elif error_messages:
                line2 += u" (bỏ qua {} tường lỗi)".format(len(error_messages))
            self.set_status(
                line1,
                level="ok",
                prefix=u"✓ Đã đổi",
                line2=line2,
            )
        elif in_group_count > 0 and not error_messages:
            self.set_status(
                u"Không đổi được {} tường do đang nằm trong Model Group.".format(
                    in_group_count
                ),
                level="warn",
            )
        elif error_messages:
            self.set_status(
                u"Không đổi được tường: {}".format(error_messages[0]),
                level="warn",
            )
        elif unchanged_count > 0:
            self.set_status(
                u'Tường đang chọn đã là loại "{}" từ trước.'.format(target_name),
                level="info",
            )


# ============================================================================
# ENTRY POINT
# ============================================================================
def _get_uiapp():
    try:
        app = getattr(revit.HOST_APP, "uiapp", None)
        if app is not None:
            return app
    except Exception:
        pass
    try:
        return __revit__
    except Exception:
        return None


def main():
    uidoc = revit.uidoc
    doc = revit.doc
    if uidoc is None or doc is None:
        return

    if getattr(doc, "IsFamilyDocument", False):
        forms.alert(
            u"Tool Change Wall chỉ hoạt động trong môi trường Project (.rvt).",
            title=u"Change Wall",
        )
        return

    existing = getattr(sys, _SINGLETON_ATTR, None)
    if existing is not None:
        try:
            if getattr(existing, "_window_version", 0) != _WINDOW_VERSION:
                try:
                    existing.Close()
                except Exception:
                    pass
                setattr(sys, _SINGLETON_ATTR, None)
            elif existing.IsLoaded:
                existing.Activate()
                existing.request_refresh()
                return
        except Exception:
            setattr(sys, _SINGLETON_ATTR, None)

    uiapp = _get_uiapp()
    init_sel_ids = uidoc.Selection.GetElementIds()
    init_snapshot = build_full_snapshot(doc, init_sel_ids)

    xaml_path = os.path.join(_HERE, "ui.xaml")
    handler = ChangeWallEventHandler()
    ext_event = ExternalEvent.Create(handler)
    win = ChangeWallWindow(xaml_path, handler, ext_event, uiapp, init_snapshot)
    setattr(sys, _SINGLETON_ATTR, win)
    win.Show()


if __name__ == "__main__":
    main()
