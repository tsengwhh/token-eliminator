#!/usr/bin/env python3
#: role: lib, internal
"""Print the test files worth running beyond what a leg named itself, one per
line, sorted and de-duplicated (`session-workflow/issues/278`).

Three rules, all plain text matching -- no import graph, no coverage:

1. **File name.** Every file changed in `base...head` outside `tests/` and
   `.scratch/` contributes its stem for code files (`.py`, `.sh`, no suffix),
   matched as a whole word. Other files contribute their full name, matched
   literally with no adjacent word character, dot, or hyphen. Any
   `tests/test_*.py` with a matching mention is related.
2. **Added file.** An *added* file also pulls in the inventory-style tests that
   scan a whole directory -- they name no module, so rule 1 cannot see them.
   The lists below are literal on purpose: adding an entry is a new ruling.
3. **Changed file.** An *added or modified* file pulls in directory guards
   listed in `CHANGED_FILE_TESTS`. Deleted files do not trigger this rule.
   As with rule 2, adding an entry is a new ruling.

Three dots: only what `head` changed since it forked from `base`.
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import subprocess
import sys
from pathlib import Path

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from protocol_config import configured  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default

# Code files keep whole-word stem matching (session-workflow/issues/418).
CODE_SUFFIXES = ('.py', '.sh', '')

#: Inventory tests, by the directory a new file landed in. Bare file names under
#: `TESTS_DIR`, joined and checked with `.is_file()` at use: `tests/` is never
#: shipped, so a consumer without them simply gets none (`issues/139`).
#: `issues/278`'s own trunk red added the last three: a new tool with a config
#: key and a `.venv` call turned exactly those red.
TESTS_DIR = 'tests'
ADDED_FILE_TESTS: dict[str, tuple[str, ...]] = {
    'tools/': (
        'test_dead_tool_scan.py',
        'test_documented_tools_can_actually_be_run.py',
        'test_every_tool_declares_its_role.py',
        'test_manifest_scan.py',
        'test_rulebook_drift.py',
        'test_unshippable_literal_scan.py',
        'test_protocol_keys_are_documented.py',
        'test_session_brief_flags_rulebook_drift.py',
        'test_venv_python_fallback.py',
    ),
    'docs/agents/': ('test_docs_agents_heading_counts.py',),  # mount-literal
}

CHANGED_FILE_TESTS: dict[str, tuple[str, ...]] = {
    'docs/agents/': ('test_protocol_mount_paths.py',),
}


def changed(base: str, head: str, root: Path = ROOT) -> list[tuple[str, str]]:
    out = subprocess.run(
        ['git', '-c', 'core.quotepath=off', '-C', str(root), 'diff',
         '--name-status', '--no-renames', f'{base}...{head}'],
        capture_output=True, text=True, check=True,
    ).stdout
    rows = []
    for line in out.splitlines():
        status, _, path = line.partition('\t')
        if path:
            rows.append((status, path))
    return rows


def related(base: str, head: str, root: Path = ROOT) -> list[str]:
    return related_changes(changed(base, head, root), root)


def related_changes(rows: list[tuple[str, str]], root: Path = ROOT) -> list[str]:
    """Apply the same rules to explicit (git status, repo-relative path) rows."""
    tests = sorted((root / 'tests').glob('test_*.py'))
    texts: dict[Path, str] = {}
    found: set[str] = set()
    for status, path in rows:
        if path.startswith(('tests/', '.scratch/')):
            continue
        file = Path(path)
        name = file.stem if file.suffix in CODE_SUFFIXES else file.name
        if name:
            if file.suffix in CODE_SUFFIXES:
                pattern = re.compile(r'\b' + re.escape(name) + r'\b')
            else:
                pattern = re.compile(r'(?<![\w.-])' + re.escape(name) + r'(?![\w.-])')
            for test in tests:
                if test not in texts:
                    texts[test] = test.read_text(encoding='utf-8', errors='replace')
                if pattern.search(texts[test]):
                    found.add(f'tests/{test.name}')
        if status == 'A':
            for prefix, names in ADDED_FILE_TESTS.items():
                if path.startswith(prefix):
                    found.update(f'{TESTS_DIR}/{n}' for n in names if (root / TESTS_DIR / n).is_file())
        if status in ('A', 'M'):
            for prefix, names in CHANGED_FILE_TESTS.items():
                if path.startswith(prefix):
                    found.update(f'{TESTS_DIR}/{n}' for n in names if (root / TESTS_DIR / n).is_file())
    return sorted(found)


def main(argv: list[str]) -> int:
    if argv == ['--enabled']:
        # `integrate.sh` asks this instead of reading the key itself: a shell
        # `get` cannot tell an unset boolean from false.
        return 0 if configured('premerge_related_tests', True) is not False else 1
    if len(argv) != 2:
        print('usage: related_tests.py <base> <head>', file=sys.stderr)
        return 2
    for name in related(argv[0], argv[1]):
        print(name)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
