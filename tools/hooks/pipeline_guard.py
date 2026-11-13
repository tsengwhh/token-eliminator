#!/usr/bin/env python3
#: role: hook, lib
"""Refuse a Bash pipeline that eats the exit code which was the answer.

`session-workflow/issues/80`. The invariant is already a section heading in
`CLAUDE.md` -- "任何要看 exit code 的指令都中" -- and it has been written twice in
prose while five incidents happened anyway:

    2026-08-02  git add && git merge master && make verify   (no pipeline; see below)
    2026-08-08  git merge --ff-only <b> 2>&1 | tail -2 && git worktree remove …
                -> merge failed, `&&` carried on, an unmerged worktree was deleted
    2026-08-11  make verify 2>&1 | tail -40
                -> the exit code and the 2602-test count, both silent
    2026-08-13  git merge … | tail -1 && make verify
                -> merge conflicted; verify ran on a tree with conflict markers
    2026-08-13  … | head -3 returned 141 instead of 2

The session that hit the last two wrote down why the prose was not enough:
"`CLAUDE.md` 那一節標題就寫著任何要看 exit code 的指令都中，**而我讀過它**" -- and then
replaced remembering the rule with not writing the shape. This file is that,
mechanically.

THE JUDGEMENT IS A CONJUNCTION, and that is the design rather than a detail: a
**named** command whose exit code is the answer, feeding a **named** receiver.
`ls | head`, `git log | head` and `rg foo app/ | head` sail through untouched. A
gate that reddens correct work gets switched off within a day
(`two-clients/issues/08`), and this repo's own task-entry paths prescribe `rg`, so
the first thing a broader predicate would refuse is a documented correct usage.

WHAT THIS GATE CANNOT SEE. Written here for the same reason `kill_guard.py` lists
its own blind spots: believing a gate covers something it does not is worse than
having no gate, and the enumerated list below can always be missing a member.

    * A nested shell: `bash -c "make verify | tail -40"`. The pipeline lives inside
      a quoted string, and reading into quotes is what produced the false positive
      `kill_guard`'s review had to remove.
    * A pipeline that only exists after expansion: `$CMD | tail`, `eval "$line"`.
    * Any command not in `PROTECTED` below -- including a script that itself runs
      `make verify`. `./tools/internal/verify_lock.sh … | tail` is not on the list.
    * The 2026-08-02 shape, which has no pipeline in it at all: its defect was a
      missing `commit`, and `--ff-only` answering `Already up to date` was read as
      success. No pipeline predicate can see that one.

**Those paths are governed by the `CLAUDE.md` sections alone**, which is why this
ticket keeps them and adds a pointer rather than replacing them.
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
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# `issues/94`: a tool copied without its neighbour still has to run. Several
# tests stage a fake repo from a named list of files, and a consumer may vendor
# a subset -- in both cases the honest answer is the behaviour these files had
# before the config file existed, which is exactly what the defaults below are.
# Failing loudly here would instead turn a PreToolUse hook into a no-op, and a
# guard that is off is the one failure this repo has already paid for twice.
try:
    from protocol_config import configured  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default
from rule_hit import record  # noqa: E402

LOG_PATH = Path('/tmp/claude-pipeline-guard.log')

#: Receiving ends whose own exit code replaces the pipeline's. `sort` and `uniq`
#: are deliberately absent: they are usually mid-pipeline, and the shapes that hurt
#: all end in one of these.
RECEIVERS = frozenset({
    'tail', 'head', 'grep', 'egrep', 'fgrep', 'sed', 'awk', 'wc', 'cut', 'less',
})

#: Commands whose exit code is the answer. Two reserved keys -- `bare` (command in
#: head position, e.g. `pytest`) and `scripts` (a script name in head position) --
#: and every other key is a command name whose *subcommand* decides (`make verify`,
#: `git merge`).
#:
#: `issues/142`: deliberately a second key rather than a widening of
#: `verify_prefilter_words`, decided 2026-08-19. Those two answer different
#: questions -- "is this string worth spawning python for" is about presence, and
#: this one is about *position*: `rg pytest tools/ | head` contains `pytest` and has
#: to sail through. One key for both would make `protected_label`'s docstring read
#: as covering something it does not, which is the same argument that keeps this
#: gate a separate hook entry instead of a rule inside `kill_guard.py`.
#:
#: Before this key existed the table below was hard-coded, so a consumer that
#: configured `verify-game`/`godot4` (the example in `protocol-config.md`) got them
#: allowed, lost the cheap prefilter, and paid ~28 ms per piped command for a gate
#: that answered "allow" to every word it had configured.
EXIT_CODE_COMMANDS = configured('exit_code_commands', {
    'make': ['verify', 'test-backend'],
    'git': ['merge'],
    'npm': ['test'],
    'bare': ['pytest'],
    'scripts': ['needs_reverify.sh', 'close_ticket.sh', 'push_one.sh'],
})

#: Keys of `EXIT_CODE_COMMANDS` that are not command names.
_RESERVED_KEYS = ('bare', 'scripts')

#: Substrings the cheap wrapper must keep, or the gate never runs on the command
#: it was written for. `test_the_cheap_prefilter_cannot_drop_what_the_gate_would_catch`
#: reads `pipeline_guard.sh` and asserts every one of these appears in it --
#: `two-clients/issues/06` is the precedent, where an early exit in `kill_guard.sh`
#: would have dropped every `app.db` command before the rule ever ran.
#: Configurable (`issues/94`): the two product-shaped members (`test-backend`,
#: `npm`) are this repo's verify vocabulary, and the Godot install needed
#: `verify-game` and `godot4` instead. A consumer that overrides this also loses
#: the cheap shell prefilter (see `pipeline_guard.sh`), which costs ~28 ms per
#: piped command and keeps the guard correct -- the trade the ticket's red line
#: forbids taking the other way round.
PREFILTER_WORDS = configured('verify_prefilter_words', (
    'verify', 'test-backend', 'merge', 'pytest', 'npm',
    'needs_reverify', 'close_ticket', 'push_one',
))

#: `>` or `>>` aimed at a file, which is exception ③: the output has already been
#: kept, so whatever follows is reading it rather than consuming it. `2>&1` and
#: `>&2` are excluded by the lookarounds -- they move a descriptor, they do not
#: save anything.
_FILE_REDIRECT = re.compile(r'(?<![0-9&])>>?\s*(?![&|])\S')

#: `NAME=value` in front of a command, which is how this repo's own documentation
#: writes half of these: `APP_ENV=test .venv/bin/pytest -q`. Without stripping it,
#: the command word is the assignment and the guard sees nothing -- the most common
#: shape in the repo would have been the one it missed.
_ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')

#: Wrappers whose argument is the real command. `kill_guard.py` hit this same class
#: (`timeout 5 rm app.db` sailed past it until 2026-08-11) and fixed it by judging
#: every segment rather than only the first word; here the equivalent is to walk
#: past the wrapper and ask about what it carries.
_PREFIX_COMMANDS = frozenset({'env', 'time', 'nice', 'stdbuf', 'timeout', 'command', 'ionice'})

#: `timeout 900`, `timeout 1.5s` -- the wrapper's own operand, not a command.
_DURATION = re.compile(r'^\d+(\.\d+)?[smhd]?$')

#: Statement separators, and a bare `&` is deliberately not one of them: it would
#: split `make verify 2>&1 | tail -40` at the `2>&`, leaving `1 | tail -40` and no
#: protected command in sight. Measured, not reasoned -- the three incident tests
#: were green with `&` in this tuple, and green for that reason.
_STATEMENT_BREAKS = (';', '&&', '||', '\n')


@dataclass(frozen=True)
class Decision:
    rule: str
    permission: str
    reason: str


def _split_top_level(text: str, breaks: tuple[str, ...]) -> list[str]:
    """Split on `breaks` that are outside quotes. Quoted text stays opaque.

    Opaque on purpose: reading into quotes is how a guard starts refusing
    `echo 'example: make verify | tail'`, and that class of false positive is
    recorded in `kill_guard.py` as having reached review once already.
    """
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
        # Unbalanced quotes: fall back to whitespace, which over-reads rather than
        # under-reads, and the conjunction still has to hold before anything is
        # refused.
        return segment.split()


def _strip_prefixes(tokens: list[str]) -> list[str]:
    """Drop leading assignments and command wrappers, keeping what they carry.

    Only ever consumed while no real command word has been seen yet, so a `-q`
    belonging to the actual command is never eaten: `make -q verify` keeps `make`.
    """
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
    """The subcommands configured under a command name, `()` for a reserved key.

    Guarding on the reserved names rather than trusting the caller: `head` comes
    from the command line, so a literal `bare | head` would otherwise read the
    reserved entry as if it were a subcommand list.
    """
    if head in _RESERVED_KEYS:
        return ()
    return _entry(head)


def protected_label(segment: str) -> str | None:
    """What this segment is, if its exit code is the answer. Position matters.

    The word alone is not enough, and this is where the one false positive that
    would matter lives: `ps -eo pid,args | grep "[p]ytest"` and `rg pytest tools/`
    both contain `pytest` as an argument, and `CLAUDE.md` prescribes the first of
    them by name.
    """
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
                # Exception ③: it went to a file first, so the answer was kept.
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
        pass  # the log is evidence, not a dependency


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
        # Fails open, and says so: a silent no-op is indistinguishable from a guard
        # that is working, which is the failure this repo keeps paying for.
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
