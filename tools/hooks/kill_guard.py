#!/usr/bin/env python3
#: role: hook
"""Refuse a Bash `kill` whose target is a live Claude session or protected path.
WHAT THIS GATE CANNOT SEE (governed by CLAUDE.md): Python `sqlite3`, nested `bash -c`, prefixed reads (`used to be denied on purpose`, `not a regression`).
Removal is enumerated here, not derived; `rsync --remove-source-files` is deliberately not one of them."""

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
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from protocol_config import configured, configuration_error, has_override  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default
    def configuration_error():  # type: ignore[misc]
        return None
    def has_override(key):  # type: ignore[misc]
        return False
from rule_hit import record  # noqa: E402

SESSION_REGISTRY = Path.home() / '.claude' / 'sessions'
LOG_PATH = Path('/tmp/claude-kill-guard.log')

SEPARATORS = frozenset(
    {';', '&&', '||', '|', '&', '(', ')', '{', '}', 'then', 'do', 'else', 'elif', '!',
     'time', 'sudo', 'nohup', 'exec', 'command', 'xargs', 'env', 'setsid', 'doas'}
)
KILL_WORDS = frozenset({'kill'})
FLAGS_WITH_VALUES = frozenset({'-s', '-n', '-q', '--signal'})

PROTECTED_NAMES = configured('protected_paths', ('app.db',))

DB_COPY_LIKE = frozenset({'cp', 'install', 'rsync', 'ln'})
DB_DESTROY_LIKE = frozenset({'rm', 'shred', 'truncate', 'unlink', 'tee', 'mv'})
DB_DD_TARGET = re.compile(r'\Aof=(?P<target>.+)\Z')
FIND_DESTRUCTIVE_FLAGS = frozenset({'-delete', '-exec', '-execdir', '-ok', '-okdir'})
DB_READ_ONLY_SQL = ('select', 'pragma', 'explain', '.schema', '.tables', '.dump')

PATTERN_TOOLS = frozenset({'pgrep', 'pkill'})
FULL_LINE_FLAG = re.compile(r'\A(?:--full|-[a-z]*f[a-z]*)\Z')


@dataclass(frozen=True)
class Protected:
    """A process this guard will not let a Bash command signal."""

    pid: int
    pgid: int
    label: str


@dataclass(frozen=True)
class Decision:
    permission: str
    reason: str
    rule: str = 'session-kill'


@dataclass
class Scan:
    pids: list[int] = field(default_factory=list)
    groups: list[int] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


def _is_dynamic(token: str) -> bool:
    return '$' in token or '`' in token


_WORD_BREAK = frozenset(' \t\n;&|()<>')

_SHELL_FEED = re.compile(
    r'\|\s*(?:\S*/)?(?:ba|z|k|da)?sh\b'
    r'|\b(?:\S*/)?(?:ba|z|k|da)?sh\s+-s\b'
    r'|\beval\b'
)


def _read_heredoc_delimiter(command: str, index: int) -> tuple[str | None, int]:
    """The word after `<<`, unquoted, and where it ends."""
    if index >= len(command):
        return None, index
    if command[index] in '"\'':
        quote = command[index]
        end = command.find(quote, index + 1)
        if end == -1:
            return None, index
        return command[index + 1:end], end + 1
    start = index
    while index < len(command) and command[index] not in _WORD_BREAK:
        index += 1
    return (command[start:index], index) if index > start else (None, index)


def _strip_heredoc_bodies(command: str) -> str:
    """Drop `<<WORD ... WORD` bodies: they are data the command carries, not command."""
    out: list[str] = []
    index = 0
    length = len(command)
    quote: str | None = None
    while index < length:
        char = command[index]
        if quote is not None:
            out.append(char)
            if char == quote:
                quote = None
            elif char == '\\' and quote == '"' and index + 1 < length:
                index += 1
                out.append(command[index])
            index += 1
            continue
        if char in '"\'':
            quote = char
            out.append(char)
            index += 1
            continue
        if not command.startswith('<<', index) or command.startswith('<<<', index):
            out.append(char)
            index += 1
            continue

        cursor = index + 2
        dash = cursor < length and command[cursor] == '-'
        cursor += 1 if dash else 0
        while cursor < length and command[cursor] in ' \t':
            cursor += 1
        delimiter, cursor = _read_heredoc_delimiter(command, cursor)
        if delimiter is None:
            out.append(char)
            index += 1
            continue

        line_end = command.find('\n', cursor)
        line_end = length if line_end == -1 else line_end
        marker_line = ''.join(out).rpartition('\n')[2] + command[index:line_end]
        out.append(command[index:cursor])
        if _SHELL_FEED.search(marker_line):
            index = cursor
            continue

        out.append(command[cursor:line_end])
        out.append('\n')
        index = _end_of_heredoc(command, line_end, delimiter, dash)
    return ''.join(out)


def _end_of_heredoc(command: str, line_end: int, delimiter: str, dash: bool) -> int:
    """Index just past the terminator line, or the end of the string if unterminated."""
    length = len(command)
    if line_end >= length:
        return length
    cursor = line_end + 1
    while cursor <= length:
        newline = command.find('\n', cursor)
        stop = length if newline == -1 else newline
        line = command[cursor:stop]
        if (line.lstrip('\t') if dash else line) == delimiter:
            return length if newline == -1 else newline + 1
        if newline == -1:
            return length
        cursor = newline + 1
    return length


def _separate_lines(command: str) -> str:
    """An unquoted newline ends a command, so make it one the lexer can see."""
    out: list[str] = []
    index = 0
    length = len(command)
    quote: str | None = None
    while index < length:
        char = command[index]
        if quote is not None:
            out.append(char)
            if char == quote:
                quote = None
            elif char == '\\' and quote == '"' and index + 1 < length:
                index += 1
                out.append(command[index])
            index += 1
            continue
        if char in '"\'':
            quote = char
        elif char == '\\' and index + 1 < length and command[index + 1] == '\n':
            index += 2
            continue
        elif char == '\n':
            out.append(';')
            index += 1
            continue
        out.append(char)
        index += 1
    return ''.join(out)


def _strip_redirections(command: str) -> str:
    """Remove `2>/dev/null`, `1>&2`, `2>>log` and friends before lexing."""
    out: list[str] = []
    index = 0
    length = len(command)
    quote: str | None = None
    while index < length:
        char = command[index]
        if quote is not None:
            out.append(char)
            if char == quote:
                quote = None
            elif char == '\\' and quote == '"' and index + 1 < length:
                index += 1
                out.append(command[index])
            index += 1
            continue
        if char in '"\'':
            quote = char
            out.append(char)
            index += 1
            continue
        if char not in '<>':
            out.append(char)
            index += 1
            continue

        digits = 0
        while digits < len(out) and out[len(out) - 1 - digits].isdigit():
            digits += 1
        before = out[len(out) - 1 - digits] if digits < len(out) else ' '
        if digits and (before in _WORD_BREAK):
            del out[len(out) - digits:]

        index += 1
        if index < length and command[index] == char:
            index += 1
        if index < length and command[index] == '&':
            index += 1
        while index < length and command[index] in ' \t':
            index += 1
        while index < length and command[index] not in _WORD_BREAK:
            index += 1
        out.append(' ')
    return ''.join(out)


def _lex(command: str) -> list[str]:
    """Tokens of `command`, after the three text passes. Raises on bad quoting."""
    text = _separate_lines(_strip_redirections(_strip_heredoc_bodies(command)))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def _invocations(command: str) -> tuple[list[list[str]], list[str]]:
    """Argument lists of each `kill` in command position, plus unparseable text."""
    try:
        tokens = _lex(command)
    except ValueError:
        return [], [command] if 'kill' in command else []

    invocations: list[list[str]] = []
    current: list[str] | None = None
    at_command = True
    for token in tokens:
        if token in SEPARATORS:
            current, at_command = None, True
            continue
        if at_command:
            if '=' in token and token.split('=', 1)[0].isidentifier():
                continue
            at_command = False
            if token.rpartition('/')[2] in KILL_WORDS:
                current = []
                invocations.append(current)
            else:
                current = None
            continue
        if current is not None:
            current.append(token)
    return invocations, []


def _breaks_command(token: str) -> bool:
    """Whether the next token is a command name again."""
    if token in SEPARATORS:
        return True
    return token != '' and token.strip('();&|{}') == ''


def pattern_kill(command: str) -> str | None:
    """The `issues/21` shape: a whole-command-line pattern feeding a kill."""
    try:
        tokens = _lex(command.replace('`', ' ; '))
    except ValueError:
        return None

    kill_seen = False
    pgrep_full_line = False
    name: str | None = None
    at_command = True
    for token in tokens:
        if _breaks_command(token):
            at_command, name = True, None
            continue
        if at_command:
            if '=' in token and token.split('=', 1)[0].isidentifier():
                continue
            at_command = False
            name = token.rpartition('/')[2].strip('$(){}')
            if name in KILL_WORDS:
                kill_seen = True
            continue
        if name in PATTERN_TOOLS and FULL_LINE_FLAG.match(token):
            if name == 'pkill':
                return 'pkill -f'
            pgrep_full_line = True
    return 'pgrep -f -> kill' if pgrep_full_line and kill_seen else None


def scan(command: str) -> Scan:
    """Targets named literally by every `kill` in `command`."""
    invocations, unparseable = _invocations(command)
    result = Scan(unresolved=list(unparseable))
    for args in invocations:
        _read_targets(args, result)
    return result


def _read_targets(args: list[str], out: Scan) -> None:
    after_ddash = False
    signal_seen = False
    index = 0
    while index < len(args):
        token = args[index]
        index += 1
        if token == '--':
            after_ddash = True
            continue
        if _is_dynamic(token):
            out.unresolved.append(token)
            continue
        if token in FLAGS_WITH_VALUES:
            index += 1
            signal_seen = True
            continue
        if token.startswith('-') and len(token) > 1:
            body = token[1:]
            if body.isdigit():
                if not after_ddash and not signal_seen:
                    signal_seen = True
                else:
                    out.groups.append(int(body))
            else:
                signal_seen = True
            continue
        if token.startswith('%'):
            continue
        if token.isdigit():
            out.pids.append(int(token))
            continue
        out.unresolved.append(token)


_PATTERN_KILL_REASON = (
    '這個 kill 用「比對整條命令列」的方式選目標（{form}），已擋下（.protocol/tools/hooks/kill_guard.py）。\n\n'
    '**它會比對到你自己。** 這個 harness 把你剛下的整段指令 eval 進包裝行程的 cmdline，\n'
    '所以 `pgrep -f <pattern>` 裡的 <pattern> 自己就在那條 cmdline 裡，第一個命中的\n'
    '往往是你的 shell，而它的父行程就是這個 session。\n'
    '2026-08-09 實際發生（session-workflow/issues/21）：算出來的是 `kill <自己的shell> <自己的session>`，\n'
    'exit 144，session 僥倖沒死。\n\n'
    '改用這個（`[p]` 就是在避開自我比對，CLAUDE.md 已經這樣寫）：\n'
    '  ps -eo pid,args | grep "[p]attern"\n'
    '  readlink /proc/<pid>/cwd   &&  ps -o lstart= -p <pid>    # 確認是你的，不是別的 session 的\n'
    '  kill <明確的 pid>                                        # 用數字，不要用 pattern\n\n'
    '背景任務請用 TaskStop，不要用 kill。\n'
    '這裡沒有 override 旗標，這是刻意的——想繞過的人就是最需要被擋的人。'
)


def _is_protected_db(token: str) -> bool:
    """Does this operand name `app.db`, however it is spelled?"""
    if _is_dynamic(token):
        return False
    return token.strip('\'"').rpartition('/')[2] in PROTECTED_NAMES


def _db_redirect_targets(command: str) -> list[str]:
    """Return output-redirection targets, ignoring quoted example text."""
    text = _strip_heredoc_bodies(command)
    targets: list[str] = []
    index = 0
    quote: str | None = None
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == '\\' and quote == '"' and index + 1 < len(text):
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in '\'"':
            quote = char
            index += 1
            continue
        if char != '>':
            index += 1
            continue

        index += 1
        if index < len(text) and text[index] == '>':
            index += 1
        if index < len(text) and text[index] == '|':
            index += 1
        if index < len(text) and text[index] == '&':
            index += 1
            continue
        while index < len(text) and text[index] in ' \t':
            index += 1
        start = index
        if index < len(text) and text[index] in '\'"':
            target_quote = text[index]
            index += 1
            while index < len(text):
                if text[index] == '\\' and target_quote == '"' and index + 1 < len(text):
                    index += 2
                    continue
                if text[index] == target_quote:
                    index += 1
                    break
                index += 1
        else:
            while index < len(text) and text[index] not in _WORD_BREAK:
                index += 1
        if index > start:
            targets.append(text[start:index])
    return targets


def _sqlite3_writes(args: list[str]) -> bool:
    """Would this `sqlite3` invocation be able to write?"""
    statements = []
    for arg in args:
        if arg == '-readonly':
            return False
        if arg.startswith('-') or _is_protected_db(arg) or arg.endswith('.db'):
            continue
        statements.append(arg)
    if not statements:
        return True
    return not all(
        statement.strip().lower().startswith(DB_READ_ONLY_SQL) for statement in statements
    )


def _find_destroys(args: list[str]) -> str | None:
    """The `find` flag that would destroy what it matched, or None."""
    for index, arg in enumerate(args):
        if arg not in FIND_DESTRUCTIVE_FLAGS:
            continue
        if arg == '-delete':
            return arg
        run = args[index + 1] if index + 1 < len(args) else ''
        if run.rpartition('/')[2] in DB_DESTROY_LIKE:
            return f'{arg} {run}'
    return None


def _readings(command: str) -> list[str]:
    """`command`, then every suffix of it that starts at a word outside quotes."""
    text = _strip_heredoc_bodies(command)
    starts: list[int] = []
    index = 0
    quote: str | None = None
    at_word_start = True
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == '\\' and quote == '"' and index + 1 < len(text):
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ' \t\n':
            at_word_start = True
            index += 1
            continue
        if at_word_start and index:
            starts.append(index)
        at_word_start = False
        if char in '\'"':
            quote = char
        index += 1
    return [command] + [text[start:] for start in starts]


def db_write(command: str) -> str | None:
    """The write form any reading of this command uses against `app.db`, or None."""
    for reading in _readings(command):
        hit = _db_write_reading(reading)
        if hit is not None:
            return hit
    return None


def _db_write_reading(command: str) -> str | None:
    """One reading of a command line, judged as if it were the whole thing."""
    for target in _db_redirect_targets(command):
        if _is_protected_db(target):
            return f'重導向寫入 {target}'

    try:
        tokens = _lex(command)
    except ValueError:
        return None

    name: str | None = None
    args: list[str] = []

    def verdict() -> str | None:
        if name is None:
            return None
        base = name.rpartition('/')[2]
        operands = [a for a in args if not a.startswith('-')]
        if base in DB_COPY_LIKE:
            if operands[-1:] and _is_protected_db(operands[-1]):
                return f'{base} 的目標是 {operands[-1]}'
        elif base in DB_DESTROY_LIKE:
            for operand in operands:
                if _is_protected_db(operand):
                    return f'{base} 的目標是 {operand}'
        elif base == 'dd':
            for arg in args:
                found = DB_DD_TARGET.match(arg)
                if found and _is_protected_db(found.group('target')):
                    return f'dd 的 of= 是 {found.group("target")}'
        elif base == 'sqlite3':
            if any(_is_protected_db(a) for a in args) and _sqlite3_writes(args):
                return 'sqlite3 對 app.db 執行了非唯讀語句'
        elif base == 'find':
            flag = _find_destroys(args)
            if flag and any(_is_protected_db(a) for a in args):
                return f'find 帶著 {flag}，而它比對到的名字是 {"／".join(PROTECTED_NAMES)}'
        return None

    at_command = True
    for token in tokens:
        if token in SEPARATORS:
            hit = verdict()
            if hit:
                return hit
            name, args, at_command = None, [], True
            continue
        if at_command:
            if '=' in token and token.split('=', 1)[0].isidentifier():
                continue
            at_command = False
            name, args = token, []
            continue
        args.append(token)
    return verdict()


_DB_WRITE_REASON = configured('protected_paths_reason', (
    '這個指令會寫入 app.db，已擋下（.protocol/tools/hooks/kill_guard.py）：{form}\n\n'
    'app.db 是正式開發資料庫，CLAUDE.md 的 Production DB Hard Guard 禁止在除錯、'
    '手動驗證、臨時腳本裡對它做任何寫入或 schema 操作。\n'
    '要動資料就複製一份：`cp app.db /tmp/app_debug_copy.db`（這個方向沒有被擋），'
    '或用 pytest 的資料庫。唯讀查詢用 `sqlite3.connect("file:<絕對路徑>?mode=ro", uri=True)`。\n'
    '這裡沒有 override 旗標，這是刻意的——真的需要就請使用者在自己的終端機做。'
))
_CONFIGURATION_ERROR = configuration_error()
_CONFIGURATION_WARNING = (
    'protocol 設定檔只覆寫了 protected_paths；'
    '請同時覆寫 protected_paths_reason，否則拒絕理由仍描述別的 repo。'
    if has_override('protected_paths') and not has_override('protected_paths_reason')
    else None
)


_RESTORE_READONLY_STASH = frozenset({'list', 'show'})

_CLEAN_DRY_RUN_FLAGS = frozenset({'-n', '--dry-run'})


def _is_clean_dry_run(rest: list[str]) -> bool:
    """Whether `git clean <rest>` is a preview, not a deletion."""
    saw_dry_run = False
    for token in rest:
        if not token.startswith('-'):
            continue
        if token in _CLEAN_DRY_RUN_FLAGS:
            saw_dry_run = True
            continue
        return False
    return saw_dry_run

_GIT_GLOBAL_VALUE_FLAGS = frozenset({'-c', '--git-dir', '--work-tree', '--namespace'})


def _git_invocation(args: list[str]) -> tuple[str | None, list[str], str | None]:
    """`git`'s own argv split into (subcommand, subcommand's args, `-C` target)."""
    target: str | None = None
    index = 0
    while index < len(args):
        token = args[index]
        if token == '-C':
            target = args[index + 1] if index + 1 < len(args) else target
            index += 2
            continue
        if token.startswith('-C') and len(token) > 2:
            target = token[2:]
            index += 1
            continue
        if token in _GIT_GLOBAL_VALUE_FLAGS:
            index += 2
            continue
        if token.startswith('-'):
            index += 1
            continue
        break
    subcommand = args[index] if index < len(args) else None
    rest = args[index + 1:] if index < len(args) else []
    return subcommand, rest, target


def _restore_form(subcommand: str | None, rest: list[str]) -> str | None:
    """The `git <subcommand>` form CLAUDE.md names as undo-shaped, or None."""
    if subcommand == 'stash':
        first = next((a for a in rest if not a.startswith('-')), None)
        if first in _RESTORE_READONLY_STASH:
            return None
        return 'git stash' if first is None else f'git stash {first}'
    if subcommand == 'checkout':
        return 'git checkout --' if '--' in rest else None
    if subcommand == 'restore':
        return 'git restore'
    if subcommand == 'reset':
        return 'git reset --hard' if '--hard' in rest else None
    if subcommand == 'clean':
        return None if _is_clean_dry_run(rest) else 'git clean'
    return None


def _tree_kind(directory: str | None) -> str | None:
    """`'main'` or `'worktree'` for `directory` (`None` = this process's own cwd)."""
    kwargs = {'cwd': directory} if directory else {}
    try:
        toplevel = subprocess.run(
            ['git', 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, timeout=5, **kwargs,
        ).stdout.strip()
        common_dir = subprocess.run(
            ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            capture_output=True, text=True, timeout=5, **kwargs,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not toplevel or not common_dir:
        return None
    try:
        main_tree = str(Path(common_dir).resolve().parent)
        current = str(Path(toplevel).resolve())
    except OSError:
        return None
    return 'main' if current == main_tree else 'worktree'


_RESTORE_REASON = (
    '這個指令是還原類的 git 操作（{form}），目標是主樹，已擋下（.protocol/tools/hooks/kill_guard.py）。\n\n'
    'CLAUDE.md〈我在哪一棵樹〉：`git stash`、`git checkout --`、`cp` 都分不出'
    '「你想丟的」與「你不想丟的」。2026-08-22 有 review 棒解合併衝突時誤在主樹跑了'
    '`git stash` 與 `git checkout <sha> -- .`（session-workflow/issues/158）——'
    '那次沒有損失，是因為那個 sha 剛好是 HEAD，運氣不是設計。\n\n'
    '要在主樹暫時放一份別的版本進來量測，用一個新檔名，量完 rm，全程不碰 git；\n'
    '真的要做 git 還原，去 worktree 做（`git -C <worktree的絕對路徑> ...`）。\n\n'
    '這裡沒有 override 旗標，這是刻意的——想繞過的人就是最需要被擋的人。\n'
    '判準是列舉的（git stash／checkout -- ／restore／reset --hard／clean 這五個拼法），'
    '只擋主樹（worktree 裡跑這些是整合順序的正常動作）；'
    '不在清單上不等於安全，散文仍是主要防線。'
)


def restore_command_in_main_tree(command: str, *, cwd: str | None = None) -> str | None:
    """The form of a git "undo" invocation that targets the main tree, or None."""
    try:
        tokens = _lex(command)
    except ValueError:
        return None

    name: str | None = None
    args: list[str] = []

    def verdict() -> str | None:
        if name is None or name.rpartition('/')[2] != 'git':
            return None
        subcommand, rest, target = _git_invocation(args)
        form = _restore_form(subcommand, rest)
        if form is None:
            return None
        directory = target if target is not None else cwd
        if _tree_kind(directory) != 'main':
            return None
        return form

    at_command = True
    for token in tokens:
        if token in SEPARATORS:
            hit = verdict()
            if hit:
                return hit
            name, args, at_command = None, [], True
            continue
        if at_command:
            if '=' in token and token.split('=', 1)[0].isidentifier():
                continue
            at_command = False
            name, args = token, []
            continue
        args.append(token)
    return verdict()


def evaluate(command: str, protected: list[Protected], *, cwd: str | None = None) -> Decision | None:
    """A `Decision` when the command would signal a protected process, else None."""
    written = db_write(command)
    if written is not None:
        return Decision(permission='deny', reason=_DB_WRITE_REASON.format(form=written),
                        rule='app-db-write-target')

    form = pattern_kill(command)
    if form is not None:
        return Decision(permission='deny', reason=_PATTERN_KILL_REASON.format(form=form),
                        rule='pattern-kill')

    restore_form = restore_command_in_main_tree(command, cwd=cwd)
    if restore_form is not None:
        return Decision(permission='deny', reason=_RESTORE_REASON.format(form=restore_form),
                        rule='restore-in-main-tree')

    found = scan(command)
    if not found.pids and not found.groups:
        return None

    by_pid = {p.pid: p for p in protected}
    hits = [by_pid[pid] for pid in found.pids if pid in by_pid]
    hits += [p for p in protected for g in found.groups if p.pgid == g and p not in hits]
    if not hits:
        return None

    listed = '\n'.join(f'  - {p.pid}: {p.label}' for p in hits)
    return Decision(
        permission='deny',
        reason=(
            '這個 kill 的目標是活著的 Claude session，已擋下（.protocol/tools/hooks/kill_guard.py）：\n'
            f'{listed}\n\n'
            '2026-08-07 有 session 這樣殺掉了自己（session-workflow/issues/06）：'
            '它自己的 ps 印出了 --resume=<自己的 session id>，然後照樣把那個 pid 放進 kill。\n'
            '停下來確認你要殺的是什麼：背景任務用 TaskStop，殘留的 pytest 用它自己的 pid。\n'
            '真的需要殺掉一個 session，請使用者在自己的終端機做——這裡沒有 override 旗標，這是刻意的。'
        ),
    )


def _proc_start(pid: int) -> str | None:
    """Field 22 of /proc/<pid>/stat: when this process started, in clock ticks."""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except OSError:
        return None
    after_comm = stat.rpartition(')')[2].split()
    try:
        return after_comm[19]
    except IndexError:
        return None


def _describe(pid: int) -> str:
    try:
        comm = Path(f'/proc/{pid}/comm').read_text().strip()
    except OSError:
        comm = 'unknown'
    return comm


def _pgid(pid: int) -> int:
    try:
        return os.getpgid(pid)
    except OSError:
        return pid


def _registered_sessions(directory: Path = SESSION_REGISTRY) -> list[Protected]:
    """Live Claude sessions, skipping entries whose pid has since been recycled."""
    out: list[Protected] = []
    try:
        entries = sorted(directory.glob('*.json'))
    except OSError:
        return out
    for path in entries:
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            pid = int(record['pid'])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        started = _proc_start(pid)
        if started is None:
            continue
        recorded = record.get('procStart')
        if recorded is not None and str(recorded) != started:
            continue
        name = record.get('name') or 'claude'
        session = str(record.get('sessionId', ''))[:8]
        out.append(Protected(pid=pid, pgid=_pgid(pid), label=f'{name} (claude session {session})'))
    return out


def _ancestors(pid: int) -> list[Protected]:
    """The caller's parent chain: the session, and the editor server above it."""
    out: list[Protected] = []
    seen: set[int] = set()
    current = pid
    while True:
        try:
            status = Path(f'/proc/{current}/status').read_text()
        except OSError:
            return out
        parent = 0
        for line in status.splitlines():
            if line.startswith('PPid:'):
                parent = int(line.split()[1])
                break
        if parent <= 1 or parent in seen:
            return out
        seen.add(parent)
        out.append(
            Protected(pid=parent, pgid=_pgid(parent), label=f'{_describe(parent)} (本 session 的上游行程)')
        )
        current = parent


def protected_processes() -> list[Protected]:
    merged: dict[int, Protected] = {}
    for item in _ancestors(os.getpid()) + _registered_sessions():
        merged.setdefault(item.pid, item)
    return list(merged.values())


def _log(line: str) -> None:
    try:
        with LOG_PATH.open('a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except OSError:
        pass


def respond(payload: dict, protected: list[Protected]) -> str:
    """The hook's stdout for one payload. `{}` means "nothing to say"."""
    try:
        if payload.get('tool_name') != 'Bash':
            return '{}'
        command = payload['tool_input'].get('command') or ''
        found = scan(command)
        decision = evaluate(command, protected)
        verdict = f'DENY[{decision.rule}]' if decision else 'allow'
        note = f' unresolved={found.unresolved}' if found.unresolved else ''
        _log(f'{verdict} pids={found.pids} groups={found.groups}{note} :: {command}')
        response: dict[str, object] = {}
        if _CONFIGURATION_ERROR or _CONFIGURATION_WARNING:
            response['systemMessage'] = (
                ('protocol 設定檔無法讀取，已使用安全預設值：'
                 f'{_CONFIGURATION_ERROR}' if _CONFIGURATION_ERROR else '')
                + (('；' if _CONFIGURATION_ERROR else '') + _CONFIGURATION_WARNING
                   if _CONFIGURATION_WARNING else '')
            )
            _log(
                f'CONFIGURATION_ERROR {_CONFIGURATION_ERROR} '
                f'{_CONFIGURATION_WARNING or ""} :: {command}'
            )
        if decision is None:
            return json.dumps(response, ensure_ascii=False) if response else '{}'
        record('kill_guard.py', decision.rule)
        response['hookSpecificOutput'] = {
                    'hookEventName': 'PreToolUse',
                    'permissionDecision': decision.permission,
                    'permissionDecisionReason': decision.reason,
        }
        return json.dumps(response, ensure_ascii=False)
    except Exception as error:  # noqa: BLE001 -- bounded failure, see below
        _log(f'ERROR {error!r} :: {payload!r}')
        return json.dumps(
            {'systemMessage': f'kill_guard 失效，已放行本次指令（{error!r}）'}, ensure_ascii=False
        )


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return 0
    out = respond(payload, protected_processes())
    if out != '{}':
        print(out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
