# -*- coding: utf-8 -*-
__title__ = "Delete\n2D"
__doc__ = (
    u"Quét chọn các View (Viewport) trên Sheet và tự động xóa toàn bộ đối tượng 2D "
    u"trong các View đó."
)

from collections import defaultdict
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    CategoryType,
    DetailCurve,
    Dimension,
    ElementId,
    ElementType,
    FailureProcessingResult,
    FailureSeverity,
    FilledRegion,
    FilteredElementCollector,
    Group,
    IFailuresPreprocessor,
    ImportInstance,
    IndependentTag,
    RevisionCloud,
    RevitLinkInstance,
    Sketch,
    SketchPlane,
    SpatialElementTag,
    SpotDimension,
    TextNote,
    Transaction,
    View,
    Viewport,
    ViewSchedule,
    ViewSheet,
    ViewType,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter
from pyrevit import DB, forms, revit

doc = revit.doc
uidoc = revit.uidoc


def eid_int(eid):
    if eid is None:
        return -1
    try:
        return int(eid.Value)
    except Exception:
        try:
            return int(eid.IntegerValue)
        except Exception:
            return -1


def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def bic_int(bic_name):
    try:
        return int(getattr(BuiltInCategory, bic_name))
    except Exception:
        return None


def build_category_int_set(bic_names):
    result = set()
    for name in bic_names:
        val = bic_int(name)
        if val is not None:
            result.add(val)
    return result


# Các category hệ thống / view / datum TUYỆT ĐỐI KHÔNG BAO GIỜ XÓA
FORBIDDEN_CATEGORY_IDS = build_category_int_set([
    "OST_Viewers",
    "OST_Views",
    "OST_Cameras",
    "OST_Elev",
    "OST_Sections",
    "OST_Callouts",
    "OST_SectionHeads",
    "OST_ElevationMarks",
    "OST_CalloutHeads",
    "OST_LevelHeads",
    "OST_GridHeads",
    "OST_CLines",
    "OST_Grids",
    "OST_Levels",
    "OST_Matchline",
    "OST_VolumeOfInterest",
    "OST_SketchLines",
    "OST_Constraints",
    "OST_Viewports",
    "OST_ViewportLabel",
    "OST_TitleBlocks",
    "OST_Sheets",
    "OST_ScheduleGraphics",
    "OST_ProjectBasePoint",
    "OST_SharedBasePoint",
    "OST_SitePoint",
    "OST_GuideGrid",
    "OST_ReferencePoints",
    "OST_AdaptivePoints",
    "OST_RasterImages",
    "OST_ImportObjectStyles",
])

# Các category đối tượng 2D được phép xóa
ALLOWED_2D_CATEGORY_IDS = build_category_int_set([
    "OST_DetailComponents",
    "OST_InsulationLines",
    "OST_GenericAnnotation",
    "OST_RevisionClouds",
    "OST_RevisionCloudTags",
    "OST_TextNotes",
    "OST_Dimensions",
    "OST_SpotElevations",
    "OST_SpotCoordinates",
    "OST_SpotSlopes",
    "OST_StairsPaths",
    "OST_StairsCutMarks",
    "OST_StairsRiserNumbers",
    "OST_StairsUpDownArrows",
    "OST_RampUpDownArrows",
    "OST_SpanDirectionSymbol",
    "OST_KeynoteTags",
    "OST_MaterialTags",
    "OST_MultiCategoryTags",
    "OST_RoomTags",
    "OST_AreaTags",
    "OST_MEPSpaceTags",
    "OST_MultiReferenceAnnotations",
    "OST_PathOfTravelLines",
    "OST_PathOfTravelTags",
    "OST_MaskingRegion",
    "OST_CloudLines",
])

DETAIL_GROUP_CATEGORY_IDS = build_category_int_set([
    "OST_IOSDetailGroups",
    "OST_IOSAttachedDetailGroups",
])

ANNOTATION_SYMBOL_TYPE = getattr(DB, "AnnotationSymbol", None)
MULTI_REF_ANN_TYPE = getattr(DB, "MultiReferenceAnnotation", None)
DATUM_PLANE_TYPE = getattr(DB, "DatumPlane", None)
REF_PLANE_TYPE = getattr(DB, "ReferencePlane", None)
ELEV_MARKER_TYPE = getattr(DB, "ElevationMarker", None)
IMAGE_INSTANCE_TYPE = getattr(DB, "ImageInstance", None)


class ViewportSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, Viewport)

    def AllowReference(self, reference, position):
        return False


class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for fma in list(failuresAccessor.GetFailureMessages()):
                if fma.GetSeverity() == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(fma)
        except Exception:
            pass
        return FailureProcessingResult.Continue


def is_supported_target_view(view):
    if view is None or not isinstance(view, View):
        return False
    if view.IsTemplate:
        return False
    if isinstance(view, (ViewSheet, ViewSchedule)):
        return False
    if view.ViewType in (
        ViewType.DrawingSheet,
        ViewType.Schedule,
        ViewType.ProjectBrowser,
        ViewType.SystemBrowser,
        ViewType.Internal,
        ViewType.Undefined,
        ViewType.ColumnSchedule,
        ViewType.PanelSchedule,
        ViewType.Report,
    ):
        return False
    return True


def extract_views_from_elements(elements):
    views = []
    seen = set()
    for el in elements:
        if el is None:
            continue
        target_view = None
        if isinstance(el, Viewport):
            target_view = doc.GetElement(el.ViewId)
        elif isinstance(el, View):
            target_view = el

        if is_supported_target_view(target_view):
            vid = eid_int(target_view.Id)
            if vid not in seen:
                seen.add(vid)
                views.append(target_view)
    return views


def get_target_views():
    # 1. Ưu tiên các Viewport / View đã chọn sẵn trước khi bấm tool
    pre_sel_ids = list(uidoc.Selection.GetElementIds())
    if pre_sel_ids:
        pre_elems = [doc.GetElement(eid) for eid in pre_sel_ids]
        pre_views = extract_views_from_elements(pre_elems)
        if pre_views:
            return pre_views

    active_view = doc.ActiveView

    # 2. Nếu đang mở Sheet -> quét chọn các Viewport trên Sheet
    if isinstance(active_view, ViewSheet):
        vp_ids = list(active_view.GetAllViewports())
        if not vp_ids:
            forms.alert(
                u"Sheet hiện tại không có View (Viewport) nào.",
                title=u"Delete 2D",
            )
            return []

        try:
            picked = uidoc.Selection.PickElementsByRectangle(
                ViewportSelectionFilter(),
                u"Quét chọn các View trên Sheet cần xóa đối tượng 2D (ESC để hủy)",
            )
        except OperationCanceledException:
            return []
        except Exception as ex:
            forms.alert(
                u"Không thể quét chọn View trên Sheet:\n{}".format(to_unicode(ex)),
                title=u"Delete 2D",
            )
            return []

        views = extract_views_from_elements(picked)
        if not views:
            forms.alert(
                u"Không có View hợp lệ nào được chọn trong vùng quét.",
                title=u"Delete 2D",
            )
        return views

    # 3. Nếu đang mở trực tiếp một View (không phải Sheet) -> hỏi xác nhận xóa 2D trong View hiện hành
    if is_supported_target_view(active_view):
        confirm = forms.alert(
            u"Hiện tại bạn đang ở trong View '{}'.\n"
            u"Bạn có muốn xóa toàn bộ đối tượng 2D trong View này không?\n\n"
            u"(Mẹo: Mở Sheet để quét chọn nhanh nhiều View cùng lúc.)".format(
                to_unicode(active_view.Name)
            ),
            title=u"Delete 2D",
            yes=True,
            no=True,
        )
        return [active_view] if confirm else []

    forms.alert(
        u"Vui lòng mở một Sheet để quét chọn các View (hoặc chọn sẵn View/Viewport trước khi chạy tool).",
        title=u"Delete 2D",
    )
    return []


def get_category_int(el):
    try:
        if el.Category is not None:
            return eid_int(el.Category.Id)
    except Exception:
        pass
    return None


def get_category_label(el):
    try:
        if el.Category is not None and el.Category.Name:
            return to_unicode(el.Category.Name)
    except Exception:
        pass
    return to_unicode(el.GetType().Name)


def is_protected_system_class(el):
    if isinstance(
        el,
        (
            ElementType,
            Sketch,
            SketchPlane,
            View,
            Viewport,
            ImportInstance,
            RevitLinkInstance,
        ),
    ):
        return True
    if IMAGE_INSTANCE_TYPE is not None and isinstance(el, IMAGE_INSTANCE_TYPE):
        return True
    if DATUM_PLANE_TYPE is not None and isinstance(el, DATUM_PLANE_TYPE):
        return True
    if REF_PLANE_TYPE is not None and isinstance(el, REF_PLANE_TYPE):
        return True
    if ELEV_MARKER_TYPE is not None and isinstance(el, ELEV_MARKER_TYPE):
        return True
    return False


def classify_2d_element(el, allowed_owner_ids, protected_ids, sketch_child_ids):
    """
    Trả về:
      - 'container': đối tượng 2D dạng nhóm/vùng (xóa trước để tự xóa sketch/member con)
      - 'element': đối tượng 2D độc lập (xóa sau)
      - None: không phải đối tượng 2D được phép xóa
    """
    if el is None or not el.IsValidObject:
        return None

    el_id_int = eid_int(el.Id)
    if el_id_int <= 0 or el_id_int in protected_ids or el_id_int in sketch_child_ids:
        return None

    if is_protected_system_class(el):
        return None

    try:
        if not el.ViewSpecific:
            return None
        if eid_int(el.OwnerViewId) not in allowed_owner_ids:
            return None
    except Exception:
        return None

    # Bỏ qua phần tử con đang nằm trong Group (Detail Group sẽ được xóa ở cấp Group)
    try:
        if el.GroupId is not None and eid_int(el.GroupId) > 0:
            return None
    except Exception:
        pass

    cat_int = get_category_int(el)
    if cat_int in FORBIDDEN_CATEGORY_IDS:
        return None

    # Pass 1: Container 2D (Detail Group, Filled/Masking Region, Revision Cloud, MultiReferenceAnnotation)
    if isinstance(el, Group):
        if cat_int in DETAIL_GROUP_CATEGORY_IDS:
            return "container"
        return None

    if isinstance(el, (FilledRegion, RevisionCloud)):
        return "container"

    if MULTI_REF_ANN_TYPE is not None and isinstance(el, MULTI_REF_ANN_TYPE):
        return "container"

    # Pass 2: Các đối tượng 2D độc lập
    if isinstance(
        el,
        (
            DetailCurve,
            Dimension,
            SpotDimension,
            IndependentTag,
            SpatialElementTag,
            TextNote,
        ),
    ):
        return "element"

    if ANNOTATION_SYMBOL_TYPE is not None and isinstance(el, ANNOTATION_SYMBOL_TYPE):
        return "element"

    if cat_int in ALLOWED_2D_CATEGORY_IDS:
        return "element"

    # Bao phủ thêm các category Annotation 2D tùy biến (ví dụ tag MEP/Kết cấu khác)
    try:
        if el.Category is not None and el.Category.CategoryType == CategoryType.Annotation:
            return "element"
    except Exception:
        pass

    return None


def collect_2d_elements_in_view(view):
    primary_id = ElementId.InvalidElementId
    try:
        primary_id = view.GetPrimaryViewId()
    except Exception:
        primary_id = ElementId.InvalidElementId

    is_dependent = eid_int(primary_id) > 0
    if is_dependent:
        candidates = list(
            FilteredElementCollector(doc, view.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        allowed_owner_ids = set([eid_int(view.Id), eid_int(primary_id)])
    else:
        candidates = list(
            FilteredElementCollector(doc)
            .OwnedByView(view.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        allowed_owner_ids = set([eid_int(view.Id)])

    # Bảo vệ toàn bộ đối tượng nằm trong Sketch không thuộc FilledRegion/RevisionCloud (ví dụ Crop Region Sketch)
    protected_ids = set()
    sketch_child_ids = set()
    sketches = list(
        FilteredElementCollector(doc).OwnedByView(view.Id).OfClass(Sketch).ToElements()
    )
    if is_dependent:
        sketches.extend(
            list(
                FilteredElementCollector(doc)
                .OwnedByView(primary_id)
                .OfClass(Sketch)
                .ToElements()
            )
        )

    for el in sketches:
        owner_el = None
        try:
            oid = el.OwnerId
            if oid is not None and eid_int(oid) > 0:
                owner_el = doc.GetElement(oid)
        except Exception:
            owner_el = None

        is_deletable_parent = isinstance(owner_el, (FilledRegion, RevisionCloud))
        try:
            for sub_id in el.GetAllElements():
                sid = eid_int(sub_id)
                if is_deletable_parent:
                    sketch_child_ids.add(sid)
                else:
                    protected_ids.add(sid)
        except Exception:
            pass

    container_ids = []
    element_ids = []
    seen = set()

    for el in candidates:
        el_id_int = eid_int(el.Id)
        if el_id_int in seen:
            continue
        kind = classify_2d_element(el, allowed_owner_ids, protected_ids, sketch_child_ids)
        if kind == "container":
            seen.add(el_id_int)
            container_ids.append(el.Id)
        elif kind == "element":
            seen.add(el_id_int)
            element_ids.append(el.Id)

    return container_ids, element_ids


def prepare_element_for_delete(el):
    """Mở khóa Pin và khóa Dimension trước khi xóa để tránh lỗi hoặc cảnh báo."""
    if el is None or not el.IsValidObject:
        return
    try:
        if el.Pinned:
            el.Pinned = False
    except Exception:
        pass

    if isinstance(el, Dimension):
        try:
            if el.AreSegmentsEqual:
                el.AreSegmentsEqual = False
        except Exception:
            pass
        try:
            if el.NumberOfSegments > 0:
                for seg in el.Segments:
                    try:
                        if seg.IsLocked:
                            seg.IsLocked = False
                    except Exception:
                        pass
            else:
                if el.IsLocked:
                    el.IsLocked = False
        except Exception:
            pass


def delete_ids_safely(id_list, category_counts):
    valid_ids = []
    id_to_label = {}

    for eid in id_list:
        el = doc.GetElement(eid)
        if el is None or not el.IsValidObject:
            continue
        prepare_element_for_delete(el)
        valid_ids.append(eid)
        id_to_label[eid_int(eid)] = get_category_label(el)

    if not valid_ids:
        return 0, 0

    # Thử xóa hàng loạt trước (nhanh nhất)
    try:
        net_ids = List[ElementId](valid_ids)
        doc.Delete(net_ids)
        for eid in valid_ids:
            category_counts[id_to_label[eid_int(eid)]] += 1
        return len(valid_ids), 0
    except Exception:
        pass

    # Fallback: xóa từng đối tượng nếu có 1 phần tử bị khóa (VD: Revision Cloud đã phát hành / Workset khóa)
    deleted_count = 0
    failed_count = 0
    for eid in valid_ids:
        el = doc.GetElement(eid)
        if el is None or not el.IsValidObject:
            continue
        try:
            doc.Delete(eid)
            deleted_count += 1
            category_counts[id_to_label[eid_int(eid)]] += 1
        except Exception:
            failed_count += 1

    return deleted_count, failed_count


def main():
    target_views = get_target_views()
    if not target_views:
        return

    total_deleted = 0
    total_failed = 0
    category_counts = defaultdict(int)
    per_view_results = []

    t = Transaction(doc, "Delete 2D")
    try:
        t.Start()
        fail_opts = t.GetFailureHandlingOptions()
        fail_opts.SetFailuresPreprocessor(WarningSwallower())
        t.SetFailureHandlingOptions(fail_opts)

        for view in target_views:
            container_ids, element_ids = collect_2d_elements_in_view(view)
            d1, f1 = delete_ids_safely(container_ids, category_counts)
            d2, f2 = delete_ids_safely(element_ids, category_counts)

            view_deleted = d1 + d2
            view_failed = f1 + f2
            total_deleted += view_deleted
            total_failed += view_failed
            per_view_results.append((to_unicode(view.Name), view_deleted, view_failed))

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi xóa đối tượng 2D:\n{}".format(to_unicode(ex)),
            title=u"Delete 2D",
        )
        return
    finally:
        t.Dispose()

    lines = [
        u"Đã xử lý {} View — Xóa tổng cộng {} đối tượng 2D.".format(
            len(target_views), total_deleted
        )
    ]

    if per_view_results:
        lines.append(u"")
        lines.append(u"Chi tiết theo View:")
        max_show = 15
        for vname, vdel, vfail in per_view_results[:max_show]:
            if vfail > 0:
                lines.append(
                    u"- {}: xóa {} đối tượng (bỏ qua {} bị khóa)".format(
                        vname, vdel, vfail
                    )
                )
            else:
                lines.append(u"- {}: xóa {} đối tượng".format(vname, vdel))
        if len(per_view_results) > max_show:
            lines.append(
                u"... và {} View khác.".format(len(per_view_results) - max_show)
            )

    if category_counts:
        lines.append(u"")
        lines.append(u"Phân loại đã xóa:")
        for cat_name, cnt in sorted(
            category_counts.items(), key=lambda x: (-x[1], x[0])
        ):
            lines.append(u"- {}: {}".format(cat_name, cnt))

    if total_failed > 0:
        lines.append(u"")
        lines.append(
            u"Lưu ý: {} đối tượng không thể xóa (có thể do Revision đã phát hành hoặc Workset bị khóa).".format(
                total_failed
            )
        )

    forms.alert(u"\n".join(lines), title=u"Delete 2D")


if __name__ == "__main__":
    main()
