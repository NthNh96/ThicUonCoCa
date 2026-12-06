# -*- coding: utf-8 -*-
"""Draw Detail Lines along Wall Core Centerlines for Plan & Section views (Revit 2024 / pyRevit 7.0)."""
from __future__ import division, print_function

import math
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    FilteredElementCollector,
    GraphicsStyle,
    GraphicsStyleType,
    HostObjectUtils,
    Line,
    LocationCurve,
    MaterialFunctionAssignment,
    PlanarFace,
    ShellLayerType,
    Transaction,
    ViewType,
    Wall,
    WallFunction,
    WallKind,
    WallLocationLine,
    XYZ,
)
from pyrevit import forms, revit, script

from revit_compat import get_element_name, get_id_val, is_valid_plan_view, mm_to_feet

doc = revit.doc
logger = script.get_logger()

TOL_DIST = 1e-4                   # feet (~0.03 mm) for collinearity & zero-length checks
TOL_ANGLE = 1e-4                  # radians for parallel alignment
JOIN_GAP_TOL = 0.5                # feet (~152 mm): merge collinear segments separated by Disallow Join / small gaps
SNAP_TOL = 0.5                    # feet (~152 mm): standard trim/extend threshold at intersections
EXT_WALL_SNAP_TOL = mm_to_feet(600.0)  # feet (600 mm): extend near-exterior lines to exterior Core Centerline


# ---------------------------------------------------------------------------
# Common Collectors & Core Centerline Geometry
# ---------------------------------------------------------------------------

def get_line_styles(document):
    """Return sorted dict {style_name: GraphicsStyle} for OST_Lines subcategories."""
    styles = {}
    lines_cat = document.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
    if lines_cat is not None:
        for subcat in lines_cat.SubCategories:
            gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs is not None and subcat.Name:
                styles[subcat.Name] = gs

    if not styles:
        target_parent_id = get_id_val(lines_cat.Id) if lines_cat else int(BuiltInCategory.OST_Lines)
        for gs in FilteredElementCollector(document).OfClass(GraphicsStyle):
            if gs.GraphicsStyleType == GraphicsStyleType.Projection:
                cat = gs.GraphicsStyleCategory
                if cat and cat.Parent and get_id_val(cat.Parent.Id) == target_parent_id and gs.Name:
                    styles[gs.Name] = gs

    return dict(sorted(styles.items(), key=lambda item: item[0].lower()))


def get_visible_walls_in_view(document, view):
    """Collect straight, non-curtain Walls actually visible in active view."""
    collector = (
        FilteredElementCollector(document, view.Id)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
    )

    visible_walls = []
    for el in collector:
        if not isinstance(el, Wall):
            continue
        try:
            if el.IsHidden(view):
                continue
        except Exception:
            pass
        if el.get_BoundingBox(view) is None:
            continue
        try:
            if el.WallType and el.WallType.Kind == WallKind.Curtain:
                continue
        except Exception:
            pass
        try:
            if el.CurtainGrid is not None:
                continue
        except Exception:
            pass
        visible_walls.append(el)
    return visible_walls


def is_exterior_wall(wall):
    """Return True if wall is an exterior wall (WallFunction.Exterior or type name contains 外壁)."""
    try:
        wt = wall.WallType
        if wt is not None:
            if wt.Function == WallFunction.Exterior:
                return True
            tname = get_element_name(wt) or u""
            if u"外壁" in tname:
                return True
    except Exception:
        pass
    return False


def _get_core_center_from_exterior(wall):
    """Return (core_center_from_ext, core_width, total_width) in feet from CompoundStructure."""
    wt = wall.WallType
    cs = wt.GetCompoundStructure() if wt else None
    if cs is None:
        w = wall.Width if wall.Width > 1e-9 else 0.0
        return 0.5 * w, w, w

    layer_count = cs.LayerCount
    if layer_count <= 0:
        w = wall.Width if wall.Width > 1e-9 else 0.0
        return 0.5 * w, w, w

    cursor = 0.0
    layer_spans = []
    for i in range(layer_count):
        lw = cs.GetLayerWidth(i)
        fn = cs.GetLayerFunction(i)
        layer_spans.append((cursor, cursor + lw, fn))
        cursor += lw

    total_width = cursor
    if total_width <= 1e-9:
        return 0.0, 0.0, 0.0

    try:
        first_core = cs.GetFirstCoreLayerIndex()
        last_core = cs.GetLastCoreLayerIndex()
        if 0 <= first_core <= last_core < layer_count:
            c_start = layer_spans[first_core][0]
            c_end = layer_spans[last_core][1]
            core_w = c_end - c_start
            if core_w > 1e-9:
                return 0.5 * (c_start + c_end), core_w, total_width
    except Exception:
        pass

    struct_spans = [sp for sp in layer_spans if sp[2] == MaterialFunctionAssignment.Structure]
    if struct_spans:
        s_start = min(sp[0] for sp in struct_spans)
        s_end = max(sp[1] for sp in struct_spans)
        return 0.5 * (s_start + s_end), (s_end - s_start), total_width

    return 0.5 * total_width, total_width, total_width


def _get_exterior_side_face_point(wall):
    """Return a 3D point on the Exterior planar side face of the wall, or None."""
    try:
        refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        if refs and len(refs) > 0:
            geom_obj = wall.GetGeometryObjectFromReference(refs[0])
            if isinstance(geom_obj, PlanarFace):
                return geom_obj.Origin
    except Exception:
        pass
    return None


def _compute_shifted_core_endpoints(wall):
    """Return (p0, p1) shifted from wall's LocationCurve onto its exact Core Centerline."""
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None
    curve = loc.Curve
    if not isinstance(curve, Line):
        return None

    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    seg_vec = p1 - p0
    seg_xy = XYZ(seg_vec.X, seg_vec.Y, 0.0)
    if seg_xy.GetLength() < TOL_DIST:
        return None

    ext_dir = None
    try:
        ori = wall.Orientation
        ori_xy = XYZ(ori.X, ori.Y, 0.0)
        if ori_xy.GetLength() > 1e-9:
            ext_dir = ori_xy.Normalize()
    except Exception:
        ext_dir = None

    if ext_dir is None:
        u_dir = seg_xy.Normalize()
        ext_dir = XYZ(-u_dir.Y, u_dir.X, 0.0)

    core_from_ext, core_w, total_w = _get_core_center_from_exterior(wall)
    ext_face_pt = _get_exterior_side_face_point(wall)

    if ext_face_pt is not None:
        loc_to_ext = (
            (ext_face_pt.X - p0.X) * ext_dir.X +
            (ext_face_pt.Y - p0.Y) * ext_dir.Y
        )
        shift_along_ext = loc_to_ext - core_from_ext
        shift_vec = ext_dir.Multiply(shift_along_ext)
        p0 = p0 + shift_vec
        p1 = p1 + shift_vec
    else:
        loc_line_int = int(WallLocationLine.WallCenterline)
        try:
            p_loc = wall.get_Parameter(BuiltInParameter.WALL_KEY_REF_PARAM)
            if p_loc and p_loc.HasValue:
                loc_line_int = p_loc.AsInteger()
        except Exception:
            pass

        if loc_line_int == int(WallLocationLine.CoreCenterline):
            loc_from_ext = core_from_ext
        elif loc_line_int == int(WallLocationLine.FinishFaceExterior):
            loc_from_ext = 0.0
        elif loc_line_int == int(WallLocationLine.FinishFaceInterior):
            loc_from_ext = total_w
        elif loc_line_int == int(WallLocationLine.CoreFaceExterior):
            loc_from_ext = core_from_ext - 0.5 * core_w
        elif loc_line_int == int(WallLocationLine.CoreFaceInterior):
            loc_from_ext = core_from_ext + 0.5 * core_w
        else:
            loc_from_ext = 0.5 * total_w

        shift_dist_inward = core_from_ext - loc_from_ext
        if abs(shift_dist_inward) > 1e-9:
            shift_vec = -ext_dir.Multiply(shift_dist_inward)
            p0 = p0 + shift_vec
            p1 = p1 + shift_vec

    return p0, p1


# ---------------------------------------------------------------------------
# Plan View Extractor
# ---------------------------------------------------------------------------

def get_wall_core_line_in_plan(wall, view):
    """Return bounded Line along the wall's Core Centerline projected onto the Plan view level."""
    pts = _compute_shifted_core_endpoints(wall)
    if pts is None:
        return None
    p0, p1 = pts

    z_val = p0.Z
    try:
        if view.GenLevel is not None:
            z_val = view.GenLevel.Elevation
    except Exception:
        pass

    p0_flat = XYZ(p0.X, p0.Y, z_val)
    p1_flat = XYZ(p1.X, p1.Y, z_val)
    if p0_flat.DistanceTo(p1_flat) < TOL_DIST:
        return None
    return Line.CreateBound(p0_flat, p1_flat)


# ---------------------------------------------------------------------------
# Section View Extractor
# ---------------------------------------------------------------------------

def get_wall_z_range(wall, view):
    """Return (z_min, z_max) elevation range of wall in view."""
    bb = wall.get_BoundingBox(view)
    if bb is not None and (bb.Max.Z - bb.Min.Z) > TOL_DIST:
        return bb.Min.Z, bb.Max.Z

    bb_model = wall.get_BoundingBox(None)
    if bb_model is not None and (bb_model.Max.Z - bb_model.Min.Z) > TOL_DIST:
        return bb_model.Min.Z, bb_model.Max.Z

    loc = wall.Location
    z0 = loc.Curve.GetEndPoint(0).Z if isinstance(loc, LocationCurve) else 0.0
    h_param = wall.get_Parameter(BuiltInParameter.WALL_USER_HEIGHT_PARAM)
    h_val = h_param.AsDouble() if h_param else 0.0
    return z0, z0 + h_val


def project_point_to_view_plane(pt, view):
    """Project 3D point onto the Section view sketch plane."""
    origin = view.Origin
    normal = view.ViewDirection.Normalize()
    vec = pt - origin
    return pt - normal.Multiply(vec.DotProduct(normal))


def intersect_xy_line_with_plane(p0, p1, plane_origin, plane_normal_xy):
    """Intersect 2D segment [p0, p1] with horizontal plane normal; return (pt_hit, t) or None."""
    seg = p1 - p0
    denom = seg.X * plane_normal_xy.X + seg.Y * plane_normal_xy.Y
    if abs(denom) < 1e-9:
        return None
    diff = plane_origin - p0
    num = diff.X * plane_normal_xy.X + diff.Y * plane_normal_xy.Y
    t = num / denom
    if -1e-6 <= t <= 1.0 + 1e-6:
        t_clamped = max(0.0, min(1.0, t))
        return p0 + seg.Multiply(t_clamped), t_clamped
    return None


def get_wall_core_line_in_section(wall, view):
    """Extract Core Centerline of a wall in a Section view (vertical if cut, horizontal if parallel)."""
    pts = _compute_shifted_core_endpoints(wall)
    if pts is None:
        return None
    p0, p1 = pts

    z_min, z_max = get_wall_z_range(wall, view)
    if (z_max - z_min) <= TOL_DIST:
        return None

    v_dir = view.ViewDirection
    v_dir_xy = XYZ(v_dir.X, v_dir.Y, 0.0)
    if v_dir_xy.GetLength() <= 1e-9:
        return None
    v_dir_xy = v_dir_xy.Normalize()

    p0_xy = XYZ(p0.X, p0.Y, 0.0)
    p1_xy = XYZ(p1.X, p1.Y, 0.0)
    v_orig_xy = XYZ(view.Origin.X, view.Origin.Y, 0.0)

    hit = intersect_xy_line_with_plane(p0_xy, p1_xy, v_orig_xy, v_dir_xy)
    if hit is not None:
        pt_hit, _ = hit
        pt_bot = project_point_to_view_plane(XYZ(pt_hit.X, pt_hit.Y, z_min), view)
        pt_top = project_point_to_view_plane(XYZ(pt_hit.X, pt_hit.Y, z_max), view)
        if pt_bot.DistanceTo(pt_top) > TOL_DIST:
            return Line.CreateBound(pt_bot, pt_top)
        return None

    z_mid = 0.5 * (z_min + z_max)
    pt_a = project_point_to_view_plane(XYZ(p0.X, p0.Y, z_mid), view)
    pt_b = project_point_to_view_plane(XYZ(p1.X, p1.Y, z_mid), view)
    if pt_a.DistanceTo(pt_b) > TOL_DIST:
        return Line.CreateBound(pt_a, pt_b)

    return None


# ---------------------------------------------------------------------------
# Unified 2D View-Plane Merging, Trim & Exterior Extend
# ---------------------------------------------------------------------------

def _get_view_frame(view, mode):
    """Return (origin, right_dir, up_dir) orthonormal frame for Plan or Section 2D projection."""
    if mode == 'plan':
        z_val = 0.0
        try:
            if view.GenLevel is not None:
                z_val = view.GenLevel.Elevation
        except Exception:
            pass
        return XYZ(0.0, 0.0, z_val), XYZ(1.0, 0.0, 0.0), XYZ(0.0, 1.0, 0.0)
    return view.Origin, view.RightDirection.Normalize(), view.UpDirection.Normalize()


def to_view_2d(pt, origin, right_dir, up_dir):
    rel = pt - origin
    return rel.DotProduct(right_dir), rel.DotProduct(up_dir)


def from_view_2d(u, v, origin, right_dir, up_dir):
    return origin + right_dir.Multiply(u) + up_dir.Multiply(v)


def canonical_dir_2d(du, dv):
    length = math.hypot(du, dv)
    if length < 1e-9:
        return 1.0, 0.0
    ux = du / length
    uy = dv / length
    if ux < -1e-7 or (abs(ux) <= 1e-7 and uy < 0.0):
        ux = -ux
        uy = -uy
    return ux, uy


def merge_collinear_connected_lines_2d(items, origin, right_dir, up_dir):
    """Merge collinear connected/nearby line items [{'line': Line, 'is_ext': bool}, ...] in view 2D."""
    if not items:
        return []

    segs_2d = []
    for it in items:
        ln = it["line"]
        u0, v0 = to_view_2d(ln.GetEndPoint(0), origin, right_dir, up_dir)
        u1, v1 = to_view_2d(ln.GetEndPoint(1), origin, right_dir, up_dir)
        if math.hypot(u1 - u0, v1 - v0) > TOL_DIST:
            segs_2d.append((u0, v0, u1, v1, it["is_ext"]))

    groups = []
    for u0, v0, u1, v1, is_ext in segs_2d:
        c_ux, c_uy = canonical_dir_2d(u1 - u0, v1 - v0)
        matched_group = None

        for grp in groups:
            g_ux, g_uy = grp["dir"]
            if abs(c_ux * g_ux + c_uy * g_uy) >= math.cos(TOL_ANGLE):
                ref_u, ref_v, _, _, _ = grp["segs"][0]
                du_p = u0 - ref_u
                dv_p = v0 - ref_v
                proj = du_p * g_ux + dv_p * g_uy
                perp_u = du_p - proj * g_ux
                perp_v = dv_p - proj * g_uy
                if math.hypot(perp_u, perp_v) <= TOL_DIST:
                    matched_group = grp
                    break

        if matched_group is not None:
            matched_group["segs"].append((u0, v0, u1, v1, is_ext))
        else:
            groups.append({"dir": (c_ux, c_uy), "segs": [(u0, v0, u1, v1, is_ext)]})

    merged_items = []
    for grp in groups:
        ux, uy = grp["dir"]
        orig_u, orig_v, _, _, _ = grp["segs"][0]

        intervals = []
        for u0, v0, u1, v1, is_ext in grp["segs"]:
            s0 = (u0 - orig_u) * ux + (v0 - orig_v) * uy
            s1 = (u1 - orig_u) * ux + (v1 - orig_v) * uy
            intervals.append([min(s0, s1), max(s0, s1), is_ext])

        intervals.sort(key=lambda iv: iv[0])

        merged_intervals = [intervals[0][:]]
        for curr_min, curr_max, curr_ext in intervals[1:]:
            last = merged_intervals[-1]
            if curr_min <= last[1] + JOIN_GAP_TOL:
                if curr_max > last[1]:
                    last[1] = curr_max
                if curr_ext:
                    last[2] = True
            else:
                merged_intervals.append([curr_min, curr_max, curr_ext])

        for t_min, t_max, is_ext in merged_intervals:
            su = orig_u + t_min * ux
            sv = orig_v + t_min * uy
            eu = orig_u + t_max * ux
            ev = orig_v + t_max * uy
            if math.hypot(eu - su, ev - sv) > TOL_DIST:
                p_start = from_view_2d(su, sv, origin, right_dir, up_dir)
                p_end = from_view_2d(eu, ev, origin, right_dir, up_dir)
                merged_items.append({
                    "line": Line.CreateBound(p_start, p_end),
                    "is_ext": is_ext,
                })

    return merged_items


def intersect_infinite_2d(au, av, du, dv, bu, bv, dbu, dbv):
    denom = du * dbv - dv * dbu
    if abs(denom) < 1e-9:
        return None
    diff_u = bu - au
    diff_v = bv - av
    t = (diff_u * dbv - diff_v * dbu) / denom
    s = (diff_u * dv - diff_v * du) / denom
    return au + t * du, av + t * dv, t, s


def trim_and_extend_intersections_2d(items, origin, right_dir, up_dir, extend_to_exterior=True):
    """Trim/extend intersections in 2D; extend near-exterior lines to exterior Core Centerlines."""
    if len(items) < 2:
        return [it["line"] for it in items]

    segments = []
    for it in items:
        ln = it["line"]
        au, av = to_view_2d(ln.GetEndPoint(0), origin, right_dir, up_dir)
        bu, bv = to_view_2d(ln.GetEndPoint(1), origin, right_dir, up_dir)
        seg_len = math.hypot(bu - au, bv - av)
        if seg_len <= TOL_DIST:
            continue
        du = (bu - au) / seg_len
        dv = (bv - av) / seg_len
        segments.append({
            "au": au, "av": av,
            "bu": bu, "bv": bv,
            "du": du, "dv": dv,
            "len": seg_len,
            "is_ext": it["is_ext"],
        })

    for i, s1 in enumerate(segments):
        best_a = None
        best_b = None

        for j, s2 in enumerate(segments):
            if i == j:
                continue

            res = intersect_infinite_2d(
                s1["au"], s1["av"], s1["du"], s1["dv"],
                s2["au"], s2["av"], s2["du"], s2["dv"]
            )
            if res is None:
                continue

            iu, iv, t_on_1, s_on_2 = res
            if s_on_2 < -SNAP_TOL or s_on_2 > s2["len"] + SNAP_TOL:
                continue

            if extend_to_exterior and (not s1["is_ext"]) and s2["is_ext"] and t_on_1 <= 1e-6:
                tol_a = EXT_WALL_SNAP_TOL
            else:
                tol_a = SNAP_TOL

            dist_a = abs(t_on_1)
            if dist_a <= tol_a:
                if best_a is None or dist_a < best_a[0]:
                    best_a = (dist_a, (iu, iv))

            if extend_to_exterior and (not s1["is_ext"]) and s2["is_ext"] and t_on_1 >= s1["len"] - 1e-6:
                tol_b = EXT_WALL_SNAP_TOL
            else:
                tol_b = SNAP_TOL

            dist_b = abs(t_on_1 - s1["len"])
            if dist_b <= tol_b:
                if best_b is None or dist_b < best_b[0]:
                    best_b = (dist_b, (iu, iv))

        if best_a is not None:
            s1["au"], s1["av"] = best_a[1]
        if best_b is not None:
            s1["bu"], s1["bv"] = best_b[1]

    result_lines = []
    for seg in segments:
        if math.hypot(seg["bu"] - seg["au"], seg["bv"] - seg["av"]) > TOL_DIST:
            p_a = from_view_2d(seg["au"], seg["av"], origin, right_dir, up_dir)
            p_b = from_view_2d(seg["bu"], seg["bv"], origin, right_dir, up_dir)
            result_lines.append(Line.CreateBound(p_a, p_b))

    return result_lines


# ---------------------------------------------------------------------------
# WPF Configuration Dialog & Main Entry
# ---------------------------------------------------------------------------

class CoreCenterlineWindow(forms.WPFWindow):
    """Dialog to choose Plan/Section mode, Line Style, and exterior-extension option."""

    def __init__(self, xaml_path, active_view, style_names):
        super(CoreCenterlineWindow, self).__init__(xaml_path)
        self.result = None

        is_section = (active_view.ViewType == ViewType.Section)
        view_label = u"Mặt cắt (Section)" if is_section else u"Mặt bằng (Plan)"
        self.txt_status.Text = u"View hiện hành: {} ({}) • Revit 2024 • pyRevit 7.0".format(
            active_view.Name, view_label
        )

        if is_section:
            self.rb_mode_section.IsChecked = True
        else:
            self.rb_mode_plan.IsChecked = True

        selected_idx = 0
        exact_idx = None
        partial_idx = None
        for idx, name in enumerate(style_names):
            self.cb_line_style.Items.Add(name)
            low = name.lower()
            if exact_idx is None and low == u"1ts02-1":
                exact_idx = idx
            elif partial_idx is None and u"1ts02-1" in low:
                partial_idx = idx
        if exact_idx is not None:
            selected_idx = exact_idx
        elif partial_idx is not None:
            selected_idx = partial_idx
        if style_names:
            self.cb_line_style.SelectedIndex = selected_idx

        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

    def _on_run(self, sender, args):
        mode = 'section' if self.rb_mode_section.IsChecked else 'plan'
        style_name = self.cb_line_style.SelectedItem
        if not style_name:
            forms.alert(u"Vui lòng chọn một Line Style.", title=u"Core CenterLine")
            return
        self.result = {
            'mode': mode,
            'style_name': style_name,
        }
        self.Close()

    def _on_cancel(self, sender, args):
        self.result = None
        self.Close()


def main():
    active_view = doc.ActiveView
    if active_view is None or active_view.IsTemplate:
        forms.alert(u"Không tìm thấy Active View hợp lệ.", title=u"Core CenterLine", exitscript=True)

    line_styles = get_line_styles(doc)
    if not line_styles:
        forms.alert(u"Không tìm thấy Line Style nào trong project.", title=u"Core CenterLine", exitscript=True)

    xaml_path = script.get_bundle_file('ui.xaml')
    win = CoreCenterlineWindow(xaml_path, active_view, list(line_styles.keys()))
    win.ShowDialog()
    if not win.result:
        script.exit()

    cfg = win.result
    mode = cfg['mode']
    selected_style_name = cfg['style_name']
    chosen_style = line_styles[selected_style_name]
    extend_to_exterior = (mode == 'plan')

    if mode == 'section' and active_view.ViewType != ViewType.Section:
        forms.alert(
            u"Bạn đã chọn chế độ Mặt cắt (Section), nhưng View hiện hành '{}' không phải Section view.\n"
            u"Vui lòng mở một Section view hoặc chọn chế độ Mặt bằng.".format(active_view.Name),
            title=u"Core CenterLine",
            exitscript=True,
        )
    if mode == 'plan' and not is_valid_plan_view(active_view):
        forms.alert(
            u"Bạn đã chọn chế độ Mặt bằng (Plan), nhưng View hiện hành '{}' không phải View Mặt Bằng hợp lệ.\n"
            u"Vui lòng mở Floor Plan / Ceiling Plan / Area Plan hoặc chọn chế độ Mặt cắt.".format(active_view.Name),
            title=u"Core CenterLine",
            exitscript=True,
        )

    visible_walls = get_visible_walls_in_view(doc, active_view)
    if not visible_walls:
        forms.alert(u"Không có tường nào hiển thị trong view hiện tại.", title=u"Core CenterLine", exitscript=True)

    raw_items = []
    for wall in visible_walls:
        ln = (
            get_wall_core_line_in_section(wall, active_view)
            if mode == 'section'
            else get_wall_core_line_in_plan(wall, active_view)
        )
        if ln is not None:
            raw_items.append({
                "line": ln,
                "is_ext": is_exterior_wall(wall),
            })

    if not raw_items:
        forms.alert(
            u"Không trích xuất được đường Core Centerline nào từ các tường hiển thị.",
            title=u"Core CenterLine",
            exitscript=True,
        )

    origin, right_dir, up_dir = _get_view_frame(active_view, mode)
    merged_items = merge_collinear_connected_lines_2d(raw_items, origin, right_dir, up_dir)
    final_lines = trim_and_extend_intersections_2d(
        merged_items, origin, right_dir, up_dir, extend_to_exterior=extend_to_exterior
    )

    created_count = 0
    t = Transaction(doc, u"Draw Core CenterLines ({})".format(mode.upper()))
    t.Start()
    try:
        for ln in final_lines:
            detail_curve = doc.Create.NewDetailCurve(active_view, ln)
            if detail_curve is not None:
                try:
                    detail_curve.LineStyle = chosen_style
                except Exception as ex:
                    logger.debug("Khong gan duoc LineStyle {}: {}".format(selected_style_name, ex))
                created_count += 1
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(u"Lỗi khi vẽ Detail Line: {}".format(ex), title=u"Core CenterLine", exitscript=True)

    mode_label = u"Mặt cắt (Section)" if mode == 'section' else u"Mặt bằng (Plan)"
    forms.alert(
        u"Hoàn tất ({})!\n- View: {}\n- Tường hiển thị: {}\n- Detail Line đã vẽ: {}\n- Line Style: {}".format(
            mode_label, active_view.Name, len(visible_walls), created_count, selected_style_name
        ),
        title=u"Core CenterLine",
    )


if __name__ == "__main__":
    main()
