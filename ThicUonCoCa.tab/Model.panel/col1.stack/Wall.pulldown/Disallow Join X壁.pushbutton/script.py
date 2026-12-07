# -*- coding: utf-8 -*-
__title__ = "Disallow Join X壁"
__doc__ = """tự động Disallow Join những đầu tường giao với tường khu vực."""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
# ==================================================
import math
import System
from Autodesk.Revit.DB import *
from pyrevit import forms


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
# ==================================================
uidoc = __revit__.ActiveUIDocument           # type: UIDocument
doc = __revit__.ActiveUIDocument.Document  # type: Document

# 50mm ~ 0.164 ft: Chỉ extend khi đầu tường thực sự rất sát mép tường "X"
MAX_EXTEND_MM = 50.0
MAX_EXTEND_DIST_FT = MAX_EXTEND_MM / 304.8

# Ngưỡng nhận diện đầu tường đang chạm/nối liền tường "X" (20mm)
JOIN_PROX_TOL_FT = 20.0 / 304.8

ANGLE_TOL_DEG = 5.0           # Sai số góc vuông góc cho phép
X_TOKEN = "X"                 # Ký tự nhận diện trong Type Name của tường đích
CASE_SENSITIVE_X = True       # True: chỉ khớp đúng chữ "X" hoa
ONLY_BASIC_WALL_FOR_X = True  # True: chỉ xét Basic Wall có Type chứa "X"


# ╔═╗╔═╗╔╦╗  ╔═╗╦  ╔═╗╔╦╗╔═╗╔╗╔╔╦╗╔═╗
# ║ ╦║╣  ║   ║╣ ║  ║╣ ║║║║╣ ║║║ ║ ╚═╗
# ╚═╝╚═╝ ╩   ╚═╝╩═╝╚═╝╩ ╩╚═╝╝╚╝ ╩ ╚═╝ HELPERS
# ==================================================
class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        for fmsg in failuresAccessor.GetFailureMessages():
            if fmsg.GetSeverity() == FailureSeverity.Warning:
                failuresAccessor.DeleteWarning(fmsg)
        return FailureProcessingResult.Continue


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


def _get_wall_type_name(wall):
    try:
        wtype = wall.WallType
        if wtype is None:
            wtype = doc.GetElement(wall.GetTypeId())
        if wtype is None:
            return u""
        param = wtype.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if param and param.AsString():
            return param.AsString()
        name = getattr(wtype, "Name", None)
        return name if name else u""
    except Exception:
        return u""


def _is_x_wall(wall):
    if not isinstance(wall, Wall):
        return False
    wtype = wall.WallType
    if wtype is None:
        return False
    if ONLY_BASIC_WALL_FOR_X and wtype.Kind != WallKind.Basic:
        return False
    tname = _get_wall_type_name(wall)
    if CASE_SENSITIVE_X:
        return X_TOKEN in tname
    return X_TOKEN.lower() in tname.lower()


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


def _pt_to_segment_info_2d(pt, seg_a, seg_b):
    ax, ay = seg_a.X, seg_a.Y
    bx, by = seg_b.X, seg_b.Y
    px, py = pt.X, pt.Y
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq < 1e-12:
        return math.hypot(px - ax, py - ay), 0.0
    raw_t = (wx * vx + wy * vy) / seg_len_sq
    t = max(0.0, min(1.0, raw_t))
    proj_x = ax + t * vx
    proj_y = ay + t * vy
    return math.hypot(px - proj_x, py - proj_y), raw_t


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

    if len(lines) < 2 and target_wall.Width > 1e-6:
        lines = []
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


def _collect_walls_by_scope(host_doc, scope_mode):
    if scope_mode == "active_view" and host_doc.ActiveView is not None:
        try:
            view_walls = [
                w
                for w in FilteredElementCollector(host_doc, host_doc.ActiveView.Id)
                .OfCategory(BuiltInCategory.OST_Walls)
                .WhereElementIsNotElementType()
                .ToElements()
                if isinstance(w, Wall)
            ]
            if view_walls:
                return view_walls
        except Exception:
            pass

    return [
        w
        for w in FilteredElementCollector(host_doc)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
        if isinstance(w, Wall)
    ]


def _get_joined_x_wall_ids_at_end(wall, end_idx, end_pt, x_walls):
    """
    Trả về tập ElementId của các tường "X" đang nối liền / nằm rất sát đầu `end_idx`.
    """
    x_ids = set(xw.Id for xw in x_walls)
    matched = set()

    try:
        loc = wall.Location
        if isinstance(loc, LocationCurve):
            for je in loc.ElementsAtJoin[end_idx]:
                if je.Id in x_ids:
                    matched.add(je.Id)
    except Exception:
        pass

    for xw in x_walls:
        if xw.Id == wall.Id:
            continue
        x_curve, xp0, xp1 = _get_wall_line_and_ends(xw)
        if x_curve is None:
            continue
        half_w = (xw.Width * 0.5) if xw.Width > 1e-6 else 0.0
        seg_dist, _ = _pt_to_segment_info_2d(end_pt, xp0, xp1)
        if seg_dist <= (half_w + JOIN_PROX_TOL_FT):
            matched.add(xw.Id)

    return matched


def _find_contact_finish_point_for_end(p0, p1, end_idx, x_walls, joined_x_ids):
    """
    Extend/trim khi đầu tường `end_pt` nằm rất sát (<= MAX_EXTEND_DIST_FT)
    hoặc đang chạm/xuyên nhẹ vào mép hoàn thiện tiếp xúc của tường "X" vuông góc,
    bao gồm cả trường hợp giao ở góc chữ L giữa hai tường "X".
    """
    end_pt = p0 if end_idx == 0 else p1
    keep_pt = p1 if end_idx == 0 else p0

    vec = XYZ(end_pt.X - keep_pt.X, end_pt.Y - keep_pt.Y, 0.0)
    wall_len = vec.GetLength()
    if wall_len < 1e-6:
        return None
    out_dir = vec.Normalize()
    ray_line = Line.CreateUnbound(XYZ(keep_pt.X, keep_pt.Y, end_pt.Z), out_dir)

    candidates = []

    for xw in x_walls:
        x_curve, xp0, xp1 = _get_wall_line_and_ends(xw)
        if x_curve is None:
            continue

        if not _are_perpendicular_2d(out_dir, x_curve.Direction):
            continue

        face_lines = _get_wall_finish_lines_2d(xw, end_pt.Z)
        if len(face_lines) < 2:
            continue

        wall_w = xw.Width if xw.Width > 1e-6 else 0.5
        x_len = _dist_2d(xp0, xp1)
        # Mở rộng phạm vi dọc trục tường "X" bằng 0.6 * bề dày tường để bắt được góc chữ L
        # (nơi đường tim tường "X" dừng ở tâm tường giao góc nhưng mép hoàn thiện vươn ra ngoài nửa bề dày)
        t_margin = ((wall_w * 0.6 + JOIN_PROX_TOL_FT) / x_len) if x_len > 1e-6 else 0.05

        face_hits = []
        for f_line in face_lines:
            inter_pt = _intersect_lines_2d_xy(ray_line, f_line)
            if inter_pt is None:
                continue

            _, raw_t = _pt_to_segment_info_2d(inter_pt, xp0, xp1)
            if raw_t < -t_margin or raw_t > (1.0 + t_margin):
                continue

            s_from_keep = (
                (inter_pt.X - keep_pt.X) * out_dir.X
                + (inter_pt.Y - keep_pt.Y) * out_dir.Y
            )
            snapped_pt = XYZ(
                keep_pt.X + out_dir.X * s_from_keep,
                keep_pt.Y + out_dir.Y * s_from_keep,
                end_pt.Z,
            )
            face_hits.append((s_from_keep, snapped_pt))

        if not face_hits:
            continue

        # face_hits[0] là mép hoàn thiện tiếp xúc (gần keep_pt hơn, không xuyên qua tường X)
        face_hits.sort(key=lambda item: item[0])
        near_s, near_pt = face_hits[0]

        if near_s <= 1e-3:
            continue

        # delta_from_end > 0: cần extend thêm; delta_from_end < 0: cần trim bớt
        delta_from_end = near_s - wall_len

        if delta_from_end > MAX_EXTEND_DIST_FT:
            continue
        if delta_from_end < -(wall_w + JOIN_PROX_TOL_FT):
            continue

        candidates.append((abs(delta_from_end), near_pt))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _set_wall_end_point(wall, end_idx, new_end_pt):
    curve, p0, p1 = _get_wall_line_and_ends(wall)
    if curve is None:
        return False
    if end_idx == 0:
        if _dist_2d(new_end_pt, p1) <= 1e-3:
            return False
        wall.Location.Curve = Line.CreateBound(new_end_pt, p1)
    else:
        if _dist_2d(p0, new_end_pt) <= 1e-3:
            return False
        wall.Location.Curve = Line.CreateBound(p0, new_end_pt)
    return True


def _process_all_walls(scope_mode):
    all_walls = _collect_walls_by_scope(doc, scope_mode)
    if not all_walls:
        forms.alert("Không tìm thấy tường nào trong phạm vi đã chọn.", title=__title__)
        return

    project_x_walls = [
        w
        for w in FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
        if _is_x_wall(w)
    ]

    if not project_x_walls:
        forms.alert(
            u'Không tìm thấy tường nào có Type chứa "{}" trong dự án.'.format(X_TOKEN),
            title=__title__
        )
        return

    x_wall_ids = set(xw.Id for xw in project_x_walls)

    disallowed_count = 0
    extended_trimmed_count = 0

    with Transaction(doc, __title__) as t:
        t.Start()
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(WarningSwallower())
        t.SetFailureHandlingOptions(opts)

        try:
            for wall in all_walls:
                if wall.Id in x_wall_ids:
                    continue

                w_curve, _, _ = _get_wall_line_and_ends(wall)
                if w_curve is None:
                    continue

                for end_idx in (0, 1):
                    cur_curve, cur_p0, cur_p1 = _get_wall_line_and_ends(wall)
                    if cur_curve is None:
                        break

                    cur_end_pt = cur_p0 if end_idx == 0 else cur_p1
                    joined_x_ids = _get_joined_x_wall_ids_at_end(
                        wall, end_idx, cur_end_pt, project_x_walls
                    )
                    target_finish_pt = _find_contact_finish_point_for_end(
                        cur_p0, cur_p1, end_idx, project_x_walls, joined_x_ids
                    )

                    if not joined_x_ids and target_finish_pt is None:
                        continue

                    if wall.Pinned:
                        wall.Pinned = False

                    if WallUtils.IsWallJoinAllowedAtEnd(wall, end_idx):
                        WallUtils.DisallowWallJoinAtEnd(wall, end_idx)
                        disallowed_count += 1
                        doc.Regenerate()

                    cur_curve, cur_p0, cur_p1 = _get_wall_line_and_ends(wall)
                    if cur_curve is None:
                        break
                    cur_end_pt = cur_p0 if end_idx == 0 else cur_p1
                    target_finish_pt = _find_contact_finish_point_for_end(
                        cur_p0, cur_p1, end_idx, project_x_walls, joined_x_ids
                    )

                    if target_finish_pt is not None and _dist_2d(target_finish_pt, cur_end_pt) > 1e-5:
                        try:
                            if _set_wall_end_point(wall, end_idx, target_finish_pt):
                                doc.Regenerate()
                                if WallUtils.IsWallJoinAllowedAtEnd(wall, end_idx):
                                    WallUtils.DisallowWallJoinAtEnd(wall, end_idx)
                                extended_trimmed_count += 1
                        except Exception:
                            pass

            doc.Regenerate()
            t.Commit()
        except Exception as ex:
            t.RollBack()
            forms.alert("Lỗi khi xử lý tường: {}".format(ex), title=__title__)
            return

    uidoc.RefreshActiveView()
    forms.alert(
        u"Hoàn tất!\n- Số đầu tường đã Disallow Join: {}\n- Số đầu tường đã Extend/Trim tới mép hoàn thiện tường '{}': {}".format(
            disallowed_count, X_TOKEN, extended_trimmed_count
        ),
        title=__title__
    )


# ╦ ╦╔╗╔ ╦╔═╗╦╔╗╔
# ║ ║║║║ ║║ ║║║║║
# ╚═╝╝╚╝╚╝╚═╝╩╝╚╝ MAIN
# ==================================================
def main():
    choice = forms.CommandSwitchWindow.show(
        ["View hiện hành (Active View)", "Toàn bộ dự án (Entire Project)"],
        message=u'Chọn phạm vi tự động Disallow Join & Extend/Trim tới mép hoàn thiện tường "{}":'.format(X_TOKEN)
    )
    if not choice:
        return

    scope_mode = "active_view" if choice.startswith("View") else "entire_project"
    _process_all_walls(scope_mode)


if __name__ == "__main__":
    main()