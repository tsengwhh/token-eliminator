#: role: lib
"""Pre-import SHA-256 snapshot of tools/*.py so reload baselines precede imports."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def snapshot_tools_tree(tools_dir: Path) -> dict[Path, str]:
    """Hash every *.py under tools_dir (including subdirs); ignore transient OSError."""
    root = tools_dir.resolve()
    result: dict[Path, str] = {}
    try:
        candidates = list(root.rglob('*.py'))
    except OSError:
        return result
    for path in candidates:
        try:
            resolved = path.resolve()
            if resolved.is_relative_to(root):
                result[resolved] = hashlib.sha256(resolved.read_bytes()).hexdigest()
        except OSError:
            pass
    return result


def source_fingerprints(
    entry_file: str | Path,
    pre_import: dict[Path, str] | None = None,
) -> dict[Path, str]:
    """Build reload baseline for loaded tools, preferring pre-import hashes."""
    entry = Path(entry_file).resolve()
    tools = entry.parent
    paths = {entry}
    for module in list(sys.modules.values()):
        filename = getattr(module, '__file__', None)
        if filename:
            path = Path(filename).resolve()
            if path.is_relative_to(tools):
                paths.add(path)
    result: dict[Path, str] = {}
    for path in paths:
        if pre_import is not None and path in pre_import:
            result[path] = pre_import[path]
            continue
        try:
            result[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            pass
    return result
