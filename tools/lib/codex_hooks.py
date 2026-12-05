#!/usr/bin/env python3
#: role: lib
"""Plan and write Codex guard hooks without a shell subprocess."""

import os
from pathlib import Path
import subprocess
from typing import NamedTuple

CODEX_HOOKS_JSON = '{"hooks":{"PreToolUse":[{"matcher":"^Bash$","hooks":[{"type":"command","command":"bash .protocol/tools/hooks/kill_guard.sh","timeout":10},{"type":"command","command":"bash .protocol/tools/hooks/pipeline_guard.sh","timeout":10},{"type":"command","command":"bash .protocol/tools/hooks/push_suite_guard.sh","timeout":10}]}],"Stop":[{"hooks":[{"type":"command","command":"bash .protocol/tools/hooks/codex_stop_dispatch.sh","timeout":15}]}]}}'
HOOKS = ('kill_guard.sh', 'pipeline_guard.sh', 'push_suite_guard.sh', 'codex_stop_dispatch.sh')


class HooksPlan(NamedTuple):
    write_hooks: bool
    append_exclude: bool
    stderr: tuple[str, ...]
    exit_code: int


def plan_codex_hooks(*, tracked: bool, tracked_text: str | None,
                     exclude_text: str | None, push: bool) -> HooksPlan:
    """Return actions and stderr templates; the IO layer supplies {file}."""
    prefix = '[push]' if push else '[decider-turn]'
    messages = []
    if tracked:
        missing_stop = False
        for hook in HOOKS:
            if hook not in (tracked_text or ''):
                if hook == 'codex_stop_dispatch.sh':
                    messages.append(f'{prefix} codex 閘門：{{file}} 缺少 {hook}，拒絕啟動 agent\n')
                    missing_stop = True
                else:
                    messages.append(f'{prefix} codex 閘門警告：{{file}} 缺少 {hook}\n')
        if missing_stop:
            return HooksPlan(False, False, tuple(messages), 2)
        messages.append(f'{prefix} codex 閘門：使用消費者追蹤的 hooks.json：{{file}}\n')
        return HooksPlan(False, False, tuple(messages), 0)
    stop_gate = 'push_stop_gate.sh' if push else 'stop_gate.sh'
    messages.append(f'{prefix} codex 閘門：已寫入 {{file}}（PreToolUse: kill_guard.sh, pipeline_guard.sh, push_suite_guard.sh；Stop: codex_stop_dispatch.sh → {stop_gate}）\n')
    return HooksPlan(True, '.codex/hooks.json' not in (exclude_text or '').split('\n'),
                     tuple(messages), 0)


def _read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode('utf-8', errors='surrogateescape')
    except OSError:
        return None


def write_codex_hooks_json(repo: Path, *, push: bool) -> int:
    """Apply the plan using direct git, mv directory semantics, and inherited stderr fd."""
    file = repo / '.codex/hooks.json'
    tracked = subprocess.run(['git', '-C', str(repo), 'ls-files', '--error-unmatch',
                              '.codex/hooks.json'], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL).returncode == 0
    exclude = None
    if not tracked:
        result = subprocess.run(['git', '-C', str(repo), 'rev-parse', '--git-path', 'info/exclude'],
                                capture_output=True, text=True)
        exclude_path = result.stdout.rstrip('\n')
        if exclude_path:
            exclude = Path(exclude_path)
            if not exclude.is_absolute():
                exclude = repo / exclude
    plan = plan_codex_hooks(tracked=tracked, tracked_text=_read(file) if tracked else None,
                            exclude_text=_read(exclude) if exclude else None, push=push)
    if plan.write_hooks:
        tmp = file.with_name(f'{file.name}.tmp.{os.getpid()}')
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes((CODEX_HOOKS_JSON + '\n').encode())
            tmp.replace(file / tmp.name if file.is_dir() else file)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            prefix = '[push]' if push else '[decider-turn]'
            os.write(2, f'{prefix} codex 閘門：無法寫入 {file}，這一棒沒有閘門\n'.encode())
            return 1
        if plan.append_exclude and exclude is not None:
            try:
                exclude.parent.mkdir(parents=True, exist_ok=True)
                with exclude.open('ab') as handle:
                    handle.write(b'.codex/hooks.json\n')
            except OSError:
                pass
    for message in plan.stderr:
        os.write(2, message.format(file=file).encode())
    return plan.exit_code
