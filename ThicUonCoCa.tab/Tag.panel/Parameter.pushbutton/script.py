# -*- coding: utf-8 -*-
"""
Copy Project Parameter sang Family được chọn (Revit 2024 - pyRevit 7.0).
- Single-file script.py (không cần ui.xaml)
- Hỗ trợ mọi Loadable Family: Room Tag, Area Tag, Space Tag, Independent Tag, FamilyInstance...
- Chọn đối tượng trực tiếp bằng PickObjects (Finish / Cancel)
- Highlight xanh lá RGB(0, 255, 0) các đối tượng đã chọn
- Tự nhớ danh sách parameter đã chọn ở lần chạy trước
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
    @property
    def name(self):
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
# 3. Đọc danh sách Project Parameters từ Document
# ------------------------------------------------------------------------------
def get_project_parameters():
    """Trả về list dict chứa thông tin các Project Parameter (Instance/Type)."""
    params_info = []
    bindings = doc.ParameterBindings
    it = bindings.ForwardIterator()
    it.Reset()

    while it.MoveNext():
        defn = it.Key
        binding = it.Current
        if not defn or not binding:
            continue

        is_instance = isinstance(binding, DB.InstanceBinding)
        param_name = defn.Name

        # Lấy DataType (SpecTypeId) và GroupTypeId chuẩn Revit 2024
        try:
            data_type = defn.GetDataType()
        except Exception:
            data_type = DB.SpecTypeId.String.Text

        try:
            group_type = defn.GetGroupTypeId()
        except Exception:
            group_type = DB.GroupTypeId.Data

        # Kiểm tra xem có phải Shared Parameter không
        shared_elem = None
        guid = None
        if isinstance(defn, DB.InternalDefinition):
            pe = doc.GetElement(defn.Id)
            if isinstance(pe, DB.SharedParameterElement):
                shared_elem = pe
                guid = pe.GuidValue

        params_info.append({
            "name": param_name,
            "is_instance": is_instance,
            "data_type": data_type,
            "group_type": group_type,
            "is_shared": shared_elem is not None,
            "guid": guid,
            "display": "{} [{} | {}]".format(
                param_name,
                "Instance" if is_instance else "Type",
                "Shared" if shared_elem else "Project"
            )
        })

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
    # Bước 1: Lấy danh sách Project Parameters
    all_params = get_project_parameters()
    if not all_params:
        forms.alert("Project hiện tại không có Project Parameter nào để copy.", exitscript=True)

    # Khôi phục lựa chọn gần nhất (tự tick sẵn trong danh sách)
    last_selected = set(getattr(config, "last_selected_params", []) or [])
    list_items = [
        ParamListItem(p, checked=(p["name"] in last_selected))
        for p in all_params
    ]

    selected_raw = forms.SelectFromList.show(
        list_items,
        title="Chọn Project Parameter cần copy sang Family",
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
