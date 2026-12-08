# -*- coding: utf-8 -*-
from Autodesk.Revit.DB import (
    Grid,
    Level,
    DatumEnds,
    DatumExtentType,
    ViewPlan,
    ViewSection,
    ViewSheet,
    Viewport,
    Transaction,
    FilteredElementCollector,
    ElementCategoryFilter,
    LogicalOrFilter,
    BuiltInCategory,
    XYZ,
)
from Autodesk.Revit.UI import (
    TaskDialog,
    TaskDialogCommandLinkId,
    TaskDialogCommonButtons,
    TaskDialogResult,
)
from Autodesk.Revit.UI.Selection import (
    PickBoxStyle,
    ObjectType,
    ISelectionFilter,
)
from Autodesk.Revit.Exceptions import OperationCanceledException


class ViewportSelectionFilter(ISelectionFilter):
    """Chỉ cho phép chọn các Viewport (mặt đứng, mặt cắt) trên Sheet hiện tại."""

    def __init__(self, doc, sheet_id):
        self.doc = doc
        self.sheet_id = sheet_id

    def AllowElement(self, elem):
        if isinstance(elem, Viewport) and elem.SheetId == self.sheet_id:
            view = self.doc.GetElement(elem.ViewId)
            return isinstance(view, ViewSection)
        return False

    def AllowReference(self, reference, position):
        return False


def get_datum_category_filter():
    return LogicalOrFilter(
        ElementCategoryFilter(BuiltInCategory.OST_Grids),
        ElementCategoryFilter(BuiltInCategory.OST_Levels),
    )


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


def run_in_model_view(uidoc, doc, active_view):
    """Chế độ cũ: quét khung trực tiếp trong mặt bằng, mặt đứng hoặc mặt cắt để bật/tắt từng đầu Bubble."""
    origin = active_view.Origin
    right = active_view.RightDirection
    up = active_view.UpDirection

    cat_filter = get_datum_category_filter()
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


def extract_supported_views_from_viewports(doc, viewports, sheet_id):
    """Trích xuất danh sách các view (ViewSection) duy nhất từ các Viewport trên Sheet."""
    views = []
    seen = set()
    for vp in viewports:
        if not isinstance(vp, Viewport) or vp.SheetId != sheet_id:
            continue
        view = doc.GetElement(vp.ViewId)
        if isinstance(view, ViewSection):
            key = str(view.Id)
            if key not in seen:
                seen.add(key)
                views.append(view)
    return views


def sheet_has_supported_viewports(doc, sheet):
    """Kiểm tra Sheet hiện tại có ít nhất một Viewport mặt đứng/mặt cắt hay không."""
    for vp_id in sheet.GetAllViewports():
        vp = doc.GetElement(vp_id)
        if isinstance(vp, Viewport):
            view = doc.GetElement(vp.ViewId)
            if isinstance(view, ViewSection):
                return True
    return False


def get_target_views_on_sheet(uidoc, doc, sheet):
    """
    Lấy danh sách view mặt đứng/mặt cắt cần xử lý trên Sheet:
    - Nếu người dùng đã chọn sẵn Viewport trước khi bấm lệnh thì dùng luôn.
    - Nếu chưa chọn sẵn thì nhắc chọn nhiều Viewport trên Sheet rồi nhấn Finish.
    """
    preselected_elems = [doc.GetElement(eid) for eid in uidoc.Selection.GetElementIds()]
    views = extract_supported_views_from_viewports(doc, preselected_elems, sheet.Id)
    if views:
        return views

    if not sheet_has_supported_viewports(doc, sheet):
        TaskDialog.Show(
            "Thông báo",
            "Sheet hiện tại không có Viewport mặt đứng hoặc mặt cắt nào."
        )
        return []

    refs = uidoc.Selection.PickObjects(
        ObjectType.Element,
        ViewportSelectionFilter(doc, sheet.Id),
        "Chọn các Viewport mặt đứng/mặt cắt trên Sheet rồi nhấn Finish trên thanh Options (Nhấn ESC để thoát)..."
    )
    picked_elems = [doc.GetElement(ref.ElementId) for ref in refs]
    return extract_supported_views_from_viewports(doc, picked_elems, sheet.Id)


def ask_sheet_bubble_action(views):
    """
    Hỏi người dùng muốn tắt hết hay bật hết Bubble Level trong các view đã chọn.
    Trả về: False (tắt hết), True (bật hết), hoặc None (hủy).
    """
    dialog = TaskDialog("Bubble Level (Sheet)")
    dialog.MainInstruction = "Chọn thao tác cho {0} view đã chọn:".format(len(views))

    max_preview = 8
    view_lines = ["- {0}".format(v.Name) for v in views[:max_preview]]
    if len(views) > max_preview:
        view_lines.append("... và {0} view khác".format(len(views) - max_preview))
    dialog.MainContent = "\n".join(view_lines)

    dialog.AddCommandLink(
        TaskDialogCommandLinkId.CommandLink1,
        "Tắt hết Bubble Level",
        "Ẩn toàn bộ đầu cao độ (Level) trong các view đã chọn (không chỉnh Grid)"
    )
    dialog.AddCommandLink(
        TaskDialogCommandLinkId.CommandLink2,
        "Bật hết Bubble Level",
        "Hiện toàn bộ đầu cao độ (Level) trong các view đã chọn (không chỉnh Grid)"
    )
    dialog.CommonButtons = TaskDialogCommonButtons.Cancel
    dialog.DefaultButton = TaskDialogResult.Cancel

    result = dialog.Show()
    if result == TaskDialogResult.CommandLink1:
        return False
    if result == TaskDialogResult.CommandLink2:
        return True
    return None


def set_all_level_bubbles_in_views(doc, views, show_bubble):
    """Bật hoặc tắt toàn bộ Bubble (End0 & End1) của mọi Level trong danh sách view (không chỉnh Grid)."""
    level_filter = ElementCategoryFilter(BuiltInCategory.OST_Levels)
    tx_name = "Show All Level Bubbles in Views" if show_bubble else "Hide All Level Bubbles in Views"
    changed_count = 0

    tx = Transaction(doc, tx_name)
    tx.Start()
    try:
        for view in views:
            levels = FilteredElementCollector(doc, view.Id).WherePasses(level_filter).ToElements()
            for level in levels:
                if not isinstance(level, Level):
                    continue
                try:
                    if not level.CanBeVisibleInView(view):
                        continue
                except Exception:
                    continue

                for end in (DatumEnds.End0, DatumEnds.End1):
                    try:
                        is_visible = level.IsBubbleVisibleInView(end, view)
                        if show_bubble and not is_visible:
                            level.ShowBubbleInView(end, view)
                            changed_count += 1
                        elif not show_bubble and is_visible:
                            level.HideBubbleInView(end, view)
                            changed_count += 1
                    except Exception:
                        pass

        tx.Commit()
    except Exception:
        if tx.HasStarted() and not tx.HasEnded():
            tx.RollBack()
        raise

    return changed_count


def run_in_sheet(uidoc, doc, sheet):
    """Chế độ Sheet (ngoài Viewport): chọn các Viewport rồi hỏi tắt hết / bật hết Bubble Level."""
    try:
        views = get_target_views_on_sheet(uidoc, doc, sheet)
        if not views:
            return

        show_bubble = ask_sheet_bubble_action(views)
        if show_bubble is None:
            return

        changed_count = set_all_level_bubbles_in_views(doc, views, show_bubble)
        if changed_count > 0:
            uidoc.RefreshActiveView()
        else:
            TaskDialog.Show(
                "Thông báo",
                "Không có Bubble Level nào thay đổi trong các view đã chọn."
            )
    except OperationCanceledException:
        # Nhấn ESC để thoát lệnh
        pass
    except Exception as ex:
        TaskDialog.Show("Lỗi thực thi", str(ex))


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if isinstance(active_view, (ViewPlan, ViewSection)):
        run_in_model_view(uidoc, doc, active_view)
    elif isinstance(active_view, ViewSheet):
        run_in_sheet(uidoc, doc, active_view)
    else:
        TaskDialog.Show(
            "Thông báo",
            "Vui lòng mở mặt bằng, mặt đứng, mặt cắt hoặc Sheet để sử dụng lệnh."
        )


if __name__ == "__main__":
    main()