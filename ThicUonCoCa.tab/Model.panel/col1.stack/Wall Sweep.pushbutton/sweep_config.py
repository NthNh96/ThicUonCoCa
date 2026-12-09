# -*- coding: utf-8 -*-
"""Shared JSON configuration persistence for Create Wall Sweep & Update Wall Sweep."""
from __future__ import division, print_function

import codecs
import json
import os

from sweep_engine import DEFAULT_EXCLUDED_KEYWORDS, MODE_VISIBLE_WALLS

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sweep_settings.json")


def default_sweep_settings():
    return {
        "mode": MODE_VISIBLE_WALLS,
        "include_columns": True,
        "include_separators": True,
        "excluded_keywords_text": u", ".join(DEFAULT_EXCLUDED_KEYWORDS),
        "default_sweep_type_name": u"幅木 塩ビ H100",
        "default_offset_level_mm": 0.0,
        "default_offset_wall_mm": 0.0,
        "cleanup_orphans": True,
    }


def load_sweep_settings():
    data = default_sweep_settings()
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


def save_sweep_settings(settings_dict):
    try:
        with codecs.open(_CONFIG_PATH, "w", encoding="utf-8") as fp:
            json.dump(settings_dict, fp, ensure_ascii=False, indent=2)
    except Exception:
        pass
