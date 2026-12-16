# -*- coding: utf-8 -*-
import os
import clr

clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Category,
    ElementId,
    FilteredElementCollector,
    OverrideGraphicSettings,
    Transaction,
    View,
    ViewSchedule,
)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import forms
from System.Windows.Media import BrushConverter


TOOL_TITLE = u"Halftone"

CATEGORY_SPECS = [
    {
        "key": "furniture",
        "label": u"Furniture",
        "bic_name": "OST_Furniture",
    },
    {
        "key": "furniture_systems",
        "label": u"Furniture Systems",
        "bic_name": "OST_FurnitureSystems",
    },
    {
        "key": "plumbing_fixtures",
        "label": u"Plumbing Fixtures",
        "bic_name": "OST_PlumbingFixtures",
    },
    {
        "key": "plumbing_equipment",
        "label": u"Plumbing Equipment",
        "bic_name": "OST_PlumbingEquipment",
    },
    {
        "key": "casework",
        "label": u"Casework",
        "bic_name": "OST_Casework",
    },
    {
        "key": "generic_model",
        "label": u"Generic Models",
        "bic_name": "OST_GenericModel",
    },
    {
        "key": "electrical_fixtures",
        "label": u"Electrical Fixtures",
        "bic_name": "OST_ElectricalFixtures",
    },
    {
        "key": "electrical_equipment",
        "label": u"Electrical Equipment",
        "bic_name": "OST_ElectricalEquipment",
    },
    {
        "key": "mechanical_equipment",
        "label": u"Mechanical Equipment",
        "bic_name": "OST_MechanicalEquipment",
    },
    {
        "key": "medical_equipment",
        "label": u"Medical Equipment",
        "bic_name": "OST_MedicalEquipment",
    },
]

_BRUSH_CONVERTER = BrushConverter()


def make_brush(hex_color):
    return _BRUSH_CONVERTER.ConvertFromString(hex_color)


def get_id_val(elem_id):
    """Lấy giá trị số của ElementId tương thích cả Revit cũ và Revit 2024+."""
    if elem_id is None:
        return -1
    if hasattr(elem_id, "Value"):
        return elem_id.Value
    return elem_id.IntegerValue


def is_valid_element_id(elem_id):
    if elem_id is None:
        return False
    return elem_id != ElementId.InvalidElementId and get_id_val(elem_id) != -1


def is_model_vg_controlled_by_template(view_template):
    """
    Kiểm tra View Template có đang bật 'Include' cho mục V/G Overrides Model hay không.
    - Trả về True nếu Template kiểm soát V/G Overrides Model -> phải chỉnh trên Template.
    - Trả về False nếu mục đó không được Include -> chỉnh trực tiếp trên View hiện hành.
    """
    if view_template is None or not view_template.IsValidObject:
        return False

    model_param_int = int(BuiltInParameter.VIS_GRAPHICS_MODEL)
    try:
        template_param_ids = set(
            get_id_val(pid) for pid in view_template.GetTemplateParameterIds()
        )
        non_controlled_ids = set(
            get_id_val(pid) for pid in view_template.GetNonControlledTemplateParameterIds()
        )
        if template_param_ids and model_param_int not in template_param_ids:
            return False
        return model_param_int not in non_controlled_ids
    except Exception:
        # Mặc định an toàn: nếu có View Template mà không đọc được danh sách non-controlled,
        # ưu tiên áp dụng trên Template để tránh lỗi bị khóa V/G trên View.
        return True


def count_views_using_template(doc, template_id):
    """Đếm số view thực (không phải template) đang sử dụng View Template này."""
    target_val = get_id_val(template_id)
    count = 0
    try:
        for v in FilteredElementCollector(doc).OfClass(View).ToElements():
            if v is None or not v.IsValidObject or v.IsTemplate:
                continue
            if get_id_val(v.ViewTemplateId) == target_val:
                count += 1
    except Exception:
        pass
    return count


def resolve_target_view(doc, active_view):
    """
    Xác định đối tượng View đích cần thay đổi V/G Overrides Model (Halftone):
    - Trả về dict:
      {
          "target_view": View hoặc ViewTemplate,
          "mode": "is_template" | "template_controlled" | "template_uncontrolled" | "no_template",
          "template_view": ViewTemplate hoặc None,
          "template_view_count": int,
      }
    """
    if active_view.IsTemplate:
        return {
            "target_view": active_view,
            "mode": "is_template",
            "template_view": active_view,
            "template_view_count": count_views_using_template(doc, active_view.Id),
        }

    vt_id = active_view.ViewTemplateId
    if is_valid_element_id(vt_id):
        vt = doc.GetElement(vt_id)
        if isinstance(vt, View) and vt.IsValidObject:
            if is_model_vg_controlled_by_template(vt):
                return {
                    "target_view": vt,
                    "mode": "template_controlled",
                    "template_view": vt,
                    "template_view_count": count_views_using_template(doc, vt.Id),
                }
            return {
                "target_view": active_view,
                "mode": "template_uncontrolled",
                "template_view": vt,
                "template_view_count": 0,
            }

    return {
        "target_view": active_view,
        "mode": "no_template",
        "template_view": None,
        "template_view_count": 0,
    }


def read_category_states(doc, target_view):
    """Đọc trạng thái Halftone hiện tại của các Model Category trên target_view."""
    states = {}
    for spec in CATEGORY_SPECS:
        key = spec["key"]
        bic = getattr(BuiltInCategory, spec["bic_name"], None)
        cat = None
        if bic is not None:
            try:
                cat = Category.GetCategory(doc, bic)
            except Exception:
                cat = None

        cat_id = cat.Id if cat is not None else None
        cat_name = cat.Name if (cat is not None and cat.Name) else spec["label"]

        supported = False
        is_halftone = False
        if cat_id is not None:
            try:
                supported = bool(target_view.IsCategoryOverridable(cat_id))
            except Exception:
                supported = False

            if supported:
                try:
                    ogs = target_view.GetCategoryOverrides(cat_id)
                    is_halftone = bool(ogs.Halftone) if ogs is not None else False
                except Exception:
                    supported = False

        states[key] = {
            "key": key,
            "label": spec["label"],
            "cat_id": cat_id,
            "cat_name": cat_name,
            "supported": supported,
            "is_halftone": is_halftone,
        }
    return states


class HalftoneWindow(forms.WPFWindow):
    def __init__(self, xaml_path, active_view, target_info, cat_states):
        forms.WPFWindow.__init__(self, xaml_path)

        self._active_view = active_view
        self._target_info = target_info
        self._cat_states = cat_states
        self.result_plan = None

        self._row_controls = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            self._row_controls[key] = (
                getattr(self, "txt_{}_name".format(key)),
                getattr(self, "bdg_{}".format(key)),
                getattr(self, "txt_{}_state".format(key)),
                getattr(self, "rb_{}_off".format(key)),
                getattr(self, "rb_{}_on".format(key)),
            )

        self._populate_header()
        self._populate_rows()
        self._bind_events()

    def _populate_header(self):
        self.txt_view_name.Text = u"View hiện hành: {}".format(self._active_view.Name)

        mode = self._target_info["mode"]
        vt = self._target_info["template_view"]
        vt_count = self._target_info["template_view_count"]

        if mode in ("template_controlled", "is_template") and vt is not None:
            self.brd_scope_badge.Background = make_brush("#FCE3EE")
            self.brd_scope_badge.BorderBrush = make_brush("#F3A6C8")
            self.txt_scope_badge.Foreground = make_brush("#B80D57")
            self.txt_scope_badge.Text = u"TEMPLATE"
            if vt_count > 1:
                self.txt_target_info.Text = u"Áp dụng vào View Template: {} ({} view đang dùng)".format(
                    vt.Name, vt_count
                )
            else:
                self.txt_target_info.Text = u"Áp dụng vào View Template: {}".format(vt.Name)
        elif mode == "template_uncontrolled" and vt is not None:
            self.brd_scope_badge.Background = make_brush("#E6F7F1")
            self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
            self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
            self.txt_scope_badge.Text = u"VIEW"
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (Template '{}' không khóa V/G Model)".format(
                vt.Name
            )
        else:
            self.brd_scope_badge.Background = make_brush("#E6F7F1")
            self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
            self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
            self.txt_scope_badge.Text = u"VIEW"
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (View Template: <None>)"

    def _populate_rows(self):
        supported_count = 0
        halftone_count = 0

        for spec in CATEGORY_SPECS:
            key = spec["key"]
            info = self._cat_states[key]
            txt_name, bdg, txt_state, rb_off, rb_on = self._row_controls[key]

            if info["cat_name"] and info["cat_name"].strip().lower() != info["label"].strip().lower():
                txt_name.Text = u"{} ({})".format(info["label"], info["cat_name"])
            else:
                txt_name.Text = info["label"]

            if not info["supported"]:
                bdg.Background = make_brush("#F1F5F9")
                bdg.BorderBrush = make_brush("#CBD5E1")
                txt_state.Foreground = make_brush("#64748B")
                txt_state.Text = u"Không hỗ trợ"
                rb_off.IsEnabled = False
                rb_on.IsEnabled = False
                continue

            supported_count += 1
            if info["is_halftone"]:
                halftone_count += 1
                bdg.Background = make_brush("#FCE3EE")
                bdg.BorderBrush = make_brush("#F3A6C8")
                txt_state.Foreground = make_brush("#B80D57")
                txt_state.Text = u"Đang bật"
                rb_on.IsChecked = True
            else:
                bdg.Background = make_brush("#E6F7F1")
                bdg.BorderBrush = make_brush("#7CE0BE")
                txt_state.Foreground = make_brush("#1B6E5E")
                txt_state.Text = u"Đang tắt"
                rb_off.IsChecked = True

        self.txt_summary.Text = u"Đang bật Halftone: {}/{} đối tượng. Chọn từng mục rồi bấm Áp dụng.".format(
            halftone_count, supported_count
        )

    def _bind_events(self):
        self.btn_halftone_all.Click += self.on_halftone_all
        self.btn_normal_all.Click += self.on_normal_all
        self.btn_toggle_all.Click += self.on_toggle_all
        self.btn_apply.Click += self.on_apply
        self.btn_cancel.Click += self.on_cancel

    def on_halftone_all(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            if self._cat_states[key]["supported"]:
                plan[key] = True
        self.result_plan = plan
        self.DialogResult = True
        self.Close()

    def on_normal_all(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            if self._cat_states[key]["supported"]:
                plan[key] = False
        self.result_plan = plan
        self.DialogResult = True
        self.Close()

    def on_toggle_all(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            info = self._cat_states[key]
            if info["supported"]:
                plan[key] = not info["is_halftone"]
        self.result_plan = plan
        self.DialogResult = True
        self.Close()

    def on_apply(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            if not self._cat_states[key]["supported"]:
                continue
            _, _, _, _, rb_on = self._row_controls[key]
            plan[key] = bool(rb_on.IsChecked)
        self.result_plan = plan
        self.DialogResult = True
        self.Close()

    def on_cancel(self, sender, args):
        self.result_plan = None
        self.DialogResult = False
        self.Close()


def apply_halftone_plan(doc, uidoc, target_view, cat_states, plan):
    """Áp dụng trạng thái Halftone cho các category đã chọn trong 1 Transaction duy nhất."""
    changes = []
    for spec in CATEGORY_SPECS:
        key = spec["key"]
        if key not in plan:
            continue
        info = cat_states[key]
        if not info["supported"] or info["cat_id"] is None:
            continue

        desired_halftone = bool(plan[key])
        if desired_halftone != info["is_halftone"]:
            changes.append((info, desired_halftone))

    if not changes:
        return

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        for info, desired_halftone in changes:
            ogs = target_view.GetCategoryOverrides(info["cat_id"])
            if ogs is None:
                ogs = OverrideGraphicSettings()
            ogs.SetHalftone(desired_halftone)
            target_view.SetCategoryOverrides(info["cat_id"], ogs)

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể thay đổi Halftone trên '{}':\n{}".format(target_view.Name, ex),
        )
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    if active_view is None or not active_view.IsValidObject or isinstance(active_view, ViewSchedule):
        TaskDialog.Show(
            TOOL_TITLE,
            u"Vui lòng mở một view đồ họa (mặt bằng, mặt đứng, mặt cắt, 3D...) để sử dụng lệnh.",
        )
        return

    target_info = resolve_target_view(doc, active_view)
    target_view = target_info["target_view"]
    cat_states = read_category_states(doc, target_view)

    if not any(item["supported"] for item in cat_states.values()):
        TaskDialog.Show(
            TOOL_TITLE,
            u"View hiện hành ('{}') không hỗ trợ tùy chỉnh Halftone cho các Model Category.".format(
                active_view.Name
            ),
        )
        return

    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
    win = HalftoneWindow(
        xaml_path=xaml_path,
        active_view=active_view,
        target_info=target_info,
        cat_states=cat_states,
    )
    if not win.ShowDialog() or win.result_plan is None:
        return

    apply_halftone_plan(
        doc=doc,
        uidoc=uidoc,
        target_view=target_view,
        cat_states=cat_states,
        plan=win.result_plan,
    )


if __name__ == "__main__":
    main()
