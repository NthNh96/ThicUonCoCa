# -*- coding: utf-8 -*-
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Curve,
    CurveElement,
    DatumEnds,
    DatumExtentType,
    DetailCurve,
    FamilyInstance,
    FilteredElementCollector,
    GeometryInstance,
    Level,
    Line,
    Options,
    PolyLine,
    Solid,
    Transaction,
    UnitTypeId,
    UnitUtils,
    View,
    ViewDetailLevel,
    Viewport,
    ViewSection,
    ViewSheet,
    ViewType,
    XYZ,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType


FALLBACK_FRAME_MARGIN_MM = 10.0
LEVEL_ROW_Y_TOL_MM = 2.0
LEVEL_HORIZ_Y_TOL_MM = 0.5
MIN_SEG_SHEET_MM = 1.0
MOVE_EPSILON_FT = 1e-5


def eid_int(eid):
    if eid is None:
        return -1
    try:
        return int(eid.Value)
    except Exception:
        try:
            return int(eid.IntegerValue)
        except Exception:
            return -1


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)


def is_supported_level_view(view):
    if view is None:
        return False
    try:
        if view.IsTemplate:
            return False
        if isinstance(view, ViewSection):
            return True
    except Exception:
        return False
    return False


class SheetElevationViewportFilter(ISelectionFilter):
    """Chỉ cho phép chọn Viewport mặt đứng/mặt cắt trên Sheet hiện tại."""

    def __init__(self, doc, sheet_id):
        self.doc = doc
        self.sheet_id_int = eid_int(sheet_id)

    def AllowElement(self, elem):
        if isinstance(elem, Viewport) and eid_int(elem.SheetId) == self.sheet_id_int:
            view = self.doc.GetElement(elem.ViewId)
            return is_supported_level_view(view)
        return False

    def AllowReference(self, reference, position):
        return False


def is_valid_outline(ol):
    if ol is None:
        return False
    try:
        if ol.IsEmpty:
            return False
        pmin = ol.MinimumPoint
        pmax = ol.MaximumPoint
        if (pmax.X - pmin.X) < 1e-5 and (pmax.Y - pmin.Y) < 1e-5:
            return False
        return True
    except Exception:
        return False


def viewport_shows_label(doc, vp):
    try:
        vp_type = doc.GetElement(vp.GetTypeId())
        if vp_type is None:
            return True
        p = vp_type.get_Parameter(BuiltInParameter.VIEWPORT_ATTR_SHOW_LABEL)
        if p is not None and p.AsInteger() == 0:
            return False
    except Exception:
        pass
    return True


def _transform_pt(pt, tf):
    return tf.OfPoint(pt) if tf is not None else pt


def _collect_segments_from_geom(geom, tf, out_segs):
    if geom is None:
        return
    for obj in geom:
        if isinstance(obj, Line):
            try:
                p0 = _transform_pt(obj.GetEndPoint(0), tf)
                p1 = _transform_pt(obj.GetEndPoint(1), tf)
                out_segs.append((p0, p1))
            except Exception:
                pass
        elif isinstance(obj, Curve):
            try:
                if obj.IsBound:
                    p0 = _transform_pt(obj.GetEndPoint(0), tf)
                    p1 = _transform_pt(obj.GetEndPoint(1), tf)
                    out_segs.append((p0, p1))
            except Exception:
                pass
        elif isinstance(obj, PolyLine):
            try:
                coords = [_transform_pt(pt, tf) for pt in list(obj.GetCoordinates())]
                for idx in range(len(coords) - 1):
                    out_segs.append((coords[idx], coords[idx + 1]))
            except Exception:
                pass
        elif isinstance(obj, Solid):
            try:
                for edge in obj.Edges:
                    c = edge.AsCurve()
                    if isinstance(c, Line):
                        p0 = _transform_pt(c.GetEndPoint(0), tf)
                        p1 = _transform_pt(c.GetEndPoint(1), tf)
                        out_segs.append((p0, p1))
            except Exception:
                pass
        elif isinstance(obj, GeometryInstance):
            inst_ok = False
            try:
                before = len(out_segs)
                if tf is not None:
                    inst_geom = obj.GetInstanceGeometry(tf)
                else:
                    inst_geom = obj.GetInstanceGeometry()
                _collect_segments_from_geom(inst_geom, None, out_segs)
                if len(out_segs) > before:
                    inst_ok = True
            except Exception:
                pass

            if not inst_ok:
                try:
                    inst_tf = obj.Transform
                    if tf is not None and inst_tf is not None:
                        next_tf = tf.Multiply(inst_tf)
                    elif inst_tf is not None:
                        next_tf = inst_tf
                    else:
                        next_tf = tf
                    _collect_segments_from_geom(obj.GetSymbolGeometry(), next_tf, out_segs)
                except Exception:
                    pass


def _merge_span_length(intervals):
    if not intervals:
        return 0.0
    sorted_iv = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    cur_a, cur_b = sorted_iv[0]
    total = 0.0
    tol = mm_to_ft(2.0)
    for a, b in sorted_iv[1:]:
        if a <= cur_b + tol:
            if b > cur_b:
                cur_b = b
        else:
            total += max(cur_b - cur_a, 0.0)
            cur_a, cur_b = a, b
    total += max(cur_b - cur_a, 0.0)
    return total


def _cluster_axis_segments(axis_intervals, coord_tol_ft):
    if not axis_intervals:
        return []
    sorted_items = sorted(axis_intervals, key=lambda x: x[0])
    clusters = []
    for coord, a, b in sorted_items:
        if clusters and abs(coord - clusters[-1]["ref"]) <= coord_tol_ft:
            clusters[-1]["coords"].append(coord)
            clusters[-1]["ivs"].append((a, b))
        else:
            clusters.append({"ref": coord, "coords": [coord], "ivs": [(a, b)]})

    result = []
    for cl in clusters:
        avg_coord = sum(cl["coords"]) / float(len(cl["coords"]))
        span = _merge_span_length(cl["ivs"])
        result.append((avg_coord, span))
    return result


def _is_family_elem_visible_for_instance(fam_doc, el, inst):
    try:
        p_vis = el.get_Parameter(BuiltInParameter.IS_VISIBLE_PARAM)
        if p_vis is None:
            return True
        fam_param = fam_doc.FamilyManager.GetAssociatedFamilyParameter(p_vis)
        if fam_param is not None:
            pname = fam_param.Definition.Name
            p_val = inst.LookupParameter(pname)
            if p_val is None and hasattr(inst, "Symbol") and inst.Symbol is not None:
                p_val = inst.Symbol.LookupParameter(pname)
            if p_val is not None:
                return p_val.AsInteger() != 0
            return True
        return p_vis.AsInteger() != 0
    except Exception:
        return True


def _collect_segments_from_titleblock_family(doc, tb, out_segs):
    if tb is None or not hasattr(tb, "Symbol") or tb.Symbol is None:
        return
    fam = tb.Symbol.Family
    if fam is None or not fam.IsEditable:
        return

    tf = None
    try:
        tf = tb.GetTotalTransform()
    except Exception:
        tf = None

    fam_doc = None
    try:
        fam_doc = doc.EditFamily(fam)
        if fam_doc is None:
            return

        for ce in (
            FilteredElementCollector(fam_doc)
            .OfClass(CurveElement)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            try:
                cls_name = type(ce).__name__
                if not (
                    isinstance(ce, DetailCurve)
                    or cls_name in ("DetailLine", "DetailCurve", "SymbolicCurve", "ModelLine")
                ):
                    continue
                if not _is_family_elem_visible_for_instance(fam_doc, ce, tb):
                    continue
                c = ce.GeometryCurve
                if c is None or not c.IsBound:
                    continue
                p0 = _transform_pt(c.GetEndPoint(0), tf)
                p1 = _transform_pt(c.GetEndPoint(1), tf)
                out_segs.append((p0, p1))
            except Exception:
                pass

        for sub_inst in (
            FilteredElementCollector(fam_doc)
            .OfClass(FamilyInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            try:
                if not _is_family_elem_visible_for_instance(fam_doc, sub_inst, tb):
                    continue
                opt = Options()
                opt.IncludeNonVisibleObjects = False
                opt.DetailLevel = ViewDetailLevel.Fine
                _collect_segments_from_geom(sub_inst.get_Geometry(opt), tf, out_segs)
            except Exception:
                pass
    except Exception:
        pass
    finally:
        if fam_doc is not None:
            try:
                fam_doc.Close(False)
            except Exception:
                pass


def get_sheet_inner_frame(doc, sheet):
    """Đọc hình học TitleBlock trên Sheet để xác định mép khung trong và vạch chia cột khung tên phải (draw_right)."""
    tbs = list(
        FilteredElementCollector(doc, sheet.Id)
        .OfCategory(BuiltInCategory.OST_TitleBlocks)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    if not tbs:
        return None

    best_tb = None
    best_bb = None
    best_area = -1.0
    for tb in tbs:
        try:
            bb = tb.get_BoundingBox(sheet)
            if bb is None:
                continue
            area = (bb.Max.X - bb.Min.X) * (bb.Max.Y - bb.Min.Y)
            if area > best_area:
                best_area = area
                best_tb = tb
                best_bb = bb
        except Exception:
            pass

    if best_tb is None or best_bb is None:
        return None

    outer_min_x = best_bb.Min.X
    outer_max_x = best_bb.Max.X
    outer_min_y = best_bb.Min.Y
    outer_max_y = best_bb.Max.Y
    sheet_w = outer_max_x - outer_min_x
    sheet_h = outer_max_y - outer_min_y

    fb_m = mm_to_ft(FALLBACK_FRAME_MARGIN_MM)
    inner_left = outer_min_x + fb_m
    inner_right = outer_max_x - fb_m
    inner_bottom = outer_min_y + fb_m
    inner_top = outer_max_y - fb_m
    draw_right = inner_right

    segs = []
    tb_elems = list(tbs)
    for tb in tbs:
        try:
            for sub_id in tb.GetSubComponentIds():
                sub_el = doc.GetElement(sub_id)
                if sub_el is not None:
                    tb_elems.append(sub_el)
        except Exception:
            pass

    try:
        for ga in (
            FilteredElementCollector(doc, sheet.Id)
            .OfCategory(BuiltInCategory.OST_GenericAnnotation)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            tb_elems.append(ga)
    except Exception:
        pass

    for el in tb_elems:
        for use_view in (True, False):
            try:
                opt = Options()
                opt.IncludeNonVisibleObjects = False
                if use_view:
                    opt.View = sheet
                else:
                    opt.DetailLevel = ViewDetailLevel.Fine
                _collect_segments_from_geom(el.get_Geometry(opt), None, segs)
            except Exception:
                pass

    if not segs:
        for tb in tbs:
            _collect_segments_from_titleblock_family(doc, tb, segs)

    try:
        for ce in FilteredElementCollector(doc, sheet.Id).OfClass(CurveElement).ToElements():
            c = ce.GeometryCurve
            if isinstance(c, Line):
                segs.append((c.GetEndPoint(0), c.GetEndPoint(1)))
    except Exception:
        pass

    pad_bb = mm_to_ft(5.0)
    filtered_segs = []
    for p0, p1 in segs:
        if (
            outer_min_x - pad_bb <= min(p0.X, p1.X)
            and max(p0.X, p1.X) <= outer_max_x + pad_bb
            and outer_min_y - pad_bb <= min(p0.Y, p1.Y)
            and max(p0.Y, p1.Y) <= outer_max_y + pad_bb
        ):
            filtered_segs.append((p0, p1))
    segs = filtered_segs

    if not segs:
        return {
            "inner_left": inner_left,
            "inner_right": inner_right,
            "draw_right": draw_right,
            "inner_bottom": inner_bottom,
            "inner_top": inner_top,
        }

    axis_tol = mm_to_ft(1.0)
    min_seg_len = mm_to_ft(4.0)
    vert_raw = []
    horiz_raw = []

    for p0, p1 in segs:
        dx = abs(p1.X - p0.X)
        dy = abs(p1.Y - p0.Y)
        if dx <= axis_tol and dy >= min_seg_len:
            vert_raw.append((0.5 * (p0.X + p1.X), min(p0.Y, p1.Y), max(p0.Y, p1.Y)))
        elif dy <= axis_tol and dx >= min_seg_len:
            horiz_raw.append((0.5 * (p0.Y + p1.Y), min(p0.X, p1.X), max(p0.X, p1.X)))

    coord_tol = mm_to_ft(0.8)
    vert_clusters = _cluster_axis_segments(vert_raw, coord_tol)
    horiz_clusters = _cluster_axis_segments(horiz_raw, coord_tol)

    min_vert_span = sheet_h * 0.45
    min_horiz_span = sheet_w * 0.45
    frame_vert_span = sheet_h * 0.78
    frame_horiz_span = sheet_w * 0.78

    vert_xs = [x for x, span in vert_clusters if span >= min_vert_span]
    frame_vert_xs = [x for x, span in vert_clusters if span >= frame_vert_span] or vert_xs
    frame_horiz_ys = [y for y, span in horiz_clusters if span >= frame_horiz_span] or [
        y for y, span in horiz_clusters if span >= min_horiz_span
    ]

    edge_min = mm_to_ft(2.0)
    edge_max = mm_to_ft(25.0)
    divider_max = max(mm_to_ft(85.0), sheet_w * 0.25)

    left_cands = [x for x in frame_vert_xs if outer_min_x + edge_min <= x <= outer_min_x + edge_max]
    if left_cands:
        inner_left = min(left_cands)

    right_cands = [x for x in frame_vert_xs if outer_max_x - edge_max <= x <= outer_max_x - edge_min]
    if right_cands:
        inner_right = max(right_cands)

    divider_cands = [
        x for x in vert_xs
        if outer_max_x - divider_max <= x <= inner_right - mm_to_ft(12.0)
    ]
    if divider_cands:
        cand_div = min(divider_cands)
        if (cand_div - inner_left) >= sheet_w * 0.55:
            draw_right = cand_div
        else:
            draw_right = inner_right
    else:
        draw_right = inner_right

    bot_cands = [y for y in frame_horiz_ys if outer_min_y + edge_min <= y <= outer_min_y + edge_max]
    if bot_cands:
        inner_bottom = min(bot_cands)

    top_cands = [y for y in frame_horiz_ys if outer_max_y - edge_max <= y <= outer_max_y - edge_min]
    if top_cands:
        inner_top = max(top_cands)

    return {
        "inner_left": inner_left,
        "inner_right": inner_right,
        "draw_right": draw_right,
        "inner_bottom": inner_bottom,
        "inner_top": inner_top,
    }


def get_viewport_transforms(vp, view):
    """Lấy cặp phép chiếu (m2p, p2s) từ không gian Model của View lên không gian Sheet."""
    if not (
        hasattr(vp, "GetProjectionToSheetTransform")
        and hasattr(view, "GetModelToProjectionTransforms")
    ):
        return None, None
    try:
        p2s = vp.GetProjectionToSheetTransform()
        m2p_list = list(view.GetModelToProjectionTransforms())
        if p2s is None or not m2p_list:
            return None, None
        m2p = m2p_list[0].GetModelToProjectionTransform()
        if m2p is None:
            return None, None
        return m2p, p2s
    except Exception:
        return None, None


def sample_curve_loop_points(curve_loop):
    pts = []
    if curve_loop is None:
        return pts
    for crv in curve_loop:
        try:
            pts.append(crv.GetEndPoint(0))
            pts.append(crv.GetEndPoint(1))
        except Exception:
            pass
    return pts


def sample_crop_box_corners(cb):
    pts = []
    if cb is None:
        return pts
    tf = cb.Transform
    xs = (cb.Min.X, cb.Max.X)
    ys = (cb.Min.Y, cb.Max.Y)
    zs = (cb.Min.Z, cb.Max.Z)
    for x in xs:
        for y in ys:
            for z in zs:
                pts.append(_transform_pt(XYZ(x, y, z), tf))
    return pts


def get_viewport_crop_x_bounds_on_sheet(vp, view, m2p, p2s):
    """Lấy biên X (crop_min_x, crop_max_x) của Crop View trên Sheet; fallback về BoxOutline nếu không có Crop."""
    sheet_xs = []
    try:
        if bool(view.CropBoxActive):
            model_pts = []
            try:
                shape_mgr = view.GetCropRegionShapeManager()
                if shape_mgr is not None and shape_mgr.Valid:
                    for loop in shape_mgr.GetCropShape():
                        model_pts.extend(sample_curve_loop_points(loop))
            except Exception:
                pass
            if not model_pts:
                try:
                    model_pts.extend(sample_crop_box_corners(view.CropBox))
                except Exception:
                    pass
            for mp in model_pts:
                try:
                    sp = p2s.OfPoint(m2p.OfPoint(mp))
                    sheet_xs.append(sp.X)
                except Exception:
                    pass
    except Exception:
        pass

    if len(sheet_xs) >= 2:
        cmin = min(sheet_xs)
        cmax = max(sheet_xs)
        if (cmax - cmin) > 1e-5:
            return cmin, cmax, True

    try:
        ol = vp.GetBoxOutline()
        if is_valid_outline(ol):
            return ol.MinimumPoint.X, ol.MaximumPoint.X, False
    except Exception:
        pass
    return None, None, False


def get_first_line_in_view(level, extent_type, view):
    try:
        curves = level.GetCurvesInView(extent_type, view)
        if curves and len(curves) >= 1 and isinstance(curves[0], Line):
            return curves[0]
    except Exception:
        pass
    return None


def get_visible_level_endpoints(level, view):
    """Trả về tọa độ 3D đang hiển thị (p0_vis, p1_vis) của Level trong view."""
    try:
        ext0 = level.GetDatumExtentTypeInView(DatumEnds.End0, view)
        ext1 = level.GetDatumExtentTypeInView(DatumEnds.End1, view)
    except Exception:
        return None, None

    crv_2d = get_first_line_in_view(level, DatumExtentType.ViewSpecific, view)
    crv_3d = get_first_line_in_view(level, DatumExtentType.Model, view)
    if crv_2d is None and crv_3d is None:
        return None, None

    if ext0 == DatumExtentType.ViewSpecific and crv_2d is not None:
        p0_vis = crv_2d.GetEndPoint(0)
    elif crv_3d is not None:
        p0_vis = crv_3d.GetEndPoint(0)
    else:
        p0_vis = crv_2d.GetEndPoint(0)

    if ext1 == DatumExtentType.ViewSpecific and crv_2d is not None:
        p1_vis = crv_2d.GetEndPoint(1)
    elif crv_3d is not None:
        p1_vis = crv_3d.GetEndPoint(1)
    else:
        p1_vis = crv_2d.GetEndPoint(1)

    return p0_vis, p1_vis


def is_level_category_hidden(doc, view):
    try:
        cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Levels)
        if cat is not None and view.GetCategoryHidden(cat.Id):
            return True
    except Exception:
        pass
    return False


def get_target_viewports_on_sheet(uidoc, doc, sheet):
    """Lấy danh sách Viewport mặt đứng/mặt cắt trên Sheet (ưu tiên chọn sẵn, nếu chưa thì PickObjects)."""
    sheet_id_int = eid_int(sheet.Id)

    view_to_vp = {}
    supported_count = 0
    for vp_id in sheet.GetAllViewports():
        vp = doc.GetElement(vp_id)
        if isinstance(vp, Viewport) and eid_int(vp.SheetId) == sheet_id_int:
            v = doc.GetElement(vp.ViewId)
            if is_supported_level_view(v):
                supported_count += 1
                view_to_vp[eid_int(v.Id)] = vp

    picked = []
    seen = set()
    for sel_id in list(uidoc.Selection.GetElementIds()):
        el = doc.GetElement(sel_id)
        target_vp = None
        if isinstance(el, Viewport) and eid_int(el.SheetId) == sheet_id_int:
            if is_supported_level_view(doc.GetElement(el.ViewId)):
                target_vp = el
        elif isinstance(el, View) and eid_int(el.Id) in view_to_vp:
            target_vp = view_to_vp[eid_int(el.Id)]

        if target_vp is not None:
            vid = eid_int(target_vp.Id)
            if vid not in seen:
                seen.add(vid)
                picked.append(target_vp)

    if picked:
        return picked

    if supported_count == 0:
        TaskDialog.Show(
            u"Thông báo",
            u"Sheet hiện tại không có Viewport mặt đứng hoặc mặt cắt nào."
        )
        return []

    refs = uidoc.Selection.PickObjects(
        ObjectType.Element,
        SheetElevationViewportFilter(doc, sheet.Id),
        u"Chọn các Viewport mặt đứng/mặt cắt trên Sheet rồi nhấn Finish trên thanh Options (ESC để thoát)..."
    )

    picked = []
    seen = set()
    for ref in refs:
        el = doc.GetElement(ref.ElementId)
        if isinstance(el, Viewport) and eid_int(el.SheetId) == sheet_id_int:
            if is_supported_level_view(doc.GetElement(el.ViewId)):
                vid = eid_int(el.Id)
                if vid not in seen:
                    seen.add(vid)
                    picked.append(el)
    return picked


class LevelSegmentItem(object):
    def __init__(
        self,
        vp,
        view,
        level,
        m2p,
        p2s,
        y_sheet,
        x_left,
        x_right,
        left_end,
        right_end,
        bubble_left,
        bubble_right,
        crop_min_x,
        crop_max_x,
        has_crop,
    ):
        self.vp = vp
        self.vp_id_int = eid_int(vp.Id)
        self.view = view
        self.level = level
        self.level_id_int = eid_int(level.Id)
        self.m2p = m2p
        self.p2s = p2s
        self.y_sheet = y_sheet
        self.x_left = x_left
        self.x_right = x_right
        self.left_end = left_end
        self.right_end = right_end
        self.bubble_left = bubble_left
        self.bubble_right = bubble_right
        self.crop_min_x = crop_min_x if crop_min_x is not None else x_left
        self.crop_max_x = crop_max_x if crop_max_x is not None else x_right
        self.crop_center_x = 0.5 * (self.crop_min_x + self.crop_max_x)
        self.has_crop = has_crop


def collect_level_segments(doc, viewports):
    """Thu thập toàn bộ đoạn Level ngang đang hiển thị trong các Viewport trên Sheet."""
    segments = []
    horiz_tol = mm_to_ft(LEVEL_HORIZ_Y_TOL_MM)
    transform_supported = True

    for vp in viewports:
        view = doc.GetElement(vp.ViewId)
        if not is_supported_level_view(view):
            continue
        if is_level_category_hidden(doc, view):
            continue

        m2p, p2s = get_viewport_transforms(vp, view)
        if m2p is None or p2s is None:
            transform_supported = False
            continue

        crop_min_x, crop_max_x, has_crop = get_viewport_crop_x_bounds_on_sheet(vp, view, m2p, p2s)

        try:
            levels = (
                FilteredElementCollector(doc, view.Id)
                .OfClass(Level)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        except Exception:
            continue

        for lvl in levels:
            try:
                if lvl.IsHidden(view):
                    continue
                if not lvl.CanBeVisibleInView(view):
                    continue
            except Exception:
                continue

            p0_vis, p1_vis = get_visible_level_endpoints(lvl, view)
            if p0_vis is None or p1_vis is None:
                continue

            try:
                s0 = p2s.OfPoint(m2p.OfPoint(p0_vis))
                s1 = p2s.OfPoint(m2p.OfPoint(p1_vis))
            except Exception:
                continue

            dx = s1.X - s0.X
            dy = abs(s1.Y - s0.Y)
            if abs(dx) <= 1e-4 or dy > horiz_tol:
                continue

            if s0.X <= s1.X:
                x_left, x_right = s0.X, s1.X
                left_end, right_end = DatumEnds.End0, DatumEnds.End1
            else:
                x_left, x_right = s1.X, s0.X
                left_end, right_end = DatumEnds.End1, DatumEnds.End0

            try:
                bubble_left = bool(lvl.IsBubbleVisibleInView(left_end, view))
                bubble_right = bool(lvl.IsBubbleVisibleInView(right_end, view))
            except Exception:
                bubble_left = False
                bubble_right = False

            y_sheet = 0.5 * (s0.Y + s1.Y)
            segments.append(
                LevelSegmentItem(
                    vp,
                    view,
                    lvl,
                    m2p,
                    p2s,
                    y_sheet,
                    x_left,
                    x_right,
                    left_end,
                    right_end,
                    bubble_left,
                    bubble_right,
                    crop_min_x,
                    crop_max_x,
                    has_crop,
                )
            )

    return segments, transform_supported


def group_segments_into_horizontal_chains(segments):
    """
    Gom các đoạn Level cùng cao độ Y trên Sheet thành từng chuỗi ngang độc lập,
    sắp xếp từ trên xuống dưới và trong mỗi chuỗi từ trái sang phải.
    """
    y_tol = mm_to_ft(LEVEL_ROW_Y_TOL_MM)
    ordered = sorted(segments, key=lambda s: (-s.y_sheet, s.crop_center_x, s.x_left))
    chains = []

    for seg in ordered:
        best_chain = None
        best_dy = None
        for ch in chains:
            if seg.vp_id_int in ch["vp_ids"]:
                continue
            dy = abs(seg.y_sheet - ch["avg_y"])
            if dy <= y_tol and (best_dy is None or dy < best_dy):
                best_dy = dy
                best_chain = ch

        if best_chain is not None:
            best_chain["items"].append(seg)
            best_chain["vp_ids"].add(seg.vp_id_int)
            n = float(len(best_chain["items"]))
            best_chain["avg_y"] = sum(it.y_sheet for it in best_chain["items"]) / n
        else:
            chains.append({
                "avg_y": seg.y_sheet,
                "vp_ids": set([seg.vp_id_int]),
                "items": [seg],
            })

    chains.sort(key=lambda c: -c["avg_y"])
    result = []
    for ch in chains:
        items = sorted(ch["items"], key=lambda s: (s.crop_center_x, s.crop_min_x, s.x_left))
        result.append(items)
    return result


def compute_join_x(seg_left, seg_right, left_bound_x, min_seg_ft):
    """Tính tọa độ X nối liền khít giữa hai đoạn Level liền kề trên Sheet."""
    raw_mid = 0.5 * (seg_left.x_right + seg_right.x_left)

    if seg_left.has_crop and seg_right.has_crop and seg_left.crop_max_x < seg_right.crop_min_x:
        safe_min = max(left_bound_x + min_seg_ft, seg_left.crop_max_x)
        safe_max = min(seg_right.crop_min_x, seg_right.x_right - min_seg_ft)
        if safe_min <= safe_max:
            return max(safe_min, min(raw_mid, safe_max))
        crop_mid = 0.5 * (seg_left.crop_max_x + seg_right.crop_min_x)
        if crop_mid > left_bound_x + min_seg_ft:
            return crop_mid

    safe_min = left_bound_x + min_seg_ft
    safe_max = seg_right.x_right - min_seg_ft
    if safe_min <= safe_max:
        return max(safe_min, min(raw_mid, safe_max))
    return max(safe_min, raw_mid)


def resolve_right_frame_target_x(last_seg, left_bound_x, frame, min_seg_ft):
    """Xác định tọa độ X đích cho đầu phải của Viewport phải cùng (chạm khung vẽ phải của Sheet)."""
    if frame is None:
        return last_seg.x_right

    draw_right = frame["draw_right"]
    inner_right = frame["inner_right"]
    tol = mm_to_ft(2.0)

    if last_seg.crop_max_x <= draw_right + tol and draw_right > left_bound_x + min_seg_ft:
        return draw_right
    if last_seg.crop_max_x <= inner_right + tol and inner_right > left_bound_x + min_seg_ft:
        return inner_right
    return last_seg.x_right


def build_chain_targets(chain, frame):
    """Tính tọa độ (target_left_x, target_right_x) và trạng thái bubble cho từng phần tử trong 1 chuỗi ngang."""
    n = len(chain)
    min_seg_ft = mm_to_ft(MIN_SEG_SHEET_MM)
    targets = []

    target_lefts = [0.0] * n
    target_rights = [0.0] * n

    # Đầu trái của Viewport trái cùng giữ nguyên vị trí
    target_lefts[0] = chain[0].x_left

    # Nối liền giữa các Viewport liền kề
    for i in range(n - 1):
        x_join = compute_join_x(chain[i], chain[i + 1], target_lefts[i], min_seg_ft)
        target_rights[i] = x_join
        target_lefts[i + 1] = x_join

    # Đầu phải của Viewport phải cùng kéo chạm khung vẽ phải của Sheet
    target_rights[n - 1] = resolve_right_frame_target_x(
        chain[n - 1], target_lefts[n - 1], frame, min_seg_ft
    )

    any_bubble = any(seg.bubble_left or seg.bubble_right for seg in chain)

    for i, seg in enumerate(chain):
        if i == 0:
            want_left_bubble = True if any_bubble else False
            want_right_bubble = False
        else:
            want_left_bubble = False
            want_right_bubble = False

        targets.append({
            "seg": seg,
            "target_left_x": target_lefts[i],
            "target_right_x": target_rights[i],
            "want_left_bubble": want_left_bubble,
            "want_right_bubble": want_right_bubble,
        })

    return targets


def apply_level_target(item_plan, short_tol):
    """Chuyển Level sang 2D, kéo 2 đầu mút chính xác theo tọa độ Sheet và cập nhật trạng thái Bubble."""
    seg = item_plan["seg"]
    lvl = seg.level
    view = seg.view
    m2p = seg.m2p
    p2s = seg.p2s

    target_left_x = item_plan["target_left_x"]
    target_right_x = item_plan["target_right_x"]
    want_left_bubble = item_plan["want_left_bubble"]
    want_right_bubble = item_plan["want_right_bubble"]

    changed = False

    # 1. Cập nhật đường 2D Level
    need_curve_change = (
        abs(target_left_x - seg.x_left) > MOVE_EPSILON_FT
        or abs(target_right_x - seg.x_right) > MOVE_EPSILON_FT
    )

    if need_curve_change:
        try:
            lvl.SetDatumExtentType(DatumEnds.End0, view, DatumExtentType.ViewSpecific)
            lvl.SetDatumExtentType(DatumEnds.End1, view, DatumExtentType.ViewSpecific)
        except Exception:
            return False

        ref_crv = get_first_line_in_view(lvl, DatumExtentType.ViewSpecific, view)
        if ref_crv is None:
            ref_crv = get_first_line_in_view(lvl, DatumExtentType.Model, view)
        if ref_crv is None:
            return False

        ref_p0 = ref_crv.GetEndPoint(0)
        ref_p1 = ref_crv.GetEndPoint(1)
        ref_vec = ref_p1 - ref_p0
        if ref_vec.GetLength() <= short_tol:
            return False

        try:
            ref_s0 = p2s.OfPoint(m2p.OfPoint(ref_p0))
            ref_s1 = p2s.OfPoint(m2p.OfPoint(ref_p1))
        except Exception:
            return False

        dsx = ref_s1.X - ref_s0.X
        if abs(dsx) <= 1e-6:
            return False

        # Giữ nguyên chiều End0 -> End1 của đường gốc để tránh lỗi SetCurveInView hoặc đảo Bubble
        if dsx > 0.0:
            t0 = (target_left_x - ref_s0.X) / float(dsx)
            t1 = (target_right_x - ref_s0.X) / float(dsx)
        else:
            t0 = (target_right_x - ref_s0.X) / float(dsx)
            t1 = (target_left_x - ref_s0.X) / float(dsx)

        if t1 <= t0:
            return False

        new_p0 = ref_p0 + ref_vec.Multiply(t0)
        new_p1 = ref_p0 + ref_vec.Multiply(t1)
        if new_p0.DistanceTo(new_p1) <= short_tol:
            return False

        try:
            new_line = Line.CreateBound(new_p0, new_p1)
            lvl.SetCurveInView(DatumExtentType.ViewSpecific, view, new_line)
            changed = True
        except Exception:
            return False

    # 2. Cập nhật hiển thị Bubble (chỉ giữ đầu trái của Viewport đầu tiên trong chuỗi)
    for end_enum, want_vis in (
        (seg.left_end, want_left_bubble),
        (seg.right_end, want_right_bubble),
    ):
        try:
            cur_vis = bool(lvl.IsBubbleVisibleInView(end_enum, view))
            if want_vis and not cur_vis:
                lvl.ShowBubbleInView(end_enum, view)
                changed = True
            elif not want_vis and cur_vis:
                lvl.HideBubbleInView(end_enum, view)
                changed = True
        except Exception:
            pass

    return changed


def capture_viewport_label_positions(doc, viewports):
    """Lưu lại vị trí tuyệt đối của Viewport Label trước khi chỉnh Level để tránh bị xê dịch theo BoxOutline."""
    saved = {}
    for vp in viewports:
        if not viewport_shows_label(doc, vp) or not hasattr(vp, "LabelOffset"):
            continue
        try:
            ol = vp.GetLabelOutline()
            if is_valid_outline(ol):
                saved[eid_int(vp.Id)] = (vp, ol.MinimumPoint)
        except Exception:
            pass
    return saved


def restore_viewport_label_positions(saved_labels):
    """Bù trừ LabelOffset để tên Viewport đứng yên tại vị trí ban đầu sau khi mở rộng Level."""
    for _, (vp, old_min) in saved_labels.items():
        try:
            cur_ol = vp.GetLabelOutline()
            if not is_valid_outline(cur_ol):
                continue
            dx = old_min.X - cur_ol.MinimumPoint.X
            dy = old_min.Y - cur_ol.MinimumPoint.Y
            if abs(dx) <= MOVE_EPSILON_FT and abs(dy) <= MOVE_EPSILON_FT:
                continue

            was_pinned = vp.Pinned
            try:
                if was_pinned:
                    vp.Pinned = False
                cur_off = vp.LabelOffset
                vp.LabelOffset = XYZ(cur_off.X + dx, cur_off.Y + dy, cur_off.Z)
            finally:
                if was_pinned:
                    try:
                        vp.Pinned = True
                    except Exception:
                        pass
        except Exception:
            pass


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if not isinstance(active_view, ViewSheet) or active_view.ViewType != ViewType.DrawingSheet:
        TaskDialog.Show(
            u"Thông báo",
            u"Vui lòng mở Sheet (bản vẽ) chứa các Viewport mặt đứng/mặt cắt để sử dụng lệnh Extend Level."
        )
        return

    try:
        viewports = get_target_viewports_on_sheet(uidoc, doc, active_view)
    except OperationCanceledException:
        return
    except Exception as ex:
        TaskDialog.Show(u"Lỗi chọn Viewport", str(ex))
        return

    if not viewports:
        return

    segments, transform_supported = collect_level_segments(doc, viewports)
    if not segments:
        if not transform_supported:
            TaskDialog.Show(
                u"Thông báo",
                u"Phiên bản Revit hiện tại không hỗ trợ phép chiếu Viewport sang Sheet."
            )
        else:
            TaskDialog.Show(
                u"Thông báo",
                u"Không tìm thấy đường Level (Host) nằm ngang nào đang hiển thị trong các Viewport đã chọn."
            )
        return

    frame = get_sheet_inner_frame(doc, active_view)
    chains = group_segments_into_horizontal_chains(segments)

    all_plans = []
    for chain in chains:
        all_plans.extend(build_chain_targets(chain, frame))

    if not all_plans:
        return

    try:
        short_tol = max(doc.Application.ShortCurveTolerance, 1e-4)
    except Exception:
        short_tol = 0.003

    saved_labels = capture_viewport_label_positions(doc, viewports)

    tx = Transaction(doc, "Extend Level 2D")
    tx.Start()
    try:
        changed_count = 0
        for plan in all_plans:
            if apply_level_target(plan, short_tol):
                changed_count += 1

        if changed_count > 0:
            doc.Regenerate()
            restore_viewport_label_positions(saved_labels)

        tx.Commit()
    except Exception as ex:
        if tx.HasStarted() and not tx.HasEnded():
            tx.RollBack()
        TaskDialog.Show(u"Lỗi thực thi", str(ex))
        return

    if changed_count > 0:
        uidoc.RefreshActiveView()


if __name__ == "__main__":
    main()
