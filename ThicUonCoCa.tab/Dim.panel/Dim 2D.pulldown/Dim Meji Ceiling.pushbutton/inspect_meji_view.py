# -*- coding: utf-8 -*-
from __future__ import division

import codecs
import math
import os

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Dimension,
    ElementId,
    FamilyInstance,
    FamilyInstanceReferenceType,
    FillPatternElement,
    FilteredElementCollector,
    GeometryInstance,
    HostObjectUtils,
    Line,
    LocationPoint,
    Options,
    PlanarFace,
    Solid,
    XYZ,
)


MM_PER_FOOT = 304.8


def _ft_to_mm(v):
    return float(v) * MM_PER_FOOT


def _id_val(eid):
    if eid is None or eid == ElementId.InvalidElementId:
        return -1
    try:
        return int(eid.Value)
    except AttributeError:
        return int(eid.IntegerValue)


def _safe_text(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)


def _elem_name(elem):
    if elem is None:
        return u"<None>"
    try:
        p = elem.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if p and p.HasValue and p.AsString():
            return _safe_text(p.AsString())
    except Exception:
        pass
    try:
        return _safe_text(elem.Name)
    except Exception:
        return u"<ID {}>".format(_id_val(elem.Id))


def _describe_fill_pattern(doc, pat_id):
    if _id_val(pat_id) <= 0:
        return u"None"
    pe = doc.GetElement(pat_id)
    if not isinstance(pe, FillPatternElement):
        return u"Other({})".format(_id_val(pat_id))
    fp = pe.GetFillPattern()
    if not fp:
        return u"EmptyFillPattern"
    grids = fp.GetFillGrids()
    g_descs = []
    if grids:
        for idx, g in enumerate(grids):
            ang_deg = math.degrees(g.Angle)
            off_mm = _ft_to_mm(g.Offset)
            orig = g.Origin
            g_descs.append(
                u"G{}(ang={:.1f}deg, spacing={:.1f}mm, orig=({:.1f},{:.1f})mm)".format(
                    idx, ang_deg, off_mm, _ft_to_mm(orig.U), _ft_to_mm(orig.V)
                )
            )
    return u"'{}' [Target={}] grids={}".format(
        _safe_text(fp.Name), _safe_text(fp.Target), u", ".join(g_descs)
    )


def _describe_family_refs(doc, fi):
    ref_types = (
        ("CenterLeftRight", FamilyInstanceReferenceType.CenterLeftRight),
        ("CenterFrontBack", FamilyInstanceReferenceType.CenterFrontBack),
        ("Left", FamilyInstanceReferenceType.Left),
        ("Right", FamilyInstanceReferenceType.Right),
        ("Front", FamilyInstanceReferenceType.Front),
        ("Back", FamilyInstanceReferenceType.Back),
        ("StrongReference", FamilyInstanceReferenceType.StrongReference),
        ("WeakReference", FamilyInstanceReferenceType.WeakReference),
    )
    out = []
    for name, rt in ref_types:
        try:
            refs = fi.GetReferences(rt)
            if refs and len(refs) > 0:
                reps = []
                for r in refs:
                    try:
                        reps.append(_safe_text(r.ConvertToStableRepresentation(doc)))
                    except Exception:
                        reps.append(u"<no-rep>")
                out.append(u"{}({}): {}".format(name, len(refs), u"; ".join(reps)))
        except Exception:
            pass
    return out


def run_inspect_meji_view(doc, view, target_family_name, target_type_name, report_path, output=None):
    """Doc toan bo du lieu Tran, Family 4方向 va Dimension mau trong view hien hanh ra file bao cao."""
    lines = []
    right_dir = view.RightDirection
    up_dir = view.UpDirection
    view_dir = view.ViewDirection
    scale = int(view.Scale) if (view.Scale and view.Scale > 0) else 100

    lines.append(u"=== BAO CAO PHAN TICH VIEW MAU DIM MEJI CEILING ===")
    lines.append(u"View Name : {}".format(_safe_text(view.Name)))
    lines.append(u"ViewType  : {} | Scale: 1:{}".format(_safe_text(view.ViewType), scale))
    lines.append(
        u"RightDir  : ({:.4f}, {:.4f}, {:.4f}) | UpDir: ({:.4f}, {:.4f}, {:.4f}) | ViewDir: ({:.4f}, {:.4f}, {:.4f})".format(
            right_dir.X, right_dir.Y, right_dir.Z,
            up_dir.X, up_dir.Y, up_dir.Z,
            view_dir.X, view_dir.Y, view_dir.Z,
        )
    )
    lines.append(
        u"Origin    : ({:.1f}, {:.1f}, {:.1f}) mm".format(
            _ft_to_mm(view.Origin.X), _ft_to_mm(view.Origin.Y), _ft_to_mm(view.Origin.Z)
        )
    )

    # 1. Thu thap toan bo Generic Annotation / 4方向 trong view
    lines.append(u"")
    lines.append(u"--- 1. FAMILY 4方向 (VA GENERIC ANNOTATION) TRONG VIEW ---")
    sym_records = []
    ann_col = (
        FilteredElementCollector(doc, view.Id)
        .OfClass(FamilyInstance)
        .OfCategory(BuiltInCategory.OST_GenericAnnotation)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    for fi in ann_col:
        fam_name = fi.Symbol.Family.Name if (fi.Symbol and fi.Symbol.Family) else u""
        typ_name = _elem_name(fi.Symbol) if fi.Symbol else u""
        is_target = (fam_name == target_family_name and typ_name == target_type_name)
        loc_pt = None
        if isinstance(fi.Location, LocationPoint) and fi.Location.Point is not None:
            loc_pt = fi.Location.Point
        bb = fi.get_BoundingBox(view)
        if loc_pt is None and bb is not None:
            loc_pt = 0.5 * (bb.Min + bb.Max)
        u_mm = _ft_to_mm(loc_pt.DotProduct(right_dir)) if loc_pt else 0.0
        v_mm = _ft_to_mm(loc_pt.DotProduct(up_dir)) if loc_pt else 0.0
        bb_desc = u"None"
        if bb is not None:
            corners = (
                XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
                XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
                XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
                XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
            )
            us = [_ft_to_mm(c.DotProduct(right_dir)) for c in corners]
            vs = [_ft_to_mm(c.DotProduct(up_dir)) for c in corners]
            bb_desc = u"u=[{:.1f}, {:.1f}] (W={:.1f}mm), v=[{:.1f}, {:.1f}] (H={:.1f}mm)".format(
                min(us), max(us), max(us) - min(us), min(vs), max(vs), max(vs) - min(vs)
            )
        tag = u"[TARGET 4方向]" if is_target else u"[OtherAnn]"
        lines.append(
            u"  {} ID={} | Family='{}' | Type='{}' | Center(u,v)=({:.1f}, {:.1f})mm | BBox: {}".format(
                tag, _id_val(fi.Id), _safe_text(fam_name), _safe_text(typ_name), u_mm, v_mm, bb_desc
            )
        )
        if is_target:
            f_refs = _describe_family_refs(doc, fi)
            lines.append(u"      FamilyRefs: {}".format(u" | ".join(f_refs) if f_refs else u"(Khong co)"))
            sym_records.append({
                "id": _id_val(fi.Id),
                "u_mm": u_mm,
                "v_mm": v_mm,
                "elem": fi,
            })

    # 2. Thu thap toan bo Ceiling trong view
    lines.append(u"")
    lines.append(u"--- 2. CAC TRAN (CEILINGS) TRONG VIEW ---")
    ceil_col = (
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    ceil_records = []
    for c in ceil_col:
        cid = _id_val(c.Id)
        ctype = doc.GetElement(c.GetTypeId())
        ctype_name = _elem_name(ctype)

        opt = Options()
        opt.ComputeReferences = True
        opt.IncludeNonVisibleObjects = False
        geom = c.get_Geometry(opt)
        bottom_face = None
        if geom:
            for g in geom:
                if isinstance(g, Solid) and g.Volume > 1e-9:
                    for f in g.Faces:
                        if isinstance(f, PlanarFace) and f.FaceNormal.Z < -0.99:
                            if bottom_face is None or f.Area > bottom_face.Area:
                                bottom_face = f

        face_stable = u"<None>"
        mat_desc = u"<None>"
        bbox_uv_desc = u"<None>"
        loop_count = 0
        u_min_mm = u_max_mm = v_min_mm = v_max_mm = 0.0

        if bottom_face is not None:
            try:
                if bottom_face.Reference:
                    face_stable = _safe_text(bottom_face.Reference.ConvertToStableRepresentation(doc))
            except Exception:
                pass
            if _id_val(bottom_face.MaterialElementId) > 0:
                mat = doc.GetElement(bottom_face.MaterialElementId)
                if mat:
                    mat_desc = u"{} | FG={} | BG={}".format(
                        _safe_text(mat.Name),
                        _describe_fill_pattern(doc, mat.SurfaceForegroundPatternId),
                        _describe_fill_pattern(doc, mat.SurfaceBackgroundPatternId),
                    )
            try:
                cloops = bottom_face.GetEdgesAsCurveLoops()
                loop_count = len(cloops) if cloops else 0
                pts_u, pts_v = [], []
                for cl in cloops:
                    for crv in cl:
                        for pt in crv.Tessellate():
                            pts_u.append(_ft_to_mm(pt.DotProduct(right_dir)))
                            pts_v.append(_ft_to_mm(pt.DotProduct(up_dir)))
                if pts_u:
                    u_min_mm, u_max_mm = min(pts_u), max(pts_u)
                    v_min_mm, v_max_mm = min(pts_v), max(pts_v)
                    bbox_uv_desc = u"u=[{:.1f}, {:.1f}] (W={:.1f}mm), v=[{:.1f}, {:.1f}] (H={:.1f}mm)".format(
                        u_min_mm, u_max_mm, u_max_mm - u_min_mm, v_min_mm, v_max_mm, v_max_mm - v_min_mm
                    )
            except Exception:
                pass

        host_bot_reps = []
        try:
            for r in HostObjectUtils.GetBottomFaces(c):
                if r:
                    host_bot_reps.append(_safe_text(r.ConvertToStableRepresentation(doc)))
        except Exception:
            pass

        lines.append(
            u"  [Ceiling ID={}] Type='{}' | Loops={} | BBox: {}".format(
                cid, ctype_name, loop_count, bbox_uv_desc
            )
        )
        lines.append(u"      Material: {}".format(mat_desc))
        lines.append(u"      FaceRef : {} | HostBottomRefs: {}".format(face_stable, u", ".join(host_bot_reps)))
        ceil_records.append({
            "id": cid,
            "u_min": u_min_mm,
            "u_max": u_max_mm,
            "v_min": v_min_mm,
            "v_max": v_max_mm,
        })

    # 3. Thu thap toan bo Dimension mau trong view
    lines.append(u"")
    lines.append(u"--- 3. TOAN BO DIMENSION MAU TRONG VIEW ---")
    dim_col = (
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Dimensions)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    dim_list = [d for d in dim_col if isinstance(d, Dimension)]
    lines.append(u"Tong so Dimension trong view: {}".format(len(dim_list)))

    for idx, d in enumerate(dim_list):
        did = _id_val(d.Id)
        dtype_name = _elem_name(d.DimensionType) if d.DimensionType else u"<None>"
        curve = d.Curve
        if isinstance(curve, Line):
            ddir = curve.Direction
            if abs(ddir.DotProduct(right_dir)) > 0.98:
                orient = u"H (Ngang)"
                axis_dir = right_dir
                perp_dir = up_dir
            elif abs(ddir.DotProduct(up_dir)) > 0.98:
                orient = u"V (Doc)"
                axis_dir = up_dir
                perp_dir = right_dir
            else:
                orient = u"Angled({:.3f},{:.3f})".format(ddir.X, ddir.Y)
                axis_dir = ddir
                perp_dir = XYZ(-ddir.Y, ddir.X, 0.0)
            perp_mm = _ft_to_mm(curve.Origin.DotProduct(perp_dir))
        else:
            orient = u"NonLinear"
            axis_dir = right_dir
            perp_dir = up_dir
            perp_mm = 0.0

        # Thong tin segments & gia tri
        seg_infos = []
        witness_mm = []
        if d.Segments is not None and not d.Segments.IsEmpty:
            for s_idx, seg in enumerate(d.Segments):
                val_mm = _ft_to_mm(seg.Value) if seg.Value is not None else -1.0
                mid_mm = _ft_to_mm(seg.Origin.DotProduct(axis_dir)) if seg.Origin is not None else 0.0
                if seg.Value is not None and seg.Origin is not None:
                    witness_mm.append(mid_mm - 0.5 * val_mm)
                    witness_mm.append(mid_mm + 0.5 * val_mm)
                extra_txt = []
                for attr in ("ValueOverride", "Prefix", "Suffix", "Above", "Below"):
                    try:
                        v_attr = getattr(seg, attr, None)
                        if v_attr:
                            extra_txt.append(u"{}='{}'".format(attr, _safe_text(v_attr)))
                    except Exception:
                        pass
                seg_infos.append(
                    u"Seg{}={:.1f}mm (mid={:.1f}mm{})".format(
                        s_idx, val_mm, mid_mm, (u", " + u", ".join(extra_txt)) if extra_txt else u""
                    )
                )
        else:
            val_mm = _ft_to_mm(d.Value) if d.Value is not None else -1.0
            mid_mm = _ft_to_mm(d.Origin.DotProduct(axis_dir)) if d.Origin is not None else 0.0
            if d.Value is not None and d.Origin is not None:
                witness_mm.append(mid_mm - 0.5 * val_mm)
                witness_mm.append(mid_mm + 0.5 * val_mm)
            extra_txt = []
            for attr in ("ValueOverride", "Prefix", "Suffix", "Above", "Below"):
                try:
                    v_attr = getattr(d, attr, None)
                    if v_attr:
                        extra_txt.append(u"{}='{}'".format(attr, _safe_text(v_attr)))
                except Exception:
                    pass
            seg_infos.append(
                u"Single={:.1f}mm (mid={:.1f}mm{})".format(
                    val_mm, mid_mm, (u", " + u", ".join(extra_txt)) if extra_txt else u""
                )
            )

        # Sap xep va loai trung witness_mm
        witness_mm.sort()
        uniq_w = []
        for w in witness_mm:
            if not uniq_w or abs(w - uniq_w[-1]) > 0.5:
                uniq_w.append(w)

        leader_val = u"?"
        try:
            lp = d.get_Parameter(BuiltInParameter.DIM_LEADER)
            if lp and lp.HasValue:
                leader_val = _safe_text(lp.AsInteger())
        except Exception:
            pass

        lines.append(
            u"\n  [Dim #{:02d} ID={}] Type='{}' | Orient={} | PerpPos={:.1f}mm | Leader={} | RefCount={}".format(
                idx + 1, did, dtype_name, orient, perp_mm, leader_val,
                d.References.Size if d.References else 0
            )
        )
        lines.append(u"      Segments : {}".format(u" | ".join(seg_infos)))
        lines.append(u"      Witnesses: [{}] mm".format(u", ".join(u"{:.1f}".format(w) for w in uniq_w)))

        # So sanh vi tri duong Dim va Witness voi Family 4方向 gan nhat
        if sym_records and uniq_w:
            dim_mid_axis = 0.5 * (uniq_w[0] + uniq_w[-1])
            best_sym = None
            best_score = 1e18
            for sr in sym_records:
                if orient.startswith(u"H"):
                    sc = abs(sr["v_mm"] - perp_mm) + abs(sr["u_mm"] - dim_mid_axis)
                else:
                    sc = abs(sr["u_mm"] - perp_mm) + abs(sr["v_mm"] - dim_mid_axis)
                if sc < best_score:
                    best_score = sc
                    best_sym = sr
            if best_sym is not None:
                if orient.startswith(u"H"):
                    dv_from_sym = perp_mm - best_sym["v_mm"]
                    rel_w = [w - best_sym["u_mm"] for w in uniq_w]
                    lines.append(
                        u"      Vs 4方向 ID={}: duong Dim lech theo truc doc (Up) = {:+.1f}mm ({:+.2f}mm giay) | Witness - Sym.u = [{}] mm".format(
                            best_sym["id"], dv_from_sym, dv_from_sym / float(scale),
                            u", ".join(u"{:+.1f}".format(rw) for rw in rel_w)
                        )
                    )
                elif orient.startswith(u"V"):
                    du_from_sym = perp_mm - best_sym["u_mm"]
                    rel_w = [w - best_sym["v_mm"] for w in uniq_w]
                    lines.append(
                        u"      Vs 4方向 ID={}: duong Dim lech theo truc ngang (Right) = {:+.1f}mm ({:+.2f}mm giay) | Witness - Sym.v = [{}] mm".format(
                            best_sym["id"], du_from_sym, du_from_sym / float(scale),
                            u", ".join(u"{:+.1f}".format(rw) for rw in rel_w)
                        )
                    )

        # Chi tiet tung Reference trong dim.References
        if d.References is not None:
            for r_idx in range(d.References.Size):
                r = d.References.get_Item(r_idx)
                if r is None:
                    continue
                el = doc.GetElement(r.ElementId)
                cat_name = el.Category.Name if (el and el.Category) else u"?"
                el_cls = el.GetType().Name if el else u"None"
                el_nm = _elem_name(el) if el else u"None"
                try:
                    s_rep = _safe_text(r.ConvertToStableRepresentation(doc))
                except Exception:
                    s_rep = u"<err>"
                lines.append(
                    u"      Ref[{}]: ElemID={} ({} / {} / '{}') | RefType={} | StableRep='{}'".format(
                        r_idx, _id_val(r.ElementId), _safe_text(cat_name), _safe_text(el_cls),
                        el_nm, _safe_text(r.ElementReferenceType), s_rep
                    )
                )

    # Luu file bao cao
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
            output.print_md(u"### Đã xuất báo cáo phân tích view mẫu `{}`".format(_safe_text(view.Name)))
            output.print_md(u"File báo cáo: `{}`".format(report_path))
            output.print_md(u"```text\n" + u"\n".join(lines) + u"\n```")
        except Exception:
            pass

    return report_path
