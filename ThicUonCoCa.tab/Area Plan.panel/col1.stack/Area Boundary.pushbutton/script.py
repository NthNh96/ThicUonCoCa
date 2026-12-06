# -*- coding: utf-8 -*-
from __future__ import division

import math
from System.Collections.Generic import List
from pyrevit import revit, DB, UI, forms, script

__title__ = "Lines to Area\nBoundary"
__doc__ = (
    u"Chuyển Line hoặc Group chứa line được chọn thành Area Boundary Line trên Area Plan hiện hành, "
    u"xóa line gốc và tự động chia các ô hình học phức tạp thành hình đơn giản bằng Area Boundary nét đứt."
)

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView
output = script.get_output()

# Dung sai hình học 2D (đơn vị nội bộ Revit: feet, 1 ft = 304.8 mm)
PT_CLUSTER_TOL = 1e-3      # ~0.30 mm: gom đỉnh trùng tại giao điểm
SHORT_EDGE_TOL = 3e-3      # ~0.91 mm: bỏ đoạn siêu ngắn dưới ngưỡng Revit
MIN_CUT_LEN = 1e-2         # ~3.05 mm: chiều dài tối thiểu của đường chia thêm
MIN_FACE_AREA = 1e-3       # ~93 mm2: bỏ qua khe hở sai số rất nhỏ
ANG_TOL = 3e-3             # ~0.17 độ: dung sai kiểm tra song song / vuông góc / thẳng hàng
TOUCH_SEED_TOL = 5e-2      # ~15 mm: khoảng cách nhận diện ô liên quan tới boundary vừa xử lý

DASH_PATTERN_NAME = "3HA01"
DASH_LINE_WEIGHT = 3


def get_element_id_val(elem_id):
    if elem_id is None:
        return -1
    return elem_id.IntegerValue if hasattr(elem_id, "IntegerValue") else elem_id.Value


AREA_SCHEME_LINES_CAT_ID = get_element_id_val(
    DB.ElementId(DB.BuiltInCategory.OST_AreaSchemeLines)
)


def is_area_boundary_element(elem):
    if elem is None or elem.Category is None:
        return False
    return get_element_id_val(elem.Category.Id) == AREA_SCHEME_LINES_CAT_ID


class LineOrGroupSelectionFilter(UI.Selection.ISelectionFilter):
    """Cho phép chọn Line (CurveElement, kể cả Area Boundary hiện hữu) hoặc Group chứa line."""

    def AllowElement(self, elem):
        if isinstance(elem, DB.CurveElement):
            return True
        if isinstance(elem, DB.Group):
            return True
        return False

    def AllowReference(self, reference, position):
        return False


def collect_curve_elements(elem, document, source_curves_out, existing_ab_out, seen_ids):
    """Phân loại CurveElement thường (cần chuyển đổi) và AreaBoundaryLine có sẵn."""
    if elem is None or not elem.IsValidObject:
        return

    eid_val = get_element_id_val(elem.Id)
    if isinstance(elem, DB.CurveElement):
        geom_curve = elem.GeometryCurve
        if geom_curve is not None and geom_curve.Length > 1e-6:
            if eid_val not in seen_ids:
                seen_ids.add(eid_val)
                if is_area_boundary_element(elem):
                    existing_ab_out.append(elem)
                else:
                    source_curves_out.append(elem)
        return

    if isinstance(elem, DB.Group):
        for mid in elem.GetMemberIds():
            member = document.GetElement(mid)
            collect_curve_elements(member, document, source_curves_out, existing_ab_out, seen_ids)


def project_curve_to_z(curve, z_val):
    """Đưa curve về cao độ Z của mặt bằng (giữ nguyên tọa độ XY)."""
    if curve is None:
        return None
    if isinstance(curve, DB.Line):
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        a = DB.XYZ(p0.X, p0.Y, z_val)
        b = DB.XYZ(p1.X, p1.Y, z_val)
        if a.DistanceTo(b) < 1e-6:
            return None
        return DB.Line.CreateBound(a, b)

    if isinstance(curve, DB.Arc):
        if curve.IsClosed:
            center = curve.Center
            c_xy = DB.XYZ(center.X, center.Y, z_val)
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, c_xy)
            return DB.Arc.Create(plane, curve.Radius, 0.0, 2.0 * math.pi)
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        pm = curve.Evaluate(0.5, True)
        a = DB.XYZ(p0.X, p0.Y, z_val)
        b = DB.XYZ(p1.X, p1.Y, z_val)
        m = DB.XYZ(pm.X, pm.Y, z_val)
        if a.DistanceTo(b) < 1e-6:
            return None
        return DB.Arc.Create(a, b, m)

    pts = curve.Tessellate()
    if not pts or len(pts) < 2:
        return None
    flat_pts = [DB.XYZ(p.X, p.Y, z_val) for p in pts]
    clean_pts = [flat_pts[0]]
    for pt in flat_pts[1:]:
        if pt.DistanceTo(clean_pts[-1]) > 1e-6:
            clean_pts.append(pt)
    if len(clean_pts) < 2:
        return None
    return DB.PolyLine.Create(clean_pts)


# ---------------------------------------------------------------------------
# Graphic Override Helpers (Nét đứt 3HA01, màu Đen, Weight 3)
# ---------------------------------------------------------------------------

def get_or_create_dashed_pattern_id(document):
    """Tìm LinePattern '3HA01'; nếu chưa có trong file thì tìm nét đứt tương đương hoặc tạo '3HA01'."""
    pat_elem = DB.LinePatternElement.GetLinePatternElementByName(document, DASH_PATTERN_NAME)
    if pat_elem is not None:
        return pat_elem.Id

    all_patterns = DB.FilteredElementCollector(document).OfClass(DB.LinePatternElement).ToElements()
    for pe in all_patterns:
        if pe.Name and pe.Name.strip().upper() == DASH_PATTERN_NAME:
            return pe.Id

    fallback_keywords = ("3HA", "HA01", u"破線", "DASH", "HIDDEN", "NET DUT")
    for kw in fallback_keywords:
        for pe in all_patterns:
            name_up = (pe.Name or "").upper()
            if kw in name_up:
                return pe.Id

    try:
        lp = DB.LinePattern(DASH_PATTERN_NAME)
        segs = List[DB.LinePatternSegment]()
        segs.Add(DB.LinePatternSegment(DB.LinePatternSegmentType.Dash, 3.0 / 304.8))
        segs.Add(DB.LinePatternSegment(DB.LinePatternSegmentType.Space, 1.5 / 304.8))
        lp.SetSegments(segs)
        created_pe = DB.LinePatternElement.Create(document, lp)
        return created_pe.Id
    except Exception:
        return DB.ElementId.InvalidElementId


def build_dashed_override_settings(document):
    """Tạo OverrideGraphicSettings giống hộp thoại View Specific Element Graphics: 3HA01, Black, Weight 3."""
    ogs = DB.OverrideGraphicSettings()
    ogs.SetProjectionLineColor(DB.Color(0, 0, 0))
    ogs.SetProjectionLineWeight(DASH_LINE_WEIGHT)
    pat_id = get_or_create_dashed_pattern_id(document)
    if pat_id is not None and pat_id != DB.ElementId.InvalidElementId:
        ogs.SetProjectionLinePatternId(pat_id)
    return ogs


# ---------------------------------------------------------------------------
# 2D Computational Geometry & Planar Face Extraction
# ---------------------------------------------------------------------------

def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


def _dot(ax, ay, bx, by):
    return ax * bx + ay * by


def poly_area(pts):
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def point_in_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            xc = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < xc:
                inside = not inside
        j = i
    return inside


def dist_pt_to_seg(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-16:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / l2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def point_strictly_in_poly(pt, poly, boundary_tol=1e-5):
    if not point_in_poly(pt, poly):
        return False
    px, py = pt
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        if dist_pt_to_seg(px, py, ax, ay, bx, by) <= boundary_tol:
            return False
    return True


def simplify_polygon(pts, dup_tol=SHORT_EDGE_TOL, ang_tol=ANG_TOL):
    """Đưa đa giác về chiều ngược kim đồng hồ (CCW), gộp đỉnh trùng/đoạn quá ngắn và bỏ đỉnh thẳng hàng."""
    if not pts or len(pts) < 3:
        return []

    cleaned = []
    for p in pts:
        if not cleaned or math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > 1e-6:
            cleaned.append((float(p[0]), float(p[1])))
    while len(cleaned) > 1 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-6:
        cleaned.pop()

    if len(cleaned) < 3:
        return []

    changed = True
    while changed and len(cleaned) >= 3:
        changed = False
        out = []
        n = len(cleaned)
        for i in range(n):
            x0, y0 = cleaned[(i - 1) % n]
            x1, y1 = cleaned[i]
            x2, y2 = cleaned[(i + 1) % n]
            ux, uy = x1 - x0, y1 - y0
            vx, vy = x2 - x1, y2 - y1
            lu = math.hypot(ux, uy)
            lv = math.hypot(vx, vy)
            if lu <= 1e-6 or lv <= 1e-6:
                changed = True
                continue
            sin_a = abs(_cross(ux, uy, vx, vy)) / (lu * lv)
            cos_a = _dot(ux, uy, vx, vy) / (lu * lv)
            if sin_a <= ang_tol and cos_a > 0.0:
                changed = True
                continue
            if sin_a <= ang_tol and cos_a < -0.9999:
                changed = True
                continue
            out.append((x1, y1))
        cleaned = out
        if len(cleaned) < 3:
            return []

        n = len(cleaned)
        shortest_i = -1
        shortest_l = dup_tol
        for i in range(n):
            a = cleaned[i]
            b = cleaned[(i + 1) % n]
            l = math.hypot(b[0] - a[0], b[1] - a[1])
            if l < shortest_l:
                shortest_l = l
                shortest_i = i
        if shortest_i >= 0 and len(cleaned) > 3:
            i = shortest_i
            j = (i + 1) % n
            mx = 0.5 * (cleaned[i][0] + cleaned[j][0])
            my = 0.5 * (cleaned[i][1] + cleaned[j][1])
            cleaned[i] = (mx, my)
            cleaned.pop(j)
            changed = True

    area = poly_area(cleaned)
    if abs(area) <= MIN_FACE_AREA:
        return []
    if area < 0.0:
        cleaned.reverse()
    return cleaned


def is_allowed_simple_shape(pts, ang_tol=ANG_TOL):
    """Kiểm tra đa giác có phải Hình vuông, Hình chữ nhật, Hình thang vuông, hoặc Hình tam giác."""
    simp = simplify_polygon(pts, ang_tol=ang_tol)
    n = len(simp)
    if n < 3 or n > 4:
        return False

    dirs = []
    for i in range(n):
        x1, y1 = simp[i]
        x2, y2 = simp[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        l = math.hypot(dx, dy)
        if l <= 1e-6:
            return False
        dirs.append((dx / l, dy / l))

    # Đa giác phải lồi
    for i in range(n):
        d_prev = dirs[(i - 1) % n]
        d_curr = dirs[i]
        if _cross(d_prev[0], d_prev[1], d_curr[0], d_curr[1]) <= -ang_tol:
            return False

    # 3 cạnh lồi -> Hình tam giác
    if n == 3:
        return True

    # 4 cạnh lồi -> Hình vuông / Hình chữ nhật / Hình thang vuông:
    # Có ít nhất 1 cặp cạnh đối song song VÀ có ít nhất 1 cạnh bên vuông góc với 2 đáy đó.
    d0, d1, d2, d3 = dirs

    if abs(_cross(d0[0], d0[1], d2[0], d2[1])) <= ang_tol and _dot(d0[0], d0[1], d2[0], d2[1]) < 0.0:
        leg1_perp = (
            abs(_dot(d1[0], d1[1], d0[0], d0[1])) <= ang_tol
            and abs(_dot(d1[0], d1[1], d2[0], d2[1])) <= ang_tol
        )
        leg3_perp = (
            abs(_dot(d3[0], d3[1], d0[0], d0[1])) <= ang_tol
            and abs(_dot(d3[0], d3[1], d2[0], d2[1])) <= ang_tol
        )
        if leg1_perp or leg3_perp:
            return True

    if abs(_cross(d1[0], d1[1], d3[0], d3[1])) <= ang_tol and _dot(d1[0], d1[1], d3[0], d3[1]) < 0.0:
        leg0_perp = (
            abs(_dot(d0[0], d0[1], d1[0], d1[1])) <= ang_tol
            and abs(_dot(d0[0], d0[1], d3[0], d3[1])) <= ang_tol
        )
        leg2_perp = (
            abs(_dot(d2[0], d2[1], d1[0], d1[1])) <= ang_tol
            and abs(_dot(d2[0], d2[1], d3[0], d3[1])) <= ang_tol
        )
        if leg0_perp or leg2_perp:
            return True

    return False


def _split_segments_2d(segs):
    """Chia nhỏ toàn bộ đoạn thẳng tại các giao điểm chữ T, chữ X và đoạn chồng lấp."""
    n = len(segs)
    if n == 0:
        return []

    meta = []
    bboxes = []
    for (px, py), (qx, qy) in segs:
        dx, dy = qx - px, qy - py
        l2 = dx * dx + dy * dy
        if l2 <= 1e-12:
            meta.append(None)
            bboxes.append(None)
            continue
        meta.append((px, py, qx, qy, dx, dy, l2, math.sqrt(l2)))
        bboxes.append((min(px, qx), min(py, qy), max(px, qx), max(py, qy)))

    eps_bb = PT_CLUSTER_TOL * 2.0
    out = []
    for i in range(n):
        mi = meta[i]
        if mi is None:
            continue
        px, py, qx, qy, dx, dy, l2, L = mi
        ix0, iy0, ix1, iy1 = bboxes[i]
        ts = [0.0, 1.0]

        for j in range(n):
            if j == i or meta[j] is None:
                continue
            bx0, by0, bx1, by1 = bboxes[j]
            if ix1 < bx0 - eps_bb or bx1 < ix0 - eps_bb or iy1 < by0 - eps_bb or by1 < iy0 - eps_bb:
                continue
            rx, ry, sx, sy, ex, ey, _, E = meta[j]
            den = _cross(dx, dy, ex, ey)
            wx, wy = rx - px, ry - py
            if abs(den) > 1e-9 * L * E:
                t = _cross(wx, wy, ex, ey) / den
                u = _cross(wx, wy, dx, dy) / den
                tol_t = PT_CLUSTER_TOL / max(L, 1e-6)
                tol_u = PT_CLUSTER_TOL / max(E, 1e-6)
                if -tol_t <= t <= 1.0 + tol_t and -tol_u <= u <= 1.0 + tol_u:
                    ts.append(max(0.0, min(1.0, t)))
            else:
                dist_line = abs(_cross(wx, wy, dx, dy)) / L
                if dist_line <= PT_CLUSTER_TOL:
                    tol_t = PT_CLUSTER_TOL / max(L, 1e-6)
                    for vx, vy in ((rx, ry), (sx, sy)):
                        tv = ((vx - px) * dx + (vy - py) * dy) / l2
                        if -tol_t <= tv <= 1.0 + tol_t:
                            ts.append(max(0.0, min(1.0, tv)))

        ts_sorted = sorted(ts)
        uniq_ts = [ts_sorted[0]]
        for t in ts_sorted[1:]:
            if (t - uniq_ts[-1]) * L > PT_CLUSTER_TOL * 0.5:
                uniq_ts.append(t)

        pts = [(px + t * dx, py + t * dy) for t in uniq_ts]
        for k in range(len(pts) - 1):
            a, b = pts[k], pts[k + 1]
            if math.hypot(b[0] - a[0], b[1] - a[1]) > PT_CLUSTER_TOL * 0.5:
                out.append((a, b))
    return out


def extract_faces_with_holes(segs):
    """Trích xuất danh sách các miền kín (outer_ccw, [hole_cw, ...]) từ mạng lưới đoạn thẳng 2D."""
    pieces = _split_segments_2d(segs)
    if not pieces:
        return []

    coords = []
    buckets = {}
    cell = PT_CLUSTER_TOL * 2.0

    def get_nid(pt):
        px, py = pt
        gx = int(math.floor(px / cell))
        gy = int(math.floor(py / cell))
        for ix in (gx - 1, gx, gx + 1):
            for iy in (gy - 1, gy, gy + 1):
                for idx in buckets.get((ix, iy), ()):
                    cx, cy = coords[idx]
                    if math.hypot(px - cx, py - cy) <= PT_CLUSTER_TOL:
                        return idx
        new_idx = len(coords)
        coords.append((px, py))
        buckets.setdefault((gx, gy), []).append(new_idx)
        return new_idx

    adj = {}
    for a, b in pieces:
        u = get_nid(a)
        v = get_nid(b)
        if u != v:
            adj.setdefault(u, set()).add(v)
            adj.setdefault(v, set()).add(u)

    # Cắt bỏ các nhánh cụt (đỉnh bậc 0 / bậc 1 không tạo miền kín)
    changed = True
    while changed:
        changed = False
        for u in list(adj.keys()):
            nbrs = adj.get(u)
            if not nbrs:
                adj.pop(u, None)
                changed = True
            elif len(nbrs) == 1:
                v = next(iter(nbrs))
                adj.pop(u, None)
                if v in adj:
                    adj[v].discard(u)
                changed = True

    if not adj:
        return []

    adj_ccw = {}
    pos_in_adj = {}
    for u, nbrs in adj.items():
        ux, uy = coords[u]
        ordered = sorted(nbrs, key=lambda w: math.atan2(coords[w][1] - uy, coords[w][0] - ux))
        adj_ccw[u] = ordered
        pos_in_adj[u] = {w: idx for idx, w in enumerate(ordered)}

    visited = set()
    pos_faces = []
    neg_loops = []

    max_total_half_edges = sum(len(x) for x in adj_ccw.values()) + 5

    for u in adj_ccw:
        for v in adj_ccw[u]:
            if (u, v) in visited:
                continue
            cyc = []
            cu, cv = u, v
            valid = False
            for _ in range(max_total_half_edges):
                if (cu, cv) in visited:
                    if cu == u and cv == v:
                        valid = True
                    break
                visited.add((cu, cv))
                cyc.append(coords[cu])
                nbrs_v = adj_ccw[cv]
                k = pos_in_adj[cv][cu]
                nxt = nbrs_v[(k - 1) % len(nbrs_v)]
                cu, cv = cv, nxt
                if cu == u and cv == v:
                    valid = True
                    break

            if valid and len(cyc) >= 3:
                a = poly_area(cyc)
                if a > MIN_FACE_AREA:
                    pos_faces.append([a, cyc, []])
                elif a < -MIN_FACE_AREA:
                    neg_loops.append((abs(a), cyc))

    pos_faces.sort(key=lambda item: item[0])
    for neg_area, neg_cyc in neg_loops:
        test_pt = neg_cyc[0]
        for f_area, f_cyc, f_holes in pos_faces:
            if f_area <= neg_area:
                continue
            if point_in_poly(test_pt, f_cyc):
                f_holes.append(neg_cyc)
                break

    return [(f_cyc, f_holes) for _, f_cyc, f_holes in pos_faces]


# ---------------------------------------------------------------------------
# Polygon Subdivision Engine
# ---------------------------------------------------------------------------

def _dominant_axes(pts):
    """Xác định hệ trục trực giao chính (u_dir, v_dir); ưu tiên trục X/Y chuẩn nếu có cạnh song song."""
    world_aligned_len = 0.0
    total_len = 0.0
    best_len = -1.0
    best_dir = (1.0, 0.0)

    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        l = math.hypot(dx, dy)
        if l <= 1e-6:
            continue
        total_len += l
        ux, uy = dx / l, dy / l
        if abs(uy) <= ANG_TOL or abs(ux) <= ANG_TOL:
            world_aligned_len += l
        if l > best_len:
            best_len = l
            best_dir = (ux, uy)

    if world_aligned_len > 0.05 * max(total_len, 1e-6):
        return (1.0, 0.0), (0.0, 1.0)

    ux, uy = best_dir
    cands = [(ux, uy), (-uy, ux), (-ux, -uy), (uy, -ux)]
    u_dir = max(cands, key=lambda d: d[0])
    v_dir = (-u_dir[1], u_dir[0])
    return u_dir, v_dir


def _is_near_point_set(pt, pt_list, tol=SHORT_EDGE_TOL * 2.0):
    if not pt_list:
        return False
    px, py = pt
    for qx, qy in pt_list:
        if abs(px - qx) <= tol and abs(py - qy) <= tol:
            if math.hypot(px - qx, py - qy) <= tol:
                return True
    return False


def _ray_first_hit_on_poly(origin, d_vec, poly, src_vertex_idx):
    """Bắn tia từ poly[src_vertex_idx] theo hướng d_vec và trả về điểm chạm biên đầu tiên hợp lệ."""
    ox, oy = origin
    dx, dy = d_vec
    n = len(poly)
    skip_edges = ((src_vertex_idx - 1) % n, src_vertex_idx)

    best_t = None
    best_pt = None
    best_edge_idx = -1
    best_vertex_idx = -1

    for i in range(n):
        if i in skip_edges:
            continue
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        ex, ey = bx - ax, by - ay
        el = math.hypot(ex, ey)
        if el <= 1e-8:
            continue
        den = _cross(dx, dy, ex, ey)
        if abs(den) <= 1e-9 * el:
            continue
        wx, wy = ax - ox, ay - oy
        t = _cross(wx, wy, ex, ey) / den
        u = _cross(wx, wy, dx, dy) / den
        if t <= SHORT_EDGE_TOL:
            continue
        tol_u = SHORT_EDGE_TOL / el
        if -tol_u <= u <= 1.0 + tol_u:
            u_clamped = max(0.0, min(1.0, u))
            if best_t is None or t < best_t:
                best_t = t
                if u_clamped * el <= SHORT_EDGE_TOL * 1.5:
                    best_pt = (ax, ay)
                    best_vertex_idx = i
                elif (1.0 - u_clamped) * el <= SHORT_EDGE_TOL * 1.5:
                    best_pt = (bx, by)
                    best_vertex_idx = (i + 1) % n
                else:
                    best_pt = (ax + u_clamped * ex, ay + u_clamped * ey)
                    best_vertex_idx = -1
                best_edge_idx = i

    if best_t is None or best_t < MIN_CUT_LEN:
        return None

    for frac in (0.15, 0.50, 0.85):
        sx = ox + frac * (best_pt[0] - ox)
        sy = oy + frac * (best_pt[1] - oy)
        if not point_strictly_in_poly((sx, sy), poly):
            return None

    for k, (vx, vy) in enumerate(poly):
        if k == src_vertex_idx or k == best_vertex_idx:
            continue
        if math.hypot(vx - ox, vy - oy) <= SHORT_EDGE_TOL * 2.0:
            continue
        if math.hypot(vx - best_pt[0], vy - best_pt[1]) <= SHORT_EDGE_TOL * 2.0:
            continue
        if dist_pt_to_seg(vx, vy, ox, oy, best_pt[0], best_pt[1]) <= SHORT_EDGE_TOL:
            return None

    return best_pt, best_edge_idx, best_vertex_idx, best_t


def _split_poly_by_chord(poly, idx_a, hit_pt, hit_edge_idx, hit_vertex_idx):
    """Tách đa giác CCW theo dây cung từ đỉnh idx_a tới hit_pt."""
    n = len(poly)
    if hit_vertex_idx >= 0:
        idx_b = hit_vertex_idx
        if idx_b == idx_a or idx_b == (idx_a + 1) % n or idx_a == (idx_b + 1) % n:
            return None
        p1 = []
        curr = idx_a
        while True:
            p1.append(poly[curr])
            if curr == idx_b:
                break
            curr = (curr + 1) % n

        p2 = []
        curr = idx_b
        while True:
            p2.append(poly[curr])
            if curr == idx_a:
                break
            curr = (curr + 1) % n
    else:
        e = hit_edge_idx
        p1 = []
        curr = idx_a
        while True:
            p1.append(poly[curr])
            if curr == e:
                break
            curr = (curr + 1) % n
        p1.append(hit_pt)

        p2 = [hit_pt]
        curr = (e + 1) % n
        while True:
            p2.append(poly[curr])
            if curr == idx_a:
                break
            curr = (curr + 1) % n

    s1 = simplify_polygon(p1)
    s2 = simplify_polygon(p2)
    if len(s1) < 3 or len(s2) < 3:
        return None
    return s1, s2


def _reflex_indices(poly, ang_tol=ANG_TOL):
    n = len(poly)
    res = []
    for i in range(n):
        x0, y0 = poly[(i - 1) % n]
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        ux, uy = x1 - x0, y1 - y0
        vx, vy = x2 - x1, y2 - y1
        lu = math.hypot(ux, uy)
        lv = math.hypot(vx, vy)
        if lu > 1e-6 and lv > 1e-6:
            if _cross(ux, uy, vx, vy) / (lu * lv) < -ang_tol:
                res.append(i)
    return res


def _count_reflex(poly, ang_tol=ANG_TOL):
    return len(_reflex_indices(poly, ang_tol=ang_tol))


def _resolve_holes(outer, holes, u_dir, v_dir):
    """Nối các lỗ thủng bên trong (cột/hộp kỹ thuật) ra biên ngoài bằng các đường gióng ngang."""
    if not holes:
        return [outer], []

    segs = []
    n = len(outer)
    for i in range(n):
        segs.append((outer[i], outer[(i + 1) % n]))
    for h in holes:
        m = len(h)
        for i in range(m):
            segs.append((h[i], h[(i + 1) % m]))

    cut_segs = []

    def ray_hit_any_seg(origin, d_vec):
        ox, oy = origin
        dx, dy = d_vec
        best_t = None
        best_pt = None
        for (ax, ay), (bx, by) in segs:
            ex, ey = bx - ax, by - ay
            el = math.hypot(ex, ey)
            if el <= 1e-8:
                continue
            den = _cross(dx, dy, ex, ey)
            if abs(den) <= 1e-9 * el:
                continue
            wx, wy = ax - ox, ay - oy
            t = _cross(wx, wy, ex, ey) / den
            u = _cross(wx, wy, dx, dy) / den
            if t <= SHORT_EDGE_TOL:
                continue
            tol_u = SHORT_EDGE_TOL / el
            if -tol_u <= u <= 1.0 + tol_u:
                if best_t is None or t < best_t:
                    best_t = t
                    u_c = max(0.0, min(1.0, u))
                    best_pt = (ax + u_c * ex, ay + u_c * ey)
        if best_pt is None or best_t < MIN_CUT_LEN:
            return None, None
        mid = (0.5 * (ox + best_pt[0]), 0.5 * (oy + best_pt[1]))
        if not point_in_poly(mid, outer):
            return None, None
        for hh in holes:
            if point_in_poly(mid, hh):
                return None, None
        return best_pt, best_t

    holes_sorted = sorted(holes, key=lambda h: min(_dot(p[0], p[1], v_dir[0], v_dir[1]) for p in h))
    neg_u = (-u_dir[0], -u_dir[1])

    for h in holes_sorted:
        v_vals = [_dot(p[0], p[1], v_dir[0], v_dir[1]) for p in h]
        min_v = min(v_vals)
        max_v = max(v_vals)
        bot_pts = [p for p, vv in zip(h, v_vals) if abs(vv - min_v) <= SHORT_EDGE_TOL * 2.0]
        top_pts = [p for p, vv in zip(h, v_vals) if abs(vv - max_v) <= SHORT_EDGE_TOL * 2.0]

        bot_left = min(bot_pts, key=lambda p: _dot(p[0], p[1], u_dir[0], u_dir[1]))
        top_left = min(top_pts, key=lambda p: _dot(p[0], p[1], u_dir[0], u_dir[1]))
        bot_right = max(bot_pts, key=lambda p: _dot(p[0], p[1], u_dir[0], u_dir[1]))
        top_right = max(top_pts, key=lambda p: _dot(p[0], p[1], u_dir[0], u_dir[1]))

        added = 0
        for src, d_try in ((bot_left, neg_u), (top_left, neg_u), (bot_right, u_dir), (top_right, u_dir)):
            if added >= 2:
                break
            hit_pt, hit_t = ray_hit_any_seg(src, d_try)
            if hit_pt is not None:
                segs.append((src, hit_pt))
                cut_segs.append((src, hit_pt))
                added += 1

    sub_regions = extract_faces_with_holes(segs)
    valid_polys = []
    for sub_outer, sub_holes in sub_regions:
        s_clean = simplify_polygon(sub_outer)
        if not s_clean:
            continue
        cx = sum(p[0] for p in s_clean) / len(s_clean)
        cy = sum(p[1] for p in s_clean) / len(s_clean)
        if not point_in_poly((cx, cy), s_clean):
            # Tìm điểm mẫu bên trong đa giác lõm
            xs = [p[0] for p in s_clean]
            ys = [p[1] for p in s_clean]
            found = False
            for gi in range(1, 12):
                if found:
                    break
                px = min(xs) + (max(xs) - min(xs)) * (gi / 12.0)
                for gj in range(1, 12):
                    py = min(ys) + (max(ys) - min(ys)) * (gj / 12.0)
                    if point_in_poly((px, py), s_clean):
                        cx, cy = px, py
                        found = True
                        break
        if any(point_in_poly((cx, cy), hh) for hh in holes):
            continue
        if sub_holes:
            more_polys, more_cuts = _resolve_holes(s_clean, sub_holes, u_dir, v_dir)
            valid_polys.extend(more_polys)
            cut_segs.extend(more_cuts)
        else:
            valid_polys.append(s_clean)

    return valid_polys, cut_segs


def _decompose_simple_poly(poly, u_dir, v_dir, cuts_out, arc_interior_pts=None, depth=0):
    poly = simplify_polygon(poly)
    if len(poly) < 3 or depth > 60:
        return
    if is_allowed_simple_shape(poly):
        return

    n = len(poly)
    has_arc = any(_is_near_point_set(p, arc_interior_pts) for p in poly)
    all_reflex = _reflex_indices(poly)
    active_reflex = [
        idx for idx in all_reflex if not _is_near_point_set(poly[idx], arc_interior_pts)
    ]
    reflex_set = set(active_reflex)
    total_reflex = len(active_reflex)

    # Nếu biên có cung tròn và không còn góc lõm thẳng nào thì dừng để tránh cắt vụn cung tròn
    if has_arc and total_reflex == 0:
        return

    neg_u = (-u_dir[0], -u_dir[1])
    neg_v = (-v_dir[0], -v_dir[1])

    def edge_unit_dir(idx):
        a = poly[idx]
        b = poly[(idx + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        l = math.hypot(dx, dy)
        return (dx / l, dy / l) if l > 1e-8 else (1.0, 0.0)

    # --- Ưu tiên 1: Đường cắt trực giao nối trực tiếp 2 đỉnh lõm (tách nhánh/hốc tường gọn nhất) ---
    if total_reflex >= 2:
        best_2ref = None
        for i in active_reflex:
            for dir_rank, d_vec in ((0, u_dir), (0, neg_u), (1, v_dir), (1, neg_v)):
                hit = _ray_first_hit_on_poly(poly[i], d_vec, poly, i)
                if hit is None:
                    continue
                hit_pt, hit_e, hit_v, hit_t = hit
                if hit_v in reflex_set:
                    split_res = _split_poly_by_chord(poly, i, hit_pt, hit_e, hit_v)
                    if split_res is None:
                        continue
                    p1, p2 = split_res
                    rem_ref = _count_reflex(p1) + _count_reflex(p2)
                    if rem_ref <= len(all_reflex) - 2:
                        simp_cnt = int(is_allowed_simple_shape(p1)) + int(is_allowed_simple_shape(p2))
                        score = (-simp_cnt, rem_ref, dir_rank, hit_t)
                        if best_2ref is None or score < best_2ref[0]:
                            best_2ref = (score, poly[i], hit_pt, p1, p2)

        if best_2ref is not None:
            _, pa, pb, p1, p2 = best_2ref
            cuts_out.append((pa, pb))
            _decompose_simple_poly(p1, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
            _decompose_simple_poly(p2, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
            return

    # --- Ưu tiên 2: Xử lý góc lõm (chữ L, chữ U, bậc giật cấp...) ưu tiên đường cắt ngang ---
    if total_reflex >= 1:
        best_ref = None
        for i in active_reflex:
            d_in = edge_unit_dir((i - 1) % n)
            d_out_rev = (-edge_unit_dir(i)[0], -edge_unit_dir(i)[1])
            cand_dirs = [
                (0, u_dir),
                (0, neg_u),
                (1, v_dir),
                (1, neg_v),
                (2, d_in),
                (2, d_out_rev),
            ]
            for dir_rank, d_vec in cand_dirs:
                hit = _ray_first_hit_on_poly(poly[i], d_vec, poly, i)
                if hit is None:
                    continue
                hit_pt, hit_e, hit_v, hit_t = hit
                split_res = _split_poly_by_chord(poly, i, hit_pt, hit_e, hit_v)
                if split_res is None:
                    continue
                p1, p2 = split_res
                rem_ref = _count_reflex(p1) + _count_reflex(p2)
                if rem_ref >= len(all_reflex):
                    continue
                ed = edge_unit_dir(hit_e)
                hits_perp = 1 if abs(_dot(d_vec[0], d_vec[1], ed[0], ed[1])) <= ANG_TOL else 0
                is_ortho = 1 if dir_rank <= 1 else 0
                simp_cnt = int(is_allowed_simple_shape(p1)) + int(is_allowed_simple_shape(p2))
                score = (-is_ortho, -hits_perp, dir_rank, -simp_cnt, rem_ref, hit_t)
                if best_ref is None or score < best_ref[0]:
                    best_ref = (score, poly[i], hit_pt, p1, p2)

        if best_ref is not None:
            _, pa, pb, p1, p2 = best_ref
            cuts_out.append((pa, pb))
            _decompose_simple_poly(p1, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
            _decompose_simple_poly(p2, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
            return

    # --- Ưu tiên 3: Đa giác lồi phức tạp (>=5 cạnh hoặc tứ giác thường/thang thường) ---
    # 3A: Ưu tiên cắt ngang (u_dir) từ các đỉnh gãy khúc tạo hình chữ nhật / thang vuông / tam giác
    best_u = None
    for i in range(n):
        if _is_near_point_set(poly[i], arc_interior_pts):
            continue
        for d_vec in (u_dir, neg_u):
            hit = _ray_first_hit_on_poly(poly[i], d_vec, poly, i)
            if hit is None:
                continue
            hit_pt, hit_e, hit_v, hit_t = hit
            split_res = _split_poly_by_chord(poly, i, hit_pt, hit_e, hit_v)
            if split_res is None:
                continue
            p1, p2 = split_res
            ed = edge_unit_dir(hit_e)
            hits_perp = 1 if abs(_dot(d_vec[0], d_vec[1], ed[0], ed[1])) <= ANG_TOL else 0
            simp_cnt = int(is_allowed_simple_shape(p1)) + int(is_allowed_simple_shape(p2))
            score = (-hits_perp, -simp_cnt, hit_t)
            if best_u is None or score < best_u[0]:
                best_u = (score, poly[i], hit_pt, p1, p2)

    if best_u is not None:
        _, pa, pb, p1, p2 = best_u
        cuts_out.append((pa, pb))
        _decompose_simple_poly(p1, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
        _decompose_simple_poly(p2, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
        return

    # 3B: Cắt đứng (v_dir) cho trường hợp hình thang thường / bình hành có 2 đáy ngang
    best_v = None
    for i in range(n):
        if _is_near_point_set(poly[i], arc_interior_pts):
            continue
        for d_vec in (v_dir, neg_v):
            hit = _ray_first_hit_on_poly(poly[i], d_vec, poly, i)
            if hit is None:
                continue
            hit_pt, hit_e, hit_v, hit_t = hit
            split_res = _split_poly_by_chord(poly, i, hit_pt, hit_e, hit_v)
            if split_res is None:
                continue
            p1, p2 = split_res
            ed = edge_unit_dir(hit_e)
            hits_perp = 1 if abs(_dot(d_vec[0], d_vec[1], ed[0], ed[1])) <= ANG_TOL else 0
            simp_cnt = int(is_allowed_simple_shape(p1)) + int(is_allowed_simple_shape(p2))
            score = (-hits_perp, -simp_cnt, hit_t)
            if best_v is None or score < best_v[0]:
                best_v = (score, poly[i], hit_pt, p1, p2)

    if best_v is not None:
        _, pa, pb, p1, p2 = best_v
        cuts_out.append((pa, pb))
        _decompose_simple_poly(p1, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
        _decompose_simple_poly(p2, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
        return

    # 3C: Đường chéo nối 2 đỉnh (dự phòng cho tứ giác/đa giác xiên bất kỳ -> tách thành tam giác)
    best_diag = None
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            pa, pb = poly[i], poly[j]
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            l = math.hypot(dx, dy)
            if l < MIN_CUT_LEN:
                continue
            hit = _ray_first_hit_on_poly(pa, (dx / l, dy / l), poly, i)
            if hit is None or hit[2] != j:
                continue
            split_res = _split_poly_by_chord(poly, i, pb, -1, j)
            if split_res is None:
                continue
            p1, p2 = split_res
            simp_cnt = int(is_allowed_simple_shape(p1)) + int(is_allowed_simple_shape(p2))
            score = (-simp_cnt, l)
            if best_diag is None or score < best_diag[0]:
                best_diag = (score, pa, pb, p1, p2)

    if best_diag is not None:
        _, pa, pb, p1, p2 = best_diag
        cuts_out.append((pa, pb))
        _decompose_simple_poly(p1, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)
        _decompose_simple_poly(p2, u_dir, v_dir, cuts_out, arc_interior_pts, depth + 1)


def decompose_region(outer, holes=None, arc_interior_pts=None):
    """Trả về các đoạn cắt ((x1, y1), (x2, y2)) cần thêm để biến miền phức tạp thành các hình cơ bản."""
    simp_outer = simplify_polygon(outer)
    if len(simp_outer) < 3:
        return []
    if not holes and is_allowed_simple_shape(simp_outer):
        return []

    u_dir, v_dir = _dominant_axes(simp_outer)
    if holes:
        sub_polys, cuts = _resolve_holes(simp_outer, holes, u_dir, v_dir)
    else:
        sub_polys = [simp_outer]
        cuts = []

    for sp in sub_polys:
        _decompose_simple_poly(sp, u_dir, v_dir, cuts, arc_interior_pts=arc_interior_pts)

    return cuts


# ---------------------------------------------------------------------------
# View Area Boundary Extraction & Subdivision Integration
# ---------------------------------------------------------------------------

def collect_view_area_boundary_segments(view):
    """Thu thập toàn bộ đoạn thẳng 2D từ các Area Boundary Lines hiển thị trên Area Plan hiện hành."""
    elems = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_AreaSchemeLines)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    segs = []
    arc_interior_pts = []
    seg_by_elem_id = {}

    for el in elems:
        if not isinstance(el, DB.CurveElement):
            continue
        crv = el.GeometryCurve
        if crv is None or crv.Length <= 1e-6:
            continue

        eid_val = get_element_id_val(el.Id)
        el_segs = []

        if isinstance(crv, DB.Line):
            p0 = crv.GetEndPoint(0)
            p1 = crv.GetEndPoint(1)
            s = ((p0.X, p0.Y), (p1.X, p1.Y))
            segs.append(s)
            el_segs.append(s)
        else:
            if crv.IsClosed:
                continue
            pts = crv.Tessellate()
            if pts and len(pts) >= 2:
                for p in pts[1:-1]:
                    arc_interior_pts.append((p.X, p.Y))
                for idx in range(len(pts) - 1):
                    a = (pts[idx].X, pts[idx].Y)
                    b = (pts[idx + 1].X, pts[idx + 1].Y)
                    if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-6:
                        segs.append((a, b))
                        el_segs.append((a, b))

        if el_segs:
            seg_by_elem_id[eid_val] = el_segs

    return segs, arc_interior_pts, seg_by_elem_id


def _face_touches_seed_segments(outer, holes, seed_segs, tol=TOUCH_SEED_TOL):
    if not seed_segs:
        return True
    all_pts = list(outer)
    for h in holes:
        all_pts.extend(h)

    f_xmin = min(p[0] for p in all_pts) - tol
    f_xmax = max(p[0] for p in all_pts) + tol
    f_ymin = min(p[1] for p in all_pts) - tol
    f_ymax = max(p[1] for p in all_pts) + tol

    for (ax, ay), (bx, by) in seed_segs:
        if max(ax, bx) < f_xmin or min(ax, bx) > f_xmax or max(ay, by) < f_ymin or min(ay, by) > f_ymax:
            continue
        for px, py in all_pts:
            if dist_pt_to_seg(px, py, ax, ay, bx, by) <= tol:
                return True
        mx, my = 0.5 * (ax + bx), 0.5 * (ay + by)
        n = len(outer)
        for i in range(n):
            ox1, oy1 = outer[i]
            ox2, oy2 = outer[(i + 1) % n]
            if dist_pt_to_seg(mx, my, ox1, oy1, ox2, oy2) <= tol:
                return True
    return False


def _is_duplicate_cut(pa, pb, existing_segs, tol=SHORT_EDGE_TOL * 2.0):
    """Kiểm tra đoạn cắt (pa, pb) có trùng với đoạn Area Boundary đã tồn tại hay không."""
    mx = 0.5 * (pa[0] + pb[0])
    my = 0.5 * (pa[1] + pb[1])
    dx = pb[0] - pa[0]
    dy = pb[1] - pa[1]
    l = math.hypot(dx, dy)
    if l <= 1e-6:
        return True

    for (ax, ay), (bx, by) in existing_segs:
        ex, ey = bx - ax, by - ay
        el = math.hypot(ex, ey)
        if el <= 1e-6:
            continue
        if abs(_cross(dx / l, dy / l, ex / el, ey / el)) <= ANG_TOL * 2.0:
            if dist_pt_to_seg(mx, my, ax, ay, bx, by) <= tol:
                return True
    return False


def subdivide_complex_areas_with_dashed_lines(view, sketch_plane, z_lvl, seed_elem_ids):
    """Tự động phát hiện các ô phức tạp, tạo thêm Area Boundary chia nhỏ và override thành nét đứt."""
    all_segs, arc_interior_pts, seg_by_elem_id = collect_view_area_boundary_segments(view)
    if not all_segs:
        return 0, 0

    seed_segs = []
    for eid_val in seed_elem_ids:
        seed_segs.extend(seg_by_elem_id.get(eid_val, ()))

    faces = extract_faces_with_holes(all_segs)
    if not faces:
        return 0, 0

    candidate_cuts = []
    complex_region_count = 0

    for outer, holes in faces:
        if not _face_touches_seed_segments(outer, holes, seed_segs):
            continue
        cuts = decompose_region(outer, holes, arc_interior_pts=arc_interior_pts)
        if cuts:
            complex_region_count += 1
            candidate_cuts.extend(cuts)

    if not candidate_cuts:
        return 0, 0

    ogs_dashed = build_dashed_override_settings(doc)
    dashed_created = 0
    tracked_segs = list(all_segs)

    for pa, pb in candidate_cuts:
        p0 = DB.XYZ(pa[0], pa[1], z_lvl)
        p1 = DB.XYZ(pb[0], pb[1], z_lvl)
        if p0.DistanceTo(p1) < MIN_CUT_LEN:
            continue
        if _is_duplicate_cut(pa, pb, tracked_segs):
            continue
        try:
            seg_line = DB.Line.CreateBound(p0, p1)
            new_ab = doc.Create.NewAreaBoundaryLine(sketch_plane, seg_line, view)
            if new_ab is not None:
                view.SetElementOverrides(new_ab.Id, ogs_dashed)
                tracked_segs.append((pa, pb))
                dashed_created += 1
        except Exception:
            pass

    return complex_region_count, dashed_created


# ---------------------------------------------------------------------------
# Main Entry
# ---------------------------------------------------------------------------

def main():
    if not isinstance(active_view, DB.ViewPlan) or active_view.ViewType != DB.ViewType.AreaPlan:
        forms.alert(
            u"Vui lòng mở một khung nhìn Area Plan trước khi chạy addin.",
            exitscript=True,
        )

    level = active_view.GenLevel
    if level is None:
        forms.alert(
            u"Khung nhìn hiện tại không có Associated Level (GenLevel).",
            exitscript=True,
        )

    preselected_ids = list(uidoc.Selection.GetElementIds())
    sel_filter = LineOrGroupSelectionFilter()
    valid_elements = []

    for eid in preselected_ids:
        el = doc.GetElement(eid)
        if el is not None and sel_filter.AllowElement(el):
            valid_elements.append(el)

    if not valid_elements:
        try:
            picked_refs = uidoc.Selection.PickObjects(
                UI.Selection.ObjectType.Element,
                sel_filter,
                u"Chọn Line, Group chứa line hoặc Area Boundary (Shift: bỏ, Ctrl: thêm) rồi bấm Finish",
            )
        except Exception:
            script.exit()

        if not picked_refs:
            script.exit()

        seen_pick_ids = set()
        for r in picked_refs:
            el = doc.GetElement(r.ElementId)
            eid_val = get_element_id_val(el.Id)
            if eid_val not in seen_pick_ids:
                seen_pick_ids.add(eid_val)
                valid_elements.append(el)

    source_curve_elements = []
    existing_ab_elements = []
    seen_curve_ids = set()
    for el in valid_elements:
        collect_curve_elements(el, doc, source_curve_elements, existing_ab_elements, seen_curve_ids)

    if not source_curve_elements and not existing_ab_elements:
        forms.alert(
            u"Không tìm thấy đoạn line/curve hợp lệ nào trong các đối tượng đã chọn.",
            exitscript=True,
        )

    z_lvl = level.Elevation
    items_to_process = []
    for cel in source_curve_elements:
        pc = project_curve_to_z(cel.GeometryCurve, z_lvl)
        if pc is not None:
            items_to_process.append((cel, pc))

    if not items_to_process and not existing_ab_elements:
        forms.alert(u"Không thể chiếu các line đã chọn về cao độ tầng.", exitscript=True)

    boundary_count = 0
    failed_boundaries = 0
    deleted_count = 0
    skipped_delete_in_group = 0
    complex_regions_count = 0
    dashed_boundary_count = 0

    seed_ab_ids = set(get_element_id_val(ab.Id) for ab in existing_ab_elements)

    with revit.Transaction("Lines to Area Boundary & Subdivide Complex Shapes"):
        sketch_plane = active_view.SketchPlane
        if sketch_plane is None:
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, DB.XYZ(0.0, 0.0, z_lvl))
            sketch_plane = DB.SketchPlane.Create(doc, plane)
            active_view.SketchPlane = sketch_plane

        for cel, pc in items_to_process:
            created_any = False
            if isinstance(pc, DB.PolyLine):
                pts = pc.GetPoints()
                for idx in range(len(pts) - 1):
                    if pts[idx].DistanceTo(pts[idx + 1]) > 1e-6:
                        seg = DB.Line.CreateBound(pts[idx], pts[idx + 1])
                        try:
                            new_ab = doc.Create.NewAreaBoundaryLine(sketch_plane, seg, active_view)
                            if new_ab is not None:
                                seed_ab_ids.add(get_element_id_val(new_ab.Id))
                            boundary_count += 1
                            created_any = True
                        except Exception:
                            failed_boundaries += 1
            else:
                try:
                    new_ab = doc.Create.NewAreaBoundaryLine(sketch_plane, pc, active_view)
                    if new_ab is not None:
                        seed_ab_ids.add(get_element_id_val(new_ab.Id))
                    boundary_count += 1
                    created_any = True
                except Exception:
                    failed_boundaries += 1

            if created_any and cel is not None and cel.IsValidObject:
                group_id = getattr(cel, "GroupId", DB.ElementId.InvalidElementId)
                if group_id is not None and group_id != DB.ElementId.InvalidElementId:
                    skipped_delete_in_group += 1
                else:
                    try:
                        doc.Delete(cel.Id)
                        deleted_count += 1
                    except Exception:
                        pass

        doc.Regenerate()

        complex_regions_count, dashed_boundary_count = subdivide_complex_areas_with_dashed_lines(
            active_view,
            sketch_plane,
            z_lvl,
            seed_ab_ids,
        )

    msg = (
        u"Hoàn tất!\n"
        u"- Khung nhìn: {0}\n"
        u"- Area Boundary chính đã tạo: {1} (Lỗi/bỏ qua: {2})\n"
        u"- Ô phức tạp đã chia nhỏ: {3}\n"
        u"- Area Boundary nét đứt đã thêm: {4}\n"
        u"- Line gốc đã xóa: {5}".format(
            active_view.Name,
            boundary_count,
            failed_boundaries,
            complex_regions_count,
            dashed_boundary_count,
            deleted_count,
        )
    )
    if skipped_delete_in_group > 0:
        msg += u"\n- Line nằm trong Group giữ nguyên (không xóa lẻ): {0}".format(skipped_delete_in_group)

    forms.alert(msg, title=u"Kết quả")


if __name__ == "__main__":
    main()
