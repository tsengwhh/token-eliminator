#!/usr/bin/env python3
#: role: hook, lib
"""Refuse a Bash pipeline that eats the exit code which was the answer."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import json
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from protocol_config import configured  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default
from rule_hit import record  # noqa: E402

LOG_PATH = Path('/tmp/claude-pipeline-guard.log')

RECEIVERS = frozenset({
    'tail', 'head', 'grep', 'egrep', 'fgrep', 'sed', 'awk', 'wc', 'cut', 'less',
})

EXIT_CODE_COMMANDS = configured('exit_code_commands', {
    'make': ['verify', 'test-backend'],
    'git': ['merge'],
    'npm': ['test'],
    'bare': ['pytest'],
    'scripts': ['needs_reverify.sh', 'close_ticket.sh', 'push_one.sh'],
})

_RESERVED_KEYS = ('bare', 'scripts')

PREFILTER_WORDS = configured('verify_prefilter_words', (
    'verify', 'test-backend', 'merge', 'pytest', 'npm',
    'needs_reverify', 'close_ticket', 'push_one',
))

_FILE_REDIRECT = re.compile(r'(?<![0-9&])>>?\s*(?![&|])\S')

_ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')

_PREFIX_COMMANDS = frozenset({'env', 'time', 'nice', 'stdbuf', 'timeout', 'command', 'ionice'})

_DURATION = re.compile(r'^\d+(\.\d+)?[smhd]?$')

_STATEMENT_BREAKS = (';', '&&', '||', '\n')


@dataclass(frozen=True)
class Decision:
    rule: str
    permission: str
    reason: str


def _split_top_level(text: str, breaks: tuple[str, ...]) -> list[str]:
    """Split on `breaks` that are outside quotes. Quoted text stays opaque."""
    parts: list[str] = []
    current: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            current.append(char)
            if char == '\\' and quote == '"' and index + 1 < len(text):
                current.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in '"\'':
            quote = char
            current.append(char)
            index += 1
            continue
        if char == '\\' and index + 1 < len(text):
            current.append(char)
            current.append(text[index + 1])
            index += 2
            continue
        for token in breaks:
            if text.startswith(token, index):
                parts.append(''.join(current))
                current = []
                index += len(token)
                break
        else:
            current.append(char)
            index += 1
            continue
    parts.append(''.join(current))
    return parts


def _statements(command: str) -> list[str]:
    return _split_top_level(command, _STATEMENT_BREAKS)


def _pipe_segments(statement: str) -> list[str]:
    """Split a statement on `|`, having already removed `||` at statement level."""
    return _split_top_level(statement, ('|',))


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _strip_prefixes(tokens: list[str]) -> list[str]:
    """Drop leading assignments and command wrappers, keeping what they carry."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if _ASSIGNMENT.match(token):
            index += 1
            continue
        if Path(token).name in _PREFIX_COMMANDS:
            index += 1
            while index < len(tokens) and (
                tokens[index].startswith('-')
                or _DURATION.match(tokens[index])
                or _ASSIGNMENT.match(tokens[index])
            ):
                index += 1
            continue
        break
    return tokens[index:]


def _entry(key: str) -> tuple[str, ...]:
    value = EXIT_CODE_COMMANDS.get(key, ())
    return tuple(value) if isinstance(value, (list, tuple)) else ()


def _subcommands_of(head: str) -> tuple[str, ...]:
    """The subcommands configured under a command name, `()` for a reserved key."""
    if head in _RESERVED_KEYS:
        return ()
    return _entry(head)


def protected_label(segment: str) -> str | None:
    """What this segment is, if its exit code is the answer. Position matters."""
    tokens = _strip_prefixes(_tokens(segment))
    if not tokens:
        return None
    names = [Path(token).name for token in tokens]
    head, rest = names[0], names[1:]

    for subcommand in _subcommands_of(head):
        if subcommand in rest:
            return f'{head} {subcommand}'

    bare = _entry('bare')
    if head in bare:
        return head
    if '-m' in tokens:
        after = tokens[tokens.index('-m') + 1:]
        if after and Path(after[0]).name in bare:
            return Path(after[0]).name
    if head in _entry('scripts'):
        return head
    return None


def _receiver(segment: str) -> str | None:
    tokens = _tokens(segment)
    if not tokens:
        return None
    name = Path(tokens[0]).name
    return name if name in RECEIVERS else None


def _keeps_the_answer(command: str) -> bool:
    """The three forms `CLAUDE.md` prescribes, any of which makes this fine."""
    return 'PIPESTATUS' in command or 'pipefail' in command


def find_eaten_exit_code(command: str) -> tuple[str, str, str] | None:
    """`(protected, receiver, statement)` for the first pipeline that eats one."""
    if _keeps_the_answer(command):
        return None
    for statement in _statements(command):
        segments = _pipe_segments(statement)
        if len(segments) < 2:
            continue
        for index, segment in enumerate(segments[:-1]):
            label = protected_label(segment)
            if label is None:
                continue
            if _FILE_REDIRECT.search(segment):
                continue
            for downstream in segments[index + 1:]:
                receiver = _receiver(downstream)
                if receiver:
                    return label, receiver, statement.strip()
    return None


_REASON = """{label} 的 exit code 被 {receiver} 吃掉了——pipeline 的 exit code 是**最後一段**的，
所以這條指令回報的是 {receiver} 成功了，不是 {label} 成功了（`session-workflow/issues/80`）。

改成先落檔再看：
  {label} > /tmp/out.log 2>&1; echo "exit=$?"; {receiver} /tmp/out.log
或留住 pipeline 而把答案取回來：
  {statement}; echo "exit=${{PIPESTATUS[0]}}"

這兩種都是 `CLAUDE.md` 那一節教的寫法，而它們不會被這個閘門擋。
擋不到的形狀（巢狀 shell、展開後才出現的管線、不在清單上的指令）見
`.protocol/tools/hooks/pipeline_guard.py` 的 docstring：**清單是列舉的，散文仍然是主要防線。**"""


def evaluate(command: str) -> Decision | None:
    found = find_eaten_exit_code(command)
    if found is None:
        return None
    label, receiver, statement = found
    return Decision(
        rule='pipeline-eats-exit-code',
        permission='deny',
        reason=_REASON.format(label=label, receiver=receiver, statement=statement),
    )


def _log(line: str) -> None:
    try:
        with LOG_PATH.open('a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except OSError:
        pass


def respond(payload: dict) -> str:
    """The hook's stdout for one payload. `{}` means "nothing to say"."""
    try:
        if payload.get('tool_name') != 'Bash':
            return '{}'
        command = payload['tool_input'].get('command') or ''
        decision = evaluate(command)
        _log(f'{"DENY[" + decision.rule + "]" if decision else "allow"} :: {command}')
        if decision is None:
            return '{}'
        record('pipeline_guard.py', decision.rule)
        return json.dumps(
            {
                'hookSpecificOutput': {
                    'hookEventName': 'PreToolUse',
                    'permissionDecision': decision.permission,
                    'permissionDecisionReason': decision.reason,
                }
            },
            ensure_ascii=False,
        )
    except Exception as error:  # noqa: BLE001
        _log(f'ERROR {error!r} :: {payload!r}')
        return json.dumps(
            {'systemMessage': f'pipeline_guard 失效，已放行本次指令（{error!r}）'},
            ensure_ascii=False,
        )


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
