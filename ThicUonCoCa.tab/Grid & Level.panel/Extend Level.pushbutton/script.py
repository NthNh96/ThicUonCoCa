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
    StorageType,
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
LEVEL_ROW_Y_TOL_MM = 2.5
LEVEL_CROSS_ID_Y_TOL_MM = 0.5
LEVEL_HORIZ_Y_TOL_MM = 2.0
MIN_SEG_SHEET_MM = 1.0
MOVE_EPSILON_FT = 1e-5


def eid_int(eid):
    """Lấy giá trị 64-bit của ElementId chuẩn Revit 2024."""
    if eid is None:
        return -1
    try:
        return int(eid.Value)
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
        if view.ViewType in (ViewType.Elevation, ViewType.Section, ViewType.Detail):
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


def _has_sufficient_frame_lines(segs, sheet_w, sheet_h):
    """Kiểm tra tập đoạn thẳng đọc từ TitleBlock đã đủ đường khung dọc/ngang chính chưa."""
    if not segs:
        return False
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

    long_verts = [x for x, span in vert_clusters if span >= sheet_h * 0.65]
    long_horiz = [y for y, span in horiz_clusters if span >= sheet_w * 0.65]
    return len(long_verts) >= 3 and len(long_horiz) >= 2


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


def _sync_family_doc_to_titleblock_instance(fam_doc, tb):
    """
    Đồng bộ FamilyType và các tham số Instance (chiều rộng, chiều cao, hiển thị...)
    của TitleBlock trên Sheet vào fam_doc tạm (không lưu) để đọc chính xác hình học khung Sheet.
    """
    fam_mgr = fam_doc.FamilyManager
    if fam_mgr is None:
        return

    target_type_name = None
    try:
        if tb.Symbol is not None:
            p_name = tb.Symbol.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if p_name is not None and p_name.AsString():
                target_type_name = p_name.AsString()
            elif hasattr(tb.Symbol, "Name"):
                target_type_name = tb.Symbol.Name
    except Exception:
        target_type_name = None

    tx = Transaction(fam_doc, "Sync TitleBlock Instance Parameters")
    tx.Start()
    try:
        if target_type_name:
            try:
                for ftype in fam_mgr.Types:
                    if ftype.Name == target_type_name:
                        fam_mgr.CurrentType = ftype
                        break
            except Exception:
                pass

        if fam_mgr.CurrentType is None:
            try:
                fam_mgr.NewType("_TempSync")
            except Exception:
                pass

        for fp in fam_mgr.Parameters:
            try:
                if fp.IsReadOnly or fp.IsDeterminedByFormula:
                    continue
                if getattr(fp, "Formula", None):
                    continue

                inst_p = None
                try:
                    bip = getattr(fp.Definition, "BuiltInParameter", BuiltInParameter.INVALID)
                    if bip is not None and bip != BuiltInParameter.INVALID:
                        inst_p = tb.get_Parameter(bip)
                        if inst_p is None and tb.Symbol is not None:
                            inst_p = tb.Symbol.get_Parameter(bip)
                except Exception:
                    inst_p = None

                if inst_p is None:
                    pname = fp.Definition.Name
                    if not pname:
                        continue
                    inst_p = tb.LookupParameter(pname)
                    if inst_p is None and tb.Symbol is not None:
                        inst_p = tb.Symbol.LookupParameter(pname)

                if inst_p is None or not inst_p.HasValue:
                    continue

                if fp.StorageType == StorageType.Double and inst_p.StorageType == StorageType.Double:
                    fam_mgr.Set(fp, inst_p.AsDouble())
                elif fp.StorageType == StorageType.Integer and inst_p.StorageType == StorageType.Integer:
                    fam_mgr.Set(fp, inst_p.AsInteger())
            except Exception:
                pass

        fam_doc.Regenerate()
        tx.Commit()
    except Exception:
        if tx.HasStarted() and not tx.HasEnded():
            try:
                tx.RollBack()
            except Exception:
                pass


def _anchor_family_segments_to_sheet_bbox(raw_segs, sheet_bb):
    """
    Nếu hình học đọc từ fam_doc có biên ngoài lệch với BoundingBox thực tế trên Sheet
    (do ràng buộc/tham số đặc biệt khi kéo giãn chiều rộng khung Sheet),
    tự động neo nửa phải về sheet_bb.Max.X và nửa trái về sheet_bb.Min.X.
    """
    if not raw_segs or sheet_bb is None:
        return raw_segs

    xs = []
    ys = []
    for p0, p1 in raw_segs:
        xs.append(p0.X)
        xs.append(p1.X)
        ys.append(p0.Y)
        ys.append(p1.Y)

    fam_min_x = min(xs)
    fam_max_x = max(xs)
    fam_min_y = min(ys)
    fam_max_y = max(ys)

    dx_left = sheet_bb.Min.X - fam_min_x
    dx_right = sheet_bb.Max.X - fam_max_x
    dy_bot = sheet_bb.Min.Y - fam_min_y
    dy_top = sheet_bb.Max.Y - fam_max_y

    tol = mm_to_ft(0.5)
    if abs(dx_left) <= tol and abs(dx_right) <= tol and abs(dy_bot) <= tol and abs(dy_top) <= tol:
        return raw_segs

    mid_x = 0.5 * (fam_min_x + fam_max_x)
    mid_y = 0.5 * (fam_min_y + fam_max_y)

    def shift_pt(pt):
        nx = pt.X + (dx_right if pt.X > mid_x else dx_left)
        ny = pt.Y + (dy_top if pt.Y > mid_y else dy_bot)
        return XYZ(nx, ny, pt.Z)

    anchored = []
    for p0, p1 in raw_segs:
        anchored.append((shift_pt(p0), shift_pt(p1)))
    return anchored


def _collect_segments_from_titleblock_family(doc, tb, sheet_bb, out_segs):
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
    raw_segs = []
    try:
        fam_doc = doc.EditFamily(fam)
        if fam_doc is None:
            return

        _sync_family_doc_to_titleblock_instance(fam_doc, tb)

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
                raw_segs.append((p0, p1))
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
                _collect_segments_from_geom(sub_inst.get_Geometry(opt), tf, raw_segs)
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

    if raw_segs:
        out_segs.extend(_anchor_family_segments_to_sheet_bbox(raw_segs, sheet_bb))


def get_sheet_inner_frame(doc, sheet):
    """
    Đọc hình học TitleBlock thực tế trên Sheet (tự động thích ứng khi khung Sheet thay đổi chiều rộng)
    để xác định chính xác khung trong và mép phải vùng vẽ (draw_right).
    """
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

    tb_segs = []
    tb_elems = list(tbs)
    for tb in tbs:
        try:
            for sub_id in tb.GetSubComponentIds():
                sub_el = doc.GetElement(sub_id)
                if sub_el is not None:
                    tb_elems.append(sub_el)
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
                _collect_segments_from_geom(el.get_Geometry(opt), None, tb_segs)
            except Exception:
                pass

    if not _has_sufficient_frame_lines(tb_segs, sheet_w, sheet_h):
        for tb in tbs:
            tb_bb = best_bb
            try:
                cand_bb = tb.get_BoundingBox(sheet)
                if cand_bb is not None:
                    tb_bb = cand_bb
            except Exception:
                pass
            _collect_segments_from_titleblock_family(doc, tb, tb_bb, tb_segs)

    segs = list(tb_segs)

    if not _has_sufficient_frame_lines(segs, sheet_w, sheet_h):
        try:
            for ga in (
                FilteredElementCollector(doc, sheet.Id)
                .OfCategory(BuiltInCategory.OST_GenericAnnotation)
                .WhereElementIsNotElementType()
                .ToElements()
            ):
                for use_view in (True, False):
                    try:
                        opt = Options()
                        opt.IncludeNonVisibleObjects = False
                        if use_view:
                            opt.View = sheet
                        else:
                            opt.DetailLevel = ViewDetailLevel.Fine
                        _collect_segments_from_geom(ga.get_Geometry(opt), None, segs)
                    except Exception:
                        pass
        except Exception:
            pass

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
            "outer_left": outer_min_x,
            "outer_right": outer_max_x,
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
    frame_vert_span = sheet_h * 0.72
    frame_horiz_span = sheet_w * 0.72

    vert_xs = [x for x, span in vert_clusters if span >= min_vert_span]
    frame_vert_xs = [x for x, span in vert_clusters if span >= frame_vert_span] or vert_xs
    frame_horiz_ys = [y for y, span in horiz_clusters if span >= frame_horiz_span] or [
        y for y, span in horiz_clusters if span >= min_horiz_span
    ]

    edge_min = mm_to_ft(1.5)
    edge_max = mm_to_ft(25.0)
    divider_max = min(mm_to_ft(115.0), sheet_w * 0.30)

    left_cands = [x for x in frame_vert_xs if outer_min_x + edge_min <= x <= outer_min_x + edge_max]
    if left_cands:
        inner_left = min(left_cands)
    elif any(abs(x - outer_min_x) <= edge_min for x in frame_vert_xs):
        inner_left = outer_min_x

    right_cands = [x for x in frame_vert_xs if outer_max_x - edge_max <= x <= outer_max_x - edge_min]
    if right_cands:
        inner_right = max(right_cands)
    elif any(abs(x - outer_max_x) <= edge_min for x in frame_vert_xs):
        inner_right = outer_max_x

    bot_cands = [y for y in frame_horiz_ys if outer_min_y + edge_min <= y <= outer_min_y + edge_max]
    if bot_cands:
        inner_bottom = min(bot_cands)
    elif any(abs(y - outer_min_y) <= edge_min for y in frame_horiz_ys):
        inner_bottom = outer_min_y

    top_cands = [y for y in frame_horiz_ys if outer_max_y - edge_max <= y <= outer_max_y - edge_min]
    if top_cands:
        inner_top = max(top_cands)
    elif any(abs(y - outer_max_y) <= edge_min for y in frame_horiz_ys):
        inner_top = outer_max_y

    inner_h = max(inner_top - inner_bottom, sheet_h * 0.70)
    divider_span_min = max(sheet_h * 0.55, inner_h * 0.65)
    divider_vert_xs = [x for x, span in vert_clusters if span >= divider_span_min]
    divider_cands = [
        x for x in divider_vert_xs
        if inner_right - divider_max <= x <= inner_right - mm_to_ft(12.0)
    ]
    if divider_cands:
        cand_div = min(divider_cands)
        if (cand_div - inner_left) >= sheet_w * 0.45:
            draw_right = cand_div
        else:
            draw_right = inner_right
    else:
        draw_right = inner_right

    return {
        "outer_left": outer_min_x,
        "outer_right": outer_max_x,
        "inner_left": inner_left,
        "inner_right": inner_right,
        "draw_right": draw_right,
        "inner_bottom": inner_bottom,
        "inner_top": inner_top,
    }


def _make_outline_projector(vp, view, box_bounds=None):
    """
    Phép chiếu Model (Host XYZ) -> Sheet (XYZ) hoàn toàn độc lập với GetProjectionToSheetTransform()
    và GetModelToProjectionTransforms(), dùng view.Outline + tâm Viewport BoxOutline trên Sheet.
    Hoạt động ổn định trên mọi Viewport kể cả khi Revit API p2s/m2p trả rỗng hoặc lỗi.
    """
    try:
        ol = view.Outline
        if ol is None:
            return None, "no_outline"
        ol_min_u = float(ol.Min.U)
        ol_max_u = float(ol.Max.U)
        ol_min_v = float(ol.Min.V)
        ol_max_v = float(ol.Max.V)
        ol_cu = 0.5 * (ol_min_u + ol_max_u)
        ol_cv = 0.5 * (ol_min_v + ol_max_v)
        scale = float(view.Scale)
        if scale <= 0.0:
            return None, "invalid_scale"
    except Exception as ex:
        return None, "outline_err:" + str(ex)

    cx = None
    cy = None
    if box_bounds is not None:
        cx = 0.5 * (box_bounds[0] + box_bounds[1])
        cy = 0.5 * (box_bounds[2] + box_bounds[3])
    else:
        try:
            bc = vp.GetBoxCenter()
            if bc is not None:
                cx = float(bc.X)
                cy = float(bc.Y)
        except Exception:
            pass
    if cx is None or cy is None:
        return None, "no_box_center"

    modes = []
    cb = None
    try:
        cb = view.CropBox
    except Exception:
        cb = None

    if cb is not None and cb.Transform is not None:
        try:
            cb_inv = cb.Transform.Inverse

            def _uv_cb(pt, _inv=cb_inv, _sc=scale):
                pl = _inv.OfPoint(pt)
                return pl.X / _sc, pl.Y / _sc

            modes.append(("cb_local", _uv_cb))
        except Exception:
            pass

    try:
        v_right = view.RightDirection.Normalize()
        v_up = view.UpDirection.Normalize()
        v_orig = view.Origin

        def _uv_orig(pt, _r=v_right, _u=v_up, _o=v_orig, _sc=scale):
            d = pt - _o
            return d.DotProduct(_r) / _sc, d.DotProduct(_u) / _sc

        modes.append(("view_origin", _uv_orig))

        def _uv_zero(pt, _r=v_right, _u=v_up, _sc=scale):
            return pt.DotProduct(_r) / _sc, pt.DotProduct(_u) / _sc

        modes.append(("world_zero", _uv_zero))
    except Exception:
        pass

    if not modes:
        return None, "no_uv_modes"

    chosen_mode_name, chosen_uv = modes[0]
    probe_pts = []
    try:
        sm = view.GetCropRegionShapeManager()
        if sm is not None and sm.Valid:
            for loop in sm.GetCropShape():
                probe_pts.extend(sample_curve_loop_points(loop))
    except Exception:
        pass
    if not probe_pts and cb is not None:
        probe_pts = sample_crop_box_corners(cb)

    if probe_pts:
        best_score = None
        for mname, uv_fn in modes:
            try:
                uvs = [uv_fn(p) for p in probe_pts]
                min_u = min(t[0] for t in uvs)
                max_u = max(t[0] for t in uvs)
                min_v = min(t[1] for t in uvs)
                max_v = max(t[1] for t in uvs)
                over = (
                    max(0.0, ol_min_u - min_u)
                    + max(0.0, max_u - ol_max_u)
                    + max(0.0, ol_min_v - min_v)
                    + max(0.0, max_v - ol_max_v)
                )
                center_err = abs(0.5 * (min_u + max_u) - ol_cu) + abs(0.5 * (min_v + max_v) - ol_cv)
                score = over * 100.0 + center_err
                if best_score is None or score < best_score:
                    best_score = score
                    chosen_mode_name = mname
                    chosen_uv = uv_fn
            except Exception:
                pass

    def _project(pt, _uv=chosen_uv, _cx=cx, _cy=cy, _cu=ol_cu, _cv=ol_cv):
        u, v = _uv(pt)
        return XYZ(_cx + (u - _cu), _cy + (v - _cv), 0.0)

    return _project, "outline_" + chosen_mode_name


def get_model_to_sheet_projector(vp, view, box_bounds=None):
    """
    Trả về (proj_fn, proj_mode) ánh xạ tọa độ Model (Host XYZ) -> Sheet (XYZ):
      - Tầng 1: Revit API GetProjectionToSheetTransform() + GetModelToProjectionTransforms()
        (có kiểm chứng nhanh bằng CropBox nằm trong box_bounds).
      - Tầng 2 (Fallback toán học chuẩn xác): view.Outline + Viewport BoxCenter + CropBox/ViewDirection.
    """
    if view is None or vp is None:
        return None, "null_view_or_vp"

    if hasattr(vp, "GetProjectionToSheetTransform") and hasattr(view, "GetModelToProjectionTransforms"):
        try:
            p2s = vp.GetProjectionToSheetTransform()
            m2p_list = list(view.GetModelToProjectionTransforms())
            if p2s is not None and m2p_list:
                valid_m2p = None
                for twb in m2p_list:
                    try:
                        cand_m2p = twb.GetModelToProjectionTransform()
                        if cand_m2p is not None:
                            valid_m2p = cand_m2p
                            break
                    except Exception:
                        pass

                if valid_m2p is not None:
                    def _proj_api(pt, _p2s=p2s, _m2p=valid_m2p):
                        return _p2s.OfPoint(_m2p.OfPoint(pt))

                    api_ok = True
                    if box_bounds is not None:
                        try:
                            cb = view.CropBox
                            if cb is not None:
                                cb_pts = sample_crop_box_corners(cb)
                                if cb_pts:
                                    sps = [_proj_api(p) for p in cb_pts]
                                    b_min_x, b_max_x, b_min_y, b_max_y = box_bounds
                                    pad = mm_to_ft(25.0)
                                    if (
                                        max(p.X for p in sps) < b_min_x - pad
                                        or min(p.X for p in sps) > b_max_x + pad
                                        or max(p.Y for p in sps) < b_min_y - pad
                                        or min(p.Y for p in sps) > b_max_y + pad
                                    ):
                                        api_ok = False
                        except Exception:
                            pass

                    if api_ok:
                        return _proj_api, "api_p2s_m2p"
        except Exception:
            pass

    proj_ol, mode_ol = _make_outline_projector(vp, view, box_bounds)
    if proj_ol is not None:
        return proj_ol, mode_ol
    return None, str(mode_ol)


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


def get_viewport_crop_x_bounds_on_sheet(vp, view, proj_fn, box_bounds=None):
    """
    Lấy biên X (crop_min_x, crop_max_x, has_crop) của Crop View trên Sheet.
    Ưu tiên Crop Shape -> CropBox -> BoxOutline.
    """
    box_min_x = box_bounds[0] if box_bounds is not None else None
    box_max_x = box_bounds[1] if box_bounds is not None else None
    if box_min_x is None or box_max_x is None:
        try:
            ol = vp.GetBoxOutline()
            if is_valid_outline(ol):
                box_min_x = ol.MinimumPoint.X
                box_max_x = ol.MaximumPoint.X
        except Exception:
            pass

    crop_active = False
    try:
        crop_active = bool(view.CropBoxActive)
    except Exception:
        crop_active = False

    sheet_xs = []
    if crop_active:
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
                sheet_xs.append(proj_fn(mp).X)
            except Exception:
                pass

    if len(sheet_xs) >= 2:
        cmin = min(sheet_xs)
        cmax = max(sheet_xs)
        if (cmax - cmin) > 1e-5:
            return cmin, cmax, True

    try:
        cb_pts = sample_crop_box_corners(view.CropBox)
        cb_xs = [proj_fn(mp).X for mp in cb_pts]
        if len(cb_xs) >= 2:
            cmin = min(cb_xs)
            cmax = max(cb_xs)
            if (cmax - cmin) > 1e-5:
                if box_min_x is None or box_max_x is None:
                    return cmin, cmax, True
                box_w = max(box_max_x - box_min_x, mm_to_ft(10.0))
                if (cmax - cmin) <= box_w * 2.5 and cmin >= box_min_x - box_w and cmax <= box_max_x + box_w:
                    return cmin, cmax, True
    except Exception:
        pass

    if box_min_x is not None and box_max_x is not None:
        return box_min_x, box_max_x, False
    return None, None, False


def get_first_line_in_view(level, extent_type, view):
    try:
        curves = level.GetCurvesInView(extent_type, view)
        if not curves:
            return None
        best_line = None
        best_len = -1.0
        for c in curves:
            if isinstance(c, Line):
                ln = c.Length
                if ln > best_len:
                    best_len = ln
                    best_line = c
        return best_line
    except Exception:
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
        proj_fn,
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
        self.proj_fn = proj_fn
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


def _collect_levels_for_view(doc, view, vp, proj_fn):
    """Lấy danh sách Host Level hiển thị trong view (có fallback quét toàn bộ Level của doc nếu view collector bị sót)."""
    levels = []
    try:
        levels = list(
            FilteredElementCollector(doc, view.Id)
            .OfClass(Level)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        levels = []

    if levels:
        return levels

    box_min_y = None
    box_max_y = None
    try:
        ol = vp.GetBoxOutline()
        if is_valid_outline(ol):
            box_min_y = ol.MinimumPoint.Y
            box_max_y = ol.MaximumPoint.Y
    except Exception:
        pass

    pad_y = mm_to_ft(5.0)
    fallback_levels = []
    try:
        all_lvls = (
            FilteredElementCollector(doc)
            .OfClass(Level)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return []

    for lvl in all_lvls:
        try:
            if lvl.IsHidden(view) or not lvl.CanBeVisibleInView(view):
                continue
            p0, p1 = get_visible_level_endpoints(lvl, view)
            if p0 is None or p1 is None:
                continue
            if box_min_y is not None and box_max_y is not None:
                s0 = proj_fn(p0)
                s1 = proj_fn(p1)
                ly = 0.5 * (s0.Y + s1.Y)
                if ly < box_min_y - pad_y or ly > box_max_y + pad_y:
                    continue
            fallback_levels.append(lvl)
        except Exception:
            pass
    return fallback_levels


def collect_level_segments(doc, viewports):
    """Thu thập toàn bộ đoạn Level ngang đang hiển thị trong các Viewport trên Sheet kèm chẩn đoán nếu view bị bỏ qua."""
    segments = []
    warnings = []
    horiz_tol = mm_to_ft(LEVEL_HORIZ_Y_TOL_MM)
    transform_supported = True

    for vp in viewports:
        view = doc.GetElement(vp.ViewId)
        vname = view.Name if view is not None else u"Viewport #{0}".format(eid_int(vp.Id))
        if not is_supported_level_view(view):
            warnings.append(u"- {0}: không phải view mặt đứng/mặt cắt.".format(vname))
            continue
        if is_level_category_hidden(doc, view):
            warnings.append(u"- {0}: category Levels đang bị ẩn trong view.".format(vname))
            continue

        box_bounds = None
        try:
            ol = vp.GetBoxOutline()
            if is_valid_outline(ol):
                box_bounds = (
                    ol.MinimumPoint.X,
                    ol.MaximumPoint.X,
                    ol.MinimumPoint.Y,
                    ol.MaximumPoint.Y,
                )
        except Exception:
            box_bounds = None

        proj_fn, proj_mode = get_model_to_sheet_projector(vp, view, box_bounds)
        if proj_fn is None:
            transform_supported = False
            warnings.append(
                u"- {0}: không lấy được phép chiếu Viewport -> Sheet ({1}).".format(vname, proj_mode)
            )
            continue

        crop_min_x, crop_max_x, has_crop = get_viewport_crop_x_bounds_on_sheet(
            vp, view, proj_fn, box_bounds
        )
        levels = _collect_levels_for_view(doc, view, vp, proj_fn)
        if not levels:
            warnings.append(u"- {0}: không tìm thấy Level thuộc file Host trong view (có thể là Level của file Link).".format(vname))
            continue

        found_in_vp = 0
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
                s0 = proj_fn(p0_vis)
                s1 = proj_fn(p1_vis)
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
                    proj_fn,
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
            found_in_vp += 1

        if found_in_vp == 0:
            warnings.append(u"- {0}: có Level Host nhưng không đọc được đường Level nằm ngang hợp lệ.".format(vname))

    return segments, transform_supported, warnings


def group_segments_into_horizontal_chains(segments):
    """
    Gom các đoạn Level cùng hàng ngang trên Sheet thành từng chuỗi độc lập.
    Ưu tiên ghép đúng cùng Level.Id trước (tránh nhầm 1FL với GL sát nhau),
    sau đó mới ghép khác Level.Id nếu gần như trùng cao độ Y trên Sheet.
    """
    y_tol_same_id = mm_to_ft(LEVEL_ROW_Y_TOL_MM)
    y_tol_diff_id = mm_to_ft(LEVEL_CROSS_ID_Y_TOL_MM)
    ordered = sorted(segments, key=lambda s: (-s.y_sheet, s.crop_center_x, s.crop_min_x, s.x_left))
    chains = []

    for seg in ordered:
        best_chain = None
        best_score = None

        for ch in chains:
            if seg.vp_id_int in ch["vp_ids"]:
                continue
            dy = abs(seg.y_sheet - ch["avg_y"])
            same_level = seg.level_id_int in ch["level_ids"]

            if same_level:
                if dy <= y_tol_same_id:
                    score = (0, dy)
                    if best_score is None or score < best_score:
                        best_score = score
                        best_chain = ch
            else:
                if dy <= y_tol_diff_id:
                    score = (1, dy)
                    if best_score is None or score < best_score:
                        best_score = score
                        best_chain = ch

        if best_chain is not None:
            best_chain["items"].append(seg)
            best_chain["vp_ids"].add(seg.vp_id_int)
            best_chain["level_ids"].add(seg.level_id_int)
            n = float(len(best_chain["items"]))
            best_chain["avg_y"] = sum(it.y_sheet for it in best_chain["items"]) / n
        else:
            chains.append({
                "avg_y": seg.y_sheet,
                "vp_ids": set([seg.vp_id_int]),
                "level_ids": set([seg.level_id_int]),
                "items": [seg],
            })

    chains.sort(key=lambda c: -c["avg_y"])
    result = []
    for ch in chains:
        items = sorted(ch["items"], key=lambda s: (s.crop_center_x, s.crop_min_x, s.x_left))
        result.append(items)
    return result


def compute_preferred_join_x(seg_left, seg_right):
    """
    Tính tọa độ X điểm nối giữa 2 Viewport liền kề trên Sheet.
    Ổn định tuyệt đối cả khi 2 đường Level đang hở, chạm nhau, hoặc đè chồng sâu lên nhau.
    """
    if seg_left.has_crop and seg_right.has_crop and seg_left.crop_max_x < seg_right.crop_min_x:
        return 0.5 * (seg_left.crop_max_x + seg_right.crop_min_x)

    if seg_left.crop_center_x < seg_right.crop_center_x:
        return 0.5 * (seg_left.crop_center_x + seg_right.crop_center_x)

    return 0.5 * (seg_left.x_right + seg_right.x_left)


def resolve_right_frame_target_x(last_seg, chain_left_x, frame, min_total_span_ft):
    """
    Xác định tọa độ X đích cho đầu phải của Viewport phải cùng (chạm đúng mép khung vẽ phải của Sheet),
    tự động thích ứng khi khung Sheet thay đổi chiều rộng (mở rộng hoặc thu hẹp).
    """
    if frame is None:
        return last_seg.x_right

    draw_right = frame["draw_right"]
    inner_right = frame["inner_right"]
    outer_right = frame["outer_right"]
    tol = mm_to_ft(2.0)

    ref_left = min(last_seg.crop_min_x, last_seg.x_left)

    if ref_left < draw_right - tol and draw_right > chain_left_x + min_total_span_ft:
        return draw_right

    if ref_left < inner_right - tol and inner_right > chain_left_x + min_total_span_ft:
        return inner_right

    if ref_left < outer_right - tol and outer_right > chain_left_x + min_total_span_ft:
        return outer_right

    return last_seg.x_right


def build_chain_targets(chain, frame):
    """
    Tính tọa độ (target_left_x, target_right_x) và trạng thái bubble cho từng phần tử trong 1 chuỗi ngang.
    Đảm bảo toàn chuỗi đơn điệu tăng chặt (không hở, không chồng nét) kể cả khi các Level ban đầu đè lên nhau.
    """
    n = len(chain)
    base_min_seg = mm_to_ft(MIN_SEG_SHEET_MM)
    targets = []

    first_left_x = chain[0].x_left
    final_right_x = resolve_right_frame_target_x(
        chain[n - 1], first_left_x, frame, base_min_seg * float(n)
    )

    if final_right_x <= first_left_x + base_min_seg * float(n):
        max_existing_right = max(max(s.x_right, s.crop_max_x) for s in chain)
        if max_existing_right > first_left_x + base_min_seg * float(n):
            final_right_x = max_existing_right
        else:
            final_right_x = first_left_x + base_min_seg * float(n + 1)

    total_span = final_right_x - first_left_x
    min_seg_ft = min(base_min_seg, total_span / float(n + 1))

    target_lefts = [0.0] * n
    target_rights = [0.0] * n

    target_lefts[0] = first_left_x

    for i in range(n - 1):
        pref_x = compute_preferred_join_x(chain[i], chain[i + 1])
        lo = target_lefts[i] + min_seg_ft
        hi = final_right_x - float(n - 1 - i) * min_seg_ft
        if lo <= hi:
            x_join = max(lo, min(pref_x, hi))
        else:
            x_join = lo
        target_rights[i] = x_join
        target_lefts[i + 1] = x_join

    target_rights[n - 1] = final_right_x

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


def _compute_2d_level_line(lvl, view, proj_fn, target_left_x, target_right_x, short_tol):
    ref_crv = get_first_line_in_view(lvl, DatumExtentType.ViewSpecific, view)
    if ref_crv is None:
        ref_crv = get_first_line_in_view(lvl, DatumExtentType.Model, view)
    if ref_crv is None:
        return None, u"không đọc được đường curve Level trong view"

    ref_p0 = ref_crv.GetEndPoint(0)
    ref_p1 = ref_crv.GetEndPoint(1)
    ref_vec = ref_p1 - ref_p0
    if ref_vec.GetLength() <= short_tol:
        return None, u"đoạn curve gốc quá ngắn"

    try:
        ref_s0 = proj_fn(ref_p0)
        ref_s1 = proj_fn(ref_p1)
    except Exception as ex:
        return None, u"lỗi chiếu tọa độ: {0}".format(ex)

    dsx = ref_s1.X - ref_s0.X
    if abs(dsx) <= 1e-6:
        return None, u"đường Level không nằm ngang trên Sheet"

    if dsx > 0.0:
        t0 = (target_left_x - ref_s0.X) / float(dsx)
        t1 = (target_right_x - ref_s0.X) / float(dsx)
    else:
        t0 = (target_right_x - ref_s0.X) / float(dsx)
        t1 = (target_left_x - ref_s0.X) / float(dsx)

    if t1 <= t0:
        return None, u"tọa độ đích không hợp lệ (t1 <= t0)"

    new_p0 = ref_p0 + ref_vec.Multiply(t0)
    new_p1 = ref_p0 + ref_vec.Multiply(t1)
    if new_p0.DistanceTo(new_p1) <= short_tol:
        return None, u"đoạn Level sau khi kéo quá ngắn"

    return Line.CreateBound(new_p0, new_p1), None


def _try_apply_curve_2d(doc, lvl, view, proj_fn, target_left_x, target_right_x, short_tol):
    """Chuyển Level sang 2D và gán curve mới. Trả về (ok, error_msg)."""
    try:
        ext0 = lvl.GetDatumExtentTypeInView(DatumEnds.End0, view)
        ext1 = lvl.GetDatumExtentTypeInView(DatumEnds.End1, view)
    except Exception:
        ext0 = None
        ext1 = None

    switched_to_2d = False
    try:
        if ext0 != DatumExtentType.ViewSpecific:
            lvl.SetDatumExtentType(DatumEnds.End0, view, DatumExtentType.ViewSpecific)
            switched_to_2d = True
        if ext1 != DatumExtentType.ViewSpecific:
            lvl.SetDatumExtentType(DatumEnds.End1, view, DatumExtentType.ViewSpecific)
            switched_to_2d = True
    except Exception as ex:
        return False, u"không thể chuyển Level sang 2D (có thể đang gắn Scope Box): {0}".format(ex)

    new_line, err = _compute_2d_level_line(lvl, view, proj_fn, target_left_x, target_right_x, short_tol)
    if new_line is None and switched_to_2d:
        try:
            doc.Regenerate()
        except Exception:
            pass
        new_line, err = _compute_2d_level_line(lvl, view, proj_fn, target_left_x, target_right_x, short_tol)

    if new_line is None:
        return False, err

    try:
        lvl.SetCurveInView(DatumExtentType.ViewSpecific, view, new_line)
        return True, None
    except Exception as first_ex:
        try:
            doc.Regenerate()
            retry_line, retry_err = _compute_2d_level_line(
                lvl, view, proj_fn, target_left_x, target_right_x, short_tol
            )
            if retry_line is not None:
                lvl.SetCurveInView(DatumExtentType.ViewSpecific, view, retry_line)
                return True, None
            return False, retry_err or str(first_ex)
        except Exception as second_ex:
            return False, str(second_ex)


def _set_level_curve_2d(doc, lvl, view, proj_fn, target_left_x, target_right_x, short_tol):
    """Chuyển Level sang 2D và gán chính xác đường mới (tự tạm mở Pin nếu cần trên Revit 2024)."""
    ok, err = _try_apply_curve_2d(doc, lvl, view, proj_fn, target_left_x, target_right_x, short_tol)
    if ok:
        return True, None

    was_pinned = False
    try:
        was_pinned = bool(lvl.Pinned)
    except Exception:
        was_pinned = False

    if was_pinned:
        try:
            lvl.Pinned = False
            ok2, err2 = _try_apply_curve_2d(
                doc, lvl, view, proj_fn, target_left_x, target_right_x, short_tol
            )
            return ok2, err2
        except Exception as ex:
            return False, str(ex)
        finally:
            try:
                lvl.Pinned = True
            except Exception:
                pass

    return False, err


def apply_level_target(doc, item_plan, short_tol):
    """
    Chuyển Level sang 2D, kéo 2 đầu mút chính xác theo tọa độ Sheet và luôn cập nhật trạng thái Bubble.
    Trả về (changed, error_msg).
    """
    seg = item_plan["seg"]
    lvl = seg.level
    view = seg.view
    proj_fn = seg.proj_fn

    target_left_x = item_plan["target_left_x"]
    target_right_x = item_plan["target_right_x"]
    want_left_bubble = item_plan["want_left_bubble"]
    want_right_bubble = item_plan["want_right_bubble"]

    changed = False
    err_msg = None

    need_curve_change = (
        abs(target_left_x - seg.x_left) > MOVE_EPSILON_FT
        or abs(target_right_x - seg.x_right) > MOVE_EPSILON_FT
    )
    if need_curve_change:
        ok, err = _set_level_curve_2d(doc, lvl, view, proj_fn, target_left_x, target_right_x, short_tol)
        if ok:
            changed = True
        elif err:
            err_msg = u"- {0} ({1}): {2}".format(view.Name, lvl.Name, err)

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

    return changed, err_msg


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

    segments, transform_supported, collect_warnings = collect_level_segments(doc, viewports)
    if not segments:
        if not transform_supported:
            TaskDialog.Show(
                u"Thông báo",
                u"Phiên bản Revit hiện tại không hỗ trợ phép chiếu Viewport sang Sheet."
            )
        else:
            detail = u"\n".join(collect_warnings[:12]) if collect_warnings else u""
            msg = u"Không tìm thấy đường Level (Host) nằm ngang nào đang hiển thị trong các Viewport đã chọn."
            if detail:
                msg = msg + u"\n\nChi tiết:\n" + detail
            TaskDialog.Show(u"Thông báo", msg)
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
    apply_errors = []
    try:
        changed_count = 0
        for plan in all_plans:
            ok_changed, err_msg = apply_level_target(doc, plan, short_tol)
            if ok_changed:
                changed_count += 1
            if err_msg:
                apply_errors.append(err_msg)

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

    all_issues = collect_warnings + apply_errors
    if all_issues:
        preview = all_issues[:12]
        if len(all_issues) > 12:
            preview.append(u"... và {0} cảnh báo khác.".format(len(all_issues) - 12))
        TaskDialog.Show(
            u"Extend Level - Cảnh báo",
            u"Một số Viewport không thể extend Level:\n\n" + u"\n".join(preview)
        )


if __name__ == "__main__":
    main()
