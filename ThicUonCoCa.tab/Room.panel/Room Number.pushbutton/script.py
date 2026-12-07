# -*- coding: utf-8 -*-
__title__ = "Room\nNumber"
__doc__ = "Đánh số tự động Room theo tầng và thứ tự ưu tiên tên phòng."

import re
import uuid
from Autodesk.Revit.DB import (
    FilteredElementCollector,
    BuiltInCategory,
    BuiltInParameter,
    ViewPlan,
    Transaction
)
from pyrevit import revit, forms, script

doc = revit.doc
active_view = doc.ActiveView
output = script.get_output()

# 1. KIỂM TRA VIEW HIỆN HÀNH
if not isinstance(active_view, ViewPlan):
    forms.alert("Vui lòng mở một mặt bằng (Floor Plan / Ceiling Plan) trước khi chạy tool!", exitscript=True)

# 2. XÁC ĐỊNH SỐ TẦNG TỪ TÊN VIEW (VD: 作業1FL -> 1, 2FL -> 2)
view_name = active_view.Name
match = re.search(r'(\d+)\s*(?:FL|F|階)?', view_name, re.IGNORECASE)

floor_num = None
if match:
    floor_num = int(match.group(1))
else:
    # Nếu tên view không có số tầng, hỏi người dùng nhập vào
    user_input = forms.ask_for_string(
        default="1",
        prompt="Không tìm thấy số tầng trong tên View '{}'.\nVui lòng nhập số tầng (VD: 1, 2, 3...):".format(view_name),
        title="Nhập số tầng"
    )
    if user_input and user_input.isdigit():
        floor_num = int(user_input)
    else:
        forms.alert("Số tầng không hợp lệ. Đã hủy thao tác.", exitscript=True)

# 3. LẤY TẤT CẢ ROOM TRONG VIEW HIỆN HÀNH
rooms = FilteredElementCollector(doc, active_view.Id)\
    .OfCategory(BuiltInCategory.OST_Rooms)\
    .WhereElementIsNotElementType()\
    .ToElements()

# Lọc bỏ các room chưa đặt (Unplaced) hoặc diện tích = 0
valid_rooms = [r for r in rooms if r.Location is not None and r.Area > 0]

if not valid_rooms:
    forms.alert("Không tìm thấy Room hợp lệ nào trong View hiện hành!", exitscript=True)

# 4. ĐỊNH NGHĨA THỨ TỰ ƯU TIÊN
# Index tương ứng với thứ tự yêu cầu:
# 0: 風防室
# 1: Các phòng còn lại (Others)
# 2: 階段室
# 3: EV
# 4: AL
# 5: EPS
# 6: PS
# 7: 居室
# 8: 居室WC

def get_room_priority(room):
    name_param = room.get_Parameter(BuiltInParameter.ROOM_NAME)
    r_name = name_param.AsString() if name_param and name_param.AsString() else ""
    r_name_upper = r_name.upper()

    # Kiểm tra từ khóa cụ thể trước (ưu tiên chuỗi dài trước chuỗi ngắn để tránh nhầm lẫn)
    if u"風防室" in r_name:
        return 0
    elif u"階段室" in r_name:
        return 2
    elif "EV" in r_name_upper:
        return 3
    elif "AL" in r_name_upper:
        return 4
    elif "EPS" in r_name_upper:
        return 5
    elif "PS" in r_name_upper:
        return 6
    elif u"居室WC" in r_name_upper:
        return 8
    elif u"居室" in r_name:
        return 7
    else:
        # Các phòng còn lại nằm ở vị trí số 1 (giữa 風防室 và 階段室)
        return 1

def get_room_secondary_sort(room):
    """Sắp xếp phụ trong cùng một nhóm: theo Tên phòng -> Tọa độ X (trái sang phải) -> Tọa độ Y (trên xuống dưới)"""
    name_param = room.get_Parameter(BuiltInParameter.ROOM_NAME)
    r_name = name_param.AsString() if name_param and name_param.AsString() else ""
    loc = room.Location.Point
    # Làm tròn tọa độ để tránh sai số nhỏ
    return (r_name, round(loc.X, 2), -round(loc.Y, 2))

# Sắp xếp danh sách Room
sorted_rooms = sorted(valid_rooms, key=lambda r: (get_room_priority(r), get_room_secondary_sort(r)))

# 5. THỰC THI ĐỔI NUMBER TRONG TRANSACTION
start_number = floor_num * 100 + 1

t = Transaction(doc, "Auto Number Rooms - Floor {}".format(floor_num))
t.Start()

try:
    # Bước 5.1: Gán số tạm thời để tránh cảnh báo trùng Number của Revit
    for r in sorted_rooms:
        r.Number = "TMP_" + str(uuid.uuid4())[:8]

    # Bước 5.2: Gán số chính thức theo thứ tự
    current_num = start_number
    results = []
    for r in sorted_rooms:
        new_num_str = str(current_num)
        r.Number = new_num_str
        
        r_name = r.get_Parameter(BuiltInParameter.ROOM_NAME).AsString() or "<No Name>"
        results.append((new_num_str, r_name))
        current_num += 1

    t.Commit()

    # In bảng kết quả ra cửa sổ pyRevit để kiểm tra
    output.print_md("### Hoàn tất đánh số Room cho View: **{}**".format(view_name))
    output.print_table(
        table_data=results,
        title="Danh sách Room đã cập nhật",
        columns=["Room Number (Mới)", "Room Name"]
    )

except Exception as e:
    t.RollBack()
    forms.alert("Có lỗi xảy ra: {}".format(str(e)))