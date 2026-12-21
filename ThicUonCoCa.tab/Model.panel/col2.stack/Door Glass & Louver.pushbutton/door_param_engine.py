# -*- coding: utf-8 -*-
"""Door Glass & Louver parameter auto-detection, exact rebate/frame calibration,
combined Glass+Louver solver, and Revit updater.

Calibrated across the full Japanese & English door family library (771+ .rfa doors):
- Exact clear opening W x H (幅 x 高さ) vs physical rebated panel (パネル幅 x パネル高)
  and frame rebate insets (戸当見付 / undercut) for swing doors, double doors (両開/親子),
  sliding doors (片引/引込/ハンガー), and upper transom panels (ラフ高 - 高さ = 上部パネル).
- Full support for shared Slit parameters (スリット幅, スリット左 / スリット 左, スリット中央)
  as well as independent Glass (ガラス上/下/左/右/幅/高) and Louver (ガラリ上/下/左/右/幅/高).
"""
from __future__ import division, print_function

import re
import unicodedata

try:
    from Autodesk.Revit.DB import (
        BuiltInCategory,
        BuiltInParameter,
        FamilyInstance,
        FilteredElementCollector,
        StorageType,
        Transaction,
        UnitUtils,
    )
    _HAS_REVIT = True
except Exception:
    _HAS_REVIT = False

try:
    from Autodesk.Revit.DB import SpecTypeId, UnitTypeId
    _HAS_FORGE_UNITS = True
except Exception:
    SpecTypeId = None
    UnitTypeId = None
    _HAS_FORGE_UNITS = False

try:
    from Autodesk.Revit.DB import DisplayUnitType, ParameterType
except Exception:
    DisplayUnitType = None
    ParameterType = None

from door_geometry_engine import extract_door_geometry_snapshot
from door_mapping_store import get_family_mapping_profile

FEET_TO_MM = 304.8
MM_TO_FEET = 1.0 / 304.8
EPS_MM = 0.05

ROLE_KEYS = (
    "visible",
    "width",
    "height",
    "offset_left",
    "offset_right",
    "offset_top",
    "offset_bottom",
)

ROLE_LABELS = {
    "visible": u"Bật / Tắt (Yes/No)",
    "width": u"Rộng (W)",
    "height": u"Cao (H)",
    "offset_left": u"Cách mép Trái (L)",
    "offset_right": u"Cách mép Phải (R)",
    "offset_top": u"Cách mép Trên (T)",
    "offset_bottom": u"Cách mép Dưới (B)",
}

FEATURE_LABELS = {
    "glass": u"Kính (Glass)",
    "louver": u"Lá sách (Louver)",
}

LEAF_LABELS = {
    "main": u"Cánh chính",
    "sub": u"Cánh phụ",
}


# ---------------------------------------------------------------------------
# Basic text & unit helpers
# ---------------------------------------------------------------------------
def to_unicode(val):
    if val is None:
        return u""
    try:
        if isinstance(val, unicode):
            return val
    except NameError:
        if isinstance(val, str):
            return val
    try:
        return u"{0}".format(val)
    except Exception:
        try:
            return str(val).decode("utf-8", "ignore")
        except Exception:
            return u""


def normalize_name(name):
    txt = to_unicode(name)
    try:
        txt = unicodedata.normalize("NFKC", txt)
    except Exception:
        pass
    return txt.strip().lower()


def compact_jp(name):
    """Normalized name with spaces/underscores removed (handles 'スリット 左' == 'スリット左')."""
    return re.sub(r"[\s_\-・]+", u"", normalize_name(name))


def tokenize_english(norm_txt):
    return [t for t in re.split(r"[^a-z0-9]+", norm_txt) if t]


def get_id_val(elem_id):
    if elem_id is None:
        return -1
    if hasattr(elem_id, "Value"):
        return int(elem_id.Value)
    return int(elem_id.IntegerValue)


def feet_to_mm(feet_val):
    if feet_val is None:
        return 0.0
    if _HAS_REVIT and _HAS_FORGE_UNITS and UnitTypeId is not None:
        try:
            return float(UnitUtils.ConvertFromInternalUnits(float(feet_val), UnitTypeId.Millimeters))
        except Exception:
            pass
    if _HAS_REVIT and DisplayUnitType is not None:
        try:
            return float(UnitUtils.ConvertFromInternalUnits(float(feet_val), DisplayUnitType.DUT_MILLIMETERS))
        except Exception:
            pass
    return float(feet_val) * FEET_TO_MM


def mm_to_feet(mm_val):
    if mm_val is None:
        return 0.0
    if _HAS_REVIT and _HAS_FORGE_UNITS and UnitTypeId is not None:
        try:
            return float(UnitUtils.ConvertToInternalUnits(float(mm_val), UnitTypeId.Millimeters))
        except Exception:
            pass
    if _HAS_REVIT and DisplayUnitType is not None:
        try:
            return float(UnitUtils.ConvertToInternalUnits(float(mm_val), DisplayUnitType.DUT_MILLIMETERS))
        except Exception:
            pass
    return float(mm_val) * MM_TO_FEET


def fmt_mm(val):
    try:
        f = float(val)
        if abs(f) < 0.05:
            return u"0"
        if abs(f - round(f)) < 0.05:
            return u"{0}".format(int(round(f)))
        return u"{0:.1f}".format(f)
    except Exception:
        return u"0"


def parse_mm(text, fallback=0.0):
    try:
        s = to_unicode(text).strip().replace(u",", u"").replace(u"mm", u"").strip()
        return float(s)
    except Exception:
        return float(fallback)


# ---------------------------------------------------------------------------
# Revit Parameter Inspection
# ---------------------------------------------------------------------------
def _is_yesno_param(param):
    if not _HAS_REVIT or param is None:
        return False
    try:
        if param.StorageType != StorageType.Integer:
            return False
    except Exception:
        return False
    defn = param.Definition
    if defn is None:
        return False
    if _HAS_FORGE_UNITS and SpecTypeId is not None:
        try:
            if defn.GetDataType() == SpecTypeId.Boolean.YesNo:
                return True
        except Exception:
            pass
    if ParameterType is not None:
        try:
            if defn.ParameterType == ParameterType.YesNo:
                return True
        except Exception:
            pass
    return False


def _is_length_param(param):
    if not _HAS_REVIT or param is None:
        return False
    try:
        if param.StorageType != StorageType.Double:
            return False
    except Exception:
        return False
    defn = param.Definition
    if defn is None:
        return False
    if _HAS_FORGE_UNITS and SpecTypeId is not None:
        try:
            dtype = defn.GetDataType()
            return bool(dtype == SpecTypeId.Length)
        except Exception:
            pass
    if ParameterType is not None:
        try:
            return bool(defn.ParameterType == ParameterType.Length)
        except Exception:
            pass
    return False


def _get_param_group_label(param):
    try:
        defn = param.Definition
        if defn is None:
            return u""
        if hasattr(defn, "GetGroupTypeId"):
            gid = defn.GetGroupTypeId()
            if gid is not None and hasattr(gid, "TypeId"):
                return to_unicode(gid.TypeId)
        if hasattr(defn, "ParameterGroup"):
            return to_unicode(defn.ParameterGroup)
    except Exception:
        pass
    return u""


def _get_builtin_param_id(param):
    try:
        defn = param.Definition
        if hasattr(defn, "BuiltInParameter"):
            return int(defn.BuiltInParameter)
    except Exception:
        pass
    return 0


class ParamEntry(object):
    """Normalized descriptor of a single Revit parameter (Type or Instance)."""

    def __init__(
        self,
        name,
        scope,
        storage_type,
        is_length=False,
        is_yesno=False,
        is_readonly=False,
        value_mm=0.0,
        value_bool=False,
        value_text=u"",
        builtin_id=0,
        group_label=u"",
        revit_param=None,
    ):
        self.name = to_unicode(name)
        self.norm_name = normalize_name(self.name)
        self.compact_name = compact_jp(self.name)
        self.tokens = tokenize_english(self.norm_name)
        self.scope = scope
        self.storage_type = storage_type
        self.is_length = bool(is_length)
        self.is_yesno = bool(is_yesno)
        self.is_readonly = bool(is_readonly)
        self.value_mm = float(value_mm)
        self.value_bool = bool(value_bool)
        self.value_text = to_unicode(value_text)
        self.builtin_id = int(builtin_id)
        self.group_label = to_unicode(group_label)
        self.revit_param = revit_param

    @property
    def key(self):
        return u"{0}:{1}".format(self.scope, self.name)

    @property
    def display_label(self):
        scope_tag = u"Type" if self.scope == "type" else u"Inst"
        ro_tag = u" [RO]" if self.is_readonly else u""
        if self.is_length:
            val_str = u"{0} mm".format(fmt_mm(self.value_mm))
        elif self.is_yesno:
            val_str = u"ON" if self.value_bool else u"OFF"
        else:
            val_str = self.value_text
        return u"[{0}{1}] {2}  ({3})".format(scope_tag, ro_tag, self.name, val_str)


def is_door_element(elem):
    if not _HAS_REVIT or elem is None:
        return False
    try:
        if not isinstance(elem, FamilyInstance):
            return False
        if elem.Category is None:
            return False
        return get_id_val(elem.Category.Id) == int(BuiltInCategory.OST_Doors)
    except Exception:
        return False


def extract_door_param_entries(door_inst):
    entries = []
    seen_keys = set()

    def _collect_from_element(elem, scope):
        if elem is None:
            return
        try:
            params = elem.Parameters
        except Exception:
            return
        for p in params:
            try:
                defn = p.Definition
                if defn is None:
                    continue
                pname = to_unicode(defn.Name)
                if not pname:
                    continue
                k = u"{0}:{1}".format(scope, pname)
                if k in seen_keys:
                    continue
                seen_keys.add(k)

                stype = p.StorageType
                stype_name = to_unicode(stype)
                is_len = _is_length_param(p)
                is_yn = _is_yesno_param(p)
                is_ro = bool(p.IsReadOnly)
                val_mm = 0.0
                val_bool = False
                val_txt = u""

                if is_len:
                    try:
                        val_mm = feet_to_mm(p.AsDouble())
                    except Exception:
                        val_mm = 0.0
                    val_txt = u"{0} mm".format(fmt_mm(val_mm))
                elif is_yn:
                    try:
                        val_bool = bool(p.AsInteger() != 0)
                    except Exception:
                        val_bool = False
                    val_txt = u"ON" if val_bool else u"OFF"
                elif stype == StorageType.Double:
                    try:
                        val_txt = u"{0:.2f}".format(p.AsDouble())
                    except Exception:
                        val_txt = u""
                elif stype == StorageType.Integer:
                    try:
                        val_txt = u"{0}".format(p.AsInteger())
                    except Exception:
                        val_txt = u""
                elif stype == StorageType.String:
                    try:
                        val_txt = to_unicode(p.AsString())
                    except Exception:
                        val_txt = u""
                else:
                    try:
                        val_txt = to_unicode(p.AsValueString())
                    except Exception:
                        val_txt = u""

                entries.append(
                    ParamEntry(
                        name=pname,
                        scope=scope,
                        storage_type=stype_name,
                        is_length=is_len,
                        is_yesno=is_yn,
                        is_readonly=is_ro,
                        value_mm=val_mm,
                        value_bool=val_bool,
                        value_text=val_txt,
                        builtin_id=_get_builtin_param_id(p),
                        group_label=_get_param_group_label(p),
                        revit_param=p,
                    )
                )
            except Exception:
                continue

    symbol = None
    try:
        symbol = door_inst.Symbol
    except Exception:
        symbol = None

    _collect_from_element(symbol, "type")
    _collect_from_element(door_inst, "instance")
    entries.sort(key=lambda e: (0 if e.scope == "type" else 1, e.name.lower()))
    return entries


def count_doors_of_same_type(doc, symbol_id):
    if not _HAS_REVIT or doc is None or symbol_id is None:
        return 1
    try:
        target_val = get_id_val(symbol_id)
        cnt = 0
        col = (
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_Doors)
            .WhereElementIsNotElementType()
        )
        for d in col:
            try:
                if get_id_val(d.GetTypeId()) == target_val:
                    cnt += 1
            except Exception:
                pass
        return max(1, cnt)
    except Exception:
        return 1


# ---------------------------------------------------------------------------
# Keyword Dictionaries (Calibrated to 771 Japanese .rfa doors + English doors)
# ---------------------------------------------------------------------------
LOUVER_JP_KEYWORDS = (
    u"ガラリ",
    u"がらり",
    u"ルーバー",
    u"ルーパー",
    u"ﾙｰﾊﾞｰ",
    u"ｶﾞﾗﾘ",
    u"換気口",
    u"換気",
    u"通気口",
    u"通気",
    u"グリル",
    u"ｸﾞﾘﾙ",
)

LOUVER_EN_SUBSTR = (
    u"louver",
    u"louvre",
    u"grille",
    u"grill",
    u"ventilation",
    u"airvent",
)

LOUVER_EN_TOKENS = (
    u"louver",
    u"louvre",
    u"lv",
    u"lvr",
    u"gll",
    u"vent",
    u"grille",
    u"grill",
    u"glr",
    u"slat",
)

GLASS_JP_KEYWORDS = (
    u"ガラス",
    u"がらす",
    u"ｶﾞﾗｽ",
    u"硝子",
    u"明り取り",
    u"明かり取り",
    u"採光",
    u"のぞき窓",
    u"覗き窓",
    u"小窓",
    u"窓",
    u"ビジョングラス",
    u"ビジョンパネル",
    u"ビジョン",
    u"ﾋﾞｼﾞｮﾝ",
    u"視認",
)

SHARED_SLIT_KEYWORDS = (
    u"スリット",
    u"ｽﾘｯﾄ",
    u"slit",
)

GLASS_EN_SUBSTR = (
    u"glass",
    u"glazing",
    u"glaze",
    u"vision",
    u"viewpanel",
    u"viewing",
    u"peep",
    u"window",
    u"lite",
    u"lightpanel",
)

EXCLUDE_FEATURE_SUBSTR = (
    u"transom",
    u"sidelight",
    u"sidelite",
    u"欄間",
    u"ランマ",
    u"ﾗﾝﾏ",
    u"袖",
    u"フィックス",
    u"fix",
    u"上部パネル",
    u"jamb",
    u"mullion",
    u"無目",
    u"方立",
    u"default sill",
    u"rough",
    u"ラフ",
    u"粗",
    u"thickness",
    u"厚",
    u"t=",
    u"ピッチ",
    u"pitch",
    u"枚数",
    u"本数",
    u"角度",
    u"angle",
    u"羽根",
    u"blade",
    u"material",
    u"マテリアル",
    u"仕上",
    u"色",
    u"color",
    u"押縁",
    u"ビード",
    u"bead",
    u"gasket",
    u"額縁",
    u"見込",
    u"見込み",
    u"depth",
    u"area",
    u"面積",
    u"開口率",
    u"有効面積",
    u"fa",
    u"文字",
    u"形状",
    u"材質",
    u"アンダーカット",
    u"undercut",
    u"ガラス間",
    u"ガラス記号",
    u"など",
)

SUB_LEAF_JP = (
    u"子扉",
    u"子戸",
    u"子側",
    u"子_",
    u"子 ",
    u"副扉",
    u"副",
    u"従",
    u"扉2",
    u"扉②",
    u"戸2",
    u"右扉",
    u"扉右",
    u"b扉",
    u"扉b",
)

SUB_LEAF_EN_TOKENS = (
    u"sub",
    u"secondary",
    u"inactive",
    u"slave",
    u"leaf2",
    u"panel2",
    u"door2",
    u"minor",
)

MAIN_LEAF_JP = (
    u"親扉",
    u"親戸",
    u"親側",
    u"親_",
    u"親 ",
    u"主扉",
    u"主",
    u"扉1",
    u"扉①",
    u"戸1",
    u"左扉",
    u"扉左",
    u"a扉",
    u"扉a",
)

MAIN_LEAF_EN_TOKENS = (
    u"main",
    u"primary",
    u"active",
    u"master",
    u"leaf1",
    u"panel1",
    u"door1",
    u"major",
)


def _has_any(text, items):
    for it in items:
        if it in text:
            return True
    return False


def _has_any_token(tokens, items):
    tset = set(tokens)
    for it in items:
        if it in tset:
            return True
    return False


def _find_entry_by_compact_names(entries, names, require_length=False, require_yesno=False):
    name_set = set(names)
    best = None
    for e in entries:
        if require_length and not e.is_length:
            continue
        if require_yesno and not e.is_yesno:
            continue
        if e.compact_name in name_set:
            if best is None or (e.scope == "type" and best.scope != "type"):
                best = e
    return best


def _is_shared_slit_param(entry):
    return _has_any(entry.compact_name, SHARED_SLIT_KEYWORDS)


def _is_slit_center_param(entry):
    return entry.is_yesno and _has_any(entry.compact_name, SHARED_SLIT_KEYWORDS) and _has_any(
        entry.compact_name, (u"中央", u"中心", u"center", u"centre")
    )


def _classify_feature_type(entry):
    """Return 'louver', 'glass', 'shared', or None."""
    norm = entry.norm_name
    comp = entry.compact_name
    tokens = entry.tokens

    for ex in EXCLUDE_FEATURE_SUBSTR:
        if ex == u"fa":
            if u"fa" in tokens:
                return None
            continue
        if ex in norm or ex in comp:
            if ex == u"sill height" and (u"glass" in norm or u"vision" in norm or u"louver" in norm or u"louvre" in norm):
                continue
            return None

    if _has_any(comp, (u"枠幅", u"枠見込", u"枠厚", u"枠高", u"枠外", u"framewidth", u"framedepth", u"framethickness")):
        return None

    # 1. Louver first (so ガラリ never matches ガラス)
    if _has_any(comp, LOUVER_JP_KEYWORDS) or _has_any(norm, LOUVER_EN_SUBSTR):
        return "louver"
    if _has_any_token(tokens, LOUVER_EN_TOKENS):
        return "louver"

    # 2. Explicit Glass
    if _has_any(comp, GLASS_JP_KEYWORDS) or _has_any(norm, GLASS_EN_SUBSTR):
        return "glass"

    # 3. Shared Slit (スリット幅, スリット左, スリット 左, スリット中央)
    if _has_any(comp, SHARED_SLIT_KEYWORDS):
        return "shared"

    # 4. Short English tokens for Glass
    if _has_any_token(tokens, (u"glz", u"vision", u"vp", u"lite", u"gw", u"gh")):
        return "glass"
    if u"gl" in tokens and _has_any_token(
        tokens,
        (u"w", u"h", u"width", u"height", u"top", u"bottom", u"bot", u"left", u"right", u"x", u"y", u"pos", u"offset", u"vis", u"show"),
    ):
        return "glass"
    if u"g" in tokens and len(tokens) <= 3 and _has_any_token(
        tokens,
        (u"w", u"h", u"l", u"r", u"t", u"b", u"width", u"height", u"top", u"bottom", u"left", u"right", u"x", u"y"),
    ):
        return "glass"

    return None


def _classify_leaf_scope(entry):
    norm = entry.norm_name
    tokens = entry.tokens

    if _has_any(norm, SUB_LEAF_JP) or _has_any_token(tokens, SUB_LEAF_EN_TOKENS):
        return "sub"
    if (
        norm.startswith(u"子")
        or u"(子)" in norm
        or u"_子" in norm
        or u" 子" in norm
        or u"・子" in norm
        or norm.endswith(u"子")
    ):
        if u"硝子" not in norm and u"格子" not in norm:
            return "sub"
    if re.search(r"(leaf|panel|door)\s*2\b", norm):
        return "sub"
    if _has_any(norm, MAIN_LEAF_JP) or _has_any_token(tokens, MAIN_LEAF_EN_TOKENS):
        return "main"
    return "main"


def _score_role_for_param(entry, feature_type):
    norm = entry.norm_name
    comp = entry.compact_name
    tokens = entry.tokens

    # Strip feature keywords cleanly (using compact_name catches "スリット 左" too!)
    rem = comp
    for kw in LOUVER_JP_KEYWORDS + GLASS_JP_KEYWORDS + SHARED_SLIT_KEYWORDS + LOUVER_EN_SUBSTR + GLASS_EN_SUBSTR:
        rem = rem.replace(kw, u"")
    rem_norm = norm
    for kw in LOUVER_JP_KEYWORDS + GLASS_JP_KEYWORDS + SHARED_SLIT_KEYWORDS + LOUVER_EN_SUBSTR + GLASS_EN_SUBSTR:
        rem_norm = rem_norm.replace(kw, u" ")
    rem_tokens = tokenize_english(rem_norm)

    # 1. Yes/No visibility parameter (reject スリット中央!)
    if entry.is_yesno:
        if _is_slit_center_param(entry):
            return (None, 0)
        score = 60
        if _has_any(comp, (u"有無", u"表示", u"あり", u"有り", u"show", u"vis", u"enable", u"has", u"include", u"with", u"on")):
            score += 40
        if _has_any(comp, (u"中央", u"中心", u"center", u"centre", u"自動", u"auto", u"反転", u"flip", u"mirror", u"両面", u"格子", u"grid")):
            score -= 80
        if score > 20:
            return ("visible", score)
        return (None, 0)

    if not entry.is_length:
        return (None, 0)

    scores = {
        "width": 0,
        "height": 0,
        "offset_left": 0,
        "offset_right": 0,
        "offset_top": 0,
        "offset_bottom": 0,
    }

    # --- Width ---
    if _has_any(rem, (u"幅", u"巾", u"横幅", u"横寸法", u"横サイズ", u"開口幅", u"width", u"wide", u"breadth")):
        scores["width"] += 95
    if _has_any_token(rem_tokens, (u"w", u"width", u"wd", u"wide")):
        scores["width"] += 85
    if _has_any_token(tokens, (u"gw", u"lw", u"vw")):
        scores["width"] += 95
    if u"横" in rem and not _has_any(rem, (u"位置", u"オフセット", u"offset", u"移動", u"離れ", u"あき", u"空き", u"距離")):
        scores["width"] += 55
    if u"見付" in rem or u"框" in rem or u"stile" in rem_norm or u"rail" in rem_norm:
        scores["width"] -= 60

    # --- Height ---
    if _has_any(rem, (u"高さ", u"高", u"縦", u"タテ", u"たて", u"height", u"tall")):
        scores["height"] += 95
    if _has_any_token(rem_tokens, (u"h", u"height", u"ht", u"tall")):
        scores["height"] += 85
    if _has_any_token(tokens, (u"gh", u"lh", u"vh")):
        scores["height"] += 95
    if _has_any(
        rem_norm,
        (
            u"取付高",
            u"取付位置",
            u"設置高",
            u"下端",
            u"床から",
            u"床より",
            u"fl",
            u"位置",
            u"sill",
            u"elevation",
            u"elev",
            u"from floor",
            u"from bottom",
            u"from base",
            u"mounting",
            u"height from",
            u"bottom height",
            u"lower height",
            u"base height",
        ),
    ):
        scores["height"] -= 80
        scores["offset_bottom"] += 95
    if _has_any(rem_norm, (u"上端", u"上から", u"上より", u"from top", u"top height")):
        scores["height"] -= 80
        scores["offset_top"] += 95

    # --- Offset Left ---
    if _has_any(rem, (u"左", u"壁側", u"吊元", u"吊り元", u"つり元", u"ヒンジ", u"ﾋﾝｼﾞ", u"丁番", u"戸尻", u"戸じり", u"hinge", u"left", u"backset")):
        scores["offset_left"] += 95
    if _has_any_token(rem_tokens, (u"l", u"left", u"lt", u"hinge", u"x", u"x1")):
        scores["offset_left"] += 80

    # --- Offset Right ---
    if _has_any(rem, (u"右", u"開側", u"戸先", u"戸さき", u"鍵", u"錠", u"ハンドル", u"レバー", u"ロック", u"召合", u"竪框", u"縦框", u"框", u"right", u"lock", u"latch", u"handle", u"strike", u"leading", u"stile")):
        if not _has_any(rem, (u"上框", u"下框", u"左框", u"吊元框")):
            scores["offset_right"] += 95
    if _has_any_token(rem_tokens, (u"r", u"right", u"rt", u"lock", u"handle", u"stile", u"edge")):
        scores["offset_right"] += 82

    # --- Offset Top ---
    if _has_any(rem, (u"上", u"上框", u"天", u"頭", u"上部", u"top", u"head", u"upper", u"toprail")):
        scores["offset_top"] += 95
    if _has_any_token(rem_tokens, (u"t", u"top", u"tp", u"head", u"upper")):
        scores["offset_top"] += 85

    # --- Offset Bottom ---
    if _has_any(rem, (u"下", u"下框", u"床", u"底", u"下部", u"足元", u"bottom", u"bot", u"base", u"floor", u"sill", u"lower", u"kick", u"bottomrail")):
        scores["offset_bottom"] += 95
    if _has_any_token(rem_tokens, (u"b", u"bot", u"bottom", u"btm", u"base", u"sill", u"fl", u"y", u"z")):
        scores["offset_bottom"] += 80

    best_role = None
    best_score = 0
    for role, sc in scores.items():
        if sc > best_score:
            best_score = sc
            best_role = role

    if best_role is None or best_score < 35:
        return (None, 0)

    if not entry.is_readonly:
        best_score += 8
    if entry.scope == "type":
        best_score += 4

    return (best_role, best_score)


# ---------------------------------------------------------------------------
# Door Style, Clear Opening W x H, Physical Panel W x H & Rebate Calibration
# ---------------------------------------------------------------------------
def detect_door_kind(family_name, type_name, entries, geom_snap=None):
    combined = normalize_name(u"{0} {1}".format(family_name, type_name))
    comp_names = set(e.compact_name for e in entries)

    is_sliding = (
        _has_any(combined, (u"引戸", u"引き戸", u"引違", u"引分", u"片引", u"両引", u"引込", u"ハンガー", u"sliding", u"slider", u"pocket", u"hanger"))
        or u"引残し" in comp_names
        or u"戸袋幅" in comp_names
    )
    is_uneven = (
        _has_any(combined, (u"親子", u"unequal", u"uneven"))
        or u"子パネル幅" in comp_names
        or u"親パネル幅" in comp_names
        or u"親幅" in comp_names
    )
    is_double = (
        is_uneven
        or _has_any(combined, (u"両開", u"両引", u"引分", u"引違", u"double", u"pair", u"2-leaf", u"two leaf", u"2枚", u"3枚"))
        or (geom_snap is not None and geom_snap.valid and len(geom_snap.leaf_rects) >= 2)
    )

    if is_sliding:
        return "sliding_double" if is_double else "sliding_single"
    if is_uneven:
        return "swing_uneven"
    if is_double:
        return "swing_double"
    return "swing_single"


def compute_door_dimensions_and_insets(entries, family_name, type_name, door_kind, geom_snap=None):
    """Accurately separate:
    - Clear opening W x H (幅 x 高さ, e.g. 900 x 2100)
    - Physical panel W x H (パネル幅 x パネル高, e.g. 930 x 2110 for swing; 1025 x 2100 for sliding)
    - Upper transom/panel height (ラフ高 - 高さ, e.g. 2600 - 2100 = 500 mm)
    - Exact rebate frame insets (inset_left, inset_right, inset_top, undercut_bottom) between
      physical panel coordinates (where parameters live) and clear opening coordinates (shown on drawings)!
    """
    is_sliding = door_kind.startswith("sliding")
    is_uneven = (door_kind == "swing_uneven")
    is_double = door_kind in ("swing_double", "swing_uneven", "sliding_double")

    # Direct exact lookups for the 771-door library standard parameters (plus English equivalents)
    p_width = _find_entry_by_compact_names(entries, (u"幅", u"width", u"開口幅", u"有効幅"), require_length=True)
    if p_width is None:
        for e in entries:
            if e.is_length and e.builtin_id in (-1001301, -1001201):
                p_width = e
                break

    p_height = _find_entry_by_compact_names(entries, (u"高さ", u"height", u"開口高", u"開口高さ", u"有効高", u"有効高さ"), require_length=True)
    if p_height is None:
        for e in entries:
            if e.is_length and e.builtin_id in (-1001300, -1001200):
                p_height = e
                break

    p_rough_h = _find_entry_by_compact_names(entries, (u"ラフ高", u"ラフ高さ", u"roughheight", u"全高"), require_length=True)
    p_panel_w = _find_entry_by_compact_names(entries, (u"パネル幅", u"扉幅", u"戸幅", u"leafwidth", u"panelwidth"), require_length=True)
    p_panel_h = _find_entry_by_compact_names(entries, (u"パネル高", u"パネル高さ", u"扉高", u"扉高さ", u"leafheight", u"panelheight"), require_length=True)
    p_main_clear_w = _find_entry_by_compact_names(entries, (u"親幅", u"親扉幅", u"activeleafwidth", u"mainleafwidth"), require_length=True)
    p_main_panel_w = _find_entry_by_compact_names(entries, (u"親パネル幅",), require_length=True)
    p_sub_panel_w = _find_entry_by_compact_names(entries, (u"子パネル幅", u"子扉幅", u"inactiveleafwidth", u"subleafwidth"), require_length=True)
    p_stop_w = _find_entry_by_compact_names(entries, (u"戸当見付", u"戸当見付外", u"戸当見付内"), require_length=True)
    p_undercut = _find_entry_by_compact_names(entries, (u"アンダーカット", u"undercut"), require_length=True)
    p_cover_h = _find_entry_by_compact_names(entries, (u"カバー高さ",), require_length=True)
    p_outer_leaf_w = _find_entry_by_compact_names(entries, (u"パネル幅外", u"パネル幅内"), require_length=True)
    p_overhang = _find_entry_by_compact_names(entries, (u"引残し", u"引き残し"), require_length=True)

    # Clear opening W & H
    clear_total_w = p_width.value_mm if (p_width and p_width.value_mm > 100.0) else 900.0
    clear_h = p_height.value_mm if (p_height and p_height.value_mm > 300.0) else 2100.0

    # Upper panel / transom height: ラフ高 - 高さ (e.g. 2600 - 2100 = 500 mm, or cover 225 mm)
    upper_panel_h = 0.0
    upper_panel_label = u"上部パネル"
    if p_rough_h and p_rough_h.value_mm > clear_h + 40.0:
        diff_h = p_rough_h.value_mm - clear_h
        if p_cover_h and abs(diff_h - p_cover_h.value_mm) <= 30.0:
            upper_panel_h = p_cover_h.value_mm
            upper_panel_label = u"カバー"
        else:
            upper_panel_h = diff_h
            if u"上部ガラス" in normalize_name(family_name):
                upper_panel_label = u"上部ガラス"
    elif geom_snap and geom_snap.valid and geom_snap.upper_panel_h > 40.0:
        upper_panel_h = geom_snap.upper_panel_h

    # Physical panel height & vertical insets
    phys_h = p_panel_h.value_mm if (p_panel_h and p_panel_h.value_mm > 300.0) else clear_h
    stop_mm = p_stop_w.value_mm if (p_stop_w and 0.0 < p_stop_w.value_mm <= 60.0) else 0.0

    # Determine floor undercut & top frame rebate inset!
    # Standard Japanese dドア formula: パネル高 (2110) = 高さ (2100) + 戸当見付 (15) - undercut (5)
    if p_undercut is not None and p_undercut.value_mm >= 0.0:
        undercut_mm = p_undercut.value_mm
    elif (not is_sliding) and stop_mm > 0.0 and phys_h > clear_h:
        calc_uc = clear_h + stop_mm - phys_h
        undercut_mm = calc_uc if (0.0 <= calc_uc <= 25.0) else 0.0
    elif geom_snap and geom_snap.valid and 0.0 <= geom_snap.leaf_bottom_z_mm <= 25.0:
        undercut_mm = geom_snap.leaf_bottom_z_mm
    else:
        undercut_mm = 0.0

    if not is_sliding:
        # Display height is clear opening height (高さ = 2100); top rebate is how far panel extends above 2100
        disp_h = clear_h
        inset_top = max(0.0, (phys_h + undercut_mm) - clear_h)
        # Example check: phys_h=2110, undercut=5, clear_h=2100 -> inset_top = 15mm!
    else:
        # Sliding door leaf displays full physical panel height (e.g. 2100)
        disp_h = phys_h
        inset_top = 0.0
        undercut_mm = 0.0

    # Per-leaf clear display width, physical panel width, and horizontal insets
    main_disp_w = clear_total_w
    main_phys_w = p_panel_w.value_mm if (p_panel_w and p_panel_w.value_mm > 100.0) else clear_total_w
    sub_disp_w = 0.0
    sub_phys_w = 0.0
    main_inset_l = 0.0
    main_inset_r = 0.0
    sub_inset_l = 0.0
    sub_inset_r = 0.0

    if is_sliding:
        # Sliding doors: visible leaf width on drawings = 幅 + 引残し (e.g. D7s: 900+100=1000 while パネル幅=1025;
        # HD7s: 900+130=1030 while パネル幅=1080, with the remaining 25..50mm tucked into the pocket/jamb!)
        if is_double and p_outer_leaf_w and p_outer_leaf_w.value_mm > 150.0:
            main_phys_w = p_outer_leaf_w.value_mm
            sub_phys_w = p_outer_leaf_w.value_mm
            main_disp_w = main_phys_w
            sub_disp_w = sub_phys_w
        elif is_double:
            main_disp_w = main_phys_w / 2.0 if main_phys_w > clear_total_w * 0.8 else main_phys_w
            main_phys_w = main_disp_w
            sub_disp_w = main_disp_w
            sub_phys_w = main_disp_w
        else:
            if p_overhang is not None and p_overhang.value_mm > 0.0 and p_width is not None:
                visible_w = clear_total_w + p_overhang.value_mm
                diff_sl = main_phys_w - visible_w
                if 0.0 <= diff_sl <= 80.0:
                    main_disp_w = visible_w
                    if diff_sl >= 35.0:
                        # Symmetric 2-side jamb overlap (e.g. HD7s: 1080 - 1030 = 50 -> 25mm left + 25mm right!)
                        main_inset_l = diff_sl / 2.0
                        main_inset_r = diff_sl / 2.0
                    else:
                        # Single-side pocket overlap (e.g. D7s/D5s: 1025 - 1000 = 25mm on actual pocket side!)
                        if geom_snap and geom_snap.valid:
                            if getattr(geom_snap, "pocket_on_left", True):
                                main_inset_l = diff_sl
                                main_inset_r = 0.0
                            else:
                                main_inset_l = 0.0
                                main_inset_r = diff_sl
                        else:
                            main_inset_l = diff_sl
                            main_inset_r = 0.0
                else:
                    main_disp_w = main_phys_w
            else:
                main_disp_w = main_phys_w
    elif is_uneven:
        # 親子扉: 親・幅 = 900, 親パネル幅 = 915 (outer rebate 15mm), 子パネル幅 = 315 (clear 300 + 15mm)
        main_disp_w = p_main_clear_w.value_mm if (p_main_clear_w and p_main_clear_w.value_mm > 100.0) else max(300.0, clear_total_w * 0.7)
        sub_disp_w = max(150.0, clear_total_w - main_disp_w)
        main_phys_w = p_main_panel_w.value_mm if (p_main_panel_w and p_main_panel_w.value_mm > 100.0) else (main_disp_w + stop_mm)
        sub_phys_w = p_sub_panel_w.value_mm if (p_sub_panel_w and p_sub_panel_w.value_mm > 100.0) else (sub_disp_w + stop_mm)
        # Single outer rebate on hinge side
        main_inset_l = max(0.0, main_phys_w - main_disp_w)
        main_inset_r = 0.0
        sub_inset_l = 0.0
        sub_inset_r = max(0.0, sub_phys_w - sub_disp_w)
    elif is_double:
        # 両開: 幅 = 1800 -> each clear leaf = 900, パネル幅 = 915 -> outer rebate = 15mm
        main_disp_w = clear_total_w / 2.0
        sub_disp_w = clear_total_w / 2.0
        if p_panel_w and abs(p_panel_w.value_mm - main_disp_w) <= 60.0:
            main_phys_w = p_panel_w.value_mm
            sub_phys_w = p_panel_w.value_mm
        else:
            main_phys_w = main_disp_w + stop_mm
            sub_phys_w = sub_disp_w + stop_mm
        main_inset_l = max(0.0, main_phys_w - main_disp_w)
        main_inset_r = 0.0
        sub_inset_l = 0.0
        sub_inset_r = max(0.0, sub_phys_w - sub_disp_w)
    else:
        # 片開 (Single Swing): 幅 = 900, パネル幅 = 930 -> symmetric 15mm rebate on BOTH sides!
        main_disp_w = clear_total_w
        rebate_each = max(0.0, (main_phys_w - main_disp_w) / 2.0)
        if rebate_each > 60.0:
            rebate_each = stop_mm
        main_inset_l = rebate_each
        main_inset_r = rebate_each

    return {
        "door_kind": door_kind,
        "is_double": is_double,
        "is_sliding": is_sliding,
        "w_param": p_width,
        "h_param": p_height,
        "panel_w_param": p_panel_w,
        "panel_h_param": p_panel_h,
        "main_leaf_w": float(main_disp_w),
        "main_leaf_h": float(disp_h),
        "main_phys_w": float(main_phys_w),
        "main_phys_h": float(phys_h),
        "sub_leaf_w": float(sub_disp_w),
        "sub_leaf_h": float(disp_h),
        "sub_phys_w": float(sub_phys_w),
        "sub_phys_h": float(phys_h),
        "main_insets": (float(main_inset_l), float(main_inset_r), float(inset_top), float(undercut_mm)),
        "sub_insets": (float(sub_inset_l), float(sub_inset_r), float(inset_top), float(undercut_mm)),
        "upper_panel_h": float(upper_panel_h),
        "upper_panel_label": upper_panel_label,
        "frame_w": float(stop_mm if stop_mm > 0.0 else 15.0),
    }


# ---------------------------------------------------------------------------
# Feature Geometry Model & Bidirectional Solver (with Exact Rebate Calibration)
# ---------------------------------------------------------------------------
class FeatureModel(object):
    """Represents one Glass or Louver feature on a door leaf.

    All displayed/edited coordinates (left, width, right, top, height, bottom) are in
    TRUE CLEAR-OPENING VIEW COORDINATES (e.g. 900 x 2100 on 断面 14, or 1000 x 2100 on sliding leaf).

    `param_deltas[role] = raw_param_mm - display_mm`:
      - offset_left / offset_right: +inset_side (e.g. +15mm for 戸当見付)
      - offset_top: +inset_top (e.g. +15mm)
      - offset_bottom: -undercut (e.g. -5mm, since ガラリ下=150 from panel bottom displays as 155 from floor!)
    """

    def __init__(
        self,
        leaf_key,
        feature_type,
        role_map,
        leaf_w,
        leaf_h,
        insets=(0.0, 0.0, 0.0, 0.0),
        geom_rect=None,
        leaf_origin_u=0.0,
        leaf_origin_z=0.0,
        force_swap_h=False,
        center_h_param=None,
    ):
        self.leaf_key = leaf_key
        self.feature_type = feature_type  # "glass" or "louver"
        self.role_map = dict(role_map)
        self.leaf_w = float(leaf_w)
        self.leaf_h = float(leaf_h)
        self.insets = tuple(float(x) for x in insets)  # (inset_l, inset_r, inset_top, undercut_bot)
        self.geom_rect = geom_rect
        self.leaf_origin_u = float(leaf_origin_u)
        self.leaf_origin_z = float(leaf_origin_z)
        self.force_swap_h = bool(force_swap_h)
        self.center_h_param = center_h_param  # Optional Yes/No param like スリット中央

        self.param_deltas = {
            "width": 0.0,
            "height": 0.0,
            "offset_left": 0.0,
            "offset_right": 0.0,
            "offset_top": 0.0,
            "offset_bottom": 0.0,
        }
        self.horizontally_swapped = False
        self.shared_h_roles = False
        self.center_h_active = bool(center_h_param.value_bool) if center_h_param is not None else False

        self.visible = True
        self.left = 0.0
        self.width = 0.0
        self.right = 0.0
        self.top = 0.0
        self.height = 0.0
        self.bottom = 0.0
        self.initial_state = {}

        self.calibrate_and_load()

    @property
    def feature_id(self):
        return u"{0}:{1}".format(self.leaf_key, self.feature_type)

    @property
    def title(self):
        return FEATURE_LABELS.get(self.feature_type, self.feature_type)

    @property
    def full_title(self):
        if self.leaf_key == "sub":
            return u"{0} - {1}".format(LEAF_LABELS["sub"], self.title)
        return self.title

    def _p(self, role):
        return self.role_map.get(role)

    def has_param(self, role):
        return self._p(role) is not None

    def is_role_editable(self, role):
        p = self._p(role)
        return p is not None and not p.is_readonly

    def _apply_analytic_insets(self):
        in_l, in_r, in_t, uc_b = self.insets
        self.param_deltas["width"] = 0.0
        self.param_deltas["height"] = 0.0
        self.param_deltas["offset_left"] = in_l
        self.param_deltas["offset_right"] = in_r
        self.param_deltas["offset_top"] = in_t
        # Parameters measured from panel bottom (z = undercut) are smaller by undercut than floor distance!
        self.param_deltas["offset_bottom"] = -uc_b

    def calibrate_and_load(self):
        """Calibrate orientation & datum deltas using exact rebate math + 3D Geometry verification."""
        self._apply_analytic_insets()
        pv = self._p("visible")
        self.visible = pv.value_bool if pv is not None else True
        self.center_h_active = bool(self.center_h_param.value_bool) if self.center_h_param is not None else False

        # Step 1: Horizontal orientation check (flip offset_left <-> offset_right if view is mirrored!)
        # Guard: only calibrate against geom_rect if it physically sits inside this leaf's width!
        use_geom = False
        if self.geom_rect is not None:
            g_left = self.geom_rect.u0 - self.leaf_origin_u
            g_w = self.geom_rect.width
            g_right = self.leaf_w - (g_left + g_w)
            g_bottom = self.geom_rect.z0 - self.leaf_origin_z
            g_h = self.geom_rect.height
            g_top = self.leaf_h - (g_bottom + g_h)
            if g_left >= -25.0 and g_right >= -25.0 and g_top >= -25.0 and g_bottom >= -25.0:
                use_geom = True

        if use_geom:

            if not self.center_h_active:
                pl = self._p("offset_left")
                pr = self._p("offset_right")
                in_l, in_r = self.insets[0], self.insets[1]
                if pl is not None and pr is None:
                    err_l = abs((pl.value_mm - in_l) - g_left)
                    err_r = abs((pl.value_mm - in_r) - g_right)
                    if err_r + 20.0 < err_l and abs(g_right - g_left) > 30.0:
                        self.role_map["offset_right"] = pl
                        self.role_map["offset_left"] = None
                        self.horizontally_swapped = True
                elif pr is not None and pl is None:
                    err_r = abs((pr.value_mm - in_r) - g_right)
                    err_l = abs((pr.value_mm - in_l) - g_left)
                    if err_l + 20.0 < err_r and abs(g_right - g_left) > 30.0:
                        self.role_map["offset_left"] = pr
                        self.role_map["offset_right"] = None
                        self.horizontally_swapped = True
                elif pl is not None and pr is not None:
                    err_norm = abs((pl.value_mm - in_l) - g_left) + abs((pr.value_mm - in_r) - g_right)
                    err_swap = abs((pl.value_mm - in_r) - g_right) + abs((pr.value_mm - in_l) - g_left)
                    if err_swap + 20.0 < err_norm:
                        self.role_map["offset_left"], self.role_map["offset_right"] = pr, pl
                        self.horizontally_swapped = True

            # Refine datum deltas directly against measured geometry (exact to 0.1mm!)
            pairs = (
                ("width", g_w, 25.0),
                ("height", g_h, 25.0),
                ("offset_left", g_left, 80.0),
                ("offset_right", g_right, 80.0),
                ("offset_top", g_top, 80.0),
                ("offset_bottom", g_bottom, 80.0),
            )
            for role, g_val, max_d in pairs:
                pe = self._p(role)
                if pe is not None and pe.is_length:
                    if role in ("offset_left", "offset_right") and self.center_h_active:
                        continue
                    delta = pe.value_mm - g_val
                    if abs(delta) <= max_d:
                        self.param_deltas[role] = 0.0 if abs(delta) < 0.3 else round(delta, 1)

            self.left = g_left
            self.width = g_w
            self.right = g_right
            self.top = g_top
            self.height = g_h
            self.bottom = g_bottom
        else:
            # Pure parameter calculation using exact analytic rebate deltas (e.g. 戸当見付=15, undercut=5)
            if self.force_swap_h and not self.horizontally_swapped:
                pl_orig = self.role_map.get("offset_left")
                pr_orig = self.role_map.get("offset_right")
                if pl_orig is not None or pr_orig is not None:
                    self.role_map["offset_left"], self.role_map["offset_right"] = pr_orig, pl_orig
                    self.horizontally_swapped = True

            self._compute_from_params()

        self.initial_state = {
            "visible": self.visible,
            "center_h_active": self.center_h_active,
            "left": self.left,
            "width": self.width,
            "right": self.right,
            "top": self.top,
            "height": self.height,
            "bottom": self.bottom,
        }

    def _compute_from_params(self):
        pl = self._p("offset_left")
        pw = self._p("width")
        pr = self._p("offset_right")

        dl = self.param_deltas["offset_left"]
        dw = self.param_deltas["width"]
        dr = self.param_deltas["offset_right"]

        w_val = (pw.value_mm - dw) if pw else (self.leaf_w * 0.22 if self.feature_type == "glass" else self.leaf_w * 0.5)
        if self.center_h_active and pw is not None:
            rem = max(0.0, self.leaf_w - w_val)
            l_val = rem / 2.0
            r_val = rem / 2.0
        elif pl and pr:
            l_val = pl.value_mm - dl
            r_val = pr.value_mm - dr
            if not pw:
                w_val = max(0.0, self.leaf_w - l_val - r_val)
        elif pl:
            l_val = pl.value_mm - dl
            r_val = max(0.0, self.leaf_w - l_val - w_val)
        elif pr:
            r_val = pr.value_mm - dr
            l_val = max(0.0, self.leaf_w - r_val - w_val)
        else:
            rem = max(0.0, self.leaf_w - w_val)
            l_val = rem / 2.0
            r_val = rem / 2.0

        pt = self._p("offset_top")
        ph = self._p("height")
        pb = self._p("offset_bottom")

        dt = self.param_deltas["offset_top"]
        dh = self.param_deltas["height"]
        db = self.param_deltas["offset_bottom"]

        h_val = (ph.value_mm - dh) if ph else (self.leaf_h * 0.6 if self.feature_type == "glass" else 300.0)
        if pt and pb:
            t_val = pt.value_mm - dt
            b_val = pb.value_mm - db
            if not ph:
                h_val = max(0.0, self.leaf_h - t_val - b_val)
        elif pt:
            t_val = pt.value_mm - dt
            b_val = max(0.0, self.leaf_h - t_val - h_val)
        elif pb:
            b_val = pb.value_mm - db
            t_val = max(0.0, self.leaf_h - b_val - h_val)
        else:
            if self.feature_type == "louver":
                b_val = min(150.0, max(0.0, self.leaf_h - h_val))
                t_val = max(0.0, self.leaf_h - h_val - b_val)
            else:
                rem = max(0.0, self.leaf_h - h_val)
                t_val = rem / 2.0
                b_val = rem / 2.0

        self.left = l_val
        self.width = w_val
        self.right = r_val
        self.top = t_val
        self.height = h_val
        self.bottom = b_val

    def reset(self):
        self.visible = self.initial_state["visible"]
        self.center_h_active = self.initial_state.get("center_h_active", False)
        self.left = self.initial_state["left"]
        self.width = self.initial_state["width"]
        self.right = self.initial_state["right"]
        self.top = self.initial_state["top"]
        self.height = self.initial_state["height"]
        self.bottom = self.initial_state["bottom"]

    def is_axis_field_editable(self, field):
        if field == "width":
            return self.is_role_editable("width") or self.is_role_editable("offset_left") or self.is_role_editable("offset_right")
        if field in ("left", "right"):
            return self.is_role_editable("offset_left") or self.is_role_editable("offset_right")
        if field == "height":
            return self.is_role_editable("height") or self.is_role_editable("offset_top") or self.is_role_editable("offset_bottom")
        if field in ("top", "bottom"):
            return self.is_role_editable("offset_top") or self.is_role_editable("offset_bottom")
        return False

    def field_source_mode(self, field):
        role_lookup = {
            "left": "offset_left",
            "width": "width",
            "right": "offset_right",
            "top": "offset_top",
            "height": "height",
            "bottom": "offset_bottom",
        }
        r = role_lookup.get(field)
        if r and self.is_role_editable(r):
            return "direct"
        if self.is_axis_field_editable(field):
            return "solved"
        return "locked"

    def edit_field(self, field, new_val, h_anchor="auto", v_anchor="auto"):
        val = float(new_val)
        if field in ("left", "width", "right"):
            # Turn OFF スリット中央 if user edits Left/Right OR edits Width on an asymmetric frame!
            if self.center_h_active:
                dl = self.param_deltas.get("offset_left", self.insets[0])
                dr = self.param_deltas.get("offset_right", self.insets[1])
                if field in ("left", "right") or abs(dl - dr) >= 0.5:
                    self.center_h_active = False
            eff_h_anchor = "center" if (field == "width" and self.center_h_active and h_anchor == "auto") else h_anchor
            self.left, self.width, self.right = self._solve_axis(
                total=self.leaf_w,
                a=self.left,
                size=self.width,
                b=self.right,
                a_direct=self.is_role_editable("offset_left"),
                size_direct=self.is_role_editable("width"),
                b_direct=self.is_role_editable("offset_right"),
                edited=field,
                new_val=val,
                anchor=eff_h_anchor,
                a_name="left",
                size_name="width",
                b_name="right",
            )
        elif field in ("top", "height", "bottom"):
            self.top, self.height, self.bottom = self._solve_axis(
                total=self.leaf_h,
                a=self.top,
                size=self.height,
                b=self.bottom,
                a_direct=self.is_role_editable("offset_top"),
                size_direct=self.is_role_editable("height"),
                b_direct=self.is_role_editable("offset_bottom"),
                edited=field,
                new_val=val,
                anchor=v_anchor,
                a_name="top",
                size_name="height",
                b_name="bottom",
            )

    @staticmethod
    def _solve_axis(total, a, size, b, a_direct, size_direct, b_direct, edited, new_val, anchor, a_name, size_name, b_name):
        if edited == size_name:
            new_size = new_val
            rem = total - new_size
            eff_anchor = anchor
            if eff_anchor == "auto":
                if b_direct and not a_direct:
                    eff_anchor = "end"
                elif a_direct and not b_direct:
                    eff_anchor = "start"
                elif not a_direct and not b_direct:
                    eff_anchor = "center"
                else:
                    eff_anchor = "start" if a <= b else "end"

            if eff_anchor == "start":
                new_a = a
                new_b = total - new_a - new_size
            elif eff_anchor == "end":
                new_b = b
                new_a = total - new_b - new_size
            else:
                new_a = rem / 2.0
                new_b = rem / 2.0
            return new_a, new_size, new_b

        if edited == a_name:
            new_a = new_val
            new_size = size
            new_b = total - new_a - new_size
            return new_a, new_size, new_b

        if edited == b_name:
            new_b = new_val
            new_size = size
            new_a = total - new_b - new_size
            return new_a, new_size, new_b

        return a, size, b

    def center_horizontal(self):
        if not (self.is_role_editable("offset_left") or self.is_role_editable("offset_right") or self.center_h_param is not None):
            return
        rem = self.leaf_w - self.width
        self.left = rem / 2.0
        self.right = rem / 2.0
        # IMPORTANT: Only turn スリット中央 ON if left & right frame insets are symmetric!
        # On asymmetric leaves (e.g. B7-G 両開 with 15mm outer rebate & 0mm center, or D7s 片引 with 25mm pocket),
        # Revit's スリット中央 centers on パネル幅 instead of visible clear width (causing 192.5 vs 207.5!).
        # Turning スリット中央 OFF and writing exact スリット左 achieves TRUE visual centering (200 | 500 | 200)!
        if self.center_h_param is not None and not self.center_h_param.is_readonly:
            dl = self.param_deltas.get("offset_left", self.insets[0])
            dr = self.param_deltas.get("offset_right", self.insets[1])
            has_offset_param = self.is_role_editable("offset_left") or self.is_role_editable("offset_right")
            if abs(dl - dr) < 0.5 or not has_offset_param:
                self.center_h_active = True
            else:
                self.center_h_active = False

    def center_vertical(self):
        if not (self.is_role_editable("offset_top") or self.is_role_editable("offset_bottom")):
            return
        rem = self.leaf_h - self.height
        self.top = rem / 2.0
        self.bottom = rem / 2.0

    def swap_left_right(self):
        if not (self.is_role_editable("offset_left") or self.is_role_editable("offset_right")):
            return
        self.center_h_active = False
        self.left, self.right = self.right, self.left

    def validate(self):
        errs = []
        if not self.visible:
            return errs
        if self.width <= 0.5:
            errs.append(u"{0}: Chiều rộng W phải > 0 mm.".format(self.full_title))
        if self.height <= 0.5:
            errs.append(u"{0}: Chiều cao H phải > 0 mm.".format(self.full_title))
        if self.left < -EPS_MM:
            errs.append(u"{0}: Lề Trái đang âm ({1} mm).".format(self.full_title, fmt_mm(self.left)))
        if self.right < -EPS_MM:
            errs.append(u"{0}: Lề Phải đang âm ({1} mm).".format(self.full_title, fmt_mm(self.right)))
        if self.top < -EPS_MM:
            errs.append(u"{0}: Lề Trên đang âm ({1} mm).".format(self.full_title, fmt_mm(self.top)))
        if self.bottom < -EPS_MM:
            errs.append(u"{0}: Lề Dưới đang âm ({1} mm).".format(self.full_title, fmt_mm(self.bottom)))
        return errs

    def has_user_edits(self):
        """Return True if ANY displayed value on the preview differs from initial Revit state."""
        if not self.initial_state:
            return False
        if bool(self.visible) != bool(self.initial_state.get("visible", True)):
            return True
        if bool(self.center_h_active) != bool(self.initial_state.get("center_h_active", False)):
            return True
        for k in ("left", "width", "right", "top", "height", "bottom"):
            if abs(float(getattr(self, k, 0.0)) - float(self.initial_state.get(k, 0.0))) >= 0.3:
                return True
        return False

    def collect_pending_writes(self):
        writes = []
        pv = self._p("visible")
        if pv is not None and not pv.is_readonly:
            if bool(self.visible) != bool(pv.value_bool):
                writes.append(
                    {
                        "param_entry": pv,
                        "kind": "bool",
                        "old_val": pv.value_bool,
                        "new_val": bool(self.visible),
                        "delta": 0.0,
                        "role": "visible",
                    }
                )

        # Handle スリット中央 toggle automatically when centering or moving off-center!
        if self.center_h_param is not None and not self.center_h_param.is_readonly:
            if bool(self.center_h_active) != bool(self.center_h_param.value_bool):
                writes.append(
                    {
                        "param_entry": self.center_h_param,
                        "kind": "bool",
                        "old_val": self.center_h_param.value_bool,
                        "new_val": bool(self.center_h_active),
                        "delta": 0.0,
                        "role": "center_h",
                    }
                )

        role_to_display = (
            ("width", self.width),
            ("height", self.height),
            ("offset_left", self.left),
            ("offset_right", self.right),
            ("offset_top", self.top),
            ("offset_bottom", self.bottom),
        )
        for role, disp_mm in role_to_display:
            pe = self._p(role)
            if pe is None or pe.is_readonly or not pe.is_length:
                continue
            target_param_mm = float(disp_mm) + float(self.param_deltas.get(role, 0.0))
            if abs(target_param_mm - float(pe.value_mm)) >= EPS_MM:
                writes.append(
                    {
                        "param_entry": pe,
                        "kind": "length",
                        "old_val": float(pe.value_mm),
                        "new_val": target_param_mm,
                        "delta": target_param_mm - float(pe.value_mm),
                        "role": role,
                    }
                )
        return writes


# ---------------------------------------------------------------------------
# Combined Glass + Louver Controller
# ---------------------------------------------------------------------------
class CombinedFeaturePair(object):
    def __init__(self, leaf_key, glass_feat, louver_feat):
        self.leaf_key = leaf_key
        self.glass = glass_feat
        self.louver = louver_feat

    @property
    def pair_id(self):
        return u"{0}:combined".format(self.leaf_key)

    @property
    def full_title(self):
        if self.leaf_key == "sub":
            return u"{0} - Kính + Lá sách".format(LEAF_LABELS["sub"])
        return u"Kính + Lá sách"

    @property
    def leaf_w(self):
        return self.glass.leaf_w

    @property
    def leaf_h(self):
        return self.glass.leaf_h

    def get_vertical_order(self):
        g_mid = self.glass.top + self.glass.height / 2.0
        l_mid = self.louver.top + self.louver.height / 2.0
        if g_mid <= l_mid:
            return self.glass, self.louver
        return self.louver, self.glass

    def is_horizontally_aligned(self):
        if self.glass.shared_h_roles or self.louver.shared_h_roles:
            return True
        g_w = self.glass._p("width")
        l_w = self.louver._p("width")
        if g_w is not None and l_w is not None and g_w.key == l_w.key:
            return True
        return (
            abs(self.glass.left - self.louver.left) <= 3.0
            and abs(self.glass.width - self.louver.width) <= 3.0
        )

    def get_5_vertical_segments(self):
        upper, lower = self.get_vertical_order()
        top_v = upper.top
        uh = upper.height
        lh = lower.height
        bot_v = lower.bottom
        gap = self.leaf_h - top_v - uh - lh - bot_v
        return {
            "upper": upper,
            "lower": lower,
            "top": top_v,
            "upper_h": uh,
            "gap": gap,
            "lower_h": lh,
            "bottom": bot_v,
        }

    def sync_shared_horizontal_from(self, source_feat):
        other = self.louver if source_feat is self.glass else self.glass
        shared = False
        for r in ("width", "offset_left", "offset_right"):
            p1 = source_feat._p(r)
            p2 = other._p(r)
            if p1 is not None and p2 is not None and p1.key == p2.key:
                shared = True
                break
        if shared or self.is_horizontally_aligned():
            other.left = source_feat.left
            other.width = source_feat.width
            other.right = source_feat.right
            other.center_h_active = source_feat.center_h_active

    def edit_combined_horizontal(self, target, field, new_val, h_anchor="auto"):
        if target == "both":
            self.glass.edit_field(field, new_val, h_anchor=h_anchor)
            self.louver.left = self.glass.left
            self.louver.width = self.glass.width
            self.louver.right = self.glass.right
            self.louver.center_h_active = self.glass.center_h_active
        elif target == "glass":
            self.glass.edit_field(field, new_val, h_anchor=h_anchor)
            self.sync_shared_horizontal_from(self.glass)
        elif target == "louver":
            self.louver.edit_field(field, new_val, h_anchor=h_anchor)
            self.sync_shared_horizontal_from(self.louver)

    def edit_combined_vertical(self, seg_field, new_val, v_anchor="auto"):
        info = self.get_5_vertical_segments()
        upper = info["upper"]
        lower = info["lower"]
        val = float(new_val)

        if seg_field == "top":
            upper.edit_field("top", val, v_anchor="start")
        elif seg_field == "upper_h":
            upper.edit_field("height", val, v_anchor="start" if v_anchor == "auto" else v_anchor)
        elif seg_field == "bottom":
            lower.edit_field("bottom", val, v_anchor="end")
        elif seg_field == "lower_h":
            lower.edit_field("height", val, v_anchor="end" if v_anchor == "auto" else v_anchor)
        elif seg_field == "gap":
            new_lower_top = upper.top + upper.height + val
            if lower.is_axis_field_editable("top") or lower.is_axis_field_editable("bottom"):
                lower.edit_field("top", new_lower_top, v_anchor="start")
            elif upper.is_axis_field_editable("bottom") or upper.is_axis_field_editable("top"):
                new_upper_bot = lower.bottom + lower.height + val
                upper.edit_field("bottom", new_upper_bot, v_anchor="end")


# ---------------------------------------------------------------------------
# Full Door Analysis Container
# ---------------------------------------------------------------------------
class DoorAnalysis(object):
    def __init__(
        self,
        door_id,
        symbol_id,
        family_name,
        type_name,
        same_type_count,
        entries,
        leaf_info,
        features,
        combined_pairs,
        extra_params,
        geom_snap=None,
        used_saved_profile=False,
    ):
        self.door_id = door_id
        self.symbol_id = symbol_id
        self.family_name = to_unicode(family_name)
        self.type_name = to_unicode(type_name)
        self.same_type_count = int(same_type_count)
        self.entries = entries
        self.entries_by_key = {e.key: e for e in entries}
        self.leaf_info = leaf_info
        self.features = features
        self.combined_pairs = combined_pairs
        self.extra_params = extra_params
        self.geom_snap = geom_snap
        self.used_saved_profile = bool(used_saved_profile)
        self.custom_leaf_dims = {}  # leaf_key -> (w, h) when user manually overrides reference W/H

    @property
    def door_kind(self):
        return self.leaf_info["door_kind"]

    @property
    def is_double(self):
        return bool(self.leaf_info["is_double"])

    @property
    def main_leaf_w(self):
        return float(self.leaf_info["main_leaf_w"])

    @property
    def main_leaf_h(self):
        return float(self.leaf_info["main_leaf_h"])

    @property
    def sub_leaf_w(self):
        return float(self.leaf_info["sub_leaf_w"])

    @property
    def sub_leaf_h(self):
        return float(self.leaf_info["sub_leaf_h"])

    @property
    def upper_panel_h(self):
        return float(self.leaf_info.get("upper_panel_h", 0.0))

    @property
    def upper_panel_label(self):
        return to_unicode(self.leaf_info.get("upper_panel_label", u"上部パネル"))

    def get_feature(self, feature_id):
        for f in self.features:
            if f.feature_id == feature_id:
                return f
        return None

    def get_combined_pair(self, pair_id):
        for p in self.combined_pairs:
            if p.pair_id == pair_id:
                return p
        return None

    def rebuild_combined_pairs(self):
        pairs = []
        for lkey in ("main", "sub"):
            g = self.get_feature(u"{0}:glass".format(lkey))
            l = self.get_feature(u"{0}:louver".format(lkey))
            if g is not None and l is not None:
                pairs.append(CombinedFeaturePair(lkey, g, l))
        self.combined_pairs = pairs

    def check_overlaps(self):
        warnings = []
        by_leaf = {}
        for f in self.features:
            if f.visible and f.width > 0.5 and f.height > 0.5:
                by_leaf.setdefault(f.leaf_key, []).append(f)

        for leaf_key, flist in by_leaf.items():
            if len(flist) < 2:
                continue
            for i in range(len(flist)):
                for j in range(i + 1, len(flist)):
                    a, b = flist[i], flist[j]
                    ox = min(a.left + a.width, b.left + b.width) - max(a.left, b.left)
                    oy = min(a.bottom + a.height, b.bottom + b.height) - max(a.bottom, b.bottom)
                    if ox > 1.0 and oy > 1.0:
                        warnings.append(
                            u"Cảnh báo: {0} và {1} đang chồng lấn nhau!".format(a.full_title, b.full_title)
                        )
        return warnings

    def export_mapping_profile(self):
        feat_profiles = {}
        for f in self.features:
            rm = {}
            for role in ROLE_KEYS:
                pe = f.role_map.get(role)
                rm[role] = pe.key if pe is not None else u""
            feat_profiles[f.feature_id] = rm
        prof = {"features": feat_profiles}
        if self.custom_leaf_dims:
            prof["leaf_dims"] = {
                k: [float(v[0]), float(v[1])] for k, v in self.custom_leaf_dims.items()
            }
        return prof


def _match_geom_rects_to_leaf(geom_rects, leaf_key, leaf_info, geom_snap):
    """Pick the best 3D geometry rect strictly inside the target leaf's horizontal bounds
    (rejects sidelight/FIX glass outside the leaf and avoids picking the opposite leaf on double doors)."""
    if not geom_rects:
        return None
    main_w = float(leaf_info["main_leaf_w"])
    sub_w = float(leaf_info["sub_leaf_w"])
    if leaf_key == "sub":
        u_min = main_w - 25.0
        u_max = main_w + max(main_w, sub_w) + 25.0
    else:
        u_min = -25.0
        u_max = main_w + 25.0

    # Strict filter: rect must sit inside this leaf's width (excludes FIX sidelights & opposite leaf)
    in_leaf = [r for r in geom_rects if r.u0 >= u_min and r.u1 <= u_max]
    if in_leaf:
        return sorted(in_leaf, key=lambda r: r.area, reverse=True)[0]
    return None


def analyze_entries(family_name, type_name, entries, door_id=-1, symbol_id=-1, same_type_count=1, saved_profile=None, geom_snap=None, custom_leaf_dims=None):
    """Full door analyzer calibrated across all 771 Japanese .rfa doors + English doors."""
    door_kind = detect_door_kind(family_name, type_name, entries, geom_snap=geom_snap)
    leaf_info = compute_door_dimensions_and_insets(entries, family_name, type_name, door_kind, geom_snap=geom_snap)

    # Apply saved or session custom leaf reference W/H overrides (so user's manual W/H never resets on Apply!)
    effective_custom_dims = {}
    if isinstance(saved_profile, dict) and isinstance(saved_profile.get("leaf_dims"), dict):
        for lk, pair_wh in saved_profile["leaf_dims"].items():
            if isinstance(pair_wh, (list, tuple)) and len(pair_wh) == 2:
                effective_custom_dims[lk] = (float(pair_wh[0]), float(pair_wh[1]))
    if isinstance(custom_leaf_dims, dict):
        for lk, pair_wh in custom_leaf_dims.items():
            effective_custom_dims[lk] = (float(pair_wh[0]), float(pair_wh[1]))

    if "main" in effective_custom_dims:
        cw_o, ch_o = effective_custom_dims["main"]
        if cw_o >= 150.0:
            leaf_info["main_leaf_w"] = cw_o
        if ch_o >= 300.0:
            leaf_info["main_leaf_h"] = ch_o
    if "sub" in effective_custom_dims:
        cw_o, ch_o = effective_custom_dims["sub"]
        if cw_o >= 150.0:
            leaf_info["sub_leaf_w"] = cw_o
        if ch_o >= 300.0:
            leaf_info["sub_leaf_h"] = ch_o

    entries_by_key = {e.key: e for e in entries}

    # Find optional スリット中央 Yes/No parameter
    center_h_param = None
    for e in entries:
        if _is_slit_center_param(e):
            center_h_param = e
            break

    best_by_group = {}
    shared_by_leaf = {}
    classified_keys = set()
    extra_params = []

    for e in entries:
        if _is_slit_center_param(e):
            classified_keys.add(e.key)
            continue
        ftype = _classify_feature_type(e)
        if ftype is None:
            continue
        lkey = _classify_leaf_scope(e)
        role, score = _score_role_for_param(e, ftype)
        if role is None:
            if e.is_length or e.is_yesno or e.storage_type in ("String", "Integer"):
                extra_params.append((lkey, ftype, e))
            continue

        if ftype == "shared":
            sgrp = shared_by_leaf.setdefault(lkey, {})
            prev = sgrp.get(role)
            if prev is None or score > prev[0]:
                sgrp[role] = (score, e)
            continue

        grp = best_by_group.setdefault((lkey, ftype), {})
        prev = grp.get(role)
        if prev is None or score > prev[0]:
            if prev is not None:
                extra_params.append((lkey, ftype, prev[1]))
            grp[role] = (score, e)
        else:
            extra_params.append((lkey, ftype, e))

    # Filter phantom louver group (e.g. C5_親子_ガラス_A3枠 has a stray unused ガラリ高 param
    # with NO ガラリ下/上/左/右, NO 'ガラリ' in family name, and NO louver geometry!)
    norm_fam = normalize_name(family_name)
    for lkey in ("main", "sub"):
        lgrp = best_by_group.get((lkey, "louver"))
        if lgrp is not None and len(lgrp) == 1 and "height" in lgrp:
            has_louver_in_name = _has_any(norm_fam, (u"ガラリ", u"ルーバー", u"louver", u"louvre"))
            has_louver_geom = bool(geom_snap and geom_snap.valid and geom_snap.louver_rects)
            if not has_louver_in_name and not has_louver_geom:
                del best_by_group[(lkey, "louver")]

    # Attach shared スリット* parameters (スリット幅, スリット左) to Glass and/or Louver
    for lkey, sgrp in shared_by_leaf.items():
        has_glass = (lkey, "glass") in best_by_group
        has_louver = (lkey, "louver") in best_by_group

        if not has_glass and not has_louver:
            best_by_group[(lkey, "glass")] = dict(sgrp)
            has_glass = True

        if has_glass:
            g_grp = best_by_group[(lkey, "glass")]
            # Only attach shared slit H-params if glass does NOT already have explicit ガラス左 + ガラス右
            glass_has_own_lr = ("offset_left" in g_grp and "offset_right" in g_grp)
            if not glass_has_own_lr:
                for role, item in sgrp.items():
                    if role not in g_grp or item[0] > g_grp[role][0]:
                        g_grp[role] = item

        if has_louver:
            l_grp = best_by_group[(lkey, "louver")]
            louver_has_own_lr = ("offset_left" in l_grp and "offset_right" in l_grp)
            if not louver_has_own_lr:
                for role in ("width", "offset_left", "offset_right"):
                    if role in sgrp and role not in l_grp:
                        l_grp[role] = sgrp[role]

    # Build FeatureModels
    features_by_id = {}
    ordered_keys = (
        ("main", "glass"),
        ("main", "louver"),
        ("sub", "glass"),
        ("sub", "louver"),
    )

    for lkey, ftype in ordered_keys:
        grp = best_by_group.get((lkey, ftype))
        if grp is None:
            continue
        role_map = {}
        for role in ROLE_KEYS:
            item = grp.get(role)
            if item is not None:
                role_map[role] = item[1]
                classified_keys.add(item[1].key)
            else:
                role_map[role] = None

        lw = leaf_info["sub_leaf_w"] if (lkey == "sub" and leaf_info["sub_leaf_w"] > 100.0) else leaf_info["main_leaf_w"]
        lh = leaf_info["sub_leaf_h"] if (lkey == "sub" and leaf_info["sub_leaf_h"] > 100.0) else leaf_info["main_leaf_h"]
        insets = leaf_info["sub_insets"] if lkey == "sub" else leaf_info["main_insets"]

        leaf_origin_u = 0.0
        leaf_origin_z = 0.0
        if lkey == "sub":
            leaf_origin_u = leaf_info["main_leaf_w"]

        geom_rect = None
        if geom_snap is not None and geom_snap.valid:
            src_rects = geom_snap.glass_rects if ftype == "glass" else geom_snap.louver_rects
            geom_rect = _match_geom_rects_to_leaf(src_rects, lkey, leaf_info, geom_snap)

        # Share glass's ALREADY-SWAPPED horizontal orientation & deltas with louver when sharing スリット*!
        shared_h = False
        force_swap_h = bool(geom_snap and geom_snap.valid and geom_snap.is_mirrored_in_view)
        if ftype == "louver":
            g_fid = u"{0}:glass".format(lkey)
            g_fm = features_by_id.get(g_fid)
            if g_fm is not None:
                shares_any_h_key = False
                for r in ("width", "offset_left", "offset_right"):
                    lp = role_map.get(r)
                    if lp is not None:
                        for gr in ("width", "offset_left", "offset_right"):
                            gp = g_fm.role_map.get(gr)
                            if gp is not None and gp.key == lp.key:
                                shares_any_h_key = True
                                break
                l_has_h = any(role_map.get(r) is not None for r in ("width", "offset_left", "offset_right"))
                if shares_any_h_key or not l_has_h:
                    role_map["width"] = g_fm.role_map.get("width")
                    role_map["offset_left"] = g_fm.role_map.get("offset_left")
                    role_map["offset_right"] = g_fm.role_map.get("offset_right")
                    shared_h = True
                    # Already swapped via g_fm.role_map, do NOT swap again!
                    force_swap_h = False
                elif g_fm.horizontally_swapped:
                    force_swap_h = True

        uses_slit = shared_h or any(
            role_map.get(r) is not None and _is_shared_slit_param(role_map[r])
            for r in ("width", "offset_left", "offset_right")
        )
        feat_center_param = center_h_param if uses_slit else None

        if any(role_map.get(r) is not None for r in ROLE_KEYS) or geom_rect is not None:
            fm = FeatureModel(
                lkey,
                ftype,
                role_map,
                lw,
                lh,
                insets=insets,
                geom_rect=geom_rect,
                leaf_origin_u=leaf_origin_u,
                leaf_origin_z=leaf_origin_z,
                force_swap_h=force_swap_h,
                center_h_param=feat_center_param,
            )
            fm.shared_h_roles = uses_slit
            # If louver shares horizontal column with glass and had no geometry of its own,
            # ensure exact 1:1 horizontal alignment with calibrated glass!
            if shared_h and geom_rect is None:
                g_fm = features_by_id.get(u"{0}:glass".format(lkey))
                if g_fm is not None:
                    fm.left = g_fm.left
                    fm.width = g_fm.width
                    fm.right = g_fm.right
                    fm.param_deltas["width"] = g_fm.param_deltas["width"]
                    fm.param_deltas["offset_left"] = g_fm.param_deltas["offset_left"]
                    fm.param_deltas["offset_right"] = g_fm.param_deltas["offset_right"]
                    fm.initial_state["left"] = fm.left
                    fm.initial_state["width"] = fm.width
                    fm.initial_state["right"] = fm.right
            features_by_id[fm.feature_id] = fm

    # Overlay saved profile if user explicitly customized mapping for this Family
    used_saved = False
    if isinstance(saved_profile, dict) and isinstance(saved_profile.get("features"), dict):
        for fid, saved_roles in saved_profile["features"].items():
            if ":" not in fid or not isinstance(saved_roles, dict):
                continue
            lkey, ftype = fid.split(":", 1)
            role_map = {}
            any_mapped = False
            for role in ROLE_KEYS:
                pkey = to_unicode(saved_roles.get(role, u""))
                pe = entries_by_key.get(pkey) if pkey else None
                role_map[role] = pe
                if pe is not None:
                    any_mapped = True
                    classified_keys.add(pe.key)
            if any_mapped:
                used_saved = True
                lw = leaf_info["sub_leaf_w"] if (lkey == "sub" and leaf_info["sub_leaf_w"] > 100.0) else leaf_info["main_leaf_w"]
                lh = leaf_info["sub_leaf_h"] if (lkey == "sub" and leaf_info["sub_leaf_h"] > 100.0) else leaf_info["main_leaf_h"]
                insets = leaf_info["sub_insets"] if lkey == "sub" else leaf_info["main_insets"]
                geom_rect = None
                if geom_snap is not None and geom_snap.valid:
                    src_rects = geom_snap.glass_rects if ftype == "glass" else geom_snap.louver_rects
                    geom_rect = _match_geom_rects_to_leaf(src_rects, lkey, leaf_info, geom_snap)
                uses_slit = any(
                    role_map.get(r) is not None and _is_shared_slit_param(role_map[r])
                    for r in ("width", "offset_left", "offset_right")
                )
                fm_saved = FeatureModel(
                    lkey,
                    ftype,
                    role_map,
                    lw,
                    lh,
                    insets=insets,
                    geom_rect=geom_rect,
                    center_h_param=(center_h_param if uses_slit else None),
                )
                fm_saved.shared_h_roles = uses_slit
                features_by_id[fid] = fm_saved

    features = []
    for lkey, ftype in ordered_keys:
        fid = u"{0}:{1}".format(lkey, ftype)
        if fid in features_by_id:
            features.append(features_by_id[fid])

    clean_extras = []
    seen_ex = set()
    for lkey, ftype, pe in extra_params:
        if pe.key in classified_keys or pe.key in seen_ex:
            continue
        seen_ex.add(pe.key)
        clean_extras.append((lkey, ftype, pe))

    analysis = DoorAnalysis(
        door_id=door_id,
        symbol_id=symbol_id,
        family_name=family_name,
        type_name=type_name,
        same_type_count=same_type_count,
        entries=entries,
        leaf_info=leaf_info,
        features=features,
        combined_pairs=[],
        extra_params=clean_extras,
        geom_snap=geom_snap,
        used_saved_profile=used_saved,
    )
    analysis.custom_leaf_dims = effective_custom_dims
    analysis.rebuild_combined_pairs()
    return analysis


def analyze_revit_door(doc, door_inst, active_view=None, custom_leaf_dims=None):
    """Analyze a live Revit FamilyInstance door using exact parameter calibration + 3D Geometry."""
    if not is_door_element(door_inst):
        return None
    symbol = door_inst.Symbol
    fam_name = u""
    type_name = u""
    sym_id = -1
    if symbol is not None:
        sym_id = get_id_val(symbol.Id)
        try:
            fam_name = to_unicode(symbol.FamilyName)
        except Exception:
            fam_name = u""
        try:
            type_name = to_unicode(symbol.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM).AsString())
        except Exception:
            try:
                type_name = to_unicode(symbol.Name)
            except Exception:
                type_name = u""

    entries = extract_door_param_entries(door_inst)
    same_cnt = count_doors_of_same_type(doc, symbol.Id if symbol else None)
    saved_profile = get_family_mapping_profile(fam_name)

    prelim_kind = detect_door_kind(fam_name, type_name, entries, geom_snap=None)
    prelim_dims = compute_door_dimensions_and_insets(entries, fam_name, type_name, prelim_kind, geom_snap=None)

    total_clear_w = prelim_dims["main_leaf_w"] + (prelim_dims["sub_leaf_w"] if prelim_dims["is_double"] else 0.0)
    total_h = prelim_dims["main_leaf_h"] + prelim_dims["upper_panel_h"]

    geom_snap = extract_door_geometry_snapshot(
        doc,
        door_inst,
        active_view=active_view,
        clear_w_hint=total_clear_w,
        clear_h_hint=prelim_dims["main_leaf_h"],
        is_sliding=prelim_dims["is_sliding"],
        total_h_hint=total_h,
    )

    return analyze_entries(
        family_name=fam_name,
        type_name=type_name,
        entries=entries,
        door_id=get_id_val(door_inst.Id),
        symbol_id=sym_id,
        same_type_count=same_cnt,
        saved_profile=saved_profile,
        geom_snap=geom_snap,
        custom_leaf_dims=custom_leaf_dims,
    )


# ---------------------------------------------------------------------------
# Safe Transaction Applicator (modifies Type/Instance directly, no Duplicate)
# ---------------------------------------------------------------------------
def _measure_feature_actual(feat, analysis, snap):
    """Measure actual (left, width, right, top, height, bottom) of `feat` from a fresh
    DoorGeometrySnapshot right after doc.Regenerate()."""
    if snap is None or not snap.valid:
        return None
    src_rects = snap.glass_rects if feat.feature_type == "glass" else snap.louver_rects
    rect = _match_geom_rects_to_leaf(src_rects, feat.leaf_key, analysis.leaf_info, snap)
    if rect is None:
        return None
    act_l = rect.u0 - feat.leaf_origin_u
    act_w = rect.width
    act_r = feat.leaf_w - (act_l + act_w)
    act_b = rect.z0 - feat.leaf_origin_z
    act_h = rect.height
    act_t = feat.leaf_h - (act_b + act_h)
    return {
        "left": act_l,
        "width": act_w,
        "right": act_r,
        "top": act_t,
        "height": act_h,
        "bottom": act_b,
    }


def _apply_write_batch(writes):
    """Apply a list of parameter write dicts in safe shrink-before-grow order."""
    def _write_priority(w):
        if w["kind"] == "bool":
            if w["role"] == "center_h":
                return (0 if not w["new_val"] else 3, 0.0)
            return (0 if w["new_val"] else 3, 0.0)
        if w["delta"] < 0.0:
            return (1, w["delta"])
        return (2, w["delta"])

    ordered = sorted(writes, key=_write_priority)
    updated = 0
    errors = []
    for w in ordered:
        pe = w["param_entry"]
        p = pe.revit_param
        if p is None:
            continue
        try:
            if w["kind"] == "bool":
                ok = p.Set(1 if w["new_val"] else 0)
            else:
                ok = p.Set(mm_to_feet(w["new_val"]))
            if ok:
                updated += 1
            else:
                errors.append(u"Không thể ghi '{0}' (Revit từ chối giá trị).".format(pe.name))
        except Exception as ex:
            errors.append(u"Lỗi ghi '{0}': {1}".format(pe.name, to_unicode(ex)))
    return updated, errors


def _read_pm_mm(pe):
    if pe is None or pe.revit_param is None:
        return None
    try:
        return feet_to_mm(pe.revit_param.AsDouble())
    except Exception:
        return None


def _set_pm_mm(pe, val_mm):
    if pe is None or pe.is_readonly or pe.revit_param is None:
        return False
    try:
        return bool(pe.revit_param.Set(mm_to_feet(float(val_mm))))
    except Exception:
        return False


def _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h):
    li = analysis.leaf_info
    snap = extract_door_geometry_snapshot(
        doc,
        live_door,
        active_view=active_view,
        clear_w_hint=total_clear_w,
        clear_h_hint=li["main_leaf_h"],
        is_sliding=li.get("is_sliding", False),
        total_h_hint=total_h,
    )
    return _measure_feature_actual(feat, analysis, snap)


def _solve_axis_with_exact_jacobian(
    doc,
    live_door,
    active_view,
    feat,
    analysis,
    total_clear_w,
    total_h,
    axis_name,
    handled_param_keys,
):
    """Deterministically solve horizontal (L, W, R) or vertical (T, H, B) parameters
    using a tiny safe probe step (-10mm / +10mm) inside the live Transaction to measure
    the EXACT direction (+1 or -1) and edge binding of each parameter.

    Eliminates ALL ambiguity when L == R, when doors are HandFlipped/FacingFlipped,
    when frame rebates vary (15mm / 25mm / 50mm), or when スリット左 points right vs left!
    """
    if axis_name == "h":
        role_size, role_a, role_b = "width", "offset_left", "offset_right"
        key_size, key_a, key_b = "width", "left", "right"
        tgt_size, tgt_a, tgt_b = float(feat.width), float(feat.left), float(feat.right)
    else:
        role_size, role_a, role_b = "height", "offset_top", "offset_bottom"
        key_size, key_a, key_b = "height", "top", "bottom"
        tgt_size, tgt_a, tgt_b = float(feat.height), float(feat.top), float(feat.bottom)

    p_size = feat.role_map.get(role_size)
    p_a = feat.role_map.get(role_a)
    p_b = feat.role_map.get(role_b)

    size_ed = p_size is not None and not p_size.is_readonly and p_size.is_length
    a_ed = p_a is not None and not p_a.is_readonly and p_a.is_length
    b_ed = p_b is not None and not p_b.is_readonly and p_b.is_length

    # Skip if another feature already solved the exact same shared parameter(s) (e.g. スリット幅 / スリット左)
    active_params = [p for p, ok in ((p_size, size_ed), (p_a, a_ed), (p_b, b_ed)) if ok]
    if not active_params:
        return 0
    if all(p.key in handled_param_keys for p in active_params):
        return 0

    changed = 0

    # Measure current actual geometry
    act0 = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
    if act0 is None:
        return 0

    # 1. If explicit size param exists (e.g. スリット幅 or ガラリ高), set exact size first!
    if size_ed and p_size.key not in handled_param_keys:
        err_s = tgt_size - act0[key_size]
        if abs(err_s) >= 0.4:
            cur_s = _read_pm_mm(p_size)
            if cur_s is not None and cur_s + err_s > 1.0:
                if _set_pm_mm(p_size, cur_s + err_s):
                    changed += 1
                    doc.Regenerate()
                    act0 = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
                    if act0 is None:
                        return changed
        handled_param_keys.add(p_size.key)

    # 2A. CASE SINGLE MARGIN PARAM (e.g. スリット左 or ガラリ下) -> Exact 1-param Jacobian!
    margin_params = [p for p, ok in ((p_a, a_ed), (p_b, b_ed)) if ok and p.key not in handled_param_keys]
    if len(margin_params) == 1:
        pm = margin_params[0]
        err_a = tgt_a - act0[key_a]
        if abs(err_a) >= 0.4:
            p0 = _read_pm_mm(pm)
            if p0 is not None:
                # Choose a tiny safe probe step that stays well inside [5, leaf]
                eps = -10.0 if p0 >= 20.0 else 10.0
                if _set_pm_mm(pm, p0 + eps):
                    doc.Regenerate()
                    act1 = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
                    if act1 is not None:
                        d_a = act1[key_a] - act0[key_a]
                        if abs(d_a) >= 2.0:
                            slope = d_a / eps  # +1.0 or -1.0!
                            p_exact = p0 + (tgt_a - act0[key_a]) / slope
                            if p_exact < 0.0:
                                p_exact = 0.0
                            if _set_pm_mm(pm, p_exact):
                                changed += 1
                                doc.Regenerate()
                                # Final micro-trim if residual >= 0.4mm
                                act2 = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
                                if act2 is not None and abs(tgt_a - act2[key_a]) >= 0.4:
                                    p_trim = p_exact + (tgt_a - act2[key_a]) / slope
                                    if p_trim >= 0.0 and _set_pm_mm(pm, p_trim):
                                        doc.Regenerate()
                        else:
                            # Restore if probe didn't move geometry (locked by formula/toggle)
                            _set_pm_mm(pm, p0)
                            doc.Regenerate()
        handled_param_keys.add(pm.key)
        return changed

    # 2B. CASE DUAL OPPOSITE MARGIN PARAMS (e.g. ガラス左 & ガラス右, or ガラス上 & ガラス下) -> Exact 2x2 binding probe!
    if len(margin_params) == 2:
        p1, p2 = margin_params[0], margin_params[1]
        err_a0 = tgt_a - act0[key_a]
        err_b0 = tgt_b - act0[key_b]
        if abs(err_a0) >= 0.4 or abs(err_b0) >= 0.4:
            v1_0 = _read_pm_mm(p1)
            v2_0 = _read_pm_mm(p2)
            if v1_0 is not None and v2_0 is not None:
                # Probe p1 with a safe -10mm (shrinks margin -> expands opening, NEVER violates min-opening!)
                eps = -10.0 if v1_0 >= 15.0 else 5.0
                if _set_pm_mm(p1, v1_0 + eps):
                    doc.Regenerate()
                    act1 = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
                    # Always restore p1 before applying final ordered pair if needed
                    if act1 is not None:
                        da = abs(act1[key_a] - act0[key_a])
                        db = abs(act1[key_b] - act0[key_b])
                        if da >= db and da >= 2.0:
                            # p1 controls edge A, p2 controls edge B!
                            slope_a = (act1[key_a] - act0[key_a]) / eps
                            v_a_exact = v1_0 + (tgt_a - act0[key_a]) / slope_a
                            v_b_exact = v2_0 + (tgt_b - act0[key_b]) / slope_a
                            p_edge_a, p_edge_b = p1, p2
                            v_a_old, v_b_old = v1_0, v2_0
                        elif db > da and db >= 2.0:
                            # p1 actually controls edge B, p2 controls edge A (flipped)!
                            slope_b = (act1[key_b] - act0[key_b]) / eps
                            v_b_exact = v1_0 + (tgt_b - act0[key_b]) / slope_b
                            v_a_exact = v2_0 + (tgt_a - act0[key_a]) / slope_b
                            p_edge_a, p_edge_b = p2, p1
                            v_a_old, v_b_old = v2_0, v1_0
                        else:
                            # Restore and bail
                            _set_pm_mm(p1, v1_0)
                            doc.Regenerate()
                            handled_param_keys.add(p1.key)
                            handled_param_keys.add(p2.key)
                            return changed

                        # Apply shrink-before-grow ordering so intermediate state never causes width/height <= 0!
                        pair_jobs = [
                            (p_edge_a, max(0.0, v_a_exact), max(0.0, v_a_exact) - v_a_old),
                            (p_edge_b, max(0.0, v_b_exact), max(0.0, v_b_exact) - v_b_old),
                        ]
                        pair_jobs.sort(key=lambda item: item[2])  # negative delta (shrink margin) FIRST!
                        for pp, target_v, _ in pair_jobs:
                            if _set_pm_mm(pp, target_v):
                                changed += 1
                        doc.Regenerate()

                        # Final micro-trim check (catches any 1-2mm residual)
                        act2 = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
                        if act2 is not None:
                            rem_a = tgt_a - act2[key_a]
                            rem_b = tgt_b - act2[key_b]
                            if abs(rem_a) >= 0.4 or abs(rem_b) >= 0.4:
                                cur_va = _read_pm_mm(p_edge_a)
                                cur_vb = _read_pm_mm(p_edge_b)
                                trim_jobs = []
                                if cur_va is not None and abs(rem_a) >= 0.4:
                                    trim_jobs.append((p_edge_a, max(0.0, cur_va + rem_a), rem_a))
                                if cur_vb is not None and abs(rem_b) >= 0.4:
                                    trim_jobs.append((p_edge_b, max(0.0, cur_vb + rem_b), rem_b))
                                trim_jobs.sort(key=lambda item: item[2])
                                for pp, tv, _ in trim_jobs:
                                    _set_pm_mm(pp, tv)
                                doc.Regenerate()
                    else:
                        _set_pm_mm(p1, v1_0)
                        doc.Regenerate()
        handled_param_keys.add(p1.key)
        handled_param_keys.add(p2.key)
    return changed


def apply_door_analysis_changes(doc, analysis, live_door=None, active_view=None):
    """Write all modified feature values directly to Revit parameters in ONE Transaction.

    Uses Exact Jacobian Probing against live 3D geometry so the resulting door in Revit
    ALWAYS matches the tool's exact dimensions (even when L == R, when doors are flipped,
    when スリット中央 was ON, or when frame/pocket rebates are asymmetric).
    """
    if not _HAS_REVIT or doc is None or analysis is None:
        return {"updated": 0, "errors": [u"Không có tài liệu Revit hợp lệ."], "skipped": 0}

    modified_features = [f for f in analysis.features if f.has_user_edits() or bool(f.collect_pending_writes())]
    if not modified_features:
        return {"updated": 0, "errors": [], "skipped": 0}

    li = analysis.leaf_info
    total_clear_w = li["main_leaf_w"] + (li["sub_leaf_w"] if li["is_double"] else 0.0)
    total_h = li["main_leaf_h"] + li.get("upper_panel_h", 0.0)

    updated = 0
    errors = []

    t = Transaction(doc, u"Door Glass & Louver")
    t.Start()
    try:
        # Step 0: Apply Yes/No visibility and スリット中央 toggles FIRST
        # (always force スリット中央 OFF if any horizontal edit/asymmetric centering is requested!)
        bool_writes = []
        seen_bool = set()
        for feat in modified_features:
            pv = feat._p("visible")
            if pv is not None and not pv.is_readonly and pv.key not in seen_bool:
                if bool(feat.visible) != bool(pv.value_bool):
                    seen_bool.add(pv.key)
                    bool_writes.append({"param_entry": pv, "kind": "bool", "new_val": bool(feat.visible), "delta": 0.0, "role": "visible"})

            pc = feat.center_h_param
            if pc is not None and not pc.is_readonly and pc.key not in seen_bool:
                # If horizontal dims were edited (L/W/R changed) and target is not using スリット中央, ensure OFF!
                h_changed = any(
                    abs(float(getattr(feat, k)) - float(feat.initial_state.get(k, 0.0))) >= 0.3
                    for k in ("left", "width", "right")
                )
                desired_c = bool(feat.center_h_active)
                if h_changed and not desired_c:
                    try:
                        cur_c = bool(pc.revit_param.AsInteger() != 0)
                    except Exception:
                        cur_c = bool(pc.value_bool)
                    if cur_c:
                        seen_bool.add(pc.key)
                        bool_writes.append({"param_entry": pc, "kind": "bool", "new_val": False, "delta": 0.0, "role": "center_h"})
                elif desired_c != bool(pc.value_bool):
                    seen_bool.add(pc.key)
                    bool_writes.append({"param_entry": pc, "kind": "bool", "new_val": desired_c, "delta": 0.0, "role": "center_h"})

        if bool_writes:
            u0, e0 = _apply_write_batch(bool_writes)
            updated += u0
            errors.extend(e0)
            doc.Regenerate()

        # Step 1: If we have a live Revit door, use Exact Jacobian Solver per axis!
        if live_door is not None:
            handled_keys = set()
            for feat in modified_features:
                if not feat.visible:
                    continue
                # Check if this feature can be measured in 3D geometry
                act_check = _measure_fresh_feature(doc, live_door, active_view, feat, analysis, total_clear_w, total_h)
                if act_check is not None:
                    # Horizontal axis
                    if not feat.center_h_active:
                        updated += _solve_axis_with_exact_jacobian(
                            doc, live_door, active_view, feat, analysis, total_clear_w, total_h, "h", handled_keys
                        )
                    else:
                        # Still update width if changed while centered
                        pw = feat._p("width")
                        if pw is not None and not pw.is_readonly and pw.key not in handled_keys:
                            err_w = feat.width - act_check["width"]
                            if abs(err_w) >= 0.4:
                                cur_w = _read_pm_mm(pw)
                                if cur_w is not None and _set_pm_mm(pw, cur_w + err_w):
                                    updated += 1
                                    doc.Regenerate()
                            handled_keys.add(pw.key)
                    # Vertical axis
                    updated += _solve_axis_with_exact_jacobian(
                        doc, live_door, active_view, feat, analysis, total_clear_w, total_h, "v", handled_keys
                    )
                else:
                    # Fallback for features without 3D geometry (e.g. hidden/unmodeled)
                    fw = [w for w in feat.collect_pending_writes() if w["kind"] == "length" and w["param_entry"].key not in handled_keys]
                    if fw:
                        uf, ef = _apply_write_batch(fw)
                        updated += uf
                        errors.extend(ef)
                        for w in fw:
                            handled_keys.add(w["param_entry"].key)
                        doc.Regenerate()
        else:
            # Offline / no live_door fallback
            all_writes = []
            seen_k = set()
            for feat in modified_features:
                for w in feat.collect_pending_writes():
                    if w["kind"] == "length" and w["param_entry"].key not in seen_k:
                        seen_k.add(w["param_entry"].key)
                        all_writes.append(w)
            if all_writes:
                u1, e1 = _apply_write_batch(all_writes)
                updated += u1
                errors.extend(e1)
                doc.Regenerate()

        t.Commit()
    except Exception as ex:
        try:
            if t.HasStarted():
                t.RollBack()
        except Exception:
            pass
        errors.append(u"Lỗi Transaction: {0}".format(to_unicode(ex)))
        return {"updated": 0, "errors": errors, "skipped": 0}

    return {"updated": updated, "errors": errors, "skipped": 0}
