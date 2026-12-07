# -*- coding: utf-8 -*-
__title__ = "建具姿図"
__doc__ = "làm bản bẽ hình dạng cửa"

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from System.Collections.Generic import List
from Autodesk.Revit.DB import *
from Autodesk.Revit.UI import *
from pyrevit import revit, DB, UI, forms

doc = revit.doc
uidoc = revit.uidoc

# ==============================================================================
# CẤU HÌNH TÊN STYLE, FAMILY & KÍCH THƯỚC (MM)
# ==============================================================================
CEILING_LINE_STYLE_NAME = "1TS02-1"
MASKING_INNER_LINE_STYLE = "0-1"
MASKING_OUTER_LINE_STYLE = "<Invisible lines>"
FILLED_REGION_TYPE_NAME = u"白"

DOOR_TAG_FAMILY = u"dタグ_建具_ドア"
DOOR_TAG_TYPE = u"STD"

WINDOW_TAG_FAMILY = u"dタグ_建具_窓"
WINDOW_TAG_TYPE = u"STD"

DIM_PREFIX_CH = "CH"
CROP_OFFSET_500_MM = 500.0
MASK_OUTER_OFFSET_100_MM = 100.0
CEIL_EXT_500_MM = 500.0
LEVEL_LEFT_PAST_DIM_700_MM = 700.0


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)


def ft_to_mm(ft):
    return UnitUtils.ConvertFromInternalUnits(float(ft), UnitTypeId.Millimeters)


def get_element_name(el):
    if el is None:
        return ""
    try:
        param = el.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if param and param.AsString():
            return param.AsString()
    except Exception:
        pass
    try:
        return Element.Name.GetValue(el)
    except Exception:
        pass
    try:
        return el.Name
    except Exception:
        return ""


# ==============================================================================
# LẤY SECTION VIEW TỪ PROJECT BROWSER HOẶC TRÊN SHEET
# ==============================================================================
def get_selected_sections():
    sel_ids = uidoc.Selection.GetElementIds()
    sections = []
    seen_ids = set()

    def add_view_if_section(v):
        if isinstance(v, ViewSection) and not v.IsTemplate and v.Id.IntegerValue not in seen_ids:
            seen_ids.add(v.Id.IntegerValue)
            sections.append(v)

    for eid in sel_ids:
        el = doc.GetElement(eid)
        if isinstance(el, ViewSection):
            add_view_if_section(el)
        elif isinstance(el, Viewport):
            linked_view = doc.GetElement(el.ViewId)
            add_view_if_section(linked_view)

    if not sections and isinstance(doc.ActiveView, ViewSheet):
        sheet = doc.ActiveView
        vp_ids = sheet.GetAllViewports()
        sheet_sections = []
        for vpid in vp_ids:
            vp = doc.GetElement(vpid)
            if vp:
                v = doc.GetElement(vp.ViewId)
                if isinstance(v, ViewSection) and not v.IsTemplate:
                    sheet_sections.append(v)
        if sheet_sections:
            selected = forms.SelectFromList.show(
                sheet_sections,
                title="Chọn Section View trên Sheet: {}".format(sheet.SheetNumber),
                name_attr="Name",
                multiselect=True,
                button_name="Chạy tự động 2D"
            )
            if selected:
                for v in selected:
                    add_view_if_section(v)

    if not sections and isinstance(doc.ActiveView, ViewSection):
        add_view_if_section(doc.ActiveView)

    return sections


# ==============================================================================
# TÌM LINE STYLE, FILLED REGION TYPE "白" & TAG SYMBOL
# ==============================================================================
def get_line_style_id(name):
    cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
    if not cat:
        return ElementId.InvalidElementId
    for subcat in cat.SubCategories:
        if get_element_name(subcat) == name:
            gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs:
                return gs.Id
    return ElementId.InvalidElementId


def get_existing_region_type(type_name=FILLED_REGION_TYPE_NAME):
    types = FilteredElementCollector(doc).OfClass(FilledRegionType).ToElements()
    for t in types:
        if get_element_name(t) == type_name:
            return t
    return None


def get_tag_symbol(bic, fam_name, type_name):
    collector = FilteredElementCollector(doc).OfCategory(bic).OfClass(FamilySymbol)
    for sym in collector:
        if sym.FamilyName == fam_name and get_element_name(sym) == type_name:
            if not sym.IsActive:
                sym.Activate()
            return sym
    return None


# ==============================================================================
# LẤY CỬA, WIDTH/HEIGHT TYPE & BIÊN DẠNG NGOÀI CỦA CỬA TRONG VIEW
# ==============================================================================
def get_target_opening(view):
    doors = FilteredElementCollector(doc, view.Id).OfCategory(BuiltInCategory.OST_Doors).WhereElementIsNotElementType().ToElements()
    windows = FilteredElementCollector(doc, view.Id).OfCategory(BuiltInCategory.OST_Windows).WhereElementIsNotElementType().ToElements()
    candidates = list(doors) + list(windows)
    if not candidates:
        return None

    view_origin = view.Origin

    def dist_to_view(el):
        loc = el.Location
        if isinstance(loc, LocationPoint):
            return loc.Point.DistanceTo(view_origin)
        bb = el.get_BoundingBox(view)
        if bb:
            return ((bb.Min + bb.Max) * 0.5).DistanceTo(view_origin)
        return 999999.0

    candidates.sort(key=dist_to_view)
    return candidates[0]


def get_type_width_and_height_ft(opening):
    sym = opening.Symbol

    width_ft = None
    if sym:
        for bip in [BuiltInParameter.DOOR_WIDTH, BuiltInParameter.WINDOW_WIDTH]:
            p = sym.get_Parameter(bip)
            if p and p.HasValue:
                width_ft = p.AsDouble()
                break
        if width_ft is None:
            for pname in ["Width", u"幅"]:
                p = sym.LookupParameter(pname)
                if p and p.HasValue and p.StorageType == StorageType.Double:
                    width_ft = p.AsDouble()
                    break
    if width_ft is None:
        for bip in [BuiltInParameter.DOOR_WIDTH, BuiltInParameter.WINDOW_WIDTH]:
            p = opening.get_Parameter(bip)
            if p and p.HasValue:
                width_ft = p.AsDouble()
                break
    if width_ft is None:
        width_ft = mm_to_ft(900)

    height_ft = None
    if sym:
        for bip in [BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT]:
            p = sym.get_Parameter(bip)
            if p and p.HasValue:
                height_ft = p.AsDouble()
                break
        if height_ft is None:
            for pname in ["Height", u"高さ"]:
                p = sym.LookupParameter(pname)
                if p and p.HasValue and p.StorageType == StorageType.Double:
                    height_ft = p.AsDouble()
                    break
    if height_ft is None:
        for bip in [BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT]:
            p = opening.get_Parameter(bip)
            if p and p.HasValue:
                height_ft = p.AsDouble()
                break
    if height_ft is None:
        height_ft = mm_to_ft(2100)

    return width_ft, height_ft


def get_opening_outer_contour(opening, view):
    right_dir = view.RightDirection.Normalize()
    origin = view.Origin

    def x_of(pt):
        return (pt - origin).DotProduct(right_dir)

    x_vals = []
    z_vals = []

    bb = opening.get_BoundingBox(view)
    if bb:
        tf_bb = bb.Transform
        pts_local = [
            XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
            XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
            XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
            XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
            XYZ(bb.Min.X, bb.Min.Y, bb.Max.Z),
            XYZ(bb.Max.X, bb.Min.Y, bb.Max.Z),
            XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z),
            XYZ(bb.Min.X, bb.Max.Y, bb.Max.Z),
        ]
        for pl in pts_local:
            pw = tf_bb.OfPoint(pl)
            x_vals.append(x_of(pw))
            z_vals.append(pw.Z)

    opts = Options()
    opts.ComputeReferences = False
    opts.View = view
    opts.IncludeNonVisibleObjects = False
    geom = opening.get_Geometry(opts)

    def collect_geom(gobj, tf):
        if isinstance(gobj, GeometryInstance):
            inst_tf = tf.Multiply(gobj.Transform) if tf else gobj.Transform
            for sub in gobj.GetSymbolGeometry():
                collect_geom(sub, inst_tf)
        elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
            for face in gobj.Faces:
                fbb = face.GetBoundingBox()
                u_mid = 0.5 * (fbb.Min.U + fbb.Max.U)
                v_mid = 0.5 * (fbb.Min.V + fbb.Max.V)
                for uv in [
                    UV(fbb.Min.U, fbb.Min.V),
                    UV(fbb.Max.U, fbb.Min.V),
                    UV(fbb.Max.U, fbb.Max.V),
                    UV(fbb.Min.U, fbb.Max.V),
                    UV(u_mid, v_mid),
                ]:
                    p = face.Evaluate(uv)
                    wp = tf.OfPoint(p) if tf else p
                    x_vals.append(x_of(wp))
                    z_vals.append(wp.Z)
        elif isinstance(gobj, Curve):
            for t_val in (0.0, 0.5, 1.0):
                p = gobj.Evaluate(t_val, True)
                wp = tf.OfPoint(p) if tf else p
                x_vals.append(x_of(wp))
                z_vals.append(wp.Z)

    if geom:
        for obj in geom:
            collect_geom(obj, Transform.Identity)

    level = None
    if opening.LevelId and opening.LevelId != ElementId.InvalidElementId:
        level = doc.GetElement(opening.LevelId)
    level_elev = level.Elevation if level else 0.0

    sill_p = opening.get_Parameter(BuiltInParameter.INSTANCE_SILL_HEIGHT_PARAM)
    sill_height = sill_p.AsDouble() if (sill_p and sill_p.HasValue) else 0.0

    width_ft, height_ft = get_type_width_and_height_ft(opening)

    if x_vals:
        x_min = min(x_vals)
        x_max = max(x_vals)
        x_center = 0.5 * (x_min + x_max)
    else:
        x_center = x_of(opening.Location.Point) if isinstance(opening.Location, LocationPoint) else 0.0
        x_min = x_center - 0.5 * width_ft
        x_max = x_center + 0.5 * width_ft

    if z_vals:
        bot_z = min(z_vals)
        top_z = max(z_vals)
    else:
        bot_z = level_elev + sill_height
        top_z = bot_z + height_ft

    return {
        "x_min": x_min,
        "x_max": x_max,
        "x_center": x_center,
        "bot_z": bot_z,
        "top_z": top_z,
        "width_ft": width_ft,
        "height_ft": height_ft,
        "level": level,
        "level_elev": level_elev,
        "sill_height": sill_height,
    }


def _signed_dist_to_cut_plane(pt, view_origin, view_dir):
    return (pt - view_origin).DotProduct(view_dir)


def _extract_ceiling_cut_bottom_z(ceiling_el, target_doc, tf_world, view, min_z, x_min, x_max, x_center):
    right_dir = view.RightDirection.Normalize()
    view_dir = view.ViewDirection.Normalize()
    view_origin = view.Origin

    x_pad = mm_to_ft(250.0)
    x_lo = x_min - x_pad
    x_hi = x_max + x_pad

    cut_tol_strict = mm_to_ft(50.0)
    cut_tol_loose = mm_to_ft(300.0)

    opts = Options()
    opts.ComputeReferences = False
    opts.View = view
    opts.IncludeNonVisibleObjects = False

    geom = None
    try:
        geom = ceiling_el.get_Geometry(opts)
    except Exception:
        pass

    if not geom:
        opts_no_view = Options()
        opts_no_view.ComputeReferences = False
        opts_no_view.IncludeNonVisibleObjects = False
        try:
            geom = ceiling_el.get_Geometry(opts_no_view)
        except Exception:
            return None

    candidates = []

    def eval_point(w_pt, is_bottom_face=False):
        if w_pt.Z <= min_z + 1e-5:
            return
        d_cut = abs(_signed_dist_to_cut_plane(w_pt, view_origin, view_dir))
        x_val = (w_pt - view_origin).DotProduct(right_dir)
        in_x_span = (x_lo <= x_val <= x_hi)
        dist_x = abs(x_val - x_center)

        if d_cut <= cut_tol_strict and in_x_span:
            tier = 0 if is_bottom_face else 1
        elif d_cut <= cut_tol_loose and in_x_span:
            tier = 2 if is_bottom_face else 3
        elif d_cut <= cut_tol_strict:
            tier = 4 if is_bottom_face else 5
        elif d_cut <= cut_tol_loose:
            tier = 6 if is_bottom_face else 7
        else:
            return

        candidates.append((tier, d_cut, dist_x, w_pt.Z))

    def walk_geom(gobj, cur_tf):
        if isinstance(gobj, GeometryInstance):
            sub_tf = cur_tf.Multiply(gobj.Transform) if cur_tf else gobj.Transform
            for sub in gobj.GetSymbolGeometry():
                walk_geom(sub, sub_tf)
        elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
            for face in gobj.Faces:
                fbb = face.GetBoundingBox()
                u_vals = [fbb.Min.U, 0.5 * (fbb.Min.U + fbb.Max.U), fbb.Max.U]
                v_vals = [fbb.Min.V, 0.5 * (fbb.Min.V + fbb.Max.V), fbb.Max.V]
                for u in u_vals:
                    for v in v_vals:
                        try:
                            uv = UV(u, v)
                            p = face.Evaluate(uv)
                            w_pt = cur_tf.OfPoint(p) if cur_tf else p
                            n = face.ComputeNormal(uv)
                            if cur_tf:
                                n = cur_tf.OfVector(n).Normalize()
                            is_bot = (n.Z < -0.7)
                            eval_point(w_pt, is_bot)
                        except Exception:
                            continue

    if geom:
        for obj in geom:
            walk_geom(obj, tf_world if tf_world else Transform.Identity)

    if not candidates:
        return None

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    best = candidates[0]
    return best[3], (best[0], best[1], best[2])


def get_ceiling_cut_bottom_z(view, min_z, x_min, x_max, x_center):
    all_hits = []

    ceilings = (
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    for c in ceilings:
        res = _extract_ceiling_cut_bottom_z(c, doc, Transform.Identity, view, min_z, x_min, x_max, x_center)
        if res is not None:
            z_val, score = res
            all_hits.append((score, z_val))

    links = FilteredElementCollector(doc).OfClass(RevitLinkInstance).ToElements()
    for link in links:
        link_doc = link.GetLinkDocument()
        if not link_doc:
            continue
        tf = link.GetTotalTransform()
        link_ceilings = (
            FilteredElementCollector(link_doc)
            .OfCategory(BuiltInCategory.OST_Ceilings)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for lc in link_ceilings:
            res = _extract_ceiling_cut_bottom_z(lc, link_doc, tf, view, min_z, x_min, x_max, x_center)
            if res is not None:
                z_val, score = res
                adj_score = (score[0], score[1] + 1e-6, score[2])
                all_hits.append((adj_score, z_val))

    if all_hits:
        all_hits.sort(key=lambda item: item[0])
        return all_hits[0][1]

    fallback_z = []
    for c in ceilings:
        bb = c.get_BoundingBox(view)
        if bb and bb.Min.Z > min_z:
            fallback_z.append(bb.Min.Z)
    if not fallback_z:
        for link in links:
            link_doc = link.GetLinkDocument()
            if not link_doc:
                continue
            tf = link.GetTotalTransform()
            for lc in FilteredElementCollector(link_doc).OfCategory(BuiltInCategory.OST_Ceilings).WhereElementIsNotElementType().ToElements():
                bb = lc.get_BoundingBox(None)
                if bb:
                    z_b = tf.OfPoint(bb.Min).Z
                    if z_b > min_z:
                        fallback_z.append(z_b)

    return min(fallback_z) if fallback_z else None


def get_level_reference_in_view(view, level):
    if not level:
        return None
    try:
        opts = Options()
        opts.ComputeReferences = True
        opts.View = view
        geom = level.get_Geometry(opts)
        if geom:
            for obj in geom:
                if isinstance(obj, Line) and obj.Reference:
                    return obj.Reference
    except Exception:
        pass
    try:
        return Reference(level)
    except Exception:
        return None


def adjust_level_ends_in_view(view, level, x_left_target, x_ceil_right, pt_on_view):
    if not level:
        return
    try:
        datum_ext = level.GetCurvesInView(DatumExtentType.ViewSpecific, view)
        if not datum_ext:
            datum_ext = level.GetCurvesInView(DatumExtentType.Model, view)
        if datum_ext:
            p_left = pt_on_view(x_left_target, level.Elevation)
            p_right = pt_on_view(x_ceil_right, level.Elevation)
            new_line = Line.CreateBound(p_left, p_right)
            level.SetCurveInView(DatumExtentType.ViewSpecific, view, new_line)
    except Exception:
        pass


def get_safe_opening_refs(opening, view, x_l, x_r, z_b, z_t):
    r_dir = view.RightDirection.Normalize()
    orig = view.Origin

    def x_local(pt):
        return (pt - orig).DotProduct(r_dir)

    left_cands = []
    right_cands = []
    bot_cands = []
    top_cands = []

    try:
        opts = Options()
        opts.ComputeReferences = True
        opts.View = view
        opts.IncludeNonVisibleObjects = False
        g_elem = opening.get_Geometry(opts)

        def collect_refs(gobj, tf):
            if isinstance(gobj, GeometryInstance):
                sub_tf = tf.Multiply(gobj.Transform) if tf else gobj.Transform
                for sub in gobj.GetSymbolGeometry():
                    collect_refs(sub, sub_tf)
            elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
                for face in gobj.Faces:
                    try:
                        fref = face.Reference
                        if not fref:
                            continue
                        fbb = face.GetBoundingBox()
                        u_m = 0.5 * (fbb.Min.U + fbb.Max.U)
                        v_m = 0.5 * (fbb.Min.V + fbb.Max.V)
                        w_pt = face.Evaluate(UV(u_m, v_m))
                        if tf:
                            w_pt = tf.OfPoint(w_pt)
                        n = face.ComputeNormal(UV(u_m, v_m))
                        if tf:
                            n = tf.OfVector(n).Normalize()

                        dot_r = n.DotProduct(r_dir)
                        if abs(dot_r) > 0.7:
                            xl = x_local(w_pt)
                            if xl <= x_l + mm_to_ft(20):
                                left_cands.append((abs(xl - x_l), fref))
                            if xl >= x_r - mm_to_ft(20):
                                right_cands.append((abs(xl - x_r), fref))
                        elif abs(n.Z) > 0.7:
                            if w_pt.Z <= z_b + mm_to_ft(20):
                                bot_cands.append((abs(w_pt.Z - z_b), fref))
                            if w_pt.Z >= z_t - mm_to_ft(20):
                                top_cands.append((abs(w_pt.Z - z_t), fref))
                    except Exception:
                        continue

        if g_elem:
            for obj in g_elem:
                collect_refs(obj, Transform.Identity)
    except Exception:
        pass

    op_ref = Reference(opening)
    ref_l = min(left_cands, key=lambda item: item[0])[1] if left_cands else op_ref
    ref_r = min(right_cands, key=lambda item: item[0])[1] if right_cands else op_ref
    ref_b = min(bot_cands, key=lambda item: item[0])[1] if bot_cands else None
    ref_t = min(top_cands, key=lambda item: item[0])[1] if top_cands else None
    return ref_l, ref_r, ref_b, ref_t


# ==============================================================================
# XỬ LÝ TỪNG SECTION VIEW
# ==============================================================================
def process_section_view(view, ceil_line_id, inner_line_id, outer_line_id, region_type, door_tag_sym, window_tag_sym):
    opening = get_target_opening(view)
    if not opening:
        return False, "Không tìm thấy cửa đi/cửa sổ trong view."

    info = get_opening_outer_contour(opening, view)
    x_min = info["x_min"]
    x_max = info["x_max"]
    x_center = info["x_center"]
    bot_z = info["bot_z"]
    top_z = info["top_z"]
    width_ft = info["width_ft"]
    height_ft = info["height_ft"]
    level = info["level"]
    level_elev = info["level_elev"]

    ceiling_z = get_ceiling_cut_bottom_z(view, top_z, x_min, x_max, x_center)
    if ceiling_z is None:
        ceiling_z = top_z + mm_to_ft(600)

    right_dir = view.RightDirection.Normalize()
    up_dir = view.UpDirection.Normalize()
    view_dir = view.ViewDirection.Normalize()
    origin = view.Origin

    sketch_plane = SketchPlane.Create(doc, Plane.CreateByNormalAndOrigin(view_dir, origin))
    view.SketchPlane = sketch_plane

    def pt_on_view(x_local, z_world):
        z_local = z_world - origin.Z
        return origin + right_dir * x_local + up_dir * z_local

    off_crop_500 = mm_to_ft(CROP_OFFSET_500_MM)
    off_mask_100 = mm_to_ft(MASK_OUTER_OFFSET_100_MM)
    ext_500 = mm_to_ft(CEIL_EXT_500_MM)

    # 1. CROP VIEW: offset 500mm cách trần và level
    crop_x_min = x_min - off_crop_500
    crop_x_max = x_max + off_crop_500
    crop_z_min = min(bot_z - off_crop_500, level_elev - off_crop_500)
    crop_z_max = max(top_z + off_crop_500, ceiling_z + off_crop_500)

    try:
        t_inv = view.CropBox.Transform.Inverse
        p_min_local = t_inv.OfPoint(pt_on_view(crop_x_min, crop_z_min))
        p_max_local = t_inv.OfPoint(pt_on_view(crop_x_max, crop_z_max))

        new_crop = BoundingBoxXYZ()
        new_crop.Transform = view.CropBox.Transform
        new_crop.Min = XYZ(min(p_min_local.X, p_max_local.X), min(p_min_local.Y, p_max_local.Y), view.CropBox.Min.Z)
        new_crop.Max = XYZ(max(p_min_local.X, p_max_local.X), max(p_min_local.Y, p_max_local.Y), view.CropBox.Max.Z)

        view.CropBoxActive = True
        view.CropBoxVisible = False
        view.CropBox = new_crop
    except Exception:
        pass

    # 2. VẼ LINE TRẦN 1TS02-1 KHỚP CAO ĐỘ MODEL TRẦN ĐƯỢC CẮT QUA
    x_ceil_left = x_min - ext_500
    x_ceil_right = x_max + ext_500
    p_ceil_left = pt_on_view(x_ceil_left, ceiling_z)
    p_ceil_right = pt_on_view(x_ceil_right, ceiling_z)
    ceil_detail_line = doc.Create.NewDetailCurve(view, Line.CreateBound(p_ceil_left, p_ceil_right))
    if ceil_line_id != ElementId.InvalidElementId:
        try:
            ceil_detail_line.LineStyle = doc.GetElement(ceil_line_id)
        except Exception:
            pass

    # 3. REGION DÙNG TYPE "白" CÓ SẴN: biên ngoài offset 100mm so với Crop View, biên trong khớp biên dạng cửa
    if region_type:
        try:
            m_x_min = crop_x_min - off_mask_100
            m_x_max = crop_x_max + off_mask_100
            m_z_min = crop_z_min - off_mask_100
            m_z_max = crop_z_max + off_mask_100

            o1 = pt_on_view(m_x_min, m_z_min)
            o2 = pt_on_view(m_x_max, m_z_min)
            o3 = pt_on_view(m_x_max, m_z_max)
            o4 = pt_on_view(m_x_min, m_z_max)
            outer_loop = CurveLoop()
            outer_loop.Append(Line.CreateBound(o1, o2))
            outer_loop.Append(Line.CreateBound(o2, o3))
            outer_loop.Append(Line.CreateBound(o3, o4))
            outer_loop.Append(Line.CreateBound(o4, o1))

            i1 = pt_on_view(x_min, bot_z)
            i2 = pt_on_view(x_min, top_z)
            i3 = pt_on_view(x_max, top_z)
            i4 = pt_on_view(x_max, bot_z)
            inner_loop = CurveLoop()
            inner_loop.Append(Line.CreateBound(i1, i2))
            inner_loop.Append(Line.CreateBound(i2, i3))
            inner_loop.Append(Line.CreateBound(i3, i4))
            inner_loop.Append(Line.CreateBound(i4, i1))

            loops = List[CurveLoop]()
            loops.Add(outer_loop)
            loops.Add(inner_loop)
            mask_region = FilledRegion.Create(doc, region_type.Id, view.Id, loops)

            b_curve_ids = mask_region.GetBoundaryCurveIds()
            for idx, cid in enumerate(b_curve_ids):
                target_style_id = outer_line_id if idx < 4 else inner_line_id
                if target_style_id != ElementId.InvalidElementId:
                    mask_region.SetLineStyleId(cid, target_style_id)
        except Exception:
            pass

    # 4. DIMENSION TRỰC TIẾP VÀO LINE TRẦN 1TS02-1, CỬA & LEVEL
    w_left_x = x_center - 0.5 * width_ft
    w_right_x = x_center + 0.5 * width_ft
    h_bot_z = level_elev + info["sill_height"]
    h_top_z = h_bot_z + height_ft

    ref_w_left, ref_w_right, ref_h_bot, ref_h_top = get_safe_opening_refs(
        opening, view, w_left_x, w_right_x, h_bot_z, h_top_z
    )
    ref_level = get_level_reference_in_view(view, level)
    ref_ceil = ceil_detail_line.GeometryCurve.Reference

    dim_h2_x = x_min - mm_to_ft(350)
    dim_h1_x = x_min - mm_to_ft(650)

    if abs(ft_to_mm(w_right_x - w_left_x)) > 1.0:
        dim_w_z = ceiling_z + mm_to_ft(350)
        dim_w_line = Line.CreateBound(pt_on_view(w_left_x, dim_w_z), pt_on_view(w_right_x, dim_w_z))
        ref_arr_w = ReferenceArray()
        ref_arr_w.Append(ref_w_left)
        ref_arr_w.Append(ref_w_right)
        if ref_arr_w.Size >= 2:
            try:
                doc.Create.NewDimension(view, dim_w_line, ref_arr_w)
            except Exception:
                pass

    if abs(ft_to_mm(ceiling_z - level_elev)) > 1.0:
        dim_h2_line = Line.CreateBound(pt_on_view(dim_h2_x, level_elev), pt_on_view(dim_h2_x, ceiling_z))
        ref_arr_h2 = ReferenceArray()
        if ref_level:
            ref_arr_h2.Append(ref_level)
        if abs(ft_to_mm(info["sill_height"])) > 1.0 and ref_h_bot:
            ref_arr_h2.Append(ref_h_bot)
        if ref_h_top:
            ref_arr_h2.Append(ref_h_top)
        ref_arr_h2.Append(ref_ceil)
        if ref_arr_h2.Size >= 2:
            try:
                doc.Create.NewDimension(view, dim_h2_line, ref_arr_h2)
            except Exception:
                pass

    if ref_level and abs(ft_to_mm(ceiling_z - level_elev)) > 1.0:
        dim_h1_line = Line.CreateBound(pt_on_view(dim_h1_x, level_elev), pt_on_view(dim_h1_x, ceiling_z))
        ref_arr_h1 = ReferenceArray()
        ref_arr_h1.Append(ref_level)
        ref_arr_h1.Append(ref_ceil)
        if ref_arr_h1.Size >= 2:
            try:
                dim_ch = doc.Create.NewDimension(view, dim_h1_line, ref_arr_h1)
                if dim_ch:
                    dim_ch.Prefix = DIM_PREFIX_CH
            except Exception:
                pass

    # 5. CĂN CHỈNH LEVEL: ĐẦU TRÁI CÁCH DIM BÊN TRÁI 700MM, ĐẦU PHẢI BẰNG LINE 1TS02-1
    x_level_left = dim_h1_x - mm_to_ft(LEVEL_LEFT_PAST_DIM_700_MM)
    adjust_level_ends_in_view(view, level, x_level_left, x_ceil_right, pt_on_view)

    # 6. ĐẶT TAG CỬA ĐI / CỬA SỔ
    is_door = (opening.Category.Id.IntegerValue == int(BuiltInCategory.OST_Doors))
    tag_sym = door_tag_sym if is_door else window_tag_sym

    if tag_sym:
        try:
            tag_x = x_min - mm_to_ft(850)
            tag_z = max(h_top_z, ceiling_z) + mm_to_ft(450)
            tag_pt = pt_on_view(tag_x, tag_z)

            IndependentTag.Create(
                doc,
                tag_sym.Id,
                view.Id,
                Reference(opening),
                False,
                TagOrientation.Horizontal,
                tag_pt
            )
        except Exception:
            pass

    return True, "Thành công"


# ==============================================================================
# THỰC THI CHÍNH
# ==============================================================================
sections = get_selected_sections()
if not sections:
    forms.alert(
        "Vui lòng chọn ít nhất một Section View trong Project Browser hoặc chọn Viewport trên Sheet trước khi chạy tool.",
        exitscript=True
    )

ceil_line_id = get_line_style_id(CEILING_LINE_STYLE_NAME)
inner_line_id = get_line_style_id(MASKING_INNER_LINE_STYLE)
outer_line_id = get_line_style_id(MASKING_OUTER_LINE_STYLE)
region_type = get_existing_region_type(FILLED_REGION_TYPE_NAME)
door_tag_sym = get_tag_symbol(BuiltInCategory.OST_DoorTags, DOOR_TAG_FAMILY, DOOR_TAG_TYPE)
window_tag_sym = get_tag_symbol(BuiltInCategory.OST_WindowTags, WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE)

missing = []
if not region_type:
    missing.append("Filled Region Type: {}".format(FILLED_REGION_TYPE_NAME))
if ceil_line_id == ElementId.InvalidElementId:
    missing.append("Line Style: {}".format(CEILING_LINE_STYLE_NAME))
if inner_line_id == ElementId.InvalidElementId:
    missing.append("Line Style: {}".format(MASKING_INNER_LINE_STYLE))
if not door_tag_sym:
    missing.append("Door Tag: {} - {}".format(DOOR_TAG_FAMILY, DOOR_TAG_TYPE))
if not window_tag_sym:
    missing.append("Window Tag: {} - {}".format(WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE))

if missing:
    forms.alert("Cảnh báo thiếu thiết lập trong Project (tool vẫn chạy phần còn lại):\n- " + "\n- ".join(missing))

success_count = 0
errors = []

with revit.Transaction("Auto 2D Section Door/Window"):
    for sec in sections:
        try:
            ok, reason = process_section_view(
                sec, ceil_line_id, inner_line_id, outer_line_id, region_type, door_tag_sym, window_tag_sym
            )
            if ok:
                success_count += 1
            else:
                errors.append("{}: {}".format(sec.Name, reason))
        except Exception as e:
            errors.append("{}: {}".format(sec.Name, str(e)))

summary = "Đã xử lý xong {}/{} Section View.".format(success_count, len(sections))
if errors:
    summary += "\n\nChi tiết lỗi:\n" + "\n".join(errors)
forms.alert(summary)