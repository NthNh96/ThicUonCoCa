# -*- coding: utf-8 -*-
import os
import json
import tempfile
import clr
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Windows.Forms import (
    Form,
    CheckBox,
    Button,
    Label,
    GroupBox,
    BorderStyle,
    DialogResult,
    FormStartPosition,
    FormBorderStyle,
)
from System.Drawing import Point, Size, Font, Color, ContentAlignment

from Autodesk.Revit.DB import (
    Grid,
    Level,
    DatumEnds,
    DatumExtentType,
    Line,
    XYZ,
    Transaction,
    ElementId,
    ViewPlan,
    ViewSection,
    ViewSheet,
    Viewport,
    ViewType,
    FilteredElementCollector,
    ElementCategoryFilter,
    LogicalOrFilter,
    BuiltInCategory,
)
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException


UNSUPPORTED_VIEW_TYPE_NAMES = (
    "ThreeD",
    "DrawingSheet",
    "Schedule",
    "ColumnSchedule",
    "PanelSchedule",
    "Legend",
    "DraftingView",
    "ProjectBrowser",
    "SystemBrowser",
    "Internal",
    "Undefined",
    "Walkthrough",
    "Rendering",
    "Report",
    "CostReport",
    "LoadsReport",
    "PresureLossReport",
    "SystemsAnalysisReport",
)

UNSUPPORTED_VIEW_TYPES = tuple(
    vt for vt in (getattr(ViewType, name, None) for name in UNSUPPORTED_VIEW_TYPE_NAMES)
    if vt is not None
)

DEFAULT_DIRS = {
    "left": True,
    "right": True,
    "top": True,
    "bottom": True,
}


def _get_history_path():
    appdata = os.environ.get("APPDATA")
    if appdata:
        cfg_dir = os.path.join(appdata, "ThicUonCoCa")
        try:
            if not os.path.isdir(cfg_dir):
                os.makedirs(cfg_dir)
            return os.path.join(cfg_dir, "ExtendToCrop_History.json")
        except Exception:
            pass
    return os.path.join(tempfile.gettempdir(), "ThicUonCoCa_ExtendToCrop_History.json")


def load_last_dirs():
    """Đọc lịch sử chọn hướng lần gần nhất; trả về mặc định nếu chưa có."""
    result = dict(DEFAULT_DIRS)
    path = _get_history_path()
    try:
        if os.path.isfile(path):
            with open(path, "r") as fp:
                loaded = json.load(fp)
            if isinstance(loaded, dict):
                for key in ("left", "right", "top", "bottom"):
                    if key in loaded:
                        result[key] = bool(loaded[key])
    except Exception:
        pass
    return result


def save_last_dirs(dirs):
    """Lưu lịch sử chọn hướng lần gần nhất."""
    if not isinstance(dirs, dict):
        return
    data = {
        "left": bool(dirs.get("left", True)),
        "right": bool(dirs.get("right", True)),
        "top": bool(dirs.get("top", True)),
        "bottom": bool(dirs.get("bottom", True)),
    }
    path = _get_history_path()
    try:
        with open(path, "w") as fp:
            json.dump(data, fp, indent=2)
    except Exception:
        pass


class DatumSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, (Grid, Level))

    def AllowReference(self, reference, position):
        return False


class ViewportSelectionFilter(ISelectionFilter):
    """Chỉ cho phép chọn các Viewport có view hỗ trợ Crop và Grid/Level trên Sheet hiện tại."""

    def __init__(self, doc, sheet_id):
        self.doc = doc
        self.sheet_id = sheet_id

    def AllowElement(self, elem):
        if isinstance(elem, Viewport) and elem.SheetId == self.sheet_id:
            v = self.doc.GetElement(elem.ViewId)
            return is_supported_datum_view(v)
        return False

    def AllowReference(self, reference, position):
        return False


class DirectionCheckBoxForm(Form):
    def __init__(self, item_count, is_sheet=False, initial_dirs=None):
        self.Font = Font("Segoe UI", 9.0)
        self.Text = "Chọn hướng Extend Grid / Level"
        self.ClientSize = Size(380, 282)
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.selected_dirs = None

        dirs_init = initial_dirs if isinstance(initial_dirs, dict) else load_last_dirs()

        lbl = Label()
        if is_sheet:
            lbl.Text = "Đã chọn {0} Viewport. Chọn hướng muốn extend đến Crop View:".format(item_count)
        else:
            lbl.Text = "Đã chọn {0} Grid/Level. Chọn hướng muốn extend đến Crop View:".format(item_count)
        lbl.Location = Point(16, 12)
        lbl.Size = Size(348, 32)
        self.Controls.Add(lbl)

        grp = GroupBox()
        grp.Text = "Hướng Extend"
        grp.Location = Point(16, 48)
        grp.Size = Size(348, 136)
        self.Controls.Add(grp)

        # Bố cục 4 hướng theo hình chữ thập: Trên - Trái / Phải - Dưới
        self.chk_top = CheckBox()
        self.chk_top.Text = "Trên (Top)"
        self.chk_top.Checked = bool(dirs_init.get("top", True))
        self.chk_top.Location = Point(126, 24)
        self.chk_top.Size = Size(115, 24)
        self.chk_top.CheckedChanged += self._on_check_changed
        grp.Controls.Add(self.chk_top)

        self.chk_left = CheckBox()
        self.chk_left.Text = "Trái (Left)"
        self.chk_left.Checked = bool(dirs_init.get("left", True))
        self.chk_left.Location = Point(16, 62)
        self.chk_left.Size = Size(108, 24)
        self.chk_left.CheckedChanged += self._on_check_changed
        grp.Controls.Add(self.chk_left)

        lbl_crop = Label()
        lbl_crop.Text = "Crop"
        lbl_crop.TextAlign = ContentAlignment.MiddleCenter
        lbl_crop.BorderStyle = BorderStyle.FixedSingle
        lbl_crop.Location = Point(141, 58)
        lbl_crop.Size = Size(66, 30)
        lbl_crop.ForeColor = Color.Gray
        lbl_crop.BackColor = Color.FromArgb(245, 245, 245)
        grp.Controls.Add(lbl_crop)

        self.chk_right = CheckBox()
        self.chk_right.Text = "Phải (Right)"
        self.chk_right.Checked = bool(dirs_init.get("right", True))
        self.chk_right.Location = Point(224, 62)
        self.chk_right.Size = Size(114, 24)
        self.chk_right.CheckedChanged += self._on_check_changed
        grp.Controls.Add(self.chk_right)

        self.chk_bottom = CheckBox()
        self.chk_bottom.Text = "Dưới (Bottom)"
        self.chk_bottom.Checked = bool(dirs_init.get("bottom", True))
        self.chk_bottom.Location = Point(118, 100)
        self.chk_bottom.Size = Size(130, 24)
        self.chk_bottom.CheckedChanged += self._on_check_changed
        grp.Controls.Add(self.chk_bottom)

        # Nút chọn tất cả / bỏ chọn tất cả
        btn_select_all = Button()
        btn_select_all.Text = "Chọn tất cả"
        btn_select_all.Location = Point(16, 196)
        btn_select_all.Size = Size(110, 28)
        btn_select_all.Click += self._on_select_all
        self.Controls.Add(btn_select_all)

        btn_deselect_all = Button()
        btn_deselect_all.Text = "Bỏ chọn tất cả"
        btn_deselect_all.Location = Point(134, 196)
        btn_deselect_all.Size = Size(120, 28)
        btn_deselect_all.Click += self._on_deselect_all
        self.Controls.Add(btn_deselect_all)

        # Nút xác nhận / hủy ở góc dưới bên phải
        self.btn_ok = Button()
        self.btn_ok.Text = "Hoàn tất"
        self.btn_ok.Location = Point(178, 236)
        self.btn_ok.Size = Size(90, 30)
        self.btn_ok.Click += self._on_ok
        self.Controls.Add(self.btn_ok)

        btn_cancel = Button()
        btn_cancel.Text = "Hủy"
        btn_cancel.Location = Point(274, 236)
        btn_cancel.Size = Size(90, 30)
        btn_cancel.DialogResult = DialogResult.Cancel
        self.Controls.Add(btn_cancel)

        self.AcceptButton = self.btn_ok
        self.CancelButton = btn_cancel
        self._update_ok_state()

    def _get_checkboxes(self):
        return (self.chk_top, self.chk_bottom, self.chk_left, self.chk_right)

    def _update_ok_state(self):
        self.btn_ok.Enabled = any(chk.Checked for chk in self._get_checkboxes())

    def _on_check_changed(self, sender, args):
        self._update_ok_state()

    def _on_select_all(self, sender, args):
        for chk in self._get_checkboxes():
            chk.Checked = True

    def _on_deselect_all(self, sender, args):
        for chk in self._get_checkboxes():
            chk.Checked = False

    def _on_ok(self, sender, args):
        self.selected_dirs = {
            "left": self.chk_left.Checked,
            "right": self.chk_right.Checked,
            "top": self.chk_top.Checked,
            "bottom": self.chk_bottom.Checked,
        }
        save_last_dirs(self.selected_dirs)
        self.DialogResult = DialogResult.OK
        self.Close()


def is_supported_datum_view(v):
    """Kiểm tra view có phải view 2D trực giao hỗ trợ Grid/Level và Crop hay không."""
    if v is None:
        return False
    try:
        if v.IsTemplate:
            return False
        if v.ViewType in UNSUPPORTED_VIEW_TYPES:
            return False
        if isinstance(v, (ViewPlan, ViewSection)):
            return True
        if v.RightDirection.GetLength() > 1e-6 and v.UpDirection.GetLength() > 1e-6:
            return v.GetCropRegionShapeManager() is not None
    except Exception:
        return False
    return False


def to_view_2d(pt, origin, right_vec, up_vec):
    """Quy đổi điểm 3D về tọa độ 2D (u, v) trên mặt phẳng hiển thị của view."""
    delta = pt - origin
    return (delta.DotProduct(right_vec), delta.DotProduct(up_vec))


def get_crop_segments_2d(v, view_origin, right_vec, up_vec):
    """
    Lấy danh sách các đoạn thẳng 2D ((ax, ay), (bx, by)) tạo nên đường bao Crop của view.
    Hỗ trợ mọi view 2D: FloorPlan, CeilingPlan, StructuralPlan, AreaPlan, Section, Elevation,
    Detail, Callout, view xoay Crop, Crop đa giác/cong, Split Crop và Scope Box.
    """
    crop_active = False
    crop_visible = False
    try:
        crop_active = bool(v.CropBoxActive)
    except Exception:
        pass
    try:
        crop_visible = bool(v.CropBoxVisible)
    except Exception:
        pass

    if not crop_active and not crop_visible:
        return []

    segments_3d = []
    try:
        mgr = v.GetCropRegionShapeManager()
        if mgr is not None:
            loops = mgr.GetCropShape()
            if loops:
                for loop in loops:
                    for crv in loop:
                        if isinstance(crv, Line):
                            segments_3d.append((crv.GetEndPoint(0), crv.GetEndPoint(1)))
                        else:
                            pts = crv.Tessellate()
                            if pts and len(pts) >= 2:
                                for i in range(len(pts) - 1):
                                    segments_3d.append((pts[i], pts[i + 1]))
    except Exception:
        pass

    if not segments_3d:
        try:
            bb = v.CropBox
            if bb is not None and (bb.Max.X - bb.Min.X) > 1e-6 and (bb.Max.Y - bb.Min.Y) > 1e-6:
                tf = bb.Transform
                p0 = tf.OfPoint(XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z))
                p1 = tf.OfPoint(XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z))
                p2 = tf.OfPoint(XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z))
                p3 = tf.OfPoint(XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z))
                segments_3d = [
                    (p0, p1),
                    (p1, p2),
                    (p2, p3),
                    (p3, p0),
                ]
        except Exception:
            pass

    segments_2d = []
    for p_start, p_end in segments_3d:
        a = to_view_2d(p_start, view_origin, right_vec, up_vec)
        b = to_view_2d(p_end, view_origin, right_vec, up_vec)
        if ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) > 1e-12:
            segments_2d.append((a, b))

    return segments_2d


def intersect_line_with_segments_2d(u0, v0, du, dv, segments_2d):
    """
    Tìm các tham số s của đường thẳng vô hạn P(s) = (u0, v0) + s * (du, dv)
    khi cắt các đoạn thẳng biên Crop 2D.
    """
    len_sq = float(du * du + dv * dv)
    if len_sq <= 1e-12:
        return []
    len_2d = len_sq ** 0.5
    dir_u = du / len_2d
    dir_v = dv / len_2d

    hit_s = []
    for (ax, ay), (bx, by) in segments_2d:
        ex = bx - ax
        ey = by - ay
        denom = du * ey - dv * ex
        rx = ax - u0
        ry = ay - v0

        if abs(denom) > 1e-10:
            s = (rx * ey - ry * ex) / float(denom)
            r = (rx * dv - ry * du) / float(denom)
            if -1e-7 <= r <= 1.0 + 1e-7:
                hit_s.append(s)
        else:
            # Đoạn biên song song với đường datum: kiểm tra trùng tuyến
            perp = abs(-rx * dir_v + ry * dir_u)
            if perp < 1e-5:
                sa = (rx * du + ry * dv) / len_sq
                sb = ((bx - u0) * du + (by - v0) * dv) / len_sq
                hit_s.append(sa)
                hit_s.append(sb)

    return hit_s


def get_first_line_in_view(elem, extent_type, target_view):
    """Lấy đường Line đầu tiên của Grid/Level theo chế độ Model hoặc ViewSpecific."""
    try:
        curves = elem.GetCurvesInView(extent_type, target_view)
        if curves and len(curves) == 1 and isinstance(curves[0], Line):
            return curves[0]
    except Exception:
        pass
    return None


def extend_single_datum(elem, target_view, view_origin, right_vec, up_vec, crop_segments_2d, dirs, short_tol):
    """
    Extend một Grid/Level theo các hướng được chọn trong target_view.
    - Chỉ tác động đúng đầu nằm ở hướng được chọn.
    - Nếu đầu đó đang là 3D (Model) thì tự động chuyển sang 2D (ViewSpecific) rồi extend.
    - Nếu đã là 2D (ViewSpecific) thì chỉ extend.
    """
    if not isinstance(elem, (Grid, Level)):
        return False

    try:
        if not elem.CanBeVisibleInView(target_view):
            return False
    except Exception:
        pass

    try:
        ext0 = elem.GetDatumExtentTypeInView(DatumEnds.End0, target_view)
        ext1 = elem.GetDatumExtentTypeInView(DatumEnds.End1, target_view)
    except Exception:
        return False

    crv_2d = get_first_line_in_view(elem, DatumExtentType.ViewSpecific, target_view)
    crv_3d = get_first_line_in_view(elem, DatumExtentType.Model, target_view)
    if crv_2d is None and crv_3d is None:
        return False

    # Lấy chính xác vị trí 2 đầu đang hiển thị trên view
    if ext0 == DatumExtentType.ViewSpecific and crv_2d is not None:
        p0_vis = crv_2d.GetEndPoint(0)
    elif crv_3d is not None:
        p0_vis = crv_3d.GetEndPoint(0)
    else:
        p0_vis = crv_2d.GetEndPoint(0)

    if ext1 == DatumExtentType.ViewSpecific and crv_2d is not None:
        p1_vis = crv_2d.GetEndPoint(1)
    elif crv_3d is not None:
        p1_vis = crv_3d.GetEndPoint(1)
    else:
        p1_vis = crv_2d.GetEndPoint(1)

    u0, v0 = to_view_2d(p0_vis, view_origin, right_vec, up_vec)
    u1, v1 = to_view_2d(p1_vis, view_origin, right_vec, up_vec)
    du = u1 - u0
    dv = v1 - v0
    len_2d = (du * du + dv * dv) ** 0.5
    if len_2d <= 1e-6:
        return False

    dir_u = du / len_2d
    dir_v = dv / len_2d

    # Xác định hướng của End0 và End1 trên màn hình view
    if abs(dir_u) >= abs(dir_v):
        if dir_u >= 0.0:
            side_0, side_1 = "left", "right"
        else:
            side_0, side_1 = "right", "left"
    else:
        if dir_v >= 0.0:
            side_0, side_1 = "bottom", "top"
        else:
            side_0, side_1 = "top", "bottom"

    want_0 = bool(dirs.get(side_0, False))
    want_1 = bool(dirs.get(side_1, False))
    if not want_0 and not want_1:
        return False

    hit_s = intersect_line_with_segments_2d(u0, v0, du, dv, crop_segments_2d)
    if len(hit_s) < 2:
        return False

    s_min = min(hit_s)
    s_max = max(hit_s)
    if (s_max - s_min) * len_2d <= short_tol:
        return False

    new_s0 = s_min if want_0 else 0.0
    new_s1 = s_max if want_1 else 1.0

    # Không đảo chiều hoặc làm ngắn hơn ngưỡng cho phép của Revit
    if (new_s1 - new_s0) * len_2d <= short_tol:
        return False

    need_move_0 = want_0 and abs(new_s0) * len_2d > 1e-5
    need_move_1 = want_1 and abs(new_s1 - 1.0) * len_2d > 1e-5
    if not need_move_0 and not need_move_1:
        return False

    # Tự chuyển 3D -> 2D cho đầu cần extend (nếu đã 2D thì giữ nguyên)
    switched_0 = False
    switched_1 = False
    try:
        if need_move_0 and ext0 == DatumExtentType.Model:
            elem.SetDatumExtentType(DatumEnds.End0, target_view, DatumExtentType.ViewSpecific)
            switched_0 = True
        if need_move_1 and ext1 == DatumExtentType.Model:
            elem.SetDatumExtentType(DatumEnds.End1, target_view, DatumExtentType.ViewSpecific)
            switched_1 = True
    except Exception:
        return False

    # Dùng chính đường 2D làm đường tham chiếu 3D để đảm bảo đồng tuyến tuyệt đối
    ref_crv = get_first_line_in_view(elem, DatumExtentType.ViewSpecific, target_view)
    if ref_crv is None:
        ref_crv = crv_3d if crv_3d is not None else crv_2d
    if ref_crv is None:
        return False

    ref_origin = ref_crv.GetEndPoint(0)
    ref_vec = ref_crv.GetEndPoint(1) - ref_origin
    if ref_vec.GetLength() <= 1e-6:
        return False
    ref_dir = ref_vec.Normalize()

    t0 = (p0_vis - ref_origin).DotProduct(ref_dir)
    t1 = (p1_vis - ref_origin).DotProduct(ref_dir)
    p0_on_ref = ref_origin + ref_dir.Multiply(t0)
    p1_on_ref = ref_origin + ref_dir.Multiply(t1)
    span_vec = p1_on_ref - p0_on_ref

    new_p0 = p0_on_ref + span_vec.Multiply(new_s0)
    new_p1 = p0_on_ref + span_vec.Multiply(new_s1)

    if (new_p1 - new_p0).DotProduct(ref_dir) <= short_tol:
        return False

    new_line = Line.CreateBound(new_p0, new_p1)

    try:
        elem.SetCurveInView(DatumExtentType.ViewSpecific, target_view, new_line)
        return True
    except Exception:
        # Fallback nếu Revit yêu cầu cả 2 đầu cùng ở trạng thái 2D trước khi SetCurveInView
        try:
            if not switched_0 and ext0 == DatumExtentType.Model:
                elem.SetDatumExtentType(DatumEnds.End0, target_view, DatumExtentType.ViewSpecific)
            if not switched_1 and ext1 == DatumExtentType.Model:
                elem.SetDatumExtentType(DatumEnds.End1, target_view, DatumExtentType.ViewSpecific)
            elem.SetCurveInView(DatumExtentType.ViewSpecific, target_view, new_line)
            return True
        except Exception:
            return False


def extend_datums_in_view(doc, target_view, datums, dirs):
    """Extend danh sách Grid/Level trong một view theo hướng dirs (chạy trong Transaction hiện có)."""
    if not dirs or not any(dirs.values()):
        return 0

    view_origin = target_view.Origin
    right_vec = target_view.RightDirection.Normalize()
    up_vec = target_view.UpDirection.Normalize()

    crop_segments_2d = get_crop_segments_2d(target_view, view_origin, right_vec, up_vec)
    if not crop_segments_2d:
        return 0

    try:
        short_tol = max(doc.Application.ShortCurveTolerance, 1e-4)
    except Exception:
        short_tol = 0.003

    changed = 0
    for elem in datums:
        if extend_single_datum(
            elem, target_view, view_origin, right_vec, up_vec, crop_segments_2d, dirs, short_tol
        ):
            changed += 1
    return changed


def get_preselected_datums(uidoc, doc):
    datums = []
    seen = set()
    for eid in uidoc.Selection.GetElementIds():
        if eid and eid != ElementId.InvalidElementId:
            key = str(eid)
            if key not in seen:
                elem = doc.GetElement(eid)
                if isinstance(elem, (Grid, Level)):
                    seen.add(key)
                    datums.append(elem)
    return datums


def run_in_model_view(uidoc, doc, target_view):
    view_origin = target_view.Origin
    right_vec = target_view.RightDirection.Normalize()
    up_vec = target_view.UpDirection.Normalize()

    crop_segments_2d = get_crop_segments_2d(target_view, view_origin, right_vec, up_vec)
    if not crop_segments_2d:
        TaskDialog.Show(
            "Thông báo",
            "View hiện tại chưa bật Crop View hoặc Show Crop Region."
        )
        return

    datums = get_preselected_datums(uidoc, doc)
    if not datums:
        datum_filter = DatumSelectionFilter()
        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.Element,
                datum_filter,
                "Quét hoặc click chọn Grid / Level (Ctrl: thêm, Shift: bỏ), sau đó bấm Finish"
            )
        except OperationCanceledException:
            return

        seen = set()
        for r in refs:
            if r and r.ElementId != ElementId.InvalidElementId:
                key = str(r.ElementId)
                if key not in seen:
                    elem = doc.GetElement(r.ElementId)
                    if isinstance(elem, (Grid, Level)):
                        seen.add(key)
                        datums.append(elem)

    if not datums:
        return

    dlg = DirectionCheckBoxForm(len(datums), is_sheet=False)
    if dlg.ShowDialog() != DialogResult.OK or not dlg.selected_dirs:
        return

    tx = Transaction(doc, "Extend Grids & Levels to Crop View")
    tx.Start()
    try:
        changed = extend_datums_in_view(doc, target_view, datums, dlg.selected_dirs)
        tx.Commit()
    except Exception:
        if tx.HasStarted() and not tx.HasEnded():
            tx.RollBack()
        raise

    if changed > 0:
        uidoc.RefreshActiveView()


def extract_supported_views_from_viewports(doc, elems, sheet_id):
    views = []
    seen = set()
    for elem in elems:
        if not isinstance(elem, Viewport) or elem.SheetId != sheet_id:
            continue
        v = doc.GetElement(elem.ViewId)
        if is_supported_datum_view(v):
            key = str(v.Id)
            if key not in seen:
                seen.add(key)
                views.append(v)
    return views


def run_in_sheet(uidoc, doc, sheet):
    preselected = [doc.GetElement(eid) for eid in uidoc.Selection.GetElementIds()]
    views = extract_supported_views_from_viewports(doc, preselected, sheet.Id)

    if not views:
        has_any = False
        for vp_id in sheet.GetAllViewports():
            vp = doc.GetElement(vp_id)
            if isinstance(vp, Viewport) and is_supported_datum_view(doc.GetElement(vp.ViewId)):
                has_any = True
                break

        if not has_any:
            TaskDialog.Show(
                "Thông báo",
                "Sheet hiện tại không có Viewport nào hỗ trợ Extend Grid/Level theo Crop."
            )
            return

        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.Element,
                ViewportSelectionFilter(doc, sheet.Id),
                "Chọn các Viewport trên Sheet rồi nhấn Finish trên thanh Options (ESC để thoát)..."
            )
        except OperationCanceledException:
            return

        picked = [doc.GetElement(r.ElementId) for r in refs]
        views = extract_supported_views_from_viewports(doc, picked, sheet.Id)

    if not views:
        return

    dlg = DirectionCheckBoxForm(len(views), is_sheet=True)
    if dlg.ShowDialog() != DialogResult.OK or not dlg.selected_dirs:
        return

    cat_filter = LogicalOrFilter(
        ElementCategoryFilter(BuiltInCategory.OST_Grids),
        ElementCategoryFilter(BuiltInCategory.OST_Levels),
    )

    tx = Transaction(doc, "Extend Grids & Levels to Crop View (Sheet)")
    tx.Start()
    try:
        total_changed = 0
        for v in views:
            datums = FilteredElementCollector(doc, v.Id).WherePasses(cat_filter).ToElements()
            total_changed += extend_datums_in_view(doc, v, datums, dlg.selected_dirs)
        tx.Commit()
    except Exception:
        if tx.HasStarted() and not tx.HasEnded():
            tx.RollBack()
        raise

    if total_changed > 0:
        uidoc.RefreshActiveView()


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if is_supported_datum_view(active_view):
        run_in_model_view(uidoc, doc, active_view)
    elif isinstance(active_view, ViewSheet):
        run_in_sheet(uidoc, doc, active_view)
    else:
        TaskDialog.Show(
            "Thông báo",
            "Vui lòng mở view 2D (Mặt bằng, Mặt cắt, Mặt đứng, Chi tiết...) hoặc Sheet để sử dụng lệnh."
        )


if __name__ == "__main__":
    main()
