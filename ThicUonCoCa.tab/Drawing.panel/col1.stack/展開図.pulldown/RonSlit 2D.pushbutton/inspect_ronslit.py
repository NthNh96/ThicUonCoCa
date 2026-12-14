# -*- coding: utf-8 -*-
"""Diagnostic exporter for RonSlit 2D (Shift+Click).
Exports full geometry, sample スリット目地 instances (positions, heights, locks),
Doors/Windows, Curtain Walls + Mullions, Wall Sweeps, Ceilings, and current
engine slot predictions for Sheet 'A17-3' ('展開図 Copy 1 Copy 1') or active Sheet.
"""
from __future__ import division, print_function

import codecs
import json
import os

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Dimension,
    ElementCategoryFilter,
    ElementClassFilter,
    FamilyInstance,
    FilteredElementCollector,
    Line,
    LocationCurve,
    LocationPoint,
    StorageType,
    View,
    ViewSheet,
    ViewType,
    Wall,
    WallKind,
    WallSweep,
    WallSweepType,
    XYZ,
)

from ronslit_engine import (
    _compute_target_slots_for_view,
    _extract_solid_boxes_uvz,
    collect_cat_in_view,
    collect_class_in_view,
    eid_int,
    el_key,
    ft_to_mm,
    get_active_link_contexts,
    get_bb_corners_uv,
    get_el_bb_uv,
    get_el_ctx,
    get_el_doc,
    get_el_host,
    get_el_name,
    get_el_tf,
    get_family_name,
    get_instance_height_ft,
    get_wall_camera_side,
    is_el_hidden_in_view,
    is_slit_detail_instance,
    point_from_uv,
    refresh_link_contexts,
    register_el_ctx,
    to_unicode,
    view_coords,
)


def _r2(val):
    if val is None:
        return None
    return round(float(val), 2)


def _bb_to_dict_mm(view, bb):
    if bb is None:
        return None
    u0, u1, v0, v1, w0, w1 = get_bb_corners_uv(view, bb)
    z0 = point_from_uv(view, 0.0, v0, 0.0).Z
    z1 = point_from_uv(view, 0.0, v1, 0.0).Z
    return {
        "u0": _r2(ft_to_mm(u0)),
        "u1": _r2(ft_to_mm(u1)),
        "z0": _r2(ft_to_mm(z0)),
        "z1": _r2(ft_to_mm(z1)),
        "w0": _r2(ft_to_mm(w0)),
        "w1": _r2(ft_to_mm(w1)),
    }


def _find_target_sheet(doc):
    sheets = list(FilteredElementCollector(doc).OfClass(ViewSheet).ToElements())
    # 1. Tìm đúng sheet A17-3 展開図 Copy 1 Copy 1
    for s in sheets:
        full = u"{} {}".format(to_unicode(s.SheetNumber), to_unicode(s.Name))
        if u"A17-3" in full and u"Copy 1 Copy 1" in full:
            return s, sheets
    # 2. Nếu đang mở Sheet -> dùng Sheet hiện hành
    if isinstance(doc.ActiveView, ViewSheet):
        return doc.ActiveView, sheets
    # 3. Fallback sheet chứa A17-3
    for s in sheets:
        full = u"{} {}".format(to_unicode(s.SheetNumber), to_unicode(s.Name))
        if u"A17-3" in full:
            return s, sheets
    return None, sheets


def export_sample_sheet_report(doc, out_path):
    target_sheet, all_sheets = _find_target_sheet(doc)

    data = {
        "sheet_found": target_sheet is not None,
        "sheet_number": to_unicode(target_sheet.SheetNumber) if target_sheet else u"",
        "sheet_name": to_unicode(target_sheet.Name) if target_sheet else u"",
        "available_a17_sheets": [
            u"{} - {}".format(to_unicode(s.SheetNumber), to_unicode(s.Name))
            for s in all_sheets if u"A17" in to_unicode(s.SheetNumber)
        ],
        "views": [],
    }

    if target_sheet is not None:
        cfilter = ElementCategoryFilter(BuiltInCategory.OST_Constraints)
        sw_filter = ElementClassFilter(WallSweep)

        vp_ids = list(target_sheet.GetAllViewports())
        seen_vids = set()

        for vpid in vp_ids:
            vp = doc.GetElement(vpid)
            if vp is None:
                continue
            view = doc.GetElement(vp.ViewId)
            if view is None or not isinstance(view, View):
                continue
            if view.ViewType not in (ViewType.Elevation, ViewType.Section):
                continue
            vid = eid_int(view.Id)
            if vid in seen_vids:
                continue
            seen_vids.add(vid)

            r_dir = view.RightDirection.Normalize()
            v_dir = view.ViewDirection.Normalize()

            vdata = {
                "view_id": vid,
                "view_name": to_unicode(view.Name),
                "view_type": to_unicode(view.ViewType),
                "scale": int(view.Scale),
                "gen_level": to_unicode(view.GenLevel.Name) if view.GenLevel else u"",
                "gen_level_z_mm": _r2(ft_to_mm(view.GenLevel.Elevation)) if view.GenLevel else None,
                "crop_box": _bb_to_dict_mm(view, view.CropBox) if view.CropBoxActive else None,
                "sample_slits": [],
                "engine_predicted_slots": [],
                "curtain_walls": [],
                "openings": [],
                "wall_sweeps": [],
                "walls": [],
                "ceilings": [],
            }

            # 1. Sample スリット目地 đang có trên View mẫu (vị trí, Hieght, z_top, đối tượng đang Lock)
            for di in (
                FilteredElementCollector(doc, view.Id)
                .OfCategory(BuiltInCategory.OST_DetailComponents)
                .WhereElementIsNotElementType()
                .ToElements()
            ):
                if not is_slit_detail_instance(di):
                    continue
                if eid_int(di.OwnerViewId) != vid:
                    continue
                pt = di.Location.Point if isinstance(di.Location, LocationPoint) else None
                u_mm = z_mm = w_mm = None
                if pt is not None:
                    uu, _, ww = view_coords(view, pt)
                    u_mm = _r2(ft_to_mm(uu))
                    z_mm = _r2(ft_to_mm(pt.Z))
                    w_mm = _r2(ft_to_mm(ww))
                h_ft = get_instance_height_ft(di)
                h_mm = _r2(ft_to_mm(h_ft)) if h_ft is not None else None
                z_top_mm = _r2(z_mm + h_mm) if (z_mm is not None and h_mm is not None) else None

                locks = []
                try:
                    for cid in di.GetDependentElements(cfilter):
                        cel = doc.GetElement(cid)
                        if not isinstance(cel, Dimension):
                            continue
                        is_lck = False
                        try:
                            if cel.NumberOfSegments > 0:
                                is_lck = any(seg.IsLocked for seg in cel.Segments)
                            else:
                                is_lck = bool(cel.IsLocked)
                        except Exception:
                            pass
                        ref_items = []
                        try:
                            for r in cel.References:
                                rel = doc.GetElement(r.ElementId)
                                rcat = to_unicode(rel.Category.Name) if (rel and rel.Category) else u""
                                rfam = get_family_name(rel)
                                rnam = get_el_name(rel)
                                rstable = u""
                                try:
                                    rstable = to_unicode(r.ConvertToStableRepresentation(doc))
                                except Exception:
                                    pass
                                ref_items.append({
                                    "el_id": eid_int(r.ElementId),
                                    "cat": rcat,
                                    "family": rfam,
                                    "name": rnam,
                                    "stable": rstable,
                                })
                        except Exception:
                            pass
                        locks.append({
                            "constraint_id": eid_int(cid),
                            "is_locked": is_lck,
                            "refs": ref_items,
                        })
                except Exception:
                    pass

                vdata["sample_slits"].append({
                    "id": eid_int(di.Id),
                    "family": get_family_name(di),
                    "type": get_el_name(di.Symbol),
                    "u_mm": u_mm,
                    "z_bot_mm": z_mm,
                    "h_mm": h_mm,
                    "z_top_mm": z_top_mm,
                    "w_mm": w_mm,
                    "locks": locks,
                })
            vdata["sample_slits"].sort(key=lambda x: x["u_mm"] if x["u_mm"] is not None else 0.0)

            # 2. Kết quả dự đoán hiện tại của engine để so sánh từng mm (đồng thời khởi tạo Link contexts)
            refresh_link_contexts(doc, view)
            vdata["links_in_view"] = [
                {"id": c["id"], "name": c["name"]}
                for c in get_active_link_contexts()
            ]
            try:
                slots, op_cnt, exc_cnt = _compute_target_slots_for_view(doc, view)
                vdata["engine_summary"] = {
                    "openings_count": op_cnt,
                    "excluded_count": exc_cnt,
                    "slot_count": len(slots),
                }
                for sl in slots:
                    op_ctx = get_el_ctx(sl["opening"])
                    vdata["engine_predicted_slots"].append({
                        "source": u"LINK:{}".format(op_ctx["name"]) if op_ctx else u"HOST",
                        "opening_id": eid_int(sl["opening"].Id),
                        "edge_side": sl["edge_side"],
                        "is_door": sl["is_door"],
                        "u_mm": _r2(ft_to_mm(sl["u_target"])),
                        "z_bot_mm": _r2(ft_to_mm(sl["z_bottom"])),
                        "h_mm": _r2(ft_to_mm(sl["height_ft"])),
                        "z_top_mm": _r2(ft_to_mm(sl["z_top"])),
                        "has_sweep": sl["has_sweep"],
                        "edge_ref_count": len(sl["edge_refs"]),
                    })
            except Exception as ex:
                vdata["engine_error"] = to_unicode(ex)

            # 3. Walls (Basic + Curtain, Host + Link) và Mullions
            walls = collect_cat_in_view(doc, view, BuiltInCategory.OST_Walls, use_outline=True)
            for w in walls:
                if not isinstance(w, Wall) or is_el_hidden_in_view(doc, view, w):
                    continue
                w_ctx = get_el_ctx(w)
                w_doc = get_el_doc(doc, w)
                wt = w.WallType
                wkind = to_unicode(wt.Kind) if wt else u""
                wname = get_el_name(wt) if wt else get_el_name(w)
                dot_r = None
                if isinstance(w.Location, LocationCurve) and isinstance(w.Location.Curve, Line):
                    wdir = get_el_tf(w).OfVector(w.Location.Curve.Direction).Normalize()
                    dot_r = round(abs(wdir.DotProduct(r_dir)), 3)
                cam_side = get_wall_camera_side(w, view)
                wuvw = get_el_bb_uv(view, w, prefer_view=False)
                wbb = (
                    {
                        "u0": _r2(ft_to_mm(wuvw[0])),
                        "u1": _r2(ft_to_mm(wuvw[1])),
                        "z0": _r2(ft_to_mm(point_from_uv(view, 0.0, wuvw[2], 0.0).Z)),
                        "z1": _r2(ft_to_mm(point_from_uv(view, 0.0, wuvw[3], 0.0).Z)),
                        "w0": _r2(ft_to_mm(wuvw[4])),
                        "w1": _r2(ft_to_mm(wuvw[5])),
                    }
                    if wuvw is not None else None
                )

                int_sweeps = []
                try:
                    cs = wt.GetCompoundStructure() if wt else None
                    if cs:
                        for si in cs.GetWallSweepsInfo(WallSweepType.Sweep):
                            int_sweeps.append({
                                "side": to_unicode(si.WallSide),
                                "dist_mm": _r2(ft_to_mm(si.Distance)),
                                "from": to_unicode(si.DistanceMeasuredFrom),
                                "profile_id": eid_int(si.ProfileId),
                            })
                except Exception:
                    pass

                vdata["walls"].append({
                    "source": u"LINK:{}".format(w_ctx["name"]) if w_ctx else u"HOST",
                    "id": eid_int(w.Id),
                    "kind": wkind,
                    "type_name": wname,
                    "dot_r": dot_r,
                    "camera_side": to_unicode(cam_side) if cam_side is not None else u"None",
                    "bb": wbb,
                    "integral_sweeps": int_sweeps,
                })

                is_cw = False
                try:
                    if w.CurtainGrid is not None or (wt and wt.Kind == WallKind.Curtain):
                        is_cw = True
                except Exception:
                    pass

                if is_cw:
                    mullions = []
                    if w.CurtainGrid is not None:
                        for mid in w.CurtainGrid.GetMullionIds():
                            m = w_doc.GetElement(mid)
                            if m is None:
                                continue
                            register_el_ctx(m, w_ctx)
                            if is_el_hidden_in_view(doc, view, m):
                                continue
                            mboxes = _extract_solid_boxes_uvz(view, m)
                            if mboxes:
                                mu0 = min(b[0] for b in mboxes)
                                mu1 = max(b[1] for b in mboxes)
                                mz0 = min(b[2] for b in mboxes)
                                mz1 = max(b[3] for b in mboxes)
                                mw0 = min(b[4] for b in mboxes)
                                mw1 = max(b[5] for b in mboxes)
                                mbb_d = {
                                    "u0": _r2(ft_to_mm(mu0)),
                                    "u1": _r2(ft_to_mm(mu1)),
                                    "z0": _r2(ft_to_mm(mz0)),
                                    "z1": _r2(ft_to_mm(mz1)),
                                    "w0": _r2(ft_to_mm(mw0)),
                                    "w1": _r2(ft_to_mm(mw1)),
                                }
                            else:
                                muvw = get_el_bb_uv(view, m, prefer_view=True)
                                mbb_d = (
                                    {
                                        "u0": _r2(ft_to_mm(muvw[0])),
                                        "u1": _r2(ft_to_mm(muvw[1])),
                                        "z0": _r2(ft_to_mm(point_from_uv(view, 0.0, muvw[2], 0.0).Z)),
                                        "z1": _r2(ft_to_mm(point_from_uv(view, 0.0, muvw[3], 0.0).Z)),
                                        "w0": _r2(ft_to_mm(muvw[4])),
                                        "w1": _r2(ft_to_mm(muvw[5])),
                                    }
                                    if muvw is not None else None
                                )
                            mullions.append({
                                "id": eid_int(mid),
                                "name": get_el_name(m),
                                "is_vertical": (
                                    (mbb_d["z1"] - mbb_d["z0"]) > (mbb_d["u1"] - mbb_d["u0"])
                                    if mbb_d else None
                                ),
                                "bb": mbb_d,
                            })
                    valid_m = [m for m in mullions if m["bb"] is not None]
                    cw_m_u0 = min(m["bb"]["u0"] for m in valid_m) if valid_m else None
                    cw_m_u1 = max(m["bb"]["u1"] for m in valid_m) if valid_m else None
                    cw_m_z0 = min(m["bb"]["z0"] for m in valid_m) if valid_m else None
                    cw_m_z1 = max(m["bb"]["z1"] for m in valid_m) if valid_m else None
                    vdata["curtain_walls"].append({
                        "source": u"LINK:{}".format(w_ctx["name"]) if w_ctx else u"HOST",
                        "id": eid_int(w.Id),
                        "type_name": wname,
                        "dot_r": dot_r,
                        "camera_side": to_unicode(cam_side) if cam_side is not None else u"None",
                        "bb": wbb,
                        "mullion_count": len(mullions),
                        "mullion_outer_u0_mm": cw_m_u0,
                        "mullion_outer_u1_mm": cw_m_u1,
                        "mullion_z0_mm": cw_m_z0,
                        "mullion_z1_mm": cw_m_z1,
                        "mullions": mullions,
                    })

            # 4. Doors & Windows (Host + Link)
            for bic in (BuiltInCategory.OST_Doors, BuiltInCategory.OST_Windows):
                for op in collect_cat_in_view(doc, view, bic, use_outline=True):
                    if not isinstance(op, FamilyInstance) or is_el_hidden_in_view(doc, view, op):
                        continue
                    if getattr(op, "SuperComponent", None) is not None:
                        continue
                    op_ctx = get_el_ctx(op)
                    host = get_el_host(op)
                    h_kind = to_unicode(host.WallType.Kind) if (isinstance(host, Wall) and host.WallType) else u""
                    h_name = get_el_name(host.WallType) if (isinstance(host, Wall) and host.WallType) else u""
                    sboxes = _extract_solid_boxes_uvz(view, op)
                    if sboxes:
                        box_d = {
                            "u0": _r2(ft_to_mm(min(b[0] for b in sboxes))),
                            "u1": _r2(ft_to_mm(max(b[1] for b in sboxes))),
                            "z0": _r2(ft_to_mm(min(b[2] for b in sboxes))),
                            "z1": _r2(ft_to_mm(max(b[3] for b in sboxes))),
                            "w0": _r2(ft_to_mm(min(b[4] for b in sboxes))),
                            "w1": _r2(ft_to_mm(max(b[5] for b in sboxes))),
                        }
                    else:
                        ouvw = get_el_bb_uv(view, op, prefer_view=True)
                        box_d = (
                            {
                                "u0": _r2(ft_to_mm(ouvw[0])),
                                "u1": _r2(ft_to_mm(ouvw[1])),
                                "z0": _r2(ft_to_mm(point_from_uv(view, 0.0, ouvw[2], 0.0).Z)),
                                "z1": _r2(ft_to_mm(point_from_uv(view, 0.0, ouvw[3], 0.0).Z)),
                                "w0": _r2(ft_to_mm(ouvw[4])),
                                "w1": _r2(ft_to_mm(ouvw[5])),
                            }
                            if ouvw is not None else None
                        )
                    vdata["openings"].append({
                        "source": u"LINK:{}".format(op_ctx["name"]) if op_ctx else u"HOST",
                        "id": eid_int(op.Id),
                        "cat": to_unicode(op.Category.Name) if op.Category else u"",
                        "family": get_family_name(op),
                        "type": get_el_name(op.Symbol),
                        "host_id": eid_int(host.Id) if host else -1,
                        "host_kind": h_kind,
                        "host_type": h_name,
                        "box": box_d,
                    })

            # 5. Wall Sweeps (Host + Link)
            sw_map = {}
            for sw in collect_class_in_view(doc, view, WallSweep, use_outline=True, check_bic=BuiltInCategory.OST_Cornices):
                sw_map[el_key(sw)] = sw
            for w in walls:
                if isinstance(w, Wall):
                    w_ctx = get_el_ctx(w)
                    w_doc = get_el_doc(doc, w)
                    try:
                        for sid in w.GetDependentElements(sw_filter):
                            el = w_doc.GetElement(sid)
                            if isinstance(el, WallSweep):
                                register_el_ctx(el, w_ctx)
                                sk = el_key(el)
                                if sk not in sw_map:
                                    sw_map[sk] = el
                    except Exception:
                        pass

            for sw in sw_map.values():
                sw_ctx = get_el_ctx(sw)
                sw_doc = get_el_doc(doc, sw)
                info = None
                try:
                    info = sw.GetWallSweepInfo()
                except Exception:
                    pass
                host_infos = []
                try:
                    for hid in sw.GetHostIds():
                        hw = sw_doc.GetElement(hid)
                        if isinstance(hw, Wall):
                            register_el_ctx(hw, sw_ctx)
                            h_dot_r = None
                            if isinstance(hw.Location, LocationCurve) and isinstance(hw.Location.Curve, Line):
                                hdir = get_el_tf(hw).OfVector(hw.Location.Curve.Direction).Normalize()
                                h_dot_r = round(abs(hdir.DotProduct(r_dir)), 3)
                            host_infos.append({
                                "wall_id": eid_int(hid),
                                "wall_type": get_el_name(hw.WallType) if hw.WallType else get_el_name(hw),
                                "dot_r": h_dot_r,
                                "camera_side": to_unicode(get_wall_camera_side(hw, view)),
                            })
                        else:
                            host_infos.append({"wall_id": eid_int(hid)})
                except Exception:
                    pass

                sboxes = _extract_solid_boxes_uvz(view, sw)
                sboxes_mm = [
                    {
                        "u0": _r2(ft_to_mm(b[0])),
                        "u1": _r2(ft_to_mm(b[1])),
                        "z0": _r2(ft_to_mm(b[2])),
                        "z1": _r2(ft_to_mm(b[3])),
                        "w0": _r2(ft_to_mm(b[4])),
                        "w1": _r2(ft_to_mm(b[5])),
                    }
                    for b in sboxes
                ]
                vdata["wall_sweeps"].append({
                    "source": u"LINK:{}".format(sw_ctx["name"]) if sw_ctx else u"HOST",
                    "id": eid_int(sw.Id),
                    "name": get_el_name(sw),
                    "hidden": bool(is_el_hidden_in_view(doc, view, sw)),
                    "sweep_type": to_unicode(info.WallSweepType) if info else u"",
                    "is_vertical": bool(info.IsVertical) if info else None,
                    "wall_side": to_unicode(info.WallSide) if info else u"",
                    "distance_mm": _r2(ft_to_mm(info.Distance)) if info else None,
                    "hosts": host_infos,
                    "solid_boxes": sboxes_mm,
                })

            # 6. Ceilings (Host + Link)
            for c in collect_cat_in_view(doc, view, BuiltInCategory.OST_Ceilings, use_outline=True):
                if is_el_hidden_in_view(doc, view, c):
                    continue
                c_ctx = get_el_ctx(c)
                cuvw = get_el_bb_uv(view, c, prefer_view=False)
                cbb = (
                    {
                        "u0": _r2(ft_to_mm(cuvw[0])),
                        "u1": _r2(ft_to_mm(cuvw[1])),
                        "z0": _r2(ft_to_mm(point_from_uv(view, 0.0, cuvw[2], 0.0).Z)),
                        "z1": _r2(ft_to_mm(point_from_uv(view, 0.0, cuvw[3], 0.0).Z)),
                        "w0": _r2(ft_to_mm(cuvw[4])),
                        "w1": _r2(ft_to_mm(cuvw[5])),
                    }
                    if cuvw is not None else None
                )
                vdata["ceilings"].append({
                    "source": u"LINK:{}".format(c_ctx["name"]) if c_ctx else u"HOST",
                    "id": eid_int(c.Id),
                    "name": get_el_name(c),
                    "bb": cbb,
                })

            data["views"].append(vdata)

    parent = os.path.dirname(out_path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with codecs.open(out_path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)

    return out_path, data
