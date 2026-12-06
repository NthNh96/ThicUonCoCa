# -*- coding: utf-8 -*-
__title__ = "DIM\nWall"
__doc__ = """Tạo dim cho tường đã chọn, trên mặt bằng hoặc mặt cắt/đứng.
Tầng 1: tổng độ dày tường.
Tầng 2: mép hoàn thiện 2 bên -> detail line (1 dim liên tục).
Tầng 2 cách tầng 1 bằng Dimension Line Snap Distance.
Chữ cách mép tường 50 mm và mép dưới chữ cách dim line 40 mm (ở 1:100)."""

import math
from Autodesk.Revit import DB
from pyrevit import revit, forms

TOL = 0.002              # ~0.6 mm, đơn vị feet nội bộ
MM_TO_FT = 1.0 / 304.8
GAP_PAPER_MM = 0.5       # chữ cách mép tường: 0.5 mm giấy (50 mm @1:100, 25 mm @1:50)
BASE_PAPER_MM = 0.2      # mép dưới chữ cách dim line: 0.2 mm giấy (20 mm @1:100, 10 mm @1:50)
DIGIT_RATIO = 0.01        # chiều cao chữ số ≈ 0.01 x Text Size (dùng để tính tâm chữ)
SNAP_DEFAULT_MM = 3.0    # dự phòng nếu không đọc được Dimension Line Snap Distance
TEXT_DEFAULT_MM = 2.5    # dự phòng nếu không đọc được Text Size
CHAR_ADV = 0.5           # bề rộng 1 ký tự = CHAR_ADV x cỡ chữ x Width Factor


# ---------- vector (tuple) ----------
def dot(a, b):
    return sum(x * y for x, y in zip(a, b))

def add(a, b):
    return tuple(x + y for x, y in zip(a, b))

def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))

def mul(a, k):
    return tuple(x * k for x in a)

def length(a):
    return math.sqrt(dot(a, a))

def unit(a):
    l = length(a)
    return mul(a, 1.0 / l) if l > 1e-9 else None

def v3(p):
    return (p.X, p.Y, p.Z)

def to_xyz(a):
    return DB.XYZ(a[0], a[1], a[2])

def bbox_corners(bb):
    return [(x, y, z)
            for x in (bb.Min.X, bb.Max.X)
            for y in (bb.Min.Y, bb.Max.Y)
            for z in (bb.Min.Z, bb.Max.Z)]


# ---------- tham số ----------
def param_value(elem, name, default):
    if elem is not None:
        for p in elem.Parameters:
            if (p.Definition.Name == name and p.HasValue
                    and p.StorageType == DB.StorageType.Double):
                return p.AsDouble()
    return default

def set_leader_off(dim):
    """Tắt leader qua tham số instance 'Leader' (ô Graphics > Leader trong Properties)."""
    for p in dim.Parameters:
        if p.Definition.Name == "Leader" and not p.IsReadOnly:
            p.Set(0)
            return True
    try:
        dim.HasLeader = False
        return True
    except Exception:
        return False

def fmt_mm(ft):
    mm = DB.UnitUtils.ConvertFromInternalUnits(ft, DB.UnitTypeId.Millimeters)
    return ("%.1f" % mm).rstrip("0").rstrip(".")


# ---------- hệ tọa độ 2D của view ----------
class ViewBasis(object):
    """x = theo R (phải của view), y = theo U (lên của view)."""

    def __init__(self, doc, view):
        self.view = view
        self.R = v3(view.RightDirection)
        self.U = v3(view.UpDirection)
        self.V = v3(view.ViewDirection)
        self.depth = dot(v3(view.Origin), self.V)
        scale = view.Scale

        dtype = doc.GetElement(
            doc.GetDefaultElementTypeId(DB.ElementTypeGroup.LinearDimensionType))
        text_paper = param_value(dtype, "Text Size", TEXT_DEFAULT_MM * MM_TO_FT)
        width = param_value(dtype, "Width Factor", 1.0)
        snap_paper = param_value(dtype, "Dimension Line Snap Distance",
                                 SNAP_DEFAULT_MM * MM_TO_FT)

        self.text_size = text_paper * scale          # cỡ chữ thực trên model
        self.char_adv = CHAR_ADV * width * self.text_size
        self.digit_h = DIGIT_RATIO * self.text_size  # chiều cao chữ số thực tế
        # Tâm chữ cách dim line = khoảng hở mép dưới + nửa chiều cao chữ số,
        # để mép dưới (baseline) của chữ số nằm đúng 40 mm @1:100 trên dim line
        self.off = BASE_PAPER_MM * MM_TO_FT * scale + self.digit_h / 2.0
        self.gap = GAP_PAPER_MM * MM_TO_FT * scale   # 50 mm @1:100
        self.snap = snap_paper * scale               # Dimension Line Snap Distance

    def to2(self, p):
        return (dot(p, self.R), dot(p, self.U))

    def to3(self, p2):
        return add(add(mul(self.R, p2[0]), mul(self.U, p2[1])),
                   mul(self.V, self.depth))


def collect_detail_lines(doc, basis):
    out = []
    collector = DB.FilteredElementCollector(doc, basis.view.Id).OfClass(DB.CurveElement)
    for el in collector:
        if not isinstance(el, DB.DetailCurve):
            continue
        gc = el.GeometryCurve
        if not isinstance(gc, DB.Line):
            continue
        out.append((el, basis.to2(v3(gc.GetEndPoint(0))),
                    basis.to2(v3(gc.GetEndPoint(1)))))
    return out


def ordered_segments(dim, len_bot):
    """Trả về (đoạn dưới, đoạn trên) của dim chuỗi 2 đoạn."""
    segs = list(dim.Segments)
    if len(segs) != 2:
        return None
    try:
        if abs(segs[0].Value - len_bot) <= abs(segs[1].Value - len_bot):
            return segs[0], segs[1]
        return segs[1], segs[0]
    except Exception:
        return segs[0], segs[1]


# ---------- xử lý 1 tường ----------
def dim_wall(doc, wall, basis, details):
    """Trả (True, [cảnh báo]) nếu tạo được dim, (False, lý do) nếu bỏ qua."""
    loc = wall.Location
    if not isinstance(loc, DB.LocationCurve) or not isinstance(loc.Curve, DB.Line):
        return False, "tường cong hoặc không phải đường thẳng"
    crv = loc.Curve
    A3 = v3(crv.GetEndPoint(0))
    B3 = v3(crv.GetEndPoint(1))
    Lw = length(sub(B3, A3))
    if Lw < TOL:
        return False, "tường quá ngắn"
    d3 = mul(sub(B3, A3), 1.0 / Lw)
    n3 = (d3[1], -d3[0], 0.0)                      # vuông góc tường, nằm ngang

    # --- hướng trong mặt phẳng view ---
    A2, B2 = basis.to2(A3), basis.to2(B3)
    w2 = sub(B2, A2)
    if length(w2) > 1e-6:                          # tường có chiều dài thấy được
        a2 = unit(w2)
        n2 = (-a2[1], a2[0])
    else:                                          # tường nhìn ngang đầu (mặt cắt ngang)
        n2 = unit(basis.to2(n3))
        if n2 is None:
            return False, "không xác định được hướng tường trong view"
    # chuẩn hoá: n2 hướng lên (hoặc sang phải nếu phương đứng)
    if abs(n2[1]) > 1e-6:
        if n2[1] < 0:
            n2 = mul(n2, -1.0)
    elif n2[0] < 0:
        n2 = mul(n2, -1.0)
    a2 = (-n2[1], n2[0])                           # hướng dọc tường trong view

    # --- 2 mặt hoàn thiện (ngoài / trong) ---
    faces = []
    for layer in (DB.ShellLayerType.Exterior, DB.ShellLayerType.Interior):
        for ref in DB.HostObjectUtils.GetSideFaces(wall, layer):
            face = wall.GetGeometryObjectFromReference(ref)
            if isinstance(face, DB.PlanarFace):
                faces.append((dot(basis.to2(v3(face.Origin)), n2), ref))
                break
    if len(faces) < 2:
        return False, "không lấy được 2 mặt hoàn thiện"
    faces.sort(key=lambda f: f[0])
    s_bot, ref_bot = faces[0]
    s_top, ref_top = faces[-1]
    T = s_top - s_bot
    if T < TOL:
        return False, "không thấy độ dày tường trong view này"

    # --- phạm vi tường theo a2 ---
    if length(w2) > 1e-6:
        ta, tb = dot(A2, a2), dot(B2, a2)
        t_lo, t_hi = min(ta, tb), max(ta, tb)
    else:
        bb = wall.get_BoundingBox(None)
        if bb is None:
            return False, "không lấy được bounding box"
        ts = [dot(basis.to2(c), a2) for c in bbox_corners(bb)]
        t_lo, t_hi = min(ts), max(ts)

    # --- detail line tâm: song song tường, nằm trong thân tường, chồng lấp tường ---
    s_det, best, best_ov = None, None, 0.0
    for det, a, b in details:
        dd = sub(b, a)
        ll = length(dd)
        if ll < TOL:
            continue
        dd = mul(dd, 1.0 / ll)
        if abs(dot(dd, n2)) > 0.01:                # không song song tường
            continue
        s = dot(a, n2)
        if not (s_bot + TOL < s < s_top - TOL):    # nằm ngoài thân tường
            continue
        ta2, tb2 = dot(a, a2), dot(b, a2)
        ov = min(max(ta2, tb2), t_hi) - max(min(ta2, tb2), t_lo)
        if ov > best_ov:
            s_det, best, best_ov = s, det, ov
    if best is None or best_ov < TOL:
        return False, "không có detail line trong thân tường"
    ref_det = best.GeometryCurve.Reference
    if ref_det is None:
        return False, "detail line không lấy được reference"

    # --- vị trí 2 tầng: tầng 2 cách tầng 1 đúng 1 snap distance ---
    view = basis.view
    t_mid = (t_lo + t_hi) / 2.0
    t_tot = t_mid - basis.snap / 2.0
    t_fin = t_mid + basis.snap / 2.0

    def P(t, s):
        return add(mul(a2, t), mul(n2, s))

    def line_at(t):
        p_lo = to_xyz(basis.to3(P(t, s_bot)))
        p_hi = to_xyz(basis.to3(P(t, s_top)))
        return DB.Line.CreateBound(p_lo, p_hi)

    def refs(*items):
        arr = DB.ReferenceArray()
        for r in items:
            arr.Append(r)
        return arr

    dim_tot = doc.Create.NewDimension(view, line_at(t_tot), refs(ref_bot, ref_top))
    dim_fin = doc.Create.NewDimension(view, line_at(t_fin),
                                      refs(ref_bot, ref_det, ref_top))
    doc.Regenerate()

    # --- đẩy chữ ra ngoài tường ---
    warnings = []
    ut = (-n2[1], n2[0])                           # hướng "trên" của chữ

    def place(obj, t, anchor, sign, value_ft):
        half = len(fmt_mm(value_ft)) * basis.char_adv / 2.0
        s_c = anchor + sign * (basis.gap + half)
        pos2 = add(P(t, s_c), mul(ut, basis.off))
        obj.TextPosition = to_xyz(basis.to3(pos2))

    try:
        place(dim_tot, t_tot, s_top, +1, T)
    except Exception as ex:
        warnings.append("tầng 1: không đặt được chữ (%s)" % ex)

    segs = None
    try:
        segs = ordered_segments(dim_fin, s_det - s_bot)
    except Exception:
        segs = None
    if segs is None:
        warnings.append("tầng 2: không tách được 2 đoạn để đặt chữ")
    else:
        seg_bot, seg_top = segs
        try:
            place(seg_bot, t_fin, s_bot, -1, s_det - s_bot)
            place(seg_top, t_fin, s_top, +1, s_top - s_det)
        except Exception as ex:
            warnings.append("tầng 2: không đặt được chữ (%s)" % ex)

    # --- tắt leader ---
    if not set_leader_off(dim_tot):
        warnings.append("tầng 1: không tắt được leader")
    if not set_leader_off(dim_fin):
        warnings.append("tầng 2: không tắt được leader")

    return True, warnings


# ---------- main ----------
def main():
    doc = revit.doc
    uidoc = revit.uidoc
    view = doc.ActiveView

    if not isinstance(view, (DB.ViewPlan, DB.ViewSection)):
        forms.alert("Chạy tool trong view Mặt bằng hoặc Mặt cắt/Mặt đứng.",
                    exitscript=True)

    walls = [doc.GetElement(i) for i in uidoc.Selection.GetElementIds()]
    walls = [w for w in walls if isinstance(w, DB.Wall)]
    if not walls:
        forms.alert("Chưa chọn tường nào.\nChọn tường rồi bấm lại.", exitscript=True)

    basis = ViewBasis(doc, view)
    details = collect_detail_lines(doc, basis)

    ok, fail, warn = [], [], []
    t = DB.Transaction(doc, "DIM Wall")
    t.Start()
    for w in walls:
        label = "%s (id %d)" % (w.Name, w.Id.IntegerValue)
        st = DB.SubTransaction(doc)
        st.Start()
        try:
            good, info = dim_wall(doc, w, basis, details)
            if good:
                st.Commit()
                ok.append(label)
                for m in info:
                    warn.append("%s: %s" % (label, m))
            else:
                st.RollBack()
                fail.append("%s: %s" % (label, info))
        except Exception as ex:
            st.RollBack()
            fail.append("%s: %s" % (label, ex))
    t.Commit()

    msg = "Đã tạo dim cho %d / %d tường." % (len(ok), len(walls))
    if fail:
        msg += "\n\nKhông dim được:\n" + "\n".join(fail)
    if warn:
        msg += "\n\nCảnh báo:\n" + "\n".join(warn)
    forms.alert(msg, title="DIM Wall")

main()