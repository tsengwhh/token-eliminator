#!/usr/bin/env python3
#: role: lib, internal
"""Print the test files worth running beyond what a leg named itself, one per
line, sorted and de-duplicated (`session-workflow/issues/278`).

Three rules, all plain text matching -- no import graph, no coverage:

1. **File reference.** Every file changed in `base...head` outside `tests/` and
   `.scratch/` is matched against `tests/test_*.py`:
   - `.py` files match Python import statements, full filename mentions
     (`name.py`), or quoted module/path strings (`'stem'`, `'.../stem.py'`),
     avoiding bare English word false positives (`session-workflow/issues/629`).
   - `.sh` files match full filename mentions (`name.sh`) with no adjacent word
     character, dot, or hyphen.
   - Suffixless code files keep whole-word stem matching (`\\b<stem>\\b`).
   - Other files match their full name with no adjacent word character, dot, or
     hyphen.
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
from collections.abc import Iterable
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
    'tools/': (
        'test_protocol_mount_paths.py',
        'test_every_tool_declares_its_role.py',
        'test_protocol_keys_are_documented.py',
        'test_tools_bootstrap.py',
    ),
}


def _patterns_for_file(file: Path) -> tuple[re.Pattern[str], ...]:
    if file.suffix == '.py':
        if not file.stem:
            return ()
        stem_esc = re.escape(file.stem)
        return (
            re.compile(r'\b(?:from|import)\s+(?:[\w.]+\.)?' + stem_esc + r'\b'),
            re.compile(r'(?<![\w.-])' + re.escape(file.name) + r'(?![\w.-])'),
            re.compile(r"""['"](?:[\w./-]*/)?""" + stem_esc + r"""(?:\.py)?['"]"""),
        )
    if file.suffix == '':
        if not file.stem:
            return ()
        return (re.compile(r'\b' + re.escape(file.stem) + r'\b'),)
    if not file.name:
        return ()
    return (re.compile(r'(?<![\w.-])' + re.escape(file.name) + r'(?![\w.-])'),)


def _directory_guards(rows: list[tuple[str, str]], root: Path) -> set[str]:
    guards: set[str] = set()
    for status, path in rows:
        if path.startswith(('tests/', '.scratch/')):
            continue
        if status == 'A':
            for prefix, names in ADDED_FILE_TESTS.items():
                if path.startswith(prefix):
                    guards.update(f'{TESTS_DIR}/{n}' for n in names if (root / TESTS_DIR / n).is_file())
        if status in ('A', 'M'):
            for prefix, names in CHANGED_FILE_TESTS.items():
                if path.startswith(prefix):
                    guards.update(f'{TESTS_DIR}/{n}' for n in names if (root / TESTS_DIR / n).is_file())
    return guards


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
        patterns = _patterns_for_file(Path(path))
        if patterns:
            for test in tests:
                if test not in texts:
                    texts[test] = test.read_text(encoding='utf-8', errors='replace')
                if any(p.search(texts[test]) for p in patterns):
                    found.add(f'tests/{test.name}')
    found.update(_directory_guards(rows, root))
    return sorted(found)


def rank_related(
    rows: list[tuple[str, str]],
    related_files: Iterable[str],
    root: Path = ROOT,
) -> list[str]:
    """Deterministically rank related tests into three tiers (lexicographical within tier):
    1. Direct match: test filename stem contains a changed code file's stem.
    2. Directory guards: matched via ADDED_FILE_TESTS or CHANGED_FILE_TESTS.
    3. Remaining reference matches.
    """
    code_stems = {
        Path(path).stem
        for _, path in rows
        if not path.startswith(('tests/', '.scratch/'))
        and Path(path).suffix in CODE_SUFFIXES
        and Path(path).stem
    }
    guards = _directory_guards(rows, root)

    def _tier(test_path: str) -> int:
        stem = Path(test_path).stem
        if any(code_stem in stem for code_stem in code_stems):
            return 1
        if test_path in guards:
            return 2
        return 3

    return sorted(set(related_files), key=lambda t: (_tier(t), t))


def main(argv: list[str]) -> int:
    if argv == ['--enabled']:
        # `integrate.sh` asks this instead of reading the key itself: a shell
        # `get` cannot tell an unset boolean from false.
        return 0 if configured('premerge_related_tests', True) is not False else 1
    if len(argv) == 3 and argv[0] == '--ranked':
        rows = changed(argv[1], argv[2])
        for name in rank_related(rows, related_changes(rows)):
            print(name)
        return 0
    if len(argv) != 2:
        print('usage: related_tests.py [--ranked] <base> <head>', file=sys.stderr)
        return 2
    for name in related(argv[0], argv[1]):
        print(name)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
