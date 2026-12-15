# -*- coding: utf-8 -*-
__title__ = "Wall\nList"
__doc__ = u"Thống kê tất cả mã tường Basic Wall có trong model (Host & Revit Link) vào Legend Wall List hiện hành (1:100)"

import re
from Autodesk.Revit.DB import (
    FilteredElementCollector,
    RevitLinkInstance,
    StorageType,
    Wall,
    WallKind,
    ViewType,
    XYZ,
    Line,
    TextNote,
    TextNoteType,
    TextNoteOptions,
    HorizontalTextAlignment,
    VerticalTextAlignment,
    Transaction
)
from pyrevit import revit, forms

try:
    _unichr = unichr
except NameError:
    _unichr = chr

doc = revit.doc
active_view = doc.ActiveView

# ---------------------------------------------------------
# 1. CẤU HÌNH THAM SỐ & KÍCH THƯỚC KHUNG BẢNG (mm ở tỷ lệ 1:100)
# ---------------------------------------------------------
PARAM_CORE = u"壁 構造体"
PARAM_SUB_IN = u"壁 下地 内側"
PARAM_FIN_IN = u"壁 仕上 内側"
PARAM_SUB_OUT = u"壁 下地 外側"
PARAM_FIN_OUT = u"壁 仕上 外側"

WALL_PARAMS = (
    PARAM_CORE,
    PARAM_SUB_IN,
    PARAM_FIN_IN,
    PARAM_SUB_OUT,
    PARAM_FIN_OUT,
)

COL1_W_MM = 900.0     # Độ rộng cột STT (1, 2, 3...)
COL2_W_MM = 2400.0    # Độ rộng cột Mã tường (LCA, LCC...)
HEADER_H_MM = 800.0   # Chiều cao hàng tiêu đề "Wall List"
ROW_H_MM = 650.0      # Chiều cao mỗi hàng dữ liệu
PAD_LEFT_MM = 250.0   # Khoảng cách lề trái của mã tường so với đường kẻ dọc


def mm_to_ft(mm_val):
    return mm_val / 304.8


def get_id_key(eid):
    if hasattr(eid, "Value"):
        return eid.Value
    return eid.IntegerValue


def normalize_text(val):
    """Chuẩn hóa khoảng trắng và ký tự ASCII full-width về half-width."""
    if not val:
        return u""
    chars = []
    for ch in val.strip():
        code = ord(ch)
        if code == 0x3000:
            chars.append(u" ")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(_unichr(code - 0xFEE0))
        elif ch in (u"\u2010", u"\u2011", u"\u2012", u"\u2013", u"\u2014", u"\u2015", u"\u2212"):
            chars.append(u"-")
        else:
            chars.append(ch)
    return u"".join(chars).strip()


def _normalize_param_name(name):
    if not name:
        return u""
    return u" ".join(name.replace(u"\u3000", u" ").split())


def _extract_param_value(param):
    if not param or not param.HasValue:
        return u""
    if param.StorageType == StorageType.String:
        val = param.AsString()
    else:
        val = param.AsValueString()
        if not val:
            val = param.AsString()
    return normalize_text(val) if val else u""


def get_param_str(element, param_name):
    """Lấy giá trị parameter, hỗ trợ nhiều parameter trùng tên và khác khoảng trắng full/half-width."""
    if not element:
        return u""

    try:
        params = element.GetParameters(param_name)
    except Exception:
        params = None

    if params:
        for p in params:
            val = _extract_param_value(p)
            if val:
                return val

    target_norm = _normalize_param_name(param_name)
    try:
        for p in element.Parameters:
            defn = p.Definition
            if defn and _normalize_param_name(defn.Name) == target_norm:
                val = _extract_param_value(p)
                if val:
                    return val
    except Exception:
        pass

    return u""


def has_any_wall_param(element):
    if not element:
        return False
    for pname in WALL_PARAMS:
        try:
            params = element.GetParameters(pname)
            if params:
                for _ in params:
                    return True
        except Exception:
            pass
    norm_targets = set(_normalize_param_name(p) for p in WALL_PARAMS)
    try:
        for p in element.Parameters:
            defn = p.Definition
            if defn and _normalize_param_name(defn.Name) in norm_targets:
                return True
    except Exception:
        pass
    return False


def build_codes(core, sub_in, fin_in, sub_out, fin_out):
    """Chỉ lấy mã tường khi cả 5 parameter đều có ký tự."""
    if not (core and sub_in and fin_in and sub_out and fin_out):
        return []
    return [
        (core + sub_in + fin_in).upper(),
        (core + sub_out + fin_out).upper(),
    ]


def natural_sort_key(text):
    parts = re.split(r'(\d+)', text)
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part), part))
        else:
            key.append((1, 0, part))
    return key


# ---------------------------------------------------------
# 2. THU THẬP & LỌC MÃ TƯỜNG TỪ HOST MODEL & REVIT LINK
# ---------------------------------------------------------
def _doc_key(target_doc):
    path_name = getattr(target_doc, "PathName", None) or u""
    if path_name:
        return path_name.lower()
    title = getattr(target_doc, "Title", None) or u""
    return (title.lower(), target_doc.GetHashCode())


def get_all_documents(root_doc):
    """Lấy Host document và toàn bộ Revit Link đang load (kể cả link lồng nhau)."""
    docs = [root_doc]
    seen_keys = set([_doc_key(root_doc)])
    queue = [root_doc]

    while queue:
        curr_doc = queue.pop(0)
        try:
            links = FilteredElementCollector(curr_doc).OfClass(RevitLinkInstance).ToElements()
        except Exception:
            continue

        for link_inst in links:
            try:
                link_doc = link_inst.GetLinkDocument()
            except Exception:
                link_doc = None
            if not link_doc:
                continue

            key = _doc_key(link_doc)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            docs.append(link_doc)
            queue.append(link_doc)

    return docs


def collect_codes_in_doc(target_doc, unique_codes):
    walls = (
        FilteredElementCollector(target_doc)
        .OfClass(Wall)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    basic_walls = []
    used_types = {}

    for w in walls:
        try:
            w_type = w.WallType
            if w_type and w_type.Kind == WallKind.Basic:
                basic_walls.append(w)
                used_types[get_id_key(w_type.Id)] = w_type
            elif w.IsStackedWall:
                member_ids = w.GetStackedWallMemberIds()
                if member_ids:
                    for mid in member_ids:
                        sub_w = target_doc.GetElement(mid)
                        if sub_w and isinstance(sub_w, Wall):
                            sub_type = sub_w.WallType
                            if sub_type and sub_type.Kind == WallKind.Basic:
                                basic_walls.append(sub_w)
                                used_types[get_id_key(sub_type.Id)] = sub_type
        except Exception:
            continue

    if not used_types:
        return

    type_param_cache = {}
    for type_key, w_type in used_types.items():
        type_param_cache[type_key] = (
            get_param_str(w_type, PARAM_CORE),
            get_param_str(w_type, PARAM_SUB_IN),
            get_param_str(w_type, PARAM_FIN_IN),
            get_param_str(w_type, PARAM_SUB_OUT),
            get_param_str(w_type, PARAM_FIN_OUT),
        )

    # Hỗ trợ cả trường hợp dự án gán 1 trong 5 parameter ở dạng Instance Parameter
    if basic_walls and has_any_wall_param(basic_walls[0]):
        for w in basic_walls:
            try:
                t_vals = type_param_cache.get(get_id_key(w.WallType.Id), (u"", u"", u"", u"", u""))
                merged = (
                    get_param_str(w, PARAM_CORE) or t_vals[0],
                    get_param_str(w, PARAM_SUB_IN) or t_vals[1],
                    get_param_str(w, PARAM_FIN_IN) or t_vals[2],
                    get_param_str(w, PARAM_SUB_OUT) or t_vals[3],
                    get_param_str(w, PARAM_FIN_OUT) or t_vals[4],
                )
                for code in build_codes(*merged):
                    unique_codes.add(code)
            except Exception:
                continue
    else:
        for vals in type_param_cache.values():
            for code in build_codes(*vals):
                unique_codes.add(code)


def collect_wall_codes():
    unique_codes = set()
    for target_doc in get_all_documents(doc):
        collect_codes_in_doc(target_doc, unique_codes)
    return sorted(list(unique_codes), key=natural_sort_key)


# ---------------------------------------------------------
# 3. GHI TEXT & KẺ KHUNG BẢNG TRÊN LEGEND HIỆN HÀNH
# ---------------------------------------------------------
def draw_wall_list(codes):
    if not active_view or active_view.ViewType != ViewType.Legend:
        forms.alert(
            u"Vui lòng mở một Legend View trước khi chạy tool.",
            exitscript=True
        )

    text_types = FilteredElementCollector(doc).OfClass(TextNoteType).ToElements()
    if not text_types:
        forms.alert(u"Không tìm thấy TextNoteType trong dự án.", exitscript=True)
    text_type_id = text_types[0].Id

    # Căn giữa cho tiêu đề & STT; căn trái cho mã tường
    opts_center = TextNoteOptions(text_type_id)
    opts_center.HorizontalAlignment = HorizontalTextAlignment.Center
    opts_center.VerticalAlignment = VerticalTextAlignment.Middle

    opts_left = TextNoteOptions(text_type_id)
    opts_left.HorizontalAlignment = HorizontalTextAlignment.Left
    opts_left.VerticalAlignment = VerticalTextAlignment.Middle

    w1 = mm_to_ft(COL1_W_MM)
    w2 = mm_to_ft(COL2_W_MM)
    total_w = w1 + w2
    h_head = mm_to_ft(HEADER_H_MM)
    h_row = mm_to_ft(ROW_H_MM)
    pad_left = mm_to_ft(PAD_LEFT_MM)

    num_rows = len(codes)
    total_h = h_head + num_rows * h_row

    with Transaction(doc, "Draw Wall List Table") as t:
        t.Start()

        if active_view.Scale != 100:
            active_view.Scale = 100

        # 1. Vẽ khung viền ngoài & đường chia cột
        lines = [
            Line.CreateBound(XYZ(0, 0, 0), XYZ(total_w, 0, 0)),                 # Cạnh trên
            Line.CreateBound(XYZ(total_w, 0, 0), XYZ(total_w, -total_h, 0)),     # Cạnh phải
            Line.CreateBound(XYZ(total_w, -total_h, 0), XYZ(0, -total_h, 0)),     # Cạnh dưới
            Line.CreateBound(XYZ(0, -total_h, 0), XYZ(0, 0, 0)),                 # Cạnh trái
            Line.CreateBound(XYZ(0, -h_head, 0), XYZ(total_w, -h_head, 0)),      # Ngang dưới tiêu đề
            Line.CreateBound(XYZ(w1, -h_head, 0), XYZ(w1, -total_h, 0))          # Dọc chia cột STT | Mã
        ]

        # 2. Vẽ các đường kẻ ngang ngăn từng dòng
        for i in range(1, num_rows):
            y_line = -(h_head + i * h_row)
            lines.append(Line.CreateBound(XYZ(0, y_line, 0), XYZ(total_w, y_line, 0)))

        for ln in lines:
            doc.Create.NewDetailCurve(active_view, ln)

        # 3. Ghi tiêu đề "Wall List" căn giữa ô trên cùng
        pt_header = XYZ(total_w * 0.5, -h_head * 0.5, 0)
        TextNote.Create(doc, active_view.Id, pt_header, u"Wall List", opts_center)

        # 4. Ghi STT (căn giữa cột 1) và Mã tường (căn trái cột 2)
        for idx, code in enumerate(codes):
            y_mid = -(h_head + idx * h_row + h_row * 0.5)
            pt_stt = XYZ(w1 * 0.5, y_mid, 0)
            pt_code = XYZ(w1 + pad_left, y_mid, 0)

            TextNote.Create(doc, active_view.Id, pt_stt, str(idx + 1), opts_center)
            TextNote.Create(doc, active_view.Id, pt_code, code, opts_left)

        t.Commit()


if __name__ == "__main__":
    if not active_view or active_view.ViewType != ViewType.Legend:
        forms.alert(
            u"Vui lòng mở một Legend View trước khi chạy tool.",
            exitscript=True
        )

    wall_codes = collect_wall_codes()
    if not wall_codes:
        forms.alert(u"Không tìm thấy mã tường hợp lệ nào trên Basic Wall đã vẽ (Host & Revit Link).")
    else:
        draw_wall_list(wall_codes)
