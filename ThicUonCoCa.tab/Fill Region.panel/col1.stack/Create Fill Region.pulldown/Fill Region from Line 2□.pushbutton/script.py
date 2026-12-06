# -*- coding: utf-8 -*-
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    CurveLoop,
    DetailLine,
    ElementId,
    FilledRegion,
    FilledRegionType,
    FilteredElementCollector,
    GraphicsStyleType,
    Sketch,
    Transaction,
)
from Autodesk.Revit.UI.Selection import ISelectionFilter
from pyrevit import forms, revit, script
from System.Collections.Generic import List

doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()


class DetailLineSelectionFilter(ISelectionFilter):
    def allowElement(self, elem):
        return isinstance(elem, DetailLine)

    def allowReference(self, reference, position):
        return False


def get_selected_detail_lines():
    """Lấy các DetailLine đã được quét chọn trước."""
    selected_ids = uidoc.Selection.GetElementIds()
    detail_lines = []
    for eid in selected_ids:
        elem = doc.GetElement(eid)
        if isinstance(elem, DetailLine):
            detail_lines.append(elem)
    return detail_lines


def is_same_point(p1, p2, tol=1e-4):
    return p1.DistanceTo(p2) <= tol


def build_closed_curve_loops(detail_lines):
    """
    Tách tập hợp DetailLine thành các danh sách Curve riêng biệt,
    mỗi danh sách tạo thành một CurveLoop khép kín.
    """
    remaining = []
    closed_loops = []

    for dl in detail_lines:
        crv = dl.GeometryCurve
        if crv is None:
            continue
        if crv.IsBound:
            p_start = crv.GetEndPoint(0)
            p_end = crv.GetEndPoint(1)
            if is_same_point(p_start, p_end):
                try:
                    loop = CurveLoop()
                    loop.Append(crv)
                    closed_loops.append(loop)
                    continue
                except Exception:
                    pass
        remaining.append(crv)

    while remaining:
        chain = [remaining.pop(0)]
        progress = True

        while progress and remaining:
            progress = False
            start_pt = chain[0].GetEndPoint(0)
            end_pt = chain[-1].GetEndPoint(1)

            if len(chain) >= 2 and is_same_point(start_pt, end_pt):
                break

            for idx, crv in enumerate(remaining):
                c_start = crv.GetEndPoint(0)
                c_end = crv.GetEndPoint(1)

                if is_same_point(end_pt, c_start):
                    chain.append(remaining.pop(idx))
                    progress = True
                    break
                elif is_same_point(end_pt, c_end):
                    chain.append(remaining.pop(idx).CreateReversed())
                    progress = True
                    break
                elif is_same_point(start_pt, c_end):
                    chain.insert(0, remaining.pop(idx))
                    progress = True
                    break
                elif is_same_point(start_pt, c_start):
                    chain.insert(0, remaining.pop(idx).CreateReversed())
                    progress = True
                    break

        if len(chain) >= 2 and is_same_point(chain[0].GetEndPoint(0), chain[-1].GetEndPoint(1)):
            try:
                loop = CurveLoop()
                for c in chain:
                    loop.Append(c)
                if not loop.IsOpen():
                    closed_loops.append(loop)
            except Exception:
                pass

    return closed_loops


def get_invisible_lines_graphics_style():
    """Lấy GraphicsStyle của subcategory '<Invisible lines>'."""
    lines_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
    if lines_cat and lines_cat.SubCategories.Contains("<Invisible lines>"):
        subcat = lines_cat.SubCategories.get_Item("<Invisible lines>")
        return subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
    return None


def set_sketch_curves_style(filled_region, invisible_gstyle):
    """Đổi Line Style / Subcategory của các phần tử bên trong Sketch của FilledRegion."""
    if invisible_gstyle is None:
        return

    try:
        sketch_id = filled_region.GetSketchId()
        if not sketch_id or sketch_id == ElementId.InvalidElementId:
            return

        sketch = doc.GetElement(sketch_id)
        if not isinstance(sketch, Sketch):
            return

        if not hasattr(sketch, "GetAllElements"):
            return

        elem_ids = sketch.GetAllElements()
        for eid in elem_ids:
            elem = doc.GetElement(eid)
            if elem is None:
                continue

            changed = False

            # 1. Thử đổi qua các BuiltInParameter thường gặp trên sketch curve
            for bip in (
                BuiltInParameter.FAMILY_ELEM_SUBCATEGORY,
                BuiltInParameter.BUILDING_CURVE_GSTYLE,
                BuiltInParameter.GRAPHIC_STYLE,
            ):
                param = elem.get_Parameter(bip)
                if param and not param.IsReadOnly:
                    try:
                        if param.Set(invisible_gstyle.Id):
                            changed = True
                    except Exception:
                        pass

            # 2. Thử đổi qua thuộc tính LineStyle nếu có
            if not changed and hasattr(elem, "LineStyle"):
                try:
                    elem.LineStyle = invisible_gstyle
                    changed = True
                except Exception:
                    pass

            # 3. Thử theo tên parameter nếu tham số không nằm trong danh sách BuiltInParameter trên
            if not changed:
                for p in elem.Parameters:
                    if p.Definition and p.Definition.Name in ("Subcategory", "Line Style") and not p.IsReadOnly:
                        try:
                            p.Set(invisible_gstyle.Id)
                        except Exception:
                            pass
    except Exception:
        pass


def main():
    active_view = doc.ActiveView
    if active_view is None or active_view.ViewType.ToString() in ("ThreeD",):
        forms.alert("Hãy mở một View 2D trước khi chạy tool.", exitscript=True)

    detail_lines = get_selected_detail_lines()

    if not detail_lines:
        try:
            picked = uidoc.Selection.PickElementsByRectangle(
                DetailLineSelectionFilter(),
                "Quét chọn các Detail Line khép kín"
            )
            detail_lines = [e for e in picked if isinstance(e, DetailLine)]
        except Exception:
            forms.alert("Không có Detail Line nào được chọn.", exitscript=True)

    if not detail_lines:
        forms.alert("Vui lòng quét chọn ít nhất một chuỗi Detail Line khép kín.", exitscript=True)

    region_types = list(FilteredElementCollector(doc).OfClass(FilledRegionType).ToElements())
    if not region_types:
        forms.alert("Dự án hiện tại chưa có Filled Region Type nào.", exitscript=True)

    region_types.sort(key=lambda t: t.get_Parameter(
        BuiltInParameter.SYMBOL_NAME_PARAM
    ).AsString() or "")

    if len(region_types) == 1:
        selected_type = region_types[0]
    else:
        type_dict = {}
        for rt in region_types:
            name_param = rt.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            t_name = name_param.AsString() if name_param else "Filled Region Type"
            type_dict[t_name] = rt

        chosen_name = forms.SelectFromList.show(
            sorted(type_dict.keys()),
            title="Chọn Filled Region Type",
            button_name="Tạo Fill Region",
            multiselect=False,
        )
        if not chosen_name:
            script.exit()
        selected_type = type_dict[chosen_name]

    curve_loops = build_closed_curve_loops(detail_lines)
    if not curve_loops:
        forms.alert(
            "Không tìm thấy chuỗi Detail Line khép kín hợp lệ nào.\n"
            "Hãy kiểm tra xem các đoạn thẳng đã nối kín đầu - cuối chưa.",
            exitscript=True,
        )

    invisible_gstyle = get_invisible_lines_graphics_style()

    with Transaction(doc, "Tạo Fill Region từ Detail Lines") as t:
        t.Start()
        for loop in curve_loops:
            loop_list = List[CurveLoop]()
            loop_list.Add(loop)

            fr = FilledRegion.Create(doc, selected_type.Id, active_view.Id, loop_list)
            doc.Regenerate()
            set_sketch_curves_style(fr, invisible_gstyle)
        t.Commit()


if __name__ == "__main__":
    main()