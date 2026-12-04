#!/usr/bin/env python3
#: usage: ./.protocol/tools/decider_loop.py --once | --watch [--interval N] [--for SECONDS]
#: role: cli, lib
"""Handle D0/D1 events while no interactive decider holds the lease."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
import contextlib
from datetime import datetime
import fcntl
import hashlib
import os
import subprocess
import tempfile
import time
from typing import IO

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decider_select
import decider_delivery
from decider_delivery import Turn
from decider_messages import MESSAGE_STYLE, HANDBACK_BOUNDARY
from board_model import header_value, legs_tsv_path, trunk_state_dir
from trunk_state import trunk_facts as _trunk_facts
from inbox_scan import header
from inbox_wait import hits
import loop_lock
import protocol_config
import services_registry
import ticket_header

from repo_scope import repo_scope_id
from session_role import _decider_holder
from touches import declared as touches_declared

from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()
CORE = core_root()
CLOSE_RETRY_SECONDS = 600
DIRTY_TREE_NOTIFY_AFTER = 3
DIRTY_TREE_BACKOFF_SECONDS = 300
INFO_RECHECK_SECONDS = 1800
EVENT_RETRY_SECONDS = 60
EVENT_MAX_FAILURES = 3
DRAIN_SECONDS = 1800


def _dirty_notify_after() -> int:
    raw = os.environ.get('DECIDER_LOOP_DIRTY_NOTIFY_AFTER')
    return int(raw) if raw is not None else DIRTY_TREE_NOTIFY_AFTER


def _dirty_backoff_seconds() -> float:
    raw = os.environ.get('DECIDER_LOOP_DIRTY_BACKOFF_SECONDS')
    return float(raw) if raw is not None else DIRTY_TREE_BACKOFF_SECONDS


_dirty_closes: dict[str, tuple[int, float]] = {}


def _tool_bin(env: str, name: str) -> str:
    return os.environ.get(env) or str(CORE / 'tools' / name)


def runtime_dir() -> Path:
    return Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / f'claude-decider-loop-{repo_scope_id(REPO)}'


def _open_running_marker(prefix: str, *, agent: str, action: str, ticket: str,
                         event: str = '') -> tuple[Path, IO] | None:
    """Open and flock `turns/<prefix>-<pid>-<ns>.running`; returns `(path, handle)` or `None` on OSError."""
    directory = runtime_dir() / 'turns'
    path = directory / f'{prefix}-{os.getpid()}-{time.time_ns()}.running'
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handle = open(path, 'w')
    except OSError:
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = datetime.now().astimezone().isoformat(timespec='seconds')
        handle.write(f'started={started}\tagent={agent}\taction={action}\tticket={ticket}\tevent={event}\n')
        handle.flush()
    except OSError:
        path.unlink(missing_ok=True)
        handle.close()
        return None
    return path, handle


def _close_running_marker(marker: tuple[Path, IO] | None) -> None:
    if marker is None:
        return
    path, handle = marker
    try:
        path.unlink(missing_ok=True)
    finally:
        handle.close()


@contextlib.contextmanager
def in_flight_marker(ticket: str):
    """`turns/<id>.running`, flock-held for the duration; the board reads only held ones (issues/461)."""
    marker = _open_running_marker('close', agent='script', action='關票', ticket=ticket)
    try:
        yield
    finally:
        _close_running_marker(marker)




def _notify(message: str) -> None:
    notify_bin = os.environ.get('DECIDER_LOOP_NOTIFY_BIN') or str(CORE / 'tools/notify.sh')  # mount-literal
    try:
        subprocess.run([notify_bin, message], cwd=REPO)
    except OSError as error:
        print(f'通知失敗：{error}', flush=True)


def _write_event(prefix: str, content: str) -> str:
    events = runtime_dir() / 'events'
    events.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=events,
                                     prefix=prefix, suffix='.txt', delete=False) as event:
        event.write(content)
        return event.name


_last_no_agent: str | None = None


def _pick_agent(event_path: str) -> str | None:
    global _last_no_agent
    if 'DECIDER_LOOP_AGENT' in os.environ:
        agent, reasons = decider_select.choose(preferred=os.environ['DECIDER_LOOP_AGENT'])
    else:
        agent, reasons = decider_select.choose()
    for reason in reasons:
        print(f'裁決端選擇：{reason}', flush=True)
    if agent is None:
        message = f'沒有有額度的裁決端：{event_path}：' + '；'.join(reasons)
        print(message, flush=True)
        reason_key = '；'.join(reasons)
        if reason_key != _last_no_agent:
            _last_no_agent = reason_key
            _notify(message)
    else:
        _last_no_agent = None
    return agent


def start_turn(prefix: str, content: str) -> bool:
    event_path = _write_event(prefix, content)
    turn_bin = os.environ.get('DECIDER_LOOP_TURN_BIN') or str(CORE / 'tools/decider_turn.sh')  # mount-literal
    agent = _pick_agent(event_path)
    if agent is None:
        return False
    print(f'起 turn（{agent}）：事件 {event_path}', flush=True)
    try:
        turn = subprocess.run([turn_bin, agent, event_path], cwd=REPO)
    except OSError as error:
        print(f'turn 無法啟動：{error}', flush=True)
        return False
    print(f'turn 結束：事件 {event_path}，exit {turn.returncode}', flush=True)
    return turn.returncode == 0



ORIGIN_NOTE = '新開的票，票頭要寫一行 Origin: {event}（落地時用來擋重複處理）。\n'
CLOSE_TURN_BOUNDARY = (
    '本回合在工作樹內執行，不可直接呼叫 close_ticket.sh 或 close_reproduced.py --close-only'
    '（不改 .scratch/QUEUE.md、不繞過 land.sh 直接寫入主樹）。'
    '若判斷可關，在工作樹將獨立驗證與 ## 關票 段落寫入主體票並維持票頭 Status: needs-close，'
    '連同任何新開的票一併 commit，由排程器落地後在主樹完成關票；'
    '若不能關，依既有規則改票頭並 commit。'
)
STARTED, DEFERRED, FAILED = 'started', 'deferred', 'failed'
URGENT, GENERAL = 'urgent', 'general'


def _read_master_status(subject: str | None) -> str:
    if not subject:
        return ''
    try:
        first = (REPO / subject).read_text(encoding='utf-8').splitlines()[0]
        return first.removeprefix('Status:').strip() if first.startswith('Status:') else ''
    except (OSError, IndexError):
        return ''


def _unlanded_files(tree: Path) -> str:
    result = subprocess.run(['git', '-C', str(tree), 'diff', '--name-status', 'master...HEAD'],
                            capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ''


class Replay:
    """A close's mutation replay running in a detached worktree (issues/495); holds one general slot."""

    def __init__(self, proc, tree, out, started, done, owner, claims, marker: tuple[Path, IO] | None = None):
        self.proc, self.tree, self.out, self.started, self.done = proc, tree, out, started, done
        self.owner, self.claims = owner, claims
        self.marker = marker


class Scheduler:
    """Non-blocking lanes (issues/494): each turn runs in its own worktree and lands through land.sh."""

    def __init__(self) -> None:
        self.turns: list[Turn] = []
        self.replays: list[Replay] = []
        self.backlog: list[tuple] = []
        self.deliveries: dict[str, dict] = {}
        self.slots = {URGENT: int(os.environ.get('DECIDER_LOOP_URGENT_SLOTS', '1')),
                      GENERAL: int(os.environ.get('DECIDER_LOOP_GENERAL_SLOTS', '2'))}
        self.claims_dir = runtime_dir() / 'claims'

    def is_idle(self) -> bool:
        return not self.turns and not self.replays and not self.backlog

    def _env(self, owner: str, claims: Path, snapshot: Path) -> dict[str, str]:
        return {**os.environ, 'DECIDER_TURN_OWNER': owner, 'DECIDER_CLAIMS_FILE': str(claims),
                'DECIDER_SNAPSHOT_FILE': str(snapshot), 'DECIDER_CLAIMS_DIR': str(self.claims_dir)}

    def _claim_bin(self) -> str:
        return os.environ.get('DECIDER_LOOP_CLAIM_BIN') or str(CORE / 'tools/claim_ticket.sh')  # mount-literal

    def running_in(self, lane: str) -> int:
        return (sum(1 for t in self.turns if t.proc is not None and t.lane == lane)
                + (len(self.replays) if lane == GENERAL else 0))

    def is_claimed(self, ticket: str) -> bool:
        num = Path(ticket).name.split('-', 1)[0]
        lock = self.claims_dir / f'{num}.lock'
        if not lock.exists():
            return False
        try:
            with lock.open('r+') as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle, fcntl.LOCK_UN)
                return False
        except OSError:
            return True

    def submit_replay(self, ticket: str, close_bin: str, done) -> str:
        """Replay a close's mutations off the loop; `done(rc, stdout, stderr, wall)` runs from reap()."""
        if self.running_in(GENERAL) >= self.slots[GENERAL]:
            return DEFERRED
        commit = _last_commit(ticket)
        if commit is None:
            return FAILED
        name = f'close-{Path(ticket).name.split("-", 1)[0]}-{time.time_ns()}'
        owner = name
        self.claims_dir.mkdir(parents=True, exist_ok=True)
        claims = self.claims_dir / f'{name}.claims'
        snapshot = self.claims_dir / f'{name}.snapshot'
        claims.touch()
        snapshot.touch()
        env = self._env(owner, claims, snapshot)
        held = subprocess.run([self._claim_bin(), ticket], cwd=REPO,
                              env={**env, 'DECIDER_TURN_PID': str(os.getpid())},
                              capture_output=True, text=True)
        if held.returncode == 1:
            print(f'關票 {ticket}：已有 turn 認領，下一輪再試：{held.stdout.strip()}', flush=True)
            self._remove_replay_files(claims)
            return DEFERRED
        if held.returncode != 0:
            print(f'認領 {ticket} 失敗（exit {held.returncode}），不認領照跑：{held.stderr.strip()}', flush=True)
        wt_bin = os.environ.get('DECIDER_LOOP_WORKTREE_BIN') or str(CORE / 'tools/new_worktree.sh')  # mount-literal
        made = subprocess.run([wt_bin, name, '--detach', commit], cwd=REPO, capture_output=True, text=True,
                              env={**os.environ, 'CLAUDE_PUSH_TICKET': ticket})
        if made.returncode != 0:
            print(f'重現的 worktree 開不起來：{made.stderr.strip()}', flush=True)
            self._release(owner, claims)
            self._remove_replay_files(claims)
            return FAILED
        tree = REPO / '.worktrees' / name
        out = self.claims_dir / f'{name}.out'
        try:
            with out.open('wb') as sink:
                proc = subprocess.Popen([close_bin, '--replay-only', '--tree', str(tree), ticket],
                                        cwd=REPO, stdout=sink, stderr=subprocess.STDOUT)
        except OSError as error:
            print(f'重現無法啟動：{error}', flush=True)
            self._remove_tree(tree)
            self._release(owner, claims)
            self._remove_replay_files(claims)
            return FAILED
        marker = _open_running_marker('replay', agent='script', action='重現突變', ticket=ticket)
        print(f'關票 {ticket}：突變重現在 {tree} 背景進行', flush=True)
        self.replays.append(Replay(proc, tree, out, time.monotonic(), done, owner, claims, marker=marker))
        return STARTED

    @staticmethod
    def _remove_replay_files(claims: Path) -> None:
        for suffix in ('.claims', '.snapshot', '.out'):
            claims.with_suffix(suffix).unlink(missing_ok=True)

    @staticmethod
    def _remove_tree(tree: Path) -> None:
        subprocess.run(['git', 'worktree', 'remove', str(tree)], cwd=REPO, capture_output=True)

    def _reap_replays(self) -> None:
        for job in list(self.replays):
            rc = job.proc.poll()
            if rc is None:
                continue
            self.replays.remove(job)
            output = job.out.read_text(encoding='utf-8', errors='replace') if job.out.exists() else ''
            self._remove_tree(job.tree)
            try:
                job.done(rc, output, '', time.monotonic() - job.started)
            finally:
                _close_running_marker(job.marker)
                self._release(job.owner, job.claims)
                self._remove_replay_files(job.claims)

    def submit(self, prefix, content, subject, lane, on_success=None, undo=None, on_failure=None) -> str:
        return decider_delivery.submit(self, prefix, content, subject, lane, on_success, undo, on_failure,
                                       DEFERRED, EVENT_RETRY_SECONDS, EVENT_MAX_FAILURES)

    def _submit(self, prefix, content, subject, lane, on_success=None, undo=None, on_failure=None) -> str:
        if self.running_in(lane) >= self.slots[lane]:
            return self._defer(prefix, content, subject, lane, on_success, undo, on_failure)
        name = f'dl-{prefix}{time.time_ns()}'
        owner = name
        self.claims_dir.mkdir(parents=True, exist_ok=True)
        claims = self.claims_dir / f'{name}.claims'
        snapshot = self.claims_dir / f'{name}.snapshot'
        claims.touch()
        snapshot.touch()
        env = self._env(owner, claims, snapshot)
        if subject is not None:
            held = subprocess.run([self._claim_bin(), subject], cwd=REPO,
                                  env={**env, 'DECIDER_TURN_PID': str(os.getpid())},
                                  capture_output=True, text=True)
            if held.returncode == 1:
                print(f'票 {subject} 已有 turn 在處理，跳過：{held.stdout.strip()}', flush=True)
                self._release(owner, claims)
                return self._defer(prefix, content, subject, lane, on_success, undo, on_failure)
            if held.returncode != 0:
                print(f'認領 {subject} 失敗（exit {held.returncode}），不認領照跑：{held.stderr.strip()}', flush=True)
        event_path = _write_event(prefix, content + '\n' + ORIGIN_NOTE.format(event=Path(name).name + '.txt'))
        print(f'事件待送：{event_path} {prefix} subject={subject}', flush=True)
        agent = _pick_agent(event_path)
        if agent is None:
            self._release(owner, claims)
            self._defer(prefix, content, subject, lane, on_success, undo, on_failure)
            return FAILED
        wt_bin = os.environ.get('DECIDER_LOOP_WORKTREE_BIN') or str(CORE / 'tools/new_worktree.sh')  # mount-literal
        try:
            made = subprocess.run([wt_bin, name, '--branch'], cwd=REPO, capture_output=True, text=True,
                                  env={**os.environ, 'CLAUDE_PUSH_TICKET': subject or name})
        except OSError as error:
            made = subprocess.CompletedProcess([wt_bin], 127, '', str(error))
        if made.returncode != 0:
            print(f'turn 的 worktree 開不起來：exit {made.returncode} stderr={made.stderr}', flush=True)
            self._release(owner, claims)
            on_failure()
            return FAILED
        tree = REPO / '.worktrees' / name
        turn_bin = os.environ.get('DECIDER_LOOP_TURN_BIN') or str(CORE / 'tools/decider_turn.sh')  # mount-literal
        record = self.claims_dir / f'{name}.record'
        turn_env = {**env, 'DECIDER_TURN_DEFER_OUTCOME': '1', 'DECIDER_TURN_RECORD_FILE': str(record)}
        agent = _pick_agent(event_path)
        if agent is None:
            self._release(owner, claims)
            removed = subprocess.run(['git', 'worktree', 'remove', str(tree)], cwd=REPO,
                                     capture_output=True)
            if removed.returncode == 0:
                subprocess.run(['git', 'branch', '-d', name], cwd=REPO, capture_output=True)
            self._defer(prefix, content, subject, lane, on_success, undo, on_failure)
            return FAILED
        print(f'起 turn（{agent}，{lane}）：事件 {event_path}，樹 {tree}', flush=True)
        try:
            with record.with_suffix('.stderr').open('w') as errors:
                proc = subprocess.Popen([turn_bin, '--tree', str(tree), agent, event_path],
                                        cwd=REPO, env=turn_env, stderr=errors)
        except OSError as error:
            print(f'turn 無法啟動：{error}', flush=True)
            self._release(owner, claims)
            on_failure()
            return FAILED
        if subject is not None and held.returncode == 0:
            bound = subprocess.run([self._claim_bin(), '--rebind', subject, str(proc.pid)], cwd=REPO, env=env,
                                   capture_output=True, text=True)
            if bound.returncode != 0:
                print(f'認領 {subject} 無法綁到 turn（exit {bound.returncode}），收掉這一 turn', flush=True)
                proc.terminate()
                proc.wait()
                self._release(owner, claims)
                on_failure()
                return FAILED
        self.turns.append(Turn(proc, lane, subject, tree, claims, snapshot, owner, on_success, undo, on_failure,
                               record=record))
        return STARTED

    def _defer(self, prefix, content, subject, lane, on_success, undo, on_failure=None) -> str:
        """Return a rejected attempt to its delivery's pending state."""
        undo()
        return DEFERRED

    def _release(self, owner: str, claims: Path) -> None:
        subprocess.run([self._claim_bin(), '--release', str(claims)], cwd=REPO,
                       env={**os.environ, 'DECIDER_TURN_OWNER': owner, 'DECIDER_CLAIMS_DIR': str(self.claims_dir)},
                       capture_output=True, text=True)

    def reap(self, retry_backlog: bool = True) -> bool:
        """Collect finished turns; returns whether any turn ended (drain retries the backlog only then)."""
        self._reap_replays()
        ended = False
        for turn in list(self.turns):
            if turn.proc is not None:
                rc = turn.proc.poll()
                if rc is None:
                    continue
                turn.proc = None
                ended = True
                print(f'turn 結束：樹 {turn.tree}，exit {rc}', flush=True)
                if turn.record is not None:
                    errors = turn.record.with_suffix('.stderr')
                    if errors.exists():
                        print(errors.read_text(errors='replace'), file=sys.stderr, flush=True)
                if rc != 0:
                    print(f'turn 失敗，不落地；樹與分支保留：{turn.tree}', flush=True)
                    self._flush_record(turn, '')
                    if turn.on_failure is not None:
                        turn.on_failure()
                    elif turn.undo is not None:
                        turn.undo()
                    self._finish(turn)
                    continue
            self._land(turn)
        if retry_backlog:
            self._retry_backlog()
        return ended

    def _retry_backlog(self) -> None:
        pending, self.backlog = self.backlog, []
        for item in pending:
            self.submit(*item)

    def _finish(self, turn: Turn) -> None:
        self.turns.remove(turn)
        if turn.record is not None:
            turn.record.unlink(missing_ok=True)
        self._release(turn.owner, turn.claims)

    def _flush_record(self, turn: Turn, outcome: str) -> None:
        if turn.record is None or not turn.record.exists():
            return
        try:
            lines = turn.record.read_text(encoding='utf-8').splitlines()
        except OSError as error:
            print(f'裁決記錄無法讀取：{error}', file=sys.stderr, flush=True)
            return
        finally:
            turn.record.unlink(missing_ok=True)
        clean = outcome.replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')
        updated = []
        for line in lines:
            if not line:
                continue
            cols = line.split('\t')
            replaced = False
            for idx, col in enumerate(cols):
                if col.startswith('outcome='):
                    cols[idx] = f'outcome={clean}'
                    replaced = True
                    break
            if not replaced:
                cols.append(f'outcome={clean}')
            updated.append('\t'.join(cols) + '\n')
        if not updated:
            return
        try:
            log = legs_tsv_path()
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open('a', encoding='utf-8') as handle:
                handle.writelines(updated)
        except OSError as error:
            print(f'裁決記錄無法寫入：{error}', file=sys.stderr, flush=True)

    def _maybe_close_on_master(self, subject: str) -> None:
        ticket_path = REPO / subject
        try:
            text = ticket_path.read_text(encoding='utf-8')
            lines = text.splitlines()
        except OSError:
            return
        if ticket_header.status(text) != 'needs-close':
            return
        if not any(line.startswith('## 關票') for line in lines):
            return
        lock_path = (Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
                     / f'claude-integration-queue-{repo_scope_id(REPO)}' / 'queue.lock')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('w') as lock_handle:
            fcntl.flock(lock_handle, fcntl.LOCK_EX)
            try:
                current = ticket_path.read_text(encoding='utf-8')
            except OSError:
                return
            if ticket_header.status(current) != 'needs-close':
                return
            close_ticket_bin = _tool_bin('DECIDER_LOOP_CLOSE_TICKET_BIN', 'close_ticket.sh')
            res = subprocess.run([close_ticket_bin, subject], cwd=REPO, capture_output=True, text=True)
            if res.returncode != 0:
                msg = f'主樹關票失敗（{subject}，exit {res.returncode}）：{(res.stderr or res.stdout).strip()[-200:]}'
                print(msg, flush=True)
                _notify(msg)
                return
            paths = [p for p in (subject, '.scratch/QUEUE.md', '.scratch/QUEUE-archive.md') if (REPO / p).exists()]
            add = subprocess.run(['git', 'add', '--', *paths], cwd=REPO, capture_output=True, text=True)
            if add.returncode != 0:
                msg = f'主樹關票 git add 失敗（{subject}）：{add.stderr.strip()[-200:]}'
                print(msg, flush=True)
                _notify(msg)
                return
            commit = subprocess.run(['git', 'commit', '-m', f'docs: close {subject}', '--only', '--', *paths],
                                    cwd=REPO, capture_output=True, text=True)
            if commit.returncode != 0:
                msg = f'主樹關票 git commit 失敗（{subject}）：{(commit.stderr or commit.stdout).strip()[-200:]}'
                print(msg, flush=True)
                _notify(msg)

    def _land(self, turn: Turn) -> None:
        land_bin = os.environ.get('DECIDER_LOOP_LAND_BIN') or str(CORE / 'tools/land.sh')  # mount-literal
        try:
            result = subprocess.run([land_bin, str(turn.tree), '--claims', str(turn.claims),
                                     '--snapshot', str(turn.snapshot)], cwd=REPO, capture_output=True, text=True)
        except OSError as error:
            result = subprocess.CompletedProcess([land_bin], 127, '', str(error))
        rc = result.returncode
        print(f'land {turn.tree} exit={rc} stderr={result.stderr}', flush=True)
        if rc == 0 or (rc == 2 and decider_delivery.unchanged(turn.tree)):
            print(f'落地 {turn.tree.name}：exit {rc}', flush=True)
            if rc == 2:
                subprocess.run(['git', 'worktree', 'remove', str(turn.tree)], cwd=REPO, capture_output=True)
                subprocess.run(['git', 'branch', '-d', turn.tree.name], cwd=REPO, capture_output=True)
            elif turn.tree.name.startswith('dl-close-') and turn.subject:
                self._maybe_close_on_master(turn.subject)
            outcome = _read_master_status(turn.subject)
            if turn.on_success is not None:
                turn.on_success()
        else:
            outcome = 'land-failed'
            callback = turn.on_failure if turn.on_failure is not None else turn.undo
            if callback is not None:
                callback()
            if rc in (4, 6, 7, 8):
                print(f'落地 {turn.tree.name}：exit {rc}，結果丟棄（分支保留），事件重新判斷', flush=True)
                removed = subprocess.run(['git', 'worktree', 'remove', str(turn.tree)], cwd=REPO, capture_output=True, text=True)
                if removed.returncode != 0:
                    print(f'worktree remove 被拒絕：{turn.tree} -- {removed.stderr.strip()}', flush=True)
            else:
                unlanded = _unlanded_files(turn.tree)
                detail = f'\n未落地檔案：\n{unlanded}' if unlanded else ''
                message = f'裁決 turn 落地失敗 exit {rc}，樹留在 {turn.tree}：{result.stderr.strip()[-200:]}{detail}'
                print(message, flush=True)
                _notify(message)
        self._flush_record(turn, outcome)
        self._finish(turn)

    def drain(self, poll: float = 0.5) -> None:
        """--once and shutdown wait here so no turn outlives the loop unlanded."""
        retry = True
        for _ in range(int(DRAIN_SECONDS / poll)):
            ended = self.reap(retry_backlog=False)
            if retry or ended:
                self._retry_backlog()
            retry = False
            if not self.turns and not self.replays:
                if self.backlog:
                    print(f'drain 結束，backlog 還有 {len(self.backlog)} 個事件，主體被別人持有', flush=True)
                return
            time.sleep(poll)
        print(f'drain 逾時，仍有 {len(self.turns)} 個 turn 沒收完', flush=True)


_scheduler: Scheduler | None = None


def start_event(prefix: str, content: str, *, subject: str | None = None, lane: str = GENERAL,
                on_success=None, undo=None, on_failure=None) -> str:
    """Run one event as a turn: queued in the scheduler when there is one, else synchronously."""
    if _scheduler is not None:
        return _scheduler.submit(prefix, content, subject, lane, on_success, undo, on_failure)
    if start_turn(prefix, content):
        if on_success is not None:
            on_success()
        return STARTED
    callback = on_failure if on_failure is not None else undo
    if callback is not None:
        callback()
    return FAILED


TELEGRAM_BOUNDARY = (
    'a. 回覆一律用 ./.protocol/tools/notify.sh（從 Telegram 進來就回 Telegram）。'
    '狀態查詢、D0／D1 的查表路由可以直接做。\n'
    'b. 使用者的裁示：訊息裡有票號（數字，對應 .scratch/*/issues/<號>-*.md），'
    '且唯一對應票的 Status 是 ready-for-human、needs-triage 或 needs-info 時，'
    '訊息是「<票號> <字母>」（字母不分大小寫，票號前可帶 #）時，'
    '到該票最後一節 ## 待裁 找那個字母的選項，Decision 逐字引用使用者原文並寫出該選項全文；'
    '字母對不到選項就走 c 回問。'
    '視為使用者已經裁了，turn 照做：在票裡加一節 '
    '## Decision（使用者 Telegram 裁示，<日期>），逐字引用原文，照裁示路由。'
    '要做事 → Status: ready-for-agent / Owner: push / Stage: implement；'
    '票缺 ## 前提查證 或「明確不要做的」時，依票內既有內容與裁示補上，補不出來就走 c 回問。'
    '不做 → 用 ./.protocol/tools/close_ticket.sh 關成 wontfix。'
    '然後 .venv/bin/python .protocol/tools/check_queue.py && git commit，用 notify.sh 回報新狀態。\n'
    'c. 回問，不擱置：沒有票號、票號對到不只一張或不存在、票不在上述三種狀態，'
    '或裁示沒有回答票上待決的問題 → 用 notify.sh 回問缺什麼（列出候選票號與待決問題），'
    '不改任何票、不 append QUEUE.md。'
    '只有要求新工作、設計或取捨、且沒有指名票的訊息，'
    '用 notify.sh 回覆「已記下，等互動 session」，'
    '並把訊息原文 append 到 .scratch/QUEUE.md 的「冷啟動接手」段下面一行再 commit。'
    + MESSAGE_STYLE
)


def _last_commit(ticket: str) -> str | None:
    result = subprocess.run(['git', 'log', '-1', '--format=%H', '--', ticket],
                            cwd=REPO, capture_output=True, text=True)
    return result.stdout.strip() or None if result.returncode == 0 else None


def record_close(ticket: str, rc: int, wall: float = 0) -> None:
    try:
        first = (REPO / ticket).read_text(encoding='utf-8').splitlines()[0]
        outcome = first.removeprefix('Status:').strip() if first.startswith('Status:') else ''
    except (OSError, IndexError):
        outcome = ''
    fields = [datetime.now().astimezone().isoformat(), '-', 'decider-close', 'finished',
              f'exit={rc}', 'agent=script', f'ticket={ticket}', f'outcome={outcome}', f'wall={int(wall)}']
    try:
        log = legs_tsv_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open('a', encoding='utf-8') as handle:
            handle.write('\t'.join(value.replace('\t', ' ').replace('\n', ' ').replace('\r', ' ') for value in fields) + '\n')
    except OSError as error:
        print(f'裁決記錄無法寫入：{error}', file=sys.stderr, flush=True)


_lease_held = False


def _close_fingerprint(ticket: str) -> str:
    refs = subprocess.run(
        ['git', 'for-each-ref', 'refs/heads', '--format=%(refname) %(objectname)'],
        cwd=REPO, capture_output=True, check=True)
    return hashlib.sha256(refs.stdout + (REPO / ticket).read_bytes()).hexdigest()


_flake_inflight: set[str] = set()


def handle_flake_alerts() -> None:
    directory = trunk_state_dir(REPO)
    alerts = directory / 'flake-alerts.tsv'
    if not alerts.exists():
        return
    handled_path = directory / 'flake-alerts.handled'
    handled = set(handled_path.read_text(encoding='utf-8').splitlines()) if handled_path.exists() else set()
    for line in alerts.read_text(encoding='utf-8').splitlines():
        stamp, node, count, tip = line.split('\t')
        key = f'{node}\t{count}'
        if key in handled:
            continue
        content = (f'事件：trunk flake 累積 {count} 次\n'
                   f'測試：{node}\n最近的 tip：{tip}\n'
                   '照 skill `trunk-red`（.protocol/docs/agents/skills/trunk-red/SKILL.md）的 flake 告警分支開票。\n')
        if key in _flake_inflight:
            continue

        def mark(key=key) -> None:
            _flake_inflight.discard(key)
            with handled_path.open('a', encoding='utf-8') as output:
                output.write(key + '\n')
            handled.add(key)
            print(f'trunk flake {node} ×{count}：已排一個回合', flush=True)
        _flake_inflight.add(key)
        start_event('flake-', content, lane=URGENT, on_success=mark,
                    undo=lambda key=key: _flake_inflight.discard(key))


def recheck_info(info_checks: dict[str, tuple[str, float]], verified: str | None) -> None:
    waiting: dict[str, Path] = {}
    closed: dict[Path, list[str]] = {}
    for path in sorted(REPO.glob('.scratch/*/issues/*.md')):
        with path.open(encoding='utf-8') as source:
            status, owner = header(source.readline() + source.readline())
        if status == 'needs-info' and owner == 'decider':
            waiting[str(path.relative_to(REPO))] = path
        if status in ('resolved', 'wontfix'):
            closed.setdefault(path.parent, []).append(path.name.split('-', 1)[0])
    for ticket in list(info_checks):
        if ticket not in waiting:
            del info_checks[ticket]
    for ticket, path in waiting.items():
        fingerprint = hashlib.sha256(
            ((verified or '') + '\n' + '\n'.join(sorted(closed.get(path.parent, [])))
             + '\n' + path.read_text(encoding='utf-8')).encode()
        ).hexdigest()
        previous = info_checks.get(ticket)
        if previous is not None and fingerprint == previous[0]:
            continue
        start_event('info-', f'事件：needs-info 恢復條件重查\n票：{ticket}\n'
                   '只照票尾最後一個恢復條件表查表；條件成立就照表上寫的路由並 commit；'
                   '不成立就什麼都不寫、不 commit、不 notify；需要新判斷就照以下邊界處理。\n'
                   f'{HANDBACK_BOUNDARY}\n來源版本：{fingerprint}\n', subject=ticket,
                   on_success=lambda ticket=ticket, fingerprint=fingerprint: info_checks.__setitem__(
                       ticket, (fingerprint, time.monotonic())),
                   undo=lambda: None)


InboxKey = str | tuple[str, str, str]


def _inbox_key(line: str) -> InboxKey:
    ticket, status_field, *_ = line.split(' | ')
    status = status_field.removeprefix('Status: ')
    if status not in ('needs-triage', 'needs-review'):
        return line
    result = subprocess.run(
        ['git', 'log', '-1', '--format=%H', '--', ticket],
        cwd=REPO, capture_output=True, text=True, check=True)
    commit = result.stdout.strip()
    return ticket, status, commit


def _is_red_ticket(ticket: str) -> bool:
    try:
        text = (REPO / ticket).read_text(encoding='utf-8')
    except OSError:
        return False
    return bool(header_value(text, 'Red'))


def _audit_due(repo: Path, *, interval_days: int, now: datetime | None = None) -> bool:
    if interval_days <= 0:
        return False
    dates = []
    for path in (repo / '.scratch/session-workflow/audits').glob('????-??-??-audit.md'):
        if not path.is_file():
            continue
        try:
            dates.append(datetime.strptime(path.name, '%Y-%m-%d-audit.md').date())
        except ValueError:
            continue
    return not dates or ((now or datetime.now()).date() - max(dates)).days >= interval_days


audit_started_date = None


def maybe_start_periodic_audit(*, trunk_red: bool, inbox_nonempty: bool) -> None:
    global audit_started_date
    if not (not trunk_red and not inbox_nonempty):
        return
    now = datetime.now()
    today = now.date()
    interval_days = int(protocol_config.configured('audit_interval_days', 7))
    if audit_started_date == today or not _audit_due(REPO, interval_days=interval_days, now=now):
        return
    report = f'.scratch/session-workflow/audits/{today}-audit.md'
    config = REPO / '.protocol.json'
    snapshot = config.read_text(encoding='utf-8') if config.exists() else '走預設值'
    prompt = (f'事件：定期協定健康檢核（最近 {interval_days} 天）\n'
              '依 skill `cost-audit`（.protocol/docs/agents/skills/cost-audit/SKILL.md）執行：\n'
              f'./.protocol/tools/cost_report.py --days {interval_days}\n'
              f'./.protocol/tools/agent_scorecard.py --days {interval_days}\n'
              './.protocol/tools/rule_anchor_scan.py\n'
              f'本次 .protocol.json 權重與模型設定快照：\n{snapshot}\n'
              f'將完整報告寫入 {report} 並 commit；報告包含上述設定快照、成本與品質根因、'
              'rule_anchor_scan 結果，與上一份 audits/*-audit.md（若有）對照。\n'
              '禁止自動修改 .protocol.json、權重或程式碼，禁止自動開票；'
              '只產出 2–4 項可執行調整建議交由使用者裁決。\n'
              './.protocol/tools/notify.sh 推播 5 行以內中文摘要到 Telegram：'
              '含本期總額、弄紅／漏網重點、1–2 項最值得裁決的建議與報告路徑。\n')

    def undo() -> None:
        global audit_started_date
        if audit_started_date == today:
            audit_started_date = None

    audit_started_date = today
    start_event('audit-', prompt, lane=GENERAL, undo=undo)


def run_round(processed: set[InboxKey], red_processed: set[str],
              failed_closes: dict[str, tuple[str, float]],
              info_checks: dict[str, tuple[str, float]] | None = None) -> None:
    global _lease_held
    if _scheduler is not None:
        _scheduler.reap()
    holder = _decider_holder()
    if holder is not None:
        _lease_held = True
        print(f'租約在 pid {holder} 手上，交給它的閘門', flush=True)
        return
    if _lease_held:
        _lease_held = False
        print('租約回到 decider_loop，由 loop 裁決', flush=True)
    trunk = _trunk_facts(REPO, now=time.time(), runtime=None, state=None)
    trunk_red = trunk['state'] == 'red'
    if trunk_red:
        culprit = trunk['culprit']
        if trunk['red_handler'] is None and culprit not in red_processed:
            red_processed.add(culprit)
            start_event('red-',
                       '事件：trunk 紅，沒有票指名 culprit\n'
                       f"culprit: {culprit} {trunk['culprit_subject']}\n"
                       + '\n'.join(trunk['red_tests']) + '\n'
                       '依 .protocol/docs/agents/integration.md〈master 紅了〉開票指名 culprit 前 7 碼；\n'
                       '開的票票頭要有 Red: <culprit 前 7 碼>（看板與派工器只認這個）。\n'
                       '開完跑 ./.protocol/tools/services.sh start 讓驗證者重新驗。\n',
                       lane=URGENT, undo=lambda: red_processed.discard(culprit))
        print('trunk 紅，只處理 Red: 待裁／審核票', flush=True)
    handle_flake_alerts()
    if not trunk_red:
        red_processed.clear()
        recheck_info(info_checks if info_checks is not None else {}, trunk.get('verified'))
    current = hits()
    keys = {line: _inbox_key(line) for line in current}
    processed.intersection_update(keys.values())
    for line in list(failed_closes):
        if line not in current:
            del failed_closes[line]
    active_tickets = {line.split(' | ', 1)[0] for line in current}
    for ticket in list(_dirty_closes):
        if ticket not in active_tickets:
            del _dirty_closes[ticket]
    for line in current:
        retry = line in failed_closes
        ticket = line.split(' | ', 1)[0]
        if trunk_red:
            if '| Status: needs-close |' in line or not _is_red_ticket(ticket):
                continue
        key = keys[line]
        if key in processed or retry:
            if not retry:
                continue
            fingerprint, attempted_at = failed_closes[line]
            if (_close_fingerprint(ticket) == fingerprint
                    or time.monotonic() - attempted_at < CLOSE_RETRY_SECONDS):
                continue
        if '| Status: needs-triage |' in line:
            prefix, status = 'triage-', 'needs-triage'
        elif '| Status: needs-review |' in line:
            prefix, status = 'review-', 'needs-review'
        elif '| Status: needs-close |' in line:
            try:
                first = (REPO / ticket).read_text(encoding='utf-8')
            except (OSError, IndexError):
                first = ''
            if ticket_header.status(first) not in (None, 'needs-close'):
                print(f'關票 {ticket}：已不是 needs-close（快照過時），略過', flush=True)
                continue
            _, dirty_until = _dirty_closes.get(ticket, (0, 0.0))
            if dirty_until > 0 and time.monotonic() < dirty_until:
                continue
            processed.add(line)
            process_change = any(t == 'CLAUDE.md' or t.startswith('docs/agents/')  # mount-literal
                                 for t in touches_declared(REPO, ticket))
            close_bin = os.environ.get('DECIDER_LOOP_CLOSE_BIN') or str(CORE / 'tools/close_reproduced.py')  # mount-literal
            fingerprint = _close_fingerprint(ticket)
            attempted_at = time.monotonic()

            def finish(rc, stdout, stderr, wall, line=line, ticket=ticket, retry=retry,
                       fingerprint=fingerprint, attempted_at=attempted_at, process_change=process_change):
                if rc == 3:
                    if '工作樹不乾淨' in stderr:
                        count, _ = _dirty_closes.get(ticket, (0, 0.0))
                        count += 1
                        threshold = _dirty_notify_after()
                        backoff = _dirty_backoff_seconds()
                        if count >= threshold:
                            _dirty_closes[ticket] = (count, time.monotonic() + backoff)
                            if count == threshold:
                                detail = stderr.strip()
                                _notify(
                                    f'關票被擋住：主樹有未提交修改，{ticket} 已連續 {count} 次無法關票，'
                                    f'暫停重試 {int(backoff)} 秒。請檢查並清理主樹未提交檔案。\n{detail}'
                                )
                            print(f'關票 {ticket}：主樹不乾淨（第 {count} 次），退避 {int(backoff)} 秒後再試', flush=True)
                        else:
                            _dirty_closes[ticket] = (count, 0.0)
                            print(f'關票 {ticket}：主樹不乾淨（第 {count}/{threshold} 次），下一輪再試', flush=True)
                    else:
                        _dirty_closes.pop(ticket, None)
                        print(f'關票 {ticket}：可重試（主樹不乾淨或尚未 verified），下一輪再試', flush=True)
                    processed.discard(line)
                    return
                _dirty_closes.pop(ticket, None)
                record_close(ticket, rc, wall)
                if rc != 0:
                    failed_closes[line] = (fingerprint, attempted_at)
                    if retry:
                        print(f'關票 {ticket}：重試仍失敗 exit {rc}', flush=True)
                        return
                else:
                    failed_closes.pop(line, None)
                print(f'關票 {ticket}：exit {rc}', flush=True)
                if rc != 0:
                    start_event('close-', f'票：{ticket}\nclose_reproduced.py exit: {rc}\n'
                                f'{CLOSE_TURN_BOUNDARY}\n'
                                f'stdout:\n{stdout}\nstderr:\n{stderr}\n來源版本：{fingerprint}\n', subject=ticket)
                elif process_change:
                    start_event('skills-', f'事件：流程變更的票已關，做一次技能維護\n票：{ticket}\n'
                                '照 skill `skill-upkeep`（.protocol/docs/agents/skills/skill-upkeep/SKILL.md）。\n'
                                f'來源版本：{fingerprint}\n', subject=ticket)
                    print(f'技能維護 {ticket}：已排一個回合', flush=True)

            if _scheduler is not None:
                if getattr(_scheduler, 'is_claimed', None) and _scheduler.is_claimed(ticket):
                    print(f'關票 {ticket}：已有 turn 認領，下一輪再試', flush=True)
                    processed.discard(line)
                    continue
                started = time.monotonic()
                try:
                    preflight = subprocess.run([close_bin, '--preflight', ticket], cwd=REPO,
                                               capture_output=True, text=True)
                except OSError as error:
                    print(f'關票 {ticket}：預檢無法啟動：{error}', flush=True)
                    processed.discard(line)
                    continue
                if preflight.returncode != 0:
                    finish(preflight.returncode, preflight.stdout, preflight.stderr, time.monotonic() - started)
                    continue
                _dirty_closes.pop(ticket, None)
                def replayed(rc, output, _err, wall, finish=finish, ticket=ticket, close_bin=close_bin):
                    if rc != 0:
                        finish(rc, output, '', wall)
                        return
                    began = time.monotonic()
                    with in_flight_marker(ticket):
                        closed = subprocess.run([close_bin, '--close-only', ticket], cwd=REPO,
                                                capture_output=True, text=True)
                    finish(closed.returncode, closed.stdout, closed.stderr, wall + time.monotonic() - began)
                outcome = _scheduler.submit_replay(ticket, close_bin, replayed)
                if outcome != STARTED:
                    print(f'關票 {ticket}：{"沒有空的車道" if outcome == DEFERRED else "重現起不來"}，下一輪再試', flush=True)
                    processed.discard(line)
                continue
            started = time.monotonic()
            with in_flight_marker(ticket):
                result = subprocess.run([close_bin, ticket], cwd=REPO, capture_output=True, text=True)
            finish(result.returncode, result.stdout, result.stderr, time.monotonic() - started)
            continue
        else:
            continue
        processed.add(key)
        start_event(prefix, f'事件：{status} 交回\n票：{ticket}\n{HANDBACK_BOUNDARY}\n來源版本：{key!r}\n', subject=ticket,
                    undo=lambda key=key: processed.discard(key))

    maybe_start_periodic_audit(trunk_red=trunk_red, inbox_nonempty=bool(current))


def _source_fingerprints() -> dict[Path, str]:
    """Snapshot loaded tools; transient read failures never request a restart."""
    tools = Path(__file__).resolve().parent
    paths = {Path(__file__).resolve()}
    for module in list(sys.modules.values()):
        filename = getattr(module, '__file__', None)
        if filename:
            path = Path(filename).resolve()
            if path.is_relative_to(tools):
                paths.add(path)
    result = {}
    for path in paths:
        try:
            result[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            pass
    return result


def _mounted_entry() -> Path | None:
    """Follow the consumer mount only when it moved from the loaded core."""
    mount = REPO / '.protocol'
    if mount.exists() and mount.resolve() != CORE:
        return mount / 'tools' / Path(__file__).name
    return None


def _changed_sources(original: dict[Path, str]) -> list[str]:
    changed = ['.protocol'] if _mounted_entry() is not None else []
    for path, digest in original.items():
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                changed.append(path.name)
        except OSError:
            pass
    return sorted(changed)


def _reexec(remaining: float) -> None:
    args = []
    skip = False
    for arg in sys.argv[1:]:
        if skip:
            skip = False
        elif arg == '--for':
            skip = True
        elif not arg.startswith('--for='):
            args.append(arg)
    args.extend(['--for', str(remaining)])
    os.execv(sys.executable, [sys.executable, str(_mounted_entry() or Path(__file__).resolve()), *args])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--once', action='store_true')
    mode.add_argument('--watch', action='store_true')
    parser.add_argument('--interval', type=float, default=30)
    parser.add_argument('--for', type=float, dest='duration', default=28800)
    args = parser.parse_args()
    if args.interval <= 0 or args.duration < 0:
        parser.error('--interval 必須大於 0，--for 必須至少 0')
    if 'DECIDER_LOOP_AGENT' in os.environ and os.environ['DECIDER_LOOP_AGENT'] not in ('claude', 'codex'):
        print('DECIDER_LOOP_AGENT 只接受 claude 或 codex', flush=True)
        return 2
    runtime_dir().mkdir(parents=True, exist_ok=True)
    lock = services_registry.lock_path('decider_loop', REPO)
    assert lock is not None
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        if not loop_lock.acquire(handle, float(os.environ.get('CLAUDE_LOOP_LOCK_WAIT_SECONDS', '2'))):
            print('已有另一個 decider_loop.py 在跑', flush=True)
            return 4
        global _scheduler
        _scheduler = None if os.environ.get('DECIDER_LOOP_SERIAL') else Scheduler()
        fingerprints = _source_fingerprints()
        deadline = time.monotonic() + args.duration
        processed: set[InboxKey] = set()
        red_processed: set[str] = set()
        failed_closes: dict[str, tuple[str, float]] = {}
        info_checks: dict[str, tuple[str, float]] = {}
        while True:
            run_round(processed, red_processed, failed_closes, info_checks)
            if args.once or time.monotonic() >= deadline:
                if _scheduler is not None:
                    _scheduler.drain()
                return 0
            remaining = deadline - time.monotonic()
            changed = _changed_sources(fingerprints)
            if changed and remaining > 0 and (_scheduler is None or _scheduler.is_idle()):
                print(f'decider_loop: 原始檔變了，重新載入（{", ".join(changed)}）', flush=True)
                handle.close()
                _reexec(remaining)
            time.sleep(max(0, min(args.interval, deadline - time.monotonic())))


if __name__ == '__main__':
    sys.exit(main())
