#!/usr/bin/env python3
#: role: cli
"""Report every `tools/` script with no real path that ever executes it."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import sys
from pathlib import Path

import protocol_roots  # noqa: E402
REPO_ROOT = protocol_roots.repo_root()
CORE_ROOT = protocol_roots.core_root()


def _roots(repo_root: Path | None, core_root: Path | None) -> tuple[Path, Path]:
    """Explicit single-root calls retain the legacy combined-tree layout."""
    if repo_root is None:
        return REPO_ROOT, CORE_ROOT if core_root is None else core_root
    return repo_root, repo_root if core_root is None else core_root


EXEMPT: dict[str, str] = {
    'deadref.py': (
        "found callerless by this scan itself (2026-08-18, session-workflow/"
        "issues/132's own implementation run) -- mentioned only in "
        "test_docs_agents_heading_counts.py's docstring, which is prose about "
        "its shape, not a call. This is a real gap of the kind the ticket "
        "describes, left for the decider rather than silently fixed here: "
        "'delete' and 'wire into make verify' are opposite actions and this "
        "ticket's job is to report, not choose. See needs-triage note in the "
        "review handoff."
    ),
}

_TOOL_TOKEN_TEMPLATE = r'(?<![\w-])tools/(?:hooks/)?{name}(?![\w.-])'

_PATH_DIVISION_TEMPLATE = r'''['"]tools['"]\s*/\s*['"]{name}['"]'''

_DOCSTRING_RE = re.compile(r'("""|\'\'\')[\s\S]*?\1')


def _strip_prose(path: Path, text: str) -> str:
    if path.suffix == '.py':
        text = _DOCSTRING_RE.sub('', text)
    return '\n'.join(
        line for line in text.splitlines() if not line.strip().startswith('#')
    )


def _caller_sources(repo_root: Path, core_root: Path) -> list[Path]:
    paths = [
        p for p in (
            repo_root / '.claude' / 'settings.json',
            core_root / 'docs' / 'agents' / 'settings-hooks.json',
            repo_root / 'Makefile',
        )
        if p.is_file()
    ]
    tools_dir = core_root / 'tools'
    tests_dir = repo_root / 'tests'
    if tools_dir.is_dir():
        paths += sorted(tools_dir.glob('*.py')) + sorted(tools_dir.glob('*.sh'))
        hooks_dir = tools_dir / 'hooks'
        if hooks_dir.is_dir():
            paths += sorted(hooks_dir.glob('*.py')) + sorted(hooks_dir.glob('*.sh'))
    if tests_dir.is_dir():
        paths += sorted(tests_dir.glob('*.py'))
    return paths


def _all_tools(repo_root: Path) -> list[Path]:
    tools_dir = repo_root / 'tools'
    if not tools_dir.is_dir():
        return []
    found = sorted(tools_dir.glob('*.py')) + sorted(tools_dir.glob('*.sh'))
    hooks_dir = tools_dir / 'hooks'
    if hooks_dir.is_dir():
        found += sorted(hooks_dir.glob('*.py')) + sorted(hooks_dir.glob('*.sh'))
    return found


def _is_called_by(text: str, name: str) -> bool:
    is_py = name.endswith('.py')
    stem = name[:-3] if is_py else name
    if name not in text and (not is_py or stem not in text):
        return False
    escaped = re.escape(name)
    if re.search(_TOOL_TOKEN_TEMPLATE.format(name=escaped), text):
        return True
    if re.search(_PATH_DIVISION_TEMPLATE.format(name=escaped), text):
        return True
    if is_py:
        if re.search(rf'^\s*(?:import {re.escape(stem)}\b|from {re.escape(stem)} import\b)', text, re.MULTILINE):
            return True
    return False


def find_callerless(repo_root: Path | None = None, *, core_root: Path | None = None) -> list[str]:
    """Every `tools/` script with zero real caller, *before* exemptions."""
    repo_root, core_root = _roots(repo_root, core_root)
    sources = _caller_sources(repo_root, core_root)
    stripped = {src: _strip_prose(src, src.read_text(encoding='utf-8', errors='replace'))
                for src in sources}
    offenders = []
    for tool in _all_tools(core_root):
        called = any(
            _is_called_by(text, tool.name)
            for src, text in stripped.items()
            if src != tool
        )
        if not called:
            offenders.append(tool.name)
    return sorted(offenders)


def scan(repo_root: Path | None = None, *, core_root: Path | None = None) -> list[str]:
    """`find_callerless()` minus the named exemptions above."""
    repo_root, core_root = _roots(repo_root, core_root)
    return [name for name in find_callerless(repo_root, core_root=core_root) if name not in EXEMPT]


def main() -> int:
    offenders = scan()
    for name in offenders:
        print(f'tools/{name}: no real caller found (not a hook, Makefile target, '
              f'another tool, or a test -- comments, docstrings, and MANIFEST do not count)')
    print(f'callerless: {len(offenders)} (named exemptions: {len(EXEMPT)})')
    return 1 if offenders else 0


if __name__ == '__main__':
    sys.exit(main())
