# -*- coding: utf-8 -*-
"""Edit Wall — Chỉnh sửa tự động cấu tạo lớp (Edit Assembly) cho Basic Wall Type (Revit 2024)."""
from __future__ import division, unicode_literals

import os

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from System.Windows import (
    CornerRadius,
    FontWeights,
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    TextAlignment,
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

DEFAULT_FILTER_KEYWORD = u"内壁"


# ============================================================================
# HELPERS & REVIT 2024 API UTILITIES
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


def ft_to_mm(val_ft):
    return DB.UnitUtils.ConvertFromInternalUnits(
        float(val_ft), DB.UnitTypeId.Millimeters
    )


def format_mm(val_ft):
    return u"{:.2f}".format(ft_to_mm(val_ft))


def get_material_name(document, mat_id):
    if is_invalid_id(mat_id):
        return u"<By Category>"
    mat = document.GetElement(mat_id)
    if not is_valid_elem(mat):
        return u"<By Category>"
    name = get_elem_name(mat)
    return name if name else u"<By Category>"


def format_layer_function(func):
    mapping = {
        DB.MaterialFunctionAssignment.Structure: u"Structure [1]",
        DB.MaterialFunctionAssignment.Substrate: u"Substrate [2]",
        DB.MaterialFunctionAssignment.Insulation: u"Thermal/Air Layer [3]",
        DB.MaterialFunctionAssignment.Finish1: u"Finish 1 [4]",
        DB.MaterialFunctionAssignment.Finish2: u"Finish 2 [5]",
        DB.MaterialFunctionAssignment.Membrane: u"Membrane Layer",
        DB.MaterialFunctionAssignment.StructuralDeck: u"Structural Deck [1]",
    }
    return mapping.get(func, to_unicode(str(func)))


def make_brush(hex_str):
    color = ColorConverter.ConvertFromString(hex_str)
    brush = SolidColorBrush(color)
    if brush.CanFreeze:
        brush.Freeze()
    return brush


# UI Brushes (Palette C — Pink & Monstera Teal)
BRUSH_WHITE = make_brush("#FFFFFF")
BRUSH_ROW_ALT = make_brush("#FAFBFD")
BRUSH_ROW_CHECKED = make_brush("#FFF5F9")
BRUSH_ROW_SELECTED = make_brush("#FCE3EE")
BRUSH_ROW_BORDER = make_brush("#E2E8F0")
BRUSH_ACCENT_PINK = make_brush("#E11D74")
BRUSH_ACCENT_DARK_PINK = make_brush("#B80D57")
BRUSH_ACCENT_TEAL = make_brush("#1B6E5E")
BRUSH_TEXT_MAIN = make_brush("#1E293B")
BRUSH_TEXT_SUB = make_brush("#64748B")
BRUSH_TEXT_MUTED = make_brush("#94A3B8")

# Badges
BRUSH_BADGE_UPDATE_BG = make_brush("#FCE3EE")
BRUSH_BADGE_UPDATE_FG = make_brush("#B80D57")
BRUSH_BADGE_OK_BG = make_brush("#DCFCE7")
BRUSH_BADGE_OK_FG = make_brush("#166534")
BRUSH_BADGE_WARN_BG = make_brush("#FEF3C7")
BRUSH_BADGE_WARN_FG = make_brush("#92400E")

# Preview Table Brushes
BRUSH_TBL_HEADER_BG = make_brush("#F1F5F9")
BRUSH_TBL_BORDER = make_brush("#CBD5E1")
BRUSH_CORE_BOUNDARY_BG = make_brush("#E2E8F0")
BRUSH_CORE_BOUNDARY_FG = make_brush("#0F172A")
BRUSH_CHANGED_ROW_BG = make_brush("#FFF0F6")
BRUSH_CHANGED_TEXT = make_brush("#B80D57")
BRUSH_SIDE_LABEL_FG = make_brush("#475569")


# ============================================================================
# COMPOUND STRUCTURE TRANSFORMATION ENGINE
# ============================================================================
def _is_zero_membrane(layer_dict):
    return (
        layer_dict["func"] == DB.MaterialFunctionAssignment.Membrane
        and layer_dict["width_ft"] <= 1e-9
    )


def _compute_shell_layers(shell_orig, is_exterior):
    """Đổi Function cho các lớp ngoài Core theo khoảng cách tính từ Core Boundary ra ngoài:
    - 1 lớp: Finish 1 [4]
    - 2 lớp (từ Core ra): Substrate [2], Finish 1 [4]
    - >=3 lớp (từ Core ra): Substrate [2], Finish 1 [4], Finish 2 [5]
    Giữ nguyên Material, Thickness, Wraps và giữ nguyên các lớp Membrane dày 0.00.
    """
    result = []
    for ldata in shell_orig:
        copied = dict(ldata)
        copied["func_changed"] = False
        copied["is_split"] = False
        result.append(copied)

    non_zero_indices = [
        i for i, ld in enumerate(result) if not _is_zero_membrane(ld)
    ]
    m_count = len(non_zero_indices)
    if m_count == 0:
        return result

    # Sắp xếp chỉ số từ sát Core Boundary đi ra phía ngoài
    if is_exterior:
        from_core_indices = list(reversed(non_zero_indices))
    else:
        from_core_indices = list(non_zero_indices)

    for dist, idx in enumerate(from_core_indices):
        if m_count == 1:
            target_func = DB.MaterialFunctionAssignment.Finish1
        else:
            if dist == 0:
                target_func = DB.MaterialFunctionAssignment.Substrate
            elif dist == 1:
                target_func = DB.MaterialFunctionAssignment.Finish1
            else:
                target_func = DB.MaterialFunctionAssignment.Finish2

        if result[idx]["func"] != target_func:
            result[idx]["func"] = target_func
            result[idx]["func_changed"] = True

    return result


def _is_core_already_split_pair(core_orig):
    """Kiểm tra Core đã có sẵn đúng cặp 2 lớp Structure [1] liền kề cùng Material và cùng Thickness chưa."""
    struct_positions = [
        i
        for i, ld in enumerate(core_orig)
        if ld["func"] == DB.MaterialFunctionAssignment.Structure
    ]
    if len(struct_positions) != 2:
        return False
    i0, i1 = struct_positions[0], struct_positions[1]
    if i1 != i0 + 1:
        return False
    l0 = core_orig[i0]
    l1 = core_orig[i1]
    same_mat = get_id_val(l0["mat_id"]) == get_id_val(l1["mat_id"])
    same_thk = abs(l0["width_ft"] - l1["width_ft"]) <= 1e-6
    return same_mat and same_thk


class WallAssemblyPlan(object):
    """Lưu trữ dữ liệu cấu tạo lớp Trước & Sau của một Basic Wall Type."""

    def __init__(self, wall_type, instance_count=0):
        self.wall_type = wall_type
        self.type_id_val = get_id_val(wall_type.Id)
        self.type_name = get_elem_name(wall_type)
        self.instance_count = instance_count
        self.is_checked = False

        self.is_editable = False
        self.error_reason = u""
        self.has_changes = False
        self.core_already_split = False

        self.total_width_ft = 0.0
        self.before_ext = []
        self.before_core = []
        self.before_int = []

        self.after_ext = []
        self.after_core = []
        self.after_int = []
        self.after_all_layers = []

        self.ext_count = 0
        self.int_count = 0
        self.old_struct_idx = -1
        self.old_var_idx = -1
        self.new_struct_idx = -1
        self.new_var_idx = -1

    def analyze(self, document, prevent_resplit=True):
        self.is_editable = False
        self.error_reason = u""
        self.has_changes = False
        self.core_already_split = False

        cs = None
        try:
            cs = self.wall_type.GetCompoundStructure()
        except Exception:
            cs = None

        if cs is None:
            self.error_reason = u"Không có CompoundStructure"
            return

        try:
            if not cs.IsVerticallyHomogeneous():
                self.error_reason = u"Tường phức hợp theo phương đứng (Vertically Compound)"
                return
        except Exception:
            pass

        raw_layers = list(cs.GetLayers())
        n_total = len(raw_layers)
        if n_total == 0:
            self.error_reason = u"Wall Type không có lớp nào"
            return

        ext_cnt = cs.GetNumberOfShellLayers(DB.ShellLayerType.Exterior)
        int_cnt = cs.GetNumberOfShellLayers(DB.ShellLayerType.Interior)
        core_start = ext_cnt
        core_end = max(core_start, n_total - int_cnt)

        try:
            self.old_struct_idx = int(cs.StructuralMaterialIndex)
        except Exception:
            self.old_struct_idx = -1

        try:
            self.old_var_idx = int(cs.VariableLayerIndex)
        except Exception:
            self.old_var_idx = -1

        all_before = []
        total_w = 0.0
        for idx, layer in enumerate(raw_layers):
            is_shell = (idx < core_start) or (idx >= core_end)
            wraps = False
            if is_shell:
                try:
                    wraps = bool(cs.ParticipatesInWrapping(idx))
                except Exception:
                    wraps = True

            mat_id = layer.MaterialId
            if mat_id is None or is_invalid_id(mat_id):
                mat_id = DB.ElementId.InvalidElementId

            w_ft = float(layer.Width)
            total_w += w_ft
            all_before.append(
                {
                    "orig_idx": idx,
                    "func": layer.Function,
                    "mat_id": mat_id,
                    "mat_name": get_material_name(document, mat_id),
                    "width_ft": w_ft,
                    "wraps": wraps,
                    "is_shell": is_shell,
                    "is_structural_mat": (idx == self.old_struct_idx),
                    "is_variable": (idx == self.old_var_idx),
                    "func_changed": False,
                    "is_split": False,
                }
            )

        self.total_width_ft = total_w
        self.ext_count = ext_cnt
        self.int_count = int_cnt

        self.before_ext = all_before[0:core_start]
        self.before_core = all_before[core_start:core_end]
        self.before_int = all_before[core_end:n_total]

        # 1. Xử lý các lớp ngoài Core (Exterior & Interior)
        self.after_ext = _compute_shell_layers(self.before_ext, is_exterior=True)
        self.after_int = _compute_shell_layers(self.before_int, is_exterior=False)

        # 2. Xử lý các lớp trong Core (chia đôi Structure [1])
        min_layer_thk = 0.0
        try:
            min_layer_thk = float(DB.CompoundStructure.GetMinimumLayerThickness())
        except Exception:
            min_layer_thk = 0.0

        self.core_already_split = _is_core_already_split_pair(self.before_core)
        skip_split = bool(prevent_resplit and self.core_already_split)

        after_core = []
        for ld in self.before_core:
            if (
                not skip_split
                and ld["func"] == DB.MaterialFunctionAssignment.Structure
                and ld["width_ft"] > 1e-9
            ):
                half_1 = ld["width_ft"] / 2.0
                half_2 = ld["width_ft"] - half_1
                if min_layer_thk > 0.0 and (
                    half_1 < min_layer_thk or half_2 < min_layer_thk
                ):
                    self.error_reason = (
                        u"Lớp Structure [1] quá mỏng để chia đôi ({} mm)".format(
                            format_mm(ld["width_ft"])
                        )
                    )
                    return

                part1 = dict(ld)
                part1["width_ft"] = half_1
                part1["is_split"] = True

                part2 = dict(ld)
                part2["width_ft"] = half_2
                part2["is_split"] = True
                part2["is_structural_mat"] = False
                part2["is_variable"] = False

                after_core.append(part1)
                after_core.append(part2)
            else:
                copied = dict(ld)
                copied["is_split"] = False
                after_core.append(copied)

        self.after_core = after_core
        self.after_all_layers = self.after_ext + self.after_core + self.after_int

        # 3. Ánh xạ lại chỉ số StructuralMaterialIndex & VariableLayerIndex
        orig_to_first_new = {}
        for new_idx, ld in enumerate(self.after_all_layers):
            oidx = ld["orig_idx"]
            if oidx not in orig_to_first_new:
                orig_to_first_new[oidx] = new_idx

        self.new_struct_idx = (
            orig_to_first_new.get(self.old_struct_idx, -1)
            if self.old_struct_idx >= 0
            else -1
        )
        self.new_var_idx = (
            orig_to_first_new.get(self.old_var_idx, -1)
            if self.old_var_idx >= 0
            else -1
        )

        # 4. Kiểm tra có sự thay đổi thực tế nào không
        self.is_editable = True
        if len(self.after_all_layers) != len(all_before):
            self.has_changes = True
        else:
            changed = False
            for b_ld, a_ld in zip(all_before, self.after_all_layers):
                if (
                    b_ld["func"] != a_ld["func"]
                    or abs(b_ld["width_ft"] - a_ld["width_ft"]) > 1e-7
                    or get_id_val(b_ld["mat_id"]) != get_id_val(a_ld["mat_id"])
                ):
                    changed = True
                    break
            self.has_changes = changed


def apply_assembly_plan(wall_type, plan):
    """Áp dụng cấu tạo lớp mới vào WallType (gọi bên trong Transaction)."""
    cs = wall_type.GetCompoundStructure()
    if cs is None:
        return False, u"Không lấy được CompoundStructure"

    old_end_cap = None
    old_opening_wrap = None
    try:
        old_end_cap = cs.EndCap
    except Exception:
        pass
    try:
        old_opening_wrap = cs.OpeningWrapping
    except Exception:
        pass

    net_layers = List[DB.CompoundStructureLayer]()
    for ld in plan.after_all_layers:
        mat_id = ld["mat_id"]
        if mat_id is None or is_invalid_id(mat_id):
            mat_id = DB.ElementId.InvalidElementId
        csl = DB.CompoundStructureLayer(
            float(ld["width_ft"]),
            ld["func"],
            mat_id,
        )
        net_layers.Add(csl)

    cs.SetLayers(net_layers)
    cs.SetNumberOfShellLayers(DB.ShellLayerType.Exterior, int(plan.ext_count))
    cs.SetNumberOfShellLayers(DB.ShellLayerType.Interior, int(plan.int_count))

    n_new = len(plan.after_all_layers)
    core_new_start = plan.ext_count
    core_new_end = max(core_new_start, n_new - plan.int_count)

    for idx, ld in enumerate(plan.after_all_layers):
        if idx < core_new_start or idx >= core_new_end:
            try:
                cs.SetParticipatesInWrapping(idx, bool(ld["wraps"]))
            except Exception:
                pass

    if plan.new_struct_idx >= 0:
        try:
            cs.StructuralMaterialIndex = int(plan.new_struct_idx)
        except Exception:
            pass

    if plan.new_var_idx >= 0:
        try:
            cs.VariableLayerIndex = int(plan.new_var_idx)
        except Exception:
            pass

    if old_end_cap is not None:
        try:
            cs.EndCap = old_end_cap
        except Exception:
            pass

    if old_opening_wrap is not None:
        try:
            cs.OpeningWrapping = old_opening_wrap
        except Exception:
            pass

    wall_type.SetCompoundStructure(cs)
    return True, u""


def collect_basic_wall_plans(document, prevent_resplit=True):
    """Thu thập toàn bộ Basic Wall Type trong dự án kèm số lượng tường thực tế."""
    inst_counts = {}
    wall_instances = (
        DB.FilteredElementCollector(document)
        .OfClass(DB.Wall)
        .WhereElementIsNotElementType()
    )
    for w in wall_instances:
        try:
            tid = get_id_val(w.GetTypeId())
            inst_counts[tid] = inst_counts.get(tid, 0) + 1
        except Exception:
            pass

    plans = []
    wall_types = DB.FilteredElementCollector(document).OfClass(DB.WallType)
    for wt in wall_types:
        if not is_valid_elem(wt):
            continue
        try:
            if wt.Kind != DB.WallKind.Basic:
                continue
        except Exception:
            continue

        tid = get_id_val(wt.Id)
        p = WallAssemblyPlan(wt, instance_count=inst_counts.get(tid, 0))
        p.analyze(document, prevent_resplit=prevent_resplit)
        plans.append(p)

    plans.sort(key=lambda x: x.type_name.lower())
    return plans


# ============================================================================
# SELECTION FILTER FOR PICKING WALLS IN VIEW
# ============================================================================
class BasicWallSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        if not isinstance(elem, DB.Wall):
            return False
        try:
            wt = doc.GetElement(elem.GetTypeId())
            return wt is not None and wt.Kind == DB.WallKind.Basic
        except Exception:
            return False

    def AllowReference(self, reference, position):
        return False


def get_preselected_basic_wall_type_ids():
    selected_type_ids = set()
    try:
        sel_ids = uidoc.Selection.GetElementIds()
        for eid in sel_ids:
            el = doc.GetElement(eid)
            if isinstance(el, DB.Wall):
                wt = doc.GetElement(el.GetTypeId())
                if wt is not None and wt.Kind == DB.WallKind.Basic:
                    selected_type_ids.add(get_id_val(wt.Id))
    except Exception:
        pass
    return selected_type_ids


def pick_basic_wall_type_ids_from_view():
    picked_type_ids = set()
    wfilter = BasicWallSelectionFilter()
    prompt = u"Edit Wall: Chọn các tường Basic Wall trên View rồi nhấn Finish trên thanh Options (ESC để hủy)"
    try:
        refs = uidoc.Selection.PickObjects(ObjectType.Element, wfilter, prompt)
    except OperationCanceledException:
        return picked_type_ids
    except Exception:
        return picked_type_ids

    if not refs:
        return picked_type_ids

    for r in refs:
        if r is None:
            continue
        el = doc.GetElement(r.ElementId)
        if isinstance(el, DB.Wall):
            picked_type_ids.add(get_id_val(el.GetTypeId()))
    return picked_type_ids


# ============================================================================
# WPF WINDOW — EDIT WALL
# ============================================================================
class EditWallWindow(forms.WPFWindow):
    def __init__(self, xaml_path, plans, initial_filter=DEFAULT_FILTER_KEYWORD, forced_type_ids=None):
        super(EditWallWindow, self).__init__(xaml_path)
        self.plans = plans
        self.forced_type_ids = set(forced_type_ids) if forced_type_ids else set()
        self.action = None  # "apply" | "pick_walls" | None
        self._suppress_events = False
        self._row_refs = {}
        self._active_plan = None

        self._suppress_events = True
        self.tb_filter.Text = to_unicode(initial_filter)
        self._suppress_events = False

        # Khởi tạo trạng thái tick mặc định cho các Type khớp bộ lọc và cần cập nhật
        self._auto_check_matching_pending()

        # Đăng ký sự kiện UI
        self.tb_filter.TextChanged += self._on_filter_text_changed
        self.btn_default_filter.Click += self._on_default_filter
        self.btn_clear_filter.Click += self._on_clear_filter
        self.chk_prevent_resplit.Checked += self._on_resplit_option_changed
        self.chk_prevent_resplit.Unchecked += self._on_resplit_option_changed
        self.chk_only_used.Checked += self._on_filter_option_changed
        self.chk_only_used.Unchecked += self._on_filter_option_changed

        self.btn_check_pending.Click += self._on_check_pending
        self.btn_check_all.Click += self._on_check_all
        self.btn_uncheck_all.Click += self._on_uncheck_all

        self.btn_pick_walls.Click += self._on_pick_walls
        self.btn_apply.Click += self._on_apply
        self.btn_cancel.Click += self._on_cancel

        self._rebuild_list()

    def _get_filter_keyword(self):
        return to_unicode(self.tb_filter.Text).strip()

    def _is_plan_visible(self, plan):
        if self.forced_type_ids and plan.type_id_val not in self.forced_type_ids:
            return False
        if bool(self.chk_only_used.IsChecked) and plan.instance_count <= 0:
            return False
        kw = self._get_filter_keyword().lower()
        if kw and kw not in plan.type_name.lower():
            return False
        return True

    def _get_visible_plans(self):
        return [p for p in self.plans if self._is_plan_visible(p)]

    def _auto_check_matching_pending(self):
        for p in self.plans:
            if self._is_plan_visible(p) and p.is_editable and p.has_changes:
                p.is_checked = True
            else:
                p.is_checked = False

    def _update_summary_and_counters(self):
        total_basic = len(self.plans)
        visible = self._get_visible_plans()
        pending_vis = sum(1 for p in visible if p.is_editable and p.has_changes)
        checked_all = [p for p in self.plans if p.is_checked and p.is_editable]

        mode_note = (
            u" (đang lọc theo {} Type chọn từ View)".format(len(self.forced_type_ids))
            if self.forced_type_ids
            else u""
        )
        self.txt_summary.Text = (
            u"Tổng Basic Wall Type: {}   •   Khớp bộ lọc: {}{}   •   Cần cập nhật: {}".format(
                total_basic, len(visible), mode_note, pending_vis
            )
        )
        self.txt_checked_count.Text = u"Đã chọn: {}".format(len(checked_all))
        self.btn_apply.Content = u"Áp dụng cho {} Wall Type đã chọn".format(
            len(checked_all)
        )

    def _rebuild_list(self):
        self.sp_wall_types.Children.Clear()
        self._row_refs = {}

        visible = self._get_visible_plans()
        if not visible:
            empty_tb = TextBlock()
            kw = self._get_filter_keyword()
            if kw:
                empty_tb.Text = (
                    u'Không tìm thấy Basic Wall Type nào có tên chứa "{}".\n'
                    u'Bạn có thể bấm "Hiện tất cả" hoặc sửa từ khóa lọc ở trên.'.format(kw)
                )
            else:
                empty_tb.Text = u"Không có Basic Wall Type nào khớp điều kiện lọc."
            empty_tb.Foreground = BRUSH_TEXT_SUB
            empty_tb.FontSize = 11.8
            empty_tb.Margin = Thickness(14, 22, 14, 22)
            empty_tb.TextAlignment = TextAlignment.Center
            empty_tb.HorizontalAlignment = HorizontalAlignment.Center
            self.sp_wall_types.Children.Add(empty_tb)

            self._active_plan = None
            self._render_preview(None)
            self._update_summary_and_counters()
            return

        if self._active_plan not in visible:
            # Ưu tiên chọn Type đầu tiên cần cập nhật để hiển thị Preview ngay
            first_pending = next(
                (p for p in visible if p.is_editable and p.has_changes),
                visible[0],
            )
            self._active_plan = first_pending

        for idx, plan in enumerate(visible):
            row = self._create_wall_type_row(plan, idx)
            self.sp_wall_types.Children.Add(row)

        self._render_preview(self._active_plan)
        self._update_summary_and_counters()

    def _get_status_info(self, plan):
        if not plan.is_editable:
            return u"Không thể sửa", BRUSH_BADGE_WARN_BG, BRUSH_BADGE_WARN_FG
        if plan.has_changes:
            return u"Sẽ cập nhật", BRUSH_BADGE_UPDATE_BG, BRUSH_BADGE_UPDATE_FG
        return u"Đã chuẩn", BRUSH_BADGE_OK_BG, BRUSH_BADGE_OK_FG

    def _apply_row_visual(self, plan):
        ref = self._row_refs.get(plan.type_id_val)
        if ref is None:
            return
        border = ref["border"]
        is_active = (
            self._active_plan is not None
            and self._active_plan.type_id_val == plan.type_id_val
        )
        if is_active:
            border.Background = BRUSH_ROW_SELECTED
            border.BorderBrush = BRUSH_ACCENT_PINK
            border.BorderThickness = Thickness(3.5, 0, 0, 1)
        elif plan.is_checked:
            border.Background = BRUSH_ROW_CHECKED
            border.BorderBrush = BRUSH_ACCENT_TEAL
            border.BorderThickness = Thickness(3, 0, 0, 1)
        else:
            border.Background = BRUSH_WHITE if ref["idx"] % 2 == 0 else BRUSH_ROW_ALT
            border.BorderBrush = BRUSH_ROW_BORDER
            border.BorderThickness = Thickness(3, 0, 0, 1)

    def _create_wall_type_row(self, plan, idx):
        border = Border()
        border.Padding = Thickness(10, 7, 10, 7)
        border.Cursor = Cursors.Hand
        if plan.error_reason:
            border.ToolTip = u"{}\nLý do: {}".format(plan.type_name, plan.error_reason)
        else:
            border.ToolTip = u"{}\nTổng dày: {} mm • Số lượng trong Model: {} tường".format(
                plan.type_name, format_mm(plan.total_width_ft), plan.instance_count
            )

        grid = Grid()
        c_chk = ColumnDefinition()
        c_chk.Width = GridLength.Auto
        c_info = ColumnDefinition()
        c_info.Width = GridLength(1, GridUnitType.Star)
        c_badge = ColumnDefinition()
        c_badge.Width = GridLength.Auto
        grid.ColumnDefinitions.Add(c_chk)
        grid.ColumnDefinitions.Add(c_info)
        grid.ColumnDefinitions.Add(c_badge)

        chk = CheckBox()
        chk.IsChecked = bool(plan.is_checked and plan.is_editable)
        chk.IsEnabled = bool(plan.is_editable)
        chk.VerticalAlignment = VerticalAlignment.Center
        chk.Margin = Thickness(0, 0, 8, 0)
        chk.Cursor = Cursors.Hand

        info_sp = StackPanel()
        info_sp.VerticalAlignment = VerticalAlignment.Center
        info_sp.Margin = Thickness(0, 0, 8, 0)

        tb_name = TextBlock()
        tb_name.Text = plan.type_name
        tb_name.FontSize = 12.2
        tb_name.FontWeight = FontWeights.SemiBold
        tb_name.Foreground = BRUSH_TEXT_MAIN if plan.is_editable else BRUSH_TEXT_MUTED
        tb_name.TextTrimming = TextTrimming.CharacterEllipsis
        info_sp.Children.Add(tb_name)

        tb_sub = TextBlock()
        if plan.is_editable:
            tb_sub.Text = u"Dày: {} mm   •   {} lớp → {} lớp   •   {} tường".format(
                format_mm(plan.total_width_ft),
                len(plan.before_ext) + len(plan.before_core) + len(plan.before_int),
                len(plan.after_all_layers),
                plan.instance_count,
            )
        else:
            tb_sub.Text = plan.error_reason
        tb_sub.FontSize = 10.8
        tb_sub.Foreground = BRUSH_TEXT_SUB
        tb_sub.TextTrimming = TextTrimming.CharacterEllipsis
        tb_sub.Margin = Thickness(0, 1, 0, 0)
        info_sp.Children.Add(tb_sub)

        status_txt, badge_bg, badge_fg = self._get_status_info(plan)
        badge = Border()
        badge.Background = badge_bg
        badge.CornerRadius = CornerRadius(4)
        badge.Padding = Thickness(7, 2, 7, 2)
        badge.VerticalAlignment = VerticalAlignment.Center

        tb_badge = TextBlock()
        tb_badge.Text = status_txt
        tb_badge.FontSize = 10.5
        tb_badge.FontWeight = FontWeights.SemiBold
        tb_badge.Foreground = badge_fg
        badge.Child = tb_badge

        Grid.SetColumn(chk, 0)
        Grid.SetColumn(info_sp, 1)
        Grid.SetColumn(badge, 2)
        grid.Children.Add(chk)
        grid.Children.Add(info_sp)
        grid.Children.Add(badge)
        border.Child = grid

        self._row_refs[plan.type_id_val] = {
            "border": border,
            "chk": chk,
            "idx": idx,
            "plan": plan,
        }
        self._apply_row_visual(plan)

        def _on_chk_click(sender, args):
            if self._suppress_events:
                return
            plan.is_checked = bool(sender.IsChecked)
            self._select_active_plan(plan)
            self._update_summary_and_counters()
            args.Handled = True

        def _on_row_mouse_down(sender, args):
            self._select_active_plan(plan)

        chk.Click += _on_chk_click
        border.MouseLeftButtonDown += _on_row_mouse_down
        return border

    def _select_active_plan(self, plan):
        prev_plan = self._active_plan
        self._active_plan = plan
        if prev_plan is not None:
            self._apply_row_visual(prev_plan)
        if plan is not None:
            self._apply_row_visual(plan)
        self._render_preview(plan)

    # ------------------------------------------------------------------------
    # ASSEMBLY PREVIEW RENDERER (BEFORE & AFTER TABLES)
    # ------------------------------------------------------------------------
    def _render_preview(self, plan):
        self.sp_preview.Children.Clear()

        if plan is None:
            self.txt_preview_title.Text = u"XEM TRƯỚC CẤU TẠO LỚP (EDIT ASSEMBLY)"
            self.txt_preview_sub.Text = u"Không có Wall Type nào đang được chọn"
            self.txt_preview_status.Text = u"—"
            self.bd_preview_status.Background = BRUSH_CORE_BOUNDARY_BG
            self.txt_preview_status.Foreground = BRUSH_SIDE_LABEL_FG
            return

        self.txt_preview_title.Text = u"Basic Wall: {}".format(plan.type_name)
        status_txt, badge_bg, badge_fg = self._get_status_info(plan)
        self.bd_preview_status.Background = badge_bg
        self.txt_preview_status.Foreground = badge_fg
        self.txt_preview_status.Text = status_txt

        if not plan.is_editable:
            self.txt_preview_sub.Text = u"Không thể chỉnh sửa: {}".format(
                plan.error_reason
            )
            warn_tb = TextBlock()
            warn_tb.Text = u"Wall Type này không thể chỉnh sửa tự động: {}".format(
                plan.error_reason
            )
            warn_tb.Foreground = BRUSH_BADGE_WARN_FG
            warn_tb.Margin = Thickness(4, 12, 4, 12)
            self.sp_preview.Children.Add(warn_tb)
            return

        self.txt_preview_sub.Text = (
            u"Total thickness: {} mm   •   Số lượng trong Model: {} tường".format(
                format_mm(plan.total_width_ft), plan.instance_count
            )
        )

        # Bảng BEFORE
        before_card = self._build_assembly_table_card(
            title=u"1. TRƯỚC KHI SỬA (HIỆN TẠI)",
            title_brush=BRUSH_SIDE_LABEL_FG,
            ext_layers=plan.before_ext,
            core_layers=plan.before_core,
            int_layers=plan.before_int,
            highlight_changes=False,
        )
        before_card.Margin = Thickness(0, 0, 0, 12)
        self.sp_preview.Children.Add(before_card)

        # Bảng AFTER
        after_card = self._build_assembly_table_card(
            title=u"2. SAU KHI SỬA (EDIT ASSEMBLY MỚI)",
            title_brush=BRUSH_ACCENT_DARK_PINK,
            ext_layers=plan.after_ext,
            core_layers=plan.after_core,
            int_layers=plan.after_int,
            highlight_changes=True,
        )
        self.sp_preview.Children.Add(after_card)

    def _build_assembly_table_card(
        self, title, title_brush, ext_layers, core_layers, int_layers, highlight_changes
    ):
        outer = StackPanel()

        # Section Title + EXTERIOR SIDE
        hdr_grid = Grid()
        hdr_grid.Margin = Thickness(0, 0, 0, 4)
        hc0 = ColumnDefinition()
        hc0.Width = GridLength(1, GridUnitType.Star)
        hc1 = ColumnDefinition()
        hc1.Width = GridLength.Auto
        hdr_grid.ColumnDefinitions.Add(hc0)
        hdr_grid.ColumnDefinitions.Add(hc1)

        tb_title = TextBlock()
        tb_title.Text = title
        tb_title.FontSize = 11.8
        tb_title.FontWeight = FontWeights.Bold
        tb_title.Foreground = title_brush
        Grid.SetColumn(tb_title, 0)
        hdr_grid.Children.Add(tb_title)

        tb_ext = TextBlock()
        tb_ext.Text = u"EXTERIOR SIDE"
        tb_ext.FontSize = 10.5
        tb_ext.FontWeight = FontWeights.Bold
        tb_ext.Foreground = BRUSH_SIDE_LABEL_FG
        Grid.SetColumn(tb_ext, 1)
        hdr_grid.Children.Add(tb_ext)
        outer.Children.Add(hdr_grid)

        # Table Container
        tbl_border = Border()
        tbl_border.BorderBrush = BRUSH_TBL_BORDER
        tbl_border.BorderThickness = Thickness(1)
        tbl_border.CornerRadius = CornerRadius(4)
        tbl_border.Background = BRUSH_WHITE

        rows_sp = StackPanel()

        # Table Column Header
        rows_sp.Children.Add(self._create_preview_header_row())

        row_num = 1
        for ld in ext_layers:
            rows_sp.Children.Add(
                self._create_preview_layer_row(row_num, ld, highlight_changes)
            )
            row_num += 1

        # Core Boundary Above
        rows_sp.Children.Add(
            self._create_core_boundary_row(row_num, u"Layers Above Wrap")
        )
        row_num += 1

        for ld in core_layers:
            rows_sp.Children.Add(
                self._create_preview_layer_row(row_num, ld, highlight_changes)
            )
            row_num += 1

        # Core Boundary Below
        rows_sp.Children.Add(
            self._create_core_boundary_row(row_num, u"Layers Below Wrap")
        )
        row_num += 1

        for ld in int_layers:
            rows_sp.Children.Add(
                self._create_preview_layer_row(row_num, ld, highlight_changes)
            )
            row_num += 1

        tbl_border.Child = rows_sp
        outer.Children.Add(tbl_border)

        # INTERIOR SIDE footer label
        tb_int = TextBlock()
        tb_int.Text = u"INTERIOR SIDE"
        tb_int.FontSize = 10.5
        tb_int.FontWeight = FontWeights.Bold
        tb_int.Foreground = BRUSH_SIDE_LABEL_FG
        tb_int.HorizontalAlignment = HorizontalAlignment.Right
        tb_int.Margin = Thickness(0, 3, 0, 0)
        outer.Children.Add(tb_int)

        return outer

    def _make_table_grid(self):
        g = Grid()
        widths = [
            (28, GridUnitType.Pixel),
            (1.35, GridUnitType.Star),
            (1.45, GridUnitType.Star),
            (86, GridUnitType.Pixel),
            (54, GridUnitType.Pixel),
        ]
        for val, unit in widths:
            cd = ColumnDefinition()
            cd.Width = GridLength(val, unit)
            g.ColumnDefinitions.Add(cd)
        return g

    def _create_preview_header_row(self):
        bd = Border()
        bd.Background = BRUSH_TBL_HEADER_BG
        bd.BorderBrush = BRUSH_ROW_BORDER
        bd.BorderThickness = Thickness(0, 0, 0, 1)
        bd.Padding = Thickness(8, 5, 8, 5)

        g = self._make_table_grid()
        headers = [u"#", u"Function", u"Material", u"Thickness", u"Wraps"]
        for col_idx, htext in enumerate(headers):
            tb = TextBlock()
            tb.Text = htext
            tb.FontSize = 10.8
            tb.FontWeight = FontWeights.Bold
            tb.Foreground = BRUSH_SIDE_LABEL_FG
            if col_idx in (0, 4):
                tb.HorizontalAlignment = HorizontalAlignment.Center
            elif col_idx == 3:
                tb.HorizontalAlignment = HorizontalAlignment.Right
                tb.Margin = Thickness(0, 0, 6, 0)
            Grid.SetColumn(tb, col_idx)
            g.Children.Add(tb)

        bd.Child = g
        return bd

    def _create_core_boundary_row(self, row_num, boundary_label):
        bd = Border()
        bd.Background = BRUSH_CORE_BOUNDARY_BG
        bd.BorderBrush = BRUSH_TBL_BORDER
        bd.BorderThickness = Thickness(0, 0, 0, 1)
        bd.Padding = Thickness(8, 4, 8, 4)

        g = self._make_table_grid()

        tb_idx = TextBlock()
        tb_idx.Text = to_unicode(str(row_num))
        tb_idx.FontSize = 11
        tb_idx.Foreground = BRUSH_CORE_BOUNDARY_FG
        tb_idx.HorizontalAlignment = HorizontalAlignment.Center
        Grid.SetColumn(tb_idx, 0)
        g.Children.Add(tb_idx)

        tb_fn = TextBlock()
        tb_fn.Text = u"Core Boundary"
        tb_fn.FontSize = 11
        tb_fn.FontWeight = FontWeights.Bold
        tb_fn.Foreground = BRUSH_CORE_BOUNDARY_FG
        Grid.SetColumn(tb_fn, 1)
        g.Children.Add(tb_fn)

        tb_mat = TextBlock()
        tb_mat.Text = boundary_label
        tb_mat.FontSize = 11
        tb_mat.FontWeight = FontWeights.Bold
        tb_mat.Foreground = BRUSH_CORE_BOUNDARY_FG
        Grid.SetColumn(tb_mat, 2)
        g.Children.Add(tb_mat)

        tb_thk = TextBlock()
        tb_thk.Text = u"0.00"
        tb_thk.FontSize = 11
        tb_thk.FontWeight = FontWeights.Bold
        tb_thk.Foreground = BRUSH_CORE_BOUNDARY_FG
        tb_thk.HorizontalAlignment = HorizontalAlignment.Right
        tb_thk.Margin = Thickness(0, 0, 6, 0)
        Grid.SetColumn(tb_thk, 3)
        g.Children.Add(tb_thk)

        bd.Child = g
        return bd

    def _create_preview_layer_row(self, row_num, ld, highlight_changes):
        is_modified = bool(
            highlight_changes and (ld.get("func_changed") or ld.get("is_split"))
        )

        bd = Border()
        bd.Background = BRUSH_CHANGED_ROW_BG if is_modified else BRUSH_WHITE
        bd.BorderBrush = BRUSH_ROW_BORDER
        bd.BorderThickness = Thickness(0, 0, 0, 1)
        bd.Padding = Thickness(8, 4.5, 8, 4.5)

        g = self._make_table_grid()

        # Col 0: Row index
        tb_idx = TextBlock()
        tb_idx.Text = to_unicode(str(row_num))
        tb_idx.FontSize = 11.2
        tb_idx.Foreground = BRUSH_TEXT_SUB
        tb_idx.HorizontalAlignment = HorizontalAlignment.Center
        Grid.SetColumn(tb_idx, 0)
        g.Children.Add(tb_idx)

        # Col 1: Function
        tb_fn = TextBlock()
        fn_str = format_layer_function(ld["func"])
        if highlight_changes and ld.get("is_split"):
            fn_str = u"{} (1/2)".format(fn_str)
        tb_fn.Text = fn_str
        tb_fn.FontSize = 11.3
        if highlight_changes and (ld.get("func_changed") or ld.get("is_split")):
            tb_fn.Foreground = BRUSH_CHANGED_TEXT
            tb_fn.FontWeight = FontWeights.Bold
        else:
            tb_fn.Foreground = BRUSH_TEXT_MAIN
        tb_fn.TextTrimming = TextTrimming.CharacterEllipsis
        Grid.SetColumn(tb_fn, 1)
        g.Children.Add(tb_fn)

        # Col 2: Material
        tb_mat = TextBlock()
        tb_mat.Text = ld["mat_name"]
        tb_mat.FontSize = 11.3
        tb_mat.Foreground = (
            BRUSH_CHANGED_TEXT
            if (highlight_changes and ld.get("is_split"))
            else BRUSH_TEXT_MAIN
        )
        tb_mat.TextTrimming = TextTrimming.CharacterEllipsis
        Grid.SetColumn(tb_mat, 2)
        g.Children.Add(tb_mat)

        # Col 3: Thickness (mm)
        tb_thk = TextBlock()
        tb_thk.Text = format_mm(ld["width_ft"])
        tb_thk.FontSize = 11.3
        if highlight_changes and ld.get("is_split"):
            tb_thk.Foreground = BRUSH_CHANGED_TEXT
            tb_thk.FontWeight = FontWeights.Bold
        else:
            tb_thk.Foreground = BRUSH_TEXT_MAIN
        tb_thk.HorizontalAlignment = HorizontalAlignment.Right
        tb_thk.Margin = Thickness(0, 0, 6, 0)
        Grid.SetColumn(tb_thk, 3)
        g.Children.Add(tb_thk)

        # Col 4: Wraps
        tb_wrap = TextBlock()
        if ld["is_shell"]:
            tb_wrap.Text = u"✓" if ld["wraps"] else u"—"
            tb_wrap.Foreground = (
                BRUSH_ACCENT_TEAL if ld["wraps"] else BRUSH_TEXT_MUTED
            )
            tb_wrap.FontWeight = FontWeights.Bold
        else:
            tb_wrap.Text = u""
        tb_wrap.FontSize = 11.3
        tb_wrap.HorizontalAlignment = HorizontalAlignment.Center
        Grid.SetColumn(tb_wrap, 4)
        g.Children.Add(tb_wrap)

        bd.Child = g
        return bd

    # ------------------------------------------------------------------------
    # UI EVENT HANDLERS
    # ------------------------------------------------------------------------
    def _on_filter_text_changed(self, sender, args):
        if self._suppress_events:
            return
        self._auto_check_matching_pending()
        self._rebuild_list()

    def _on_default_filter(self, sender, args):
        self.forced_type_ids = set()
        self._suppress_events = True
        self.tb_filter.Text = DEFAULT_FILTER_KEYWORD
        self._suppress_events = False
        self._auto_check_matching_pending()
        self._rebuild_list()

    def _on_clear_filter(self, sender, args):
        self.forced_type_ids = set()
        self._suppress_events = True
        self.tb_filter.Text = u""
        self._suppress_events = False
        # Khi bấm Hiện tất cả, giữ nguyên các lựa chọn hoặc chỉ chọn các Type chưa chuẩn nếu chưa chọn gì
        self._rebuild_list()

    def _on_filter_option_changed(self, sender, args):
        if self._suppress_events:
            return
        self._rebuild_list()

    def _on_resplit_option_changed(self, sender, args):
        if self._suppress_events:
            return
        prevent_resplit = bool(self.chk_prevent_resplit.IsChecked)
        for p in self.plans:
            was_checked = p.is_checked
            p.analyze(doc, prevent_resplit=prevent_resplit)
            p.is_checked = bool(was_checked and p.is_editable)
        self._rebuild_list()

    def _on_check_pending(self, sender, args):
        visible_ids = set(p.type_id_val for p in self._get_visible_plans())
        for p in self.plans:
            if p.type_id_val in visible_ids:
                p.is_checked = bool(p.is_editable and p.has_changes)
        self._rebuild_list()

    def _on_check_all(self, sender, args):
        for p in self._get_visible_plans():
            if p.is_editable:
                p.is_checked = True
        self._rebuild_list()

    def _on_uncheck_all(self, sender, args):
        for p in self._get_visible_plans():
            p.is_checked = False
        self._rebuild_list()

    def _on_pick_walls(self, sender, args):
        self.action = "pick_walls"
        self.Close()

    def get_selected_plans(self):
        return [p for p in self.plans if p.is_checked and p.is_editable]

    def _on_apply(self, sender, args):
        selected = self.get_selected_plans()
        if not selected:
            forms.alert(
                u"Vui lòng tick chọn ít nhất 1 Wall Type cần chỉnh sửa trước khi bấm Áp dụng.",
                title="Edit Wall",
            )
            return
        self.action = "apply"
        self.Close()

    def _on_cancel(self, sender, args):
        self.action = None
        self.Close()


# ============================================================================
# EXECUTION & MAIN WORKFLOW
# ============================================================================
def execute_edit_wall_plans(selected_plans):
    updated_names = []
    unchanged_names = []
    failed_items = []

    t = DB.Transaction(doc, "Edit Wall Type Assembly")
    t.Start()
    try:
        for plan in selected_plans:
            if not plan.has_changes:
                unchanged_names.append(plan.type_name)
                continue
            try:
                ok, err = apply_assembly_plan(plan.wall_type, plan)
                if ok:
                    updated_names.append(plan.type_name)
                else:
                    failed_items.append((plan.type_name, err))
            except Exception as ex:
                failed_items.append((plan.type_name, to_unicode(str(ex))))

        if updated_names:
            t.Commit()
        else:
            t.RollBack()
    except Exception as outer_ex:
        if t.HasStarted():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi cập nhật Wall Type:\n{}".format(
                to_unicode(str(outer_ex))
            ),
            title="Edit Wall",
        )
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass

    lines = [
        u"Hoàn tất chỉnh sửa cấu tạo lớp (Edit Assembly):",
        u"• Đã cập nhật thành công: {} Wall Type".format(len(updated_names)),
    ]
    if unchanged_names:
        lines.append(
            u"• Đã đạt chuẩn sẵn (bỏ qua): {} Wall Type".format(
                len(unchanged_names)
            )
        )
    if failed_items:
        lines.append(u"• Lỗi không thể áp dụng: {} Wall Type".format(len(failed_items)))

    if updated_names:
        preview_list = updated_names[:12]
        lines.append(u"\nDanh sách Wall Type đã cập nhật:")
        for nm in preview_list:
            lines.append(u"  - {}".format(nm))
        if len(updated_names) > 12:
            lines.append(
                u"  ... và {} Wall Type khác.".format(len(updated_names) - 12)
            )

    if failed_items:
        lines.append(u"\nChi tiết lỗi:")
        for nm, err in failed_items[:8]:
            lines.append(u"  - {}: {}".format(nm, err))

    forms.alert(u"\n".join(lines), title="Edit Wall")


def main():
    if doc is None or uidoc is None:
        return

    if doc.IsFamilyDocument:
        forms.alert(
            u"Tool Edit Wall chỉ hoạt động trong môi trường Project (.rvt).",
            title="Edit Wall",
        )
        return

    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
    current_filter = DEFAULT_FILTER_KEYWORD
    forced_ids = set()

    # Nếu người dùng đã quét chọn sẵn tường trên View mà tên Type không chứa "内壁",
    # vẫn giữ mặc định "内壁" trừ khi không có Type nào chứa "内壁" trong dự án thì gợi ý thuận tiện.
    while True:
        plans = collect_basic_wall_plans(doc, prevent_resplit=True)
        if not plans:
            forms.alert(
                u"Không tìm thấy Basic Wall Type nào trong dự án hiện tại.",
                title="Edit Wall",
            )
            return

        win = EditWallWindow(
            xaml_path,
            plans,
            initial_filter=current_filter,
            forced_type_ids=forced_ids,
        )
        if forced_ids:
            for p in plans:
                if p.type_id_val in forced_ids and p.is_editable:
                    p.is_checked = True
            win._rebuild_list()

        win.ShowDialog()

        if win.action == "pick_walls":
            current_filter = win._get_filter_keyword()
            picked_ids = pick_basic_wall_type_ids_from_view()
            if picked_ids:
                forced_ids = picked_ids
                current_filter = u""
            continue

        if win.action == "apply":
            selected_plans = win.get_selected_plans()
            execute_edit_wall_plans(selected_plans)
            break

        break


if __name__ == "__main__":
    main()
