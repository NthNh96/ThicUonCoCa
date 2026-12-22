# -*- coding: utf-8 -*-
__title__ = "Delete\n2D"
__doc__ = (
    u"Quét chọn các View (Viewport) trên Sheet, mở bảng tùy chọn tích chọn các Category "
    u"đối tượng 2D cần xóa và tự động xóa trong các View đã chọn."
)

from collections import defaultdict
import json
import os

import clr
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
    Thickness,
    VerticalAlignment,
    Visibility,
)
from System.Windows.Controls import Border, CheckBox, ColumnDefinition, Grid, TextBlock
from System.Windows.Media import ColorConverter, SolidColorBrush

from Autodesk.Revit.DB import (
    BuiltInCategory,
    CategoryType,
    DetailCurve,
    Dimension,
    ElementId,
    ElementType,
    FailureProcessingResult,
    FailureSeverity,
    FilledRegion,
    FilteredElementCollector,
    Group,
    IFailuresPreprocessor,
    ImportInstance,
    IndependentTag,
    RevisionCloud,
    RevitLinkInstance,
    Sketch,
    SketchPlane,
    SpatialElementTag,
    SpotDimension,
    TextNote,
    Transaction,
    View,
    Viewport,
    ViewSchedule,
    ViewSheet,
    ViewType,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter
from pyrevit import DB, forms, revit, script

doc = revit.doc
uidoc = revit.uidoc

CONFIG_SECTION = "delete_2d_options"
CONFIG_SELECTED_KEYS = "selected_category_keys_json"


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


def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def bic_int(bic_name):
    try:
        return int(getattr(BuiltInCategory, bic_name))
    except Exception:
        return None


def build_category_int_set(bic_names):
    result = set()
    for name in bic_names:
        val = bic_int(name)
        if val is not None:
            result.add(val)
    return result


def make_brush(hex_color):
    return SolidColorBrush(ColorConverter.ConvertFromString(hex_color))


# Các category hệ thống / view / datum TUYỆT ĐỐI KHÔNG BAO GIỜ XÓA
FORBIDDEN_CATEGORY_IDS = build_category_int_set([
    "OST_Viewers",
    "OST_Views",
    "OST_Cameras",
    "OST_Elev",
    "OST_Sections",
    "OST_Callouts",
    "OST_SectionHeads",
    "OST_ElevationMarks",
    "OST_CalloutHeads",
    "OST_LevelHeads",
    "OST_GridHeads",
    "OST_CLines",
    "OST_Grids",
    "OST_Levels",
    "OST_Matchline",
    "OST_VolumeOfInterest",
    "OST_SketchLines",
    "OST_Constraints",
    "OST_Viewports",
    "OST_ViewportLabel",
    "OST_TitleBlocks",
    "OST_Sheets",
    "OST_ScheduleGraphics",
    "OST_ProjectBasePoint",
    "OST_SharedBasePoint",
    "OST_SitePoint",
    "OST_GuideGrid",
    "OST_ReferencePoints",
    "OST_AdaptivePoints",
    "OST_RasterImages",
    "OST_ImportObjectStyles",
])

# Các category đối tượng 2D được phép xóa
ALLOWED_2D_CATEGORY_IDS = build_category_int_set([
    "OST_DetailComponents",
    "OST_InsulationLines",
    "OST_GenericAnnotation",
    "OST_RevisionClouds",
    "OST_RevisionCloudTags",
    "OST_TextNotes",
    "OST_Dimensions",
    "OST_SpotElevations",
    "OST_SpotCoordinates",
    "OST_SpotSlopes",
    "OST_StairsPaths",
    "OST_StairsCutMarks",
    "OST_StairsRiserNumbers",
    "OST_StairsUpDownArrows",
    "OST_RampUpDownArrows",
    "OST_SpanDirectionSymbol",
    "OST_KeynoteTags",
    "OST_MaterialTags",
    "OST_MultiCategoryTags",
    "OST_RoomTags",
    "OST_AreaTags",
    "OST_MEPSpaceTags",
    "OST_MultiReferenceAnnotations",
    "OST_PathOfTravelLines",
    "OST_PathOfTravelTags",
    "OST_MaskingRegion",
    "OST_CloudLines",
])

DETAIL_GROUP_CATEGORY_IDS = build_category_int_set([
    "OST_IOSDetailGroups",
    "OST_IOSAttachedDetailGroups",
])

INSULATION_CAT_INT = bic_int("OST_InsulationLines")

ANNOTATION_SYMBOL_TYPE = getattr(DB, "AnnotationSymbol", None)
MULTI_REF_ANN_TYPE = getattr(DB, "MultiReferenceAnnotation", None)
DATUM_PLANE_TYPE = getattr(DB, "DatumPlane", None)
REF_PLANE_TYPE = getattr(DB, "ReferencePlane", None)
ELEV_MARKER_TYPE = getattr(DB, "ElevationMarker", None)
IMAGE_INSTANCE_TYPE = getattr(DB, "ImageInstance", None)


class ViewportSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, Viewport)

    def AllowReference(self, reference, position):
        return False


class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for fma in list(failuresAccessor.GetFailureMessages()):
                if fma.GetSeverity() == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(fma)
        except Exception:
            pass
        return FailureProcessingResult.Continue


def is_supported_target_view(view):
    if view is None or not isinstance(view, View):
        return False
    if view.IsTemplate:
        return False
    if isinstance(view, (ViewSheet, ViewSchedule)):
        return False
    if view.ViewType in (
        ViewType.DrawingSheet,
        ViewType.Schedule,
        ViewType.ProjectBrowser,
        ViewType.SystemBrowser,
        ViewType.Internal,
        ViewType.Undefined,
        ViewType.ColumnSchedule,
        ViewType.PanelSchedule,
        ViewType.Report,
    ):
        return False
    return True


def extract_views_from_elements(elements):
    views = []
    seen = set()
    for el in elements:
        if el is None:
            continue
        target_view = None
        if isinstance(el, Viewport):
            target_view = doc.GetElement(el.ViewId)
        elif isinstance(el, View):
            target_view = el

        if is_supported_target_view(target_view):
            vid = eid_int(target_view.Id)
            if vid not in seen:
                seen.add(vid)
                views.append(target_view)
    return views


def get_target_views():
    # 1. Ưu tiên các Viewport / View đã chọn sẵn trước khi bấm tool
    pre_sel_ids = list(uidoc.Selection.GetElementIds())
    if pre_sel_ids:
        pre_elems = [doc.GetElement(eid) for eid in pre_sel_ids]
        pre_views = extract_views_from_elements(pre_elems)
        if pre_views:
            return pre_views

    active_view = doc.ActiveView

    # 2. Nếu đang mở Sheet -> quét chọn các Viewport trên Sheet
    if isinstance(active_view, ViewSheet):
        vp_ids = list(active_view.GetAllViewports())
        if not vp_ids:
            forms.alert(
                u"Sheet hiện tại không có View (Viewport) nào.",
                title=u"Delete 2D",
            )
            return []

        try:
            picked = uidoc.Selection.PickElementsByRectangle(
                ViewportSelectionFilter(),
                u"Quét chọn các View trên Sheet cần xóa đối tượng 2D (ESC để hủy)",
            )
        except OperationCanceledException:
            return []
        except Exception as ex:
            forms.alert(
                u"Không thể quét chọn View trên Sheet:\n{}".format(to_unicode(ex)),
                title=u"Delete 2D",
            )
            return []

        views = extract_views_from_elements(picked)
        if not views:
            forms.alert(
                u"Không có View hợp lệ nào được chọn trong vùng quét.",
                title=u"Delete 2D",
            )
        return views

    # 3. Nếu đang mở trực tiếp một View (không phải Sheet) -> mở thẳng bảng tùy chọn cho View này
    if is_supported_target_view(active_view):
        return [active_view]

    forms.alert(
        u"Vui lòng mở một Sheet để quét chọn các View (hoặc chọn sẵn View/Viewport trước khi chạy tool).",
        title=u"Delete 2D",
    )
    return []


def get_category_int(el):
    try:
        if el.Category is not None:
            return eid_int(el.Category.Id)
    except Exception:
        pass
    return None


def get_category_label(el):
    try:
        if el.Category is not None and el.Category.Name:
            return to_unicode(el.Category.Name)
    except Exception:
        pass
    return to_unicode(el.GetType().Name)


def is_masking_region(fr):
    try:
        if hasattr(fr, "IsMasking"):
            return bool(fr.IsMasking)
    except Exception:
        pass
    try:
        tid = fr.GetTypeId()
        if tid is None or eid_int(tid) <= 0:
            return True
    except Exception:
        pass
    return False


def get_2d_category_key_and_label(el):
    """
    Trả về (cat_key, cat_label) rõ ràng cho bảng chọn Category:
    - Tách riêng Masking Regions, Filled Regions, Detail Items, Detail Lines, Insulation
    - Giữ đúng tên Category gốc của Revit cho các loại Tag, Dimension, Text Note, v.v.
    """
    if isinstance(el, FilledRegion):
        if is_masking_region(el):
            return "MASKING_REGION", u"Masking Regions"
        return "FILLED_REGION", u"Filled Regions"

    cat_int = get_category_int(el)
    if INSULATION_CAT_INT is not None and cat_int == INSULATION_CAT_INT:
        return "CAT_{}".format(cat_int), get_category_label(el)

    if isinstance(el, DetailCurve):
        return "DETAIL_LINES", u"Detail Lines"

    if cat_int is not None:
        return "CAT_{}".format(cat_int), get_category_label(el)

    type_name = to_unicode(el.GetType().Name)
    return "TYPE_{}".format(type_name), type_name


def is_protected_system_class(el):
    if isinstance(
        el,
        (
            ElementType,
            Sketch,
            SketchPlane,
            View,
            Viewport,
            ImportInstance,
            RevitLinkInstance,
        ),
    ):
        return True
    if IMAGE_INSTANCE_TYPE is not None and isinstance(el, IMAGE_INSTANCE_TYPE):
        return True
    if DATUM_PLANE_TYPE is not None and isinstance(el, DATUM_PLANE_TYPE):
        return True
    if REF_PLANE_TYPE is not None and isinstance(el, REF_PLANE_TYPE):
        return True
    if ELEV_MARKER_TYPE is not None and isinstance(el, ELEV_MARKER_TYPE):
        return True
    return False


def classify_2d_element(el, allowed_owner_ids, protected_ids, sketch_child_ids):
    """
    Trả về:
      - 'container': đối tượng 2D dạng nhóm/vùng (xóa trước để tự xóa sketch/member con)
      - 'element': đối tượng 2D độc lập (xóa sau)
      - None: không phải đối tượng 2D được phép xóa
    """
    if el is None or not el.IsValidObject:
        return None

    el_id_int = eid_int(el.Id)
    if el_id_int <= 0 or el_id_int in protected_ids or el_id_int in sketch_child_ids:
        return None

    if is_protected_system_class(el):
        return None

    try:
        if not el.ViewSpecific:
            return None
        if eid_int(el.OwnerViewId) not in allowed_owner_ids:
            return None
    except Exception:
        return None

    # Bỏ qua phần tử con đang nằm trong Group (Detail Group sẽ được xóa ở cấp Group)
    try:
        if el.GroupId is not None and eid_int(el.GroupId) > 0:
            return None
    except Exception:
        pass

    cat_int = get_category_int(el)
    if cat_int in FORBIDDEN_CATEGORY_IDS:
        return None

    # Pass 1: Container 2D (Detail Group, Filled/Masking Region, Revision Cloud, MultiReferenceAnnotation)
    if isinstance(el, Group):
        if cat_int in DETAIL_GROUP_CATEGORY_IDS:
            return "container"
        return None

    if isinstance(el, (FilledRegion, RevisionCloud)):
        return "container"

    if MULTI_REF_ANN_TYPE is not None and isinstance(el, MULTI_REF_ANN_TYPE):
        return "container"

    # Pass 2: Các đối tượng 2D độc lập
    if isinstance(
        el,
        (
            DetailCurve,
            Dimension,
            SpotDimension,
            IndependentTag,
            SpatialElementTag,
            TextNote,
        ),
    ):
        return "element"

    if ANNOTATION_SYMBOL_TYPE is not None and isinstance(el, ANNOTATION_SYMBOL_TYPE):
        return "element"

    if cat_int in ALLOWED_2D_CATEGORY_IDS:
        return "element"

    # Bao phủ thêm các category Annotation 2D tùy biến (ví dụ tag MEP/Kết cấu khác)
    try:
        if el.Category is not None and el.Category.CategoryType == CategoryType.Annotation:
            return "element"
    except Exception:
        pass

    return None


def collect_2d_items_in_view(view):
    """
    Quét toàn bộ đối tượng 2D hợp lệ trong một View.
    Trả về danh sách tuple: (kind, ElementId, cat_key, cat_label)
    """
    primary_id = ElementId.InvalidElementId
    try:
        primary_id = view.GetPrimaryViewId()
    except Exception:
        primary_id = ElementId.InvalidElementId

    is_dependent = eid_int(primary_id) > 0
    if is_dependent:
        candidates = list(
            FilteredElementCollector(doc, view.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        allowed_owner_ids = set([eid_int(view.Id), eid_int(primary_id)])
    else:
        candidates = list(
            FilteredElementCollector(doc)
            .OwnedByView(view.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        allowed_owner_ids = set([eid_int(view.Id)])

    # Bảo vệ toàn bộ đối tượng nằm trong Sketch không thuộc FilledRegion/RevisionCloud (ví dụ Crop Region Sketch)
    protected_ids = set()
    sketch_child_ids = set()
    sketches = list(
        FilteredElementCollector(doc).OwnedByView(view.Id).OfClass(Sketch).ToElements()
    )
    if is_dependent:
        sketches.extend(
            list(
                FilteredElementCollector(doc)
                .OwnedByView(primary_id)
                .OfClass(Sketch)
                .ToElements()
            )
        )

    for el in sketches:
        owner_el = None
        try:
            oid = el.OwnerId
            if oid is not None and eid_int(oid) > 0:
                owner_el = doc.GetElement(oid)
        except Exception:
            owner_el = None

        is_deletable_parent = isinstance(owner_el, (FilledRegion, RevisionCloud))
        try:
            for sub_id in el.GetAllElements():
                sid = eid_int(sub_id)
                if is_deletable_parent:
                    sketch_child_ids.add(sid)
                else:
                    protected_ids.add(sid)
        except Exception:
            pass

    items = []
    seen = set()

    for el in candidates:
        el_id_int = eid_int(el.Id)
        if el_id_int in seen:
            continue
        kind = classify_2d_element(el, allowed_owner_ids, protected_ids, sketch_child_ids)
        if kind is not None:
            seen.add(el_id_int)
            cat_key, cat_label = get_2d_category_key_and_label(el)
            items.append((kind, el.Id, cat_key, cat_label))

    return items


def load_saved_category_keys():
    try:
        cfg = script.get_config(CONFIG_SECTION)
        raw = getattr(cfg, CONFIG_SELECTED_KEYS, None)
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return set(parsed)
    except Exception:
        pass
    return None


def save_selected_category_keys(selected_keys):
    try:
        cfg = script.get_config(CONFIG_SECTION)
        setattr(cfg, CONFIG_SELECTED_KEYS, json.dumps(sorted(list(selected_keys))))
        script.save_config()
    except Exception:
        pass


class Delete2DOptionWindow(forms.WPFWindow):
    def __init__(self, xaml_path, target_views, category_entries, saved_keys):
        self.confirmed = False
        self.row_items = []
        forms.WPFWindow.__init__(self, xaml_path)

        total_elements = sum(entry["count"] for entry in category_entries)
        view_names = [to_unicode(v.Name) for v in target_views]
        if len(view_names) <= 3:
            names_preview = u", ".join(view_names)
        else:
            names_preview = u"{} ... (+{} View)".format(
                u", ".join(view_names[:3]),
                len(view_names) - 3,
            )
        self.txt_view_summary.Text = (
            u"Đã chọn {} View ({}) — Tìm thấy {} đối tượng 2D thuộc {} Category."
        ).format(
            len(target_views),
            names_preview,
            total_elements,
            len(category_entries),
        )

        # Khôi phục lựa chọn trước đó nếu có category trùng khớp; nếu không thì chọn tất cả
        found_keys = set(entry["key"] for entry in category_entries)
        use_saved = (saved_keys is not None) and bool(found_keys.intersection(saved_keys))

        border_brush = make_brush("#F1F5F9")
        text_brush = make_brush("#1E293B")
        pill_bg = make_brush("#FCE3EE")
        pill_fg = make_brush("#B80D57")

        for idx, entry in enumerate(category_entries):
            is_checked = (entry["key"] in saved_keys) if use_saved else True

            row_border = Border()
            row_border.Padding = Thickness(6, 5, 6, 5)
            row_border.BorderBrush = border_brush
            row_border.BorderThickness = (
                Thickness(0, 0, 0, 1) if idx < len(category_entries) - 1 else Thickness(0)
            )

            grid = Grid()
            col_left = ColumnDefinition()
            col_left.Width = GridLength(1, GridUnitType.Star)
            col_right = ColumnDefinition()
            col_right.Width = GridLength.Auto
            grid.ColumnDefinitions.Add(col_left)
            grid.ColumnDefinitions.Add(col_right)

            chk = CheckBox()
            chk.Content = entry["label"]
            chk.IsChecked = is_checked
            chk.Foreground = text_brush
            chk.FontSize = 12.5
            chk.VerticalAlignment = VerticalAlignment.Center
            chk.VerticalContentAlignment = VerticalAlignment.Center
            chk.HorizontalAlignment = HorizontalAlignment.Stretch
            chk.Checked += self.on_checkbox_changed
            chk.Unchecked += self.on_checkbox_changed
            Grid.SetColumn(chk, 0)
            grid.Children.Add(chk)

            badge = Border()
            badge.Background = pill_bg
            badge.CornerRadius = CornerRadius(10)
            badge.Padding = Thickness(8, 2, 8, 2)
            badge.VerticalAlignment = VerticalAlignment.Center
            badge.Margin = Thickness(8, 0, 0, 0)

            cnt_txt = TextBlock()
            cnt_txt.Text = to_unicode(entry["count"])
            cnt_txt.Foreground = pill_fg
            cnt_txt.FontWeight = FontWeights.SemiBold
            cnt_txt.FontSize = 11.5
            badge.Child = cnt_txt

            Grid.SetColumn(badge, 1)
            grid.Children.Add(badge)

            row_border.Child = grid
            self.sp_categories.Children.Add(row_border)

            self.row_items.append({
                "key": entry["key"],
                "label": entry["label"],
                "label_lower": entry["label"].lower(),
                "count": entry["count"],
                "checkbox": chk,
                "row": row_border,
            })

        self._update_summary()

    def _update_summary(self):
        sel_cats = 0
        sel_elems = 0
        for item in self.row_items:
            if bool(item["checkbox"].IsChecked):
                sel_cats += 1
                sel_elems += item["count"]

        self.txt_selected_summary.Text = u"Đã chọn: {}/{} category ({} đối tượng)".format(
            sel_cats, len(self.row_items), sel_elems
        )
        has_sel = sel_cats > 0
        self.btn_delete.IsEnabled = has_sel
        self.btn_delete.Opacity = 1.0 if has_sel else 0.45

    def on_checkbox_changed(self, sender, args):
        self._update_summary()

    def on_select_all(self, sender, args):
        for item in self.row_items:
            if item["row"].Visibility == Visibility.Visible:
                item["checkbox"].IsChecked = True
        self._update_summary()

    def on_unselect_all(self, sender, args):
        for item in self.row_items:
            if item["row"].Visibility == Visibility.Visible:
                item["checkbox"].IsChecked = False
        self._update_summary()

    def on_filter_changed(self, sender, args):
        query = to_unicode(self.txt_filter.Text).strip().lower()
        self.txt_filter_hint.Visibility = (
            Visibility.Collapsed if query else Visibility.Visible
        )
        for item in self.row_items:
            if not query or (query in item["label_lower"]):
                item["row"].Visibility = Visibility.Visible
            else:
                item["row"].Visibility = Visibility.Collapsed

    def on_delete(self, sender, args):
        if not self.get_selected_keys():
            forms.alert(
                u"Vui lòng tích chọn ít nhất 1 Category cần xóa.",
                title=u"Delete 2D",
            )
            return
        self.confirmed = True
        self.Close()

    def on_cancel(self, sender, args):
        self.confirmed = False
        self.Close()

    def get_selected_keys(self):
        return set(
            item["key"]
            for item in self.row_items
            if bool(item["checkbox"].IsChecked)
        )


def prepare_element_for_delete(el):
    """Mở khóa Pin và khóa Dimension trước khi xóa để tránh lỗi hoặc cảnh báo."""
    if el is None or not el.IsValidObject:
        return
    try:
        if el.Pinned:
            el.Pinned = False
    except Exception:
        pass

    if isinstance(el, Dimension):
        try:
            if el.AreSegmentsEqual:
                el.AreSegmentsEqual = False
        except Exception:
            pass
        try:
            if el.NumberOfSegments > 0:
                for seg in el.Segments:
                    try:
                        if seg.IsLocked:
                            seg.IsLocked = False
                    except Exception:
                        pass
            else:
                if el.IsLocked:
                    el.IsLocked = False
        except Exception:
            pass


def delete_items_safely(item_pairs, category_counts):
    """
    item_pairs: list of (ElementId, cat_label)
    """
    valid_ids = []
    id_to_label = {}

    for eid, cat_label in item_pairs:
        el = doc.GetElement(eid)
        if el is None or not el.IsValidObject:
            continue
        prepare_element_for_delete(el)
        valid_ids.append(eid)
        id_to_label[eid_int(eid)] = cat_label

    if not valid_ids:
        return 0, 0

    # Thử xóa hàng loạt trước (nhanh nhất)
    try:
        net_ids = List[ElementId](valid_ids)
        doc.Delete(net_ids)
        for eid in valid_ids:
            category_counts[id_to_label[eid_int(eid)]] += 1
        return len(valid_ids), 0
    except Exception:
        pass

    # Fallback: xóa từng đối tượng nếu có 1 phần tử bị khóa (VD: Revision Cloud đã phát hành / Workset khóa)
    deleted_count = 0
    failed_count = 0
    for eid in valid_ids:
        el = doc.GetElement(eid)
        if el is None or not el.IsValidObject:
            continue
        try:
            doc.Delete(eid)
            deleted_count += 1
            category_counts[id_to_label[eid_int(eid)]] += 1
        except Exception:
            failed_count += 1

    return deleted_count, failed_count


def main():
    target_views = get_target_views()
    if not target_views:
        return

    # Bước 1: Quét toàn bộ đối tượng 2D trong các View đã chọn để thống kê theo Category
    per_view_items = []
    cat_summary = {}

    for view in target_views:
        items = collect_2d_items_in_view(view)
        per_view_items.append((view, items))
        for _kind, _eid, cat_key, cat_label in items:
            if cat_key not in cat_summary:
                cat_summary[cat_key] = {
                    "key": cat_key,
                    "label": cat_label,
                    "count": 0,
                }
            cat_summary[cat_key]["count"] += 1

    if not cat_summary:
        forms.alert(
            u"Không tìm thấy đối tượng 2D nào trong {} View đã chọn.".format(
                len(target_views)
            ),
            title=u"Delete 2D",
        )
        return

    category_entries = sorted(
        cat_summary.values(),
        key=lambda x: (x["label"].lower(), x["label"]),
    )

    # Bước 2: Hiển thị bảng Option tích chọn Category muốn xóa
    xaml_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "ui.xaml"
    )
    saved_keys = load_saved_category_keys()
    dlg = Delete2DOptionWindow(xaml_path, target_views, category_entries, saved_keys)
    dlg.ShowDialog()

    if not dlg.confirmed:
        return

    selected_keys = dlg.get_selected_keys()
    if not selected_keys:
        return

    save_selected_category_keys(selected_keys)

    # Bước 3: Xóa các đối tượng thuộc những Category đã tích chọn
    total_deleted = 0
    total_failed = 0
    category_counts = defaultdict(int)
    per_view_results = []

    t = Transaction(doc, "Delete 2D")
    try:
        t.Start()
        fail_opts = t.GetFailureHandlingOptions()
        fail_opts.SetFailuresPreprocessor(WarningSwallower())
        t.SetFailureHandlingOptions(fail_opts)

        for view, items in per_view_items:
            container_pairs = [
                (eid, cat_label)
                for kind, eid, cat_key, cat_label in items
                if kind == "container" and cat_key in selected_keys
            ]
            element_pairs = [
                (eid, cat_label)
                for kind, eid, cat_key, cat_label in items
                if kind == "element" and cat_key in selected_keys
            ]

            d1, f1 = delete_items_safely(container_pairs, category_counts)
            d2, f2 = delete_items_safely(element_pairs, category_counts)

            view_deleted = d1 + d2
            view_failed = f1 + f2
            total_deleted += view_deleted
            total_failed += view_failed
            per_view_results.append((to_unicode(view.Name), view_deleted, view_failed))

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi xóa đối tượng 2D:\n{}".format(to_unicode(ex)),
            title=u"Delete 2D",
        )
        return
    finally:
        t.Dispose()

    lines = [
        u"Đã xử lý {} View — Xóa tổng cộng {} đối tượng 2D.".format(
            len(target_views), total_deleted
        )
    ]

    if per_view_results:
        lines.append(u"")
        lines.append(u"Chi tiết theo View:")
        max_show = 15
        for vname, vdel, vfail in per_view_results[:max_show]:
            if vfail > 0:
                lines.append(
                    u"- {}: xóa {} đối tượng (bỏ qua {} bị khóa)".format(
                        vname, vdel, vfail
                    )
                )
            else:
                lines.append(u"- {}: xóa {} đối tượng".format(vname, vdel))
        if len(per_view_results) > max_show:
            lines.append(
                u"... và {} View khác.".format(len(per_view_results) - max_show)
            )

    if category_counts:
        lines.append(u"")
        lines.append(u"Phân loại đã xóa:")
        for cat_name, cnt in sorted(
            category_counts.items(), key=lambda x: (-x[1], x[0])
        ):
            lines.append(u"- {}: {}".format(cat_name, cnt))

    if total_failed > 0:
        lines.append(u"")
        lines.append(
            u"Lưu ý: {} đối tượng không thể xóa (có thể do Revision đã phát hành hoặc Workset bị khóa).".format(
                total_failed
            )
        )

    forms.alert(u"\n".join(lines), title=u"Delete 2D")


if __name__ == "__main__":
    main()
