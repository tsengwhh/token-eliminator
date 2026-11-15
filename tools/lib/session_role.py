#!/usr/bin/env python3
#: role: lib
"""Which role this session has, and which layer decided it.

`session-workflow/issues/11`. Until now the role came from the panel name, so one
free-text field was carrying three different jobs at once: who you are, where to
address you, and what you are allowed to do. Renaming a session silently changed
its permissions.

The asymmetry that shapes this: **a slot number can be raced for, a role cannot.**
Which implementer is `-1` does not matter, so `flock` decides it. But the decider
may adjudicate, close tickets and edit the rule book -- "whoever started first is
the decider" would let boot order decide who can rewrite a prescription.

So the default is the *less* privileged side. Mistaking someone for an
implementer costs an unwanted implementation, which review catches; mistaking
them for the decider costs an unwanted adjudication, and there is no second gate.

Layers, first hit wins:

  1. `SESSION_ROLE` or the legacy `CLAUDE_SESSION_ROLE` -- the most explicit
     thing available at launch. If both are set to different values, the
     conflict stays visible instead of silently choosing one.
     Measured 2026-08-08: hooks are children of the CLI and do inherit its
     environment (all five sampled non-CLAUDE variables from
     `/proc/<cli pid>/environ` were present in a hook-spawned shell), so
     `SESSION_ROLE=decider claude` reaches `session_start_brief.sh`.
  2. The panel name containing `decider` or `裁決` (`session-workflow/issues/20`;
     it used to be `coach`, and no alias was kept -- two entrances to one slot is
     what that ticket removed. An old `Coach` panel name therefore falls back to
     `implementer`, which is loud: it grabs an implementer slot and `roster.py`
     reports the decider slot empty).
  3. Otherwise `implementer`, and it is reported *as a default*, never as a
     finding. A silently guessed identity is why nobody notices a wrong guess.

`session-workflow/issues/217`: a fourth check sits between layer 2 and the
`decider` fallback. Two hand-opened sessions used to both fall through to
`decider`, because P4's fallback answers the same way regardless of who else
is already there -- so `decider.lease` records who got there first
(`_decider_lease_file`, `_decider_holder`). If it names a *different*, still-live
pid, this layer answers `implementer` instead of falling all the way to the
default; if the recorded pid is dead, unrecorded, or is this session itself, it
falls through exactly as before P4. The check is read-only -- `claim_decider`
writes claims at SessionStart and refreshes their heartbeat at Stop --
so the layer cannot itself create the file it is reading.
"""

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
#: The Telegram remote-chat turn (issues/485): behaves like an implementer for the lease.
REMOTE = 'remote'
#: Every legal **address** for an open ticket's `Owner:`. P4 deleted the three
#: implementer slots along with the watcher that claimed them, so this is one
#: member and "slot" no longer means anything distinct from "address": there is
#: nothing left to hold, only somewhere to send work. `roster.py` and `board.py`
#: still read it under this name (`push-lifecycle/issues/02` may not rename it).
#:
#: `IMPLEMENTER` stays because panel-name derivation can still land on it -- a
#: session called "Implementer" resolves to that role and simply has no inbox.
#: That is inert rather than broken, and saying so is cheaper than pretending the
#: string cannot occur.
ADDRESSES = (DECIDER,)

#: Not a slot. An address that says "the next step is not on any resident
#: session", which the protocol had no way to express before
#: `push-lifecycle/issues/02` -- and the cost was measured: the decider addressed
#: a PUSH ticket to `implementer-1` with the prose "please do not take this", and
#: `stop_gate.sh`'s test is `ready-for-agent` AND you hold that slot, which does
#: not read prose. That slot could not end a turn, and none of the gate's four
#: exits means "this one is not mine and I am not touching it".
PUSH = 'push'

#: Every value a ticket's `Owner:` may hold. Separate from `ADDRESSES` for one
#: measured reason: adding `push` to that tuple makes `roster.py` and `board.py`
#: print a `push` **slot** reading `無主 / 沒有 watcher 在聽`, which invites
#: somebody to arm it -- the one thing `issues/02` forbids -- and makes
#: `board._unlistened()` flag every `Owner: push` ticket as unheard, on the
#: address whose entire purpose is that nobody listens. Measured 2026-08-12 by
#: adding it and diffing both tools' output.
OWNER_VALUES = (*ADDRESSES, PUSH)

#: What stage of its life a ticket is in -- `push-lifecycle/issues/02`, P1 of
#: `docs/plans/2026-08-12-push-lifecycle-migration.md`. `Owner:` says *where* the
#: next step sits; `Stage:` says *what* that step is. They coexist on purpose:
#: PULL still routes on `Owner:`, and this is the field PUSH can act on without a
#: slot.
STAGE_OPEN = 'open'
STAGE_IMPLEMENT = 'implement'
STAGE_REVIEW = 'review'
STAGE_CLOSE = 'close'
STAGE_PARKED = 'parked'
STAGE_CLOSED = 'closed'
STAGES = (STAGE_OPEN, STAGE_IMPLEMENT, STAGE_REVIEW, STAGE_CLOSE, STAGE_PARKED, STAGE_CLOSED)

#: The one mapping, written down once. Two fields describing one ticket drift
#: silently unless something compares them, and this is what `check_queue.py`
#: compares against -- so the migration and the checker cannot disagree about
#: what `needs-triage` means.
#:
#: The six `issues/02` names, plus `ready-for-human` and `needs-info`.
#: `needs-info` was left deliberately unmapped until `session-workflow/issues/173`
#: (user-authorized, 2026-08-22): the two share a stage but not a meaning.
#: `ready-for-human` is waiting on a person to answer a question -- the ticket
#: writer can name who. `needs-info` is waiting on a fact that does not exist
#: yet, which may or may not come from a person (an unrun measurement, an
#: unlanded ticket count too). Both park until that answer/fact shows up, so
#: both map to `STAGE_PARKED`; the distinction lives in which status the
#: ticket writer picks, not in the stage.
#:
#: A status being mapped here is one of three things `STAGE_PARKED` actually
#: needs, not the whole of it: (1) this mapping, (2) membership in
#: `inbox_scan.NEVER_WAKES` -- both `ready-for-human` and `needs-info` are in
#: it, for the reason written there -- and (3) `stop_gate.sh` not blocking on
#: it. `session-workflow/issues/173` (Decision 三) supersedes Decision 二's
#: reading of (3): it held only by coincidence at the moment Decision 二 was
#: written, but Decision 二's own item 1 -- putting `needs-info` into
#: `NEVER_WAKES` -- made it *by construction* instead. `stop_gate.sh` greps
#: `inbox_scan.py`'s own output, and a status in `NEVER_WAKES` never appears
#: there, so it is (2) that now guarantees (3), for both statuses.
#: `stop_gate.sh:47` already says exactly this about `ready-for-human` --
#: the two files must not say opposite things about the same mechanism.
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
    #: A human-readable basis; the environment form includes the variable name
    #: (and includes both values when the two supported names conflict).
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
    """The name the user typed, or None before the rename lands in the transcript.

    `CLAUDE_SESSION_PANEL_NAME` overrides it. That override lives here rather than
    in `session_start_brief.sh`, where it started: layer 2 is the only one of the
    three with no way in from outside, and a second reader of the same input is
    how the brief and the stop gate came to answer "which role is this session"
    differently with nothing reporting the split (`issues/31`, and `issues/23`
    before it). Everything downstream — the brief, `stop_gate.sh`, `roster.py`,
    `check_queue.py` — comes through this function, so putting it here is what
    makes them agree by construction.

    `is not None` rather than a truthiness test, matching the shell's `${VAR-...}`:
    setting it *empty* means "no panel name", which is the `default` layer and the
    whole subject of `issues/25`. It also skips the subprocess when set, so a test
    driving this layer needs no fake `list_claude_sessions.py`.

    It feeds layer 2's input and is not a new layer 1: either supported role
    variable still wins, and this grants nothing the old variable did not.
    """
    override = os.environ.get('CLAUDE_SESSION_PANEL_NAME')
    if override is not None:
        return override or None
    try:
        out = subprocess.run(
            ['.venv/bin/python', 'tools/lib/list_claude_sessions.py', '--me'],  # mount-literal
            cwd=REPO, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    name = out.stdout.strip()
    return name or None


def _decider_pid_file() -> Path:
    """Where the first-come decider's claim lives.

    `CLAUDE_DECIDER_PID_FILE` overrides it -- same shape as `RULE_HIT_LOG`
    (`tests/conftest.py`): a test never wants to read or write the machine's
    real runtime directory. Otherwise it is
    `${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-<scope>/decider.pid`, the same
    directory `push_one.sh` already scopes per repo -- reusing it means one
    less directory to explain, not a dependency on PUSH's own state.
    """
    override = os.environ.get('CLAUDE_DECIDER_PID_FILE')
    if override:
        return Path(override)
    runtime = (os.environ.get('XDG_RUNTIME_DIR') or '/tmp').rstrip('/')
    # Function-local import: a dozen tests copy `session_role.py` into a fake
    # repo by name (the same way `test_push_one_runs_one_stage_once.py` copies
    # `board.py`), and a module-level `import repo_scope` made every one of
    # them die at import -- 95 red in the first batch verify for issues/217.
    # No `repo_scope` means no scoped runtime dir; fall back to the unscoped one.
    try:
        import repo_scope
        scope = f'-{repo_scope.repo_scope_id(REPO)}'
    except ImportError:
        scope = ''
    return Path(runtime) / f'claude-push-one{scope}' / 'decider.pid'


def decider_loop_lock_file() -> Path:
    """`decider_loop`'s singleton lock (`decider_loop.runtime_dir() / 'loop.lock'`).

    `CLAUDE_DECIDER_LOOP_LOCK` overrides it, the same shape as
    `CLAUDE_DECIDER_PID_FILE`. Recomputed here instead of imported: `decider_loop`
    pulls in `board_model`, and this module is imported on every Stop.
    `tests/test_session_role_defers_to_decider_loop.py` pins it to the real path.
    """
    override = os.environ.get('CLAUDE_DECIDER_LOOP_LOCK')
    if override:
        return Path(override)
    from repo_scope import repo_scope_id  # lazy: keeps this module's import cost unchanged
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    return runtime / f'claude-decider-loop-{repo_scope_id(REPO)}' / 'loop.lock'


def decider_loop_running() -> bool:
    """True while a live `decider_loop` holds its lock (`issues/341`).

    Probed, not read: `flock` is released with the process, so a dead loop leaves
    a lock file that nobody holds and this answers `False`. The probe takes the
    lock and gives it straight back.
    """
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
    """Parse one `<pid>\\t<ticks>` line, or `None` when there is nothing
    readable to parse. Absent and malformed are the same answer on purpose:
    Decision 2 (`issues/217`) says a runtime file that disappeared or never
    existed is not an error to report, it is today's behaviour.

    `strip('\\n')`, not a bare `strip()` (`issues/218`, Decision 2): a bare
    `strip()` also eats a lone trailing tab, so a `'<pid>\\t\\n'` record (no
    ticks) read back as `'\t' not in line` and was silently indistinguishable
    from "no record at all". `claim_decider` no longer writes such a record
    (see there), but the reader is fixed independently rather than relying on
    that -- it should parse whatever is actually on disk."""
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
    """The pid holding the lease (or legacy PID record), or `None` if free.

    Liveness is `/proc/<pid>` existing *and* field 22 of its `stat` still
    matching what was recorded -- the same pid-reuse guard `roster.py` and
    `kill_guard.py` already use, reused here via a lazy import rather than a
    second copy of the field-parsing arithmetic (`roster._proc_start`). A
    record naming a dead pid answers exactly like no record at all.
    """
    data = _read_decider_lease()
    try:
        pid_text, ticks = data['pid'].split('\t', 1)
        pid = int(pid_text)
    except (KeyError, ValueError):
        return None
    from roster import _proc_start  # lazy: roster imports session_role at module scope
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
    """Layer 1's role, and -- when the two variables conflict -- why.

    Returns `(role, conflict_source)`. `role` is `None` when `SESSION_ROLE`
    and the legacy `CLAUDE_SESSION_ROLE` disagree (both set, different raw
    strings, regardless of whether either one is itself a valid role) or when
    neither names a valid role; `conflict_source` is the describable reason,
    set only in the conflicting case. This is the single place that decision
    is made -- `resolve_role` and `_explicit_implementer_declaration` both
    call it (`session-workflow/issues/218`, Decision 1).

    Before this, `_explicit_implementer_declaration` re-read `SESSION_ROLE`
    on its own and never noticed a conflict: `SESSION_ROLE=implementer` with
    `CLAUDE_SESSION_ROLE=decider` made it answer `True` (no write), while
    `resolve_role` treated the same pair as a conflict and fell all the way
    through to the `decider` default -- so `claim_decider` silently left the
    singleton unclaimed, and a second, clean session also defaulted to
    `decider`. The same split happened for an invalid `SESSION_ROLE` paired
    with a legacy `implementer` (raw strings differ, so this still counts as
    a conflict even though only one side is a valid role).
    """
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
    """True when this session's own environment explicitly says `implementer`.

    `session-workflow/issues/217` review bounce 1, finding ②: Decision 4 only
    said "otherwise write", which covered a *clean* session claiming an empty
    file but not a session that was explicitly told `SESSION_ROLE=implementer`
    -- that session would still claim the file when it is empty, and every
    later clean session would then read a live, different holder and demote
    to `implementer` too, i.e. nobody is ever `decider`. That is a regression:
    before this ticket the fallback ignored other sessions entirely, so an
    explicit implementer never stopped a later session from defaulting to
    `decider`.

    Delegates to `_env_role_layer`, the same function and the same precedence
    `resolve_role` uses for its own layer 1 -- not a second, independently
    written judgment of what counts as an explicit declaration
    (`session-workflow/issues/218`, Decision 1).
    """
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
    """Declare this session the decider, unless a live one already holds it.

    Writes the lease before role computation at SessionStart and Stop; a
    self-claim refreshes only the heartbeat. Returns the line to
    print, or `''` when there is nothing worth saying; printing is left to the
    caller.

    A no-op, read-only, when `CLAUDE_PUSH_TICKET` is set: a PUSH leg's role is
    meaningless (`push_stop_gate.sh` never reads it, and the ticket's "明確不要
    做的" says "不動 PUSH 棒的任何路徑"), so a leg must never perturb who else
    holds the singleton.

    Also a no-op, read-only, when this session's own environment explicitly
    declares `implementer` (`_explicit_implementer_declaration`): claiming the
    file anyway would lock every later clean session into `implementer` too,
    since none of them would ever see the singleton as free.

    `SESSION_ROLE=decider` always overwrites -- an explicit hand-off -- and
    warns when it is taking the slot from another live holder.

    `self_pid` defaults to `roster.session_pid()` (this session's own pid,
    found by walking up from the calling process); a caller may pass it
    explicitly, the same seam `resolve_role` exposes, so a test can drive this
    function without needing to be launched from a process named `claude`.
    Test-only seam (`session-workflow/issues/218`, Decision 5): the CLI (`main`)
    always calls this with the default and never passes `self_pid`.
    """
    if (os.environ.get('CLAUDE_PUSH_TICKET') or '').strip():
        return ''
    # `issues/523`: a turn decider_loop started is the loop's worker, not a second
    # decider; if it claimed the lease, the loop would see a holder and step aside.
    if (os.environ.get('DECIDER_TURN') or '').strip():
        return ''
    if _explicit_implementer_declaration():
        return ''
    if decider_loop_running() and not _explicit_decider_declaration(panel_name()):
        # `issues/341`: a loop is adjudicating, and this session did not ask to.
        # Stepping in here would only make the loop step aside for a tab that
        # never watches the inbox -- so give back a lease we already hold, and
        # otherwise write nothing.
        if self_pid is None:
            from roster import session_pid  # lazy: roster imports session_role at module scope
            self_pid = session_pid()
        if self_pid is not None and _decider_holder() == self_pid:
            _release_decider_lease()
            return 'decider_loop 在跑，本 session 放掉 decider 租約，裁決交給 decider_loop'
        return ''
    holder = _decider_holder()
    if self_pid is None:
        from roster import session_pid  # lazy: roster imports session_role at module scope
        self_pid = session_pid()
    force = (os.environ.get('SESSION_ROLE') or '').strip().lower() == DECIDER
    other_live_holder = holder is not None and holder != self_pid
    if other_live_holder and not force:
        return f'decider 已由 pid {holder} 持有，本 session 為 implementer'
    if self_pid is None:
        # Nothing to record without our own identity: silence, not a guess
        # (the same stance `roster.session_pid` itself takes).
        return ''
    warning = ''
    if other_live_holder and force:
        warning = f'另一個活著的 decider（pid {holder}）被 SESSION_ROLE=decider 換手'
    from roster import _proc_start  # lazy: roster imports session_role at module scope
    ticks = _proc_start(self_pid)
    if not ticks:
        # `issues/218`, Decision 2: our own `/proc` entry is unreadable --
        # nothing to record. `ticks = _proc_start(self_pid) or ''` used to
        # write `'<pid>\t\n'` anyway, a record that existed but could never
        # be read back as a holder (see `_read_decider_pid_file`'s old
        # `.strip()`) -- so treat this as "cannot declare", not a silent
        # empty-ticks write.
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
    # An invalid value is not a reason to promote anyone: fall through to the
    # remaining layers rather than guessing what was meant.
    lowered = (name or '').lower()
    if any(marker in lowered for marker in _DECIDER_NAME_MARKERS):
        source = f'{conflict_source} -> panel-name' if conflict_source else 'panel-name'
        return RoleDecision(role=DECIDER, source=source, panel_name=name)
    # issues/217, Decision 3: a first-come singleton, read-only here. Only
    # reached with no *valid* env declaration and no decider-marked panel
    # name -- an env conflict already fell through to `default` before P4 and
    # keeps doing so, unchecked against the holder, per Decision 3's "其餘情況
    # 照舊落到 decider／default". Explicit declarations (even conflicting ones)
    # are what a session was actually told to be; a stale pid file must not
    # override that.
    if conflict_source is None:
        holder = _decider_holder()
        if holder is not None:
            resolved_self = self_pid
            if resolved_self is None:
                from roster import session_pid  # lazy: avoids the roster<->session_role cycle
                resolved_self = session_pid()
            if resolved_self != holder:
                return RoleDecision(
                    role=IMPLEMENTER,
                    source=f'default-held-by:{holder}',
                    panel_name=name,
                )
        # `issues/341`: nobody holds the lease and a loop is running. The
        # environment and panel name already had their say above, so what is
        # left did not ask for the decider -- and the loop is the decider now.
        if holder is None and decider_loop_running():
            return RoleDecision(role=IMPLEMENTER, source='default-loop', panel_name=name)
    # P4: the fallback is `decider`, and the reason is measured
    # (`push-lifecycle/issues/07`, gap 3). With the slots deleted there is one
    # address left, and a session that resolved to `implementer` would fail
    # `stop_gate.sh`'s `MY_ROLE = ROLE` test, take the pass-through, and never be
    # told about a ticket addressed to `decider` -- **with no signal at all**.
    # Defaulting to the only address that can receive work makes naming the panel
    # cosmetic instead of load-bearing.
    source = f'{conflict_source} -> default' if conflict_source else 'default'
    return RoleDecision(role=DECIDER, source=source, panel_name=name)


def _holder_activity(
    holder: int, now: float, claude_home: Path | None
) -> tuple[float | None, bool]:
    """`(idle_seconds, last_is_rate_limit)` for the holder's own transcript;
    `(None, False)` when it cannot be found. Reuses `quota_state`'s locator and
    `last_assistant` (the same pair `roster.activity_columns` uses, `issues/251`)
    -- a second transcript locator or rate-limit parser is what this must not add.
    Imported here: copies of this file in fake trees may not carry `quota_state`."""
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
    """Hand the decider lease to the caller when the holder is stuck (`issues/252`).

    Returns `(exit_code, text)`; printing is left to `main`. Never signals any
    process: the old session keeps running and simply resolves to `implementer`
    the next time a gate recomputes its role (`resolve_role` reads the file).

    Allowed when any holds: no live holder; heartbeat is stale by
    `${CLAUDE_DECIDER_STALE_HOURS:-2}` hours; a Claude holder's last assistant
    entry is a `rate_limit`. Legacy records without a heartbeat use transcript
    idle time instead. Non-Claude holders never consult Claude transcripts.
    """
    import time
    now = time.time() if now is None else now
    if self_pid is None:
        from roster import session_pid  # lazy: roster imports session_role at module scope
        self_pid = session_pid()
    if self_pid is None:
        return 2, '找不到本 session 的 client pid，無法換手（沉默優於猜測）'
    from roster import _format_idle, _proc_start  # lazy, same cycle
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
