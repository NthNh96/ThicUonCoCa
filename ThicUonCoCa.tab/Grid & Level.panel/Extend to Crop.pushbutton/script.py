# -*- coding: utf-8 -*-
import clr
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Windows.Forms import (
    Form, CheckBox, Button, Label, DialogResult,
    FormStartPosition, FormBorderStyle
)
from System.Drawing import Point, Size

from Autodesk.Revit.DB import (
    Grid, Level, DatumExtentType, Line, XYZ, Transaction,
    SetComparisonResult, IntersectionResultArray, ElementId
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
view = doc.ActiveView


class DatumSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, (Grid, Level))

    def AllowReference(self, reference, position):
        return False


class DirectionCheckBoxForm(Form):
    def __init__(self, datum_count):
        self.Text = "Chọn hướng Extend Grid / Level"
        self.Size = Size(320, 215)
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.selected_dirs = None

        lbl = Label()
        lbl.Text = "Đã chọn {0} Grid/Level. Bỏ tích hướng không muốn extend:".format(datum_count)
        lbl.Location = Point(15, 12)
        lbl.Size = Size(285, 28)
        self.Controls.Add(lbl)

        self.chk_left = CheckBox()
        self.chk_left.Text = "Trái (Left)"
        self.chk_left.Checked = True
        self.chk_left.Location = Point(25, 48)
        self.chk_left.Size = Size(125, 24)
        self.Controls.Add(self.chk_left)

        self.chk_right = CheckBox()
        self.chk_right.Text = "Phải (Right)"
        self.chk_right.Checked = True
        self.chk_right.Location = Point(165, 48)
        self.chk_right.Size = Size(125, 24)
        self.Controls.Add(self.chk_right)

        self.chk_top = CheckBox()
        self.chk_top.Text = "Trên (Top)"
        self.chk_top.Checked = True
        self.chk_top.Location = Point(25, 79)
        self.chk_top.Size = Size(125, 24)
        self.Controls.Add(self.chk_top)

        self.chk_bottom = CheckBox()
        self.chk_bottom.Text = "Dưới (Bottom)"
        self.chk_bottom.Checked = True
        self.chk_bottom.Location = Point(165, 79)
        self.chk_bottom.Size = Size(125, 24)
        self.Controls.Add(self.chk_bottom)

        btn_ok = Button()
        btn_ok.Text = "Hoàn tất"
        btn_ok.Location = Point(58, 128)
        btn_ok.Size = Size(90, 30)
        btn_ok.Click += self._on_ok
        self.Controls.Add(btn_ok)

        btn_cancel = Button()
        btn_cancel.Text = "Hủy"
        btn_cancel.Location = Point(165, 128)
        btn_cancel.Size = Size(90, 30)
        btn_cancel.DialogResult = DialogResult.Cancel
        self.Controls.Add(btn_cancel)

        self.AcceptButton = btn_ok
        self.CancelButton = btn_cancel

    def _on_ok(self, sender, args):
        self.selected_dirs = {
            "left": self.chk_left.Checked,
            "right": self.chk_right.Checked,
            "top": self.chk_top.Checked,
            "bottom": self.chk_bottom.Checked,
        }
        self.DialogResult = DialogResult.OK
        self.Close()


def get_crop_lines(v):
    """Lấy danh sách các Curve tạo nên đường bao crop của view (Plan, Section, Elevation)."""
    crop_lines = []
    try:
        mgr = v.GetCropRegionShapeManager()
        loops = mgr.GetCropShape()
        if loops:
            for loop in loops:
                for crv in loop:
                    crop_lines.append(crv)
            if crop_lines:
                return crop_lines
    except Exception:
        pass

    if v.CropBoxActive and v.CropBox:
        bb = v.CropBox
        tf = bb.Transform
        p0 = tf.OfPoint(XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z))
        p1 = tf.OfPoint(XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z))
        p2 = tf.OfPoint(XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z))
        p3 = tf.OfPoint(XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z))
        crop_lines = [
            Line.CreateBound(p0, p1),
            Line.CreateBound(p1, p2),
            Line.CreateBound(p2, p3),
            Line.CreateBound(p3, p0),
        ]
    return crop_lines


def project_point_to_plane(pt, plane_origin, plane_normal):
    """Chiếu điểm pt lên mặt phẳng đi qua plane_origin với pháp tuyến plane_normal."""
    dist = (pt - plane_origin).DotProduct(plane_normal)
    return pt - plane_normal.Multiply(dist)


def intersect_points(line_a, line_b):
    results = clr.StrongBox[IntersectionResultArray]()
    comp = line_a.Intersect(line_b, results)
    pts = []
    if comp == SetComparisonResult.Overlap and results.Value:
        for item in results.Value:
            pts.append(item.XYZPoint)
    return pts


def should_move_endpoint(end_pt, candidate_pt, datum_dir, right_vec, up_vec, dirs):
    """Kiểm tra đầu mút nằm ở phía nào trên view và phía đó có được tích extend không."""
    delta_vec = candidate_pt - end_pt
    if delta_vec.GetLength() <= 1e-6:
        return False

    dx = delta_vec.DotProduct(right_vec)
    dy = delta_vec.DotProduct(up_vec)

    if abs(datum_dir.DotProduct(right_vec)) >= abs(datum_dir.DotProduct(up_vec)):
        if dx > 1e-6 and dirs["right"]:
            return True
        if dx < -1e-6 and dirs["left"]:
            return True
    else:
        if dy > 1e-6 and dirs["top"]:
            return True
        if dy < -1e-6 and dirs["bottom"]:
            return True

    return False


def extend_datums_to_crop(target_view, datum_ids, crop_curves, dirs):
    if not dirs or not any(dirs.values()):
        return

    right_vec = target_view.RightDirection.Normalize()
    up_vec = target_view.UpDirection.Normalize()
    view_dir = target_view.ViewDirection.Normalize()

    with Transaction(doc, "Align Grids & Levels to Crop View") as t:
        t.Start()
        for eid in datum_ids:
            elem = doc.GetElement(eid)
            if not isinstance(elem, (Grid, Level)):
                continue

            curves = elem.GetCurvesInView(DatumExtentType.ViewSpecific, target_view)
            if not curves:
                curves = elem.GetCurvesInView(DatumExtentType.Model, target_view)
            if not curves:
                continue

            crv = curves[0]
            if not isinstance(crv, Line):
                continue

            p0 = crv.GetEndPoint(0)
            p1 = crv.GetEndPoint(1)
            datum_dir = (p1 - p0).Normalize()
            origin = p0

            ext_len = 2000.0
            long_line = Line.CreateBound(
                origin - datum_dir.Multiply(ext_len),
                origin + datum_dir.Multiply(ext_len)
            )

            hit_pts = []
            for c_line in crop_curves:
                ps = project_point_to_plane(c_line.GetEndPoint(0), origin, view_dir)
                pe = project_point_to_plane(c_line.GetEndPoint(1), origin, view_dir)
                if ps.DistanceTo(pe) > 1e-6:
                    proj_edge = Line.CreateBound(ps, pe)
                    hit_pts.extend(intersect_points(long_line, proj_edge))

            if len(hit_pts) >= 2:
                proj_vals = [(pt.DotProduct(datum_dir), pt) for pt in hit_pts]
                proj_vals.sort(key=lambda x: x[0])
                crop_pt_a = proj_vals[0][1]
                crop_pt_b = proj_vals[-1][1]

                d0_a = (crop_pt_a - p0).DotProduct(datum_dir)
                d0_b = (crop_pt_b - p0).DotProduct(datum_dir)

                cand_p0 = crop_pt_a if d0_a < d0_b else crop_pt_b
                cand_p1 = crop_pt_b if d0_a < d0_b else crop_pt_a

                new_p0 = cand_p0 if should_move_endpoint(p0, cand_p0, datum_dir, right_vec, up_vec, dirs) else p0
                new_p1 = cand_p1 if should_move_endpoint(p1, cand_p1, datum_dir, right_vec, up_vec, dirs) else p1

                if new_p0.DistanceTo(new_p1) > 1e-6 and (
                    new_p0.DistanceTo(p0) > 1e-6 or new_p1.DistanceTo(p1) > 1e-6
                ):
                    new_line = Line.CreateBound(new_p0, new_p1)
                    elem.SetCurveInView(DatumExtentType.ViewSpecific, target_view, new_line)
        t.Commit()


def main():
    crop_curves = get_crop_lines(view)
    if not crop_curves:
        raise Exception("View hiện tại chưa bật Crop hoặc không có đường bao Crop.")

    datum_filter = DatumSelectionFilter()

    try:
        refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            datum_filter,
            "Quét hoặc click chọn Grid / Level (Ctrl: thêm, Shift: bỏ), sau đó bấm Finish"
        )
    except OperationCanceledException:
        return

    selected_ids = []
    seen = set()
    for r in refs:
        if r and r.ElementId != ElementId.InvalidElementId and r.ElementId not in seen:
            seen.add(r.ElementId)
            selected_ids.append(r.ElementId)

    if not selected_ids:
        return

    dlg = DirectionCheckBoxForm(len(selected_ids))
    if dlg.ShowDialog() == DialogResult.OK and dlg.selected_dirs:
        extend_datums_to_crop(view, selected_ids, crop_curves, dlg.selected_dirs)


if __name__ == "__main__":
    main()