#!/usr/bin/env python3
#: role: hook, lib
"""Deny a remote-chat turn's writes outside `.scratch/` and `docs/`, and the
commands that would land or dispatch from inside the turn (`issues/488`).

Only called by `remote_guard.sh` when `SESSION_ROLE=remote`. Paths resolve against
the toplevel of the hook's cwd (the remote-chat worktree), not the main tree.
Bash matching is a substring list, not a parser: a nested shell or an expanded
command is not seen; `land.sh` still refuses out-of-whitelist paths at landing.
Fails open on any parse error.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ALLOWED_DIRS = ('.scratch', 'docs')
WRITE_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit'}
BASH_DENIED = (
    'push_one.sh', 'integrate.sh', 'close_ticket.sh', 'close_reproduced.py',
    'seize.sh', 'land.sh',
)
REMOTE_ALLOWED_SERVICES = frozenset({
    'push_driver', 'trunk_verify', 'decider_loop', 'import_issues', 'board_serve', 'board_hub',
})
_SHELL_CHAIN_TOKENS = (';', '&&', '||', '|', '\n', '`', '$(')


def _services_denial(command: str) -> str | None:
    if 'services.sh' not in command:
        return None
    if any(tok in command for tok in _SHELL_CHAIN_TOKENS) and ('start' in command or 'stop' in command):
        return '遠端對話執行 services.sh start/stop 不得包含殼層串接或替換字元'
    try:
        tokens = shlex.split(command)
    except ValueError:
        return '遠端對話執行 services.sh 指令無法解析，拒絕放行'
    idx = next((i for i, tok in enumerate(tokens) if os.path.basename(tok) == 'services.sh'), None)
    if idx is None:
        return None
    args = tokens[idx + 1:]
    action_idx, action = next(((i, a) for i, a in enumerate(args) if not a.startswith('-')), (None, None))
    if action not in ('start', 'stop'):
        return None
    if any(a.startswith('-') for a in args):
        return '遠端對話執行 services.sh start/stop 不得帶旗標（含 --all）'
    targets = args[action_idx + 1:]
    if not targets:
        return '遠端對話執行 services.sh start/stop 必須指定服務名稱，禁止整組啟停'
    disallowed = [t for t in targets if t not in REMOTE_ALLOWED_SERVICES]
    if disallowed:
        return f"遠端對話不允許啟停服務：{', '.join(disallowed)}"
    return None


def _toplevel(cwd: str) -> Path | None:
    try:
        out = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=cwd or None,
                             capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    return Path(out.stdout.strip()).resolve() if out.returncode == 0 and out.stdout.strip() else None


def reason_for(payload: dict) -> str | None:
    tool = payload.get('tool_name', '')
    tin = payload.get('tool_input') or {}
    cwd = payload.get('cwd') or os.getcwd()
    if tool in WRITE_TOOLS:
        target = tin.get('file_path') or tin.get('notebook_path') or ''
        top = _toplevel(cwd)
        if not isinstance(target, str) or not target or top is None:
            return None
        path = Path(target)
        if not path.is_absolute():
            path = Path(cwd) / path
        path = Path(os.path.normpath(path))
        for d in ALLOWED_DIRS:
            root = top / d
            if path == root or root in path.parents:
                return None
        return '遠端對話只能寫 .scratch/ 與 docs/；程式碼變更請開票'
    if tool == 'Bash':
        command = tin.get('command', '')
        if not isinstance(command, str):
            return None
        for word in BASH_DENIED:
            if word in command:
                return f'遠端對話不能自己跑 {word}：落地由 remote_chat 在 turn 結束後做'
        return _services_denial(command)
    return None


def main() -> int:
    try:
        reason = reason_for(json.loads(sys.stdin.read()))
    except Exception:
        return 0
    if reason:
        print(json.dumps({'hookSpecificOutput': {
            'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny',
            'permissionDecisionReason': reason,
        }}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
