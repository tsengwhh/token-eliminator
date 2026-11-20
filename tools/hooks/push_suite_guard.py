#!/usr/bin/env python3
#: role: hook
"""Refuse the whole test suite inside a PUSH leg (`session-workflow/issues/440`).

2026-11-12: 427's implement leg had its ticket's test file green at 20:34:57, then
ran `timeout 600 .venv/bin/python -m pytest -q > log 2>&1` while trunk verification
was loading the machine, hit the timeout at 78%, and idled 400 s with no commit.
About 17 minutes of wall clock plus one extra full suite at peak load. The prose ban
named `make verify` only; `pytest -q` is the same thing and was not named.

Separate hook entry rather than a rule inside `pipeline_guard.py` or `kill_guard.py`:
those files' docstrings are complete arguments about other invariants.

Only a PUSH leg is judged: `CLAUDE_PUSH_RUN` (exported by `push_one.sh` before any
agent starts) must be non-empty, otherwise everything is allowed silently.

A segment is denied when, after dropping leading `VAR=val`, `env`, `nice`,
`timeout <secs>` wrappers, it is
  * `make` with target `verify`, `verify-steps` or `test`;
  * `pytest` / `py.test` / `python* -m pytest` with no test target. A test target
    is a token not starting with `-` that contains `.py` or `::`, or is `tests` or
    starts with `tests/`. Redirections and their target files never count;
  * `integrate.sh`, whose part after `--` is judged by the pytest rule.

Two more shapes of a leg-made wait with no bound (428, 2026-11-12: `until ! pgrep -f
'integrate.sh --post-merge <wt>' …; do sleep 5; done` matched the tool's own outer
`bash -c`, whose cmdline carries the same literal, and idled ~20 minutes):
  * a top-level `until` / `while` statement when the command contains `sleep`
    (wrapped in `timeout N bash -c '…'` it is not top-level, which is the wanted form);
  * `pgrep` / `pkill` with `-f` (also `-af`, `-fl`) whose pattern has no `[`.

WHAT THIS GATE CANNOT SEE (same honesty as `pipeline_guard.py`):
  * a nested shell: `bash -c 'pytest -q'`;
  * a command that exists only after expansion: `$CMD`, `eval "$line"`;
  * a script that runs the whole suite internally;
  * a path that covers all of `tests/` (`pytest tests/`) -- deliberately allowed;
  * a `pgrep -f` pattern that comes from a variable (`pgrep -f "$P"`), a loop that
    lives in a script file, a loop with a `break` condition but no `sleep`.
Scripts and file lists are also bounded by the collected test-file count in
`tests/conftest.py`. This fallback protects only the protocol repo: consumers
do not load that conftest, so their Bash hook remains the only layer.
"""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import json
import os
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline_guard import _pipe_segments, _statements, _strip_prefixes, _tokens  # noqa: E402

PUSH_TEST_FILE_LIMIT = 30

MAKE_SUITE_TARGETS = ('verify', 'verify-steps', 'test')

#: `>`, `>>`, `2>`, `2>&1`, `>file`, `<file`. A bare operator (no target glued on)
#: also consumes the next token, which is its file.
_REDIRECT = re.compile(r'^\d*(>>?|<)(&\d+|&-)?(.*)$')

DENY_REASON = (
    'PUSH 棒不跑全套測試：全套由 trunk_verify.sh 在合併後跑（.protocol/docs/agents/integration.md）。'
    '改跑覆蓋你那段碼的測試檔（票的驗收條件或 ./.protocol/tools/ticket_preflight.py <票檔> 列出的那些），'
    '先 commit，再 .protocol/tools/integrate.sh --post-merge <worktree> -- <那些測試>。'
)


def suite_too_large(test_files: Iterable[str | Path], env: Mapping[str, str]) -> str | None:
    """Bound collected files in a PUSH leg, before pytest deselects items."""
    if not env.get('CLAUDE_PUSH_RUN'):
        return None
    count = len({Path(path) for path in test_files})
    if count > PUSH_TEST_FILE_LIMIT:
        return f'這一次收了 {count} 個測試檔，上限 {PUSH_TEST_FILE_LIMIT}。' + DENY_REASON
    return None


LOOP_REASON = (
    "PUSH 棒的等待迴圈要有上限：包成 timeout <秒數> bash -c '<迴圈>'。"
    '要等 integrate.sh，直接在前景跑它，不要另外輪詢。'
)
PGREP_REASON = (
    'pgrep -f／pkill -f 會比對到這條指令自己的 bash -c（issues/440，428 那一棒空等了 20 分鐘）。'
    "把 pattern 的第一個字元寫成字元類別，例如 '[i]ntegrate.sh …'。"
)

#: Shell keywords that may precede a command inside `until ! pgrep …`.
_LEADING_KEYWORDS = frozenset({'until', 'while', 'if', 'then', 'do', '!'})


def _non_redirect_args(tokens: list[str]) -> list[str]:
    args: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        match = _REDIRECT.match(token)
        if match:
            if not match.group(2) and not match.group(3):
                skip_next = True
            continue
        args.append(token)
    return args


def _is_test_target(token: str) -> bool:
    if token.startswith('-'):
        return False
    return '.py' in token or '::' in token or token == 'tests' or token.startswith('tests/')


def _is_pytest_without_target(tokens: list[str]) -> bool:
    if not tokens:
        return False
    head = Path(tokens[0]).name
    if head in ('pytest', 'py.test'):
        args = tokens[1:]
    elif head.startswith('python') and '-m' in tokens[:-1] and \
            Path(tokens[tokens.index('-m') + 1]).name == 'pytest':
        args = tokens[tokens.index('-m') + 2:]
    else:
        return False
    return not any(_is_test_target(arg) for arg in _non_redirect_args(args))

WORKERS_REASON = (
    'PUSH 棒裡 pytest 的 -n 不可超過 nproc（auto／logical 也不行，數不出上界）。'
    '見 dispatch skill〈壓力重現的負載上限〉（issues/533）。'
)


def _pytest_args(tokens: list[str]) -> list[str] | None:
    if not tokens:
        return None
    head = Path(tokens[0]).name
    if head in ('pytest', 'py.test'):
        return tokens[1:]
    if head.startswith('python') and '-m' in tokens[:-1] and \
            Path(tokens[tokens.index('-m') + 1]).name == 'pytest':
        return tokens[tokens.index('-m') + 2:]
    return None


def _workers_too_many(tokens: list[str]) -> bool:
    """`-n N` / `-nN` / `--numprocesses N|=N` above cpu_count; non-numeric is refused."""
    tokens = _strip_prefixes(tokens)
    if Path(tokens[0]).name.endswith('integrate.sh') if tokens else False:
        tokens = _strip_prefixes(tokens[tokens.index('--') + 1:]) if '--' in tokens else []
    args = _pytest_args(tokens)
    if args is None:
        return False
    limit = os.cpu_count() or 1
    for index, arg in enumerate(args):
        if arg in ('-n', '--numprocesses'):
            value = args[index + 1] if index + 1 < len(args) else ''
        elif arg.startswith('--numprocesses='):
            value = arg.split('=', 1)[1]
        elif re.match(r'^-n\S', arg):
            value = arg[2:]
        else:
            continue
        return not value.isdigit() or int(value) > limit
    return False


def _segment_denied(segment: str) -> bool:
    tokens = _strip_prefixes(_tokens(segment))
    if not tokens:
        return False
    head = Path(tokens[0]).name
    if head == 'make':
        return any(Path(t).name in MAKE_SUITE_TARGETS for t in tokens[1:])
    if head.endswith('integrate.sh'):
        if '--' not in tokens:
            return False
        return _is_pytest_without_target(_strip_prefixes(tokens[tokens.index('--') + 1:]))
    return _is_pytest_without_target(tokens)


def _self_matching_pgrep(tokens: list[str]) -> bool:
    index = 0
    while index < len(tokens) and tokens[index] in _LEADING_KEYWORDS:
        index += 1
    tokens = _strip_prefixes(tokens[index:])
    if not tokens or Path(tokens[0]).name not in ('pgrep', 'pkill'):
        return False
    args = _non_redirect_args(tokens[1:])
    has_f = any(a.startswith('-') and not a.startswith('--') and 'f' in a for a in args)
    patterns = [a for a in args if not a.startswith('-')]
    if not has_f or not patterns:
        return False
    return not any('[' in a for a in patterns)


def _unbounded_loop(command: str) -> bool:
    if 'sleep' not in command:
        return False
    for statement in _statements(command):
        tokens = _tokens(_pipe_segments(statement)[0])
        if tokens and tokens[0] in ('until', 'while'):
            return True
    return False


def evaluate(command: str, env: dict[str, str] | None = None) -> str | None:
    """The deny reason, or None. Only a PUSH leg is ever judged."""
    environment = os.environ if env is None else env
    if not environment.get('CLAUDE_PUSH_RUN'):
        return None
    if _unbounded_loop(command):
        return LOOP_REASON
    for statement in _statements(command):
        for segment in _pipe_segments(statement):
            if _segment_denied(segment):
                return DENY_REASON
            if _workers_too_many(_tokens(segment)):
                return WORKERS_REASON
            if _self_matching_pgrep(_tokens(segment)):
                return PGREP_REASON
    return None


def respond(payload: dict) -> str:
    try:
        if payload.get('tool_name') != 'Bash':
            return '{}'
        reason = evaluate(payload['tool_input'].get('command') or '')
        if reason is None:
            return '{}'
        return json.dumps({'hookSpecificOutput': {
            'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny',
            'permissionDecisionReason': reason,
        }}, ensure_ascii=False)
    except Exception as error:  # noqa: BLE001
        return json.dumps({'systemMessage': f'push_suite_guard 失效，已放行本次指令（{error!r}）'},
                          ensure_ascii=False)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return 0
    out = respond(payload)
    if out != '{}':
        print(out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
