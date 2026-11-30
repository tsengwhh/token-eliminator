#!/usr/bin/env python3
#: role: lib
"""Append one line when a mechanical check actually stops or warns someone."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import os
import sys
from datetime import datetime
from pathlib import Path
from protocol_roots import repo_root  # noqa: E402

ENV_OVERRIDE = 'RULE_HIT_LOG'

HEADER = (
    '# 有機械後盾的檢查「實際擋下或警告」的那一刻，一行一次。格式：時間\\t工具\\t代號\n'
    '# 由 .protocol/tools/lib/rule_hit.py 寫入，只在觸發時 append，全綠的執行不留下任何一行。\n'
    '# 用途：2026-08-14 的協定規則回看（判準是「哪一條從來沒攔下任何東西」），\n'
    '# 以及 session-workflow/issues/12 的退役判斷（常攔到 = 官方沒在做這件事）。\n'
    '# 合併衝突時**兩邊都留**——這是 append-only 的證據，不是狀態。\n'
)


def _repo_root() -> Path:
    """The main tree, even when called from inside a worktree."""
    here = repo_root()
    dotgit = here / '.git'
    try:
        if dotgit.is_file():
            gitdir = dotgit.read_text().split('gitdir:', 1)[1].strip()
            return Path(gitdir).parent.parent.parent
    except (OSError, IndexError):
        pass
    return here


def log_path() -> Path:
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        return Path(override)
    return _repo_root() / '.scratch' / 'rule-hits.log'


def record(tool: str, code: str) -> None:
    """Append one firing. Never raises."""
    try:
        path = log_path()
        stamp = datetime.now().astimezone().isoformat(timespec='seconds')
        with path.open('a', encoding='utf-8') as handle:
            if path.stat().st_size == 0:
                handle.write(HEADER)
            handle.write(f'{stamp}\t{tool}\t{code}\n')
    except Exception:  # noqa: BLE001 -- see module docstring
        pass


def main() -> int:
    """CLI form for the shell callers: `rule_hit.py <tool> <code>`."""
    if len(sys.argv) != 3:
        return 0
    record(sys.argv[1], sys.argv[2])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
