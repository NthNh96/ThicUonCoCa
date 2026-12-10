# -*- coding: utf-8 -*-
"""Shared JSON configuration persistence for AutoCeilingFloor & QuickSyncFinish."""
from __future__ import division, print_function

import codecs
import json
import os

from boundary_engine import (
    DEFAULT_EXCLUDED_KEYWORDS,
    MODE_VISIBLE_WALLS,
)

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "user_settings.json")


def default_settings():
    return {
        "mode": MODE_VISIBLE_WALLS,
        "include_columns": True,
        "include_separators": True,
        "do_ceiling": True,
        "do_floor": True,
        "in_place_update": True,
        "excluded_keywords_text": u", ".join(DEFAULT_EXCLUDED_KEYWORDS),
        "default_ceiling_offset_mm": 2400.0,
        "default_ceiling_type_name": u"",
        "default_floor_offset_mm": 0.0,
        "default_floor_type_name": u"*一般130",
    }


def load_settings():
    data = default_settings()
    if not os.path.exists(_CONFIG_PATH):
        return data
    try:
        with codecs.open(_CONFIG_PATH, "r", encoding="utf-8") as fp:
            loaded = json.load(fp)
        if isinstance(loaded, dict):
            for k in data:
                if k in loaded:
                    data[k] = loaded[k]
    except Exception:
        pass
    return data


def save_settings(settings_dict):
    try:
        with codecs.open(_CONFIG_PATH, "w", encoding="utf-8") as fp:
            json.dump(settings_dict, fp, ensure_ascii=False, indent=2)
    except Exception:
        pass
