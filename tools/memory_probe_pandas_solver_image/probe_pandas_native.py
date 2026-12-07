"""Fallback imports for frozen native modules; all Python implementation is candidate code."""
from __future__ import annotations

import importlib.abc
import importlib.machinery
import importlib.util
from pathlib import Path
import sys

NATIVE_ROOT = Path("/opt/probe-pandas-native/pandas")


class PandasNativeFallback(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("pandas.") or "pandas" not in sys.modules:
            return None
        relative = Path(*fullname.split(".")[1:])
        if fullname == "pandas._version_meson":
            source = NATIVE_ROOT / "_version_meson.py"
            return importlib.util.spec_from_file_location(fullname, source) if source.is_file() else None
        for suffix in importlib.machinery.EXTENSION_SUFFIXES:
            source = NATIVE_ROOT / (str(relative) + suffix)
            if source.is_file():
                return importlib.util.spec_from_file_location(fullname, source)
        return None


# Candidate modules and ordinary Python resolution take precedence over this fallback.
sys.meta_path.append(PandasNativeFallback())
