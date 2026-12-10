"""Atlas OS - AI Edge Operating System."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version

try:
    __version__ = _pkg_version("atlas-os")
except PackageNotFoundError:
    __version__ = "0.1.0"

from atlas.cli.main import cli

__all__ = ["__version__", "cli"]
