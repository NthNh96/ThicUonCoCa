# -*- coding: utf-8 -*-
__title__ = "Layout"
__doc__ = (
    u"Tự động sắp xếp các Viewport được chọn nằm gọn trong khung viền trong của Sheet, "
    u"lấy view trên cùng bên trái có mép trái Crop View cách khung trong theo khoảng cách nhập vào làm chuẩn, "
    u"căn thẳng cột theo mép trái Crop View, căn thẳng hàng ngang và căn thẳng tên Viewport."
)

import clr

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Windows import ResizeMode, SizeToContent, Window, WindowStartupLocation
from System.Windows.Markup import XamlReader

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Curve,
    CurveElement,
    DatumEnds,
    DatumExtentType,
    DetailCurve,
    ElementId,
    ElementTransformUtils,
    FamilyInstance,
    FilteredElementCollector,
    GeometryInstance,
    Grid,
    GridType,
    Level,
    Line,
    Options,
    PolyLine,
    RevitLinkInstance,
    Solid,
    SubTransaction,
    Transaction,
    UnitTypeId,
    UnitUtils,
    View,
    ViewDetailLevel,
    Viewport,
    ViewSheet,
    ViewType,
    XYZ,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from pyrevit import forms, revit, script

doc = revit.doc
uidoc = revit.uidoc

CONFIG_FIRST_LEFT_MM_KEY = "layout_first_crop_left_mm"
CONFIG_LABEL_BELOW_LEVEL_MM_KEY = "layout_label_below_level_mm"

# ==============================================================================
# THÔNG SỐ CHUẨN LAYOUT TRÊN KHỔ GIẤY (mm trên Sheet) — REVIT 2024.3.6
# ==============================================================================
FIRST_CROP_LEFT_FROM_INNER_FRAME_MM = 68.0  # Mặc định: mép trái Crop View đầu tiên cách khung trong 68mm
DEFAULT_LABEL_BELOW_LEVEL_MM = 17.0         # Mặc định: tên Viewport cách đường Level thấy được 17mm
FALLBACK_FRAME_MARGIN_MM = 10.0             # Lề dự phòng nếu không đọc được viền trong TitleBlock
RIGHT_INNER_PADDING_MM = 1.5                # Cách mép phải vùng vẽ tối thiểu 1.5mm
TOP_BOTTOM_MAX_PADDING_MM = 8.0             # Lề trên/dưới tối đa trong khung trong
TOP_BOTTOM_MIN_PADDING_MM = 2.0             # Lề trên/dưới tối thiểu trong khung trong
BOX_OUTLINE_TRIM_X_MM = 2.0                 # Bù trừ viền đệm trắng vô hình (~2.4mm mỗi bên) của Viewport.GetBoxOutline()
BOX_OUTLINE_TRIM_TOP_MM = 2.0               # Bù trừ viền đệm trắng phía trên của Viewport.GetBoxOutline()
BOX_OUTLINE_TRIM_BOT_MM = 2.0               # Bù trừ viền đệm trắng phía dưới của Viewport.GetBoxOutline()
LABEL_TRIM_BOTTOM_MM = 1.5                  # Bù trừ viền đệm trắng phía dưới chữ của Viewport.GetLabelOutline()
PREFERRED_MAX_GAP_X_MM = 4.0                # Khoảng cách ngang đẹp tối đa giữa các view
MIN_GAP_X_MM = 0.2                          # Khoảng cách ngang tối thiểu giữa các view (trên box đã bù padding)
PREFERRED_MAX_GAP_Y_MM = 18.0               # Khoảng cách dọc đẹp tối đa giữa các hàng
MIN_GAP_Y_MM = 1.0                          # Khoảng cách dọc tối thiểu giữa các hàng
DEFAULT_LABEL_HEIGHT_MM = 4.5               # Chiều cao dự phòng của tên Viewport nếu không đo được
DEFAULT_GRID_BUBBLE_DIAMETER_MM = 3.2       # Đường kính dự phòng của bubble Grid trên khổ giấy (mm)

MOVE_EPSILON_FT = 1e-5
ALIGN_TOL_FT = 1e-3  # ~0.3 mm

XAML_OFFSET_DIALOG = u"""
<Grid xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
      Margin="16"
      Width="440">
    <Grid.RowDefinitions>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="6"/>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="12"/>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="6"/>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="16"/>
        <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <TextBlock Grid.Row="0"
               Text="Khoảng cách mép trái Crop View đầu tiên đến khung trong (mm):"
               TextWrapping="Wrap"
               FontSize="12.5"
               FontWeight="SemiBold"/>

    <TextBox Grid.Row="2"
             x:Name="txtOffset"
             Height="28"
             FontSize="13"
             Padding="6,3"
             VerticalContentAlignment="Center"/>

    <TextBlock Grid.Row="4"
               Text="Khoảng cách tên Viewport cách Level thấy được (mm):"
               TextWrapping="Wrap"
               FontSize="12.5"
               FontWeight="SemiBold"/>

    <TextBox Grid.Row="6"
             x:Name="txtLabelBelowLevel"
             Height="28"
             FontSize="13"
             Padding="6,3"
             VerticalContentAlignment="Center"/>

    <StackPanel Grid.Row="8"
                Orientation="Horizontal"
                HorizontalAlignment="Right">
        <Button x:Name="btnCancel"
                Content="Hủy"
                Width="78"
                Height="28"
                Margin="0,0,8,0"
                IsCancel="True"/>
        <Button x:Name="btnOk"
                Content="OK"
                Width="86"
                Height="28"
                IsDefault="True"/>
    </StackPanel>
</Grid>
"""


class LayoutOptionWindow(Window):
    def __init__(
        self,
        default_left_mm=FIRST_CROP_LEFT_FROM_INNER_FRAME_MM,
        default_label_mm=DEFAULT_LABEL_BELOW_LEVEL_MM,
    ):
        self.Title = u"Layout"
        self.SizeToContent = SizeToContent.WidthAndHeight
        self.WindowStartupLocation = WindowStartupLocation.CenterScreen
        self.ResizeMode = ResizeMode.NoResize
        self.Topmost = True

        root = XamlReader.Parse(XAML_OFFSET_DIALOG)
        self.Content = root

        self.txt_offset = root.FindName("txtOffset")
        self.txt_label_below = root.FindName("txtLabelBelowLevel")
        self.btn_ok = root.FindName("btnOk")
        self.btn_cancel = root.FindName("btnCancel")

        self.txt_offset.Text = u"{:g}".format(float(default_left_mm))
        self.txt_label_below.Text = u"{:g}".format(float(default_label_mm))
        self.txt_offset.SelectAll()
        self.txt_offset.Focus()

        self.btn_ok.Click += self.on_ok
        self.btn_cancel.Click += self.on_cancel

        self.offset_mm = None
        self.label_below_level_mm = None
        self.confirmed = False

    def on_ok(self, sender, args):
        raw_left = (self.txt_offset.Text or u"").strip().replace(u",", u".")
        raw_lbl = (self.txt_label_below.Text or u"").strip().replace(u",", u".")
        try:
            val_left = float(raw_left)
            val_lbl = float(raw_lbl)
        except ValueError:
            forms.alert(
                u"Vui lòng nhập giá trị số hợp lệ (mm) cho cả 2 ô.",
                title=u"Layout",
            )
            return

        if val_left < 0.0:
            forms.alert(
                u"Khoảng cách mép trái Crop View đến khung trong phải lớn hơn hoặc bằng 0.",
                title=u"Layout",
            )
            return

        self.offset_mm = val_left
        self.label_below_level_mm = val_lbl
        self.confirmed = True
        self.Close()

    def on_cancel(self, sender, args):
        self.confirmed = False
        self.Close()


def parse_config_float(val, default_val):
    if val is None:
        return float(default_val)
    try:
        return float(str(val).strip().replace(",", "."))
    except Exception:
        return float(default_val)


def eid_int(eid):
    if eid is None:
        return -1
    try:
        return int(eid.Value)
    except Exception:
        return -1


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)


def ft_to_mm(ft):
    return UnitUtils.ConvertFromInternalUnits(float(ft), UnitTypeId.Millimeters)


class SheetViewportSelectionFilter(ISelectionFilter):
    def __init__(self, sheet_id):
        self.sheet_id_int = eid_int(sheet_id)

    def AllowElement(self, elem):
        return (
            isinstance(elem, Viewport)
            and eid_int(elem.SheetId) == self.sheet_id_int
        )

    def AllowReference(self, reference, position):
        return False


def get_selected_viewports_on_sheet(sheet):
    """Lấy danh sách Viewport được chọn (hỗ trợ chọn sẵn Viewport/View hoặc quét chọn trên Sheet)."""
    sheet_id_int = eid_int(sheet.Id)

    view_to_vp = {}
    for vp_id in sheet.GetAllViewports():
        vp = doc.GetElement(vp_id)
        if isinstance(vp, Viewport):
            view_to_vp[eid_int(vp.ViewId)] = vp

    picked_vps = []
    seen_vp_ids = set()

    for sel_id in list(uidoc.Selection.GetElementIds()):
        el = doc.GetElement(sel_id)
        if el is None:
            continue

        target_vp = None
        if isinstance(el, Viewport) and eid_int(el.SheetId) == sheet_id_int:
            target_vp = el
        elif isinstance(el, View) and eid_int(el.Id) in view_to_vp:
            target_vp = view_to_vp[eid_int(el.Id)]

        if target_vp is not None:
            vpid = eid_int(target_vp.Id)
            if vpid not in seen_vp_ids:
                seen_vp_ids.add(vpid)
                picked_vps.append(target_vp)

    if len(picked_vps) >= 2:
        return picked_vps

    try:
        refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            SheetViewportSelectionFilter(sheet.Id),
            u"Quét chọn các Viewport cần sắp xếp Layout rồi nhấn Finish",
        )
    except OperationCanceledException:
        return []

    picked_vps = []
    seen_vp_ids = set()
    for ref in refs:
        el = doc.GetElement(ref.ElementId)
        if isinstance(el, Viewport) and eid_int(el.SheetId) == sheet_id_int:
            vpid = eid_int(el.Id)
            if vpid not in seen_vp_ids:
                seen_vp_ids.add(vpid)
                picked_vps.append(el)

    return picked_vps


def is_valid_outline(ol):
    if ol is None:
        return False
    try:
        if ol.IsEmpty:
            return False
        pmin = ol.MinimumPoint
        pmax = ol.MaximumPoint
        if (pmax.X - pmin.X) < 1e-5 and (pmax.Y - pmin.Y) < 1e-5:
            return False
        return True
    except Exception:
        return False


def viewport_shows_label(vp):
    try:
        vp_type = doc.GetElement(vp.GetTypeId())
        if vp_type is None:
            return True
        p = vp_type.get_Parameter(BuiltInParameter.VIEWPORT_ATTR_SHOW_LABEL)
        if p is not None and p.AsInteger() == 0:
            return False
    except Exception:
        pass
    return True


def get_viewport_label_size(vp):
    """Đo (label_width, label_height) của tên Viewport trên Sheet (nếu có hiển thị)."""
    if not viewport_shows_label(vp):
        return 0.0, 0.0
    try:
        lbl_ol = vp.GetLabelOutline()
        if is_valid_outline(lbl_ol):
            w = max(lbl_ol.MaximumPoint.X - lbl_ol.MinimumPoint.X, 0.0)
            h = max(lbl_ol.MaximumPoint.Y - lbl_ol.MinimumPoint.Y, 0.0)
            if h > 1e-4:
                return w, h
    except Exception:
        pass
    return 0.0, mm_to_ft(DEFAULT_LABEL_HEIGHT_MM)


# ==============================================================================
# XÁC ĐỊNH KHUNG VIỀN TRONG CỦA SHEET TỪ TITLEBLOCK
# ==============================================================================
def _transform_pt(pt, tf):
    return tf.OfPoint(pt) if tf is not None else pt


def _collect_segments_from_geom(geom, tf, out_segs, clip_bb=None):
    if geom is None:
        return
    for obj in geom:
        if isinstance(obj, Line):
            try:
                p0 = _transform_pt(obj.GetEndPoint(0), tf)
                p1 = _transform_pt(obj.GetEndPoint(1), tf)
                out_segs.append((p0, p1))
            except Exception:
                pass
        elif isinstance(obj, Curve):
            try:
                if obj.IsBound:
                    p0 = _transform_pt(obj.GetEndPoint(0), tf)
                    p1 = _transform_pt(obj.GetEndPoint(1), tf)
                    out_segs.append((p0, p1))
            except Exception:
                pass
        elif isinstance(obj, PolyLine):
            try:
                coords = [_transform_pt(pt, tf) for pt in list(obj.GetCoordinates())]
                for idx in range(len(coords) - 1):
                    out_segs.append((coords[idx], coords[idx + 1]))
            except Exception:
                pass
        elif isinstance(obj, Solid):
            try:
                for edge in obj.Edges:
                    c = edge.AsCurve()
                    if isinstance(c, Line):
                        p0 = _transform_pt(c.GetEndPoint(0), tf)
                        p1 = _transform_pt(c.GetEndPoint(1), tf)
                        out_segs.append((p0, p1))
            except Exception:
                pass
        elif isinstance(obj, GeometryInstance):
            # Ưu tiên GetInstanceGeometry() để chỉ lấy đường đang hiển thị (tôn trọng Visibility parameter)
            inst_ok = False
            try:
                before = len(out_segs)
                if tf is not None:
                    inst_geom = obj.GetInstanceGeometry(tf)
                else:
                    inst_geom = obj.GetInstanceGeometry()
                _collect_segments_from_geom(inst_geom, None, out_segs, clip_bb)
                if len(out_segs) > before:
                    inst_ok = True
            except Exception:
                pass

            # Fallback sang GetSymbolGeometry() + nhân tích lũy Transform nếu cần
            if not inst_ok:
                try:
                    inst_tf = obj.Transform
                    if tf is not None and inst_tf is not None:
                        next_tf = tf.Multiply(inst_tf)
                    elif inst_tf is not None:
                        next_tf = inst_tf
                    else:
                        next_tf = tf
                    _collect_segments_from_geom(obj.GetSymbolGeometry(), next_tf, out_segs, clip_bb)
                except Exception:
                    pass


def _merge_span_length(intervals):
    """Hợp nhất các khoảng [a, b] giao hoặc liền kề nhau và trả về tổng độ dài phủ."""
    if not intervals:
        return 0.0
    sorted_iv = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    cur_a, cur_b = sorted_iv[0]
    total = 0.0
    for a, b in sorted_iv[1:]:
        if a <= cur_b + mm_to_ft(2.0):
            if b > cur_b:
                cur_b = b
        else:
            total += max(cur_b - cur_a, 0.0)
            cur_a, cur_b = a, b
    total += max(cur_b - cur_a, 0.0)
    return total


def _cluster_axis_segments(axis_intervals, coord_tol_ft):
    """Gom các đoạn có cùng tọa độ (X hoặc Y) trong dung sai và tính tổng chiều dài phủ."""
    if not axis_intervals:
        return []
    sorted_items = sorted(axis_intervals, key=lambda x: x[0])
    clusters = []
    for coord, a, b in sorted_items:
        if clusters and abs(coord - clusters[-1]["ref"]) <= coord_tol_ft:
            clusters[-1]["coords"].append(coord)
            clusters[-1]["ivs"].append((a, b))
        else:
            clusters.append({"ref": coord, "coords": [coord], "ivs": [(a, b)]})

    result = []
    for cl in clusters:
        avg_coord = sum(cl["coords"]) / float(len(cl["coords"]))
        span = _merge_span_length(cl["ivs"])
        result.append((avg_coord, span))
    return result


def _is_family_elem_visible_for_instance(fam_doc, el, inst):
    """Kiểm tra một phần tử trong Family Document có đang hiển thị với Instance/Type hiện tại không."""
    try:
        p_vis = el.get_Parameter(BuiltInParameter.IS_VISIBLE_PARAM)
        if p_vis is None:
            return True
        fam_param = fam_doc.FamilyManager.GetAssociatedFamilyParameter(p_vis)
        if fam_param is not None:
            pname = fam_param.Definition.Name
            p_val = inst.LookupParameter(pname)
            if p_val is None and hasattr(inst, "Symbol") and inst.Symbol is not None:
                p_val = inst.Symbol.LookupParameter(pname)
            if p_val is not None:
                return p_val.AsInteger() != 0
            return True
        return p_vis.AsInteger() != 0
    except Exception:
        return True


def _collect_segments_from_titleblock_family(tb, out_segs):
    """
    Mở Family TitleBlock ở chế độ chỉ đọc (doc.EditFamily -> đọc DetailCurve -> Close(False))
    vì trong Revit API, TitleBlock.get_Geometry() thường không trả về các đường DetailLine 2D.
    """
    if tb is None or not hasattr(tb, "Symbol") or tb.Symbol is None:
        return
    fam = tb.Symbol.Family
    if fam is None or not fam.IsEditable:
        return

    tf = None
    try:
        tf = tb.GetTotalTransform()
    except Exception:
        tf = None

    fam_doc = None
    try:
        fam_doc = doc.EditFamily(fam)
        if fam_doc is None:
            return

        # 1. Đọc toàn bộ DetailCurve / SymbolicCurve (khung ngoài, khung trong, vạch chia cột khung tên...)
        for ce in (
            FilteredElementCollector(fam_doc)
            .OfClass(CurveElement)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            try:
                cls_name = type(ce).__name__
                if not (isinstance(ce, DetailCurve) or cls_name in ("DetailLine", "DetailCurve", "SymbolicCurve", "ModelLine")):
                    continue
                if not _is_family_elem_visible_for_instance(fam_doc, ce, tb):
                    continue
                c = ce.GeometryCurve
                if c is None or not c.IsBound:
                    continue
                p0 = _transform_pt(c.GetEndPoint(0), tf)
                p1 = _transform_pt(c.GetEndPoint(1), tf)
                out_segs.append((p0, p1))
            except Exception:
                pass

        # 2. Đọc thêm hình học của Nested FamilyInstance (nếu khung tên có lồng symbol con)
        for sub_inst in (
            FilteredElementCollector(fam_doc)
            .OfClass(FamilyInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            try:
                if not _is_family_elem_visible_for_instance(fam_doc, sub_inst, tb):
                    continue
                opt = Options()
                opt.IncludeNonVisibleObjects = False
                opt.DetailLevel = ViewDetailLevel.Fine
                _collect_segments_from_geom(sub_inst.get_Geometry(opt), tf, out_segs)
            except Exception:
                pass
    except Exception:
        pass
    finally:
        if fam_doc is not None:
            try:
                fam_doc.Close(False)
            except Exception:
                pass


def get_sheet_inner_frame(sheet):
    """
    Đọc hình học TitleBlock (kể cả sub-components & các đường kẻ nối đoạn trên Sheet)
    để tìm chính xác khung viền trong và vạch chia cột khung tên dọc bên phải (nếu có):
    Trả về dict:
      {
        "inner_left": float,
        "inner_right": float,
        "draw_right": float,   # Mép phải vùng vẽ (trước cột khung tên dọc bên phải nếu có)
        "inner_bottom": float,
        "inner_top": float,
      }
    hoặc None nếu Sheet không có TitleBlock.
    """
    tbs = list(
        FilteredElementCollector(doc, sheet.Id)
        .OfCategory(BuiltInCategory.OST_TitleBlocks)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    if not tbs:
        return None

    best_tb = None
    best_bb = None
    best_area = -1.0
    for tb in tbs:
        try:
            bb = tb.get_BoundingBox(sheet)
            if bb is None:
                continue
            area = (bb.Max.X - bb.Min.X) * (bb.Max.Y - bb.Min.Y)
            if area > best_area:
                best_area = area
                best_tb = tb
                best_bb = bb
        except Exception:
            pass

    if best_tb is None or best_bb is None:
        return None

    outer_min_x = best_bb.Min.X
    outer_max_x = best_bb.Max.X
    outer_min_y = best_bb.Min.Y
    outer_max_y = best_bb.Max.Y
    sheet_w = outer_max_x - outer_min_x
    sheet_h = outer_max_y - outer_min_y

    fb_m = mm_to_ft(FALLBACK_FRAME_MARGIN_MM)
    inner_left = outer_min_x + fb_m
    inner_right = outer_max_x - fb_m
    inner_bottom = outer_min_y + fb_m
    inner_top = outer_max_y - fb_m
    draw_right = inner_right

    # Đọc toàn bộ đoạn thẳng từ TitleBlock, sub-components, GenericAnnotation và DetailLine trên Sheet
    segs = []
    tb_elems = list(tbs)
    for tb in tbs:
        try:
            for sub_id in tb.GetSubComponentIds():
                sub_el = doc.GetElement(sub_id)
                if sub_el is not None:
                    tb_elems.append(sub_el)
        except Exception:
            pass

    try:
        for ga in (
            FilteredElementCollector(doc, sheet.Id)
            .OfCategory(BuiltInCategory.OST_GenericAnnotation)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            tb_elems.append(ga)
    except Exception:
        pass

    # Không dừng sớm ở pass 1: quét cả opt.View = sheet lẫn DetailLevel = Fine để không sót đường kẻ
    for el in tb_elems:
        for use_view in (True, False):
            try:
                opt = Options()
                opt.IncludeNonVisibleObjects = False
                if use_view:
                    opt.View = sheet
                else:
                    opt.DetailLevel = ViewDetailLevel.Fine
                _collect_segments_from_geom(el.get_Geometry(opt), None, segs, best_bb)
            except Exception:
                pass

    # Revit API thường không trả về DetailLine 2D qua TitleBlock.get_Geometry() -> đọc trực tiếp từ Family TitleBlock
    if not segs:
        for tb in tbs:
            _collect_segments_from_titleblock_family(tb, segs)

    # Quét thêm các DetailCurve vẽ trực tiếp trên Sheet (nằm trong khung TitleBlock)
    try:
        for ce in FilteredElementCollector(doc, sheet.Id).OfClass(CurveElement).ToElements():
            c = ce.GeometryCurve
            if isinstance(c, Line):
                p0 = c.GetEndPoint(0)
                p1 = c.GetEndPoint(1)
                segs.append((p0, p1))
    except Exception:
        pass

    # Lọc các đoạn nằm trong phạm vi tờ giấy TitleBlock
    pad_bb = mm_to_ft(5.0)
    filtered_segs = []
    for p0, p1 in segs:
        if (
            outer_min_x - pad_bb <= min(p0.X, p1.X)
            and max(p0.X, p1.X) <= outer_max_x + pad_bb
            and outer_min_y - pad_bb <= min(p0.Y, p1.Y)
            and max(p0.Y, p1.Y) <= outer_max_y + pad_bb
        ):
            filtered_segs.append((p0, p1))
    segs = filtered_segs

    if not segs:
        return {
            "inner_left": inner_left,
            "inner_right": inner_right,
            "draw_right": draw_right,
            "inner_bottom": inner_bottom,
            "inner_top": inner_top,
        }

    axis_tol = mm_to_ft(1.0)
    min_seg_len = mm_to_ft(4.0)
    vert_raw = []
    horiz_raw = []

    for p0, p1 in segs:
        dx = abs(p1.X - p0.X)
        dy = abs(p1.Y - p0.Y)
        if dx <= axis_tol and dy >= min_seg_len:
            vert_raw.append((0.5 * (p0.X + p1.X), min(p0.Y, p1.Y), max(p0.Y, p1.Y)))
        elif dy <= axis_tol and dx >= min_seg_len:
            horiz_raw.append((0.5 * (p0.Y + p1.Y), min(p0.X, p1.X), max(p0.X, p1.X)))

    coord_tol = mm_to_ft(0.8)
    vert_clusters = _cluster_axis_segments(vert_raw, coord_tol)
    horiz_clusters = _cluster_axis_segments(horiz_raw, coord_tol)

    min_vert_span = sheet_h * 0.45
    min_horiz_span = sheet_w * 0.45
    frame_vert_span = sheet_h * 0.78
    frame_horiz_span = sheet_w * 0.78

    vert_xs = [x for x, span in vert_clusters if span >= min_vert_span]
    frame_vert_xs = [x for x, span in vert_clusters if span >= frame_vert_span] or vert_xs
    frame_horiz_ys = [y for y, span in horiz_clusters if span >= frame_horiz_span] or [
        y for y, span in horiz_clusters if span >= min_horiz_span
    ]

    edge_min = mm_to_ft(2.0)
    edge_max = mm_to_ft(25.0)
    divider_max = max(mm_to_ft(85.0), sheet_w * 0.25)

    # Mép trái khung trong: đường dọc dài gần mép giấy trái nhất (VD X = 10mm)
    left_cands = [x for x in frame_vert_xs if outer_min_x + edge_min <= x <= outer_min_x + edge_max]
    if left_cands:
        inner_left = min(left_cands)

    # Mép phải khung trong: đường dọc dài gần mép giấy phải nhất (VD X = 410mm)
    right_cands = [x for x in frame_vert_xs if outer_max_x - edge_max <= x <= outer_max_x - edge_min]
    if right_cands:
        inner_right = max(right_cands)

    # Vạch chia cột khung tên dọc bên phải (Line đỏ)
    divider_cands = [
        x for x in vert_xs
        if outer_max_x - divider_max <= x <= inner_right - mm_to_ft(12.0)
    ]
    if divider_cands:
        cand_div = min(divider_cands)
        if (cand_div - inner_left) >= sheet_w * 0.55:
            draw_right = cand_div
        else:
            draw_right = inner_right
    else:
        draw_right = inner_right

    # Mép dưới khung trong: đường ngang dài gần mép giấy dưới nhất (VD Y = 10mm, tránh bắt nhầm đường phụ phía trên)
    bot_cands = [y for y in frame_horiz_ys if outer_min_y + edge_min <= y <= outer_min_y + edge_max]
    if bot_cands:
        inner_bottom = min(bot_cands)

    # Mép trên khung trong: đường ngang dài gần mép giấy trên nhất (VD Y = 287mm)
    top_cands = [y for y in frame_horiz_ys if outer_max_y - edge_max <= y <= outer_max_y - edge_min]
    if top_cands:
        inner_top = max(top_cands)

    return {
        "inner_left": inner_left,
        "inner_right": inner_right,
        "draw_right": draw_right,
        "inner_bottom": inner_bottom,
        "inner_top": inner_top,
    }


# ==============================================================================
# TÍNH BIÊN CROP VIEW TRÊN SHEET
# ==============================================================================
def sample_curve_loop_points(curve_loop):
    pts = []
    if curve_loop is None:
        return pts
    for c in curve_loop:
        try:
            if isinstance(c, Line):
                pts.append(c.GetEndPoint(0))
                pts.append(c.GetEndPoint(1))
            else:
                pts.extend(list(c.Tessellate()))
        except Exception:
            try:
                pts.append(c.GetEndPoint(0))
                pts.append(c.GetEndPoint(1))
            except Exception:
                pass
    return pts


def sample_crop_box_corners(cb):
    pts = []
    if cb is None:
        return pts
    tf = cb.Transform
    xs = (cb.Min.X, cb.Max.X)
    ys = (cb.Min.Y, cb.Max.Y)
    zs = (cb.Min.Z, cb.Max.Z)
    for x in xs:
        for y in ys:
            for z in zs:
                p = XYZ(x, y, z)
                pts.append(tf.OfPoint(p) if tf is not None else p)
    return pts


def is_category_hidden_in_view(target_doc, target_view, bic):
    if target_doc is None or target_view is None:
        return False
    try:
        cat = target_doc.Settings.Categories.get_Item(bic)
        if cat is not None:
            return bool(target_view.GetCategoryHidden(cat.Id))
    except Exception:
        pass
    return False


def get_link_doc_key(link_doc):
    if link_doc is None:
        return u""
    try:
        if link_doc.PathName:
            return link_doc.PathName
    except Exception:
        pass
    try:
        if link_doc.Title:
            return link_doc.Title
    except Exception:
        pass
    return u"link_{}".format(id(link_doc))


def _get_effective_link_overrides(host_view, cid):
    """Đọc RevitLinkGraphicsSettings trên host_view và cả ViewTemplate nếu host_view đang gắn template."""
    views_to_check = [host_view]
    try:
        vt_id = host_view.ViewTemplateId
        if vt_id is not None and vt_id != ElementId.InvalidElementId:
            vt = doc.GetElement(vt_id)
            if isinstance(vt, View):
                views_to_check.append(vt)
    except Exception:
        pass

    for v in views_to_check:
        if not hasattr(v, "GetLinkOverrides"):
            continue
        try:
            lgs = v.GetLinkOverrides(cid)
            if lgs is not None:
                return lgs
        except Exception:
            pass
    return None


def _resolve_link_graphics_info(host_view, link_inst, link_doc):
    """
    Revit 2024+: trả về (vis_mode, linked_view) của link trong host_view:
      - vis_mode: 'ByLinkedView' | 'Custom' | 'ByHostView' | 'Unknown'
      - linked_view: View trong link_doc nếu chế độ là ByLinkedView, ngược lại None.
    """
    if host_view is None or link_inst is None or link_doc is None:
        return "Unknown", None

    cand_ids = [link_inst.Id]
    try:
        tid = link_inst.GetTypeId()
        if tid is not None and tid != ElementId.InvalidElementId:
            cand_ids.append(tid)
    except Exception:
        pass

    detected_mode = "Unknown"
    for cid in cand_ids:
        lgs = _get_effective_link_overrides(host_view, cid)
        if lgs is None:
            continue
        try:
            lvis = getattr(lgs, "LinkVisibility", None)
            lvis_str = str(lvis) if lvis is not None else ""
        except Exception:
            lvis_str = ""

        if "ByLinkView" in lvis_str:
            detected_mode = "ByLinkedView"
            try:
                lvid = getattr(lgs, "LinkedViewId", None)
                if lvid is not None and lvid != ElementId.InvalidElementId:
                    lv = link_doc.GetElement(lvid)
                    if isinstance(lv, View):
                        return "ByLinkedView", lv
            except Exception:
                pass
        elif "Custom" in lvis_str:
            if detected_mode == "Unknown":
                detected_mode = "Custom"
        elif "ByHostView" in lvis_str:
            if detected_mode == "Unknown":
                detected_mode = "ByHostView"

    return detected_mode, None


def get_visible_links_in_view(view):
    """
    Trả về danh sách các RevitLinkInstance đang load và hiển thị trong view:
      [{"inst": link_inst, "doc": link_doc, "key": doc_key, "tf": link_tf,
        "linked_view": lv_or_None, "vis_mode": str}, ...]
    Hợp nhất cả collector theo view lẫn toàn bộ document để không bỏ sót Link khi có nhiều file Link.
    """
    if view is None:
        return []

    links = []
    seen_ids = set()

    collectors = []
    try:
        collectors.append(
            list(
                FilteredElementCollector(doc, view.Id)
                .OfClass(RevitLinkInstance)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        )
    except Exception:
        pass

    try:
        collectors.append(
            list(
                FilteredElementCollector(doc)
                .OfClass(RevitLinkInstance)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        )
    except Exception:
        pass

    for raw_list in collectors:
        for li in raw_list:
            lid = eid_int(li.Id)
            if lid in seen_ids:
                continue
            seen_ids.add(lid)
            try:
                if li.IsHidden(view):
                    continue
            except Exception:
                pass
            try:
                ltype = doc.GetElement(li.GetTypeId())
                if ltype is not None and ltype.IsHidden(view):
                    continue
            except Exception:
                pass
            try:
                ldoc = li.GetLinkDocument()
            except Exception:
                ldoc = None
            if ldoc is None:
                continue
            try:
                ltf = li.GetTotalTransform()
            except Exception:
                ltf = None
            vis_mode, lview = _resolve_link_graphics_info(view, li, ldoc)
            links.append({
                "inst": li,
                "doc": ldoc,
                "key": get_link_doc_key(ldoc),
                "tf": ltf,
                "linked_view": lview,
                "vis_mode": vis_mode,
            })

    return links


def _make_outline_projector(vp, view, box_bounds=None):
    """
    Phép chiếu Model (Host XYZ) -> Sheet (XYZ) hoàn toàn độc lập với GetProjectionToSheetTransform()
    và GetModelToProjectionTransforms():
    - Dựa trên view.Outline (View Paper Space) + tâm Viewport BoxOutline trên Sheet + CropBox/ViewDirection.
    - Tự động hiệu chuẩn gốc tọa độ (CropBox.Transform.Origin / view.Origin / XYZ.Zero) dựa trên view.Outline,
      đảm bảo chính xác 0.000 mm ngay cả khi view có Crop đa giác, Split, Callout hoặc API p2s/m2p bị lỗi.
    """
    try:
        ol = view.Outline
        if ol is None:
            return None, "no_outline"
        ol_min_u = float(ol.Min.U)
        ol_max_u = float(ol.Max.U)
        ol_min_v = float(ol.Min.V)
        ol_max_v = float(ol.Max.V)
        ol_cu = 0.5 * (ol_min_u + ol_max_u)
        ol_cv = 0.5 * (ol_min_v + ol_max_v)
        scale = float(view.Scale)
        if scale <= 0.0:
            return None, "invalid_scale"
    except Exception as ex:
        return None, "outline_err:" + str(ex)

    cx = None
    cy = None
    if box_bounds is not None:
        cx = 0.5 * (box_bounds[0] + box_bounds[1])
        cy = 0.5 * (box_bounds[2] + box_bounds[3])
    else:
        try:
            bc = vp.GetBoxCenter()
            if bc is not None:
                cx = float(bc.X)
                cy = float(bc.Y)
        except Exception:
            pass
    if cx is None or cy is None:
        return None, "no_box_center"

    modes = []
    cb = None
    try:
        cb = view.CropBox
    except Exception:
        cb = None

    if cb is not None and cb.Transform is not None:
        try:
            cb_inv = cb.Transform.Inverse
            def _uv_cb(pt, _inv=cb_inv, _sc=scale):
                pl = _inv.OfPoint(pt)
                return pl.X / _sc, pl.Y / _sc
            modes.append(("cb_local", _uv_cb))
        except Exception:
            pass

    try:
        v_right = view.RightDirection.Normalize()
        v_up = view.UpDirection.Normalize()
        v_orig = view.Origin

        def _uv_orig(pt, _r=v_right, _u=v_up, _o=v_orig, _sc=scale):
            d = pt - _o
            return d.DotProduct(_r) / _sc, d.DotProduct(_u) / _sc
        modes.append(("view_origin", _uv_orig))

        def _uv_zero(pt, _r=v_right, _u=v_up, _sc=scale):
            return pt.DotProduct(_r) / _sc, pt.DotProduct(_u) / _sc
        modes.append(("world_zero", _uv_zero))
    except Exception:
        pass

    if not modes:
        return None, "no_uv_modes"

    # Chọn mode khớp chính xác nhất với view.Outline bằng cách chiếu thử các điểm Crop Region / CropBox
    chosen_mode_name, chosen_uv = modes[0]
    probe_pts = []
    try:
        sm = view.GetCropRegionShapeManager()
        if sm is not None and sm.Valid:
            for loop in sm.GetCropShape():
                probe_pts.extend(sample_curve_loop_points(loop))
    except Exception:
        pass
    if not probe_pts and cb is not None:
        probe_pts = sample_crop_box_corners(cb)

    if probe_pts:
        best_score = None
        for mname, uv_fn in modes:
            try:
                uvs = [uv_fn(p) for p in probe_pts]
                min_u = min(t[0] for t in uvs)
                max_u = max(t[0] for t in uvs)
                min_v = min(t[1] for t in uvs)
                max_v = max(t[1] for t in uvs)
                over = (
                    max(0.0, ol_min_u - min_u)
                    + max(0.0, max_u - ol_max_u)
                    + max(0.0, ol_min_v - min_v)
                    + max(0.0, max_v - ol_max_v)
                )
                center_err = abs(0.5 * (min_u + max_u) - ol_cu) + abs(0.5 * (min_v + max_v) - ol_cv)
                score = over * 100.0 + center_err
                if best_score is None or score < best_score:
                    best_score = score
                    chosen_mode_name = mname
                    chosen_uv = uv_fn
            except Exception:
                pass

    def _project(pt, _uv=chosen_uv, _cx=cx, _cy=cy, _cu=ol_cu, _cv=ol_cv):
        u, v = _uv(pt)
        return XYZ(_cx + (u - _cu), _cy + (v - _cv), 0.0)

    return _project, "outline_" + chosen_mode_name


def get_model_to_sheet_projector(vp, view, box_bounds=None):
    """
    Trả về (proj_fn, proj_mode, api_err) biến đổi tọa độ Model (Host XYZ) -> Sheet (XYZ):
      - Tầng 1: Revit API GetProjectionToSheetTransform() + GetModelToProjectionTransforms()
        (có kiểm chứng kết quả chiếu CropBox không văng ra ngoài box_bounds).
      - Tầng 2 (Fallback toán học chuẩn 100%): view.Outline + Viewport BoxCenter + CropBox/ViewDirection,
        đảm bảo hoạt động ổn định trên MỌI Viewport kể cả khi Tầng 1 trả về rỗng hoặc ném lỗi.
    """
    if view is None or vp is None:
        return None, "none", "null_view_or_vp"

    api_err = ""
    if hasattr(vp, "GetProjectionToSheetTransform") and hasattr(view, "GetModelToProjectionTransforms"):
        try:
            p2s = vp.GetProjectionToSheetTransform()
            m2p_list = list(view.GetModelToProjectionTransforms())
            if p2s is not None and m2p_list:
                valid_m2p = None
                for twb in m2p_list:
                    try:
                        cand_m2p = twb.GetModelToProjectionTransform()
                        if cand_m2p is not None:
                            valid_m2p = cand_m2p
                            break
                    except Exception:
                        pass

                if valid_m2p is not None:
                    def _proj_api(pt, _p2s=p2s, _m2p=valid_m2p):
                        return _p2s.OfPoint(_m2p.OfPoint(pt))

                    # Kiểm chứng nhanh Tầng 1 bằng CropBox (nếu có) xem có nằm trong phạm vi box_bounds không
                    api_ok = True
                    if box_bounds is not None:
                        try:
                            cb = view.CropBox
                            if cb is not None:
                                cb_pts = sample_crop_box_corners(cb)
                                if cb_pts:
                                    sps = [_proj_api(p) for p in cb_pts]
                                    b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
                                    pad = mm_to_ft(25.0)
                                    if (
                                        max(p.X for p in sps) < b_min_x - pad
                                        or min(p.X for p in sps) > b_max_x + pad
                                        or max(p.Y for p in sps) < b_min_y - pad
                                        or min(p.Y for p in sps) > b_max_y + pad
                                    ):
                                        api_ok = False
                                        api_err = "api_out_of_box"
                        except Exception:
                            pass

                    if api_ok:
                        return _proj_api, "api_p2s_m2p", ""
                else:
                    api_err = "empty_valid_m2p"
            else:
                api_err = "null_p2s_or_empty_m2p_list"
        except Exception as ex:
            api_err = str(ex)
    else:
        api_err = "no_api_methods"

    proj_ol, mode_ol = _make_outline_projector(vp, view, box_bounds)
    if proj_ol is not None:
        return proj_ol, mode_ol, api_err
    return None, "failed", api_err + "|" + str(mode_ol)


def get_crop_bounds_via_transforms(vp, view, box_bounds, visible_links=None):
    """
    Chiếu chính xác biên Crop Region từ Model space -> Sheet space (hỗ trợ cả Tầng 1 API p2s/m2p
    lẫn Tầng 2 toán học view.Outline + BoxCenter khi API p2s/m2p lỗi trên một số Viewport).
    Hỗ trợ cả Crop View của file Host lẫn trường hợp Host tắt Crop và ăn theo Linked View (By Linked View).
    """
    if view is None or vp is None:
        return None

    host_crop_active = False
    try:
        host_crop_active = bool(view.CropBoxActive)
    except Exception:
        host_crop_active = False

    sheet_pts = []

    # Ưu tiên Tầng 1 (hỗ trợ đầy đủ Split Crop Region nhiều TransformWithBoundary)
    if host_crop_active and hasattr(vp, "GetProjectionToSheetTransform") and hasattr(view, "GetModelToProjectionTransforms"):
        try:
            p2s = vp.GetProjectionToSheetTransform()
            m2p_list = list(view.GetModelToProjectionTransforms())
        except Exception:
            p2s = None
            m2p_list = []

        if p2s is not None and m2p_list:
            for twb in m2p_list:
                try:
                    m2p = twb.GetModelToProjectionTransform()
                    if m2p is None:
                        continue
                except Exception:
                    continue

                model_pts = []
                try:
                    boundary = twb.GetBoundary()
                    if boundary is not None:
                        model_pts.extend(sample_curve_loop_points(boundary))
                except Exception:
                    pass

                if not model_pts:
                    try:
                        shape_mgr = view.GetCropRegionShapeManager()
                        if shape_mgr is not None and shape_mgr.Valid:
                            for loop in shape_mgr.GetCropShape():
                                model_pts.extend(sample_curve_loop_points(loop))
                    except Exception:
                        pass

                if not model_pts:
                    try:
                        model_pts.extend(sample_crop_box_corners(view.CropBox))
                    except Exception:
                        pass

                for mp in model_pts:
                    try:
                        sheet_pts.append(p2s.OfPoint(m2p.OfPoint(mp)))
                    except Exception:
                        pass

    # Fallback Tầng 2 (hoặc Linked View): dùng bộ chiếu thống nhất get_model_to_sheet_projector
    if not sheet_pts:
        proj_fn, _, _ = get_model_to_sheet_projector(vp, view, box_bounds)
        if proj_fn is None:
            return None

        if host_crop_active:
            model_pts = []
            try:
                shape_mgr = view.GetCropRegionShapeManager()
                if shape_mgr is not None and shape_mgr.Valid:
                    for loop in shape_mgr.GetCropShape():
                        model_pts.extend(sample_curve_loop_points(loop))
            except Exception:
                pass
            if not model_pts:
                try:
                    model_pts.extend(sample_crop_box_corners(view.CropBox))
                except Exception:
                    pass
            for mp in model_pts:
                try:
                    sheet_pts.append(proj_fn(mp))
                except Exception:
                    pass
        elif visible_links:
            for lk in visible_links:
                lv = lk.get("linked_view")
                ltf = lk.get("tf")
                if lv is None:
                    continue
                try:
                    if not lv.CropBoxActive:
                        continue
                except Exception:
                    continue

                link_pts = []
                try:
                    sm = lv.GetCropRegionShapeManager()
                    if sm is not None and sm.Valid:
                        for loop in sm.GetCropShape():
                            link_pts.extend(sample_curve_loop_points(loop))
                except Exception:
                    pass
                if not link_pts:
                    try:
                        link_pts.extend(sample_crop_box_corners(lv.CropBox))
                    except Exception:
                        pass

                for lp in link_pts:
                    try:
                        sheet_pts.append(proj_fn(_transform_pt(lp, ltf)))
                    except Exception:
                        pass

    if not sheet_pts:
        return None

    c_min_x = min(p.X for p in sheet_pts)
    c_max_x = max(p.X for p in sheet_pts)
    c_min_y = min(p.Y for p in sheet_pts)
    c_max_y = max(p.Y for p in sheet_pts)

    if (c_max_x - c_min_x) < 1e-5 or (c_max_y - c_min_y) < 1e-5:
        return None

    b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
    box_w = max(b_max_x - b_min_x, mm_to_ft(10.0))
    box_h = max(b_max_y - b_min_y, mm_to_ft(10.0))
    crop_w = c_max_x - c_min_x
    crop_h = c_max_y - c_min_y
    margin = max(box_w, box_h) * 1.5 + mm_to_ft(50.0)
    if (
        crop_w > box_w * 4.0 + mm_to_ft(100.0)
        or crop_h > box_h * 4.0 + mm_to_ft(100.0)
        or c_min_x < b_min_x - margin
        or c_max_x > b_max_x + margin
        or c_min_y < b_min_y - margin
        or c_max_y > b_max_y + margin
    ):
        return None

    return c_min_x, c_max_x, c_min_y, c_max_y


def get_crop_bounds_via_subtransaction(vp, view):
    """Fallback cho Revit < 2022: tạm ẩn Annotation trong SubTransaction rồi RollBack để đo khung Crop."""
    try:
        if not view.CropBoxActive:
            return None
    except Exception:
        return None

    result = None
    st = SubTransaction(doc)
    try:
        st.Start()
        try:
            if view.ViewTemplateId != ElementId.InvalidElementId:
                view.ViewTemplateId = ElementId.InvalidElementId
        except Exception:
            pass

        try:
            view.AreAnnotationCategoriesHidden = True
        except Exception:
            pass

        try:
            view.CropBoxVisible = True
        except Exception:
            pass

        doc.Regenerate()
        ol = vp.GetBoxOutline()
        if is_valid_outline(ol):
            result = (
                ol.MinimumPoint.X,
                ol.MaximumPoint.X,
                ol.MinimumPoint.Y,
                ol.MaximumPoint.Y,
            )
    except Exception:
        result = None
    finally:
        try:
            st.RollBack()
        except Exception:
            pass

    return result


def _build_excluded_level_cat_ids():
    names = (
        "OST_Levels",
        "OST_LevelHeads",
        "OST_Cameras",
        "OST_Viewers",
        "OST_CLines",
        "OST_SectionBox",
        "OST_VolumeOfInterest",
        "OST_ElevationMarks",
        "OST_Sections",
        "OST_Callouts",
    )
    res = set()
    for name in names:
        try:
            res.add(int(getattr(BuiltInCategory, name)))
        except Exception:
            pass
    return res


EXCLUDED_CONTENT_CAT_IDS = _build_excluded_level_cat_ids()


def _scan_non_level_content_x(target_doc, target_view, tf_to_host, proj_fn, b_min_x, b_max_x, pad_tol, cur_min_x, cur_max_x):
    """Quét toàn bộ phần tử ViewSpecific & Grid (trừ Level) trong target_doc/target_view, chiếu lên Sheet."""
    found_any_annot = False
    try:
        elems = (
            FilteredElementCollector(target_doc, target_view.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return cur_min_x, cur_max_x, False

    for el in elems:
        try:
            if isinstance(el, Level):
                continue
            cat = el.Category
            if cat is not None and eid_int(cat.Id) in EXCLUDED_CONTENT_CAT_IDS:
                continue
            if not (el.ViewSpecific or isinstance(el, Grid)):
                continue

            bb = el.get_BoundingBox(target_view)
            if bb is None:
                continue

            corners = sample_crop_box_corners(bb)
            if not corners:
                continue

            xs = []
            for pt in corners:
                hp = _transform_pt(pt, tf_to_host)
                sp = proj_fn(hp)
                xs.append(sp.X)
            if not xs:
                continue

            ex_min = min(xs)
            ex_max = max(xs)
            if ex_max < b_min_x - pad_tol or ex_min > b_max_x + pad_tol:
                continue

            if el.ViewSpecific:
                found_any_annot = True

            ex_min = max(ex_min, b_min_x)
            ex_max = min(ex_max, b_max_x)
            if ex_min < cur_min_x:
                cur_min_x = ex_min
            if ex_max > cur_max_x:
                cur_max_x = ex_max
        except Exception:
            pass

    return cur_min_x, cur_max_x, found_any_annot


def get_content_x_bounds_without_levels(vp, view, crop_bounds, box_bounds, visible_links=None):
    """
    Đo [content_min_x, content_max_x] trên Sheet của toàn bộ nội dung thực
    (Crop View + Dimension + Tag + Text + Grid + Detail/Annotation...) từ cả Host và Revit Link,
    BỎ QUA phần kéo dài của Level (OST_Levels / OST_LevelHeads).
    """
    proj_fn, _, _ = get_model_to_sheet_projector(vp, view, box_bounds)
    if proj_fn is None:
        return None

    c_min_x = crop_bounds[0]
    c_max_x = crop_bounds[1]
    b_min_x = box_bounds[0]
    b_max_x = box_bounds[1]
    pad_tol = mm_to_ft(3.0)

    # 1. Quét nội dung thuộc file Host
    c_min_x, c_max_x, found_host_annot = _scan_non_level_content_x(
        doc, view, None, proj_fn, b_min_x, b_max_x, pad_tol, c_min_x, c_max_x
    )

    # 2. Quét nội dung thuộc các file Revit Link (khi By Linked View)
    found_link_annot = False
    has_unresolved_link = False
    if visible_links:
        for lk in visible_links:
            ldoc = lk.get("doc")
            ltf = lk.get("tf")
            lview = lk.get("linked_view")
            if ldoc is None:
                continue
            if lview is not None:
                c_min_x, c_max_x, got_la = _scan_non_level_content_x(
                    ldoc, lview, ltf, proj_fn, b_min_x, b_max_x, pad_tol, c_min_x, c_max_x
                )
                if got_la:
                    found_link_annot = True
            else:
                has_unresolved_link = True

    # Phòng ngừa cho Revit < 2024 khi view dùng By Linked View nhưng không có API đọc LinkedViewId:
    # Nếu không tìm thấy Annotation ở Host/Link nhưng BoxOutline rộng hơn Crop nhiều -> không thu hẹp sai về Crop
    if (
        not found_host_annot
        and not found_link_annot
        and has_unresolved_link
        and (
            (crop_bounds[0] - b_min_x) > mm_to_ft(8.0)
            or (b_max_x - crop_bounds[1]) > mm_to_ft(8.0)
        )
    ):
        return None

    # Đệm nhẹ 0.8mm cho nét chữ / ký hiệu ngoài cùng
    text_pad = mm_to_ft(0.8)
    c_min_x = max(c_min_x - text_pad, b_min_x)
    c_max_x = min(c_max_x + text_pad, b_max_x)

    if c_max_x <= c_min_x + 1e-5:
        return None
    return c_min_x, c_max_x


def _scan_level_right_x_in_view(target_doc, target_view, tf_to_host, proj_fn, box_bounds, cur_max_x):
    """Đọc tọa độ X đầu mút bên phải của các đường Level trong target_doc/target_view."""
    b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
    tol = mm_to_ft(2.5)
    try:
        levels = (
            FilteredElementCollector(target_doc, target_view.Id)
            .OfClass(Level)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return cur_max_x

    for lvl in levels:
        try:
            if lvl.IsHidden(target_view):
                continue
        except Exception:
            pass

        has_vs = False
        for end_enum in (DatumEnds.End0, DatumEnds.End1):
            try:
                if lvl.GetDatumExtentTypeInView(end_enum, target_view) == DatumExtentType.ViewSpecific:
                    has_vs = True
            except Exception:
                pass
        ext_types = (
            [DatumExtentType.ViewSpecific, DatumExtentType.Model]
            if has_vs
            else [DatumExtentType.Model, DatumExtentType.ViewSpecific]
        )

        curves = None
        for ext_type in ext_types:
            try:
                curves = lvl.GetCurvesInView(ext_type, target_view)
                if curves and len(curves) > 0:
                    break
            except Exception:
                pass
        if not curves:
            continue

        for c in curves:
            try:
                sp0 = proj_fn(_transform_pt(c.GetEndPoint(0), tf_to_host))
                sp1 = proj_fn(_transform_pt(c.GetEndPoint(1), tf_to_host))
                # Kiểm tra Level nằm trong dải chiều cao của Viewport
                ly = 0.5 * (sp0.Y + sp1.Y)
                if ly < b_min_y - tol or ly > b_max_y + tol:
                    continue
                lx_right = max(sp0.X, sp1.X)
                if lx_right > b_max_x + tol:
                    lx_right = b_max_x - mm_to_ft(BOX_OUTLINE_TRIM_X_MM)
                if lx_right < b_min_x - tol:
                    continue
                if cur_max_x is None or lx_right > cur_max_x:
                    cur_max_x = lx_right
            except Exception:
                pass

    return cur_max_x


def get_level_right_x_on_sheet(vp, view, crop_bounds, box_bounds, visible_links=None):
    """Đo chính xác tọa độ X trên Sheet của điểm đầu mút bên phải đường Level từ cả Host và Revit Link."""
    proj_fn, _, _ = get_model_to_sheet_projector(vp, view, box_bounds)
    if proj_fn is None:
        return None

    max_lvl_x = None

    # 1. Level thuộc file Host
    if not is_category_hidden_in_view(doc, view, BuiltInCategory.OST_Levels):
        max_lvl_x = _scan_level_right_x_in_view(
            doc, view, None, proj_fn, box_bounds, max_lvl_x
        )

    # 2. Level thuộc các file Revit Link
    if visible_links:
        host_lvl_hidden = is_category_hidden_in_view(doc, view, BuiltInCategory.OST_Levels)
        b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
        c_max_x = crop_bounds[1]
        tol = mm_to_ft(2.5)
        trim_x = mm_to_ft(BOX_OUTLINE_TRIM_X_MM)

        for lk in visible_links:
            ldoc = lk.get("doc")
            ltf = lk.get("tf")
            lview = lk.get("linked_view")
            if ldoc is None:
                continue

            if lview is not None:
                if not is_category_hidden_in_view(ldoc, lview, BuiltInCategory.OST_Levels):
                    max_lvl_x = _scan_level_right_x_in_view(
                        ldoc, lview, ltf, proj_fn, box_bounds, max_lvl_x
                    )
            elif (not host_lvl_hidden) or lk.get("vis_mode") in ("Custom", "Unknown"):
                # By Host View hoặc Custom: đo từ 3D BoundingBox của Level trong Link, kẹp trong BoxOutline
                try:
                    link_lvls = (
                        FilteredElementCollector(ldoc)
                        .OfClass(Level)
                        .WhereElementIsNotElementType()
                        .ToElements()
                    )
                except Exception:
                    link_lvls = []

                for lvl in link_lvls:
                    try:
                        bb_l = lvl.get_BoundingBox(None)
                        if bb_l is None:
                            continue
                        pts = sample_crop_box_corners(bb_l)
                        if not pts:
                            continue
                        sps = [proj_fn(_transform_pt(p, ltf)) for p in pts]
                        min_y = min(p.Y for p in sps)
                        max_y = max(p.Y for p in sps)
                        if max_y < b_min_y - tol or min_y > b_max_y + tol:
                            continue
                        lx_right = max(p.X for p in sps)
                        if lx_right < c_max_x - tol:
                            continue
                        if lx_right > b_max_x + tol:
                            lx_right = b_max_x - trim_x
                        if max_lvl_x is None or lx_right > max_lvl_x:
                            max_lvl_x = lx_right
                    except Exception:
                        pass

    return max_lvl_x


def _read_grid_head_diameter_from_family(owner_doc, fam):
    """Mở Family Grid Head ở chế độ chỉ đọc để đo đường kính vòng tròn Bubble (trên khổ giấy)."""
    if owner_doc is None or fam is None or not fam.IsEditable:
        return None
    fam_doc = None
    try:
        fam_doc = owner_doc.EditFamily(fam)
        if fam_doc is None:
            return None
        ys = []
        for ce in (
            FilteredElementCollector(fam_doc)
            .OfClass(CurveElement)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            try:
                cls_name = type(ce).__name__
                if not (
                    isinstance(ce, DetailCurve)
                    or cls_name in ("DetailLine", "DetailCurve", "DetailArc", "SymbolicCurve")
                ):
                    continue
                c = ce.GeometryCurve
                if c is None:
                    continue
                for pt in list(c.Tessellate()):
                    ys.append(pt.Y)
            except Exception:
                pass
        if ys:
            span_y = max(ys) - min(ys)
            if mm_to_ft(1.5) <= span_y <= mm_to_ft(15.0):
                return span_y
    except Exception:
        return None
    finally:
        if fam_doc is not None:
            try:
                fam_doc.Close(False)
            except Exception:
                pass
    return None


def collect_grid_bubble_diameters(vps):
    """
    Đọc chính xác đường kính vòng tròn Bubble Grid (trên khổ giấy, feet) từ Family Grid Head
    cho cả file Host lẫn tất cả các file Revit Link đang hiển thị trong các Viewport.
    PHẢI gọi ngoài Transaction vì sử dụng EditFamily().
    Trả về dict: { (doc_key, grid_type_id_int): diameter_ft }.
    """
    result = {}
    head_fam_cache = {}  # (doc_key, fam_id_int) -> diameter_ft
    host_fam_by_name = {}  # family_name -> Family (trong Host doc, dùng dự phòng cho Link)
    host_diams_found = []

    try:
        for gt in FilteredElementCollector(doc).OfClass(GridType).ToElements():
            p_head = gt.get_Parameter(BuiltInParameter.GRID_HEAD_TAG)
            if p_head is not None and p_head.HasValue:
                hs = doc.GetElement(p_head.AsElementId())
                if hs is not None and hasattr(hs, "Family") and hs.Family is not None:
                    host_fam_by_name[hs.Family.Name] = hs.Family
    except Exception:
        pass

    # 1. Thu thập GridType từ file Host và các file Link đang hiển thị trong vps
    doc_grid_types = {}  # doc_key -> (target_doc, {gtid_int: gt_eid})
    doc_grid_types["host"] = (doc, {})

    for vp in vps:
        try:
            view = doc.GetElement(vp.ViewId)
            if view is None:
                continue
            for grd in (
                FilteredElementCollector(doc, view.Id)
                .OfClass(Grid)
                .WhereElementIsNotElementType()
                .ToElements()
            ):
                gt_eid = grd.GetTypeId()
                gtid = eid_int(gt_eid)
                if gtid > 0:
                    doc_grid_types["host"][1][gtid] = gt_eid

            for lk in get_visible_links_in_view(view):
                ldoc = lk["doc"]
                lkey = lk["key"]
                if lkey not in doc_grid_types:
                    gt_map = {}
                    try:
                        for gt in FilteredElementCollector(ldoc).OfClass(GridType).ToElements():
                            gtid = eid_int(gt.Id)
                            if gtid > 0:
                                gt_map[gtid] = gt.Id
                    except Exception:
                        pass
                    doc_grid_types[lkey] = (ldoc, gt_map)
        except Exception:
            pass

    # 2. Đo đường kính cho Host trước, sau đó cho từng Link
    ordered_keys = ["host"] + [k for k in doc_grid_types.keys() if k != "host"]

    for dkey in ordered_keys:
        target_doc, gt_map = doc_grid_types[dkey]
        for gtid, gt_eid in gt_map.items():
            try:
                gtype = target_doc.GetElement(gt_eid)
            except Exception:
                gtype = None
            if gtype is None:
                continue

            head_sym = None
            try:
                p_head = gtype.get_Parameter(BuiltInParameter.GRID_HEAD_TAG)
                if p_head is not None and p_head.HasValue:
                    head_sym = target_doc.GetElement(p_head.AsElementId())
            except Exception:
                head_sym = None

            if head_sym is None or not hasattr(head_sym, "Family") or head_sym.Family is None:
                continue

            fam = head_sym.Family
            cache_k = (dkey, eid_int(fam.Id))
            if cache_k in head_fam_cache:
                if head_fam_cache[cache_k] is not None:
                    result[(dkey, gtid)] = head_fam_cache[cache_k]
                continue

            diam_ft = None
            if dkey == "host":
                diam_ft = _read_grid_head_diameter_from_family(doc, fam)
                if diam_ft is not None:
                    host_diams_found.append(diam_ft)
            else:
                # Với Link: ưu tiên đọc từ Family cùng tên trong Host (tránh lỗi EditFamily trên linked doc)
                if fam.Name in host_fam_by_name:
                    h_fam = host_fam_by_name[fam.Name]
                    h_cache_k = ("host", eid_int(h_fam.Id))
                    if h_cache_k in head_fam_cache:
                        diam_ft = head_fam_cache[h_cache_k]
                    else:
                        diam_ft = _read_grid_head_diameter_from_family(doc, h_fam)
                        head_fam_cache[h_cache_k] = diam_ft
                        if diam_ft is not None:
                            host_diams_found.append(diam_ft)
                if diam_ft is None:
                    diam_ft = _read_grid_head_diameter_from_family(target_doc, fam)
                if diam_ft is None and host_diams_found:
                    diam_ft = host_diams_found[0]

            head_fam_cache[cache_k] = diam_ft
            if diam_ft is not None:
                result[(dkey, gtid)] = diam_ft

    return result


def _scan_grid_bottom_y_in_view(
    target_doc, doc_key, target_view, tf_to_host, proj_fn, crop_bounds, box_bounds, bubble_diam_map, cur_min_y
):
    """Đo mép dưới Bubble Grid cho các Grid hiển thị trong target_doc/target_view."""
    c_min_x, c_max_x, c_min_y, _ = crop_bounds
    _, _, b_min_y, _ = box_bounds
    x_tol = mm_to_ft(2.5)
    y_tol = mm_to_ft(1.0)
    vert_tol = mm_to_ft(1.0)
    default_diam_ft = mm_to_ft(DEFAULT_GRID_BUBBLE_DIAMETER_MM)

    try:
        grids = (
            FilteredElementCollector(target_doc, target_view.Id)
            .OfClass(Grid)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return cur_min_y

    for grd in grids:
        try:
            if grd.IsHidden(target_view):
                continue
        except Exception:
            pass

        has_vs = False
        for end_enum in (DatumEnds.End0, DatumEnds.End1):
            try:
                if grd.GetDatumExtentTypeInView(end_enum, target_view) == DatumExtentType.ViewSpecific:
                    has_vs = True
            except Exception:
                pass
        ext_types = (
            [DatumExtentType.ViewSpecific, DatumExtentType.Model]
            if has_vs
            else [DatumExtentType.Model, DatumExtentType.ViewSpecific]
        )

        curves = None
        for ext_type in ext_types:
            try:
                curves = grd.GetCurvesInView(ext_type, target_view)
                if curves and len(curves) > 0:
                    break
            except Exception:
                pass
        if not curves:
            continue

        gtid = eid_int(grd.GetTypeId())
        diam_ft = (
            bubble_diam_map.get((doc_key, gtid), default_diam_ft)
            if bubble_diam_map is not None
            else default_diam_ft
        )

        for c in curves:
            try:
                sp0 = proj_fn(_transform_pt(c.GetEndPoint(0), tf_to_host))
                sp1 = proj_fn(_transform_pt(c.GetEndPoint(1), tf_to_host))

                if abs(sp0.X - sp1.X) > vert_tol:
                    continue
                gx = 0.5 * (sp0.X + sp1.X)
                if gx < c_min_x - x_tol or gx > c_max_x + x_tol:
                    continue

                if sp0.Y <= sp1.Y:
                    gy_low = sp0.Y
                    bot_end = DatumEnds.End0
                else:
                    gy_low = sp1.Y
                    bot_end = DatumEnds.End1

                if gy_low < b_min_y - y_tol or gy_low > c_min_y + y_tol:
                    continue

                has_bubble = True
                try:
                    has_bubble = bool(grd.IsBubbleVisibleInView(bot_end, target_view))
                except Exception:
                    has_bubble = True

                gy_bubble_bot = (gy_low - diam_ft) if has_bubble else gy_low
                if cur_min_y is None or gy_bubble_bot < cur_min_y:
                    cur_min_y = gy_bubble_bot
            except Exception:
                pass

    return cur_min_y


def get_grid_bottom_y_on_sheet(vp, view, crop_bounds, box_bounds, bubble_diam_map=None, visible_links=None):
    """
    Đo chính xác tọa độ Y trên Sheet của MÉP DƯỚI BUBBLE GRID hiển thị trong view
    cho cả file Host lẫn file Revit Link (cả chế độ By Linked View và By Host View).
    """
    proj_fn, _, _ = get_model_to_sheet_projector(vp, view, box_bounds)
    if proj_fn is None:
        return None

    min_grid_y = None

    # 1. Grid thuộc file Host
    if not is_category_hidden_in_view(doc, view, BuiltInCategory.OST_Grids):
        min_grid_y = _scan_grid_bottom_y_in_view(
            doc, "host", view, None, proj_fn, crop_bounds, box_bounds, bubble_diam_map, min_grid_y
        )

    # 2. Grid thuộc các file Revit Link
    if visible_links:
        host_grid_hidden = is_category_hidden_in_view(doc, view, BuiltInCategory.OST_Grids)
        c_min_x, c_max_x, c_min_y, _ = crop_bounds
        _, _, b_min_y, _ = box_bounds
        x_tol = mm_to_ft(2.5)
        y_tol = mm_to_ft(1.0)
        default_diam_ft = mm_to_ft(DEFAULT_GRID_BUBBLE_DIAMETER_MM)

        view_dir = None
        try:
            view_dir = view.ViewDirection.Normalize()
        except Exception:
            view_dir = None

        for lk in visible_links:
            ldoc = lk.get("doc")
            lkey = lk.get("key")
            ltf = lk.get("tf")
            lview = lk.get("linked_view")
            if ldoc is None:
                continue

            if lview is not None:
                if not is_category_hidden_in_view(ldoc, lview, BuiltInCategory.OST_Grids):
                    min_grid_y = _scan_grid_bottom_y_in_view(
                        ldoc, lkey, lview, ltf, proj_fn, crop_bounds, box_bounds, bubble_diam_map, min_grid_y
                    )
            elif (not host_grid_hidden) or lk.get("vis_mode") in ("Custom", "Unknown"):
                # By Host View hoặc Custom: đọc trục Grid trong Link bằng Curve + GetExtents() chiếu sang Host View
                try:
                    link_grids = (
                        FilteredElementCollector(ldoc)
                        .OfClass(Grid)
                        .WhereElementIsNotElementType()
                        .ToElements()
                    )
                except Exception:
                    link_grids = []

                for grd in link_grids:
                    try:
                        crv = grd.Curve
                        if not isinstance(crv, Line):
                            continue
                        if view_dir is not None:
                            g_dir = crv.Direction
                            if ltf is not None:
                                g_dir = ltf.OfVector(g_dir)
                            g_dir = g_dir.Normalize()
                            # Chỉ lấy trục Grid cắt vuông góc/xiên rõ vào mặt phẳng Elevation/Section
                            if abs(g_dir.DotProduct(view_dir)) < 0.7:
                                continue

                        ext = grd.GetExtents()
                        if ext is None:
                            continue

                        # Tính điểm giao của đường trục Grid với mặt phẳng cắt của view (chuẩn cả khi trục xiên)
                        p0_h = _transform_pt(crv.GetEndPoint(0), ltf)
                        p1_h = _transform_pt(crv.GetEndPoint(1), ltf)
                        seg_h = p1_h - p0_h
                        pt_on_line_l = crv.Evaluate(0.5, True)
                        if view_dir is not None:
                            denom = seg_h.DotProduct(view_dir)
                            if abs(denom) > 1e-6:
                                t_param = (view.Origin - p0_h).DotProduct(view_dir) / denom
                                t_clamped = max(0.0, min(1.0, t_param))
                                pt_on_line_l = crv.Evaluate(t_clamped, True)

                        p_bot_l = XYZ(pt_on_line_l.X, pt_on_line_l.Y, ext.MinimumPoint.Z)
                        p_top_l = XYZ(pt_on_line_l.X, pt_on_line_l.Y, ext.MaximumPoint.Z)

                        sp_bot = proj_fn(_transform_pt(p_bot_l, ltf))
                        sp_top = proj_fn(_transform_pt(p_top_l, ltf))

                        gx = 0.5 * (sp_bot.X + sp_top.X)
                        if gx < c_min_x - x_tol or gx > c_max_x + x_tol:
                            continue

                        gy_low = min(sp_bot.Y, sp_top.Y)
                        if gy_low < b_min_y - y_tol or gy_low > c_min_y + y_tol:
                            continue

                        gtid = eid_int(grd.GetTypeId())
                        diam_ft = (
                            bubble_diam_map.get((lkey, gtid), default_diam_ft)
                            if bubble_diam_map is not None
                            else default_diam_ft
                        )
                        gy_bubble_bot = gy_low - diam_ft
                        if min_grid_y is None or gy_bubble_bot < min_grid_y:
                            min_grid_y = gy_bubble_bot
                    except Exception:
                        pass

    return min_grid_y


def _project_elevation_to_sheet(host_view, lvl_elevation, tf_to_host, proj_fn):
    """
    Chiếu chính xác tuyệt đối cao độ toán học Z = lvl_elevation (trong tọa độ nội bộ của doc chứa Level)
    sang tọa độ trên Sheet (sp, host_z). Không bao giờ bị lệch bởi chiều cao symbol của BoundingBox.
    """
    try:
        origin_h = host_view.Origin
        if tf_to_host is not None:
            origin_l = tf_to_host.Inverse.OfPoint(origin_h)
            p_l = XYZ(origin_l.X, origin_l.Y, float(lvl_elevation))
            p_h = tf_to_host.OfPoint(p_l)
        else:
            p_h = XYZ(origin_h.X, origin_h.Y, float(lvl_elevation))
        sp = proj_fn(p_h)
        return sp, float(p_h.Z)
    except Exception:
        return None, float(lvl_elevation)


def _normalize_level_name(name):
    if not name:
        return u""
    try:
        return u"".join(unicode(name).strip().upper().split())
    except Exception:
        try:
            return u"".join(str(name).strip().upper().split())
        except Exception:
            return u""


def _collect_visible_level_cands_in_view(
    target_doc, target_view, host_view, tf_to_host, proj_fn, box_bounds, out_cands, source_tag="host"
):
    """
    Thu thập danh sách ứng viên Level thấy được trong target_doc/target_view:
      (ly_sheet, lvl_name, lvl_elev_host, is_gen_level, source_tag)
    """
    b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
    tol = mm_to_ft(2.5)
    horiz_tol = mm_to_ft(1.0)

    gen_lvl_id = -1
    try:
        if target_view.GenLevel is not None:
            gen_lvl_id = eid_int(target_view.GenLevel.Id)
    except Exception:
        gen_lvl_id = -1

    try:
        levels = (
            FilteredElementCollector(target_doc, target_view.Id)
            .OfClass(Level)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return

    for lvl in levels:
        try:
            if lvl.IsHidden(target_view):
                continue
        except Exception:
            pass

        is_gen = (gen_lvl_id > 0 and eid_int(lvl.Id) == gen_lvl_id)
        try:
            lname = (lvl.Name or u"").strip()
        except Exception:
            lname = u""

        sp_exact, lelev_host = _project_elevation_to_sheet(
            host_view, lvl.Elevation, tf_to_host, proj_fn
        )

        has_vs = False
        for end_enum in (DatumEnds.End0, DatumEnds.End1):
            try:
                if lvl.GetDatumExtentTypeInView(end_enum, target_view) == DatumExtentType.ViewSpecific:
                    has_vs = True
            except Exception:
                pass
        ext_types = (
            [DatumExtentType.ViewSpecific, DatumExtentType.Model]
            if has_vs
            else [DatumExtentType.Model, DatumExtentType.ViewSpecific]
        )

        curves = None
        for ext_type in ext_types:
            try:
                curves = lvl.GetCurvesInView(ext_type, target_view)
                if curves and len(curves) > 0:
                    break
            except Exception:
                pass

        added_from_curve = False
        if curves:
            for c in curves:
                try:
                    sp0 = proj_fn(_transform_pt(c.GetEndPoint(0), tf_to_host))
                    sp1 = proj_fn(_transform_pt(c.GetEndPoint(1), tf_to_host))
                    if abs(sp0.Y - sp1.Y) > horiz_tol:
                        continue
                    ly = 0.5 * (sp0.Y + sp1.Y)
                    if ly < b_min_y - tol or ly > b_max_y + tol:
                        continue
                    if max(sp0.X, sp1.X) < b_min_x - tol or min(sp0.X, sp1.X) > b_max_x + tol:
                        continue
                    out_cands.append((ly, lname, lelev_host, is_gen, source_tag))
                    added_from_curve = True
                except Exception:
                    pass

        # Dự phòng: Level có mặt trong FilteredElementCollector(doc, view.Id) (Revit xác nhận hiển thị)
        # nhưng GetCurvesInView trả về rỗng -> chiếu thẳng cao độ toán học lvl.Elevation
        if not added_from_curve and sp_exact is not None:
            if b_min_y - tol <= sp_exact.Y <= b_max_y + tol:
                out_cands.append((sp_exact.Y, lname, lelev_host, is_gen, source_tag + "_elev"))


def _pick_primary_level_cand(cands, crop_bounds):
    """Chọn ứng viên Level chính (ly, name, elev, is_gen, source) nằm trong vùng Crop View."""
    if not cands:
        return None

    c_min_y = crop_bounds[2]
    c_max_y = crop_bounds[3]
    tight_tol = mm_to_ft(1.5)

    # Ưu tiên 1: GenLevel nằm bên trong vùng Crop View
    gen_in_crop = [
        cd for cd in cands
        if cd[3] and (c_min_y - tight_tol <= cd[0] <= c_max_y + tight_tol)
    ]
    if gen_in_crop:
        return min(gen_in_crop, key=lambda cd: cd[0])

    # Ưu tiên 2: đường Level thấy được nằm BÊN TRONG Crop View (ưu tiên Level sàn *FL nếu có nhiều mức phụ GL/SL)
    in_crop = [cd for cd in cands if (c_min_y - tight_tol <= cd[0] <= c_max_y + tight_tol)]
    if in_crop:
        fl_in_crop = [cd for cd in in_crop if u"FL" in _normalize_level_name(cd[1])]
        if fl_in_crop:
            return min(fl_in_crop, key=lambda cd: cd[0])
        return min(in_crop, key=lambda cd: cd[0])

    # Ưu tiên 3: đường Level *FL gần đáy Crop View nhất nếu đường Level nằm sát ngay dưới mép Crop
    fl_all = [cd for cd in cands if u"FL" in _normalize_level_name(cd[1])]
    if fl_all:
        best_fl = min(fl_all, key=lambda cd: abs(cd[0] - c_min_y))
        if abs(best_fl[0] - c_min_y) <= mm_to_ft(8.0):
            return best_fl

    # Ưu tiên 4: đường Level gần đáy Crop View nhất
    return min(cands, key=lambda cd: abs(cd[0] - c_min_y))


def get_visible_levels_on_sheet(vp, view, crop_bounds, box_bounds, visible_links=None):
    """
    Đo danh sách các đường Level thực sự hiển thị trong view (cả Host và Revit Link).
    Trả về (primary_cand, all_cands) với mỗi cand là tuple (ly_sheet, lvl_name, lvl_elev_host, is_gen, source).
    Phân cấp ưu tiên chặt:
      1) Host View (nếu OST_Levels bật trong Host) & Linked View (chế độ By Linked View).
      2) Link 3D Level (chế độ Custom hoặc By Host View — luôn dùng cao độ toán học chính xác lvl.Elevation,
         KHÔNG bị chặn khi Host ẩn OST_Levels mà Link bật Custom!).
    """
    proj_fn, _, _ = get_model_to_sheet_projector(vp, view, box_bounds)
    if proj_fn is None:
        return None, []

    cands = []
    host_lvl_hidden = is_category_hidden_in_view(doc, view, BuiltInCategory.OST_Levels)

    # 1. Level thuộc file Host (lọc chính xác các Level không bị ẩn trong view)
    if not host_lvl_hidden:
        _collect_visible_level_cands_in_view(
            doc, view, view, None, proj_fn, box_bounds, cands, source_tag="host"
        )

    # 2. Level thuộc Linked View (chế độ By Linked View — biết chính xác Level hiển thị)
    if visible_links:
        for lk in visible_links:
            ldoc = lk.get("doc")
            ltf = lk.get("tf")
            lview = lk.get("linked_view")
            if ldoc is None or lview is None:
                continue
            if not is_category_hidden_in_view(ldoc, lview, BuiltInCategory.OST_Levels):
                _collect_visible_level_cands_in_view(
                    ldoc, lview, view, ltf, proj_fn, box_bounds, cands, source_tag="linked_view"
                )

    # 3. Link 3D Level (Custom hoặc By Host View) khi Bước 1 & 2 chưa tìm thấy Level nào
    # Lưu ý: KHÔNG chặn bởi host_lvl_hidden vì quy trình Link phổ biến nhất là tắt Host Levels và bật Link Levels (Custom)!
    if not cands and visible_links:
        b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
        c_min_y, c_max_y = crop_bounds[2], crop_bounds[3]
        tol = mm_to_ft(2.5)
        crop_tol = mm_to_ft(2.0)

        in_crop_link_cands = []
        in_box_link_cands = []

        for lk in visible_links:
            ldoc = lk.get("doc")
            ltf = lk.get("tf")
            lview = lk.get("linked_view")
            vis_mode = lk.get("vis_mode", "Unknown")
            if ldoc is None or lview is not None:
                continue
            # Nếu rõ ràng là ByHostView và Host đã tắt OST_Levels thì chỉ dùng làm fallback cuối cùng
            is_preferred_link = (not host_lvl_hidden) or (vis_mode in ("Custom", "Unknown"))
            try:
                link_lvls = (
                    FilteredElementCollector(ldoc)
                    .OfClass(Level)
                    .WhereElementIsNotElementType()
                    .ToElements()
                )
            except Exception:
                link_lvls = []

            for lvl in link_lvls:
                try:
                    lname = (lvl.Name or u"").strip()
                    sp_exact, lelev_host = _project_elevation_to_sheet(
                        view, lvl.Elevation, ltf, proj_fn
                    )
                    if sp_exact is None:
                        continue
                    ly = sp_exact.Y

                    # Chỉ dùng BoundingBox để kiểm tra phạm vi X (nếu có), TUYỆT ĐỐI không dùng để lấy Y!
                    x_ok = True
                    try:
                        bb_l = lvl.get_BoundingBox(None)
                        if bb_l is not None:
                            pts = sample_crop_box_corners(bb_l)
                            if pts:
                                sps = [proj_fn(_transform_pt(p, ltf)) for p in pts]
                                if (
                                    max(p.X for p in sps) < b_min_x - mm_to_ft(15.0)
                                    or min(p.X for p in sps) > b_max_x + mm_to_ft(15.0)
                                ):
                                    x_ok = False
                    except Exception:
                        x_ok = True

                    if not x_ok:
                        continue

                    src = "link_3d_" + str(vis_mode)
                    cand = (ly, lname, lelev_host, False, src)
                    if c_min_y - crop_tol <= ly <= c_max_y + crop_tol:
                        if is_preferred_link:
                            in_crop_link_cands.append(cand)
                        else:
                            in_box_link_cands.append(cand)
                    elif b_min_y - tol <= ly <= b_max_y + tol:
                        in_box_link_cands.append(cand)
                except Exception:
                    pass

        if in_crop_link_cands:
            cands.extend(in_crop_link_cands)
        elif in_box_link_cands:
            cands.extend(in_box_link_cands)

    # 4. Fallback cuối cùng: nếu vẫn chưa tìm thấy Level nào nhưng Host có Level nằm đúng trong vùng Crop
    # (VD trường hợp Level bị lọc lạ trong view collector nhưng thực tế vẫn vẽ theo elevation trong phòng)
    if not cands and not host_lvl_hidden:
        c_min_y, c_max_y = crop_bounds[2], crop_bounds[3]
        crop_tol = mm_to_ft(1.5)
        try:
            all_host_lvls = (
                FilteredElementCollector(doc)
                .OfClass(Level)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        except Exception:
            all_host_lvls = []
        for lvl in all_host_lvls:
            try:
                if lvl.IsHidden(view):
                    continue
                sp_exact, lelev_host = _project_elevation_to_sheet(
                    view, lvl.Elevation, None, proj_fn
                )
                if sp_exact is not None and (c_min_y - crop_tol <= sp_exact.Y <= c_max_y + crop_tol):
                    lname = (lvl.Name or u"").strip()
                    cands.append((sp_exact.Y, lname, lelev_host, False, "host_fallback"))
            except Exception:
                pass

    if not cands:
        return None, []

    primary = _pick_primary_level_cand(cands, crop_bounds)
    return primary, cands


class ViewportItem(object):
    def __init__(
        self,
        vp,
        view,
        box_bounds,
        crop_bounds,
        content_x_nolevel,
        level_right_x,
        primary_level_cand,
        all_level_cands,
        grid_bottom_y,
        label_size,
        has_crop,
    ):
        self.vp = vp
        self.view = view
        # Chỉ dùng Viewport Box (KHÔNG gồm Label cũ đang bị đặt lệch)
        self.box_min_x, self.box_max_x, self.box_min_y, self.box_max_y = box_bounds
        self.crop_min_x, self.crop_max_x, self.crop_min_y, self.crop_max_y = crop_bounds
        self.label_width, self.label_height = label_size
        self.has_crop = has_crop

        # Mức 1 (đầy đủ kể cả Level): bù trừ viền đệm trắng vô hình (~2mm mỗi bên) của GetBoxOutline()
        trim_x = mm_to_ft(BOX_OUTLINE_TRIM_X_MM)
        eff_min_x = min(self.box_min_x + trim_x, self.crop_min_x)
        eff_max_x = max(self.box_max_x - trim_x, self.crop_max_x)

        self.full_left_overhang = self.crop_min_x - eff_min_x
        self.full_right_from_crop = eff_max_x - self.crop_min_x
        self.full_box_width = eff_max_x - eff_min_x

        # Mức 2 (cho phép Level 1FL chồng sang view khác): chỉ tính Crop + Dim + Tag + Grid + Text
        if content_x_nolevel is not None:
            nl_min_x, nl_max_x = content_x_nolevel
            nl_min_x = min(nl_min_x, self.crop_min_x)
            nl_max_x = max(nl_max_x, self.crop_max_x)
            self.nolevel_left_overhang = self.crop_min_x - nl_min_x
            self.nolevel_right_from_crop = nl_max_x - self.crop_min_x
            self.nolevel_box_width = nl_max_x - nl_min_x
        else:
            self.nolevel_left_overhang = self.full_left_overhang
            self.nolevel_right_from_crop = self.full_right_from_crop
            self.nolevel_box_width = self.full_box_width

        # Điểm đầu mút bên phải đường Level (tính từ mép trái Crop View) để căn chạm 0 vào khung phải
        if level_right_x is not None:
            self.level_right_from_crop = max(
                level_right_x - self.crop_min_x, self.nolevel_right_from_crop
            )
        else:
            self.level_right_from_crop = self.full_right_from_crop

        # Mặc định dùng mức 1, compute_layout sẽ tự chuyển sang mức 2 khi cần vừa khung Sheet
        self.left_overhang = self.full_left_overhang
        self.right_from_crop = self.full_right_from_crop
        self.box_width = self.full_box_width

        # Mốc dọc chuẩn: đường Level thấy được (anchor_y), mép trên Crop View & mép dưới Bubble Grid
        self.level_cands = list(all_level_cands) if all_level_cands else []
        self.has_level = (primary_level_cand is not None)
        self.level_y = primary_level_cand[0] if primary_level_cand is not None else None
        self.level_name = primary_level_cand[1] if primary_level_cand is not None else u""
        self.level_elev = primary_level_cand[2] if primary_level_cand is not None else None
        self.has_grid = (grid_bottom_y is not None)
        self.grid_bottom_y = grid_bottom_y

        self.set_anchor_y(self.level_y if self.level_y is not None else self.crop_min_y)

        self.crop_height = max(self.crop_max_y - self.crop_min_y, mm_to_ft(5.0))
        self.crop_center_y = 0.5 * (self.crop_min_y + self.crop_max_y)

    def find_matching_level_y(self, ref_name, ref_elev):
        """Tìm đường Level thấy được khớp tên hoặc khớp cao độ với Level chuẩn của view đầu hàng."""
        if not self.level_cands:
            return None
        norm_ref = _normalize_level_name(ref_name)
        if norm_ref:
            name_matches = [cd for cd in self.level_cands if _normalize_level_name(cd[1]) == norm_ref]
            if name_matches:
                return min(name_matches, key=lambda cd: abs(cd[0] - self.crop_min_y))[0]
        if ref_elev is not None:
            elev_tol = mm_to_ft(10.0)
            elev_matches = [cd for cd in self.level_cands if abs(cd[2] - ref_elev) <= elev_tol]
            if elev_matches:
                return min(elev_matches, key=lambda cd: abs(cd[0] - self.crop_min_y))[0]
        return self.level_y

    def set_anchor_y(self, anchor_y):
        """Thiết lập mốc dọc chuẩn của view (đường Level thấy được) và cập nhật các độ lệch bất biến."""
        self.anchor_y = anchor_y
        self.crop_top_from_anchor = max(self.crop_max_y - self.anchor_y, 0.0)
        self.grid_bot_from_anchor = (
            max(self.anchor_y - self.grid_bottom_y, 0.0)
            if self.grid_bottom_y is not None
            else None
        )
        self.box_bot_from_anchor = self.anchor_y - self.box_min_y

    def apply_x_mode(self, ignore_levels):
        if ignore_levels:
            self.left_overhang = self.nolevel_left_overhang
            self.right_from_crop = self.nolevel_right_from_crop
            self.box_width = self.nolevel_box_width
        else:
            self.left_overhang = self.full_left_overhang
            self.right_from_crop = self.full_right_from_crop
            self.box_width = self.full_box_width


def build_viewport_items(vps, allow_subtx_fallback=False, bubble_diam_map=None):
    items = []
    for vp in vps:
        view = doc.GetElement(vp.ViewId)
        box_ol = vp.GetBoxOutline()
        box_bounds = (
            box_ol.MinimumPoint.X,
            box_ol.MaximumPoint.X,
            box_ol.MinimumPoint.Y,
            box_ol.MaximumPoint.Y,
        )
        label_size = get_viewport_label_size(vp)
        visible_links = get_visible_links_in_view(view) if view is not None else []

        crop_bounds = None
        if view is not None:
            crop_bounds = get_crop_bounds_via_transforms(vp, view, box_bounds, visible_links)
            if crop_bounds is None and allow_subtx_fallback:
                crop_bounds = get_crop_bounds_via_subtransaction(vp, view)

        effective_crop = crop_bounds if crop_bounds is not None else box_bounds
        content_x_nolevel = None
        level_right_x = None
        primary_level_cand = None
        all_level_cands = []
        grid_bottom_y = None
        if view is not None:
            content_x_nolevel = get_content_x_bounds_without_levels(
                vp, view, effective_crop, box_bounds, visible_links
            )
            level_right_x = get_level_right_x_on_sheet(
                vp, view, effective_crop, box_bounds, visible_links
            )
            primary_level_cand, all_level_cands = get_visible_levels_on_sheet(
                vp, view, effective_crop, box_bounds, visible_links
            )
            grid_bottom_y = get_grid_bottom_y_on_sheet(
                vp, view, effective_crop, box_bounds, bubble_diam_map, visible_links
            )

        items.append(
            ViewportItem(
                vp,
                view,
                box_bounds,
                effective_crop,
                content_x_nolevel,
                level_right_x,
                primary_level_cand,
                all_level_cands,
                grid_bottom_y,
                label_size,
                crop_bounds is not None,
            )
        )

    return items


# ==============================================================================
# PHÂN HÀNG & TÍNH TOÁN LAYOUT GỌN TRONG KHUNG VIỀN TRONG CỦA SHEET
# ==============================================================================
def group_items_into_rows(items):
    """Gom các Viewport thành các hàng từ trên xuống dưới dựa trên giao cắt theo phương Y của Crop View."""
    sorted_by_y = sorted(items, key=lambda it: (-it.crop_center_y, it.crop_min_x))
    rows = []

    for item in sorted_by_y:
        placed_in_row = False
        for row in rows:
            row_min_y = sum(x.crop_min_y for x in row) / float(len(row))
            row_max_y = sum(x.crop_max_y for x in row) / float(len(row))
            row_cy = 0.5 * (row_min_y + row_max_y)
            row_h = max(row_max_y - row_min_y, mm_to_ft(5.0))

            overlap = min(row_max_y, item.crop_max_y) - max(row_min_y, item.crop_min_y)
            min_h = min(row_h, item.crop_height)

            if overlap >= 0.35 * min_h or abs(item.crop_center_y - row_cy) <= 0.45 * max(
                row_h, item.crop_height
            ):
                row.append(item)
                placed_in_row = True
                break

        if not placed_in_row:
            rows.append([item])

    rows.sort(key=lambda r: -(sum(x.crop_center_y for x in r) / float(len(r))))
    for row in rows:
        row.sort(key=lambda x: (x.crop_min_x, -x.crop_center_y))

    return rows


def choose_adaptive_gap_x(row0, anchor_x, right_limit):
    """Tự động tính khoảng cách ngang thích ứng để hàng đầu nằm gọn trong vùng vẽ của Sheet."""
    max_gap = mm_to_ft(PREFERRED_MAX_GAP_X_MM)
    min_gap = mm_to_ft(MIN_GAP_X_MM)

    if len(row0) <= 1 or right_limit is None:
        return max_gap

    avail_w = right_limit - anchor_x
    needed_w = row0[0].right_from_crop + sum(it.box_width for it in row0[1:])
    n_gaps = len(row0) - 1

    if needed_w >= avail_w:
        return min_gap

    raw_gap = (avail_w - needed_w) / float(n_gaps)
    if raw_gap >= max_gap:
        return max_gap
    if raw_gap <= min_gap:
        return min_gap
    return raw_gap


def _fit_row_within_right_limit(row, xs, anchor_x, frame):
    """
    Đảm bảo KHÔNG BAO GIỜ tự ý xuống hàng và KHÔNG BAO GIỜ tràn ra ngoài khung trong bên phải:
    - Nếu view cuối cùng của hàng (trường hợp bất đắc dĩ) có điểm đầu mút Level bên phải vượt draw_right:
      kéo view cuối đó sao cho điểm Level bên phải chạm đúng 0 vào draw_right,
      sau đó chỉ đẩy lùi những view đứng trước trong hàng nếu bị đè (giữ thẳng cột chuẩn cho các view còn lại).
    - Nếu bị nén dồn tới tận view đầu tiên -> chia đều khoảng trống giữa anchor_x và view cuối chạm 0.
    """
    if frame is None or not row:
        return xs

    right_limit = frame["draw_right"]
    inner_left = frame["inner_left"]
    orig_xs = list(xs)
    xs = list(orig_xs)
    n = len(row)

    if n == 1:
        it = row[0]
        if xs[0] + it.level_right_from_crop > right_limit + ALIGN_TOL_FT:
            target_x = right_limit - it.level_right_from_crop
            min_x = inner_left + it.left_overhang
            xs[0] = max(target_x, min_x)
        return xs

    # Kiểm tra view cuối cùng có vượt draw_right hay không
    last_it = row[-1]
    if xs[-1] + last_it.level_right_from_crop <= right_limit + ALIGN_TOL_FT:
        # Kiểm tra thêm không có cặp kề nhau nào bị đè (nếu có thì đẩy nhẹ trong khung)
        has_overlap = False
        for k in range(n - 1):
            if xs[k + 1] - row[k + 1].left_overhang < xs[k] + row[k].right_from_crop - ALIGN_TOL_FT:
                has_overlap = True
                break
        if not has_overlap:
            return xs

    # Kéo view cuối chạm chính xác 0 vào draw_right (nếu đang vượt hoặc bị ép phải dịch)
    target_last_x = right_limit - last_it.level_right_from_crop
    if xs[-1] > target_last_x - ALIGN_TOL_FT:
        xs[-1] = target_last_x

    # Duyệt ngược từ k = n-2 về 1: chỉ đẩy lùi view nào bị đè bởi view đứng sau nó
    soft_gap = mm_to_ft(2.0)
    for k in range(n - 2, 0, -1):
        max_x_k = xs[k + 1] - row[k + 1].left_overhang - soft_gap - row[k].right_from_crop
        if xs[k] > max_x_k:
            xs[k] = max_x_k

    # Kiểm tra xem có cặp nào vẫn bị đè không (sau khi đẩy lùi với soft_gap)
    def _has_any_overlap(cand_xs):
        for idx in range(n - 1):
            if (
                cand_xs[idx + 1] - row[idx + 1].left_overhang
                < cand_xs[idx] + row[idx].right_from_crop - ALIGN_TOL_FT
            ):
                return True
        return False

    if not _has_any_overlap(xs):
        return xs

    # Thử lại đẩy lùi từ tọa độ gốc với khe hở tối thiểu MIN_GAP_X_MM để giữ tối đa các cột thẳng phía trái
    tight_xs = list(orig_xs)
    if tight_xs[-1] > target_last_x - ALIGN_TOL_FT:
        tight_xs[-1] = target_last_x
    tight_gap = mm_to_ft(MIN_GAP_X_MM)
    for k in range(n - 2, 0, -1):
        max_x_k = tight_xs[k + 1] - row[k + 1].left_overhang - tight_gap - row[k].right_from_crop
        if tight_xs[k] > max_x_k:
            tight_xs[k] = max_x_k

    if not _has_any_overlap(tight_xs):
        return tight_xs

    # Trường hợp cực chật: giữ cố định view đầu (anchor_x) và view cuối (chạm 0 vào draw_right),
    # phân bố đều các view ở giữa để không tự ý xuống hàng
    steps = [row[k].right_from_crop + row[k + 1].left_overhang for k in range(n - 1)]
    avail = target_last_x - anchor_x
    even_gap = (avail - sum(steps)) / float(n - 1)
    res = [anchor_x]
    for k in range(n - 2):
        res.append(res[-1] + steps[k] + even_gap)
    res.append(target_last_x)
    return res


def _build_global_column_layout(rows, anchor_x, frame):
    """
    Tính bố cục ngang cho TẤT CẢ các hàng (KHÔNG BAO GIỜ tự ý xuống hàng):
    1. Xác định số cột chuẩn N = max số view trên 1 hàng, tính min_steps[c] trên tất cả hàng đủ N cột.
    2. Đặt cột 0 tại anchor_x (68 mm từ khung trong trái).
    3. Đặt cột cuối sao cho view rộng nhất khả thi ở cột cuối có điểm Level bên phải chạm 0 vào draw_right,
       chia đều khoảng trống cho các khe giữa các cột.
    4. Gán từng hàng vào các cột chuẩn (hàng ít hơn N view bắt vào cột đầu tiên không đè).
    5. Với bất kỳ hàng nào có trường hợp bất đắc dĩ (view quá rộng vượt draw_right nếu giữ thẳng cột):
       linh động không ép thẳng cột cho view đó, kéo điểm Level bên phải của view cuối chạm đúng 0 vào draw_right
       và giữ nguyên số view trên hàng.
    Trả về final_rows_x: list of list of (item, target_crop_x).
    """
    if not rows:
        return []

    right_limit = frame["draw_right"] if frame is not None else None
    num_cols = max(len(r) for r in rows)

    if num_cols == 1:
        final_rows_x = []
        for r in rows:
            xs = _fit_row_within_right_limit(r, [anchor_x], anchor_x, frame)
            final_rows_x.append([(r[0], xs[0])])
        return final_rows_x

    full_rows = [r for r in rows if len(r) == num_cols]

    # Tính min_steps[c] trên tất cả các hàng đủ N cột
    min_steps = []
    for c in range(num_cols - 1):
        step_req = max(r[c].right_from_crop + r[c + 1].left_overhang for r in full_rows)
        min_steps.append(step_req)

    sum_steps = sum(min_steps)
    last_rights = [r[num_cols - 1].level_right_from_crop for r in full_rows]

    def _compute_col_x_for_last_right(last_level_right):
        if right_limit is not None:
            target_last_x = right_limit - last_level_right
            avail_span = target_last_x - anchor_x
            if avail_span < sum_steps - ALIGN_TOL_FT:
                return None, None
            even_gap = max((avail_span - sum_steps) / float(num_cols - 1), 0.0)
            cx = [anchor_x]
            for c in range(num_cols - 2):
                cx.append(cx[-1] + min_steps[c] + even_gap)
            cx.append(target_last_x)
            return cx, even_gap
        else:
            gap_ft = mm_to_ft(PREFERRED_MAX_GAP_X_MM)
            cx = [anchor_x]
            for c in range(num_cols - 1):
                cx.append(cx[-1] + min_steps[c] + gap_ft)
            return cx, gap_ft

    # Ưu tiên lấy view rộng nhất cột cuối mà vẫn đảm bảo thẳng được toàn bộ N cột trong khung
    col_x, even_gap = _compute_col_x_for_last_right(max(last_rights))

    if col_x is None and right_limit is not None:
        # Có view bất đắc dĩ quá rộng ở cột cuối -> dựng cột chuẩn từ các hàng khả thi
        feasible_rights = [
            lr for lr in last_rights
            if (anchor_x + sum_steps + lr) <= right_limit + ALIGN_TOL_FT
        ]
        if feasible_rights:
            col_x, even_gap = _compute_col_x_for_last_right(max(feasible_rights))

    if col_x is None:
        # Tất cả các hàng đủ N cột đều cực rộng -> tính min_steps theo hàng hẹp nhất và phân bố trong khung
        narrowest_row = min(
            full_rows,
            key=lambda r: (
                r[0].right_from_crop
                + sum(it.box_width for it in r[1:-1])
                + r[-1].left_overhang
                + r[-1].level_right_from_crop
            ),
        )
        ref_steps = [
            narrowest_row[c].right_from_crop + narrowest_row[c + 1].left_overhang
            for c in range(num_cols - 1)
        ]
        target_last_x = (
            right_limit - narrowest_row[-1].level_right_from_crop
            if right_limit is not None
            else anchor_x + sum(ref_steps) + mm_to_ft(PREFERRED_MAX_GAP_X_MM) * float(num_cols - 1)
        )
        even_gap = (target_last_x - anchor_x - sum(ref_steps)) / float(num_cols - 1)
        col_x = [anchor_x]
        for c in range(num_cols - 2):
            col_x.append(col_x[-1] + ref_steps[c] + even_gap)
        col_x.append(target_last_x)

    gap_for_partial = min(max(even_gap, mm_to_ft(MIN_GAP_X_MM)), mm_to_ft(PREFERRED_MAX_GAP_X_MM))

    # Gán tọa độ X cho từng hàng (KHÔNG BAO GIỜ ngắt xuống hàng!)
    final_rows_x = []
    for r in rows:
        if len(r) == num_cols:
            xs = list(col_x)
        else:
            xs = [col_x[0]]
            prev_right = col_x[0] + r[0].right_from_crop
            prev_col = 0
            for idx in range(1, len(r)):
                it = r[idx]
                min_valid_x = prev_right + gap_for_partial + it.left_overhang
                found_c = None
                for c_idx in range(prev_col + 1, num_cols):
                    if col_x[c_idx] >= min_valid_x - ALIGN_TOL_FT:
                        found_c = c_idx
                        break
                if found_c is None:
                    min_valid_tight = prev_right + mm_to_ft(MIN_GAP_X_MM) + it.left_overhang
                    for c_idx in range(prev_col + 1, num_cols):
                        if col_x[c_idx] >= min_valid_tight - ALIGN_TOL_FT:
                            found_c = c_idx
                            break
                if found_c is not None:
                    cand_x = col_x[found_c]
                    prev_col = found_c
                else:
                    # Không còn cột chuẩn nào phù hợp -> đặt linh động ngay sau view trước (KHÔNG xuống hàng!)
                    cand_x = prev_right + mm_to_ft(MIN_GAP_X_MM) + it.left_overhang
                    prev_col = num_cols - 1
                xs.append(cand_x)
                prev_right = cand_x + it.right_from_crop

        # Trường hợp bất đắc dĩ nếu hàng vượt draw_right -> linh động lùi view cuối chạm 0 vào draw_right
        xs = _fit_row_within_right_limit(r, xs, anchor_x, frame)
        final_rows_x.append([(r[k], xs[k]) for k in range(len(r))])

    return final_rows_x


def compute_layout(
    items,
    frame,
    first_crop_left_mm=FIRST_CROP_LEFT_FROM_INNER_FRAME_MM,
    label_below_level_mm=DEFAULT_LABEL_BELOW_LEVEL_MM,
):
    """
    Tính tọa độ đích cho từng Viewport và từng hàng:
    1. Giữ nguyên chính xác số hàng và các view trong mỗi hàng (KHÔNG BAO GIỜ tự ý xuống hàng).
    2. Mép trái Crop View cột 0 = frame["inner_left"] + first_crop_left_mm (nếu có TitleBlock).
    3. Tính hệ cột toàn cục trên tất cả các hàng, đặt cột cuối sao cho điểm đầu mút Level bên phải
       của view rộng nhất cột cuối chạm 0 vào draw_right, chia đều khoảng cách giữa các cột.
       Trường hợp bất đắc dĩ view nào không thể thẳng cột thì linh động xếp chạm 0 vào draw_right.
    4. Trục Y:
       - Mọi view trên cùng một hàng được căn thẳng tuyệt đối theo đường Level thấy được
         (lấy Level của view đầu tiên trong hàng làm chuẩn, không lệch nhau dù đáy Crop khác nhau).
       - Phân bố các hàng trong [inner_bottom, inner_top] theo tỷ lệ 1/2 : 1 : 1/2
         tính từ mép trên Crop View và mép dưới Bubble Grid.
       - Đặt tên Viewport cách đường Level thấy được đúng label_below_level_mm (mm).
    Trả về: (placements_dict, placed_rows)
      - placements_dict: {item: (target_crop_x, target_anchor_y)}
    """
    initial_rows = group_items_into_rows(items)
    if not initial_rows:
        return {}, []

    if frame is not None:
        anchor_x = frame["inner_left"] + mm_to_ft(first_crop_left_mm)
        right_limit = frame["draw_right"]
    else:
        anchor_x = initial_rows[0][0].crop_min_x
        right_limit = None

    # Chọn chế độ X: ưu tiên không chồng Level nếu vừa rộng rãi;
    # nếu khung chật (vượt Line đỏ khi tính cả Level) -> tự động bỏ qua phần thò Level để vừa gọn trong khung!
    ignore_levels = False
    if right_limit is not None:
        for it in items:
            it.apply_x_mode(False)
        comfort_gap = mm_to_ft(2.5)
        for r in initial_rows:
            if len(r) <= 1:
                row_end = anchor_x + r[0].level_right_from_crop
            else:
                row_end = (
                    anchor_x
                    + r[0].right_from_crop
                    + sum(it.box_width for it in r[1:-1])
                    + r[-1].left_overhang
                    + r[-1].level_right_from_crop
                    + comfort_gap * float(len(r) - 1)
                )
            if row_end > right_limit + ALIGN_TOL_FT:
                ignore_levels = True
                break

    for it in items:
        it.apply_x_mode(ignore_levels)

    # Bước 1: Tính hệ cột toàn cục & xử lý linh động trường hợp bất đắc dĩ (KHÔNG tự ý xuống hàng)
    final_rows_x = _build_global_column_layout(initial_rows, anchor_x, frame)

    # Bước 2: Đồng bộ mốc Level chuẩn cho từng hàng (lấy Level của view đầu tiên trong hàng làm chuẩn)
    # và tính tọa độ Y theo tỷ lệ 1/2 : 1 : 1/2 từ mép trên Crop View và mép dưới Bubble Grid
    label_below_level_ft = mm_to_ft(label_below_level_mm)
    row_metrics = []
    for r_entries in final_rows_x:
        r_items = [e[0] for e in r_entries]

        # Lấy độ lệch chuẩn từ đáy Crop tới đường Level của view đầu tiên có Level trong hàng
        ref_lvl_it = None
        if r_items[0].has_level:
            ref_lvl_it = r_items[0]
        else:
            for cand in r_items[1:]:
                if cand.has_level:
                    ref_lvl_it = cand
                    break

        if ref_lvl_it is not None:
            ref_lvl_offset_from_crop = ref_lvl_it.level_y - ref_lvl_it.crop_min_y
            ref_name = ref_lvl_it.level_name
            ref_elev = ref_lvl_it.level_elev
            for it in r_items:
                if it is ref_lvl_it:
                    it.set_anchor_y(ref_lvl_it.level_y)
                elif it.has_level:
                    matched_y = it.find_matching_level_y(ref_name, ref_elev)
                    it.set_anchor_y(matched_y if matched_y is not None else it.level_y)
                else:
                    it.set_anchor_y(it.crop_min_y + ref_lvl_offset_from_crop)
        else:
            for it in r_items:
                it.set_anchor_y(it.crop_min_y)

        max_crop_top = max(it.crop_top_from_anchor for it in r_items)
        max_box_bot = max(it.box_bot_from_anchor for it in r_items)

        grid_bots = [it.grid_bot_from_anchor for it in r_items if it.has_grid and it.grid_bot_from_anchor is not None]
        if grid_bots:
            max_grid_bot = max(grid_bots)
        else:
            max_grid_bot = max(max_box_bot - mm_to_ft(BOX_OUTLINE_TRIM_BOT_MM), 0.0)

        row_metrics.append({
            "entries": r_entries,
            "ref_name": ref_lvl_it.level_name if ref_lvl_it is not None else u"",
            "ref_elev": ref_lvl_it.level_elev if ref_lvl_it is not None else None,
            "max_crop_top": max_crop_top,
            "max_grid_bot": max_grid_bot,
            "core_h": max_crop_top + max_grid_bot,
        })

    num_rows = len(row_metrics)
    total_core_h = sum(m["core_h"] for m in row_metrics)

    if frame is not None:
        inner_top = frame["inner_top"]
        inner_bottom = frame["inner_bottom"]
        avail_h = inner_top - inner_bottom
        # D / 2 + sum(core_h) + (N - 1) * D + D / 2 = avail_h  =>  D = (avail_h - total_core_h) / N
        d_between_rows = (avail_h - total_core_h) / float(num_rows)
        d_edge = 0.5 * d_between_rows
        cur_crop_top_y = inner_top - d_edge
    else:
        d_between_rows = mm_to_ft(PREFERRED_MAX_GAP_Y_MM)
        cur_crop_top_y = (
            row_metrics[0]["entries"][0][0].anchor_y + row_metrics[0]["max_crop_top"]
        )

    placements = {}
    placed_rows = []

    for m in row_metrics:
        # Tất cả các view trên hàng có cùng đường Level chuẩn = target_row_level_y
        target_row_level_y = cur_crop_top_y - m["max_crop_top"]
        # Tên Viewport nằm cách đường Level thấy được của hàng đúng label_below_level_mm
        label_top_y = target_row_level_y - label_below_level_ft

        row_items_info = []
        for it, tx in m["entries"]:
            placements[it] = (tx, target_row_level_y)
            row_items_info.append((it, tx, target_row_level_y))

        placed_rows.append({
            "items": row_items_info,
            "target_y": target_row_level_y,
            "label_top_y": label_top_y,
            "ref_name": m["ref_name"],
            "ref_elev": m["ref_elev"],
        })

        row_grid_bottom_y = target_row_level_y - m["max_grid_bot"]
        cur_crop_top_y = row_grid_bottom_y - d_between_rows

    return placements, placed_rows


def _measure_actual_level_y_after_move(vp, view, ref_name, ref_elev):
    """Đo lại tọa độ Y thực tế trên Sheet của đường Level chuẩn sau khi Viewport đã MoveElement."""
    if view is None:
        return None, None, []
    try:
        box_ol = vp.GetBoxOutline()
        if not is_valid_outline(box_ol):
            return None, None, []
        box_bounds = (
            box_ol.MinimumPoint.X,
            box_ol.MaximumPoint.X,
            box_ol.MinimumPoint.Y,
            box_ol.MaximumPoint.Y,
        )
    except Exception:
        return None, None, []

    visible_links = get_visible_links_in_view(view)
    crop_bounds = get_crop_bounds_via_transforms(vp, view, box_bounds, visible_links)
    effective_crop = crop_bounds if crop_bounds is not None else box_bounds
    primary, all_cands = get_visible_levels_on_sheet(
        vp, view, effective_crop, box_bounds, visible_links
    )
    if not all_cands:
        return None, primary, []

    c_min_y = effective_crop[2]
    norm_ref = _normalize_level_name(ref_name)
    if norm_ref:
        name_matches = [cd for cd in all_cands if _normalize_level_name(cd[1]) == norm_ref]
        if name_matches:
            chosen = min(name_matches, key=lambda cd: abs(cd[0] - c_min_y))
            return chosen[0], chosen, all_cands
    if ref_elev is not None:
        elev_tol = mm_to_ft(10.0)
        elev_matches = [cd for cd in all_cands if abs(cd[2] - ref_elev) <= elev_tol]
        if elev_matches:
            chosen = min(elev_matches, key=lambda cd: abs(cd[0] - c_min_y))
            return chosen[0], chosen, all_cands
    if primary is not None:
        return primary[0], primary, all_cands
    return None, None, all_cands


def verify_and_snap_row_levels(placed_rows, label_below_level_mm):
    """
    Hậu kiểm & khóa khớp tuyệt đối 100% đường Level giữa các Viewport trên cùng 1 hàng sau MoveElement:
    - Đo lại tọa độ Y thực tế trên Sheet của Level từng view sau doc.Regenerate().
    - Nếu bất kỳ view nào còn lệch > MOVE_EPSILON_FT so với đường Level thực tế của view đầu hàng ->
      MoveElement bù trực tiếp đúng sai số để các đường Level trùng khít 0.00 mm.
    - Cập nhật lại label_top_y theo đúng tọa độ Level thực tế của hàng.
    Trả về any_moved (bool).
    """
    any_moved = False
    label_below_ft = mm_to_ft(label_below_level_mm)

    for row_info in placed_rows:
        ref_name = row_info.get("ref_name", u"")
        ref_elev = row_info.get("ref_elev", None)
        row_ref_actual_y = None
        measured = []

        for it, tx, ty in row_info["items"]:
            act_y, _, _ = _measure_actual_level_y_after_move(
                it.vp, it.view, ref_name, ref_elev
            )
            if row_ref_actual_y is None and act_y is not None:
                row_ref_actual_y = act_y
            measured.append((it, act_y))

        if row_ref_actual_y is None:
            row_ref_actual_y = row_info["target_y"]

        # Khóa mọi view trong hàng trùng tuyệt đối với row_ref_actual_y của view chuẩn
        for it, act_y in measured:
            if act_y is None:
                continue
            snap_dy = row_ref_actual_y - act_y
            if abs(snap_dy) > MOVE_EPSILON_FT:
                vp = it.vp
                was_pinned = vp.Pinned
                try:
                    if was_pinned:
                        vp.Pinned = False
                    ElementTransformUtils.MoveElement(doc, vp.Id, XYZ(0.0, snap_dy, 0.0))
                    any_moved = True
                finally:
                    if was_pinned:
                        try:
                            vp.Pinned = True
                        except Exception:
                            pass

        row_info["target_y"] = row_ref_actual_y
        row_info["label_top_y"] = row_ref_actual_y - label_below_ft

    return any_moved


# ==============================================================================
# CĂN THẲNG TÊN VIEWPORT (VIEW TITLE / LABEL)
# ==============================================================================
def align_viewport_labels(placed_rows):
    """
    Sau khi các Viewport đã di chuyển xong và doc.Regenerate():
    - Căn mép trái tên Viewport (Label) thẳng hàng dọc với mép trái Crop View (target_crop_x).
    - Căn mép trên tên Viewport của tất cả view cùng hàng thẳng hàng ngang tại label_top_y.
    """
    for row_info in placed_rows:
        target_lbl_top_y = row_info["label_top_y"]
        for it, target_crop_x, _ in row_info["items"]:
            vp = it.vp
            if not viewport_shows_label(vp):
                continue
            if not hasattr(vp, "LabelOffset"):
                continue

            try:
                cur_lbl_ol = vp.GetLabelOutline()
            except Exception:
                continue

            if not is_valid_outline(cur_lbl_ol):
                continue

            cur_lbl_min_x = cur_lbl_ol.MinimumPoint.X
            cur_lbl_max_y = cur_lbl_ol.MaximumPoint.Y

            dlx = target_crop_x - cur_lbl_min_x
            dly = target_lbl_top_y - cur_lbl_max_y
            if abs(dlx) <= MOVE_EPSILON_FT and abs(dly) <= MOVE_EPSILON_FT:
                continue

            was_pinned = vp.Pinned
            try:
                if was_pinned:
                    vp.Pinned = False
                cur_off = vp.LabelOffset
                vp.LabelOffset = XYZ(cur_off.X + dlx, cur_off.Y + dly, cur_off.Z)
            except Exception:
                pass
            finally:
                if was_pinned:
                    try:
                        vp.Pinned = True
                    except Exception:
                        pass


def run():
    active_view = uidoc.ActiveView
    if not isinstance(active_view, ViewSheet) or active_view.ViewType != ViewType.DrawingSheet:
        forms.alert(
            u"Vui lòng mở một Sheet (bản vẽ) trước khi chạy tool Layout.",
            title=u"Layout",
        )
        return

    vps = get_selected_viewports_on_sheet(active_view)
    if len(vps) < 2:
        if len(vps) == 1:
            forms.alert(
                u"Cần chọn ít nhất 2 Viewport trên Sheet để sắp xếp Layout.",
                title=u"Layout",
            )
        return

    config = script.get_config()
    saved_offset_mm = parse_config_float(
        getattr(config, CONFIG_FIRST_LEFT_MM_KEY, FIRST_CROP_LEFT_FROM_INNER_FRAME_MM),
        FIRST_CROP_LEFT_FROM_INNER_FRAME_MM,
    )
    saved_label_mm = parse_config_float(
        getattr(config, CONFIG_LABEL_BELOW_LEVEL_MM_KEY, DEFAULT_LABEL_BELOW_LEVEL_MM),
        DEFAULT_LABEL_BELOW_LEVEL_MM,
    )

    win = LayoutOptionWindow(
        default_left_mm=saved_offset_mm,
        default_label_mm=saved_label_mm,
    )
    win.ShowDialog()
    if not win.confirmed or win.offset_mm is None or win.label_below_level_mm is None:
        return

    setattr(config, CONFIG_FIRST_LEFT_MM_KEY, win.offset_mm)
    setattr(config, CONFIG_LABEL_BELOW_LEVEL_MM_KEY, win.label_below_level_mm)
    script.save_config()

    frame = get_sheet_inner_frame(active_view)
    bubble_diam_map = collect_grid_bubble_diameters(vps)

    with Transaction(doc, "Layout Viewports in Sheet Frame") as t:
        t.Start()

        items = build_viewport_items(
            vps, allow_subtx_fallback=True, bubble_diam_map=bubble_diam_map
        )
        placements, placed_rows = compute_layout(
            items,
            frame,
            first_crop_left_mm=win.offset_mm,
            label_below_level_mm=win.label_below_level_mm,
        )

        for item, (target_x, target_y) in placements.items():
            dx = target_x - item.crop_min_x
            dy = target_y - item.anchor_y
            if abs(dx) <= MOVE_EPSILON_FT and abs(dy) <= MOVE_EPSILON_FT:
                continue

            vp = item.vp
            was_pinned = vp.Pinned
            try:
                if was_pinned:
                    vp.Pinned = False
                ElementTransformUtils.MoveElement(doc, vp.Id, XYZ(dx, dy, 0.0))
            finally:
                if was_pinned:
                    try:
                        vp.Pinned = True
                    except Exception:
                        pass

        # Cập nhật hình học sau khi MoveElement để hậu kiểm & khóa khớp tuyệt đối 100% đường Level cùng hàng
        doc.Regenerate()
        if verify_and_snap_row_levels(placed_rows, win.label_below_level_mm):
            doc.Regenerate()
        align_viewport_labels(placed_rows)

        t.Commit()


if __name__ == "__main__":
    run()
