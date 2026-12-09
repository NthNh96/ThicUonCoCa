# -*- coding: utf-8 -*-
__title__ = "Join"
__doc__ = """Tự động Join Geometry giữa các tường:
- 2 tường song song gần sát nhau (tâm Core Centerline < 230mm).
- Các tường thẳng hàng nối tiếp nhau.
- Các tường vuông góc dạng ngã ba (đầu bị Disallow Join là yếu thế).
Không join các tường vuông góc đâm vào giữa thân tường chạy liên tục."""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
# ==================================================
import math
from Autodesk.Revit.DB import *
from pyrevit import forms


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
# ==================================================
uidoc = __revit__.ActiveUIDocument           # type: UIDocument
doc = __revit__.ActiveUIDocument.Document    # type: Document

MM_TO_FT = 1.0 / 304.8

# Ngưỡng khoảng cách tâm Core Centerline cho 2 tường song song (< 230mm)
PARALLEL_MAX_CORE_DIST_MM = 230.0
PARALLEL_MAX_CORE_DIST_FT = PARALLEL_MAX_CORE_DIST_MM * MM_TO_FT

# Sai số góc
PARALLEL_ANGLE_TOL_DEG = 2.0
PERP_ANGLE_TOL_DEG = 5.0
COS_PARALLEL_TOL = math.cos(math.radians(PARALLEL_ANGLE_TOL_DEG))
SIN_PERP_TOL = math.sin(math.radians(PERP_ANGLE_TOL_DEG))

# Các ngưỡng khoảng cách hình học
Z_OVERLAP_MIN_FT = 10.0 * MM_TO_FT          # Cao độ Z phải chồng nhau tối thiểu 10mm
PARALLEL_OVERLAP_MIN_FT = 10.0 * MM_TO_FT   # Đoạn chồng dọc trục tối thiểu cho 2 tường song song
COLLINEAR_LATERAL_TOL_FT = 15.0 * MM_TO_FT  # Sai số lệch ngang cho 2 tường thẳng hàng
COLLINEAR_MAX_GAP_FT = 250.0 * MM_TO_FT     # Khoảng cách tối đa giữa 2 đầu LocationCurve khi nối tiếp
BB_TOUCH_TOL_FT = 15.0 * MM_TO_FT           # Ngưỡng tiếp xúc BoundingBox 2D
END_JUNCTION_MARGIN_FT = 50.0 * MM_TO_FT    # Dung sai nhận diện đầu tường tại giao điểm ngã ba
FACE_OVERLAP_MIN_FT = 5.0 * MM_TO_FT        # Chiều rộng mặt cắt tối thiểu chồng nhau khi nối tiếp
SEARCH_MARGIN_FT = 260.0 * MM_TO_FT         # Biên quét nhanh Sweep-and-Prune trên trục X
GRID_CELL_SIZE_FT = 2.0                     # Kích thước ô lưới không gian (ft) cho tra cứu ngã ba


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


def _eid_val(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return eid.Value
    return eid.IntegerValue


def _dot2(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _dist2(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _bb_xy_distance(wa, wb):
    dx = max(0.0, max(wa.bb_min_x - wb.bb_max_x, wb.bb_min_x - wa.bb_max_x))
    dy = max(0.0, max(wa.bb_min_y - wb.bb_max_y, wb.bb_min_y - wa.bb_max_y))
    return math.hypot(dx, dy)


def _z_overlap(wa, wb):
    return min(wa.z_max, wb.z_max) - max(wa.z_min, wb.z_min)


def _intersect_lines_2d(p1, d1, p2, d2):
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-9:
        return None
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    s = (dx * d2[1] - dy * d2[0]) / det
    return (p1[0] + d1[0] * s, p1[1] + d1[1] * s)


def _get_wall_core_and_center_pts(wall, p0, p1, dir_2d, normal_2d):
    """
    Tính chính xác tọa độ 2D của 1 điểm nằm trên đường Core Centerline
    và 1 điểm nằm trên đường Wall Centerline, bất kể Location Line đặt ở đâu.
    """
    total_w = wall.Width if wall.Width > 1e-6 else 0.0
    ext_w = 0.0
    core_w = total_w
    dist_ext_to_core = total_w * 0.5

    try:
        cs = wall.WallType.GetCompoundStructure()
    except Exception:
        cs = None

    if cs is not None:
        try:
            layers = list(cs.GetLayers())
            if layers:
                cs_total = sum(layer.Width for layer in layers)
                if cs_total > 1e-6:
                    total_w = cs_total
                first_core = cs.GetFirstCoreLayerIndex()
                last_core = cs.GetLastCoreLayerIndex()
                if 0 <= first_core <= last_core < len(layers):
                    ext_w = sum(layers[i].Width for i in range(0, first_core))
                    core_w = sum(layers[i].Width for i in range(first_core, last_core + 1))
                    dist_ext_to_core = ext_w + core_w * 0.5
                else:
                    dist_ext_to_core = total_w * 0.5
        except Exception:
            pass

    # Ưu tiên lấy mặt Finish Exterior thực tế từ geometry tường
    try:
        refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
    except Exception:
        refs = []

    for ref in refs:
        try:
            face = wall.GetGeometryObjectFromReference(ref)
        except Exception:
            face = None
        if not isinstance(face, PlanarFace):
            continue
        fn = face.FaceNormal
        if abs(fn.Z) > 1e-3:
            continue
        fn_len = math.hypot(fn.X, fn.Y)
        if fn_len < 1e-6:
            continue
        n_ext = (fn.X / fn_len, fn.Y / fn_len)
        if abs(_dot2(n_ext, normal_2d)) < 0.9:
            continue
        fx, fy = face.Origin.X, face.Origin.Y
        core_pt = (
            fx - n_ext[0] * dist_ext_to_core,
            fy - n_ext[1] * dist_ext_to_core,
        )
        wall_pt = (
            fx - n_ext[0] * (total_w * 0.5),
            fy - n_ext[1] * (total_w * 0.5),
        )
        return core_pt, wall_pt, total_w

    # Fallback: tính từ LocationCurve + WALL_KEY_REF_PARAM + Orientation
    mid_x = 0.5 * (p0.X + p1.X)
    mid_y = 0.5 * (p0.Y + p1.Y)
    loc_line_val = 0
    try:
        param = wall.get_Parameter(BuiltInParameter.WALL_KEY_REF_PARAM)
        if param is not None:
            loc_line_val = param.AsInteger()
    except Exception:
        loc_line_val = 0

    if loc_line_val == 1:      # CoreCenterline
        x_loc = dist_ext_to_core
    elif loc_line_val == 2:    # FinishFaceExterior
        x_loc = 0.0
    elif loc_line_val == 3:    # FinishFaceInterior
        x_loc = total_w
    elif loc_line_val == 4:    # CoreExterior
        x_loc = ext_w
    elif loc_line_val == 5:    # CoreInterior
        x_loc = ext_w + core_w
    else:                      # 0: WallCenterline
        x_loc = total_w * 0.5

    core_shift = x_loc - dist_ext_to_core
    wall_shift = x_loc - total_w * 0.5
    core_pt = (
        mid_x + normal_2d[0] * core_shift,
        mid_y + normal_2d[1] * core_shift,
    )
    wall_pt = (
        mid_x + normal_2d[0] * wall_shift,
        mid_y + normal_2d[1] * wall_shift,
    )
    return core_pt, wall_pt, total_w


class WallInfo(object):
    __slots__ = (
        "wall",
        "id_int",
        "p0",
        "p1",
        "dir_2d",
        "normal_2d",
        "length_2d",
        "width",
        "core_pt",
        "wall_pt",
        "wc0",
        "wc1",
        "bb_min_x",
        "bb_min_y",
        "bb_max_x",
        "bb_max_y",
        "z_min",
        "z_max",
        "end_allowed",
        "end_join_ids",
        "in_group",
    )

    def __init__(self, wall):
        self.wall = wall
        self.id_int = _eid_val(wall.Id)
        self.in_group = (
            wall.GroupId is not None
            and wall.GroupId != ElementId.InvalidElementId
        )

        loc = wall.Location
        curve = loc.Curve
        ep0 = curve.GetEndPoint(0)
        ep1 = curve.GetEndPoint(1)
        self.p0 = (ep0.X, ep0.Y)
        self.p1 = (ep1.X, ep1.Y)

        dx = ep1.X - ep0.X
        dy = ep1.Y - ep0.Y
        self.length_2d = math.hypot(dx, dy)
        self.dir_2d = (dx / self.length_2d, dy / self.length_2d)

        orient = wall.Orientation
        olen = math.hypot(orient.X, orient.Y)
        if olen > 1e-6:
            self.normal_2d = (orient.X / olen, orient.Y / olen)
        else:
            self.normal_2d = (-self.dir_2d[1], self.dir_2d[0])

        self.core_pt, self.wall_pt, total_w = _get_wall_core_and_center_pts(
            wall, ep0, ep1, self.dir_2d, self.normal_2d
        )
        self.width = total_w if total_w > 1e-6 else (wall.Width if wall.Width > 1e-6 else 0.0)

        # Chiếu 2 đầu mút lên đường trục chính tâm Wall Centerline
        s0 = _dot2((self.p0[0] - self.wall_pt[0], self.p0[1] - self.wall_pt[1]), self.dir_2d)
        s1 = _dot2((self.p1[0] - self.wall_pt[0], self.p1[1] - self.wall_pt[1]), self.dir_2d)
        self.wc0 = (self.wall_pt[0] + self.dir_2d[0] * s0, self.wall_pt[1] + self.dir_2d[1] * s0)
        self.wc1 = (self.wall_pt[0] + self.dir_2d[0] * s1, self.wall_pt[1] + self.dir_2d[1] * s1)

        bb = wall.get_BoundingBox(None)
        self.bb_min_x = bb.Min.X
        self.bb_min_y = bb.Min.Y
        self.bb_max_x = bb.Max.X
        self.bb_max_y = bb.Max.Y
        self.z_min = bb.Min.Z
        self.z_max = bb.Max.Z

        try:
            a0 = bool(WallUtils.IsWallJoinAllowedAtEnd(wall, 0))
        except Exception:
            a0 = True
        try:
            a1 = bool(WallUtils.IsWallJoinAllowedAtEnd(wall, 1))
        except Exception:
            a1 = True
        self.end_allowed = (a0, a1)

        j0 = set()
        j1 = set()
        try:
            for je in loc.ElementsAtJoin[0]:
                jid = _eid_val(je.Id)
                if jid != self.id_int:
                    j0.add(jid)
        except Exception:
            pass
        try:
            for je in loc.ElementsAtJoin[1]:
                jid = _eid_val(je.Id)
                if jid != self.id_int:
                    j1.add(jid)
        except Exception:
            pass
        self.end_join_ids = (j0, j1)


def _build_wall_infos(walls):
    infos = []
    seen = set()
    for elem in walls:
        if not isinstance(elem, Wall):
            continue
        eid = _eid_val(elem.Id)
        if eid in seen:
            continue
        seen.add(eid)

        try:
            wtype = elem.WallType
            if wtype is None or wtype.Kind == WallKind.Curtain:
                continue
        except Exception:
            continue

        loc = elem.Location
        if not isinstance(loc, LocationCurve):
            continue
        curve = loc.Curve
        if not isinstance(curve, Line):
            continue
        ep0 = curve.GetEndPoint(0)
        ep1 = curve.GetEndPoint(1)
        if math.hypot(ep1.X - ep0.X, ep1.Y - ep0.Y) < 1e-4:
            continue

        bb = elem.get_BoundingBox(None)
        if bb is None:
            continue

        try:
            infos.append(WallInfo(elem))
        except Exception:
            continue
    return infos


def _build_spatial_grid(wall_infos, cell_size=GRID_CELL_SIZE_FT):
    """Lập chỉ mục ô lưới 2D cho các tường để tra cứu nhanh vùng lân cận điểm giao."""
    grid = {}
    inv = 1.0 / cell_size
    for wi in wall_infos:
        ix0 = int(math.floor((wi.bb_min_x - END_JUNCTION_MARGIN_FT) * inv))
        ix1 = int(math.floor((wi.bb_max_x + END_JUNCTION_MARGIN_FT) * inv))
        iy0 = int(math.floor((wi.bb_min_y - END_JUNCTION_MARGIN_FT) * inv))
        iy1 = int(math.floor((wi.bb_max_y + END_JUNCTION_MARGIN_FT) * inv))
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                key = (ix, iy)
                bucket = grid.get(key)
                if bucket is None:
                    grid[key] = [wi]
                else:
                    bucket.append(wi)
    return grid


def _query_grid_near_point(grid, pt, radius, cell_size=GRID_CELL_SIZE_FT):
    inv = 1.0 / cell_size
    ix0 = int(math.floor((pt[0] - radius) * inv))
    ix1 = int(math.floor((pt[0] + radius) * inv))
    iy0 = int(math.floor((pt[1] - radius) * inv))
    iy1 = int(math.floor((pt[1] + radius) * inv))
    result = []
    seen = set()
    for ix in range(ix0, ix1 + 1):
        for iy in range(iy0, iy1 + 1):
            bucket = grid.get((ix, iy))
            if not bucket:
                continue
            for wi in bucket:
                if wi.id_int not in seen:
                    seen.add(wi.id_int)
                    result.append(wi)
    return result


# ╔═╗╦  ╔═╗╔═╗╔═╗╦╔═╗╦╔═╗╔═╗╔╦╗╦╔═╗╔╗╔
# ║  ║  ╠═╣╚═╗╚═╗║╠╣ ║║  ╠═╣ ║ ║║ ║║║║
# ╚═╝╩═╝╩ ╩╚═╝╚═╝╩╚  ╩╚═╝╩ ╩ ╩ ╩╚═╝╝╚╝ CLASSIFICATION LOGIC
# ==================================================
def _parallel_perp_distances(wa, wb, ref_s, u):
    """
    Tính khoảng cách vuông góc giữa 2 đường Core Centerline và 2 đường Wall Centerline
    của 2 tường song song `wa`, `wb` tại tọa độ chiếu `ref_s` dọc theo hướng `u`.
    """
    n = (-u[1], u[0])

    # Tọa độ trên đường Core Centerline của wa tại ref_s
    sa_core = _dot2(wa.core_pt, u)
    pa_core = (
        wa.core_pt[0] + wa.dir_2d[0] * (ref_s - sa_core),
        wa.core_pt[1] + wa.dir_2d[1] * (ref_s - sa_core),
    )
    sb_core = _dot2(wb.core_pt, u)
    b_dir_aligned = wb.dir_2d if _dot2(wb.dir_2d, u) >= 0 else (-wb.dir_2d[0], -wb.dir_2d[1])
    pb_core = (
        wb.core_pt[0] + b_dir_aligned[0] * (ref_s - sb_core),
        wb.core_pt[1] + b_dir_aligned[1] * (ref_s - sb_core),
    )
    core_perp = abs(_dot2((pb_core[0] - pa_core[0], pb_core[1] - pa_core[1]), n))

    # Tọa độ trên đường Wall Centerline của wa & wb tại ref_s
    sa_wall = _dot2(wa.wall_pt, u)
    pa_wall = (
        wa.wall_pt[0] + wa.dir_2d[0] * (ref_s - sa_wall),
        wa.wall_pt[1] + wa.dir_2d[1] * (ref_s - sa_wall),
    )
    sb_wall = _dot2(wb.wall_pt, u)
    pb_wall = (
        wb.wall_pt[0] + b_dir_aligned[0] * (ref_s - sb_wall),
        wb.wall_pt[1] + b_dir_aligned[1] * (ref_s - sb_wall),
    )
    wall_perp = abs(_dot2((pb_wall[0] - pa_wall[0], pb_wall[1] - pa_wall[1]), n))

    return core_perp, wall_perp


def _nearest_end_pair(wa, wb):
    """Tìm cặp chỉ số đầu mút (endA, endB) gần nhau nhất giữa 2 tường."""
    ends_a = (wa.wc0, wa.wc1)
    ends_b = (wb.wc0, wb.wc1)
    best = (0, 0)
    best_d = 1e18
    for ia in (0, 1):
        for ib in (0, 1):
            d = _dist2(ends_a[ia], ends_b[ib])
            if d < best_d:
                best_d = d
                best = (ia, ib)
    return best[0], best[1]


def _resolve_strong_weak(wa, end_a, wb, end_b):
    """
    Xác định tường mạnh thế (cutting) và tường yếu thế (cut) dựa trên trạng thái Disallow Join:
    - Đầu tường bị Disallow Join là yếu thế.
    Trả về (strong_wall, weak_wall) hoặc (None, None) nếu cả hai cùng trạng thái.
    """
    allow_a = wa.end_allowed[end_a]
    allow_b = wb.end_allowed[end_b]
    if allow_a and (not allow_b):
        return wa.wall, wb.wall
    if (not allow_a) and allow_b:
        return wb.wall, wa.wall
    return None, None


def _check_parallel_or_collinear(wa, wb):
    """
    Kiểm tra cặp tường song song:
    - Trả về ("collinear", strong, weak) nếu là 2 tường thẳng hàng nối tiếp nhau.
    - Trả về ("parallel", None, None) nếu là 2 tường song song gần sát nhau (tâm Core < 230mm).
    - Trả về (None, None, None) nếu không thỏa điều kiện.
    """
    u = wa.dir_2d

    a0 = _dot2(wa.wc0, u)
    a1 = _dot2(wa.wc1, u)
    a_min, a_max = (a0, a1) if a0 <= a1 else (a1, a0)

    b0 = _dot2(wb.wc0, u)
    b1 = _dot2(wb.wc1, u)
    b_min, b_max = (b0, b1) if b0 <= b1 else (b1, b0)

    long_overlap = min(a_max, b_max) - max(a_min, b_min)
    long_gap = -long_overlap

    # Điểm chiếu tham chiếu trên trục u để đo khoảng cách vuông góc chính xác
    if long_overlap > 0.0:
        ref_s = 0.5 * (max(a_min, b_min) + min(a_max, b_max))
    else:
        ref_s = 0.5 * (min(a_max, b_max) + max(a_min, b_min))

    core_perp, wall_perp = _parallel_perp_distances(wa, wb, ref_s, u)

    half_sum_w = 0.5 * (wa.width + wb.width)
    half_diff_w = 0.5 * abs(wa.width - wb.width)
    min_w = min(wa.width, wb.width)
    min_len = min(wa.length_2d, wb.length_2d)

    # --- Quy tắc 2: Tường thẳng hàng nối tiếp nhau ---
    is_aligned = (
        (
            core_perp <= COLLINEAR_LATERAL_TOL_FT
            or wall_perp <= (half_diff_w + COLLINEAR_LATERAL_TOL_FT)
        )
        and wall_perp <= max(COLLINEAR_LATERAL_TOL_FT, half_sum_w - FACE_OVERLAP_MIN_FT)
    )
    is_end_to_end = (
        long_gap <= COLLINEAR_MAX_GAP_FT
        and long_overlap <= (min_w + END_JUNCTION_MARGIN_FT)
        and long_overlap < (min_len - FACE_OVERLAP_MIN_FT)
    )
    if is_aligned and is_end_to_end:
        if _bb_xy_distance(wa, wb) <= BB_TOUCH_TOL_FT:
            end_a, end_b = _nearest_end_pair(wa, wb)
            strong, weak = _resolve_strong_weak(wa, end_a, wb, end_b)
            return "collinear", strong, weak

    # --- Quy tắc 1: 2 tường song song gần sát nhau (khoảng cách tâm Core < 230mm) ---
    if long_overlap > PARALLEL_OVERLAP_MIN_FT and core_perp < PARALLEL_MAX_CORE_DIST_FT:
        return "parallel", None, None

    return None, None, None


def _end_info_to_point(wi, inter_pt):
    """
    Với điểm giao `inter_pt`, trả về:
    - end_idx: chỉ số đầu mút gần `inter_pt` nhất (0 hoặc 1)
    - dist_to_end: khoảng cách dọc trục từ `inter_pt` đến đầu mút gần nhất
    - out_dir: vector đơn vị 2D đi từ phía `inter_pt` dọc theo thân tường
    """
    s = _dot2((inter_pt[0] - wi.wc0[0], inter_pt[1] - wi.wc0[1]), wi.dir_2d)
    d0 = abs(s)
    d1 = abs(s - wi.length_2d)
    if d0 <= d1:
        return 0, d0, wi.dir_2d
    return 1, d1, (-wi.dir_2d[0], -wi.dir_2d[1])


def _has_third_wall_for_t_junction(wa, end_a, out_dir_a, wb, end_b, out_dir_b, inter_pt, spatial_grid):
    """
    Kiểm tra tại giao điểm `inter_pt` của 2 tường vuông góc `(wa, wb)` (cả hai đều ở đầu mút)
    có tồn tại tường thứ 3 `wc` hội tụ tạo thành ngã ba (như Hình 1) hay không:
    - `wc` thẳng hàng và đi ngược chiều với `wa` qua `inter_pt`, HOẶC
    - `wc` thẳng hàng và đi ngược chiều với `wb` qua `inter_pt`.
    """
    search_r = max(wa.width, wb.width) + END_JUNCTION_MARGIN_FT * 2.0
    neighbors = _query_grid_near_point(spatial_grid, inter_pt, search_r)

    for wc in neighbors:
        if wc.id_int == wa.id_int or wc.id_int == wb.id_int:
            continue
        if _z_overlap(wa, wc) <= Z_OVERLAP_MIN_FT or _z_overlap(wb, wc) <= Z_OVERLAP_MIN_FT:
            continue

        # Thử khớp wc đối diện thẳng hàng với wa (tạo ngã ba với nhánh vuông góc wb)
        if abs(_dot2(wc.dir_2d, wa.dir_2d)) >= COS_PARALLEL_TOL:
            end_c, dist_c, out_dir_c = _end_info_to_point(wc, inter_pt)
            if _dot2(out_dir_c, out_dir_a) < -0.9:
                end_pt_c = wc.wc0 if end_c == 0 else wc.wc1
                n_a = (-wa.dir_2d[1], wa.dir_2d[0])
                lat_c = abs(_dot2((end_pt_c[0] - inter_pt[0], end_pt_c[1] - inter_pt[1]), n_a))
                max_lat = 0.5 * (wa.width + wc.width) + END_JUNCTION_MARGIN_FT
                max_dist = 0.5 * wb.width + END_JUNCTION_MARGIN_FT
                if lat_c <= max_lat and dist_c <= max_dist:
                    if _bb_xy_distance(wc, wb) <= BB_TOUCH_TOL_FT or _bb_xy_distance(wc, wa) <= BB_TOUCH_TOL_FT:
                        return True

        # Thử khớp wc đối diện thẳng hàng với wb (tạo ngã ba với nhánh vuông góc wa)
        if abs(_dot2(wc.dir_2d, wb.dir_2d)) >= COS_PARALLEL_TOL:
            end_c, dist_c, out_dir_c = _end_info_to_point(wc, inter_pt)
            if _dot2(out_dir_c, out_dir_b) < -0.9:
                end_pt_c = wc.wc0 if end_c == 0 else wc.wc1
                n_b = (-wb.dir_2d[1], wb.dir_2d[0])
                lat_c = abs(_dot2((end_pt_c[0] - inter_pt[0], end_pt_c[1] - inter_pt[1]), n_b))
                max_lat = 0.5 * (wb.width + wc.width) + END_JUNCTION_MARGIN_FT
                max_dist = 0.5 * wa.width + END_JUNCTION_MARGIN_FT
                if lat_c <= max_lat and dist_c <= max_dist:
                    if _bb_xy_distance(wc, wa) <= BB_TOUCH_TOL_FT or _bb_xy_distance(wc, wb) <= BB_TOUCH_TOL_FT:
                        return True

    return False


def _check_perp_t_junction(wa, wb, spatial_grid):
    """
    Kiểm tra Quy tắc 3 & 4:
    - CHỈ join 2 tường vuông góc dạng ngã ba (Hình 1): giao điểm nằm tại đầu mút của CẢ HAI
      tường và có tường thứ 3 hội tụ tạo ngã ba.
    - KHÔNG join 2 tường vuông góc đâm vào giữa thân tường chạy liên tục (Hình 2).
    - Nếu đầu tường nào bị Disallow Join tại giao điểm thì tường đó là yếu thế (bị cắt).
    """
    if _bb_xy_distance(wa, wb) > BB_TOUCH_TOL_FT:
        return None, None, None

    inter_pt = _intersect_lines_2d(wa.wc0, wa.dir_2d, wb.wc0, wb.dir_2d)
    if inter_pt is None:
        return None, None, None

    end_a, dist_a, out_dir_a = _end_info_to_point(wa, inter_pt)
    end_b, dist_b, out_dir_b = _end_info_to_point(wb, inter_pt)

    # Bắt buộc giao điểm nằm ở đầu mút của CẢ HAI tường -> loại bỏ hoàn toàn Hình 2
    if dist_a > (wb.width * 0.5 + END_JUNCTION_MARGIN_FT):
        return None, None, None
    if dist_b > (wa.width * 0.5 + END_JUNCTION_MARGIN_FT):
        return None, None, None

    # Bắt buộc có tường thứ 3 hội tụ tại giao điểm -> đúng dạng ngã ba (Hình 1)
    if not _has_third_wall_for_t_junction(
        wa, end_a, out_dir_a, wb, end_b, out_dir_b, inter_pt, spatial_grid
    ):
        return None, None, None

    # Nếu cả 2 đầu đều đang Allow Join và đã Wall End Join góc L với nhau -> giữ nguyên
    if wa.end_allowed[end_a] and wb.end_allowed[end_b]:
        if (wb.id_int in wa.end_join_ids[end_a]) or (wa.id_int in wb.end_join_ids[end_b]):
            return None, None, None

    strong, weak = _resolve_strong_weak(wa, end_a, wb, end_b)
    return "t_junction", strong, weak


def _find_join_tasks(target_infos, context_infos):
    """
    Quét toàn bộ các cặp tường trong `target_infos` (dùng Sweep-and-Prune trên trục X)
    và dùng `context_infos` để nhận diện ngã ba 3 tường.
    Trả về danh sách tuple: (rule_type, wall_a, wall_b, strong_wall, weak_wall).
    """
    spatial_grid = _build_spatial_grid(context_infos)
    sorted_infos = sorted(target_infos, key=lambda wi: wi.bb_min_x)
    n = len(sorted_infos)

    tasks = []
    for i in range(n):
        wa = sorted_infos[i]
        if wa.in_group:
            continue
        max_x_limit = wa.bb_max_x + SEARCH_MARGIN_FT

        for j in range(i + 1, n):
            wb = sorted_infos[j]
            if wb.bb_min_x > max_x_limit:
                break

            if wb.in_group:
                continue

            # Kiểm tra nhanh Y và Z
            if (wb.bb_min_y > wa.bb_max_y + SEARCH_MARGIN_FT) or (wa.bb_min_y > wb.bb_max_y + SEARCH_MARGIN_FT):
                continue
            if _z_overlap(wa, wb) <= Z_OVERLAP_MIN_FT:
                continue

            abs_dot = abs(_dot2(wa.dir_2d, wb.dir_2d))

            if abs_dot >= COS_PARALLEL_TOL:
                rule_type, strong, weak = _check_parallel_or_collinear(wa, wb)
                if rule_type is not None:
                    tasks.append((rule_type, wa.wall, wb.wall, strong, weak))
            elif abs_dot <= SIN_PERP_TOL:
                rule_type, strong, weak = _check_perp_t_junction(wa, wb, spatial_grid)
                if rule_type is not None:
                    tasks.append((rule_type, wa.wall, wb.wall, strong, weak))

    return tasks


# ╔═╗╔═╗╦  ╦  ╔═╗╔═╗╔╦╗╦╔═╗╔╗╔
# ║  ║ ║║  ║  ║╣ ║   ║ ║║ ║║║║
# ╚═╝╚═╝╩═╝╩═╝╚═╝╚═╝ ╩ ╩╚═╝╝╚╝ COLLECTION & EXECUTION
# ==================================================
def _get_preselected_walls():
    walls = []
    try:
        sel_ids = uidoc.Selection.GetElementIds()
        for eid in sel_ids:
            elem = doc.GetElement(eid)
            if isinstance(elem, Wall):
                walls.append(elem)
    except Exception:
        pass
    return walls


def _collect_walls_in_active_view():
    if doc.ActiveView is None:
        return []
    try:
        return [
            w
            for w in FilteredElementCollector(doc, doc.ActiveView.Id)
            .OfCategory(BuiltInCategory.OST_Walls)
            .WhereElementIsNotElementType()
            .ToElements()
            if isinstance(w, Wall)
        ]
    except Exception:
        return []


def _collect_all_project_walls():
    return [
        w
        for w in FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
        if isinstance(w, Wall)
    ]


def _execute_join_tasks(tasks):
    stats = {
        "parallel": 0,
        "collinear": 0,
        "t_junction": 0,
        "switched": 0,
        "already_joined": 0,
        "failed": 0,
        "switch_failed": 0,
    }

    priority_pairs = []

    with TransactionGroup(doc, __title__) as tg:
        tg.Start()
        try:
            # --- Transaction 1: Thực hiện Join Geometry ---
            with Transaction(doc, u"{} - Join Geometry".format(__title__)) as t1:
                t1.Start()
                opts1 = t1.GetFailureHandlingOptions()
                opts1.SetFailuresPreprocessor(WarningSwallower())
                t1.SetFailureHandlingOptions(opts1)

                for rule_type, wall_a, wall_b, strong_wall, weak_wall in tasks:
                    if wall_a is None or wall_b is None:
                        continue
                    if not wall_a.IsValidObject or not wall_b.IsValidObject:
                        continue

                    first_elem = weak_wall if weak_wall is not None else wall_a
                    second_elem = strong_wall if strong_wall is not None else wall_b

                    try:
                        was_joined = JoinGeometryUtils.AreElementsJoined(doc, first_elem, second_elem)
                    except Exception:
                        was_joined = False

                    if not was_joined:
                        try:
                            JoinGeometryUtils.JoinGeometry(doc, first_elem, second_elem)
                            stats[rule_type] += 1
                        except Exception:
                            stats["failed"] += 1
                            continue
                    else:
                        stats["already_joined"] += 1

                    if strong_wall is not None and weak_wall is not None:
                        priority_pairs.append((strong_wall, weak_wall))

                doc.Regenerate()
                t1.Commit()

            # --- Transaction 2: Kiểm tra & đảo thứ tự cắt sau khi geometry đã commit ---
            # Với 2 Wall có Compound Layer trong Revit: để strong_wall giữ nguyên lớp hoàn thiện
            # và weak_wall (đầu Disallow Join) dừng phẳng ở mép ngoài (yếu thế),
            # cần IsCuttingElementInJoin(doc, strong_wall, weak_wall) == False.
            if priority_pairs:
                with Transaction(doc, u"{} - Switch Join Order".format(__title__)) as t2:
                    t2.Start()
                    opts2 = t2.GetFailureHandlingOptions()
                    opts2.SetFailuresPreprocessor(WarningSwallower())
                    t2.SetFailureHandlingOptions(opts2)

                    for strong_wall, weak_wall in priority_pairs:
                        if not strong_wall.IsValidObject or not weak_wall.IsValidObject:
                            continue
                        try:
                            if not JoinGeometryUtils.AreElementsJoined(doc, strong_wall, weak_wall):
                                continue
                            if JoinGeometryUtils.IsCuttingElementInJoin(doc, strong_wall, weak_wall):
                                JoinGeometryUtils.SwitchJoinOrder(doc, strong_wall, weak_wall)
                                stats["switched"] += 1
                        except Exception:
                            stats["switch_failed"] += 1

                    doc.Regenerate()
                    t2.Commit()

            tg.Assimilate()
        except Exception as ex:
            tg.RollBack()
            forms.alert(u"Lỗi khi Join tường: {}".format(ex), title=__title__)
            return None

    uidoc.RefreshActiveView()
    return stats


# ╦ ╦╔╗╔ ╦╔═╗╦╔╗╔
# ║ ║║║║ ║║ ║║║║║
# ╚═╝╝╚╝╚╝╚═╝╩╝╚╝ MAIN
# ==================================================
def main():
    preselected = _get_preselected_walls()
    options = []
    if len(preselected) >= 2:
        options.append(u"Các tường đang chọn ({} tường)".format(len(preselected)))
    options.append(u"View hiện hành (Active View)")
    options.append(u"Toàn bộ dự án (Entire Project)")

    choice = forms.CommandSwitchWindow.show(
        options,
        message=u"Chọn phạm vi tự động Join tường:"
    )
    if not choice:
        return

    if choice.startswith(u"Các tường"):
        target_walls = preselected
        context_walls = _collect_walls_in_active_view() or preselected
    elif choice.startswith(u"View"):
        target_walls = _collect_walls_in_active_view()
        context_walls = target_walls
    else:
        target_walls = _collect_all_project_walls()
        context_walls = target_walls

    if len(target_walls) < 2:
        forms.alert(u"Không tìm thấy đủ tường (>= 2 tường) trong phạm vi đã chọn.", title=__title__)
        return

    target_infos = _build_wall_infos(target_walls)
    if len(target_infos) < 2:
        forms.alert(u"Không tìm thấy đủ tường thẳng hợp lệ để xử lý.", title=__title__)
        return

    if context_walls is target_walls:
        context_infos = target_infos
    else:
        context_infos = _build_wall_infos(list(context_walls) + list(target_walls))

    tasks = _find_join_tasks(target_infos, context_infos)
    if not tasks:
        forms.alert(u"Không tìm thấy cặp tường nào thỏa điều kiện Join.", title=__title__)
        return

    stats = _execute_join_tasks(tasks)
    if stats is None:
        return

    total_new = stats["parallel"] + stats["collinear"] + stats["t_junction"]
    msg = (
        u"Hoàn tất Join tường!\n"
        u"- Tổng số cặp Join mới: {}\n"
        u"  + Song song gần sát (< 230mm): {}\n"
        u"  + Thẳng hàng nối tiếp: {}\n"
        u"  + Vuông góc ngã ba: {}\n"
        u"- Đảo thứ tự (Disallow Join yếu thế): {}\n"
        u"- Đã Join sẵn trước đó: {}"
    ).format(
        total_new,
        stats["parallel"],
        stats["collinear"],
        stats["t_junction"],
        stats["switched"],
        stats["already_joined"],
    )
    if stats["failed"] > 0:
        msg += u"\n- Không thể Join (bỏ qua): {}".format(stats["failed"])
    if stats["switch_failed"] > 0:
        msg += u"\n- Không thể đảo thứ tự cắt: {}".format(stats["switch_failed"])

    forms.alert(msg, title=__title__)


if __name__ == "__main__":
    main()
