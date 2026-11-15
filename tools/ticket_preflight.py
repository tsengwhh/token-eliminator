#!/usr/bin/env python3
#: usage: ./.protocol/tools/ticket_preflight.py <票檔>
#: role: cli
"""List the guards a ticket's declared changes will meet (issues/298).

Read-only and manual: paths in Touches are relative to this tool's repo,
with existing paths treated as modifications and absent paths as additions.
Related tests use the integration selector's literal matching rules. This
predicts which files run, not which assertions a change might break.

New tools need their #: usage: string in CLAUDE.md and an entry in the tools
index. A filename mentioned in any '明確不要做的' section conflicts with that
requirement; this is a literal check, not an interpretation of the prose.
Exit 1 for conflicts, 0 otherwise, 2 for invalid invocation or unreadable input.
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

from related_tests import related_changes
from touches import declared

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()


def preflight(ticket: Path, root: Path = ROOT) -> int:
    text = ticket.read_text(encoding='utf-8')
    paths = declared(root, str(ticket))
    rows = [('M' if (root / path).exists() else 'A', path) for path in paths]
    tests = [name for name in related_changes(rows, root) if name not in paths]
    new_tools = [path for status, path in rows if status == 'A'
                 and Path(path).parent == Path('tools')
                 and Path(path).suffix in ('.py', '.sh')]
    exclusions = '\n'.join(
        section for section in re.split(r'^##\s+', text, flags=re.MULTILINE)[1:]
        if section.splitlines()[0].strip() == '明確不要做的'
    )
    conflicts = [name for name in ('CLAUDE.md', 'docs/agents/tools.md')  # mount-literal
                 if new_tools and name in exclusions]

    print('合併前會跑的相關測試')
    print('\n'.join(tests) if tests else '（無）')
    print('\n新工具要登記用法')
    for path in new_tools:
        print(f'{path}：CLAUDE.md 要有它的 #: usage: 字串（rulebook_drift.py）；'
              '.protocol/docs/agents/tools.md 要登記。')
    if not new_tools:
        print('（無）')
    print('\n與「明確不要做的」衝突')
    for name in conflicts:
        print(f'衝突：{name}')
    if not conflicts:
        print('（無）')
    return 1 if conflicts else 0


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print('usage: ./.protocol/tools/ticket_preflight.py <票檔>', file=sys.stderr)
        return 2
    try:
        return preflight(Path(argv[0]).resolve())
    except (OSError, UnicodeError) as exc:
        print(f'無法讀取票檔：{exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
