#!/usr/bin/env python3
#: usage: ./.protocol/tools/roster.py
#: role: cli, lib
"""Which sessions are running right now, and how each one's role was decided."""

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

STATE_DIR = Path((os.environ.get('XDG_RUNTIME_DIR') or '/tmp').rstrip('/')) / 'claude-inbox-watch'
SESSION_REGISTRY = Path.home() / '.claude' / 'sessions'
from protocol_roots import repo_root  # noqa: E402
REPO_ROOT = repo_root()


CLIENT_COMMS = ('claude', 'codex')
IDENTITY_ENDPOINTS = ('relay', 'sessionleader', 'init')

UNREADABLE_STATE = (
    '讀不到槽位狀態目錄——這不等於「沒有主人」（two-clients/issues/04）。\n'
    '  一個看不見主人的 client 會合法認領已經有主的槽，於是兩個 session 做同一張票。\n'
    f'  目錄：{STATE_DIR}'
)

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
    """A human-readable identity, with no invented Codex panel name."""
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
    """The session a process belongs to: the nearest client up its ancestry."""
    for pid in ancestor_chain(start):
        if _comm(pid) in CLIENT_COMMS:
            return pid
    return None

def identity_cause(start: int | None = None) -> str:
    """Explain why the current process does or does not have a client identity."""
    chain = ancestor_chain(start)
    if any(_comm(pid) in CLIENT_COMMS for pid in chain):
        return 'identified'
    terminal = _comm(chain[-1]) if chain else None
    if terminal and terminal.lower().startswith(IDENTITY_ENDPOINTS):
        return 'orphaned'
    return 'unaffiliated'

def _proc_start(pid: int) -> str | None:
    """Field 22 of `/proc/<pid>/stat`: when this process started, in clock ticks."""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except OSError:
        return None
    after_comm = stat.rpartition(')')[2].split()
    try:
        return after_comm[19]
    except IndexError:
        return None

def _process_started_at(pid: int) -> float | None:
    """When this process started, in epoch seconds."""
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
    """Why the slot state cannot be trusted, or `None` when it can."""
    if not STATE_DIR.exists():
        runtime = STATE_DIR.parent
        if runtime.is_dir():
            if not os.access(runtime, os.W_OK | os.X_OK):
                return UNWRITABLE_RUNTIME
        elif (runtime.parent.is_dir()
              and not os.access(runtime.parent, os.W_OK | os.X_OK)):
            return NO_LOGIN_SESSION
        else:
            return MISSING_RUNTIME_PATH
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
    """Every live process that is a client, and therefore a session."""
    try:
        registered = {int(r['pid']) for r in registered_sessions()}
    except Exception:  # noqa: BLE001 -- an unreadable registry must not hide sessions
        registered = None
    found: set[int] = set()
    try:
        entries = list(Path('/proc').iterdir())
    except OSError:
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
    """Client processes that are still running, with the role each resolves to."""
    try:
        names = _session_names()
    except Exception:  # noqa: BLE001 -- a display detail must not break the scan
        names = {}
    out: list[SessionState] = []
    for pid in sorted(client_pids()):
        name = names.get(pid, '')
        env = _environ_of(pid)
        decision = resolve_role(name, env=env, self_pid=pid)
        out.append(SessionState(pid, _display_name(pid, names), decision.role, decision.source))
    return out


def _format_idle(seconds: float) -> str:
    """`<分>m` under an hour, `<時>h` from an hour on (`issues/251`)."""
    minutes = max(0, int(seconds // 60))
    return f'{minutes}m' if minutes < 60 else f'{minutes // 60}h'


def activity_columns(pid: int, now: float, claude_home: Path | None = None) -> tuple[str, str]:
    """`(idle, quota)` for one session, or `('?', '?')` when its transcript
    cannot be found -- a display column never fails the roster (`issues/251`)."""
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
