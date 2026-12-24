# -*- coding: utf-8 -*-
from __future__ import unicode_literals

__title__ = "Detail\nItems"
__doc__ = "Tạo mới hoặc cập nhật Detail Item Family từ Detail Line, Filled/Masking Region và Detail Item khác trên mọi View 2D & 3D."

import os
import re
import math
import json
import codecs
import tempfile
import traceback

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from System.Windows.Controls import Button
from System.Windows.Input import Key, MouseButtonState
from System.Windows.Markup import XamlReader

from pyrevit import revit, DB, UI, forms
from Autodesk.Revit.Exceptions import OperationCanceledException

doc = revit.doc
uidoc = revit.uidoc
app = doc.Application
active_view = doc.ActiveView

CONFIG_PATH = os.path.join(
    os.path.dirname(__file__), "detail_line_to_family_config.json"
)

INVALID_NAME_CHARS_RE = re.compile(r'[\\/:*?"<>|{}\[\];~`]')

UNSUPPORTED_VIEW_TYPE_NAMES = (
    "Schedule",
    "ColumnSchedule",
    "PanelSchedule",
    "Report",
    "CostReport",
    "LoadsReport",
    "PresureLossReport",
    "ProjectBrowser",
    "SystemBrowser",
    "Rendering",
    "Walkthrough",
    "Internal",
    "Undefined",
)

UNSUPPORTED_VIEW_TYPES = tuple(
    getattr(DB.ViewType, name)
    for name in UNSUPPORTED_VIEW_TYPE_NAMES
    if hasattr(DB.ViewType, name)
)


def is_supported_view(view):
    if not is_valid_elem(view) or view.IsTemplate:
        return False
    return view.ViewType not in UNSUPPORTED_VIEW_TYPES


def load_config():
    default_cfg = {
        "mode": "update",
        "update_mode": "replace",
        "template_path": "",
        "last_family_name": "Custom_Detail_Item",
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with codecs.open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    default_cfg.update(data)
        except Exception:
            pass
    return default_cfg


def save_config(cfg):
    try:
        with codecs.open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def auto_find_detail_item_template():
    """Tự động tìm file template Detail Item (.rft) có sẵn trên máy tính."""
    search_roots = []
    try:
        fam_tpl_path = app.FamilyTemplatePath
        if fam_tpl_path and os.path.isdir(fam_tpl_path):
            search_roots.append((fam_tpl_path, True))
    except Exception:
        pass

    ver = "2024"
    try:
        ver = app.VersionNumber
    except Exception:
        pass

    program_data = os.environ.get("ProgramData", r"C:\ProgramData")
    default_rvt_root = os.path.join(
        program_data, "Autodesk", "RVT {}".format(ver), "Family Templates"
    )
    if os.path.isdir(default_rvt_root):
        search_roots.append((default_rvt_root, False))

    is_japanese = False
    try:
        is_japanese = app.Language == DB.LanguageType.Japanese
    except Exception:
        is_japanese = False

    exclude_keywords = (
        "line based",
        "line-based",
        "linebased",
        "線ベース",
        "break",
        "repeating",
        "profile",
        "tag",
        "annotation",
        "titleblock",
        "generic",
        "component",
        "pattern",
    )

    candidates = []
    seen_paths = set()

    for root_dir, is_app_default in search_roots:
        for dirpath, _dirnames, filenames in os.walk(root_dir):
            for fname in filenames:
                if not fname.lower().endswith(".rft"):
                    continue
                full_path = os.path.join(dirpath, fname)
                norm_path = os.path.normcase(os.path.normpath(full_path))
                if norm_path in seen_paths:
                    continue
                seen_paths.add(norm_path)

                low_name = fname.lower()
                if any(ex in low_name for ex in exclude_keywords):
                    continue

                score = 0
                if low_name == "metric detail item.rft":
                    score = 100
                    if not is_japanese:
                        score += 20
                elif low_name in (
                    "詳細項目(メートル単位).rft",
                    "詳細項目（メートル単位）.rft",
                    "詳細項目.rft",
                ):
                    score = 100
                    if is_japanese:
                        score += 25
                elif low_name == "detail item.rft":
                    score = 80
                elif ("detail item" in low_name) or ("詳細項目" in low_name):
                    score = 60
                    if "metric" in low_name or "メートル" in low_name:
                        score += 15
                else:
                    continue

                if is_app_default:
                    score += 15

                low_dir = dirpath.lower()
                if is_japanese and ("japanese" in low_dir or "jpn" in low_dir):
                    score += 15
                elif (not is_japanese) and (
                    "english" in low_dir and "imperial" not in low_dir
                ):
                    score += 10

                candidates.append((score, full_path))

    if not candidates:
        return ""

    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def resolve_template_path(cfg, force_pick=False):
    if not force_pick:
        saved_path = cfg.get("template_path", "")
        if saved_path and os.path.exists(saved_path):
            return saved_path

        auto_path = auto_find_detail_item_template()
        if auto_path and os.path.exists(auto_path):
            cfg["template_path"] = auto_path
            save_config(cfg)
            return auto_path

    if not force_pick:
        forms.alert(
            "Không tìm thấy tự động file template Detail Item (.rft) trên máy.\n"
            "Vui lòng chọn thủ công file Metric Detail Item.rft (hoặc 詳細項目.rft).",
            title="Chọn Template Family",
        )

    picked = forms.pick_file(
        file_ext="rft", title="Chọn file template Detail Item (.rft)"
    )
    if picked and os.path.exists(picked):
        cfg["template_path"] = picked
        save_config(cfg)
        return picked
    return ""


def is_detail_item_instance(elem):
    if isinstance(elem, DB.FamilyInstance) and elem.Category is not None:
        try:
            return (
                elem.Category.BuiltInCategory
                == DB.BuiltInCategory.OST_DetailComponents
            )
        except Exception:
            return False
    return False


def is_selectable_source_element(elem):
    if not is_valid_elem(elem):
        return False
    if isinstance(elem, (DB.DetailCurve, DB.FilledRegion)):
        return True
    if is_detail_item_instance(elem):
        return True
    return False


class DetailElementFilter(UI.Selection.ISelectionFilter):
    def AllowElement(self, elem):
        return is_selectable_source_element(elem)

    def AllowReference(self, reference, position):
        return False


class DetailItemInstanceFilter(UI.Selection.ISelectionFilter):
    def AllowElement(self, elem):
        return is_detail_item_instance(elem)

    def AllowReference(self, reference, position):
        return False


class FamilyLoadOptions(DB.IFamilyLoadOptions):
    def OnFamilyFound(self, familyInUse, overwriteParameterValues):
        overwriteParameterValues.Value = True
        return True

    def OnSharedFamilyFound(
        self, sharedFamily, familyInUse, source, overwriteParameterValues
    ):
        source.Value = DB.FamilySource.Family
        overwriteParameterValues.Value = True
        return True


class IgnoreFailuresPreprocessor(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        return DB.FailureProcessingResult.Continue


class UseDestinationTypesHandler(DB.IDuplicateTypeNamesHandler):
    def OnDuplicateTypeNamesFound(self, args):
        return DB.DuplicateTypeAction.UseDestinationTypes


def is_valid_elem(el):
    return el is not None and getattr(el, "IsValidObject", True)


def get_elem_name(el):
    """Đọc tên Element/ElementType an toàn trên IronPython (tránh lỗi ElementType.Name write-only)."""
    if not is_valid_elem(el):
        return ""
    try:
        val = DB.Element.Name.GetValue(el)
        if val:
            return val
    except Exception:
        pass
    try:
        val = DB.Element.Name.__get__(el)
        if val:
            return val
    except Exception:
        pass
    for bip in (
        DB.BuiltInParameter.ALL_MODEL_TYPE_NAME,
        DB.BuiltInParameter.SYMBOL_NAME_PARAM,
    ):
        try:
            p = el.get_Parameter(bip)
            if p is not None:
                val = p.AsString()
                if val:
                    return val
        except Exception:
            pass
    try:
        val = el.Name
        if val:
            return val
    except Exception:
        pass
    return ""


def get_solid_fill_pattern_id(target_doc):
    collector = DB.FilteredElementCollector(target_doc).OfClass(
        DB.FillPatternElement
    )
    for fpe in collector:
        try:
            fp = fpe.GetFillPattern()
            if fp is not None and fp.IsSolidFill:
                return fpe.Id
        except Exception:
            continue
    return DB.ElementId.InvalidElementId


def set_green_override(view, elem_ids):
    old_overrides = []
    green = DB.Color(0, 255, 0)

    ogs_line = DB.OverrideGraphicSettings()
    ogs_line.SetProjectionLineColor(green)
    ogs_line.SetProjectionLineWeight(5)

    ogs_region = DB.OverrideGraphicSettings()
    ogs_region.SetProjectionLineColor(green)
    ogs_region.SetProjectionLineWeight(5)
    solid_id = get_solid_fill_pattern_id(doc)
    if solid_id != DB.ElementId.InvalidElementId:
        ogs_region.SetSurfaceForegroundPatternId(solid_id)
        ogs_region.SetSurfaceForegroundPatternColor(green)

    t = DB.Transaction(doc, "Highlight Detail Elements")
    t.Start()
    try:
        for eid in elem_ids:
            el = doc.GetElement(eid)
            if not is_valid_elem(el):
                continue
            old_overrides.append((eid, view.GetElementOverrides(eid)))
            if isinstance(el, (DB.FilledRegion, DB.FamilyInstance)):
                view.SetElementOverrides(eid, ogs_region)
            else:
                view.SetElementOverrides(eid, ogs_line)
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
    return old_overrides


def restore_overrides(view, old_overrides):
    if not old_overrides or not doc.IsValidObject or doc.IsModifiable:
        return
    if not is_valid_elem(view):
        return
    t = DB.Transaction(doc, "Restore Detail Element Overrides")
    t.Start()
    try:
        for eid, ogs in old_overrides:
            el = doc.GetElement(eid)
            if is_valid_elem(el):
                view.SetElementOverrides(eid, ogs)
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()


def ensure_view_workplane(view, elem_ids=None):
    if not is_valid_elem(view):
        return
    if view.ViewType not in (
        DB.ViewType.Section,
        DB.ViewType.Elevation,
        DB.ViewType.Detail,
        DB.ViewType.ThreeD,
    ):
        return
    try:
        if view.SketchPlane is not None:
            return
    except Exception:
        return

    t = DB.Transaction(doc, "Set Active View Work Plane")
    t.Start()
    try:
        if view.ViewType == DB.ViewType.ThreeD:
            plane = DB.Plane.CreateByNormalAndOrigin(
                DB.XYZ.BasisZ, DB.XYZ.Zero
            )
            view.SketchPlane = DB.SketchPlane.Create(doc, plane)
        else:
            plane = DB.Plane.CreateByNormalAndOrigin(
                view.ViewDirection, view.Origin
            )
            view.SketchPlane = DB.SketchPlane.Create(doc, plane)
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()


def compute_projection_axes(view, elem_ids=None):
    """Xác định cặp trục (x_axis, y_axis) để chiếu đối tượng sang mặt phẳng XY của Family."""
    return view.RightDirection, view.UpDirection


def sanitize_subcategory_name(name):
    cleaned = name.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    cleaned = INVALID_NAME_CHARS_RE.sub("_", cleaned).strip()
    return cleaned


def copy_line_pattern_to_family(fam_doc, proj_pattern_id):
    if (
        proj_pattern_id is None
        or proj_pattern_id == DB.ElementId.InvalidElementId
    ):
        return DB.ElementId.InvalidElementId

    solid_id = DB.LinePatternElement.GetSolidPatternId()
    if proj_pattern_id == solid_id:
        return solid_id

    try:
        proj_lp = DB.LinePatternElement.GetLinePattern(doc, proj_pattern_id)
        if proj_lp is None:
            return DB.ElementId.InvalidElementId

        existing_lpe = DB.LinePatternElement.GetLinePatternElementByName(
            fam_doc, proj_lp.Name
        )
        if is_valid_elem(existing_lpe):
            return existing_lpe.Id

        new_lpe = DB.LinePatternElement.Create(fam_doc, proj_lp)
        return new_lpe.Id
    except Exception:
        return DB.ElementId.InvalidElementId


def get_family_invisible_line_style_id(fam_doc):
    # 1. Uu tien lay tu danh sach LineStyle hop le cua FilledRegion/MaskingRegion trong Family
    try:
        valid_ids = DB.FilledRegion.GetValidLineStyleIdsForFilledRegion(fam_doc)
        if valid_ids:
            fallback_name_id = DB.ElementId.InvalidElementId
            for lid in valid_ids:
                gs = fam_doc.GetElement(lid)
                if not is_valid_elem(gs):
                    continue
                cat = getattr(gs, "GraphicsStyleCategory", None)
                if cat is not None:
                    try:
                        if (
                            cat.BuiltInCategory
                            == DB.BuiltInCategory.OST_InvisibleLines
                        ):
                            return gs.Id
                    except Exception:
                        pass
                gname = getattr(gs, "Name", "") or ""
                if "invisible" in gname.lower() or "非表示" in gname:
                    fallback_name_id = gs.Id
            if fallback_name_id != DB.ElementId.InvalidElementId:
                return fallback_name_id
    except Exception:
        pass

    # 2. Quet truc tiep tat ca GraphicsStyle trong Family
    try:
        fallback_name_id = DB.ElementId.InvalidElementId
        for gs in (
            DB.FilteredElementCollector(fam_doc)
            .OfClass(DB.GraphicsStyle)
            .ToElements()
        ):
            if not is_valid_elem(gs):
                continue
            if gs.GraphicsStyleType != DB.GraphicsStyleType.Projection:
                continue
            cat = getattr(gs, "GraphicsStyleCategory", None)
            if cat is not None:
                try:
                    if (
                        cat.BuiltInCategory
                        == DB.BuiltInCategory.OST_InvisibleLines
                    ):
                        return gs.Id
                except Exception:
                    pass
            gname = getattr(gs, "Name", "") or ""
            if "invisible" in gname.lower() or "非表示" in gname:
                fallback_name_id = gs.Id
        if fallback_name_id != DB.ElementId.InvalidElementId:
            return fallback_name_id
    except Exception:
        pass

    # 3. Kiem tra SubCategories cua OST_Lines
    try:
        lines_cat = fam_doc.Settings.Categories.get_Item(
            DB.BuiltInCategory.OST_Lines
        )
        if lines_cat is not None:
            for sub in lines_cat.SubCategories:
                try:
                    if (
                        sub.BuiltInCategory
                        == DB.BuiltInCategory.OST_InvisibleLines
                    ):
                        gs = sub.GetGraphicsStyle(
                            DB.GraphicsStyleType.Projection
                        )
                        if is_valid_elem(gs):
                            return gs.Id
                except Exception:
                    pass
                if "invisible" in sub.Name.lower() or "非表示" in sub.Name:
                    gs = sub.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
                    if is_valid_elem(gs):
                        return gs.Id
    except Exception:
        pass

    return DB.ElementId.InvalidElementId


def extract_line_style_info(graphics_style):
    """Trích xuất thông tin thuần của LineStyle trong Project để không giữ object sống."""
    if not is_valid_elem(graphics_style):
        return None

    info = {
        "name": "",
        "is_invisible": False,
        "color": None,
        "weight": None,
        "pattern_id": DB.ElementId.InvalidElementId,
    }

    try:
        info["name"] = graphics_style.Name or ""
    except Exception:
        pass

    cat = None
    try:
        cat = graphics_style.GraphicsStyleCategory
    except Exception:
        cat = None

    if cat is not None:
        try:
            if cat.BuiltInCategory == DB.BuiltInCategory.OST_InvisibleLines:
                info["is_invisible"] = True
        except Exception:
            pass
        try:
            cname = cat.Name or ""
            if "invisible" in cname.lower() or "非表示" in cname:
                info["is_invisible"] = True
        except Exception:
            pass
        try:
            col = cat.LineColor
            if col is not None and col.IsValid:
                info["color"] = DB.Color(col.Red, col.Green, col.Blue)
        except Exception:
            pass
        try:
            lw = cat.GetLineWeight(DB.GraphicsStyleType.Projection)
            if lw is not None and lw > 0:
                info["weight"] = int(lw)
        except Exception:
            pass
        try:
            pid = cat.GetLinePatternId(DB.GraphicsStyleType.Projection)
            if pid is not None:
                info["pattern_id"] = pid
        except Exception:
            pass

    if not info["is_invisible"] and info["name"]:
        if "invisible" in info["name"].lower() or "非表示" in info["name"]:
            info["is_invisible"] = True

    return info


def get_or_create_subcategory_id(fam_doc, ls_info, style_id_cache):
    """Trả về ElementId của GraphicsStyle tương ứng trong fam_doc (cache theo ElementId)."""
    if not ls_info:
        return DB.ElementId.InvalidElementId

    if ls_info.get("is_invisible"):
        if "__INVISIBLE__" not in style_id_cache:
            style_id_cache["__INVISIBLE__"] = (
                get_family_invisible_line_style_id(fam_doc)
            )
        return style_id_cache["__INVISIBLE__"]

    line_style_name = ls_info.get("name", "")
    if not line_style_name:
        return DB.ElementId.InvalidElementId

    if line_style_name in style_id_cache:
        return style_id_cache[line_style_name]

    cat_detail = fam_doc.Settings.Categories.get_Item(
        DB.BuiltInCategory.OST_DetailComponents
    )
    if cat_detail is None:
        style_id_cache[line_style_name] = DB.ElementId.InvalidElementId
        return DB.ElementId.InvalidElementId

    for sub in cat_detail.SubCategories:
        if sub.Name == line_style_name:
            gs = sub.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
            gid = gs.Id if is_valid_elem(gs) else DB.ElementId.InvalidElementId
            style_id_cache[line_style_name] = gid
            return gid

    safe_name = sanitize_subcategory_name(line_style_name)
    if not safe_name:
        style_id_cache[line_style_name] = DB.ElementId.InvalidElementId
        return DB.ElementId.InvalidElementId

    for sub in cat_detail.SubCategories:
        if sub.Name == safe_name:
            gs = sub.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
            gid = gs.Id if is_valid_elem(gs) else DB.ElementId.InvalidElementId
            style_id_cache[line_style_name] = gid
            return gid

    try:
        new_sub = fam_doc.Settings.Categories.NewSubcategory(
            cat_detail, safe_name
        )
        col = ls_info.get("color")
        if col is not None and col.IsValid:
            new_sub.LineColor = col

        lw = ls_info.get("weight")
        if lw is not None and lw > 0:
            new_sub.SetLineWeight(lw, DB.GraphicsStyleType.Projection)

        fam_pat_id = copy_line_pattern_to_family(
            fam_doc, ls_info.get("pattern_id")
        )
        if fam_pat_id != DB.ElementId.InvalidElementId:
            new_sub.SetLinePatternId(
                fam_pat_id, DB.GraphicsStyleType.Projection
            )

        gs = new_sub.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
        gid = gs.Id if is_valid_elem(gs) else DB.ElementId.InvalidElementId
        style_id_cache[line_style_name] = gid
        return gid
    except Exception:
        style_id_cache[line_style_name] = DB.ElementId.InvalidElementId
        return DB.ElementId.InvalidElementId


def copy_fill_pattern_to_family(fam_doc, proj_pat_id):
    if proj_pat_id is None or proj_pat_id == DB.ElementId.InvalidElementId:
        return DB.ElementId.InvalidElementId

    proj_fpe = doc.GetElement(proj_pat_id)
    if not is_valid_elem(proj_fpe) or not isinstance(
        proj_fpe, DB.FillPatternElement
    ):
        return DB.ElementId.InvalidElementId

    proj_fp = proj_fpe.GetFillPattern()
    if proj_fp is None:
        return DB.ElementId.InvalidElementId

    if proj_fp.IsSolidFill:
        return get_solid_fill_pattern_id(fam_doc)

    try:
        existing = DB.FillPatternElement.GetFillPatternElementByName(
            fam_doc, proj_fp.Target, proj_fp.Name
        )
        if is_valid_elem(existing):
            return existing.Id
    except Exception:
        pass

    st = DB.SubTransaction(fam_doc)
    st.Start()
    try:
        new_fpe = DB.FillPatternElement.Create(fam_doc, proj_fp)
        st.Commit()
        return new_fpe.Id
    except Exception:
        if st.HasStarted():
            st.RollBack()

    # Fallback: chuyển sang Drafting pattern nếu Family không nhận Model pattern
    st2 = DB.SubTransaction(fam_doc)
    st2.Start()
    try:
        drafting_fp = DB.FillPattern(
            proj_fp.Name,
            DB.FillPatternTarget.Drafting,
            proj_fp.HostOrientation,
        )
        drafting_fp.SetFillGrids(proj_fp.GetFillGrids())
        existing_d = DB.FillPatternElement.GetFillPatternElementByName(
            fam_doc, DB.FillPatternTarget.Drafting, drafting_fp.Name
        )
        if is_valid_elem(existing_d):
            st2.RollBack()
            return existing_d.Id
        new_fpe = DB.FillPatternElement.Create(fam_doc, drafting_fp)
        st2.Commit()
        return new_fpe.Id
    except Exception:
        if st2.HasStarted():
            st2.RollBack()
        return DB.ElementId.InvalidElementId


def copy_filled_region_type_from_project(fam_doc, proj_fr_type):
    """Sao chép trực tiếp FilledRegionType từ Project sang Family (dùng khi Family chưa có type)."""
    if not is_valid_elem(proj_fr_type):
        return DB.ElementId.InvalidElementId

    st = DB.SubTransaction(fam_doc)
    st.Start()
    try:
        ids = List[DB.ElementId]()
        ids.Add(proj_fr_type.Id)
        cp_opts = DB.CopyPasteOptions()
        cp_opts.SetDuplicateTypeNamesHandler(UseDestinationTypesHandler())
        copied_ids = DB.ElementTransformUtils.CopyElements(
            doc, ids, fam_doc, DB.Transform.Identity, cp_opts
        )
        if copied_ids and copied_ids.Count > 0:
            new_id = list(copied_ids)[0]
            el = fam_doc.GetElement(new_id)
            if is_valid_elem(el) and isinstance(el, DB.FilledRegionType):
                st.Commit()
                return el.Id
        st.RollBack()
    except Exception:
        if st.HasStarted():
            st.RollBack()

    # Kiểm tra lại theo tên phòng trường hợp CopyElements đã map sang type đích
    proj_type_name = get_elem_name(proj_fr_type)
    if proj_type_name:
        try:
            for ft in (
                DB.FilteredElementCollector(fam_doc)
                .OfClass(DB.FilledRegionType)
                .ToElements()
            ):
                if is_valid_elem(ft) and get_elem_name(ft) == proj_type_name:
                    return ft.Id
        except Exception:
            pass

    return DB.ElementId.InvalidElementId


def get_or_create_filled_region_type_id(fam_doc, proj_fr_type, fr_type_cache):
    if not is_valid_elem(proj_fr_type):
        return DB.ElementId.InvalidElementId

    type_name = get_elem_name(proj_fr_type) or "FilledRegion_{}".format(
        proj_fr_type.Id.Value
    )
    if type_name in fr_type_cache:
        return fr_type_cache[type_name]

    existing_types = list(
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FilledRegionType)
        .ToElements()
    )

    target_type = None
    for ft in existing_types:
        if is_valid_elem(ft) and get_elem_name(ft) == type_name:
            target_type = ft
            break

    # Ưu tiên 1: Copy trực tiếp FilledRegionType từ Project (hoạt động cả khi Family không có sẵn FilledRegionType nào)
    if target_type is None:
        copied_id = copy_filled_region_type_from_project(fam_doc, proj_fr_type)
        if copied_id != DB.ElementId.InvalidElementId:
            target_type = fam_doc.GetElement(copied_id)

    # Ưu tiên 2: Duplicate từ FilledRegionType có sẵn trong Family
    if target_type is None and existing_types:
        safe_type_name = sanitize_subcategory_name(type_name) or "Filled_Region_Auto"
        st_dup = DB.SubTransaction(fam_doc)
        st_dup.Start()
        try:
            target_type = existing_types[0].Duplicate(safe_type_name)
            st_dup.Commit()
        except Exception:
            if st_dup.HasStarted():
                st_dup.RollBack()
            target_type = existing_types[0]

    if not is_valid_elem(target_type):
        return DB.ElementId.InvalidElementId

    try:
        fg_pat_id = copy_fill_pattern_to_family(
            fam_doc, proj_fr_type.ForegroundPatternId
        )
        target_type.ForegroundPatternId = fg_pat_id
    except Exception:
        pass

    try:
        fg_col = proj_fr_type.ForegroundPatternColor
        if fg_col is not None and fg_col.IsValid:
            target_type.ForegroundPatternColor = DB.Color(
                fg_col.Red, fg_col.Green, fg_col.Blue
            )
    except Exception:
        pass

    try:
        bg_pat_id = copy_fill_pattern_to_family(
            fam_doc, proj_fr_type.BackgroundPatternId
        )
        target_type.BackgroundPatternId = bg_pat_id
    except Exception:
        pass

    try:
        bg_col = proj_fr_type.BackgroundPatternColor
        if bg_col is not None and bg_col.IsValid:
            target_type.BackgroundPatternColor = DB.Color(
                bg_col.Red, bg_col.Green, bg_col.Blue
            )
    except Exception:
        pass

    try:
        target_type.IsMasking = proj_fr_type.IsMasking
    except Exception:
        pass

    try:
        target_type.LineWeight = proj_fr_type.LineWeight
    except Exception:
        pass

    try:
        fam_doc.Regenerate()
    except Exception:
        pass

    fr_type_cache[type_name] = target_type.Id
    return target_type.Id


def get_or_create_masking_fallback_type_id(fam_doc, fr_type_cache):
    cache_key = "__MASKING_FALLBACK__"
    if cache_key in fr_type_cache:
        return fr_type_cache[cache_key]

    existing_types = list(
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FilledRegionType)
        .ToElements()
    )
    if not existing_types:
        # Thử copy 1 FilledRegionType bất kỳ từ Project để làm gốc Duplicate
        proj_any = (
            DB.FilteredElementCollector(doc)
            .OfClass(DB.FilledRegionType)
            .FirstElement()
        )
        if is_valid_elem(proj_any):
            cid = copy_filled_region_type_from_project(fam_doc, proj_any)
            if cid != DB.ElementId.InvalidElementId:
                el = fam_doc.GetElement(cid)
                if is_valid_elem(el):
                    existing_types = [el]

    if not existing_types:
        return DB.ElementId.InvalidElementId

    mask_name = "Masking_Region_Auto"
    target_type = None
    for ft in existing_types:
        if is_valid_elem(ft) and get_elem_name(ft) == mask_name:
            target_type = ft
            break

    if target_type is None:
        st_dup = DB.SubTransaction(fam_doc)
        st_dup.Start()
        try:
            target_type = existing_types[0].Duplicate(mask_name)
            st_dup.Commit()
        except Exception:
            if st_dup.HasStarted():
                st_dup.RollBack()
            target_type = existing_types[0]

    if not is_valid_elem(target_type):
        return DB.ElementId.InvalidElementId

    try:
        target_type.ForegroundPatternId = DB.ElementId.InvalidElementId
    except Exception:
        pass
    try:
        target_type.BackgroundPatternId = DB.ElementId.InvalidElementId
    except Exception:
        pass
    try:
        target_type.IsMasking = True
    except Exception:
        pass

    try:
        fam_doc.Regenerate()
    except Exception:
        pass

    fr_type_cache[cache_key] = target_type.Id
    return target_type.Id


def get_or_create_family_xy_sketch_plane(fam_doc, ref_view):
    try:
        sp = ref_view.SketchPlane
        if is_valid_elem(sp):
            n = sp.GetPlane().Normal
            if abs(abs(n.Z) - 1.0) < 1e-6:
                return sp
    except Exception:
        pass

    for sp in (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.SketchPlane)
        .ToElements()
    ):
        if not is_valid_elem(sp):
            continue
        try:
            p = sp.GetPlane()
            if abs(p.Origin.Z) < 1e-6 and abs(abs(p.Normal.Z) - 1.0) < 1e-6:
                return sp
        except Exception:
            continue

    plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, DB.XYZ.Zero)
    return DB.SketchPlane.Create(fam_doc, plane)


def ensure_family_has_filled_region_type(fam_doc, ref_view, region_payloads):
    """Đảm bảo fam_doc có ít nhất 1 FilledRegionType (mồi qua CopyElements View-to-View nếu Family trống)."""
    need_fr = any(not rp["is_masking"] for rp in region_payloads)
    if not need_fr:
        return

    existing_first = (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FilledRegionType)
        .FirstElement()
    )
    if is_valid_elem(existing_first):
        return

    sample_rp = None
    for rp in region_payloads:
        if not rp["is_masking"]:
            sample_rp = rp
            break
    if sample_rp is None:
        return

    cp_opts = DB.CopyPasteOptions()
    cp_opts.SetDuplicateTypeNamesHandler(UseDestinationTypesHandler())

    # Cách 1: Copy trực tiếp FilledRegion gốc từ active_view sang ref_view (nếu 2 view song song)
    sample_reg_id = sample_rp.get("region_id", DB.ElementId.InvalidElementId)
    if (
        sample_reg_id != DB.ElementId.InvalidElementId
        and is_valid_elem(active_view)
    ):
        t_boot1 = DB.Transaction(fam_doc, "Bootstrap FilledRegionType Direct")
        t_boot1.Start()
        try:
            src_ids = List[DB.ElementId]()
            src_ids.Add(sample_reg_id)
            copied_ids = DB.ElementTransformUtils.CopyElements(
                active_view, src_ids, ref_view, DB.Transform.Identity, cp_opts
            )
            if copied_ids and copied_ids.Count > 0:
                for cid in copied_ids:
                    cel = fam_doc.GetElement(cid)
                    if is_valid_elem(cel) and isinstance(cel, DB.FilledRegion):
                        fam_doc.Delete(cid)
                t_boot1.Commit()
                if is_valid_elem(
                    DB.FilteredElementCollector(fam_doc)
                    .OfClass(DB.FilledRegionType)
                    .FirstElement()
                ):
                    return
            else:
                t_boot1.RollBack()
        except Exception:
            if t_boot1.HasStarted():
                t_boot1.RollBack()

    # Cách 2: Khi active_view là Section/Elevation (không song song Ref. Level),
    # tạo tạm 1 FilledRegion mồi trên DraftingView tạm của Project, copy sang Family rồi RollBack Project.
    sample_type_id = sample_rp.get("type_id", DB.ElementId.InvalidElementId)
    if sample_type_id == DB.ElementId.InvalidElementId or doc.IsModifiable:
        return

    t_doc_tmp = DB.Transaction(doc, "Temp Bootstrap FilledRegion")
    t_doc_tmp.Start()
    try:
        temp_view = None
        for v in DB.FilteredElementCollector(doc).OfClass(DB.ViewDrafting).ToElements():
            if is_valid_elem(v) and not v.IsTemplate:
                temp_view = v
                break

        if temp_view is None:
            for vft in (
                DB.FilteredElementCollector(doc)
                .OfClass(DB.ViewFamilyType)
                .ToElements()
            ):
                if (
                    is_valid_elem(vft)
                    and vft.ViewFamily == DB.ViewFamily.Drafting
                ):
                    temp_view = DB.ViewDrafting.Create(doc, vft.Id)
                    break

        if temp_view is None:
            for vp in (
                DB.FilteredElementCollector(doc)
                .OfClass(DB.ViewPlan)
                .ToElements()
            ):
                if (
                    is_valid_elem(vp)
                    and not vp.IsTemplate
                    and vp.ViewType
                    in (DB.ViewType.FloorPlan, DB.ViewType.CeilingPlan)
                ):
                    temp_view = vp
                    break

        if is_valid_elem(temp_view):
            p0 = DB.XYZ(0.0, 0.0, 0.0)
            p1 = DB.XYZ(1.0, 0.0, 0.0)
            p2 = DB.XYZ(1.0, 1.0, 0.0)
            p3 = DB.XYZ(0.0, 1.0, 0.0)
            sq_loop = DB.CurveLoop()
            sq_loop.Append(DB.Line.CreateBound(p0, p1))
            sq_loop.Append(DB.Line.CreateBound(p1, p2))
            sq_loop.Append(DB.Line.CreateBound(p2, p3))
            sq_loop.Append(DB.Line.CreateBound(p3, p0))
            sq_loops = List[DB.CurveLoop]()
            sq_loops.Add(sq_loop)

            temp_fr = DB.FilledRegion.Create(
                doc, sample_type_id, temp_view.Id, sq_loops
            )
            doc.Regenerate()

            if is_valid_elem(temp_fr):
                t_boot2 = DB.Transaction(
                    fam_doc, "Bootstrap FilledRegionType From Temp"
                )
                t_boot2.Start()
                try:
                    src_ids = List[DB.ElementId]()
                    src_ids.Add(temp_fr.Id)
                    copied_ids = DB.ElementTransformUtils.CopyElements(
                        temp_view,
                        src_ids,
                        ref_view,
                        DB.Transform.Identity,
                        cp_opts,
                    )
                    if copied_ids and copied_ids.Count > 0:
                        for cid in copied_ids:
                            cel = fam_doc.GetElement(cid)
                            if is_valid_elem(cel) and isinstance(
                                cel, DB.FilledRegion
                            ):
                                fam_doc.Delete(cid)
                        t_boot2.Commit()
                    else:
                        t_boot2.RollBack()
                except Exception:
                    if t_boot2.HasStarted():
                        t_boot2.RollBack()
    except Exception:
        pass
    finally:
        if t_doc_tmp.HasStarted():
            t_doc_tmp.RollBack()


def get_family_ref_view(fam_doc):
    collector = DB.FilteredElementCollector(fam_doc).OfClass(DB.View)
    fallback = None
    for v in collector:
        if not is_valid_elem(v) or v.IsTemplate:
            continue
        if v.ViewType == DB.ViewType.FloorPlan:
            return v
        if fallback is None and v.ViewType in (
            DB.ViewType.DraftingView,
            DB.ViewType.CeilingPlan,
            DB.ViewType.Detail,
        ):
            fallback = v
    return fallback


def build_view_transform(origin_xyz, x_axis, y_axis):
    x_dir = x_axis.Normalize()
    y_dir = y_axis.Normalize()
    z_dir = x_dir.CrossProduct(y_dir).Normalize()
    tr = DB.Transform.Identity
    tr.Origin = origin_xyz
    tr.BasisX = x_dir
    tr.BasisY = y_dir
    tr.BasisZ = z_dir
    return tr


def project_point_to_xy(inv_tr, pt):
    p = inv_tr.OfPoint(pt)
    return DB.XYZ(p.X, p.Y, 0.0)


def project_vector_to_xy(inv_tr, vec):
    v = inv_tr.OfVector(vec)
    return DB.XYZ(v.X, v.Y, 0.0)


def flatten_curve_to_family_xy(curve, inv_tr, short_tol, split_closed=False):
    if isinstance(curve, DB.Line):
        p0 = project_point_to_xy(inv_tr, curve.GetEndPoint(0))
        p1 = project_point_to_xy(inv_tr, curve.GetEndPoint(1))
        if p0.DistanceTo(p1) < short_tol:
            return []
        return [DB.Line.CreateBound(p0, p1)]

    if isinstance(curve, DB.Arc):
        if not curve.IsBound:
            center = project_point_to_xy(inv_tr, curve.Center)
            radius = curve.Radius
            if radius < short_tol:
                return []
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, center)
            if split_closed:
                return [
                    DB.Arc.Create(plane, radius, 0.0, math.pi),
                    DB.Arc.Create(plane, radius, math.pi, 2.0 * math.pi),
                ]
            return [DB.Arc.Create(plane, radius, 0.0, 2.0 * math.pi)]

        p0 = project_point_to_xy(inv_tr, curve.GetEndPoint(0))
        p1 = project_point_to_xy(inv_tr, curve.GetEndPoint(1))
        pm = project_point_to_xy(inv_tr, curve.Evaluate(0.5, True))
        if p0.DistanceTo(pm) < short_tol or pm.DistanceTo(p1) < short_tol:
            return []
        if p0.DistanceTo(p1) < short_tol:
            center = project_point_to_xy(inv_tr, curve.Center)
            radius = curve.Radius
            if radius < short_tol:
                return []
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, center)
            if split_closed:
                return [
                    DB.Arc.Create(plane, radius, 0.0, math.pi),
                    DB.Arc.Create(plane, radius, math.pi, 2.0 * math.pi),
                ]
            return [DB.Arc.Create(plane, radius, 0.0, 2.0 * math.pi)]
        try:
            return [DB.Arc.Create(p0, p1, pm)]
        except Exception:
            if p0.DistanceTo(p1) >= short_tol:
                return [DB.Line.CreateBound(p0, p1)]
            return []

    if isinstance(curve, DB.Ellipse):
        center = project_point_to_xy(inv_tr, curve.Center)
        ex = project_vector_to_xy(inv_tr, curve.XDirection)
        ey = project_vector_to_xy(inv_tr, curve.YDirection)
        if ex.GetLength() < 1e-9 or ey.GetLength() < 1e-9:
            return []
        ex_n = ex.Normalize()
        ey_n = DB.XYZ(-ex_n.Y, ex_n.X, 0.0)
        cross_z = ex.X * ey.Y - ex.Y * ey.X

        if not curve.IsBound:
            if split_closed:
                return [
                    DB.Ellipse.CreateCurve(
                        center, curve.RadiusX, curve.RadiusY, ex_n, ey_n, 0.0, math.pi
                    ),
                    DB.Ellipse.CreateCurve(
                        center, curve.RadiusX, curve.RadiusY, ex_n, ey_n, math.pi, 2.0 * math.pi
                    ),
                ]
            return [
                DB.Ellipse.CreateCurve(
                    center, curve.RadiusX, curve.RadiusY, ex_n, ey_n, 0.0, 2.0 * math.pi
                )
            ]

        if cross_z >= 0.0:
            start_p = curve.GetEndParameter(0)
            end_p = curve.GetEndParameter(1)
            el_curve = DB.Ellipse.CreateCurve(
                center, curve.RadiusX, curve.RadiusY, ex_n, ey_n, start_p, end_p
            )
            return [el_curve]
        else:
            start_p = -curve.GetEndParameter(1)
            end_p = -curve.GetEndParameter(0)
            el_curve = DB.Ellipse.CreateCurve(
                center, curve.RadiusX, curve.RadiusY, ex_n, ey_n, start_p, end_p
            )
            try:
                return [el_curve.CreateReversed()]
            except Exception:
                return [el_curve]

    if isinstance(curve, DB.NurbSpline):
        ctrl_pts = List[DB.XYZ]()
        for pt in curve.CtrlPoints:
            ctrl_pts.Add(project_point_to_xy(inv_tr, pt))

        knots = List[float]()
        for k in curve.Knots:
            knots.Add(float(k))

        weights = List[float]()
        for w in curve.Weights:
            weights.Add(float(w))

        try:
            if weights.Count == ctrl_pts.Count:
                return [
                    DB.NurbSpline.CreateCurve(
                        curve.Degree, knots, ctrl_pts, weights
                    )
                ]
            return [DB.NurbSpline.CreateCurve(curve.Degree, knots, ctrl_pts)]
        except Exception:
            pass

    if isinstance(curve, DB.HermiteSpline):
        pts = List[DB.XYZ]()
        for pt in curve.ControlPoints:
            pts.Add(project_point_to_xy(inv_tr, pt))
        try:
            if (
                not curve.IsPeriodic
                and curve.Tangents is not None
                and curve.Tangents.Count >= 2
            ):
                t_start = project_vector_to_xy(inv_tr, curve.Tangents[0])
                t_end = project_vector_to_xy(
                    inv_tr, curve.Tangents[curve.Tangents.Count - 1]
                )
                if t_start.GetLength() > 1e-9 and t_end.GetLength() > 1e-9:
                    h_tangents = DB.HermiteSplineTangents()
                    h_tangents.StartTangent = t_start
                    h_tangents.EndTangent = t_end
                    return [
                        DB.HermiteSpline.Create(
                            pts, curve.IsPeriodic, h_tangents
                        )
                    ]
            return [DB.HermiteSpline.Create(pts, curve.IsPeriodic)]
        except Exception:
            pass

    tess_pts = curve.Tessellate()
    result = []
    if tess_pts and tess_pts.Count >= 2:
        prev_pt = project_point_to_xy(inv_tr, tess_pts[0])
        for i in range(1, tess_pts.Count):
            cur_pt = project_point_to_xy(inv_tr, tess_pts[i])
            if prev_pt.DistanceTo(cur_pt) >= short_tol:
                result.append(DB.Line.CreateBound(prev_pt, cur_pt))
                prev_pt = cur_pt
    return result


def _try_build_curve_loop(curves, short_tol):
    if not curves:
        return None
    for flip_first in (False, True):
        first_c = curves[0]
        if flip_first:
            try:
                first_c = first_c.CreateReversed()
            except Exception:
                continue
        ordered = [first_c]
        ok = True
        for idx in range(1, len(curves)):
            prev_end = ordered[-1].GetEndPoint(1)
            cur = curves[idx]
            d0 = prev_end.DistanceTo(cur.GetEndPoint(0))
            d1 = prev_end.DistanceTo(cur.GetEndPoint(1))
            if d1 < d0:
                try:
                    cur = cur.CreateReversed()
                except Exception:
                    ok = False
                    break
            # Khép kín sai số số học cực nhỏ giữa các đoạn thẳng nối tiếp
            if isinstance(cur, DB.Line):
                c0 = cur.GetEndPoint(0)
                c1 = cur.GetEndPoint(1)
                if 0.0 < prev_end.DistanceTo(c0) < 1e-4:
                    if prev_end.DistanceTo(c1) >= short_tol:
                        cur = DB.Line.CreateBound(prev_end, c1)
            ordered.append(cur)

        if not ok:
            continue

        # Khép kín điểm cuối của đoạn cuối với điểm đầu của đoạn đầu nếu lệch rất nhỏ
        if len(ordered) >= 2 and isinstance(ordered[-1], DB.Line):
            start_pt = ordered[0].GetEndPoint(0)
            last_s = ordered[-1].GetEndPoint(0)
            last_e = ordered[-1].GetEndPoint(1)
            if 0.0 < start_pt.DistanceTo(last_e) < 1e-4:
                if last_s.DistanceTo(start_pt) >= short_tol:
                    ordered[-1] = DB.Line.CreateBound(last_s, start_pt)

        try:
            loop = DB.CurveLoop()
            for oc in ordered:
                loop.Append(oc)
            if not loop.IsOpen():
                return loop
        except Exception:
            continue
    return None


def build_local_curve_loops(region, inv_tr, short_tol):
    proj_loops = region.GetBoundaries()
    if not proj_loops or proj_loops.Count == 0:
        return None

    local_loops = List[DB.CurveLoop]()
    for p_loop in proj_loops:
        flat_curves = []
        for c in p_loop:
            pieces = flatten_curve_to_family_xy(
                c, inv_tr, short_tol, split_closed=True
            )
            flat_curves.extend(pieces)

        if not flat_curves:
            continue

        new_loop = _try_build_curve_loop(flat_curves, short_tol)
        if new_loop is None:
            return None
        local_loops.Add(new_loop)

    if local_loops.Count == 0:
        return None
    return local_loops


def extract_region_edge_styles(region, inv_tr):
    """Lấy danh sách (midpoint_local_xy, ls_info) của các cạnh viền Filled/Masking Region."""
    edge_styles = []
    seen_curve_ids = set()

    candidate_ids = []
    try:
        dep_ids = region.GetDependentElements(
            DB.ElementClassFilter(DB.CurveElement)
        )
        if dep_ids:
            for did in dep_ids:
                candidate_ids.append(did)
    except Exception:
        pass

    try:
        sketch_ids = region.GetDependentElements(
            DB.ElementClassFilter(DB.Sketch)
        )
        if sketch_ids:
            for sid in sketch_ids:
                sk = doc.GetElement(sid)
                if is_valid_elem(sk):
                    for eid in sk.GetAllElements():
                        candidate_ids.append(eid)
    except Exception:
        pass

    for did in candidate_ids:
        if did.Value in seen_curve_ids:
            continue
        seen_curve_ids.add(did.Value)
        try:
            ce = doc.GetElement(did)
            if not is_valid_elem(ce) or not isinstance(ce, DB.CurveElement):
                continue
            gc = ce.GeometryCurve
            ls_info = extract_line_style_info(ce.LineStyle)
            if gc is None or ls_info is None:
                continue
            mid_3d = gc.Evaluate(0.5, True)
            mid_2d = project_point_to_xy(inv_tr, mid_3d)
            edge_styles.append((mid_2d, ls_info))
        except Exception:
            continue

    return edge_styles


def apply_region_edge_styles_in_tx(
    fam_doc, region_id, edge_styles, style_id_cache, mixed_edge_tasks
):
    if not edge_styles or region_id == DB.ElementId.InvalidElementId:
        return

    mapped = []
    unique_id_vals = set()
    for mid_2d, ls_info in edge_styles:
        fam_gs_id = get_or_create_subcategory_id(
            fam_doc, ls_info, style_id_cache
        )
        if fam_gs_id != DB.ElementId.InvalidElementId:
            mapped.append((mid_2d, fam_gs_id))
            unique_id_vals.add(fam_gs_id.Value)

    if not mapped:
        return

    try:
        fam_doc.Regenerate()
    except Exception:
        pass

    new_region = fam_doc.GetElement(region_id)
    if not is_valid_elem(new_region):
        return

    if len(unique_id_vals) == 1:
        st = DB.SubTransaction(fam_doc)
        st.Start()
        try:
            new_region.SetLineStyleId(mapped[0][1])
            st.Commit()
            return
        except Exception:
            if st.HasStarted():
                st.RollBack()

    # Nhiều kiểu nét khác nhau (hoặc cần chỉnh từng cạnh) -> xử lý sau khi Commit transaction chính
    mixed_edge_tasks.append((region_id, mapped))


def apply_mixed_region_edge_styles_with_sketch(fam_doc, mixed_edge_tasks):
    """Áp dụng kiểu nét từng cạnh viền trong Family Document (Revit cấm dùng SketchEditScope trên Family)."""
    if not mixed_edge_tasks:
        return

    t_sk = DB.Transaction(fam_doc, "Set Region Boundary Line Styles")
    t_sk.Start()
    try:
        for region_id, mapped in mixed_edge_tasks:
            region = fam_doc.GetElement(region_id)
            if not is_valid_elem(region):
                continue

            # Gom tất cả CurveElement thuộc biên của Region
            curve_ids = []
            seen_cids = set()
            try:
                dep_ids = region.GetDependentElements(
                    DB.ElementClassFilter(DB.CurveElement)
                )
                if dep_ids:
                    for did in dep_ids:
                        if did.Value not in seen_cids:
                            seen_cids.add(did.Value)
                            curve_ids.append(did)
            except Exception:
                pass

            try:
                sk_ids = region.GetDependentElements(
                    DB.ElementClassFilter(DB.Sketch)
                )
                if sk_ids:
                    for sid in sk_ids:
                        sk = fam_doc.GetElement(sid)
                        if is_valid_elem(sk):
                            for eid in sk.GetAllElements():
                                if eid.Value not in seen_cids:
                                    seen_cids.add(eid.Value)
                                    curve_ids.append(eid)
            except Exception:
                pass

            applied_any = False
            for cid in curve_ids:
                nce = fam_doc.GetElement(cid)
                if not is_valid_elem(nce) or not isinstance(
                    nce, DB.CurveElement
                ):
                    continue
                ngc = nce.GeometryCurve
                if ngc is None:
                    continue
                nmid = ngc.Evaluate(0.5, True)
                nmid_2d = DB.XYZ(nmid.X, nmid.Y, 0.0)

                best_gs_id = DB.ElementId.InvalidElementId
                best_dist = 1e9
                for mid_2d, fam_gs_id in mapped:
                    d = nmid_2d.DistanceTo(mid_2d)
                    if d < best_dist:
                        best_dist = d
                        best_gs_id = fam_gs_id

                if (
                    best_gs_id != DB.ElementId.InvalidElementId
                    and best_dist < 1e-2
                ):
                    gs_el = fam_doc.GetElement(best_gs_id)
                    if is_valid_elem(gs_el):
                        try:
                            nce.LineStyle = gs_el
                            applied_any = True
                        except Exception:
                            pass

            # Fallback nếu không sửa trực tiếp từng cạnh được: áp kiểu nét phổ biến nhất cho cả Region
            if not applied_any and mapped:
                counts = {}
                id_map = {}
                for _mid, fam_gs_id in mapped:
                    v = fam_gs_id.Value
                    counts[v] = counts.get(v, 0) + 1
                    id_map[v] = fam_gs_id
                most_common_val = max(counts, key=lambda k: counts[k])
                try:
                    region.SetLineStyleId(id_map[most_common_val])
                except Exception:
                    pass

        t_sk.Commit()
    except Exception:
        if t_sk.HasStarted():
            t_sk.RollBack()


def create_masking_region_in_family(fam_doc, ref_view, curve_loops, fr_type_cache):
    # Chiến lược 1: Revit 2024 API CreateMaskingRegion(doc, viewId, loops)
    if hasattr(DB.FilledRegion, "CreateMaskingRegion"):
        st1 = DB.SubTransaction(fam_doc)
        st1.Start()
        try:
            reg = DB.FilledRegion.CreateMaskingRegion(
                fam_doc, ref_view.Id, curve_loops
            )
            if is_valid_elem(reg):
                st1.Commit()
                return reg.Id
            st1.RollBack()
        except Exception:
            if st1.HasStarted():
                st1.RollBack()

        # Chiến lược 2: CreateMaskingRegion(doc, sketchPlane, loops)
        st2 = DB.SubTransaction(fam_doc)
        st2.Start()
        try:
            sp = ref_view.SketchPlane
            if not is_valid_elem(sp):
                plane = DB.Plane.CreateByNormalAndOrigin(
                    DB.XYZ.BasisZ, DB.XYZ.Zero
                )
                sp = DB.SketchPlane.Create(fam_doc, plane)
            reg = DB.FilledRegion.CreateMaskingRegion(
                fam_doc, sp, curve_loops
            )
            if is_valid_elem(reg):
                st2.Commit()
                return reg.Id
            st2.RollBack()
        except Exception:
            if st2.HasStarted():
                st2.RollBack()

    # Chiến lược 3 (Fallback an toàn): FilledRegion dùng FilledRegionType Masking
    st3 = DB.SubTransaction(fam_doc)
    st3.Start()
    try:
        mask_type_id = get_or_create_masking_fallback_type_id(
            fam_doc, fr_type_cache
        )
        if mask_type_id != DB.ElementId.InvalidElementId:
            reg = DB.FilledRegion.Create(
                fam_doc, mask_type_id, ref_view.Id, curve_loops
            )
            if is_valid_elem(reg):
                st3.Commit()
                return reg.Id
        st3.RollBack()
    except Exception:
        if st3.HasStarted():
            st3.RollBack()

    return DB.ElementId.InvalidElementId


def is_region_masking(region):
    if not is_valid_elem(region):
        return False
    try:
        fr_type = doc.GetElement(region.GetTypeId())
        if not is_valid_elem(fr_type) or not isinstance(
            fr_type, DB.FilledRegionType
        ):
            return True
        # Nếu FilledRegionType có Foreground hoặc Background Pattern -> chắc chắn là Filled Region
        has_fg = (
            fr_type.ForegroundPatternId is not None
            and fr_type.ForegroundPatternId != DB.ElementId.InvalidElementId
        )
        has_bg = (
            fr_type.BackgroundPatternId is not None
            and fr_type.BackgroundPatternId != DB.ElementId.InvalidElementId
        )
        if has_fg or has_bg:
            return False
    except Exception:
        pass
    try:
        if hasattr(region, "IsMasking"):
            return bool(region.IsMasking)
    except Exception:
        pass
    try:
        if hasattr(region, "IsMaskingRegion"):
            return bool(region.IsMaskingRegion)
    except Exception:
        pass
    return False


def delete_existing_detail_elements(fam_doc):
    # Bước 0: Xóa các Nested Detail Item FamilyInstance cũ
    inst_ids = List[DB.ElementId]()
    for fi in (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FamilyInstance)
        .ToElements()
    ):
        if not is_valid_elem(fi) or not is_detail_item_instance(fi):
            continue
        if fi.Pinned:
            try:
                fi.Pinned = False
            except Exception:
                pass
        inst_ids.Add(fi.Id)

    if inst_ids.Count > 0:
        try:
            fam_doc.Delete(inst_ids)
        except Exception:
            for iid in inst_ids:
                try:
                    el = fam_doc.GetElement(iid)
                    if is_valid_elem(el):
                        fam_doc.Delete(iid)
                except Exception:
                    pass
        try:
            fam_doc.Regenerate()
        except Exception:
            pass

    # Bước 1: Xóa FilledRegion / MaskingRegion trước (tự xóa luôn các curve biên của chúng)
    region_ids = List[DB.ElementId]()
    for fr in (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FilledRegion)
        .ToElements()
    ):
        if not is_valid_elem(fr):
            continue
        if fr.Pinned:
            try:
                fr.Pinned = False
            except Exception:
                pass
        region_ids.Add(fr.Id)

    if region_ids.Count > 0:
        try:
            fam_doc.Delete(region_ids)
        except Exception:
            for rid in region_ids:
                try:
                    el = fam_doc.GetElement(rid)
                    if is_valid_elem(el):
                        fam_doc.Delete(rid)
                except Exception:
                    pass
        try:
            fam_doc.Regenerate()
        except Exception:
            pass

    # Bước 2: Xóa các DetailCurve độc lập còn lại
    curve_ids = List[DB.ElementId]()
    for oc in (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.CurveElement)
        .ToElements()
    ):
        if not is_valid_elem(oc) or not isinstance(oc, DB.DetailCurve):
            continue
        if oc.Pinned:
            try:
                oc.Pinned = False
            except Exception:
                pass
        curve_ids.Add(oc.Id)

    if curve_ids.Count > 0:
        try:
            fam_doc.Delete(curve_ids)
        except Exception:
            for cid in curve_ids:
                try:
                    el = fam_doc.GetElement(cid)
                    if is_valid_elem(el):
                        fam_doc.Delete(cid)
                except Exception:
                    pass


def resolve_fresh_elements(elem_ids):
    curve_elems = []
    filled_regions = []
    detail_instances = []
    for eid in elem_ids:
        el = doc.GetElement(eid)
        if not is_valid_elem(el):
            continue
        if isinstance(el, DB.DetailCurve):
            curve_elems.append(el)
        elif isinstance(el, DB.FilledRegion):
            filled_regions.append(el)
        elif is_detail_item_instance(el):
            detail_instances.append(el)
    return curve_elems, filled_regions, detail_instances


def extract_custom_param_values(elem):
    """Trích xuất các tham số tùy biến (Family/Shared Parameters, Id > 0) để đồng bộ sang Family đích."""
    values = []
    if not is_valid_elem(elem):
        return values
    try:
        for p in elem.Parameters:
            try:
                if p is None or p.IsReadOnly or not p.HasValue:
                    continue
                if p.Id.Value <= 0:
                    continue
                defn = p.Definition
                if defn is None or not defn.Name:
                    continue
                st = p.StorageType
                if st == DB.StorageType.Double:
                    values.append((defn.Name, st, p.AsDouble()))
                elif st == DB.StorageType.Integer:
                    values.append((defn.Name, st, p.AsInteger()))
                elif st == DB.StorageType.String:
                    sval = p.AsString()
                    if sval is not None:
                        values.append((defn.Name, st, sval))
            except Exception:
                continue
    except Exception:
        pass
    return values


def apply_custom_param_values(target_elem, param_values):
    if not is_valid_elem(target_elem) or not param_values:
        return
    for pname, st, val in param_values:
        try:
            dp = target_elem.LookupParameter(pname)
            if dp is None or dp.IsReadOnly or dp.StorageType != st:
                continue
            dp.Set(val)
        except Exception:
            continue


def preload_nested_families(fam_doc, nested_payloads, errors):
    """Load các Family Detail Item con từ Project vào fam_doc (chạy ngoài Transaction của fam_doc)."""
    failed_fam_names = set()
    if not nested_payloads:
        return failed_fam_names

    loaded_fam_ids = set()
    for np in nested_payloads:
        fid_val = np["src_fam_id"].Value
        if fid_val in loaded_fam_ids:
            continue
        loaded_fam_ids.add(fid_val)

        fam_name = np["fam_name"]
        src_fam = doc.GetElement(np["src_fam_id"])
        if not is_valid_elem(src_fam) or not src_fam.IsEditable:
            # Kiểm tra xem trong fam_doc đã có sẵn chưa
            already = False
            for ef in DB.FilteredElementCollector(fam_doc).OfClass(DB.Family).ToElements():
                if is_valid_elem(ef) and get_elem_name(ef) == fam_name:
                    already = True
                    break
            if not already:
                failed_fam_names.add(fam_name)
                errors.append(
                    "Family con '{}' không thể chỉnh sửa/nạp lồng.".format(fam_name)
                )
            continue

        sub_doc = None
        try:
            sub_doc = doc.EditFamily(src_fam)
            sub_doc.LoadFamily(fam_doc, FamilyLoadOptions())
        except Exception as ex:
            already = False
            for ef in DB.FilteredElementCollector(fam_doc).OfClass(DB.Family).ToElements():
                if is_valid_elem(ef) and get_elem_name(ef) == fam_name:
                    already = True
                    break
            if not already:
                failed_fam_names.add(fam_name)
                errors.append(
                    "Không thể lồng Family '{}': {}".format(fam_name, ex)
                )
        finally:
            if sub_doc is not None:
                try:
                    sub_doc.Close(False)
                except Exception:
                    pass

    return failed_fam_names


def get_or_create_nested_symbol(fam_doc, np, nested_sym_cache):
    cache_key = (np["fam_name"], np["sym_name"])
    if cache_key in nested_sym_cache:
        sid = nested_sym_cache[cache_key]
        return fam_doc.GetElement(sid) if sid != DB.ElementId.InvalidElementId else None

    target_fam = None
    for f in DB.FilteredElementCollector(fam_doc).OfClass(DB.Family).ToElements():
        if is_valid_elem(f) and get_elem_name(f) == np["fam_name"]:
            target_fam = f
            break

    if not is_valid_elem(target_fam):
        nested_sym_cache[cache_key] = DB.ElementId.InvalidElementId
        return None

    sym_ids = target_fam.GetFamilySymbolIds()
    if not sym_ids or sym_ids.Count == 0:
        nested_sym_cache[cache_key] = DB.ElementId.InvalidElementId
        return None

    first_sym = None
    matched_sym = None
    for sid in sym_ids:
        s = fam_doc.GetElement(sid)
        if not is_valid_elem(s):
            continue
        if first_sym is None:
            first_sym = s
        if get_elem_name(s) == np["sym_name"]:
            matched_sym = s
            break

    if matched_sym is None and is_valid_elem(first_sym):
        st_dup = DB.SubTransaction(fam_doc)
        st_dup.Start()
        try:
            dup_name = sanitize_subcategory_name(np["sym_name"]) or np["sym_name"]
            matched_sym = first_sym.Duplicate(dup_name)
            st_dup.Commit()
        except Exception:
            if st_dup.HasStarted():
                st_dup.RollBack()
            matched_sym = first_sym

    if not is_valid_elem(matched_sym):
        nested_sym_cache[cache_key] = DB.ElementId.InvalidElementId
        return None

    apply_custom_param_values(matched_sym, np.get("type_params"))

    if not matched_sym.IsActive:
        matched_sym.Activate()
        fam_doc.Regenerate()

    nested_sym_cache[cache_key] = matched_sym.Id
    return matched_sym


def place_nested_detail_instance(fam_doc, ref_view, np, nested_sym, short_tol):
    if np["is_line_based"]:
        p0, p1 = np["line_pts"]
        if p0.DistanceTo(p1) < short_tol:
            return None
        local_line = DB.Line.CreateBound(p0, p1)
        new_inst = fam_doc.FamilyCreate.NewFamilyInstance(
            local_line, nested_sym, ref_view
        )
        fam_doc.Regenerate()

        target_y = np["target_y"]
        if target_y.GetLength() > 1e-9:
            cur_y = DB.XYZ(
                new_inst.FacingOrientation.X,
                new_inst.FacingOrientation.Y,
                0.0,
            )
            if cur_y.DotProduct(target_y) < -1e-6:
                if new_inst.CanFlipFacing:
                    new_inst.flipFacing()
                else:
                    line_dir = (p1 - p0).Normalize()
                    m_norm = line_dir.CrossProduct(DB.XYZ.BasisZ).Normalize()
                    m_plane = DB.Plane.CreateByNormalAndOrigin(m_norm, p0)
                    ids = List[DB.ElementId]()
                    ids.Add(new_inst.Id)
                    DB.ElementTransformUtils.MirrorElements(
                        fam_doc, ids, m_plane, False
                    )
                fam_doc.Regenerate()
    else:
        local_pt = np["local_pt"]
        target_x = np["target_x"]
        target_y = np["target_y"]

        new_inst = fam_doc.FamilyCreate.NewFamilyInstance(
            local_pt, nested_sym, ref_view
        )
        fam_doc.Regenerate()

        det_2d = target_x.X * target_y.Y - target_x.Y * target_y.X
        if det_2d < 0.0:
            if new_inst.CanFlipHand:
                new_inst.flipHand()
            elif new_inst.CanFlipFacing:
                new_inst.flipFacing()
            else:
                m_plane = DB.Plane.CreateByNormalAndOrigin(
                    DB.XYZ.BasisX, local_pt
                )
                ids = List[DB.ElementId]()
                ids.Add(new_inst.Id)
                DB.ElementTransformUtils.MirrorElements(
                    fam_doc, ids, m_plane, False
                )
            fam_doc.Regenerate()

        cur_x = DB.XYZ(
            new_inst.HandOrientation.X, new_inst.HandOrientation.Y, 0.0
        )
        if cur_x.GetLength() > 1e-9 and target_x.GetLength() > 1e-9:
            cx = cur_x.Normalize()
            tx = target_x.Normalize()
            angle = math.atan2(
                cx.X * tx.Y - cx.Y * tx.X, cx.X * tx.X + cx.Y * tx.Y
            )
            if abs(angle) > 1e-7:
                rot_axis = DB.Line.CreateBound(
                    local_pt, local_pt + DB.XYZ.BasisZ
                )
                DB.ElementTransformUtils.RotateElement(
                    fam_doc, new_inst.Id, rot_axis, angle
                )
                fam_doc.Regenerate()

        # Bù độ lệch gốc nếu Family con có trục Flip không đi qua Origin
        cur_tr = new_inst.GetTotalTransform()
        cur_orig = DB.XYZ(cur_tr.Origin.X, cur_tr.Origin.Y, 0.0)
        if cur_orig.DistanceTo(local_pt) > 1e-6:
            DB.ElementTransformUtils.MoveElement(
                fam_doc, new_inst.Id, local_pt - cur_orig
            )
            fam_doc.Regenerate()

    apply_custom_param_values(new_inst, np.get("inst_params"))
    return new_inst


def draw_elements_in_family(
    fam_doc,
    elem_ids,
    ref_transform,
    clear_existing=False,
    target_family_id_val=None,
    target_family_name=None,
):
    ref_view = get_family_ref_view(fam_doc)
    if not is_valid_elem(ref_view):
        raise Exception(
            "Không tìm thấy view mặt bằng (Ref. Level) trong Family."
        )

    curve_elems, filled_regions, detail_instances = resolve_fresh_elements(
        elem_ids
    )

    inv_tr = ref_transform.Inverse
    short_tol = app.ShortCurveTolerance

    # Trích xuất sẵn toàn bộ dữ liệu hình học & thuộc tính từ Project trước khi sửa fam_doc
    region_payloads = []
    nested_payloads = []
    line_payloads = []
    skipped = 0
    errors = []

    for region in sorted(filled_regions, key=lambda r: r.Id.Value):
        try:
            local_loops = build_local_curve_loops(region, inv_tr, short_tol)
            if local_loops is None:
                skipped += 1
                errors.append(
                    "Không thể dựng CurveLoop kín cho Region (Id {}).".format(
                        region.Id.Value
                    )
                )
                continue
            region_payloads.append(
                {
                    "region_id": region.Id,
                    "loops": local_loops,
                    "is_masking": is_region_masking(region),
                    "type_id": region.GetTypeId(),
                    "edge_styles": extract_region_edge_styles(region, inv_tr),
                }
            )
        except Exception as ex:
            skipped += 1
            errors.append("Lỗi đọc Region (Id {}): {}".format(region.Id.Value, ex))

    for inst in sorted(detail_instances, key=lambda x: x.Id.Value):
        try:
            sym = inst.Symbol
            if not is_valid_elem(sym) or not is_valid_elem(sym.Family):
                skipped += 1
                continue
            src_fam = sym.Family
            src_fam_name = get_elem_name(src_fam)
            src_sym_name = get_elem_name(sym) or src_fam_name

            # Chặn tự lồng chính Family đích vào chính nó
            if (
                target_family_id_val is not None
                and src_fam.Id.Value == target_family_id_val
            ) or (
                target_family_name
                and src_fam_name == target_family_name
            ):
                skipped += 1
                errors.append(
                    "Bỏ qua Detail Item '{}' vì trùng với chính Family đích.".format(
                        src_fam_name
                    )
                )
                continue

            src_tr = inst.GetTotalTransform()
            rel_tr = inv_tr.Multiply(src_tr)
            is_line_based = isinstance(inst.Location, DB.LocationCurve)
            line_pts = None
            if is_line_based:
                lc = inst.Location.Curve
                if lc is None:
                    skipped += 1
                    continue
                p0 = project_point_to_xy(inv_tr, lc.GetEndPoint(0))
                p1 = project_point_to_xy(inv_tr, lc.GetEndPoint(1))
                if p0.DistanceTo(p1) < short_tol:
                    skipped += 1
                    continue
                line_pts = (p0, p1)

            nested_payloads.append(
                {
                    "src_fam_id": src_fam.Id,
                    "fam_name": src_fam_name,
                    "sym_name": src_sym_name,
                    "is_line_based": is_line_based,
                    "line_pts": line_pts,
                    "local_pt": DB.XYZ(rel_tr.Origin.X, rel_tr.Origin.Y, 0.0),
                    "target_x": DB.XYZ(rel_tr.BasisX.X, rel_tr.BasisX.Y, 0.0),
                    "target_y": DB.XYZ(rel_tr.BasisY.X, rel_tr.BasisY.Y, 0.0),
                    "type_params": extract_custom_param_values(sym),
                    "inst_params": extract_custom_param_values(inst),
                }
            )
        except Exception as ex:
            skipped += 1
            errors.append("Lỗi đọc Detail Item con: {}".format(ex))

    for dl in curve_elems:
        try:
            c = dl.GeometryCurve
            if c is None:
                skipped += 1
                continue
            local_curves = flatten_curve_to_family_xy(c, inv_tr, short_tol)
            if not local_curves:
                skipped += 1
                continue
            line_payloads.append(
                {
                    "curves": local_curves,
                    "ls_info": extract_line_style_info(dl.LineStyle),
                }
            )
        except Exception as ex:
            skipped += 1
            errors.append("Lỗi đọc Line: {}".format(ex))

    # Pre-load các Family con vào fam_doc (chạy trước khi mở Transaction trên fam_doc)
    failed_nested_fams = preload_nested_families(
        fam_doc, nested_payloads, errors
    )

    # Mồi sẵn FilledRegionType vào Family nếu Family chưa có sẵn bất kỳ FilledRegionType nào
    ensure_family_has_filled_region_type(fam_doc, ref_view, region_payloads)

    t = DB.Transaction(fam_doc, "Update Detail Elements in Family")
    t.Start()
    try:
        if clear_existing:
            delete_existing_detail_elements(fam_doc)

        style_id_cache = {}
        fr_type_cache = {}
        nested_sym_cache = {}
        mixed_edge_tasks = []
        stats = {
            "lines": 0,
            "filled_regions": 0,
            "masking_regions": 0,
            "nested_items": 0,
            "skipped": skipped,
            "errors": errors,
        }

        # 1. Tạo Filled Region & Masking Region trước
        for rp in region_payloads:
            new_reg_id = DB.ElementId.InvalidElementId
            try:
                if rp["is_masking"]:
                    new_reg_id = create_masking_region_in_family(
                        fam_doc, ref_view, rp["loops"], fr_type_cache
                    )
                    if new_reg_id != DB.ElementId.InvalidElementId:
                        stats["masking_regions"] += 1
                    else:
                        stats["skipped"] += 1
                        stats["errors"].append(
                            "Không tạo được Masking Region trong Family."
                        )
                else:
                    proj_fr_type = doc.GetElement(rp["type_id"])
                    fam_fr_type_id = get_or_create_filled_region_type_id(
                        fam_doc, proj_fr_type, fr_type_cache
                    )
                    if fam_fr_type_id == DB.ElementId.InvalidElementId:
                        stats["skipped"] += 1
                        stats["errors"].append(
                            "Family không có sẵn FilledRegionType và không thể sao chép type '{}'.".format(
                                get_elem_name(proj_fr_type) or "?"
                            )
                        )
                        continue

                    created_fr = False
                    last_fr_err = ""

                    st_fr = DB.SubTransaction(fam_doc)
                    st_fr.Start()
                    try:
                        new_reg = DB.FilledRegion.Create(
                            fam_doc, fam_fr_type_id, ref_view.Id, rp["loops"]
                        )
                        if is_valid_elem(new_reg):
                            st_fr.Commit()
                            new_reg_id = new_reg.Id
                            stats["filled_regions"] += 1
                            created_fr = True
                        else:
                            st_fr.RollBack()
                    except Exception as ex:
                        last_fr_err = "{}".format(ex)
                        if st_fr.HasStarted():
                            st_fr.RollBack()

                    if not created_fr:
                        st_fr2 = DB.SubTransaction(fam_doc)
                        st_fr2.Start()
                        try:
                            sp = get_or_create_family_xy_sketch_plane(
                                fam_doc, ref_view
                            )
                            new_reg = DB.FilledRegion.Create(
                                fam_doc, fam_fr_type_id, sp, rp["loops"]
                            )
                            if is_valid_elem(new_reg):
                                st_fr2.Commit()
                                new_reg_id = new_reg.Id
                                stats["filled_regions"] += 1
                                created_fr = True
                            else:
                                st_fr2.RollBack()
                        except Exception as ex2:
                            if not last_fr_err:
                                last_fr_err = "{}".format(ex2)
                            if st_fr2.HasStarted():
                                st_fr2.RollBack()

                    if not created_fr:
                        stats["skipped"] += 1
                        stats["errors"].append(
                            "Không tạo được Filled Region: {}".format(
                                last_fr_err or "Lỗi không xác định"
                            )
                        )

                if (
                    new_reg_id != DB.ElementId.InvalidElementId
                    and rp["edge_styles"]
                ):
                    apply_region_edge_styles_in_tx(
                        fam_doc,
                        new_reg_id,
                        rp["edge_styles"],
                        style_id_cache,
                        mixed_edge_tasks,
                    )
            except Exception as ex:
                stats["skipped"] += 1
                stats["errors"].append("Lỗi tạo Region: {}".format(ex))

        # 2. Đặt các Nested Detail Item Family con
        for np in nested_payloads:
            if np["fam_name"] in failed_nested_fams:
                stats["skipped"] += 1
                continue
            st_ni = DB.SubTransaction(fam_doc)
            st_ni.Start()
            try:
                nested_sym = get_or_create_nested_symbol(
                    fam_doc, np, nested_sym_cache
                )
                if not is_valid_elem(nested_sym):
                    st_ni.RollBack()
                    stats["skipped"] += 1
                    stats["errors"].append(
                        "Không tìm thấy FamilySymbol cho Detail Item '{}'.".format(
                            np["fam_name"]
                        )
                    )
                    continue
                placed = place_nested_detail_instance(
                    fam_doc, ref_view, np, nested_sym, short_tol
                )
                if is_valid_elem(placed):
                    st_ni.Commit()
                    stats["nested_items"] += 1
                else:
                    st_ni.RollBack()
                    stats["skipped"] += 1
            except Exception as ex:
                if st_ni.HasStarted():
                    st_ni.RollBack()
                stats["skipped"] += 1
                stats["errors"].append(
                    "Lỗi đặt Detail Item '{}': {}".format(np["fam_name"], ex)
                )

        # 3. Tạo Detail Line sau cùng để luôn nằm phía trên
        for lp in line_payloads:
            gs_id = get_or_create_subcategory_id(
                fam_doc, lp["ls_info"], style_id_cache
            )
            for local_c in lp["curves"]:
                try:
                    new_dc = fam_doc.FamilyCreate.NewDetailCurve(
                        ref_view, local_c
                    )
                    stats["lines"] += 1
                    if gs_id != DB.ElementId.InvalidElementId:
                        gs_el = fam_doc.GetElement(gs_id)
                        if is_valid_elem(gs_el):
                            try:
                                new_dc.LineStyle = gs_el
                            except Exception:
                                pass
                except Exception:
                    stats["skipped"] += 1

        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        raise

    if mixed_edge_tasks:
        apply_mixed_region_edge_styles_with_sketch(fam_doc, mixed_edge_tasks)

    return stats


def format_stats_summary(stats):
    parts = []
    if stats.get("lines", 0) > 0:
        parts.append("{} Detail Line".format(stats["lines"]))
    if stats.get("filled_regions", 0) > 0:
        parts.append("{} Filled Region".format(stats["filled_regions"]))
    if stats.get("masking_regions", 0) > 0:
        parts.append("{} Masking Region".format(stats["masking_regions"]))
    if stats.get("nested_items", 0) > 0:
        parts.append("{} Detail Item".format(stats["nested_items"]))
    return ", ".join(parts) if parts else "0 đối tượng"


def find_existing_family_by_name(fam_name):
    collector = DB.FilteredElementCollector(doc).OfClass(DB.Family)
    for fam in collector:
        if is_valid_elem(fam) and fam.Name == fam_name:
            return fam
    return None


def run_create_mode(elem_ids, cfg):
    template_path = resolve_template_path(cfg, force_pick=False)
    if not template_path:
        return

    fam_name = forms.ask_for_string(
        default=cfg.get("last_family_name", "Custom_Detail_Item"),
        prompt="Nhập tên Family Detail Item mới (Template: {}):".format(
            os.path.basename(template_path)
        ),
        title="Tạo Family Detail Item mới",
    )
    if not fam_name:
        return
    fam_name = fam_name.strip()

    if not fam_name or INVALID_NAME_CHARS_RE.search(fam_name):
        forms.alert(
            "Tên Family không hợp lệ (không được chứa ký tự \\ / : * ? \" < > | { } [ ] ; ~ `).",
            title="Lỗi tên Family",
        )
        return

    existing_fam = find_existing_family_by_name(fam_name)
    if existing_fam is not None:
        overwrite = forms.alert(
            "Family '{}' đã tồn tại trong dự án.\nBạn có muốn ghi đè Family này không?".format(
                fam_name
            ),
            title="Trùng tên Family",
            yes=True,
            no=True,
        )
        if not overwrite:
            return

    cfg["last_family_name"] = fam_name
    save_config(cfg)

    ensure_view_workplane(active_view, elem_ids)

    try:
        origin_xyz = uidoc.Selection.PickPoint(
            "Click chọn điểm gốc (Origin) cho Family Detail Item"
        )
    except OperationCanceledException:
        return
    except Exception as ex:
        forms.alert(
            "Không thể chọn điểm gốc trên view hiện hành:\n{}".format(ex),
            title="Lỗi chọn điểm gốc",
        )
        return

    x_axis, y_axis = compute_projection_axes(active_view, elem_ids)
    ref_transform = build_view_transform(origin_xyz, x_axis, y_axis)

    temp_dir = tempfile.mkdtemp(prefix="pyrevit_detail_fam_")
    save_path = os.path.join(temp_dir, "{}.rfa".format(fam_name))

    fam_doc = app.NewFamilyDocument(template_path)
    loaded_fam_id = DB.ElementId.InvalidElementId
    stats = None
    try:
        stats = draw_elements_in_family(
            fam_doc,
            elem_ids,
            ref_transform,
            clear_existing=False,
            target_family_name=fam_name,
        )
        total_created = (
            stats["lines"]
            + stats["filled_regions"]
            + stats["masking_regions"]
            + stats["nested_items"]
        )
        if total_created == 0:
            err_msg = "Không tạo được đối tượng nào hợp lệ trong Family."
            if stats.get("errors"):
                err_msg += "\n\nChi tiết:\n- " + "\n- ".join(stats["errors"][:3])
            forms.alert(err_msg, title="Cảnh báo")
            return

        save_opt = DB.SaveAsOptions()
        save_opt.OverwriteExistingFile = True
        fam_doc.SaveAs(save_path, save_opt)

        loaded_fam = fam_doc.LoadFamily(doc, FamilyLoadOptions())
        if is_valid_elem(loaded_fam):
            loaded_fam_id = loaded_fam.Id
    finally:
        try:
            fam_doc.Close(False)
        except Exception:
            pass
        try:
            if os.path.exists(save_path):
                os.remove(save_path)
            if os.path.isdir(temp_dir):
                os.rmdir(temp_dir)
        except Exception:
            pass

    target_fam = (
        doc.GetElement(loaded_fam_id)
        if loaded_fam_id != DB.ElementId.InvalidElementId
        else None
    )
    if not is_valid_elem(target_fam):
        target_fam = find_existing_family_by_name(fam_name)

    if not is_valid_elem(target_fam):
        forms.alert("Không thể load Family vào dự án.", title="Lỗi")
        return

    sym_ids = target_fam.GetFamilySymbolIds()
    if not sym_ids or sym_ids.Count == 0:
        forms.alert("Family không có FamilySymbol hợp lệ.", title="Lỗi")
        return

    symbol = doc.GetElement(list(sym_ids)[0])
    if not is_valid_elem(symbol):
        forms.alert("FamilySymbol không hợp lệ.", title="Lỗi")
        return

    placed_on_view = False
    if active_view.ViewType != DB.ViewType.ThreeD:
        t = DB.Transaction(doc, "Place Detail Item Family")
        t.Start()
        try:
            if not symbol.IsActive:
                symbol.Activate()
                doc.Regenerate()
            doc.Create.NewFamilyInstance(origin_xyz, symbol, active_view)
            t.Commit()
            placed_on_view = True
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            if active_view.ViewType != DB.ViewType.Legend:
                forms.alert("Lỗi khi đặt Family: {}".format(ex), title="Lỗi")
                return

    if placed_on_view:
        msg = (
            "Đã tạo Family '{}' ({}) và đặt đúng vị trí!\n"
            "(Các đối tượng gốc trong dự án được giữ nguyên.)"
        ).format(fam_name, format_stats_summary(stats))
    else:
        msg = (
            "Đã tạo và nạp Family '{}' ({}) vào dự án!\n"
            "(View hiện hành không hỗ trợ đặt trực tiếp Detail Item 2D nên Family đã được lưu trong Project Browser → Detail Items.)"
        ).format(fam_name, format_stats_summary(stats))
    if stats["skipped"] > 0:
        msg += "\nLưu ý: Bỏ qua {} đối tượng không hợp lệ hoặc quá ngắn.".format(
            stats["skipped"]
        )
        if stats.get("errors"):
            msg += "\nChi tiết:\n- " + "\n- ".join(stats["errors"][:3])
    return msg


def show_option_dialog(choices, message):
    """Hiển thị hộp thoại chọn chế độ gọn đẹp, không có ô tìm kiếm (Type to Filter)."""
    xaml = """
    <Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
            xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
            WindowStyle="None"
            AllowsTransparency="True"
            Background="Transparent"
            SizeToContent="WidthAndHeight"
            WindowStartupLocation="CenterScreen"
            Topmost="True"
            ShowInTaskbar="False"
            ResizeMode="NoResize">
        <Window.Resources>
            <Style x:Key="OptionButtonStyle" TargetType="Button">
                <Setter Property="Background" Value="#FFFFFF"/>
                <Setter Property="Foreground" Value="#1E293B"/>
                <Setter Property="FontFamily" Value="Segoe UI"/>
                <Setter Property="FontSize" Value="13.5"/>
                <Setter Property="FontWeight" Value="SemiBold"/>
                <Setter Property="Padding" Value="16,8"/>
                <Setter Property="Margin" Value="0,4,0,4"/>
                <Setter Property="HorizontalContentAlignment" Value="Left"/>
                <Setter Property="Cursor" Value="Hand"/>
                <Setter Property="BorderThickness" Value="0"/>
                <Setter Property="Template">
                    <Setter.Value>
                        <ControlTemplate TargetType="Button">
                            <Border x:Name="Bd"
                                    Background="{TemplateBinding Background}"
                                    CornerRadius="15"
                                    Padding="{TemplateBinding Padding}">
                                <ContentPresenter HorizontalAlignment="{TemplateBinding HorizontalContentAlignment}"
                                                  VerticalAlignment="Center"/>
                            </Border>
                            <ControlTemplate.Triggers>
                                <Trigger Property="IsMouseOver" Value="True">
                                    <Setter TargetName="Bd" Property="Background" Value="#E11D74"/>
                                    <Setter Property="Foreground" Value="#FFFFFF"/>
                                </Trigger>
                                <Trigger Property="IsKeyboardFocused" Value="True">
                                    <Setter TargetName="Bd" Property="Background" Value="#E11D74"/>
                                    <Setter Property="Foreground" Value="#FFFFFF"/>
                                </Trigger>
                                <Trigger Property="IsPressed" Value="True">
                                    <Setter TargetName="Bd" Property="Background" Value="#B80D57"/>
                                    <Setter Property="Foreground" Value="#FFFFFF"/>
                                </Trigger>
                            </ControlTemplate.Triggers>
                        </ControlTemplate>
                    </Setter.Value>
                </Setter>
            </Style>
            <Style x:Key="CloseButtonStyle" TargetType="Button">
                <Setter Property="Background" Value="Transparent"/>
                <Setter Property="Foreground" Value="#94A3B8"/>
                <Setter Property="FontFamily" Value="Segoe UI"/>
                <Setter Property="FontSize" Value="14"/>
                <Setter Property="FontWeight" Value="Bold"/>
                <Setter Property="Width" Value="26"/>
                <Setter Property="Height" Value="26"/>
                <Setter Property="Cursor" Value="Hand"/>
                <Setter Property="BorderThickness" Value="0"/>
                <Setter Property="Template">
                    <Setter.Value>
                        <ControlTemplate TargetType="Button">
                            <Border x:Name="Bd" Background="{TemplateBinding Background}" CornerRadius="13">
                                <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                            </Border>
                            <ControlTemplate.Triggers>
                                <Trigger Property="IsMouseOver" Value="True">
                                    <Setter TargetName="Bd" Property="Background" Value="#334155"/>
                                    <Setter Property="Foreground" Value="#FFFFFF"/>
                                </Trigger>
                            </ControlTemplate.Triggers>
                        </ControlTemplate>
                    </Setter.Value>
                </Setter>
            </Style>
        </Window.Resources>
        <Border x:Name="MainCard"
                Background="#222C3A"
                CornerRadius="16"
                Padding="20,16,20,16"
                Margin="16"
                MinWidth="380">
            <Border.Effect>
                <DropShadowEffect BlurRadius="18" ShadowDepth="4" Opacity="0.35" Color="#000000"/>
            </Border.Effect>
            <StackPanel>
                <DockPanel LastChildFill="True" Margin="0,0,0,12">
                    <Button x:Name="CloseBtn"
                            DockPanel.Dock="Right"
                            Content="✕"
                            Style="{StaticResource CloseButtonStyle}"
                            Margin="12,0,0,0"
                            Focusable="False"/>
                    <TextBlock x:Name="MsgText"
                               Foreground="#F8FAFC"
                               FontFamily="Segoe UI"
                               FontSize="15"
                               FontWeight="SemiBold"
                               VerticalAlignment="Center"
                               TextWrapping="Wrap"
                               MaxWidth="520"/>
                </DockPanel>
                <ScrollViewer VerticalScrollBarVisibility="Auto" MaxHeight="360">
                    <StackPanel x:Name="ButtonsPanel"/>
                </ScrollViewer>
            </StackPanel>
        </Border>
    </Window>
    """

    win = XamlReader.Parse(xaml)
    msg_tb = win.FindName("MsgText")
    btn_panel = win.FindName("ButtonsPanel")
    close_btn = win.FindName("CloseBtn")
    main_card = win.FindName("MainCard")
    btn_style = win.Resources["OptionButtonStyle"]

    msg_tb.Text = message
    result = [None]

    def on_drag(sender, args):
        if args.ButtonState == MouseButtonState.Pressed:
            try:
                win.DragMove()
            except Exception:
                pass

    def on_close(sender, args):
        result[0] = None
        win.Close()

    def on_keydown(sender, args):
        if args.Key == Key.Escape:
            result[0] = None
            win.Close()

    main_card.MouseLeftButtonDown += on_drag
    close_btn.Click += on_close
    win.KeyDown += on_keydown

    first_btn = None
    for idx, label in enumerate(choices):
        btn = Button()
        btn.Content = label
        btn.Style = btn_style

        def make_handler(val):
            def handler(sender, args):
                result[0] = val
                win.Close()
            return handler

        btn.Click += make_handler(label)
        btn_panel.Children.Add(btn)
        if idx == 0:
            first_btn = btn

    if first_btn is not None:
        def on_loaded(sender, args):
            first_btn.Focus()
        win.Loaded += on_loaded

    win.ShowDialog()
    return result[0]


def pick_target_family_for_update(elem_ids):
    """Chọn Family Detail Item đích để cập nhật (hỗ trợ cả click trực tiếp trên View 2D và chọn từ danh sách trên View 3D / Legend)."""
    can_pick_on_view = active_view.ViewType not in (
        DB.ViewType.ThreeD,
        DB.ViewType.Legend,
    )
    if can_pick_on_view:
        try:
            fam_ref = uidoc.Selection.PickObject(
                UI.Selection.ObjectType.Element,
                DetailItemInstanceFilter(),
                "Click chọn Family Detail Item trên view để cập nhật",
            )
        except OperationCanceledException:
            return None, None, None
        except Exception as ex:
            forms.alert("Lỗi khi chọn Family: {}".format(ex), title="Lỗi")
            return None, None, None

        fam_inst = doc.GetElement(fam_ref.ElementId)
        if not is_valid_elem(fam_inst) or fam_inst.Symbol is None:
            return None, None, None

        family = fam_inst.Symbol.Family
        if not is_valid_elem(family) or not family.IsEditable:
            forms.alert("Family này không thể chỉnh sửa.", title="Lỗi")
            return None, None, None

        family_name = get_elem_name(family)

        if isinstance(fam_inst.Location, DB.LocationCurve):
            proceed = forms.alert(
                "Family '{}' là Detail Item dạng 2 điểm (Line-based).\n"
                "Cập nhật đối tượng có thể không đồng bộ với tham số Length của Family.\n"
                "Bạn vẫn muốn tiếp tục?".format(family_name),
                title="Cảnh báo Line-based Family",
                yes=True,
                no=True,
            )
            if not proceed:
                return None, None, None

        ref_transform = fam_inst.GetTotalTransform()
        if abs(ref_transform.Determinant) < 1e-9:
            forms.alert(
                "Hệ tọa độ của Family Instance không hợp lệ.", title="Lỗi"
            )
            return None, None, None
        return family, family_name, ref_transform

    # Trên View 3D hoặc Legend: chọn Family Detail Item từ danh sách trong dự án + chọn điểm gốc Origin
    detail_fams = {}
    for fam in DB.FilteredElementCollector(doc).OfClass(DB.Family).ToElements():
        if not is_valid_elem(fam) or not fam.IsEditable:
            continue
        fcat = fam.FamilyCategory
        if (
            fcat is not None
            and fcat.BuiltInCategory == DB.BuiltInCategory.OST_DetailComponents
        ):
            fname = get_elem_name(fam)
            if fname:
                detail_fams[fname] = fam

    if not detail_fams:
        forms.alert(
            "Trong dự án chưa có Family Detail Item nào để cập nhật.",
            title="Thông báo",
        )
        return None, None, None

    sorted_names = sorted(detail_fams.keys())
    picked_name = show_option_dialog(
        sorted_names,
        message="Chọn Family Detail Item trong dự án để cập nhật:",
    )
    if not picked_name:
        return None, None, None

    family = detail_fams[picked_name]
    ensure_view_workplane(active_view, elem_ids)
    try:
        origin_xyz = uidoc.Selection.PickPoint(
            "Click chọn điểm gốc (Origin) tương ứng với Family '{}'".format(
                picked_name
            )
        )
    except OperationCanceledException:
        return None, None, None
    except Exception as ex:
        forms.alert(
            "Không thể chọn điểm gốc trên view hiện hành:\n{}".format(ex),
            title="Lỗi chọn điểm gốc",
        )
        return None, None, None

    x_axis, y_axis = compute_projection_axes(active_view, elem_ids)
    ref_transform = build_view_transform(origin_xyz, x_axis, y_axis)
    return family, picked_name, ref_transform


def run_update_mode(elem_ids, cfg):
    replace_label = "Thay thế (Xóa đối tượng cũ trong Family, ghi đè mới)"
    append_label = "Thêm vào (Giữ đối tượng cũ trong Family, thêm mới vào)"
    if cfg.get("update_mode") == "append":
        choices = [append_label, replace_label]
    else:
        choices = [replace_label, append_label]

    picked_action = show_option_dialog(
        choices,
        message="Chọn kiểu cập nhật vào Family Detail Item:",
    )
    if not picked_action:
        return
    clear_existing = picked_action == replace_label
    cfg["update_mode"] = "replace" if clear_existing else "append"
    save_config(cfg)

    family, family_name, ref_transform = pick_target_family_for_update(
        elem_ids
    )
    if not is_valid_elem(family) or ref_transform is None:
        return

    target_fam_id_val = family.Id.Value

    fam_doc = doc.EditFamily(family)
    try:
        stats = draw_elements_in_family(
            fam_doc,
            elem_ids,
            ref_transform,
            clear_existing=clear_existing,
            target_family_id_val=target_fam_id_val,
            target_family_name=family_name,
        )
        total_created = (
            stats["lines"]
            + stats["filled_regions"]
            + stats["masking_regions"]
            + stats["nested_items"]
        )
        if total_created == 0 and not clear_existing:
            err_msg = "Không có đối tượng nào hợp lệ để thêm vào Family."
            if stats.get("errors"):
                err_msg += "\n\nChi tiết:\n- " + "\n- ".join(stats["errors"][:3])
            forms.alert(err_msg, title="Cảnh báo")
            return
        fam_doc.LoadFamily(doc, FamilyLoadOptions())
    finally:
        try:
            fam_doc.Close(False)
        except Exception:
            pass

    mode_text = "Thay thế (ghi đè)" if clear_existing else "Thêm vào"
    msg = (
        "Đã cập nhật {} vào Family '{}' ({}).\n"
        "(Các đối tượng gốc trong dự án được giữ nguyên.)"
    ).format(format_stats_summary(stats), family_name, mode_text)
    if stats["skipped"] > 0:
        msg += "\nLưu ý: Bỏ qua {} đối tượng không hợp lệ hoặc quá ngắn.".format(
            stats["skipped"]
        )
        if stats.get("errors"):
            msg += "\nChi tiết:\n- " + "\n- ".join(stats["errors"][:3])
    return msg


def get_selected_detail_element_ids():
    elem_ids = []

    pre_ids = uidoc.Selection.GetElementIds()
    if pre_ids and pre_ids.Count > 0:
        for eid in pre_ids:
            el = doc.GetElement(eid)
            if is_selectable_source_element(el):
                elem_ids.append(el.Id)
        if elem_ids:
            return elem_ids

    try:
        refs = uidoc.Selection.PickObjects(
            UI.Selection.ObjectType.Element,
            DetailElementFilter(),
            "Quét chọn Detail Line, Filled/Masking Region hoặc Detail Item (Ctrl: thêm, Shift: bớt), sau đó bấm Finish",
        )
    except OperationCanceledException:
        return []
    except Exception:
        return []

    for r in refs:
        el = doc.GetElement(r.ElementId)
        if is_selectable_source_element(el):
            elem_ids.append(el.Id)

    return elem_ids


def describe_selection(elem_ids):
    curve_elems, filled_regions, detail_instances = resolve_fresh_elements(
        elem_ids
    )
    n_dlines = len(curve_elems)
    n_mask = sum(1 for r in filled_regions if is_region_masking(r))
    n_fill = len(filled_regions) - n_mask
    n_items = len(detail_instances)
    total = n_dlines + n_fill + n_mask + n_items

    parts = []
    if n_dlines > 0:
        parts.append("{} Detail Line".format(n_dlines))
    if n_fill > 0:
        parts.append("{} Filled Region".format(n_fill))
    if n_mask > 0:
        parts.append("{} Masking Region".format(n_mask))
    if n_items > 0:
        parts.append("{} Detail Item".format(n_items))

    if len(parts) == 1:
        return parts[0]
    return "{} đối tượng ({})".format(total, ", ".join(parts))


def main():
    if doc.IsFamilyDocument:
        forms.alert(
            "Tool này chỉ chạy trong môi trường Project (.rvt).",
            title="Không hỗ trợ",
        )
        return

    if not is_supported_view(active_view):
        forms.alert(
            "View hiện hành không hỗ trợ thao tác (hỗ trợ tất cả các View 2D và View 3D).",
            title="Không hỗ trợ View",
        )
        return

    cfg = load_config()
    elem_ids = get_selected_detail_element_ids()
    if not elem_ids:
        return

    tg = DB.TransactionGroup(doc, "Detail Items")
    tg.Start()
    old_overrides = []
    success_msg = None

    try:
        old_overrides = set_green_override(active_view, elem_ids)

        create_label = "Tạo mới Family Detail Item (chọn điểm gốc)"
        update_label = "Cập nhật Family Detail Item có sẵn trên view"
        change_tpl_label = "Đổi file Template (.rft)..."

        if cfg.get("mode") == "create":
            mode_choices = [create_label, update_label, change_tpl_label]
        else:
            mode_choices = [update_label, create_label, change_tpl_label]

        sel_desc = describe_selection(elem_ids)
        selected_mode = show_option_dialog(
            mode_choices,
            message="Bạn muốn làm gì với {} đã chọn?".format(sel_desc),
        )
        if not selected_mode:
            return

        if selected_mode == change_tpl_label:
            new_tpl = resolve_template_path(cfg, force_pick=True)
            if new_tpl:
                forms.alert(
                    "Đã lưu file Template mới:\n{}".format(new_tpl),
                    title="Đã cập nhật Template",
                )
            return

        if selected_mode == update_label:
            cfg["mode"] = "update"
            save_config(cfg)
            success_msg = run_update_mode(elem_ids, cfg)
        else:
            cfg["mode"] = "create"
            save_config(cfg)
            success_msg = run_create_mode(elem_ids, cfg)
    except Exception as ex:
        tb_lines = traceback.format_exc().strip().splitlines()
        detail_tb = "\n".join(tb_lines[-4:]) if tb_lines else ""
        forms.alert(
            "Đã xảy ra lỗi: {}\n\n{}".format(ex, detail_tb),
            title="Lỗi",
        )
    finally:
        if success_msg:
            restore_overrides(active_view, old_overrides)
            try:
                if tg.HasStarted():
                    tg.Assimilate()
            except Exception:
                pass
        else:
            try:
                if tg.HasStarted():
                    tg.RollBack()
            except Exception:
                restore_overrides(active_view, old_overrides)
        try:
            tg.Dispose()
        except Exception:
            pass
        uidoc.RefreshActiveView()

    if success_msg:
        forms.alert(success_msg, title="Hoàn tất")


if __name__ == "__main__":
    main()
