#!/usr/bin/env python3
#: role: lib
"""Which role this session has, and which layer decided it."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import fcntl
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()

DECIDER = 'decider'
IMPLEMENTER = 'implementer'
REMOTE = 'remote'
ADDRESSES = (DECIDER,)

PUSH = 'push'

OWNER_VALUES = (*ADDRESSES, PUSH)

STAGE_OPEN = 'open'
STAGE_IMPLEMENT = 'implement'
STAGE_REVIEW = 'review'
STAGE_CLOSE = 'close'
STAGE_PARKED = 'parked'
STAGE_CLOSED = 'closed'
STAGES = (STAGE_OPEN, STAGE_IMPLEMENT, STAGE_REVIEW, STAGE_CLOSE, STAGE_PARKED, STAGE_CLOSED)

STATUS_TO_STAGE = {
    'draft': STAGE_OPEN,
    'ready-for-agent': STAGE_IMPLEMENT,
    'needs-review': STAGE_REVIEW,
    'needs-close': STAGE_CLOSE,
    'needs-triage': STAGE_CLOSE,
    'ready-for-human': STAGE_PARKED,
    'needs-info': STAGE_PARKED,
    'resolved': STAGE_CLOSED,
    'wontfix': STAGE_CLOSED,
}

_DECIDER_NAME_MARKERS = ('decider', '裁決')
_VALID_ROLES = (DECIDER, IMPLEMENTER, REMOTE)


@dataclass(frozen=True)
class RoleDecision:
    role: str
    source: str
    panel_name: str | None

    @property
    def is_default(self) -> bool:
        return self.source == 'default'

    def describe(self) -> str:
        if self.source.startswith('env-conflict:'):
            label = f'環境變數衝突（{self.source.removeprefix("env-conflict: ")}）'
        elif self.source.startswith('env:'):
            label = f'{self.source.removeprefix("env:")} 環境變數'
        elif self.source == 'default-loop':
            label = '預設（decider_loop 在跑，沒有明示）'
        elif self.source.startswith('default-held-by:'):
            holder_pid = self.source.removeprefix('default-held-by:')
            label = f'預設（decider 由 pid {holder_pid} 持有）'
        else:
            label = {
                'panel-name': f'面板名字（{self.panel_name}）含 decider／裁決',
                'default': '預設（前兩層都沒命中）',
            }[self.source]
        return f'{self.role}（依據：{label}）'


def panel_name() -> str | None:
    """The name the user typed, or None before the rename lands in the transcript."""
    override = os.environ.get('CLAUDE_SESSION_PANEL_NAME')
    if override is not None:
        return override or None
    try:
        out = subprocess.run(
            ['.venv/bin/python', 'tools/lib/list_claude_sessions.py', '--me'],
            cwd=REPO, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    name = out.stdout.strip()
    return name or None


def _decider_pid_file() -> Path:
    """Where the first-come decider's claim lives."""
    override = os.environ.get('CLAUDE_DECIDER_PID_FILE')
    if override:
        return Path(override)
    runtime = (os.environ.get('XDG_RUNTIME_DIR') or '/tmp').rstrip('/')
    try:
        import repo_scope
        scope = f'-{repo_scope.repo_scope_id(REPO)}'
    except ImportError:
        scope = ''
    return Path(runtime) / f'claude-push-one{scope}' / 'decider.pid'


def decider_loop_lock_file() -> Path:
    """`decider_loop`'s singleton lock (`decider_loop.runtime_dir() / 'loop.lock'`)."""
    override = os.environ.get('CLAUDE_DECIDER_LOOP_LOCK')
    if override:
        return Path(override)
    from repo_scope import repo_scope_id
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    return runtime / f'claude-decider-loop-{repo_scope_id(REPO)}' / 'loop.lock'


def decider_loop_running() -> bool:
    """True while a live `decider_loop` holds its lock (`issues/341`)."""
    try:
        handle = decider_loop_lock_file().open('r')
    except OSError:
        return False
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        handle.close()
    return False


def remote_chat_running() -> bool:
    """True while a live `remote_chat` holds its lock (issues/485); probed like `decider_loop_running`."""
    from repo_scope import repo_scope_id
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    try:
        handle = (runtime / f'claude-remote-chat-{repo_scope_id(REPO)}' / 'loop.lock').open('r')
    except OSError:
        return False
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        handle.close()
    return False


def _decider_lease_file() -> Path:
    """Agent-neutral claim, alongside the legacy PID record by default."""
    override = os.environ.get('DECIDER_LEASE_FILE')
    return Path(override) if override else _decider_pid_file().with_name('decider.lease')


def _read_decider_lease() -> dict[str, str]:
    path = _decider_lease_file()
    if not path.exists():
        record = _read_decider_pid_file(_decider_pid_file())
        return ({'pid': f'{record[0]}\t{record[1]}', 'agent': 'claude'}
                if record is not None else {})
    try:
        return dict(line.split('\t', 1) for line in path.read_text(encoding='utf-8').splitlines())
    except (OSError, ValueError):
        return {}


def _write_decider_lease(pid: int, ticks: str, now: float, *, refresh: bool = False) -> None:
    """Replace atomically; an existing holder refreshes only its heartbeat."""
    data = _read_decider_lease() if refresh else {}
    if not refresh or not _decider_lease_file().exists():
        data = {'holder_kind': 'interactive',
                'agent': os.environ.get('DECIDER_AGENT') or 'claude',
                'pid': f'{pid}\t{ticks}', 'thread': ''}
    data['heartbeat'] = str(int(now))
    path = _decider_lease_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.tmp{os.getpid()}')
    tmp.write_text(''.join(f'{key}\t{value}\n' for key, value in data.items()), encoding='utf-8')
    os.replace(tmp, path)
    _decider_pid_file().unlink(missing_ok=True)


def _read_decider_pid_file(path: Path) -> tuple[int, str] | None:
    """Parse one `<pid>\\t<ticks>` line, or `None` when there is nothing"""
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return None
    line = text.strip('\n')
    if '\t' not in line:
        return None
    pid_text, _, ticks = line.partition('\t')
    try:
        return int(pid_text), ticks
    except ValueError:
        return None


def _decider_holder() -> int | None:
    """The pid holding the lease (or legacy PID record), or `None` if free."""
    data = _read_decider_lease()
    try:
        pid_text, ticks = data['pid'].split('\t', 1)
        pid = int(pid_text)
    except (KeyError, ValueError):
        return None
    from roster import _proc_start
    if _proc_start(pid) != ticks:
        return None
    return pid


def _write_decider_pid_file(path: Path, pid: int, ticks: str) -> None:
    """Atomic write: a temp file in the same directory, then `os.replace`, so
    a reader never observes a half-written record (Decision 4)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.tmp{os.getpid()}')
    tmp.write_text(f'{pid}\t{ticks}\n', encoding='utf-8')
    os.replace(tmp, path)


def _env_role_layer(environ: dict) -> tuple[str | None, str | None]:
    """Layer 1's role, and -- when the two variables conflict -- why."""
    new_value = str(environ.get('SESSION_ROLE', '') or '').strip().lower()
    legacy_value = str(environ.get('CLAUDE_SESSION_ROLE', '') or '').strip().lower()
    if new_value and legacy_value and new_value != legacy_value:
        conflict_source = (
            f'env-conflict: SESSION_ROLE={new_value}; '
            f'CLAUDE_SESSION_ROLE={legacy_value}'
        )
        return None, conflict_source
    if new_value in _VALID_ROLES:
        return new_value, None
    if legacy_value in _VALID_ROLES:
        return legacy_value, None
    return None, None


def _explicit_implementer_declaration() -> bool:
    """True when this session's own environment explicitly says `implementer`."""
    role, _conflict_source = _env_role_layer(os.environ)
    return role in (IMPLEMENTER, REMOTE)


def _explicit_decider_declaration(name: str | None) -> bool:
    """True when this session said it is the decider: the environment (layer 1)
    or a decider-marked panel name (layer 2). `issues/341`: the only two ways a
    session can say so while `decider_loop` runs."""
    role, _conflict_source = _env_role_layer(os.environ)
    if role == DECIDER:
        return True
    return any(marker in (name or '').lower() for marker in _DECIDER_NAME_MARKERS)


def _release_decider_lease() -> None:
    _decider_lease_file().unlink(missing_ok=True)
    _decider_pid_file().unlink(missing_ok=True)


def claim_decider(self_pid: int | None = None) -> str:
    """Declare this session the decider, unless a live one already holds it."""
    if (os.environ.get('CLAUDE_PUSH_TICKET') or '').strip():
        return ''
    if (os.environ.get('DECIDER_TURN') or '').strip():
        return ''
    if _explicit_implementer_declaration():
        return ''
    if decider_loop_running() and not _explicit_decider_declaration(panel_name()):
        if self_pid is None:
            from roster import session_pid
            self_pid = session_pid()
        if self_pid is not None and _decider_holder() == self_pid:
            _release_decider_lease()
            return 'decider_loop 在跑，本 session 放掉 decider 租約，裁決交給 decider_loop'
        return ''
    holder = _decider_holder()
    if self_pid is None:
        from roster import session_pid
        self_pid = session_pid()
    force = (os.environ.get('SESSION_ROLE') or '').strip().lower() == DECIDER
    other_live_holder = holder is not None and holder != self_pid
    if other_live_holder and not force:
        return f'decider 已由 pid {holder} 持有，本 session 為 implementer'
    if self_pid is None:
        return ''
    warning = ''
    if other_live_holder and force:
        warning = f'另一個活著的 decider（pid {holder}）被 SESSION_ROLE=decider 換手'
    from roster import _proc_start
    ticks = _proc_start(self_pid)
    if not ticks:
        return '本 session 的 /proc 讀不到 start ticks，無法宣告 decider'
    _write_decider_lease(self_pid, ticks, time.time(), refresh=holder == self_pid)
    return warning


def resolve_role(
    name: str | None = None, env: dict | None = None, self_pid: int | None = None
) -> RoleDecision:
    environ = os.environ if env is None else env
    new_value = str(environ.get('SESSION_ROLE', '') or '').strip().lower()
    legacy_value = str(environ.get('CLAUDE_SESSION_ROLE', '') or '').strip().lower()
    env_role, conflict_source = _env_role_layer(environ)
    if env_role is not None and env_role == new_value:
        source = 'env:SESSION_ROLE'
        if legacy_value:
            source = (
                f'env:SESSION_ROLE={new_value}; '
                f'CLAUDE_SESSION_ROLE={legacy_value}'
            )
        return RoleDecision(role=new_value, source=source, panel_name=name)
    if env_role is not None and env_role == legacy_value:
        return RoleDecision(
            role=legacy_value, source='env:CLAUDE_SESSION_ROLE', panel_name=name
        )
    lowered = (name or '').lower()
    if any(marker in lowered for marker in _DECIDER_NAME_MARKERS):
        source = f'{conflict_source} -> panel-name' if conflict_source else 'panel-name'
        return RoleDecision(role=DECIDER, source=source, panel_name=name)
    if conflict_source is None:
        holder = _decider_holder()
        if holder is not None:
            resolved_self = self_pid
            if resolved_self is None:
                from roster import session_pid
                resolved_self = session_pid()
            if resolved_self != holder:
                return RoleDecision(
                    role=IMPLEMENTER,
                    source=f'default-held-by:{holder}',
                    panel_name=name,
                )
        if holder is None and decider_loop_running():
            return RoleDecision(role=IMPLEMENTER, source='default-loop', panel_name=name)
    source = f'{conflict_source} -> default' if conflict_source else 'default'
    return RoleDecision(role=DECIDER, source=source, panel_name=name)


def _holder_activity(
    holder: int, now: float, claude_home: Path | None
) -> tuple[float | None, bool]:
    """`(idle_seconds, last_is_rate_limit)` for the holder's own transcript;"""
    import list_claude_sessions
    import quota_state
    saved_home = list_claude_sessions.CLAUDE_HOME
    try:
        transcript = quota_state.session_transcript(claude_home, holder)
        if transcript is None:
            return None, False
        idle = now - transcript.stat().st_mtime
        last = quota_state.last_assistant(transcript)
        return idle, bool(last and last.get('error') == 'rate_limit')
    except OSError:
        return None, False
    finally:
        list_claude_sessions.CLAUDE_HOME = saved_home


def _record_take_over(reason: str, old_holder: int | None, now: float) -> str | None:
    """Append one `stage=take-over` row to `legs.tsv`, in `seize.sh`'s format
    (ticket column `-`: a take-over belongs to no ticket). Returns an error
    text, or `None` on success."""
    try:
        from board_model import legs_tsv_path
    except ImportError:
        return 'board_model 不在這棵樹，寫不了 legs.tsv'
    from datetime import datetime
    stamp = datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds')
    clean = ' '.join(reason.split())
    old = f'old-holder-pid={old_holder}' if old_holder is not None else 'old-holder=none'
    run_id = f'take-over-{int(now)}-{os.getpid()}'
    row = (f'{stamp}\t-\ttake-over\tfinished\trun={run_id}\texit=0\twall=0'
           f'\tverify_wait=0\tagent=decider\t\treason={clean} ({old})\n')
    path = legs_tsv_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as handle:
            handle.write(row)
    except OSError as exc:
        return f'無法寫入 {path}：{exc}'
    return None


def take_over(
    reason: str,
    self_pid: int | None = None,
    claude_home: Path | None = None,
    now: float | None = None,
) -> tuple[int, str]:
    """Hand the decider lease to the caller when the holder is stuck (`issues/252`)."""
    import time
    now = time.time() if now is None else now
    if self_pid is None:
        from roster import session_pid
        self_pid = session_pid()
    if self_pid is None:
        return 2, '找不到本 session 的 client pid，無法換手（沉默優於猜測）'
    from roster import _format_idle, _proc_start
    ticks = _proc_start(self_pid)
    if not ticks:
        return 2, '本 session 的 /proc 讀不到 start ticks，無法換手'
    holder = _decider_holder()
    if holder == self_pid:
        return 0, f'本 session（pid {self_pid}）已經是 decider，不必換手'
    try:
        stale_hours = float(os.environ.get('CLAUDE_DECIDER_STALE_HOURS') or 2)
    except ValueError:
        stale_hours = 2.0
    if holder is None:
        basis = '沒有活著的持有者'
        facts = basis
    else:
        data = _read_decider_lease()
        agent = data.get('agent', 'claude')
        transcript_idle, limited = (None, False)
        if agent == 'claude':
            transcript_idle, limited = _holder_activity(holder, now, claude_home)
        try:
            heartbeat = int(data['heartbeat'])
        except (KeyError, ValueError):
            heartbeat = None
        idle = now - heartbeat if heartbeat is not None else transcript_idle
        activity_source = 'heartbeat' if heartbeat is not None else 'transcript'
        idle_text = '?' if idle is None else _format_idle(idle)
        facts = (f'持有者 pid {holder}，{activity_source} 閒置 {idle_text}，'
                 f'最後一筆 assistant {"是" if limited else "不是"} rate_limit')
        if idle is not None and idle >= stale_hours * 3600:
            basis = f'閒置 {idle_text} ≥ {stale_hours:g} 小時'
        elif limited:
            basis = '最後一筆 assistant 是 rate_limit'
        else:
            return 2, (f'不換手：{facts}。要換手就等它閒置滿 {stale_hours:g} 小時，'
                       '或請使用者在電腦前操作')
    error = _record_take_over(reason, holder, now)
    if error:
        return 2, f'不換手（紀錄寫不進去，不做沒有紀錄的換手）：{error}'
    _write_decider_lease(self_pid, ticks, now)
    return 0, f'已換手：{facts}；依據：{basis}。舊 session 沒有被結束，它的閘門下次重算角色時會是 implementer'


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if '--take-over' in argv:
        import argparse
        parser = argparse.ArgumentParser(prog='session_role.py --take-over')
        parser.add_argument('--take-over', action='store_true')
        parser.add_argument('--reason', required=True)
        parser.add_argument('--claude-home', type=Path, default=None)
        parser.add_argument('--now', type=float, default=None)
        args = parser.parse_args(argv)
        code, text = take_over(args.reason, claude_home=args.claude_home, now=args.now)
        print(text, file=sys.stdout if code == 0 else sys.stderr)
        return code
    if '--owner-values' in argv:
        print(' '.join(OWNER_VALUES))
        return 0
    if '--claim-decider' in argv:
        message = claim_decider()
        if message:
            print(message)
        return 0
    decision = resolve_role(panel_name())
    if '--role-only' in argv:
        print(decision.role)
    else:
        print(decision.describe())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
