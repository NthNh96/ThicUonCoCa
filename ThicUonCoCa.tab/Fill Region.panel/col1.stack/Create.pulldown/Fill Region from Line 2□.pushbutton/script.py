# -*- coding: utf-8 -*-
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Category,
    CurveLoop,
    DetailLine,
    ElementId,
    FilledRegion,
    FilledRegionType,
    FilteredElementCollector,
    GraphicsStyle,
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
    """Lấy GraphicsStyle của '<Invisible lines>' (hỗ trợ mọi ngôn ngữ Revit như tiếng Anh / tiếng Nhật)."""
    # 1. Lấy trực tiếp theo BuiltInCategory.OST_InvisibleLines (chuẩn đa ngôn ngữ)
    try:
        inv_cat = Category.GetCategory(doc, BuiltInCategory.OST_InvisibleLines)
        if inv_cat is not None:
            gs = inv_cat.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs is not None:
                return gs
    except Exception:
        pass

    # 2. Fallback theo tên subcategory dưới OST_Lines
    try:
        lines_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        if lines_cat is not None and lines_cat.SubCategories is not None:
            for name in (u"<Invisible lines>", u"<非表示線>"):
                if lines_cat.SubCategories.Contains(name):
                    subcat = lines_cat.SubCategories.get_Item(name)
                    gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
                    if gs is not None:
                        return gs
    except Exception:
        pass

    # 3. Fallback quét GraphicsStyle hợp lệ cho FilledRegion
    try:
        for gs in FilteredElementCollector(doc).OfClass(GraphicsStyle):
            if gs.GraphicsStyleType != GraphicsStyleType.Projection:
                continue
            gname = (gs.Name or u"").strip().lower()
            if gname in (u"<invisible lines>", u"<非表示線>"):
                if FilledRegion.IsValidLineStyleIdForFilledRegion(doc, gs.Id):
                    return gs
    except Exception:
        pass

    return None


def set_sketch_curves_style(filled_region, invisible_gstyle):
    """Đổi Line Style của các đường sketch trong FilledRegion sang '<Invisible lines>'."""
    if filled_region is None or invisible_gstyle is None:
        return

    # 1. Dùng phương thức chuẩn của Revit API cho FilledRegion (hoạt động ổn định trên Revit 2022-2025)
    try:
        if FilledRegion.IsValidLineStyleIdForFilledRegion(doc, invisible_gstyle.Id):
            filled_region.SetLineStyleId(invisible_gstyle.Id)
            return
    except Exception:
        pass

    # 2. Fallback đổi trực tiếp trên phần tử Sketch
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

            for bip in (
                BuiltInParameter.BUILDING_CURVE_GSTYLE,
                BuiltInParameter.FAMILY_ELEM_SUBCATEGORY,
                BuiltInParameter.GRAPHIC_STYLE,
            ):
                param = elem.get_Parameter(bip)
                if param and not param.IsReadOnly:
                    try:
                        if param.Set(invisible_gstyle.Id):
                            changed = True
                    except Exception:
                        pass

            if not changed and hasattr(elem, "LineStyle"):
                try:
                    elem.LineStyle = invisible_gstyle
                    changed = True
                except Exception:
                    pass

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