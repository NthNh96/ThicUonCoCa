# -*- coding: utf-8 -*-
"""JSON configuration persistence for Auto Railing by Room."""
from __future__ import division, print_function

import codecs
import json
import os

from railing_engine import (
    DEFAULT_DOOR_CLEARANCE_MM,
    DEFAULT_WINDOW_SILL_MAX_MM,
)

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "railing_settings.json")
_SETTINGS_VERSION = 2


def default_railing_settings():
    return {
        "settings_version": _SETTINGS_VERSION,
        "default_railing_type_name": u"",
        "door_clearance_mm": DEFAULT_DOOR_CLEARANCE_MM,
        "default_base_offset_mm": 0.0,
        "include_low_windows": False,
        "window_sill_max_mm": DEFAULT_WINDOW_SILL_MAX_MM,
    }


def load_railing_settings():
    data = default_railing_settings()
    if not os.path.exists(_CONFIG_PATH):
        return data
    try:
        with codecs.open(_CONFIG_PATH, "r", encoding="utf-8") as fp:
            loaded = json.load(fp)
        if isinstance(loaded, dict):
            old_ver = int(loaded.get("settings_version", 1))
            for k in data:
                if k in loaded and k != "settings_version":
                    data[k] = loaded[k]
            # Migrate v1 default clearance (120 mm) to new default (150 mm)
            if old_ver < 2 and abs(float(data.get("door_clearance_mm", 0.0)) - 120.0) < 0.1:
                data["door_clearance_mm"] = DEFAULT_DOOR_CLEARANCE_MM
            data["settings_version"] = _SETTINGS_VERSION
    except Exception:
        pass
    return data


def save_railing_settings(settings_dict):
    try:
        payload = dict(settings_dict)
        payload["settings_version"] = _SETTINGS_VERSION
        with codecs.open(_CONFIG_PATH, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
    except Exception:
        pass
