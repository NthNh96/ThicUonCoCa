# -*- coding: utf-8 -*-
from __future__ import division

__title__ = "Re-host\nLink Tags"
__doc__ = (
    u"Tự động bắt lại host trong file Revit Link cho IndependentTag và RoomTag bị dấu hỏi (?). "
    u"Tự hiểu View hiện hành hoặc cho quét chọn Viewport trên Sheet; "
    u"tự tính độ sâu theo View Range / Far Clip cho Mặt bằng, Mặt trần, Mặt đứng, Mặt cắt; "
    u"tự động highlight xanh lá RGB(0,255,0) và ghi nhớ thông số lần dùng gần nhất."
)

import os
import json
import clr

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Drawing import Point, Size, Font, FontStyle, Color as DrawingColor
from System.Windows.Forms import (
    Form,
    Label,
    CheckBox,
    NumericUpDown,
    Button,
    GroupBox,
    DialogResult,
    FormStartPosition,
    FormBorderStyle,
)

from Autodesk.Revit.DB import (
    FilteredElementCollector,
    IndependentTag,
    SpatialElementTag,
    RevitLinkInstance,
    BuiltInCategory,
    BuiltInParameter,
    ElementId,
    LinkElementId,
    Reference,
    Outline,
    BoundingBoxIntersectsFilter,
    LeaderEndCondition,
    Level,
    PlanViewPlane,
    PlanViewRange,
    ViewPlan,
    ViewSection,
    ViewSheet,
    View3D,
    ViewType,
    Viewport,
    XYZ,
    UV,
    Line,
    Options,
    Solid,
    GeometryInstance,
    SolidCurveIntersectionOptions,
    LocationCurve,
    LocationPoint,
    OverrideGraphicSettings,
    Color,
    Transaction,
    SubTransaction,
    TransactionGroup,
)
from Autodesk.Revit.DB.Architecture import RoomTag
from Autodesk.Revit.UI import (
    TaskDialog,
    TaskDialogCommandLinkId,
    TaskDialogResult,
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

from pyrevit import revit, forms, script

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView
output = script.get_output()

MM_TO_FEET = 1.0 / 304.8
UNLIMITED_DEPTH_FT = 100.0  # ~30.5 m cho chế độ Unlimited / No Far Clip
CUT_PLANE_EPS_FT = 0.05     # ~15 mm dung sai tại mặt phẳng cắt

DEFAULT_SETTINGS = {
    "xy_tol_mm": 200,
    "only_orphaned": True,
    "delete_room_unmatched": True,
    "delete_other_unmatched": False,
}

# Danh sách ánh xạ Tag Category -> Model Category (khởi tạo an toàn theo tên chuỗi)
TAG_TO_MODEL_NAMES = [
    ("OST_WallTags", "OST_Walls"),
    ("OST_DoorTags", "OST_Doors"),
    ("OST_WindowTags", "OST_Windows"),
    ("OST_FloorTags", "OST_Floors"),
    ("OST_CeilingTags", "OST_Ceilings"),
    ("OST_RoofTags", "OST_Roofs"),
    ("OST_StairsTags", "OST_Stairs"),
    ("OST_StairsLandingTags", "OST_StairsLandings"),
    ("OST_StairsRunTags", "OST_StairsRuns"),
    ("OST_CurtainWallPanelTags", "OST_CurtainWallPanels"),
    ("OST_CurtainWallMullionTags", "OST_CurtainWallMullions"),
    ("OST_StructuralColumnTags", "OST_StructuralColumns"),
    ("OST_StructuralFramingTags", "OST_StructuralFraming"),
    ("OST_StructuralFoundationTags", "OST_StructuralFoundation"),
    ("OST_StructuralConnectionHandlerTags_Deprecated", "OST_StructConnections"),
    ("OST_RebarTags", "OST_Rebar"),
    ("OST_GenericModelTags", "OST_GenericModel"),
    ("OST_FurnitureTags", "OST_Furniture"),
    ("OST_FurnitureSystemTags", "OST_FurnitureSystems"),
    ("OST_CaseworkTags", "OST_Casework"),
    ("OST_SpecialityEquipmentTags", "OST_SpecialityEquipment"),
    ("OST_PlumbingFixtureTags", "OST_PlumbingFixtures"),
    ("OST_MechanicalEquipmentTags", "OST_MechanicalEquipment"),
    ("OST_ElectricalEquipmentTags", "OST_ElectricalEquipment"),
    ("OST_ElectricalFixtureTags", "OST_ElectricalFixtures"),
    ("OST_LightingFixtureTags", "OST_LightingFixtures"),
    ("OST_LightingDeviceTags", "OST_LightingDevices"),
    ("OST_DataDeviceTags", "OST_DataDevices"),
    ("OST_FireAlarmDeviceTags", "OST_FireAlarmDevices"),
    ("OST_CommunicationDeviceTags", "OST_CommunicationDevices"),
    ("OST_SecurityDeviceTags", "OST_SecurityDevices"),
    ("OST_SprinklerTags", "OST_Sprinklers"),
    ("OST_PipeTags", "OST_PipeCurves"),
    ("OST_PipeFittingTags", "OST_PipeFitting"),
    ("OST_PipeAccessoryTags", "OST_PipeAccessory"),
    ("OST_FlexPipeTags", "OST_FlexPipeCurves"),
    ("OST_DuctTags", "OST_DuctCurves"),
    ("OST_DuctFittingTags", "OST_DuctFitting"),
    ("OST_DuctAccessoryTags", "OST_DuctAccessory"),
    ("OST_FlexDuctTags", "OST_FlexDuctCurves"),
    ("OST_DuctTerminalTags", "OST_DuctTerminal"),
    ("OST_CableTrayTags", "OST_CableTray"),
    ("OST_CableTrayFittingTags", "OST_CableTrayFitting"),
    ("OST_ConduitTags", "OST_Conduit"),
    ("OST_ConduitFittingTags", "OST_ConduitFitting"),
    ("OST_ParkingTags", "OST_Parking"),
    ("OST_PlantingTags", "OST_Planting"),
    ("OST_SiteTags", "OST_Site"),
    ("OST_MultiCategoryTags", None),
    ("OST_MaterialTags", None),
]


def get_id_val(eid):
    """Tương thích ElementId.Value (Revit 2024+) và IntegerValue."""
    if eid is None:
        return -1
    return getattr(eid, "Value", eid.IntegerValue)


def is_supported_tag(elem):
    """Hỗ trợ cả IndependentTag và RoomTag."""
    return isinstance(elem, IndependentTag) or isinstance(elem, RoomTag)


def get_config_filepath():
    """Đường dẫn file lưu lịch sử thông số người dùng."""
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    cfg_dir = os.path.join(appdata, "pyRevit")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
    except Exception:
        cfg_dir = os.path.dirname(__file__)
    return os.path.join(cfg_dir, "RehostLinkTags_settings.json")


def load_saved_settings():
    """Tải lại lịch sử thông số của lần dùng tool gần nhất."""
    data = dict(DEFAULT_SETTINGS)
    cfg_path = get_config_filepath()
    try:
        if os.path.exists(cfg_path):
            with open(cfg_path, "r") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                for key in DEFAULT_SETTINGS:
                    if key in loaded:
                        data[key] = loaded[key]
    except Exception:
        pass
    return data


def save_settings(settings_dict):
    """Lưu lại thông số để tự động điền cho lần chạy tiếp theo."""
    cfg_path = get_config_filepath()
    to_save = {
        "xy_tol_mm": int(settings_dict.get("xy_tol_mm", DEFAULT_SETTINGS["xy_tol_mm"])),
        "only_orphaned": bool(settings_dict.get("only_orphaned", True)),
        "delete_room_unmatched": bool(settings_dict.get("delete_room_unmatched", True)),
        "delete_other_unmatched": bool(settings_dict.get("delete_other_unmatched", False)),
    }
    try:
        with open(cfg_path, "w") as f:
            json.dump(to_save, f, indent=2)
    except Exception:
        pass


def build_category_map():
    """Khởi tạo bảng ánh xạ an toàn dựa trên enum BuiltInCategory hiện có."""
    mapping = {}
    for tag_name, model_name in TAG_TO_MODEL_NAMES:
        tag_bic = getattr(BuiltInCategory, tag_name, None)
        if tag_bic is None:
            continue
        model_bic = getattr(BuiltInCategory, model_name, None) if model_name else None
        mapping[get_id_val(ElementId(tag_bic))] = model_bic
    return mapping


TAG_CAT_ID_TO_MODEL_BIC = build_category_map()


class OrphanTagSelectionFilter(ISelectionFilter):
    """Bộ lọc chỉ cho phép chọn IndependentTag và RoomTag trong View."""

    def __init__(self, only_orphaned=True):
        self.only_orphaned = only_orphaned

    def AllowElement(self, elem):
        if not is_supported_tag(elem):
            return False
        if self.only_orphaned:
            try:
                return bool(elem.IsOrphaned)
            except Exception:
                return False
        return True

    def AllowReference(self, reference, position):
        return False


class ViewportSelectionFilter(ISelectionFilter):
    """Bộ lọc chỉ cho phép quét/chọn Viewport (các View đặt trên Sheet)."""

    def AllowElement(self, elem):
        if not isinstance(elem, Viewport):
            return False
        v = doc.GetElement(elem.ViewId)
        if v is None or v.IsTemplate:
            return False
        return v.ViewType in (
            ViewType.FloorPlan,
            ViewType.CeilingPlan,
            ViewType.EngineeringPlan,
            ViewType.AreaPlan,
            ViewType.Elevation,
            ViewType.Section,
            ViewType.Detail,
            ViewType.ThreeD,
        )

    def AllowReference(self, reference, position):
        return False


class RehostOptionsDialog(Form):
    """Hộp thoại cấu hình tối giản, tự nạp thông số lần chạy gần nhất."""

    def __init__(self, saved_cfg, is_sheet_mode):
        mode_label = u"Chế độ Sheet (Chọn View)" if is_sheet_mode else u"Active View"
        self.Text = u"Re-host Link Tags - {}".format(mode_label)
        self.Size = Size(470, 265)
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.StartPosition = FormStartPosition.CenterScreen
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.TopMost = True

        base_font = Font("Segoe UI", 9.0)
        bold_font = Font("Segoe UI", 9.0, FontStyle.Bold)
        self.Font = base_font

        # Group: Thông số tìm kiếm & Xử lý (dùng && để WinForms hiển thị đúng ký tự &)
        grp_params = GroupBox()
        grp_params.Text = u"Thông số tìm kiếm && Xử lý"
        grp_params.Font = bold_font
        grp_params.Location = Point(14, 12)
        grp_params.Size = Size(426, 152)

        lbl_xy = Label()
        lbl_xy.Text = u"Bán kính tìm kiếm mặt phẳng (mm):"
        lbl_xy.Font = base_font
        lbl_xy.Location = Point(14, 28)
        lbl_xy.Size = Size(250, 20)

        self.num_xy = NumericUpDown()
        self.num_xy.Font = base_font
        self.num_xy.Location = Point(286, 25)
        self.num_xy.Size = Size(122, 22)
        self.num_xy.Minimum = 10
        self.num_xy.Maximum = 5000
        self.num_xy.Increment = 50
        xy_val = int(saved_cfg.get("xy_tol_mm", 200))
        xy_val = max(10, min(5000, xy_val))
        self.num_xy.Value = xy_val

        self.chk_only_orphaned = CheckBox()
        self.chk_only_orphaned.Text = u"Chỉ xử lý các Tag đang bị mất liên kết (IsOrphaned)"
        self.chk_only_orphaned.Font = base_font
        self.chk_only_orphaned.Location = Point(14, 62)
        self.chk_only_orphaned.Size = Size(402, 22)
        self.chk_only_orphaned.Checked = bool(saved_cfg.get("only_orphaned", True))

        self.chk_delete_room_unmatched = CheckBox()
        self.chk_delete_room_unmatched.Text = u"Room Tag (?): Tự động XÓA nếu không tìm thấy Room trong Link"
        self.chk_delete_room_unmatched.Font = base_font
        self.chk_delete_room_unmatched.ForeColor = DrawingColor.DarkRed
        self.chk_delete_room_unmatched.Location = Point(14, 90)
        self.chk_delete_room_unmatched.Size = Size(406, 22)
        self.chk_delete_room_unmatched.Checked = bool(saved_cfg.get("delete_room_unmatched", True))

        self.chk_delete_other_unmatched = CheckBox()
        self.chk_delete_other_unmatched.Text = u"Tag khác (?): Tự động XÓA nếu không tìm thấy đối tượng trong Link"
        self.chk_delete_other_unmatched.Font = base_font
        self.chk_delete_other_unmatched.ForeColor = DrawingColor.DarkRed
        self.chk_delete_other_unmatched.Location = Point(14, 118)
        self.chk_delete_other_unmatched.Size = Size(406, 22)
        self.chk_delete_other_unmatched.Checked = bool(saved_cfg.get("delete_other_unmatched", False))

        grp_params.Controls.Add(lbl_xy)
        grp_params.Controls.Add(self.num_xy)
        grp_params.Controls.Add(self.chk_only_orphaned)
        grp_params.Controls.Add(self.chk_delete_room_unmatched)
        grp_params.Controls.Add(self.chk_delete_other_unmatched)
        self.Controls.Add(grp_params)

        # Buttons
        btn_ok = Button()
        btn_ok.Text = u"Tiếp tục"
        btn_ok.Font = bold_font
        btn_ok.Location = Point(256, 178)
        btn_ok.Size = Size(88, 30)
        btn_ok.DialogResult = DialogResult.OK

        btn_cancel = Button()
        btn_cancel.Text = u"Hủy"
        btn_cancel.Font = base_font
        btn_cancel.Location = Point(352, 178)
        btn_cancel.Size = Size(88, 30)
        btn_cancel.DialogResult = DialogResult.Cancel

        self.AcceptButton = btn_ok
        self.CancelButton = btn_cancel
        self.Controls.Add(btn_ok)
        self.Controls.Add(btn_cancel)

    def get_settings(self):
        xy_mm = int(self.num_xy.Value)
        return {
            "xy_tol_mm": xy_mm,
            "xy_tol_ft": float(xy_mm) * MM_TO_FEET,
            "only_orphaned": bool(self.chk_only_orphaned.Checked),
            "delete_room_unmatched": bool(self.chk_delete_room_unmatched.Checked),
            "delete_other_unmatched": bool(self.chk_delete_other_unmatched.Checked),
        }


def show_finish_confirmation(ind_count, room_count, view_count, settings, allow_repick_tags=False):
    """
    Hộp thoại xác nhận Finish chuẩn Revit TaskDialog.
    Trả về: 'finish', 'repick', hoặc 'cancel'.
    """
    total = ind_count + room_count
    td = TaskDialog(u"Xác nhận Finish - Re-host Link Tags")
    if view_count > 1:
        td.MainInstruction = (
            u"Đã chọn {} thẻ Tag trên {} View (highlight xanh lá RGB 0-255-0): "
            u"{} Tag đối tượng, {} Room Tag."
        ).format(total, view_count, ind_count, room_count)
    else:
        td.MainInstruction = (
            u"Tìm thấy {} thẻ Tag (highlight xanh lá RGB 0-255-0): "
            u"{} Tag đối tượng, {} Room Tag."
        ).format(total, ind_count, room_count)

    notes = [
        u"- Độ sâu tìm kiếm: Tự động theo View Range (Mặt bằng/Trần) hoặc Far Clip (Mặt đứng/Mặt cắt)."
    ]
    if settings["delete_room_unmatched"] and room_count > 0:
        notes.append(u"- Room Tag (?): Tự động XÓA nếu không còn Room tại vị trí trong Link.")
    if settings["delete_other_unmatched"] and ind_count > 0:
        notes.append(u"- Tag khác (?): Tự động XÓA nếu không tìm thấy đối tượng trong bán kính tìm kiếm.")
    if not settings["delete_other_unmatched"] and ind_count > 0:
        notes.append(u"- Tag đối tượng không tìm thấy Host sẽ được GIỮ NGUYÊN.")
    notes.append(u"(Tag đang bị Pin sẽ không bị tự động xóa.)")

    td.MainContent = u"\n".join(notes)

    td.AddCommandLink(
        TaskDialogCommandLinkId.CommandLink1,
        u"Finish - Tiến hành Re-host ngay",
        u"Tự động bắt lại Host trong file Link theo đối tượng thấy rõ hoặc bị cắt ngang qua.",
    )
    if allow_repick_tags:
        td.AddCommandLink(
            TaskDialogCommandLinkId.CommandLink2,
            u"Chọn lọc lại Tag bằng chuột (Window/Click - Ctrl/Shift)",
            u"Chỉ xử lý một số Tag cụ thể trong View hiện hành thay vì tất cả.",
        )
        td.AddCommandLink(
            TaskDialogCommandLinkId.CommandLink3,
            u"Hủy (Cancel)",
            u"Gỡ bỏ highlight xanh lá và thoát lệnh không thay đổi mô hình.",
        )
    else:
        td.AddCommandLink(
            TaskDialogCommandLinkId.CommandLink2,
            u"Hủy (Cancel)",
            u"Gỡ bỏ highlight xanh lá và thoát lệnh không thay đổi mô hình.",
        )

    res = td.Show()
    if res == TaskDialogResult.CommandLink1:
        return "finish"
    if allow_repick_tags and res == TaskDialogResult.CommandLink2:
        return "repick"
    return "cancel"


def get_sorted_levels():
    """Lấy danh sách Level trong file Host đã sắp xếp theo cao độ tăng dần."""
    levels = (
        FilteredElementCollector(doc)
        .OfClass(Level)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    return sorted(levels, key=lambda lv: lv.Elevation)


def resolve_plan_plane_z(view_plan, view_range, plane, sorted_levels):
    """
    Tính cao độ Z tuyệt đối (Host) của một mặt phẳng trong View Range.
    Trả về float (Z feet) hoặc None nếu là Unlimited.
    """
    try:
        lvl_id = view_range.GetLevelId(plane)
        offset = view_range.GetOffset(plane)
    except Exception:
        return None

    if lvl_id == PlanViewRange.Unlimited:
        return None

    gen_level = None
    try:
        gen_level = view_plan.GenLevel
    except Exception:
        gen_level = None

    if lvl_id == PlanViewRange.Current or lvl_id == ElementId.InvalidElementId:
        if gen_level is not None:
            return gen_level.Elevation + offset
        return None

    if lvl_id == PlanViewRange.LevelAbove:
        if gen_level is not None and sorted_levels:
            for lv in sorted_levels:
                if lv.Elevation > gen_level.Elevation + 1e-4:
                    return lv.Elevation + offset
        return None

    if lvl_id == PlanViewRange.LevelBelow:
        if gen_level is not None and sorted_levels:
            for lv in reversed(sorted_levels):
                if lv.Elevation < gen_level.Elevation - 1e-4:
                    return lv.Elevation + offset
        return None

    lvl = doc.GetElement(lvl_id)
    if isinstance(lvl, Level):
        return lvl.Elevation + offset
    if gen_level is not None:
        return gen_level.Elevation + offset
    return None


def compute_view_depth_profile(view, sorted_levels):
    """
    Tự động phân tích khoảng độ sâu hiển thị của View theo:
    - View Range (Mặt bằng FloorPlan/EngineeringPlan/AreaPlan, Mặt trần CeilingPlan)
    - Far Clip & CropBox (Mặt cắt Section, Mặt đứng Elevation, Detail)
    - Section Box / mặc định (3D)

    Hệ trục gaze:
      cut_origin_host: điểm chuẩn nằm trên mặt phẳng cắt (Cut Plane / Front Plane)
      gaze_dir_host  : vector đơn vị hướng TỪ mắt người nhìn ĐI VÀO mô hình (-ViewDirection)
      gaze_min_ft    : giới hạn gần (<= 0; ở Floor Plan có thể âm tới Top Clip cho cửa sổ/tủ treo)
      gaze_max_ft    : giới hạn xa (>= 0; View Depth hoặc Far Clip Offset)
      cut_z_host     : cao độ Z của Cut Plane (chỉ dùng cho ViewPlan, ngược lại None)
      is_plan        : True nếu là ViewPlan
    """
    vtype = view.ViewType

    # 1. CÁC VIEW MẶT BẰNG & MẶT TRẦN (ViewPlan)
    if isinstance(view, ViewPlan):
        is_rcp = (vtype == ViewType.CeilingPlan)
        gaze_dir = XYZ(0.0, 0.0, 1.0) if is_rcp else XYZ(0.0, 0.0, -1.0)

        vr = None
        try:
            vr = view.GetViewRange()
        except Exception:
            vr = None

        gen_elev = view.GenLevel.Elevation if view.GenLevel is not None else 0.0
        cut_z = resolve_plan_plane_z(view, vr, PlanViewPlane.CutPlane, sorted_levels) if vr else None
        if cut_z is None:
            cut_z = gen_elev + (4.0 if not is_rcp else 7.5)

        top_z = resolve_plan_plane_z(view, vr, PlanViewPlane.TopClipPlane, sorted_levels) if vr else None
        bot_z = resolve_plan_plane_z(view, vr, PlanViewPlane.BottomClipPlane, sorted_levels) if vr else None
        dep_z = resolve_plan_plane_z(view, vr, PlanViewPlane.ViewDepthPlane, sorted_levels) if vr else None

        if is_rcp:
            # Mặt trần nhìn LÊN từ CutPlane tới TopClip / ViewDepth
            far_candidates = [z for z in (top_z, dep_z) if z is not None]
            if not far_candidates:
                gaze_max = UNLIMITED_DEPTH_FT
            else:
                gaze_max = max(0.5, max(far_candidates) - cut_z)
            gaze_min = -CUT_PLANE_EPS_FT
        else:
            # Mặt bằng nhìn XUỐNG từ CutPlane tới Bottom / ViewDepth, có thể thấy 1 phần lên tới TopClip
            if dep_z is None and bot_z is None:
                gaze_max = UNLIMITED_DEPTH_FT
            else:
                low_candidates = [z for z in (bot_z, dep_z) if z is not None]
                gaze_max = max(0.5, cut_z - min(low_candidates))
            if top_z is not None and top_z > cut_z:
                # Cho phép tìm cả đối tượng treo/cửa sổ cao nằm giữa CutPlane và TopClip
                gaze_min = -(top_z - cut_z)
            else:
                gaze_min = -CUT_PLANE_EPS_FT

        return {
            "is_plan": True,
            "is_rcp": is_rcp,
            "cut_origin_host": XYZ(0.0, 0.0, cut_z),
            "gaze_dir_host": gaze_dir,
            "gaze_min_ft": gaze_min,
            "gaze_max_ft": gaze_max,
            "cut_z_host": cut_z,
        }

    # 2. CÁC VIEW MẶT ĐỨNG, MẶT CẮT, CHI TIẾT (ViewSection: Elevation, Section, Detail)
    view_dir = view.ViewDirection
    if view_dir is None or view_dir.IsZeroLength():
        view_dir = XYZ.BasisZ
    else:
        view_dir = view_dir.Normalize()
    gaze_dir = view_dir.Negate()

    cut_origin = view.Origin
    crop_depth = None
    try:
        cb = view.CropBox
        if cb is not None and cb.Transform is not None:
            # Trong hệ tọa độ CropBox: Z = Max.Z là mặt phẳng cắt trước, Z = Min.Z là Far Clip
            cut_origin = cb.Transform.OfPoint(XYZ(0.0, 0.0, cb.Max.Z))
            d_cb = cb.Max.Z - cb.Min.Z
            if d_cb > 1e-3:
                crop_depth = d_cb
    except Exception:
        pass

    far_clip_active = False
    far_clip_offset = None
    try:
        p_clip = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING)
        if p_clip is not None:
            far_clip_active = (p_clip.AsInteger() != 0)
        p_off = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
        if p_off is not None:
            val = p_off.AsDouble()
            if val > 1e-4:
                far_clip_offset = val
    except Exception:
        pass

    if isinstance(view, View3D):
        gaze_min = -UNLIMITED_DEPTH_FT
        gaze_max = UNLIMITED_DEPTH_FT
    elif far_clip_active and far_clip_offset is not None:
        gaze_min = -CUT_PLANE_EPS_FT
        gaze_max = far_clip_offset + CUT_PLANE_EPS_FT
    elif far_clip_active and crop_depth is not None:
        gaze_min = -CUT_PLANE_EPS_FT
        gaze_max = crop_depth + CUT_PLANE_EPS_FT
    else:
        # Không bật Far Clip (No Clip): tìm từ mặt phẳng cắt tiến sâu vào mô hình
        gaze_min = -CUT_PLANE_EPS_FT
        gaze_max = max(crop_depth or 0.0, UNLIMITED_DEPTH_FT)

    return {
        "is_plan": False,
        "is_rcp": False,
        "cut_origin_host": cut_origin,
        "gaze_dir_host": gaze_dir,
        "gaze_min_ft": gaze_min,
        "gaze_max_ft": gaze_max,
        "cut_z_host": None,
    }


def get_target_model_bic(tag):
    """Xác định BuiltInCategory của đối tượng gốc từ Category của IndependentTag."""
    if not tag.Category:
        return None
    tag_cat_val = get_id_val(tag.Category.Id)
    return TAG_CAT_ID_TO_MODEL_BIC.get(tag_cat_val, None)


def has_elbow_safe(tag, ref):
    """Kiểm tra tồn tại khuỷu đường gióng tương thích mọi bản Revit 2022-2024."""
    if hasattr(tag, "HasLeaderElbow"):
        return tag.HasLeaderElbow(ref)
    if hasattr(tag, "HasElbow"):
        return tag.HasElbow(ref)
    return False


def extract_tag_geometry_info(tag):
    """
    Trích xuất tọa độ đầu mũi tên (LeaderEnd), khuỷu (Elbow) và TagHeadPosition cho IndependentTag.
    Tự động xử lý an toàn cả LeaderEndCondition.Attached bằng SubTransaction tạm.
    """
    head_pos = tag.TagHeadPosition
    has_leader = tag.HasLeader
    end_condition = tag.LeaderEndCondition
    leader_end = None
    elbow_pos = None

    if has_leader:
        try:
            refs = list(tag.GetTaggedReferences())
        except Exception:
            refs = []

        if refs:
            old_ref = refs[0]
            try:
                if has_elbow_safe(tag, old_ref):
                    elbow_pos = tag.GetLeaderElbow(old_ref)
            except Exception:
                elbow_pos = None

            if end_condition == LeaderEndCondition.Free:
                try:
                    leader_end = tag.GetLeaderEnd(old_ref)
                except Exception:
                    leader_end = None
            else:
                st = SubTransaction(doc)
                try:
                    st.Start()
                    tag.LeaderEndCondition = LeaderEndCondition.Free
                    doc.Regenerate()
                    leader_end = tag.GetLeaderEnd(old_ref)
                except Exception:
                    leader_end = None
                finally:
                    if st.HasStarted():
                        st.RollBack()

    search_pt = leader_end if leader_end is not None else head_pos
    return search_pt, head_pos, leader_end, elbow_pos, has_leader, end_condition


def extract_room_tag_geometry_info(room_tag):
    """Trích xuất vị trí đầu tag, đầu mũi tên và khuỷu cho RoomTag (SpatialElementTag)."""
    head_pos = None
    try:
        head_pos = room_tag.TagHeadPosition
    except Exception:
        head_pos = None

    if head_pos is None:
        loc = room_tag.Location
        if isinstance(loc, LocationPoint):
            head_pos = loc.Point

    has_leader = False
    leader_end = None
    elbow_pos = None

    try:
        has_leader = bool(room_tag.HasLeader)
    except Exception:
        has_leader = False

    if has_leader:
        try:
            leader_end = room_tag.LeaderEnd
        except Exception:
            leader_end = None
        try:
            if room_tag.HasElbow:
                elbow_pos = room_tag.LeaderElbow
        except Exception:
            elbow_pos = None

    search_pt = leader_end if leader_end is not None else head_pos
    return search_pt, head_pos, leader_end, elbow_pos, has_leader


def find_room_in_links(search_pt_host, owner_view, depth_profile, link_data_list):
    """
    Dò Room trong file Revit Link bằng GetRoomAtPoint:
    - Mặt bằng / Mặt trần: ưu tiên cao độ CutPlane trong View Range, sau đó GenLevel + offset chuẩn.
    - Mặt đứng / Mặt cắt: bắn tia theo hướng nhìn từ mặt cắt tới Far Clip để lấy Room gần mặt cắt nhất.
    """
    if search_pt_host is None:
        return None

    probe_pts_host = []

    if depth_profile["is_plan"]:
        base_zs = []
        if depth_profile["cut_z_host"] is not None:
            base_zs.append(depth_profile["cut_z_host"])
        base_zs.append(search_pt_host.Z)
        try:
            if owner_view.GenLevel is not None:
                base_zs.append(owner_view.GenLevel.Elevation)
        except Exception:
            pass

        z_offsets = (0.0, 1.0, 3.28084, 5.0, -0.5)
        seen_z = []
        for bz in base_zs:
            for dz in z_offsets:
                z_val = bz + dz
                if all(abs(z_val - sz) > 1e-3 for sz in seen_z):
                    seen_z.append(z_val)
                    probe_pts_host.append(XYZ(search_pt_host.X, search_pt_host.Y, z_val))
    else:
        # Mặt đứng / Mặt cắt: chiếu search_pt về mặt cắt rồi dò dọc theo gaze_dir tới Far Clip
        cut_origin = depth_profile["cut_origin_host"]
        gaze_dir = depth_profile["gaze_dir_host"]
        cur_gaze = search_pt_host.Subtract(cut_origin).DotProduct(gaze_dir)
        pt_on_cut = search_pt_host.Subtract(gaze_dir.Multiply(cur_gaze))

        max_d = min(depth_profile["gaze_max_ft"], 50.0)
        # Bước dò mịn ở gần mặt cắt rồi thưa dần tới Far Clip
        steps = [0.0, 0.25, 0.65, 1.3, 2.5, 4.0, 6.0, 9.0, 13.0, 18.0, 25.0, 35.0, 45.0]
        if 0.0 <= cur_gaze <= max_d:
            probe_pts_host.append(search_pt_host)
        for d in steps:
            if d <= max_d + 0.05:
                probe_pts_host.append(pt_on_cut.Add(gaze_dir.Multiply(d)))

    for link_inst, link_doc, inv_tf in link_data_list:
        for pt_h in probe_pts_host:
            pt_link = inv_tf.OfPoint(pt_h)
            try:
                room = link_doc.GetRoomAtPoint(pt_link)
                if room is not None and room.Area > 1e-6:
                    return (link_inst, room)
            except Exception:
                pass

        # Dự phòng theo từng Phase của file Link
        try:
            phases = list(link_doc.Phases)
            phases.reverse()
        except Exception:
            phases = []

        for phase in phases:
            for pt_h in probe_pts_host:
                pt_link = inv_tf.OfPoint(pt_h)
                try:
                    room = link_doc.GetRoomAtPoint(pt_link, phase)
                    if room is not None and room.Area > 1e-6:
                        return (link_inst, room)
                except Exception:
                    pass

    return None


def collect_solids(geom_elem):
    """Thu thập toàn bộ Solid có thể tích dương (đã bung GeometryInstance)."""
    solids = []
    if geom_elem is None:
        return solids
    for gobj in geom_elem:
        if isinstance(gobj, Solid):
            if gobj.Volume > 1e-9 and gobj.Faces.Size > 0:
                solids.append(gobj)
        elif isinstance(gobj, GeometryInstance):
            try:
                inst_geom = gobj.GetInstanceGeometry()
                solids.extend(collect_solids(inst_geom))
            except Exception:
                pass
    return solids


def calc_plane_and_gaze(pt_on_cut, gaze_dir_unit, target_pt):
    """
    Tính:
      - plane_dist: khoảng cách vuông góc trong mặt phẳng View (từ tia nhìn đi qua đầu mũi tên)
      - gaze_coord: tọa độ sâu tính từ Cut Plane dọc theo hướng nhìn vào mô hình (>0: phía trước mắt, <0: phía sau)
    """
    vec = target_pt.Subtract(pt_on_cut)
    gaze_coord = vec.DotProduct(gaze_dir_unit)
    in_plane_vec = vec.Subtract(gaze_dir_unit.Multiply(gaze_coord))
    return in_plane_vec.GetLength(), gaze_coord


def evaluate_gaze_visibility(gaze_start, gaze_end, gaze_min_ft, gaze_max_ft):
    """
    Đánh giá mức độ "thấy rõ hoặc bị cắt ngang qua" dọc theo độ sâu View Range / Far Clip.
    Trả về điểm ưu tiên độ sâu (càng nhỏ càng ưu tiên) hoặc None nếu ngoài vùng nhìn thấy:
      - Bị cắt ngang qua Cut Plane (gaze = 0 nằm trong đoạn [lo, hi]): trả về 0.0 (ưu tiên tuyệt đối!)
      - Thấy rõ trong vùng [0, gaze_max_ft]: trả về lo (đối tượng gần người nhìn nhất, không bị che khuất)
      - Nằm phía trên Cut Plane trong khoảng [gaze_min_ft, 0) (ví dụ cửa sổ cao trên Mặt bằng):
        trả về abs(hi) + 1.0 (ưu tiên thấp hơn đối tượng bị cắt/bên dưới nhưng vẫn bắt được)
    """
    lo = min(gaze_start, gaze_end)
    hi = max(gaze_start, gaze_end)

    # Nằm hoàn toàn ngoài khoảng View Range / Far Clip
    if hi < gaze_min_ft - CUT_PLANE_EPS_FT or lo > gaze_max_ft + CUT_PLANE_EPS_FT:
        return None

    # Bị mặt phẳng cắt cắt ngang qua!
    if lo <= CUT_PLANE_EPS_FT and hi >= -CUT_PLANE_EPS_FT:
        return 0.0

    # Nằm phía trước mặt cắt (trong vùng nhìn rõ tới Far Clip / View Depth)
    if lo > CUT_PLANE_EPS_FT:
        return lo

    # Nằm trong vùng Overhead (giữa CutPlane và TopClip trên Floor Plan)
    return abs(hi) + 1.0


def score_element_in_view(elem, pt_on_cut_link, gaze_dir_link, gaze_min_ft, gaze_max_ft, xy_tol_ft, geom_opt):
    """
    Chấm điểm đối tượng trong file Link dựa trên:
    1. Tia nhìn dọc theo gaze_dir từ gaze_min tới gaze_max xuyên trực tiếp qua Solid (plane_dist = 0).
       -> Ưu tiên tuyệt đối đối tượng bị cắt ngang qua Cut Plane (vis_depth = 0),
          kế tiếp là đối tượng nằm ở lớp ngoài cùng gần mắt nhìn nhất (tránh chọn nhầm tường/cửa phía sau).
    2. Nếu đầu mũi tên hơi lệch biên đối tượng (trong bán kính xy_tol_ft):
       chiếu lên Face của Solid / LocationCurve / điểm gần nhất trên BoundingBox (clamped),
       kiểm tra nằm trong [gaze_min_ft, gaze_max_ft].
    """
    best_plane = float("inf")
    best_vis_depth = float("inf")

    try:
        geom = elem.get_Geometry(geom_opt)
        solids = collect_solids(geom)
    except Exception:
        solids = []

    if solids:
        p_start = pt_on_cut_link.Add(gaze_dir_link.Multiply(gaze_min_ft - CUT_PLANE_EPS_FT))
        p_end = pt_on_cut_link.Add(gaze_dir_link.Multiply(gaze_max_ft + CUT_PLANE_EPS_FT))
        ray = None
        try:
            if p_start.DistanceTo(p_end) > 1e-4:
                ray = Line.CreateBound(p_start, p_end)
        except Exception:
            ray = None

        sci_opts = SolidCurveIntersectionOptions()
        direct_hit = False

        for solid in solids:
            # 1a. Tia nhìn xuyên trực tiếp qua Solid trong khoảng View Range / Far Clip
            if ray is not None:
                try:
                    inter = solid.IntersectWithCurve(ray, sci_opts)
                    if inter is not None and inter.SegmentCount > 0:
                        for idx in range(inter.SegmentCount):
                            seg = inter.GetCurveSegment(idx)
                            _, g0 = calc_plane_and_gaze(pt_on_cut_link, gaze_dir_link, seg.GetEndPoint(0))
                            _, g1 = calc_plane_and_gaze(pt_on_cut_link, gaze_dir_link, seg.GetEndPoint(1))
                            vis_d = evaluate_gaze_visibility(g0, g1, gaze_min_ft, gaze_max_ft)
                            if vis_d is not None:
                                direct_hit = True
                                if vis_d < best_vis_depth:
                                    best_plane = 0.0
                                    best_vis_depth = vis_d
                except Exception:
                    pass

            # 1b. Nếu chưa trúng trực tiếp, tìm khoảng cách tới các Face nằm trong khoảng sâu nhìn thấy
            if not direct_hit:
                # Dùng điểm tham chiếu ở mặt cắt và điểm giữa vùng nhìn để chiếu lên Face
                sample_gaze = 0.0
                pt_probe = pt_on_cut_link.Add(gaze_dir_link.Multiply(sample_gaze))
                for face in solid.Faces:
                    try:
                        proj = face.Project(pt_probe)
                        if proj is not None:
                            p_dist, g_val = calc_plane_and_gaze(
                                pt_on_cut_link, gaze_dir_link, proj.XYZPoint
                            )
                            if p_dist > xy_tol_ft:
                                continue
                            vis_d = evaluate_gaze_visibility(g_val, g_val, gaze_min_ft, gaze_max_ft)
                            if vis_d is None:
                                continue
                            if p_dist < best_plane - 1e-4 or (
                                abs(p_dist - best_plane) <= 1e-4 and vis_d < best_vis_depth
                            ):
                                best_plane = p_dist
                                best_vis_depth = vis_d
                    except Exception:
                        pass

    # 2. Kiểm tra LocationCurve / LocationPoint (Tường, Dầm, Ống, Cửa, Thiết bị) nếu chưa direct hit
    if best_plane > 1e-4:
        loc = elem.Location
        if isinstance(loc, LocationCurve) and loc.Curve is not None:
            try:
                proj = loc.Curve.Project(pt_on_cut_link)
                if proj is not None:
                    p_dist, g_val = calc_plane_and_gaze(
                        pt_on_cut_link, gaze_dir_link, proj.XYZPoint
                    )
                    vis_d = evaluate_gaze_visibility(g_val, g_val, gaze_min_ft, gaze_max_ft)
                    if p_dist <= xy_tol_ft and vis_d is not None:
                        if p_dist < best_plane - 1e-4 or (
                            abs(p_dist - best_plane) <= 1e-4 and vis_d < best_vis_depth
                        ):
                            best_plane = p_dist
                            best_vis_depth = vis_d
            except Exception:
                pass
        elif isinstance(loc, LocationPoint) and loc.Point is not None:
            p_dist, g_val = calc_plane_and_gaze(pt_on_cut_link, gaze_dir_link, loc.Point)
            vis_d = evaluate_gaze_visibility(g_val, g_val, gaze_min_ft, gaze_max_ft)
            if p_dist <= xy_tol_ft and vis_d is not None:
                if p_dist < best_plane - 1e-4 or (
                    abs(p_dist - best_plane) <= 1e-4 and vis_d < best_vis_depth
                ):
                    best_plane = p_dist
                    best_vis_depth = vis_d

    # 3. Dự phòng cuối: kiểm tra BoundingBox (clamped, không dùng tâm BB)
    if best_plane == float("inf"):
        bb = elem.get_BoundingBox(None)
        if bb is None:
            return None
        # Chiếu 8 đỉnh BoundingBox lên trục gaze để kiểm tra khoảng độ sâu thực của đối tượng
        corners = [
            XYZ(x, y, z)
            for x in (bb.Min.X, bb.Max.X)
            for y in (bb.Min.Y, bb.Max.Y)
            for z in (bb.Min.Z, bb.Max.Z)
        ]
        g_vals = [c.Subtract(pt_on_cut_link).DotProduct(gaze_dir_link) for c in corners]
        vis_d = evaluate_gaze_visibility(min(g_vals), max(g_vals), gaze_min_ft, gaze_max_ft)
        if vis_d is None:
            return None

        # Tính điểm gần nhất trên BoundingBox tới điểm nằm trên tia nhìn ở độ sâu khớp
        g_ref = max(min(g_vals), min(0.0, max(g_vals)))
        probe_on_ray = pt_on_cut_link.Add(gaze_dir_link.Multiply(g_ref))
        cx = max(bb.Min.X, min(probe_on_ray.X, bb.Max.X))
        cy = max(bb.Min.Y, min(probe_on_ray.Y, bb.Max.Y))
        cz = max(bb.Min.Z, min(probe_on_ray.Z, bb.Max.Z))
        p_dist, _ = calc_plane_and_gaze(pt_on_cut_link, gaze_dir_link, XYZ(cx, cy, cz))
        if p_dist > xy_tol_ft:
            return None
        best_plane = p_dist
        best_vis_depth = vis_d

    if best_plane > xy_tol_ft or best_vis_depth == float("inf"):
        return None

    # Ưu tiên mạnh khoảng cách mặt phẳng (trúng trực tiếp = 0),
    # khi cùng trúng trực tiếp (plane=0) thì đối tượng bị cắt (vis_depth=0) hoặc gần mắt nhất thắng!
    score = best_plane * 20.0 + best_vis_depth
    return (score, best_plane, best_vis_depth)


def find_best_link_element(search_pt_host, depth_profile, target_bic, link_data_list, xy_tol_ft, geom_opt):
    """Tìm đối tượng khớp chính xác nhất trong tất cả Revit Link dựa trên View Range / Far Clip."""
    best_match = None
    best_score = float("inf")

    cut_origin_host = depth_profile["cut_origin_host"]
    gaze_dir_host = depth_profile["gaze_dir_host"]
    gaze_min_ft = depth_profile["gaze_min_ft"]
    gaze_max_ft = depth_profile["gaze_max_ft"]

    # Chiếu đầu mũi tên về đúng mặt phẳng cắt (Cut Plane) của View trong tọa độ Host
    cur_gaze = search_pt_host.Subtract(cut_origin_host).DotProduct(gaze_dir_host)
    pt_on_cut_host = search_pt_host.Subtract(gaze_dir_host.Multiply(cur_gaze))

    # Tạo 2 điểm đầu - cuối của đoạn tia nhìn trong vùng hiển thị để dựng hộp Outline lọc nhanh
    p_near_host = pt_on_cut_host.Add(gaze_dir_host.Multiply(gaze_min_ft - CUT_PLANE_EPS_FT))
    p_far_host = pt_on_cut_host.Add(gaze_dir_host.Multiply(gaze_max_ft + CUT_PLANE_EPS_FT))
    pad_vec = XYZ(xy_tol_ft, xy_tol_ft, xy_tol_ft)

    for link_inst, link_doc, inv_tf in link_data_list:
        pt_on_cut_link = inv_tf.OfPoint(pt_on_cut_host)
        gaze_dir_link = inv_tf.OfVector(gaze_dir_host)
        if gaze_dir_link.IsZeroLength():
            gaze_dir_link = XYZ(0.0, 0.0, -1.0)
        else:
            gaze_dir_link = gaze_dir_link.Normalize()

        p_near_link = inv_tf.OfPoint(p_near_host)
        p_far_link = inv_tf.OfPoint(p_far_host)

        min_pt = XYZ(
            min(p_near_link.X, p_far_link.X) - pad_vec.X,
            min(p_near_link.Y, p_far_link.Y) - pad_vec.Y,
            min(p_near_link.Z, p_far_link.Z) - pad_vec.Z,
        )
        max_pt = XYZ(
            max(p_near_link.X, p_far_link.X) + pad_vec.X,
            max(p_near_link.Y, p_far_link.Y) + pad_vec.Y,
            max(p_near_link.Z, p_far_link.Z) + pad_vec.Z,
        )

        outline = Outline(min_pt, max_pt)
        bb_filter = BoundingBoxIntersectsFilter(outline)

        collector = FilteredElementCollector(link_doc).WhereElementIsNotElementType()
        if target_bic is not None:
            collector = collector.OfCategory(target_bic)
        candidates = collector.WherePasses(bb_filter).ToElements()

        for elem in candidates:
            if elem.Category is None:
                continue
            res = score_element_in_view(
                elem,
                pt_on_cut_link,
                gaze_dir_link,
                gaze_min_ft,
                gaze_max_ft,
                xy_tol_ft,
                geom_opt,
            )
            if res is None:
                continue
            if res[0] < best_score:
                best_score = res[0]
                best_match = (link_inst, elem)

    return best_match


def apply_green_highlight_map(view_tags_map):
    """
    Tô màu xanh lá RGB(0, 255, 0) cho toàn bộ Tag trong từng View.
    view_tags_map: dict {view_id_val: (view, [tags])}
    Trả về saved_map: dict {view_id_val: (view, {tag_eid: orig_ogs})}
    """
    saved_map = {}
    ogs = OverrideGraphicSettings()
    green = Color(0, 255, 0)
    ogs.SetProjectionLineColor(green)
    ogs.SetCutLineColor(green)

    for vid_val, (view, tags) in view_tags_map.items():
        per_view = {}
        for t in tags:
            try:
                per_view[t.Id] = view.GetElementOverrides(t.Id)
                view.SetElementOverrides(t.Id, ogs)
            except Exception:
                pass
        if per_view:
            saved_map[vid_val] = (view, per_view)
    return saved_map


def restore_overrides_map(saved_map):
    """Khôi phục hiển thị gốc của các Tag trên tất cả các View đã highlight."""
    if not saved_map:
        return
    for _, (view, per_view) in saved_map.items():
        if view is None:
            continue
        for eid, orig_ogs in per_view.items():
            try:
                if doc.GetElement(eid) is not None:
                    view.SetElementOverrides(eid, orig_ogs)
            except Exception:
                pass


def collect_tags_in_view(view, only_orphaned=True):
    """Gom đồng thời cả IndependentTag và RoomTag trong một View cụ thể."""
    ind_tags = list(
        FilteredElementCollector(doc, view.Id)
        .OfClass(IndependentTag)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    room_tags = [
        t
        for t in FilteredElementCollector(doc, view.Id)
        .OfClass(SpatialElementTag)
        .WhereElementIsNotElementType()
        .ToElements()
        if isinstance(t, RoomTag)
    ]

    combined = ind_tags + room_tags
    if only_orphaned:
        res = []
        for t in combined:
            try:
                if t.IsOrphaned:
                    res.append(t)
            except Exception:
                pass
        return res
    return combined


def get_preselected_elements():
    """Lấy danh sách đối tượng người dùng đã chọn sẵn trước khi bấm chạy tool."""
    try:
        sel_ids = list(uidoc.Selection.GetElementIds())
        return [doc.GetElement(eid) for eid in sel_ids if doc.GetElement(eid) is not None]
    except Exception:
        return []


def collect_targets_for_sheet(sheet, settings, preselected):
    """
    Khi đang ở trên Sheet:
    - Highlight xanh lá toàn bộ Tag lỗi bên trong các View đặt trên Sheet để dễ nhận diện.
    - Nếu người dùng đã chọn sẵn Viewport thì dùng luôn, ngược lại cho quét chọn Viewport (Ctrl/Shift -> Finish).
    Trả về (selected_view_tags_map, pre_saved_overrides).
    """
    # Lấy toàn bộ Viewport hợp lệ trên Sheet
    vp_ids = list(sheet.GetAllViewports())
    all_sheet_views_map = {}
    for vpid in vp_ids:
        vp = doc.GetElement(vpid)
        if not isinstance(vp, Viewport):
            continue
        v = doc.GetElement(vp.ViewId)
        if v is None or v.IsTemplate:
            continue
        tags_in_v = collect_tags_in_view(v, only_orphaned=settings["only_orphaned"])
        if tags_in_v:
            all_sheet_views_map[get_id_val(v.Id)] = (v, tags_in_v)

    if not all_sheet_views_map:
        forms.alert(
            u"Không tìm thấy Tag hoặc Room Tag bị dấu hỏi (?) nào trong các View đặt trên Sheet này.",
            exitscript=False,
        )
        return {}, {}

    # Kiểm tra người dùng có chọn sẵn Viewport trước khi chạy không
    pre_vps = [el for el in preselected if isinstance(el, Viewport)]
    pre_saved_overrides = {}

    if pre_vps:
        chosen_vps = pre_vps
    else:
        # Highlight sơ bộ toàn bộ Tag lỗi trên Sheet bằng màu xanh lá RGB(0,255,0) để dễ nhìn khi quét View
        t_pre = Transaction(doc, "Pre-highlight Orphaned Tags on Sheet")
        t_pre.Start()
        pre_saved_overrides = apply_green_highlight_map(all_sheet_views_map)
        t_pre.Commit()
        uidoc.RefreshActiveView()

        prompt = (
            u"Quét vùng hoặc Click chọn các VIEW (Viewport) trên Sheet muốn xử lý "
            u"[Ctrl: Thêm | Shift: Bỏ chọn] -> Nhấn Finish trên thanh Options Bar"
        )
        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.Element,
                ViewportSelectionFilter(),
                prompt,
            )
        except OperationCanceledException:
            return {}, pre_saved_overrides

        chosen_vps = []
        for r in refs:
            el = doc.GetElement(r.ElementId)
            if isinstance(el, Viewport):
                chosen_vps.append(el)

    selected_map = {}
    for vp in chosen_vps:
        v = doc.GetElement(vp.ViewId)
        if v is None:
            continue
        vid_val = get_id_val(v.Id)
        if vid_val in all_sheet_views_map:
            selected_map[vid_val] = all_sheet_views_map[vid_val]

    return selected_map, pre_saved_overrides


def collect_targets_for_active_view(view, settings, preselected):
    """
    Khi đang ở trong View thường (Mặt bằng, Mặt trần, Mặt đứng, Mặt cắt, 3D...):
    - Nếu người dùng đã chọn sẵn Tag phù hợp trước khi chạy thì dùng đúng các Tag đó.
    - Ngược lại tự hiểu lấy toàn bộ Tag phù hợp trong View hiện hành.
    """
    pre_tags = []
    for el in preselected:
        if is_supported_tag(el):
            if settings["only_orphaned"]:
                try:
                    if el.IsOrphaned:
                        pre_tags.append(el)
                except Exception:
                    pass
            else:
                pre_tags.append(el)

    if pre_tags:
        return {get_id_val(view.Id): (view, pre_tags)}

    tags_in_view = collect_tags_in_view(view, only_orphaned=settings["only_orphaned"])
    if not tags_in_view:
        return {}
    return {get_id_val(view.Id): (view, tags_in_view)}


def delete_old_tag_safely(old_tag, new_tag=None):
    """Xóa Tag cũ an toàn (tự mở ghim Pin nếu cần và ghim lại cho Tag mới)."""
    was_pinned = False
    try:
        was_pinned = bool(old_tag.Pinned)
    except Exception:
        was_pinned = False

    if was_pinned:
        old_tag.Pinned = False
    doc.Delete(old_tag.Id)
    if was_pinned and new_tag is not None:
        try:
            new_tag.Pinned = True
        except Exception:
            pass


def process_room_tag(room_tag, owner_view, depth_profile, link_data_list, settings):
    """
    Xử lý riêng cho RoomTag (hỗ trợ cả Mặt bằng lẫn Mặt đứng / Mặt cắt):
    - Dò Room trong file Link bằng GetRoomAtPoint.
    - Tìm thấy: tạo RoomTag mới giữ nguyên Type, vị trí và đường gióng, xóa Tag cũ.
    - Không tìm thấy: tự động xóa nếu bật tùy chọn và thỏa mãn an toàn (IsOrphaned, không Pin).
    """
    search_pt, head_pos, leader_end, elbow_pos, has_leader = extract_room_tag_geometry_info(room_tag)
    match = find_room_in_links(search_pt, owner_view, depth_profile, link_data_list)

    if match is None:
        is_orphaned = False
        try:
            is_orphaned = bool(room_tag.IsOrphaned)
        except Exception:
            is_orphaned = False

        if settings["delete_room_unmatched"] and is_orphaned:
            if room_tag.Pinned:
                return ("failed", room_tag.Id, u"[RoomTag] Không thấy Room nhưng Tag đang bị Pin")
            try:
                doc.Delete(room_tag.Id)
                return ("deleted", None, None)
            except Exception:
                return ("failed", room_tag.Id, u"[RoomTag] Không thể xóa (Workset/quyền sở hữu)")
        return ("failed", room_tag.Id, u"[RoomTag] Không tìm thấy Room tại vị trí trong file Link")

    link_inst, linked_room = match
    if head_pos is None:
        head_pos = search_pt

    try:
        link_elem_id = LinkElementId(link_inst.Id, linked_room.Id)
        if depth_profile["is_plan"]:
            uv_pt = UV(head_pos.X, head_pos.Y)
        else:
            rel = head_pos.Subtract(owner_view.Origin)
            u_val = rel.DotProduct(owner_view.RightDirection)
            v_val = rel.DotProduct(owner_view.UpDirection)
            uv_pt = UV(u_val, v_val)

        new_tag = doc.Create.NewRoomTag(link_elem_id, uv_pt, owner_view.Id)
        if new_tag is None or not new_tag.IsValidObject:
            return ("failed", room_tag.Id, u"[RoomTag] Revit từ chối tạo RoomTag mới trên Link")

        # Khôi phục đúng RoomTagType
        old_type_id = room_tag.GetTypeId()
        if old_type_id != ElementId.InvalidElementId and new_tag.GetTypeId() != old_type_id:
            try:
                new_tag.ChangeTypeId(old_type_id)
            except Exception:
                pass

        # Khôi phục đường gióng (Leader / Elbow) và vị trí đầu Tag
        try:
            new_tag.HasLeader = has_leader
            if has_leader:
                if leader_end is not None:
                    try:
                        new_tag.LeaderEnd = leader_end
                    except Exception:
                        pass
                if elbow_pos is not None:
                    try:
                        new_tag.LeaderElbow = elbow_pos
                    except Exception:
                        pass
            new_tag.TagHeadPosition = head_pos
        except Exception:
            pass

        delete_old_tag_safely(room_tag, new_tag)
        return ("rehosted", new_tag, None)
    except Exception:
        return ("failed", room_tag.Id, u"[RoomTag] Lỗi API khi tạo lại RoomTag từ Link")


def process_independent_tag(tag, owner_view, depth_profile, link_data_list, settings, geom_opt):
    """Xử lý cho IndependentTag trên mọi loại View (Mặt bằng, Trần, Mặt đứng, Mặt cắt, 3D)."""
    search_pt, head_pos, leader_end, elbow_pos, has_leader, end_condition = (
        extract_tag_geometry_info(tag)
    )
    target_bic = get_target_model_bic(tag)

    match = find_best_link_element(
        search_pt,
        depth_profile,
        target_bic,
        link_data_list,
        settings["xy_tol_ft"],
        geom_opt,
    )

    if match is None:
        if settings["delete_other_unmatched"] and tag.IsOrphaned:
            if tag.Pinned:
                return ("failed", tag.Id, u"Không thấy đối tượng nhưng Tag đang bị Pin")
            try:
                doc.Delete(tag.Id)
                return ("deleted", None, None)
            except Exception:
                return ("failed", tag.Id, u"Không thể xóa (Workset/quyền sở hữu)")
        return ("failed", tag.Id, u"Không tìm thấy đối tượng phù hợp trong View Range / Far Clip")

    link_inst, linked_elem = match
    try:
        link_ref = Reference(linked_elem).CreateLinkReference(link_inst)
        new_tag = IndependentTag.Create(
            doc,
            tag.GetTypeId(),
            owner_view.Id,
            link_ref,
            has_leader,
            tag.TagOrientation,
            head_pos,
        )

        if new_tag is None or not new_tag.IsValidObject:
            return ("failed", tag.Id, u"Revit từ chối tạo Tag mới trên đối tượng Link")

        if has_leader:
            try:
                new_tag.LeaderEndCondition = end_condition
                if end_condition == LeaderEndCondition.Free and leader_end is not None:
                    new_tag.SetLeaderEnd(link_ref, leader_end)
                if elbow_pos is not None:
                    new_tag.SetLeaderElbow(link_ref, elbow_pos)
                new_tag.TagHeadPosition = head_pos
            except Exception:
                pass

        delete_old_tag_safely(tag, new_tag)
        return ("rehosted", new_tag, None)
    except Exception:
        return ("failed", tag.Id, u"Lỗi API khi gắn lại Reference Link")


def main():
    # 0. Lưu danh sách pre-selection trước khi mở hộp thoại
    preselected = get_preselected_elements()

    # 1. Kiểm tra Revit Link đang tải
    link_instances = (
        FilteredElementCollector(doc)
        .OfClass(RevitLinkInstance)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    link_data_list = []
    for li in link_instances:
        ldoc = li.GetLinkDocument()
        if ldoc is not None:
            try:
                inv_tf = li.GetTotalTransform().Inverse
            except Exception:
                inv_tf = li.GetTransform().Inverse
            link_data_list.append((li, ldoc, inv_tf))

    if not link_data_list:
        forms.alert(u"Dự án hiện không có file Revit Link nào đang được tải (Loaded).", exitscript=True)

    # 2. Kiểm tra loại View hiện hành (Sheet hay View vẽ)
    is_sheet_mode = isinstance(active_view, ViewSheet)
    supported_non_sheet = (
        ViewType.FloorPlan,
        ViewType.CeilingPlan,
        ViewType.EngineeringPlan,
        ViewType.AreaPlan,
        ViewType.Elevation,
        ViewType.Section,
        ViewType.Detail,
        ViewType.ThreeD,
    )
    if (not is_sheet_mode) and (active_view.ViewType not in supported_non_sheet):
        forms.alert(
            u"Vui lòng mở một View Mặt bằng, Mặt trần, Mặt đứng, Mặt cắt, 3D hoặc Sheet để chạy tool.",
            exitscript=True,
        )

    # 3. Tải lịch sử thông số gần nhất & mở hộp thoại cấu hình tối giản
    saved_cfg = load_saved_settings()
    dlg = RehostOptionsDialog(saved_cfg, is_sheet_mode)
    if dlg.ShowDialog() != DialogResult.OK:
        script.exit()
    settings = dlg.get_settings()
    save_settings(settings)

    # 4. Thực thi trong TransactionGroup để gộp thành 1 bước Undo duy nhất
    tg = TransactionGroup(doc, "Re-host Orphaned Link Tags & Room Tags")
    tg.Start()

    try:
        pre_overrides_map = {}
        if is_sheet_mode:
            selected_view_tags_map, pre_overrides_map = collect_targets_for_sheet(
                active_view, settings, preselected
            )
            if not selected_view_tags_map:
                tg.RollBack()
                uidoc.RefreshActiveView()
                script.exit()
        else:
            selected_view_tags_map = collect_targets_for_active_view(
                active_view, settings, preselected
            )
            if not selected_view_tags_map:
                tg.RollBack()
                forms.alert(u"Không tìm thấy Tag hoặc Room Tag bị dấu hỏi (?) nào trong View hiện hành.")
                script.exit()

        # 5. Tự động Highlight xanh lá RGB(0, 255, 0) các Tag mục tiêu & hiện xác nhận Finish
        final_overrides_map = {}
        while True:
            t_hi = Transaction(doc, "Highlight Target Tags")
            t_hi.Start()
            if pre_overrides_map:
                restore_overrides_map(pre_overrides_map)
                pre_overrides_map = {}
            if final_overrides_map:
                restore_overrides_map(final_overrides_map)
            final_overrides_map = apply_green_highlight_map(selected_view_tags_map)
            t_hi.Commit()
            uidoc.RefreshActiveView()

            all_selected_tags = []
            for _, (_, tlist) in selected_view_tags_map.items():
                all_selected_tags.extend(tlist)

            room_count = sum(1 for t in all_selected_tags if isinstance(t, RoomTag))
            ind_count = len(all_selected_tags) - room_count
            view_count = len(selected_view_tags_map)

            decision = show_finish_confirmation(
                ind_count,
                room_count,
                view_count,
                settings,
                allow_repick_tags=(not is_sheet_mode),
            )

            if decision == "finish":
                break
            elif decision == "repick" and (not is_sheet_mode):
                prompt = (
                    u"Quét vùng hoặc Click chọn các Tag / Room Tag cần xử lý "
                    u"[Ctrl: Thêm | Shift: Bỏ chọn] -> Nhấn Finish trên thanh Options Bar"
                )
                try:
                    refs = uidoc.Selection.PickObjects(
                        ObjectType.Element,
                        OrphanTagSelectionFilter(only_orphaned=settings["only_orphaned"]),
                        prompt,
                    )
                except OperationCanceledException:
                    tg.RollBack()
                    uidoc.RefreshActiveView()
                    script.exit()

                picked = [doc.GetElement(r.ElementId) for r in refs]
                picked = [el for el in picked if is_supported_tag(el)]
                if not picked:
                    tg.RollBack()
                    uidoc.RefreshActiveView()
                    script.exit()
                selected_view_tags_map = {get_id_val(active_view.Id): (active_view, picked)}
                continue
            else:
                tg.RollBack()
                uidoc.RefreshActiveView()
                script.exit()

        # 6. Tính toán View Range / Far Clip cho từng View và thực thi Re-host / Xóa
        sorted_levels = get_sorted_levels()
        geom_opt = Options()
        geom_opt.ComputeReferences = False
        geom_opt.IncludeNonVisibleObjects = False

        created_ind_tags = []
        created_room_tags = []
        deleted_ind_count = 0
        deleted_room_count = 0
        failed_items = []

        t_run = Transaction(doc, "Execute Re-host Link Tags")
        t_run.Start()

        # Gỡ toàn bộ override màu xanh trước khi chạy (giữ hiển thị sạch cho các Tag không sửa được)
        if final_overrides_map:
            restore_overrides_map(final_overrides_map)

        for _, (owner_view, tags_in_v) in selected_view_tags_map.items():
            if owner_view is None or owner_view.IsTemplate:
                for t in tags_in_v:
                    failed_items.append((t.Id, u"View không hợp lệ hoặc là View Template"))
                continue

            depth_profile = compute_view_depth_profile(owner_view, sorted_levels)

            for tag in tags_in_v:
                if isinstance(tag, RoomTag):
                    status, res_obj, msg = process_room_tag(
                        tag, owner_view, depth_profile, link_data_list, settings
                    )
                    if status == "rehosted":
                        created_room_tags.append(res_obj)
                    elif status == "deleted":
                        deleted_room_count += 1
                    else:
                        failed_items.append((res_obj, msg))
                else:
                    status, res_obj, msg = process_independent_tag(
                        tag, owner_view, depth_profile, link_data_list, settings, geom_opt
                    )
                    if status == "rehosted":
                        created_ind_tags.append(res_obj)
                    elif status == "deleted":
                        deleted_ind_count += 1
                    else:
                        failed_items.append((res_obj, msg))

        doc.Regenerate()

        # Phân loại các Tag đã Re-host nhưng ô Parameter trong file Link đang trống ('?')
        ok_with_text = 0
        rehosted_empty_param_ids = []
        for new_tag in (created_ind_tags + created_room_tags):
            try:
                txt = (new_tag.TagText or u"").strip()
                if txt == u"?" or txt == u"":
                    rehosted_empty_param_ids.append(new_tag.Id)
                else:
                    ok_with_text += 1
            except Exception:
                ok_with_text += 1

        t_run.Commit()
        tg.Assimilate()
        uidoc.RefreshActiveView()

        # 7. Báo cáo chi tiết
        total = ind_count + room_count
        total_rehosted = len(created_ind_tags) + len(created_room_tags)
        total_deleted = deleted_ind_count + deleted_room_count

        summary = [
            u"HOÀN TẤT XỬ LÝ TAG & ROOM TAG FILE LINK ({} View):".format(view_count),
            u"- Tổng số Tag đã quét: {} ({} Tag đối tượng, {} Room Tag)".format(
                total, ind_count, room_count
            ),
            u"- Re-host thành công: {} ({} Tag đối tượng, {} Room Tag) — hiển thị đủ chữ: {}".format(
                total_rehosted, len(created_ind_tags), len(created_room_tags), ok_with_text
            ),
        ]
        if total_deleted > 0:
            summary.append(
                u"- Đã TỰ ĐỘNG XÓA (không còn trong Link): {} ({} Tag đối tượng, {} Room Tag)".format(
                    total_deleted, deleted_ind_count, deleted_room_count
                )
            )
        if rehosted_empty_param_ids:
            summary.append(
                u"- Đã gắn lại Host nhưng vẫn hiện '?' (Parameter trong Link bị trống): {}".format(
                    len(rehosted_empty_param_ids)
                )
            )
        if failed_items:
            summary.append(
                u"- Tag giữ nguyên / chưa xử lý được: {}".format(len(failed_items))
            )

        if rehosted_empty_param_ids or failed_items:
            output.print_md(u"### Báo cáo chi tiết Re-host Link Tags & Room Tags")
            if rehosted_empty_param_ids:
                output.print_md(
                    u"**1. Tag đã gắn lại Host nhưng Parameter trong file Link đang trống (`?`):**"
                )
                for eid in rehosted_empty_param_ids:
                    output.print_md(u"- Tag mới: {}".format(output.linkify(eid)))
            if failed_items:
                output.print_md(u"**2. Tag giữ nguyên chưa xử lý được:**")
                for eid, reason in failed_items:
                    output.print_md(u"- {} — {}".format(output.linkify(eid), reason))

        forms.alert(u"\n".join(summary))

    except Exception as ex:
        if tg.HasStarted():
            tg.RollBack()
        forms.alert(u"Đã xảy ra lỗi trong quá trình xử lý:\n{}".format(ex))


if __name__ == "__main__":
    main()
