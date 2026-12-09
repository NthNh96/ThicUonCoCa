# -*- coding: utf-8 -*-
"""Standalone native WallSweep creator, ExtensibleStorage Room-linker, and
diff-based sync engine for Revit 2024 (pyRevit 7.0).
"""
from __future__ import division, print_function

from System import Guid, String
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    DirectShape,
    DistanceMeasuredFrom,
    ElementId,
    FilteredElementCollector,
    StorageType,
    SubTransaction,
    Transaction,
    WallSide,
    WallSweep,
    WallSweepInfo,
    WallSweepType,
)
try:
    from Autodesk.Revit.DB import ParameterTypeId
except Exception:
    ParameterTypeId = None

from Autodesk.Revit.DB.ExtensibleStorage import (
    AccessLevel,
    Entity,
    Schema,
    SchemaBuilder,
)

from sweep_engine import (
    feet_to_mm,
    get_id_val,
    get_type_name,
    mm_to_feet,
    normalize_room_text,
)


# ---------------------------------------------------------------------------
# ExtensibleStorage Schemas (WallSweep Link & Room Sweep Config)
# ---------------------------------------------------------------------------

_SWEEP_LINK_GUID = Guid("B8F5D03C-4A29-4E7B-AC62-3D9F7A51E220")
_SWEEP_LINK_NAME = "ThicUonCoCa_WallSweepLink"

_ROOM_CFG_GUID = Guid("C9A6E14D-5B3A-4F8C-BD73-4E0A8B62F331")
_ROOM_CFG_NAME = "ThicUonCoCa_RoomSweepConfig"

# Leftover DirectShape schema (cleaned up automatically if present from earlier test)
_DS_SWEEP_LINK_GUID = Guid("D4E7F25E-6C4B-4A9D-8E84-5F1B9C73A442")


def _get_or_create_sweep_link_schema():
    schema = Schema.Lookup(_SWEEP_LINK_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_SWEEP_LINK_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_SWEEP_LINK_NAME)
    sb.AddSimpleField("RoomUniqueIds", String)
    sb.AddSimpleField("RoomLabels", String)
    sb.AddSimpleField("WallId", String)
    sb.AddSimpleField("WallSide", String)
    sb.AddSimpleField("LevelId", String)
    sb.AddSimpleField("BoundaryMode", String)
    return sb.Finish()


def _get_or_create_room_cfg_schema():
    schema = Schema.Lookup(_ROOM_CFG_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_ROOM_CFG_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_ROOM_CFG_NAME)
    sb.AddSimpleField("SweepTypeName", String)
    sb.AddSimpleField("SweepTypeId", String)
    sb.AddSimpleField("OffsetLevelMm", String)
    sb.AddSimpleField("OffsetWallMm", String)
    sb.AddSimpleField("BoundaryMode", String)
    return sb.Finish()


def read_sweep_link(sweep):
    try:
        schema = Schema.Lookup(_SWEEP_LINK_GUID)
        if schema is None:
            return None
        entity = sweep.GetEntity(schema)
        if not entity.IsValid():
            return None
        raw_uids = entity.Get[String]("RoomUniqueIds") or u""
        uids = [u.strip() for u in raw_uids.split(u",") if u.strip()]
        if not uids:
            return None
        return {
            "room_uids": uids,
            "labels": entity.Get[String]("RoomLabels") or u"",
            "wall_id": entity.Get[String]("WallId") or u"",
            "wall_side": entity.Get[String]("WallSide") or u"",
            "level_id": entity.Get[String]("LevelId") or u"",
            "mode": entity.Get[String]("BoundaryMode") or u"",
        }
    except Exception:
        return None


def write_sweep_link(sweep, room_uids, room_labels, wall_id_val, side_int, level_id_val, mode):
    try:
        schema = _get_or_create_sweep_link_schema()
        entity = Entity(schema)
        entity.Set[String]("RoomUniqueIds", String(u",".join(sorted(set(room_uids)))))
        entity.Set[String]("RoomLabels", String(u" + ".join(sorted(set(room_labels)))))
        entity.Set[String]("WallId", String(u"{}".format(wall_id_val)))
        entity.Set[String]("WallSide", String(u"{}".format(side_int)))
        entity.Set[String]("LevelId", String(u"{}".format(level_id_val)))
        entity.Set[String]("BoundaryMode", String(mode or u""))
        sweep.SetEntity(entity)
    except Exception:
        pass


def read_room_sweep_config(room):
    """Read saved Wall Sweep configuration from a Room element (if previously configured)."""
    try:
        schema = Schema.Lookup(_ROOM_CFG_GUID)
        if schema is None:
            return None
        entity = room.GetEntity(schema)
        if not entity.IsValid():
            return None
        tname = entity.Get[String]("SweepTypeName") or u""
        if not tname:
            return None
        return {
            "type_name": tname,
            "type_id_str": entity.Get[String]("SweepTypeId") or u"",
            "offset_level_mm": float(entity.Get[String]("OffsetLevelMm") or u"0"),
            "offset_wall_mm": float(entity.Get[String]("OffsetWallMm") or u"0"),
            "mode": entity.Get[String]("BoundaryMode") or u"",
        }
    except Exception:
        return None


def write_room_sweep_config(room, type_name, type_id, offset_level_mm, offset_wall_mm, mode):
    try:
        schema = _get_or_create_room_cfg_schema()
        entity = Entity(schema)
        entity.Set[String]("SweepTypeName", String(type_name or u""))
        entity.Set[String]("SweepTypeId", String(u"{}".format(get_id_val(type_id))))
        entity.Set[String]("OffsetLevelMm", String(u"{:.2f}".format(float(offset_level_mm))))
        entity.Set[String]("OffsetWallMm", String(u"{:.2f}".format(float(offset_wall_mm))))
        entity.Set[String]("BoundaryMode", String(mode or u""))
        room.SetEntity(entity)
    except Exception:
        pass


def _read_ds_link_uids(ds):
    try:
        schema = Schema.Lookup(_DS_SWEEP_LINK_GUID)
        if schema is None:
            return None
        entity = ds.GetEntity(schema)
        if not entity.IsValid():
            return None
        raw_uids = entity.Get[String]("RoomUniqueIds") or u""
        return [u.strip() for u in raw_uids.split(u",") if u.strip()]
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Wall Sweep Type Collector & Parameter Helpers
# ---------------------------------------------------------------------------

def get_wall_sweep_types(doc):
    """Return sorted dict {type_name: ElementType} for all standalone Wall Sweep types."""
    result = {}
    collector = (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_Cornices)
        .WhereElementIsElementType()
    )
    for idx, et in enumerate(collector):
        try:
            kind = getattr(et, "Kind", None)
            if kind is not None and kind == WallSweepType.Reveal:
                continue
        except Exception:
            pass
        name = get_type_name(et, u"WallSweepType_{}".format(idx))
        if name:
            result[name] = et
    return dict(sorted(result.items(), key=lambda x: x[0].lower()))


def find_default_sweep_type_name(names, preferred_name=u"幅木 塩ビ H100"):
    if not names:
        return None
    if preferred_name:
        pref_norm = normalize_room_text(preferred_name).strip()
        for n in names:
            if normalize_room_text(n).strip() == pref_norm:
                return n
        for n in names:
            if pref_norm in normalize_room_text(n):
                return n
    for n in names:
        if u"幅木" in n:
            return n
    return names[0]


def _find_param(elem, param_type_id_attr, bip_names, lookup_names, expected_storage=None):
    if ParameterTypeId is not None and param_type_id_attr:
        ptid = getattr(ParameterTypeId, param_type_id_attr, None)
        if ptid is not None:
            try:
                p = elem.GetParameter(ptid)
                if p is not None and (expected_storage is None or p.StorageType == expected_storage):
                    return p
            except Exception:
                pass
    for bname in bip_names:
        bip = getattr(BuiltInParameter, bname, None)
        if bip is not None:
            try:
                p = elem.get_Parameter(bip)
                if p is not None and (expected_storage is None or p.StorageType == expected_storage):
                    return p
            except Exception:
                pass
    for lname in lookup_names:
        try:
            p = elem.LookupParameter(lname)
            if p is not None and (expected_storage is None or p.StorageType == expected_storage):
                return p
        except Exception:
            pass
    return None


def get_sweep_level_param(sweep):
    return _find_param(
        sweep,
        "WallSweepLevelParam",
        ("WALL_SWEEP_LEVEL_PARAM", "SCHEDULE_LEVEL_PARAM", "INSTANCE_REFERENCE_LEVEL_PARAM"),
        (u"Level", u"レベル"),
        expected_storage=StorageType.ElementId,
    )


def get_sweep_offset_level_param(sweep):
    return _find_param(
        sweep,
        "WallSweepOffsetParam",
        ("WALL_SWEEP_OFFSET_PARAM", "WALL_SWEEP_DISTANCE"),
        (u"Offset From Level", u"レベルからのオフセット"),
        expected_storage=StorageType.Double,
    )


def get_sweep_offset_wall_param(sweep):
    return _find_param(
        sweep,
        "WallSweepWallOffsetParam",
        ("WALL_SWEEP_WALL_OFFSET_PARAM",),
        (u"Offset From Wall", u"壁からのオフセット"),
        expected_storage=StorageType.Double,
    )


def set_sweep_parameters(sweep, level_id, offset_level_ft, offset_wall_ft):
    p_lvl = get_sweep_level_param(sweep)
    if p_lvl is not None and not p_lvl.IsReadOnly and level_id is not None and level_id != ElementId.InvalidElementId:
        try:
            if p_lvl.AsElementId() != level_id:
                p_lvl.Set(level_id)
        except Exception:
            pass

    p_off = get_sweep_offset_level_param(sweep)
    if p_off is not None and not p_off.IsReadOnly:
        try:
            if abs(float(p_off.AsDouble()) - float(offset_level_ft)) > 1e-5:
                p_off.Set(float(offset_level_ft))
        except Exception:
            pass

    p_woff = get_sweep_offset_wall_param(sweep)
    if p_woff is not None and not p_woff.IsReadOnly:
        try:
            if abs(float(p_woff.AsDouble()) - float(offset_wall_ft)) > 1e-5:
                p_woff.Set(float(offset_wall_ft))
        except Exception:
            pass


def _clear_comment(elem):
    try:
        p = elem.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p and not p.IsReadOnly and (p.AsString() or u""):
            p.Set(u"")
    except Exception:
        pass


def get_sweep_metrics(doc, sweep):
    """Extract elevation, offsets, type name, host IDs, side, and link metadata."""
    ws_info = sweep.GetWallSweepInfo()
    if ws_info is None or ws_info.IsFixed or ws_info.IsVertical:
        return None
    if ws_info.WallSweepType != WallSweepType.Sweep:
        return None

    host_eids = []
    host_ids = []
    try:
        for hid in sweep.GetHostIds():
            host_eids.append(hid)
            host_ids.append(get_id_val(hid))
    except Exception:
        pass
    if not host_ids:
        return None

    level_id = ElementId.InvalidElementId
    level_z = 0.0
    p_lvl = get_sweep_level_param(sweep)
    if p_lvl is not None:
        try:
            lid = p_lvl.AsElementId()
            if lid is not None and lid != ElementId.InvalidElementId:
                level_id = lid
                lvl_elem = doc.GetElement(lid)
                if lvl_elem is not None:
                    level_z = float(lvl_elem.Elevation)
        except Exception:
            pass

    offset_level_ft = 0.0
    p_off = get_sweep_offset_level_param(sweep)
    if p_off is not None:
        try:
            offset_level_ft = float(p_off.AsDouble())
        except Exception:
            offset_level_ft = float(ws_info.Distance)
    else:
        offset_level_ft = float(ws_info.Distance)

    offset_wall_ft = 0.0
    p_woff = get_sweep_offset_wall_param(sweep)
    if p_woff is not None:
        try:
            offset_wall_ft = float(p_woff.AsDouble())
        except Exception:
            offset_wall_ft = float(ws_info.WallOffset)
    else:
        offset_wall_ft = float(ws_info.WallOffset)

    if level_id == ElementId.InvalidElementId:
        try:
            w0 = doc.GetElement(host_eids[0])
            if w0 is not None and w0.LevelId != ElementId.InvalidElementId:
                lvl_elem = doc.GetElement(w0.LevelId)
                if lvl_elem is not None:
                    level_z = float(lvl_elem.Elevation)
        except Exception:
            pass

    tname = u""
    try:
        et = doc.GetElement(sweep.GetTypeId())
        if et is not None:
            tname = get_type_name(et, u"")
    except Exception:
        pass

    return {
        "elem": sweep,
        "id_val": get_id_val(sweep.Id),
        "host_ids": host_ids,
        "host_count": len(host_ids),
        "side": ws_info.WallSide,
        "side_int": int(ws_info.WallSide),
        "type_id": sweep.GetTypeId(),
        "type_name": tname,
        "level_id": level_id,
        "z_ft": level_z + offset_level_ft,
        "offset_level_mm": round(feet_to_mm(offset_level_ft), 1),
        "offset_wall_mm": round(feet_to_mm(offset_wall_ft), 1),
        "link": read_sweep_link(sweep),
    }


def collect_existing_wall_sweeps(doc):
    """Collect all existing standalone horizontal WallSweeps indexed by (wall_id, side_int)."""
    all_items = []
    by_wall_side = {}
    for sweep in FilteredElementCollector(doc).OfClass(WallSweep).WhereElementIsNotElementType():
        info = get_sweep_metrics(doc, sweep)
        if info is None:
            continue
        all_items.append(info)
        for hid in info["host_ids"]:
            key = (hid, info["side_int"])
            by_wall_side.setdefault(key, []).append(info)
    return all_items, by_wall_side


def _find_matching_sweep(by_wall_side, wall_id_val, side_int, target_z_ft, z_tol_mm=60.0):
    cands = by_wall_side.get((wall_id_val, side_int))
    if not cands:
        return None
    tol_ft = mm_to_feet(z_tol_mm)
    best = None
    for item in cands:
        dz = abs(item["z_ft"] - target_z_ft)
        if dz <= tol_ft:
            score = (0 if item["link"] is not None else 1, 0 if item["host_count"] == 1 else 1, dz)
            if best is None or score < best[0]:
                best = (score, item)
    return best[1] if best is not None else None


def inspect_targets_status(doc, targets, default_type_name, default_offset_level_mm, default_offset_wall_mm):
    """Inspect each RoomSweepTarget against existing WallSweeps & saved Room configs.

    Returns (status_by_idx, all_sweeps, by_wall_side).
    """
    all_sweeps, by_wall_side = collect_existing_wall_sweeps(doc)
    status_by_idx = {}

    for idx, target in enumerate(targets):
        lvl = doc.GetElement(target.level_id)
        lvl_z = float(lvl.Elevation) if lvl is not None else 0.0

        room_cfg = None
        for rm in target.region.rooms:
            cfg = read_room_sweep_config(rm)
            if cfg is not None:
                room_cfg = cfg
                break

        pref_type = room_cfg["type_name"] if room_cfg else default_type_name
        pref_off_lvl = room_cfg["offset_level_mm"] if room_cfg else default_offset_level_mm
        pref_off_wall = room_cfg["offset_wall_mm"] if room_cfg else default_offset_wall_mm
        target_z = lvl_z + mm_to_feet(pref_off_lvl)

        matched_count = 0
        matched_type_names = []
        matched_off_lvls = []
        matched_off_walls = []
        for wt in target.wall_targets:
            m = _find_matching_sweep(by_wall_side, wt["wall_id_val"], int(wt["side"]), target_z)
            if m is not None:
                matched_count += 1
                if m["type_name"]:
                    matched_type_names.append(m["type_name"])
                matched_off_lvls.append(m["offset_level_mm"])
                matched_off_walls.append(m["offset_wall_mm"])

        reg_uid_set = set(target.room_unique_ids)
        target_keys = target.wall_side_keys
        orphan_count = 0
        for sw in all_sweeps:
            link = sw["link"]
            if link is None or sw["host_count"] != 1:
                continue
            if reg_uid_set.intersection(set(link["room_uids"])):
                key = (sw["host_ids"][0], sw["side_int"])
                if key not in target_keys:
                    orphan_count += 1

        if room_cfg is None and matched_type_names:
            pref_type = matched_type_names[0]
            pref_off_lvl = matched_off_lvls[0]
            pref_off_wall = matched_off_walls[0]

        total_w = len(target.wall_targets)
        if matched_count == 0 and orphan_count == 0:
            state = u"Tạo mới"
            actionable = True
        elif matched_count == total_w and orphan_count == 0:
            state = u"Đã khớp"
            actionable = False
        else:
            state = u"Cần cập nhật"
            actionable = True

        status_by_idx[idx] = {
            "state": state,
            "actionable": actionable,
            "total_walls": total_w,
            "matched_walls": matched_count,
            "orphan_sweeps": orphan_count,
            "has_saved_config": room_cfg is not None,
            "suggested_type_name": pref_type,
            "suggested_offset_level_mm": pref_off_lvl,
            "suggested_offset_wall_mm": pref_off_wall,
        }

    return status_by_idx, all_sweeps, by_wall_side


# ---------------------------------------------------------------------------
# Batch Create + Diff-Based Update + Orphan Cleanup
# ---------------------------------------------------------------------------

def _create_single_wall_sweep(doc, wall, side, type_id, level_id, offset_level_ft, offset_wall_ft):
    """Create a standalone horizontal WallSweep on a single Wall face."""
    room_lvl = doc.GetElement(level_id)
    room_lvl_z = float(room_lvl.Elevation) if room_lvl is not None else 0.0

    wall_lvl_z = room_lvl_z
    try:
        if wall.LevelId != ElementId.InvalidElementId:
            wlvl = doc.GetElement(wall.LevelId)
            if wlvl is not None:
                wall_lvl_z = float(wlvl.Elevation)
    except Exception:
        pass

    target_z = room_lvl_z + offset_level_ft
    dist_ft = target_z - wall_lvl_z

    ws_info = WallSweepInfo(WallSweepType.Sweep, False)
    ws_info.Id = -1
    ws_info.DistanceMeasuredFrom = DistanceMeasuredFrom.Base
    ws_info.Distance = dist_ft
    ws_info.WallSide = side
    ws_info.WallOffset = offset_wall_ft

    sweep = WallSweep.Create(wall, type_id, ws_info)
    if sweep is None:
        raise Exception(u"WallSweep.Create trả về None.")

    set_sweep_parameters(sweep, level_id, offset_level_ft, offset_wall_ft)
    _clear_comment(sweep)
    return sweep


def execute_wall_sweep_tasks(doc, tasks, mode, cleanup_orphans=True):
    """Create, update, and clean up native Wall Sweeps for selected Rooms.

    Each task dict:
      - 'target': RoomSweepTarget
      - 'type_id': ElementId
      - 'type_name': unicode
      - 'offset_level_mm': float
      - 'offset_wall_mm': float
    """
    summary = {
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "deleted_orphans": 0,
        "errors": [],
    }

    if not tasks:
        return summary

    all_sweeps, by_wall_side = collect_existing_wall_sweeps(doc)

    # Deduplicate desired (wall_id, side_int, z_bucket) across all selected rooms
    desired = {}
    processed_room_uids = set()

    for task in tasks:
        target = task["target"]
        lvl = doc.GetElement(target.level_id)
        lvl_z = float(lvl.Elevation) if lvl is not None else 0.0
        off_lvl_ft = mm_to_feet(task["offset_level_mm"])
        off_wall_ft = mm_to_feet(task["offset_wall_mm"])
        target_z = lvl_z + off_lvl_ft
        z_bucket = int(round(feet_to_mm(target_z) / 50.0))

        for uid in target.room_unique_ids:
            processed_room_uids.add(uid)

        for wt in target.wall_targets:
            wid = wt["wall_id_val"]
            side = wt["side"]
            side_int = int(side)
            dkey = (wid, side_int, z_bucket)
            if dkey not in desired:
                desired[dkey] = {
                    "wall": wt["wall"],
                    "wall_id_val": wid,
                    "side": side,
                    "side_int": side_int,
                    "type_id": task["type_id"],
                    "type_name": task["type_name"],
                    "level_id": target.level_id,
                    "offset_level_mm": float(task["offset_level_mm"]),
                    "offset_wall_mm": float(task["offset_wall_mm"]),
                    "offset_level_ft": off_lvl_ft,
                    "offset_wall_ft": off_wall_ft,
                    "target_z": target_z,
                    "room_uids": list(target.room_unique_ids),
                    "room_labels": [target.label],
                }
            else:
                desired[dkey]["room_uids"].extend(target.room_unique_ids)
                desired[dkey]["room_labels"].append(target.label)

    kept_sweep_ids = set()

    t = Transaction(doc, u"Tạo / Cập nhật Wall Sweep theo Room")
    t.Start()
    try:
        # 1. Save Room Sweep Config on every processed Room
        for task in tasks:
            target = task["target"]
            for rm in target.region.rooms:
                write_room_sweep_config(
                    rm,
                    task["type_name"],
                    task["type_id"],
                    task["offset_level_mm"],
                    task["offset_wall_mm"],
                    mode,
                )

        # 2. Create or Update each desired (wall, side) native WallSweep
        for dkey, item in desired.items():
            existing = _find_matching_sweep(
                by_wall_side, item["wall_id_val"], item["side_int"], item["target_z"]
            )
            if existing is not None:
                elem = existing["elem"]
                kept_sweep_ids.add(existing["id_val"])
                changed = False
                st = SubTransaction(doc)
                st.Start()
                try:
                    if elem.GetTypeId() != item["type_id"]:
                        elem.ChangeTypeId(item["type_id"])
                        changed = True
                    if (abs(existing["offset_level_mm"] - item["offset_level_mm"]) > 0.5 or
                            abs(existing["offset_wall_mm"] - item["offset_wall_mm"]) > 0.5 or
                            existing["level_id"] != item["level_id"]):
                        set_sweep_parameters(
                            elem, item["level_id"], item["offset_level_ft"], item["offset_wall_ft"]
                        )
                        changed = True

                    merged_uids = list(item["room_uids"])
                    merged_labels = list(item["room_labels"])
                    old_link = existing.get("link")
                    if old_link is not None:
                        for old_u in old_link["room_uids"]:
                            if old_u not in processed_room_uids and old_u not in merged_uids:
                                merged_uids.append(old_u)
                    if existing["host_count"] == 1:
                        write_sweep_link(
                            elem,
                            merged_uids,
                            merged_labels,
                            item["wall_id_val"],
                            item["side_int"],
                            get_id_val(item["level_id"]),
                            mode,
                        )
                    st.Commit()
                    if changed:
                        summary["updated"] += 1
                    else:
                        summary["unchanged"] += 1
                except Exception as ex:
                    st.RollBack()
                    summary["errors"].append(
                        u"Cập nhật WallSweep ID {} (Wall {}): {}".format(
                            existing["id_val"], item["wall_id_val"], ex
                        )
                    )
            else:
                st = SubTransaction(doc)
                st.Start()
                try:
                    new_sw = _create_single_wall_sweep(
                        doc,
                        item["wall"],
                        item["side"],
                        item["type_id"],
                        item["level_id"],
                        item["offset_level_ft"],
                        item["offset_wall_ft"],
                    )
                    write_sweep_link(
                        new_sw,
                        item["room_uids"],
                        item["room_labels"],
                        item["wall_id_val"],
                        item["side_int"],
                        get_id_val(item["level_id"]),
                        mode,
                    )
                    st.Commit()
                    kept_sweep_ids.add(get_id_val(new_sw.Id))
                    summary["created"] += 1
                except Exception as ex:
                    st.RollBack()
                    summary["errors"].append(
                        u"Tạo WallSweep trên Wall {} ({}): {}".format(
                            item["wall_id_val"], u", ".join(set(item["room_labels"])), ex
                        )
                    )

        # 3. Auto-cleanup orphaned tool-created WallSweeps (and any leftover DirectShape sweeps)
        if cleanup_orphans:
            to_delete = List[ElementId]()
            for sw in all_sweeps:
                if sw["id_val"] in kept_sweep_ids:
                    continue
                link = sw.get("link")
                if link is None or sw["host_count"] != 1:
                    continue
                linked_uids = set(link["room_uids"])
                if not linked_uids.intersection(processed_room_uids):
                    continue

                remaining_other = [
                    u for u in linked_uids
                    if u not in processed_room_uids and doc.GetElement(u) is not None
                ]
                if remaining_other:
                    write_sweep_link(
                        sw["elem"],
                        remaining_other,
                        [link.get("labels", u"")],
                        sw["host_ids"][0],
                        sw["side_int"],
                        get_id_val(sw["level_id"]),
                        link.get("mode", mode),
                    )
                else:
                    to_delete.Add(sw["elem"].Id)

            # Also clean any leftover DirectShape from earlier test for these rooms
            for ds in FilteredElementCollector(doc).OfClass(DirectShape).WhereElementIsNotElementType():
                duids = _read_ds_link_uids(ds)
                if duids and set(duids).intersection(processed_room_uids):
                    to_delete.Add(ds.Id)

            if to_delete.Count > 0:
                try:
                    doc.Delete(to_delete)
                    summary["deleted_orphans"] = to_delete.Count
                except Exception as ex:
                    summary["errors"].append(u"Xóa WallSweep thừa: {}".format(ex))

        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        raise

    return summary
