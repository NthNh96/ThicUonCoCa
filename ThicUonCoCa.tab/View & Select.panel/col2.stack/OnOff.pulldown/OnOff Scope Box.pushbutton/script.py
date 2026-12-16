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
    ViewType,
)
from Autodesk.Revit.UI import TaskDialog
from pyrevit import forms
from System.Windows import Visibility
from System.Windows.Media import BrushConverter


TOOL_TITLE = u"On/Off Scope Box"

_EXCLUDED_VIEW_TYPE_NAMES = (
    "ProjectBrowser",
    "SystemBrowser",
    "Internal",
    "Undefined",
    "Schedule",
    "ColumnSchedule",
    "PanelSchedule",
    "DrawingSheet",
    "CostReport",
    "LoadsReport",
    "PresureLossReport",
    "Rendering",
    "Report",
    "SystemsAnalysisReport",
)
EXCLUDED_VIEW_TYPES = set(
    getattr(ViewType, name)
    for name in _EXCLUDED_VIEW_TYPE_NAMES
    if hasattr(ViewType, name)
)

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
    - True: Template kiểm soát V/G Overrides Annotation -> phải chỉnh trên Template.
    - False: Không kiểm soát -> chỉnh trực tiếp trên View.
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
        return True


def is_graphical_view(view):
    if view is None or not view.IsValidObject:
        return False
    if isinstance(view, ViewSchedule):
        return False
    try:
        if view.ViewType in EXCLUDED_VIEW_TYPES:
            return False
    except Exception:
        return False
    return True


def read_scope_box_state(view, scope_cat_id):
    """
    Kiểm tra một View/ViewTemplate có hỗ trợ ẩn/hiện Scope Box không.
    Trả về dict: {view, id_val, is_template, supported, is_hidden, ann_master_hidden}
    """
    info = {
        "view": view,
        "id_val": get_id_val(view.Id) if (view is not None and view.IsValidObject) else -1,
        "is_template": bool(view.IsTemplate) if (view is not None and view.IsValidObject) else False,
        "supported": False,
        "is_hidden": False,
        "ann_master_hidden": False,
    }
    if not is_graphical_view(view) or scope_cat_id is None:
        return info

    try:
        if not view.CanCategoryBeHidden(scope_cat_id):
            return info
        is_hidden = bool(view.GetCategoryHidden(scope_cat_id))
    except Exception:
        return info

    ann_hidden = False
    try:
        ann_hidden = bool(view.AreAnnotationCategoriesHidden)
    except Exception:
        ann_hidden = False

    info["supported"] = True
    info["is_hidden"] = is_hidden
    info["ann_master_hidden"] = ann_hidden
    return info


def collect_project_scope_data(doc, active_view, scope_cat_id):
    """
    Thu thập 1 lần toàn bộ View Template và View trong project,
    đồng thời xác định mục tiêu chính xác cho View hiện hành.
    """
    all_views = list(FilteredElementCollector(doc).OfClass(View).ToElements())

    template_by_id = {}
    template_ann_ctrl = {}
    template_usage = {}

    for v in all_views:
        if v is None or not v.IsValidObject:
            continue
        if v.IsTemplate:
            vid = get_id_val(v.Id)
            template_by_id[vid] = v
            template_ann_ctrl[vid] = is_annotation_vg_controlled_by_template(v)
            template_usage[vid] = 0

    for v in all_views:
        if v is None or not v.IsValidObject or v.IsTemplate:
            continue
        vt_id = v.ViewTemplateId
        if is_valid_element_id(vt_id):
            vt_val = get_id_val(vt_id)
            if vt_val in template_usage:
                template_usage[vt_val] += 1

    templates = []
    none_views = []
    uncontrolled_views = []

    for v in all_views:
        if not is_graphical_view(v):
            continue

        if v.IsTemplate:
            entry = read_scope_box_state(v, scope_cat_id)
            if entry["supported"]:
                templates.append(entry)
            continue

        vt_id = v.ViewTemplateId
        if not is_valid_element_id(vt_id):
            entry = read_scope_box_state(v, scope_cat_id)
            if entry["supported"]:
                none_views.append(entry)
        else:
            vt_val = get_id_val(vt_id)
            if not template_ann_ctrl.get(vt_val, True):
                entry = read_scope_box_state(v, scope_cat_id)
                if entry["supported"]:
                    uncontrolled_views.append(entry)

    # Xác định target cho active_view
    active_info = {
        "active_view": active_view,
        "target_entry": None,
        "mode": "unsupported",
        "template_view": None,
        "template_view_count": 0,
        "supported": False,
    }

    if is_graphical_view(active_view):
        if active_view.IsTemplate:
            vt_val = get_id_val(active_view.Id)
            entry = read_scope_box_state(active_view, scope_cat_id)
            active_info.update(
                {
                    "target_entry": entry,
                    "mode": "is_template",
                    "template_view": active_view,
                    "template_view_count": template_usage.get(vt_val, 0),
                    "supported": entry["supported"],
                }
            )
        else:
            vt_id = active_view.ViewTemplateId
            if is_valid_element_id(vt_id):
                vt_val = get_id_val(vt_id)
                vt = template_by_id.get(vt_val) or doc.GetElement(vt_id)
                if isinstance(vt, View) and vt.IsValidObject:
                    controlled = template_ann_ctrl.get(
                        vt_val, is_annotation_vg_controlled_by_template(vt)
                    )
                    if controlled:
                        entry = read_scope_box_state(vt, scope_cat_id)
                        active_info.update(
                            {
                                "target_entry": entry,
                                "mode": "template_controlled",
                                "template_view": vt,
                                "template_view_count": template_usage.get(vt_val, 0),
                                "supported": entry["supported"],
                            }
                        )
                    else:
                        entry = read_scope_box_state(active_view, scope_cat_id)
                        active_info.update(
                            {
                                "target_entry": entry,
                                "mode": "template_uncontrolled",
                                "template_view": vt,
                                "template_view_count": 0,
                                "supported": entry["supported"],
                            }
                        )
                else:
                    entry = read_scope_box_state(active_view, scope_cat_id)
                    active_info.update(
                        {
                            "target_entry": entry,
                            "mode": "no_template",
                            "template_view": None,
                            "template_view_count": 0,
                            "supported": entry["supported"],
                        }
                    )
            else:
                entry = read_scope_box_state(active_view, scope_cat_id)
                active_info.update(
                    {
                        "target_entry": entry,
                        "mode": "no_template",
                        "template_view": None,
                        "template_view_count": 0,
                        "supported": entry["supported"],
                    }
                )

    return {
        "active_info": active_info,
        "templates": templates,
        "none_views": none_views,
        "uncontrolled_views": uncontrolled_views,
    }


def summarize_entries(entries):
    total = len(entries)
    hidden = sum(1 for e in entries if e["is_hidden"])
    shown = total - hidden
    ann_off = sum(1 for e in entries if e["ann_master_hidden"])
    return total, shown, hidden, ann_off


def dedupe_entries(entries):
    seen = set()
    result = []
    for e in entries:
        vid = e["id_val"]
        if vid not in seen:
            seen.add(vid)
            result.append(e)
    return result


class OnOffScopeBoxWindow(forms.WPFWindow):
    def __init__(self, xaml_path, project_data):
        forms.WPFWindow.__init__(self, xaml_path)

        self._data = project_data
        self._active_info = project_data["active_info"]
        self._templates = project_data["templates"]
        self._none_views = project_data["none_views"]
        self._uncontrolled_views = project_data["uncontrolled_views"]

        self.selected_scope = None
        self.selected_action = None
        self.selected_entries = []
        self.enable_ann_master = False

        self._init_header()
        self._init_uncontrolled_checkbox()
        self._select_default_scope()
        self._refresh_counts_and_state()
        self._bind_events()

    def _init_header(self):
        active_view = self._active_info["active_view"]
        view_name = active_view.Name if (active_view is not None and active_view.IsValidObject) else u"<Không xác định>"
        self.txt_view_name.Text = u"View hiện hành: {}".format(view_name)

        mode = self._active_info["mode"]
        vt = self._active_info["template_view"]
        vt_count = self._active_info["template_view_count"]
        supported = self._active_info["supported"]
        target_entry = self._active_info["target_entry"]

        if mode in ("template_controlled", "is_template") and vt is not None:
            self.brd_scope_badge.Background = make_brush("#FCE3EE")
            self.brd_scope_badge.BorderBrush = make_brush("#F3A6C8")
            self.txt_scope_badge.Foreground = make_brush("#B80D57")
            self.txt_scope_badge.Text = u"TEMPLATE"
            if vt_count > 1:
                info_txt = u"Áp dụng vào View Template: {} ({} view đang dùng)".format(
                    vt.Name, vt_count
                )
            else:
                info_txt = u"Áp dụng vào View Template: {}".format(vt.Name)
            self.txt_target_info.Text = info_txt
            self.txt_opt_active_sub.Text = u"View Template: {}".format(vt.Name)
        elif mode == "template_uncontrolled" and vt is not None:
            self.brd_scope_badge.Background = make_brush("#E6F7F1")
            self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
            self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
            self.txt_scope_badge.Text = u"VIEW"
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (Template '{}' không khóa Annotation)".format(
                vt.Name
            )
            self.txt_opt_active_sub.Text = u"View trực tiếp (Template '{}' không khóa Annotation)".format(
                vt.Name
            )
        elif mode == "no_template":
            self.brd_scope_badge.Background = make_brush("#E6F7F1")
            self.brd_scope_badge.BorderBrush = make_brush("#7CE0BE")
            self.txt_scope_badge.Foreground = make_brush("#1B6E5E")
            self.txt_scope_badge.Text = u"VIEW"
            self.txt_target_info.Text = u"Áp dụng trực tiếp vào View (View Template: <None>)"
            self.txt_opt_active_sub.Text = u"View trực tiếp (View Template: <None>)"
        else:
            self.brd_scope_badge.Background = make_brush("#F1F5F9")
            self.brd_scope_badge.BorderBrush = make_brush("#CBD5E1")
            self.txt_scope_badge.Foreground = make_brush("#64748B")
            self.txt_scope_badge.Text = u"N/A"
            self.txt_target_info.Text = u"View hiện hành không hỗ trợ ẩn/hiện Scope Box"
            self.txt_opt_active_sub.Text = u"View hiện hành không hỗ trợ Scope Box (chọn phạm vi khác bên dưới)"

        if not supported or target_entry is None:
            self.bdg_active_state.Background = make_brush("#F1F5F9")
            self.bdg_active_state.BorderBrush = make_brush("#CBD5E1")
            self.txt_active_state.Foreground = make_brush("#64748B")
            self.txt_active_state.Text = u"Không hỗ trợ"

            self.bdg_opt_active.Background = make_brush("#F1F5F9")
            self.bdg_opt_active.BorderBrush = make_brush("#CBD5E1")
            self.txt_opt_active_cnt.Foreground = make_brush("#64748B")
            self.txt_opt_active_cnt.Text = u"Không hỗ trợ"
            self.rb_scope_active.IsEnabled = False
        elif target_entry["is_hidden"]:
            self.bdg_active_state.Background = make_brush("#FCE3EE")
            self.bdg_active_state.BorderBrush = make_brush("#F3A6C8")
            self.txt_active_state.Foreground = make_brush("#B80D57")
            self.txt_active_state.Text = u"Đang ẩn"

            self.bdg_opt_active.Background = make_brush("#FCE3EE")
            self.bdg_opt_active.BorderBrush = make_brush("#F3A6C8")
            self.txt_opt_active_cnt.Foreground = make_brush("#B80D57")
            self.txt_opt_active_cnt.Text = u"Đang ẩn"
        else:
            self.bdg_active_state.Background = make_brush("#E6F7F1")
            self.bdg_active_state.BorderBrush = make_brush("#7CE0BE")
            self.txt_active_state.Foreground = make_brush("#1B6E5E")
            self.txt_active_state.Text = u"Đang hiện"

            self.bdg_opt_active.Background = make_brush("#E6F7F1")
            self.bdg_opt_active.BorderBrush = make_brush("#7CE0BE")
            self.txt_opt_active_cnt.Foreground = make_brush("#1B6E5E")
            self.txt_opt_active_cnt.Text = u"Đang hiện"

    def _init_uncontrolled_checkbox(self):
        uncontrolled_cnt = len(self._uncontrolled_views)
        if uncontrolled_cnt > 0:
            self.chk_include_uncontrolled.Visibility = Visibility.Visible
            self.chk_include_uncontrolled.Content = (
                u"Bao gồm {} view có Template nhưng không khóa V/G Annotation".format(
                    uncontrolled_cnt
                )
            )
        else:
            self.chk_include_uncontrolled.Visibility = Visibility.Collapsed

    def _select_default_scope(self):
        if self._active_info["supported"]:
            self.rb_scope_active.IsChecked = True
        elif self._templates or self._none_views or self._uncontrolled_views:
            self.rb_scope_all.IsChecked = True
        else:
            self.rb_scope_active.IsChecked = False

    def _include_uncontrolled(self):
        return bool(
            self._uncontrolled_views and self.chk_include_uncontrolled.IsChecked
        )

    def _get_none_pool(self):
        if self._include_uncontrolled():
            return dedupe_entries(self._none_views + self._uncontrolled_views)
        return list(self._none_views)

    def _get_all_pool(self):
        return dedupe_entries(self._templates + self._get_none_pool())

    def _get_current_scope_key(self):
        if self.rb_scope_active.IsChecked:
            return "active"
        if self.rb_scope_templates.IsChecked:
            return "templates"
        if self.rb_scope_none.IsChecked:
            return "none"
        if self.rb_scope_all.IsChecked:
            return "all"
        return None

    def _get_entries_for_scope(self, scope_key):
        if scope_key == "active":
            entry = self._active_info["target_entry"]
            if self._active_info["supported"] and entry is not None:
                return [entry]
            return []
        if scope_key == "templates":
            return list(self._templates)
        if scope_key == "none":
            return self._get_none_pool()
        if scope_key == "all":
            return self._get_all_pool()
        return []

    def _refresh_counts_and_state(self):
        # Option 2: Templates
        t_total, t_shown, t_hidden, _ = summarize_entries(self._templates)
        self.txt_opt_templates_cnt.Text = u"{} template".format(t_total)
        self.txt_opt_templates_sub.Text = u"{} đang hiện · {} đang ẩn".format(
            t_shown, t_hidden
        )
        self.rb_scope_templates.IsEnabled = t_total > 0

        # Option 3: Views with Template = None (+ optional uncontrolled)
        none_pool = self._get_none_pool()
        n_total, n_shown, n_hidden, _ = summarize_entries(none_pool)
        self.txt_opt_none_cnt.Text = u"{} view".format(n_total)
        self.txt_opt_none_sub.Text = u"{} đang hiện · {} đang ẩn".format(
            n_shown, n_hidden
        )
        self.rb_scope_none.IsEnabled = n_total > 0

        # Option 4: All Project
        all_pool = self._get_all_pool()
        a_total, a_shown, a_hidden, _ = summarize_entries(all_pool)
        self.txt_opt_all_cnt.Text = u"{} mục".format(a_total)
        self.txt_opt_all_sub.Text = (
            u"{} template + {} view · {} đang hiện · {} đang ẩn".format(
                t_total, n_total, a_shown, a_hidden
            )
        )
        self.rb_scope_all.IsEnabled = a_total > 0

        # Nếu radio đang chọn bị disable do đổi checkbox, chuyển sang mục hợp lệ
        cur_scope = self._get_current_scope_key()
        cur_entries = self._get_entries_for_scope(cur_scope)
        if not cur_entries:
            if self.rb_scope_active.IsEnabled:
                self.rb_scope_active.IsChecked = True
            elif self.rb_scope_all.IsEnabled:
                self.rb_scope_all.IsChecked = True
            elif self.rb_scope_templates.IsEnabled:
                self.rb_scope_templates.IsChecked = True
            elif self.rb_scope_none.IsEnabled:
                self.rb_scope_none.IsChecked = True
            cur_scope = self._get_current_scope_key()
            cur_entries = self._get_entries_for_scope(cur_scope)

        has_targets = len(cur_entries) > 0
        self.btn_hide.IsEnabled = has_targets
        self.btn_show.IsEnabled = has_targets

        # Cập nhật cảnh báo 'Show annotation categories'
        _, _, _, ann_off = summarize_entries(cur_entries)
        if ann_off > 0:
            self.brd_ann_warning.Visibility = Visibility.Visible
            if len(cur_entries) == 1:
                self.txt_ann_warning.Text = (
                    u"Lưu ý: Mục 'Show annotation categories in this view' đang bị tắt."
                )
            else:
                self.txt_ann_warning.Text = (
                    u"Lưu ý: Có {}/{} mục đang tắt 'Show annotation categories'.".format(
                        ann_off, len(cur_entries)
                    )
                )
        else:
            self.brd_ann_warning.Visibility = Visibility.Collapsed

    def _bind_events(self):
        self.rb_scope_active.Checked += self.on_option_changed
        self.rb_scope_templates.Checked += self.on_option_changed
        self.rb_scope_none.Checked += self.on_option_changed
        self.rb_scope_all.Checked += self.on_option_changed
        self.chk_include_uncontrolled.Checked += self.on_option_changed
        self.chk_include_uncontrolled.Unchecked += self.on_option_changed

        self.btn_hide.Click += self.on_hide
        self.btn_show.Click += self.on_show
        self.btn_cancel.Click += self.on_cancel

    def on_option_changed(self, sender, args):
        self._refresh_counts_and_state()

    def _finish_with_action(self, action):
        scope_key = self._get_current_scope_key()
        entries = self._get_entries_for_scope(scope_key)
        if not entries:
            return
        self.selected_scope = scope_key
        self.selected_action = action
        self.selected_entries = entries
        self.enable_ann_master = (
            self.brd_ann_warning.Visibility == Visibility.Visible
            and bool(self.chk_enable_ann_master.IsChecked)
        )
        self.DialogResult = True
        self.Close()

    def on_hide(self, sender, args):
        self._finish_with_action("hide")

    def on_show(self, sender, args):
        self._finish_with_action("show")

    def on_cancel(self, sender, args):
        self.selected_action = None
        self.DialogResult = False
        self.Close()


def apply_scope_box_visibility(
    doc, uidoc, scope_cat_id, scope_key, action, entries, enable_ann_master
):
    """Thực thi ẩn/hiện Scope Box trong 1 Transaction duy nhất."""
    plan = []
    unchanged_count = 0

    for entry in entries:
        desired_hidden = action == "hide"

        need_cat_change = desired_hidden != entry["is_hidden"]
        need_ann_master = bool(
            enable_ann_master and (not desired_hidden) and entry["ann_master_hidden"]
        )

        if need_cat_change or need_ann_master:
            plan.append((entry, desired_hidden, need_cat_change, need_ann_master))
        else:
            unchanged_count += 1

    if not plan:
        if scope_key != "active":
            action_label = u"ẩn" if action == "hide" else u"hiện"
            TaskDialog.Show(
                TOOL_TITLE,
                u"Tất cả {} mục trong phạm vi đã chọn đều đang ở trạng thái {} Scope Box.".format(
                    len(entries), action_label
                ),
            )
        return

    updated_templates = 0
    updated_views = 0
    failed_items = []

    t = Transaction(doc, TOOL_TITLE)
    try:
        t.Start()
        for entry, desired_hidden, need_cat_change, need_ann_master in plan:
            v = entry["view"]
            try:
                if need_ann_master:
                    v.AreAnnotationCategoriesHidden = False
                if need_cat_change:
                    v.SetCategoryHidden(scope_cat_id, desired_hidden)
                if entry["is_template"]:
                    updated_templates += 1
                else:
                    updated_views += 1
            except Exception as item_ex:
                failed_items.append((v.Name, u"{}".format(item_ex)))
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không thể cập nhật hiển thị Scope Box:\n{}".format(ex),
        )
        return

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass

    # Với View hiện hành: chỉ báo khi có lỗi; với phạm vi Project: hiện tóm tắt ngắn gọn
    if scope_key == "active":
        if failed_items:
            name, err = failed_items[0]
            TaskDialog.Show(
                TOOL_TITLE,
                u"Không thể thay đổi hiển thị Scope Box trên '{}':\n{}".format(name, err),
            )
        return

    action_text = {
        "hide": u"Đã ẩn Scope Box",
        "show": u"Đã hiện Scope Box",
    }.get(action, u"Đã cập nhật Scope Box")

    lines = [
        u"{}:".format(action_text),
        u"• View Template đã cập nhật: {}".format(updated_templates),
        u"• View thường (<None> / tự do) đã cập nhật: {}".format(updated_views),
    ]
    if unchanged_count > 0:
        lines.append(u"• Đã đúng trạng thái (không cần đổi): {}".format(unchanged_count))
    if failed_items:
        lines.append(u"• Bỏ qua do không thể chỉnh sửa: {}".format(len(failed_items)))

    TaskDialog.Show(TOOL_TITLE, u"\n".join(lines))


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        return

    doc = uidoc.Document
    active_view = doc.ActiveView

    scope_cat = Category.GetCategory(doc, BuiltInCategory.OST_VolumeOfInterest)
    if scope_cat is None:
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không tìm thấy category Scope Boxes (OST_VolumeOfInterest) trong tài liệu hiện hành.",
        )
        return

    scope_cat_id = scope_cat.Id
    project_data = collect_project_scope_data(doc, active_view, scope_cat_id)

    has_any_target = (
        project_data["active_info"]["supported"]
        or bool(project_data["templates"])
        or bool(project_data["none_views"])
        or bool(project_data["uncontrolled_views"])
    )
    if not has_any_target:
        TaskDialog.Show(
            TOOL_TITLE,
            u"Không tìm thấy View hoặc View Template nào trong dự án hỗ trợ ẩn/hiện Scope Box.",
        )
        return

    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
    win = OnOffScopeBoxWindow(xaml_path=xaml_path, project_data=project_data)
    if not win.ShowDialog() or win.selected_action is None:
        return

    apply_scope_box_visibility(
        doc=doc,
        uidoc=uidoc,
        scope_cat_id=scope_cat_id,
        scope_key=win.selected_scope,
        action=win.selected_action,
        entries=win.selected_entries,
        enable_ann_master=win.enable_ann_master,
    )


if __name__ == "__main__":
    main()
