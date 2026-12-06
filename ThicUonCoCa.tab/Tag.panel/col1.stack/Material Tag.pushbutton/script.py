# -*- coding: utf-8 -*-
"""AUTO MATERIAL TAG v3.6 (+ tag doi tuong trong file Revit Link, chong tag trung) + sap xep theo huong nhin  -  Revit 2024.2 / pyRevit 7.0

Gan Material Tag cho vat lieu "F_*" trong view hien hanh (mat cat / mat dung /
mat bang), TRONG pham vi crop view.

 * Doi tuong bi mat phang cat cat qua: tag TUNG LOP vat lieu cua chi tiet cau tao
   (tuong, san, mai, tran: tach lop theo CompoundStructure; cot, dam, generic
   model, Part: tach theo tung solid/vat lieu).
 * (Tuy chon) cac mat vat lieu F_ nhin thay duoc nhung khong bi cat.
 * Chon Material Tag type, leader gap khuc 60 do + doan ngang.
 * Tag nam NGOAI cong trinh, trong crop, khong de nhau, leader khong cat nhau.
 * MOI: tag nam ve PHIA doi tuong "nhin ra" (tuong: phia ngoai; san/mai: mat tren;
   con lai: canh gan nhat), han che leader di xuyen qua model khac.
"""
__title__ = "Material Tag"
__author__ = "pyRevit tool"

import math
from System.Collections.Generic import List
from pyrevit import revit, DB, forms, script

doc = revit.doc
view = doc.ActiveView
out = script.get_output()

import os, io, time, tempfile
LOG_PATH = os.path.join(tempfile.gettempdir(), "AutoMaterialTag.log")
try:
    _log = io.open(LOG_PATH, "w", encoding="utf-8")
except Exception:
    _log = None


def log(msg):
    if _log is None:
        return
    try:
        _log.write(u"{} {}\n".format(time.strftime("%H:%M:%S"), msg))
        _log.flush()
    except Exception:
        pass


log(u"start view={}".format(doc.ActiveView.Name))

# ----------------------------------------------------------------------------
# CAU HINH  (mm tren GIAY - tu nhan voi ty le view, tru khi ghi "thuc")
# ----------------------------------------------------------------------------
PREFIX = "F_"
IGNORE_CASE = False
LEADER_ANGLE = 60.0
TAG_CUT_LAYERS = True        # tag tung lop tai mat cat
TAG_VISIBLE_FACES = True    # tag them cac mat F_ nhin thay (khong bi cat)
ALL_VISIBLE_FACES = False     # False: moi (doi tuong, vat lieu) chi 1 mat lon nhat
OCCLUSION_TEST = True        # bo mat bi che khuat (cham hon)
FACE_DOT_MIN = 0.2
MIN_AREA_MM2 = 4.0           # mat nhin thay nho hon (mm2 tren giay) bi bo
TAG_LINKED = True            # tag ca doi tuong trong cac file Revit Link dang hien trong view
ONE_TAG_PER_ELEM_MAT = True  # mat cat KHONG tach lop: moi (doi tuong, vat lieu) chi 1 tag (lay vung cat lon nhat)
CUT_TOL_MM_REAL = 3.0
PRISM_OFFSET_MM_REAL = 2.0
LAYER_SPAN_MIN = 0.85        # cap co be day >= 85% tong be day moi tach lop
GAP_MM = 4.0                 # khoang cach tag - khung bao cong trinh
DY0_MM, DY_STEP_MM, MAX_DY_STEPS = 6.0, 3.0, 50
SHELF0_MM, SHELF_STEP_MM = 4.0, 5.0
EXIST_TOL_MM = 6.0
DUP_TOL_MM = 1.5
FALLBACK_W_MM, FALLBACK_H_MM = 60.0, 4.0   # neu khong do duoc bbox tag
REF_STRATEGIES = ("element",)  # "view_face"/"face" bi Revit tu choi (reference can not be tagged)
EXCLUDE_FROM_EXTENT = ("OST_Topography", "OST_Toposolid", "OST_Entourage")

TAN_A = math.tan(math.radians(LEADER_ANGLE))
SIN_A = math.sin(math.radians(LEADER_ANGLE))
SCALE = float(view.Scale)
CUT_TOL = CUT_TOL_MM_REAL / 304.8
PRISM_OFF = PRISM_OFFSET_MM_REAL / 304.8
CUT_DOT = 0.999
IDENT = DB.Transform.Identity
INVALID = DB.ElementId.InvalidElementId


def mm(v):
    return v / 304.8 * SCALE


def eid(i):
    try:
        return int(i.Value)
    except Exception:
        return int(i.IntegerValue)


# ----------------------------------------------------------------------------
# REVIT LINK: phep bien doi, khoa duy nhat cho doi tuong, mat phang quy ve toa do hien hanh
# ----------------------------------------------------------------------------
ELINK = {}          # id(python elem) -> (link_instance, transform, link_doc); chi cho doi tuong trong `elems`
cur_doc = doc       # document chua doi tuong dang xu ly (de doc ten vat lieu)


def set_doc(d):
    global cur_doc
    cur_doc = d


def E_T(e):
    L = ELINK.get(id(e))
    return IDENT if L is None else L[1]


def E_DOC(e):
    L = ELINK.get(id(e))
    return doc if L is None else L[2]


def ekey(e):
    """Khoa duy nhat: int (doi tuong file hien hanh) hoac (id link, id doi tuong)."""
    L = ELINK.get(id(e))
    if L is None:
        return eid(e.Id)
    return (eid(L[0].Id), eid(e.Id))


def kstr(k):
    if isinstance(k, tuple):
        return u"{}@link{}".format(k[1], k[0])
    return u"{}".format(k)


class _Proj(object):
    def __init__(self, d):
        self.Distance = d


class XFace(object):
    """PlanarFace cua file link, quy ve toa do file hien hanh (chi can Project/FaceNormal/Origin)."""

    def __init__(self, f, T):
        self.f = f
        self.T = T
        self.FaceNormal = T.OfVector(f.FaceNormal)
        self.Origin = T.OfPoint(f.Origin)

    def Project(self, p):
        r = self.f.Project(self.T.Inverse.OfPoint(p))
        return None if r is None else _Proj(r.Distance)


# ----------------------------------------------------------------------------
# VIEW
# ----------------------------------------------------------------------------
if not isinstance(view, (DB.ViewPlan, DB.ViewSection)):
    forms.alert("Hay mo mat bang / mat cat / mat dung roi chay lai tool.",
                exitscript=True)

IS_PLAN = isinstance(view, DB.ViewPlan)
R, U, N, O = view.RightDirection, view.UpDirection, view.ViewDirection, view.Origin
CUT_Z = BOT_Z = None
if IS_PLAN:
    vr = view.GetViewRange()

    def _plane_z(pl):
        lv = doc.GetElement(vr.GetLevelId(pl))
        return None if lv is None else lv.Elevation + vr.GetOffset(pl)

    CUT_Z = _plane_z(DB.PlanViewPlane.CutPlane)
    BOT_Z = _plane_z(DB.PlanViewPlane.ViewDepthPlane)
    if CUT_Z is None:
        forms.alert("Khong doc duoc View Range cua mat bang.", exitscript=True)
    CUT_O = DB.XYZ(O.X, O.Y, CUT_Z)
else:
    CUT_O = O


def to_uv(p):
    d = p - O
    return (d.DotProduct(R), d.DotProduct(U))


def depth_of(p):
    return (p - O).DotProduct(N)


def cut_depth(p):
    return (p - CUT_O).DotProduct(N)


def from_uv(u, v, depth):
    return O + R.Multiply(u) + U.Multiply(v) + N.Multiply(depth)


def bb_rect(bb, T=None):
    t = bb.Transform
    us, vs = [], []
    for x in (bb.Min.X, bb.Max.X):
        for y in (bb.Min.Y, bb.Max.Y):
            for z in (bb.Min.Z, bb.Max.Z):
                p_ = t.OfPoint(DB.XYZ(x, y, z))
                if T is not None:
                    p_ = T.OfPoint(p_)
                u, v = to_uv(p_)
                us.append(u)
                vs.append(v)
    return (min(us), min(vs), max(us), max(vs))


def rect_overlap(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def rect_inter(a, b):
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return r if (r[2] > r[0] and r[3] > r[1]) else None


def pt_in_rect(p, r):
    return r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3]


def _ccw(a, b, c):
    return (c[1] - a[1]) * (b[0] - a[0]) > (b[1] - a[1]) * (c[0] - a[0])


def seg_seg(p1, p2, p3, p4):
    return (_ccw(p1, p3, p4) != _ccw(p2, p3, p4)) and \
           (_ccw(p1, p2, p3) != _ccw(p1, p2, p4))


def seg_rect(p, q, r):
    if pt_in_rect(p, r) or pt_in_rect(q, r):
        return True
    c = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
    for i in range(4):
        if seg_seg(p, q, c[i], c[(i + 1) % 4]):
            return True
    return False


def in_view_volume(p):
    t = 0.01
    if IS_PLAN:
        if p.Z > CUT_Z + t:
            return False
        if BOT_Z is not None and p.Z < BOT_Z - t:
            return False
        if view.CropBoxActive:
            cb = view.CropBox
            q = cb.Transform.Inverse.OfPoint(p)
            return (cb.Min.X - t <= q.X <= cb.Max.X + t and
                    cb.Min.Y - t <= q.Y <= cb.Max.Y + t)
        return True
    cb = view.CropBox
    q = cb.Transform.Inverse.OfPoint(p)
    return (cb.Min.X - t <= q.X <= cb.Max.X + t and
            cb.Min.Y - t <= q.Y <= cb.Max.Y + t and
            cb.Min.Z - t <= q.Z <= cb.Max.Z + t)


# ----------------------------------------------------------------------------
# CHON MATERIAL TAG TYPE
# ----------------------------------------------------------------------------
def type_name(t):
    p = t.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
    return u"{} : {}".format(t.FamilyName, p.AsString() if p else "")


tag_types = list(DB.FilteredElementCollector(doc)
                 .OfCategory(DB.BuiltInCategory.OST_MaterialTags)
                 .WhereElementIsElementType())
if not tag_types:
    forms.alert("Project chua load Material Tag family nao.", exitscript=True)
name_map = dict((type_name(t_), t_) for t_ in tag_types)
picked = forms.SelectFromList.show(sorted(name_map.keys()),
                                   title="Chon Material Tag Type",
                                   button_name="Gan tag", multiselect=False)
if not picked:
    script.exit()
tag_type = name_map[picked]

mode = forms.CommandSwitchWindow.show(
    ["1 - Toan bo view",
     "2 - Chi cac doi tuong dang chon"],
    message="Chon che do chay")
if not mode:
    script.exit()
DRY_RUN = False   # da bo che do phan tich thu
ONLY_IDS = None
ONLY_LINK_ELEMS = set()      # {(id link, id doi tuong trong link)}
if mode.startswith("2"):
    ONLY_IDS = set(eid(i) for i in revit.uidoc.Selection.GetElementIds())
    try:
        _sel_links = set()
        for rf_ in revit.uidoc.Selection.GetReferences():
            lid_ = rf_.LinkedElementId
            if lid_ is not None and lid_ != INVALID:
                ONLY_LINK_ELEMS.add((eid(rf_.ElementId), eid(lid_)))
                _sel_links.add(eid(rf_.ElementId))
        ONLY_IDS -= _sel_links   # chon 1 doi tuong trong link khong co nghia la chon ca link
    except Exception:
        pass
    if not ONLY_IDS and not ONLY_LINK_ELEMS:
        forms.alert("Hay chon doi tuong truoc roi chay lai.", exitscript=True)
log(u"mode={} tag_type={}".format(mode, picked))

# ----------------------------------------------------------------------------
# VAT LIEU / HINH HOC - HAM PHU
# ----------------------------------------------------------------------------
_mat_cache = {}


def mat_name(mid):
    if mid is None or mid == INVALID:
        return ""
    k = (cur_doc.Title, eid(mid))
    if k not in _mat_cache:
        m = cur_doc.GetElement(mid)
        _mat_cache[k] = m.Name if m else ""
    return _mat_cache[k]


def match_prefix(name):
    if not name:
        return False
    if IGNORE_CASE:
        return name.lower().startswith(PREFIX.lower())
    return name.startswith(PREFIX)


def is_f(mid):
    return match_prefix(mat_name(mid))


def iter_faces(geom, T):
    for g in geom:
        if isinstance(g, DB.Solid):
            if g.Faces.Size == 0:
                continue
            for f in g.Faces:
                yield f, T
        elif isinstance(g, DB.GeometryInstance):
            for item in iter_faces(g.GetSymbolGeometry(), T.Multiply(g.Transform)):
                yield item


def iter_solids(geom, T=None):
    """Yield (solid o toa do hien hanh, vat lieu chinh cua solid goc)."""
    for g in geom:
        if isinstance(g, DB.Solid):
            if g.Volume > 1e-9:
                if T is None or T.IsIdentity:
                    yield g, solid_mat(g)
                else:
                    s2 = None
                    try:
                        s2 = DB.SolidUtils.CreateTransformed(g, T)
                    except Exception:
                        s2 = None
                    if s2 is not None:
                        yield s2, solid_mat(g)
        elif isinstance(g, DB.GeometryInstance):
            for item in iter_solids(g.GetInstanceGeometry(), T):
                yield item


def solid_mat(solid):
    best, ba = None, 0.0
    for f in solid.Faces:
        m = f.MaterialElementId
        if m != INVALID and f.Area > ba:
            best, ba = m, f.Area
    return best


def edge_points(f):
    pts = []
    try:
        for loop in f.GetEdgesAsCurveLoops():
            for c in loop:
                for p in c.Tessellate():
                    pts.append(p)
    except Exception:
        pass
    return pts


def inside_face(f, p, tol=0.003):
    try:
        r = f.Project(p)
        return r is not None and r.Distance <= tol and f.IsInside(r.UVPoint)
    except Exception:
        return False


def thin_points(f):
    """Diem nam trong mat mong/dang vong: giua moi canh, day vao trong theo cac khoang cach nho."""
    res = []
    try:
        n = f.FaceNormal
    except Exception:
        return res
    try:
        for loop in f.GetEdgesAsCurveLoops():
            for c in loop:
                mid = c.Evaluate(0.5, True)
                tg = c.ComputeDerivatives(0.5, True).BasisX
                if tg.GetLength() < 1e-9:
                    continue
                q = n.CrossProduct(tg.Normalize())
                for dist in (0.0004, 0.0008, 0.0016, 0.003, 0.006):
                    hit = False
                    for sg in (1, -1):
                        pt = mid + q.Multiply(sg * dist)
                        if inside_face(f, pt):
                            res.append(pt)
                            hit = True
                            break
                    if hit:
                        break
    except Exception:
        pass
    return res


def base_points(f, T=None, ngrid=15):
    """Cac diem NAM TRONG mat f, nam trong vung nhin thay, sap theo gan tam."""
    pts = []
    verts = edge_points(f)
    if verts:
        n = float(len(verts))
        c = DB.XYZ(sum(p.X for p in verts) / n, sum(p.Y for p in verts) / n,
                   sum(p.Z for p in verts) / n)
        try:
            r = f.Project(c)
            if r is not None and r.Distance < 0.003 and f.IsInside(r.UVPoint):
                pts.append(T.OfPoint(r.XYZPoint) if T is not None else r.XYZPoint)
        except Exception:
            pass
    try:
        bb = f.GetBoundingBox()
        for i in range(ngrid):
            for j in range(ngrid):
                uv = DB.UV(bb.Min.U + (bb.Max.U - bb.Min.U) * (i + 0.5) / ngrid,
                           bb.Min.V + (bb.Max.V - bb.Min.V) * (j + 0.5) / ngrid)
                if f.IsInside(uv):
                    p = f.Evaluate(uv)
                    pts.append(T.OfPoint(p) if T is not None else p)
    except Exception:
        pass
    if len(pts) < 3:
        for tp in thin_points(f):
            pts.append(T.OfPoint(tp) if T is not None else tp)
    valid = [p for p in pts if in_view_volume(p)]
    if not valid:
        return []
    uvs = [to_uv(p) for p in valid]
    mu = sum(a for a, b in uvs) / len(uvs)
    mv = sum(b for a, b in uvs) / len(uvs)
    order = sorted(range(len(valid)),
                   key=lambda i: (uvs[i][0] - mu) ** 2 + (uvs[i][1] - mv) ** 2)
    return [valid[i] for i in order]


# ----------------------------------------------------------------------------
# OPTIONS HINH HOC
# ----------------------------------------------------------------------------
opt = DB.Options()
opt.DetailLevel = view.DetailLevel
opt.ComputeReferences = True
opt.IncludeNonVisibleObjects = False
opt_view = DB.Options()
opt_view.View = view
opt_view.ComputeReferences = True
opt_view.IncludeNonVisibleObjects = False
opt_plain = DB.Options()
opt_plain.DetailLevel = view.DetailLevel
opt_plain.ComputeReferences = False

# ----------------------------------------------------------------------------
# CHE DO 5: CHAN DOAN TAG CO SAN
# ----------------------------------------------------------------------------
if mode.startswith("5"):
    mcid = int(DB.BuiltInCategory.OST_MaterialTags)
    out.print_md("## Chan doan Material Tag co san (toi da 8 tag)")
    n_tag = 0
    host_ids = []
    for t_ in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.IndependentTag):
        if t_.Category is None or eid(t_.Category.Id) != mcid:
            continue
        n_tag += 1
        if n_tag > 8:
            break
        try:
            txt = t_.TagText
        except Exception:
            txt = ""
        out.print_md("**Tag Id {}** - text: `{}` - leader: {}".format(eid(t_.Id), txt, t_.HasLeader))
        try:
            refs = list(t_.GetTaggedReferences())
        except Exception as ex:
            refs = []
            out.print_md("- GetTaggedReferences loi: {}".format(ex))
        for r in refs:
            info = []
            for nm in ("ElementReferenceType", "ElementId", "GlobalPoint"):
                try:
                    v = getattr(r, nm)
                    info.append(u"{}={}".format(nm, eid(v) if nm == "ElementId" else v))
                except Exception:
                    info.append(u"{}=loi".format(nm))
            try:
                rp = r.ConvertToStableRepresentation(doc)
            except Exception:
                rp = "?"
            try:
                h = doc.GetElement(r.ElementId)
                info.append(u"host={} / {}".format(h.GetType().Name, h.Category.Name if h.Category else ""))
                host_ids.append(r.ElementId)
            except Exception:
                pass
            out.print_md(u"- ref: `{}`  \n  {}".format(rp, u" | ".join(info)))
    if n_tag == 0:
        out.print_md("Khong co Material Tag nao trong view. Hay gan tay 2-3 tag roi chay lai che do 5.")
    seen = set()
    for hid in host_ids[:4]:
        if eid(hid) in seen:
            continue
        seen.add(eid(hid))
        h = doc.GetElement(hid)
        out.print_md("### Reference hinh hoc cua host Id {}".format(eid(hid)))
        for label, o in (("khong view", opt), ("theo view", opt_view)):
            k = 0
            try:
                for f, T in iter_faces(h.get_Geometry(o), IDENT):
                    if k >= 8:
                        break
                    rr = f.Reference
                    out.print_md(u"- [{}] {} planar={} -> `{}`".format(
                        label, mat_name(f.MaterialElementId), isinstance(f, DB.PlanarFace),
                        rr.ConvertToStableRepresentation(doc) if rr is not None else None))
                    k += 1
            except Exception as ex:
                out.print_md(u"- [{}] loi: {}".format(label, ex))
    log("chan doan xong")
    script.exit()

# ----------------------------------------------------------------------------
# PASS 1: doi tuong trong view
# ----------------------------------------------------------------------------
try:
    _pv = str(view.PartsVisibility)
except Exception:
    _pv = ""

excl_cats = set()
for nme in EXCLUDE_FROM_EXTENT:
    try:
        excl_cats.add(int(getattr(DB.BuiltInCategory, nme)))
    except Exception:
        pass

if view.CropBoxActive or not IS_PLAN:
    crop_rect = bb_rect(view.CropBox)
else:
    crop_rect = None

def element_material_ids(e, ldoc=None):
    ids = []
    for flag in (False, True):
        try:
            ids += list(e.GetMaterialIds(flag))
        except Exception:
            pass
    srcs = [e]
    try:
        tid = e.GetTypeId()
        if tid is not None and tid != INVALID:
            srcs.append((ldoc if ldoc is not None else doc).GetElement(tid))
    except Exception:
        pass
    for src in srcs:
        try:
            pm = src.get_Parameter(DB.BuiltInParameter.MATERIAL_ID_PARAM)
            if pm is not None and pm.HasValue:
                ids.append(pm.AsElementId())
        except Exception:
            pass
    return ids


scan_ids = List[DB.ElementId]()
elems = []
ext_rects = []
model_rects = []
obstacles = []

link_scans = []       # (link_doc, transform, List[ElementId]) - phuc vu kiem tra che khuat
link_stat = {"loaded": 0, "unloaded": 0}


def elem_selected(e, link):
    if ONLY_IDS is None:
        return True
    if link is None:
        return eid(e.Id) in ONLY_IDS
    lk = eid(link[0].Id)
    return (lk in ONLY_IDS) or ((lk, eid(e.Id)) in ONLY_LINK_ELEMS)


def make_key(e, link):
    return eid(e.Id) if link is None else (eid(link[0].Id), eid(e.Id))


def scan_element(e, link=None, ids=None):
    ldoc, T = (doc, IDENT) if link is None else (link[2], link[1])
    set_doc(ldoc)
    cat = e.Category
    if cat is None or cat.CategoryType != DB.CategoryType.Model:
        return
    if isinstance(e, DB.RevitLinkInstance):
        return
    if link is not None and eid(cat.Id) < 0:      # link hien theo view chu: ton trong an/hien category cua view
        try:
            if view.GetCategoryHidden(cat.Id):
                return
        except Exception:
            pass
    is_part = isinstance(e, DB.Part)
    if "PartsOnly" in _pv and not is_part:
        try:
            if DB.PartUtils.HasAssociatedParts(ldoc, e.Id):
                return
        except Exception:
            pass
    if "OriginalOnly" in _pv and is_part:
        return
    (scan_ids if ids is None else ids).Add(e.Id)
    try:
        bb = e.get_BoundingBox(view if link is None else None)
    except Exception:
        bb = None
    if bb and eid(cat.Id) not in excl_cats:
        r = bb_rect(bb, T)
        if crop_rect is not None:
            r = rect_inter(r, crop_rect)
        if r is not None:
            ext_rects.append(r)
            model_rects.append((r, make_key(e, link)))
    mids = element_material_ids(e, ldoc)
    if is_part:
        try:
            pm = e.get_Parameter(DB.BuiltInParameter.DPART_MATERIAL_ID_PARAM)
            if pm is not None:
                mids.append(pm.AsElementId())
        except Exception:
            pass
    if any(is_f(m) for m in mids):
        if elem_selected(e, link):
            if link is not None:
                ELINK[id(e)] = link
            elems.append(e)


def view_corners():
    """8 goc (hoac 4 goc nang theo Z) cua vung nhin trong toa do file hien hanh; None neu khong gioi han."""
    pts = []
    if IS_PLAN:
        if not view.CropBoxActive:
            return None
        zlo = (BOT_Z if BOT_Z is not None else CUT_Z - 1000.0) - 0.5
        zhi = CUT_Z + 0.5
        cb = view.CropBox
        for x in (cb.Min.X, cb.Max.X):
            for y in (cb.Min.Y, cb.Max.Y):
                p0 = cb.Transform.OfPoint(DB.XYZ(x, y, 0.0))
                for z in (zlo, zhi):
                    pts.append(DB.XYZ(p0.X, p0.Y, z))
        return pts
    cb = view.CropBox
    for x in (cb.Min.X, cb.Max.X):
        for y in (cb.Min.Y, cb.Max.Y):
            for z in (cb.Min.Z, cb.Max.Z):
                pts.append(cb.Transform.OfPoint(DB.XYZ(x, y, z)))
    return pts


for e in DB.FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType():
    scan_element(e)

if TAG_LINKED:
    _corners = view_corners()
    for li in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.RevitLinkInstance):
        try:
            ldoc_ = li.GetLinkDocument()
        except Exception:
            ldoc_ = None
        if ldoc_ is None:
            link_stat["unloaded"] += 1
            continue
        link_stat["loaded"] += 1
        try:
            T_l = li.GetTotalTransform()
        except Exception:
            T_l = li.GetTransform()
        lids_ = List[DB.ElementId]()
        link_scans.append((ldoc_, T_l, lids_))
        coll_ = DB.FilteredElementCollector(ldoc_).WhereElementIsNotElementType()
        if _corners:
            inv_ = T_l.Inverse
            q_ = [inv_.OfPoint(p_) for p_ in _corners]
            ol_ = DB.Outline(DB.XYZ(min(p_.X for p_ in q_) - 0.01, min(p_.Y for p_ in q_) - 0.01,
                                    min(p_.Z for p_ in q_) - 0.01),
                             DB.XYZ(max(p_.X for p_ in q_) + 0.01, max(p_.Y for p_ in q_) + 0.01,
                                    max(p_.Z for p_ in q_) + 0.01))
            coll_ = coll_.WherePasses(DB.BoundingBoxIntersectsFilter(ol_))
        for e in coll_:
            scan_element(e, (li, T_l, ldoc_), lids_)
set_doc(doc)

log(u"pass1 xong: {} doi tuong co F_".format(len(elems)))
# khung bao cong trinh (E): ben ngoai khung nay moi duoc dat tag
EXT = None
if ext_rects:
    EXT = (min(r[0] for r in ext_rects), min(r[1] for r in ext_rects),
           max(r[2] for r in ext_rects), max(r[3] for r in ext_rects))

# ----------------------------------------------------------------------------
# TAG / TEXT / DIM CO SAN
# ----------------------------------------------------------------------------
exist_pts, exist_refs, exist_keys_noend = [], set(), set()
mat_cat_id = int(DB.BuiltInCategory.OST_MaterialTags)


def tag_label_rect(t_):
    """Hop chu cua tag co san (bo phan leader de khong chiem qua nhieu cho)."""
    try:
        bb = t_.get_BoundingBox(view)
    except Exception:
        bb = None
    if not bb:
        return None
    rr = bb_rect(bb)
    try:
        if not t_.HasLeader:
            return rr
        hd = to_uv(t_.TagHeadPosition)
        end = to_uv(t_.GetLeaderEnd(list(t_.GetTaggedReferences())[0]))
    except Exception:
        return rr
    h = mm(FALLBACK_H_MM)
    if end[0] >= hd[0]:
        return (rr[0], hd[1] - h / 2.0, hd[0], hd[1] + h / 2.0)
    return (hd[0], hd[1] - h / 2.0, rr[2], hd[1] + h / 2.0)


for t_ in DB.FilteredElementCollector(doc, view.Id).OfClass(DB.IndependentTag):
    is_mat = t_.Category is not None and eid(t_.Category.Id) == mat_cat_id
    lr_ = tag_label_rect(t_)
    if lr_ is not None:
        obstacles.append(lr_)
    if not is_mat:
        continue
    try:
        exist_pts.append(to_uv(t_.TagHeadPosition))
    except Exception:
        pass
    try:
        refs = list(t_.GetTaggedReferences())
    except Exception:
        refs = []
    for r in refs:
        try:
            exist_refs.add(r.ConvertToStableRepresentation(doc))
        except Exception:
            pass
        got = False
        try:
            if t_.HasLeader:
                exist_pts.append(to_uv(t_.GetLeaderEnd(r)))
                got = True
        except Exception:
            pass
        if not got:
            try:
                g = doc.GetElement(r).GetGeometryObjectFromReference(r)
                if isinstance(g, DB.Face):
                    exist_keys_noend.add((eid(r.ElementId), eid(g.MaterialElementId)))
            except Exception:
                pass

for cls in (DB.TextNote, DB.Dimension, DB.SpotDimension):
    try:
        for a in DB.FilteredElementCollector(doc, view.Id).OfClass(cls):
            bb = a.get_BoundingBox(view)
            if bb:
                obstacles.append(bb_rect(bb))
    except Exception:
        pass

# ----------------------------------------------------------------------------
# CHE KHUAT
# ----------------------------------------------------------------------------
def occluded(p):
    start = p + N.Multiply(PRISM_OFF)
    L = -cut_depth(start)
    if L <= 0.01:
        return False
    h = 1.0 / 304.8
    c = [start + R.Multiply(h) + U.Multiply(h), start - R.Multiply(h) + U.Multiply(h),
         start - R.Multiply(h) - U.Multiply(h), start + R.Multiply(h) - U.Multiply(h)]
    loop = DB.CurveLoop()
    for i in range(4):
        loop.Append(DB.Line.CreateBound(c[i], c[(i + 1) % 4]))
    loops = List[DB.CurveLoop]()
    loops.Add(loop)
    try:
        prism = DB.GeometryCreationUtilities.CreateExtrusionGeometry(loops, N, L)
        n = (DB.FilteredElementCollector(doc, scan_ids)
             .WherePasses(DB.ElementIntersectsSolidFilter(prism)).GetElementCount())
        if n > 0:
            return True
        for ldoc_, T_, ids_ in link_scans:
            if ids_.Count == 0:
                continue
            try:
                pr_ = DB.SolidUtils.CreateTransformed(prism, T_.Inverse)
                n2 = (DB.FilteredElementCollector(ldoc_, ids_)
                      .WherePasses(DB.ElementIntersectsSolidFilter(pr_)).GetElementCount())
                if n2 > 0:
                    return True
            except Exception:
                pass
        return False
    except Exception:
        return False


# ----------------------------------------------------------------------------
# PASS 2: MUC TIEU
# ----------------------------------------------------------------------------
AREA_MIN = (mm(1.0) ** 2) * MIN_AREA_MM2
targets = []
stat = {"cut": 0, "face": 0, "no_ref": 0, "tiny": 0, "nosplit": 0, "err": 0}
plane_cut = DB.Plane.CreateByNormalAndOrigin(N, CUT_O)
plane_cut_neg = DB.Plane.CreateByNormalAndOrigin(N.Negate(), CUT_O)
cut_keys_all = set()
why = {}


def note(e, msg):
    lst = why.setdefault(ekey(e), [])
    if msg not in lst:
        lst.append(msg)


def _rep(ref):
    try:
        return ref.ConvertToStableRepresentation(doc)
    except Exception:
        return None


def get_ref(c):
    try:
        if c.get("rep"):
            r = DB.Reference.ParseFromStableRepresentation(doc, c["rep"])
            if r is not None:
                return r
    except Exception:
        pass
    return c["ref"]


def add_target(kind, e, mid, ref, p, area, alts=None, layered=False):
    targets.append({"layered": layered, "alts": list(alts or []), "rep": _rep(ref), "kind": kind, "e": e, "eid": ekey(e), "mid": eid(mid),
                    "mat": mat_name(mid), "ref": ref, "pt": p,
                    "uv": to_uv(p), "area": area})
    stat[kind] += 1


def cap_big_enough(f):
    pts = edge_points(f)
    if not pts:
        return f.Area > 1e-9
    uvs = [to_uv(p) for p in pts]
    du = max(a for a, b in uvs) - min(a for a, b in uvs)
    dv = max(b for a, b in uvs) - min(b for a, b in uvs)
    return math.hypot(du, dv) >= mm(0.3)


def straddles_cut(e):
    try:
        bb = e.get_BoundingBox(None)
    except Exception:
        bb = None
    if bb is None:
        return False
    t = bb.Transform
    T = E_T(e)
    ds = []
    for x in (bb.Min.X, bb.Max.X):
        for y in (bb.Min.Y, bb.Max.Y):
            for z in (bb.Min.Z, bb.Max.Z):
                ds.append(cut_depth(T.OfPoint(t.OfPoint(DB.XYZ(x, y, z)))))
    return min(ds) <= CUT_TOL and max(ds) >= -CUT_TOL


def host_info(e):
    """Tra ve (layers, ext_faces) neu e la host nhieu lop (tuong/san/mai/tran)."""
    if not isinstance(e, DB.HostObject):
        return None
    et = E_DOC(e).GetElement(e.GetTypeId())
    if not isinstance(et, DB.HostObjAttributes):
        return None
    cs = et.GetCompoundStructure()
    if cs is None:
        return None
    layers = [(l.MaterialId, l.Width) for l in cs.GetLayers() if l.Width > 1e-6]
    if len(layers) < 2:
        return None
    try:
        if isinstance(e, DB.Wall):
            refs = DB.HostObjectUtils.GetSideFaces(e, DB.ShellLayerType.Exterior)
        else:
            refs = DB.HostObjectUtils.GetTopFaces(e)
    except Exception:
        return None
    faces = []
    for r in refs:
        try:
            g = e.GetGeometryObjectFromReference(r)
            if isinstance(g, DB.PlanarFace):
                faces.append(g if E_T(e).IsIdentity else XFace(g, E_T(e)))
        except Exception:
            pass
    if not faces:
        return None
    return layers, faces


def layer_anchors(cap, layers, ext_faces):
    """[(mid, point)] cho moi lop F_ tai vung cat 'cap'. None neu khong tach duoc."""
    bases = base_points(cap)
    if not bases:
        return []
    res = []
    for k, (mid, w) in enumerate(layers):
        if not is_f(mid):
            continue
        cum = sum(ww for mm_, ww in layers[:k])
        hits = []
        for P in bases:
            best, bd = None, 1e9
            for pf in ext_faces:
                try:
                    r = pf.Project(P)
                    d_ = r.Distance if r is not None else 1e9
                except Exception:
                    d_ = 1e9
                if d_ < bd:
                    best, bd = pf, d_
            if best is None:
                continue
            d = best.FaceNormal.Negate()
            wv = d - N.Multiply(d.DotProduct(N))
            if wv.GetLength() < 0.2:
                return None
            wv = wv.Normalize()
            t_face = best.Origin.DotProduct(d)
            t_mid = t_face + cum + w / 2.0
            step = (t_mid - P.DotProduct(d)) / wv.DotProduct(d)
            Pk = P + wv.Multiply(step)
            if in_view_volume(Pk) and inside_face(cap, Pk):
                hits.append(Pk)
                if len(hits) >= 3:
                    break
        if hits:
            res.append((mid, hits[0], hits[1:]))
    return res


def cap_span(cap, ext_faces):
    d = ext_faces[0].FaceNormal.Negate()
    ts = [p.DotProduct(d) for p in edge_points(cap)]
    return (max(ts) - min(ts)) if ts else 0.0


def computed_caps(e, ref_pool, cut_keys):
    if not straddles_cut(e):
        note(e, u"khong cat qua mat phang cat")
        return
    try:
        geom = e.get_Geometry(opt_plain)
    except Exception:
        geom = None
    if geom is None:
        note(e, u"khong lay duoc hinh hoc")
        return
    info = host_info(e) if TAG_CUT_LAYERS else None
    for solid, smid in iter_solids(geom, E_T(e)):
        if solid.Faces.Size > 400:
            log(u"  bo qua solid {} mat".format(solid.Faces.Size))
            continue
        res = None
        for pl in (plane_cut, plane_cut_neg):
            log(u"  cut solid vol={:.3f}".format(solid.Volume))
            try:
                res = DB.BooleanOperationsUtils.CutWithHalfSpace(solid, pl)
            except Exception:
                res = None
            if res is not None and res.Volume > 1e-9:
                break
            res = None
        if res is None:
            note(e, u"cat solid bang mat phang cat that bai")
            continue
        for f in res.Faces:
            if not isinstance(f, DB.PlanarFace):
                continue
            if abs(f.FaceNormal.DotProduct(N)) < CUT_DOT or abs(cut_depth(f.Origin)) > CUT_TOL:
                continue
            if not cap_big_enough(f):
                stat["tiny"] += 1
                note(e, u"vung cat qua nho (< 0.3 mm tren giay)")
                continue
            done = False
            if info is not None:
                layers, ext_faces = info
                total = sum(w for m, w in layers)
                try:
                    span = cap_span(f, ext_faces)
                except Exception:
                    span = 0.0
                if span >= LAYER_SPAN_MIN * total:
                    la = layer_anchors(f, layers, ext_faces)
                    if la is None:
                        stat["nosplit"] += 1
                        note(e, u"khong tach duoc lop (mat cat song song voi lop)")
                    else:
                        done = bool(la)
                        if not la:
                            note(e, u"khong tim duoc diem nam trong tung lop")
                        for mid, P, alts in la:
                            key = (ekey(e), eid(mid))
                            ref = ref_pool.get(key, (0, None))[1]
                            add_target("cut", e, mid, ref, P, f.Area, alts, layered=True)
                            cut_keys.add(key)
            if done:
                continue
            mid = f.MaterialElementId
            if mid == INVALID or not is_f(mid):
                mid = smid
            if mid is None or not is_f(mid):
                note(e, u"vat lieu vung cat khong phai {}".format(PREFIX))
                continue
            key = (ekey(e), eid(mid))
            ref = ref_pool.get(key, (0, None))[1]
            bp = base_points(f)
            if bp:
                add_target("cut", e, mid, ref, bp[0], f.Area, bp[1:4])
                cut_keys.add(key)
            else:
                note(e, u"khong tim duoc diem nam trong vung cat")


for e in elems:
    log(u"element {} {}".format(kstr(ekey(e)), e.Category.Name if e.Category else ""))
    set_doc(E_DOC(e))
    T_e = E_T(e)
    try:
        geom = e.get_Geometry(opt)
    except Exception:
        geom = None
    if geom is None:
        continue
    try:
        ref_pool = {}
        pending = []
        for f, T in iter_faces(geom, T_e):
            mid = f.MaterialElementId
            if mid == INVALID or not is_f(mid):
                continue
            key = (ekey(e), eid(mid))
            ref = f.Reference
            if ref is not None:
                old = ref_pool.get(key)
                if old is None or f.Area > old[0]:
                    ref_pool[key] = (f.Area, ref)
            pending.append((f, T, mid, key, ref))

        cut_keys = set()
        if TAG_CUT_LAYERS:
            computed_caps(e, ref_pool, cut_keys)

        view_cut = {}
        vis = []
        for f, T, mid, key, ref in pending:
            planar = isinstance(f, DB.PlanarFace)
            if planar:
                try:
                    if abs(T.OfVector(f.FaceNormal).DotProduct(N)) >= CUT_DOT and \
                            abs(cut_depth(T.OfPoint(f.Origin))) <= CUT_TOL:
                        # Revit co tra mat cat -> dung lam du phong
                        bp = base_points(f, T)
                        if bp and key not in view_cut:
                            view_cut[key] = (mid, ref or ref_pool.get(key, (0, None))[1], bp[0], f.Area)
                        continue
                except Exception:
                    pass
            vis.append((f, T, mid, key, ref))

        for key, (mid, ref, p, area) in view_cut.items():
            if TAG_CUT_LAYERS and key not in cut_keys:
                add_target("cut", e, mid, ref, p, area)
                cut_keys.add(key)
        cut_keys_all.update(cut_keys)

        if TAG_VISIBLE_FACES:
            best_vis = {}
            for f, T, mid, key, ref in vis:
                if key in cut_keys:
                    continue
                for p in base_points(f, T, 7):
                    try:
                        n = T.OfVector(f.ComputeNormal(f.Project(T.Inverse.OfPoint(p)).UVPoint))
                    except Exception:
                        continue
                    d = cut_depth(p)
                    dot = n.DotProduct(N)
                    if d > CUT_TOL or dot < FACE_DOT_MIN:
                        continue
                    area = f.Area * dot
                    if area < AREA_MIN:
                        stat["tiny"] += 1
                        break
                    if OCCLUSION_TEST and occluded(p):
                        continue
                    use_ref = ref if ref is not None else ref_pool.get(key, (0, None))[1]
                    if ALL_VISIBLE_FACES:
                        add_target("face", e, mid, use_ref, p, area)
                    elif key not in best_vis or area > best_vis[key][3]:
                        best_vis[key] = (mid, use_ref, p, area)
                    break
            for key, (mid, use_ref, p, area) in best_vis.items():
                add_target("face", e, mid, use_ref, p, area)
    except Exception as ex:
        stat["err"] += 1

# ----------------------------------------------------------------------------
# LOC TRUNG / DA CO TAG
# ----------------------------------------------------------------------------
set_doc(doc)
# Cung 1 doi tuong + cung 1 vat lieu nhung mat cat bi tach thanh nhieu vung roi nhau
# (vd. generic model co nhieu solid / extrusion): chi giu vung cat lon nhat -> 1 tag.
skip_multi = 0
if ONE_TAG_PER_ELEM_MAT:
    _best = {}
    for c in targets:
        if c["kind"] == "cut" and not c.get("layered"):
            k_ = (c["eid"], c["mid"])
            if k_ not in _best or c["area"] > _best[k_]["area"]:
                _best[k_] = c
    _n0 = len(targets)
    targets = [c for c in targets
               if not (c["kind"] == "cut" and not c.get("layered"))
               or _best[(c["eid"], c["mid"])] is c]
    skip_multi = _n0 - len(targets)
    log(u"bo {} vung cat phu (cung doi tuong + vat lieu)".format(skip_multi))

tol_exist, tol_dup = mm(EXIST_TOL_MM), mm(DUP_TOL_MM)
work = []
skip_exist = skip_dup = 0
for c in targets:
    uv = c["uv"]
    if any(math.hypot(uv[0] - q[0], uv[1] - q[1]) < tol_exist for q in exist_pts):
        skip_exist += 1
        continue
    if c["kind"] == "face":
        try:
            if c["ref"].ConvertToStableRepresentation(doc) in exist_refs:
                skip_exist += 1
                continue
        except Exception:
            pass
        if (c["eid"], c["mid"]) in exist_keys_noend:
            skip_exist += 1
            continue
    if any(w["eid"] == c["eid"] and w["mid"] == c["mid"] and
           math.hypot(uv[0] - w["uv"][0], uv[1] - w["uv"][1]) < tol_dup for w in work):
        skip_dup += 1
        continue
    work.append(c)

if not work:
    forms.alert("Khong co mat/lop vat lieu '{}' nao can gan tag trong crop view.\n"
                "Da co tag/trung: {} | khong tach duoc lop: {}"
                .format(PREFIX, skip_exist + skip_dup, stat["nosplit"]),
                exitscript=True)

work.sort(key=lambda c: (-round(c["uv"][1], 1), c["uv"][0]))
center_u = (EXT[0] + EXT[2]) / 2.0 if EXT else \
    sum(c["uv"][0] for c in work) / float(len(work))

def report_untagged():
    tagged = set(c["eid"] for c in targets)
    rows = []
    for e in elems:
        if ekey(e) in tagged:
            continue
        try:
            nm = u"{} / {}".format(e.Category.Name, e.Name)
        except Exception:
            nm = u""
        rows.append(u"- Id {} ({}): {}".format(
            kstr(ekey(e)), nm, u"; ".join(why.get(ekey(e), [u"khong ro ly do"]))))
    if rows:
        out.print_md("### Doi tuong F_ chua tag duoc (kem ly do)")
        for r_ in rows[:60]:
            out.print_md(r_)


log(u"pass2 xong: {} muc tieu".format(len(work)))
if DRY_RUN:
    out.print_md("## Auto Material Tag - CHE DO PHAN TICH (chua gan tag)")
    out.print_md("- Muc tieu se gan: **{}**".format(len(work)))
    out.print_md("- Da co tag/trung: {} | khong tach duoc lop: {} | mat nho: {} | loi doi tuong: {}"
                 .format(skip_exist + skip_dup, stat["nosplit"], stat["tiny"], stat["err"]))
    cnt = {}
    for c in work:
        cnt[(c["mat"], c["kind"])] = cnt.get((c["mat"], c["kind"]), 0) + 1
    for k in sorted(cnt):
        out.print_md("    - `{}` ({}): {}".format(k[0], k[1], cnt[k]))
    report_untagged()
    log("dry run xong")
    script.exit()

if mode.startswith("4"):
    work = work[:1]

# ----------------------------------------------------------------------------
# SAP XEP TAG: THEO HUONG NHIN, NGOAI CONG TRINH, TRONG CROP, KHONG DE NHAU
# ----------------------------------------------------------------------------
GAP = mm(GAP_MM)
MARGIN = mm(1.0)
EXT_EXP = None if EXT is None else (EXT[0] - GAP, EXT[1] - GAP, EXT[2] + GAP, EXT[3] + GAP)
CROP_IN = None  # tag duoc phep nam ngoai crop (Annotation Crop tat)
placed_rects, placed_segs = [], []


def label_rect(hu, hv, s, rel):
    u0, v0, u1, v1 = rel
    w = u1 - u0
    if w <= 0 or abs(u0 + u1) < 0.2 * w:           # can giua
        return (hu + u0, hv + v0, hu + u1, hv + v1)
    if s > 0:                                        # chu keo ra phia phai
        return (hu, hv + v0, hu + w, hv + v1)
    return (hu - w, hv + v0, hu, hv + v1)           # chu keo ra phia trai


def facing_side(c):
    """Huong nhin cua doi tuong: 'L','R','T','B' (tag nam ve phia do cua khung bao cong trinh)."""
    if EXT is None:
        return None
    auv, e = c["uv"], c["e"]
    if IS_PLAN:                                 # mat bang: chi 2 ben trai / phai
        return "L" if auv[0] < (EXT[0] + EXT[2]) / 2.0 else "R"
    d = None
    try:
        if isinstance(e, DB.Wall):
            o = E_T(e).OfVector(e.Orientation)    # phap tuyen phia ngoai cua tuong
            d = (o.DotProduct(R), o.DotProduct(U))
        elif isinstance(e, DB.HostObject):          # san / mai / tran: mat tren
            best, bd = None, 1e9
            for rf in DB.HostObjectUtils.GetTopFaces(e):
                g = e.GetGeometryObjectFromReference(rf)
                if isinstance(g, DB.PlanarFace):
                    if not E_T(e).IsIdentity:
                        g = XFace(g, E_T(e))
                    r_ = g.Project(c["pt"])
                    dd = r_.Distance if r_ is not None else 1e9
                    if dd < bd:
                        best, bd = g, dd
            if best is not None:
                n = best.FaceNormal
                d = (n.DotProduct(R), n.DotProduct(U))
    except Exception:
        d = None
    cu, cv = (EXT[0] + EXT[2]) / 2.0, (EXT[1] + EXT[3]) / 2.0
    if d is not None and math.hypot(d[0], d[1]) >= 0.3:
        if abs(d[0]) >= abs(d[1]):
            sd = "R" if d[0] > 0 else "L"
        else:
            sd = "T" if d[1] > 0 else "B"
        # chi tin huong neu doi tuong nam o nua cong trinh phia do (tranh leader xuyen het cong trinh)
        if (sd == "R" and auv[0] >= cu) or (sd == "L" and auv[0] <= cu) or \
                (sd == "T" and auv[1] >= cv) or (sd == "B" and auv[1] <= cv):
            return sd
    dist = {"L": auv[0] - EXT[0], "R": EXT[2] - auv[0],
            "B": auv[1] - EXT[1], "T": EXT[3] - auv[1]}
    return min(dist, key=dist.get)            # khong ro huong: ve canh gan nhat


def cand_cost(auv, eu, ev, hu, hv, rc, side, limit):
    cost = 0
    if EXT_EXP is not None and rect_overlap(rc, EXT_EXP):
        cost += 1000
    if cost >= limit:
        return cost
    if EXT_EXP is not None and side is not None:
        ok = ((side == "R" and rc[0] >= EXT_EXP[2]) or (side == "L" and rc[2] <= EXT_EXP[0]) or
              (side == "T" and rc[1] >= EXT_EXP[3]) or (side == "B" and rc[3] <= EXT_EXP[1]))
        if not ok:
            cost += 800
    if cost >= limit:
        return cost
    if CROP_IN is not None and not (rc[0] >= CROP_IN[0] and rc[1] >= CROP_IN[1] and
                                    rc[2] <= CROP_IN[2] and rc[3] <= CROP_IN[3]):
        cost += 500
    if cost >= limit:
        return cost
    for r in obstacles:
        if rect_overlap(rc, r):
            cost += 1
            if cost >= limit:
                return cost
    for r in placed_rects:
        if rect_overlap(rc, r):
            cost += 5
            if cost >= limit:
                return cost
    a1, a2, b1, b2 = auv, (eu, ev), (eu, ev), (hu, hv)
    for r in placed_rects:
        if seg_rect(a1, a2, r) or seg_rect(b1, b2, r):
            cost += 3
            if cost >= limit:
                return cost
    for a, b in placed_segs:
        if seg_seg(a1, a2, a, b) or seg_seg(b1, b2, a, b):
            cost += 3
        if seg_rect(a, b, rc):
            cost += 3
        if cost >= limit:
            return cost
    return cost


def cross_cost(auv, eu, ev, hu, hv, cross_rects):
    """So doi tuong model khac ma leader di xuyen qua."""
    n = 0
    for r in cross_rects:
        if seg_rect(auv, (eu, ev), r) or seg_rect((eu, ev), (hu, hv), r):
            n += 1
    return n


def solve(auv, pref_s, rel, side, cross_rects):
    au, av = auv
    cands = []
    for s in (pref_s, -pref_s):
        lr = label_rect(0.0, 0.0, s, rel)
        for vs in (1, -1):
            dys = [mm(DY0_MM + i * DY_STEP_MM) for i in range(MAX_DY_STEPS + 1)]
            if EXT is not None:
                if vs > 0:
                    need = EXT[3] + GAP + MARGIN - lr[1] - av
                else:
                    need = av + lr[3] - (EXT[1] - GAP - MARGIN)
                if need > dys[0]:
                    dys += [need + k * mm(DY_STEP_MM) for k in range(5)]
            for dy in dys:
                eu = au + s * dy / TAN_A
                shelves = [mm(SHELF0_MM + j * SHELF_STEP_MM) for j in range(4)]
                if EXT is not None:
                    if s > 0:
                        sx = (EXT[2] + GAP + MARGIN - lr[0]) - eu
                    else:
                        sx = eu - (EXT[0] - GAP - MARGIN - lr[2])
                    sx = max(mm(SHELF0_MM), sx)
                    shelves += [sx + j * mm(SHELF_STEP_MM) for j in range(6)]
                for sh in shelves:
                    cands.append((dy / SIN_A + sh, s, vs, dy, sh))
    cands.sort()
    best = None
    free = 0
    for _, s, vs, dy, sh in cands:
        eu = au + s * dy / TAN_A
        ev = av + vs * dy
        hu, hv = eu + s * sh, ev
        r0 = label_rect(hu, hv, s, rel)
        rc = (r0[0] - MARGIN, r0[1] - MARGIN, r0[2] + MARGIN, r0[3] + MARGIN)
        limit = (best[0] + 1) if best is not None else 10 ** 9
        conflict = cand_cost(auv, eu, ev, hu, hv, rc, side, limit)
        if best is not None and conflict > best[0]:
            continue
        cross = cross_cost(auv, eu, ev, hu, hv, cross_rects)
        if best is None or (conflict, cross) < (best[0], best[7]):
            best = (conflict, hu, hv, eu, ev, s, rc, cross)
        if conflict == 0:
            free += 1
            if cross == 0 or free >= 60:
                return best
    return best


def create_tag(ref, pt, leader):
    try:
        return DB.IndependentTag.Create(doc, tag_type.Id, view.Id, ref, leader,
                                        DB.TagOrientation.Horizontal, pt)
    except Exception:
        t = DB.IndependentTag.Create(doc, view.Id, ref, leader,
                                     DB.TagMode.TM_ADDBY_MATERIAL,
                                     DB.TagOrientation.Horizontal, pt)
        t.ChangeTypeId(tag_type.Id)
        return t


def view_face_ref(c):
    best, bd = None, 1e9
    for f, T in iter_faces(c["e"].get_Geometry(opt_view), IDENT):
        mid = f.MaterialElementId
        if mid == INVALID or eid(mid) != c["mid"]:
            continue
        rf_ = f.Reference
        if rf_ is None:
            continue
        try:
            r_ = f.Project(T.Inverse.OfPoint(c["pt"]))
            d_ = r_.Distance if r_ is not None else 1e9
        except Exception:
            d_ = 1e9
        if d_ < bd:
            best, bd = rf_, d_
    return best


def make_tag(strat, c, pt):
    if strat == "view_face":
        rf_ = view_face_ref(c)
        if rf_ is None:
            raise Exception("khong co reference theo view")
        return create_tag(rf_, pt, False)
    if strat == "face":
        return create_tag(get_ref(c), pt, False)
    if strat == "element":
        rf0_ = DB.Reference(c["e"])
        L_ = ELINK.get(id(c["e"]))
        if L_ is not None:
            rf0_ = rf0_.CreateLinkReference(L_[0])
        t_ = DB.IndependentTag.Create(doc, view.Id, rf0_, False,
                                      DB.TagMode.TM_ADDBY_MATERIAL,
                                      DB.TagOrientation.Horizontal, pt)
        t_.ChangeTypeId(tag_type.Id)
        return t_
    raise Exception("chien luoc la: " + strat)


strat_cnt = {}
side_cnt = {}
created = {"cut": 0, "face": 0}
failed, warn, per_mat = [], [], {}

tr = DB.Transaction(doc, "Auto Material Tag")
tr.Start()
try:
    for c in work:
        st = DB.SubTransaction(doc)
        st.Start()
        log(u"tag {} elem {}".format(c["mat"], c["eid"]))
        try:
            # 1) tao tag KHONG leader TAI DIEM nam trong lop; kiem tra vat lieu duoc xac dinh
            errs = []
            tag = None
            bad_text = None
            used = None
            pt0 = c["pt"]
            for pt0 in [c["pt"]] + list(c.get("alts", [])):
                tag = None
                for strat in REF_STRATEGIES:
                    log(u"  thu chien luoc {}".format(strat))
                    try:
                        tag = make_tag(strat, c, pt0)
                    except Exception as ex:
                        errs.append(u"{}: {}".format(strat, str(ex).splitlines()[0]))
                        log(u"  that bai {}".format(errs[-1]))
                        tag = None
                    if tag is not None:
                        used = strat
                        break
                if tag is None:
                    break
                doc.Regenerate()
                try:
                    txt = (tag.TagText or u"").strip()
                except Exception:
                    txt = u"x"           # khong doc duoc text -> chap nhan
                if txt and txt not in (u"?", u"\uff1f"):
                    strat_cnt[used] = strat_cnt.get(used, 0) + 1
                    break
                bad_text = txt
                log(u"  vat lieu khong xac dinh tai diem (text='{}'), thu diem khac".format(txt))
                doc.Delete(tag.Id)
                tag = None
            if tag is None:
                raise Exception(u"; ".join(errs) if errs else
                                u"khong xac dinh duoc vat lieu tai cac diem thu (text: '{}')".format(bad_text))
            p = pt0
            auv = to_uv(p)
            depth = depth_of(p)
            side = facing_side(dict(c, pt=p, uv=auv))
            side_cnt[side] = side_cnt.get(side, 0) + 1
            pref_s = {"L": -1, "R": 1}.get(side, -1 if auv[0] < center_u else 1)
            cross_rects = [r for (r, i_) in model_rects
                           if i_ != c["eid"] and not pt_in_rect(auv, r)]
            log(u"  created")
            rel = None
            try:
                h0 = to_uv(tag.TagHeadPosition)
                rr = bb_rect(tag.get_BoundingBox(view))
                rel = (rr[0] - h0[0], rr[1] - h0[1], rr[2] - h0[0], rr[3] - h0[1])
            except Exception:
                pass
            if rel is None or rel[2] - rel[0] <= 0:
                rel = (0.0, -mm(FALLBACK_H_MM) / 2.0, mm(FALLBACK_W_MM), mm(FALLBACK_H_MM) / 2.0)

            # 2) tim vi tri
            cost, hu, hv, eu, ev, s, rc, cross = solve(auv, pref_s, rel, side, cross_rects)

            # 3) bat leader, gap khuc 60 do
            log(u"  do bbox xong, bat leader")
            tag.HasLeader = True
            try:
                tag.LeaderEndCondition = DB.LeaderEndCondition.Free
            except Exception:
                pass
            doc.Regenerate()
            log(u"  dat head/elbow/end")
            tag.TagHeadPosition = from_uv(hu, hv, depth)
            ref0 = list(tag.GetTaggedReferences())[0]
            try:
                tag.SetLeaderEnd(ref0, p)
                tag.SetLeaderElbow(ref0, from_uv(eu, ev, depth))
            except Exception as ex:
                warn.append(u"{}: khong dat duoc leader gap khuc ({})".format(c["mat"], ex))

            placed_rects.append(rc)
            placed_segs.append((auv, (eu, ev)))
            placed_segs.append(((eu, ev), (hu, hv)))
            created[c["kind"]] += 1
            per_mat[c["mat"]] = per_mat.get(c["mat"], 0) + 1
            if cost > 0:
                warn.append(u"{} (Id {}): khong tim duoc cho trong hoan toan (ngoai CT/dung huong/trong crop/khong de) - kiem tra tay"
                            .format(c["mat"], kstr(c["eid"])))
            elif cross > 0:
                warn.append(u"{} (Id {}): leader di xuyen {} doi tuong model (khong co huong tranh duoc)"
                            .format(c["mat"], kstr(c["eid"]), cross))
            st.Commit()
        except Exception as ex:
            try:
                st.RollBack()
            except Exception:
                pass
            failed.append(u"{} (Id {}): {}".format(c["mat"], kstr(c["eid"]), ex))
    tr.Commit()
except Exception as ex:
    tr.RollBack()
    forms.alert("Loi, da huy toan bo thay doi:\n{}".format(ex), exitscript=True)

# ----------------------------------------------------------------------------
# BAO CAO
# ----------------------------------------------------------------------------
out.print_md("## Auto Material Tag - ket qua")
out.print_md("- Tag type: **{}**".format(picked))
if TAG_LINKED:
    out.print_md("- File link: {} da quet | {} chua load (bo qua) | doi tuong F_ trong link: {}"
                 .format(link_stat["loaded"], link_stat["unloaded"],
                         len([1 for e_ in elems if ELINK.get(id(e_)) is not None])))
out.print_md("- Da gan: **{}** (lop tai mat cat: {} | mat nhin thay: {})"
             .format(created["cut"] + created["face"], created["cut"], created["face"]))
out.print_md("- Bo qua - da co tag/trung vi tri: **{}** (vung cat phu cung doi tuong+vat lieu: {})".format(skip_exist + skip_dup, skip_multi))
out.print_md("- Chien luoc reference da dung: {}".format(strat_cnt))
out.print_md("- Huong tag (L trai, R phai, T tren, B duoi): {}".format(side_cnt))
out.print_md("- Khong tach duoc lop: {} | mat qua nho: {} | loi doi tuong: {}"
             .format(stat["nosplit"], stat["tiny"], stat["err"]))
for k in sorted(per_mat):
    out.print_md("    - `{}`: {}".format(k, per_mat[k]))
if warn:
    out.print_md("### Canh bao")
    for w_ in warn:
        out.print_md("- " + w_)
if failed:
    out.print_md("### Loi")
    for f_ in failed:
        out.print_md("- " + f_)

report_untagged()
log("done")
