# -*- coding: utf-8 -*-
"""Logic kiem tra, lam tron vi tri doi tuong Model theo Grid chuan, chinh tay so lam tron,
tu dong tao Dim kiem tra va Override mau."""
from __future__ import division

import math
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    CategoryType,
    Color,
    DimensionType,
    ElementId,
    ElementTransformUtils,
    FailureProcessingResult,
    FailureSeverity,
    FamilyInstance,
    FamilyInstanceReferenceType,
    FillPatternElement,
    FilteredElementCollector,
    GeometryInstance,
    Grid,
    HostObjectUtils,
    IFailuresPreprocessor,
    Line,
    LocationCurve,
    LocationPoint,
    MaterialFunctionAssignment,
    Options,
    OverrideGraphicSettings,
    PlanarFace,
    Reference,
    ReferenceArray,
    ShellLayerType,
    Solid,
    StorageType,
    SubTransaction,
    Transaction,
    TransactionGroup,
    ViewDetailLevel,
    ViewType,
    Wall,
    WallLocationLine,
    XYZ,
)

FT_TO_MM = 304.8
MIN_EPS_MM = 1e-10
ANGLE_MATCH_DEG = 2.0


def _collect_bics(names):
    """Thu thap int(BuiltInCategory) an toan, bo qua ten khong ton tai tren ban Revit hien tai."""
    result = set()
    for name in names:
        bic = getattr(BuiltInCategory, name, None)
        if bic is not None:
            result.add(int(bic))
    return result


EXCLUDED_BICS = _collect_bics([
    "OST_Grids",
    "OST_Levels",
    "OST_CLines",
    "OST_Dimensions",
    "OST_Constraints",
    "OST_Cameras",
    "OST_Views",
    "OST_Viewports",
    "OST_Sheets",
    "OST_Lines",
    "OST_SketchLines",
    "OST_RoomSeparationLines",
    "OST_AreaSchemeLines",
    "OST_CurtainWallMullions",
    "OST_CurtainWallPanels",
    "OST_CurtainGridsWall",
    "OST_CurtainGridsSystem",
    "OST_CurtainGridsRoof",
    "OST_Rooms",
    "OST_Areas",
    "OST_MEPSpaces",
    "OST_ProjectInformation",
    "OST_Materials",
    "OST_DetailComponents",
    "OST_RvtLinks",
    "OST_ImportObjectStyles",
])

WALL_AND_FRAME_BICS = _collect_bics([
    "OST_Walls",
    "OST_StructuralFraming",
    "OST_StructuralColumns",
    "OST_Columns",
])

COLUMN_BICS = _collect_bics([
    "OST_Columns",
    "OST_StructuralColumns",
])

DOOR_WINDOW_BICS = _collect_bics([
    "OST_Doors",
    "OST_Windows",
])

SKETCH_BICS = _collect_bics([
    "OST_Floors",
    "OST_Ceilings",
    "OST_Roofs",
    "OST_EdgeSlab",
    "OST_Stairs",
    "OST_Ramps",
])

OVERRIDE_COLORS = {
    u"Cam nổi bật": (255, 87, 34),
    u"Đỏ": (220, 38, 38),
    u"Xanh lá": (16, 185, 129),
    u"Xanh dương": (37, 99, 235),
    u"Tím / Hồng": (217, 70, 239),
}

DIM_SUPPORTED_VIEW_TYPES = set([
    ViewType.FloorPlan,
    ViewType.CeilingPlan,
    ViewType.EngineeringPlan,
    ViewType.AreaPlan,
    ViewType.Detail,
    ViewType.Section,
    ViewType.Elevation,
])


def get_id_val(eid):
    """Lay gia tri so nguyen cua ElementId tuong thich Revit 2024+."""
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return int(eid.Value)
    return int(eid.IntegerValue)


def format_mm(val):
    """Dinh dang so mm giu nguyen phan le nho de thay ro sai so (vd: 1,660.00000001)."""
    if abs(val) < 1e-12:
        return u"0"
    rounded_int = round(val)
    if abs(val - rounded_int) < 1e-11:
        return u"{0:,.0f}".format(rounded_int)
    s = u"{0:,.10f}".format(val).rstrip(u"0").rstrip(u".")
    return s


def format_delta_mm(val):
    """Dinh dang do lech mm kem dau +/-."""
    if abs(val) < 1e-12:
        return u"0"
    sign = u"+" if val > 0 else u""
    return sign + format_mm(val)


def parse_mm_text(raw_text):
    """Parse chuoi so mm nguoi dung nhap (ho tro dau phay ngan cach hang nghin)."""
    if raw_text is None:
        return None
    txt = u"{0}".format(raw_text).strip()
    if not txt:
        return None
    # Bo dau phay hang nghin va khoang trang
    cleaned = txt.replace(u",", u"").replace(u" ", u"")
    try:
        val = float(cleaned)
        if val < 0.0:
            return None
        return val
    except Exception:
        return None


class WarningSwallower(IFailuresPreprocessor):
    """Tu dong bo qua cac canh bao nho khi di chuyen doi tuong trong Transaction."""

    def PreprocessFailures(self, failures_accessor):
        for fmsg in failures_accessor.GetFailureMessages():
            if fmsg.GetSeverity() == FailureSeverity.Warning:
                failures_accessor.DeleteWarning(fmsg)
        return FailureProcessingResult.Continue


class GridRef(object):
    """Thong tin hinh hoc 2D cua mot Grid thang."""

    def __init__(self, grid_elem, p0, u_vec, n_vec):
        self.element = grid_elem
        self.id = grid_elem.Id
        self.name = grid_elem.Name or u"Grid #{0}".format(get_id_val(grid_elem.Id))
        self.p0_x = p0.X
        self.p0_y = p0.Y
        self.ux = u_vec[0]
        self.uy = u_vec[1]
        self.nx = n_vec[0]
        self.ny = n_vec[1]

    def signed_dist_ft(self, x, y):
        return (x - self.p0_x) * self.nx + (y - self.p0_y) * self.ny

    def project_point_on_grid(self, pt):
        sd = self.signed_dist_ft(pt.X, pt.Y)
        return XYZ(pt.X - sd * self.nx, pt.Y - sd * self.ny, pt.Z)


class GridAxisGroup(object):
    """Nhom cac Grid song song nhau."""

    def __init__(self, first_grid):
        self.ux = first_grid.ux
        self.uy = first_grid.uy
        self.nx = first_grid.nx
        self.ny = first_grid.ny
        self.grids = [first_grid]

    def add(self, grid_ref):
        self.grids.append(grid_ref)

    def nearest_grid(self, x, y):
        best_g = None
        best_abs = None
        best_signed = 0.0
        for g in self.grids:
            sd = g.signed_dist_ft(x, y)
            ad = abs(sd)
            if best_abs is None or ad < best_abs:
                best_abs = ad
                best_g = g
                best_signed = sd
        return best_g, best_signed


def _normalize_dir_2d(dx, dy):
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None
    ux = dx / length
    uy = dy / length
    if ux < -1e-9 or (abs(ux) <= 1e-9 and uy < 0.0):
        ux = -ux
        uy = -uy
    return (ux, uy)


def collect_grid_groups(doc):
    """Thu thap va phan nhom tat ca Grid thang theo phuong."""
    grids = FilteredElementCollector(doc).OfClass(Grid).ToElements()
    groups = []
    cos_tol = math.cos(math.radians(0.5))

    for g in grids:
        curve = g.Curve
        if not isinstance(curve, Line):
            continue
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        u_vec = _normalize_dir_2d(p1.X - p0.X, p1.Y - p0.Y)
        if u_vec is None:
            continue
        n_vec = (-u_vec[1], u_vec[0])
        g_ref = GridRef(g, p0, u_vec, n_vec)

        placed = False
        for grp in groups:
            dot = abs(grp.ux * u_vec[0] + grp.uy * u_vec[1])
            if dot >= cos_tol:
                grp.add(g_ref)
                placed = True
                break
        if not placed:
            groups.append(GridAxisGroup(g_ref))

    groups.sort(key=lambda grp: len(grp.grids), reverse=True)
    return groups


def _pick_two_independent_groups(groups):
    """Chon toi da 2 he Grid doc lap (uu tien vuong goc nhat)."""
    if not groups:
        return []
    if len(groups) == 1:
        return [groups[0]]
    g1 = groups[0]
    best_g2 = None
    best_abs_dot = 1.0
    for g in groups[1:]:
        d = abs(g1.ux * g.ux + g1.uy * g.uy)
        if d < best_abs_dot:
            best_abs_dot = d
            best_g2 = g
    if best_g2 is not None and best_abs_dot < 0.99:
        return [g1, best_g2]
    return [g1]


SMALL_MOVE_THRESHOLD_FT = 1e-4
TWO_STEP_NUDGE_FT = 0.05  # ~15.24 mm: >> ShortCurveTolerance & 1e-9 ft cua Revit


def _is_valid_05_distance(dist_mm):
    """Kiem tra so mm da dung quy tac 0 va 5 hay chua:
    - So nguyen co hang don vi la 0 hoac 5 (boi cua 5): vd 100, 105, 1400, 1700 -> DUNG
    - So ket thuc dung bang .5 (chu so thap phan dau tien la 5): vd 101.5, 567.5 -> DUNG
    - Con lai (101, 102, 101.1, 1660.00000001...) -> SAI (hien ra de lam tron)
    """
    a = abs(dist_mm)
    nearest_half = math.floor(a) + 0.5
    if abs(a - nearest_half) <= MIN_EPS_MM:
        return True
    nearest_5 = round(a / 5.0) * 5.0
    if abs(a - nearest_5) <= MIN_EPS_MM:
        return True
    return False


def _round_delta_mm(dist_mm, step_mm):
    if _is_valid_05_distance(dist_mm):
        return dist_mm, 0.0

    if step_mm >= 5.0:
        target_mm = round(dist_mm / step_mm) * step_mm
    elif abs(step_mm - 0.5) < 1e-6:
        sign = 1.0 if dist_mm >= 0.0 else -1.0
        a = abs(dist_mm)
        cand_5 = round(a / 5.0) * 5.0
        cand_half_lo = math.floor(a) + 0.5
        cand_half_hi = cand_half_lo - 1.0 if cand_half_lo > a else cand_half_lo + 1.0
        best_a = cand_5
        best_err = abs(a - cand_5)
        for c in (cand_half_lo, cand_half_hi):
            if c >= 0.0:
                err = abs(a - c)
                if err < best_err:
                    best_err = err
                    best_a = c
        target_mm = sign * best_a
    else:
        target_mm = round(dist_mm / 5.0) * 5.0

    return target_mm, target_mm - dist_mm


def _vec_len(v):
    """Tinh do dai vector 3D bang Python math.sqrt (tranh nguong IsZeroLength 1e-9 ft cua Revit XYZ)."""
    return math.sqrt(v.X * v.X + v.Y * v.Y + v.Z * v.Z)


def _vec_unit_scaled(v, scale_ft):
    """Tra ve vector cung phuong v voi do dai scale_ft bang Python float (KHONG dung XYZ.Normalize())."""
    length = _vec_len(v)
    if length <= 1e-30:
        return XYZ.Zero
    factor = scale_ft / length
    return XYZ(v.X * factor, v.Y * factor, v.Z * factor)


def _safe_move_element(doc, el_id, move_vec):
    """Di chuyen doi tuong an toan; dung Two-step Move khi vector sieu nho (< 1e-4 ft)."""
    length = _vec_len(move_vec)
    if length <= 1e-13:
        return False
    if length < SMALL_MOVE_THRESHOLD_FT:
        nudge = _vec_unit_scaled(move_vec, TWO_STEP_NUDGE_FT)
        ElementTransformUtils.MoveElement(doc, el_id, nudge)
        ElementTransformUtils.MoveElement(doc, el_id, move_vec - nudge)
    else:
        ElementTransformUtils.MoveElement(doc, el_id, move_vec)
    return True


def _is_within_tol(delta_mm, max_tol_mm):
    if abs(delta_mm) <= MIN_EPS_MM:
        return False
    if max_tol_mm is None:
        return True
    return abs(delta_mm) <= max_tol_mm


def _get_element_type_name(doc, elem):
    try:
        tid = elem.GetTypeId()
        if tid and tid != ElementId.InvalidElementId:
            etype = doc.GetElement(tid)
            if etype is not None:
                fam = getattr(etype, "FamilyName", None)
                name = etype.Name if hasattr(etype, "Name") else u""
                if fam and name:
                    return u"{0}: {1}".format(fam, name)
                return name or fam or u""
    except Exception:
        pass
    try:
        return elem.Name or u"(Không tên)"
    except Exception:
        return u"(Không tên)"


# ---------------------------------------------------------------------------
# 1. WALL: Tinh chinh xac duong Core Centerline
# ---------------------------------------------------------------------------

def _get_wall_core_from_exterior(wall):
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


def _get_wall_exterior_face_point(wall):
    try:
        refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        if refs and len(refs) > 0:
            geom_obj = wall.GetGeometryObjectFromReference(refs[0])
            if isinstance(geom_obj, PlanarFace):
                return geom_obj.Origin
    except Exception:
        pass
    return None


def get_wall_core_centerline_endpoints(wall):
    """Tra ve (p0_core, p1_core) nam chinh xac tren Core Centerline cua Wall."""
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None
    curve = loc.Curve
    if not isinstance(curve, Line):
        return None

    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    seg_xy = XYZ(p1.X - p0.X, p1.Y - p0.Y, 0.0)
    if seg_xy.GetLength() < 1e-9:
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

    core_from_ext, core_w, total_w = _get_wall_core_from_exterior(wall)
    ext_face_pt = _get_wall_exterior_face_point(wall)

    if ext_face_pt is not None:
        loc_to_ext = (
            (ext_face_pt.X - p0.X) * ext_dir.X +
            (ext_face_pt.Y - p0.Y) * ext_dir.Y
        )
        shift_along_ext = loc_to_ext - core_from_ext
        shift_vec = ext_dir.Multiply(shift_along_ext)
        return p0 + shift_vec, p1 + shift_vec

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
    if abs(shift_dist_inward) > 1e-12:
        shift_vec = ext_dir.Multiply(-shift_dist_inward)
        return p0 + shift_vec, p1 + shift_vec
    return p0, p1


# ---------------------------------------------------------------------------
# 2. DOOR / WINDOW: Lay chieu rong W cua (mep W cua den Grid)
# ---------------------------------------------------------------------------

_WIDTH_BIPS = [
    BuiltInParameter.DOOR_WIDTH,
    BuiltInParameter.WINDOW_WIDTH,
    BuiltInParameter.FAMILY_WIDTH_PARAM,
    BuiltInParameter.FAMILY_ROUGH_WIDTH_PARAM,
    BuiltInParameter.FURNITURE_WIDTH,
]

_WIDTH_PARAM_NAMES = (
    u"W",
    u"Width",
    u"Rough Width",
    u"幅",
    u"開口幅",
    u"建具幅",
    u"W寸法",
    u"枠外幅",
)


def _read_double_param(elem, bip):
    try:
        p = elem.get_Parameter(bip)
        if p and p.HasValue and p.StorageType == StorageType.Double:
            val = p.AsDouble()
            if val > 1e-6:
                return val
    except Exception:
        pass
    return None


def _read_named_width_param(elem):
    try:
        for pname in _WIDTH_PARAM_NAMES:
            p = elem.LookupParameter(pname)
            if p and p.HasValue and p.StorageType == StorageType.Double:
                val = p.AsDouble()
                if val > 1e-6:
                    return val
    except Exception:
        pass
    return None


def get_door_window_width_ft(doc, elem):
    """Lay chieu rong W (feet) cua Door/Window tu Instance hoac Type."""
    symbol = None
    try:
        if isinstance(elem, FamilyInstance):
            symbol = elem.Symbol
        if symbol is None:
            tid = elem.GetTypeId()
            if tid and tid != ElementId.InvalidElementId:
                symbol = doc.GetElement(tid)
    except Exception:
        symbol = None

    for target in (elem, symbol):
        if target is None:
            continue
        for bip in _WIDTH_BIPS:
            val = _read_double_param(target, bip)
            if val is not None:
                return val

    for target in (elem, symbol):
        if target is None:
            continue
        val = _read_named_width_param(target)
        if val is not None:
            return val

    return None


# ---------------------------------------------------------------------------
# 3. COLUMN: Lay chinh xac tam cot (centroid hinh hoc XY)
# ---------------------------------------------------------------------------

def _collect_solids_from_geom(geom_elem, out_solids):
    if geom_elem is None:
        return
    for gobj in geom_elem:
        if isinstance(gobj, Solid):
            if gobj.Volume > 1e-9:
                out_solids.append(gobj)
        elif isinstance(gobj, GeometryInstance):
            try:
                inst_geom = gobj.GetInstanceGeometry()
                _collect_solids_from_geom(inst_geom, out_solids)
            except Exception:
                pass


def get_column_center_point(elem):
    """Tra ve diem XYZ la tam hinh hoc XY chinh xac cua cot."""
    loc_pt = None
    loc = elem.Location
    if isinstance(loc, LocationPoint):
        loc_pt = loc.Point
    elif isinstance(loc, LocationCurve) and isinstance(loc.Curve, Line):
        p0 = loc.Curve.GetEndPoint(0)
        p1 = loc.Curve.GetEndPoint(1)
        loc_pt = XYZ(0.5 * (p0.X + p1.X), 0.5 * (p0.Y + p1.Y), 0.5 * (p0.Z + p1.Z))

    try:
        opt = Options()
        opt.DetailLevel = ViewDetailLevel.Coarse
        opt.ComputeReferences = False
        opt.IncludeNonVisibleObjects = False
        geom = elem.get_Geometry(opt)
        solids = []
        _collect_solids_from_geom(geom, solids)
        if solids:
            total_vol = 0.0
            sx = sy = sz = 0.0
            for s in solids:
                vol = s.Volume
                c = s.ComputeCentroid()
                sx += c.X * vol
                sy += c.Y * vol
                sz += c.Z * vol
                total_vol += vol
            if total_vol > 1e-9:
                cx = sx / total_vol
                cy = sy / total_vol
                cz = sz / total_vol
                if loc_pt is not None and abs(cx - loc_pt.X) < 1e-6 and abs(cy - loc_pt.Y) < 1e-6:
                    return loc_pt
                return XYZ(cx, cy, cz)
    except Exception:
        pass

    if loc_pt is not None:
        return loc_pt

    bbox = elem.get_BoundingBox(None)
    if bbox is not None:
        return XYZ(
            0.5 * (bbox.Min.X + bbox.Max.X),
            0.5 * (bbox.Min.Y + bbox.Max.Y),
            0.5 * (bbox.Min.Z + bbox.Max.Z),
        )
    return None


# ---------------------------------------------------------------------------
# Loc va phan tich doi tuong + Ho tro chinh tay so Lam tron (mm)
# ---------------------------------------------------------------------------

def _is_model_element(elem):
    if elem is None or elem.ViewSpecific:
        return False
    cat = elem.Category
    if cat is None or cat.CategoryType != CategoryType.Model:
        return False
    bic_int = get_id_val(cat.Id)
    if bic_int in EXCLUDED_BICS:
        return False
    if elem.GroupId is not None and elem.GroupId != ElementId.InvalidElementId:
        return False
    return True


def collect_target_elements(doc, uidoc, scope_mode, include_sketch):
    if scope_mode == "selection":
        sel_ids = uidoc.Selection.GetElementIds()
        raw_elems = [doc.GetElement(eid) for eid in sel_ids]
    elif scope_mode == "view":
        view = doc.ActiveView
        raw_elems = FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType().ToElements()
    else:
        raw_elems = FilteredElementCollector(doc).WhereElementIsNotElementType().ToElements()

    result = []
    for el in raw_elems:
        if not _is_model_element(el):
            continue
        bic_int = get_id_val(el.Category.Id)
        loc = el.Location
        is_sketch_cat = bic_int in SKETCH_BICS
        if not isinstance(loc, (LocationPoint, LocationCurve)):
            if not include_sketch:
                continue
        elif is_sketch_cat and not include_sketch:
            continue
        result.append(el)
    return result


def _compute_move_vec_from_axis_info(axis_info, signed_delta_mm):
    """Tinh vector MoveVec (feet) tu signed_delta_mm va axis_info."""
    delta_ft = signed_delta_mm / FT_TO_MM
    kind = axis_info.get("kind")

    if kind == "curve" or kind == "point_1":
        return XYZ(delta_ft * axis_info["nx"], delta_ft * axis_info["ny"], 0.0)

    if kind == "along_wall":
        w_dir = axis_info["w_dir"]
        proj_signed = axis_info["proj_signed"]
        if abs(proj_signed) < 1e-9:
            return XYZ.Zero
        along_ft = delta_ft / proj_signed
        return XYZ(along_ft * w_dir[0], along_ft * w_dir[1], 0.0)

    if kind == "point_2":
        n1x, n1y = axis_info["g1_n"]
        n2x, n2y = axis_info["g2_n"]
        if axis_info["primary_idx"] == 1:
            d1_ft = delta_ft
            d2_ft = axis_info["other_delta_ft"]
        else:
            d1_ft = axis_info["other_delta_ft"]
            d2_ft = delta_ft
        det = n1x * n2y - n1y * n2x
        if abs(det) < 1e-9:
            return XYZ.Zero
        mx = (d1_ft * n2y - d2_ft * n1y) / det
        my = (n1x * d2_ft - n2x * d1_ft) / det
        return XYZ(mx, my, 0.0)

    return XYZ.Zero


class CheckResultItem(object):
    """Du lieu 1 dong hien thi tren DataGrid, ho tro chinh tay cot Lam tron (mm)."""

    def __init__(
        self,
        elem,
        cat_name,
        elem_name,
        ref_point_label,
        grid_name,
        cur_signed_mm,
        target_abs_mm,
        move_vec,
        primary_grid,
        axis_info,
        ref_world_pt,
        dim_grids=None,
        rot_axis_pt=None,
        rot_angle=0.0,
        pass_order=2,
        status_text=u"Lệch số - Có thể sửa",
        can_fix=True,
    ):
        self.Element = elem
        self.ElementId = elem.Id
        self.ElementIdStr = str(get_id_val(elem.Id))
        self.CategoryName = cat_name
        self.ElementName = elem_name
        self.RefPointLabel = ref_point_label
        self.GridName = grid_name

        self.PrimaryGrid = primary_grid
        self.DimGrids = dim_grids if dim_grids is not None else ([primary_grid] if primary_grid else [])
        self.PrimaryCurSignedMm = cur_signed_mm
        self.AxisInfo = axis_info
        self.RefWorldPt = ref_world_pt

        self.CurrentDistDisplay = format_mm(abs(cur_signed_mm))
        self._target_abs_mm = abs(target_abs_mm)
        self._target_display = format_mm(self._target_abs_mm)
        self.DeltaDisplay = format_delta_mm(self._target_abs_mm - abs(cur_signed_mm))

        self.MoveVec = move_vec
        self.RotAxisPt = rot_axis_pt
        self.RotAngle = rot_angle
        self.PassOrder = pass_order
        self.StatusText = status_text
        self.CanFix = can_fix
        self.IsSelected = False

        self.IsUserEdited = False
        self.CustomTargetAbsMm = None

    @property
    def TargetDistDisplay(self):
        return self._target_display

    @TargetDistDisplay.setter
    def TargetDistDisplay(self, value):
        parsed = parse_mm_text(value)
        if parsed is None:
            return
        if abs(parsed - self._target_abs_mm) < 1e-11:
            self._target_display = format_mm(self._target_abs_mm)
            return

        self._target_abs_mm = parsed
        self._target_display = format_mm(parsed)
        self.IsUserEdited = True
        self.CustomTargetAbsMm = parsed

        # Giu nguyen dau goc so voi Grid
        sign = 1.0 if self.PrimaryCurSignedMm >= 0.0 else -1.0
        new_signed_target_mm = sign * parsed
        signed_delta_mm = new_signed_target_mm - self.PrimaryCurSignedMm
        self.DeltaDisplay = format_delta_mm(parsed - abs(self.PrimaryCurSignedMm))
        self.MoveVec = _compute_move_vec_from_axis_info(self.AxisInfo, signed_delta_mm)

        if self.CanFix:
            self.IsSelected = True
            self.StatusText = u"Chỉnh tay → {0} mm".format(self._target_display)


def _analyze_location_curve(doc, elem, loc, groups, step_mm, max_tol_mm, straighten):
    is_wall = isinstance(elem, Wall)
    if is_wall:
        pts = get_wall_core_centerline_endpoints(elem)
        if pts is None:
            return None
        p0, p1 = pts
        ref_label = u"Core Centerline"
    else:
        curve = loc.Curve
        if not isinstance(curve, Line):
            return None
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        ref_label = u"Location Line"

    u_line = _normalize_dir_2d(p1.X - p0.X, p1.Y - p0.Y)
    if u_line is None:
        return None

    mid = XYZ(0.5 * (p0.X + p1.X), 0.5 * (p0.Y + p1.Y), 0.5 * (p0.Z + p1.Z))
    cos_match = math.cos(math.radians(ANGLE_MATCH_DEG))

    best_grp = None
    best_dot = 0.0
    for grp in groups:
        d = abs(grp.ux * u_line[0] + grp.uy * u_line[1])
        if d >= cos_match and d > best_dot:
            best_dot = d
            best_grp = grp

    if best_grp is None:
        return None

    grid_ref, signed_ft = best_grp.nearest_grid(mid.X, mid.Y)
    if grid_ref is None:
        return None

    d0_mm = grid_ref.signed_dist_ft(p0.X, p0.Y) * FT_TO_MM
    d1_mm = grid_ref.signed_dist_ft(p1.X, p1.Y) * FT_TO_MM
    skew_mm = abs(d0_mm - d1_mm)

    rot_angle = 0.0
    rot_pt = None
    if straighten and skew_mm > MIN_EPS_MM:
        if max_tol_mm is None or skew_mm <= max_tol_mm:
            ang_line = math.atan2(p1.Y - p0.Y, p1.X - p0.X)
            ang_grid = math.atan2(grid_ref.uy, grid_ref.ux)
            diff = ang_grid - ang_line
            while diff > math.pi * 0.5:
                diff -= math.pi
            while diff < -math.pi * 0.5:
                diff += math.pi
            if abs(diff) > 1e-11:
                rot_angle = diff
                rot_pt = mid

    cur_mm = signed_ft * FT_TO_MM
    target_mm, delta_mm = _round_delta_mm(cur_mm, step_mm)

    need_move = _is_within_tol(delta_mm, max_tol_mm)
    need_rot = abs(rot_angle) > 1e-11
    if not need_move and not need_rot:
        return None

    axis_info = {"kind": "curve", "nx": best_grp.nx, "ny": best_grp.ny}
    move_vec = _compute_move_vec_from_axis_info(axis_info, delta_mm if need_move else 0.0)

    cat_name = elem.Category.Name
    elem_name = _get_element_type_name(doc, elem)
    bic_int = get_id_val(elem.Category.Id)
    pass_order = 1 if bic_int in WALL_AND_FRAME_BICS else 2

    if elem.Pinned:
        return CheckResultItem(
            elem, cat_name, elem_name, ref_label, grid_ref.name,
            cur_mm, abs(target_mm), move_vec, grid_ref, axis_info, mid,
            dim_grids=[grid_ref], rot_axis_pt=rot_pt, rot_angle=rot_angle,
            pass_order=pass_order, status_text=u"Đang bị Pin (bỏ qua)", can_fix=False,
        )

    status = u"Lệch góc + khoảng cách" if (need_rot and need_move) else (
        u"Lệch góc nhẹ" if need_rot else u"Lệch số - Có thể sửa"
    )
    return CheckResultItem(
        elem, cat_name, elem_name, ref_label, grid_ref.name,
        cur_mm, abs(target_mm), move_vec, grid_ref, axis_info, mid,
        dim_grids=[grid_ref], rot_axis_pt=rot_pt, rot_angle=rot_angle,
        pass_order=pass_order, status_text=status, can_fix=True,
    )


def _analyze_door_window_on_wall(doc, elem, pt, wall, groups, step_mm, max_tol_mm):
    w_loc = wall.Location
    if not isinstance(w_loc, LocationCurve) or not isinstance(w_loc.Curve, Line):
        return None
    wp0 = w_loc.Curve.GetEndPoint(0)
    wp1 = w_loc.Curve.GetEndPoint(1)
    w_dir = _normalize_dir_2d(wp1.X - wp0.X, wp1.Y - wp0.Y)
    if w_dir is None:
        return None

    best_grp = None
    best_proj = 0.0
    for grp in groups:
        proj = abs(w_dir[0] * grp.nx + w_dir[1] * grp.ny)
        if proj > 0.1 and proj > best_proj:
            best_proj = proj
            best_grp = grp

    if best_grp is None:
        return None

    bic_int = get_id_val(elem.Category.Id)
    is_door_win = bic_int in DOOR_WINDOW_BICS
    width_ft = get_door_window_width_ft(doc, elem) if is_door_win else None

    if width_ft is not None and width_ft > 1e-6:
        half_w = 0.5 * width_ft
        pt_a = XYZ(pt.X - half_w * w_dir[0], pt.Y - half_w * w_dir[1], pt.Z)
        pt_b = XYZ(pt.X + half_w * w_dir[0], pt.Y + half_w * w_dir[1], pt.Z)

        ga, sda = best_grp.nearest_grid(pt_a.X, pt_a.Y)
        gb, sdb = best_grp.nearest_grid(pt_b.X, pt_b.Y)
        if ga is None and gb is None:
            return None
        if ga is not None and (gb is None or abs(sda) <= abs(sdb)):
            grid_ref, signed_ft, ref_pt = ga, sda, pt_a
        else:
            grid_ref, signed_ft, ref_pt = gb, sdb, pt_b

        w_mm_int = int(round(width_ft * FT_TO_MM))
        ref_label = u"Mép W cửa (W={0})".format(w_mm_int)
    else:
        grid_ref, signed_ft = best_grp.nearest_grid(pt.X, pt.Y)
        if grid_ref is None:
            return None
        ref_pt = pt
        ref_label = u"Tâm đối tượng"

    cur_mm = signed_ft * FT_TO_MM
    target_mm, delta_mm = _round_delta_mm(cur_mm, step_mm)
    if not _is_within_tol(delta_mm, max_tol_mm):
        return None

    proj_signed = w_dir[0] * best_grp.nx + w_dir[1] * best_grp.ny
    along_ft = (delta_mm / FT_TO_MM) / proj_signed
    along_mm = abs(along_ft * FT_TO_MM)
    if max_tol_mm is not None and along_mm > max_tol_mm:
        return None

    axis_info = {"kind": "along_wall", "w_dir": w_dir, "proj_signed": proj_signed}
    move_vec = _compute_move_vec_from_axis_info(axis_info, delta_mm)
    cat_name = elem.Category.Name
    elem_name = _get_element_type_name(doc, elem)

    if elem.Pinned:
        return CheckResultItem(
            elem, cat_name, elem_name, ref_label, grid_ref.name,
            cur_mm, abs(target_mm), move_vec, grid_ref, axis_info, ref_pt,
            dim_grids=[grid_ref], pass_order=2,
            status_text=u"Đang bị Pin (bỏ qua)", can_fix=False,
        )

    return CheckResultItem(
        elem, cat_name, elem_name, ref_label, grid_ref.name,
        cur_mm, abs(target_mm), move_vec, grid_ref, axis_info, ref_pt,
        dim_grids=[grid_ref], pass_order=2,
        status_text=u"Lệch dọc tường - Có thể sửa", can_fix=True,
    )


def _analyze_independent_point(doc, elem, pt, indep_groups, step_mm, max_tol_mm, pass_order=2, ref_label=u"Tâm / Điểm đặt"):
    if not indep_groups or pt is None:
        return None

    g1 = indep_groups[0]
    grid1, sd1_ft = g1.nearest_grid(pt.X, pt.Y)
    if grid1 is None:
        return None
    cur1_mm = sd1_ft * FT_TO_MM
    tgt1_mm, d1_mm = _round_delta_mm(cur1_mm, step_mm)
    fix1 = _is_within_tol(d1_mm, max_tol_mm)

    if len(indep_groups) == 1:
        if not fix1:
            return None
        axis_info = {"kind": "point_1", "nx": g1.nx, "ny": g1.ny}
        move_vec = _compute_move_vec_from_axis_info(axis_info, d1_mm)
        grid_label = grid1.name
        primary_grid = grid1
        primary_cur_mm = cur1_mm
        primary_tgt_abs = abs(tgt1_mm)
        dim_grids = [grid1]
    else:
        g2 = indep_groups[1]
        grid2, sd2_ft = g2.nearest_grid(pt.X, pt.Y)
        if grid2 is None:
            return None
        cur2_mm = sd2_ft * FT_TO_MM
        tgt2_mm, d2_mm = _round_delta_mm(cur2_mm, step_mm)
        fix2 = _is_within_tol(d2_mm, max_tol_mm)
        if not fix1 and not fix2:
            return None

        d1_ft = (d1_mm / FT_TO_MM) if fix1 else 0.0
        d2_ft = (d2_mm / FT_TO_MM) if fix2 else 0.0

        det = g1.nx * g2.ny - g1.ny * g2.nx
        if abs(det) < 1e-9:
            return None
        mx = (d1_ft * g2.ny - d2_ft * g1.ny) / det
        my = (g1.nx * d2_ft - g2.nx * d1_ft) / det
        move_vec = XYZ(mx, my, 0.0)

        if fix1 and fix2:
            grid_label = u"{0}, {1}".format(grid1.name, grid2.name)
            dim_grids = [grid1, grid2]
            if abs(d1_mm) >= abs(d2_mm):
                primary_grid, primary_cur_mm, primary_tgt_abs = grid1, cur1_mm, abs(tgt1_mm)
                axis_info = {
                    "kind": "point_2", "primary_idx": 1,
                    "g1_n": (g1.nx, g1.ny), "g2_n": (g2.nx, g2.ny),
                    "other_delta_ft": d2_ft,
                }
            else:
                primary_grid, primary_cur_mm, primary_tgt_abs = grid2, cur2_mm, abs(tgt2_mm)
                axis_info = {
                    "kind": "point_2", "primary_idx": 2,
                    "g1_n": (g1.nx, g1.ny), "g2_n": (g2.nx, g2.ny),
                    "other_delta_ft": d1_ft,
                }
        elif fix1:
            grid_label = grid1.name
            dim_grids = [grid1]
            primary_grid, primary_cur_mm, primary_tgt_abs = grid1, cur1_mm, abs(tgt1_mm)
            axis_info = {
                "kind": "point_2", "primary_idx": 1,
                "g1_n": (g1.nx, g1.ny), "g2_n": (g2.nx, g2.ny),
                "other_delta_ft": 0.0,
            }
        else:
            grid_label = grid2.name
            dim_grids = [grid2]
            primary_grid, primary_cur_mm, primary_tgt_abs = grid2, cur2_mm, abs(tgt2_mm)
            axis_info = {
                "kind": "point_2", "primary_idx": 2,
                "g1_n": (g1.nx, g1.ny), "g2_n": (g2.nx, g2.ny),
                "other_delta_ft": 0.0,
            }

    cat_name = elem.Category.Name
    elem_name = _get_element_type_name(doc, elem)
    if elem.Pinned:
        return CheckResultItem(
            elem, cat_name, elem_name, ref_label, grid_label,
            primary_cur_mm, primary_tgt_abs, move_vec, primary_grid, axis_info, pt,
            dim_grids=dim_grids, pass_order=pass_order,
            status_text=u"Đang bị Pin (bỏ qua)", can_fix=False,
        )

    return CheckResultItem(
        elem, cat_name, elem_name, ref_label, grid_label,
        primary_cur_mm, primary_tgt_abs, move_vec, primary_grid, axis_info, pt,
        dim_grids=dim_grids, pass_order=pass_order,
        status_text=u"Lệch số - Có thể sửa", can_fix=True,
    )


def _analyze_single_element(doc, el, groups, indep_groups, step_mm, max_tol_mm, straighten, check_hosted, include_sketch):
    bic_int = get_id_val(el.Category.Id)

    if bic_int in COLUMN_BICS:
        col_center = get_column_center_point(el)
        if col_center is not None:
            return _analyze_independent_point(
                doc, el, col_center, indep_groups, step_mm, max_tol_mm,
                pass_order=1, ref_label=u"Tâm cột",
            )
        return None

    loc = el.Location
    if isinstance(loc, LocationCurve):
        return _analyze_location_curve(doc, el, loc, groups, step_mm, max_tol_mm, straighten)

    if isinstance(loc, LocationPoint):
        pt = loc.Point
        host = getattr(el, "Host", None)
        if isinstance(host, Wall):
            if check_hosted:
                return _analyze_door_window_on_wall(doc, el, pt, host, groups, step_mm, max_tol_mm)
            return None
        p_order = 1 if bic_int in WALL_AND_FRAME_BICS else 2
        return _analyze_independent_point(
            doc, el, pt, indep_groups, step_mm, max_tol_mm,
            pass_order=p_order, ref_label=u"Điểm đặt",
        )

    if include_sketch:
        bbox = el.get_BoundingBox(None)
        if bbox is not None:
            center = XYZ(
                0.5 * (bbox.Min.X + bbox.Max.X),
                0.5 * (bbox.Min.Y + bbox.Max.Y),
                0.5 * (bbox.Min.Z + bbox.Max.Z),
            )
            return _analyze_independent_point(
                doc, el, center, indep_groups, step_mm, max_tol_mm,
                pass_order=3, ref_label=u"Tâm hình học",
            )
    return None


def scan_model(doc, uidoc, scope_mode, step_mm, max_tol_mm, straighten, check_hosted, include_sketch):
    """Quet va tra ve (total_scanned, results_list, grid_count)."""
    groups = collect_grid_groups(doc)
    if not groups:
        return 0, [], 0

    grid_count = sum(len(g.grids) for g in groups)
    indep_groups = _pick_two_independent_groups(groups)
    elements = collect_target_elements(doc, uidoc, scope_mode, include_sketch)

    results = []
    for el in elements:
        try:
            item = _analyze_single_element(
                doc, el, groups, indep_groups, step_mm, max_tol_mm,
                straighten, check_hosted, include_sketch,
            )
            if item is not None:
                results.append(item)
        except Exception:
            continue

    results.sort(key=lambda r: (r.PassOrder, r.CategoryName, int(r.ElementIdStr)))
    return len(elements), results, grid_count


# ---------------------------------------------------------------------------
# Tu dong tao Dim kiem tra khi Zoom (co gian lop 3.0mm * view.Scale) & Xoa Dim
# ---------------------------------------------------------------------------

def _get_grid_dim_reference(grid_ref):
    try:
        r = Reference(grid_ref.element)
        if r is not None:
            return r
    except Exception:
        pass
    try:
        c = grid_ref.element.Curve
        if c is not None and c.Reference is not None:
            return c.Reference
    except Exception:
        pass
    return None


def _get_wall_core_dim_reference(doc, wall):
    uid = wall.UniqueId
    for suffix in (":-9999:4", ":-9999:1"):
        try:
            ref = Reference.ParseFromStableRepresentation(doc, "{0}{1}".format(uid, suffix))
            if ref is not None:
                return ref
        except Exception:
            pass
    try:
        return Reference(wall)
    except Exception:
        return None


def _get_candidate_elem_refs(doc, elem):
    """Tra ve danh sach Reference ung vien de Dim theo dung quy tac tung loai doi tuong."""
    if isinstance(elem, Wall):
        r = _get_wall_core_dim_reference(doc, elem)
        return [r] if r is not None else []

    bic_int = get_id_val(elem.Category.Id)
    refs = []

    if isinstance(elem, FamilyInstance):
        if bic_int in DOOR_WINDOW_BICS:
            # Uu tien mep W cua (Left/Right), fallback CenterLeftRight
            for rt in (
                FamilyInstanceReferenceType.Left,
                FamilyInstanceReferenceType.Right,
                FamilyInstanceReferenceType.CenterLeftRight,
            ):
                try:
                    found = elem.GetReferences(rt)
                    if found:
                        for f in found:
                            refs.append(f)
                except Exception:
                    pass
            return refs

        # Cot va cac FamilyInstance khac: uu tien tam (CenterLeftRight / CenterFrontBack)
        for rt in (
            FamilyInstanceReferenceType.CenterLeftRight,
            FamilyInstanceReferenceType.CenterFrontBack,
        ):
            try:
                found = elem.GetReferences(rt)
                if found:
                    for f in found:
                        refs.append(f)
            except Exception:
                pass
        if refs:
            return refs

    try:
        loc = elem.Location
        if isinstance(loc, LocationCurve) and loc.Curve is not None and loc.Curve.Reference is not None:
            refs.append(loc.Curve.Reference)
    except Exception:
        pass

    try:
        refs.append(Reference(elem))
    except Exception:
        pass

    return refs


def _try_create_single_dim(doc, view, grid_ref, elem, ref_pt, expected_abs_ft, offset_along_grid_ft, dim_type):
    """Thu tao 1 Dimension kiem tra tu grid_ref den elem (chon dung mep W gan nhat neu la cua)."""
    g_ref = _get_grid_dim_reference(grid_ref)
    if g_ref is None:
        return None

    cand_refs = _get_candidate_elem_refs(doc, elem)
    if not cand_refs:
        return None

    z_val = ref_pt.Z
    try:
        if view.GenLevel is not None:
            z_val = view.GenLevel.Elevation
    except Exception:
        pass

    p_elem = XYZ(
        ref_pt.X + offset_along_grid_ft * grid_ref.ux,
        ref_pt.Y + offset_along_grid_ft * grid_ref.uy,
        z_val,
    )
    p_grid = grid_ref.project_point_on_grid(p_elem)

    # Bao dam line co chieu dai du de CreateBound khong loi (ke ca khi doi tuong sat Grid)
    dist_ft = math.hypot(p_elem.X - p_grid.X, p_elem.Y - p_grid.Y)
    if dist_ft < 0.1:
        p_a = XYZ(p_grid.X - 0.5 * grid_ref.nx, p_grid.Y - 0.5 * grid_ref.ny, z_val)
        p_b = XYZ(p_grid.X + 0.5 * grid_ref.nx, p_grid.Y + 0.5 * grid_ref.ny, z_val)
    else:
        p_a = p_grid
        p_b = p_elem

    try:
        dim_line = Line.CreateBound(p_a, p_b)
    except Exception:
        return None

    bic_int = get_id_val(elem.Category.Id)
    is_door_win = bic_int in DOOR_WINDOW_BICS

    # Neu la cua/cua so (co ca Left va Right): chon ref co dim.Value khop nhat voi expected_abs_ft (mep W gan Grid)
    if is_door_win and len(cand_refs) > 1:
        best_ref = None
        best_err = None
        for cr in cand_refs:
            st = SubTransaction(doc)
            try:
                st.Start()
                ra = ReferenceArray()
                ra.Append(g_ref)
                ra.Append(cr)
                tmp_dim = doc.Create.NewDimension(view, dim_line, ra)
                if tmp_dim is not None and tmp_dim.Value is not None:
                    err = abs(tmp_dim.Value - expected_abs_ft)
                    if best_err is None or err < best_err:
                        best_err = err
                        best_ref = cr
            except Exception:
                pass
            finally:
                try:
                    if st.HasStarted() and not st.HasEnded():
                        st.RollBack()
                except Exception:
                    pass
        if best_ref is not None:
            cand_refs = [best_ref]

    for cr in cand_refs:
        try:
            ra = ReferenceArray()
            ra.Append(g_ref)
            ra.Append(cr)
            dim = doc.Create.NewDimension(view, dim_line, ra)
            if dim is not None:
                if dim_type is not None:
                    try:
                        dim.DimensionType = dim_type
                    except Exception:
                        pass
                return dim
        except Exception:
            continue
    return None


def _find_check_dim_type(doc):
    """Tim DimensionType phu hop (uu tien loai mau do neu co trong du an)."""
    try:
        dts = FilteredElementCollector(doc).OfClass(DimensionType).ToElements()
        for dt in dts:
            name = u"{0}".format(dt.Name) if hasattr(dt, "Name") else u""
            low = name.lower()
            if u"赤" in name or u"red" in low:
                return dt
    except Exception:
        pass
    return None


def create_check_dimensions(doc, items, old_dim_ids=None):
    """Tao cac Dimension kiem tra tu Grid chuan den cac doi tuong dang Zoom.
    Tu dong xoa old_dim_ids (neu truyen vao) va gian lop Dim theo 3.0mm * view.Scale.
    Tra ve danh sach ElementId cua cac Dim moi tao.
    """
    view = doc.ActiveView
    if view is None or view.ViewType not in DIM_SUPPORTED_VIEW_TYPES:
        return []

    view_scale = view.Scale if (view.Scale and view.Scale > 0) else 100
    # Quy tac khoang cach giua cac lop Dimension: 3.0mm tren kho giay * ti le View
    layer_spacing_ft = (3.0 * view_scale) / FT_TO_MM

    dim_type = _find_check_dim_type(doc)
    dim_ogs = OverrideGraphicSettings()
    dim_ogs.SetProjectionLineColor(Color(220, 38, 38))

    created_ids = []
    # Dem so luong dim theo tung Grid de gian lop khong bi de chu
    grid_layer_counts = {}

    t = Transaction(doc, u"Check Model - Tạo Dim kiểm tra")
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(WarningSwallower())
    t.SetFailureHandlingOptions(opts)
    t.Start()

    try:
        if old_dim_ids:
            for did in old_dim_ids:
                try:
                    if doc.GetElement(did) is not None:
                        doc.Delete(did)
                except Exception:
                    pass

        for it in items:
            el = doc.GetElement(it.ElementId)
            if el is None or it.RefWorldPt is None:
                continue
            target_grids = it.DimGrids if it.DimGrids else ([it.PrimaryGrid] if it.PrimaryGrid else [])
            for g_ref in target_grids:
                if g_ref is None:
                    continue
                gid_key = get_id_val(g_ref.id)
                layer_idx = grid_layer_counts.get(gid_key, 0)
                grid_layer_counts[gid_key] = layer_idx + 1
                offset_ft = layer_idx * layer_spacing_ft

                expected_ft = abs(g_ref.signed_dist_ft(it.RefWorldPt.X, it.RefWorldPt.Y))
                dim = _try_create_single_dim(
                    doc, view, g_ref, el, it.RefWorldPt, expected_ft, offset_ft, dim_type
                )
                if dim is not None:
                    try:
                        view.SetElementOverrides(dim.Id, dim_ogs)
                    except Exception:
                        pass
                    created_ids.append(dim.Id)

        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        return []

    return created_ids


def clear_check_dimensions(doc, dim_ids):
    """Xoa cac Dimension kiem tra da tao."""
    if not dim_ids:
        return 0
    deleted = 0
    t = Transaction(doc, u"Check Model - Xóa Dim kiểm tra")
    t.Start()
    try:
        for did in dim_ids:
            try:
                if doc.GetElement(did) is not None:
                    doc.Delete(did)
                    deleted += 1
            except Exception:
                pass
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        raise
    return deleted


# ---------------------------------------------------------------------------
# Override mau doi tuong da chinh sua & Xoa Override
# ---------------------------------------------------------------------------

def _get_solid_fill_pattern_id(doc):
    try:
        patterns = FilteredElementCollector(doc).OfClass(FillPatternElement).ToElements()
        for fpe in patterns:
            fp = fpe.GetFillPattern()
            if fp is not None and fp.IsSolidFill:
                return fpe.Id
    except Exception:
        pass
    return ElementId.InvalidElementId


def _build_override_settings(doc, rgb_tuple):
    r, g, b = rgb_tuple
    col = Color(r, g, b)
    ogs = OverrideGraphicSettings()
    ogs.SetProjectionLineColor(col)
    ogs.SetCutLineColor(col)
    solid_id = _get_solid_fill_pattern_id(doc)
    if solid_id != ElementId.InvalidElementId:
        try:
            ogs.SetSurfaceForegroundPatternId(solid_id)
            ogs.SetSurfaceForegroundPatternColor(col)
            ogs.SetSurfaceForegroundPatternVisible(True)
        except Exception:
            pass
        try:
            ogs.SetCutForegroundPatternId(solid_id)
            ogs.SetCutForegroundPatternColor(col)
            ogs.SetCutForegroundPatternVisible(True)
        except Exception:
            pass
    return ogs


def _ogs_matches_tool_colors(ogs, rgb_set):
    """Kiem tra OverrideGraphicSettings co dang mang mau override do tool Check Model to hay khong."""
    if ogs is None:
        return False
    color_attrs = (
        "ProjectionLineColor",
        "CutLineColor",
        "SurfaceForegroundPatternColor",
        "CutForegroundPatternColor",
    )
    for attr in color_attrs:
        try:
            col = getattr(ogs, attr, None)
            if col is not None and col.IsValid:
                rgb = (int(col.Red), int(col.Green), int(col.Blue))
                if rgb in rgb_set:
                    return True
        except Exception:
            continue
    return False


def clear_color_overrides(doc, tracked_element_ids=None):
    """Xoa OverrideGraphicSettings cua tat ca doi tuong da duoc tool lam tron & to mau tren ActiveView.
    Ho tro xoa ca cac doi tuong da to tu phien truoc (ke ca sau khi dong/mo lai tool hoac file Revit).
    """
    view = doc.ActiveView
    if view is None:
        return 0

    rgb_set = set(OVERRIDE_COLORS.values())
    target_ids = []
    seen = set()

    if tracked_element_ids:
        for eid in tracked_element_ids:
            iv = get_id_val(eid)
            if iv not in seen and doc.GetElement(eid) is not None:
                seen.add(iv)
                target_ids.append(eid)

    # Quet them tat ca doi tuong Model trong ActiveView dang co mau Override cua tool
    try:
        view_elems = FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType().ToElements()
        for el in view_elems:
            if not _is_model_element(el):
                continue
            iv = get_id_val(el.Id)
            if iv in seen:
                continue
            try:
                ogs = view.GetElementOverrides(el.Id)
                if _ogs_matches_tool_colors(ogs, rgb_set):
                    seen.add(iv)
                    target_ids.append(el.Id)
            except Exception:
                continue
    except Exception:
        pass

    if not target_ids:
        return 0

    cleared = 0
    empty_ogs = OverrideGraphicSettings()
    t = Transaction(doc, u"Check Model - Xóa Override màu")
    t.Start()
    try:
        for eid in target_ids:
            try:
                if doc.GetElement(eid) is not None:
                    view.SetElementOverrides(eid, empty_ogs)
                    cleared += 1
            except Exception:
                pass
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        raise
    return cleared


def _recompute_custom_move_for_current_pos(doc, el, item):
    """Tinh lai MoveVec tu vi tri hien tai cua el den dung CustomTargetAbsMm so voi PrimaryGrid."""
    g_ref = item.PrimaryGrid
    if g_ref is None or item.CustomTargetAbsMm is None:
        return item.MoveVec

    cur_pt = None
    bic_int = get_id_val(el.Category.Id)
    if bic_int in COLUMN_BICS:
        cur_pt = get_column_center_point(el)
    elif isinstance(el, Wall):
        pts = get_wall_core_centerline_endpoints(el)
        if pts is not None:
            p0, p1 = pts
            cur_pt = XYZ(0.5 * (p0.X + p1.X), 0.5 * (p0.Y + p1.Y), 0.5 * (p0.Z + p1.Z))
    else:
        loc = el.Location
        if isinstance(loc, LocationCurve) and isinstance(loc.Curve, Line):
            p0 = loc.Curve.GetEndPoint(0)
            p1 = loc.Curve.GetEndPoint(1)
            cur_pt = XYZ(0.5 * (p0.X + p1.X), 0.5 * (p0.Y + p1.Y), 0.5 * (p0.Z + p1.Z))
        elif isinstance(loc, LocationPoint):
            pt = loc.Point
            host = getattr(el, "Host", None)
            if isinstance(host, Wall) and bic_int in DOOR_WINDOW_BICS:
                width_ft = get_door_window_width_ft(doc, el)
                w_dir = item.AxisInfo.get("w_dir")
                if width_ft is not None and width_ft > 1e-6 and w_dir is not None:
                    half_w = 0.5 * width_ft
                    pa = XYZ(pt.X - half_w * w_dir[0], pt.Y - half_w * w_dir[1], pt.Z)
                    pb = XYZ(pt.X + half_w * w_dir[0], pt.Y + half_w * w_dir[1], pt.Z)
                    da = abs(g_ref.signed_dist_ft(pa.X, pa.Y))
                    db = abs(g_ref.signed_dist_ft(pb.X, pb.Y))
                    cur_pt = pa if da <= db else pb
                else:
                    cur_pt = pt
            else:
                cur_pt = pt

    if cur_pt is None:
        return item.MoveVec

    cur_signed_mm = g_ref.signed_dist_ft(cur_pt.X, cur_pt.Y) * FT_TO_MM
    sign = 1.0 if cur_signed_mm >= 0.0 else -1.0
    signed_delta_mm = (sign * item.CustomTargetAbsMm) - cur_signed_mm
    return _compute_move_vec_from_axis_info(item.AxisInfo, signed_delta_mm)


def _start_tx(doc, name):
    t = Transaction(doc, name)
    opts = t.GetFailureHandlingOptions()
    opts.SetFailuresPreprocessor(WarningSwallower())
    t.SetFailureHandlingOptions(opts)
    t.Start()
    return t


def _measure_item_dist_mm(doc, item):
    """Do lai khoang cach co dau (mm) hien tai tu item.PrimaryGrid den diem chuan cua doi tuong."""
    g_ref = item.PrimaryGrid
    if g_ref is None:
        return None
    el = doc.GetElement(item.ElementId)
    if el is None:
        return None

    bic_int = get_id_val(el.Category.Id)
    cur_pt = None
    if bic_int in COLUMN_BICS:
        cur_pt = get_column_center_point(el)
    elif isinstance(el, Wall):
        pts = get_wall_core_centerline_endpoints(el)
        if pts is not None:
            p0, p1 = pts
            cur_pt = XYZ(0.5 * (p0.X + p1.X), 0.5 * (p0.Y + p1.Y), 0.5 * (p0.Z + p1.Z))
    else:
        loc = el.Location
        if isinstance(loc, LocationCurve) and isinstance(loc.Curve, Line):
            p0 = loc.Curve.GetEndPoint(0)
            p1 = loc.Curve.GetEndPoint(1)
            cur_pt = XYZ(0.5 * (p0.X + p1.X), 0.5 * (p0.Y + p1.Y), 0.5 * (p0.Z + p1.Z))
        elif isinstance(loc, LocationPoint):
            pt = loc.Point
            host = getattr(el, "Host", None)
            if isinstance(host, Wall) and bic_int in DOOR_WINDOW_BICS:
                width_ft = get_door_window_width_ft(doc, el)
                w_dir = item.AxisInfo.get("w_dir") if item.AxisInfo else None
                if width_ft is not None and width_ft > 1e-6 and w_dir is not None:
                    half_w = 0.5 * width_ft
                    pa = XYZ(pt.X - half_w * w_dir[0], pt.Y - half_w * w_dir[1], pt.Z)
                    pb = XYZ(pt.X + half_w * w_dir[0], pt.Y + half_w * w_dir[1], pt.Z)
                    da = abs(g_ref.signed_dist_ft(pa.X, pa.Y))
                    db = abs(g_ref.signed_dist_ft(pb.X, pb.Y))
                    cur_pt = pa if da <= db else pb
                else:
                    cur_pt = pt
            else:
                cur_pt = pt

    if cur_pt is None:
        return None
    return g_ref.signed_dist_ft(cur_pt.X, cur_pt.Y) * FT_TO_MM


def _move_or_set_curve(doc, eid, mv):
    """Uu tien gan truc tiep loc.Curve cho Wall thang de dat do chinh xac double tuyet doi;
    fallback ve MoveElement cho cac doi tuong khac.
    """
    el = doc.GetElement(eid)
    if isinstance(el, Wall):
        loc = el.Location
        if isinstance(loc, LocationCurve) and isinstance(loc.Curve, Line):
            c = loc.Curve
            p0 = c.GetEndPoint(0)
            p1 = c.GetEndPoint(1)
            new_line = Line.CreateBound(p0 + mv, p1 + mv)
            loc.Curve = new_line
            return
    ElementTransformUtils.MoveElement(doc, eid, mv)


def _run_move_batch(doc, move_tasks, diag_notes=None):
    """Thuc thi danh sach (elem_id, move_vec, item_or_none) trong TransactionGroup hien tai.
    Cac vector sieu nho (< SMALL_MOVE_THRESHOLD_FT) duoc tach thanh 2 Transaction rieng
    (Nudge +0.05ft -> Commit -> tinh lai vector dich tuyet doi & gan Curve/Move -> Commit).
    Tra ve (moved_ids, failed_count).
    """
    small_tasks = []
    normal_tasks = []
    for task in move_tasks:
        eid, mv, it_ref = task
        length = _vec_len(mv)
        if length <= 1e-13:
            continue
        if length < SMALL_MOVE_THRESHOLD_FT:
            nudge = _vec_unit_scaled(mv, TWO_STEP_NUDGE_FT)
            small_tasks.append((eid, mv, nudge, it_ref))
        else:
            normal_tasks.append((eid, mv, it_ref))

    moved_ids = []
    failed_count = 0
    nudged_ok = []

    if small_tasks:
        before_map = {}
        for eid, mv, nudge, it_ref in small_tasks:
            if it_ref is not None:
                before_map[get_id_val(eid)] = _measure_item_dist_mm(doc, it_ref)

        t1 = _start_tx(doc, u"Check Model - Bước đệm dịch chuyển nhỏ")
        try:
            for eid, mv, nudge, it_ref in small_tasks:
                try:
                    _move_or_set_curve(doc, eid, nudge)
                    nudged_ok.append((eid, mv, nudge, it_ref))
                except Exception:
                    failed_count += 1
            t1.Commit()
        except Exception:
            if t1.HasStarted():
                t1.RollBack()
            raise

        after_t1_map = {}
        for eid, mv, nudge, it_ref in nudged_ok:
            if it_ref is not None:
                after_t1_map[get_id_val(eid)] = _measure_item_dist_mm(doc, it_ref)

    if nudged_ok or normal_tasks:
        t2 = _start_tx(doc, u"Check Model - Dịch chuyển về vị trí chuẩn")
        try:
            for eid, mv, nudge, it_ref in nudged_ok:
                try:
                    # Tinh lai vector dich chinh xac tu vi tri thuc te sau t1 ve dung target_abs_mm
                    final_mv = mv - nudge
                    if it_ref is not None and it_ref.PrimaryGrid is not None and it_ref.AxisInfo is not None:
                        cur_mm = _measure_item_dist_mm(doc, it_ref)
                        if cur_mm is not None:
                            sign = 1.0 if cur_mm >= 0.0 else -1.0
                            tgt_abs = it_ref._target_abs_mm
                            signed_delta_mm = (sign * tgt_abs) - cur_mm
                            final_mv = _compute_move_vec_from_axis_info(it_ref.AxisInfo, signed_delta_mm)
                    _move_or_set_curve(doc, eid, final_mv)
                    moved_ids.append(eid)
                except Exception:
                    failed_count += 1
            for eid, mv, it_ref in normal_tasks:
                try:
                    ElementTransformUtils.MoveElement(doc, eid, mv)
                    moved_ids.append(eid)
                except Exception:
                    failed_count += 1
            t2.Commit()
        except Exception:
            if t2.HasStarted():
                t2.RollBack()
            raise

        # Kiem tra chuan doan sau t2 cho cac phan tu small_tasks
        if diag_notes is not None and nudged_ok:
            for eid, mv, nudge, it_ref in nudged_ok:
                if it_ref is None:
                    continue
                after_t2 = _measure_item_dist_mm(doc, it_ref)
                if after_t2 is not None and abs(abs(after_t2) - it_ref._target_abs_mm) > 1e-9:
                    iv = get_id_val(eid)
                    b_val = before_map.get(iv)
                    t1_val = after_t1_map.get(iv)
                    diag_notes.append(
                        u"ID {0}: trước={1}, sau bước 1={2}, sau bước 2={3} (đích={4})".format(
                            iv,
                            format_mm(abs(b_val)) if b_val is not None else u"?",
                            format_mm(abs(t1_val)) if t1_val is not None else u"?",
                            format_mm(abs(after_t2)),
                            format_mm(it_ref._target_abs_mm),
                        )
                    )

    return moved_ids, failed_count


def apply_fixes(doc, items, step_mm, max_tol_mm, straighten, check_hosted, override_color_rgb=None):
    """Thuc thi lam tron trong 1 TransactionGroup (gop thanh 1 buoc Undo) voi Two-step Transaction
    cho sai so sieu nho va Override mau cho cac doi tuong da thay doi.
    Tra ve (fixed_count, failed_count, fixed_ids, diag_notes).
    """
    selected = [it for it in items if it.IsSelected and it.CanFix]
    if not selected:
        return 0, 0, [], []

    groups = collect_grid_groups(doc)
    indep_groups = _pick_two_independent_groups(groups)

    pass1 = [it for it in selected if it.PassOrder == 1]
    pass2 = [it for it in selected if it.PassOrder == 2]
    pass3 = [it for it in selected if it.PassOrder == 3]

    fixed_ids = []
    fixed_seen = set()
    failed_count = 0
    diag_notes = []

    def _add_fixed(eid):
        iv = get_id_val(eid)
        if iv not in fixed_seen:
            fixed_seen.add(iv)
            fixed_ids.append(eid)

    tg = TransactionGroup(doc, u"Check Model - Làm tròn khoảng cách theo Grid")
    tg.Start()

    try:
        # ---- Pass 1: Wall (Core Centerline), Column (Tam cot), Structural Framing ----
        p1_rot = [it for it in pass1 if it.RotAxisPt is not None and abs(it.RotAngle) > 1e-11]
        p1_no_rot = [it for it in pass1 if not (it.RotAxisPt is not None and abs(it.RotAngle) > 1e-11)]
        p1_move_tasks = []

        if p1_rot:
            t_rot = _start_tx(doc, u"Check Model - Nắn thẳng góc")
            try:
                for it in p1_rot:
                    try:
                        el = doc.GetElement(it.ElementId)
                        if el is None or el.Pinned:
                            failed_count += 1
                            continue
                        axis = Line.CreateBound(it.RotAxisPt, XYZ(it.RotAxisPt.X, it.RotAxisPt.Y, it.RotAxisPt.Z + 10.0))
                        ElementTransformUtils.RotateElement(doc, el.Id, axis, it.RotAngle)
                        _add_fixed(el.Id)
                    except Exception:
                        failed_count += 1
                t_rot.Commit()
            except Exception:
                if t_rot.HasStarted():
                    t_rot.RollBack()
                raise

            for it in p1_rot:
                el = doc.GetElement(it.ElementId)
                if el is None or el.Pinned:
                    continue
                if it.IsUserEdited:
                    mv = _recompute_custom_move_for_current_pos(doc, el, it)
                    p1_move_tasks.append((el.Id, mv, it))
                else:
                    loc = el.Location
                    if isinstance(loc, LocationCurve):
                        re_it = _analyze_location_curve(doc, el, loc, groups, step_mm, max_tol_mm, False)
                        if re_it is not None:
                            p1_move_tasks.append((el.Id, re_it.MoveVec, re_it))

        for it in p1_no_rot:
            el = doc.GetElement(it.ElementId)
            if el is None or el.Pinned:
                failed_count += 1
                continue
            p1_move_tasks.append((el.Id, it.MoveVec, it))

        if p1_move_tasks:
            m_ids, f_cnt = _run_move_batch(doc, p1_move_tasks, diag_notes=diag_notes)
            failed_count += f_cnt
            for eid in m_ids:
                _add_fixed(eid)

        # ---- Pass 2: Door/Window theo mep W cua + cac doi tuong doc lap ----
        if pass2:
            p2_rot_tasks = []
            p2_move_tasks = []
            for it in pass2:
                el = doc.GetElement(it.ElementId)
                if el is None or el.Pinned:
                    failed_count += 1
                    continue
                if it.IsUserEdited:
                    mv = _recompute_custom_move_for_current_pos(doc, el, it)
                    p2_move_tasks.append((el.Id, mv, it))
                else:
                    re_it = _analyze_single_element(
                        doc, el, groups, indep_groups, step_mm, max_tol_mm,
                        straighten, check_hosted, False,
                    )
                    if re_it is not None:
                        if re_it.RotAxisPt is not None and abs(re_it.RotAngle) > 1e-11:
                            p2_rot_tasks.append((el.Id, re_it.RotAxisPt, re_it.RotAngle))
                        p2_move_tasks.append((el.Id, re_it.MoveVec, re_it))

            if p2_rot_tasks:
                t_rot2 = _start_tx(doc, u"Check Model - Nắn thẳng góc Pass 2")
                try:
                    for eid, rpt, rang in p2_rot_tasks:
                        try:
                            axis = Line.CreateBound(rpt, XYZ(rpt.X, rpt.Y, rpt.Z + 10.0))
                            ElementTransformUtils.RotateElement(doc, eid, axis, rang)
                            _add_fixed(eid)
                        except Exception:
                            failed_count += 1
                    t_rot2.Commit()
                except Exception:
                    if t_rot2.HasStarted():
                        t_rot2.RollBack()
                    raise

            if p2_move_tasks:
                m_ids, f_cnt = _run_move_batch(doc, p2_move_tasks, diag_notes=diag_notes)
                failed_count += f_cnt
                for eid in m_ids:
                    _add_fixed(eid)

        # ---- Pass 3: Sketch/Khac ----
        if pass3:
            p3_move_tasks = []
            for it in pass3:
                el = doc.GetElement(it.ElementId)
                if el is None or el.Pinned:
                    failed_count += 1
                    continue
                p3_move_tasks.append((el.Id, it.MoveVec, it))
            if p3_move_tasks:
                m_ids, f_cnt = _run_move_batch(doc, p3_move_tasks, diag_notes=diag_notes)
                failed_count += f_cnt
                for eid in m_ids:
                    _add_fixed(eid)

        # ---- Override mau tren ActiveView ----
        if override_color_rgb is not None and fixed_ids:
            view = doc.ActiveView
            if view is not None:
                t_col = _start_tx(doc, u"Check Model - Override màu")
                try:
                    ogs = _build_override_settings(doc, override_color_rgb)
                    for eid in fixed_ids:
                        try:
                            view.SetElementOverrides(eid, ogs)
                        except Exception:
                            pass
                    t_col.Commit()
                except Exception:
                    if t_col.HasStarted():
                        t_col.RollBack()
                    raise

        tg.Assimilate()
    except Exception:
        if tg.HasStarted():
            tg.RollBack()
        raise

    return len(fixed_ids), failed_count, fixed_ids, diag_notes
