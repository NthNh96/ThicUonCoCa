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
    Transaction,
    View,
    ViewSchedule,
)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import forms
from System.Windows import Visibility
from System.Windows.Media import BrushConverter


TOOL_TITLE = u"On/Off Sec/Ele/Ref"

CATEGORY_SPECS = [
    {
        "key": "sec",
        "label": u"Section",
        "default_sub": u"Sections",
        "bic": BuiltInCategory.OST_Sections,
    },
    {
        "key": "ele",
        "label": u"Elevation",
        "default_sub": u"Elevations",
        "bic": BuiltInCategory.OST_Elev,
    },
    {
        "key": "ref",
        "label": u"Reference Plane",
        "default_sub": u"Reference Planes",
        "bic": BuiltInCategory.OST_CLines,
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


def is_annotation_vg_controlled_by_template(view_template):
    """
    Kiểm tra View Template có đang bật 'Include' cho mục V/G Overrides Annotation hay không.
    - Trả về True nếu Template kiểm soát V/G Overrides Annotation -> phải chỉnh trên Template.
    - Trả về False nếu mục đó không được Include -> chỉnh trực tiếp trên View hiện hành.
    """
    if view_template is None or not view_template.IsValidObject:
        return False

    ann_param_int = int(BuiltInParameter.VIS_GRAPHICS_ANNOTATION)
    try:
        template_param_ids = set(
            get_id_val(pid) for pid in view_template.GetTemplateParameterIds()
        )
        non_controlled_ids = set(
            get_id_val(pid) for pid in view_template.GetNonControlledTemplateParameterIds()
        )
        if template_param_ids and ann_param_int not in template_param_ids:
            return False
        return ann_param_int not in non_controlled_ids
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
    Xác định đối tượng View đích cần thay đổi Category Visibility:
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
            if is_annotation_vg_controlled_by_template(vt):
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
    """Đọc trạng thái ẩn/hiện hiện tại của 3 category trên target_view."""
    states = {}
    for spec in CATEGORY_SPECS:
        key = spec["key"]
        cat = Category.GetCategory(doc, spec["bic"])
        cat_id = cat.Id if cat is not None else None
        cat_name = cat.Name if (cat is not None and cat.Name) else spec["default_sub"]

        supported = False
        is_hidden = False
        if cat_id is not None:
            try:
                supported = bool(target_view.CanCategoryBeHidden(cat_id))
            except Exception:
                supported = False

            if supported:
                try:
                    is_hidden = bool(target_view.GetCategoryHidden(cat_id))
                except Exception:
                    supported = False

        states[key] = {
            "key": key,
            "label": spec["label"],
            "cat_id": cat_id,
            "cat_name": cat_name,
            "supported": supported,
            "is_hidden": is_hidden,
        }
    return states


def get_ann_master_hidden(target_view):
    """Kiểm tra xem mục tổng 'Show annotation categories in this view' có đang bị tắt không."""
    try:
        return bool(target_view.AreAnnotationCategoriesHidden)
    except Exception:
        return False


class HideSecEleRefWindow(forms.WPFWindow):
    def __init__(self, xaml_path, active_view, target_info, cat_states, ann_master_hidden):
        forms.WPFWindow.__init__(self, xaml_path)

        self._active_view = active_view
        self._target_info = target_info
        self._cat_states = cat_states
        self._ann_master_hidden = ann_master_hidden

        self.result_plan = None
        self.enable_ann_master = False

        self._row_controls = {
            "sec": (self.txt_sec_sub, self.bdg_sec, self.txt_sec_state, self.rb_sec_show, self.rb_sec_hide),
            "ele": (self.txt_ele_sub, self.bdg_ele, self.txt_ele_state, self.rb_ele_show, self.rb_ele_hide),
            "ref": (self.txt_ref_sub, self.bdg_ref, self.txt_ref_state, self.rb_ref_show, self.rb_ref_hide),
        }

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
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (Template '{}' không khóa Annotation)".format(
                vt.Name
            )
        else:
            self.brd_scope_badge.Background = make_brush("#E6F7F1")
            self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
            self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
            self.txt_scope_badge.Text = u"VIEW"
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (View Template: <None>)"

        if self._ann_master_hidden:
            self.brd_ann_warning.Visibility = Visibility.Visible
        else:
            self.brd_ann_warning.Visibility = Visibility.Collapsed

    def _populate_rows(self):
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            info = self._cat_states[key]
            txt_sub, bdg, txt_state, rb_show, rb_hide = self._row_controls[key]

            txt_sub.Text = info["cat_name"]

            if not info["supported"]:
                bdg.Background = make_brush("#F1F5F9")
                bdg.BorderBrush = make_brush("#CBD5E1")
                txt_state.Foreground = make_brush("#64748B")
                txt_state.Text = u"Không hỗ trợ"
                rb_show.IsEnabled = False
                rb_hide.IsEnabled = False
                continue

            if info["is_hidden"]:
                bdg.Background = make_brush("#FCE3EE")
                bdg.BorderBrush = make_brush("#F3A6C8")
                txt_state.Foreground = make_brush("#B80D57")
                txt_state.Text = u"Đang ẩn"
                rb_hide.IsChecked = True
            else:
                bdg.Background = make_brush("#E6F7F1")
                bdg.BorderBrush = make_brush("#7CE0BE")
                txt_state.Foreground = make_brush("#1B6E5E")
                txt_state.Text = u"Đang hiện"
                rb_show.IsChecked = True

    def _bind_events(self):
        self.btn_hide_all.Click += self.on_hide_all
        self.btn_show_all.Click += self.on_show_all
        self.btn_toggle_all.Click += self.on_toggle_all
        self.btn_apply.Click += self.on_apply
        self.btn_cancel.Click += self.on_cancel

    def _capture_ann_master_flag(self):
        if self._ann_master_hidden:
            self.enable_ann_master = bool(self.chk_enable_ann_master.IsChecked)
        else:
            self.enable_ann_master = False

    def on_hide_all(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            if self._cat_states[key]["supported"]:
                plan[key] = True
        self.result_plan = plan
        self._capture_ann_master_flag()
        self.DialogResult = True
        self.Close()

    def on_show_all(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            if self._cat_states[key]["supported"]:
                plan[key] = False
        self.result_plan = plan
        self._capture_ann_master_flag()
        self.DialogResult = True
        self.Close()

    def on_toggle_all(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            info = self._cat_states[key]
            if info["supported"]:
                plan[key] = not info["is_hidden"]
        self.result_plan = plan
        self._capture_ann_master_flag()
        self.DialogResult = True
        self.Close()

    def on_apply(self, sender, args):
        plan = {}
        for spec in CATEGORY_SPECS:
            key = spec["key"]
            if not self._cat_states[key]["supported"]:
                continue
            _, _, _, _, rb_hide = self._row_controls[key]
            plan[key] = bool(rb_hide.IsChecked)
        self.result_plan = plan
        self._capture_ann_master_flag()
        self.DialogResult = True
        self.Close()

    def on_cancel(self, sender, args):
        self.result_plan = None
        self.DialogResult = False
        self.Close()


def apply_visibility_plan(doc, uidoc, target_view, cat_states, plan, enable_ann_master):
    """Thực thi việc ẩn/hiện các category đã chọn trong 1 Transaction duy nhất."""
    changes = []
    any_shown = False

    for spec in CATEGORY_SPECS:
        key = spec["key"]
        if key not in plan:
            continue
        info = cat_states[key]
        if not info["supported"] or info["cat_id"] is None:
            continue

        desired_hidden = bool(plan[key])
        if not desired_hidden:
            any_shown = True

        if desired_hidden != info["is_hidden"]:
            changes.append((info, desired_hidden))

    need_unhide_ann_master = bool(
        enable_ann_master and any_shown and get_ann_master_hidden(target_view)
    )

    if not changes and not need_unhide_ann_master:
        return

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()

        if need_unhide_ann_master:
            target_view.AreAnnotationCategoriesHidden = False

        for info, desired_hidden in changes:
            target_view.SetCategoryHidden(info["cat_id"], desired_hidden)

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể thay đổi hiển thị trên '{}':\n{}".format(target_view.Name, ex),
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
            u"View hiện hành ('{}') không hỗ trợ ẩn/hiện Section, Elevation hay Reference Plane.".format(
                active_view.Name
            ),
        )
        return

    ann_master_hidden = get_ann_master_hidden(target_view)
    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")

    win = HideSecEleRefWindow(
        xaml_path=xaml_path,
        active_view=active_view,
        target_info=target_info,
        cat_states=cat_states,
        ann_master_hidden=ann_master_hidden,
    )
    if not win.ShowDialog() or win.result_plan is None:
        return

    apply_visibility_plan(
        doc=doc,
        uidoc=uidoc,
        target_view=target_view,
        cat_states=cat_states,
        plan=win.result_plan,
        enable_ann_master=win.enable_ann_master,
    )


if __name__ == "__main__":
    main()
