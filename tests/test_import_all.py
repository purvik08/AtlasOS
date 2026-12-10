"""Every module in the package must import (catches stubbed/overwritten __init__ files)."""

from __future__ import annotations

import importlib
import pkgutil

import atlas


def test_every_module_imports():
    failed = []
    for m in pkgutil.walk_packages(atlas.__path__, "atlas."):
        try:
            importlib.import_module(m.name)
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{m.name}: {type(exc).__name__}: {exc}")
    assert not failed, failed
