# -*- coding: utf-8 -*-
from __future__ import unicode_literals

__title__ = "Detail\nItems"
__doc__ = "Tạo mới hoặc cập nhật Detail Item Family từ Detail Line, Filled Region và Masking Region trên view hiện hành."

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

SUPPORTED_VIEW_TYPES = (
    DB.ViewType.FloorPlan,
    DB.ViewType.CeilingPlan,
    DB.ViewType.AreaPlan,
    DB.ViewType.EngineeringPlan,
    DB.ViewType.DraftingView,
    DB.ViewType.Detail,
    DB.ViewType.Section,
    DB.ViewType.Elevation,
    DB.ViewType.Legend,
    DB.ViewType.DrawingSheet,
)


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


class DetailElementFilter(UI.Selection.ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, (DB.DetailCurve, DB.FilledRegion))

    def AllowReference(self, reference, position):
        return False


class DetailItemInstanceFilter(UI.Selection.ISelectionFilter):
    def AllowElement(self, elem):
        if isinstance(elem, DB.FamilyInstance) and elem.Category is not None:
            return (
                elem.Category.BuiltInCategory
                == DB.BuiltInCategory.OST_DetailComponents
            )
        return False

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


def is_valid_elem(el):
    return el is not None and getattr(el, "IsValidObject", True)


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
            if isinstance(el, DB.FilledRegion):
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


def ensure_view_workplane(view):
    if not is_valid_elem(view):
        return
    if view.ViewType not in (
        DB.ViewType.Section,
        DB.ViewType.Elevation,
        DB.ViewType.Detail,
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
        plane = DB.Plane.CreateByNormalAndOrigin(
            view.ViewDirection, view.Origin
        )
        sp = DB.SketchPlane.Create(doc, plane)
        view.SketchPlane = sp
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()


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


def get_or_create_filled_region_type_id(fam_doc, proj_fr_type, fr_type_cache):
    if not is_valid_elem(proj_fr_type):
        return DB.ElementId.InvalidElementId

    type_name = proj_fr_type.Name
    if type_name in fr_type_cache:
        return fr_type_cache[type_name]

    existing_types = (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FilledRegionType)
        .ToElements()
    )
    if not existing_types:
        return DB.ElementId.InvalidElementId

    target_type = None
    for ft in existing_types:
        if is_valid_elem(ft) and ft.Name == type_name:
            target_type = ft
            break

    if target_type is None:
        try:
            target_type = existing_types[0].Duplicate(type_name)
        except Exception:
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

    fr_type_cache[type_name] = target_type.Id
    return target_type.Id


def get_or_create_masking_fallback_type_id(fam_doc, fr_type_cache):
    cache_key = "__MASKING_FALLBACK__"
    if cache_key in fr_type_cache:
        return fr_type_cache[cache_key]

    existing_types = (
        DB.FilteredElementCollector(fam_doc)
        .OfClass(DB.FilledRegionType)
        .ToElements()
    )
    if not existing_types:
        return DB.ElementId.InvalidElementId

    mask_name = "Masking_Region_Auto"
    target_type = None
    for ft in existing_types:
        if is_valid_elem(ft) and ft.Name == mask_name:
            target_type = ft
            break

    if target_type is None:
        try:
            target_type = existing_types[0].Duplicate(mask_name)
        except Exception:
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

    fr_type_cache[cache_key] = target_type.Id
    return target_type.Id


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

        ordered = [flat_curves[0]]
        for idx in range(1, len(flat_curves)):
            prev_end = ordered[-1].GetEndPoint(1)
            cur = flat_curves[idx]
            d0 = prev_end.DistanceTo(cur.GetEndPoint(0))
            d1 = prev_end.DistanceTo(cur.GetEndPoint(1))
            if d1 < d0:
                try:
                    cur = cur.CreateReversed()
                except Exception:
                    pass
            ordered.append(cur)

        new_loop = DB.CurveLoop()
        try:
            for oc in ordered:
                new_loop.Append(oc)
        except Exception:
            try:
                rev_loop = DB.CurveLoop()
                for oc in reversed(ordered):
                    rev_loop.Append(oc.CreateReversed())
                new_loop = rev_loop
            except Exception:
                return None

        if new_loop.IsOpen():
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

    # Nhiều kiểu nét khác nhau (hoặc cần chỉnh từng cạnh) -> xử lý bằng SketchEditScope sau khi Commit
    mixed_edge_tasks.append((region_id, mapped))


def apply_mixed_region_edge_styles_with_sketch(fam_doc, mixed_edge_tasks):
    if not mixed_edge_tasks:
        return

    for region_id, mapped in mixed_edge_tasks:
        region = fam_doc.GetElement(region_id)
        if not is_valid_elem(region):
            continue

        sketch_id = DB.ElementId.InvalidElementId
        try:
            sk_ids = region.GetDependentElements(
                DB.ElementClassFilter(DB.Sketch)
            )
            if sk_ids and sk_ids.Count > 0:
                sketch_id = list(sk_ids)[0]
        except Exception:
            continue

        if sketch_id == DB.ElementId.InvalidElementId:
            continue

        scope = DB.SketchEditScope(fam_doc, "Apply Region Edge Line Styles")
        try:
            if not scope.IsSketchEditingSupported(sketch_id):
                continue
            scope.Start(sketch_id)
            t_sk = DB.Transaction(fam_doc, "Set Region Boundary Line Styles")
            t_sk.Start()
            try:
                sk = fam_doc.GetElement(sketch_id)
                if is_valid_elem(sk):
                    for eid in sk.GetAllElements():
                        nce = fam_doc.GetElement(eid)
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
                                except Exception:
                                    pass
                t_sk.Commit()
            except Exception:
                if t_sk.HasStarted():
                    t_sk.RollBack()
            scope.Commit(IgnoreFailuresPreprocessor())
        except Exception:
            try:
                if scope.IsActive:
                    scope.Cancel()
            except Exception:
                pass
        finally:
            try:
                scope.Dispose()
            except Exception:
                pass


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
        if hasattr(region, "IsMasking"):
            return bool(region.IsMasking)
    except Exception:
        pass
    try:
        if hasattr(region, "IsMaskingRegion"):
            return bool(region.IsMaskingRegion)
    except Exception:
        pass
    try:
        fr_type = doc.GetElement(region.GetTypeId())
        if not is_valid_elem(fr_type):
            return True
    except Exception:
        pass
    return False


def delete_existing_detail_elements(fam_doc):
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
    detail_lines = []
    filled_regions = []
    for eid in elem_ids:
        el = doc.GetElement(eid)
        if not is_valid_elem(el):
            continue
        if isinstance(el, DB.DetailCurve):
            detail_lines.append(el)
        elif isinstance(el, DB.FilledRegion):
            filled_regions.append(el)
    return detail_lines, filled_regions


def draw_elements_in_family(
    fam_doc, elem_ids, ref_transform, clear_existing=False
):
    ref_view = get_family_ref_view(fam_doc)
    if not is_valid_elem(ref_view):
        raise Exception(
            "Không tìm thấy view mặt bằng (Ref. Level) trong Family."
        )

    detail_lines, filled_regions = resolve_fresh_elements(elem_ids)

    inv_tr = ref_transform.Inverse
    short_tol = app.ShortCurveTolerance

    # Trích xuất sẵn toàn bộ dữ liệu hình học & thuộc tính từ Project trước khi sửa fam_doc
    region_payloads = []
    line_payloads = []
    skipped = 0

    for region in sorted(filled_regions, key=lambda r: r.Id.Value):
        try:
            local_loops = build_local_curve_loops(region, inv_tr, short_tol)
            if local_loops is None:
                skipped += 1
                continue
            region_payloads.append(
                {
                    "loops": local_loops,
                    "is_masking": is_region_masking(region),
                    "type_id": region.GetTypeId(),
                    "edge_styles": extract_region_edge_styles(region, inv_tr),
                }
            )
        except Exception:
            skipped += 1

    for dl in detail_lines:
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
        except Exception:
            skipped += 1

    t = DB.Transaction(fam_doc, "Update Detail Elements in Family")
    t.Start()
    try:
        if clear_existing:
            delete_existing_detail_elements(fam_doc)

        style_id_cache = {}
        fr_type_cache = {}
        mixed_edge_tasks = []
        stats = {
            "lines": 0,
            "filled_regions": 0,
            "masking_regions": 0,
            "skipped": skipped,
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
                else:
                    proj_fr_type = doc.GetElement(rp["type_id"])
                    fam_fr_type_id = get_or_create_filled_region_type_id(
                        fam_doc, proj_fr_type, fr_type_cache
                    )
                    if fam_fr_type_id == DB.ElementId.InvalidElementId:
                        stats["skipped"] += 1
                        continue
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
                        else:
                            st_fr.RollBack()
                            stats["skipped"] += 1
                    except Exception:
                        if st_fr.HasStarted():
                            st_fr.RollBack()
                        stats["skipped"] += 1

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
            except Exception:
                stats["skipped"] += 1

        # 2. Tạo Detail Line sau để luôn nằm phía trên Region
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
    if stats["lines"] > 0:
        parts.append("{} Detail Line".format(stats["lines"]))
    if stats["filled_regions"] > 0:
        parts.append("{} Filled Region".format(stats["filled_regions"]))
    if stats["masking_regions"] > 0:
        parts.append("{} Masking Region".format(stats["masking_regions"]))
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

    ensure_view_workplane(active_view)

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

    ref_transform = build_view_transform(
        origin_xyz, active_view.RightDirection, active_view.UpDirection
    )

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
        )
        total_created = (
            stats["lines"]
            + stats["filled_regions"]
            + stats["masking_regions"]
        )
        if total_created == 0:
            forms.alert(
                "Không tạo được đối tượng nào hợp lệ trong Family.",
                title="Cảnh báo",
            )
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

    t = DB.Transaction(doc, "Place Detail Item Family")
    t.Start()
    try:
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()
        doc.Create.NewFamilyInstance(origin_xyz, symbol, active_view)
        t.Commit()
    except Exception as ex:
        if t.HasStarted():
            t.RollBack()
        forms.alert("Lỗi khi đặt Family: {}".format(ex), title="Lỗi")
        return

    uidoc.RefreshActiveView()
    msg = (
        "Đã tạo Family '{}' ({}) và đặt đúng vị trí!\n"
        "(Các đối tượng gốc trong dự án được giữ nguyên.)"
    ).format(fam_name, format_stats_summary(stats))
    if stats["skipped"] > 0:
        msg += "\nLưu ý: Bỏ qua {} đối tượng không hợp lệ hoặc quá ngắn.".format(
            stats["skipped"]
        )
    forms.alert(msg, title="Hoàn tất")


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
                <StackPanel x:Name="ButtonsPanel"/>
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

    try:
        fam_ref = uidoc.Selection.PickObject(
            UI.Selection.ObjectType.Element,
            DetailItemInstanceFilter(),
            "Click chọn Family Detail Item trên view để cập nhật",
        )
    except OperationCanceledException:
        return
    except Exception as ex:
        forms.alert("Lỗi khi chọn Family: {}".format(ex), title="Lỗi")
        return

    fam_inst = doc.GetElement(fam_ref.ElementId)
    if not is_valid_elem(fam_inst) or fam_inst.Symbol is None:
        return

    family = fam_inst.Symbol.Family
    if not is_valid_elem(family) or not family.IsEditable:
        forms.alert("Family này không thể chỉnh sửa.", title="Lỗi")
        return

    family_name = family.Name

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
            return

    ref_transform = fam_inst.GetTotalTransform()
    if abs(ref_transform.Determinant) < 1e-9:
        forms.alert(
            "Hệ tọa độ của Family Instance không hợp lệ.", title="Lỗi"
        )
        return

    fam_doc = doc.EditFamily(family)
    try:
        stats = draw_elements_in_family(
            fam_doc,
            elem_ids,
            ref_transform,
            clear_existing=clear_existing,
        )
        total_created = (
            stats["lines"]
            + stats["filled_regions"]
            + stats["masking_regions"]
        )
        if total_created == 0 and not clear_existing:
            forms.alert(
                "Không có đối tượng nào hợp lệ để thêm vào Family.",
                title="Cảnh báo",
            )
            return
        fam_doc.LoadFamily(doc, FamilyLoadOptions())
    finally:
        try:
            fam_doc.Close(False)
        except Exception:
            pass

    uidoc.RefreshActiveView()
    mode_text = "Thay thế (ghi đè)" if clear_existing else "Thêm vào"
    msg = (
        "Đã cập nhật {} vào Family '{}' ({}).\n"
        "(Các đối tượng gốc trong dự án được giữ nguyên.)"
    ).format(format_stats_summary(stats), family_name, mode_text)
    if stats["skipped"] > 0:
        msg += "\nLưu ý: Bỏ qua {} đối tượng không hợp lệ hoặc quá ngắn.".format(
            stats["skipped"]
        )
    forms.alert(msg, title="Hoàn tất")


def get_selected_detail_element_ids():
    elem_ids = []

    pre_ids = uidoc.Selection.GetElementIds()
    if pre_ids and pre_ids.Count > 0:
        for eid in pre_ids:
            el = doc.GetElement(eid)
            if is_valid_elem(el) and isinstance(
                el, (DB.DetailCurve, DB.FilledRegion)
            ):
                elem_ids.append(el.Id)
        if elem_ids:
            return elem_ids

    try:
        refs = uidoc.Selection.PickObjects(
            UI.Selection.ObjectType.Element,
            DetailElementFilter(),
            "Quét chọn Detail Line, Filled Region hoặc Masking Region (Ctrl: thêm, Shift: bớt), sau đó bấm Finish",
        )
    except OperationCanceledException:
        return []
    except Exception:
        return []

    for r in refs:
        el = doc.GetElement(r.ElementId)
        if is_valid_elem(el) and isinstance(
            el, (DB.DetailCurve, DB.FilledRegion)
        ):
            elem_ids.append(el.Id)

    return elem_ids


def describe_selection(elem_ids):
    detail_lines, filled_regions = resolve_fresh_elements(elem_ids)
    n_lines = len(detail_lines)
    n_mask = sum(1 for r in filled_regions if is_region_masking(r))
    n_fill = len(filled_regions) - n_mask
    total = n_lines + n_fill + n_mask

    parts = []
    if n_lines > 0:
        parts.append("{} Detail Line".format(n_lines))
    if n_fill > 0:
        parts.append("{} Filled Region".format(n_fill))
    if n_mask > 0:
        parts.append("{} Masking Region".format(n_mask))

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

    if (
        not is_valid_elem(active_view)
        or active_view.ViewType not in SUPPORTED_VIEW_TYPES
    ):
        forms.alert(
            "View hiện hành không hỗ trợ thao tác với Detail Line / Region / Detail Item.",
            title="Không hỗ trợ View",
        )
        return

    cfg = load_config()
    elem_ids = get_selected_detail_element_ids()
    if not elem_ids:
        return

    old_overrides = set_green_override(active_view, elem_ids)

    try:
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
            run_update_mode(elem_ids, cfg)
        else:
            cfg["mode"] = "create"
            save_config(cfg)
            run_create_mode(elem_ids, cfg)
    except Exception as ex:
        tb_lines = traceback.format_exc().strip().splitlines()
        detail_tb = "\n".join(tb_lines[-4:]) if tb_lines else ""
        forms.alert(
            "Đã xảy ra lỗi: {}\n\n{}".format(ex, detail_tb),
            title="Lỗi",
        )
    finally:
        restore_overrides(active_view, old_overrides)
        uidoc.RefreshActiveView()


if __name__ == "__main__":
    main()
