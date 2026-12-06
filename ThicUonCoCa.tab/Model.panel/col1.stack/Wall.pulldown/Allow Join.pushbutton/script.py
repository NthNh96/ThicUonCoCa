# -*- coding: utf-8 -*-
__title__ = "Allow Join"
__doc__ = """tự động Allow Join đầu tường bằng cách quét chọn."""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
# ==================================================
from Autodesk.Revit.DB import *
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import UIDocument, UIApplication
from Autodesk.Revit.UI.Selection import PickBoxStyle
from pyrevit import forms


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
# ==================================================
uidoc = __revit__.ActiveUIDocument           # type: UIDocument
doc = __revit__.ActiveUIDocument.Document  # type: Document
app = __revit__.Application                # type: UIApplication
selection = uidoc.Selection                # type: Selection


# ╔═╗╔═╗╔╦╗  ╔═╗╦  ╔═╗╔╦╗╔═╗╔╗╔╔╦╗╔═╗
# ║ ╦║╣  ║   ║╣ ║  ║╣ ║║║║╣ ║║║ ║ ╚═╗
# ╚═╝╚═╝ ╩   ╚═╝╩═╝╚═╝╩ ╩╚═╝╝╚╝ ╩ ╚═╝ HELPERS
# ==================================================
def _get_wall_ends(wall):
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None, None
    curve = loc.Curve
    if curve is None:
        return None, None
    return curve.GetEndPoint(0), curve.GetEndPoint(1)


def _point_in_view_box(pt, min_pt, max_pt, view):
    """
    Kiểm tra điểm `pt` có nằm trong khung chữ nhật `PickedBox`
    (chiếu theo hệ trục View hiện hành) hay không.
    """
    if view is None:
        return (
            min_pt.X <= pt.X <= max_pt.X
            and min_pt.Y <= pt.Y <= max_pt.Y
        )

    right = view.RightDirection
    up = view.UpDirection

    px = pt.DotProduct(right)
    py = pt.DotProduct(up)

    x1 = min_pt.DotProduct(right)
    x2 = max_pt.DotProduct(right)
    y1 = min_pt.DotProduct(up)
    y2 = max_pt.DotProduct(up)

    lo_x, hi_x = min(x1, x2), max(x1, x2)
    lo_y, hi_y = min(y1, y2), max(y1, y2)

    return (lo_x <= px <= hi_x) and (lo_y <= py <= hi_y)


def _allow_join_for_ends(wall_end_pairs):
    """
    wall_end_pairs: danh sách tuple (Wall, end_idx)
    """
    if not wall_end_pairs:
        return 0

    changed = 0
    with Transaction(doc, __title__) as t:
        t.Start()
        try:
            for wall, end_idx in wall_end_pairs:
                if wall is None or not wall.IsValidObject:
                    continue
                if wall.Pinned:
                    wall.Pinned = False
                if not WallUtils.IsWallJoinAllowedAtEnd(wall, end_idx):
                    WallUtils.AllowWallJoinAtEnd(wall, end_idx)
                    changed += 1
            doc.Regenerate()
            t.Commit()
        except Exception as ex:
            t.RollBack()
            forms.alert("Lỗi khi Allow Join: {}".format(ex), title=__title__)
            return 0

    uidoc.RefreshActiveView()
    return changed


# ╦ ╦╔╗╔ ╦╔═╗╦╔╗╔
# ║ ║║║║ ║║ ║║║║║
# ╚═╝╝╚╝╚╝╚═╝╩╝╚╝ MAIN
# ==================================================
def main():
    active_view = doc.ActiveView
    if active_view is None:
        return

    while True:
        try:
            picked_box = selection.PickBox(
                PickBoxStyle.Crossing,
                "Quét khung chữ nhật qua các đầu tường cần Allow Join (nhấn ESC để thoát)."
            )
        except OperationCanceledException:
            break
        except Exception:
            break

        if picked_box is None:
            continue

        min_pt = picked_box.Min
        max_pt = picked_box.Max

        view_walls = (
            FilteredElementCollector(doc, active_view.Id)
            .OfCategory(BuiltInCategory.OST_Walls)
            .WhereElementIsNotElementType()
            .ToElements()
        )

        targets = []
        for elem in view_walls:
            if not isinstance(elem, Wall):
                continue
            p0, p1 = _get_wall_ends(elem)
            if p0 is None or p1 is None:
                continue

            if _point_in_view_box(p0, min_pt, max_pt, active_view):
                targets.append((elem, 0))
            if _point_in_view_box(p1, min_pt, max_pt, active_view):
                targets.append((elem, 1))

        if targets:
            _allow_join_for_ends(targets)


if __name__ == "__main__":
    main()