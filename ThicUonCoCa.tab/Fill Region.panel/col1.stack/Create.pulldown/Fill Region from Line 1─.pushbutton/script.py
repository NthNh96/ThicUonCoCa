# -*- coding: utf-8 -*-
import clr
import io
import json
import os

clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Windows.Forms import (
    Form, ComboBox, ComboBoxStyle, TextBox, Button, Label, Panel, CheckBox,
    DialogResult, FormStartPosition, FormBorderStyle
)
from System.Drawing import Point, Size, Font, FontStyle

from Autodesk.Revit.DB import (
    FilteredElementCollector, FilledRegionType, FilledRegion,
    DetailCurve, CurveLoop, Line, XYZ, Transaction, TransactionGroup,
    ElementId, BuiltInCategory, BuiltInParameter, UnitUtils, Options, Solid,
    GeometryInstance, ReferenceArray, DimensionType, DimensionStyleType,
    GraphicsStyle, GraphicsStyleType, Sketch, Plane, SketchPlane
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

try:
    from Autodesk.Revit.DB import UnitTypeId
    HAS_UNIT_TYPE_ID = True
except ImportError:
    from Autodesk.Revit.DB import DisplayUnitType
    HAS_UNIT_TYPE_ID = False

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
view = doc.ActiveView

PT_TOL = 1e-4
DEFAULT_SKETCH_LINE_STYLE_NAME = u"0-1"

DIM_MODE_FLAT = "auto_flat"
DIM_MODE_ALL = "auto_all"
DIM_MODE_LONGEST = "auto_longest"
DIM_MODE_PICK = "pick_point"

DIM_MODE_ITEMS = [
    (DIM_MODE_FLAT, u"Tu dong tren cac doan phang (Ngang / Dung)"),
    (DIM_MODE_ALL, u"Tu dong tren tat ca cac doan"),
    (DIM_MODE_LONGEST, u"Tu dong 1 vi tri (doan dai nhat)"),
    (DIM_MODE_PICK, u"Click chon vi tri dat Dim tren View (ESC de xong)"),
]

_SETTINGS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "user_settings.json"
)


def _load_ui_settings():
    defaults = {
        "enable_dim": True,
        "dim_type_label": u"",
        "dim_mode": DIM_MODE_FLAT,
    }
    if not os.path.exists(_SETTINGS_PATH):
        return defaults
    try:
        with io.open(_SETTINGS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k in defaults:
                if k in raw:
                    defaults[k] = raw[k]
    except Exception:
        pass
    return defaults


def _save_ui_settings(enable_dim, dim_type_label, dim_mode):
    try:
        data = {
            "enable_dim": bool(enable_dim),
            "dim_type_label": dim_type_label or u"",
            "dim_mode": dim_mode or DIM_MODE_FLAT,
        }
        with io.open(_SETTINGS_PATH, "w", encoding="utf-8") as f:
            txt = json.dumps(data, ensure_ascii=False, indent=2)
            try:
                if not isinstance(txt, unicode):
                    txt = txt.decode("utf-8")
            except NameError:
                pass
            f.write(txt)
    except Exception:
        pass


class DetailLineSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        if not isinstance(elem, DetailCurve):
            return False
        return isinstance(elem.GeometryCurve, Line)

    def AllowReference(self, reference, position):
        return False


class FilledRegionSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, FilledRegion)

    def AllowReference(self, reference, position):
        return False


def mm_to_feet(mm_val):
    if HAS_UNIT_TYPE_ID:
        return UnitUtils.ConvertToInternalUnits(mm_val, UnitTypeId.Millimeters)
    return UnitUtils.ConvertToInternalUnits(mm_val, DisplayUnitType.DUT_MILLIMETERS)


def feet_to_mm(feet_val):
    if HAS_UNIT_TYPE_ID:
        return UnitUtils.ConvertFromInternalUnits(feet_val, UnitTypeId.Millimeters)
    return UnitUtils.ConvertFromInternalUnits(feet_val, DisplayUnitType.DUT_MILLIMETERS)


def get_line_style_id_by_name(document, style_name=DEFAULT_SKETCH_LINE_STYLE_NAME):
    """Find GraphicsStyle ElementId for a Line Style under OST_Lines."""
    if document is None or not style_name:
        return None
    target_norm = style_name.strip().lower()

    try:
        lines_cat = document.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        if lines_cat is not None and lines_cat.SubCategories is not None:
            fallback_gs = None
            for subcat in lines_cat.SubCategories:
                try:
                    sname = subcat.Name or u""
                    if sname == style_name:
                        gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
                        if gs is not None:
                            return gs.Id
                    elif sname.strip().lower() == target_norm and fallback_gs is None:
                        fallback_gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
                except Exception:
                    continue
            if fallback_gs is not None:
                return fallback_gs.Id
    except Exception:
        pass

    try:
        fallback_id = None
        for gs in FilteredElementCollector(document).OfClass(GraphicsStyle):
            try:
                if gs.GraphicsStyleType != GraphicsStyleType.Projection:
                    continue
                gname = gs.Name or u""
                if gname == style_name:
                    if FilledRegion.IsValidLineStyleIdForFilledRegion(document, gs.Id):
                        return gs.Id
                elif gname.strip().lower() == target_norm and fallback_id is None:
                    if FilledRegion.IsValidLineStyleIdForFilledRegion(document, gs.Id):
                        fallback_id = gs.Id
            except Exception:
                continue
        if fallback_id is not None:
            return fallback_id
    except Exception:
        pass

    return None


def apply_default_sketch_line_style(document, filled_region, line_style_id=None):
    """Set FilledRegion sketch boundary curves to Line Style '0-1'."""
    if filled_region is None:
        return
    if line_style_id is None:
        line_style_id = get_line_style_id_by_name(document, DEFAULT_SKETCH_LINE_STYLE_NAME)
    if line_style_id is None or line_style_id == ElementId.InvalidElementId:
        return

    try:
        if FilledRegion.IsValidLineStyleIdForFilledRegion(document, line_style_id):
            filled_region.SetLineStyleId(line_style_id)
            return
    except Exception:
        pass

    try:
        sketch_id = filled_region.GetSketchId()
        if not sketch_id or sketch_id == ElementId.InvalidElementId:
            return
        sketch = document.GetElement(sketch_id)
        if not isinstance(sketch, Sketch) or not hasattr(sketch, "GetAllElements"):
            return
        gs = document.GetElement(line_style_id)
        for eid in sketch.GetAllElements():
            elem = document.GetElement(eid)
            if elem is None:
                continue
            changed = False
            for bip in (
                BuiltInParameter.BUILDING_CURVE_GSTYLE,
                BuiltInParameter.FAMILY_ELEM_SUBCATEGORY,
                BuiltInParameter.GRAPHIC_STYLE,
            ):
                p = elem.get_Parameter(bip)
                if p and not p.IsReadOnly:
                    try:
                        if p.Set(line_style_id):
                            changed = True
                    except Exception:
                        pass
            if not changed and gs is not None and hasattr(elem, "LineStyle"):
                try:
                    elem.LineStyle = gs
                except Exception:
                    pass
    except Exception:
        pass


def get_filled_region_types(document):
    collector = FilteredElementCollector(document).OfClass(FilledRegionType)
    labels = []
    label_to_id = {}
    id_to_label = {}
    entries = []

    for frt in collector:
        try:
            p = frt.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            type_name = p.AsString() if (p and p.AsString()) else frt.Name
            if not type_name:
                continue

            base_label = type_name
            label = base_label
            idx_dup = 2
            while label in label_to_id:
                label = u"{0} ({1})".format(base_label, idx_dup)
                idx_dup += 1

            entries.append((label.lower(), label, frt.Id))
        except Exception:
            pass

    entries.sort(key=lambda x: x[0])
    for _, label, eid in entries:
        labels.append(label)
        label_to_id[label] = eid
        id_to_label[eid] = label

    return labels, label_to_id, id_to_label


def get_linear_dimension_types(document):
    default_label = u"<Mac dinh cua Revit>"
    labels = [default_label]
    label_to_type = {default_label: None}
    entries = []

    collector = FilteredElementCollector(document).OfClass(DimensionType)
    for dt in collector:
        try:
            if dt.StyleType != DimensionStyleType.Linear:
                continue
            p = dt.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            type_name = p.AsString() if (p and p.AsString()) else dt.Name
            if not type_name:
                continue

            base_label = type_name
            label = base_label
            idx_dup = 2
            while label in label_to_type:
                label = u"{0} ({1})".format(base_label, idx_dup)
                idx_dup += 1

            entries.append((label.lower(), label, dt))
        except Exception:
            pass

    entries.sort(key=lambda x: x[0])
    for _, label, dt in entries:
        labels.append(label)
        label_to_type[label] = dt

    return labels, label_to_type


def _estimate_region_thickness_feet(fr):
    """Uoc luong do day ngan nhat khac 0 cua mot FilledRegion (feet)."""
    try:
        loops = fr.GetBoundaries()
        if not loops or loops.Count == 0:
            return None
        pts = []
        for loop in loops:
            for crv in loop:
                pts.append(crv.GetEndPoint(0))
                pts.append(crv.GetEndPoint(1))
        if len(pts) < 4:
            return None

        min_d = None
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d = pts[i].DistanceTo(pts[j])
                if d > 1e-4:
                    if min_d is None or d < min_d:
                        min_d = d
        return min_d
    except Exception:
        return None


class MultiLayerFillRegionForm(Form):
    def __init__(self, line_count, type_labels, label_to_id, id_to_label,
                 dim_type_labels, dim_label_to_type,
                 preset_regions=None, default_update=False, lock_update_checkbox=False):
        self.Text = u"Tuy chon Nhieu Lop Fill Region"
        self.type_labels = type_labels
        self.label_to_id = label_to_id
        self.id_to_label = id_to_label
        self.dim_type_labels = dim_type_labels
        self.dim_label_to_type = dim_label_to_type
        self.preset_regions = preset_regions or []
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.layer_configs = None  # list of (type_eid, thick_mm)
        self.is_update_mode = bool(default_update)
        self.enable_dim = True
        self.selected_dim_type = None
        self.selected_dim_mode = DIM_MODE_FLAT
        self.layer_rows = []  # list of (cmb, txt)

        saved_cfg = _load_ui_settings()

        lbl_info = Label()
        if self.preset_regions and line_count > 0:
            lbl_info.Text = u"Da chon {0} Line ref moi & {1} Fill Region.".format(
                line_count, len(self.preset_regions)
            )
        elif line_count > 0:
            lbl_info.Text = u"Da chon {0} Line 2D.".format(line_count)
        else:
            lbl_info.Text = u"Tuy chon tao moi hoac cap nhat Fill Region."
        lbl_info.Location = Point(16, 10)
        lbl_info.Size = Size(440, 20)
        lbl_info.Font = Font(lbl_info.Font, FontStyle.Bold)
        self.Controls.Add(lbl_info)

        self.chk_update = CheckBox()
        self.chk_update.Text = u"Cap nhat Fill Region theo Line ref moi"
        self.chk_update.Location = Point(16, 32)
        self.chk_update.Size = Size(340, 22)
        self.chk_update.Font = Font(self.chk_update.Font, FontStyle.Bold)
        self.chk_update.Checked = self.is_update_mode
        self.chk_update.Enabled = not lock_update_checkbox
        self.chk_update.CheckedChanged += self._on_mode_changed
        self.Controls.Add(self.chk_update)

        # --- Tuy chon Dim tung lop Fill ---
        self.chk_enable_dim = CheckBox()
        self.chk_enable_dim.Text = u"Tao Dim kich thuoc cac lop Fill"
        self.chk_enable_dim.Location = Point(16, 56)
        self.chk_enable_dim.Size = Size(250, 22)
        self.chk_enable_dim.Font = Font(self.chk_enable_dim.Font, FontStyle.Bold)
        self.chk_enable_dim.Checked = bool(saved_cfg.get("enable_dim", True))
        self.chk_enable_dim.CheckedChanged += self._on_dim_toggle_changed
        self.Controls.Add(self.chk_enable_dim)

        lbl_dt = Label()
        lbl_dt.Text = u"Kieu Dim"
        lbl_dt.Location = Point(28, 84)
        lbl_dt.Size = Size(78, 22)
        self.Controls.Add(lbl_dt)

        self.cmb_dim_type = ComboBox()
        self.cmb_dim_type.DropDownStyle = ComboBoxStyle.DropDownList
        self.cmb_dim_type.Location = Point(110, 81)
        self.cmb_dim_type.Size = Size(334, 24)
        for dlbl in self.dim_type_labels:
            self.cmb_dim_type.Items.Add(dlbl)
        saved_dt_lbl = saved_cfg.get("dim_type_label") or u""
        if saved_dt_lbl in self.dim_label_to_type:
            self.cmb_dim_type.SelectedItem = saved_dt_lbl
        elif self.cmb_dim_type.Items.Count > 0:
            self.cmb_dim_type.SelectedIndex = 0
        self.Controls.Add(self.cmb_dim_type)

        lbl_dm = Label()
        lbl_dm.Text = u"Vi tri Dim"
        lbl_dm.Location = Point(28, 112)
        lbl_dm.Size = Size(78, 22)
        self.Controls.Add(lbl_dm)

        self.cmb_dim_mode = ComboBox()
        self.cmb_dim_mode.DropDownStyle = ComboBoxStyle.DropDownList
        self.cmb_dim_mode.Location = Point(110, 109)
        self.cmb_dim_mode.Size = Size(334, 24)
        self._dim_mode_label_to_key = {}
        saved_mode_key = saved_cfg.get("dim_mode") or DIM_MODE_FLAT
        sel_mode_idx = 0
        for idx_m, (m_key, m_lbl) in enumerate(DIM_MODE_ITEMS):
            self.cmb_dim_mode.Items.Add(m_lbl)
            self._dim_mode_label_to_key[m_lbl] = m_key
            if m_key == saved_mode_key:
                sel_mode_idx = idx_m
        self.cmb_dim_mode.SelectedIndex = sel_mode_idx
        self.Controls.Add(self.cmb_dim_mode)

        # --- So lop Fill Region ---
        y_ctrl = 144
        lbl_cnt = Label()
        lbl_cnt.Text = u"So lop Fill Region"
        lbl_cnt.Location = Point(16, y_ctrl + 2)
        lbl_cnt.Size = Size(160, 24)
        lbl_cnt.Font = Font(lbl_cnt.Font, FontStyle.Bold)
        self.Controls.Add(lbl_cnt)

        default_count = len(self.preset_regions) if self.preset_regions else 2
        self.txt_count = TextBox()
        self.txt_count.Text = str(default_count)
        self.txt_count.Location = Point(185, y_ctrl)
        self.txt_count.Size = Size(65, 26)
        self.txt_count.Leave += self._on_count_changed
        self.Controls.Add(self.txt_count)

        btn_apply_cnt = Button()
        btn_apply_cnt.Text = u"Ap dung"
        btn_apply_cnt.Location = Point(258, y_ctrl - 1)
        btn_apply_cnt.Size = Size(78, 28)
        btn_apply_cnt.Click += self._on_count_changed
        self.Controls.Add(btn_apply_cnt)

        self.pnl_top = y_ctrl + 34
        self.pnl_layers = Panel()
        self.pnl_layers.Location = Point(14, self.pnl_top)
        self.pnl_layers.Size = Size(440, 270)
        self.pnl_layers.AutoScroll = True
        self.Controls.Add(self.pnl_layers)

        self.btn_ok = Button()
        self.btn_ok.Text = u"Cap nhat" if self.is_update_mode else u"Tao Fill Region"
        self.btn_ok.Size = Size(125, 30)
        self.btn_ok.Click += self._on_ok
        self.Controls.Add(self.btn_ok)

        self.btn_cancel = Button()
        self.btn_cancel.Text = u"Huy"
        self.btn_cancel.Size = Size(92, 30)
        self.btn_cancel.DialogResult = DialogResult.Cancel
        self.Controls.Add(self.btn_cancel)

        self.AcceptButton = self.btn_ok
        self.CancelButton = self.btn_cancel

        initial_presets = []
        if self.preset_regions:
            for fr in self.preset_regions:
                lbl = self.id_to_label.get(fr.GetTypeId())
                thick_ft = _estimate_region_thickness_feet(fr)
                if thick_ft and thick_ft > 1e-4:
                    mm_val = feet_to_mm(thick_ft)
                    thick_str = "{0:g}".format(round(mm_val, 1))
                else:
                    thick_str = "50"
                initial_presets.append((lbl, thick_str))

        self._rebuild_layer_rows(default_count, preset_items=initial_presets)
        self._update_dim_controls_enabled()

    def _on_mode_changed(self, sender, args):
        self.is_update_mode = bool(self.chk_update.Checked)
        self.btn_ok.Text = u"Cap nhat" if self.is_update_mode else u"Tao Fill Region"

    def _on_dim_toggle_changed(self, sender, args):
        self._update_dim_controls_enabled()

    def _update_dim_controls_enabled(self):
        on = bool(self.chk_enable_dim.Checked)
        self.cmb_dim_type.Enabled = on
        self.cmb_dim_mode.Enabled = on

    def _parse_layer_count(self):
        raw = (self.txt_count.Text or "").strip()
        try:
            n = int(raw)
            return n if n >= 1 else None
        except ValueError:
            return None

    def _on_count_changed(self, sender, args):
        n = self._parse_layer_count()
        if n is not None:
            self._rebuild_layer_rows(n)

    def _rebuild_layer_rows(self, count, preset_items=None):
        prev_vals = []
        for cmb, txt in self.layer_rows:
            prev_vals.append((cmb.SelectedItem, txt.Text))

        self.pnl_layers.Controls.Clear()
        self.layer_rows = []

        y = 4
        row_step = 62
        for i in range(count):
            lbl_t = Label()
            lbl_t.Text = u"Type {0}".format(i + 1)
            lbl_t.Location = Point(4, y + 4)
            lbl_t.Size = Size(85, 24)
            self.pnl_layers.Controls.Add(lbl_t)

            cmb = ComboBox()
            cmb.DropDownStyle = ComboBoxStyle.DropDownList
            cmb.Location = Point(95, y + 1)
            cmb.Size = Size(315, 26)
            for lbl_text in self.type_labels:
                cmb.Items.Add(lbl_text)

            chosen_lbl = None
            chosen_thick = "50"

            if preset_items and i < len(preset_items):
                p_lbl, p_thick = preset_items[i]
                if p_lbl in self.type_labels:
                    chosen_lbl = p_lbl
                if p_thick:
                    chosen_thick = p_thick
            elif i < len(prev_vals):
                if prev_vals[i][0] in self.type_labels:
                    chosen_lbl = prev_vals[i][0]
                if prev_vals[i][1]:
                    chosen_thick = prev_vals[i][1]

            if chosen_lbl is not None:
                cmb.SelectedItem = chosen_lbl
            elif cmb.Items.Count > 0:
                cmb.SelectedIndex = min(i, cmb.Items.Count - 1)
            self.pnl_layers.Controls.Add(cmb)

            lbl_d = Label()
            lbl_d.Text = u"Do day (mm)"
            lbl_d.Location = Point(4, y + 33)
            lbl_d.Size = Size(85, 24)
            self.pnl_layers.Controls.Add(lbl_d)

            txt = TextBox()
            txt.Text = chosen_thick
            txt.Location = Point(95, y + 30)
            txt.Size = Size(130, 26)
            self.pnl_layers.Controls.Add(txt)

            self.layer_rows.append((cmb, txt))
            y += row_step

        visible_h = min(max(count * row_step + 8, 90), 310)
        self.pnl_layers.Size = Size(440, visible_h)
        btn_y = self.pnl_top + visible_h + 12
        self.btn_ok.Location = Point(225, btn_y)
        self.btn_cancel.Location = Point(358, btn_y)
        self.ClientSize = Size(468, btn_y + 44)

    def _on_ok(self, sender, args):
        n = self._parse_layer_count()
        if n is None:
            return
        if len(self.layer_rows) != n:
            self._rebuild_layer_rows(n)

        master_dim = bool(self.chk_enable_dim.Checked)
        configs = []
        for cmb, txt in self.layer_rows:
            chosen = cmb.SelectedItem
            eid = self.label_to_id.get(chosen, ElementId.InvalidElementId)
            if eid == ElementId.InvalidElementId:
                return

            raw_txt = (txt.Text or "").strip().replace(",", ".")
            try:
                val_mm = float(raw_txt)
            except ValueError:
                return

            if val_mm <= 0.0:
                return

            configs.append((eid, val_mm))

        self.is_update_mode = bool(self.chk_update.Checked)
        self.enable_dim = master_dim
        sel_dt_lbl = self.cmb_dim_type.SelectedItem
        self.selected_dim_type = self.dim_label_to_type.get(sel_dt_lbl, None)
        sel_dm_lbl = self.cmb_dim_mode.SelectedItem
        self.selected_dim_mode = self._dim_mode_label_to_key.get(sel_dm_lbl, DIM_MODE_FLAT)

        _save_ui_settings(self.enable_dim, sel_dt_lbl, self.selected_dim_mode)

        self.layer_configs = configs
        self.DialogResult = DialogResult.OK
        self.Close()


def _same_pt(a, b, tol=PT_TOL):
    return a.DistanceTo(b) <= tol


def build_ordered_chains(line_items):
    segments = []
    for eid, crv in line_items:
        p0 = crv.GetEndPoint(0)
        p1 = crv.GetEndPoint(1)
        if p0.DistanceTo(p1) > 1e-6:
            segments.append({"eid": eid, "p0": p0, "p1": p1})

    used = [False] * len(segments)
    chains = []

    for i in range(len(segments)):
        if used[i]:
            continue
        used[i] = True
        pts = [segments[i]["p0"], segments[i]["p1"]]
        ids = [segments[i]["eid"]]

        extended = True
        while extended:
            extended = False
            tail = pts[-1]
            head = pts[0]

            for j in range(len(segments)):
                if used[j]:
                    continue
                s0, s1 = segments[j]["p0"], segments[j]["p1"]
                if _same_pt(tail, s0):
                    pts.append(s1)
                    ids.append(segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break
                elif _same_pt(tail, s1):
                    pts.append(s0)
                    ids.append(segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break
                elif _same_pt(head, s1):
                    pts.insert(0, s0)
                    ids.insert(0, segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break
                elif _same_pt(head, s0):
                    pts.insert(0, s1)
                    ids.insert(0, segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break

        chains.append({"pts": pts, "ids": ids})

    return chains


def _line_intersection_2d(p1, d1, p2, d2):
    n_perp = d1.CrossProduct(d2)
    if n_perp.GetLength() <= 1e-7:
        return None

    w = p1 - p2
    u_ax = d1.Normalize()
    v_ax = w - u_ax.Multiply(w.DotProduct(u_ax))
    if v_ax.GetLength() <= 1e-9:
        v_ax = d2 - u_ax.Multiply(d2.DotProduct(u_ax))
    if v_ax.GetLength() <= 1e-9:
        return None
    v_ax = v_ax.Normalize()

    a11, a12 = d1.DotProduct(u_ax), -d2.DotProduct(u_ax)
    a21, a22 = d1.DotProduct(v_ax), -d2.DotProduct(v_ax)
    b1, b2 = -(p1 - p2).DotProduct(u_ax), -(p1 - p2).DotProduct(v_ax)

    det = a11 * a22 - a12 * a21
    if abs(det) <= 1e-9:
        return None

    t = (b1 * a22 - b2 * a12) / det
    return p1 + d1.Multiply(t)


def _segment_normal(p_start, p_end, view_dir, flip=False):
    seg_vec = p_end - p_start
    if seg_vec.GetLength() <= 1e-7:
        return XYZ.Zero
    tangent = seg_vec.Normalize()
    n = view_dir.CrossProduct(tangent) if flip else tangent.CrossProduct(view_dir)
    if n.GetLength() <= 1e-7:
        n = tangent.CrossProduct(XYZ(0, 0, 1))
    return n.Normalize()


def _clean_chain_points(chain_pts):
    pts = [chain_pts[0]]
    for p in chain_pts[1:]:
        if not _same_pt(pts[-1], p, 1e-6):
            pts.append(p)
    if len(pts) < 2:
        return [], False
    is_closed = len(pts) >= 3 and _same_pt(pts[0], pts[-1], PT_TOL)
    if is_closed:
        pts = pts[:-1]
    if len(pts) < 2:
        return [], False
    return pts, is_closed


def _compute_offset_vertices(pts, is_closed, seg_dirs, seg_normals, dist_feet):
    if dist_feet <= 1e-7:
        return list(pts)

    n_seg = len(seg_dirs)
    off_pts = []
    max_miter_dist = max(dist_feet * 4.0, 0.5)

    for idx in range(len(pts)):
        p_curr = pts[idx]
        if not is_closed and idx == 0:
            off_pts.append(p_curr + seg_normals[0].Multiply(dist_feet))
        elif not is_closed and idx == len(pts) - 1:
            off_pts.append(p_curr + seg_normals[-1].Multiply(dist_feet))
        else:
            prev_i = (idx - 1) % n_seg
            curr_i = idx % n_seg
            q_prev = p_curr + seg_normals[prev_i].Multiply(dist_feet)
            q_curr = p_curr + seg_normals[curr_i].Multiply(dist_feet)
            inter = _line_intersection_2d(q_prev, seg_dirs[prev_i], q_curr, seg_dirs[curr_i])
            if inter is not None and inter.DistanceTo(p_curr) <= max_miter_dist:
                off_pts.append(inter)
            else:
                avg_n = seg_normals[prev_i] + seg_normals[curr_i]
                if avg_n.GetLength() > 1e-6:
                    avg_n = avg_n.Normalize()
                    off_pts.append(p_curr + avg_n.Multiply(dist_feet))
                else:
                    off_pts.append(q_curr)

    return off_pts


def build_layer_band_loop(chain_pts, inner_dist_feet, outer_dist_feet, view_dir, flip=False):
    if len(chain_pts) < 2 or outer_dist_feet <= inner_dist_feet + 1e-6:
        return None

    pts, is_closed = _clean_chain_points(chain_pts)
    if len(pts) < 2:
        return None

    n_seg = len(pts) if is_closed else len(pts) - 1
    seg_dirs = []
    seg_normals = []
    for i in range(n_seg):
        a = pts[i]
        b = pts[(i + 1) % len(pts)]
        seg_dirs.append((b - a).Normalize())
        seg_normals.append(_segment_normal(a, b, view_dir, flip=flip))

    inner_pts = _compute_offset_vertices(pts, is_closed, seg_dirs, seg_normals, inner_dist_feet)
    outer_pts = _compute_offset_vertices(pts, is_closed, seg_dirs, seg_normals, outer_dist_feet)

    boundary_pts = list(outer_pts) + list(reversed(inner_pts))

    clean_pts = []
    for p in boundary_pts:
        if not clean_pts or not _same_pt(clean_pts[-1], p, 1e-6):
            clean_pts.append(p)
    if len(clean_pts) > 2 and _same_pt(clean_pts[-1], clean_pts[0], 1e-6):
        clean_pts.pop()

    if len(clean_pts) < 3:
        return None

    loop = CurveLoop()
    for i in range(len(clean_pts)):
        a = clean_pts[i]
        b = clean_pts[(i + 1) % len(clean_pts)]
        if a.DistanceTo(b) > 1e-6:
            loop.Append(Line.CreateBound(a, b))

    if loop.NumberOfCurves() < 3:
        return None
    return loop


def _collect_line_items(line_ids):
    line_items = []
    for eid in line_ids:
        elem = doc.GetElement(eid)
        if isinstance(elem, DetailCurve) and isinstance(elem.GeometryCurve, Line):
            line_items.append((eid, elem.GeometryCurve))
    return line_items


def _infer_preferred_flip_from_regions(chains, target_regions, view_dir):
    """Xac dinh huong flip (False/True) nam cung phia voi cac FilledRegion cu."""
    region_pts = []
    for fr in target_regions:
        try:
            loops = fr.GetBoundaries()
            if not loops:
                continue
            for lp in loops:
                for crv in lp:
                    region_pts.append(crv.GetEndPoint(0))
                    region_pts.append(crv.GetEndPoint(1))
        except Exception:
            pass

    if not region_pts or not chains:
        return None

    score_false = 0.0
    score_true = 0.0

    for ch in chains:
        ch_pts = ch["pts"]
        if len(ch_pts) < 2:
            continue
        for i in range(len(ch_pts) - 1):
            a = ch_pts[i]
            b = ch_pts[i + 1]
            if a.DistanceTo(b) <= 1e-7:
                continue
            mid = (a + b).Multiply(0.5)
            n_false = _segment_normal(a, b, view_dir, flip=False)
            n_true = _segment_normal(a, b, view_dir, flip=True)

            for rp in region_pts:
                v = rp - mid
                if v.GetLength() > 1e-6:
                    score_false += v.DotProduct(n_false)
                    score_true += v.DotProduct(n_true)

    if abs(score_false - score_true) <= 1e-7:
        return None
    return True if score_true > score_false else False


def _build_band_loops_for_chain(ch_pts, layer_configs_feet, view_dir, preferred_flip=None):
    """Return (chosen_flip, list of (type_id, loop, inner_ft, outer_ft))."""
    if not layer_configs_feet:
        return None, []

    first_type_id, first_thick = layer_configs_feet[0]
    candidate_flips = [preferred_flip] if preferred_flip is not None else [False, True]
    if preferred_flip is not None:
        candidate_flips.append(not preferred_flip)

    chosen_flip = None
    first_loop = None
    for flp in candidate_flips:
        lp = build_layer_band_loop(ch_pts, 0.0, first_thick, view_dir, flip=flp)
        if lp is not None:
            chosen_flip = flp
            first_loop = lp
            break

    if chosen_flip is None or first_loop is None:
        return None, []

    results = [(first_type_id, first_loop, 0.0, first_thick)]
    cum_inner = first_thick
    for idx in range(1, len(layer_configs_feet)):
        layer_type_id, layer_thick = layer_configs_feet[idx]
        cum_outer = cum_inner + layer_thick
        band_loop = build_layer_band_loop(ch_pts, cum_inner, cum_outer, view_dir, flip=chosen_flip)
        if band_loop is not None:
            results.append((layer_type_id, band_loop, cum_inner, cum_outer))
        cum_inner = cum_outer

    return chosen_flip, results


# ---------------------------------------------------------------------------
# Associative Layer Dimension Engine for Created / Updated FilledRegions
# ---------------------------------------------------------------------------

def _collect_line_refs_from_geom(geom_elem, out_list):
    if geom_elem is None:
        return
    for gobj in geom_elem:
        if isinstance(gobj, Solid):
            try:
                if gobj.Edges and gobj.Edges.Size > 0:
                    for edge in gobj.Edges:
                        try:
                            ref = edge.Reference
                            if ref is None:
                                continue
                            crv = edge.AsCurve()
                            if isinstance(crv, Line) and crv.Length > 1e-6:
                                out_list.append((crv, ref))
                        except Exception:
                            pass
            except Exception:
                pass
        elif isinstance(gobj, Line):
            try:
                ref = gobj.Reference
                if ref is not None and gobj.Length > 1e-6:
                    out_list.append((gobj, ref))
            except Exception:
                pass
        elif isinstance(gobj, GeometryInstance):
            try:
                _collect_line_refs_from_geom(gobj.GetInstanceGeometry(), out_list)
            except Exception:
                pass


def _get_filled_region_line_refs(fr, target_view, cache):
    if fr is None:
        return []
    key = fr.Id
    if key in cache:
        return cache[key]
    out_list = []
    try:
        opts = Options()
        opts.View = target_view
        opts.ComputeReferences = True
        opts.IncludeNonVisibleObjects = False
        geom = fr.get_Geometry(opts)
        _collect_line_refs_from_geom(geom, out_list)
    except Exception:
        pass
    cache[key] = out_list
    return out_list


def _find_edge_ref_at_offset(line_refs, p_start, seg_dir, seg_normal, target_dist,
                             seg_len, preferred_u=None, dist_tol=0.005):
    """Find the FilledRegion edge Reference parallel to seg_dir at signed offset target_dist."""
    best = None  # (score, ref, u_lo, u_hi)
    for crv, ref in line_refs:
        try:
            cdir = crv.Direction
            if abs(cdir.DotProduct(seg_dir)) < 0.995:
                continue
            p0 = crv.GetEndPoint(0)
            p1 = crv.GetEndPoint(1)
            mid = (p0 + p1).Multiply(0.5)
            d = (mid - p_start).DotProduct(seg_normal)
            d_err = abs(d - target_dist)
            if d_err > dist_tol:
                continue

            u0 = (p0 - p_start).DotProduct(seg_dir)
            u1 = (p1 - p_start).DotProduct(seg_dir)
            u_lo = min(u0, u1)
            u_hi = max(u0, u1)

            overlap = min(u_hi, seg_len) - max(u_lo, 0.0)
            if preferred_u is not None:
                if u_lo - 1e-3 <= preferred_u <= u_hi + 1e-3:
                    dist_u = 0.0
                else:
                    dist_u = min(abs(preferred_u - u_lo), abs(preferred_u - u_hi))
                score = (-dist_u, overlap, -d_err)
            else:
                score = (overlap, u_hi - u_lo, -d_err)

            if best is None or score > best[0]:
                best = (score, ref, u_lo, u_hi)
        except Exception:
            continue

    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


def _get_chain_segments(chain_pts, view_dir, flip):
    pts, is_closed = _clean_chain_points(chain_pts)
    if len(pts) < 2:
        return []
    n_seg = len(pts) if is_closed else len(pts) - 1
    segs = []
    for i in range(n_seg):
        a = pts[i]
        b = pts[(i + 1) % len(pts)]
        L = a.DistanceTo(b)
        if L <= 1e-5:
            continue
        sdir = (b - a).Normalize()
        snorm = _segment_normal(a, b, view_dir, flip=flip)
        segs.append({
            "idx": i,
            "a": a,
            "b": b,
            "len": L,
            "dir": sdir,
            "normal": snorm,
        })
    return segs


def _select_auto_segments(segs, target_view, dim_mode):
    if not segs:
        return []
    if dim_mode == DIM_MODE_LONGEST:
        return [max(segs, key=lambda s: s["len"])]
    if dim_mode == DIM_MODE_ALL:
        valid = [s for s in segs if s["len"] >= mm_to_feet(10.0)]
        return valid if valid else [max(segs, key=lambda s: s["len"])]

    # Default: DIM_MODE_FLAT -> horizontal or vertical segments on screen
    v_right = target_view.RightDirection.Normalize() if target_view.RightDirection else XYZ(1, 0, 0)
    v_up = target_view.UpDirection.Normalize() if target_view.UpDirection else XYZ(0, 1, 0)
    min_len = mm_to_feet(10.0)
    flat_segs = []
    for s in segs:
        if s["len"] < min_len:
            continue
        d = s["dir"]
        if abs(d.DotProduct(v_right)) >= 0.998 or abs(d.DotProduct(v_up)) >= 0.998:
            flat_segs.append(s)
    if flat_segs:
        return flat_segs
    return [max(segs, key=lambda s: s["len"])]


def _disable_dim_leader(dim):
    """Turn off dimension leader line on the Dimension instance."""
    if dim is None:
        return
    try:
        p = dim.get_Parameter(BuiltInParameter.DIM_LEADER)
        if p is not None and not p.IsReadOnly:
            p.Set(0)
    except Exception:
        pass


def _weighted_pav_non_decreasing(targets, weights):
    """Weighted Pool Adjacent Violators (PAV) solver for y_0 <= y_1 <= ... <= y_{n-1}."""
    blocks = []
    for i in range(len(targets)):
        w = max(float(weights[i]), 1e-6)
        y = float(targets[i])
        blocks.append([i, i, w * y, w])
        while len(blocks) >= 2:
            b_prev = blocks[-2]
            b_curr = blocks[-1]
            if (b_prev[2] / b_prev[3]) > (b_curr[2] / b_curr[3]):
                b_prev[1] = b_curr[1]
                b_prev[2] += b_curr[2]
                b_prev[3] += b_curr[3]
                blocks.pop()
            else:
                break
    res = [0.0] * len(targets)
    for b0, b1, swy, sw in blocks:
        val = swy / sw
        for k in range(b0, b1 + 1):
            res[k] = val
    return res


def _get_dim_text_metrics_ft(dim, target_view):
    """Return (text_height_model_ft, width_factor) for dim in target_view."""
    text_size_paper_ft = mm_to_feet(1.8)
    width_factor = 1.0
    try:
        dt = doc.GetElement(dim.GetTypeId())
        if dt is not None:
            p_sz = dt.get_Parameter(BuiltInParameter.TEXT_SIZE)
            if p_sz is not None and p_sz.AsDouble() > 1e-6:
                text_size_paper_ft = float(p_sz.AsDouble())
            p_wf = dt.get_Parameter(BuiltInParameter.TEXT_WIDTH_SCALE)
            if p_wf is not None and p_wf.AsDouble() > 1e-3:
                width_factor = float(p_wf.AsDouble())
    except Exception:
        pass

    scale = 100.0
    try:
        if target_view is not None and target_view.Scale and target_view.Scale > 0:
            scale = float(target_view.Scale)
    except Exception:
        scale = 100.0

    return text_size_paper_ft * scale, width_factor


def _arrange_dim_texts_no_overlap(dim, target_view):
    """Disable leader and shift overlapping segment texts strictly along the dim axis."""
    if dim is None:
        return

    _disable_dim_leader(dim)
    try:
        doc.Regenerate()
    except Exception:
        pass

    try:
        segs = dim.Segments
        if segs is None or segs.Size < 2:
            _disable_dim_leader(dim)
            return
        dim_curve = dim.Curve
        if dim_curve is None or not isinstance(dim_curve, Line):
            _disable_dim_leader(dim)
            return
        axis = dim_curve.Direction.Normalize()
    except Exception:
        _disable_dim_leader(dim)
        return

    h_model, width_factor = _get_dim_text_metrics_ft(dim, target_view)
    p_ref = segs.get_Item(0).TextPosition

    items = []
    for i in range(segs.Size):
        seg = segs.get_Item(i)
        try:
            tp = seg.TextPosition
            s_val = float((tp - p_ref).DotProduct(axis))
            val_ft = float(seg.Value) if seg.Value is not None else 0.0
            val_str = seg.ValueString
            if not val_str:
                val_str = "{0:g}".format(round(feet_to_mm(val_ft), 1))
            n_chars = max(len(val_str.strip()), 1)
            box_w = (n_chars * 0.72 * width_factor + 0.42) * h_model
            items.append({
                "seg": seg,
                "tp": tp,
                "s": s_val,
                "val_ft": val_ft,
                "box_w": box_w,
                "half_w": 0.5 * box_w,
            })
        except Exception:
            continue

    n = len(items)
    if n < 2:
        _disable_dim_leader(dim)
        return

    items.sort(key=lambda it: it["s"])

    # Quick check: any pair actually overlapping?
    has_overlap = False
    for i in range(n - 1):
        req_gap = items[i]["half_w"] + items[i + 1]["half_w"]
        if (items[i + 1]["s"] - items[i]["s"]) < req_gap - 1e-5:
            has_overlap = True
            break

    if has_overlap:
        offsets = [0.0] * n
        for i in range(1, n):
            offsets[i] = offsets[i - 1] + items[i - 1]["half_w"] + items[i]["half_w"]

        targets = [items[i]["s"] - offsets[i] for i in range(n)]
        weights = []
        for i in range(n):
            if items[i]["val_ft"] >= items[i]["box_w"]:
                weights.append(100.0)
            elif i == 0 or i == n - 1:
                weights.append(0.2)
            else:
                weights.append(1.0)

        ys = _weighted_pav_non_decreasing(targets, weights)
        for i in range(n):
            new_s = ys[i] + offsets[i]
            delta = new_s - items[i]["s"]
            if abs(delta) > 1e-4:
                try:
                    seg = items[i]["seg"]
                    if seg.IsTextPositionAdjustable():
                        seg.TextPosition = items[i]["tp"] + axis.Multiply(delta)
                except Exception:
                    pass

    # Re-apply leader off AFTER moving TextPosition so Revit never turns leader back on
    _disable_dim_leader(dim)
    try:
        doc.Regenerate()
    except Exception:
        pass
    _disable_dim_leader(dim)


def _create_dims_on_segment(target_view, seg, layer_records, dim_type, geom_cache, preferred_u=None):
    """Create 1 continuous associative Dimension across ALL layers on one segment."""
    valid_indices = [idx for idx, rec in enumerate(layer_records) if rec["fr"] is not None]
    if not valid_indices:
        return 0

    p_start = seg["a"]
    seg_dir = seg["dir"]
    seg_normal = seg["normal"]
    seg_len = seg["len"]

    # Build boundary list: [inner of first layer, outer of each layer]
    boundaries = []  # list of (dist_ft, ref, u_lo, u_hi)

    first_rec = layer_records[valid_indices[0]]
    first_refs = _get_filled_region_line_refs(first_rec["fr"], target_view, geom_cache)
    r0, u_lo0, u_hi0 = _find_edge_ref_at_offset(
        first_refs, p_start, seg_dir, seg_normal, first_rec["inner"], seg_len, preferred_u
    )
    if r0 is not None:
        boundaries.append((first_rec["inner"], r0, u_lo0, u_hi0))

    for k in valid_indices:
        rec = layer_records[k]
        lrefs = _get_filled_region_line_refs(rec["fr"], target_view, geom_cache)
        rk, u_lok, u_hik = _find_edge_ref_at_offset(
            lrefs, p_start, seg_dir, seg_normal, rec["outer"], seg_len, preferred_u
        )
        if rk is None and (k + 1) < len(layer_records):
            nxt = layer_records[k + 1]
            if nxt["fr"] is not None and abs(nxt["inner"] - rec["outer"]) <= 1e-4:
                nrefs = _get_filled_region_line_refs(nxt["fr"], target_view, geom_cache)
                rk, u_lok, u_hik = _find_edge_ref_at_offset(
                    nrefs, p_start, seg_dir, seg_normal, nxt["inner"], seg_len, preferred_u
                )
        if rk is not None:
            if not boundaries or abs(rec["outer"] - boundaries[-1][0]) > 1e-4:
                boundaries.append((rec["outer"], rk, u_lok, u_hik))

    if len(boundaries) < 2:
        return 0

    if preferred_u is not None:
        u_dim = preferred_u
    else:
        common_lo = max(b[2] for b in boundaries if b[2] is not None)
        common_hi = min(b[3] for b in boundaries if b[3] is not None)
        if common_hi > common_lo + 1e-4:
            u_dim = 0.5 * (common_lo + common_hi)
        else:
            u_dim = 0.5 * seg_len

    d_start = boundaries[0][0]
    d_end = boundaries[-1][0]
    if abs(d_end - d_start) <= 1e-4:
        return 0

    anchor = p_start + seg_dir.Multiply(u_dim)
    dim_p0 = anchor + seg_normal.Multiply(d_start)
    dim_p1 = anchor + seg_normal.Multiply(d_end)
    if dim_p0.DistanceTo(dim_p1) <= 1e-4:
        return 0

    dim_line = Line.CreateBound(dim_p0, dim_p1)
    ref_array = ReferenceArray()
    for _, ref, _, _ in boundaries:
        ref_array.Append(ref)

    if ref_array.Size < 2:
        return 0

    try:
        if dim_type is not None:
            dim = doc.Create.NewDimension(target_view, dim_line, ref_array, dim_type)
        else:
            dim = doc.Create.NewDimension(target_view, dim_line, ref_array)
        if dim is not None:
            _arrange_dim_texts_no_overlap(dim, target_view)
            return 1
    except Exception:
        pass

    return 0


def _create_auto_dimensions(target_view, chain_records, view_dir, dim_type, dim_mode):
    """Create automatic layer dimensions inside an active Transaction (after doc.Regenerate)."""
    geom_cache = {}
    dim_count = 0
    for crec in chain_records:
        segs = _get_chain_segments(crec["pts"], view_dir, crec["flip"])
        chosen_segs = _select_auto_segments(segs, target_view, dim_mode)
        for seg in chosen_segs:
            dim_count += _create_dims_on_segment(
                target_view, seg, crec["layers"], dim_type, geom_cache, preferred_u=None
            )
    return dim_count


def _find_nearest_segment_for_point(click_pt, chain_records, view_dir):
    """Find (chain_record, seg, u_click) closest to user's picked point."""
    best = None  # (dist, crec, seg, u_click)
    for crec in chain_records:
        segs = _get_chain_segments(crec["pts"], view_dir, crec["flip"])
        if not segs or not crec["layers"]:
            continue
        max_d = max(lr["outer"] for lr in crec["layers"])
        for seg in segs:
            v = click_pt - seg["a"]
            u = v.DotProduct(seg["dir"])
            w = v.DotProduct(seg["normal"])
            du = 0.0
            if u < 0.0:
                du = -u
            elif u > seg["len"]:
                du = u - seg["len"]
            dw = 0.0
            if w < 0.0:
                dw = -w
            elif w > max_d:
                dw = w - max_d
            dist = (du * du + dw * dw) ** 0.5
            if best is None or dist < best[0]:
                best = (dist, crec, seg, u)
    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


def _ensure_view_sketch_plane(target_view, view_dir):
    """Ensure target_view has an active SketchPlane (required by PickPoint on Sections/Elevations)."""
    try:
        if target_view.SketchPlane is not None:
            return
        with Transaction(doc, "_EnsureSketchPlane") as t_sp:
            t_sp.Start()
            plane = Plane.CreateByNormalAndOrigin(view_dir, target_view.Origin)
            target_view.SketchPlane = SketchPlane.Create(doc, plane)
            t_sp.Commit()
    except Exception:
        pass


def _run_interactive_pick_dimensions(target_view, chain_records, view_dir, dim_type):
    """Let user click 1 or more spots on the view to place layer dims (ESC to finish)."""
    _ensure_view_sketch_plane(target_view, view_dir)
    total_dims = 0
    while True:
        try:
            pt = uidoc.Selection.PickPoint(
                u"Click vi tri dat Dim cac lop Fill (ESC de ket thuc)"
            )
        except OperationCanceledException:
            break

        crec, seg, u_click = _find_nearest_segment_for_point(pt, chain_records, view_dir)
        if crec is None or seg is None:
            continue

        with Transaction(doc, "Create Layer Dimension at Picked Point") as t_dim:
            t_dim.Start()
            cnt = _create_dims_on_segment(
                target_view, seg, crec["layers"], dim_type, {}, preferred_u=u_click
            )
            if cnt > 0:
                t_dim.Commit()
                total_dims += cnt
                try:
                    uidoc.RefreshActiveView()
                except Exception:
                    pass
            else:
                t_dim.RollBack()
    return total_dims


# ---------------------------------------------------------------------------
# Create & Update Filled Regions (+ Optional Layer Dimensions)
# ---------------------------------------------------------------------------

def create_multilayer_fill_regions(target_view, line_ids, layer_configs_feet,
                                   enable_dim=False, dim_type=None, dim_mode=DIM_MODE_FLAT):
    if not layer_configs_feet:
        return 0

    line_items = _collect_line_items(line_ids)
    if not line_items:
        return 0

    chains = build_ordered_chains(line_items)
    view_dir = target_view.ViewDirection.Normalize() if target_view.ViewDirection else XYZ(0, 0, 1)
    created_count = 0
    ids_to_delete = []
    seen_del = set()
    chain_records = []
    want_dim = bool(enable_dim)
    default_ls_id = get_line_style_id_by_name(doc, DEFAULT_SKETCH_LINE_STYLE_NAME)

    tg = TransactionGroup(doc, "Create Multi-Layer Fill Region")
    tg.Start()
    try:
        with Transaction(doc, "Create Multi-Layer Fill Region & Delete Ref Lines") as t:
            t.Start()
            for ch in chains:
                chosen_flip, band_loops = _build_band_loops_for_chain(
                    ch["pts"], layer_configs_feet, view_dir
                )
                if chosen_flip is None:
                    continue

                layer_recs = []
                for layer_type_id, band_loop, inner_ft, outer_ft in band_loops:
                    fr = None
                    try:
                        fr = FilledRegion.Create(doc, layer_type_id, target_view.Id, [band_loop])
                        apply_default_sketch_line_style(doc, fr, default_ls_id)
                        created_count += 1
                    except Exception:
                        fr = None
                    layer_recs.append({
                        "fr": fr,
                        "inner": inner_ft,
                        "outer": outer_ft,
                    })

                chain_records.append({
                    "pts": ch["pts"],
                    "flip": chosen_flip,
                    "layers": layer_recs,
                })

                for eid in ch["ids"]:
                    if eid not in seen_del:
                        seen_del.add(eid)
                        ids_to_delete.append(eid)

            for eid in ids_to_delete:
                try:
                    if doc.GetElement(eid) is not None:
                        doc.Delete(eid)
                except Exception:
                    pass

            if want_dim and dim_mode != DIM_MODE_PICK and chain_records:
                doc.Regenerate()
                _create_auto_dimensions(target_view, chain_records, view_dir, dim_type, dim_mode)

            t.Commit()

        if want_dim and dim_mode == DIM_MODE_PICK and chain_records:
            try:
                uidoc.RefreshActiveView()
            except Exception:
                pass
            _run_interactive_pick_dimensions(target_view, chain_records, view_dir, dim_type)

        tg.Assimilate()
    except Exception:
        try:
            if tg.HasStarted():
                tg.RollBack()
        except Exception:
            pass
        raise

    return created_count


def update_fill_regions_from_new_lines(target_view, line_ids, region_ids, layer_configs_feet,
                                       enable_dim=False, dim_type=None, dim_mode=DIM_MODE_FLAT):
    if not layer_configs_feet:
        return 0

    line_items = _collect_line_items(line_ids)
    if not line_items:
        return 0

    chains = build_ordered_chains(line_items)
    if not chains:
        return 0

    target_regions = []
    for rid in region_ids:
        elem = doc.GetElement(rid)
        if isinstance(elem, FilledRegion):
            target_regions.append(elem)

    if not target_regions:
        return 0

    view_dir = target_view.ViewDirection.Normalize() if target_view.ViewDirection else XYZ(0, 0, 1)
    locked_flip = _infer_preferred_flip_from_regions(chains, target_regions, view_dir)

    generated_bands = []  # list of (chain_idx, type_id, loop, inner_ft, outer_ft)
    chain_meta = []       # list of {"pts": ..., "flip": ..., "layers": []}
    ids_to_delete = []
    seen_del = set()

    for ch in chains:
        chosen_flip, band_loops = _build_band_loops_for_chain(
            ch["pts"], layer_configs_feet, view_dir, preferred_flip=locked_flip
        )
        if chosen_flip is not None:
            c_idx = len(chain_meta)
            chain_meta.append({
                "pts": ch["pts"],
                "flip": chosen_flip,
                "layers": [],
            })
            for layer_type_id, band_loop, inner_ft, outer_ft in band_loops:
                generated_bands.append((c_idx, layer_type_id, band_loop, inner_ft, outer_ft))
        for eid in ch["ids"]:
            if eid not in seen_del:
                seen_del.add(eid)
                ids_to_delete.append(eid)

    if not generated_bands:
        return 0

    updated_count = 0
    want_dim = bool(enable_dim)
    default_ls_id = get_line_style_id_by_name(doc, DEFAULT_SKETCH_LINE_STYLE_NAME)

    tg = TransactionGroup(doc, "Update Fill Regions from New Ref Lines")
    tg.Start()
    try:
        with Transaction(doc, "Update Fill Regions from New Ref Lines") as t:
            t.Start()

            pair_count = min(len(target_regions), len(generated_bands))
            for i in range(pair_count):
                fr = target_regions[i]
                c_idx, new_type_id, new_loop, inner_ft, outer_ft = generated_bands[i]
                final_fr = None
                try:
                    if fr.GetTypeId() != new_type_id:
                        fr.ChangeTypeId(new_type_id)
                    fr.SetBoundaries([new_loop])
                    apply_default_sketch_line_style(doc, fr, default_ls_id)
                    final_fr = fr
                    updated_count += 1
                except Exception:
                    try:
                        owner_view_id = fr.OwnerViewId if fr.OwnerViewId != ElementId.InvalidElementId else target_view.Id
                        final_fr = FilledRegion.Create(doc, new_type_id, owner_view_id, [new_loop])
                        apply_default_sketch_line_style(doc, final_fr, default_ls_id)
                        doc.Delete(fr.Id)
                        updated_count += 1
                    except Exception:
                        final_fr = None
                chain_meta[c_idx]["layers"].append({
                    "fr": final_fr,
                    "inner": inner_ft,
                    "outer": outer_ft,
                })

            for i in range(pair_count, len(generated_bands)):
                c_idx, new_type_id, new_loop, inner_ft, outer_ft = generated_bands[i]
                final_fr = None
                try:
                    final_fr = FilledRegion.Create(doc, new_type_id, target_view.Id, [new_loop])
                    apply_default_sketch_line_style(doc, final_fr, default_ls_id)
                    updated_count += 1
                except Exception:
                    final_fr = None
                chain_meta[c_idx]["layers"].append({
                    "fr": final_fr,
                    "inner": inner_ft,
                    "outer": outer_ft,
                })

            for i in range(pair_count, len(target_regions)):
                extra_fr = target_regions[i]
                try:
                    if doc.GetElement(extra_fr.Id) is not None:
                        doc.Delete(extra_fr.Id)
                except Exception:
                    pass

            for eid in ids_to_delete:
                try:
                    if doc.GetElement(eid) is not None:
                        doc.Delete(eid)
                except Exception:
                    pass

            if want_dim and dim_mode != DIM_MODE_PICK and chain_meta:
                doc.Regenerate()
                _create_auto_dimensions(target_view, chain_meta, view_dir, dim_type, dim_mode)

            t.Commit()

        if want_dim and dim_mode == DIM_MODE_PICK and chain_meta:
            try:
                uidoc.RefreshActiveView()
            except Exception:
                pass
            _run_interactive_pick_dimensions(target_view, chain_meta, view_dir, dim_type)

        tg.Assimilate()
    except Exception:
        try:
            if tg.HasStarted():
                tg.RollBack()
        except Exception:
            pass
        raise

    return updated_count


def _pick_element_ids(prompt_text, selection_filter):
    try:
        refs = uidoc.Selection.PickObjects(ObjectType.Element, selection_filter, prompt_text)
    except OperationCanceledException:
        return None

    result = []
    seen = set()
    for r in refs:
        if r and r.ElementId != ElementId.InvalidElementId and r.ElementId not in seen:
            seen.add(r.ElementId)
            result.append(r.ElementId)
    return result


def main():
    type_labels, label_to_id, id_to_label = get_filled_region_types(doc)
    if not type_labels:
        raise Exception("Du an hien tai chua co Filled Region Type nao.")

    dim_type_labels, dim_label_to_type = get_linear_dimension_types(doc)

    dlg_init = MultiLayerFillRegionForm(
        line_count=0,
        type_labels=type_labels,
        label_to_id=label_to_id,
        id_to_label=id_to_label,
        dim_type_labels=dim_type_labels,
        dim_label_to_type=dim_label_to_type,
        preset_regions=None,
        default_update=False,
        lock_update_checkbox=False
    )
    if dlg_init.ShowDialog() != DialogResult.OK:
        return

    line_filter = DetailLineSelectionFilter()

    if dlg_init.is_update_mode:
        new_line_ids = _pick_element_ids(
            u"Quet chon 2D Line ref MOI (Ctrl: them, Shift: bo), sau do bam Finish",
            line_filter
        )
        if not new_line_ids:
            return

        region_filter = FilledRegionSelectionFilter()
        region_ids = _pick_element_ids(
            u"Quet chon cac Fill Region CAN CAP NHAT (Ctrl: them, Shift: bo), sau do bam Finish",
            region_filter
        )
        if not region_ids:
            return

        selected_regions = []
        for rid in region_ids:
            el = doc.GetElement(rid)
            if isinstance(el, FilledRegion):
                selected_regions.append(el)
        if not selected_regions:
            return

        dlg_edit = MultiLayerFillRegionForm(
            line_count=len(new_line_ids),
            type_labels=type_labels,
            label_to_id=label_to_id,
            id_to_label=id_to_label,
            dim_type_labels=dim_type_labels,
            dim_label_to_type=dim_label_to_type,
            preset_regions=selected_regions,
            default_update=True,
            lock_update_checkbox=True
        )
        if dlg_edit.ShowDialog() != DialogResult.OK or not dlg_edit.layer_configs:
            return

        configs_feet = [
            (type_eid, mm_to_feet(thick_mm))
            for type_eid, thick_mm in dlg_edit.layer_configs
        ]
        update_fill_regions_from_new_lines(
            view,
            new_line_ids,
            region_ids,
            configs_feet,
            enable_dim=dlg_edit.enable_dim,
            dim_type=dlg_edit.selected_dim_type,
            dim_mode=dlg_edit.selected_dim_mode,
        )
    else:
        if not dlg_init.layer_configs:
            return

        selected_line_ids = _pick_element_ids(
            u"Quet hoac click chon 2D Line (Ctrl: them, Shift: bo), sau do bam Finish",
            line_filter
        )
        if not selected_line_ids:
            return

        configs_feet = [
            (type_eid, mm_to_feet(thick_mm))
            for type_eid, thick_mm in dlg_init.layer_configs
        ]
        create_multilayer_fill_regions(
            view,
            selected_line_ids,
            configs_feet,
            enable_dim=dlg_init.enable_dim,
            dim_type=dlg_init.selected_dim_type,
            dim_mode=dlg_init.selected_dim_mode,
        )


if __name__ == "__main__":
    main()
