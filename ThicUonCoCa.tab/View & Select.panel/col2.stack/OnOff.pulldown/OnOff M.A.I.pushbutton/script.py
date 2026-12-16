# -*- coding: utf-8 -*-
import codecs
import json
import os
import re
import clr

clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")

from System import Action, Enum
from System.Collections.Generic import List
from System.Collections.ObjectModel import ObservableCollection
from System.Windows import (
    CornerRadius,
    FontWeights,
    HorizontalAlignment,
    MessageBox,
    MessageBoxButton,
    MessageBoxImage,
    MessageBoxResult,
    ResizeMode,
    RoutedEventHandler,
    SizeToContent,
    Thickness,
    VerticalAlignment,
    Visibility,
    Window,
    WindowStartupLocation,
)
from System.Windows.Controls import (
    Border,
    Button,
    CheckBox,
    Orientation,
    StackPanel,
    TextBlock,
    TextBox,
)
from System.Windows.Input import Keyboard, ModifierKeys
from System.Windows.Media import BrushConverter

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Category,
    CategoryType,
    ElementId,
    FilteredElementCollector,
    ImportInstance,
    RevitLinkInstance,
    RevitLinkType,
    Transaction,
    View,
    ViewSchedule,
    ViewType,
)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import forms


TOOL_TITLE = u"On/Off M.A.I"
SETS_FILE_PATH = os.path.join(os.path.dirname(__file__), "sets.json")

GROUP_ORDER = {"model": 0, "anno": 1, "import": 2, "rvt_link": 3}

GROUP_BIP = {
    "model": BuiltInParameter.VIS_GRAPHICS_MODEL,
    "anno": BuiltInParameter.VIS_GRAPHICS_ANNOTATION,
    "import": BuiltInParameter.VIS_GRAPHICS_IMPORT,
    "rvt_link": BuiltInParameter.VIS_GRAPHICS_RVT_LINKS,
}

GROUP_SHORT = {
    "model": u"M",
    "anno": u"A",
    "import": u"I",
    "rvt_link": u"RVT",
}

GROUP_BADGE_STYLES = {
    "model": (u"MODEL", "#E6F7F1", "#7CE0BE", "#1B6E5E"),
    "anno": (u"ANNO", "#FCE3EE", "#F3A6C8", "#B80D57"),
    "import": (u"IMPORT", "#F5E8F7", "#DFB3E6", "#8B1D6C"),
    "rvt_link": (u"RVT LINK", "#E0F7EE", "#5CEBB6", "#146353"),
}

BIC_FRIENDLY_ALIASES = {
    "OST_VolumeOfInterest": u"Scope Boxes",
    "OST_CLines": u"Reference Planes",
    "OST_Elev": u"Elevations",
    "OST_ImportObjectStyles": u"Imports in Families",
    "OST_IOSModelGroups": u"Model Groups",
    "OST_IOSDetailGroups": u"Detail Groups",
    "OST_Lines": u"Lines",
    "OST_GenericModel": u"Generic Models",
    "OST_CurtainWallPanels": u"Curtain Panels",
    "OST_CurtainWallMullions": u"Curtain Wall Mullions",
    "OST_StructuralFraming": u"Structural Framing",
    "OST_StructuralColumns": u"Structural Columns",
    "OST_StructuralFoundation": u"Structural Foundations",
    "OST_Floors": u"Floors",
    "OST_Ceilings": u"Ceilings",
    "OST_Roofs": u"Roofs",
    "OST_Walls": u"Walls",
    "OST_Doors": u"Doors",
    "OST_Windows": u"Windows",
    "OST_Rooms": u"Rooms",
    "OST_Areas": u"Areas",
    "OST_Grids": u"Grids",
    "OST_Levels": u"Levels",
    "OST_Sections": u"Sections",
    "OST_Dimensions": u"Dimensions",
    "OST_TextNotes": u"Text Notes",
}

IMPORT_FILE_EXTENSIONS = (
    ".dwg",
    ".dxf",
    ".dgn",
    ".sat",
    ".skp",
    ".3dm",
    ".axm",
    ".obj",
    ".stl",
    ".pdf",
    ".ifc",
)

_EXCLUDED_VIEW_TYPE_NAMES = (
    "ProjectBrowser",
    "SystemBrowser",
    "Internal",
    "Undefined",
    "Schedule",
    "ColumnSchedule",
    "PanelSchedule",
    "DrawingSheet",
    "CostReport",
    "LoadsReport",
    "PresureLossReport",
    "Rendering",
    "Report",
    "SystemsAnalysisReport",
)
EXCLUDED_VIEW_TYPES = set(
    getattr(ViewType, name)
    for name in _EXCLUDED_VIEW_TYPE_NAMES
    if hasattr(ViewType, name)
)

_BRUSH_CONVERTER = BrushConverter()
_BRUSH_CACHE = {}


def make_brush(hex_color):
    brush = _BRUSH_CACHE.get(hex_color)
    if brush is None:
        brush = _BRUSH_CONVERTER.ConvertFromString(hex_color)
        _BRUSH_CACHE[hex_color] = brush
    return brush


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


def is_graphical_view(view):
    if view is None or not view.IsValidObject:
        return False
    if isinstance(view, ViewSchedule):
        return False
    try:
        if view.ViewType in EXCLUDED_VIEW_TYPES:
            return False
    except Exception:
        return False
    return True


def get_template_vg_controls(view_template):
    """Trả về dict kiểm soát 4 tab V/G trên View Template."""
    result = {"model": False, "anno": False, "import": False, "rvt_link": False}
    if view_template is None or not view_template.IsValidObject:
        return result

    try:
        template_param_ids = set(
            get_id_val(pid) for pid in view_template.GetTemplateParameterIds()
        )
        non_controlled_ids = set(
            get_id_val(pid) for pid in view_template.GetNonControlledTemplateParameterIds()
        )
        for group_key, bip in GROUP_BIP.items():
            pid_int = int(bip)
            if template_param_ids and pid_int not in template_param_ids:
                result[group_key] = False
            else:
                result[group_key] = pid_int not in non_controlled_ids
    except Exception:
        for group_key in result:
            result[group_key] = True
    return result


def get_bic_info(cat_id):
    """Trả về tuple (bic_enum_name, friendly_english_name) từ ElementId của Category."""
    try:
        id_int = int(get_id_val(cat_id))
        if id_int >= 0:
            return u"", u""
        if not Enum.IsDefined(BuiltInCategory, id_int):
            return u"", u""
        bic_name = u"{}".format(Enum.ToObject(BuiltInCategory, id_int))
        if bic_name in BIC_FRIENDLY_ALIASES:
            return bic_name, BIC_FRIENDLY_ALIASES[bic_name]
        if bic_name.startswith(u"OST_"):
            raw = bic_name[4:]
            cleaned = raw.replace(u"_", u" ")
            cleaned = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", cleaned)
            cleaned = re.sub(r"\s+", u" ", cleaned).strip()
            return bic_name, cleaned
        return bic_name, u""
    except Exception:
        return u"", u""


def get_link_hidden_state(view, link_type, instances):
    """Kiểm tra trạng thái ẩn/hiện của một RevitLinkType trên view/template."""
    if view is None or not view.IsValidObject:
        return None
    try:
        if link_type.IsHidden(view):
            return True
    except Exception:
        pass

    if instances:
        checked = 0
        hidden_cnt = 0
        for inst in instances:
            if inst is None or not inst.IsValidObject:
                continue
            try:
                checked += 1
                if inst.IsHidden(view):
                    hidden_cnt += 1
            except Exception:
                pass
        if checked > 0 and hidden_cnt == checked:
            return True
    return False


# ---------------------------------------------------------------------------
# Quản lý lưu / đọc Bộ Set (sets.json)
# ---------------------------------------------------------------------------

def load_saved_sets():
    """Đọc dict các bộ Set từ sets.json. Trả về dict {set_name: [entry_dict, ...]}."""
    if not os.path.exists(SETS_FILE_PATH):
        return {}
    try:
        with codecs.open(SETS_FILE_PATH, "r", "utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            sets_map = data.get("sets")
            if isinstance(sets_map, dict):
                return sets_map
            return data
    except Exception:
        pass
    return {}


def save_saved_sets(sets_map):
    """Ghi dict các bộ Set ra sets.json dạng UTF-8."""
    payload = {"version": 1, "sets": sets_map}
    with codecs.open(SETS_FILE_PATH, "w", "utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, sort_keys=True)


def serialize_item_for_set(item):
    return {
        "group": item.group,
        "is_sub": bool(item.is_sub),
        "bic": item.bic_name or u"",
        "parent_bic": item.parent_bic_name or u"",
        "parent_name": item.parent_name or u"",
        "name": item.raw_name or u"",
    }


def match_set_entries_to_items(entries, all_items):
    """Khớp danh sách entry đã lưu trong Set với các MAIItem hiện có trong dự án."""
    by_bic = {}
    by_parent_bic_sub = {}
    by_name_key = {}

    for it in all_items:
        if it.bic_name:
            by_bic[(it.group, it.bic_name, it.is_sub)] = it
        if it.is_sub and it.parent_bic_name:
            by_parent_bic_sub[(it.group, it.parent_bic_name, it.raw_name.lower())] = it
        by_name_key[
            (it.group, bool(it.is_sub), it.parent_name.lower(), it.raw_name.lower())
        ] = it

    matched_items = []
    seen_keys = set()

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        grp = entry.get("group", u"")
        is_sub = bool(entry.get("is_sub", False))
        bic = entry.get("bic", u"") or u""
        p_bic = entry.get("parent_bic", u"") or u""
        p_name = (entry.get("parent_name", u"") or u"").lower()
        name = (entry.get("name", u"") or u"").lower()

        found = None
        if bic:
            found = by_bic.get((grp, bic, is_sub))
        if found is None and is_sub and p_bic and name:
            found = by_parent_bic_sub.get((grp, p_bic, name))
        if found is None and name:
            found = by_name_key.get((grp, is_sub, p_name, name))

        if found is not None and found.item_key not in seen_keys:
            seen_keys.add(found.item_key)
            matched_items.append(found)

    return matched_items


def prompt_set_name(owner_window, default_name=u""):
    """Hộp thoại nhỏ đặt tên bộ Set, đồng bộ phong cách với cửa sổ chính."""
    dlg = Window()
    dlg.Title = u"Lưu Bộ Set"
    dlg.Width = 370
    dlg.SizeToContent = SizeToContent.Height
    dlg.ResizeMode = ResizeMode.NoResize
    dlg.WindowStartupLocation = WindowStartupLocation.CenterOwner
    dlg.Owner = owner_window
    dlg.Background = make_brush("#F8FAFC")

    root = StackPanel()
    root.Margin = Thickness(16)

    lbl = TextBlock()
    lbl.Text = u"Nhập tên cho bộ Set:"
    lbl.FontSize = 12.5
    lbl.FontWeight = FontWeights.SemiBold
    lbl.Foreground = make_brush("#0F172A")
    lbl.Margin = Thickness(0, 0, 0, 6)
    root.Children.Add(lbl)

    tb = TextBox()
    tb.Text = default_name or u""
    tb.Height = 30
    tb.FontSize = 12.5
    tb.Padding = Thickness(7, 4, 7, 4)
    tb.BorderBrush = make_brush("#CBD5E1")
    tb.Background = make_brush("#FFFFFF")
    tb.Margin = Thickness(0, 0, 0, 6)
    root.Children.Add(tb)

    hint = TextBlock()
    hint.Text = u"Nếu trùng tên Set đã có, nội dung Set sẽ được cập nhật."
    hint.FontSize = 11
    hint.Foreground = make_brush("#64748B")
    hint.Margin = Thickness(0, 0, 0, 12)
    root.Children.Add(hint)

    btn_panel = StackPanel()
    btn_panel.Orientation = Orientation.Horizontal
    btn_panel.HorizontalAlignment = HorizontalAlignment.Right

    btn_cancel = Button()
    btn_cancel.Content = u"Hủy"
    btn_cancel.Width = 76
    btn_cancel.Height = 30
    btn_cancel.Margin = Thickness(0, 0, 8, 0)
    btn_cancel.IsCancel = True
    btn_cancel.Background = make_brush("#FFFFFF")
    btn_cancel.BorderBrush = make_brush("#CBD5E1")
    btn_cancel.Foreground = make_brush("#334155")

    btn_ok = Button()
    btn_ok.Content = u"Lưu Set"
    btn_ok.Width = 88
    btn_ok.Height = 30
    btn_ok.IsDefault = True
    btn_ok.FontWeight = FontWeights.SemiBold
    btn_ok.Background = make_brush("#E11D74")
    btn_ok.BorderBrush = make_brush("#B80D57")
    btn_ok.Foreground = make_brush("#FFFFFF")

    result_holder = [None]

    def _on_ok(sender, args):
        val = (tb.Text or u"").strip()
        if not val:
            MessageBox.Show(
                dlg,
                u"Vui lòng nhập tên cho bộ Set.",
                TOOL_TITLE,
                MessageBoxButton.OK,
                MessageBoxImage.Warning,
            )
            tb.Focus()
            return
        result_holder[0] = val
        dlg.DialogResult = True
        dlg.Close()

    def _on_loaded(sender, args):
        tb.Focus()
        tb.SelectAll()

    btn_ok.Click += _on_ok
    dlg.Loaded += _on_loaded

    btn_panel.Children.Add(btn_cancel)
    btn_panel.Children.Add(btn_ok)
    root.Children.Add(btn_panel)
    dlg.Content = root

    if dlg.ShowDialog():
        return result_holder[0]
    return None


# ---------------------------------------------------------------------------
# View Models cho ListBox
# ---------------------------------------------------------------------------

class TemplateItem(object):
    """Đại diện 1 View Template trong danh sách chọn bên trái."""

    def __init__(self, view_template, usage_count, is_active_tpl):
        self.view = view_template
        self.id_val = get_id_val(view_template.Id)
        self.Name = u"{}".format(view_template.Name)
        self.search_text = self.Name.lower()
        self.usage_count = usage_count
        self.UsageText = u"{} view".format(usage_count)
        self.is_active_tpl = bool(is_active_tpl)
        self.ActiveBadgeVis = (
            Visibility.Visible if is_active_tpl else Visibility.Collapsed
        )
        self.NameWeight = FontWeights.SemiBold if is_active_tpl else FontWeights.Normal
        self.IsSelected = False


class MAIItem(object):
    """Đại diện 1 dòng Category / SubCategory / Revit Link trong ListBox."""

    def __init__(
        self,
        item_key,
        group,
        raw_name,
        display_name,
        english_name,
        search_text,
        is_sub=False,
        parent_name=u"",
        bic_name=u"",
        parent_bic_name=u"",
        cat_id=None,
        link_type=None,
        instances=None,
        active_state=None,
    ):
        self.item_key = item_key
        self.group = group
        self.raw_name = raw_name
        self.parent_name = parent_name
        self.bic_name = bic_name
        self.parent_bic_name = parent_bic_name
        self.DisplayName = display_name
        self.english_name = english_name
        self.is_sub = bool(is_sub)
        self.cat_id = cat_id
        self.link_type = link_type
        self.instances = instances or []
        self.active_state = active_state  # True=hidden, False=shown, None=N/A
        self.search_text = search_text.lower()
        self.IsSelected = False

        # Sort key giữ chắc thứ tự cây cha -> con
        self.parent_sort_key = (parent_name or raw_name).lower()
        self.sub_sort_key = raw_name.lower() if is_sub else u""

        # Thụt lề rõ ràng cho SubCategories / Layers / Link Instances
        if self.is_sub:
            self.IndentMargin = Thickness(30, 0, 0, 0)
            self.PrefixSymbol = u"↳"
            self.PrefixVisibility = Visibility.Visible
            self.NameWeight = FontWeights.Normal
            self.NameFg = make_brush("#334155")
            self.RowBg = make_brush("#FAFCFF")
        else:
            self.IndentMargin = Thickness(8, 0, 0, 0)
            self.PrefixSymbol = u""
            self.PrefixVisibility = Visibility.Collapsed
            self.NameWeight = FontWeights.SemiBold
            self.NameFg = make_brush("#0F172A")
            self.RowBg = make_brush("#FFFFFF")

        self._base_hint = u""
        if english_name and english_name.lower() != display_name.lower():
            self._base_hint = u"({})".format(english_name)

        self._search_hint = self._base_hint
        if self.is_sub and self.parent_name:
            if self._base_hint:
                self._search_hint = u"({} · {})".format(self.parent_name, english_name)
            else:
                self._search_hint = u"({})".format(self.parent_name)

        self.SubHint = self._base_hint

        g_label, g_bg, g_bd, g_fg = GROUP_BADGE_STYLES[group]
        self.GroupLabel = g_label
        self.GroupBg = make_brush(g_bg)
        self.GroupBorder = make_brush(g_bd)
        self.GroupFg = make_brush(g_fg)

        if active_state is None:
            self.StateLabel = u"N/A"
            self.StateBg = make_brush("#F1F5F9")
            self.StateBorder = make_brush("#CBD5E1")
            self.StateFg = make_brush("#64748B")
        elif active_state:
            self.StateLabel = u"Đang ẩn"
            self.StateBg = make_brush("#FCE3EE")
            self.StateBorder = make_brush("#F3A6C8")
            self.StateFg = make_brush("#B80D57")
        else:
            self.StateLabel = u"Đang hiện"
            self.StateBg = make_brush("#E6F7F1")
            self.StateBorder = make_brush("#7CE0BE")
            self.StateFg = make_brush("#1B6E5E")

    def set_show_parent_hint(self, show_parent):
        self.SubHint = self._search_hint if show_parent else self._base_hint


# ---------------------------------------------------------------------------
# Thu thập dữ liệu Revit
# ---------------------------------------------------------------------------

def collect_project_views(doc, active_view):
    """Thu thập 1 lần toàn bộ View Template và View đồ họa trong dự án."""
    all_views = list(FilteredElementCollector(doc).OfClass(View).ToElements())

    templates = []
    template_by_id = {}
    template_controls = {}
    template_usage = {}
    none_views = []
    templated_views = []

    for v in all_views:
        if v is None or not v.IsValidObject:
            continue
        if v.IsTemplate:
            vid = get_id_val(v.Id)
            template_by_id[vid] = v
            template_controls[vid] = get_template_vg_controls(v)
            template_usage[vid] = 0
            if is_graphical_view(v):
                templates.append(v)

    for v in all_views:
        if v is None or not v.IsValidObject or v.IsTemplate:
            continue
        vt_id = v.ViewTemplateId
        if is_valid_element_id(vt_id):
            vt_val = get_id_val(vt_id)
            if vt_val in template_usage:
                template_usage[vt_val] += 1
            if is_graphical_view(v):
                templated_views.append((v, vt_val))
        else:
            if is_graphical_view(v):
                none_views.append(v)

    active_supported = is_graphical_view(active_view)
    active_template = None
    active_template_usage = 0
    active_controls = {"model": False, "anno": False, "import": False, "rvt_link": False}
    active_target_by_group = {"model": None, "anno": None, "import": None, "rvt_link": None}

    if active_supported:
        if active_view.IsTemplate:
            vt_val = get_id_val(active_view.Id)
            active_template = active_view
            active_template_usage = template_usage.get(vt_val, 0)
            active_controls = template_controls.get(
                vt_val, get_template_vg_controls(active_view)
            )
            for grp in GROUP_BIP:
                active_target_by_group[grp] = active_view
        else:
            vt_id = active_view.ViewTemplateId
            if is_valid_element_id(vt_id):
                vt_val = get_id_val(vt_id)
                vt = template_by_id.get(vt_val) or doc.GetElement(vt_id)
                if isinstance(vt, View) and vt.IsValidObject:
                    active_template = vt
                    active_template_usage = template_usage.get(vt_val, 0)
                    active_controls = template_controls.get(
                        vt_val, get_template_vg_controls(vt)
                    )
                    for grp in GROUP_BIP:
                        active_target_by_group[grp] = (
                            vt if active_controls.get(grp, True) else active_view
                        )
                else:
                    for grp in GROUP_BIP:
                        active_target_by_group[grp] = active_view
            else:
                for grp in GROUP_BIP:
                    active_target_by_group[grp] = active_view

    # Sắp xếp danh sách TemplateItems (đưa Active Template lên đầu, còn lại theo A-Z)
    active_tpl_id = get_id_val(active_template.Id) if active_template is not None else -1
    template_items = []
    for vt in templates:
        vid = get_id_val(vt.Id)
        template_items.append(
            TemplateItem(
                view_template=vt,
                usage_count=template_usage.get(vid, 0),
                is_active_tpl=(vid == active_tpl_id),
            )
        )
    template_items.sort(key=lambda ti: (0 if ti.is_active_tpl else 1, ti.Name.lower()))

    probe_view = None
    if active_supported:
        probe_view = active_view
    elif templates:
        probe_view = templates[0]
    elif none_views:
        probe_view = none_views[0]
    elif templated_views:
        probe_view = templated_views[0][0]

    return {
        "active_view": active_view,
        "active_supported": active_supported,
        "active_template": active_template,
        "active_template_usage": active_template_usage,
        "active_controls": active_controls,
        "active_target_by_group": active_target_by_group,
        "probe_view": probe_view,
        "templates": templates,
        "template_items": template_items,
        "template_controls": template_controls,
        "none_views": none_views,
        "templated_views": templated_views,
    }


def collect_mai_items(doc, view_data):
    """Thu thập toàn bộ Categories (Model, Annotation, Imported) và Revit Links."""
    probe_view = view_data["probe_view"]
    active_targets = view_data["active_target_by_group"]
    items = []
    seen_cat_ids = set()

    import_cat_ids = set()
    try:
        for imp in FilteredElementCollector(doc).OfClass(ImportInstance).ToElements():
            if imp is None or not imp.IsValidObject:
                continue
            c = imp.Category
            if c is not None:
                import_cat_ids.add(get_id_val(c.Id))
    except Exception:
        pass

    imports_in_fam_id = -1
    try:
        imp_fam_cat = Category.GetCategory(doc, BuiltInCategory.OST_ImportObjectStyles)
        if imp_fam_cat is not None:
            imports_in_fam_id = get_id_val(imp_fam_cat.Id)
            import_cat_ids.add(imports_in_fam_id)
    except Exception:
        pass

    def _can_hide_on_any(cat_id, target_v):
        if target_v is not None:
            try:
                if target_v.CanCategoryBeHidden(cat_id):
                    return True
            except Exception:
                pass
        if probe_view is not None and probe_view != target_v:
            try:
                if probe_view.CanCategoryBeHidden(cat_id):
                    return True
            except Exception:
                pass
        return False

    def _read_cat_state(cat_id, target_v):
        if target_v is None:
            return None
        try:
            if not target_v.CanCategoryBeHidden(cat_id):
                return None
            return bool(target_v.GetCategoryHidden(cat_id))
        except Exception:
            return None

    def _classify_category(cat):
        if cat is None:
            return None
        cname = cat.Name or u""
        if not cname.strip():
            return None
        cid_val = get_id_val(cat.Id)

        if cid_val in import_cat_ids:
            return "import"

        ctype = cat.CategoryType
        if ctype == CategoryType.Model:
            return "model"
        if ctype == CategoryType.Annotation:
            return "anno"
        if ctype == CategoryType.Invalid:
            low = cname.lower().strip()
            if any(low.endswith(ext) for ext in IMPORT_FILE_EXTENSIONS):
                return "import"
            if cid_val == imports_in_fam_id:
                return "import"
        return None

    # 1. Model / Annotation / Imported Categories
    for cat in doc.Settings.Categories:
        group = _classify_category(cat)
        if group is None:
            continue

        cid_val = get_id_val(cat.Id)
        if cid_val in seen_cat_ids:
            continue

        target_v = active_targets.get(group)
        if not _can_hide_on_any(cat.Id, target_v):
            continue

        seen_cat_ids.add(cid_val)
        cname = u"{}".format(cat.Name)
        bic_name, eng_name = get_bic_info(cat.Id)
        active_state = _read_cat_state(cat.Id, target_v)

        search_parts = [cname, eng_name, GROUP_BADGE_STYLES[group][0]]
        items.append(
            MAIItem(
                item_key=u"cat_{}".format(cid_val),
                group=group,
                raw_name=cname,
                display_name=cname,
                english_name=eng_name,
                search_text=u" ".join(p for p in search_parts if p),
                is_sub=False,
                parent_name=u"",
                bic_name=bic_name,
                parent_bic_name=u"",
                cat_id=cat.Id,
                active_state=active_state,
            )
        )

        try:
            subcats = cat.SubCategories
            if subcats is not None and subcats.Size > 0:
                sub_list = []
                for sub in subcats:
                    if sub is None:
                        continue
                    sname = u"{}".format(sub.Name or u"").strip()
                    if not sname:
                        continue
                    sid_val = get_id_val(sub.Id)
                    if sid_val in seen_cat_ids:
                        continue
                    if not _can_hide_on_any(sub.Id, target_v):
                        continue
                    seen_cat_ids.add(sid_val)
                    sub_list.append((sname.lower(), sname, sub))

                sub_list.sort(key=lambda x: x[0])
                for _, sname, sub in sub_list:
                    sub_bic, sub_eng = get_bic_info(sub.Id)
                    sub_state = _read_cat_state(sub.Id, target_v)
                    sub_search = u" ".join(
                        p
                        for p in (cname, sname, eng_name, sub_eng, GROUP_BADGE_STYLES[group][0])
                        if p
                    )
                    items.append(
                        MAIItem(
                            item_key=u"cat_{}".format(get_id_val(sub.Id)),
                            group=group,
                            raw_name=sname,
                            display_name=sname,
                            english_name=sub_eng,
                            search_text=sub_search,
                            is_sub=True,
                            parent_name=cname,
                            bic_name=sub_bic,
                            parent_bic_name=bic_name,
                            cat_id=sub.Id,
                            active_state=sub_state,
                        )
                    )
        except Exception:
            pass

    # 2. Revit Links
    instances_by_type = {}
    try:
        for inst in FilteredElementCollector(doc).OfClass(RevitLinkInstance).ToElements():
            if inst is None or not inst.IsValidObject:
                continue
            tid_val = get_id_val(inst.GetTypeId())
            instances_by_type.setdefault(tid_val, []).append(inst)
    except Exception:
        pass

    rvt_target_v = active_targets.get("rvt_link")
    link_types = []
    try:
        link_types = list(FilteredElementCollector(doc).OfClass(RevitLinkType).ToElements())
    except Exception:
        link_types = []

    for lt in link_types:
        if lt is None or not lt.IsValidObject:
            continue
        try:
            if getattr(lt, "IsNestedLink", False):
                continue
        except Exception:
            pass

        tid_val = get_id_val(lt.Id)
        insts = instances_by_type.get(tid_val, [])
        try:
            lt_name = u"{}".format(lt.Name)
        except Exception:
            lt_name = u"Revit Link #{}".format(tid_val)

        display_name = lt_name
        if len(insts) > 1:
            display_name = u"{}  ({} bản sao)".format(lt_name, len(insts))

        active_state = get_link_hidden_state(rvt_target_v, lt, insts)
        items.append(
            MAIItem(
                item_key=u"rvt_{}".format(tid_val),
                group="rvt_link",
                raw_name=lt_name,
                display_name=display_name,
                english_name=u"Revit Link",
                search_text=u"{} revit link rvt".format(lt_name),
                is_sub=False,
                parent_name=u"",
                link_type=lt,
                instances=insts,
                active_state=active_state,
            )
        )

        if len(insts) > 1:
            for inst in insts:
                if inst is None or not inst.IsValidObject:
                    continue
                try:
                    iname = u"{}".format(inst.Name)
                except Exception:
                    iname = u"Instance #{}".format(get_id_val(inst.Id))
                inst_hidden = None
                if rvt_target_v is not None:
                    try:
                        inst_hidden = bool(inst.IsHidden(rvt_target_v) or lt.IsHidden(rvt_target_v))
                    except Exception:
                        inst_hidden = None
                items.append(
                    MAIItem(
                        item_key=u"rvti_{}".format(get_id_val(inst.Id)),
                        group="rvt_link",
                        raw_name=iname,
                        display_name=iname,
                        english_name=u"Link Instance",
                        search_text=u"{} {} revit link rvt instance".format(lt_name, iname),
                        is_sub=True,
                        parent_name=lt_name,
                        link_type=None,
                        instances=[inst],
                        active_state=inst_hidden,
                    )
                )

    items.sort(
        key=lambda it: (
            GROUP_ORDER[it.group],
            it.parent_sort_key,
            1 if it.is_sub else 0,
            it.sub_sort_key,
        )
    )
    return items


# ---------------------------------------------------------------------------
# Cửa sổ chính WPF
# ---------------------------------------------------------------------------

class OnOffMAIWindow(forms.WPFWindow):
    _SET_PLACEHOLDER = u"— Chọn Bộ Set đã lưu —"

    def __init__(self, xaml_path, view_data, all_items):
        forms.WPFWindow.__init__(self, xaml_path)

        self._view_data = view_data
        self._all_items = all_items
        self._all_tpl_items = view_data["template_items"]
        self._visible_items = ObservableCollection[object]()
        self._visible_tpls = ObservableCollection[object]()
        self._last_checked_item = None
        self._last_checked_tpl = None
        self._suppress_events = False
        self._saved_sets = load_saved_sets()
        self._set_status_note = u""

        self.selected_scope = None
        self.selected_action = None
        self.chosen_items = []
        self.chosen_templates = []
        self.enable_master = True

        self.lb_items.ItemsSource = self._visible_items
        self.lb_templates.ItemsSource = self._visible_tpls

        self._init_header_and_scopes()
        self._refresh_sets_combo()
        self._apply_tpl_filter()
        self._update_tpl_counts()
        self._update_tab_counts()
        self._apply_filter()
        self._update_selection_footer()
        self._bind_events()

    def _init_header_and_scopes(self):
        vd = self._view_data
        active_view = vd["active_view"]
        view_name = (
            active_view.Name
            if (active_view is not None and active_view.IsValidObject)
            else u"<Không xác định>"
        )
        self.txt_view_name.Text = u"View hiện hành: {}".format(view_name)

        active_supported = vd["active_supported"]
        vt = vd["active_template"]
        vt_usage = vd["active_template_usage"]
        ctrls = vd["active_controls"]

        if not active_supported:
            self.brd_scope_badge.Background = make_brush("#F1F5F9")
            self.brd_scope_badge.BorderBrush = make_brush("#CBD5E1")
            self.txt_scope_badge.Foreground = make_brush("#64748B")
            self.txt_scope_badge.Text = u"N/A"
            self.txt_target_info.Text = u"View hiện hành không phải view đồ họa"
            self.txt_opt_active_sub.Text = u"Không hỗ trợ (hãy chọn phạm vi khác)"
            self.txt_vg_ctrl_hint.Text = u""
            self.rb_scope_active.IsEnabled = False
        elif vt is not None:
            controlled_tags = [
                GROUP_SHORT[k] for k in ("model", "anno", "import", "rvt_link") if ctrls.get(k)
            ]
            if controlled_tags or active_view.IsTemplate:
                self.brd_scope_badge.Background = make_brush("#FCE3EE")
                self.brd_scope_badge.BorderBrush = make_brush("#F3A6C8")
                self.txt_scope_badge.Foreground = make_brush("#B80D57")
                self.txt_scope_badge.Text = u"TEMPLATE"
            else:
                self.brd_scope_badge.Background = make_brush("#E6F7F1")
                self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
                self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
                self.txt_scope_badge.Text = u"VIEW"

            if vt_usage > 1:
                self.txt_target_info.Text = u"View Template: {} ({} view)".format(
                    vt.Name, vt_usage
                )
            else:
                self.txt_target_info.Text = u"View Template: {}".format(vt.Name)

            self.txt_opt_active_sub.Text = u"Template: {}".format(vt.Name)
            if controlled_tags:
                self.txt_vg_ctrl_hint.Text = u"Template khóa: {}".format(
                    u" · ".join(controlled_tags)
                )
            else:
                self.txt_vg_ctrl_hint.Text = u"Template không khóa V/G"
        else:
            self.brd_scope_badge.Background = make_brush("#E6F7F1")
            self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
            self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
            self.txt_scope_badge.Text = u"VIEW"
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (<None>)"
            self.txt_opt_active_sub.Text = u"View trực tiếp (<None>)"
            self.txt_vg_ctrl_hint.Text = u""

        tpl_cnt = len(vd["templates"])
        self.rb_scope_pick_tpl.IsEnabled = tpl_cnt > 0

        if active_supported:
            self.rb_scope_active.IsChecked = True
        elif self.rb_scope_pick_tpl.IsEnabled:
            self.rb_scope_pick_tpl.IsChecked = True

    # ---- Bộ Set (Preset) ----

    def _refresh_sets_combo(self, select_name=None):
        self._suppress_events = True
        try:
            self.cmb_sets.Items.Clear()
            self.cmb_sets.Items.Add(self._SET_PLACEHOLDER)
            sorted_names = sorted(self._saved_sets.keys(), key=lambda s: s.lower())
            sel_idx = 0
            for idx, sname in enumerate(sorted_names, start=1):
                cnt = len(self._saved_sets.get(sname, []))
                self.cmb_sets.Items.Add(u"{}  ({} mục)".format(sname, cnt))
                if select_name is not None and sname == select_name:
                    sel_idx = idx
            self.cmb_sets.SelectedIndex = sel_idx
            self.btn_delete_set.IsEnabled = sel_idx > 0
        finally:
            self._suppress_events = False

    def _get_selected_set_name(self):
        idx = self.cmb_sets.SelectedIndex
        if idx <= 0:
            return None
        sorted_names = sorted(self._saved_sets.keys(), key=lambda s: s.lower())
        if idx - 1 < len(sorted_names):
            return sorted_names[idx - 1]
        return None

    def on_set_selected(self, sender, args):
        if self._suppress_events:
            return
        sname = self._get_selected_set_name()
        self.btn_delete_set.IsEnabled = sname is not None
        if sname is None:
            self._set_status_note = u""
            self._apply_filter()
            return

        entries = self._saved_sets.get(sname, [])
        matched = match_set_entries_to_items(entries, self._all_items)
        matched_keys = set(it.item_key for it in matched)

        has_sub = False
        for it in self._all_items:
            if it.item_key in matched_keys:
                it.IsSelected = True
                if it.is_sub:
                    has_sub = True
            else:
                it.IsSelected = False

        if has_sub and not bool(self.chk_show_sub.IsChecked):
            self._suppress_events = True
            try:
                self.chk_show_sub.IsChecked = True
            finally:
                self._suppress_events = False
            self._update_tab_counts()

        total_saved = len(entries)
        if len(matched) == total_saved:
            self._set_status_note = u"Set '{}': khớp {}/{}".format(
                sname, len(matched), total_saved
            )
        else:
            self._set_status_note = u"Set '{}': khớp {}/{} trong dự án này".format(
                sname, len(matched), total_saved
            )

        self._apply_filter()
        self._refresh_list_safe()
        self._update_selection_footer()

    def on_save_set(self, sender, args):
        chosen = [it for it in self._all_items if it.IsSelected]
        if not chosen:
            MessageBox.Show(
                self,
                u"Vui lòng tích chọn ít nhất 1 Category hoặc Revit Link trước khi lưu Set.",
                TOOL_TITLE,
                MessageBoxButton.OK,
                MessageBoxImage.Information,
            )
            return

        default_name = self._get_selected_set_name() or u""
        new_name = prompt_set_name(self, default_name=default_name)
        if not new_name:
            return

        if new_name in self._saved_sets and new_name != default_name:
            ans = MessageBox.Show(
                self,
                u"Bộ Set '{}' đã tồn tại. Bạn có muốn ghi đè không?".format(new_name),
                TOOL_TITLE,
                MessageBoxButton.YesNo,
                MessageBoxImage.Question,
            )
            if ans != MessageBoxResult.Yes:
                return

        self._saved_sets[new_name] = [serialize_item_for_set(it) for it in chosen]
        try:
            save_saved_sets(self._saved_sets)
        except Exception as ex:
            MessageBox.Show(
                self,
                u"Không thể lưu file sets.json:\n{}".format(ex),
                TOOL_TITLE,
                MessageBoxButton.OK,
                MessageBoxImage.Error,
            )
            return

        self._set_status_note = u"Đã lưu Set '{}' ({} mục)".format(new_name, len(chosen))
        self._refresh_sets_combo(select_name=new_name)
        self._update_list_summary()

    def on_delete_set(self, sender, args):
        sname = self._get_selected_set_name()
        if not sname:
            return
        ans = MessageBox.Show(
            self,
            u"Bạn có chắc muốn xóa bộ Set '{}'?".format(sname),
            TOOL_TITLE,
            MessageBoxButton.YesNo,
            MessageBoxImage.Question,
        )
        if ans != MessageBoxResult.Yes:
            return

        if sname in self._saved_sets:
            del self._saved_sets[sname]
            try:
                save_saved_sets(self._saved_sets)
            except Exception as ex:
                MessageBox.Show(
                    self,
                    u"Không thể cập nhật sets.json:\n{}".format(ex),
                    TOOL_TITLE,
                    MessageBoxButton.OK,
                    MessageBoxImage.Error,
                )
                return

        self._set_status_note = u""
        self._refresh_sets_combo(select_name=None)
        self._update_list_summary()

    # ---- Danh sách View Template bên trái ----

    def _apply_tpl_filter(self):
        query = (self.txt_tpl_search.Text or u"").strip().lower()
        tokens = [tok for tok in query.split() if tok]

        self.txt_tpl_search_placeholder.Visibility = (
            Visibility.Collapsed if query else Visibility.Visible
        )
        self.btn_tpl_clear_search.Visibility = (
            Visibility.Visible if query else Visibility.Collapsed
        )

        self._visible_tpls.Clear()
        for ti in self._all_tpl_items:
            if tokens:
                matched = True
                for tok in tokens:
                    if tok not in ti.search_text:
                        matched = False
                        break
                if not matched:
                    continue
            self._visible_tpls.Add(ti)

        self.txt_tpl_empty.Visibility = (
            Visibility.Visible if self._visible_tpls.Count == 0 else Visibility.Collapsed
        )

    def _update_tpl_counts(self):
        total = len(self._all_tpl_items)
        sel = sum(1 for ti in self._all_tpl_items if ti.IsSelected)
        self.txt_tpl_selected_count.Text = u"{} / {}".format(sel, total)
        if sel > 0:
            self.txt_opt_pick_tpl_sub.Text = u"Đã chọn {} View Template".format(sel)
            self.txt_opt_pick_tpl_sub.Foreground = make_brush("#B80D57")
        else:
            self.txt_opt_pick_tpl_sub.Text = u"Tích chọn View Template ở danh sách dưới"
            self.txt_opt_pick_tpl_sub.Foreground = make_brush("#64748B")

    def _refresh_tpl_list_safe(self):
        try:
            self.lb_templates.Items.Refresh()
        except Exception:
            pass

    def on_tpl_search_changed(self, sender, args):
        self._apply_tpl_filter()

    def on_tpl_clear_search(self, sender, args):
        self.txt_tpl_search.Text = u""
        self.txt_tpl_search.Focus()

    def on_tpl_checkbox_click(self, sender, args):
        cb = args.OriginalSource
        if not isinstance(cb, CheckBox):
            return
        titem = cb.DataContext
        if not isinstance(titem, TemplateItem):
            return

        new_state = bool(cb.IsChecked)
        titem.IsSelected = new_state

        is_shift = (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift
        changed_many = False
        if is_shift and self._last_checked_tpl is not None:
            idx_a = self._visible_tpls.IndexOf(self._last_checked_tpl)
            idx_b = self._visible_tpls.IndexOf(titem)
            if idx_a >= 0 and idx_b >= 0:
                lo = min(idx_a, idx_b)
                hi = max(idx_a, idx_b)
                for i in range(lo, hi + 1):
                    self._visible_tpls[i].IsSelected = new_state
                changed_many = True

        self._last_checked_tpl = titem
        if changed_many:
            try:
                self.Dispatcher.BeginInvoke(Action(self._refresh_tpl_list_safe))
            except Exception:
                self._refresh_tpl_list_safe()

        # Tự động chuyển phạm vi sang "Chọn View Template áp dụng" khi user tích chọn template
        if self.rb_scope_pick_tpl.IsEnabled and not self.rb_scope_pick_tpl.IsChecked:
            self.rb_scope_pick_tpl.IsChecked = True

        self._update_tpl_counts()
        self._update_selection_footer()

    def on_tpl_select_all(self, sender, args):
        for ti in self._visible_tpls:
            ti.IsSelected = True
        if self.rb_scope_pick_tpl.IsEnabled and self._visible_tpls.Count > 0:
            self.rb_scope_pick_tpl.IsChecked = True
        self._refresh_tpl_list_safe()
        self._update_tpl_counts()
        self._update_selection_footer()

    def on_tpl_unselect_all(self, sender, args):
        for ti in self._all_tpl_items:
            ti.IsSelected = False
        self._refresh_tpl_list_safe()
        self._update_tpl_counts()
        self._update_selection_footer()

    # ---- Danh sách Categories / Revit Links bên phải ----

    def _get_active_tab(self):
        if self.rb_tab_model.IsChecked:
            return "model"
        if self.rb_tab_anno.IsChecked:
            return "anno"
        if self.rb_tab_import.IsChecked:
            return "import"
        if self.rb_tab_rvt.IsChecked:
            return "rvt_link"
        return "all"

    def _get_selected_scope(self):
        if self.rb_scope_active.IsChecked:
            return "active"
        if self.rb_scope_pick_tpl.IsChecked:
            return "pick_tpl"
        return None

    def _update_tab_counts(self):
        show_sub = bool(self.chk_show_sub.IsChecked)
        counts = {"all": 0, "model": 0, "anno": 0, "import": 0, "rvt_link": 0}
        for it in self._all_items:
            if it.is_sub and not show_sub:
                continue
            counts["all"] += 1
            counts[it.group] += 1

        self.rb_tab_all.Content = u"Tất cả ({})".format(counts["all"])
        self.rb_tab_model.Content = u"Model ({})".format(counts["model"])
        self.rb_tab_anno.Content = u"Annotation ({})".format(counts["anno"])
        self.rb_tab_import.Content = u"Imported ({})".format(counts["import"])
        self.rb_tab_rvt.Content = u"Revit Links ({})".format(counts["rvt_link"])

    def _update_list_summary(self):
        vis_cnt = self._visible_items.Count
        if self._set_status_note:
            self.txt_list_summary.Text = u"Hiển thị {} mục · {}".format(
                vis_cnt, self._set_status_note
            )
        else:
            self.txt_list_summary.Text = u"Hiển thị {} mục".format(vis_cnt)

    def _apply_filter(self):
        tab = self._get_active_tab()
        show_sub = bool(self.chk_show_sub.IsChecked)
        query = (self.txt_search.Text or u"").strip().lower()
        tokens = [tok for tok in query.split() if tok]
        state_idx = self.cmb_state_filter.SelectedIndex
        show_parent_hint = bool(tokens) or (state_idx != 0)

        self.txt_search_placeholder.Visibility = (
            Visibility.Collapsed if query else Visibility.Visible
        )
        self.btn_clear_search.Visibility = (
            Visibility.Visible if query else Visibility.Collapsed
        )

        self._visible_items.Clear()
        for it in self._all_items:
            if it.is_sub and not show_sub:
                continue
            if tab != "all" and it.group != tab:
                continue
            if state_idx == 1 and it.active_state is not False:
                continue
            if state_idx == 2 and it.active_state is not True:
                continue
            if state_idx == 3 and not it.IsSelected:
                continue
            if tokens:
                matched = True
                for tok in tokens:
                    if tok not in it.search_text:
                        matched = False
                        break
                if not matched:
                    continue
            it.set_show_parent_hint(show_parent_hint)
            self._visible_items.Add(it)

        self._update_list_summary()
        self.txt_empty_state.Visibility = (
            Visibility.Visible if self._visible_items.Count == 0 else Visibility.Collapsed
        )

    def _update_selection_footer(self):
        sel_cnt = sum(1 for it in self._all_items if it.IsSelected)
        scope = self._get_selected_scope()
        tpl_sel_cnt = sum(1 for ti in self._all_tpl_items if ti.IsSelected)

        if scope == "pick_tpl" and tpl_sel_cnt == 0:
            self.txt_selected_count.Text = u"Đã chọn: {} mục (chưa chọn View Template)".format(
                sel_cnt
            )
            can_apply = False
        else:
            if scope == "pick_tpl":
                self.txt_selected_count.Text = u"{} Template · Đã chọn: {} mục".format(
                    tpl_sel_cnt, sel_cnt
                )
            else:
                self.txt_selected_count.Text = u"Đã chọn: {} mục".format(sel_cnt)
            can_apply = sel_cnt > 0 and scope is not None

        self.btn_hide.IsEnabled = can_apply
        self.btn_show.IsEnabled = can_apply

    def _refresh_list_safe(self):
        try:
            self.lb_items.Items.Refresh()
        except Exception:
            pass

    def _bind_events(self):
        # Preset Set events
        self.cmb_sets.SelectionChanged += self.on_set_selected
        self.btn_save_set.Click += self.on_save_set
        self.btn_delete_set.Click += self.on_delete_set

        # Template picker events
        self.txt_tpl_search.TextChanged += self.on_tpl_search_changed
        self.btn_tpl_clear_search.Click += self.on_tpl_clear_search
        self.btn_tpl_select_all.Click += self.on_tpl_select_all
        self.btn_tpl_unselect_all.Click += self.on_tpl_unselect_all
        self.lb_templates.AddHandler(
            CheckBox.ClickEvent, RoutedEventHandler(self.on_tpl_checkbox_click)
        )

        # Scope radios
        self.rb_scope_active.Checked += self.on_scope_changed
        self.rb_scope_pick_tpl.Checked += self.on_scope_changed

        # Category tabs & filters
        self.rb_tab_all.Checked += self.on_filter_changed
        self.rb_tab_model.Checked += self.on_filter_changed
        self.rb_tab_anno.Checked += self.on_filter_changed
        self.rb_tab_import.Checked += self.on_filter_changed
        self.rb_tab_rvt.Checked += self.on_filter_changed

        self.txt_search.TextChanged += self.on_filter_changed
        self.btn_clear_search.Click += self.on_clear_search
        self.cmb_state_filter.SelectionChanged += self.on_filter_changed
        self.chk_show_sub.Checked += self.on_sub_toggle
        self.chk_show_sub.Unchecked += self.on_sub_toggle

        self.btn_select_all.Click += self.on_select_all
        self.btn_unselect_all.Click += self.on_unselect_all

        self.lb_items.AddHandler(
            CheckBox.ClickEvent, RoutedEventHandler(self.on_item_checkbox_click)
        )

        self.btn_hide.Click += self.on_hide
        self.btn_show.Click += self.on_show
        self.btn_cancel.Click += self.on_cancel
        self.Loaded += self.on_window_loaded

    def on_window_loaded(self, sender, args):
        try:
            self.txt_search.Focus()
        except Exception:
            pass

    def on_filter_changed(self, sender, args):
        if self._suppress_events:
            return
        self._apply_filter()

    def on_sub_toggle(self, sender, args):
        if self._suppress_events:
            return
        self._update_tab_counts()
        self._apply_filter()

    def on_clear_search(self, sender, args):
        self.txt_search.Text = u""
        self.txt_search.Focus()

    def on_scope_changed(self, sender, args):
        self._update_selection_footer()

    def on_item_checkbox_click(self, sender, args):
        cb = args.OriginalSource
        if not isinstance(cb, CheckBox):
            return
        item = cb.DataContext
        if not isinstance(item, MAIItem):
            return

        new_state = bool(cb.IsChecked)
        item.IsSelected = new_state

        is_shift = (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift
        changed_many = False
        if is_shift and self._last_checked_item is not None:
            idx_a = self._visible_items.IndexOf(self._last_checked_item)
            idx_b = self._visible_items.IndexOf(item)
            if idx_a >= 0 and idx_b >= 0:
                lo = min(idx_a, idx_b)
                hi = max(idx_a, idx_b)
                for i in range(lo, hi + 1):
                    self._visible_items[i].IsSelected = new_state
                changed_many = True

        self._last_checked_item = item
        if changed_many:
            try:
                self.Dispatcher.BeginInvoke(Action(self._refresh_list_safe))
            except Exception:
                self._refresh_list_safe()

        self._update_selection_footer()

    def on_select_all(self, sender, args):
        for it in self._visible_items:
            it.IsSelected = True
        self._refresh_list_safe()
        self._update_selection_footer()

    def on_unselect_all(self, sender, args):
        for it in self._all_items:
            it.IsSelected = False
        self._set_status_note = u""
        self._refresh_list_safe()
        if self.cmb_state_filter.SelectedIndex == 3:
            self._apply_filter()
        else:
            self._update_list_summary()
        self._update_selection_footer()

    def _finish_with_action(self, action):
        chosen = [it for it in self._all_items if it.IsSelected]
        scope = self._get_selected_scope()
        chosen_tpls = [ti.view for ti in self._all_tpl_items if ti.IsSelected]
        if not chosen or scope is None:
            return
        if scope == "pick_tpl" and not chosen_tpls:
            return
        self.selected_scope = scope
        self.selected_action = action
        self.chosen_items = chosen
        self.chosen_templates = chosen_tpls
        self.enable_master = bool(self.chk_enable_master.IsChecked)
        self.DialogResult = True
        self.Close()

    def on_hide(self, sender, args):
        self._finish_with_action("hide")

    def on_show(self, sender, args):
        self._finish_with_action("show")

    def on_cancel(self, sender, args):
        self.selected_action = None
        self.DialogResult = False
        self.Close()


# ---------------------------------------------------------------------------
# Thực thi thay đổi Visibility trong Revit
# ---------------------------------------------------------------------------

def resolve_targets_for_group(view_data, scope_key, group_key, chosen_templates):
    """Trả về danh sách View / ViewTemplate cần chỉnh cho một nhóm (M/A/I/RVT) theo phạm vi."""
    seen = set()
    targets = []

    def _add(v):
        if v is None or not v.IsValidObject:
            return
        vid = get_id_val(v.Id)
        if vid not in seen:
            seen.add(vid)
            targets.append(v)

    if scope_key == "active":
        _add(view_data["active_target_by_group"].get(group_key))
        return targets

    if scope_key == "pick_tpl":
        for vt in chosen_templates:
            _add(vt)
        return targets

    return targets


def ensure_group_master_visible(view, group_key):
    try:
        if group_key == "model" and view.AreModelCategoriesHidden:
            view.AreModelCategoriesHidden = False
            return True
        if group_key == "anno" and view.AreAnnotationCategoriesHidden:
            view.AreAnnotationCategoriesHidden = False
            return True
        if group_key == "import" and view.AreImportCategoriesHidden:
            view.AreImportCategoriesHidden = False
            return True
    except Exception:
        pass
    return False


def apply_link_visibility(view, item, desired_hidden):
    """
    Ẩn/hiện 1 RevitLinkType (hoặc 1 RevitLinkInstance riêng lẻ) trên view/template.
    Trả về: "changed" | "unchanged" | "failed"
    """
    lt = item.link_type
    insts = item.instances

    if lt is None:
        if not insts:
            return "failed"
        inst = insts[0]
        if inst is None or not inst.IsValidObject:
            return "failed"
        try:
            is_hid = bool(inst.IsHidden(view))
            if desired_hidden:
                if is_hid:
                    return "unchanged"
                if not inst.CanBeHidden(view):
                    return "failed"
                ids = List[ElementId]()
                ids.Add(inst.Id)
                view.HideElements(ids)
                return "changed"
            else:
                if not is_hid:
                    return "unchanged"
                ids = List[ElementId]()
                ids.Add(inst.Id)
                view.UnhideElements(ids)
                return "changed"
        except Exception:
            return "failed"

    if not lt.IsValidObject:
        return "failed"

    if desired_hidden:
        try:
            if lt.IsHidden(view):
                return "unchanged"
        except Exception:
            pass

        try:
            if lt.CanBeHidden(view):
                ids = List[ElementId]()
                ids.Add(lt.Id)
                view.HideElements(ids)
                return "changed"
        except Exception:
            pass

        if insts:
            ids = List[ElementId]()
            already_all_hidden = True
            for inst in insts:
                if inst is None or not inst.IsValidObject:
                    continue
                try:
                    if not inst.IsHidden(view):
                        already_all_hidden = False
                        if inst.CanBeHidden(view):
                            ids.Add(inst.Id)
                except Exception:
                    pass
            if already_all_hidden:
                return "unchanged"
            if ids.Count > 0:
                try:
                    view.HideElements(ids)
                    return "changed"
                except Exception:
                    return "failed"
        return "failed"

    to_unhide = List[ElementId]()
    try:
        if lt.IsHidden(view):
            to_unhide.Add(lt.Id)
    except Exception:
        pass

    for inst in insts:
        if inst is None or not inst.IsValidObject:
            continue
        try:
            if inst.IsHidden(view):
                to_unhide.Add(inst.Id)
        except Exception:
            pass

    if to_unhide.Count == 0:
        return "unchanged"

    try:
        view.UnhideElements(to_unhide)
        return "changed"
    except Exception:
        any_ok = False
        for eid in to_unhide:
            try:
                single = List[ElementId]()
                single.Add(eid)
                view.UnhideElements(single)
                any_ok = True
            except Exception:
                pass
        return "changed" if any_ok else "failed"


def apply_mai_visibility(
    doc,
    uidoc,
    view_data,
    scope_key,
    action,
    chosen_items,
    chosen_templates,
    enable_master,
):
    """Thực thi ẩn/hiện toàn bộ mục đã chọn trong 1 Transaction duy nhất."""
    desired_hidden = action == "hide"

    items_by_group = {}
    for it in chosen_items:
        items_by_group.setdefault(it.group, []).append(it)

    updated_template_ids = set()
    updated_view_ids = set()
    total_changes = 0
    failed_ops = 0

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        for group_key, group_items in items_by_group.items():
            targets = resolve_targets_for_group(
                view_data, scope_key, group_key, chosen_templates
            )
            for v in targets:
                view_changed = False

                if group_key == "rvt_link":
                    for it in group_items:
                        st = apply_link_visibility(v, it, desired_hidden)
                        if st == "changed":
                            view_changed = True
                            total_changes += 1
                        elif st == "failed":
                            failed_ops += 1
                else:
                    if enable_master and not desired_hidden:
                        if ensure_group_master_visible(v, group_key):
                            view_changed = True

                    for it in group_items:
                        try:
                            if not v.CanCategoryBeHidden(it.cat_id):
                                continue
                            cur_hidden = bool(v.GetCategoryHidden(it.cat_id))
                            if cur_hidden != desired_hidden:
                                v.SetCategoryHidden(it.cat_id, desired_hidden)
                                view_changed = True
                                total_changes += 1
                        except Exception:
                            failed_ops += 1

                if view_changed:
                    vid = get_id_val(v.Id)
                    if v.IsTemplate:
                        updated_template_ids.add(vid)
                    else:
                        updated_view_ids.add(vid)

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể cập nhật hiển thị:\n{}".format(ex),
        )
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass

    if scope_key == "active":
        if failed_ops > 0 and total_changes == 0:
            TaskDialog.Show(
                TOOL_TITLE,
                u"Một số mục đã chọn không thể thay đổi trên View/Template hiện hành.",
            )
        return

    action_label = u"Đã ẩn" if desired_hidden else u"Đã hiện"
    lines = [
        u"{} {} mục đã chọn:".format(action_label, len(chosen_items)),
        u"• View Template đã cập nhật: {}".format(len(updated_template_ids)),
        u"• Tổng số thay đổi đã áp dụng: {}".format(total_changes),
    ]
    if total_changes == 0 and failed_ops == 0:
        lines.append(u"• Tất cả mục đều đã ở đúng trạng thái mong muốn.")
    if failed_ops > 0:
        lines.append(u"• Lượt bỏ qua do không thể chỉnh sửa: {}".format(failed_ops))

    TaskDialog.Show(TOOL_TITLE, u"\n".join(lines))


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    view_data = collect_project_views(doc, active_view)
    if view_data["probe_view"] is None:
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không tìm thấy view đồ họa nào trong dự án để đọc danh sách Categories.",
        )
        return

    all_items = collect_mai_items(doc, view_data)
    if not all_items:
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không tìm thấy Category (Model / Annotation / Imported) hay Revit Link nào.",
        )
        return

    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
    win = OnOffMAIWindow(
        xaml_path=xaml_path,
        view_data=view_data,
        all_items=all_items,
    )
    if not win.ShowDialog() or win.selected_action is None:
        return

    apply_mai_visibility(
        doc=doc,
        uidoc=uidoc,
        view_data=view_data,
        scope_key=win.selected_scope,
        action=win.selected_action,
        chosen_items=win.chosen_items,
        chosen_templates=win.chosen_templates,
        enable_master=win.enable_master,
    )


if __name__ == "__main__":
    main()
