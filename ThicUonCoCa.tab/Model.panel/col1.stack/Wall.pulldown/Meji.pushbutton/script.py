# -*- coding: utf-8 -*-
__title__ = "Meji"
__doc__ = "chia part bằng refplane trên viewplan, chọn tường -> bấm tool -> chọn refplane"

from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    FilteredElementCollector,
    BuiltInCategory,
    ElementId,
    Curve,
    Line,
    XYZ,
    Plane,
    SketchPlane,
    Part,
    PartUtils,
    ReferencePlane,
    Group,
    ViewPlan,
    Transaction,
    TransactionGroup,
)
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter
from pyrevit import revit

try:
    from Autodesk.Revit.DB import Sketch
except Exception:
    Sketch = None

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView


class PartSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        if isinstance(elem, Part):
            cat = elem.Category
            if cat and cat.Id.IntegerValue == int(BuiltInCategory.OST_Parts):
                return True
        return False

    def AllowReference(self, ref, xyz):
        return False


class RefPlaneSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, ReferencePlane) or isinstance(elem, Group)

    def AllowReference(self, ref, xyz):
        return False


def collect_ref_planes_from_group(group, result_list):
    """Đệ quy lấy toàn bộ ReferencePlane bên trong Group (kể cả group lồng nhau)."""
    member_ids = group.GetMemberIds()
    for mid in member_ids:
        el = doc.GetElement(mid)
        if isinstance(el, ReferencePlane):
            result_list.append(el)
        elif isinstance(el, Group):
            collect_ref_planes_from_group(el, result_list)


def point_in_rect_2d(pt, min_x, min_y, max_x, max_y, tol=1e-6):
    return (min_x - tol <= pt.X <= max_x + tol) and (min_y - tol <= pt.Y <= max_y + tol)


def get_selected_parts():
    selected_ids = uidoc.Selection.GetElementIds()
    parts = []
    for eid in selected_ids:
        el = doc.GetElement(eid)
        if isinstance(el, Part):
            parts.append(el)

    if parts:
        return parts

    TaskDialog.Show(
        "Meji",
        "Hãy chọn các Parts của Wall trên các tầng/mặt bằng (quét vùng hoặc click, giữ Ctrl thêm / Shift bớt), sau đó bấm Finish."
    )
    picked = uidoc.Selection.PickElementsByRectangle(
        PartSelectionFilter(),
        "Chọn các Parts của Wall rồi bấm Finish"
    )
    return [el for el in picked if isinstance(el, Part)]


def pick_ref_planes_in_rectangle():
    picked = uidoc.Selection.PickElementsByRectangle(
        RefPlaneSelectionFilter(),
        "Quét chọn vùng rectangle chứa Reference Planes làm chuẩn (kể cả trong Group) rồi bấm Finish"
    )
    if not picked:
        return []

    xs, ys = [], []
    direct_ref_planes = []
    groups = []

    for el in picked:
        if isinstance(el, ReferencePlane):
            direct_ref_planes.append(el)
        elif isinstance(el, Group):
            groups.append(el)

        bb = el.get_BoundingBox(active_view) or el.get_BoundingBox(None)
        if bb:
            xs.extend([bb.Min.X, bb.Max.X])
            ys.extend([bb.Min.Y, bb.Max.Y])

    ref_planes = list(direct_ref_planes)

    if groups and xs and ys:
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        group_ref_planes = []
        for grp in groups:
            collect_ref_planes_from_group(grp, group_ref_planes)

        for rp in group_ref_planes:
            p_bubble = rp.BubbleEnd
            p_free = rp.FreeEnd
            p_mid = XYZ(
                0.5 * (p_bubble.X + p_free.X),
                0.5 * (p_bubble.Y + p_free.Y),
                0.5 * (p_bubble.Z + p_free.Z),
            )
            if (
                point_in_rect_2d(p_bubble, min_x, min_y, max_x, max_y, tol=0.5)
                or point_in_rect_2d(p_free, min_x, min_y, max_x, max_y, tol=0.5)
                or point_in_rect_2d(p_mid, min_x, min_y, max_x, max_y, tol=0.5)
            ):
                ref_planes.append(rp)
    elif groups:
        for grp in groups:
            collect_ref_planes_from_group(grp, ref_planes)

    unique_rps = {}
    for rp in ref_planes:
        unique_rps[rp.Id.IntegerValue] = rp
    return list(unique_rps.values())


def get_part_z_plane(part, view):
    """Lấy cao độ Z của tầng chứa Part."""
    try:
        lvl_id = part.LevelId
        if lvl_id and lvl_id != ElementId.InvalidElementId:
            lvl = doc.GetElement(lvl_id)
            if lvl and hasattr(lvl, "Elevation"):
                return lvl.Elevation
    except Exception:
        pass

    if view and getattr(view, "GenLevel", None):
        return view.GenLevel.Elevation

    bb = part.get_BoundingBox(view) or part.get_BoundingBox(None)
    if bb:
        return bb.Min.Z
    return 0.0


def group_parts_by_level_and_z(parts, view):
    """Nhóm các Part theo từng tầng (LevelId + cao độ Z)."""
    grouped = {}
    for p in parts:
        z_val = get_part_z_plane(p, view)
        try:
            lvl_key = p.LevelId.IntegerValue if p.LevelId else -1
        except Exception:
            lvl_key = -1
        z_key = int(round(z_val * 304.8))
        bucket_key = (lvl_key, z_key)
        if bucket_key not in grouped:
            grouped[bucket_key] = (z_val, [])
        grouped[bucket_key][1].append(p)

    return sorted(grouped.values(), key=lambda item: item[0])


def create_line_from_ref_plane(rp, z_plane):
    """Tạo đoạn thẳng có độ dài đúng bằng độ dài ReferencePlane trên mặt bằng (tại cao độ z_plane)."""
    p1 = XYZ(rp.BubbleEnd.X, rp.BubbleEnd.Y, z_plane)
    p2 = XYZ(rp.FreeEnd.X, rp.FreeEnd.Y, z_plane)
    if p1.DistanceTo(p2) <= 1e-4:
        return None
    return Line.CreateBound(p1, p2)


def find_sketch_for_part_maker(part_maker, sketch_plane_id):
    """Tìm phần tử Sketch thuộc PartMaker thông qua OwnerId hoặc SketchPlaneId."""
    if Sketch is not None:
        sketches = FilteredElementCollector(doc).OfClass(Sketch).WhereElementIsNotElementType().ToElements()
        for sk in sketches:
            try:
                if part_maker and sk.OwnerId == part_maker.Id:
                    return sk
            except Exception:
                pass
        for sk in sketches:
            try:
                if sketch_plane_id and sk.SketchPlane and sk.SketchPlane.Id == sketch_plane_id:
                    return sk
            except Exception:
                pass
    return None


def get_sketch_curve_elements(sketch, sketch_plane_id, view):
    """Lấy danh sách các CurveElement thuộc Sketch của PartMaker."""
    curve_elems = []
    seen_ids = set()

    if sketch and hasattr(sketch, "GetAllCurveIds"):
        try:
            for cid in sketch.GetAllCurveIds():
                if cid and cid != ElementId.InvalidElementId and cid.IntegerValue not in seen_ids:
                    el = doc.GetElement(cid)
                    if el is not None:
                        seen_ids.add(cid.IntegerValue)
                        curve_elems.append(el)
        except Exception:
            pass

    target_sp_id = None
    if sketch and getattr(sketch, "SketchPlane", None):
        target_sp_id = sketch.SketchPlane.Id
    elif sketch_plane_id:
        target_sp_id = sketch_plane_id

    if not curve_elems and target_sp_id:
        all_elems = (
            FilteredElementCollector(doc)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for el in all_elems:
            if el.Id.IntegerValue in seen_ids:
                continue
            if hasattr(el, "SketchPlane") and el.SketchPlane and el.SketchPlane.Id == target_sp_id:
                if hasattr(el, "GeometryCurve") or hasattr(el, "Curve"):
                    seen_ids.add(el.Id.IntegerValue)
                    curve_elems.append(el)

    return curve_elems


def xy_distance(pt_a, pt_b):
    return ((pt_a.X - pt_b.X) ** 2 + (pt_a.Y - pt_b.Y) ** 2) ** 0.5


def xy_dir_2d(pt_start, pt_end):
    dx = pt_end.X - pt_start.X
    dy = pt_end.Y - pt_start.Y
    length = (dx * dx + dy * dy) ** 0.5
    if length < 1e-9:
        return None
    return (dx / length, dy / length)


def extract_curve_reference(curve_elem):
    """Lấy Reference của đường sketch nếu có."""
    if curve_elem is None:
        return None
    if hasattr(curve_elem, "GeometryCurve") and curve_elem.GeometryCurve:
        ref = getattr(curve_elem.GeometryCurve, "Reference", None)
        if ref:
            return ref
    if hasattr(curve_elem, "Curve") and curve_elem.Curve:
        ref = getattr(curve_elem.Curve, "Reference", None)
        if ref:
            return ref
    return getattr(curve_elem, "Reference", None)


def lock_floor_sketch_to_ref_planes(part_maker, sketch_plane_id, rp_curve_pairs, view):
    """Khóa (Lock) các đường sketch của một tầng theo ReferencePlane làm chuẩn."""
    locked_count = 0
    sample_error = ""

    if not part_maker:
        return 0, "PartMaker is None"

    sketch = find_sketch_for_part_maker(part_maker, sketch_plane_id)
    if not sketch:
        return 0, "Sketch element not found for PartMaker"

    sketch_curve_elems = get_sketch_curve_elements(sketch, sketch_plane_id, view)
    if not sketch_curve_elems:
        return 0, "No sketch curve elements found"

    used_curve_ids = set()

    for rp, cut_line in rp_curve_pairs:
        rp_ref = rp.GetReference()
        if not rp_ref:
            if not sample_error:
                sample_error = "RefPlane {0} has no Reference".format(rp.Id.IntegerValue)
            continue

        cut_p1 = cut_line.GetEndPoint(0)
        cut_p2 = cut_line.GetEndPoint(1)
        cut_mid = cut_line.Evaluate(0.5, True)
        cut_dir = xy_dir_2d(cut_p1, cut_p2)

        best_elem = None
        best_score = 1e9

        for ce in sketch_curve_elems:
            if ce.Id.IntegerValue in used_curve_ids:
                continue
            geom_curve = getattr(ce, "GeometryCurve", None) or getattr(ce, "Curve", None)
            if not geom_curve or not geom_curve.IsBound:
                continue

            c_p1 = geom_curve.GetEndPoint(0)
            c_p2 = geom_curve.GetEndPoint(1)
            c_mid = geom_curve.Evaluate(0.5, True)
            c_dir = xy_dir_2d(c_p1, c_p2)

            dir_penalty = 0.0
            if cut_dir and c_dir:
                dot = abs(cut_dir[0] * c_dir[0] + cut_dir[1] * c_dir[1])
                if dot < 0.985:
                    continue
                dir_penalty = (1.0 - dot) * 10.0

            d_mid = xy_distance(c_mid, cut_mid)
            d_direct = xy_distance(c_p1, cut_p1) + xy_distance(c_p2, cut_p2)
            d_swap = xy_distance(c_p1, cut_p2) + xy_distance(c_p2, cut_p1)
            score = d_mid + 0.5 * min(d_direct, d_swap) + dir_penalty

            if score < best_score and d_mid < 0.15:
                best_score = score
                best_elem = ce

        if best_elem:
            curve_ref = extract_curve_reference(best_elem)
            if not curve_ref:
                if not sample_error:
                    sample_error = "Sketch curve {0} has no Reference".format(best_elem.Id.IntegerValue)
                continue
            try:
                doc.Create.NewAlignment(view, rp_ref, curve_ref)
                used_curve_ids.add(best_elem.Id.IntegerValue)
                locked_count += 1
            except Exception as ex:
                if not sample_error:
                    sample_error = "NewAlignment error: {0}".format(str(ex))

    return locked_count, sample_error


def main():
    if not isinstance(active_view, ViewPlan):
        TaskDialog.Show("Meji", "Vui lòng chạy tool Meji trên view mặt bằng (Floor Plan).")
        return

    parts = get_selected_parts()
    if not parts:
        TaskDialog.Show("Meji", "Không có Part nào được chọn.")
        return

    ref_planes = pick_ref_planes_in_rectangle()
    if not ref_planes:
        TaskDialog.Show("Meji", "Không tìm thấy Reference Plane nào trong vùng quét.")
        return

    level_buckets = group_parts_by_level_and_z(parts, active_view)
    if not level_buckets:
        TaskDialog.Show("Meji", "Không xác định được tầng của các Parts đã chọn.")
        return

    tg = TransactionGroup(doc, "Meji - Divide Multi-Floor Parts & Lock to Reference Planes")
    tg.Start()

    divided_floors = 0
    total_divided_parts = 0
    total_locked_curves = 0
    errors = []

    try:
        for z_plane, floor_parts in level_buckets:
            curve_list = List[Curve]()
            rp_curve_pairs = []

            for rp in ref_planes:
                rp_line = create_line_from_ref_plane(rp, z_plane)
                if rp_line:
                    curve_list.Add(rp_line)
                    rp_curve_pairs.append((rp, rp_line))

            if curve_list.Count == 0:
                continue

            part_ids = List[ElementId]([p.Id for p in floor_parts])
            intersecting_ref_ids = List[ElementId]()

            plan_origin = XYZ(0.0, 0.0, z_plane)
            sketch_plane_geom = Plane.CreateByNormalAndOrigin(XYZ.BasisZ, plan_origin)

            t_div = Transaction(doc, "Meji - Divide Parts (Z={0:.2f})".format(z_plane))
            t_div.Start()
            sketch_plane = SketchPlane.Create(doc, sketch_plane_geom)
            part_maker = PartUtils.DivideParts(
                doc,
                part_ids,
                intersecting_ref_ids,
                curve_list,
                sketch_plane.Id,
            )
            t_div.Commit()

            t_lock = Transaction(doc, "Meji - Lock Sketch to RefPlane (Z={0:.2f})".format(z_plane))
            t_lock.Start()
            locked_in_floor, err_msg = lock_floor_sketch_to_ref_planes(
                part_maker,
                sketch_plane.Id,
                rp_curve_pairs,
                active_view,
            )
            t_lock.Commit()

            if err_msg and locked_in_floor == 0:
                errors.append("Z={0:.2f}: {1}".format(z_plane, err_msg))

            divided_floors += 1
            total_divided_parts += len(floor_parts)
            total_locked_curves += locked_in_floor

        if divided_floors == 0:
            tg.RollBack()
            TaskDialog.Show("Meji", "Không tạo được đường sketch nào hợp lệ cho các tầng đã chọn.")
            return

        tg.Assimilate()

        detail_text = ""
        if errors:
            detail_text = "\n\nChi tiết:\n" + "\n".join(errors[:5])

        TaskDialog.Show(
            "Meji - Hoàn tất",
            "Đã chia {0} Part trên {1} tầng bằng {2} Reference Plane chuẩn.\nTổng số đường sketch đã khóa (Lock): {3}{4}".format(
                total_divided_parts,
                divided_floors,
                len(ref_planes),
                total_locked_curves,
                detail_text,
            ),
        )
    except Exception as ex:
        tg.RollBack()
        TaskDialog.Show("Meji - Lỗi", "Đã xảy ra lỗi khi chia Parts:\n{0}".format(str(ex)))


if __name__ == "__main__":
    main()