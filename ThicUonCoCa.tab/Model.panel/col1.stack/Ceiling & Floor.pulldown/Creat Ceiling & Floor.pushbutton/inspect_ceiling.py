# -*- coding: utf-8 -*-
"""Diagnostic analyzer to inspect pre-drawn Ceilings/Floors in the active view
(e.g. 作業_1FL_天井) and compare them millimeter-by-millimeter against each
boundary mode so rules can be tuned to match 100%.
"""
from __future__ import division, print_function

import codecs
import os

from Autodesk.Revit.DB import (
    BuiltInCategory,
    ElementId,
    FilteredElementCollector,
    LocationCurve,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    Wall,
)

from boundary_engine import (
    MODE_ROOM_CENTER,
    MODE_ROOM_CORE,
    MODE_ROOM_FINISH,
    MODE_VISIBLE_WALLS,
    ViewBoundaryContext,
    _point_to_segment_dist,
    collect_rooms_for_view,
    compute_room_regions,
    feet_to_mm,
    get_active_level_id,
    get_id_val,
    get_room_center_xy,
    get_room_label,
    get_type_name,
    point_in_region,
    poly_symmetric_max_dist_ft,
    wall_footprint_polys,
)
from sketch_sync import (
    KIND_CEILING,
    collect_existing_finish_elements,
)


def _nearest_wall_info(doc, view, mid_xy, walls_cache):
    """Find nearest wall (even if hidden in view) to a polygon edge midpoint."""
    best = None
    for item in walls_cache:
        d_ft = _point_to_segment_dist(
            mid_xy[0], mid_xy[1],
            item["p0"][0], item["p0"][1],
            item["p1"][0], item["p1"][1],
        )
        if best is None or d_ft < best[0]:
            best = (d_ft, item)
    if best is None:
        return u"(không tìm thấy tường gần)"
    d_mm = feet_to_mm(best[0])
    w = best[1]
    face_offset_mm = d_mm - 0.5 * w["width_mm"]
    return u"Wall ID {} [{} / {}] dày {:.0f}mm (inView={}, ẩn={}) | cách tim={:.1f}mm, cách mặt={:+.1f}mm".format(
        w["id_val"], w["type_name"], w.get("kind", u""), w["width_mm"],
        u"CÓ" if w.get("in_view", True) else u"KHÔNG",
        u"CÓ" if w["hidden"] else u"không",
        d_mm, face_offset_mm,
    )


def _build_wall_cache(doc, view):
    view_wall_ids = set(
        get_id_val(w.Id) for w in FilteredElementCollector(doc, view.Id).OfClass(Wall)
    )
    lvl_id = get_active_level_id(doc, view)
    cache = []
    for w in FilteredElementCollector(doc).OfClass(Wall).WhereElementIsNotElementType():
        in_view = get_id_val(w.Id) in view_wall_ids
        if not in_view and lvl_id != ElementId.InvalidElementId:
            try:
                if w.LevelId != lvl_id:
                    continue
            except Exception:
                continue
        loc = getattr(w, "Location", None)
        if not isinstance(loc, LocationCurve) or loc.Curve is None:
            continue
        p0 = loc.Curve.GetEndPoint(0)
        p1 = loc.Curve.GetEndPoint(1)
        hidden = False
        try:
            hidden = bool(w.IsHidden(view))
        except Exception:
            hidden = False
        try:
            w_mm = feet_to_mm(float(w.Width))
        except Exception:
            w_mm = 0.0
        tname = u""
        wkind = u""
        try:
            if w.WallType is not None:
                tname = get_type_name(w.WallType, u"")
                wkind = str(w.WallType.Kind)
        except Exception:
            pass
        cache.append({
            "id_val": get_id_val(w.Id),
            "type_name": tname,
            "kind": wkind,
            "width_mm": w_mm,
            "hidden": hidden,
            "in_view": in_view,
            "p0": (float(p0.X), float(p0.Y)),
            "p1": (float(p1.X), float(p1.Y)),
        })
    return cache, view_wall_ids


def _inspect_room_boundary_elements(doc, view, room, view_wall_ids):
    """Return diagnostic lines describing all Room.GetBoundarySegments elements."""
    out = []
    opt = SpatialElementBoundaryOptions()
    opt.SpatialElementBoundaryLocation = SpatialElementBoundaryLocation.Finish
    seg_loops = room.GetBoundarySegments(opt)
    if not seg_loops:
        return out
    seen = set()
    for seg_list in seg_loops:
        for seg in seg_list:
            eid = seg.ElementId
            if eid is None or eid == ElementId.InvalidElementId:
                continue
            val = get_id_val(eid)
            if val in seen:
                continue
            seen.add(val)
            elem = doc.GetElement(eid)
            if elem is None:
                continue
            cat = elem.Category.Name if elem.Category else u"?"
            in_view = val in view_wall_ids
            hidden = False
            try:
                hidden = bool(elem.IsHidden(view))
            except Exception:
                pass
            extra = u""
            if isinstance(elem, Wall):
                tname = get_type_name(elem.WallType, u"") if elem.WallType else u""
                wkind = str(elem.WallType.Kind) if elem.WallType else u"?"
                w_mm = feet_to_mm(float(elem.Width))
                ps, used_g = wall_footprint_polys(elem)
                ins_cnt = 0
                try:
                    ins = elem.FindInserts(True, True, True, True)
                    ins_cnt = ins.Count if ins else 0
                except Exception:
                    pass
                extra = u" | Wall[{} / {}] dày={:.0f}mm | inView={} | hidden={} | inserts={} | polys={} (geom={})".format(
                    tname, wkind, w_mm, in_view, hidden, ins_cnt, len(ps), used_g
                )
            else:
                extra = u" | hidden={}".format(hidden)
            out.append(u"    * SegElem ID {} ({}){}".format(val, cat, extra))
    return out


def run_view_inspection(doc, view, excluded_keywords, report_path, output=None):
    """Inspect active view ceilings & rooms, compare all boundary modes, write report."""
    lines = []
    lvl_id = get_active_level_id(doc, view)
    lvl = doc.GetElement(lvl_id) if lvl_id is not None else None
    lvl_name = lvl.Name if lvl is not None else u"(Không có Level)"

    lines.append(u"=== BÁO CÁO PHÂN TÍCH TRẦN VẼ SẴN ===")
    lines.append(u"View: {} | ViewType: {} | Level: {}".format(
        view.Name, str(view.ViewType), lvl_name
    ))
    lines.append(u"Từ khóa loại trừ: {}".format(u", ".join(excluded_keywords)))

    inc_rooms, exc_rooms = collect_rooms_for_view(doc, view, excluded_keywords)
    lines.append(u"Tổng Room trên Level: {} (Hợp lệ: {} | Loại trừ: {})".format(
        len(inc_rooms) + len(exc_rooms), len(inc_rooms), len(exc_rooms)
    ))
    if exc_rooms:
        lines.append(u"  - Room bị loại trừ:")
        for rm, kw in exc_rooms:
            lines.append(u"    * {} [khớp từ khóa '{}']".format(get_room_label(rm), kw))

    ctx = ViewBoundaryContext(doc, view, include_columns=True, include_separators=True)
    lines.append(u"Đối tượng trong View: Tường hiển thị {}/{} | Cột hiển thị: {} | Room Separator: {}".format(
        ctx.wall_count, ctx.wall_total, ctx.column_count, ctx.separator_count
    ))

    if lvl_id is None or get_id_val(lvl_id) < 0:
        lines.append(u"CẢNH BÁO: View không có GenLevel -> không thể quét Ceiling theo Level.")
        _save_report(report_path, lines, output)
        return report_path, lines

    existing_ceils = collect_existing_finish_elements(doc, [lvl_id], KIND_CEILING)
    lines.append(u"Số Ceiling vẽ sẵn trên Level '{}': {}".format(lvl_name, len(existing_ceils)))

    # Compute regions under all 4 modes for comparison
    modes = [MODE_VISIBLE_WALLS, MODE_ROOM_FINISH, MODE_ROOM_CORE, MODE_ROOM_CENTER]
    regions_by_mode = {}
    for m in modes:
        regs, _ = compute_room_regions(
            doc, view, inc_rooms, mode=m,
            include_columns=True, include_separators=True,
            fallback_to_room_boundary=False,
        )
        regions_by_mode[m] = regs

    walls_cache, view_wall_ids = _build_wall_cache(doc, view)
    all_rooms = list(inc_rooms) + [r for r, _ in exc_rooms]

    mode_total_err = dict((m, []) for m in modes)

    lines.append(u"")
    lines.append(u"--- CHI TIẾT TỪNG TRẦN VẼ SẴN ---")
    for c in existing_ceils:
        covered = []
        for rm in all_rooms:
            ctr = get_room_center_xy(rm)
            if ctr is not None and point_in_region(ctr, c["outer"], c["holes"]):
                covered.append(rm)
        cov_labels = [get_room_label(r) for r in covered]
        lines.append(
            u"\n[Ceiling ID {}] Type='{}' | H={:.0f}mm | Area={:.2f}m2 | Verts={} | Holes={}".format(
                c["id_val"], c["type_name"], c["offset_mm"], c["area_m2"],
                len(c["outer"]), len(c["holes"]),
            )
        )
        lines.append(u"  Phòng bên trong ({}): {}".format(
            len(cov_labels), u", ".join(cov_labels) if cov_labels else u"(không có tâm Room nào bên trong)"
        ))

        best_mode = None
        best_dist_mm = 1e9
        best_reg = None
        for m in modes:
            # Find matching region containing any covered room
            matched_reg = None
            cov_uids = set(r.UniqueId for r in covered)
            for reg in regions_by_mode[m]:
                if cov_uids.intersection(set(reg.room_unique_ids)):
                    matched_reg = reg
                    break
            if matched_reg is None:
                lines.append(u"  - Mode {:14s}: không tìm thấy vùng tương ứng".format(m))
                continue
            d_ft = poly_symmetric_max_dist_ft(c["outer"], matched_reg.outer_pts)
            d_mm = feet_to_mm(d_ft)
            area_diff = c["area_m2"] - matched_reg.area_m2
            hole_diff = len(c["holes"]) - len(matched_reg.holes)
            mode_total_err[m].append(d_mm)
            lines.append(
                u"  - Mode {:14s}: sai lệch biên max={:6.1f}mm | chênh S={:+.2f}m2 | chênh lỗ={:+d} | nguồn={}".format(
                    m, d_mm, area_diff, hole_diff, matched_reg.source_note
                )
            )
            if d_mm < best_dist_mm:
                best_dist_mm = d_mm
                best_mode = m
                best_reg = matched_reg

        # Inspect edges that deviate > 5mm from visible_walls specifically
        vis_reg = None
        vis_dist_mm = 1e9
        cov_uids_set = set(r.UniqueId for r in covered)
        for reg in regions_by_mode[MODE_VISIBLE_WALLS]:
            if cov_uids_set.intersection(set(reg.room_unique_ids)):
                vis_reg = reg
                vis_dist_mm = feet_to_mm(poly_symmetric_max_dist_ft(c["outer"], reg.outer_pts))
                break

        if vis_dist_mm > 5.0:
            if vis_reg is not None:
                lines.append(u"  * Các cạnh của trần vẽ sẵn lệch > 5mm so với visible_walls:")
                outer = c["outer"]
                n = len(outer)
                deviated_shown = 0
                for i in range(n):
                    a = outer[i]
                    b = outer[(i + 1) % n]
                    mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
                    min_d = 1e9
                    rn = len(vis_reg.outer_pts)
                    for j in range(rn):
                        ra = vis_reg.outer_pts[j]
                        rb = vis_reg.outer_pts[(j + 1) % rn]
                        dd = _point_to_segment_dist(mid[0], mid[1], ra[0], ra[1], rb[0], rb[1])
                        if dd < min_d:
                            min_d = dd
                    min_d_mm = feet_to_mm(min_d)
                    if min_d_mm > 5.0:
                        edge_len_mm = feet_to_mm(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5)
                        w_info = _nearest_wall_info(doc, view, mid, walls_cache)
                        lines.append(
                            u"    - Cạnh #{:02d} (dài {:.0f}mm) lệch {:.1f}mm -> gần nhất: {}".format(
                                i + 1, edge_len_mm, min_d_mm, w_info
                            )
                        )
                        deviated_shown += 1
                        if deviated_shown >= 8:
                            break
            if covered:
                lines.append(u"  * Chi tiết đối tượng biên Room (GetBoundarySegments) của '{}':".format(
                    get_room_label(covered[0])
                ))
                lines.extend(_inspect_room_boundary_elements(doc, view, covered[0], view_wall_ids))

    lines.append(u"")
    lines.append(u"--- TỔNG KẾT ĐỘ KHỚP CÁC CHẾ ĐỘ ---")
    for m in modes:
        errs = mode_total_err[m]
        if errs:
            avg_e = sum(errs) / float(len(errs))
            max_e = max(errs)
            matched_5mm = sum(1 for e in errs if e <= 5.0)
            lines.append(
                u"  * {:14s}: khớp <=5mm: {}/{} trần | lệch TB={:.1f}mm | lệch Max={:.1f}mm".format(
                    m, matched_5mm, len(errs), avg_e, max_e
                )
            )
        else:
            lines.append(u"  * {:14s}: không có dữ liệu so sánh".format(m))

    _save_report(report_path, lines, output)
    return report_path, lines


def _save_report(report_path, lines, output=None):
    try:
        parent = os.path.dirname(report_path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent)
        with codecs.open(report_path, "w", encoding="utf-8") as fp:
            fp.write(u"\n".join(lines))
    except Exception:
        pass

    if output is not None:
        try:
            output.print_md(u"### Kết quả phân tích trần vẽ sẵn")
            output.print_md(u"Đã lưu file báo cáo chi tiết tại: `{}`".format(report_path))
            output.print_md(u"```text\n" + u"\n".join(lines) + u"\n```")
        except Exception:
            pass
