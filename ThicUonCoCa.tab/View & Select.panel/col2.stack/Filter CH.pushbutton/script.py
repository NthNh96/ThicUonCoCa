# -*- coding: utf-8 -*-
from __future__ import division

import colorsys
import os
import re

import clr

clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Drawing")
clr.AddReference("System.Windows.Forms")

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Color as RevitColor,
    ElementId,
    ElementParameterFilter,
    FillPatternElement,
    FillPatternTarget,
    FilteredElementCollector,
    FilterRule,
    NamingUtils,
    OverrideGraphicSettings,
    ParameterFilterElement,
    ParameterFilterRuleFactory,
    Transaction,
    View,
    ViewType,
)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import forms
from System.Collections.Generic import List
from System.Drawing import Color as WinColor
from System.Windows import (
    CornerRadius,
    FontWeights,
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    TextTrimming,
    TextWrapping,
    Thickness,
    VerticalAlignment,
    Visibility,
)
from System.Windows.Controls import (
    Border,
    Button,
    CheckBox,
    ColumnDefinition,
    ComboBox,
    Grid,
    Orientation,
    StackPanel,
    TextBlock,
    TextBox,
)
from System.Windows.Forms import ColorDialog, DialogResult as WinDialogResult
from System.Windows.Input import Cursors
from System.Windows.Media import (
    BrushConverter,
    Color as WpfColor,
    SolidColorBrush,
)


TOOL_TITLE = u"Filter Trần Theo Độ Cao"
FEET_TO_MM = 304.8
RULE_EPSILON_FT = 1e-4  # ~0.03 mm
INVALID_NAME_RE = re.compile(r'[\\:\{\}\[\]\|;<>?`~]')

NON_GRAPHIC_VIEW_TYPES = set(
    vt
    for vt in (
        getattr(ViewType, name, None)
        for name in (
            "Schedule",
            "ColumnSchedule",
            "PanelSchedule",
            "DrawingSheet",
            "Legend",
            "DraftingView",
            "Report",
            "ProjectBrowser",
            "SystemBrowser",
            "Internal",
            "Undefined",
            "CostReport",
            "LoadsReport",
            "PresureLossReport",
            "Rendering",
            "Walkthrough",
            "SystemsAnalysisReport",
        )
    )
    if vt is not None
)

DEFAULT_PALETTE = [
    (255, 199, 206),  # Hồng phấn
    (198, 239, 206),  # Xanh lá dịu
    (189, 215, 238),  # Xanh dương nhạt
    (255, 235, 156),  # Vàng kem
    (221, 204, 245),  # Tím lavender
    (252, 213, 180),  # Cam đào
    (183, 235, 232),  # Xanh ngọc mint
    (244, 184, 218),  # Hồng cánh sen nhạt
    (216, 232, 168),  # Xanh cốm
    (180, 198, 231),  # Xanh trời dịu
    (248, 203, 173),  # Cam san hô nhạt
    (217, 217, 217),  # Xám sáng
    (169, 224, 191),  # Lục bảo nhạt
    (242, 178, 178),  # Đỏ san hô nhạt
    (207, 226, 243),  # Xanh băng
    (234, 209, 220),  # Tím hồng phấn
]

_BRUSH_CONVERTER = BrushConverter()


def make_brush(hex_color):
    return _BRUSH_CONVERTER.ConvertFromString(hex_color)


def rgb_to_brush(rgb):
    r, g, b = rgb
    return SolidColorBrush(WpfColor.FromRgb(int(r), int(g), int(b)))


def rgb_to_hex(rgb):
    r, g, b = rgb
    return u"#{:02X}{:02X}{:02X}".format(int(r), int(g), int(b))


def get_contrast_text_brush(rgb):
    r, g, b = rgb
    yiq = ((r * 299) + (g * 587) + (b * 114)) / 1000.0
    if yiq >= 145:
        return make_brush("#0F172A")
    return make_brush("#FFFFFF")


def get_palette_color(index):
    if index < len(DEFAULT_PALETTE):
        return DEFAULT_PALETTE[index]
    hue = ((index * 0.618033988749895) % 1.0)
    r, g, b = colorsys.hsv_to_rgb(hue, 0.36, 0.94)
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def get_id_val(elem_id):
    """Lấy giá trị số của ElementId tương thích cả Revit cũ và Revit 2024+."""
    if elem_id is None:
        return -1
    if hasattr(elem_id, "Value"):
        return elem_id.Value
    return elem_id.IntegerValue


def is_valid_element_id(elem_id):
    if elem_id is None:
        return False
    return elem_id != ElementId.InvalidElementId and get_id_val(elem_id) != -1


def format_height_mm(height_mm):
    rounded_int = int(round(height_mm))
    if abs(height_mm - rounded_int) < 0.05:
        return u"{}".format(rounded_int)
    text = u"{:.1f}".format(height_mm)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def normalize_height_key(height_ft):
    mm_val = height_ft * FEET_TO_MM
    rounded_int = int(round(mm_val))
    if abs(mm_val - rounded_int) < 0.05:
        return float(rounded_int)
    return round(mm_val, 1)


def is_valid_revit_name(name):
    if not name or not name.strip():
        return False
    if INVALID_NAME_RE.search(name):
        return False
    try:
        return bool(NamingUtils.IsValidName(name))
    except Exception:
        return True


def collect_ceiling_heights(doc):
    """Quét toàn bộ Ceiling trong model và gom nhóm theo Height Offset From Level."""
    ceilings = (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    groups = {}
    total_count = 0

    for ceil in ceilings:
        if ceil is None or not ceil.IsValidObject:
            continue
        param = ceil.get_Parameter(BuiltInParameter.CEILING_HEIGHTABOVELEVEL_PARAM)
        if param is None or not param.HasValue:
            continue
        try:
            height_ft = param.AsDouble()
        except Exception:
            continue

        total_count += 1
        key_mm = normalize_height_key(height_ft)
        if key_mm not in groups:
            groups[key_mm] = {
                "height_mm": key_mm,
                "height_str": format_height_mm(key_mm),
                "height_ft": key_mm / FEET_TO_MM,
                "count": 0,
            }
        groups[key_mm]["count"] += 1

    sorted_items = sorted(groups.values(), key=lambda x: x["height_mm"])
    return sorted_items, total_count


def collect_existing_filters(doc):
    """Lấy map tên (lowercase) -> ParameterFilterElement hiện có trong document."""
    result = {}
    for pfe in FilteredElementCollector(doc).OfClass(ParameterFilterElement).ToElements():
        if pfe is None or not pfe.IsValidObject:
            continue
        name = pfe.Name
        if name:
            result[name.strip().lower()] = pfe
    return result


def find_obsolete_ceiling_filters(existing_filters, prefix, current_row_names):
    """
    Tìm các ParameterFilterElement thuộc category OST_Ceilings có tên khớp '<prefix><số>'
    nhưng độ cao trần đó không còn tồn tại trong model hiện tại.
    """
    p = (prefix or u"").strip()
    if not p:
        return []

    ceil_cat_val = get_id_val(ElementId(BuiltInCategory.OST_Ceilings))
    pattern = re.compile(u"^{}-?\\d+(?:\\.\\d+)?$".format(re.escape(p)), re.IGNORECASE)
    active_names = set(n.strip().lower() for n in current_row_names if n and n.strip())

    obsolete = []
    for key, pfe in existing_filters.items():
        if pfe is None or not pfe.IsValidObject:
            continue
        if key in active_names:
            continue
        fname = (pfe.Name or u"").strip()
        if not pattern.match(fname):
            continue
        try:
            cats = list(pfe.GetCategories())
            if len(cats) != 1 or get_id_val(cats[0]) != ceil_cat_val:
                continue
        except Exception:
            continue
        obsolete.append(pfe)

    obsolete.sort(key=lambda x: (x.Name or u"").lower())
    return obsolete


def collect_fill_patterns(doc):
    """
    Thu thập toàn bộ FillPatternElement trong document:
    - fg_patterns: <No Override> + <Solid fill> + Drafting patterns + Model patterns (Surface Foreground)
    - bg_patterns: <No Override> + <Solid fill> + Drafting patterns (Surface Background chỉ hỗ trợ Drafting)
    - solid_id: ElementId của Solid fill (Drafting) nếu có
    """
    solid_entry = None
    drafting_entries = []
    model_entries = []

    for fpe in FilteredElementCollector(doc).OfClass(FillPatternElement).ToElements():
        if fpe is None or not fpe.IsValidObject:
            continue
        try:
            pat = fpe.GetFillPattern()
            if pat is None:
                continue
            name = fpe.Name or pat.Name or u""
            if not name:
                continue
            entry = {
                "label": name,
                "id": fpe.Id,
                "id_val": get_id_val(fpe.Id),
                "is_solid": bool(pat.IsSolidFill),
                "target": pat.Target,
            }
            if pat.IsSolidFill and pat.Target == FillPatternTarget.Drafting:
                if solid_entry is None:
                    solid_entry = entry
                else:
                    drafting_entries.append(entry)
            elif pat.Target == FillPatternTarget.Drafting:
                drafting_entries.append(entry)
            elif pat.Target == FillPatternTarget.Model:
                entry["label"] = u"{} [Model]".format(name)
                model_entries.append(entry)
        except Exception:
            continue

    drafting_entries.sort(key=lambda x: x["label"].lower())
    model_entries.sort(key=lambda x: x["label"].lower())

    no_override = {
        "label": u"<No Override>",
        "id": None,
        "id_val": -1,
        "is_solid": False,
        "target": None,
    }

    bg_patterns = [no_override]
    fg_patterns = [no_override]

    if solid_entry is not None:
        bg_patterns.append(solid_entry)
        fg_patterns.append(solid_entry)

    bg_patterns.extend(drafting_entries)
    fg_patterns.extend(drafting_entries)
    fg_patterns.extend(model_entries)

    solid_id = solid_entry["id"] if solid_entry is not None else None
    return fg_patterns, bg_patterns, solid_id


def collect_view_templates(doc):
    """Thu thập toàn bộ View Template hỗ trợ Filters kèm số lượng view đang sử dụng."""
    all_views = FilteredElementCollector(doc).OfClass(View).ToElements()

    usage_counts = {}
    templates = []

    for v in all_views:
        if v is None or not v.IsValidObject:
            continue
        if v.IsTemplate:
            if v.ViewType in NON_GRAPHIC_VIEW_TYPES:
                continue
            try:
                if hasattr(v, "AreGraphicsOverridesAllowed") and not v.AreGraphicsOverridesAllowed():
                    continue
            except Exception:
                pass
            templates.append(v)
        else:
            try:
                vt_id = v.ViewTemplateId
                if is_valid_element_id(vt_id):
                    iv = get_id_val(vt_id)
                    usage_counts[iv] = usage_counts.get(iv, 0) + 1
            except Exception:
                pass

    items = []
    for vt in templates:
        vt_val = get_id_val(vt.Id)
        is_ceiling = vt.ViewType == ViewType.CeilingPlan
        items.append({
            "view": vt,
            "id": vt.Id,
            "id_val": vt_val,
            "name": vt.Name or u"",
            "view_type": vt.ViewType,
            "view_type_label": u"{}".format(vt.ViewType),
            "is_ceiling": is_ceiling,
            "usage_count": usage_counts.get(vt_val, 0),
        })

    items.sort(key=lambda x: (0 if x["is_ceiling"] else 1, x["name"].lower()))
    return items


def read_filter_surface_from_view(view, filter_id):
    """Đọc Surface Foreground & Background (Visible, PatternId, RGB) hiện đang gán trên view/template."""
    try:
        if not view.IsFilterApplied(filter_id):
            return None
        ogs = view.GetFilterOverrides(filter_id)
        if ogs is None:
            return None

        fg_pat_id = None
        fg_rgb = None
        fg_visible = True
        bg_pat_id = None
        bg_rgb = None
        bg_visible = True

        if hasattr(ogs, "IsSurfaceForegroundPatternVisible"):
            fg_visible = bool(ogs.IsSurfaceForegroundPatternVisible)
        if hasattr(ogs, "SurfaceForegroundPatternId"):
            pid = ogs.SurfaceForegroundPatternId
            if is_valid_element_id(pid):
                fg_pat_id = pid
        if hasattr(ogs, "SurfaceForegroundPatternColor"):
            c = ogs.SurfaceForegroundPatternColor
            if c is not None and c.IsValid:
                fg_rgb = (int(c.Red), int(c.Green), int(c.Blue))

        if hasattr(ogs, "IsSurfaceBackgroundPatternVisible"):
            bg_visible = bool(ogs.IsSurfaceBackgroundPatternVisible)
        if hasattr(ogs, "SurfaceBackgroundPatternId"):
            pid = ogs.SurfaceBackgroundPatternId
            if is_valid_element_id(pid):
                bg_pat_id = pid
        if hasattr(ogs, "SurfaceBackgroundPatternColor"):
            c = ogs.SurfaceBackgroundPatternColor
            if c is not None and c.IsValid:
                bg_rgb = (int(c.Red), int(c.Green), int(c.Blue))

        return {
            "fg_visible": fg_visible,
            "fg_pattern_id": fg_pat_id,
            "fg_rgb": fg_rgb,
            "bg_visible": bg_visible,
            "bg_pattern_id": bg_pat_id,
            "bg_rgb": bg_rgb,
        }
    except Exception:
        return None


def build_override_graphics(
    fg_pattern_id,
    fg_rgb,
    fg_visible,
    bg_pattern_id,
    bg_rgb,
    bg_visible,
):
    """Tạo OverrideGraphicSettings riêng cho Surface Foreground và Surface Background."""
    ogs = OverrideGraphicSettings()
    has_surface_api = hasattr(ogs, "SetSurfaceBackgroundPatternId")

    if has_surface_api:
        if fg_pattern_id is not None:
            ogs.SetSurfaceForegroundPatternId(fg_pattern_id)
        if fg_rgb is not None:
            r, g, b = fg_rgb
            ogs.SetSurfaceForegroundPatternColor(RevitColor(int(r), int(g), int(b)))
        if hasattr(ogs, "SetSurfaceForegroundPatternVisible"):
            ogs.SetSurfaceForegroundPatternVisible(bool(fg_visible))

        if bg_pattern_id is not None:
            ogs.SetSurfaceBackgroundPatternId(bg_pattern_id)
        if bg_rgb is not None:
            r, g, b = bg_rgb
            ogs.SetSurfaceBackgroundPatternColor(RevitColor(int(r), int(g), int(b)))
        if hasattr(ogs, "SetSurfaceBackgroundPatternVisible"):
            ogs.SetSurfaceBackgroundPatternVisible(bool(bg_visible))
    else:
        pat_id = fg_pattern_id if fg_pattern_id is not None else bg_pattern_id
        rgb = fg_rgb if fg_rgb is not None else bg_rgb
        if pat_id is not None and hasattr(ogs, "SetProjectionFillPatternId"):
            ogs.SetProjectionFillPatternId(pat_id)
        if rgb is not None and hasattr(ogs, "SetProjectionFillColor"):
            r, g, b = rgb
            ogs.SetProjectionFillColor(RevitColor(int(r), int(g), int(b)))
        if hasattr(ogs, "SetProjectionFillPatternVisible"):
            ogs.SetProjectionFillPatternVisible(bool(fg_visible or bg_visible))

    return ogs


def ensure_vg_filters_included(view_template):
    """Đảm bảo mục 'V/G Overrides Filters' được bật Include trên View Template."""
    try:
        filters_param_val = int(BuiltInParameter.VIS_GRAPHICS_FILTERS)
        non_ctrl = list(view_template.GetNonControlledTemplateParameterIds())
        if not any(get_id_val(pid) == filters_param_val for pid in non_ctrl):
            return False

        updated = List[ElementId]()
        for pid in non_ctrl:
            if get_id_val(pid) != filters_param_val:
                updated.Add(pid)
        view_template.SetNonControlledTemplateParameterIds(updated)
        return True
    except Exception:
        return False


def create_or_update_ceiling_filter(doc, filter_name, height_ft, existing_filters):
    """Tạo mới hoặc cập nhật ParameterFilterElement cho Ceiling theo chiều cao."""
    cat_ids = List[ElementId]()
    cat_ids.Add(ElementId(BuiltInCategory.OST_Ceilings))

    param_id = ElementId(BuiltInParameter.CEILING_HEIGHTABOVELEVEL_PARAM)
    rule = ParameterFilterRuleFactory.CreateEqualsRule(
        param_id, float(height_ft), float(RULE_EPSILON_FT)
    )
    elem_filter = ElementParameterFilter(rule)

    key = filter_name.strip().lower()
    existing = existing_filters.get(key)

    if existing is not None and existing.IsValidObject:
        existing.SetCategories(cat_ids)
        try:
            existing.SetElementFilter(elem_filter)
        except Exception:
            rules = List[FilterRule]()
            rules.Add(rule)
            existing.SetRules(rules)
        return existing, False

    pfe = ParameterFilterElement.Create(doc, filter_name, cat_ids)
    try:
        pfe.SetElementFilter(elem_filter)
    except Exception:
        rules = List[FilterRule]()
        rules.Add(rule)
        pfe.SetRules(rules)

    existing_filters[key] = pfe
    return pfe, True


class CeilingFilterWindow(forms.WPFWindow):
    def __init__(
        self,
        xaml_path,
        doc,
        active_view,
        height_items,
        total_ceilings,
        existing_filters,
        vt_items,
        fg_patterns,
        bg_patterns,
        solid_id,
    ):
        forms.WPFWindow.__init__(self, xaml_path)

        self._doc = doc
        self._active_view = active_view
        self._existing_filters = existing_filters
        self._vt_items = vt_items
        self._fg_patterns = fg_patterns
        self._bg_patterns = bg_patterns
        self._solid_id = solid_id
        self._solid_fg_index = self._find_pattern_index(fg_patterns, solid_id)
        self._solid_bg_index = self._find_pattern_index(bg_patterns, solid_id)
        self._suppress_name_event = False
        self.result_plan = None

        self._height_rows = []
        self._vt_rows = []

        self.txt_subtitle.Text = u"Tìm thấy {} độ cao trần từ {} đối tượng Ceiling trong model.".format(
            len(height_items), total_ceilings
        )
        self.txt_ceiling_badge.Text = u"{} cao độ · {} trần".format(
            len(height_items), total_ceilings
        )

        # Xác định View Template mặc định từ Active View (nếu có)
        default_vt_val = None
        if active_view is not None and active_view.IsValidObject:
            if active_view.IsTemplate:
                default_vt_val = get_id_val(active_view.Id)
            elif is_valid_element_id(active_view.ViewTemplateId):
                default_vt_val = get_id_val(active_view.ViewTemplateId)

        has_ceiling_vt = any(item["is_ceiling"] for item in vt_items)
        if not has_ceiling_vt:
            self.chk_show_all_vt.IsChecked = True

        self._build_height_rows(height_items)
        self._build_template_rows(vt_items, default_vt_val, has_ceiling_vt)
        self._bind_events()

        # Tự đồng bộ Visible, Pattern & Color nếu Active View Template đang có sẵn các Filter này
        selected_vts = self._get_selected_vt_views()
        if len(selected_vts) == 1:
            self._sync_existing_overrides_from_template(selected_vts[0])

        self._refresh_all_rows_visual()
        self._refresh_template_visibility()
        self._update_counters()

    def _find_pattern_index(self, pattern_list, pattern_id):
        if pattern_id is None:
            return 0
        target_val = get_id_val(pattern_id)
        for idx, item in enumerate(pattern_list):
            if item["id_val"] == target_val:
                return idx
        return 0

    def _create_pattern_color_cell(self, pattern_list, default_pat_idx, tooltip_prefix):
        """Tạo khối chọn Pattern (trên) và Color + nút xóa màu (dưới) cho 1 mục Surface."""
        panel = StackPanel()
        panel.Orientation = Orientation.Vertical
        panel.VerticalAlignment = VerticalAlignment.Center
        panel.Margin = Thickness(5, 0, 5, 0)

        cmb = ComboBox()
        cmb.Height = 23
        cmb.FontSize = 11
        cmb.VerticalContentAlignment = VerticalAlignment.Center
        cmb.Padding = Thickness(6, 1, 6, 1)
        cmb.ToolTip = u"{}: Chọn loại Fill Pattern".format(tooltip_prefix)
        for p in pattern_list:
            cmb.Items.Add(p["label"])
        cmb.SelectedIndex = default_pat_idx if default_pat_idx < len(pattern_list) else 0
        panel.Children.Add(cmb)

        color_grid = Grid()
        color_grid.Margin = Thickness(0, 4, 0, 0)
        c0 = ColumnDefinition()
        c0.Width = GridLength(1, GridUnitType.Star)
        c1 = ColumnDefinition()
        c1.Width = GridLength(27)
        color_grid.ColumnDefinitions.Add(c0)
        color_grid.ColumnDefinitions.Add(c1)

        btn_color = Button()
        btn_color.Height = 23
        btn_color.Cursor = Cursors.Hand
        btn_color.FontSize = 10.5
        btn_color.FontWeight = FontWeights.SemiBold
        btn_color.BorderThickness = Thickness(1)
        btn_color.ToolTip = u"{}: Click để chọn màu".format(tooltip_prefix)
        Grid.SetColumn(btn_color, 0)
        color_grid.Children.Add(btn_color)

        btn_clear = Button()
        btn_clear.Content = u"×"
        btn_clear.Style = self.FindResource("ClearColorBtn")
        btn_clear.Margin = Thickness(3, 0, 0, 0)
        btn_clear.ToolTip = u"Bỏ chọn màu (<No Override>)"
        Grid.SetColumn(btn_clear, 1)
        color_grid.Children.Add(btn_clear)

        panel.Children.Add(color_grid)
        return panel, cmb, btn_color, btn_clear

    def _build_height_rows(self, height_items):
        prefix = self.txt_prefix.Text or u""
        self.pnl_heights.Children.Clear()
        self._height_rows = []

        for idx, item in enumerate(height_items):
            bg_rgb = get_palette_color(idx)
            default_name = u"{}{}".format(prefix, item["height_str"])

            row_border = Border()
            row_border.Padding = Thickness(10, 6, 10, 6)
            row_border.BorderBrush = make_brush("#E2E8F0")
            row_border.BorderThickness = Thickness(0, 0, 0, 1)
            row_border.Background = make_brush("#FFFFFF" if idx % 2 == 0 else "#FAFCFF")

            grid = Grid()
            col_widths = [
                GridLength(26),
                GridLength(74),
                GridLength(36),
                GridLength(106),
                GridLength(58),
                GridLength(1, GridUnitType.Star),
                GridLength(1, GridUnitType.Star),
            ]
            for width in col_widths:
                cd = ColumnDefinition()
                cd.Width = width
                grid.ColumnDefinitions.Add(cd)

            # Col 0: CheckBox
            chk = CheckBox()
            chk.IsChecked = True
            chk.VerticalAlignment = VerticalAlignment.Center
            chk.HorizontalAlignment = HorizontalAlignment.Center
            Grid.SetColumn(chk, 0)
            grid.Children.Add(chk)

            # Col 1: Height (mm)
            txt_h = TextBlock()
            txt_h.Text = u"{} mm".format(item["height_str"])
            txt_h.FontWeight = FontWeights.SemiBold
            txt_h.Foreground = make_brush("#0F172A")
            txt_h.VerticalAlignment = VerticalAlignment.Center
            Grid.SetColumn(txt_h, 1)
            grid.Children.Add(txt_h)

            # Col 2: Count badge
            cnt_border = Border()
            cnt_border.Background = make_brush("#F1F5F9")
            cnt_border.CornerRadius = CornerRadius(8)
            cnt_border.Padding = Thickness(6, 1, 6, 1)
            cnt_border.HorizontalAlignment = HorizontalAlignment.Center
            cnt_border.VerticalAlignment = VerticalAlignment.Center
            txt_cnt = TextBlock()
            txt_cnt.Text = u"{}".format(item["count"])
            txt_cnt.FontSize = 11
            txt_cnt.Foreground = make_brush("#475569")
            cnt_border.Child = txt_cnt
            Grid.SetColumn(cnt_border, 2)
            grid.Children.Add(cnt_border)

            # Col 3: Filter Name TextBox
            tb_name = TextBox()
            tb_name.Text = default_name
            tb_name.Height = 26
            tb_name.VerticalContentAlignment = VerticalAlignment.Center
            tb_name.Padding = Thickness(6, 0, 6, 0)
            tb_name.Margin = Thickness(4, 0, 4, 0)
            tb_name.BorderBrush = make_brush("#CBD5E1")
            tb_name.FontWeight = FontWeights.SemiBold
            tb_name.Foreground = make_brush("#0F172A")
            Grid.SetColumn(tb_name, 3)
            grid.Children.Add(tb_name)

            # Col 4: Status badge
            bdg_status = Border()
            bdg_status.CornerRadius = CornerRadius(9)
            bdg_status.Padding = Thickness(5, 1, 5, 1)
            bdg_status.BorderThickness = Thickness(1)
            bdg_status.HorizontalAlignment = HorizontalAlignment.Center
            bdg_status.VerticalAlignment = VerticalAlignment.Center
            txt_status = TextBlock()
            txt_status.FontSize = 10
            txt_status.FontWeight = FontWeights.SemiBold
            bdg_status.Child = txt_status
            Grid.SetColumn(bdg_status, 4)
            grid.Children.Add(bdg_status)

            # Col 5: Surface Foreground (Pattern + Color)
            fg_panel, cmb_fg, btn_fg_color, btn_fg_clear = self._create_pattern_color_cell(
                pattern_list=self._fg_patterns,
                default_pat_idx=0,
                tooltip_prefix=u"Surface Foreground ({} mm)".format(item["height_str"]),
            )
            Grid.SetColumn(fg_panel, 5)
            grid.Children.Add(fg_panel)

            # Col 6: Surface Background (Pattern + Color)
            bg_panel, cmb_bg, btn_bg_color, btn_bg_clear = self._create_pattern_color_cell(
                pattern_list=self._bg_patterns,
                default_pat_idx=self._solid_bg_index,
                tooltip_prefix=u"Surface Background ({} mm)".format(item["height_str"]),
            )
            Grid.SetColumn(bg_panel, 6)
            grid.Children.Add(bg_panel)

            row_border.Child = grid
            self.pnl_heights.Children.Add(row_border)

            row_state = {
                "index": idx,
                "height_mm": item["height_mm"],
                "height_str": item["height_str"],
                "height_ft": item["height_ft"],
                "count": item["count"],
                "fg_rgb": None,
                "bg_rgb": bg_rgb,
                "custom_name": False,
                "row_border": row_border,
                "chk": chk,
                "txt_h": txt_h,
                "cnt_border": cnt_border,
                "tb_name": tb_name,
                "bdg_status": bdg_status,
                "txt_status": txt_status,
                "fg_panel": fg_panel,
                "cmb_fg": cmb_fg,
                "btn_fg_color": btn_fg_color,
                "btn_fg_clear": btn_fg_clear,
                "bg_panel": bg_panel,
                "cmb_bg": cmb_bg,
                "btn_bg_color": btn_bg_color,
                "btn_bg_clear": btn_bg_clear,
            }

            self._apply_color_button_ui(row_state, "fg")
            self._apply_color_button_ui(row_state, "bg")
            self._update_row_status_badge(row_state)

            chk.Checked += self._on_selection_changed
            chk.Unchecked += self._on_selection_changed
            tb_name.TextChanged += self._make_name_changed_handler(row_state)

            btn_fg_color.Click += self._make_color_click_handler(row_state, "fg")
            btn_fg_clear.Click += self._make_color_clear_handler(row_state, "fg")
            btn_bg_color.Click += self._make_color_click_handler(row_state, "bg")
            btn_bg_clear.Click += self._make_color_clear_handler(row_state, "bg")

            self._height_rows.append(row_state)

    def _build_template_rows(self, vt_items, default_vt_val, has_ceiling_vt):
        self.pnl_templates.Children.Clear()
        self._vt_rows = []

        if not vt_items:
            tb_empty = TextBlock()
            tb_empty.Text = u"Model chưa có View Template nào hỗ trợ Filter."
            tb_empty.Foreground = make_brush("#94A3B8")
            tb_empty.Margin = Thickness(12, 16, 12, 16)
            tb_empty.TextWrapping = TextWrapping.Wrap
            self.pnl_templates.Children.Add(tb_empty)
            return

        for idx, item in enumerate(vt_items):
            row_border = Border()
            row_border.Padding = Thickness(10, 6, 10, 6)
            row_border.BorderBrush = make_brush("#F1F5F9")
            row_border.BorderThickness = Thickness(0, 0, 0, 1)
            row_border.Background = make_brush("#FFFFFF" if idx % 2 == 0 else "#FAFCFF")

            grid = Grid()
            c0 = ColumnDefinition()
            c0.Width = GridLength(24)
            c1 = ColumnDefinition()
            c1.Width = GridLength(1, GridUnitType.Star)
            c2 = ColumnDefinition()
            c2.Width = GridLength(1, GridUnitType.Auto)
            grid.ColumnDefinitions.Add(c0)
            grid.ColumnDefinitions.Add(c1)
            grid.ColumnDefinitions.Add(c2)

            chk = CheckBox()
            is_default_selected = False
            if default_vt_val is not None and item["id_val"] == default_vt_val:
                if item["is_ceiling"] or not has_ceiling_vt:
                    is_default_selected = True
            chk.IsChecked = is_default_selected
            chk.VerticalAlignment = VerticalAlignment.Center
            Grid.SetColumn(chk, 0)
            grid.Children.Add(chk)

            sp_info = StackPanel()
            sp_info.Orientation = Orientation.Vertical
            sp_info.VerticalAlignment = VerticalAlignment.Center
            sp_info.Margin = Thickness(2, 0, 6, 0)

            txt_name = TextBlock()
            txt_name.Text = item["name"]
            txt_name.FontWeight = FontWeights.SemiBold
            txt_name.Foreground = make_brush("#0F172A")
            txt_name.TextTrimming = TextTrimming.CharacterEllipsis
            txt_name.ToolTip = item["name"]
            sp_info.Children.Add(txt_name)

            sub_parts = []
            if item["is_ceiling"]:
                sub_parts.append(u"Ceiling Plan")
            else:
                sub_parts.append(item["view_type_label"])
            if item["usage_count"] > 0:
                sub_parts.append(u"{} view đang dùng".format(item["usage_count"]))
            else:
                sub_parts.append(u"chưa gán view")

            txt_sub = TextBlock()
            txt_sub.Text = u" · ".join(sub_parts)
            txt_sub.FontSize = 10.5
            txt_sub.Foreground = make_brush("#64748B")
            sp_info.Children.Add(txt_sub)

            Grid.SetColumn(sp_info, 1)
            grid.Children.Add(sp_info)

            if item["is_ceiling"]:
                bdg = Border()
                bdg.Background = make_brush("#FCE3EE")
                bdg.BorderBrush = make_brush("#F3A6C8")
                bdg.BorderThickness = Thickness(1)
                bdg.CornerRadius = CornerRadius(8)
                bdg.Padding = Thickness(6, 1, 6, 1)
                bdg.VerticalAlignment = VerticalAlignment.Center
                txt_b = TextBlock()
                txt_b.Text = u"RCP"
                txt_b.FontSize = 10
                txt_b.FontWeight = FontWeights.Bold
                txt_b.Foreground = make_brush("#B80D57")
                bdg.Child = txt_b
                Grid.SetColumn(bdg, 2)
                grid.Children.Add(bdg)

            row_border.Child = grid
            self.pnl_templates.Children.Add(row_border)

            vt_state = {
                "item": item,
                "row_border": row_border,
                "chk": chk,
            }

            chk.Checked += self._on_selection_changed
            chk.Unchecked += self._on_selection_changed

            self._vt_rows.append(vt_state)

    def _apply_color_button_ui(self, row_state, layer):
        rgb = row_state["{}_rgb".format(layer)]
        btn = row_state["btn_{}_color".format(layer)]
        btn_clear = row_state["btn_{}_clear".format(layer)]

        if rgb is None:
            btn.Background = make_brush("#FFFFFF")
            btn.BorderBrush = make_brush("#CBD5E1")
            btn.Foreground = make_brush("#94A3B8")
            btn.Content = u"<No Override>"
            btn_clear.IsEnabled = False
        else:
            btn.Background = rgb_to_brush(rgb)
            btn.BorderBrush = make_brush("#94A3B8")
            btn.Foreground = get_contrast_text_brush(rgb)
            btn.Content = rgb_to_hex(rgb)
            btn_clear.IsEnabled = True

    def _update_row_status_badge(self, row_state):
        name = (row_state["tb_name"].Text or u"").strip()
        bdg = row_state["bdg_status"]
        txt = row_state["txt_status"]

        if not is_valid_revit_name(name):
            bdg.Background = make_brush("#FEE2E2")
            bdg.BorderBrush = make_brush("#FCA5A5")
            txt.Foreground = make_brush("#B91C1C")
            txt.Text = u"Lỗi"
            return

        if name.lower() in self._existing_filters:
            bdg.Background = make_brush("#E6F7F1")
            bdg.BorderBrush = make_brush("#7CE0BE")
            txt.Foreground = make_brush("#1B6E5E")
            txt.Text = u"Đã có"
        else:
            bdg.Background = make_brush("#FCE3EE")
            bdg.BorderBrush = make_brush("#F3A6C8")
            txt.Foreground = make_brush("#B80D57")
            txt.Text = u"Mới"

    def _make_name_changed_handler(self, row_state):
        def _handler(sender, args):
            if not self._suppress_name_event:
                prefix = self.txt_prefix.Text or u""
                expected = u"{}{}".format(prefix, row_state["height_str"])
                row_state["custom_name"] = (row_state["tb_name"].Text != expected)
            self._update_row_status_badge(row_state)
            self._update_counters()

        return _handler

    def _make_color_click_handler(self, row_state, layer):
        def _handler(sender, args):
            current = row_state["{}_rgb".format(layer)]
            if current is None:
                current = get_palette_color(row_state["index"])
            r, g, b = current
            dlg = ColorDialog()
            dlg.AllowFullOpen = True
            dlg.FullOpen = True
            dlg.Color = WinColor.FromArgb(int(r), int(g), int(b))
            if dlg.ShowDialog() == WinDialogResult.OK:
                c = dlg.Color
                row_state["{}_rgb".format(layer)] = (int(c.R), int(c.G), int(c.B))
                self._apply_color_button_ui(row_state, layer)

        return _handler

    def _make_color_clear_handler(self, row_state, layer):
        def _handler(sender, args):
            row_state["{}_rgb".format(layer)] = None
            self._apply_color_button_ui(row_state, layer)

        return _handler

    def _bind_events(self):
        self.txt_prefix.TextChanged += self.on_prefix_changed
        self.btn_auto_colors.Click += self.on_auto_colors
        self.chk_fg_visible.Checked += self.on_layer_visible_changed
        self.chk_fg_visible.Unchecked += self.on_layer_visible_changed
        self.chk_bg_visible.Checked += self.on_layer_visible_changed
        self.chk_bg_visible.Unchecked += self.on_layer_visible_changed
        self.btn_h_select_all.Click += self.on_h_select_all
        self.btn_h_select_none.Click += self.on_h_select_none
        self.btn_vt_select_all.Click += self.on_vt_select_all
        self.btn_vt_select_none.Click += self.on_vt_select_none
        self.txt_search_vt.TextChanged += self.on_vt_filter_changed
        self.chk_show_all_vt.Checked += self.on_vt_filter_changed
        self.chk_show_all_vt.Unchecked += self.on_vt_filter_changed
        self.btn_apply.Click += self.on_apply
        self.btn_cancel.Click += self.on_cancel

    def _on_selection_changed(self, sender, args):
        self._refresh_all_rows_visual()
        self._update_counters()

    def on_layer_visible_changed(self, sender, args):
        self._refresh_all_rows_visual()

    def _refresh_row_visual(self, row, fg_vis, bg_vis):
        checked = bool(row["chk"].IsChecked)
        if not checked:
            row["row_border"].Background = make_brush("#F8FAFC")
            row["txt_h"].Opacity = 0.35
            row["cnt_border"].Opacity = 0.35
            row["tb_name"].Opacity = 0.35
            row["tb_name"].IsEnabled = False
            row["bdg_status"].Opacity = 0.35
            row["fg_panel"].Opacity = 0.30
            row["fg_panel"].IsEnabled = False
            row["bg_panel"].Opacity = 0.30
            row["bg_panel"].IsEnabled = False
        else:
            row["row_border"].Background = make_brush(
                "#FFFFFF" if row["index"] % 2 == 0 else "#FAFCFF"
            )
            row["txt_h"].Opacity = 1.0
            row["cnt_border"].Opacity = 1.0
            row["tb_name"].Opacity = 1.0
            row["tb_name"].IsEnabled = True
            row["bdg_status"].Opacity = 1.0
            row["fg_panel"].Opacity = 1.0 if fg_vis else 0.45
            row["fg_panel"].IsEnabled = True
            row["bg_panel"].Opacity = 1.0 if bg_vis else 0.45
            row["bg_panel"].IsEnabled = True

    def _refresh_all_rows_visual(self):
        fg_vis = bool(self.chk_fg_visible.IsChecked)
        bg_vis = bool(self.chk_bg_visible.IsChecked)
        for row in self._height_rows:
            self._refresh_row_visual(row, fg_vis, bg_vis)

    def _get_obsolete_filters(self):
        current_names = [
            (r["tb_name"].Text or u"").strip() for r in self._height_rows
        ]
        return find_obsolete_ceiling_filters(
            existing_filters=self._existing_filters,
            prefix=self.txt_prefix.Text,
            current_row_names=current_names,
        )

    def on_prefix_changed(self, sender, args):
        prefix = self.txt_prefix.Text or u""
        self._suppress_name_event = True
        try:
            for row in self._height_rows:
                if not row["custom_name"]:
                    row["tb_name"].Text = u"{}{}".format(prefix, row["height_str"])
                self._update_row_status_badge(row)
        finally:
            self._suppress_name_event = False
        self._update_counters()

    def on_auto_colors(self, sender, args):
        target_idx = self.cmb_auto_color_target.SelectedIndex
        apply_bg = target_idx in (0, 2)
        apply_fg = target_idx in (1, 2)

        for idx, row in enumerate(self._height_rows):
            rgb = get_palette_color(idx)
            if apply_bg:
                row["bg_rgb"] = rgb
                if row["cmb_bg"].SelectedIndex <= 0 and self._solid_bg_index > 0:
                    row["cmb_bg"].SelectedIndex = self._solid_bg_index
                self._apply_color_button_ui(row, "bg")
            if apply_fg:
                row["fg_rgb"] = rgb
                if row["cmb_fg"].SelectedIndex <= 0 and self._solid_fg_index > 0:
                    row["cmb_fg"].SelectedIndex = self._solid_fg_index
                self._apply_color_button_ui(row, "fg")

    def _get_selected_vt_views(self):
        views = []
        for vt_row in self._vt_rows:
            if vt_row["row_border"].Visibility == Visibility.Visible and bool(vt_row["chk"].IsChecked):
                views.append(vt_row["item"]["view"])
        return views

    def _sync_existing_overrides_from_template(self, view_template):
        try:
            applied_ids = set(get_id_val(fid) for fid in view_template.GetFilters())
        except Exception:
            applied_ids = set()

        has_any_applied_in_list = False
        for row in self._height_rows:
            name = (row["tb_name"].Text or u"").strip().lower()
            pfe = self._existing_filters.get(name)
            if pfe is not None and get_id_val(pfe.Id) in applied_ids:
                has_any_applied_in_list = True
                break

        synced_visibility = False
        for row in self._height_rows:
            name = (row["tb_name"].Text or u"").strip().lower()
            pfe = self._existing_filters.get(name)
            if pfe is None:
                continue

            is_applied = get_id_val(pfe.Id) in applied_ids
            if has_any_applied_in_list and not is_applied:
                row["chk"].IsChecked = False
                continue

            info = read_filter_surface_from_view(view_template, pfe.Id)
            if info is None:
                continue

            if not synced_visibility:
                self.chk_fg_visible.IsChecked = bool(info["fg_visible"])
                self.chk_bg_visible.IsChecked = bool(info["bg_visible"])
                synced_visibility = True

            row["cmb_fg"].SelectedIndex = self._find_pattern_index(
                self._fg_patterns, info["fg_pattern_id"]
            )
            row["fg_rgb"] = info["fg_rgb"]
            self._apply_color_button_ui(row, "fg")

            row["cmb_bg"].SelectedIndex = self._find_pattern_index(
                self._bg_patterns, info["bg_pattern_id"]
            )
            row["bg_rgb"] = info["bg_rgb"]
            self._apply_color_button_ui(row, "bg")

    def on_h_select_all(self, sender, args):
        for row in self._height_rows:
            row["chk"].IsChecked = True
        self._refresh_all_rows_visual()
        self._update_counters()

    def on_h_select_none(self, sender, args):
        for row in self._height_rows:
            row["chk"].IsChecked = False
        self._refresh_all_rows_visual()
        self._update_counters()

    def on_vt_select_all(self, sender, args):
        for vt_row in self._vt_rows:
            if vt_row["row_border"].Visibility == Visibility.Visible:
                vt_row["chk"].IsChecked = True
        self._update_counters()

    def on_vt_select_none(self, sender, args):
        for vt_row in self._vt_rows:
            if vt_row["row_border"].Visibility == Visibility.Visible:
                vt_row["chk"].IsChecked = False
        self._update_counters()

    def on_vt_filter_changed(self, sender, args):
        self._refresh_template_visibility()
        self._update_counters()

    def _refresh_template_visibility(self):
        keyword = (self.txt_search_vt.Text or u"").strip().lower()
        show_all = bool(self.chk_show_all_vt.IsChecked)

        for vt_row in self._vt_rows:
            item = vt_row["item"]
            match_type = show_all or item["is_ceiling"]
            match_text = (not keyword) or (keyword in item["name"].lower())
            if match_type and match_text:
                vt_row["row_border"].Visibility = Visibility.Visible
            else:
                vt_row["row_border"].Visibility = Visibility.Collapsed

    def _update_counters(self):
        h_selected = 0
        h_remove_candidates = 0
        for r in self._height_rows:
            if bool(r["chk"].IsChecked):
                h_selected += 1
            else:
                fname = (r["tb_name"].Text or u"").strip().lower()
                if fname and fname in self._existing_filters:
                    h_remove_candidates += 1

        h_total = len(self._height_rows)
        self.txt_heights_count.Text = u"Đã chọn {}/{} độ cao trần".format(h_selected, h_total)

        vt_visible = sum(
            1 for r in self._vt_rows if r["row_border"].Visibility == Visibility.Visible
        )
        vt_selected = sum(
            1
            for r in self._vt_rows
            if r["row_border"].Visibility == Visibility.Visible and bool(r["chk"].IsChecked)
        )
        self.txt_vt_count.Text = u"Đã chọn {}/{} View Template đang hiển thị".format(
            vt_selected, vt_visible
        )

        obsolete_filters = self._get_obsolete_filters()
        parts = [u"Áp dụng {} Filter trên {} View Template".format(h_selected, vt_selected)]
        if h_remove_candidates > 0:
            parts.append(u"gỡ {} Filter bỏ chọn khỏi Template".format(h_remove_candidates))
        if obsolete_filters:
            obs_names = u", ".join(f.Name for f in obsolete_filters[:4])
            if len(obsolete_filters) > 4:
                obs_names += u"..."
            parts.append(
                u"xóa {} Filter không còn trong model ({})".format(
                    len(obsolete_filters), obs_names
                )
            )
        self.txt_summary.Text = u" · ".join(parts) + u"."

    def _get_selected_pattern_id(self, combo, pattern_list):
        idx = combo.SelectedIndex
        if idx is None or idx < 0 or idx >= len(pattern_list):
            return None
        return pattern_list[idx]["id"]

    def on_apply(self, sender, args):
        selected_heights = []
        remove_filter_names = []
        seen_names = set()

        for row in self._height_rows:
            fname = (row["tb_name"].Text or u"").strip()
            if not bool(row["chk"].IsChecked):
                if fname:
                    remove_filter_names.append(fname)
                continue

            if not is_valid_revit_name(fname):
                TaskDialog.Show(
                    TOOL_TITLE,
                    u"Tên Filter '{}' (độ cao {} mm) không hợp lệ.\n"
                    u"Tên không được để trống và không chứa các ký tự: \\ : {{ }} [ ] | ; < > ? ` ~".format(
                        fname, row["height_str"]
                    ),
                )
                return

            key = fname.lower()
            if key in seen_names:
                TaskDialog.Show(
                    TOOL_TITLE,
                    u"Tên Filter '{}' bị trùng giữa nhiều độ cao trần. Vui lòng đặt tên khác nhau.".format(
                        fname
                    ),
                )
                return
            seen_names.add(key)

            selected_heights.append({
                "height_mm": row["height_mm"],
                "height_str": row["height_str"],
                "height_ft": row["height_ft"],
                "filter_name": fname,
                "fg_pattern_id": self._get_selected_pattern_id(row["cmb_fg"], self._fg_patterns),
                "fg_rgb": row["fg_rgb"],
                "bg_pattern_id": self._get_selected_pattern_id(row["cmb_bg"], self._bg_patterns),
                "bg_rgb": row["bg_rgb"],
            })

        obsolete_filters = self._get_obsolete_filters()
        has_removable_existing = any(
            name.lower() in self._existing_filters for name in remove_filter_names
        )
        if not selected_heights and not has_removable_existing and not obsolete_filters:
            TaskDialog.Show(TOOL_TITLE, u"Vui lòng tick chọn ít nhất 1 độ cao trần.")
            return

        selected_templates = self._get_selected_vt_views()
        if (selected_heights or has_removable_existing) and not selected_templates:
            TaskDialog.Show(
                TOOL_TITLE,
                u"Vui lòng tick chọn ít nhất 1 View Template trần để gán/cập nhật Filter.",
            )
            return

        # Loại trừ tên đã được chọn ở dòng khác khỏi danh sách xóa
        filtered_removes = [
            name for name in remove_filter_names if name.lower() not in seen_names
        ]

        self.result_plan = {
            "heights": selected_heights,
            "remove_filter_names": filtered_removes,
            "delete_project_filters": obsolete_filters,
            "templates": selected_templates,
            "fg_visible": bool(self.chk_fg_visible.IsChecked),
            "bg_visible": bool(self.chk_bg_visible.IsChecked),
            "include_vg_filters": bool(self.chk_include_vg_filters.IsChecked),
        }
        self.DialogResult = True
        self.Close()

    def on_cancel(self, sender, args):
        self.result_plan = None
        self.DialogResult = False
        self.Close()


def apply_ceiling_filters(doc, uidoc, existing_filters, plan):
    """Tạo/cập nhật View Filter, gán Surface Patterns, gỡ Filter bỏ chọn và xóa Filter thừa khỏi Project."""
    created_filters = 0
    updated_filters = 0
    added_links = 0
    updated_links = 0
    removed_links = 0
    deleted_project_names = []
    included_vt_count = 0
    errors = []

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        filter_entries = []
        for h_spec in plan["heights"]:
            try:
                pfe, is_created = create_or_update_ceiling_filter(
                    doc=doc,
                    filter_name=h_spec["filter_name"],
                    height_ft=h_spec["height_ft"],
                    existing_filters=existing_filters,
                )
                if is_created:
                    created_filters += 1
                else:
                    updated_filters += 1
                filter_entries.append((pfe, h_spec))
            except Exception as ex:
                errors.append(u"Filter '{}': {}".format(h_spec["filter_name"], ex))

        remove_filter_objs = []
        for fname in plan.get("remove_filter_names", []):
            pfe = existing_filters.get(fname.strip().lower())
            if pfe is not None and pfe.IsValidObject:
                remove_filter_objs.append((pfe, fname))

        for vt in plan["templates"]:
            if plan["include_vg_filters"]:
                if ensure_vg_filters_included(vt):
                    included_vt_count += 1

            try:
                applied_ids = set(get_id_val(fid) for fid in vt.GetFilters())
            except Exception:
                applied_ids = set()

            for pfe, h_spec in filter_entries:
                fid = pfe.Id
                fid_val = get_id_val(fid)
                try:
                    if fid_val not in applied_ids:
                        vt.AddFilter(fid)
                        applied_ids.add(fid_val)
                        added_links += 1
                    else:
                        updated_links += 1

                    ogs = build_override_graphics(
                        fg_pattern_id=h_spec["fg_pattern_id"],
                        fg_rgb=h_spec["fg_rgb"],
                        fg_visible=plan["fg_visible"],
                        bg_pattern_id=h_spec["bg_pattern_id"],
                        bg_rgb=h_spec["bg_rgb"],
                        bg_visible=plan["bg_visible"],
                    )
                    vt.SetFilterOverrides(fid, ogs)
                    vt.SetFilterVisibility(fid, True)
                    if hasattr(vt, "SetIsFilterEnabled"):
                        vt.SetIsFilterEnabled(fid, True)
                except Exception as ex:
                    errors.append(
                        u"Template '{}' / Filter '{}': {}".format(
                            vt.Name, h_spec["filter_name"], ex
                        )
                    )

            for pfe, fname in remove_filter_objs:
                fid = pfe.Id
                fid_val = get_id_val(fid)
                if fid_val in applied_ids:
                    try:
                        vt.RemoveFilter(fid)
                        applied_ids.discard(fid_val)
                        removed_links += 1
                    except Exception as ex:
                        errors.append(
                            u"Xóa Filter '{}' khỏi '{}': {}".format(fname, vt.Name, ex)
                        )

        # Xóa khỏi Project các Filter độ cao trần không còn tồn tại trong model
        for pfe in plan.get("delete_project_filters", []):
            if pfe is None or not pfe.IsValidObject:
                continue
            obs_name = pfe.Name or u""
            try:
                doc.Delete(pfe.Id)
                deleted_project_names.append(obs_name)
            except Exception as ex:
                errors.append(u"Xóa Filter thừa '{}': {}".format(obs_name, ex))

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(TOOL_TITLE, u"Lỗi khi tạo và gán Filter:\n{}".format(ex))
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass

    vt_names = u", ".join(vt.Name for vt in plan["templates"]) if plan["templates"] else u"<Không chọn>"
    lines = [
        u"Hoàn tất cập nhật Filter trần theo độ cao!",
        u"",
        u"• Filter tạo mới: {} · Cập nhật rule: {}".format(created_filters, updated_filters),
        u"• View Template đã áp dụng ({}): {}".format(len(plan["templates"]), vt_names),
        u"• Thêm mới vào Template: {} · Cập nhật: {} · Gỡ khỏi Template: {}".format(
            added_links, updated_links, removed_links
        ),
    ]
    if deleted_project_names:
        lines.append(
            u"• Đã xóa khỏi Project (không còn trong model): {} ({})".format(
                len(deleted_project_names), u", ".join(deleted_project_names)
            )
        )
    if included_vt_count > 0:
        lines.append(
            u"• Đã tự bật Include 'V/G Overrides Filters' cho {} Template.".format(
                included_vt_count
            )
        )
    if errors:
        lines.append(u"")
        lines.append(u"Cảnh báo ({}):".format(len(errors)))
        for err in errors[:8]:
            lines.append(u"  - {}".format(err))

    TaskDialog.Show(TOOL_TITLE, u"\n".join(lines))


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    height_items, total_ceilings = collect_ceiling_heights(doc)
    if not height_items:
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không tìm thấy đối tượng Trần (Ceiling) nào có tham số độ cao trong model hiện hành.",
        )
        return

    existing_filters = collect_existing_filters(doc)
    vt_items = collect_view_templates(doc)
    fg_patterns, bg_patterns, solid_id = collect_fill_patterns(doc)

    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
    win = CeilingFilterWindow(
        xaml_path=xaml_path,
        doc=doc,
        active_view=active_view,
        height_items=height_items,
        total_ceilings=total_ceilings,
        existing_filters=existing_filters,
        vt_items=vt_items,
        fg_patterns=fg_patterns,
        bg_patterns=bg_patterns,
        solid_id=solid_id,
    )

    if not win.ShowDialog() or win.result_plan is None:
        return

    apply_ceiling_filters(
        doc=doc,
        uidoc=uidoc,
        existing_filters=existing_filters,
        plan=win.result_plan,
    )


if __name__ == "__main__":
    main()
