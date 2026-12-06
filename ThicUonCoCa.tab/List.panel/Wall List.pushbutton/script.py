# -*- coding: utf-8 -*-
__title__ = "Wall\nList"
__doc__ = "Thống kê mã tường có trong model vào Legend Wall List tạo sẵn hiện hành (1:100)"

import re
from Autodesk.Revit.DB import (
    FilteredElementCollector,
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

COL1_W_MM = 900.0     # Độ rộng cột STT (1, 2, 3...)
COL2_W_MM = 2400.0    # Độ rộng cột Mã tường (LCA, LCC...)
HEADER_H_MM = 800.0   # Chiều cao hàng tiêu đề "Wall List"
ROW_H_MM = 650.0      # Chiều cao mỗi hàng dữ liệu
PAD_LEFT_MM = 250.0   # Khoảng cách lề trái của mã tường so với đường kẻ dọc


def mm_to_ft(mm_val):
    return mm_val / 304.8


def get_param_str(element, param_name):
    param = element.LookupParameter(param_name)
    if param and param.HasValue:
        val = param.AsString()
        if val:
            return val.strip()
    return ""


def is_valid_code(code):
    """Chỉ lấy mã đúng 3 ký tự gồm chữ cái hoặc dấu '-'"""
    return bool(re.match(r'^[A-Za-z\-]{3}$', code))


# ---------------------------------------------------------
# 2. THU THẬP & LỌC MÃ TƯỜNG TỪ MODEL
# ---------------------------------------------------------
def collect_wall_codes():
    walls = FilteredElementCollector(doc).OfClass(Wall).WhereElementIsNotElementType().ToElements()

    used_type_ids = set()
    for w in walls:
        if w.WallType and w.WallType.Kind == WallKind.Basic:
            used_type_ids.add(w.WallType.Id)

    unique_codes = set()
    for type_id in used_type_ids:
        w_type = doc.GetElement(type_id)
        if not w_type:
            continue

        core = get_param_str(w_type, PARAM_CORE)
        sub_in = get_param_str(w_type, PARAM_SUB_IN)
        fin_in = get_param_str(w_type, PARAM_FIN_IN)
        sub_out = get_param_str(w_type, PARAM_SUB_OUT)
        fin_out = get_param_str(w_type, PARAM_FIN_OUT)

        code_in = core + sub_in + fin_in
        code_out = core + sub_out + fin_out

        if is_valid_code(code_in):
            unique_codes.add(code_in.upper())
        if is_valid_code(code_out):
            unique_codes.add(code_out.upper())

    return sorted(list(unique_codes))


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
    wall_codes = collect_wall_codes()
    if not wall_codes:
        forms.alert(u"Không tìm thấy mã tường hợp lệ nào trên Basic Wall đã vẽ.")
    else:
        draw_wall_list(wall_codes)