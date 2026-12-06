# -*- coding: utf-8 -*-
__title__ = "Disallow Join by Click"
__doc__ = """tự động Disallow Join những đầu tường bằng click."""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
# ==================================================
import math
import System
from Autodesk.Revit.DB import *
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import UIDocument, UIApplication
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from pyrevit import forms


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
# ==================================================
uidoc = __revit__.ActiveUIDocument           # type: UIDocument
doc = __revit__.ActiveUIDocument.Document  # type: Document
app = __revit__.Application                # type: UIApplication
selection = uidoc.Selection                # type: Selection

MAX_SNAP_DIST_FT = 30.0  # Phạm vi tối đa từ điểm click / đầu tường tới mép đích
ANGLE_TOL_DEG = 8.0      # Sai số góc vuông góc cho phép


# ╔═╗╔═╗╔╦╗  ╔═╗╦  ╔═╗╔╦╗╔═╗╔╗╔╔╦╗╔═╗
# ║ ╦║╣  ║   ║╣ ║  ║╣ ║║║║╣ ║║║ ║ ╚═╗
# ╚═╝╚═╝ ╩   ╚═╝╩═╝╚═╝╩ ╩╚═╝╝╚╝ ╩ ╚═╝ HELPERS
# ==================================================
class WallSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return (
            elem is not None
            and elem.Category is not None
            and elem.Category.Id == ElementId(BuiltInCategory.OST_Walls)
        )

    def AllowReference(self, reference, position):
        return True


def _dist_2d(pt_a, pt_b):
    return math.hypot(pt_a.X - pt_b.X, pt_a.Y - pt_b.Y)


def _get_wall_line_and_ends(wall):
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None, None, None
    curve = loc.Curve
    if not isinstance(curve, Line):
        return None, None, None
    return curve, curve.GetEndPoint(0), curve.GetEndPoint(1)


def _are_perpendicular_2d(dir_a, dir_b, tol_deg=ANGLE_TOL_DEG):
    va = XYZ(dir_a.X, dir_a.Y, 0.0)
    vb = XYZ(dir_b.X, dir_b.Y, 0.0)
    if va.GetLength() < 1e-9 or vb.GetLength() < 1e-9:
        return False
    va = va.Normalize()
    vb = vb.Normalize()
    dot = max(-1.0, min(1.0, abs(va.DotProduct(vb))))
    angle_deg = math.degrees(math.acos(dot))
    return abs(angle_deg - 90.0) <= tol_deg


def _intersect_lines_2d_xy(line_a, line_b):
    p1 = line_a.Origin
    d1 = line_a.Direction.Normalize()
    p2 = line_b.Origin
    d2 = line_b.Direction.Normalize()

    det = d1.X * d2.Y - d1.Y * d2.X
    if abs(det) < 1e-9:
        return None

    dx = p2.X - p1.X
    dy = p2.Y - p1.Y
    s = (dx * d2.Y - dy * d2.X) / det
    return XYZ(p1.X + d1.X * s, p1.Y + d1.Y * s, p1.Z)


def _get_wall_finish_lines_2d(target_wall, z_val):
    """
    Lấy 2 đường thẳng mép hoàn thiện ngoài cùng (Exterior & Interior) của target_wall
    thông qua HostObjectUtils.GetSideFaces (hoặc fallback về 2 biên bề dày tường).
    """
    loc = target_wall.Location
    if not isinstance(loc, LocationCurve):
        return []
    t_curve = loc.Curve
    if not isinstance(t_curve, Line):
        return []

    p0 = t_curve.GetEndPoint(0)
    p1 = t_curve.GetEndPoint(1)
    w_dir = XYZ(p1.X - p0.X, p1.Y - p0.Y, 0.0)
    if w_dir.GetLength() < 1e-9:
        return []
    w_dir = w_dir.Normalize()

    lines = []
    for shell_type in (ShellLayerType.Exterior, ShellLayerType.Interior):
        try:
            refs = HostObjectUtils.GetSideFaces(target_wall, shell_type)
        except Exception:
            refs = []

        for ref in refs:
            face = target_wall.GetGeometryObjectFromReference(ref)
            if not isinstance(face, PlanarFace):
                continue
            n = face.FaceNormal
            if abs(n.Z) > 1e-3:
                continue
            f_origin = XYZ(face.Origin.X, face.Origin.Y, z_val)
            lines.append(Line.CreateUnbound(f_origin, w_dir))

    if not lines and target_wall.Width > 1e-6:
        half_w = target_wall.Width * 0.5
        normal = XYZ(target_wall.Orientation.X, target_wall.Orientation.Y, 0.0)
        if normal.GetLength() < 1e-9:
            normal = w_dir.CrossProduct(XYZ.BasisZ).Normalize()
        else:
            normal = normal.Normalize()
        mid = XYZ((p0.X + p1.X) * 0.5, (p0.Y + p1.Y) * 0.5, z_val)
        lines.append(Line.CreateUnbound(mid + normal * half_w, w_dir))
        lines.append(Line.CreateUnbound(mid - normal * half_w, w_dir))

    return lines


def _get_solid_vertical_face_lines_2d(elem, wall_dir_2d, z_val):
    """
    Trích xuất các đường thẳng mặt đứng vuông góc với wall_dir_2d từ Solid thực tế
    (dành cho cột kết cấu hoặc tường không có LocationCurve).
    """
    lines = []
    opt = Options()
    opt.ComputeReferences = False
    opt.DetailLevel = ViewDetailLevel.Fine

    geom_elem = elem.get_Geometry(opt)
    if geom_elem is None:
        return lines

    def _collect_solids(g_elem):
        solids = []
        for g_obj in g_elem:
            if isinstance(g_obj, Solid) and g_obj.Volume > 1e-9:
                solids.append(g_obj)
            elif isinstance(g_obj, GeometryInstance):
                inst_geom = g_obj.GetInstanceGeometry()
                if inst_geom is not None:
                    solids.extend(_collect_solids(inst_geom))
        return solids

    for solid in _collect_solids(geom_elem):
        for face in solid.Faces:
            if not isinstance(face, PlanarFace):
                continue
            n = face.FaceNormal
            if abs(n.Z) > 1e-3:
                continue
            n_2d = XYZ(n.X, n.Y, 0.0)
            if n_2d.GetLength() < 1e-9:
                continue
            n_2d = n_2d.Normalize()

            if abs(n_2d.DotProduct(wall_dir_2d)) < math.cos(math.radians(ANGLE_TOL_DEG)):
                continue

            face_dir = n_2d.CrossProduct(XYZ.BasisZ).Normalize()
            origin_2d = XYZ(face.Origin.X, face.Origin.Y, z_val)
            lines.append(Line.CreateUnbound(origin_2d, face_dir))

    return lines


def _find_best_target_end_and_point(host_doc, clicked_wall, p0, p1, click_pt, wall_line):
    """
    Tìm giao điểm của đường thẳng tường `wall_line` với các mép hoàn thiện của tường/cột
    vuông góc trong Host sao cho gần vị trí click `click_pt` nhất, và chọn đầu tường
    (`end_idx = 0` hoặc `1`) gần giao điểm đó nhất.
    Trả về (end_idx, new_end_pt) hoặc (None, None).
    """
    axis_vec = XYZ(wall_line.Direction.X, wall_line.Direction.Y, 0.0)
    if axis_vec.GetLength() < 1e-9:
        return None, None
    axis_dir = axis_vec.Normalize()
    axis_line = Line.CreateUnbound(XYZ(p0.X, p0.Y, p0.Z), axis_dir)

    cat_filter = ElementMulticategoryFilter(
        System.Collections.Generic.List[BuiltInCategory]([
            BuiltInCategory.OST_Walls,
            BuiltInCategory.OST_StructuralColumns,
        ])
    )

    min_pt = XYZ(click_pt.X - MAX_SNAP_DIST_FT, click_pt.Y - MAX_SNAP_DIST_FT, p0.Z - 20.0)
    max_pt = XYZ(click_pt.X + MAX_SNAP_DIST_FT, click_pt.Y + MAX_SNAP_DIST_FT, p0.Z + 20.0)
    bb_filter = BoundingBoxIntersectsFilter(Outline(min_pt, max_pt))

    collector = (
        FilteredElementCollector(host_doc)
        .WherePasses(cat_filter)
        .WherePasses(bb_filter)
        .WhereElementIsNotElementType()
    )

    candidates = []

    for elem in collector:
        if elem.Id == clicked_wall.Id:
            continue

        face_lines = []
        if isinstance(elem, Wall):
            w_curve, _, _ = _get_wall_line_and_ends(elem)
            if w_curve is not None and _are_perpendicular_2d(axis_dir, w_curve.Direction):
                face_lines = _get_wall_finish_lines_2d(elem, p0.Z)
            if not face_lines:
                face_lines = _get_solid_vertical_face_lines_2d(elem, axis_dir, p0.Z)
        else:
            face_lines = _get_solid_vertical_face_lines_2d(elem, axis_dir, p0.Z)

        for f_line in face_lines:
            inter_pt = _intersect_lines_2d_xy(axis_line, f_line)
            if inter_pt is None:
                continue

            # Chiếu giao điểm lên đường thẳng qua p0 với giữ nguyên Z của p0
            proj_s = (
                (inter_pt.X - p0.X) * axis_dir.X
                + (inter_pt.Y - p0.Y) * axis_dir.Y
            )
            snapped_pt = XYZ(
                p0.X + axis_dir.X * proj_s,
                p0.Y + axis_dir.Y * proj_s,
                p0.Z,
            )

            dist_to_click = _dist_2d(snapped_pt, click_pt)
            if dist_to_click > MAX_SNAP_DIST_FT:
                continue

            d_to_p0 = _dist_2d(snapped_pt, p0)
            d_to_p1 = _dist_2d(snapped_pt, p1)

            if d_to_p0 <= d_to_p1:
                end_idx = 0
                move_dist = d_to_p0
                keep_dist = d_to_p1
            else:
                end_idx = 1
                move_dist = d_to_p1
                keep_dist = d_to_p0

            # Bỏ qua nếu điểm giao trùng đầu giữ lại (tránh làm độ dài tường bằng 0)
            if keep_dist <= 1e-4:
                continue

            candidates.append((dist_to_click, move_dist, end_idx, snapped_pt))

    if not candidates:
        return None, None

    candidates.sort(key=lambda x: (round(x[0], 4), x[1]))
    _, _, best_end_idx, best_pt = candidates[0]
    return best_end_idx, best_pt


def _process_single_wall_end(picked_ref):
    if picked_ref is None:
        return

    wall = doc.GetElement(picked_ref.ElementId)
    click_pt = picked_ref.GlobalPoint
    if not isinstance(wall, Wall) or click_pt is None:
        return

    wall_line, p0, p1 = _get_wall_line_and_ends(wall)
    if wall_line is None:
        forms.alert(
            "Only straight walls with a LocationCurve are supported.",
            title=__title__
        )
        return

    end_idx, new_end_pt = _find_best_target_end_and_point(
        doc, wall, p0, p1, click_pt, wall_line
    )

    if end_idx is None or new_end_pt is None:
        forms.alert(
            "No perpendicular finish face found near the clicked location.",
            title=__title__
        )
        return

    keep_end_pt = p1 if end_idx == 0 else p0

    with Transaction(doc, __title__) as t:
        t.Start()
        try:
            if wall.Pinned:
                wall.Pinned = False

            if WallUtils.IsWallJoinAllowedAtEnd(wall, end_idx):
                WallUtils.DisallowWallJoinAtEnd(wall, end_idx)

            if _dist_2d(new_end_pt, keep_end_pt) > 1e-6:
                if end_idx == 0:
                    new_line = Line.CreateBound(new_end_pt, keep_end_pt)
                else:
                    new_line = Line.CreateBound(keep_end_pt, new_end_pt)
                wall.Location.Curve = new_line
                doc.Regenerate()

                if WallUtils.IsWallJoinAllowedAtEnd(wall, end_idx):
                    WallUtils.DisallowWallJoinAtEnd(wall, end_idx)
                doc.Regenerate()

            t.Commit()
        except Exception as ex:
            t.RollBack()
            forms.alert("Error: {}".format(ex), title=__title__)


# ╦ ╦╔╗╔ ╦╔═╗╦╔╗╔
# ║ ║║║║ ║║ ║║║║║
# ╚═╝╝╚╝╚╝╚═╝╩╝╚╝ MAIN
# ==================================================
def main():
    while True:
        try:
            picked_ref = selection.PickObject(
                ObjectType.PointOnElement,
                WallSelectionFilter(),
                "Click near a wall end to Disallow Join & Extend/Trim to nearest finish face (ESC to exit)."
            )
        except OperationCanceledException:
            break
        except Exception:
            break

        _process_single_wall_end(picked_ref)
        uidoc.RefreshActiveView()


if __name__ == "__main__":
    main()