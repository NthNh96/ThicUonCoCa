# -*- coding: utf-8 -*-
from __future__ import division

import math
from pyrevit import revit, DB, forms

__title__ = "Auto Area"
__doc__ = (
    u"Tự động đặt Area và Area Tag (dタグ_エリア : 記号 番号) đúng tâm hình học của từng ô kín "
    u"trên Area Plan hiện hành, chống trùng Area và tự bổ sung Area Tag còn thiếu."
)

doc = revit.doc
active_view = doc.ActiveView

TARGET_TAG_FAMILY = u"dタグ_エリア"
TARGET_TAG_TYPE = u"記号 番号"

PT_CLUSTER_TOL = 2e-3      # ~0.61 mm: gom đỉnh giao điểm Area Boundary
MIN_FACE_AREA = 1e-3       # ~93 mm2: bỏ qua khe sai số siêu nhỏ
CENTER_MOVE_TOL = 1e-4     # ~0.03 mm: ngưỡng coi như đã trùng tâm


def get_element_id_val(elem_id):
    if elem_id is None:
        return -1
    return elem_id.IntegerValue if hasattr(elem_id, "IntegerValue") else elem_id.Value


def _norm_text(txt):
    if not txt:
        return u""
    # Chuẩn hóa khoảng trắng half-width / full-width để so khớp tên tiếng Nhật chính xác
    s = txt.replace(u"\u3000", u" ").strip()
    return u" ".join(s.split())


def _compact_text(txt):
    return _norm_text(txt).replace(u" ", u"").upper()


def _get_symbol_family_and_type_name(sym):
    fam_name = u""
    type_name = u""

    try:
        p_fam = sym.get_Parameter(DB.BuiltInParameter.SYMBOL_FAMILY_NAME_PARAM)
        if p_fam and p_fam.AsString():
            fam_name = p_fam.AsString()
    except Exception:
        pass
    if not fam_name:
        try:
            fam_name = sym.FamilyName or u""
        except Exception:
            pass
    if not fam_name:
        try:
            if sym.Family:
                fam_name = sym.Family.Name or u""
        except Exception:
            pass

    try:
        p_type = sym.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
        if p_type and p_type.AsString():
            type_name = p_type.AsString()
    except Exception:
        pass
    if not type_name:
        try:
            type_name = DB.Element.Name.__get__(sym) or u""
        except Exception:
            try:
                type_name = sym.Name or u""
            except Exception:
                pass

    return fam_name, type_name


def find_target_area_tag_type(document):
    """Tìm AreaTagType Family='dタグ_エリア', Type='記号 番号' (có fallback an toàn nếu chạy file khác)."""
    collector = (
        DB.FilteredElementCollector(document)
        .OfCategory(DB.BuiltInCategory.OST_AreaTags)
        .WhereElementIsElementType()
        .ToElements()
    )
    if not collector:
        return None, False

    target_fam_norm = _norm_text(TARGET_TAG_FAMILY)
    target_type_norm = _norm_text(TARGET_TAG_TYPE)
    target_fam_comp = _compact_text(TARGET_TAG_FAMILY)
    target_type_comp = _compact_text(TARGET_TAG_TYPE)

    exact_match = None
    compact_match = None
    type_only_match = None
    family_only_match = None

    for sym in collector:
        fam_raw, type_raw = _get_symbol_family_and_type_name(sym)
        fn = _norm_text(fam_raw)
        tn = _norm_text(type_raw)
        fc = _compact_text(fam_raw)
        tc = _compact_text(type_raw)

        if fn == target_fam_norm and tn == target_type_norm:
            exact_match = sym
            break
        if fc == target_fam_comp and tc == target_type_comp and compact_match is None:
            compact_match = sym
        if tc == target_type_comp and type_only_match is None:
            type_only_match = sym
        if fc == target_fam_comp and family_only_match is None:
            family_only_match = sym

    if exact_match is not None:
        return exact_match, True
    if compact_match is not None:
        return compact_match, True
    if type_only_match is not None:
        return type_only_match, False
    if family_only_match is not None:
        return family_only_match, False

    try:
        default_id = document.GetDefaultFamilyTypeId(
            DB.ElementId(DB.BuiltInCategory.OST_AreaTags)
        )
        if default_id and default_id != DB.ElementId.InvalidElementId:
            default_sym = document.GetElement(default_id)
            if default_sym is not None:
                return default_sym, False
    except Exception:
        pass

    return collector[0], False


class QuietAreaWarningSwallower(DB.IFailuresPreprocessor):
    """Tắt cảnh báo phụ của Revit trong lúc tạo/căn tâm Area để không bật hộp thoại chặn thao tác."""

    def PreprocessFailures(self, failuresAccessor):
        try:
            failures = failuresAccessor.GetFailureMessages()
            for f in failures:
                if f.GetSeverity() == DB.FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(f)
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


# ---------------------------------------------------------------------------
# 2D Geometry: Planar Face Extraction & Exact Area Centroid
# ---------------------------------------------------------------------------

def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


def poly_signed_area_and_centroid(pts):
    """Tính diện tích có dấu và trọng tâm hình học chuẩn (Shoelace), dịch gốc tọa độ để tránh sai số số thực."""
    n = len(pts)
    if n < 3:
        return 0.0, None

    x0, y0 = pts[0]
    double_area = 0.0
    cx_acc = 0.0
    cy_acc = 0.0

    for i in range(n):
        u1 = pts[i][0] - x0
        v1 = pts[i][1] - y0
        u2 = pts[(i + 1) % n][0] - x0
        v2 = pts[(i + 1) % n][1] - y0
        c = u1 * v2 - u2 * v1
        double_area += c
        cx_acc += (u1 + u2) * c
        cy_acc += (v1 + v2) * c

    area = 0.5 * double_area
    if abs(area) <= 1e-12:
        return 0.0, None

    inv_6a = 1.0 / (3.0 * double_area)
    return area, (x0 + cx_acc * inv_6a, y0 + cy_acc * inv_6a)


def poly_area(pts):
    a, _ = poly_signed_area_and_centroid(pts)
    return a


def point_in_poly(x, y, poly):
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


def clearance_in_shape(x, y, outer, holes=()):
    """Trả về khoảng cách tới cạnh gần nhất nếu điểm nằm nghiêm ngặt bên trong (outer, holes), ngược lại trả <= 0."""
    if not point_in_poly(x, y, outer):
        return -1.0
    for h in holes:
        if point_in_poly(x, y, h):
            return -1.0

    min_d = float("inf")
    for loop in [outer] + list(holes):
        n = len(loop)
        for i in range(n):
            ax, ay = loop[i]
            bx, by = loop[(i + 1) % n]
            d = dist_pt_to_seg(x, y, ax, ay, bx, by)
            if d < min_d:
                min_d = d
    return min_d


def compute_exact_shape_center(outer, holes=()):
    """
    Tính tâm hình học chuẩn (trọng tâm diện tích 2D có xét lỗ mở).
    - Với mọi hình lồi (vuông, chữ nhật, thang vuông, tam giác...): luôn trả về đúng trọng tâm hình học 100%.
    - Nếu đa giác lõm chưa chia khiến trọng tâm rơi ra ngoài biên: chọn điểm nằm trong ô gần trọng tâm nhất.
    """
    a_out, c_out = poly_signed_area_and_centroid(outer)
    if c_out is None or abs(a_out) <= 1e-9:
        return None

    # Đảm bảo outer mang dấu dương và holes mang dấu âm khi tổng hợp mô-men diện tích
    net_a = abs(a_out)
    mx = net_a * c_out[0]
    my = net_a * c_out[1]

    for h in holes:
        ah, ch = poly_signed_area_and_centroid(h)
        if ch is not None and abs(ah) > 1e-9:
            ha_abs = abs(ah)
            net_a -= ha_abs
            mx -= ha_abs * ch[0]
            my -= ha_abs * ch[1]

    if net_a > 1e-9:
        cx = mx / net_a
        cy = my / net_a
    else:
        cx, cy = c_out

    # Kiểm tra trọng tâm có nằm gọn bên trong miền hay không
    clr = clearance_in_shape(cx, cy, outer, holes)
    if clr > 1e-3:
        return (cx, cy)

    # Fallback cho đa giác lõm đặc biệt (chữ L/U chưa chia hoặc có lõi giữa đúng tâm)
    xs = [p[0] for p in outer]
    ys = [p[1] for p in outer]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    best_pt = None
    best_score = None
    steps = 28
    for i in range(1, steps):
        px = min_x + (max_x - min_x) * (i / float(steps))
        for j in range(1, steps):
            py = min_y + (max_y - min_y) * (j / float(steps))
            c_dist = clearance_in_shape(px, py, outer, holes)
            if c_dist > 1e-3:
                d_to_centroid = math.hypot(px - cx, py - cy)
                score = (d_to_centroid, -c_dist)
                if best_score is None or score < best_score:
                    best_score = score
                    best_pt = (px, py)

    if best_pt is not None:
        return best_pt

    if clr > 1e-5:
        return (cx, cy)
    return None


def _split_segments_2d(segs, tol=PT_CLUSTER_TOL):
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

    eps_bb = tol * 2.0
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
                tol_t = tol / max(L, 1e-6)
                tol_u = tol / max(E, 1e-6)
                if -tol_t <= t <= 1.0 + tol_t and -tol_u <= u <= 1.0 + tol_u:
                    ts.append(max(0.0, min(1.0, t)))
            else:
                dist_line = abs(_cross(wx, wy, dx, dy)) / L
                if dist_line <= tol:
                    tol_t = tol / max(L, 1e-6)
                    for vx, vy in ((rx, ry), (sx, sy)):
                        tv = ((vx - px) * dx + (vy - py) * dy) / l2
                        if -tol_t <= tv <= 1.0 + tol_t:
                            ts.append(max(0.0, min(1.0, tv)))

        ts_sorted = sorted(ts)
        uniq_ts = [ts_sorted[0]]
        for t in ts_sorted[1:]:
            if (t - uniq_ts[-1]) * L > tol * 0.4:
                uniq_ts.append(t)

        pts = [(px + t * dx, py + t * dy) for t in uniq_ts]
        for k in range(len(pts) - 1):
            a, b = pts[k], pts[k + 1]
            if math.hypot(b[0] - a[0], b[1] - a[1]) > tol * 0.4:
                out.append((a, b))
    return out


def extract_closed_cells(segs, tol=PT_CLUSTER_TOL):
    """Trích xuất toàn bộ các ô kín (outer_ccw, [hole_cw, ...]) từ mạng lưới Area Boundary."""
    pieces = _split_segments_2d(segs, tol=tol)
    if not pieces:
        return []

    coords = []
    buckets = {}
    cell = tol * 2.0

    def get_nid(pt):
        px, py = pt
        gx = int(math.floor(px / cell))
        gy = int(math.floor(py / cell))
        for ix in (gx - 1, gx, gx + 1):
            for iy in (gy - 1, gy, gy + 1):
                for idx in buckets.get((ix, iy), ()):
                    cx, cy = coords[idx]
                    if math.hypot(px - cx, py - cy) <= tol:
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
    max_steps = sum(len(x) for x in adj_ccw.values()) + 5

    for u in adj_ccw:
        for v in adj_ccw[u]:
            if (u, v) in visited:
                continue
            cyc = []
            cu, cv = u, v
            valid = False
            for _ in range(max_steps):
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
            if point_in_poly(test_pt[0], test_pt[1], f_cyc):
                f_holes.append(neg_cyc)
                break

    return [(f_cyc, f_holes) for _, f_cyc, f_holes in pos_faces]


# ---------------------------------------------------------------------------
# Revit Area & AreaTag Helpers
# ---------------------------------------------------------------------------

def collect_boundary_segments_for_view(view):
    """Thu thập đoạn thẳng 2D từ Area Boundary Lines của view hiện hành (hỗ trợ cả khi ẩn category trong VV)."""
    elems = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_AreaSchemeLines)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    if not elems:
        # Dự phòng trường hợp người dùng tắt hiển thị <Area Boundary> trong Visibility/Graphics
        all_lines = (
            DB.FilteredElementCollector(doc)
            .OfCategory(DB.BuiltInCategory.OST_AreaSchemeLines)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        lvl_id = view.GenLevel.Id
        elems = [
            ln for ln in all_lines
            if ln.LevelId == lvl_id
        ]

    segs = []
    for el in elems:
        if not isinstance(el, DB.CurveElement):
            continue
        crv = el.GeometryCurve
        if crv is None or crv.Length <= 1e-6:
            continue

        if isinstance(crv, DB.Line):
            p0 = crv.GetEndPoint(0)
            p1 = crv.GetEndPoint(1)
            segs.append(((p0.X, p0.Y), (p1.X, p1.Y)))
        else:
            pts = crv.Tessellate()
            if pts and len(pts) >= 2:
                for idx in range(len(pts) - 1):
                    a = (pts[idx].X, pts[idx].Y)
                    b = (pts[idx + 1].X, pts[idx + 1].Y)
                    if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-6:
                        segs.append((a, b))

    return segs


def get_area_boundary_loops_2d(area):
    """Lấy (outer_loop, hole_loops) thực tế của một đối tượng DB.Area từ Revit."""
    opts = DB.SpatialElementBoundaryOptions()
    opts.SpatialElementBoundaryLocation = DB.SpatialElementBoundaryLocation.Center
    loops = []
    try:
        raw_loops = area.GetBoundarySegments(opts)
        if not raw_loops:
            return None, []
        for loop in raw_loops:
            pts = []
            for seg in loop:
                tess = seg.GetCurve().Tessellate()
                for p in tess[:-1]:
                    pts.append((p.X, p.Y))
            if len(pts) >= 3:
                a = abs(poly_area(pts))
                if a > MIN_FACE_AREA:
                    loops.append((a, pts))
    except Exception:
        return None, []

    if not loops:
        return None, []

    loops.sort(key=lambda item: item[0], reverse=True)
    outer = loops[0][1]
    holes = [item[1] for item in loops[1:]]
    return outer, holes


def compute_area_element_center(area, fallback_xy=None):
    """Tính tâm hình học chuẩn từ chính đường biên của đối tượng DB.Area."""
    outer, holes = get_area_boundary_loops_2d(area)
    if outer is not None:
        c = compute_exact_shape_center(outer, holes)
        if c is not None:
            return c
    return fallback_xy


def move_area_to_center(area, center_xy):
    """Đưa LocationPoint của Area về đúng tâm hình học (chỉ di chuyển khi lệch quá ngưỡng dung sai)."""
    if not center_xy or area is None or not area.IsValidObject:
        return False

    loc = area.Location
    if not isinstance(loc, DB.LocationPoint):
        return False

    curr_pt = loc.Point
    dist = math.hypot(curr_pt.X - center_xy[0], curr_pt.Y - center_xy[1])
    if dist <= CENTER_MOVE_TOL:
        return False

    target_pt = DB.XYZ(center_xy[0], center_xy[1], curr_pt.Z)
    try:
        loc.Point = target_pt
        doc.Regenerate()
        if area.Area <= 0:
            loc.Point = curr_pt
            doc.Regenerate()
            return False
        return True
    except Exception:
        try:
            loc.Point = curr_pt
            doc.Regenerate()
        except Exception:
            pass
        return False


def get_existing_areas_on_scheme_level(view):
    """Thu thập toàn bộ Area thuộc cùng AreaScheme và Level của view hiện hành."""
    scheme_id = view.AreaScheme.Id
    level_id = view.GenLevel.Id

    collector = (
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_Areas)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    valid_areas = []
    for a in collector:
        if not a.IsValidObject:
            continue
        if not a.AreaScheme or a.AreaScheme.Id != scheme_id:
            continue
        if a.LevelId != level_id:
            continue
        loc = a.Location
        if not isinstance(loc, DB.LocationPoint):
            continue
        if a.Area > 0:
            pt = loc.Point
            outer, holes = get_area_boundary_loops_2d(a)
            valid_areas.append({
                "area": a,
                "id_val": get_element_id_val(a.Id),
                "loc_xy": (pt.X, pt.Y),
                "outer": outer,
                "holes": holes,
            })

    return valid_areas


def get_tagged_area_ids_in_view(view):
    """Tập hợp ID của các Area đã có ít nhất 1 AreaTag trên khung nhìn hiện hành."""
    tags = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_AreaTags)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    tagged_ids = set()
    for t in tags:
        if t is None or not t.IsValidObject:
            continue
        try:
            a = t.Area
            if a is not None and a.IsValidObject:
                tagged_ids.add(get_element_id_val(a.Id))
        except Exception:
            pass
    return tagged_ids


def is_point_within_view_crop(view, x, y, z_val):
    """Kiểm tra điểm (x, y) có nằm trong phạm vi CropBox của View hay không (hỗ trợ cả CropBox xoay)."""
    try:
        if not view.CropBoxActive:
            return True
        cbox = view.CropBox
        if cbox is None:
            return True
        inv = cbox.Transform.Inverse
        pt_local = inv.OfPoint(DB.XYZ(x, y, z_val))
        return (
            cbox.Min.X <= pt_local.X <= cbox.Max.X
            and cbox.Min.Y <= pt_local.Y <= cbox.Max.Y
        )
    except Exception:
        return True


def find_existing_area_for_cell(cell_outer, cell_holes, center_xy, existing_records):
    """Kiểm tra ô hình học đã có Area nào chưa (kiểm tra kép nghiêm ngặt tránh chạm biên ô kế bên)."""
    cx, cy = center_xy
    for rec in existing_records:
        lx, ly = rec["loc_xy"]
        if clearance_in_shape(lx, ly, cell_outer, cell_holes) > 1e-4:
            return rec
        if rec["outer"] is not None:
            if clearance_in_shape(cx, cy, rec["outer"], rec["holes"]) > 1e-4:
                return rec
    return None


def is_new_area_conflicting_with_existing(new_area, existing_records):
    """Chốt chặn chống trùng tuyệt đối sau khi gọi NewArea."""
    for rec in existing_records:
        old_a = rec["area"]
        if old_a is not None and old_a.IsValidObject and old_a.Area <= 0:
            return True

    new_loc = new_area.Location.Point if isinstance(new_area.Location, DB.LocationPoint) else None
    new_outer, new_holes = get_area_boundary_loops_2d(new_area)

    for rec in existing_records:
        lx, ly = rec["loc_xy"]
        if new_outer is not None and clearance_in_shape(lx, ly, new_outer, new_holes) > 1e-4:
            return True
        if new_loc is not None and rec["outer"] is not None:
            if clearance_in_shape(new_loc.X, new_loc.Y, rec["outer"], rec["holes"]) > 1e-4:
                return True

    return False


def place_area_tag(view, area, tag_xy, tag_type):
    """Đặt AreaTag đúng tại tâm hình học của Area và gán đúng loại dタグ_エリア : 記号 番号."""
    if area is None or not area.IsValidObject or area.Area <= 0:
        return None

    if tag_xy is None:
        loc = area.Location
        if isinstance(loc, DB.LocationPoint):
            tag_xy = (loc.Point.X, loc.Point.Y)
        else:
            return None

    uv = DB.UV(tag_xy[0], tag_xy[1])
    try:
        new_tag = doc.Create.NewAreaTag(view, area, uv)
    except Exception:
        return None

    if new_tag is None:
        return None

    if tag_type is not None:
        target_tid = tag_type.Id
        try:
            if new_tag.GetTypeId() != target_tid:
                new_tag.ChangeTypeId(target_tid)
        except Exception:
            try:
                new_tag.AreaTagType = tag_type
            except Exception:
                pass

    try:
        if new_tag.HasLeader:
            new_tag.HasLeader = False
        head_pt = new_tag.TagHeadPosition
        if head_pt is not None:
            if math.hypot(head_pt.X - tag_xy[0], head_pt.Y - tag_xy[1]) > CENTER_MOVE_TOL:
                new_tag.TagHeadPosition = DB.XYZ(tag_xy[0], tag_xy[1], head_pt.Z)
    except Exception:
        pass

    return new_tag


# ---------------------------------------------------------------------------
# Main Entry
# ---------------------------------------------------------------------------

def main():
    if not isinstance(active_view, DB.ViewPlan) or active_view.ViewType != DB.ViewType.AreaPlan:
        forms.alert(
            u"Vui lòng mở và kích hoạt một khung nhìn Area Plan trước khi chạy tool.",
            warn_icon=True,
        )
        return

    if not active_view.AreaScheme or not active_view.GenLevel:
        forms.alert(
            u"View Area Plan hiện hành chưa có Area Scheme hoặc Level hợp lệ.",
            warn_icon=True,
        )
        return

    segs = collect_boundary_segments_for_view(active_view)
    if not segs:
        forms.alert(
            u"Không tìm thấy Area Boundary Lines trên khung nhìn hiện hành.",
            warn_icon=True,
        )
        return

    cells = extract_closed_cells(segs, tol=PT_CLUSTER_TOL)
    if not cells:
        cells = extract_closed_cells(segs, tol=5e-3)

    tag_type, is_exact_tag_type = find_target_area_tag_type(doc)

    existing_records = get_existing_areas_on_scheme_level(active_view)
    if not cells and not existing_records:
        forms.alert(
            u"Không tìm thấy ô hình học khép kín nào được tạo bởi Area Boundary Lines.",
            warn_icon=True,
        )
        return

    created_area_count = 0
    skipped_existing_count = 0
    centered_existing_count = 0
    created_tag_count = 0

    t = DB.Transaction(doc, u"Auto Place Areas and Area Tags")
    fail_opts = t.GetFailureHandlingOptions()
    fail_opts.SetFailuresPreprocessor(QuietAreaWarningSwallower())
    t.SetFailureHandlingOptions(fail_opts)

    t.Start()
    try:
        if tag_type is not None and isinstance(tag_type, DB.FamilySymbol) and not tag_type.IsActive:
            try:
                tag_type.Activate()
                doc.Regenerate()
            except Exception:
                pass

        tagged_area_ids = get_tagged_area_ids_in_view(active_view)
        handled_area_ids = set()

        # 1. Duyệt từng ô hình học kín trên mặt bằng
        for cell_outer, cell_holes in cells:
            cell_center = compute_exact_shape_center(cell_outer, cell_holes)
            if cell_center is None:
                continue

            matched_rec = find_existing_area_for_cell(
                cell_outer, cell_holes, cell_center, existing_records
            )

            if matched_rec is not None:
                # Ô đã có Area -> không đặt thêm Area mới, căn chuẩn tâm hình học và bổ sung Tag nếu thiếu
                old_area = matched_rec["area"]
                old_id_val = matched_rec["id_val"]
                skipped_existing_count += 1

                if old_id_val not in handled_area_ids:
                    handled_area_ids.add(old_id_val)
                    exact_center = compute_area_element_center(old_area, cell_center)
                    if move_area_to_center(old_area, exact_center):
                        centered_existing_count += 1
                    final_pt = (
                        (old_area.Location.Point.X, old_area.Location.Point.Y)
                        if isinstance(old_area.Location, DB.LocationPoint)
                        else exact_center
                    )
                    matched_rec["loc_xy"] = final_pt

                    if old_id_val not in tagged_area_ids:
                        if place_area_tag(active_view, old_area, final_pt, tag_type) is not None:
                            tagged_area_ids.add(old_id_val)
                            created_tag_count += 1
                continue

            # Ô chưa có Area -> tạo Area mới đúng tại tâm hình học
            new_area = None
            try:
                new_area = doc.Create.NewArea(active_view, DB.UV(cell_center[0], cell_center[1]))
            except Exception:
                new_area = None

            if new_area is None:
                continue

            doc.Regenerate()

            if new_area.Area <= 0 or is_new_area_conflicting_with_existing(new_area, existing_records):
                try:
                    doc.Delete(new_area.Id)
                    doc.Regenerate()
                except Exception:
                    pass
                continue

            # Tinh chỉnh lại tọa độ theo biên thực tế của Revit Area để đảm bảo trùng khít 100% tâm hình học
            exact_center = compute_area_element_center(new_area, cell_center)
            move_area_to_center(new_area, exact_center)

            final_loc = (
                (new_area.Location.Point.X, new_area.Location.Point.Y)
                if isinstance(new_area.Location, DB.LocationPoint)
                else exact_center
            )
            new_outer, new_holes = get_area_boundary_loops_2d(new_area)
            new_id_val = get_element_id_val(new_area.Id)

            existing_records.append({
                "area": new_area,
                "id_val": new_id_val,
                "loc_xy": final_loc,
                "outer": new_outer or cell_outer,
                "holes": new_holes if new_outer is not None else cell_holes,
            })
            handled_area_ids.add(new_id_val)
            created_area_count += 1

            # Đặt Area Tag tại đúng tâm hình học
            if new_id_val not in tagged_area_ids:
                if place_area_tag(active_view, new_area, final_loc, tag_type) is not None:
                    tagged_area_ids.add(new_id_val)
                    created_tag_count += 1

        # 2. Quét lại các Area hiện hữu nằm trong phạm vi View: nếu còn thiếu Tag hoặc lệch tâm thì xử lý nốt
        z_lvl = active_view.GenLevel.Elevation
        for rec in existing_records:
            old_area = rec["area"]
            old_id_val = rec["id_val"]
            if old_area is None or not old_area.IsValidObject or old_area.Area <= 0:
                continue
            if not is_point_within_view_crop(active_view, rec["loc_xy"][0], rec["loc_xy"][1], z_lvl):
                continue

            if old_id_val not in handled_area_ids:
                handled_area_ids.add(old_id_val)
                exact_center = compute_area_element_center(old_area, rec["loc_xy"])
                if move_area_to_center(old_area, exact_center):
                    centered_existing_count += 1
                if isinstance(old_area.Location, DB.LocationPoint):
                    rec["loc_xy"] = (old_area.Location.Point.X, old_area.Location.Point.Y)

            if old_id_val not in tagged_area_ids:
                if place_area_tag(active_view, old_area, rec["loc_xy"], tag_type) is not None:
                    tagged_area_ids.add(old_id_val)
                    created_tag_count += 1

        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise

    used_tag_label = u"Chưa có Area Tag Type trong dự án"
    if tag_type is not None:
        f_name, t_name = _get_symbol_family_and_type_name(tag_type)
        used_tag_label = u"{0} : {1}".format(f_name, t_name)

    msg = (
        u"Hoàn tất!\n"
        u"- Area mới đặt: {0}\n"
        u"- Ô đã có Area (giữ nguyên, không đặt trùng): {1}\n"
        u"- Area cũ đã căn lại đúng tâm hình học: {2}\n"
        u"- Area Tag đã gắn thêm: {3}\n"
        u"- Loại Tag sử dụng: {4}".format(
            created_area_count,
            skipped_existing_count,
            centered_existing_count,
            created_tag_count,
            used_tag_label,
        )
    )
    if tag_type is not None and not is_exact_tag_type:
        msg += u"\n(Lưu ý: Không tìm thấy đúng '{0} : {1}' trong file, đã dùng loại gần nhất)".format(
            TARGET_TAG_FAMILY, TARGET_TAG_TYPE
        )

    forms.alert(msg, title=u"Auto Area")


if __name__ == "__main__":
    main()
