# -*- coding: utf-8 -*-
"""
Copy Project / Shared Parameter (từ Project hiện tại hoặc file Revit Link)
sang Family được chọn (Revit 2024 - pyRevit 7.0).
- Single-file script.py (không cần ui.xaml)
- Hỗ trợ đọc cả Project Parameter & Shared Parameter (kể cả biến bị mờ) từ Host và mọi file Revit Link đang load
- Giữ nguyên GUID gốc của Shared Parameter khi ghi vào file .txt và nạp vào Family
- Hỗ trợ mọi Loadable Family: Room Tag, Area Tag, Space Tag, Independent Tag, FamilyInstance...
- Chọn đối tượng trực tiếp bằng PickObjects (Finish / Cancel)
- Highlight xanh lá RGB(0, 255, 0) các đối tượng đã chọn
- Tự nhớ nguồn file và danh sách parameter đã chọn ở lần chạy trước
"""

from __future__ import unicode_literals

import os
import tempfile
from pyrevit import revit, DB, UI, forms, script

doc = revit.doc
uidoc = revit.uidoc
app = doc.Application
output = script.get_output()
config = script.get_config()


# ------------------------------------------------------------------------------
# 1. Helper Functions & Classes (Selection Filter & Family Load Options)
# ------------------------------------------------------------------------------
def get_id_val(elem_id):
    if elem_id is None:
        return -1
    try:
        return int(elem_id.Value)
    except Exception:
        try:
            return int(elem_id.IntegerValue)
        except Exception:
            return -1


def is_empty_forge_type(ftype):
    if ftype is None:
        return True
    try:
        return ftype.Empty()
    except Exception:
        return False


def get_editable_family(elem):
    """Lấy DB.Family có thể chỉnh sửa từ RoomTag, AreaTag, SpaceTag, IndependentTag, FamilyInstance..."""
    if elem is None:
        return None

    symbol = None
    for attr in ("RoomTagType", "AreaTagType", "SpaceTagType", "Symbol"):
        if hasattr(elem, attr):
            try:
                symbol = getattr(elem, attr)
            except Exception:
                symbol = None
            if symbol is not None:
                break

    if symbol is None:
        try:
            type_id = elem.GetTypeId()
            if type_id is not None and type_id != DB.ElementId.InvalidElementId:
                elem_type = elem.Document.GetElement(type_id)
                if isinstance(elem_type, DB.FamilySymbol):
                    symbol = elem_type
        except Exception:
            symbol = None

    if symbol is not None and hasattr(symbol, "Family"):
        fam = symbol.Family
        if fam is not None and fam.IsEditable:
            return fam
    return None


class EditableFamilyFilter(UI.Selection.ISelectionFilter):
    """Cho phép chọn Loadable Family: Room Tag, Tag các loại, FamilyInstance..."""
    def AllowElement(self, elem):
        return get_editable_family(elem) is not None

    def AllowReference(self, ref, point):
        return False


class CustomFamilyLoadOptions(DB.IFamilyLoadOptions):
    """Tự động ghi đè Family và giữ/cập nhật giá trị parameter khi load lại."""
    def OnFamilyFound(self, familyInUse, overwriteParameterValues):
        overwriteParameterValues.Value = True
        return True

    def OnSharedFamilyFound(self, sharedFamily, familyInUse, source, overwriteParameterValues):
        try:
            source.Value = DB.FamilySource.Family
        except Exception:
            pass
        overwriteParameterValues.Value = True
        return True


class ParamListItem(forms.TemplateListItem):
    """Bọc item cho SelectFromList để tự động tick sẵn lựa chọn lần trước."""
    def __init__(self, orig_item, checked=False, show_source=False):
        self._show_source = show_source
        super(ParamListItem, self).__init__(orig_item, checked=checked)

    @property
    def name(self):
        if self._show_source:
            return "[{}] {}".format(self.item["source_short"], self.item["display"])
        return self.item["display"]


# ------------------------------------------------------------------------------
# 2. Visual Highlight (RGB 0, 255, 0)
# ------------------------------------------------------------------------------
def highlight_elements(view, elem_ids, enable=True):
    if not elem_ids or view is None:
        return
    ogs = DB.OverrideGraphicSettings()
    if enable:
        green = DB.Color(0, 255, 0)
        ogs.SetProjectionLineColor(green)
        ogs.SetCutLineColor(green)
        ogs.SetSurfaceForegroundPatternColor(green)
    t = DB.Transaction(doc, "Highlight Selected Families")
    try:
        t.Start()
        for eid in elem_ids:
            view.SetElementOverrides(eid, ogs)
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()


# ------------------------------------------------------------------------------
# 3. Đọc danh sách Project / Shared Parameters từ Host & Revit Link
# ------------------------------------------------------------------------------
def get_loaded_link_docs():
    """Trả về danh sách (link_title, link_doc) của các file Revit Link đang load (không trùng lặp)."""
    links = []
    seen_keys = set()
    collector = DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance)
    for inst in collector:
        try:
            ldoc = inst.GetLinkDocument()
        except Exception:
            ldoc = None
        if ldoc is None:
            continue
        key = ldoc.PathName or ldoc.Title or inst.Name
        if key in seen_keys:
            continue
        seen_keys.add(key)
        title = ldoc.Title or inst.Name
        links.append((title, ldoc))
    links.sort(key=lambda x: x[0].lower())
    return links


def format_categories(binding):
    cat_names = []
    try:
        for cat in binding.Categories:
            if cat is not None and cat.Name:
                cat_names.append(cat.Name)
    except Exception:
        pass
    cat_names.sort(key=lambda x: x.lower())
    if not cat_names:
        return ""
    if len(cat_names) <= 2:
        return ", ".join(cat_names)
    return "{}, {} (+{})".format(cat_names[0], cat_names[1], len(cat_names) - 2)


def get_parameters_from_doc(target_doc, source_label, source_short):
    """Đọc toàn bộ Project Parameter và SharedParameterElement từ một Document (Host hoặc Link)."""
    params_info = []
    seen_def_ids = set()
    seen_guids = set()

    # 3.1. Duyệt ParameterBindings (Project Parameters & Shared Project Parameters)
    try:
        bindings = target_doc.ParameterBindings
        it = bindings.ForwardIterator()
        it.Reset()
    except Exception:
        it = None

    while it is not None and it.MoveNext():
        defn = it.Key
        binding = it.Current
        if not defn or not binding:
            continue

        is_instance = isinstance(binding, DB.InstanceBinding)
        param_name = defn.Name

        try:
            data_type = defn.GetDataType()
        except Exception:
            data_type = None
        if is_empty_forge_type(data_type):
            data_type = DB.SpecTypeId.String.Text

        try:
            group_type = defn.GetGroupTypeId()
        except Exception:
            group_type = None
        if is_empty_forge_type(group_type):
            group_type = DB.GroupTypeId.Data

        shared_elem = None
        guid = None
        if isinstance(defn, DB.InternalDefinition):
            def_id_val = get_id_val(defn.Id)
            if def_id_val != -1:
                seen_def_ids.add(def_id_val)
            pe = target_doc.GetElement(defn.Id)
            if isinstance(pe, DB.SharedParameterElement):
                shared_elem = pe
                guid = pe.GuidValue
                seen_guids.add(str(guid))

        cat_text = format_categories(binding)
        meta_parts = [
            "Instance" if is_instance else "Type",
            "Shared" if shared_elem else "Project"
        ]
        if cat_text:
            meta_parts.append(cat_text)

        params_info.append({
            "name": param_name,
            "is_instance": is_instance,
            "data_type": data_type,
            "group_type": group_type,
            "is_shared": shared_elem is not None,
            "guid": guid,
            "source_label": source_label,
            "source_short": source_short,
            "display": "{} [{}]".format(param_name, " | ".join(meta_parts))
        })

    # 3.2. Quét thêm SharedParameterElement tự do (Shared Parameter nằm trong Family của Host/Link)
    try:
        sp_elems = DB.FilteredElementCollector(target_doc).OfClass(DB.SharedParameterElement)
    except Exception:
        sp_elems = []

    for spe in sp_elems:
        try:
            spe_id_val = get_id_val(spe.Id)
            guid = spe.GuidValue
            guid_str = str(guid)
            if spe_id_val in seen_def_ids or guid_str in seen_guids:
                continue

            defn = spe.GetDefinition()
            if defn is None or not defn.Name:
                continue

            try:
                data_type = defn.GetDataType()
            except Exception:
                data_type = None
            if is_empty_forge_type(data_type):
                data_type = DB.SpecTypeId.String.Text

            try:
                group_type = defn.GetGroupTypeId()
            except Exception:
                group_type = None
            if is_empty_forge_type(group_type):
                group_type = DB.GroupTypeId.Data

            seen_def_ids.add(spe_id_val)
            seen_guids.add(guid_str)

            params_info.append({
                "name": defn.Name,
                "is_instance": True,
                "data_type": data_type,
                "group_type": group_type,
                "is_shared": True,
                "guid": guid,
                "source_label": source_label,
                "source_short": source_short,
                "display": "{} [Instance | Shared (Family)]".format(defn.Name)
            })
        except Exception:
            continue

    params_info.sort(key=lambda x: x["name"].lower())
    return params_info


# ------------------------------------------------------------------------------
# 4. Lấy hoặc tạo ExternalDefinition trong Shared Parameter File
# ------------------------------------------------------------------------------
def ensure_shared_param_file():
    sp_file = app.OpenSharedParameterFile()
    if sp_file is not None:
        return sp_file

    # Nếu project chưa gắn file Shared Parameter, hỏi người dùng chọn hoặc tạo mới
    sp_path = forms.save_file(file_ext="txt", default_name="SharedParameters_PyRevit.txt")
    if not sp_path:
        return None
    if not os.path.exists(sp_path):
        with open(sp_path, "w") as f:
            f.write("")
    app.SharedParametersFilename = sp_path
    return app.OpenSharedParameterFile()


def create_temp_external_def(p_info, temp_files_to_cleanup):
    """Tạo ExternalDefinition trong file tạm khi file Shared Parameter hiện tại bị trùng tên khác GUID."""
    tmp_fd, tmp_path = tempfile.mkstemp(prefix="pyrevit_sp_", suffix=".txt")
    os.close(tmp_fd)
    temp_files_to_cleanup.append(tmp_path)

    app.SharedParametersFilename = tmp_path
    tmp_sp_file = app.OpenSharedParameterFile()
    grp = tmp_sp_file.Groups.Create("Copied_From_Project")
    options = DB.ExternalDefinitionCreationOptions(p_info["name"], p_info["data_type"])
    options.Visible = True
    if p_info["guid"] is not None:
        options.GUID = p_info["guid"]
    return grp.Definitions.Create(options)


def get_or_create_external_def(sp_file, p_info, orig_sp_path, temp_files_to_cleanup):
    """Tìm ExternalDefinition theo GUID (nếu là Shared) hoặc tên; nếu chưa có thì tạo mới."""
    # 1. Tìm theo GUID nếu là Shared Parameter
    if p_info["guid"] is not None:
        for grp in sp_file.Groups:
            for d in grp.Definitions:
                if hasattr(d, "GUID") and d.GUID == p_info["guid"]:
                    return d

    # 2. Nếu không phải Shared (chưa có GUID), tìm theo tên trong tất cả các Group
    if p_info["guid"] is None:
        for grp in sp_file.Groups:
            d = grp.Definitions.get_Item(p_info["name"])
            if d is not None:
                return d

    # 3. Nếu chưa có trong file .txt -> tạo mới trong group "Copied_From_Project"
    group_name = "Copied_From_Project"
    grp = sp_file.Groups.get_Item(group_name)
    if grp is None:
        grp = sp_file.Groups.Create(group_name)

    options = DB.ExternalDefinitionCreationOptions(p_info["name"], p_info["data_type"])
    options.Visible = True
    if p_info["guid"] is not None:
        options.GUID = p_info["guid"]

    try:
        return grp.Definitions.Create(options)
    except Exception:
        # Trường hợp Shared Parameter bị trùng tên với một parameter khác GUID trong file .txt hiện tại
        if p_info["guid"] is not None:
            ext_def = create_temp_external_def(p_info, temp_files_to_cleanup)
            if orig_sp_path:
                app.SharedParametersFilename = orig_sp_path
            return ext_def
        raise


# ------------------------------------------------------------------------------
# 5. Main Execution
# ------------------------------------------------------------------------------
def main():
    # Bước 1: Quét Parameter từ Host và tất cả file Revit Link đang load
    last_selected = set(getattr(config, "last_selected_params", []) or [])
    last_source = getattr(config, "last_param_source", None)

    host_title = doc.Title or "Current Project"
    host_label = "Host: {}".format(host_title)
    host_params = get_parameters_from_doc(doc, host_label, "Host")

    link_docs = get_loaded_link_docs()
    groups = {}
    all_combined = []

    if host_params:
        groups[host_label] = [
            ParamListItem(p, checked=(p["name"] in last_selected), show_source=False)
            for p in host_params
        ]
        all_combined.extend(host_params)

    for link_title, ldoc in link_docs:
        link_label = "Link: {}".format(link_title)
        link_params = get_parameters_from_doc(ldoc, link_label, "Link: " + link_title)
        if link_params:
            groups[link_label] = [
                ParamListItem(p, checked=(p["name"] in last_selected), show_source=False)
                for p in link_params
            ]
            all_combined.extend(link_params)

    if not groups:
        forms.alert(
            "Không tìm thấy Project Parameter hay Shared Parameter nào trong Project và các file Revit Link.",
            exitscript=True
        )

    if len(groups) > 1:
        all_label = "Tất cả (Host + Revit Link)"
        all_combined.sort(key=lambda x: (x["name"].lower(), x["source_short"].lower()))
        groups[all_label] = [
            ParamListItem(p, checked=(p["name"] in last_selected), show_source=True)
            for p in all_combined
        ]
        default_grp = last_source if last_source in groups else (
            host_label if host_label in groups else sorted(groups.keys())[0]
        )
        selected_raw = forms.SelectFromList.show(
            groups,
            title="Chọn Parameter cần copy sang Family (Host / Revit Link)",
            group_selector_title="Nguồn file:",
            default_group=default_grp,
            multiselect=True,
            button_name="Tiếp tục chọn Family"
        )
    else:
        only_items = list(groups.values())[0]
        selected_raw = forms.SelectFromList.show(
            only_items,
            title="Chọn Parameter cần copy sang Family",
            multiselect=True,
            button_name="Tiếp tục chọn Family"
        )

    if not selected_raw:
        return

    selected_params = [
        x.item if isinstance(x, forms.TemplateListItem) else x
        for x in selected_raw
    ]

    # Lưu cấu hình cho lần sau
    config.last_selected_params = [p["name"] for p in selected_params]
    sources_used = {p["source_label"] for p in selected_params}
    if len(sources_used) == 1:
        config.last_param_source = list(sources_used)[0]
    elif len(groups) > 1:
        config.last_param_source = "Tất cả (Host + Revit Link)"
    script.save_config()

    # Bước 2: Chọn đối tượng Family / Room Tag trực tiếp trên view (PickObjects)
    try:
        refs = uidoc.Selection.PickObjects(
            UI.Selection.ObjectType.Element,
            EditableFamilyFilter(),
            "Chọn Room Tag / Tag / Family cần thêm parameter (nhấn Finish để xác nhận)"
        )
    except Exception:
        return

    if not refs:
        return

    elem_ids = [r.ElementId for r in refs]
    active_view = doc.ActiveView
    highlight_elements(active_view, elem_ids, enable=True)

    # Gom các Family duy nhất (lưu sẵn ElementId & Name để không bị InvalidObjectException sau LoadFamily)
    families_info = []
    seen_fids = set()
    for eid in elem_ids:
        elem = doc.GetElement(eid)
        fam = get_editable_family(elem)
        if fam is not None:
            fid = get_id_val(fam.Id)
            if fid not in seen_fids:
                seen_fids.add(fid)
                families_info.append((fam.Id, fam.Name))

    if not families_info:
        forms.alert("Không có Loadable Family hợp lệ nào (có thể bạn chọn Family không cho phép Edit).", exitscript=True)

    # Bước 3: Chuẩn bị file Shared Parameter
    sp_file = ensure_shared_param_file()
    if sp_file is None:
        forms.alert("Cần một file Shared Parameter (.txt) để thực hiện copy.", exitscript=True)

    orig_sp_path = app.SharedParametersFilename
    temp_files_to_cleanup = []
    ext_defs = []

    try:
        for p_info in selected_params:
            try:
                ext_def = get_or_create_external_def(
                    sp_file, p_info, orig_sp_path, temp_files_to_cleanup
                )
                ext_defs.append((p_info, ext_def))
            except Exception as ex:
                output.print_md("**Lỗi tạo ExternalDefinition cho `{}`:** {}".format(p_info["name"], ex))

        if not ext_defs:
            forms.alert("Không thể chuẩn bị định nghĩa parameter nào.", exitscript=True)

        if orig_sp_path:
            output.print_md("**File Shared Parameter (.txt):** `{}`".format(orig_sp_path))

        # Bước 4: Mở từng Family (bao gồm Room Tag), thêm Parameter và Load lại vào Project
        load_opts = CustomFamilyLoadOptions()
        success_count = 0

        for fam_id, fam_name in families_info:
            fam_doc = None
            t_fam = None
            added_names = []
            skipped_names = []
            failed_msgs = []
            try:
                fam = doc.GetElement(fam_id)
                if fam is None or not fam.IsEditable:
                    output.print_md("- **{}**: Lỗi - Không thể truy cập Family.".format(fam_name))
                    continue

                fam_doc = doc.EditFamily(fam)
                fm = fam_doc.FamilyManager

                # Kiểm tra parameter đã tồn tại trong Family (theo tên hoặc GUID)
                existing_names = set()
                existing_guids = set()
                for fp in fm.Parameters:
                    if fp.Definition is not None:
                        existing_names.add(fp.Definition.Name)
                    try:
                        if fp.IsShared:
                            existing_guids.add(fp.GUID)
                    except Exception:
                        pass

                t_fam = DB.Transaction(fam_doc, "Add Parameters from Project")
                t_fam.Start()
                for p_info, ext_def in ext_defs:
                    p_name = p_info["name"]
                    ext_guid = getattr(ext_def, "GUID", None)
                    if p_name in existing_names or (ext_guid is not None and ext_guid in existing_guids):
                        skipped_names.append(p_name)
                        continue
                    try:
                        fm.AddParameter(ext_def, p_info["group_type"], p_info["is_instance"])
                        added_names.append(p_name)
                        existing_names.add(p_name)
                        if ext_guid is not None:
                            existing_guids.add(ext_guid)
                    except Exception:
                        try:
                            fm.AddParameter(ext_def, DB.GroupTypeId.Data, p_info["is_instance"])
                            added_names.append(p_name)
                            existing_names.add(p_name)
                            if ext_guid is not None:
                                existing_guids.add(ext_guid)
                        except Exception as add_ex:
                            failed_msgs.append("{}: {}".format(p_name, add_ex))
                t_fam.Commit()

                if added_names:
                    fam_doc.LoadFamily(doc, load_opts)
                    success_count += 1
                    msg = "- **{}**: Đã thêm `{}`".format(fam_name, ", ".join(added_names))
                    if skipped_names:
                        msg += " (bỏ qua trùng: `{}`)".format(", ".join(skipped_names))
                    if failed_msgs:
                        msg += " (lỗi: {})".format("; ".join(failed_msgs))
                    output.print_md(msg)
                elif failed_msgs:
                    output.print_md("- **{}**: Lỗi - {}".format(fam_name, "; ".join(failed_msgs)))
                else:
                    output.print_md("- **{}**: Bỏ qua (các parameter đã tồn tại sẵn).".format(fam_name))

            except Exception as ex:
                if t_fam is not None:
                    try:
                        if t_fam.HasStarted():
                            t_fam.RollBack()
                    except Exception:
                        pass
                output.print_md("- **{}**: Lỗi - {}".format(fam_name, ex))
            finally:
                if fam_doc is not None:
                    try:
                        fam_doc.Close(False)
                    except Exception:
                        pass
    finally:
        if orig_sp_path:
            try:
                app.SharedParametersFilename = orig_sp_path
            except Exception:
                pass
        for tmp_path in temp_files_to_cleanup:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    # Giữ hoặc tắt highlight xanh lá sau khi hoàn tất (mở comment dòng dưới nếu muốn tự xóa màu)
    # highlight_elements(active_view, elem_ids, enable=False)

    forms.alert(
        "Hoàn tất!\nĐã cập nhật {}/{} Family.\nXem chi tiết trong cửa sổ Output.".format(
            success_count, len(families_info)
        ),
        title="Copy Project Parameter to Family"
    )


if __name__ == "__main__":
    main()
