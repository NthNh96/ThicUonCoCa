# -*- coding: utf-8 -*-
__title__ = "Dim\n2D 胴縁"
__doc__ = "Tự động Dim khoảng cách tâm các Detail Items (2D Doubuchi) theo phương ngang hoặc đứng."

import sys
from Autodesk.Revit.DB import (
    BuiltInCategory,
    FamilyInstance,
    FamilyInstanceReferenceType,
    Line,
    ReferenceArray,
    Transaction,
    ViewType,
)
from Autodesk.Revit.UI import TaskDialog

doc = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument
active_view = doc.ActiveView

# 1. Kiểm tra loại View hợp lệ (Plan, Section, Elevation, Drafting)
valid_views = [
    ViewType.FloorPlan,
    ViewType.CeilingPlan,
    ViewType.EngineeringPlan,
    ViewType.Section,
    ViewType.Elevation,
    ViewType.DraftingView,
]
if active_view.ViewType not in valid_views:
    TaskDialog.Show(
        "Lỗi View",
        "Tool chỉ hoạt động trên Plan, Section, Elevation hoặc Drafting View.",
    )
    sys.exit()

# 2. Lấy các Detail Items đang được quét chọn
selection_ids = uidoc.Selection.GetElementIds()
detail_items = []

for el_id in selection_ids:
    el = doc.GetElement(el_id)
    if isinstance(el, FamilyInstance) and el.Category:
        if el.Category.Id.IntegerValue == int(BuiltInCategory.OST_DetailComponents):
            detail_items.append(el)

if len(detail_items) < 2:
    TaskDialog.Show(
        "Thông báo",
        "Vui lòng quét chọn ít nhất 2 Family Detail Items trước khi bấm tool!",
    )
    sys.exit()

# 3. Hệ trục tọa độ của View hiện hành
# RightDirection: Phương ngang màn hình | UpDirection: Phương đứng màn hình
v_right = active_view.RightDirection
v_up = active_view.UpDirection
v_origin = active_view.Origin


def get_view_coords(pt):
    """Chuyển đổi tọa độ 3D sang tọa độ 2D (x, y) trên màn hình View hiện tại."""
    vec = pt - v_origin
    return (vec.DotProduct(v_right), vec.DotProduct(v_up))


items_data = []
for item in detail_items:
    pt = item.Location.Point
    x, y = get_view_coords(pt)
    items_data.append({
        "element": item,
        "pt": pt,
        "x": x,
        "y": y,
    })

# 4. Tự động nhận diện dãy Dim Nằm Ngang hay Thẳng Đứng
xs = [d["x"] for d in items_data]
ys = [d["y"] for d in items_data]
span_x = max(xs) - min(xs)
span_y = max(ys) - min(ys)

is_horizontal = span_x >= span_y

# Sắp xếp thứ tự các đối tượng từ trái -> phải (nếu ngang) hoặc dưới -> trên (nếu đứng)
if is_horizontal:
    items_data.sort(key=lambda d: d["x"])
else:
    items_data.sort(key=lambda d: d["y"])


# 5. Lấy bất kỳ Reference tâm nào: Center (Left/Right) hoặc Center (Front/Back)
def get_center_reference(fam_inst):
    center_types = [
        FamilyInstanceReferenceType.CenterLeftRight,
        FamilyInstanceReferenceType.CenterFrontBack,
    ]
    for ref_type in center_types:
        refs = fam_inst.GetReferences(ref_type)
        if refs and refs.Count > 0:
            return refs[0]
    return None


ref_array = ReferenceArray()
for d in items_data:
    ref = get_center_reference(d["element"])
    if ref:
        ref_array.Append(ref)

if ref_array.Size < 2:
    TaskDialog.Show(
        "Lỗi Reference",
        "Cần ít nhất 2 đối tượng có Reference Plane đặt Is Reference là 'Center (Front/Back)' hoặc 'Center (Left/Right)'.",
    )
    sys.exit()

# 6. Tính toán vị trí đặt đường Dim (Cách tâm family 400mm theo tỉ lệ bản vẽ)
scale_factor = active_view.Scale / 100.0  # Tại 1:100 thì hệ số = 1.0
offset_mm = 400.0 * scale_factor
offset_feet = offset_mm / 304.8

if is_horizontal:
    base_y = min(ys) - offset_feet
    p1 = v_origin + v_right * min(xs) + v_up * base_y
    p2 = v_origin + v_right * max(xs) + v_up * base_y
else:
    base_x = min(xs) - offset_feet
    p1 = v_origin + v_right * base_x + v_up * min(ys)
    p2 = v_origin + v_right * base_x + v_up * max(ys)

dim_line = Line.CreateBound(p1, p2)

# 7. Tạo Dimension trong Transaction
t = Transaction(doc, "Auto Dim 2D Doubuchi")
t.Start()
try:
    doc.Create.NewDimension(active_view, dim_line, ref_array)
    t.Commit()
except Exception as e:
    t.RollBack()
    TaskDialog.Show("Lỗi tạo Dim", str(e))