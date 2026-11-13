#!/usr/bin/env python3
#: role: hook
"""Refuse a Bash `kill` whose target is a live Claude session.

`session-workflow/issues/06`, 2026-08-07: a session ran `kill 45458 45030`, where
45030 was its own `claude` process. It had printed that fact itself one command
earlier -- `ps` showed `--resume=<its own session id>` -- and killed it anyway.
Exit 143 mid-task. `CLAUDE.md` already carried a near-miss rule ("confirm the pid
is yours before killing"); the rule was followed halfway and the wrong process
died anyway, which is the signal that the rule was standing at the wrong layer.

Run as a `PreToolUse` hook on `Bash`, behind `kill_guard.sh`, which drops the
99% of commands with no kill word for ~2 ms instead of paying ~28 ms of Python
start-up on every command.

`two-clients/issues/06`, 2026-08-10, added a third rule on this same hook:
`app.db` may not be a write target. Codex moved to Full Access that day, which
was the right call and removed the kernel sandbox that had been the only thing
under the prose.

WHAT THIS GATE CANNOT SEE, and it is written here because the next reader will
otherwise assume the Bash layer is covered: a Python process that opens the
database itself.

    python -c "import sqlite3; sqlite3.connect('app.db').execute('DELETE ...')"

Recognising that from a command line means parsing Python, and it is not
attempted. A parser that is half right would turn "you are on your own here"
into "the guard has this", and the second is more dangerous than the first.
**That path is governed by the rule in CLAUDE.md alone, not by this file.** The
same is true of any write target that only the shell can resolve --
`cp x "$DEST"` is allowed here whatever `$DEST` holds, because denying on a
guess denies `cp app.db $SCRATCH/copy.db`, which CLAUDE.md prescribes.

A nested interpreter is the same gap wearing a shell's clothes: `bash -c "> app.db"`
is allowed, because the write lives inside a quoted string and reading into it is
what produced the false positive review had to remove (`echo 'example: > app.db'`).
Recognising one without the other means parsing a shell, and this is a filter in
front of one. **That path, too, is governed by CLAUDE.md alone.**

A fourth was a gap, and closing it needed a different question (Decision 四,
2026-08-10). A prefix that takes arguments of its own hides the command behind it:

    timeout 5 cp x app.db     nice -n 10 rm app.db     stdbuf -o0 cp x app.db

`SEPARATORS` knows `sudo`, `nohup`, `env` and friends, and those work because the
next token really is the command. `timeout`'s `5` and `nice`'s `-n` land in
command position instead, so the `cp` behind them was read as an argument.
**Adding them to that list does not fix it** -- measured, all seven at once, and
only `setsid` and `doas` closed, which are exactly the two that take no arguments
(they now live in `SEPARATORS` for that reason, and nothing else changed for
them). Three ways of locating the real command name were all rejected: an arity
table is a new named list whose error direction is a false positive and which
would have to cover both `-n 10` and `-n10`; skipping every `-`-prefixed and
numeric token eats `rm -f`'s `-f` and changes what the command means.

**So the question is not which token is the command name.** Every reading is
tried instead: the command line is cut at each word boundary outside quotes, and
each suffix is judged as a whole command line of its own. Any reading that writes
to `app.db` is a denial; none of them is an allow. The only load-bearing property
is that **the real command line is one of those suffixes**, so this is at least as
strong as locating the name correctly, and it needs to know nothing about how many
arguments any prefix eats. The direction is the safe one: more readings can only
deny more, never less.

`ls -la app.db` behind a prefix is **allowed**, and that is the interesting part.
It used to be denied on purpose, and the reason was only ever "we cannot tell a
read from a write here" -- once every reading is enumerated we can tell, so the
deliberate over-block was withdrawn along with its rule name
(`app-db-command-position-unknown`, which no longer exists because its criterion
no longer does). **A test asserts that it is allowed; that is not a regression.**

Cutting only outside quotes is the one necessary limit, and this repo's own
documents are the reason:

    rg -n "rm app.db" docs/    # the suffix `rm app.db"` would read as a write

Dozens of files here quote example commands, so that is not a theoretical case.
The cost of the limit is symmetric and is named in the tests: an *unquoted*
mention in argument position (`echo rm app.db`) is denied, because that reading is
indistinguishable from the real thing without parsing a shell.

**What is still uncovered here**: a write behind a prefix that never spells
`app.db` -- `timeout 5 cp x "$DB"` -- which is the shell-expansion gap above,
wearing a prefix.

`find . -name app.db -delete` **is** covered, and it is worth saying why it never
belonged to the three gaps above (review four, Decision 六): it is not Python, it
needs no shell expansion -- the name is spelled out on the command line -- and it
is not a nested shell. It was one operation with two spellings, and the guard knew
only one, because the criterion reads the command name while `-delete` is a flag.
`FIND_DESTRUCTIVE_FLAGS` closes that, as a conjunction, so `find . -name app.db`
stays a search.

**The wider form still is not covered, and cannot be here**:
`find . -name "*.db" -delete` never spells the name, which puts it on the same side
as `cp x "$DEST"` -- this gate compares a basename it can see. It is the likeliest
real shape too: CLAUDE.md records 426 MB of `.db` backups found by accident, and
that glob is how a person clears them.

`session-workflow/issues/21`, 2026-08-09, added a second rule for a shape the
first could not see. A session ran

    P=$(pgrep -f "bash ./tools/telegram_watch.sh" | head -1)
    kill "$P" "$(ps -o ppid= -p $P)"

and `pgrep -f`, which matches the whole command line, matched *the wrapper
process running that command* -- this harness evals the entire Bash tool call
into its cmdline. `$P` was the caller's own shell and its parent was the
session. Exit 144; it survived by luck.

Two rules, then, and they judge different things:

  * `session-kill` reads the **target**: literal numeric pids that resolve to a
    live session. A target that cannot be resolved statically is allowed, not
    guessed -- guessing would be a default impersonating a measurement.
  * `pattern-kill` reads the **method**: a whole-command-line pattern
    (`pgrep -f`, `pkill -f`) feeding a kill. It deliberately does not ask what
    the target is, because in `issues/21` there was no static target at all --
    which is exactly why the first rule let it through.

Scope, ruled rather than overlooked:

  * **Name matching stays allowed.** `pkill claude`, `killall claude` and
    `pgrep claude` (no `-f`) match the executable name, and the wrapper's `comm`
    is `bash`. Measured in this harness 2026-08-09: `pgrep -f telegram_watch`
    returned 2 hits, both the caller's own wrapper; `pgrep telegram_watch` and
    `killall -s 0 telegram_watch` returned none. Not vulnerable, so not blocked
    -- but they do still reach a session, and that hole is named in the tests.
  * **The escape hatch is outside the agent.** If a session genuinely has to be
    killed, the user does it from their own terminal. There is deliberately no
    flag, no environment variable and no override file: adding one is the same
    as deleting this guard, because the agent that wants to kill the process is
    the agent that would set the flag.
  * **Every deny hands back a way through.** `ps -eo pid,args | grep "[p]attern"`
    -- the bracket is what stops the pattern matching the caller. A deny with no
    exit is a dead end, and `issues/06` already ruled what dead ends cost: the
    command gets rewritten until the guard stops noticing it.

Every firing appends one line to LOG_PATH. Without it, "the guard did nothing"
is ambiguous between "never ran" and "ran and allowed", and those have nothing
in common as fixes (`docs/agents/README.md`).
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
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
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

#: Tokens after which the next word is a command name again. Approximate by
#: design: this is a filter in front of a shell, not a shell. Anything it cannot
#: place is reported as unresolved, which allows the command and logs it.
SEPARATORS = frozenset(
    {';', '&&', '||', '|', '&', '(', ')', '{', '}', 'then', 'do', 'else', 'elif', '!',
     'time', 'sudo', 'nohup', 'exec', 'command', 'xargs', 'env', 'setsid', 'doas'}
)
#: There is deliberately no list of argument-taking prefixes here.
#:
#: `timeout`, `nice`, `stdbuf`, `ionice` and `chroot` hid the command behind them,
#: and Decision 三 answered that with exactly such a list plus "deny anything that
#: mentions app.db behind one". Decision 四 replaced it: `_readings` enumerates
#: every suffix instead, which needs no list and no arity, and it restored
#: `timeout 5 ls -la app.db` to allowed. **Do not reintroduce a prefix list** --
#: it would be a second mechanism answering the same question, and the first one
#: to drift would win silently.
#: Commands whose arguments `_read_targets` reads as pids. `pkill`/`killall`
#: name no pid, so they stay out of this one and are handled by `pattern-kill`.
KILL_WORDS = frozenset({'kill'})
#: Flags whose value is a separate token, so the value is never read as a pid.
FLAGS_WITH_VALUES = frozenset({'-s', '-n', '-q', '--signal'})

#: The one database this guard will not let a Bash command write to.
#:
#: `two-clients/issues/06`, 2026-08-10: the user moved Codex to Full Access to
#: clear a real blocker, and that removed the kernel-level sandbox which had
#: been the only thing standing between a Bash command and this file. What was
#: left was `app/db.py`'s guard, which covers `DATABASE_URL` and nothing else,
#: and prose -- and CLAUDE.md says of prose that it is this repo's weakest form
#: of enforcement, weaker than a test and weaker than a lock.
#:
#: **Compared as a basename, never as a path**, for the reason `app/db.py`
#: records: before 2026-08-02 that guard compared paths anchored at
#: `PROJECT_ROOT`, so from a worktree it protected that worktree's nonexistent
#: `app.db` while the real file sat unguarded. `.worktrees/x/app.db` and
#: `/home/.../app.db` are the same file and must read the same way here.
#: Configurable (`issues/94`): a consumer protects its own files -- the Godot
#: install needed two save directories, not a database. The default is the
#: value that was hard-coded here, and this repo runs it.
PROTECTED_NAMES = configured('protected_paths', ('app.db',))

#: Commands whose *last* operand is what they write. `cp app.db /tmp/copy.db` is
#: the procedure CLAUDE.md prescribes, so only the destination end is a hit --
#: a rule that denied both ends would be denying the documented safe route.
#:
#: **`mv` was in here and belonged in the set below** (`two-clients/issues/06`,
#: Decision 七): every member left here leaves the source where it was, and `mv`
#: is the one that does not. `mv app.db /tmp/aside.db` is `rm app.db` with the
#: bytes kept somewhere else. It was a classification error, not a missing rule.
DB_COPY_LIKE = frozenset({'cp', 'install', 'rsync', 'ln'})
#: Commands where every operand is destroyed or rewritten, so every operand is
#: a target.
#:
#: **Removal is enumerated here, not derived** -- `rm`, `find … -delete` and now
#: `mv` are three spellings that had to be named one at a time, and an enumeration
#: can always be one member short. `rsync --remove-source-files app.db /tmp/` is a
#: known, deliberately unblocked fourth (Decision 七 stopped the enumeration there
#: rather than pretend it was complete). A new spelling belongs in the gap list in
#: this module's docstring before it belongs here.
DB_DESTROY_LIKE = frozenset({'rm', 'shred', 'truncate', 'unlink', 'tee', 'mv'})
#: `dd` names its destination in an operand, not a position.
DB_DD_TARGET = re.compile(r'\Aof=(?P<target>.+)\Z')
#: `find`'s flags that destroy what it matched (`two-clients/issues/06`,
#: Decision 六). Not a new criterion: `find . -name app.db -delete` *is*
#: `rm app.db` with the command name written somewhere else, and the guard already
#: denies every operand of `rm`. Denying one spelling and allowing the other is
#: the defect, and it is separate from any question of widening scope.
#:
#: The `-exec` family is here, but only counts when the command it runs is itself
#: destroying: `-exec ls {} \;` is a read, and denying reads is exactly what
#: Decision 四 withdrew. `-exec sh -c '...'` is the nested-shell gap already named
#: in the docstring, wearing a `find`.
FIND_DESTRUCTIVE_FLAGS = frozenset({'-delete', '-exec', '-execdir', '-ok', '-okdir'})
#: Anything a `sqlite3` invocation may run without being a write. Prefix match on
#: the statement, case-folded; anything else -- including opening the file with
#: no statement at all, which lands in an interactive shell that can write --
#: counts as a write. `sqlite3` is not installed on this machine today, so this
#: clause is depth rather than the thing catching anything.
DB_READ_ONLY_SQL = ('select', 'pragma', 'explain', '.schema', '.tables', '.dump')

#: Tools that select processes by pattern rather than by pid (`issues/21`).
PATTERN_TOOLS = frozenset({'pgrep', 'pkill'})
#: The flag that switches them from matching `comm` to matching the whole
#: command line -- which in this harness includes the caller's own command.
#: Lower-case only and on purpose: `-F` is `--pidfile`, a literal target.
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
    #: Which rule fired, so `rule-hits.log` can tell them apart (`issues/13`).
    rule: str = 'session-kill'


@dataclass
class Scan:
    pids: list[int] = field(default_factory=list)
    groups: list[int] = field(default_factory=list)
    #: Argument text that could only be resolved by running the shell.
    unresolved: list[str] = field(default_factory=list)


def _is_dynamic(token: str) -> bool:
    return '$' in token or '`' in token


#: Characters that end a word, so a redirection target stops before the next command.
_WORD_BREAK = frozenset(' \t\n;&|()<>')

#: A heredoc whose body is piped or handed to a shell is a script, not data.
_SHELL_FEED = re.compile(
    r'\|\s*(?:\S*/)?(?:ba|z|k|da)?sh\b'      # ... | bash
    r'|\b(?:\S*/)?(?:ba|z|k|da)?sh\s+-s\b'   # bash -s <<EOF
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
    """Drop `<<WORD ... WORD` bodies: they are data the command carries, not command.

    `session-workflow/issues/09`: writing the close-out for `issues/08` was itself
    denied, because the explanation quoted the commands the ticket was about. The
    body of a heredoc is an argument's *contents*; that a `kill` appears in some
    prose being written to a file says nothing about what the shell will run.

    Same principle as `_strip_redirections`: decide which tokens are part of a
    command, rather than asking whether a string contains a scary word.

    The exception is load-bearing. `cat <<EOF | bash` really does run its body, so
    a heredoc handed to a shell keeps participating -- without that, this function
    would be a one-line way to switch the guard off.
    """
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
        # `<<<` is a herestring: its word is inline, so there is no body to skip.
        # Treating it as a heredoc would silently swallow every later command.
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
            index = cursor  # the body runs; leave it in
            continue

        out.append(command[cursor:line_end])
        # The newline the body was hiding behind still has to separate the marker
        # line from whatever follows the terminator. Without it `<<'EOF'` and the
        # next command are glued into one word and the next command disappears --
        # which would have turned this fix into a way to hide a kill behind a
        # heredoc.
        out.append('\n')
        index = _end_of_heredoc(command, line_end, delimiter, dash)
    return ''.join(out)


def _end_of_heredoc(command: str, line_end: int, delimiter: str, dash: bool) -> int:
    """Index just past the terminator line, or the end of the string if unterminated."""
    length = len(command)
    if line_end >= length:
        return length
    cursor = line_end + 1  # past the newline that ends the marker line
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
    """An unquoted newline ends a command, so make it one the lexer can see.

    Found while testing `issues/09`, and it predates every guard change today:
    `shlex` treats a newline as whitespace, so in

        echo hi
        kill 45030

    the `kill` was an *argument to echo* and the guard reported `pids=[]`. Every
    multi-line Bash command was a blind spot -- the guard only ever saw the first
    command in it. `;` is what the lexer already understands as a separator.
    """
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
            index += 2  # line continuation: one command, not two
            continue
        elif char == '\n':
            out.append(';')
            index += 1
            continue
        out.append(char)
        index += 1
    return ''.join(out)


def _strip_redirections(command: str) -> str:
    """Remove `2>/dev/null`, `1>&2`, `2>>log` and friends before lexing.

    `session-workflow/issues/08`: the `2` in `2>/dev/null` is a file descriptor,
    not an argument. `shlex` split it off as its own token, `_read_targets` read
    it as a pid, and pid 2 is `init-systemd` -- which sits in every ancestor
    chain, so every `kill ... 2>/dev/null` was denied. That is the worst kind of
    false positive: it blocked correct cleanups, and the way around it was to
    delete the redirection, i.e. the guard was teaching people to rewrite
    commands until it stopped noticing them.

    This has to run on the raw string, before `shlex`. Adjacency is the entire
    distinction and the lexer throws it away -- `kill 2 >/dev/null` (pid 2, a real
    target) and `kill $p 2>/dev/null` (descriptor 2) both come out as
    `2`, `>`, `/dev/null`. Whitespace before the operator is the only thing that
    tells them apart, and only the original text still has it.

    Quote-aware, so a `>` inside an argument is left alone. Note this can only
    ever *remove* text: a digit glued to `>` is a descriptor in bash by
    definition, so no reachable target is lost by dropping it.
    """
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

        # A redirection. Any digits glued to the left of the operator are the
        # descriptor and belong to it, but only when they start a word --
        # otherwise they are the tail of something else and only the operator is
        # a redirection.
        digits = 0
        while digits < len(out) and out[len(out) - 1 - digits].isdigit():
            digits += 1
        before = out[len(out) - 1 - digits] if digits < len(out) else ' '
        if digits and (before in _WORD_BREAK):
            del out[len(out) - digits:]

        index += 1  # the < or >
        if index < length and command[index] == char:
            index += 1  # >> or <<
        if index < length and command[index] == '&':
            index += 1  # >& / <&
        while index < length and command[index] in ' \t':
            index += 1
        while index < length and command[index] not in _WORD_BREAK:
            index += 1
        out.append(' ')
    return ''.join(out)


def _lex(command: str) -> list[str]:
    """Tokens of `command`, after the three text passes. Raises on bad quoting."""
    # punctuation_chars, not shlex.split: plain split leaves `45030;` as one
    # token, so `ps -p 45030; kill -TERM 45030` looked like an argument to
    # `ps` and sailed through. Caught by the test, not by reading it.
    text = _separate_lines(_strip_redirections(_strip_heredoc_bodies(command)))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def _invocations(command: str) -> tuple[list[list[str]], list[str]]:
    """Argument lists of each `kill` in command position, plus unparseable text."""
    try:
        tokens = _lex(command)
    except ValueError:
        # Unbalanced quotes. If a kill word is in there at all, say so rather
        # than pretending the command was understood.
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
                continue  # FOO=1 kill ... -- still at command position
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
    """Whether the next token is a command name again.

    Looser than `_invocations`' plain membership test, and only used by
    `pattern_kill`. The lexer glues punctuation together at the end of a
    substitution -- `kill $(pgrep -f x); ...` yields the token `);` -- and
    `_invocations` reads that as an ordinary argument, so `kill` after it never
    reaches command position. That blind spot is why `scan()` reported no pids
    for the `issues/21` command at all. Widening the shared function would
    change what the older rule sees; a separate, more permissive test here only
    ever adds candidates to a rule that judges the method.
    """
    if token in SEPARATORS:
        return True
    return token != '' and token.strip('();&|{}') == ''


def pattern_kill(command: str) -> str | None:
    """The `issues/21` shape: a whole-command-line pattern feeding a kill.

    Returns the form that was recognised, or None. Deliberately says nothing
    about the target -- see the module docstring for why that is the point.
    """
    try:
        # A backtick opens a command of its own, and the lexer has no notion of
        # it, so `kill `pgrep -f x`` would hide the pgrep inside an argument.
        # `;` is what it already understands, and both ends of the pair become
        # one -- the same trick `_separate_lines` plays with newlines.
        tokens = _lex(command.replace('`', ' ; '))
    except ValueError:
        return None  # unbalanced quotes: `scan` already reports it as unresolved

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
                continue  # P=$(...) -- still at command position
            at_command = False
            # `$(` and friends survive as a prefix on the word after them.
            name = token.rpartition('/')[2].strip('$(){}')
            if name in KILL_WORDS:
                kill_seen = True
            continue
        if name in PATTERN_TOOLS and FULL_LINE_FLAG.match(token):
            if name == 'pkill':
                return 'pkill -f'  # it is the kill; nothing else need be present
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
            index += 1  # the value is a signal name/number, never a target
            signal_seen = True
            continue
        if token.startswith('-') and len(token) > 1:
            body = token[1:]
            if body.isdigit():
                # `kill -9 123`: the first `-N` is the signal. After `--`, or
                # once a signal has been given, `-N` is a process group.
                if not after_ddash and not signal_seen:
                    signal_seen = True
                else:
                    out.groups.append(int(body))
            else:
                signal_seen = True  # -TERM, -SIGKILL, --timeout=...
            continue
        if token.startswith('%'):
            continue  # job spec: shell-local, never a foreign process
        if token.isdigit():
            out.pids.append(int(token))
            continue
        out.unresolved.append(token)


#: The only exit this rule has, so it carries the working idiom rather than just
#: a refusal (`issues/21`: a deny with no way through gets routed around).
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
    """Does this operand name `app.db`, however it is spelled?

    Basename only, and quotes stripped, so `'app.db'`, `./app.db`,
    `.worktrees/x/app.db` and an absolute path all answer the same. A token
    carrying a `$` or a backtick is left alone: only the shell knows what it
    expands to, and denying on a guess is how a guard starts denying
    `cp app.db $SCRATCH/copy.db`, which is the procedure CLAUDE.md prescribes.
    That gap is real and is named in this module's docstring.
    """
    if _is_dynamic(token):
        return False
    return token.strip('\'"').rpartition('/')[2] in PROTECTED_NAMES


def _db_redirect_targets(command: str) -> list[str]:
    """Return output-redirection targets, ignoring quoted example text.

    The lexer intentionally removes redirections before parsing command
    arguments, so the DB rule needs a small quote-aware pass of its own. A raw
    regex would mistake ``echo 'example: > app.db'`` for a write to the DB.
    ``>&`` is a file-descriptor duplication, not a pathname, and is skipped.
    """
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
        # `>|` is the same write with noclobber overridden, so the target is a
        # pathname just as it is after `>`. Missed until review (two-clients/06):
        # `cat x >| app.db` was allowed while `cat x > app.db` was denied.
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
    """Would this `sqlite3` invocation be able to write?

    Yes unless every statement it was handed is a read. No statement at all is
    an interactive shell, which can write, so that counts too. `-readonly` is
    taken at its word -- it is the flag that makes the answer no.
    """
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
    """The `find` flag that would destroy what it matched, or None.

    `-delete` on its own. The `-exec` family only when the command it runs is one
    the guard already treats as destroying -- `-exec ls {} \\;` is a read, and
    Decision 四 withdrew the practice of denying reads because a read and a write
    were hard to tell apart.
    """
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
    """`command`, then every suffix of it that starts at a word outside quotes.

    Decision 四. `timeout 5 rm app.db` has no token this parser can call the
    command name -- `5` sits where the name goes. Rather than guess (an arity
    table's errors are false positives, and skipping `-` tokens eats `rm -f`'s
    `-f`), hand every reading to the same judgement and let one of them be right.
    The real command line is always one of these suffixes, so nothing is lost, and
    extra readings can only add denials.

    **Word starts are taken outside quotes only.** Without that limit the suffix
    of `rg -n "rm app.db" docs/` at the quoted token's interior reads as a write,
    and this repo's documents are full of quoted example commands -- the reverse
    false positive that review one had to remove (`echo 'example: > app.db'`).
    Heredoc bodies are dropped first for the same reason they are dropped in
    `_lex`: they are an argument's contents, not command text.
    """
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
    """The write form any reading of this command uses against `app.db`, or None.

    Parseable write positions only, never "the name appears somewhere". The
    difference is the design: on the day this was written, dozens of correct
    commands named `app.db` -- `ls -la app.db`, `git ls-files`, the ticket
    itself -- and a guard that denies those is one that gets switched off,
    after which the file has neither a gate nor prose.
    """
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
            # Only the destination: the source end is the safe copy-away route,
            # and that is true of every member of this set -- which is why `mv` is
            # deliberately not one of them (Decision 七). Putting it back here
            # would re-allow `mv app.db /tmp/aside.db`, which empties the original.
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
            # A conjunction, and the second half is what keeps it from being a
            # "the name appears somewhere" rule: `find . -name app.db` and
            # `-print` are searches and stay allowed. The only real false
            # positive is deleting a copy that happens to be called `app.db` --
            # and `rm` has been denying that since this rule existed, which is
            # the point: two spellings of one operation, one answer.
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
                continue  # FOO=1 rm ... -- still at command position
            at_command = False
            name, args = token, []
            continue
        args.append(token)
    return verdict()


#: Decision 三 also added `_DB_PREFIX_REASON` and the rule name
#: `app-db-command-position-unknown`, for the verdict "the command name cannot be
#: located". Decision 四 removed both: `_readings` locates nothing and needs no
#: such verdict, and `rule-hits.log` is read to find out which criterion fired, so
#: a name that can never fire again is worse than not having it.
#:
#: Configurable as `protected_paths_reason` (`issues/95`). `issues/94` deliberately
#: left this one alone: it is not one of the 7 places that ticket templated, and
#: templating only the *name* inside it would have produced half-domain sentences
#: ("saves is the production database" makes no sense in a Godot install). This
#: whole paragraph is one argument, not a fill-in-the-blank -- a consumer who
#: forks a different repo forks the whole thing, `{form}` and all. The default
#: below is the sentence this repo prints today; a consumer editing seven values
#: no longer has to edit an eighth thing in `kill_guard.py`'s own source to get a
#: reason that matches their repo.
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


#: `git stash <sub>` where `<sub>` is read-only rather than undo-shaped
#: (`session-workflow/issues/158`'s acceptance criteria name exactly these two).
_RESTORE_READONLY_STASH = frozenset({'list', 'show'})

#: `git clean` flags that mean "print what would be removed, remove nothing".
_CLEAN_DRY_RUN_FLAGS = frozenset({'-n', '--dry-run'})


def _is_clean_dry_run(rest: list[str]) -> bool:
    """Whether `git clean <rest>` is a preview, not a deletion.

    `session-workflow/issues/158`'s bounce: the review leg's own test used
    the destructive `git clean -fd`, so the read-only spelling never went
    through a test and the guard denied `git clean -n`/`--dry-run` too --
    the same "blocks a correct cleanup" failure CLAUDE.md already names for
    `git stash list`/`show`. A dry-run flag must be the *only* flag: mixing
    one in with a destructive flag (`git clean -n -fd`) is not a preview
    anymore, so any other flag falls through to a deny.
    """
    saw_dry_run = False
    for token in rest:
        if not token.startswith('-'):
            continue
        if token in _CLEAN_DRY_RUN_FLAGS:
            saw_dry_run = True
            continue
        return False
    return saw_dry_run

#: `git`'s own global flags that take a value, so `_git_invocation` below can
#: walk past them to find the subcommand. Enumerated, not derived -- same
#: caveat as `KILL_WORDS`/`FLAGS_WITH_VALUES` above: an unlisted one with its
#: own value would make the following token misread as the subcommand.
_GIT_GLOBAL_VALUE_FLAGS = frozenset({'-c', '--git-dir', '--work-tree', '--namespace'})


def _git_invocation(args: list[str]) -> tuple[str | None, list[str], str | None]:
    """`git`'s own argv split into (subcommand, subcommand's args, `-C` target).

    `-C <path>` is the one global flag CLAUDE.md's own integration order tells
    every leg to use ("整段一律用 `git -C <絕對路徑>`"), so it is read out
    explicitly rather than folded into the walked-past flags below.
    """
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
    """The `git <subcommand>` form CLAUDE.md names as undo-shaped, or None.

    Named, not derived -- same caveat as every enumeration in this module: the
    five spellings `session-workflow/issues/158` names are `git stash`
    (anything but `list`/`show`), `git checkout -- `/`git checkout <ref> -- `,
    `git restore`, `git reset --hard`, `git clean`. A bare `git checkout
    <branch>` (no `--`) switches branches rather than discarding anything, so
    it is deliberately not one of these.
    """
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
    """`'main'` or `'worktree'` for `directory` (`None` = this process's own cwd).

    The same comparison `main_tree_guard.sh` makes for `Write`/`Edit`: a
    worktree's top-level is never the directory holding the repository's
    *common* git dir, and the main tree's top-level always is. `git status`
    cannot answer this -- a clean main tree and an untouched worktree look
    identical (CLAUDE.md〈我在哪一棵樹〉) -- but this reads where the
    repository lives, not what is in it. `None` on anything unresolvable
    (not a git repo, `git` missing, timeout): fail open, same as every other
    guard here -- a broken check must not become a block.
    """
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
    """The form of a git "undo" invocation that targets the main tree, or None.

    A conjunction, deliberately: these commands are ordinary and correct
    inside a worktree (CLAUDE.md's own integration order uses them), so only
    the pairing -- an undo-shaped subcommand *and* a target resolving to the
    main tree -- is the defect (`session-workflow/issues/158`). `cwd` is the
    ambient directory to use when the command carries no `git -C` of its own
    (`None` means "this process's real cwd", which is what the real hook uses
    at runtime; tests pass an explicit path so the check does not depend on
    where pytest itself happens to be running).
    """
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
                continue  # FOO=1 git ... -- still at command position
            at_command = False
            name, args = token, []
            continue
        args.append(token)
    return verdict()


def evaluate(command: str, protected: list[Protected], *, cwd: str | None = None) -> Decision | None:
    """A `Decision` when the command would signal a protected process, else None."""
    written = db_write(command)
    if written is not None:
        # One rule name, because there is one criterion again: `app.db` is a write
        # target in some reading of this line. Named after the criterion (issues/51).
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
    """Field 22 of /proc/<pid>/stat: when this process started, in clock ticks.

    The session registry stores the same number as `procStart`, which is what
    makes "is pid N still that session" answerable instead of assumed.
    """
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except OSError:
        return None
    # comm (field 2) is parenthesised and may itself contain spaces or ')'.
    after_comm = stat.rpartition(')')[2].split()
    try:
        return after_comm[19]  # field 22, counting the two fields before it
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
            continue  # process is gone
        recorded = record.get('procStart')
        if recorded is not None and str(recorded) != started:
            continue  # same number, different process
        name = record.get('name') or 'claude'
        session = str(record.get('sessionId', ''))[:8]
        out.append(Protected(pid=pid, pgid=_pgid(pid), label=f'{name} (claude session {session})'))
    return out


def _ancestors(pid: int) -> list[Protected]:
    """The caller's parent chain: the session, and the editor server above it.

    Not the process itself -- a hook killing its own pid is the caller's business.
    """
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
        pass  # the log is evidence, not a dependency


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
        # LOG_PATH above records every call and lives under /tmp; this records
        # only the catches, in the repo, where the 2026-08-14 rule review will
        # look for them (session-workflow/issues/13). Each rule under its own
        # name: "the guard fired" says nothing about which half is earning its
        # keep, and that review has to be able to retire one without the other.
        record('kill_guard.py', decision.rule)
        response['hookSpecificOutput'] = {
                    'hookEventName': 'PreToolUse',
                    'permissionDecision': decision.permission,
                    'permissionDecisionReason': decision.reason,
        }
        return json.dumps(response, ensure_ascii=False)
    except Exception as error:  # noqa: BLE001 -- bounded failure, see below
        # A broken guard must not stop the agent from running commands, and must
        # not fail silently either: a silent no-op is indistinguishable from a
        # guard that is working, which is the failure mode this repo keeps hitting.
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
