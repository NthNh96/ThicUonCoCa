# -*- coding: utf-8 -*-
"""In-place Ceiling/Floor Sketch updater (SketchEditScope), ExtensibleStorage
Room-linking, and geometric auto-matching for pre-drawn elements (Revit 2024).

Editing an existing Ceiling/Floor via SketchEditScope preserves its ElementId
and horizontal face references, keeping Spot Elevations, Ceiling/Floor Tags,
and Ceiling Height Dimensions in all sections/elevations/other views intact.
"""
from __future__ import division, print_function

from System import Guid, String
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    Arc,
    BuiltInCategory,
    BuiltInParameter,
    Ceiling,
    CeilingType,
    ElementId,
    FailureProcessingResult,
    FailureSeverity,
    FilteredElementCollector,
    Floor,
    FloorType,
    IFailuresPreprocessor,
    Line,
    ModelCurve,
    Options,
    PlanarFace,
    SketchEditScope,
    Solid,
    SubTransaction,
    Transaction,
    TransactionGroup,
    ViewDetailLevel,
    XYZ,
)
from Autodesk.Revit.DB.ExtensibleStorage import (
    AccessLevel,
    Entity,
    Schema,
    SchemaBuilder,
)

from boundary_engine import (
    EXCLUDED_CEILING_TYPE_NAMES,
    EXCLUDED_FLOOR_TYPE_NAMES,
    _SQFT_TO_SQM,
    curveloop_to_xy,
    cycle_area,
    drop_collinear,
    feet_to_mm,
    get_id_val,
    get_room_center_xy,
    get_type_name,
    loops_almost_equal,
    mm_to_feet,
    point_in_region,
    poly_bbox,
)


# ---------------------------------------------------------------------------
# ExtensibleStorage Schema for Room <-> Ceiling/Floor linking
# ---------------------------------------------------------------------------

_SCHEMA_GUID = Guid("A7E4C92B-3F18-4D6A-9B51-2C8E6F40D119")
_SCHEMA_NAME = "ThicUonCoCa_AutoFinishLink"
_FIELD_ROOM_UIDS = "RoomUniqueIds"
_FIELD_ROOM_LABELS = "RoomLabels"
_FIELD_ELEM_KIND = "ElemKind"
_FIELD_BOUNDARY_MODE = "BoundaryMode"

KIND_CEILING = u"Ceiling"
KIND_FLOOR = u"Floor"


def _get_or_create_schema():
    schema = Schema.Lookup(_SCHEMA_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_SCHEMA_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_SCHEMA_NAME)
    sb.AddSimpleField(_FIELD_ROOM_UIDS, String)
    sb.AddSimpleField(_FIELD_ROOM_LABELS, String)
    sb.AddSimpleField(_FIELD_ELEM_KIND, String)
    sb.AddSimpleField(_FIELD_BOUNDARY_MODE, String)
    return sb.Finish()


def read_link_data(elem):
    """Return dict {'room_uids': [...], 'labels': ..., 'kind': ..., 'mode': ...} or None."""
    try:
        schema = Schema.Lookup(_SCHEMA_GUID)
        if schema is None:
            return None
        entity = elem.GetEntity(schema)
        if not entity.IsValid():
            return None
        raw_uids = entity.Get[String](_FIELD_ROOM_UIDS)
        raw_labels = entity.Get[String](_FIELD_ROOM_LABELS)
        raw_kind = entity.Get[String](_FIELD_ELEM_KIND)
        raw_mode = entity.Get[String](_FIELD_BOUNDARY_MODE)
        uids = [u.strip() for u in (raw_uids or u"").split(u",") if u.strip()]
        if not uids:
            return None
        return {
            "room_uids": uids,
            "labels": raw_labels or u"",
            "kind": raw_kind or u"",
            "mode": raw_mode or u"",
        }
    except Exception:
        return None


def write_link_data(elem, region, elem_kind, mode):
    """Persist Room UniqueId(s) onto Ceiling/Floor via ExtensibleStorage."""
    try:
        schema = _get_or_create_schema()
        entity = Entity(schema)
        entity.Set[String](_FIELD_ROOM_UIDS, String(u",".join(region.room_unique_ids)))
        entity.Set[String](_FIELD_ROOM_LABELS, String(region.label))
        entity.Set[String](_FIELD_ELEM_KIND, String(elem_kind))
        entity.Set[String](_FIELD_BOUNDARY_MODE, String(mode or u""))
        elem.SetEntity(entity)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Type collectors & parameter helpers
# ---------------------------------------------------------------------------

def get_ceiling_types(doc):
    result = {}
    excluded_low = set(n.lower() for n in EXCLUDED_CEILING_TYPE_NAMES)
    for idx, ct in enumerate(FilteredElementCollector(doc).OfClass(CeilingType)):
        name = get_type_name(ct, u"CeilingType_{}".format(idx))
        if name.strip().lower() in excluded_low:
            continue
        result[name] = ct
    return dict(sorted(result.items(), key=lambda x: x[0].lower()))


def get_floor_types(doc):
    result = {}
    excluded_low = set(n.lower() for n in EXCLUDED_FLOOR_TYPE_NAMES)
    for idx, ft in enumerate(FilteredElementCollector(doc).OfClass(FloorType)):
        name = get_type_name(ft, u"FloorType_{}".format(idx))
        if name.strip().lower() in excluded_low:
            continue
        result[name] = ft
    return dict(sorted(result.items(), key=lambda x: x[0].lower()))


def get_element_type_name(doc, elem):
    try:
        t = doc.GetElement(elem.GetTypeId())
        if t is not None:
            return get_type_name(t, u"")
    except Exception:
        pass
    return u""


def get_height_offset_ft(elem, elem_kind):
    if elem_kind == KIND_CEILING:
        param_names = ("CEILING_HEIGHTABOVELEVEL_PARAM", "ALL_MODEL_INSTANCE_LEVEL_OFFSET")
    else:
        param_names = ("FLOOR_HEIGHTABOVELEVEL_PARAM",)
    for pname in param_names:
        bip = getattr(BuiltInParameter, pname, None)
        if bip:
            p = elem.get_Parameter(bip)
            if p is not None:
                try:
                    return float(p.AsDouble())
                except Exception:
                    pass
    return 0.0


def set_height_offset_ft(elem, offset_ft, elem_kind):
    if elem_kind == KIND_CEILING:
        param_names = ("CEILING_HEIGHTABOVELEVEL_PARAM", "ALL_MODEL_INSTANCE_LEVEL_OFFSET")
    else:
        param_names = ("FLOOR_HEIGHTABOVELEVEL_PARAM",)
    for pname in param_names:
        bip = getattr(BuiltInParameter, pname, None)
        if bip:
            p = elem.get_Parameter(bip)
            if p and not p.IsReadOnly:
                p.Set(float(offset_ft))
                return True
    return False


def _is_structural_floor(elem):
    try:
        p = elem.get_Parameter(BuiltInParameter.FLOOR_PARAM_IS_STRUCTURAL)
        if p is not None and p.AsInteger() == 1:
            return True
    except Exception:
        pass
    return False


def _clear_comment(elem):
    try:
        p = elem.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p and not p.IsReadOnly and (p.AsString() or u""):
            p.Set(u"")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Existing Ceiling / Floor Sketch Polygon Extraction & Auto-Matching
# ---------------------------------------------------------------------------

def get_element_sketch_polys(doc, elem):
    """Return (outer_pts, hole_pts_list) of a Ceiling or Floor from its Sketch Profile."""
    poly_items = []
    try:
        sketch_id = getattr(elem, "SketchId", None)
        if sketch_id is not None and sketch_id != ElementId.InvalidElementId:
            sketch = doc.GetElement(sketch_id)
            if sketch is not None and sketch.Profile is not None:
                for curve_arr in sketch.Profile:
                    pts = curveloop_to_xy(curve_arr)
                    pts = drop_collinear(pts)
                    if len(pts) >= 3:
                        a = abs(cycle_area(pts))
                        if a > 1e-6:
                            poly_items.append((a, pts))
    except Exception:
        poly_items = []

    if not poly_items:
        try:
            opt = Options()
            opt.DetailLevel = ViewDetailLevel.Coarse
            opt.ComputeReferences = False
            geom = elem.get_Geometry(opt)
            if geom is not None:
                for g in geom:
                    if not isinstance(g, Solid) or g.Volume <= 0:
                        continue
                    for f in g.Faces:
                        if not isinstance(f, PlanarFace):
                            continue
                        if abs(f.FaceNormal.Z) < 0.999:
                            continue
                        for lp in f.GetEdgesAsCurveLoops():
                            pts = drop_collinear(curveloop_to_xy(lp))
                            if len(pts) >= 3:
                                a = abs(cycle_area(pts))
                                if a > 1e-6:
                                    poly_items.append((a, pts))
                        if poly_items:
                            break
                    if poly_items:
                        break
        except Exception:
            pass

    if not poly_items:
        return None, []

    poly_items.sort(key=lambda x: -x[0])
    outer = poly_items[0][1]
    holes = [p for _, p in poly_items[1:]]
    return outer, holes


def _estimate_overlap_area(outer_a, holes_a, outer_b, holes_b, grid_n=12):
    """Fast 2D Monte-Carlo / uniform grid overlap area estimate (in sq.ft)."""
    bb_a = poly_bbox(outer_a)
    bb_b = poly_bbox(outer_b)
    x0 = max(bb_a[0], bb_b[0])
    y0 = max(bb_a[1], bb_b[1])
    x1 = min(bb_a[2], bb_b[2])
    y1 = min(bb_a[3], bb_b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0

    dx = (x1 - x0) / float(grid_n)
    dy = (y1 - y0) / float(grid_n)
    hits = 0
    for ix in range(grid_n):
        px = x0 + (ix + 0.5) * dx
        for iy in range(grid_n):
            py = y0 + (iy + 0.5) * dy
            pt = (px, py)
            if point_in_region(pt, outer_a, holes_a) and point_in_region(pt, outer_b, holes_b):
                hits += 1
    return (hits / float(grid_n * grid_n)) * ((x1 - x0) * (y1 - y0))


def collect_existing_finish_elements(doc, level_ids, elem_kind):
    """Collect candidate existing finish Ceilings or non-structural Floors on target levels."""
    cls = Ceiling if elem_kind == KIND_CEILING else Floor
    excluded_low = set(
        n.lower() for n in (
            EXCLUDED_CEILING_TYPE_NAMES if elem_kind == KIND_CEILING else EXCLUDED_FLOOR_TYPE_NAMES
        )
    )
    level_val_set = set(get_id_val(lid) for lid in level_ids)

    items = []
    for elem in FilteredElementCollector(doc).OfClass(cls).WhereElementIsNotElementType():
        try:
            if get_id_val(elem.LevelId) not in level_val_set:
                continue
        except Exception:
            continue

        if elem_kind == KIND_FLOOR and _is_structural_floor(elem):
            continue

        tname = get_element_type_name(doc, elem)
        link = read_link_data(elem)
        # Skip excluded structural/dummy types UNLESS explicitly linked by our tool
        if link is None and tname.strip().lower() in excluded_low:
            continue

        outer, holes = get_element_sketch_polys(doc, elem)
        if outer is None:
            continue

        area = abs(cycle_area(outer)) - sum(abs(cycle_area(h)) for h in holes)
        items.append({
            "elem": elem,
            "id_val": get_id_val(elem.Id),
            "level_val": get_id_val(elem.LevelId),
            "type_name": tname,
            "offset_mm": round(feet_to_mm(get_height_offset_ft(elem, elem_kind)), 1),
            "outer": outer,
            "holes": holes,
            "all_polys": [outer] + list(holes),
            "area_sqft": max(area, 1e-6),
            "area_m2": max(area, 1e-6) * _SQFT_TO_SQM,
            "link": link,
        })
    return items


def match_regions_to_existing(doc, regions, elem_kind):
    """Match each RoomRegion to an existing Ceiling/Floor on the same Level.

    Priority 1: Exact ExtensibleStorage RoomUniqueId match.
    Priority 2: Geometric overlap / room-center containment for pre-drawn elements
                (rejecting giant multi-room slabs or unrelated elements).
    Returns dict: region_index -> {
        'elem': Element or None,
        'info': item_dict or None,
        'match_type': 'linked' | 'geom' | 'new',
        'needs_sketch_update': bool,
    }
    """
    level_ids = set(r.level_id for r in regions)
    candidates = collect_existing_finish_elements(doc, level_ids, elem_kind)

    results = {}
    claimed_elem_ids = set()

    # Pass 1: ExtensibleStorage RoomUniqueId match (collect ALL linked layers per region)
    for idx, reg in enumerate(regions):
        reg_uid_set = set(reg.room_unique_ids)
        reg_lvl_val = get_id_val(reg.level_id)
        linked_matches = []
        for item in candidates:
            if item["id_val"] in claimed_elem_ids:
                continue
            if item["level_val"] != reg_lvl_val:
                continue
            link = item["link"]
            if link is None:
                continue
            if link.get("kind") and link.get("kind") != elem_kind:
                continue
            overlap_uids = reg_uid_set.intersection(set(link["room_uids"]))
            if overlap_uids:
                linked_matches.append((len(overlap_uids), item))
        if linked_matches:
            linked_matches.sort(key=lambda x: (-x[0], -x[1]["offset_mm"], x[1]["id_val"]))
            all_m = []
            for _, it in linked_matches:
                claimed_elem_ids.add(it["id_val"])
                nu = not loops_almost_equal(it["all_polys"], reg.all_polys, tol_mm=2.0)
                all_m.append({
                    "elem": it["elem"],
                    "info": it,
                    "needs_sketch_update": nu,
                })
            primary = all_m[0]
            any_needs_upd = any(m["needs_sketch_update"] for m in all_m)
            results[idx] = {
                "elem": primary["elem"],
                "info": primary["info"],
                "match_type": u"linked",
                "needs_sketch_update": any_needs_upd,
                "all_matches": all_m,
            }

    # Pass 2: Geometric match for pre-drawn (unlinked) elements
    for idx, reg in enumerate(regions):
        if idx in results:
            continue
        reg_lvl_val = get_id_val(reg.level_id)
        room_centers = [get_room_center_xy(r) for r in reg.rooms]
        room_centers = [c for c in room_centers if c is not None]

        best_item = None
        best_iou = 0.0
        for item in candidates:
            if item["id_val"] in claimed_elem_ids:
                continue
            if item["level_val"] != reg_lvl_val:
                continue
            # Do not steal an element explicitly linked to another existing room
            if item["link"] is not None:
                continue

            overlap = _estimate_overlap_area(
                reg.outer_pts, reg.holes, item["outer"], item["holes"]
            )
            if overlap <= 1e-4:
                continue

            ratio_reg = overlap / max(reg.area_sqft, 1e-6)
            ratio_item = overlap / max(item["area_sqft"], 1e-6)
            center_inside = any(
                point_in_region(c, item["outer"], item["holes"]) for c in room_centers
            )

            # Reject giant slabs spanning many rooms (ratio_item very low)
            if ratio_item < 0.35:
                continue
            if not center_inside and ratio_reg < 0.35:
                continue

            union_area = max(reg.area_sqft + item["area_sqft"] - overlap, 1e-6)
            iou = overlap / union_area
            if center_inside:
                iou += 0.15
            if iou > best_iou:
                best_iou = iou
                best_item = item

        if best_item is not None:
            claimed_elem_ids.add(best_item["id_val"])
            needs_upd = not loops_almost_equal(best_item["all_polys"], reg.all_polys, tol_mm=2.0)
            results[idx] = {
                "elem": best_item["elem"],
                "info": best_item,
                "match_type": u"geom",
                "needs_sketch_update": needs_upd,
                "all_matches": [{
                    "elem": best_item["elem"],
                    "info": best_item,
                    "needs_sketch_update": needs_upd,
                }],
            }
        else:
            results[idx] = {
                "elem": None,
                "info": None,
                "match_type": u"new",
                "needs_sketch_update": True,
                "all_matches": [],
            }

    return results


# ---------------------------------------------------------------------------
# SketchEditScope In-Place Updater (Preserves ElementId, Tags, Spot Elev, Dims)
# ---------------------------------------------------------------------------

class SketchFailuresPreprocessor(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for msg in failuresAccessor.GetFailureMessages():
                if msg.GetSeverity() == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(msg)
        except Exception:
            pass
        return FailureProcessingResult.Continue


def _is_slope_arrow(model_curve):
    try:
        p = model_curve.get_Parameter(BuiltInParameter.SPECIFY_SLOPE_OR_OFFSET)
        if p is not None:
            return True
    except Exception:
        pass
    try:
        p2 = model_curve.get_Parameter(BuiltInParameter.SLOPE_ARROW_LEVEL_START)
        if p2 is not None:
            return True
    except Exception:
        pass
    return False


def _project_point_to_plane(pt, plane):
    n = plane.Normal
    o = plane.Origin
    if abs(n.Z) > 1e-6:
        z = o.Z - (n.X * (pt.X - o.X) + n.Y * (pt.Y - o.Y)) / n.Z
        return XYZ(pt.X, pt.Y, z)
    diff = pt - o
    dist = diff.DotProduct(n)
    return pt - n.Multiply(dist)


def _project_curve_to_plane(curve, plane):
    if isinstance(curve, Line):
        p0 = _project_point_to_plane(curve.GetEndPoint(0), plane)
        p1 = _project_point_to_plane(curve.GetEndPoint(1), plane)
        return Line.CreateBound(p0, p1)
    if isinstance(curve, Arc):
        p0 = _project_point_to_plane(curve.GetEndPoint(0), plane)
        p1 = _project_point_to_plane(curve.GetEndPoint(1), plane)
        pm = _project_point_to_plane(curve.Evaluate(0.5, True), plane)
        return Arc.Create(p0, p1, pm)
    p0 = _project_point_to_plane(curve.GetEndPoint(0), plane)
    p1 = _project_point_to_plane(curve.GetEndPoint(1), plane)
    return Line.CreateBound(p0, p1)


def update_element_sketch_in_place(doc, elem, new_curve_loops):
    """Edit Ceiling or Floor Sketch IN-PLACE using Revit SketchEditScope.

    MUST be called outside any open Transaction (may be inside a TransactionGroup).
    Keeps ElementId, Spot Elevations, Tags, and Ceiling Height Dimensions intact.
    """
    sketch_id = getattr(elem, "SketchId", None)
    if sketch_id is None or sketch_id == ElementId.InvalidElementId:
        raise Exception(u"Đối tượng không có SketchId để chỉnh sửa trực tiếp.")

    sketch = doc.GetElement(sketch_id)
    if sketch is None or sketch.SketchPlane is None:
        raise Exception(u"Không lấy được SketchPlane của đối tượng.")

    sketch_plane = sketch.SketchPlane
    plane = sketch_plane.GetPlane()

    scope = SketchEditScope(doc, u"Cập nhật biên dạng Trần/Sàn giữ nguyên Tag & Dim")
    scope.Start(sketch_id)
    try:
        t = Transaction(doc, u"Sửa đường bao Sketch")
        t.Start()
        try:
            old_ids = List[ElementId]()
            for eid in sketch.GetAllElements():
                e = doc.GetElement(eid)
                if not isinstance(e, ModelCurve):
                    continue
                if e.Category is None:
                    continue
                if get_id_val(e.Category.Id) != int(BuiltInCategory.OST_SketchLines):
                    continue
                if _is_slope_arrow(e):
                    continue
                old_ids.Add(eid)

            if old_ids.Count > 0:
                doc.Delete(old_ids)

            for loop in new_curve_loops:
                for curve in loop:
                    proj = _project_curve_to_plane(curve, plane)
                    doc.Create.NewModelCurve(proj, sketch_plane)

            t.Commit()
        except Exception:
            if t.HasStarted():
                t.RollBack()
            raise

        scope.Commit(SketchFailuresPreprocessor())
    except Exception:
        try:
            if scope.IsActive:
                scope.Cancel()
        except Exception:
            pass
        raise


# ---------------------------------------------------------------------------
# Batch Create + In-Place Update Orchestrator (Single Undo via TransactionGroup)
# ---------------------------------------------------------------------------

def execute_finish_tasks(doc, tasks, mode):
    """Execute create & in-place update tasks inside a single TransactionGroup.

    Each task dict:
      - 'kind': KIND_CEILING or KIND_FLOOR
      - 'region': RoomRegion
      - 'existing_elem': Element or None
      - 'needs_sketch_update': bool
      - 'type_id': ElementId (or None to keep existing type)
      - 'offset_mm': float (or None to keep existing offset)
      - 'in_place_update': bool (True -> SketchEditScope, False -> create new)

    Returns summary dict with counts and error messages.
    """
    summary = {
        "ceil_created": 0,
        "ceil_updated": 0,
        "ceil_unchanged": 0,
        "floor_created": 0,
        "floor_updated": 0,
        "floor_unchanged": 0,
        "errors": [],
    }

    create_tasks = []
    sketch_update_tasks = []
    param_link_tasks = []

    for task in tasks:
        if task.get("existing_elem") is not None and task.get("in_place_update", True):
            if task.get("needs_sketch_update", False):
                sketch_update_tasks.append(task)
            param_link_tasks.append(task)
        else:
            create_tasks.append(task)

    tg = TransactionGroup(doc, u"Tạo / Cập nhật Trần & Sàn theo Room")
    tg.Start()
    try:
        # Phase 1: Create new Ceilings / Floors
        if create_tasks:
            t_create = Transaction(doc, u"Tạo mới Trần / Sàn")
            t_create.Start()
            try:
                for task in create_tasks:
                    reg = task["region"]
                    kind = task["kind"]
                    type_id = task.get("type_id")
                    off_mm = task.get("offset_mm")
                    if type_id is None:
                        summary["errors"].append(u"{} [{}]: thiếu Type".format(kind, reg.label))
                        continue
                    off_ft = mm_to_feet(off_mm if off_mm is not None else 0.0)
                    st = SubTransaction(doc)
                    st.Start()
                    try:
                        if kind == KIND_CEILING:
                            elem = Ceiling.Create(doc, reg.curve_loops, type_id, reg.level_id)
                        else:
                            elem = Floor.Create(doc, reg.curve_loops, type_id, reg.level_id)
                        set_height_offset_ft(elem, off_ft, kind)
                        _clear_comment(elem)
                        write_link_data(elem, reg, kind, mode)
                        st.Commit()
                        if kind == KIND_CEILING:
                            summary["ceil_created"] += 1
                        else:
                            summary["floor_created"] += 1
                    except Exception as ex:
                        st.RollBack()
                        summary["errors"].append(u"Tạo {} [{}]: {}".format(kind, reg.label, ex))
                t_create.Commit()
            except Exception:
                if t_create.HasStarted():
                    t_create.RollBack()
                raise

        # Phase 2: In-place SketchEditScope updates (MUST be outside any Transaction)
        updated_elem_ids = set()
        for task in sketch_update_tasks:
            reg = task["region"]
            kind = task["kind"]
            elem = task["existing_elem"]
            try:
                update_element_sketch_in_place(doc, elem, reg.curve_loops)
                updated_elem_ids.add(get_id_val(elem.Id))
            except Exception as ex:
                summary["errors"].append(
                    u"Cập nhật Sketch {} [{}] (ID {}): {}".format(
                        kind, reg.label, get_id_val(elem.Id), ex
                    )
                )

        # Phase 3: Update Type, Height Offset, and ExtensibleStorage link on existing elements
        if param_link_tasks:
            t_upd = Transaction(doc, u"Cập nhật thông số & liên kết Room")
            t_upd.Start()
            try:
                for task in param_link_tasks:
                    reg = task["region"]
                    kind = task["kind"]
                    elem = task["existing_elem"]
                    eid_val = get_id_val(elem.Id)
                    changed_anything = eid_val in updated_elem_ids

                    try:
                        target_type_id = task.get("type_id")
                        if target_type_id is not None and elem.GetTypeId() != target_type_id:
                            elem.ChangeTypeId(target_type_id)
                            changed_anything = True

                        target_off_mm = task.get("offset_mm")
                        if target_off_mm is not None:
                            cur_off_mm = feet_to_mm(get_height_offset_ft(elem, kind))
                            if abs(cur_off_mm - float(target_off_mm)) > 0.2:
                                set_height_offset_ft(elem, mm_to_feet(target_off_mm), kind)
                                changed_anything = True

                        write_link_data(elem, reg, kind, mode)

                        if changed_anything:
                            if kind == KIND_CEILING:
                                summary["ceil_updated"] += 1
                            else:
                                summary["floor_updated"] += 1
                        else:
                            if kind == KIND_CEILING:
                                summary["ceil_unchanged"] += 1
                            else:
                                summary["floor_unchanged"] += 1
                    except Exception as ex:
                        summary["errors"].append(
                            u"Cập nhật thông số {} [{}] (ID {}): {}".format(
                                kind, reg.label, eid_val, ex
                            )
                        )
                t_upd.Commit()
            except Exception:
                if t_upd.HasStarted():
                    t_upd.RollBack()
                raise

        tg.Assimilate()
    except Exception:
        if tg.HasStarted():
            tg.RollBack()
        raise

    return summary
