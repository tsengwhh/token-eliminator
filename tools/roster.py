#!/usr/bin/env python3
#: usage: ./.protocol/tools/roster.py
#: role: cli, lib
"""Which sessions are running right now, and how each one's role was decided.

`session-workflow/issues/11` created this to replace a written roster with a
derived one, and P4 (`push-lifecycle/issues/07`) cut it in half. What is gone is
everything about **slots**: the claim records, the `flock` per address, the fired
traces, `--my-slots`, `--record-claim`, `--release`. Those existed to answer "who
holds which inbox and is anyone listening", and after P4 nothing holds an inbox --
one address is left and no watcher waits on it.

**What stays is identity, and the plan's own deletion list contradicted itself
here** (measured 2026-08-15): it said to delete `list_claude_sessions.py` and to
keep `identity_cause()`, but the second is built on the first --
`identity_cause` -> `session_pid` -> `ancestor_chain`, and `_display_name` ->
`sessions`. So that module survives, the deletion is 181 lines smaller than
planned, and this paragraph is the reason rather than an oversight.

**Nothing here reads a declared list.** Every answer comes from `/proc` or from
the client's own session registry. That was the point when it replaced a line of
prose in QUEUE.md that named two sessions which no longer existed, and it is still
the point: `Actor:` needs to know which session did something, and a one-shot PUSH
leg has no slot to be named by.
"""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from list_claude_sessions import ancestor_chain  # noqa: E402
from list_claude_sessions import sessions as registered_sessions  # noqa: E402
from session_role import resolve_role  # noqa: E402

#: Kept under its old name because `board.py` reads it: the PUSH stage locks live
#: beside what the slot locks used to, and `_holders` is still the probe that
#: answers "is anything holding this lock right now".
STATE_DIR = Path((os.environ.get('XDG_RUNTIME_DIR') or '/tmp').rstrip('/')) / 'claude-inbox-watch'
SESSION_REGISTRY = Path.home() / '.claude' / 'sessions'
from protocol_roots import repo_root  # noqa: E402
REPO_ROOT = repo_root()


#: The `comm` of a process that *is* a session. Named, never inferred: "any CLI
#: counts" would let any process declare itself a session, and an unknown
#: client's failure is an empty answer somebody notices immediately
#: (`two-clients/issues/01`).
#:
#: A literal, and deliberately not overridable: an injectable list is the same
#: hole wearing a test's clothes. The tests build real processes from renamed
#: copies of `bash` instead, because Linux takes `comm` from the executed
#: filename.
CLIENT_COMMS = ('claude', 'codex')
IDENTITY_ENDPOINTS = ('relay', 'sessionleader', 'init')

#: What every entry point prints when the state directory cannot be read. One
#: string, because a reader who meets it in `roster.py` and again from
#: `inbox_watch.sh` is meeting the same fact.
UNREADABLE_STATE = (
    '讀不到槽位狀態目錄——這不等於「沒有主人」（two-clients/issues/04）。\n'
    '  一個看不見主人的 client 會合法認領已經有主的槽，於是兩個 session 做同一張票。\n'
    f'  目錄：{STATE_DIR}'
)

#: A different problem from the one above, and it had to be said separately
#: (`session-workflow/issues/75`). On 2026-08-12 WSL2 came up with no login
#: session, `systemd-logind` never recreated `/run/user/1000`, and the inherited
#: `XDG_RUNTIME_DIR` still pointed there. `roster.py` answered `無主` for every
#: slot and `inbox_watch.sh` answered `這個槽已經有人在崗` -- two falsehoods
#: pointing opposite ways, and the empty `持有者:` line under the second one was
#: the tool admitting it did not know one line after asserting that it did.
#: `$XDG_RUNTIME_DIR` is absent and its own parent is a directory nobody here can
#: write -- the `/run/user` shape, and the only one where `enable-linger` is the
#: answer. Split out from a single message on 2026-08-13 (`issues/75`'s ruling):
#: one text was being printed for three different causes, and it named the cause
#: of only one of them. **A message that points at the wrong fix sends the reader
#: to run a command that cannot help**, which is this ticket's own subject.
NO_LOGIN_SESSION = (
    '槽位狀態目錄不存在，而且建不出來——這既不是「沒有主人」，也不是「這一槽有別人」。\n'
    '  沒有任何 session 能在崗，所以那兩句話都不成立（session-workflow/issues/75）。\n'
    f'  目錄：{STATE_DIR}\n'
    f'  $XDG_RUNTIME_DIR：{STATE_DIR.parent}（不存在）\n'
    f'  上一層：{STATE_DIR.parent.parent}（存在，但這個使用者寫不進去）\n'
    '  成因：這次開機沒有登入 session，systemd-logind 沒有重建 $XDG_RUNTIME_DIR，\n'
    '  而它的上一層是 root 的，所以連建都建不起來。\n'
    '  唯一讓它不再發生的修法：sudo loginctl enable-linger "$USER"\n'
    '  臨時解：開一個正常的登入 session。\n'
    '  刻意不自動落回 /tmp：目錄回來之後兩邊都會認為自己擁有同一槽，\n'
    '  而命名空間分裂比沒有 watcher 更糟（issues/75 第 2 項）。'
)

#: `$XDG_RUNTIME_DIR` is set to something that simply is not there, and nothing
#: about logind explains it. The common way to reach this is a script or an
#: experiment that points the variable at a path it never created -- and telling
#: that reader to run `enable-linger` wastes their time on the wrong layer.
#:
#: **Do not add a sentence saying this branch deliberately omits `enable-linger`.**
#: The first draft did, and it contains the string, so to a grep -- and to
#: `test_a_runtime_dir_that_is_merely_absent_does_not_blame_logind` -- it read
#: exactly like the branch that recommends it. A message explaining what it is not
#: saying is a message that says it.
MISSING_RUNTIME_PATH = (
    '$XDG_RUNTIME_DIR 指到一個不存在的路徑，所以槽位狀態無法作答\n'
    '  ——這不是「沒有主人」，也不是「這一槽有別人」（session-workflow/issues/75）。\n'
    f'  $XDG_RUNTIME_DIR：{STATE_DIR.parent}（不存在）\n'
    f'  想找的目錄：{STATE_DIR}\n'
    '  這通常是腳本或實驗把變數指到一個沒建出來的路徑——**先看那個變數的值對不對**。\n'
    '  不作答而不是落回 /tmp：認不出來的環境裡自己選一個地方寫狀態，\n'
    '  會在原本那個路徑出現之後造成命名空間分裂（issues/75 第 2 項）。'
)


def _comm(pid: int) -> str | None:
    try:
        return Path(f'/proc/{pid}/comm').read_text().strip()
    except OSError:
        return None

def _cmdline(pid: int) -> list[str]:
    """The live argv of a client, without reading any client-owned state."""
    try:
        raw = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return []
    return [part.decode(errors='replace') for part in raw.split(b'\0') if part]

def _display_name(pid: int, names: dict[int, str]) -> str:
    """A human-readable identity, with no invented Codex panel name.

    Claude owns the panel-name registry, so an actual Claude title remains the
    preferred display. Codex has no equivalent title in its session transcript;
    its executable command line is the only live, client-independent distinction
    available here. The kind is deliberately visible, and unknown command lines
    stay visibly unknown rather than collapsing into the generic ``Codex`` label.
    """
    name = names.get(pid) or ''
    if name:
        return name
    if _comm(pid) != 'codex':
        return '<未命名>'
    command = ' '.join(_cmdline(pid))
    if 'openai.chatgpt' in command:
        return 'Codex (VS Code)'
    if '@openai/codex' in command:
        return 'Codex (CLI)'
    return 'Codex (unknown)'

def session_pid(start: int | None = None) -> int | None:
    """The session a process belongs to: the nearest client up its ancestry.

    Derived, never declared. A session runs its tools inside its own shell, so
    walking up from any tool -- or from a watcher, via `start` -- reaches the
    client process that is the session. `None` when there is no client up there:
    silence beats guessing, because a gate acting on a slot it merely assumes is
    its own is worse than one that misses (`session-workflow/issues/18`).

    **Nearest, not "any in the chain".** Start Codex from a shell inside a Claude
    session and both are ancestors; the slot belongs to Codex, which is running
    the tool. The previous derivation intersected the chain with
    `~/.claude/sessions/` and so answered Claude every time -- silently, and only
    for Claude, since Codex writes no such registry (`two-clients/issues/01`).

    Replacing that lookup is what lets a second client in at all: Codex's
    transcripts are archived by date, hold a uuid and no pid, and survive the
    process, so they cannot answer "is pid N a live session" -- the only question
    ever asked here.
    """
    for pid in ancestor_chain(start):
        if _comm(pid) in CLIENT_COMMS:
            return pid
    return None

def identity_cause(start: int | None = None) -> str:
    """Explain why the current process does or does not have a client identity.

    ``orphaned`` means the ancestry reaches a known session supervisor without
    finding Claude or Codex. ``unaffiliated`` is everything else. A client is
    reported as ``identified``; its panel-name status belongs to ``--me`` and is
    intentionally a separate question.
    """
    chain = ancestor_chain(start)
    if any(_comm(pid) in CLIENT_COMMS for pid in chain):
        return 'identified'
    terminal = _comm(chain[-1]) if chain else None
    if terminal and terminal.lower().startswith(IDENTITY_ENDPOINTS):
        return 'orphaned'
    return 'unaffiliated'

def _proc_start(pid: int) -> str | None:
    """Field 22 of `/proc/<pid>/stat`: when this process started, in clock ticks.

    The same field `kill_guard.py` compares against the registry's `procStart`,
    and for the same reason: a pid on its own is a claim about the past, and pids
    get reused.
    """
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except OSError:
        return None
    # comm (field 2) is parenthesised and may itself contain spaces or ')'.
    after_comm = stat.rpartition(')')[2].split()
    try:
        return after_comm[19]
    except IndexError:
        return None

def _process_started_at(pid: int) -> float | None:
    """When this process started, in epoch seconds.

    `_proc_start` above returns the same field as an opaque token, which is all
    identity needs. Here it has to be compared against a commit date, so the
    ticks are resolved against the machine's boot time.
    """
    ticks = _proc_start(pid)
    if ticks is None:
        return None
    try:
        boot_line = next(
            line for line in Path('/proc/stat').read_text().splitlines()
            if line.startswith('btime ')
        )
        boot = float(boot_line.split()[1])
    except (OSError, StopIteration, ValueError, IndexError):
        return None
    return boot + float(ticks) / os.sysconf('SC_CLK_TCK')

def state_unusable_reason() -> str | None:
    """Why the slot state cannot be trusted, or `None` when it can.

    Three answers, not two, and the third one is why this function exists rather
    than a boolean:

        the directory is absent but creatable   -> fine, every slot really is free
        absent and *not* creatable             -> `UNUSABLE_STATE`
        present but a claim cannot be read     -> `UNREADABLE_STATE`

    **The predicate is creatability, not existence**, and that is what keeps this
    compatible with `two-clients/issues/04`. Its ruling table says
    `目錄不存在(全新環境) | 無主 | 無主——這是對的,不要動`: a first run legitimately
    has no state directory. Absent *and* uncreatable is not a first run, it is a
    broken environment -- and that distinction is a pure read, so nothing here
    creates the directory (`board.py` calls this and is documented as writing
    nothing).
    """
    if not STATE_DIR.exists():
        runtime = STATE_DIR.parent
        if runtime.is_dir():
            if not os.access(runtime, os.W_OK | os.X_OK):
                return UNWRITABLE_RUNTIME
        elif (runtime.parent.is_dir()
              and not os.access(runtime.parent, os.W_OK | os.X_OK)):
            # The `/run/user` shape: logind never rebuilt the directory and the
            # level above it is root's, so it cannot be built here either.
            return NO_LOGIN_SESSION
        else:
            return MISSING_RUNTIME_PATH
    # P4 removed the second half of this check with the claims it read. What is
    # left is the environment question -- can this directory be trusted at all --
    # and that is the half `board.py` asks before printing the PUSH locks.
    # `.exists()` first: the branch above already accepted "absent but creatable"
    # as fine, and `os.access` on a path that is not there answers False -- so
    # without this guard a first run on a clean machine reports that it cannot read
    # a directory nobody has created yet. Measured while writing P4: `board.py`
    # exited 2 on a fixture whose runtime directory was deliberately empty.
    if STATE_DIR.exists() and not os.access(STATE_DIR, os.R_OK | os.X_OK):
        return UNREADABLE_STATE
    return None

def _holders_of(locks: list[Path]) -> dict[Path, list[int]]:
    """pids holding each lock open, from ONE walk of `/proc/*/fd`
    (`issues/327`: one walk per lock was 1.7 s for 88 locks)."""
    targets = {(str(lock.resolve()) if lock.exists() else str(lock)): lock for lock in locks}
    found: dict[Path, set[int]] = {lock: set() for lock in locks}
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            for fd in (proc / 'fd').iterdir():
                try:
                    lock = targets.get(os.readlink(fd))
                except OSError:
                    continue
                if lock is not None:
                    found[lock].add(int(proc.name))
        except OSError:
            continue
    return {lock: sorted(pids) for lock, pids in found.items()}


def _holders(lock: Path) -> list[int]:
    """pids with this lock file open. Mirrors what inbox_watch.sh's own scan does."""
    return _holders_of([lock])[lock]

def _session_names() -> dict[int, str]:
    try:
        entries = registered_sessions()
    except Exception:  # noqa: BLE001 -- a display detail must not break a query
        return {}
    names: dict[int, str] = {}
    for record in entries:
        try:
            pid = int(record['pid'])
        except (ValueError, KeyError, TypeError):
            continue
        names[pid] = '' if record.get('renamed') is False else str(record.get('name') or '')
    return names

def _environ_of(pid: int) -> dict:
    try:
        raw = Path(f'/proc/{pid}/environ').read_bytes()
    except OSError:
        return {}
    env = {}
    for item in raw.split(b'\0'):
        if b'=' in item:
            key, _, value = item.partition(b'=')
            env[key.decode(errors='replace')] = value.decode(errors='replace')
    return env

def _process_cmdline(pid: int) -> str:
    try:
        return Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
    except OSError:
        return ''

def client_pids() -> set[int]:
    """Every live process that is a client, and therefore a session.

    The scan is over `/proc` and matches `comm` against `CLIENT_COMMS`. A `claude`
    must also be in Claude Code's own registry (`sessions/<pid>.json`) or carry
    `CLAUDE_PUSH_TICKET` (a PUSH leg): the `--claude-in-chrome-mcp` helper shares
    the `comm` and is no session (`issues/259`). `codex` counts by `comm` alone.
    """
    try:
        registered = {int(r['pid']) for r in registered_sessions()}
    except Exception:  # noqa: BLE001 -- an unreadable registry must not hide sessions
        registered = None
    found: set[int] = set()
    try:
        entries = list(Path('/proc').iterdir())
    except OSError:  # pragma: no cover - a roster that crashes reports nothing
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        comm = _comm(pid)
        if comm not in CLIENT_COMMS:
            continue
        if (comm == 'claude' and registered is not None and pid not in registered
                and 'CLAUDE_PUSH_TICKET' not in _environ_of(pid)):
            continue
        found.add(pid)
    return found

@dataclass
class SessionState:
    pid: int
    panel_name: str
    role: str
    role_source: str

def live_sessions() -> list[SessionState]:
    """Client processes that are still running, with the role each resolves to.

    Enumerated from `/proc` rather than from `~/.claude/sessions/`, for the same
    reason `session_pid` stopped reading it: only one of the two clients writes
    it, so a registry-driven roster cannot see Codex at all
    (`two-clients/issues/01`).

    The registry keeps exactly one job here -- the Claude **panel name**, which is
    the one thing `/proc` cannot supply. Codex has no panel name, so its row shows
    none; an invented one would be the stale identity this whole tool exists to
    stop. The *role* is recomputed through the same function the session itself
    uses, so this cannot disagree with what a session believes about itself.
    """
    try:
        # The registry's own `name` is derived from the working directory and
        # never changes when a session is renamed, which is exactly the stale
        # identity this tool exists to stop repeating -- so read `renamed` too.
        names = _session_names()
    except Exception:  # noqa: BLE001 -- a display detail must not break the scan
        names = {}
    out: list[SessionState] = []
    for pid in sorted(client_pids()):
        name = names.get(pid, '')
        # The environment of *that* session, not of this process: the role a
        # session resolves to depends on how it was launched.
        env = _environ_of(pid)
        # issues/217, Decision 6: `self_pid=pid` -- that listed session's own
        # pid, not this roster's. Left at `resolve_role`'s default (which
        # calls `session_pid()`, meaning "whoever is running roster.py right
        # now"), every row but the caller's own would compare the
        # `decider.pid` holder against the wrong pid and misreport a live
        # holder as a foreign one.
        decision = resolve_role(name, env=env, self_pid=pid)
        out.append(SessionState(pid, _display_name(pid, names), decision.role, decision.source))
    return out


def _format_idle(seconds: float) -> str:
    """`<分>m` under an hour, `<時>h` from an hour on (`issues/251`)."""
    minutes = max(0, int(seconds // 60))
    return f'{minutes}m' if minutes < 60 else f'{minutes // 60}h'


def activity_columns(pid: int, now: float, claude_home: Path | None = None) -> tuple[str, str]:
    """`(idle, quota)` for one session, or `('?', '?')` when its transcript
    cannot be found -- a display column never fails the roster (`issues/251`).

    Reuses `quota_state`: the transcript locator and the rate-limit judgement
    both live there, and this adds neither. Only this session's own transcript
    counts (`_from_transcript`, not `quota_state()`): `push_driver`'s
    `paused_until` pauses the dispatcher, not a session (issues/251, decider).
    A limit is reported only while `resets_at` is still ahead; a last assistant
    entry that *is* a rate limit but no longer limits reads as "reset, waiting".
    Imported here, not at the top: `--identity-cause` is called from gates that
    run in trees which may not carry `quota_state.py`.
    """
    import list_claude_sessions
    import quota_state
    saved_home = list_claude_sessions.CLAUDE_HOME
    try:
        transcript = quota_state.session_transcript(claude_home, pid)
        if transcript is None:
            return '?', '?'
        idle = _format_idle(now - transcript.stat().st_mtime)
        hit = quota_state._from_transcript(transcript, now)
        if hit:
            until = datetime.fromtimestamp(hit[0]).strftime('%H:%M')
            return idle, f'limited until {until}'
        last = quota_state.last_assistant(transcript)
        if last and last.get('error') == 'rate_limit':
            return idle, 'reset, waiting'
        return idle, '-'
    except OSError:
        return '?', '?'
    finally:
        list_claude_sessions.CLAUDE_HOME = saved_home


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Which client sessions are running.')
    parser.add_argument('--identity-cause', action='store_true')
    parser.add_argument('--state-readable', action='store_true')
    parser.add_argument('--claude-home', type=Path, default=None)
    parser.add_argument('--now', type=float, default=None)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.claude_home is not None:
        import list_claude_sessions
        list_claude_sessions.CLAUDE_HOME = args.claude_home
    now = time.time() if args.now is None else args.now
    if args.identity_cause:
        print(identity_cause())
        return 0
    if args.state_readable:
        # Non-zero rather than a printed verdict: a shell that has to parse prose
        # is a shell that misreads it. `board.py` calls the function directly.
        reason = state_unusable_reason()
        if reason is None:
            return 0
        print(reason, file=sys.stderr)
        return 3

    unusable = state_unusable_reason()
    if unusable is not None:
        print(unusable, file=sys.stderr)

    sessions = live_sessions()
    if not sessions:
        print('沒有在跑的 client session（或這個環境看不到它們的 /proc）')
        return 0
    print('在跑的 session（角色用與 session 自己相同的判定函式重算）')
    for state in sessions:
        name = state.panel_name or '<未命名>'
        idle, quota = activity_columns(state.pid, now, args.claude_home)
        print(f'  pid {state.pid:<8} {name:<28} role={state.role:<10} 依據={state.role_source}'
              f'  idle={idle} quota={quota}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
