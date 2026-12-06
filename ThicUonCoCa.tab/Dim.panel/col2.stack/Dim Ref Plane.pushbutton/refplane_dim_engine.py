# -*- coding: utf-8 -*-
"""Engine tạo Dimension cho Reference Plane file Host trên Revit 2024.

Tính năng chính:
- Chỉ thu thập Reference Plane trong file Host (kể cả trong Group), loại bỏ hoàn toàn file Link.
- Tự động nhận diện hướng mặt ngoài bằng thuật toán chiếu tia 4 hướng theo tường công trình
  (hỗ trợ chính xác cả góc lõm chữ L, khe lõm chữ U, mặt bằng giật cấp nhiều đoạn).
- Gộp các cụm Reference Plane thẳng hàng thành 1 chuỗi Dimension duy nhất khi không bị cánh lồi
  hoặc khe lõm chắn ngang giữa hai cụm.
- Chống đè số Dimension trên cùng 1 chuỗi Dim (trượt đoạn hẹp đầu mút ra ngoài nét gióng,
  so le các đoạn hẹp giữa chuỗi) và tắt hoàn toàn Leader (BuiltInParameter.DIM_LEADER = 0).
"""
from __future__ import division, print_function

try:
    from Autodesk.Revit.DB import (
        BuiltInCategory,
        BuiltInParameter,
        CurveElement,
        DimensionStyleType,
        DimensionType,
        FilteredElementCollector,
        Group,
        Line,
        Reference,
        ReferenceArray,
        ReferencePlane,
        UnitTypeId,
        UnitUtils,
        Wall,
    )
    HAS_REVIT = True
except ImportError:
    HAS_REVIT = False


MM_PER_FOOT = 304.8


def mm_to_feet(mm_val):
    val = float(mm_val)
    if HAS_REVIT:
        try:
            return UnitUtils.ConvertToInternalUnits(val, UnitTypeId.Millimeters)
        except Exception:
            pass
    return val / MM_PER_FOOT


def feet_to_mm(ft_val):
    return float(ft_val) * MM_PER_FOOT


def get_id_val(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return int(eid.Value)
    return int(eid.IntegerValue)


def get_linear_dimension_types(doc):
    """Trả về danh sách (tên, DimensionType) của các kiểu Linear Dimension đã sắp xếp."""
    result = []
    if not HAS_REVIT or doc is None:
        return result
    col = FilteredElementCollector(doc).OfClass(DimensionType)
    for dt in col:
        try:
            if dt.StyleType != DimensionStyleType.Linear:
                continue
            p_name = dt.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            name = p_name.AsString() if (p_name is not None and p_name.HasValue) else None
            if not name:
                name = getattr(dt, "Name", None) or u"DimensionType {}".format(get_id_val(dt.Id))
            result.append((name, dt))
        except Exception:
            continue
    result.sort(key=lambda pair: pair[0].lower())
    return result


class RefPlaneItem(object):
    """Bọc 1 ReferencePlane thuộc file Host."""

    def __init__(self, elem):
        self.elem = elem
        self.elem_id = elem.Id
        self.key = get_id_val(elem.Id)

    def get_endpoints_3d(self):
        elem = self.elem
        try:
            p1 = elem.BubbleEnd
            p2 = elem.FreeEnd
        except Exception:
            plane = elem.GetPlane()
            p1 = plane.Origin
            p2 = plane.Origin + plane.XVec
        return p1, p2

    def get_endpoints_2d(self, active_view):
        p1, p2 = self.get_endpoints_3d()
        return _to_2d_coords(p1, p2, active_view)

    def get_normal_3d(self):
        try:
            n = self.elem.Normal
            if n.GetLength() < 1e-9:
                return None
            return n.Normalize()
        except Exception:
            return None

    def get_dim_reference(self):
        try:
            ref = self.elem.GetReference()
            if ref is None:
                ref = Reference(self.elem)
            return ref
        except Exception:
            return None


def _to_2d_coords(p1_3d, p2_3d, active_view):
    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()
    v1 = p1_3d - origin
    v2 = p2_3d - origin
    return (
        (v1.DotProduct(right_dir), v1.DotProduct(up_dir)),
        (v2.DotProduct(right_dir), v2.DotProduct(up_dir)),
    )


def _collect_group_refplanes(doc, group_elem, collected):
    for member_id in group_elem.GetMemberIds():
        member = doc.GetElement(member_id)
        if member is None or not member.IsValidObject:
            continue
        if isinstance(member, Group):
            _collect_group_refplanes(doc, member, collected)
        elif isinstance(member, ReferencePlane):
            item = RefPlaneItem(member)
            collected[item.key] = item


def collect_candidate_refplanes(doc, active_view):
    """Thu thập toàn bộ ReferencePlane hợp lệ trong file Host hiển thị ở View hiện hành."""
    candidates = {}
    view_dir = active_view.ViewDirection.Normalize()

    for rp in FilteredElementCollector(doc, active_view.Id).OfClass(ReferencePlane):
        if rp is None or not rp.IsValidObject:
            continue
        item = RefPlaneItem(rp)
        n = item.get_normal_3d()
        if n is None or abs(n.DotProduct(view_dir)) > 0.95:
            continue
        candidates[item.key] = item

    for grp in FilteredElementCollector(doc, active_view.Id).OfClass(Group):
        if grp is None or not grp.IsValidObject:
            continue
        tmp = {}
        _collect_group_refplanes(doc, grp, tmp)
        for k, item in tmp.items():
            if k in candidates:
                continue
            n = item.get_normal_3d()
            if n is None or abs(n.DotProduct(view_dir)) > 0.95:
                continue
            candidates[k] = item

    return list(candidates.values())


def collect_host_walls_2d(doc, active_view, rp_records):
    """Thu thập hộp bao 2D của các tường file Host trong View hiện hành."""
    obstacles = []
    if not HAS_REVIT or doc is None or active_view is None:
        return obstacles

    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()

    if rp_records:
        pad = mm_to_feet(5000.0)
        sel_x0 = min(r["x_min"] for r in rp_records) - pad
        sel_x1 = max(r["x_max"] for r in rp_records) + pad
        sel_y0 = min(r["y_min"] for r in rp_records) - pad
        sel_y1 = max(r["y_max"] for r in rp_records) + pad
    else:
        sel_x0 = sel_y0 = -1e9
        sel_x1 = sel_y1 = 1e9

    for w in FilteredElementCollector(doc, active_view.Id).OfClass(Wall):
        if w is None or not w.IsValidObject:
            continue
        try:
            loc = w.Location
            if loc is None or not hasattr(loc, "Curve") or loc.Curve is None:
                continue
            crv = loc.Curve
            p1 = crv.GetEndPoint(0)
            p2 = crv.GetEndPoint(1)
            v1 = p1 - origin
            v2 = p2 - origin
            x1, y1 = v1.DotProduct(right_dir), v1.DotProduct(up_dir)
            x2, y2 = v2.DotProduct(right_dir), v2.DotProduct(up_dir)
            half_w = 0.5 * getattr(w, "Width", mm_to_feet(150.0))
            bx0, bx1 = min(x1, x2) - half_w, max(x1, x2) + half_w
            by0, by1 = min(y1, y2) - half_w, max(y1, y2) + half_w
            if bx1 < sel_x0 or bx0 > sel_x1 or by1 < sel_y0 or by0 > sel_y1:
                continue
            obstacles.append((bx0, bx1, by0, by1))
        except Exception:
            continue

    # Nếu View không có Wall nào (VD: mặt bằng vẽ thử bằng Detail/Model Line) -> dùng đường biên Line làm vật cản
    if not obstacles:
        lines_cat_id = int(BuiltInCategory.OST_Lines)
        pad_line = mm_to_feet(30.0)
        for ce in FilteredElementCollector(doc, active_view.Id).OfClass(CurveElement):
            if ce is None or not ce.IsValidObject:
                continue
            try:
                cat = ce.Category
                if cat is None or get_id_val(cat.Id) != lines_cat_id:
                    continue
                crv = ce.GeometryCurve
                if crv is None or not isinstance(crv, Line):
                    continue
                p1 = crv.GetEndPoint(0)
                p2 = crv.GetEndPoint(1)
                v1 = p1 - origin
                v2 = p2 - origin
                x1, y1 = v1.DotProduct(right_dir), v1.DotProduct(up_dir)
                x2, y2 = v2.DotProduct(right_dir), v2.DotProduct(up_dir)
                bx0, bx1 = min(x1, x2) - pad_line, max(x1, x2) + pad_line
                by0, by1 = min(y1, y2) - pad_line, max(y1, y2) + pad_line
                if bx1 < sel_x0 or bx0 > sel_x1 or by1 < sel_y0 or by0 > sel_y1:
                    continue
                obstacles.append((bx0, bx1, by0, by1))
            except Exception:
                continue

    return obstacles


def build_refplane_records(items, active_view):
    """Chuyển danh sách RefPlaneItem thành bản ghi 2D chuẩn hóa phục vụ phân cụm & tạo Dim."""
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()
    records = []

    for idx, item in enumerate(items):
        normal = item.get_normal_3d()
        if normal is None:
            continue
        dot_right = abs(normal.DotProduct(right_dir))
        dot_up = abs(normal.DotProduct(up_dir))
        (x1, y1), (x2, y2) = item.get_endpoints_2d(active_view)

        if dot_right >= dot_up and dot_right >= 0.7:
            orient = "V"
            u_coord = 0.5 * (x1 + x2)
            v_min, v_max = min(y1, y2), max(y1, y2)
        elif dot_up > dot_right and dot_up >= 0.7:
            orient = "H"
            u_coord = 0.5 * (y1 + y2)
            v_min, v_max = min(x1, x2), max(x1, x2)
        else:
            continue

        records.append({
            "idx": idx,
            "item": item,
            "orient": orient,
            "u": u_coord,
            "v_min": v_min,
            "v_max": v_max,
            "v_mid": 0.5 * (v_min + v_max),
            "x_min": min(x1, x2),
            "x_max": max(x1, x2),
            "y_min": min(y1, y2),
            "y_max": max(y1, y2),
        })

    return records


def _median(values):
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return 0.5 * (s[mid - 1] + s[mid])


def _dedup_cluster_records(recs, tol_ft):
    """Sắp xếp theo u và loại bỏ các Ref Plane trùng vị trí."""
    if not recs:
        return []
    ordered = sorted(recs, key=lambda r: r["u"])
    cleaned = []
    for r in ordered:
        if cleaned and abs(r["u"] - cleaned[-1]["u"]) <= tol_ft:
            continue
        cleaned.append(r)
    return cleaned


def _cluster_by_span_band(recs, align_tol_ft):
    """Giai đoạn 1: Gom các Ref Plane cùng phương có cùng dải [v_min, v_max] trong align_tol_ft."""
    if not recs:
        return []
    sorted_recs = sorted(recs, key=lambda r: (r["v_min"], r["v_max"]))
    clusters = []
    for r in sorted_recs:
        best_cl = None
        best_dist = align_tol_ft + 1e-9
        for cl in clusters:
            med_lo = _median([x["v_min"] for x in cl])
            med_hi = _median([x["v_max"] for x in cl])
            d_lo = abs(r["v_min"] - med_lo)
            d_hi = abs(r["v_max"] - med_hi)
            if d_lo <= align_tol_ft and d_hi <= align_tol_ft:
                score = max(d_lo, d_hi)
                if score < best_dist:
                    best_dist = score
                    best_cl = cl
        if best_cl is not None:
            best_cl.append(r)
        else:
            clusters.append([r])
    return clusters


def _count_open_cardinal_rays(px, py, wall_obstacles):
    """Đếm số hướng chính (+X, -X, +Y, -Y) từ điểm (px, py) nhìn thẳng ra ngoài không gặp tường.

    - Điểm nằm BÊN TRONG công trình khép kín: 0 tia thoáng.
    - Điểm nằm trong khe lõm chữ U: >= 1 tia thoáng (thoát ra miệng khe lõm).
    - Điểm nằm ở góc lõm chữ L: >= 2 tia thoáng.
    - Điểm nằm ở biên ngoài phẳng: >= 3 tia thoáng.
    """
    tol = mm_to_feet(80.0)
    hit_px = False
    hit_nx = False
    hit_py = False
    hit_ny = False

    for (bx0, bx1, by0, by1) in wall_obstacles:
        if by0 - tol <= py <= by1 + tol:
            if bx1 > px + tol:
                hit_px = True
            if bx0 < px - tol:
                hit_nx = True
        if bx0 - tol <= px <= bx1 + tol:
            if by1 > py + tol:
                hit_py = True
            if by0 < py - tol:
                hit_ny = True
        if hit_px and hit_nx and hit_py and hit_ny:
            return 0

    return (0 if hit_px else 1) + (0 if hit_nx else 1) + (0 if hit_py else 1) + (0 if hit_ny else 1)


def _ray_hits_wall_along(px, py, axis, sign, wall_obstacles):
    """Kiểm tra tia từ (px, py) dọc theo trục ('X' hoặc 'Y') theo chiều sign (+1/-1) có gặp tường không."""
    tol = mm_to_feet(80.0)
    for (bx0, bx1, by0, by1) in wall_obstacles:
        if axis == "Y":
            if bx0 - tol <= px <= bx1 + tol:
                if sign > 0 and by1 > py + tol:
                    return True
                if sign < 0 and by0 < py - tol:
                    return True
        else:
            if by0 - tol <= py <= by1 + tol:
                if sign > 0 and bx1 > px + tol:
                    return True
                if sign < 0 and bx0 < px - tol:
                    return True
    return False


def _detect_side_fallback_no_walls(cl, same_orient_records, total_x_range, total_y_range):
    """Dự phòng khi view không có tường: dùng các Ref Plane cùng phương và tâm tổng thể."""
    orient = cl[0]["orient"]
    cl_idxs = set(r["idx"] for r in cl)
    strip_half = mm_to_feet(180.0)
    clearance = mm_to_feet(150.0)

    pos_votes = 0
    neg_votes = 0
    for r in cl:
        u = r["u"]
        v0, v1 = r["v_min"], r["v_max"]
        has_pos = False
        has_neg = False
        for other in same_orient_records:
            if other["idx"] in cl_idxs:
                continue
            if orient == "V":
                ou0, ou1, ov0, ov1 = other["x_min"], other["x_max"], other["y_min"], other["y_max"]
            else:
                ou0, ou1, ov0, ov1 = other["y_min"], other["y_max"], other["x_min"], other["x_max"]
            if ou1 < u - strip_half or ou0 > u + strip_half:
                continue
            if ov1 > v1 + clearance:
                has_pos = True
            if ov0 < v0 - clearance:
                has_neg = True
        if has_neg and not has_pos:
            pos_votes += 1
        elif has_pos and not has_neg:
            neg_votes += 1

    if pos_votes > neg_votes:
        return 1
    if neg_votes > pos_votes:
        return -1

    total_lo, total_hi = total_y_range if orient == "V" else total_x_range
    total_span = total_hi - total_lo
    cl_lo = _median([x["v_min"] for x in cl])
    cl_hi = _median([x["v_max"] for x in cl])
    if total_span > mm_to_feet(2000.0) and (cl_hi - cl_lo) < 0.55 * total_span:
        return 1 if 0.5 * (cl_lo + cl_hi) >= 0.5 * (total_lo + total_hi) else -1
    return 0


def _vote_cluster_side(cl, same_orient_records, wall_obstacles, total_x_range, total_y_range):
    """Biểu quyết hướng mặt ngoài (+1, -1, hoặc 0) cho cả cụm Ref Plane bằng chiếu tia 4 hướng.

    Xử lý chính xác mọi hình dạng gấp khúc (L, U, khe lõm, cánh lồi): đầu thò ra khoảng trống
    bên ngoài (kể cả khe chữ U) luôn có nhiều tia thoát ra ngoài trời hơn đầu nằm trong nhà.
    """
    if not wall_obstacles:
        return _detect_side_fallback_no_walls(cl, same_orient_records, total_x_range, total_y_range)

    orient = cl[0]["orient"]
    cl_lo = _median([x["v_min"] for x in cl])
    cl_hi = _median([x["v_max"] for x in cl])
    eps = mm_to_feet(120.0)

    # Tạo danh sách điểm lấy mẫu u nằm giữa các cặp Ref Plane để tránh cạ vào tường góc vuông
    us = sorted(set(round(x["u"], 5) for x in cl))
    sample_us = []
    if len(us) >= 2:
        for i in range(len(us) - 1):
            if us[i + 1] - us[i] > mm_to_feet(50.0):
                sample_us.append(0.5 * (us[i] + us[i + 1]))
    if not sample_us:
        sample_us = list(us)
    if len(sample_us) > 9:
        step = max(1, len(sample_us) // 9)
        sample_us = sample_us[::step]

    pos_votes = 0
    neg_votes = 0
    v_axis = "Y" if orient == "V" else "X"

    for u_s in sample_us:
        if orient == "V":
            p_pos = (u_s, cl_hi + eps)
            p_neg = (u_s, cl_lo - eps)
        else:
            p_pos = (cl_hi + eps, u_s)
            p_neg = (cl_lo - eps, u_s)

        open_pos = _count_open_cardinal_rays(p_pos[0], p_pos[1], wall_obstacles)
        open_neg = _count_open_cardinal_rays(p_neg[0], p_neg[1], wall_obstacles)

        if open_pos > open_neg:
            pos_votes += 1
        elif open_neg > open_pos:
            neg_votes += 1
        else:
            # Hòa số tia mở (VD: cả 2 đầu cùng thoáng hoặc cùng kín) -> kiểm tra trực tiếp dọc trục v
            hit_pos = _ray_hits_wall_along(p_pos[0], p_pos[1], v_axis, 1, wall_obstacles)
            hit_neg = _ray_hits_wall_along(p_neg[0], p_neg[1], v_axis, -1, wall_obstacles)
            if hit_neg and not hit_pos:
                pos_votes += 1
            elif hit_pos and not hit_neg:
                neg_votes += 1

    if pos_votes > neg_votes:
        return 1
    if neg_votes > pos_votes:
        return -1

    return _detect_side_fallback_no_walls(cl, same_orient_records, total_x_range, total_y_range)


def _split_cluster_at_obstacles(cl, side_sign, offset_ft, wall_obstacles, recessed_clusters):
    """Tách 1 cụm thẳng hàng thành nhiều cụm con nếu giữa 2 phần có cánh lồi (tường) hoặc khe lõm chắn ngang.

    Ví dụ trên mặt bằng phức tạp:
    - Hai cánh dưới nằm cùng đường thẳng nhưng ở giữa có khe lõm chữ U -> tách thành 2 dim riêng.
    - Hai đoạn lõm phía phải thẳng hàng nhưng ở giữa có phòng lồi ra ngoài -> tách thành 2 dim riêng.
    - Một tường thẳng liên tục đi qua nhiều phòng -> giữ nguyên gộp thành 1 dim duy nhất!
    """
    deduped = _dedup_cluster_records(cl, mm_to_feet(1.0))
    if len(deduped) < 2:
        return [deduped] if deduped else []

    orient = deduped[0]["orient"]
    v_outers = [(x["v_max"] if side_sign > 0 else x["v_min"]) for x in deduped]
    v_edge = max(v_outers) if side_sign > 0 else min(v_outers)
    v_dim = v_edge + side_sign * offset_ft
    cl_v_min = min(x["v_min"] for x in deduped)
    cl_v_max = max(x["v_max"] for x in deduped)

    gap_margin = mm_to_feet(150.0)
    dim_band = mm_to_feet(120.0)
    wall_tol = mm_to_feet(100.0)

    def _gap_is_blocked(u_a, u_b):
        g0 = u_a + gap_margin
        g1 = u_b - gap_margin
        if g1 <= g0:
            return False

        # 1. Tường lồi cắt TRỰC TIẾP qua đường dim v_dim giữa [g0, g1]
        #    (VD: cánh phòng lồi ra giữa 2 đoạn lõm thẳng hàng bên phải)
        for (bx0, bx1, by0, by1) in wall_obstacles:
            if orient == "V":
                wu0, wu1, wv0, wv1 = bx0, bx1, by0, by1
            else:
                wu0, wu1, wv0, wv1 = by0, by1, bx0, bx1
            if wu1 < g0 or wu0 > g1:
                continue
            if wv0 - dim_band <= v_dim <= wv1 + dim_band:
                return True

        # 2. Khe lõm thụt vào (VD: khe chữ U giữa 2 cánh đáy):
        #    CHỈ tách khi KHÔNG có tường mặt biên liên tục chạy qua tâm khoảng hở [u_a, u_b]
        #    VÀ có một cụm Ref Plane thụt lõm nằm lọt trong khoảng [u_a, u_b].
        if recessed_clusters:
            u_mid = 0.5 * (u_a + u_b)
            has_host_wall = False
            for (bx0, bx1, by0, by1) in wall_obstacles:
                if orient == "V":
                    wu0, wu1, wv0, wv1 = bx0, bx1, by0, by1
                else:
                    wu0, wu1, wv0, wv1 = by0, by1, bx0, bx1
                if wu0 - wall_tol <= u_mid <= wu1 + wall_tol:
                    if wv1 >= cl_v_min - wall_tol and wv0 <= cl_v_max + wall_tol:
                        has_host_wall = True
                        break

            if not has_host_wall:
                for rc in recessed_clusters:
                    if not rc:
                        continue
                    ru0 = min(x["u"] for x in rc)
                    ru1 = max(x["u"] for x in rc)
                    ov = min(u_b, ru1) - max(u_a, ru0)
                    if ov > mm_to_feet(300.0):
                        return True

        return False

    parts = []
    cur_part = [deduped[0]]
    for i in range(1, len(deduped)):
        prev_u = deduped[i - 1]["u"]
        curr_u = deduped[i]["u"]
        if _gap_is_blocked(prev_u, curr_u):
            parts.append(cur_part)
            cur_part = [deduped[i]]
        else:
            cur_part.append(deduped[i])
    parts.append(cur_part)
    return parts


def _merge_collinear_directed_clusters(clusters, side_sign, align_tol_ft, offset_ft, wall_obstacles):
    """Giai đoạn 2: Gộp các cụm cùng phương & cùng hướng có đầu biên ngoài thẳng hàng,
    nhưng tự động tách rời nếu có cánh lồi (tường) hoặc khe lõm chắn ngang ở giữa.
    """
    if not clusters:
        return []

    def _v_outer(r):
        return r["v_max"] if side_sign > 0 else r["v_min"]

    all_recs = []
    for cl in clusters:
        all_recs.extend(cl)

    sorted_recs = sorted(all_recs, key=_v_outer)
    collinear_groups = []

    for r in sorted_recs:
        vo = _v_outer(r)
        best_cl = None
        best_diff = align_tol_ft + 1e-9
        for cl in collinear_groups:
            med = _median([_v_outer(x) for x in cl])
            diff = abs(vo - med)
            if diff <= align_tol_ft and diff < best_diff:
                best_diff = diff
                best_cl = cl
        if best_cl is not None:
            best_cl.append(r)
        else:
            collinear_groups.append([r])

    # Hấp thụ Ref Plane đơn lẻ vào cụm đa phần tử gần nhất cùng dải v & gần u
    multi = [cl for cl in collinear_groups if len(cl) >= 2]
    singles = [cl[0] for cl in collinear_groups if len(cl) == 1]
    remaining_singles = []

    if multi and singles:
        u_attach_tol = mm_to_feet(2500.0)
        for s in singles:
            sv0, sv1 = s["v_min"], s["v_max"]
            best_cl = None
            best_score = 1e18
            for cl in multi:
                cv0 = min(x["v_min"] for x in cl)
                cv1 = max(x["v_max"] for x in cl)
                if min(sv1, cv1) - max(sv0, cv0) < -mm_to_feet(100.0):
                    continue
                cu0 = min(x["u"] for x in cl)
                cu1 = max(x["u"] for x in cl)
                if s["u"] < cu0 - u_attach_tol or s["u"] > cu1 + u_attach_tol:
                    continue
                med = _median([_v_outer(x) for x in cl])
                score = abs(_v_outer(s) - med)
                if score < best_score:
                    best_score = score
                    best_cl = cl
            if best_cl is not None:
                best_cl.append(s)
            else:
                remaining_singles.append([s])
        collinear_groups = multi + remaining_singles

    # Kiểm tra tách các nhóm thẳng hàng nếu có tường lồi hoặc cụm thụt lõm nằm chắn giữa 2 đầu
    final_clusters = []
    for idx_g, grp in enumerate(collinear_groups):
        if len(grp) < 2:
            final_clusters.append(grp)
            continue
        med_g = _median([_v_outer(x) for x in grp])
        # Các cụm khác cùng hướng nhưng thụt vào bên trong hơn nhóm hiện tại
        recessed = []
        for idx_o, other in enumerate(collinear_groups):
            if idx_o == idx_g or len(other) < 2:
                continue
            med_o = _median([_v_outer(x) for x in other])
            if (med_g - med_o) * side_sign > align_tol_ft:
                recessed.append(other)

        sub_parts = _split_cluster_at_obstacles(grp, side_sign, offset_ft, wall_obstacles, recessed)
        for part in sub_parts:
            if len(part) >= 2:
                final_clusters.append(part)

    return final_clusters


def _clamp_v_dim_for_opposing_wall(orient, side_sign, v_edge, v_dim, u_min, u_max, wall_obstacles):
    """Đảm bảo đường dim nằm trong khe lõm hẹp không bị đẩy đâm vào tường đối diện."""
    if not wall_obstacles:
        return v_dim
    pad_u = mm_to_feet(150.0)
    u0 = u_min + pad_u
    u1 = u_max - pad_u
    if u1 <= u0:
        u0, u1 = u_min, u_max

    clear_ft = mm_to_feet(250.0)
    nearest_opp = None

    for (bx0, bx1, by0, by1) in wall_obstacles:
        if orient == "V":
            wu0, wu1, wv0, wv1 = bx0, bx1, by0, by1
        else:
            wu0, wu1, wv0, wv1 = by0, by1, bx0, bx1
        if wu1 < u0 or wu0 > u1:
            continue
        if side_sign > 0:
            if wv0 > v_edge - mm_to_feet(50.0):
                if nearest_opp is None or wv0 < nearest_opp:
                    nearest_opp = wv0
        else:
            if wv1 < v_edge + mm_to_feet(50.0):
                if nearest_opp is None or wv1 > nearest_opp:
                    nearest_opp = wv1

    if nearest_opp is None:
        return v_dim

    if side_sign > 0 and v_dim > nearest_opp - clear_ft:
        clamped = max(v_edge, nearest_opp - clear_ft)
        return min(v_dim, clamped)
    if side_sign < 0 and v_dim < nearest_opp + clear_ft:
        clamped = min(v_edge, nearest_opp + clear_ft)
        return max(v_dim, clamped)
    return v_dim


def _resolve_parallel_chain_overlaps(chains, spacing_ft):
    """Tách các chuỗi Dim song song bị chồng lấn theo khoảng cách spacing_ft (mặc định 3mm * Scale)."""
    if len(chains) < 2 or spacing_ft <= 1e-6:
        return
    u_ov_tol = mm_to_feet(10.0)

    for orient in ("V", "H"):
        grp = [c for c in chains if c["orient"] == orient]
        if len(grp) < 2:
            continue
        for _ in range(12):
            changed = False
            for i in range(len(grp)):
                for j in range(i + 1, len(grp)):
                    ci, cj = grp[i], grp[j]
                    ov = min(ci["u_max"], cj["u_max"]) - max(ci["u_min"], cj["u_min"])
                    if ov <= u_ov_tol:
                        continue
                    dist = abs(ci["v_dim"] - cj["v_dim"])
                    if dist >= spacing_ft - 1e-5:
                        continue
                    if ci["side_sign"] == cj["side_sign"]:
                        s = ci["side_sign"]
                        if (cj["v_dim"] - ci["v_dim"]) * s >= 0:
                            cj["v_dim"] = ci["v_dim"] + s * spacing_ft
                        else:
                            ci["v_dim"] = cj["v_dim"] + s * spacing_ft
                    else:
                        if cj["v_dim"] >= ci["v_dim"]:
                            cj["v_dim"] = ci["v_dim"] + spacing_ft
                        else:
                            ci["v_dim"] = cj["v_dim"] + spacing_ft
                    changed = True
            if not changed:
                break


def plan_refplane_dim_chains(
    rp_records,
    wall_obstacles,
    selected_sides,
    offset_ft,
    spacing_ft,
    align_tol_ft=None,
):
    """Lập kế hoạch toàn bộ các chuỗi Dimension (hình học 2D thuần)."""
    if align_tol_ft is None:
        align_tol_ft = mm_to_feet(500.0)
    dedup_tol_ft = mm_to_feet(1.0)

    if not rp_records:
        return []

    all_xs = [r["x_min"] for r in rp_records] + [r["x_max"] for r in rp_records]
    all_ys = [r["y_min"] for r in rp_records] + [r["y_max"] for r in rp_records]
    rp_x0, rp_x1 = min(all_xs), max(all_xs)
    rp_y0, rp_y1 = min(all_ys), max(all_ys)
    pad_w = mm_to_feet(2500.0)
    local_walls = [
        wb for wb in wall_obstacles
        if wb[1] >= rp_x0 - pad_w and wb[0] <= rp_x1 + pad_w
        and wb[3] >= rp_y0 - pad_w and wb[2] <= rp_y1 + pad_w
    ]
    total_x_range = (rp_x0, rp_x1)
    total_y_range = (rp_y0, rp_y1)

    side_name_map = {
        ("V", 1): u"Trên",
        ("V", -1): u"Dưới",
        ("H", -1): u"Trái",
        ("H", 1): u"Phải",
    }

    chains = []

    for orient in ("V", "H"):
        o_recs = [r for r in rp_records if r["orient"] == orient]
        if len(o_recs) < 2:
            continue

        # Bước 1: Gom cụm sơ bộ theo dải [v_min, v_max] rồi biểu quyết hướng mặt ngoài bằng 4-ray
        band_clusters = _cluster_by_span_band(o_recs, align_tol_ft)
        pos_band_clusters = []
        neg_band_clusters = []
        both_recs = []

        for cl in band_clusters:
            side = _vote_cluster_side(cl, o_recs, local_walls, total_x_range, total_y_range)
            if side > 0:
                pos_band_clusters.append(cl)
            elif side < 0:
                neg_band_clusters.append(cl)
            else:
                both_recs.extend(cl)

        # Bước 2: Gộp các cụm cùng phía có đầu biên ngoài thẳng hàng (và tách nếu có cánh lồi/khe lõm giữa)
        pos_clusters = _merge_collinear_directed_clusters(
            pos_band_clusters, 1, align_tol_ft, offset_ft, local_walls
        )
        neg_clusters = _merge_collinear_directed_clusters(
            neg_band_clusters, -1, align_tol_ft, offset_ft, local_walls
        )

        # Chỉ gắn các Ref Plane xuyên suốt 2 đầu (side == 0) vào cụm mặt ngoài mà nó cắt qua
        v_cover_tol = mm_to_feet(300.0)
        u_corner_tol = mm_to_feet(1200.0)
        for p in both_recs:
            for cl in pos_clusters:
                med_v = _median([x["v_max"] for x in cl])
                cu0 = min(x["u"] for x in cl)
                cu1 = max(x["u"] for x in cl)
                if (p["v_min"] - v_cover_tol <= med_v <= p["v_max"] + v_cover_tol) and (
                    cu0 - u_corner_tol <= p["u"] <= cu1 + u_corner_tol
                ):
                    cl.append(p)
            for cl in neg_clusters:
                med_v = _median([x["v_min"] for x in cl])
                cu0 = min(x["u"] for x in cl)
                cu1 = max(x["u"] for x in cl)
                if (p["v_min"] - v_cover_tol <= med_v <= p["v_max"] + v_cover_tol) and (
                    cu0 - u_corner_tol <= p["u"] <= cu1 + u_corner_tol
                ):
                    cl.append(p)

        valid_pos = [cl for cl in pos_clusters if len(_dedup_cluster_records(cl, dedup_tol_ft)) >= 2]
        valid_neg = [cl for cl in neg_clusters if len(_dedup_cluster_records(cl, dedup_tol_ft)) >= 2]

        pos_name = side_name_map[(orient, 1)]
        neg_name = side_name_map[(orient, -1)]
        want_pos = pos_name in selected_sides
        want_neg = neg_name in selected_sides

        emitted_any = False

        if valid_pos or valid_neg:
            if want_pos and not want_neg and not valid_pos and valid_neg:
                directed_jobs = [(1, cl) for cl in valid_neg]
            elif want_neg and not want_pos and not valid_neg and valid_pos:
                directed_jobs = [(-1, cl) for cl in valid_pos]
            else:
                directed_jobs = []
                if want_pos:
                    for cl in valid_pos:
                        directed_jobs.append((1, cl))
                if want_neg:
                    for cl in valid_neg:
                        directed_jobs.append((-1, cl))

            for s_sign, cl in directed_jobs:
                deduped = _dedup_cluster_records(cl, dedup_tol_ft)
                if len(deduped) < 2:
                    continue
                v_outers = [(x["v_max"] if s_sign > 0 else x["v_min"]) for x in deduped]
                med_vo = _median(v_outers)
                core_vo = [v for v in v_outers if abs(v - med_vo) <= align_tol_ft]
                if not core_vo:
                    core_vo = v_outers
                v_edge = max(core_vo) if s_sign > 0 else min(core_vo)
                v_dim = v_edge + s_sign * offset_ft
                v_dim = _clamp_v_dim_for_opposing_wall(
                    orient, s_sign, v_edge, v_dim, deduped[0]["u"], deduped[-1]["u"], local_walls
                )

                chains.append({
                    "orient": orient,
                    "side_name": side_name_map[(orient, s_sign)],
                    "side_sign": s_sign,
                    "v_dim": v_dim,
                    "u_min": deduped[0]["u"],
                    "u_max": deduped[-1]["u"],
                    "records": deduped,
                })
                emitted_any = True

        if not emitted_any:
            deduped_all = _dedup_cluster_records(o_recs, dedup_tol_ft)
            if len(deduped_all) >= 2:
                if want_pos:
                    v_edge = max(x["v_max"] for x in deduped_all)
                    chains.append({
                        "orient": orient,
                        "side_name": pos_name,
                        "side_sign": 1,
                        "v_dim": v_edge + offset_ft,
                        "u_min": deduped_all[0]["u"],
                        "u_max": deduped_all[-1]["u"],
                        "records": deduped_all,
                    })
                if want_neg:
                    v_edge = min(x["v_min"] for x in deduped_all)
                    chains.append({
                        "orient": orient,
                        "side_name": neg_name,
                        "side_sign": -1,
                        "v_dim": v_edge - offset_ft,
                        "u_min": deduped_all[0]["u"],
                        "u_max": deduped_all[-1]["u"],
                        "records": deduped_all,
                    })

    _resolve_parallel_chain_overlaps(chains, spacing_ft)
    return chains


# ==============================================================================
# Chống đè số Dimension trên cùng 1 chuỗi Dim + Tắt Leader Dim
# ==============================================================================

def disable_dimension_leader(dim):
    """Tắt Leader trên đối tượng Dimension (BuiltInParameter.DIM_LEADER = 0)."""
    if not HAS_REVIT or dim is None:
        return False
    try:
        p = dim.get_Parameter(BuiltInParameter.DIM_LEADER)
        if p is not None and not p.IsReadOnly:
            p.Set(0)
            return True
    except Exception:
        pass
    return False


def estimate_text_width(text_str, text_h, width_factor=1.0):
    """Ước lượng bề rộng hộp chữ của 1 giá trị Dimension theo chiều cao chữ (đơn vị model feet)."""
    if not text_str:
        text_str = "000"
    units = 0.0
    for ch in text_str:
        if ch in (".", ",", ":", ";", "!", "|", " "):
            units += 0.28
        elif ch in ("-", "+", "/"):
            units += 0.42
        elif ch.isdigit():
            units += 0.62
        else:
            units += 0.68
    return (units * float(width_factor) + 0.15) * float(text_h)


def compute_non_overlapping_text_rows(segments_info, text_h, d_base, has_measured_n=True):
    """Thuật toán chống đè số trên cùng 1 chuỗi Dimension khớp bản vẽ mẫu:

    - Đoạn hẹp ở 2 đầu mút chuỗi (VD: 20mm): trượt thẳng dọc theo đường dim ra ngoài nét gióng đầu mút.
    - Đoạn đủ rộng chứa chữ số của chính nó: giữ nguyên tại tâm đoạn trên Hàng 0.
    - Đoạn hẹp ở giữa chuỗi nếu bị đè trên Hàng 0: so le sang phía đối diện đường dim (-1, +1, -2...).
    """
    n_seg = len(segments_info)
    if n_seg == 0:
        return []

    min_gap = 0.12 * text_h
    if abs(d_base) < 0.35 * text_h:
        neg_base = abs(d_base) + 1.15 * text_h
    else:
        neg_base = max(abs(d_base), 0.75 * text_h)
    row_step = 1.28 * text_h

    def _row_n_offset(row_idx):
        if row_idx == 0:
            return d_base
        if row_idx == -1:
            return -neg_base
        if row_idx > 0:
            return d_base + row_idx * row_step
        return -neg_base + (row_idx + 1) * row_step

    def _was_kicked(info):
        if abs(info["cur_u"] - info["orig_u"]) > 0.12 * text_h:
            return True
        if has_measured_n and abs(info["cur_n"] - d_base) > 0.35 * text_h:
            return True
        return False

    candidate_rows = [0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5]
    placed_by_row = {}

    def _is_row_free(row_idx, u_lo, u_hi):
        for (a0, a1) in placed_by_row.get(row_idx, ()):
            if u_lo < a1 + min_gap and u_hi > a0 - min_gap:
                return False
        return True

    def _place(row_idx, u_lo, u_hi):
        placed_by_row.setdefault(row_idx, []).append((u_lo, u_hi))

    results = [None] * n_seg
    handled = set()

    # Quy tắc A: Các đoạn đầu/cuối chuỗi quá hẹp -> trượt dọc theo đường dim ra ngoài nét gióng đầu mút
    for end_idx, sign in ((0, -1.0), (n_seg - 1, 1.0)):
        if end_idx in handled:
            continue
        info = segments_info[end_idx]
        if info["seg_len"] < 0.85 * info["text_w"]:
            hw = 0.5 * info["text_w"]
            u_shift = sign * (0.5 * info["seg_len"] + hw + 0.55 * text_h)
            target_u = info["orig_u"] + u_shift
            _place(0, target_u - hw, target_u + hw)
            results[end_idx] = {
                "row": 0,
                "u_shift": u_shift,
                "n_offset": d_base,
                "needs_move": True,
            }
            handled.add(end_idx)

    # Quy tắc B: Ưu tiên giữ nguyên trên Hàng 0 các đoạn đủ rộng
    wide_indices = []
    narrow_indices = []
    for i, info in enumerate(segments_info):
        if i in handled:
            continue
        if info["seg_len"] >= info["text_w"] * 0.95:
            wide_indices.append(i)
        else:
            narrow_indices.append(i)

    for i in wide_indices:
        info = segments_info[i]
        hw = 0.5 * info["text_w"]
        u_lo = info["orig_u"] - hw
        u_hi = info["orig_u"] + hw
        chosen_row = 0
        for r in candidate_rows:
            if _is_row_free(r, u_lo, u_hi):
                chosen_row = r
                break
        _place(chosen_row, u_lo, u_hi)
        results[i] = {
            "row": chosen_row,
            "u_shift": 0.0,
            "n_offset": _row_n_offset(chosen_row),
            "needs_move": (chosen_row != 0) or _was_kicked(info),
        }

    # Quy tắc C: Các đoạn hẹp nằm bên trong chuỗi -> so le hàng nếu bị đè trên Hàng 0
    for i in narrow_indices:
        info = segments_info[i]
        hw = 0.5 * info["text_w"]
        u_lo = info["orig_u"] - hw
        u_hi = info["orig_u"] + hw
        chosen_row = candidate_rows[-1]
        for r in candidate_rows:
            if _is_row_free(r, u_lo, u_hi):
                chosen_row = r
                break
        _place(chosen_row, u_lo, u_hi)
        results[i] = {
            "row": chosen_row,
            "u_shift": 0.0,
            "n_offset": _row_n_offset(chosen_row),
            "needs_move": (chosen_row != 0) or _was_kicked(info),
        }

    return results


def _get_dim_text_metrics(dim, active_view):
    """Đọc chiều cao chữ, hệ số chiều rộng và khoảng cách chữ từ DimensionType nhân tỉ lệ View."""
    view_scale = 100.0
    try:
        if active_view.Scale and active_view.Scale > 0:
            view_scale = float(active_view.Scale)
    except Exception:
        view_scale = 100.0

    text_size_paper = mm_to_feet(2.0)
    width_factor = 1.0
    text_offset_paper = mm_to_feet(0.5)

    try:
        dt = dim.DimensionType
        if dt is not None:
            try:
                p_ts = dt.get_Parameter(BuiltInParameter.TEXT_SIZE)
                if p_ts is not None and p_ts.HasValue and p_ts.AsDouble() > 1e-6:
                    text_size_paper = p_ts.AsDouble()
            except Exception:
                pass
            try:
                p_wf = dt.get_Parameter(BuiltInParameter.TEXT_WIDTH_SCALE)
                if p_wf is not None and p_wf.HasValue and p_wf.AsDouble() > 0.1:
                    width_factor = p_wf.AsDouble()
            except Exception:
                pass
            try:
                if hasattr(BuiltInParameter, "TEXT_DIST_FROM_LINE"):
                    p_to = dt.get_Parameter(BuiltInParameter.TEXT_DIST_FROM_LINE)
                    if p_to is not None and p_to.HasValue and p_to.AsDouble() >= 0.0:
                        text_offset_paper = p_to.AsDouble()
                elif hasattr(BuiltInParameter, "DIM_STYLE_TEXT_OFFSET"):
                    p_to = dt.get_Parameter(BuiltInParameter.DIM_STYLE_TEXT_OFFSET)
                    if p_to is not None and p_to.HasValue and p_to.AsDouble() >= 0.0:
                        text_offset_paper = p_to.AsDouble()
            except Exception:
                pass
    except Exception:
        pass

    return text_size_paper * view_scale, width_factor, text_offset_paper * view_scale


def resolve_dimension_text_overlaps(dim, active_view):
    """Phát hiện và dịch chuyển các số dim bị đè nhau trên cùng 1 chuỗi Dimension."""
    if not HAS_REVIT or dim is None:
        return 0
    try:
        segs = dim.Segments
        if segs is None or segs.Size < 2:
            return 0
    except Exception:
        return 0

    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()
    view_dir = active_view.ViewDirection.Normalize()

    try:
        dim_curve = dim.Curve
        d_dir = dim_curve.Direction.Normalize()
    except Exception:
        return 0

    if abs(d_dir.DotProduct(right_dir)) >= abs(d_dir.DotProduct(up_dir)):
        if d_dir.DotProduct(right_dir) < 0:
            d_dir = d_dir.Negate()
    else:
        if d_dir.DotProduct(up_dir) < 0:
            d_dir = d_dir.Negate()

    n_dir = view_dir.CrossProduct(d_dir)
    if n_dir.GetLength() < 1e-9:
        return 0
    n_dir = n_dir.Normalize()

    text_h, width_factor, text_off = _get_dim_text_metrics(dim, active_view)
    ref_origin = active_view.Origin

    raw_items = []
    for seg in segs:
        try:
            orig_pt = seg.Origin
            cur_pt = seg.TextPosition
            if orig_pt is None or cur_pt is None:
                continue
            val = seg.Value
            seg_len = float(val) if val is not None else 0.0
            txt = seg.ValueString
            if not txt:
                txt = "{:.0f}".format(feet_to_mm(seg_len))
            orig_u = (orig_pt - ref_origin).DotProduct(d_dir)
            cur_u = (cur_pt - ref_origin).DotProduct(d_dir)
            cur_n = (cur_pt - orig_pt).DotProduct(n_dir)
            raw_items.append({
                "seg": seg,
                "orig_pt": orig_pt,
                "orig_u": orig_u,
                "seg_len": seg_len,
                "text_w": estimate_text_width(txt, text_h, width_factor),
                "cur_u": cur_u,
                "cur_n": cur_n,
            })
        except Exception:
            continue

    if len(raw_items) < 2:
        return 0

    raw_items.sort(key=lambda it: it["orig_u"])

    centered_ns = [
        it["cur_n"]
        for it in raw_items
        if abs(it["cur_u"] - it["orig_u"]) <= 0.15 * text_h and abs(it["cur_n"]) > 1e-5
    ]
    has_measured_n = bool(centered_ns)
    if has_measured_n:
        med_n = _median(centered_ns)
        if med_n < 0:
            n_dir = n_dir.Negate()
            for it in raw_items:
                it["cur_n"] = -it["cur_n"]
            d_base = -med_n
        else:
            d_base = med_n
    else:
        d_base = text_off + 0.65 * text_h

    plan = compute_non_overlapping_text_rows(raw_items, text_h, d_base, has_measured_n=has_measured_n)
    adjusted = 0

    for it, res in zip(raw_items, plan):
        if not res["needs_move"]:
            continue
        seg = it["seg"]
        try:
            if not seg.IsTextPositionAdjustable():
                continue
            new_pos = it["orig_pt"] + d_dir * res.get("u_shift", 0.0) + n_dir * res["n_offset"]
            seg.TextPosition = new_pos
            adjusted += 1
        except Exception:
            continue

    return adjusted


def create_refplane_dimensions(
    doc,
    active_view,
    items,
    selected_sides,
    offset_ft,
    spacing_ft,
    align_tol_ft=None,
    dim_type=None,
):
    """Tạo toàn bộ chuỗi Dimension cho danh sách RefPlaneItem file Host (chạy trong Transaction)."""
    records = build_refplane_records(items, active_view)
    wall_obstacles = collect_host_walls_2d(doc, active_view, records)

    chains = plan_refplane_dim_chains(
        records,
        wall_obstacles,
        selected_sides,
        offset_ft=offset_ft,
        spacing_ft=spacing_ft,
        align_tol_ft=align_tol_ft,
    )

    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()

    created_dims = []
    errors = []
    ext_ft = mm_to_feet(300.0)

    for idx, ch in enumerate(chains):
        ref_arr = ReferenceArray()
        for r in ch["records"]:
            ref = r["item"].get_dim_reference()
            if ref is not None:
                ref_arr.Append(ref)
        if ref_arr.Size < 2:
            continue

        u0 = ch["u_min"] - ext_ft
        u1 = ch["u_max"] + ext_ft
        v_dim = ch["v_dim"]

        if ch["orient"] == "V":
            p1 = origin + right_dir * u0 + up_dir * v_dim
            p2 = origin + right_dir * u1 + up_dir * v_dim
        else:
            p1 = origin + right_dir * v_dim + up_dir * u0
            p2 = origin + right_dir * v_dim + up_dir * u1

        try:
            dim_line = Line.CreateBound(p1, p2)
            if dim_type is not None:
                dim = doc.Create.NewDimension(active_view, dim_line, ref_arr, dim_type)
            else:
                dim = doc.Create.NewDimension(active_view, dim_line, ref_arr)
            if dim is not None:
                disable_dimension_leader(dim)
                created_dims.append(dim)
        except Exception as ex:
            errors.append(u"Chuỗi {} ({}): {}".format(idx + 1, ch["side_name"], ex))

    adjusted_text_count = 0
    if created_dims:
        doc.Regenerate()
        for dim in created_dims:
            disable_dimension_leader(dim)
            adjusted_text_count += resolve_dimension_text_overlaps(dim, active_view)
        doc.Regenerate()
        for dim in created_dims:
            disable_dimension_leader(dim)

    return {
        "created_count": len(created_dims),
        "adjusted_text_count": adjusted_text_count,
        "chains_count": len(chains),
        "errors": errors,
    }
