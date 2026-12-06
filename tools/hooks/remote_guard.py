#!/usr/bin/env python3
#: role: hook, lib
"""Deny remote-chat writes outside `.scratch/`/`docs/` and forbidden Bash commands
via bounded static parsing (`issues/488`, `issues/764`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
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

_MAX_PARSE_DEPTH = 6
_SHELL_NAMES = frozenset({'sh', 'bash', 'dash', 'zsh', 'ksh', 'ash'})
_PYTHON_NAMES = frozenset({'python', 'python3'})
_CONTROL_PREFIXES = frozenset({
    'if', 'then', 'elif', 'else', 'fi', 'do', 'done', 'while', 'until', '!', '{', '}',
})
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    'env': frozenset({'-u', '--unset', '-C', '--chdir'}),
    'timeout': frozenset({'-s', '--signal', '-k', '--kill-after'}),
    'nice': frozenset({'-n', '--adjustment'}),
    'exec': frozenset({'-a'}),
    'stdbuf': frozenset({'-i', '-o', '-e', '--input', '--output', '--error'}),
    'sudo': frozenset({'-u', '-g', '-C', '-p', '-h', '-r', '-t'}),
    'doas': frozenset({'-u', '-g', '-C', '-p', '-h', '-r', '-t'}),
    'xargs': frozenset({'-n', '-L', '-I', '-P', '-d', '-E', '-s', '-a'}),
    'nohup': frozenset(),
    'time': frozenset(),
    'setsid': frozenset(),
}
_SHELL_VALUE_FLAGS = frozenset({'-o', '+o'})
_PYTHON_VALUE_FLAGS = frozenset({'-W', '-X'})
_META_CHARS = frozenset(' \t\r\n;&|<>()')
_SPECIAL_PARAMS = frozenset('@*#?-$!')


class _ParseError(Exception):
    pass


@dataclass
class _Word:
    value: str
    dynamic: bool = False
    substitutions: list[str] = field(default_factory=list)
    quoted: bool = False
    is_assignment: bool = False


@dataclass
class _Heredoc:
    delimiter: str
    strip_tabs: bool
    quoted: bool
    body: str = ''


@dataclass
class _Command:
    words: list[_Word] = field(default_factory=list)
    heredocs: list[_Heredoc] = field(default_factory=list)
    here_strings: list[_Word] = field(default_factory=list)
    extra_substitutions: list[str] = field(default_factory=list)
    piped_in: bool = False
    has_substitution: bool = False


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch == '_'


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == '_'


def _scan_ansi_c_quote(text: str, pos: int) -> tuple[str, int]:
    out: list[str] = []
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch == "'":
            return ''.join(out), pos + 1
        if ch == '\\' and pos + 1 < n:
            out.append(text[pos:pos + 2])
            pos += 2
            continue
        out.append(ch)
        pos += 1
    raise _ParseError("ANSI-C 引號 $'...' 未閉合")


def _scan_backtick(text: str, pos: int, *, in_dquote: bool) -> tuple[str, int]:
    out: list[str] = []
    n = len(text)
    escapable = {'$', '`', '\\'} | ({'"'} if in_dquote else set())
    while pos < n:
        ch = text[pos]
        if ch == '`':
            return ''.join(out), pos + 1
        if ch == '\\' and pos + 1 < n:
            nxt = text[pos + 1]
            if nxt == '\n':
                pos += 2
                continue
            if nxt in escapable:
                out.append(nxt)
                pos += 2
                continue
        out.append(ch)
        pos += 1
    raise _ParseError('反引號命令替換未閉合')


def _scan_dollar_paren(text: str, pos: int) -> tuple[list[str], int]:
    if pos + 2 < len(text) and text[pos + 2] == '(':
        return _scan_arith_subst(text, pos + 3)
    body, end = _scan_command_subst(text, pos + 2)
    return [body], end


def _scan_command_subst(text: str, pos: int) -> tuple[str, int]:
    start, n, depth = pos, len(text), 1
    in_squote = in_dquote = False
    at_word_start = True
    while pos < n:
        ch = text[pos]
        if in_squote:
            in_squote = (ch != "'")
            pos += 1
            continue
        if in_dquote:
            if ch == '\\' and pos + 1 < n:
                pos += 2
            elif ch == '"':
                in_dquote = False
                pos += 1
            elif ch == '$' and pos + 1 < n and text[pos + 1] == '(':
                _, pos = _scan_dollar_paren(text, pos)
            elif ch == '`':
                _, pos = _scan_backtick(text, pos + 1, in_dquote=True)
            else:
                pos += 1
            continue
        if ch == '\\' and pos + 1 < n:
            pos += 2
            at_word_start = False
        elif ch == "'":
            in_squote, at_word_start, pos = True, False, pos + 1
        elif ch == '"':
            in_dquote, at_word_start, pos = True, False, pos + 1
        elif ch == '$' and pos + 1 < n and text[pos + 1] == "'":
            _, pos = _scan_ansi_c_quote(text, pos + 2)
            at_word_start = False
        elif ch == '#' and at_word_start:
            nl = text.find('\n', pos)
            pos = n if nl == -1 else nl + 1
            at_word_start = True
        elif ch == '`':
            _, pos = _scan_backtick(text, pos + 1, in_dquote=False)
            at_word_start = False
        elif ch == '(':
            depth, at_word_start, pos = depth + 1, True, pos + 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return text[start:pos], pos + 1
            at_word_start, pos = True, pos + 1
        else:
            at_word_start = ch in _META_CHARS
            pos += 1
    raise _ParseError('命令替換 $(...) 未閉合')


def _scan_arith_subst(text: str, pos: int) -> tuple[list[str], int]:
    subs: list[str] = []
    n, depth = len(text), 0
    while pos < n:
        ch = text[pos]
        if ch == '\\' and pos + 1 < n:
            pos += 2
        elif text.startswith('$(', pos):
            found, pos = _scan_dollar_paren(text, pos)
            subs.extend(found)
        elif ch == '`':
            body, pos = _scan_backtick(text, pos + 1, in_dquote=False)
            subs.append(body)
        elif ch == '(':
            depth += 1
            pos += 1
        elif ch == ')':
            if depth == 0 and pos + 1 < n and text[pos + 1] == ')':
                return subs, pos + 2
            depth = max(0, depth - 1)
            pos += 1
        else:
            pos += 1
    raise _ParseError('算術展開 $((...)) 未閉合')


def _extract_heredoc_substitutions(body: str) -> list[str]:
    subs: list[str] = []
    pos, n = 0, len(body)
    while pos < n:
        ch = body[pos]
        if ch == '\\' and pos + 1 < n and body[pos + 1] in ('\\', '$', '`', '\n'):
            pos += 2
        elif ch == '$' and pos + 1 < n and body[pos + 1] == '(':
            found, pos = _scan_dollar_paren(body, pos)
            subs.extend(found)
        elif ch == '`':
            inner, pos = _scan_backtick(body, pos + 1, in_dquote=False)
            subs.append(inner)
        else:
            pos += 1
    return subs


def _read_dquote(text: str, pos: int, out: list[str], subs: list[str]) -> tuple[bool, int]:
    n, dynamic = len(text), False
    while pos < n:
        dc = text[pos]
        if dc == '"':
            return dynamic, pos + 1
        if dc == '\\' and pos + 1 < n:
            nxt = text[pos + 1]
            if nxt == '\n':
                pos += 2
                continue
            if nxt in ('"', '\\', '$', '`'):
                out.append(nxt)
                pos += 2
                continue
            out.append(dc)
            pos += 1
            continue
        if dc == '$' and pos + 1 < n:
            nxt = text[pos + 1]
            if nxt == '(':
                found, pos = _scan_dollar_paren(text, pos)
                subs.extend(found)
                dynamic = True
                continue
            if nxt == '{' or _is_ident_char(nxt) or nxt in _SPECIAL_PARAMS:
                dynamic = True
        if dc == '`':
            inner, pos = _scan_backtick(text, pos + 1, in_dquote=True)
            subs.append(inner)
            dynamic = True
            continue
        out.append(dc)
        pos += 1
    raise _ParseError('雙引號未閉合')


def _read_word(text: str, pos: int) -> tuple[_Word, int]:
    n = len(text)
    out: list[str] = []
    subs: list[str] = []
    dynamic = quoted = is_assignment = seen_quote_before_eq = seen_eq = False
    while pos < n:
        ch = text[pos]
        if ch in _META_CHARS:
            if ch in ('<', '>') and pos + 1 < n and text[pos + 1] == '(':
                inner, pos = _scan_command_subst(text, pos + 2)
                subs.append(inner)
                dynamic = True
                out.append(f'{ch}({inner})')
                continue
            break
        if ch == '\\':
            if pos + 1 >= n:
                raise _ParseError('尾端反斜線不完整')
            if text[pos + 1] == '\n':
                pos += 2
                continue
            quoted, seen_quote_before_eq = True, seen_quote_before_eq or not seen_eq
            out.append(text[pos + 1])
            pos += 2
            continue
        if ch == "'":
            quoted, seen_quote_before_eq = True, seen_quote_before_eq or not seen_eq
            end = text.find("'", pos + 1)
            if end == -1:
                raise _ParseError('單引號未閉合')
            out.append(text[pos + 1:end])
            pos = end + 1
            continue
        if ch == '"':
            quoted, seen_quote_before_eq = True, seen_quote_before_eq or not seen_eq
            dq_dyn, pos = _read_dquote(text, pos + 1, out, subs)
            dynamic = dynamic or dq_dyn
            continue
        if ch == '$' and pos + 1 < n:
            nxt = text[pos + 1]
            if nxt == "'":
                quoted, seen_quote_before_eq = True, seen_quote_before_eq or not seen_eq
                val, pos = _scan_ansi_c_quote(text, pos + 2)
                out.append(val)
                continue
            if nxt == '(':
                found, pos = _scan_dollar_paren(text, pos)
                subs.extend(found)
                dynamic = True
                continue
            if nxt == '{' or _is_ident_char(nxt) or nxt in _SPECIAL_PARAMS:
                dynamic = True
        if ch == '`':
            inner, pos = _scan_backtick(text, pos + 1, in_dquote=False)
            subs.append(inner)
            dynamic = True
            continue
        if ch == '=' and not seen_eq:
            seen_eq = True
            prefix = ''.join(out)
            if not seen_quote_before_eq and prefix and _is_ident_start(prefix[0]) and all(_is_ident_char(c) for c in prefix):
                is_assignment = True
        out.append(ch)
        pos += 1
    return _Word(''.join(out), dynamic=dynamic, substitutions=subs, quoted=quoted, is_assignment=is_assignment), pos


def _consume_heredocs(text: str, pos: int, pending: list[_Heredoc]) -> int:
    n = len(text)
    for hd in pending:
        body_lines: list[str] = []
        found = False
        while pos < n:
            nl = text.find('\n', pos)
            stop = n if nl == -1 else nl
            line = text[pos:stop]
            pos = n if nl == -1 else nl + 1
            if (line.lstrip('\t') if hd.strip_tabs else line) == hd.delimiter:
                found = True
                break
            body_lines.append(line)
        if not found:
            raise _ParseError(f'heredoc 缺少結束標記 {hd.delimiter}')
        hd.body = '\n'.join(body_lines)
    pending.clear()
    return pos


def _skip_redirection(command: str, pos: int, current: _Command, pending: list[_Heredoc]) -> int:
    n = len(command)
    op = command[pos]
    if command.startswith('<<<', pos):
        pos += 3
        while pos < n and command[pos] in ' \t':
            pos += 1
        if pos >= n or command[pos] in _META_CHARS:
            raise _ParseError('here-string <<< 缺少內容')
        w, pos = _read_word(command, pos)
        current.here_strings.append(w)
        current.has_substitution = current.has_substitution or bool(w.substitutions)
        return pos
    if command.startswith('<<', pos):
        pos += 2
        strip_tabs = pos < n and command[pos] == '-'
        pos += 1 if strip_tabs else 0
        while pos < n and command[pos] in ' \t':
            pos += 1
        if pos >= n or command[pos] in _META_CHARS:
            raise _ParseError('heredoc << 缺少結束標記')
        delim_word, pos = _read_word(command, pos)
        if not delim_word.value:
            raise _ParseError('heredoc << 結束標記不可為空')
        hd = _Heredoc(delim_word.value, strip_tabs=strip_tabs, quoted=delim_word.quoted)
        current.heredocs.append(hd)
        pending.append(hd)
        return pos
    pos += 1
    if pos < n and command[pos] in (op, '&', '|', '>'):
        pos += 1
    while pos < n and command[pos] in ' \t':
        pos += 1
    if pos < n and command[pos] not in _META_CHARS:
        w, pos = _read_word(command, pos)
        if w.substitutions:
            current.extra_substitutions.extend(w.substitutions)
            current.has_substitution = True
    return pos


def _parse_commands(command: str) -> tuple[list[_Command], bool]:
    commands: list[_Command] = []
    current = _Command()
    pending_heredocs: list[_Heredoc] = []
    has_chaining = False
    pos, n = 0, len(command)

    def finish(*, next_piped: bool = False) -> None:
        nonlocal current
        if current.words or current.heredocs or current.here_strings or current.extra_substitutions:
            commands.append(current)
        current = _Command(piped_in=next_piped)

    while pos < n:
        ch = command[pos]
        if ch in ' \t\r':
            pos += 1
            continue
        if ch == '\\' and pos + 1 < n and command[pos + 1] == '\n':
            pos += 2
            continue
        if ch == '#':
            nl = command.find('\n', pos)
            pos = n if nl == -1 else nl
            continue
        if ch == '\n':
            finish()
            pos += 1
            if pending_heredocs:
                pos = _consume_heredocs(command, pos, pending_heredocs)
            continue
        if ch in ';()':
            has_chaining = True
            finish()
            pos += 1
            continue
        if ch == '|':
            has_chaining = True
            if pos + 1 < n and command[pos + 1] == '|':
                finish()
                pos += 2
            else:
                finish(next_piped=True)
                pos += 2 if (pos + 1 < n and command[pos + 1] == '&') else 1
            continue
        if ch == '&':
            if pos + 1 < n and command[pos + 1] == '&':
                has_chaining = True
                finish()
                pos += 2
                continue
            if pos + 1 < n and command[pos + 1] == '>':
                pos = _skip_redirection(command, pos + 1, current, pending_heredocs)
                continue
            has_chaining = True
            finish()
            pos += 1
            continue

        fd_end = pos
        while fd_end < n and command[fd_end].isdigit():
            fd_end += 1
        if fd_end < n and command[fd_end] in '<>' and not (
            fd_end == pos and fd_end + 1 < n and command[fd_end + 1] == '('
        ):
            pos = _skip_redirection(command, fd_end, current, pending_heredocs)
            continue

        word, pos = _read_word(command, pos)
        if word.substitutions:
            current.has_substitution = True
        if not current.words:
            if not word.quoted and word.value in _CONTROL_PREFIXES:
                has_chaining = True
                continue
            if word.is_assignment:
                current.extra_substitutions.extend(word.substitutions)
                continue
        current.words.append(word)

    finish()
    if pending_heredocs:
        raise _ParseError(f'heredoc 缺少結束標記 {pending_heredocs[0].delimiter}')
    return commands, has_chaining or len(commands) > 1


def _check_services_args(args: list[_Word], *, simple_top_level: bool) -> str | None:
    action_idx, action_word = next(((i, a) for i, a in enumerate(args) if not a.value.startswith('-')), (None, None))
    if action_word is None:
        return None
    if action_word.dynamic:
        return '遠端對話執行 services.sh 動作不可含動態展開，請改用簡單指令'
    if action_word.value not in ('start', 'stop'):
        return None
    if not simple_top_level or any(a.dynamic or a.substitutions for a in args):
        return '遠端對話執行 services.sh start/stop 不得包含殼層串接或替換字元'
    if any(a.value.startswith('-') for a in args):
        return '遠端對話執行 services.sh start/stop 不得帶旗標（含 --all）'
    targets = [a.value for a in args[action_idx + 1:]]
    if not targets:
        return '遠端對話執行 services.sh start/stop 必須指定服務名稱，禁止整組啟停'
    disallowed = [t for t in targets if t not in REMOTE_ALLOWED_SERVICES]
    if disallowed:
        return f"遠端對話不允許啟停服務：{', '.join(disallowed)}"
    return None


def _unwrap_wrapper(base: str, words: list[_Word], idx: int) -> tuple[int | None, str | None]:
    n, i = len(words), idx + 1
    if base == 'command':
        while i < n and words[i].value.startswith('-'):
            if words[i].value == '--':
                i += 1
                break
            if 'v' in words[i].value or 'V' in words[i].value:
                return None, None
            i += 1
        return (i if i < n else None), None
    if base not in _WRAPPER_VALUE_FLAGS:
        return None, None
    val_flags = _WRAPPER_VALUE_FLAGS[base]
    while i < n:
        w = words[i]
        if w.value == '--':
            i += 1
            break
        if base == 'env' and (w.value in ('-S', '--split-string') or w.value.startswith('--split-string=')):
            return None, '遠端對話不支援 env -S 動態參數拆分，請改用簡單指令'
        if w.value in val_flags:
            i += 2
            continue
        if w.value.startswith('-'):
            i += 1
            continue
        if base in ('env', 'sudo', 'doas') and '=' in w.value and _is_ident_start(w.value[0]):
            i += 1
            continue
        break
    if base == 'timeout':
        i += 1
    return (i if i < n else None), None


def _check_shell_invocation(cmd: _Command, words: list[_Word], idx: int, *, depth: int) -> str | None:
    n, i = len(words), idx + 1
    dash_c = dash_s = False
    while i < n:
        w = words[i]
        if w.value == '--':
            i += 1
            break
        if w.value in _SHELL_VALUE_FLAGS:
            i += 2
            continue
        if w.value.startswith('-') and len(w.value) > 1 and not w.value.startswith('--'):
            dash_c = dash_c or ('c' in w.value[1:])
            dash_s = dash_s or ('s' in w.value[1:])
            i += 1
            continue
        if w.value.startswith('--') or w.value.startswith('+'):
            i += 1
            continue
        break
    if dash_c:
        if i >= n:
            return None
        script_word = words[i]
        if script_word.dynamic:
            return '遠端對話不允許以動態字串執行 shell -c，請改用簡單指令'
        return _check_bash_script(script_word.value, depth=depth + 1)
    if dash_s or i >= n:
        if cmd.piped_in:
            return '遠端對話不允許透過管線將內容送入 shell 執行，請改用簡單指令'
        for hd in cmd.heredocs:
            denial = _check_bash_script(hd.body, depth=depth + 1)
            if denial:
                return denial
        for hs in cmd.here_strings:
            if hs.dynamic:
                return '遠端對話不允許以動態內容透過 here-string 送入 shell 執行，請改用簡單指令'
            denial = _check_bash_script(hs.value, depth=depth + 1)
            if denial:
                return denial
        return None
    script_word = words[i]
    if script_word.dynamic:
        return '遠端對話不允許以動態路徑執行 shell 腳本，請改用簡單指令'
    script_base = os.path.basename(script_word.value)
    if script_base in BASH_DENIED:
        return f'遠端對話不能自己跑 {script_base}：落地由 remote_chat 在 turn 結束後做'
    if script_base == 'services.sh':
        return _check_services_args(words[i + 1:], simple_top_level=False)
    return None


def _check_python_invocation(words: list[_Word], idx: int) -> str | None:
    n, i = len(words), idx + 1
    while i < n:
        w = words[i]
        if w.value == '--':
            i += 1
            break
        if w.value in ('-c', '-m'):
            return None
        if w.value in _PYTHON_VALUE_FLAGS:
            i += 2
            continue
        if w.value.startswith('-'):
            i += 1
            continue
        break
    if i < n and not words[i].dynamic:
        script_base = os.path.basename(words[i].value)
        if script_base in BASH_DENIED:
            return f'遠端對話不能自己跑 {script_base}：落地由 remote_chat 在 turn 結束後做'
    return None


def _check_command(cmd: _Command, *, depth: int, simple_top_level: bool) -> str | None:
    subs = list(cmd.extra_substitutions)
    for w in cmd.words:
        subs.extend(w.substitutions)
    for hs in cmd.here_strings:
        subs.extend(hs.substitutions)
    for hd in cmd.heredocs:
        if not hd.quoted:
            subs.extend(_extract_heredoc_substitutions(hd.body))
    for sub in subs:
        denial = _check_bash_script(sub, depth=depth + 1)
        if denial:
            return denial
    if not cmd.words:
        return None

    idx, wrapped = 0, False
    while idx < len(cmd.words):
        cmd_word = cmd.words[idx]
        if cmd_word.dynamic:
            return '遠端對話 Bash 指令位置含動態展開，無法靜態判斷，請改用簡單指令'
        base = os.path.basename(cmd_word.value)
        if base in BASH_DENIED:
            return f'遠端對話不能自己跑 {base}：落地由 remote_chat 在 turn 結束後做'
        if base == 'services.sh':
            return _check_services_args(
                cmd.words[idx + 1:],
                simple_top_level=(simple_top_level and not wrapped and not cmd.has_substitution),
            )
        if base in _SHELL_NAMES:
            return _check_shell_invocation(cmd, cmd.words, idx, depth=depth)
        if base in ('.', 'source'):
            if idx + 1 < len(cmd.words):
                target = cmd.words[idx + 1]
                if target.dynamic:
                    return '遠端對話不允許以動態路徑載入腳本，請改用簡單指令'
                tbase = os.path.basename(target.value)
                if tbase in BASH_DENIED:
                    return f'遠端對話不能自己跑 {tbase}：落地由 remote_chat 在 turn 結束後做'
                if tbase == 'services.sh':
                    return _check_services_args(cmd.words[idx + 2:], simple_top_level=False)
            return None
        if base == 'eval':
            rest = cmd.words[idx + 1:]
            if rest and rest[0].value == '--':
                rest = rest[1:]
            if any(w.dynamic for w in rest):
                return '遠端對話不允許執行含動態展開的 eval，請改用簡單指令'
            return _check_bash_script(' '.join(w.value for w in rest), depth=depth + 1) if rest else None
        if base in _PYTHON_NAMES or base.startswith('python3.'):
            return _check_python_invocation(cmd.words, idx)
        next_idx, wrapper_denial = _unwrap_wrapper(base, cmd.words, idx)
        if wrapper_denial:
            return wrapper_denial
        if next_idx is not None:
            idx, wrapped = next_idx, True
            continue
        return None
    return None


def _check_bash_script(command: str, *, depth: int = 0) -> str | None:
    if depth > _MAX_PARSE_DEPTH:
        return '遠端對話 Bash 指令巢狀層數過深，無法靜態判斷，請改用簡單指令'
    try:
        commands, has_chaining = _parse_commands(command)
        simple_top_level = (depth == 0 and not has_chaining and len(commands) == 1)
        for cmd in commands:
            denial = _check_command(cmd, depth=depth, simple_top_level=simple_top_level)
            if denial:
                return denial
    except _ParseError as exc:
        return f'遠端對話 Bash 指令語法無法解析（{exc}），請改用簡單指令'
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
        return _check_bash_script(command)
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
