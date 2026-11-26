#!/usr/bin/env python3
#: role: internal
"""Compare each tool's own `#: usage:` header against what CLAUDE.md says.

`session-workflow/issues/138`: a consumer's `CLAUDE.md` is the one file
`install.sh` never touches, and it is the one file Claude Code auto-loads --
so the daily-command table a consumer pastes into it forks the day it lands
and nothing brings the two back together. `docs/agents/tools.md` stays
correct because deployment overwrites it every time; `CLAUDE.md` does not,
and it is the copy that actually gets read.

The Decision (2026-08-19) picked two halves of the fix, both landing on a
path deployment *does* overwrite:

* each already-documented tool grows one `#: usage:` line in its own
  source, so the canonical form cannot drift from the tool the way a
  separate registry would -- that drift is the exact disease this ticket
  describes (option 1 in the ticket, an independent registry, was rejected
  for exactly this reason).
* this scanner reads that header, straight out of the tool, and checks
  whether the exact string is present anywhere in `CLAUDE.md`. No
  registry file sits between the two, so there is nothing here that can go
  stale on its own.

Two independent findings, both purely mechanical:

* the tool is not mentioned in `CLAUDE.md` at all ("installed but the
  rulebook never introduced it" -- `roster.py`/`telegram_watch.sh` in the
  ticket's motivating `poopgame` measurement).
* the tool is mentioned, but not in the exact form its own header
  declares (`tools/check_queue.py` missing `[--fix]` is the incident that
  opened this ticket -- the rulebook's copy of a tool's own usage line had
  gone stale relative to the tool).

The bar is "the canonical form is present somewhere in CLAUDE.md", not
"every mention of this tool matches it": `CLAUDE.md` legitimately shows a
few tools (`push_one.sh`, `new_issue.sh`) more than once, in different
abbreviated forms, and that is a documentation choice, not the drift this
ticket is about. Requiring every mention to agree would make this
scanner red on lines nobody asked it to referee.

Scope is deliberately narrow: only tools that already carry a `#: usage:`
header are compared. Adding that header to every file under `tools/`
(including the hooks nothing ever invokes directly, per
`docs/agents/tools.md`'s own "被上面那些呼叫...單獨執行沒有意義" list) is
explicitly out of scope for this ticket -- see its "明確不要做的" section.
For the same reason this file carries no `#: usage:` header of its own: it
did not exist before this ticket, so it was never "already named by the
rulebook", and giving itself a header would make this scan flag itself on
a clean tree the moment it ships.

When CLAUDE.md links to `docs/agents/tools.md` and that index exists in
core_root, the index supplies tool coverage instead. Abbreviated mentions
in CLAUDE.md are allowed; lines containing a tool name and `<` or `[` still
require the canonical usage somewhere in CLAUDE.md (issues/585).

Read-only: it never edits `CLAUDE.md`. That file is the consumer's, the
same stance `install.sh` already takes (`CLAUDE.md`'s own printed refusal
to merge prose into it).

Exit 0 when every headered tool's usage string is present in CLAUDE.md,
1 when at least one is not (each is named on its own line), 3 when
CLAUDE.md itself cannot be read.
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


#: `#: usage: <form>` -- the `#:` prefix (not a bare `#`) is deliberate, so
#: an ordinary comment that happens to contain the word "usage" is never
#: mistaken for the declaration. One tool, one line; a second line would be
#: ambiguous about which form is canonical, so only the first hit counts.
_USAGE_RE = re.compile(r'^#:\s*usage:\s*(\S.*?)\s*$', re.MULTILINE)


def tool_usages(repo_root: Path | None = None, *, core_root: Path | None = None) -> dict[str, str]:
    """`{'tools/<name>': '<usage string>'}` for every tool that declares one.

    Scope is exactly what the tools themselves carry -- there is no
    separate list to fall out of sync with them. Only `tools/*.py` and
    `tools/*.sh` are read; a tool's own file never counts as evidence about
    another tool's usage.
    """
    repo_root, core_root = _roots(repo_root, core_root)
    tools_dir = core_root / 'tools'
    if not tools_dir.is_dir():
        return {}
    out: dict[str, str] = {}
    for path in sorted(tools_dir.glob('*.py')) + sorted(tools_dir.glob('*.sh')):
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        m = _USAGE_RE.search(text)
        if m:
            out[f'tools/{path.name}'] = m.group(1)
    return out


def find_drift(repo_root: Path | None = None, *, core_root: Path | None = None) -> list[str]:
    """Find missing index entries or stale canonical usages in CLAUDE.md.

    Read-only, and the comparison is intentionally literal: is this exact
    string a substring of CLAUDE.md's text. Not normalised, not matched
    per-flag -- the motivating bug was a canonical form that had simply
    gone missing, and "present somewhere" is the weakest check that still
    catches that.

    Returns `[]` when `CLAUDE.md` cannot be read; `main()` is the one that
    turns that into exit 3, so a caller that wants "no findings" and "could
    not check" told apart should check `(repo_root / 'CLAUDE.md').is_file()`
    itself first.
    """
    repo_root, core_root = _roots(repo_root, core_root)
    claude_md = repo_root / 'CLAUDE.md'
    try:
        text = claude_md.read_text(encoding='utf-8')
    except OSError:
        return []
    index_path = core_root / 'docs' / 'agents' / 'tools.md'
    index_mode = 'docs/agents/tools.md' in text and index_path.is_file()
    index_text = index_path.read_text(encoding='utf-8') if index_mode else ''
    lines = text.splitlines()
    out: list[str] = []
    for name, usage in sorted(tool_usages(repo_root, core_root=core_root).items()):
        if index_mode:
            basename = Path(name).name
            if basename not in index_text:
                out.append(f'{name}: 已安裝但工具索引從沒提過（用法：{usage}）')
            has_usage_line = any(
                (name in line or basename in line) and ('<' in line or '[' in line)
                for line in lines
            )
            if has_usage_line and usage not in text:
                out.append(f'{name}: 規則書提到它，但沒有這個確切用法：{usage}')
            continue
        if usage in text:
            continue
        if name in text:
            out.append(f'{name}: 規則書提到它，但沒有這個確切用法：{usage}')
        else:
            out.append(f'{name}: 已安裝但規則書從沒提過（用法：{usage}）')
    return out


def main() -> int:
    claude_md = REPO_ROOT / 'CLAUDE.md'
    if not claude_md.is_file():
        print(f'答不出來：{claude_md} 不存在。', file=sys.stderr)
        return 3
    drift = find_drift()
    for line in drift:
        print(line)
    return 1 if drift else 0


if __name__ == '__main__':
    sys.exit(main())
