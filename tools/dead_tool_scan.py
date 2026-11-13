#!/usr/bin/env python3
#: role: cli
"""Report every `tools/` script with no real path that ever executes it.

`session-workflow/issues/132`: two named instances, opposite endings.
`usage_report.py` was dead (its own docstring said so) and still shipped to
every consumer because it was on `MANIFEST`. `codex_stop_dispatch.sh` was
correct and simply never registered, so every `--agent codex` leg ran
ungated. Neither was found by a mechanism -- someone read the file while
doing something else, for an unrelated reason, in each case.

A plain filename grep finds neither: both names *were* mentioned somewhere
in the tree. `usage_report.py` was a `MANIFEST` line and a legacy doc;
`codex_stop_dispatch.sh` was a comment in `push_one.sh` before `issues/121`
wired it for real. "Mentioned" and "will be executed" are different
things, and that gap is exactly why both stayed invisible. So this scan
does not grep for the name -- it strips the places prose lives (line
comments, Python docstrings) before it looks, and it does not count
`MANIFEST` at all: that file answers "what ships", not "who calls it".

## What counts as a real caller

Deliberately enumerated, not derived, per the ticket's own instruction that
an exemption/criterion list living only in a ticket gets rewritten short
(`issues/130`):

* a hook registration -- `.claude/settings.json`, `docs/agents/settings-hooks.json`
* a `Makefile` target
* another `tools/` script's own non-comment code (`bash tools/x.sh`,
  `"$PY" tools/x.py`, `import x`, a JSON hook blob it writes to disk)
* something under `tests/` that really references it (subprocess, import,
  or a fixture that copies it into a fake tree) outside a comment or
  docstring

Comment lines (`#...`, matched only when the whole line, left-stripped,
starts with `#` -- this repo's comments are never trailing) and Python
triple-quoted docstrings are stripped before matching, in every source
above. A tool's own file does not count as its own caller.

## What this deliberately does not do

* **It does not fix anything.** "Delete" and "wire it up" are opposite
  actions and choosing between them is a judgement call -- the two
  motivating instances resolved in opposite directions.
* **It does not touch `MANIFEST` vs. `tools/` consistency.** That is a
  different question (does everything shipped exist, does everything that
  exists ship) and answering it is not this scan's job.
* **It does not scan `docs/`.** Naming a tool in prose is what docs are
  for; a doc-only mention is not evidence either way about a code path.

## Known weakness (same shape as `deadref.py`'s own disclosure)

Line-comment stripping only removes a *whole* line that starts with `#`.
A shell heredoc used to hold prose (`push_one.sh`'s `PROMPT_TEMPLATE`, sent
to a PUSH leg as instructions) is not a comment by this rule, so a tool
name mentioned only inside one would be miscounted as a real call. No tool
in this tree currently has that as its *only* hit -- checked by hand -- but
a clean run of this scanner does not prove that can never happen, the same
way a clean `deadref.py` run does not prove every dead reference is gone.

## Reviewer's note (session-workflow/issues/132, review leg): don't extend
## the heredoc weakness by treating every heredoc as prose

The known weakness above only argues one direction: a heredoc holding prose
could hide that a mentioned tool is dead. The other direction is also real
and was checked while reviewing this ticket -- `codex_stop_dispatch.sh`'s
*only* real-caller evidence in this tree (`push_one.sh`'s `CODEX_HOOKS_JSON`,
the exact JSON-blob-written-to-disk case this docstring already counts as a
real caller) sits inside a `<<'EOF'` heredoc. A probe that stripped heredoc
bodies wholesale (treating them all as prose, the way `_strip_prose` treats
`#` lines and docstrings) turned `codex_stop_dispatch.sh` callerless -- i.e.
that "fix" would silently reintroduce this ticket's second motivating
incident. Any future attempt to close the weakness above must tell "a
heredoc holding a JSON/config blob written to disk" apart from "a heredoc
holding prose sent as a prompt" -- it cannot treat heredocs as one category.

Read-only. Exit 0 when nothing outside `EXEMPT` is callerless, 1 otherwise.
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


#: Named, reasoned exemptions -- keyed by exact filename (acceptance
#: criterion 5: an entry must not exempt anything by prefix). Each one is a
#: judgement call about why "no code path calls it" is correct here, not a
#: pattern this scan could have derived on its own.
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

#: A path-shaped mention: `tools/<name>` as a whole path segment. The
#: lookbehind excludes only a preceding word character or `-` (so
#: `nottools/x.sh` cannot match as `tools/x.sh`) and deliberately allows a
#: preceding `/` (so `"$REPO/tools/x.sh"` and `./tools/x.sh` both match --
#: the first version of this excluded `/` too and missed
#: `source "$REPO/tools/lib/main_tree_guard.sh"`, a real, non-comment call).
_TOOL_TOKEN_TEMPLATE = r'(?<![\w-])tools/(?:hooks/)?{name}(?![\w.-])'

#: `Path` division is this suite's idiom for building a tool path
#: (`ROOT / 'tools' / 'needs_reinstall.sh'`, `tests/test_integrate.py`'s
#: `TOOL = ROOT / 'tools' / 'integrate.sh'`) -- 129 hits across `tests/` for
#: this shape. The literal text has no contiguous `tools/<name>` substring
#: (the `/` is a Python operator between two quoted strings, not part of
#: either string), so `_TOOL_TOKEN_TEMPLATE` alone missed both of those
#: tools on the first pass of writing this scanner -- caught by running it
#: against the real tree and checking two callerless hits by hand before
#: trusting them as findings rather than a regex gap.
_PATH_DIVISION_TEMPLATE = r'''['"]tools['"]\s*/\s*['"]{name}['"]'''

#: Python docstrings are this codebase's prose home (long rationale blocks
#: at module/function top). They are string literals, not comments, but
#: they read as documentation the same way `#` lines do, and both motivating
#: incidents were exactly this shape once (a name mentioned in explanatory
#: prose). Stripped globally before line-comment stripping.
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
    escaped = re.escape(name)
    if re.search(_TOOL_TOKEN_TEMPLATE.format(name=escaped), text):
        return True
    if re.search(_PATH_DIVISION_TEMPLATE.format(name=escaped), text):
        return True
    if name.endswith('.py'):
        stem = re.escape(name[:-3])
        if re.search(rf'^\s*(?:import {stem}\b|from {stem} import\b)', text, re.MULTILINE):
            return True
    return False


def find_callerless(repo_root: Path | None = None, *, core_root: Path | None = None) -> list[str]:
    """Every `tools/` script with zero real caller, *before* exemptions.

    Separated from `scan()` so a test can assert the raw finding and the
    exemption filter independently -- otherwise a bug in one hides behind
    the other. `repo_root` defaults to this repo but is a parameter so
    tests can point it at a throwaway fixture tree instead of mutating the
    real one.
    """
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
