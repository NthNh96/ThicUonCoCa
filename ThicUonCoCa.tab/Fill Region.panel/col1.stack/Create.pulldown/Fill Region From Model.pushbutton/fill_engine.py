# -*- coding: utf-8 -*-
"""Revit API engine for Fill Region from Model (Host + Link).

Supports:
- Active Floor Plan, Ceiling Plan, Area Plan, Structural Plan, Section, Elevation, Detail
- Unified PickBox selection across BOTH Host model and Loaded Revit Link Instances
- Revit 2024+ FilteredElementCollector(doc, viewId, linkId) with Revit <=2023 fallback
- Solid transform (without double-transforming GeometryInstance) + View Range/Cut clipping
- Exact 2D projection of PlanarFaces (with holes) and CurvedFaces (triangulated silhouette)
- Single FilledRegion creation from Boolean-unioned or clean non-overlapping CurveLoops
"""
from __future__ import division, print_function

import math

from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    BooleanOperationsUtils,
    BoundingBoxIntersectsFilter,
    BuiltInCategory,
    BuiltInParameter,
    CategoryType,
    Color,
    CurveLoop,
    ElementId,
    FillPatternElement,
    FillPatternTarget,
    FilledRegion,
    FilledRegionType,
    FilteredElementCollector,
    GeometryInstance,
    GraphicsStyle,
    GraphicsStyleType,
    Group,
    Level,
    Line,
    Options,
    Outline,
    OverrideGraphicSettings,
    PlanarFace,
    PlanViewPlane,
    PlanViewRange,
    Plane,
    Reference,
    RevitLinkInstance,
    Sketch,
    Solid,
    SolidUtils,
    SubTransaction,
    Transaction,
    ViewDetailLevel,
    ViewPlan,
    ViewSection,
    ViewType,
    Wall,
    WallKind,
    XYZ,
)

from geom_union import (
    clean_short_edges,
    drop_collinear,
    normalize_shape,
    point_in_poly,
    poly_area,
    shapes_match_box,
    union_shapes_2d,
)


# ---------------------------------------------------------------------------
# Revit 2024+ ElementId compatibility
# ---------------------------------------------------------------------------

def get_id_val(elem_id):
    if elem_id is None:
        return -1
    val = getattr(elem_id, "Value", None)
    if val is not None:
        return int(val)
    return int(elem_id.IntegerValue)


def _bic_int(name):
    bic = getattr(BuiltInCategory, name, None)
    if bic is None:
        return None
    try:
        return int(bic)
    except Exception:
        try:
            return int(bic.value__)
        except Exception:
            return None


def _bic_set(names):
    res = set()
    for n in names:
        v = _bic_int(n)
        if v is not None:
            res.add(v)
    return res


# ---------------------------------------------------------------------------
# Supported Views & Category Groups
# ---------------------------------------------------------------------------

SUPPORTED_VIEW_TYPES = set([
    ViewType.FloorPlan,
    ViewType.CeilingPlan,
    ViewType.AreaPlan,
    ViewType.EngineeringPlan,
    ViewType.Section,
    ViewType.Elevation,
    ViewType.Detail,
])

PLAN_VIEW_TYPES = set([
    ViewType.FloorPlan,
    ViewType.CeilingPlan,
    ViewType.AreaPlan,
    ViewType.EngineeringPlan,
])


def is_supported_view(view):
    return view is not None and view.ViewType in SUPPORTED_VIEW_TYPES


def is_plan_view(view):
    return view is not None and view.ViewType in PLAN_VIEW_TYPES


BLOCKED_CAT_IDS = _bic_set([
    "OST_FilledRegion",
    "OST_MaskingRegion",
    "OST_Grids",
    "OST_Levels",
    "OST_Dimensions",
    "OST_Cameras",
    "OST_Viewers",
    "OST_ElevationMarks",
    "OST_SectionBox",
    "OST_ScopeBoxes",
    "OST_VolumeOfInterest",
    "OST_CLines",
    "OST_ReferencePlanes",
    "OST_Lines",
    "OST_DetailComponents",
    "OST_RasterImages",
    "OST_ImportObjectStyles",
    "OST_RVTLinks",
    "OST_Rooms",
    "OST_RoomTags",
    "OST_Areas",
    "OST_AreaTags",
    "OST_MEPSpaces",
    "OST_MEPSpaceTags",
    "OST_Mass",
    "OST_ShaftOpening",
    "OST_ArcWallRectOpening",
    "OST_SWallRectOpening",
    "OST_FloorOpening",
    "OST_RoofOpening",
    "OST_CeilingOpening",
    "OST_ColumnOpening",
    "OST_StructuralFramingOpening",
    "OST_AnalyticalNodes",
    "OST_Matchline",
    "OST_IOSModelGroups",
])


# (key, label_vi, bic_names, default_plan, default_section)
CATEGORY_GROUPS = [
    (
        u"walls",
        u"Tường & Vách kính (Walls)",
        ["OST_Walls", "OST_CurtainWallPanels", "OST_CurtainWallMullions", "OST_StackedWalls"],
        True,
        True,
    ),
    (
        u"str_cols",
        u"Cột kết cấu (Structural Columns)",
        ["OST_StructuralColumns"],
        True,
        True,
    ),
    (
        u"arch_cols",
        u"Cột kiến trúc (Columns)",
        ["OST_Columns"],
        True,
        True,
    ),
    (
        u"framing",
        u"Dầm / Giằng (Structural Framing)",
        ["OST_StructuralFraming"],
        True,
        True,
    ),
    (
        u"floors",
        u"Sàn (Floors)",
        ["OST_Floors"],
        False,
        True,
    ),
    (
        u"foundations",
        u"Móng (Structural Foundations)",
        ["OST_StructuralFoundation"],
        True,
        True,
    ),
    (
        u"ceilings",
        u"Trần (Ceilings)",
        ["OST_Ceilings"],
        False,
        True,
    ),
    (
        u"roofs",
        u"Mái (Roofs)",
        ["OST_Roofs"],
        False,
        True,
    ),
    (
        u"stairs",
        u"Cầu thang & Ram (Stairs / Ramps)",
        [
            "OST_Stairs",
            "OST_StairsRuns",
            "OST_StairsLandings",
            "OST_StairsStringerCarriage",
            "OST_Ramps",
        ],
        True,
        True,
    ),
    (
        u"doors_windows",
        u"Cửa đi & Cửa sổ (Doors / Windows)",
        ["OST_Doors", "OST_Windows"],
        False,
        False,
    ),
    (
        u"generic",
        u"Generic Models",
        ["OST_GenericModel"],
        True,
        True,
    ),
    (
        u"furniture",
        u"Nội thất & Tủ kệ (Furniture / Casework)",
        ["OST_Furniture", "OST_FurnitureSystems", "OST_Casework"],
        False,
        False,
    ),
    (
        u"mep",
        u"Thiết bị & MEP (Equipment / Pipes / Ducts)",
        [
            "OST_MechanicalEquipment",
            "OST_ElectricalEquipment",
            "OST_PlumbingFixtures",
            "OST_SpecialityEquipment",
            "OST_PipeCurves",
            "OST_PipeFitting",
            "OST_PipeAccessory",
            "OST_DuctCurves",
            "OST_DuctFitting",
            "OST_DuctAccessory",
            "OST_CableTray",
            "OST_CableTrayFitting",
            "OST_Conduit",
            "OST_ConduitFitting",
            "OST_LightingFixtures",
            "OST_Sprinklers",
            "OST_FlexPipeCurves",
            "OST_FlexDuctCurves",
        ],
        False,
        False,
    ),
    (
        u"other",
        u"Đối tượng Model khác (Railings, Parts...)",
        [],
        False,
        False,
    ),
]

_GROUP_CAT_IDS = {}
_ALL_KNOWN_GROUP_CAT_IDS = set()
for _gkey, _glabel, _gnms, _dp, _ds in CATEGORY_GROUPS:
    _ids = _bic_set(_gnms)
    _GROUP_CAT_IDS[_gkey] = _ids
    _ALL_KNOWN_GROUP_CAT_IDS.update(_ids)


def default_category_keys_for_view(view):
    plan = is_plan_view(view)
    return [g[0] for g in CATEGORY_GROUPS if (g[3] if plan else g[4])]


def is_element_valid_model(elem, allowed_group_keys=None):
    """Return True if elem is a valid 3D model element matching allowed_group_keys."""
    if elem is None:
        return False
    if isinstance(elem, (RevitLinkInstance, Group)):
        return False
    cat = elem.Category
    if cat is None:
        return False
    try:
        if cat.CategoryType != CategoryType.Model:
            return False
    except Exception:
        pass
    cat_id = get_id_val(cat.Id)
    if cat_id in BLOCKED_CAT_IDS:
        return False

    if allowed_group_keys is None:
        return True

    for gk in allowed_group_keys:
        if gk == u"other":
            if cat_id not in _ALL_KNOWN_GROUP_CAT_IDS:
                return True
        else:
            if cat_id in _GROUP_CAT_IDS.get(gk, ()):
                return True
    return False


# ---------------------------------------------------------------------------
# Filled Region Types & Active Links
# ---------------------------------------------------------------------------

def get_filled_region_types(doc):
    """Return sorted list of (name, FilledRegionType)."""
    types = list(FilteredElementCollector(doc).OfClass(FilledRegionType))
    items = []
    for t in types:
        name = None
        try:
            p = t.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if p and p.AsString():
                name = p.AsString()
        except Exception:
            pass
        if not name:
            try:
                name = t.Name
            except Exception:
                name = u"FilledRegionType {}".format(get_id_val(t.Id))
        items.append((name, t))
    items.sort(key=lambda x: x[0].lower())
    return items


def get_visible_loaded_links(doc, view):
    """Return list of loaded RevitLinkInstance objects visible in view."""
    result = []
    try:
        col = FilteredElementCollector(doc, view.Id).OfClass(RevitLinkInstance)
        for inst in col:
            try:
                ldoc = inst.GetLinkDocument()
                if ldoc is not None:
                    result.append(inst)
            except Exception:
                continue
    except Exception:
        pass
    return result


# ---------------------------------------------------------------------------
# View Coordinate Frame & Depth Range
# ---------------------------------------------------------------------------

def _get_level_elevation(doc, level):
    if level is None:
        return None
    try:
        return float(level.ProjectElevation)
    except Exception:
        try:
            return float(level.Elevation)
        except Exception:
            return None


def _resolve_plan_range_elevation(doc, view, vr, plane_enum, all_levels_sorted):
    try:
        lid = vr.GetLevelId(plane_enum)
        offset = float(vr.GetOffset(plane_enum))
    except Exception:
        return None

    if lid is None or lid == ElementId.InvalidElementId:
        return None
    if lid == PlanViewRange.Unlimited:
        return None

    gen_lvl = getattr(view, "GenLevel", None)
    base_z = None

    if lid == PlanViewRange.Current:
        base_z = _get_level_elevation(doc, gen_lvl)
    elif lid == PlanViewRange.LevelAbove:
        cur_z = _get_level_elevation(doc, gen_lvl)
        if cur_z is not None:
            for z in all_levels_sorted:
                if z > cur_z + 1e-4:
                    base_z = z
                    break
    elif lid == PlanViewRange.LevelBelow:
        cur_z = _get_level_elevation(doc, gen_lvl)
        if cur_z is not None:
            for z in reversed(all_levels_sorted):
                if z < cur_z - 1e-4:
                    base_z = z
                    break
    else:
        lvl = doc.GetElement(lid)
        base_z = _get_level_elevation(doc, lvl)

    if base_z is None:
        return None
    return base_z + offset


class ViewFrame(object):
    """Orthonormal coordinate frame and visible depth range [w_min, w_max] of ActiveView."""

    def __init__(self, doc, view):
        self.doc = doc
        self.view = view
        self.origin = view.Origin
        self.normal = view.ViewDirection.Normalize()
        self.right = view.RightDirection.Normalize()
        self.up = view.UpDirection.Normalize()

        # Guarantee right-handed frame: right x up == normal
        if self.right.CrossProduct(self.up).DotProduct(self.normal) < 0.0:
            self.right = self.right.Negate()

        self.plane = Plane.CreateByNormalAndOrigin(self.normal, self.origin)
        self.w_min, self.w_cut, self.w_max = self._compute_depth_range(doc, view)

    def _compute_depth_range(self, doc, view):
        """Return (w_min, w_cut, w_max) along self.normal where visible elements live.

        - w_min: back / view-depth limit
        - w_cut: cut plane (solids straddling w_cut are sliced at w_cut)
        - w_max: outer front visibility limit (TopClipPlane on FloorPlan so overhead
          beams/cabinets visible in view aren't discarded; equals w_cut on Sections)
        """
        # Plan Views (FloorPlan, EngineeringPlan, AreaPlan, CeilingPlan)
        if isinstance(view, ViewPlan):
            try:
                vr = view.GetViewRange()
                levels = list(FilteredElementCollector(doc).OfClass(Level))
                zs = sorted([z for z in (_get_level_elevation(doc, lv) for lv in levels) if z is not None])

                cut_z = _resolve_plan_range_elevation(doc, view, vr, PlanViewPlane.CutPlane, zs)
                bot_z = _resolve_plan_range_elevation(doc, view, vr, PlanViewPlane.BottomClipPlane, zs)
                top_z = _resolve_plan_range_elevation(doc, view, vr, PlanViewPlane.TopClipPlane, zs)
                dep_z = _resolve_plan_range_elevation(doc, view, vr, PlanViewPlane.ViewDepthPlane, zs)

                if self.normal.Z >= 0.0:
                    # FloorPlan / StructuralPlan / AreaPlan: looking down (-Z), normal = +Z
                    w_cut = (cut_z - self.origin.Z) if cut_z is not None else 1e6
                    w_max = (top_z - self.origin.Z) if top_z is not None else w_cut
                    if w_max < w_cut:
                        w_max = w_cut
                    low_cands = [z for z in (bot_z, dep_z) if z is not None]
                    if dep_z is None and vr.GetLevelId(PlanViewPlane.ViewDepthPlane) == PlanViewRange.Unlimited:
                        w_min = -1e6
                    elif low_cands:
                        w_min = min(low_cands) - self.origin.Z
                    else:
                        w_min = -1e6
                    if w_min > w_cut:
                        w_min = w_cut - 10.0
                    return (w_min, w_cut, w_max)
                else:
                    # CeilingPlan (RCP): looking up (+Z), normal = -Z
                    # w = -(Z - origin.Z)
                    w_cut = -(cut_z - self.origin.Z) if cut_z is not None else 1e6
                    w_max = w_cut
                    high_cands = [z for z in (top_z, dep_z) if z is not None]
                    if dep_z is None and vr.GetLevelId(PlanViewPlane.ViewDepthPlane) == PlanViewRange.Unlimited:
                        w_min = -1e6
                    elif high_cands:
                        w_min = -(max(high_cands) - self.origin.Z)
                    else:
                        w_min = -1e6
                    if w_min > w_cut:
                        w_min = w_cut - 10.0
                    return (w_min, w_cut, w_max)
            except Exception:
                return (-1e6, 1e6, 1e6)

        # Section / Elevation / Detail
        try:
            cb = view.CropBox
            if cb is not None and cb.Transform is not None:
                p_front = cb.Transform.OfPoint(XYZ(0.0, 0.0, cb.Max.Z))
                p_back = cb.Transform.OfPoint(XYZ(0.0, 0.0, cb.Min.Z))
                w_front = (p_front - self.origin).DotProduct(self.normal)
                w_back = (p_back - self.origin).DotProduct(self.normal)
                w_max = max(w_front, w_back)
                w_min = min(w_front, w_back)

                # Check if Far Clipping is disabled (0 = No Clip)
                far_clip_active = True
                try:
                    p_fc = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING)
                    if p_fc is not None and p_fc.AsInteger() == 0:
                        far_clip_active = False
                except Exception:
                    pass
                if not far_clip_active:
                    w_min = -1e6
                return (w_min, w_max, w_max)
        except Exception:
            pass

        return (-1e6, 1e6, 1e6)

    def to_uvw(self, pt):
        d = pt - self.origin
        return (
            float(d.DotProduct(self.right)),
            float(d.DotProduct(self.up)),
            float(d.DotProduct(self.normal)),
        )

    def to_uv(self, pt):
        d = pt - self.origin
        return (
            float(d.DotProduct(self.right)),
            float(d.DotProduct(self.up)),
        )

    def uv_to_xyz(self, u, v, w=0.0):
        return self.origin + self.right * float(u) + self.up * float(v) + self.normal * float(w)

    def bbox_to_uvw_bounds(self, bb, transform=None):
        """Transform 8 corners of BoundingBoxXYZ into (u_min, v_min, w_min, u_max, v_max, w_max)."""
        if bb is None:
            return None
        mn = bb.Min
        mx = bb.Max
        bb_tf = bb.Transform
        corners = [
            XYZ(mn.X, mn.Y, mn.Z),
            XYZ(mx.X, mn.Y, mn.Z),
            XYZ(mn.X, mx.Y, mn.Z),
            XYZ(mx.X, mx.Y, mn.Z),
            XYZ(mn.X, mn.Y, mx.Z),
            XYZ(mx.X, mn.Y, mx.Z),
            XYZ(mn.X, mx.Y, mx.Z),
            XYZ(mx.X, mx.Y, mx.Z),
        ]
        u_min = v_min = w_min = 1e18
        u_max = v_max = w_max = -1e18
        for c in corners:
            p = bb_tf.OfPoint(c) if (bb_tf is not None and not bb_tf.IsIdentity) else c
            if transform is not None and not transform.IsIdentity:
                p = transform.OfPoint(p)
            u, v, w = self.to_uvw(p)
            if u < u_min:
                u_min = u
            if u > u_max:
                u_max = u
            if v < v_min:
                v_min = v
            if v > v_max:
                v_max = v
            if w < w_min:
                w_min = w
            if w > w_max:
                w_max = w
        return (u_min, v_min, w_min, u_max, v_max, w_max)

    def build_link_outline(self, box_uv, link_tf):
        """Build an Outline in link_doc coordinates covering box_uv x [w_min, w_max]."""
        u0, v0, u1, v1 = box_uv
        w0 = max(self.w_min, -500.0)
        w1 = min(self.w_max, 500.0)
        if w1 < w0:
            w0, w1 = -500.0, 500.0
        inv_tf = link_tf.Inverse if (link_tf is not None and not link_tf.IsIdentity) else None
        xs, ys, zs = [], [], []
        for u in (u0, u1):
            for v in (v0, v1):
                for w in (w0, w1):
                    p = self.uv_to_xyz(u, v, w)
                    if inv_tf is not None:
                        p = inv_tf.OfPoint(p)
                    xs.append(p.X)
                    ys.append(p.Y)
                    zs.append(p.Z)
        pad = 0.05
        return Outline(
            XYZ(min(xs) - pad, min(ys) - pad, min(zs) - pad),
            XYZ(max(xs) + pad, max(ys) + pad, max(zs) + pad),
        )


def is_picked_box_point_click(picked_box, vframe, view_scale=100):
    """Return True if the user clicked (or barely moved < ~2mm on paper) rather than dragged a box."""
    u0, v0 = vframe.to_uv(picked_box.Min)
    u1, v1 = vframe.to_uv(picked_box.Max)
    click_thresh = max(0.01, float(view_scale or 100) * 2.0 / 304.8)
    return abs(u1 - u0) <= click_thresh and abs(v1 - v0) <= click_thresh


def picked_box_to_uv(picked_box, vframe, view_scale=100):
    """Convert Revit PickedBox to normalized (u_min, v_min, u_max, v_max)."""
    u0, v0 = vframe.to_uv(picked_box.Min)
    u1, v1 = vframe.to_uv(picked_box.Max)
    umin, umax = (u0, u1) if u0 <= u1 else (u1, u0)
    vmin, vmax = (v0, v1) if v0 <= v1 else (v1, v0)
    # If user clicked a tiny box/point, give a small click radius (~1.2 mm on paper)
    min_span = max(0.004, float(view_scale or 100) * 1.2 / 304.8)
    click_thresh = max(0.01, float(view_scale or 100) * 2.0 / 304.8)
    if (umax - umin) <= click_thresh and (vmax - vmin) <= click_thresh:
        cu = 0.5 * (umin + umax)
        cv = 0.5 * (vmin + vmax)
        umin, umax = cu - min_span, cu + min_span
        vmin, vmax = cv - min_span, cv + min_span
    return (umin, vmin, umax, vmax)


# ---------------------------------------------------------------------------
# Solid Extraction, Clipping & 2D Projection
# ---------------------------------------------------------------------------

def _collect_solids_recursive(geom_elem, base_tf, out_solids):
    """Collect Solids from GeometryElement applying base_tf ONCE (no double transform)."""
    if geom_elem is None:
        return
    for obj in geom_elem:
        if isinstance(obj, Solid):
            try:
                if obj.Volume > 1e-9 and obj.Faces.Size > 0:
                    if base_tf is not None and not base_tf.IsIdentity:
                        try:
                            s = SolidUtils.CreateTransformed(obj, base_tf)
                            if s is not None and s.Volume > 1e-9:
                                out_solids.append((s, None))
                            else:
                                out_solids.append((obj, base_tf))
                        except Exception:
                            out_solids.append((obj, base_tf))
                    else:
                        out_solids.append((obj, None))
            except Exception:
                pass
        elif isinstance(obj, GeometryInstance):
            try:
                # GetInstanceGeometry() already includes obj.Transform!
                inst_geom = obj.GetInstanceGeometry()
                if inst_geom is not None:
                    _collect_solids_recursive(inst_geom, base_tf, out_solids)
            except Exception:
                pass


def _extract_raw_solids_from_element(elem, view, is_linked=False, link_tf=None):
    """Extract list of (Solid, fallback_tf_or_None) in Host world coordinates."""
    solids = []
    if elem is None:
        return solids

    # Handle Curtain Walls by collecting their Panels + Mullions if needed
    if isinstance(elem, Wall):
        try:
            if elem.WallType is not None and elem.WallType.Kind == WallKind.Curtain:
                cg = elem.CurtainGrid
                if cg is not None:
                    ed = elem.Document
                    sub_ids = list(cg.GetPanelIds()) + list(cg.GetMullionIds())
                    for sid in sub_ids:
                        sub_el = ed.GetElement(sid)
                        if sub_el is not None:
                            solids.extend(
                                _extract_raw_solids_from_element(
                                    sub_el, view, is_linked=is_linked, link_tf=link_tf
                                )
                            )
                    if solids:
                        return solids
        except Exception:
            pass

    # For Host element: try view geometry first (honors view detail/cuts)
    if not is_linked and view is not None:
        try:
            opts = Options()
            opts.View = view
            opts.ComputeReferences = False
            opts.IncludeNonVisibleObjects = False
            g = elem.get_Geometry(opts)
            _collect_solids_recursive(g, None, solids)
        except Exception:
            solids = []

    # Fallback (and primary path for Linked elements): Fine detail 3D geometry
    if not solids:
        try:
            opts = Options()
            opts.DetailLevel = ViewDetailLevel.Fine
            opts.ComputeReferences = False
            opts.IncludeNonVisibleObjects = False
            g = elem.get_Geometry(opts)
            _collect_solids_recursive(g, link_tf, solids)
        except Exception:
            pass

    return solids


def _clip_solid_to_view_depth(solid, vframe):
    """Clip a world-space Solid to [vframe.w_min, vframe.w_cut / vframe.w_max].

    BooleanOperationsUtils.CutWithHalfSpace KEEPS the positive side of the plane normal.
    On Floor Plans, solids straddling w_cut are clipped at w_cut, while overhead solids
    lying cleanly between w_cut and w_max (TopClipPlane) are preserved.
    """
    if solid is None or solid.Volume <= 1e-9:
        return None

    bb = None
    try:
        bb = solid.GetBoundingBox()
    except Exception:
        bb = None

    front_limit = vframe.w_cut
    if bb is not None:
        bounds = vframe.bbox_to_uvw_bounds(bb, None)
        if bounds is not None:
            _, _, sw_min, _, _, sw_max = bounds
            # Completely outside overall visible depth range [w_min, w_max]
            if sw_max < vframe.w_min - 1e-3 or sw_min > vframe.w_max + 1e-3:
                return None
            # Overhead solid cleanly above w_cut (between w_cut and w_max): keep up to w_max
            if sw_min >= vframe.w_cut - 1e-4 and vframe.w_max > vframe.w_cut + 1e-4:
                front_limit = vframe.w_max
            # Completely inside [w_min, front_limit] -> no cut needed!
            if sw_min >= vframe.w_min - 1e-4 and sw_max <= front_limit + 1e-4:
                return solid

    cur = solid
    # Cut away front part (w > front_limit): keep w <= front_limit -> normal = -vframe.normal
    if front_limit < 1e5:
        try:
            cut_origin = vframe.origin + vframe.normal * front_limit
            front_plane = Plane.CreateByNormalAndOrigin(vframe.normal.Negate(), cut_origin)
            clipped = BooleanOperationsUtils.CutWithHalfSpace(cur, front_plane)
            if clipped is not None:
                if clipped.Volume <= 1e-9 or clipped.Faces.Size == 0:
                    return None
                cur = clipped
        except Exception:
            pass

    # Cut away back part (w < w_min): keep w >= w_min -> normal = +vframe.normal
    if vframe.w_min > -1e5:
        try:
            back_origin = vframe.origin + vframe.normal * vframe.w_min
            back_plane = Plane.CreateByNormalAndOrigin(vframe.normal, back_origin)
            clipped = BooleanOperationsUtils.CutWithHalfSpace(cur, back_plane)
            if clipped is not None:
                if clipped.Volume <= 1e-9 or clipped.Faces.Size == 0:
                    return None
                cur = clipped
        except Exception:
            pass

    return cur


def _curveloop_to_uv(curve_loop, vframe, tf=None):
    """Project a Revit CurveLoop to a 2D (u, v) polygon."""
    pts = []
    for c in curve_loop:
        try:
            if isinstance(c, Line):
                seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
            else:
                seq = list(c.Tessellate())
        except Exception:
            try:
                seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
            except Exception:
                continue
        for p in seq:
            if tf is not None:
                p = tf.OfPoint(p)
            uv = vframe.to_uv(p)
            if (
                not pts
                or abs(pts[-1][0] - uv[0]) > 1e-7
                or abs(pts[-1][1] - uv[1]) > 1e-7
            ):
                pts.append(uv)
    if (
        len(pts) > 1
        and abs(pts[0][0] - pts[-1][0]) <= 1e-7
        and abs(pts[0][1] - pts[-1][1]) <= 1e-7
    ):
        pts.pop()
    return drop_collinear(pts)


def _planar_face_to_shapes(face, vframe, tf=None):
    """Extract (outer_ccw, [hole_cw, ...]) shapes from a PlanarFace."""
    raw_loops = []
    try:
        edge_loops = face.GetEdgesAsCurveLoops()
    except Exception:
        return []

    for lp in edge_loops:
        pts = _curveloop_to_uv(lp, vframe, tf=tf)
        if len(pts) >= 3:
            a = abs(poly_area(pts))
            if a > 1e-6:
                raw_loops.append((a, pts))

    if not raw_loops:
        return []

    if len(raw_loops) == 1:
        shp = normalize_shape(raw_loops[0][1], [])
        return [shp] if shp is not None else []

    # Sort descending by area and classify containment (outer vs holes)
    raw_loops.sort(key=lambda x: -x[0])
    outers = []
    holes_for = {}
    for _, pts in raw_loops:
        # Check if pts lies inside an existing outer loop
        parent_idx = -1
        test_pt = pts[0]
        for idx, o_pts in enumerate(outers):
            if point_in_poly(test_pt, o_pts):
                parent_idx = idx
                break
        if parent_idx >= 0:
            holes_for.setdefault(parent_idx, []).append(pts)
        else:
            outers.append(pts)

    shapes = []
    for idx, o_pts in enumerate(outers):
        shp = normalize_shape(o_pts, holes_for.get(idx, []))
        if shp is not None:
            shapes.append(shp)
    return shapes


def _curved_face_to_shapes(face, vframe, tf=None, lod=0.35):
    """Project a non-planar face (cylinder, cone, revolved, etc.) via triangulation."""
    shapes = []
    try:
        mesh = face.Triangulate(lod)
    except Exception:
        try:
            mesh = face.Triangulate()
        except Exception:
            return shapes

    if mesh is None:
        return shapes

    front_tris = []
    all_tris = []
    for i in range(mesh.NumTriangles):
        tri = mesh.get_Triangle(i)
        p0 = tri.get_Vertex(0)
        p1 = tri.get_Vertex(1)
        p2 = tri.get_Vertex(2)
        if tf is not None:
            p0 = tf.OfPoint(p0)
            p1 = tf.OfPoint(p1)
            p2 = tf.OfPoint(p2)
        uv0 = vframe.to_uv(p0)
        uv1 = vframe.to_uv(p1)
        uv2 = vframe.to_uv(p2)
        pts = [uv0, uv1, uv2]
        a = poly_area(pts)
        if abs(a) <= 1e-6:
            continue
        if a > 0.0:
            front_tris.append((pts, []))
        all_tris.append((pts if a > 0.0 else list(reversed(pts)), []))

    return front_tris if front_tris else all_tris


def extract_2d_shapes_from_element(elem, vframe, is_linked=False, link_tf=None, clip_to_view=True):
    """Extract normalized 2D shapes [(outer_ccw, [hole_cw, ...]), ...] for 1 element."""
    solids = _extract_raw_solids_from_element(
        elem, vframe.view, is_linked=is_linked, link_tf=link_tf
    )
    if not solids:
        return []

    view_normal = vframe.normal
    all_shapes = []

    for solid, fallback_tf in solids:
        work_solid = solid
        if clip_to_view and fallback_tf is None:
            work_solid = _clip_solid_to_view_depth(solid, vframe)
            if work_solid is None:
                continue

        front_shapes = []
        back_shapes = []

        for face in work_solid.Faces:
            if isinstance(face, PlanarFace):
                n = face.FaceNormal
                if fallback_tf is not None:
                    n = fallback_tf.OfVector(n).Normalize()
                dot = n.DotProduct(view_normal)
                if abs(dot) <= 1e-4:
                    continue
                shps = _planar_face_to_shapes(face, vframe, tf=fallback_tf)
                if dot > 0.0:
                    front_shapes.extend(shps)
                else:
                    back_shapes.extend(shps)
            else:
                shps = _curved_face_to_shapes(face, vframe, tf=fallback_tf)
                front_shapes.extend(shps)

        # Union of front-facing surfaces equals exact silhouette of any closed solid
        chosen = front_shapes if front_shapes else back_shapes
        all_shapes.extend(chosen)

    return all_shapes


# ---------------------------------------------------------------------------
# Live Highlight Helpers (Host + Link via Selection.SetReferences)
# ---------------------------------------------------------------------------

def make_element_reference(elem, link_inst=None):
    """Create a Revit Reference usable with Selection.SetReferences for Host or Link."""
    if elem is None:
        return None
    try:
        local_ref = Reference(elem)
        if link_inst is not None:
            return local_ref.CreateLinkReference(link_inst)
        return local_ref
    except Exception:
        return None


def clear_selection_highlight(uidoc):
    """Clear any temporary selection highlight cleanly (Host + Link)."""
    if uidoc is None:
        return
    try:
        uidoc.Selection.SetReferences(List[Reference]())
    except Exception:
        pass
    try:
        uidoc.Selection.SetElementIds(List[ElementId]())
    except Exception:
        pass
    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def apply_references_highlight(uidoc, refs, host_elem_ids=None):
    """Temporarily highlight both Host and Linked elements in Revit's active view."""
    if uidoc is None:
        return
    ref_list = List[Reference]()
    for r in refs:
        if r is not None:
            ref_list.Add(r)
    highlighted = False
    try:
        uidoc.Selection.SetReferences(ref_list)
        highlighted = True
    except Exception:
        highlighted = False

    if not highlighted and host_elem_ids is not None:
        try:
            id_list = List[ElementId]()
            for eid in host_elem_ids:
                if eid is not None:
                    id_list.Add(eid)
            uidoc.Selection.SetElementIds(id_list)
        except Exception:
            pass

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def _get_category_name(elem):
    try:
        if elem is not None and elem.Category is not None and elem.Category.Name:
            return elem.Category.Name
    except Exception:
        pass
    return u"Model"


class PickBoxSession(object):
    """Interactive PickBox selection session supporting Host + Link with live highlight.

    Caches visible Host + Link candidate bounding boxes once so repeated box sweeps
    (Add / Subtract) immediately highlight matching elements in Revit UI.
    """

    def __init__(
        self,
        doc,
        vframe,
        include_host=True,
        include_link=True,
        allowed_group_keys=None,
        clip_to_view=True,
        selected_link_ids=None,
    ):
        self.doc = doc
        self.vframe = vframe
        self.include_host = include_host
        self.include_link = include_link
        self.allowed_group_keys = allowed_group_keys
        self.clip_to_view = clip_to_view
        self.selected_link_ids = selected_link_ids

        # Cached candidates: list of dicts
        # {key, elem, is_linked, link_inst, link_tf, link_title, bounds_uvw, shapes_cache}
        self._candidates = []
        # Selected map: key -> {ref, elem_id, shapes, is_linked, link_title, cat_name}
        self._selected = {}
        self._indexed = False

    def _ensure_indexed(self):
        if self._indexed:
            return
        self._indexed = True
        view = self.vframe.view
        seen_cand = set()

        # 1. Host candidates visible in active view
        if self.include_host:
            host_col = (
                FilteredElementCollector(self.doc, view.Id)
                .WhereElementIsNotElementType()
            )
            for elem in host_col:
                if not is_element_valid_model(elem, self.allowed_group_keys):
                    continue
                key = (0, get_id_val(elem.Id))
                if key in seen_cand:
                    continue
                bb = elem.get_BoundingBox(view)
                if bb is None:
                    bb = elem.get_BoundingBox(None)
                bounds = self.vframe.bbox_to_uvw_bounds(bb, None)
                if bounds is None:
                    continue
                seen_cand.add(key)
                self._candidates.append({
                    "key": key,
                    "elem": elem,
                    "is_linked": False,
                    "link_inst": None,
                    "link_tf": None,
                    "link_title": u"",
                    "bounds": bounds,
                    "shapes": None,
                })

        # 2. Linked candidates visible in active view
        if self.include_link:
            link_instances = get_visible_loaded_links(self.doc, view)
            for link_inst in link_instances:
                lid_val = get_id_val(link_inst.Id)
                if self.selected_link_ids is not None and lid_val not in self.selected_link_ids:
                    continue
                link_doc = link_inst.GetLinkDocument()
                if link_doc is None:
                    continue
                link_tf = link_inst.GetTotalTransform()
                try:
                    link_title = link_doc.Title
                except Exception:
                    link_title = u"Link"

                link_elems = None
                used_2024_collector = False
                try:
                    link_elems = (
                        FilteredElementCollector(self.doc, view.Id, link_inst.Id)
                        .WhereElementIsNotElementType()
                        .ToElements()
                    )
                    used_2024_collector = True
                except Exception:
                    link_elems = None

                if link_elems is None:
                    try:
                        link_elems = (
                            FilteredElementCollector(link_doc)
                            .WhereElementIsNotElementType()
                            .ToElements()
                        )
                    except Exception:
                        link_elems = []

                for lelem in link_elems:
                    if not is_element_valid_model(lelem, self.allowed_group_keys):
                        continue
                    key = (lid_val, get_id_val(lelem.Id))
                    if key in seen_cand:
                        continue
                    bb = lelem.get_BoundingBox(None)
                    bounds = self.vframe.bbox_to_uvw_bounds(bb, link_tf)
                    if bounds is None:
                        continue
                    if not used_2024_collector or self.clip_to_view:
                        _, _, ew_min, _, _, ew_max = bounds
                        if ew_max < self.vframe.w_min - 1e-2 or ew_min > self.vframe.w_max + 1e-2:
                            continue
                    seen_cand.add(key)
                    self._candidates.append({
                        "key": key,
                        "elem": lelem,
                        "is_linked": True,
                        "link_inst": link_inst,
                        "link_tf": link_tf,
                        "link_title": link_title,
                        "bounds": bounds,
                        "shapes": None,
                    })

    def _get_candidate_shapes(self, cand):
        if cand["shapes"] is None:
            cand["shapes"] = extract_2d_shapes_from_element(
                cand["elem"],
                self.vframe,
                is_linked=cand["is_linked"],
                link_tf=cand["link_tf"],
                clip_to_view=self.clip_to_view,
            )
        return cand["shapes"]

    def add_box(self, box_uv, enclosing=False):
        """Add all matching Host + Link elements inside box_uv. Returns count newly added."""
        self._ensure_indexed()
        added = 0
        boxes = [box_uv]
        for cand in self._candidates:
            key = cand["key"]
            if key in self._selected:
                continue
            if not _uv_bounds_match_any_box(cand["bounds"], boxes, enclosing=False, tol=0.05):
                continue
            shps = self._get_candidate_shapes(cand)
            if not shps:
                continue
            if shapes_match_box(shps, box_uv, enclosing=enclosing):
                ref = make_element_reference(cand["elem"], cand["link_inst"])
                self._selected[key] = {
                    "ref": ref,
                    "elem_id": cand["elem"].Id,
                    "shapes": shps,
                    "is_linked": cand["is_linked"],
                    "link_title": cand["link_title"],
                    "cat_name": _get_category_name(cand["elem"]),
                }
                added += 1
        return added

    def remove_box(self, box_uv, enclosing=False):
        """Remove currently selected Host + Link elements matching box_uv. Returns count removed."""
        if not self._selected:
            return 0
        to_remove = []
        for key, item in self._selected.items():
            if shapes_match_box(item["shapes"], box_uv, enclosing=enclosing):
                to_remove.append(key)
        for key in to_remove:
            del self._selected[key]
        return len(to_remove)

    def clear(self):
        self._selected.clear()

    def count(self):
        return len(self._selected)

    def apply_highlight(self, uidoc):
        refs = [item["ref"] for item in self._selected.values() if item["ref"] is not None]
        host_ids = [
            item["elem_id"]
            for item in self._selected.values()
            if not item["is_linked"] and item["elem_id"] is not None
        ]
        apply_references_highlight(uidoc, refs, host_elem_ids=host_ids)

    def get_results(self):
        """Return (all_shapes, stats_dict) for all currently selected elements."""
        all_shapes = []
        host_count = 0
        link_count = 0
        link_names = set()
        cat_counts = {}

        for item in self._selected.values():
            all_shapes.extend(item["shapes"])
            if item["is_linked"]:
                link_count += 1
                if item["link_title"]:
                    link_names.add(item["link_title"])
            else:
                host_count += 1
            cname = item["cat_name"]
            cat_counts[cname] = cat_counts.get(cname, 0) + 1

        return all_shapes, {
            "host_count": host_count,
            "link_count": link_count,
            "link_names": sorted(list(link_names)),
            "category_counts": cat_counts,
        }


# ---------------------------------------------------------------------------
# Host + Link PickBox Collector
# ---------------------------------------------------------------------------

def _uv_bounds_match_any_box(bounds_uvw, boxes_uv, enclosing=False, tol=1e-3):
    u0, v0, _, u1, v1, _ = bounds_uvw
    for bu0, bv0, bu1, bv1 in boxes_uv:
        if enclosing:
            if (
                u0 >= bu0 - tol
                and u1 <= bu1 + tol
                and v0 >= bv0 - tol
                and v1 <= bv1 + tol
            ):
                return True
        else:
            if not (u1 < bu0 - tol or bu1 < u0 - tol or v1 < bv0 - tol or bv1 < v0 - tol):
                return True
    return False


def _shapes_match_any_box(shapes, boxes_uv, enclosing=False):
    for box_uv in boxes_uv:
        if shapes_match_box(shapes, box_uv, enclosing=enclosing):
            return True
    return False


def collect_shapes_by_pick_boxes(
    doc,
    vframe,
    boxes_uv,
    include_host=True,
    include_link=True,
    allowed_group_keys=None,
    enclosing=False,
    clip_to_view=True,
    selected_link_ids=None,
):
    """Collect matching Host + Linked elements inside boxes_uv and return:
    (all_shapes, stats_dict).
    """
    view = vframe.view
    all_shapes = []
    seen_keys = set()
    host_count = 0
    link_count = 0
    link_names_used = set()

    if not boxes_uv:
        return all_shapes, {
            "host_count": 0,
            "link_count": 0,
            "link_names": [],
        }

    # Overall envelope across all picked boxes
    env_uv = (
        min(b[0] for b in boxes_uv),
        min(b[1] for b in boxes_uv),
        max(b[2] for b in boxes_uv),
        max(b[3] for b in boxes_uv),
    )

    # 1. HOST MODEL ELEMENTS
    if include_host:
        host_col = (
            FilteredElementCollector(doc, view.Id)
            .WhereElementIsNotElementType()
        )
        for elem in host_col:
            if not is_element_valid_model(elem, allowed_group_keys):
                continue
            key = (0, get_id_val(elem.Id))
            if key in seen_keys:
                continue

            bb = elem.get_BoundingBox(view)
            if bb is None:
                bb = elem.get_BoundingBox(None)
            bounds = vframe.bbox_to_uvw_bounds(bb, None)
            if bounds is None:
                continue
            if not _uv_bounds_match_any_box(bounds, boxes_uv, enclosing=False, tol=0.05):
                continue

            shps = extract_2d_shapes_from_element(
                elem, vframe, is_linked=False, link_tf=None, clip_to_view=clip_to_view
            )
            if not shps:
                continue
            if _shapes_match_any_box(shps, boxes_uv, enclosing=enclosing):
                seen_keys.add(key)
                all_shapes.extend(shps)
                host_count += 1

    # 2. LINKED MODEL ELEMENTS
    if include_link:
        link_instances = get_visible_loaded_links(doc, view)
        for link_inst in link_instances:
            lid_val = get_id_val(link_inst.Id)
            if selected_link_ids is not None and lid_val not in selected_link_ids:
                continue
            link_doc = link_inst.GetLinkDocument()
            if link_doc is None:
                continue
            link_tf = link_inst.GetTotalTransform()

            # Prefer Revit 2024+ view-aware link collector (respects VG, Phase, View Range)
            link_elems = None
            used_2024_collector = False
            try:
                link_elems = (
                    FilteredElementCollector(doc, view.Id, link_inst.Id)
                    .WhereElementIsNotElementType()
                    .ToElements()
                )
                used_2024_collector = True
            except Exception:
                link_elems = None

            # Fallback for Revit <= 2023: spatial Outline filter in link_doc coordinates
            if link_elems is None:
                try:
                    outline = vframe.build_link_outline(env_uv, link_tf)
                    bb_filter = BoundingBoxIntersectsFilter(outline)
                    link_elems = (
                        FilteredElementCollector(link_doc)
                        .WherePasses(bb_filter)
                        .WhereElementIsNotElementType()
                        .ToElements()
                    )
                except Exception:
                    link_elems = []

            for lelem in link_elems:
                if not is_element_valid_model(lelem, allowed_group_keys):
                    continue
                key = (lid_val, get_id_val(lelem.Id))
                if key in seen_keys:
                    continue

                bb = lelem.get_BoundingBox(None)
                bounds = vframe.bbox_to_uvw_bounds(bb, link_tf)
                if bounds is None:
                    continue

                # Check depth overlap with view range (essential when using fallback collector)
                if not used_2024_collector or clip_to_view:
                    _, _, ew_min, _, _, ew_max = bounds
                    if ew_max < vframe.w_min - 1e-2 or ew_min > vframe.w_max + 1e-2:
                        continue

                if not _uv_bounds_match_any_box(bounds, boxes_uv, enclosing=False, tol=0.05):
                    continue

                shps = extract_2d_shapes_from_element(
                    lelem, vframe, is_linked=True, link_tf=link_tf, clip_to_view=clip_to_view
                )
                if not shps:
                    continue
                if _shapes_match_any_box(shps, boxes_uv, enclosing=enclosing):
                    seen_keys.add(key)
                    all_shapes.extend(shps)
                    link_count += 1
                    try:
                        link_names_used.add(link_doc.Title)
                    except Exception:
                        pass

    return all_shapes, {
        "host_count": host_count,
        "link_count": link_count,
        "link_names": sorted(list(link_names_used)),
    }


def collect_shapes_from_references(
    doc,
    vframe,
    references,
    allowed_group_keys=None,
    clip_to_view=True,
):
    """Extract shapes from explicit Reference list (Host and/or LinkedElement references)."""
    all_shapes = []
    seen_keys = set()
    host_count = 0
    link_count = 0
    link_names_used = set()

    def _add_host_elem(el):
        if el is None:
            return
        if isinstance(el, Group):
            for mid in el.GetMemberIds():
                _add_host_elem(doc.GetElement(mid))
            return
        if isinstance(el, RevitLinkInstance):
            return
        if not is_element_valid_model(el, allowed_group_keys):
            return
        key = (0, get_id_val(el.Id))
        if key in seen_keys:
            return
        shps = extract_2d_shapes_from_element(
            el, vframe, is_linked=False, link_tf=None, clip_to_view=clip_to_view
        )
        if shps:
            seen_keys.add(key)
            all_shapes.extend(shps)
            stats_mut[0] += 1

    stats_mut = [0, 0]  # [host_count, link_count]

    for ref in references:
        if ref is None:
            continue
        linked_id = getattr(ref, "LinkedElementId", ElementId.InvalidElementId)
        if linked_id is not None and linked_id != ElementId.InvalidElementId:
            link_inst = doc.GetElement(ref.ElementId)
            if not isinstance(link_inst, RevitLinkInstance):
                continue
            link_doc = link_inst.GetLinkDocument()
            if link_doc is None:
                continue
            lelem = link_doc.GetElement(linked_id)
            if lelem is None or not is_element_valid_model(lelem, allowed_group_keys):
                continue
            key = (get_id_val(link_inst.Id), get_id_val(lelem.Id))
            if key in seen_keys:
                continue
            link_tf = link_inst.GetTotalTransform()
            shps = extract_2d_shapes_from_element(
                lelem, vframe, is_linked=True, link_tf=link_tf, clip_to_view=clip_to_view
            )
            if shps:
                seen_keys.add(key)
                all_shapes.extend(shps)
                stats_mut[1] += 1
                try:
                    link_names_used.add(link_doc.Title)
                except Exception:
                    pass
        else:
            el = doc.GetElement(ref.ElementId)
            _add_host_elem(el)

    host_count, link_count = stats_mut[0], stats_mut[1]
    return all_shapes, {
        "host_count": host_count,
        "link_count": link_count,
        "link_names": sorted(list(link_names_used)),
    }


# ---------------------------------------------------------------------------
# Building Revit CurveLoops & Creating ONE Single FilledRegion
# ---------------------------------------------------------------------------

def _poly_uv_to_curveloop(poly_uv, vframe, min_edge_ft):
    """Convert a clean 2D polygon [(u, v), ...] to a closed Revit CurveLoop."""
    pts = clean_short_edges(poly_uv, min_len_ft=min_edge_ft)
    if len(pts) < 3:
        return None

    xyzs = [vframe.uv_to_xyz(u, v, 0.0) for u, v in pts]
    loop = CurveLoop()
    n = len(xyzs)
    for i in range(n):
        p0 = xyzs[i]
        p1 = xyzs[(i + 1) % n]
        if p0.DistanceTo(p1) < min_edge_ft * 0.9:
            return None
        try:
            loop.Append(Line.CreateBound(p0, p1))
        except Exception:
            return None

    try:
        if loop.IsOpen():
            return None
    except Exception:
        return None
    return loop


def _build_revit_curveloops_from_shapes(doc, vframe, raw_shapes, use_boolean_union=True):
    """Convert raw 2D shapes into a validated list of Revit CurveLoops."""
    short_tol = 0.0026
    try:
        short_tol = float(doc.Application.ShortCurveTolerance)
    except Exception:
        pass
    min_edge_ft = max(short_tol * 1.5, 0.004)  # ~1.2 mm minimum segment length

    if use_boolean_union:
        final_polys = union_shapes_2d(raw_shapes, min_edge_ft=min_edge_ft, min_area_sqft=1e-4)
    else:
        final_polys = []
        for outer, holes in raw_shapes:
            norm = normalize_shape(outer, holes)
            if norm is not None:
                o_clean = clean_short_edges(norm[0], min_len_ft=min_edge_ft)
                if len(o_clean) >= 3:
                    final_polys.append(o_clean)
                for h in norm[1]:
                    h_clean = clean_short_edges(h, min_len_ft=min_edge_ft)
                    if len(h_clean) >= 3:
                        final_polys.append(h_clean)
        final_polys.sort(key=lambda p: -abs(poly_area(p)))

    if not final_polys:
        return []

    revit_loops = []
    for poly in final_polys:
        cl = _poly_uv_to_curveloop(poly, vframe, min_edge_ft)
        if cl is not None:
            revit_loops.append(cl)
    return revit_loops


DEFAULT_SKETCH_LINE_STYLE_NAME = u"0-1"


def _get_line_style_id_by_name(doc, style_name=DEFAULT_SKETCH_LINE_STYLE_NAME):
    """Find GraphicsStyle ElementId for a Line Style under OST_Lines."""
    if doc is None or not style_name:
        return None
    target_norm = style_name.strip().lower()

    try:
        lines_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        if lines_cat is not None and lines_cat.SubCategories is not None:
            fallback_gs = None
            for subcat in lines_cat.SubCategories:
                try:
                    sname = subcat.Name or u""
                    if sname == style_name:
                        gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
                        if gs is not None:
                            return gs.Id
                    elif sname.strip().lower() == target_norm and fallback_gs is None:
                        fallback_gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
                except Exception:
                    continue
            if fallback_gs is not None:
                return fallback_gs.Id
    except Exception:
        pass

    try:
        fallback_id = None
        for gs in FilteredElementCollector(doc).OfClass(GraphicsStyle):
            try:
                if gs.GraphicsStyleType != GraphicsStyleType.Projection:
                    continue
                gname = gs.Name or u""
                if gname == style_name:
                    if FilledRegion.IsValidLineStyleIdForFilledRegion(doc, gs.Id):
                        return gs.Id
                elif gname.strip().lower() == target_norm and fallback_id is None:
                    if FilledRegion.IsValidLineStyleIdForFilledRegion(doc, gs.Id):
                        fallback_id = gs.Id
            except Exception:
                continue
        if fallback_id is not None:
            return fallback_id
    except Exception:
        pass

    return None


def _apply_default_sketch_line_style(doc, filled_region, style_name=DEFAULT_SKETCH_LINE_STYLE_NAME):
    """Set FilledRegion sketch boundary curves to Line Style '0-1'."""
    if filled_region is None:
        return
    line_style_id = _get_line_style_id_by_name(doc, style_name)
    if line_style_id is None or line_style_id == ElementId.InvalidElementId:
        return

    try:
        if FilledRegion.IsValidLineStyleIdForFilledRegion(doc, line_style_id):
            filled_region.SetLineStyleId(line_style_id)
            return
    except Exception:
        pass

    try:
        sketch_id = filled_region.GetSketchId()
        if not sketch_id or sketch_id == ElementId.InvalidElementId:
            return
        sketch = doc.GetElement(sketch_id)
        if not isinstance(sketch, Sketch) or not hasattr(sketch, "GetAllElements"):
            return
        gs = doc.GetElement(line_style_id)
        for eid in sketch.GetAllElements():
            elem = doc.GetElement(eid)
            if elem is None:
                continue
            changed = False
            for bip in (
                BuiltInParameter.BUILDING_CURVE_GSTYLE,
                BuiltInParameter.FAMILY_ELEM_SUBCATEGORY,
                BuiltInParameter.GRAPHIC_STYLE,
            ):
                p = elem.get_Parameter(bip)
                if p and not p.IsReadOnly:
                    try:
                        if p.Set(line_style_id):
                            changed = True
                    except Exception:
                        pass
            if not changed and gs is not None and hasattr(elem, "LineStyle"):
                try:
                    elem.LineStyle = gs
                except Exception:
                    pass
    except Exception:
        pass


def _create_filled_region_in_active_tx(doc, fr_type_id, view_id, revit_loops):
    """Create 1 FilledRegion inside an already-started Transaction (with SubTransaction fallback)."""
    try:
        cl_list = List[CurveLoop]()
        for cl in revit_loops:
            cl_list.Add(cl)
        fr = FilledRegion.Create(doc, fr_type_id, view_id, cl_list)
        _apply_default_sketch_line_style(doc, fr)
        return fr, len(revit_loops), 0, None
    except Exception:
        pass

    accepted = []
    dropped = 0
    for cl in revit_loops:
        cand_list = List[CurveLoop]()
        for a in accepted:
            cand_list.Add(a)
        cand_list.Add(cl)

        st = SubTransaction(doc)
        st.Start()
        try:
            test_fr = FilledRegion.Create(doc, fr_type_id, view_id, cand_list)
            doc.Delete(test_fr.Id)
            st.RollBack()
            accepted.append(cl)
        except Exception:
            st.RollBack()
            dropped += 1

    if not accepted:
        return (
            None,
            0,
            dropped,
            u"Revit từ chối tất cả đường biên (có thể do biên tự cắt hoặc quá mảnh).",
        )

    try:
        final_list = List[CurveLoop]()
        for a in accepted:
            final_list.Add(a)
        fr = FilledRegion.Create(doc, fr_type_id, view_id, final_list)
        _apply_default_sketch_line_style(doc, fr)
        return fr, len(accepted), dropped, None
    except Exception as ex:
        return None, 0, dropped, u"Không thể tạo Filled Region:\n{}".format(ex)


def _get_solid_fill_pattern_id(doc):
    for fp in FilteredElementCollector(doc).OfClass(FillPatternElement):
        try:
            pat = fp.GetFillPattern()
            if pat is not None and pat.Target == FillPatternTarget.Drafting and pat.IsSolidFill:
                return fp.Id
        except Exception:
            continue
    for fp in FilteredElementCollector(doc).OfClass(FillPatternElement):
        try:
            pat = fp.GetFillPattern()
            if pat is not None and pat.IsSolidFill:
                return fp.Id
        except Exception:
            continue
    return None


def _build_temp_highlight_overrides(doc):
    """Vivid translucent Orange-Amber highlight override visible during PickBox."""
    ogs = OverrideGraphicSettings()
    fill_color = Color(255, 130, 0)
    line_color = Color(217, 56, 0)
    solid_id = _get_solid_fill_pattern_id(doc)
    if solid_id is not None:
        try:
            ogs.SetSurfaceForegroundPatternId(solid_id)
            ogs.SetSurfaceForegroundPatternColor(fill_color)
            ogs.SetSurfaceForegroundPatternVisible(True)
        except Exception:
            pass
        try:
            ogs.SetSurfaceBackgroundPatternVisible(False)
        except Exception:
            pass
    try:
        ogs.SetSurfaceTransparency(38)
    except Exception:
        pass
    try:
        ogs.SetProjectionLineColor(line_color)
        ogs.SetProjectionLineWeight(6)
    except Exception:
        pass
    return ogs


def update_temp_highlight_region(
    doc, uidoc, vframe, fr_type_id, prev_temp_id, raw_shapes, use_boolean_union=True
):
    """Update persistent colored temporary FilledRegion in the active view.

    Must be called while NO Transaction is open (inside an outer TransactionGroup).
    Returns (new_temp_id_or_None, loop_count, dropped_count).
    """
    view = vframe.view
    revit_loops = (
        _build_revit_curveloops_from_shapes(doc, vframe, raw_shapes, use_boolean_union)
        if raw_shapes
        else []
    )

    new_id = None
    loop_cnt = 0
    dropped_cnt = 0

    with Transaction(doc, u"_UpdateTempHighlight") as t:
        t.Start()
        if prev_temp_id is not None:
            try:
                if doc.GetElement(prev_temp_id) is not None:
                    doc.Delete(prev_temp_id)
            except Exception:
                pass

        if revit_loops:
            fr, loop_cnt, dropped_cnt, _ = _create_filled_region_in_active_tx(
                doc, fr_type_id, view.Id, revit_loops
            )
            if fr is not None:
                new_id = fr.Id
                try:
                    ogs = _build_temp_highlight_overrides(doc)
                    view.SetElementOverrides(new_id, ogs)
                except Exception:
                    pass
        t.Commit()

    if uidoc is not None:
        try:
            uidoc.RefreshActiveView()
        except Exception:
            pass

    return new_id, loop_cnt, dropped_cnt


def finalize_temp_highlight_region(doc, uidoc, view, temp_fr_id):
    """Strip temporary highlight graphic overrides so temp_fr_id becomes the final FilledRegion."""
    if temp_fr_id is None:
        return None
    fr = doc.GetElement(temp_fr_id)
    if fr is None:
        return None
    with Transaction(doc, u"Hoàn tất Filled Region") as t:
        t.Start()
        try:
            view.SetElementOverrides(temp_fr_id, OverrideGraphicSettings())
        except Exception:
            pass
        t.Commit()
    if uidoc is not None:
        try:
            uidoc.RefreshActiveView()
        except Exception:
            pass
    return fr


def create_single_filled_region(doc, vframe, fr_type_id, raw_shapes, use_boolean_union=True):
    """Build final CurveLoops from raw_shapes and create ONE single FilledRegion.

    Returns (filled_region_or_None, loop_count, dropped_count, error_msg_or_None).
    """
    revit_loops = _build_revit_curveloops_from_shapes(
        doc, vframe, raw_shapes, use_boolean_union=use_boolean_union
    )
    if not revit_loops:
        return (
            None,
            0,
            0,
            u"Không tạo được đường biên khép kín hợp lệ từ các đối tượng đã chọn.",
        )

    view_id = vframe.view.Id
    with Transaction(doc, u"Tạo Filled Region từ đối tượng (Host + Link)") as t:
        t.Start()
        fr, loop_cnt, dropped_cnt, err = _create_filled_region_in_active_tx(
            doc, fr_type_id, view_id, revit_loops
        )
        if fr is not None:
            t.Commit()
            return fr, loop_cnt, dropped_cnt, None
        t.RollBack()
        return None, 0, dropped_cnt, err
