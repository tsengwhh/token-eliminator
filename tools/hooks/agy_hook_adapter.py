#!/usr/bin/env python3
#: role: hook
"""Translate agy's hook payloads to the guards this repo already has (`session-workflow/issues/283`).

agy reads `.agents/hooks.json` from its workspace (no trust step). Its shapes differ from
Claude's, so this adapter sits between: it does not re-implement any rule.

    pre   agy PreToolUse  {"toolCall":{"args":{"CommandLine":...}},"workspacePaths":[...]}
          -> kill_guard.sh, pipeline_guard.sh, push_suite_guard.sh (Claude Bash-hook shape)
          -> {"decision":"allow"|"deny","reason":...}
    stop  agy Stop -> push_stop_gate.sh or stop_gate.sh; its {"decision":"block"} becomes
          {"decision":"continue","reason":...}, anything else {"decision":"stop"}

An adapter failure errs on the side each hook can afford: `pre` denies (a guard that cannot
run must not read as "allowed"), `stop` stops (a leg must always be able to end).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PRE_GUARDS = ('kill_guard.sh', 'pipeline_guard.sh', 'push_suite_guard.sh')


def _run(script: str, payload: dict, cwd: str) -> str:
    result = subprocess.run(['bash', str(TOOLS / script)], input=json.dumps(payload),
                            capture_output=True, text=True, cwd=cwd, timeout=20)
    return result.stdout


def _workspace(payload: dict) -> str:
    paths = payload.get('workspacePaths')
    if isinstance(paths, list) and paths and isinstance(paths[0], str):
        return paths[0]
    return str(TOOLS.parent.parent)


def pre(payload: dict) -> dict:
    command = payload['toolCall']['args']['CommandLine']
    cwd = _workspace(payload)
    claude = {'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': cwd}
    for guard in PRE_GUARDS:
        out = _run(guard, claude, cwd).strip()
        if not out:
            continue
        specific = json.loads(out).get('hookSpecificOutput') or {}
        if specific.get('permissionDecision') == 'deny':
            return {'decision': 'deny', 'reason': specific.get('permissionDecisionReason') or guard}
    return {'decision': 'allow'}


def stop(payload: dict) -> dict:
    if probe := os.environ.get('DECIDER_TURN_PROBE'):
        try:
            Path(probe).touch()
        except OSError:
            pass
    gate = 'push_stop_gate.sh' if os.environ.get('CLAUDE_PUSH_TICKET') else 'stop_gate.sh'
    out = _run(gate, payload, _workspace(payload)).strip()
    verdict = json.loads(out) if out else {}
    if verdict.get('decision') == 'block':
        return {'decision': 'continue', 'reason': verdict.get('reason', '')}
    return {'decision': 'stop'}


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else ''
    try:
        payload = json.loads(sys.stdin.read())
        response = {'pre': pre, 'stop': stop}[mode](payload)
    except Exception as error:  # noqa: BLE001
        response = ({'decision': 'deny', 'reason': f'agy_hook_adapter 失效，保守地擋下（{error!r}）'}
                    if mode == 'pre' else {'decision': 'stop'})
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
