"""OS path helpers, notably Windows long-path (>260 character) support."""
from __future__ import annotations

import os
import stat as stat_module


def extended_path(path: os.PathLike[str] | str) -> str:
    r"""Return a path string that is safe for long Windows paths.

    Windows file APIs reject absolute paths longer than 260 characters unless
    they carry the extended-length ``\\?\`` prefix. Wrapping the path lets
    ``open`` and ``os.stat`` work on deep network/UNC trees. This is a no-op on
    non-Windows systems and for paths that already carry the prefix.
    """
    raw = os.fspath(path)
    if os.name != "nt":
        return raw
    if raw.startswith("\\\\?\\"):
        return raw
    # Resolve relative paths (these are short, so abspath is safe). Leave
    # already-absolute paths untouched, because abspath/GetFullPathName is itself
    # subject to the MAX_PATH limit we are trying to bypass.
    if not os.path.isabs(raw):
        raw = os.path.abspath(raw)
    raw = raw.replace("/", "\\")
    if raw.startswith("\\\\"):  # UNC: \\server\share -> \\?\UNC\server\share
        return "\\\\?\\UNC\\" + raw[2:]
    return "\\\\?\\" + raw


def path_exists(path: os.PathLike[str] | str) -> bool:
    """Long-path-safe replacement for ``Path.exists()``."""
    try:
        os.stat(extended_path(path))
    except OSError:
        return False
    return True


def is_directory(path: os.PathLike[str] | str) -> bool:
    """Long-path-safe replacement for ``Path.is_dir()``."""
    try:
        mode = os.stat(extended_path(path)).st_mode
    except OSError:
        return False
    return stat_module.S_ISDIR(mode)
