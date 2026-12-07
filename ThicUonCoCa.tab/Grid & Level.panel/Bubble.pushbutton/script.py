# -*- coding: utf-8 -*-
from Autodesk.Revit.DB import (
    Grid,
    Level,
    DatumEnds,
    DatumExtentType,
    ViewPlan,
    ViewSection,
    Transaction,
    FilteredElementCollector,
    ElementCategoryFilter,
    LogicalOrFilter,
    BuiltInCategory,
    XYZ,
)
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import PickBoxStyle
from Autodesk.Revit.Exceptions import OperationCanceledException


def to_view_2d(pt, origin, right, up):
    """Quy đổi điểm 3D về tọa độ 2D (u, v) trên mặt phẳng view hiện tại."""
    delta = pt - origin
    return (delta.DotProduct(right), delta.DotProduct(up))


def get_datum_curve(datum, view):
    curves = datum.GetCurvesInView(DatumExtentType.ViewSpecific, view)
    if not curves or curves.Count == 0:
        curves = datum.GetCurvesInView(DatumExtentType.Model, view)
    if curves and curves.Count > 0:
        return curves[0]
    return None


def is_2d_in_box(u, v, min_u, max_u, min_v, max_v, tol):
    return (min_u - tol) <= u <= (max_u + tol) and (min_v - tol) <= v <= (max_v + tol)


def dist_2d(u1, v1, u2, v2):
    du = u1 - u2
    dv = v1 - v2
    return (du * du + dv * dv) ** 0.5


def seg_intersects_box_2d(au, av, bu, bv, min_u, max_u, min_v, max_v):
    """Kiểm tra đoạn thẳng 2D (A -> B) có cắt qua hình chữ nhật [min_u, max_u] x [min_v, max_v] không."""
    # Liang-Barsky clip trên 2D
    dx = bu - au
    dy = bv - av
    p = [-dx, dx, -dy, dy]
    q = [au - min_u, max_u - au, av - min_v, max_v - av]

    t0, t1 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if abs(pi) < 1e-12:
            if qi < 0.0:
                return False
        else:
            r = qi / float(pi)
            if pi < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def get_toggled_ends_in_box(datum, view, origin, right, up, min_u, max_u, min_v, max_v):
    """
    Chỉ trả về đúng các đầu (End0 / End1) của Grid hoặc Level bị khung quét trúng trong view 2D.
    """
    curve = get_datum_curve(datum, view)
    if curve is None:
        return []

    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)

    u0, v0 = to_view_2d(p0, origin, right, up)
    u1, v1 = to_view_2d(p1, origin, right, up)

    # Biên nới nhẹ ~150mm (0.5 ft) để quét lướt qua đầu Grid/Level vẫn nhận
    tol = 0.5
    hit_0 = is_2d_in_box(u0, v0, min_u, max_u, min_v, max_v, tol)
    hit_1 = is_2d_in_box(u1, v1, min_u, max_u, min_v, max_v, tol)

    ends = []
    if hit_0:
        ends.append(DatumEnds.End0)
    if hit_1:
        ends.append(DatumEnds.End1)

    # Nếu chưa trúng trực tiếp đầu mút nhưng khung quét cắt ngang đường Grid/Level trong view 2D,
    # chỉ lấy đúng 1 đầu gần tâm khung quét hơn (không tự động lấy cả 2 đầu).
    if not ends and seg_intersects_box_2d(u0, v0, u1, v1, min_u - tol, max_u + tol, min_v - tol, max_v + tol):
        cu = (min_u + max_u) * 0.5
        cv = (min_v + max_v) * 0.5
        d0 = dist_2d(u0, v0, cu, cv)
        d1 = dist_2d(u1, v1, cu, cv)
        ends.append(DatumEnds.End0 if d0 <= d1 else DatumEnds.End1)

    return ends


def get_box_bounds_2d(box, origin, right, up):
    """Lấy biên 2D (min_u, max_u, min_v, max_v) của PickBox trong hệ tọa độ view."""
    corners = [
        XYZ(box.Min.X, box.Min.Y, box.Min.Z),
        XYZ(box.Max.X, box.Min.Y, box.Min.Z),
        XYZ(box.Min.X, box.Max.Y, box.Min.Z),
        XYZ(box.Max.X, box.Max.Y, box.Min.Z),
        XYZ(box.Min.X, box.Min.Y, box.Max.Z),
        XYZ(box.Max.X, box.Min.Y, box.Max.Z),
        XYZ(box.Min.X, box.Max.Y, box.Max.Z),
        XYZ(box.Max.X, box.Max.Y, box.Max.Z),
    ]
    us = []
    vs = []
    for c in corners:
        u, v = to_view_2d(c, origin, right, up)
        us.append(u)
        vs.append(v)
    return min(us), max(us), min(vs), max(vs)


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if not isinstance(active_view, (ViewPlan, ViewSection)):
        TaskDialog.Show("Thông báo", "Vui lòng mở mặt bằng, mặt đứng hoặc mặt cắt để sử dụng lệnh.")
        return

    origin = active_view.Origin
    right = active_view.RightDirection
    up = active_view.UpDirection

    cat_filter = LogicalOrFilter(
        ElementCategoryFilter(BuiltInCategory.OST_Grids),
        ElementCategoryFilter(BuiltInCategory.OST_Levels),
    )
    datums = FilteredElementCollector(doc, active_view.Id).WherePasses(cat_filter).ToElements()

    try:
        while True:
            box = uidoc.Selection.PickBox(
                PickBoxStyle.Crossing,
                "Kéo chuột quét qua đầu Grid / Level cần bật/tắt Bubble (Nhấn ESC để thoát)..."
            )

            min_u, max_u, min_v, max_v = get_box_bounds_2d(box, origin, right, up)

            changed_count = 0
            tx = Transaction(doc, "Toggle Grid & Level Bubbles")
            tx.Start()
            try:
                for datum in datums:
                    if not isinstance(datum, (Grid, Level)):
                        continue

                    target_ends = get_toggled_ends_in_box(
                        datum, active_view, origin, right, up, min_u, max_u, min_v, max_v
                    )
                    for end in target_ends:
                        is_visible = datum.IsBubbleVisibleInView(end, active_view)
                        if is_visible:
                            datum.HideBubbleInView(end, active_view)
                        else:
                            datum.ShowBubbleInView(end, active_view)
                        changed_count += 1

                tx.Commit()
            except Exception:
                if tx.HasStarted() and not tx.HasEnded():
                    tx.RollBack()
                raise

            if changed_count > 0:
                uidoc.RefreshActiveView()

    except OperationCanceledException:
        # Nhấn ESC để thoát lệnh
        pass
    except Exception as ex:
        TaskDialog.Show("Lỗi thực thi", str(ex))


if __name__ == "__main__":
    main()