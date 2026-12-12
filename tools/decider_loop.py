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
import re
import subprocess
import tempfile
import time
from typing import IO

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_snapshot  # noqa: E402
_PRE_IMPORT_FINGERPRINTS = source_snapshot.snapshot_tools_tree(Path(__file__).resolve().parent)

import decider_red
from close_ticket import SHARED_BLOCKERS
import decider_budget
from decider_budget import (
    CLOSE_TURNS_PER_TICKET_PER_DAY, DEFAULT_MAX_TURNS_PER_HOUR,
    DEFER_NOTIFY_AFTER_SECONDS, HOURLY_WINDOW_SECONDS,
)
import decider_close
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
import worktree_lease

from repo_scope import repo_scope_id
from session_role import _decider_holder, _read_decider_lease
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
_red_wait_since: dict[str, float] = {}
_close_turns_today: dict[tuple[str, str], int] = {}
_turn_window: list[tuple[float, str]] = []
_hourly_budget_notified = False


def _record_started_turn(prefix: str, subject: str | None = None) -> None:
    _turn_window.append((time.monotonic(), prefix))
    if prefix == 'close-' and subject:
        key = (decider_budget.today_str(), subject)
        _close_turns_today[key] = _close_turns_today.get(key, 0) + 1


def _hourly_budget_exceeded(now: float | None = None) -> int | None:
    global _hourly_budget_notified
    limit, _hourly_budget_notified = decider_budget.hourly_budget_exceeded(
        _turn_window, time.monotonic() if now is None else now, _hourly_budget_notified, _notify)
    return limit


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


_last_turn_deferred = False
_last_turn_started = False


def start_turn(prefix: str, content: str) -> bool:
    global _last_turn_deferred, _last_turn_started
    _last_turn_deferred = False
    _last_turn_started = False
    budget_limit = _hourly_budget_exceeded()
    if budget_limit is not None:
        decider_budget.record_serial_defer(prefix, budget_limit, time.monotonic(), _notify)
        _last_turn_deferred = True
        return False
    event_path = _write_event(prefix, content)
    turn_bin = os.environ.get('DECIDER_LOOP_TURN_BIN') or str(CORE / 'tools/decider_turn.sh')  # mount-literal
    agent = _pick_agent(event_path)
    if agent is None:
        _last_turn_deferred = True
        return False
    print(f'起 turn（{agent}）：事件 {event_path}', flush=True)
    try:
        turn = subprocess.Popen([turn_bin, agent, event_path], cwd=REPO)
    except OSError as error:
        print(f'turn 無法啟動：{error}', flush=True)
        return False
    _last_turn_started = True
    _record_started_turn(prefix, None)
    decider_budget.clear_serial_defer(prefix)
    turn.wait()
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
URGENT, GENERAL, UPKEEP = 'urgent', 'general', 'upkeep'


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


class Scheduler:
    """Non-blocking lanes (issues/494): each turn runs in its own worktree and lands through land.sh."""

    def __init__(self) -> None:
        self.turns: list[Turn] = []
        self.backlog: list[tuple] = []
        self.deliveries: dict[str, dict] = {}
        self.slots = {URGENT: int(os.environ.get('DECIDER_LOOP_URGENT_SLOTS', '1')),
                      GENERAL: int(os.environ.get('DECIDER_LOOP_GENERAL_SLOTS', '2')),
                      UPKEEP: int(os.environ.get('DECIDER_LOOP_UPKEEP_SLOTS', '1'))}
        self.claims_dir = runtime_dir() / 'claims'
        self._leases: dict[str, worktree_lease.WorktreeLease] = {}
        self._deferred_since: dict[tuple, float] = {}
        self._deferred_notified: set[tuple] = set()

    def _record_defer(self, prefix: str, subject: str | None, lane: str, reason: str) -> None:
        decider_budget.record_defer(self._deferred_since, self._deferred_notified,
                                    prefix, subject, lane, reason, time.monotonic(), _notify)

    def _release_lease(self, name: str) -> None:
        lease = self._leases.pop(name, None)
        if lease is None:
            return
        try:
            lease.release()
        except Exception as error:
            print(f'釋放 worktree 租約失敗（{name}）：{error}', flush=True)

    def is_idle(self) -> bool:
        return not self.turns and not self.backlog

    def _env(self, owner: str, claims: Path, snapshot: Path) -> dict[str, str]:
        return {**os.environ, 'DECIDER_TURN_OWNER': owner, 'DECIDER_CLAIMS_FILE': str(claims),
                'DECIDER_SNAPSHOT_FILE': str(snapshot), 'DECIDER_CLAIMS_DIR': str(self.claims_dir)}

    def _claim_bin(self) -> str:
        return os.environ.get('DECIDER_LOOP_CLAIM_BIN') or str(CORE / 'tools/claim_ticket.sh')  # mount-literal

    def running_in(self, lane: str) -> int:
        return sum(1 for t in self.turns if t.proc is not None and t.lane == lane)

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

    def submit(self, prefix, content, subject, lane, on_success=None, undo=None, on_failure=None) -> str:
        return decider_delivery.submit(self, prefix, content, subject, lane, on_success, undo, on_failure,
                                       DEFERRED, EVENT_RETRY_SECONDS, EVENT_MAX_FAILURES)

    def _submit(self, prefix, content, subject, lane, on_success=None, undo=None, on_failure=None) -> str:
        running = self.running_in(lane)
        slot_limit = self.slots[lane]
        if running >= slot_limit:
            occupants = '、'.join(
                f'{getattr(t, "prefix", "")}{t.subject or t.owner}'
                for t in self.turns if t.proc is not None and t.lane == lane
            )
            self._record_defer(prefix, subject, lane, f'{lane} 名額 {running}/{slot_limit} 被 {occupants} 佔用')
            return self._defer(prefix, content, subject, lane, on_success, undo, on_failure)
        budget_limit = _hourly_budget_exceeded()
        if budget_limit is not None:
            self._record_defer(prefix, subject, lane, f'每小時回合上限 {budget_limit}')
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
        tree = REPO / '.worktrees' / name
        try:
            lease = worktree_lease.acquire(REPO, name, owner=owner, tree=tree)
        except (worktree_lease.LeaseError, OSError, ValueError) as error:
            print(f'turn 的 worktree 租約取得失敗（{name}）：{error}', flush=True)
            self._release(owner, claims)
            if on_failure is not None:
                on_failure()
            return FAILED
        self._leases[name] = lease
        started = False
        try:
            wt_bin = os.environ.get('DECIDER_LOOP_WORKTREE_BIN') or str(CORE / 'tools/new_worktree.sh')  # mount-literal
            try:
                made = subprocess.run([wt_bin, name, '--branch'], cwd=REPO, capture_output=True, text=True,
                                      env={**os.environ, 'CLAUDE_PUSH_TICKET': subject or name})
            except OSError as error:
                made = subprocess.CompletedProcess([wt_bin], 127, '', str(error))
            if made.returncode != 0:
                print(f'turn 的 worktree 開不起來：exit {made.returncode} stderr={made.stderr}', flush=True)
                self._release(owner, claims)
                if on_failure is not None:
                    on_failure()
                return FAILED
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
                if on_failure is not None:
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
                    if on_failure is not None:
                        on_failure()
                    return FAILED
            turn = Turn(proc, lane, subject, tree, claims, snapshot, owner, on_success, undo, on_failure,
                        record=record)
            turn.prefix = prefix
            self.turns.append(turn)
            self._deferred_since.pop((prefix, subject, lane), None)
            self._deferred_notified.discard((prefix, subject, lane))
            _record_started_turn(prefix, subject)
            started = True
            return STARTED
        finally:
            if not started:
                self._release_lease(name)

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
        try:
            self.turns.remove(turn)
            if turn.record is not None:
                turn.record.unlink(missing_ok=True)
            self._release(turn.owner, turn.claims)
        finally:
            self._release_lease(turn.tree.name)

    def _flush_record(self, turn: Turn, outcome: str) -> None:
        decider_budget.flush_record(turn.record, outcome, legs_tsv_path)

    def _maybe_close_on_master(self, subject: str) -> None:
        decider_budget.maybe_close_on_master(
            REPO, subject, _tool_bin('DECIDER_LOOP_CLOSE_TICKET_BIN', 'close_ticket.sh'), ticket_header, _notify)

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
                decider_delivery.report_lost_tickets(REPO, turn.tree.name, _notify)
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
            if not self.turns:
                if self.backlog:
                    print(f'drain 結束，backlog 還有 {len(self.backlog)} 個事件，主體被別人持有', flush=True)
                return
            time.sleep(poll)
        print(f'drain 逾時，仍有 {len(self.turns)} 個 turn 沒收完', flush=True)


def _run_serial_turn(prefix, content, subject, lane, succeeded, pending, failed) -> str:
    global _last_turn_deferred
    _last_turn_deferred = False
    if start_turn(prefix, content):
        if _last_turn_started and prefix == 'close-' and subject:
            key = (decider_budget.today_str(), subject)
            _close_turns_today[key] = _close_turns_today.get(key, 0) + 1
        succeeded()
        return STARTED
    if _last_turn_deferred:
        pending()
        return FAILED
    if prefix == 'close-' and subject and _last_turn_started:
        key = (decider_budget.today_str(), subject)
        _close_turns_today[key] = _close_turns_today.get(key, 0) + 1
    failed()
    return FAILED


_scheduler: Scheduler | None = None
_serial = decider_delivery.SerialDelivery(_run_serial_turn)


def _active_delivery():
    return _scheduler if _scheduler is not None else _serial


def start_event(prefix: str, content: str, *, subject: str | None = None, lane: str = GENERAL,
                on_success=None, undo=None, on_failure=None) -> str:
    """Run one event as a turn: queued in the scheduler when there is one, else synchronously."""
    if _scheduler is not None:
        return _scheduler.submit(prefix, content, subject, lane, on_success, undo, on_failure)
    return _serial.submit(prefix, content, subject, lane, on_success, undo, on_failure,
                          DEFERRED, EVENT_RETRY_SECONDS, EVENT_MAX_FAILURES)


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


def record_close(ticket: str, rc: int, wall: float = 0) -> None:
    decider_close.record_close(REPO, ticket, rc, wall, legs_tsv_path)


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
    by_number: dict[tuple[Path, int], list[str]] = {}
    for path in sorted(REPO.glob('.scratch/*/issues/*.md')):
        text = path.read_text(encoding='utf-8')
        status, owner = header(text)
        number = path.name.split('-', 1)[0]
        if re.fullmatch(r'[0-9]+', number):
            by_number.setdefault((path.parent, int(number)), []).append(text)
        if status == 'needs-info' and owner == 'decider':
            waiting[str(path.relative_to(REPO))] = path
        if status in ('resolved', 'wontfix'):
            closed.setdefault(path.parent, []).append(path.name.split('-', 1)[0])
    for ticket in list(info_checks):
        if ticket not in waiting:
            del info_checks[ticket]
            decider_delivery.forget(_active_delivery(), 'info-', ticket)
    for ticket, path in waiting.items():
        text = path.read_text(encoding='utf-8')
        declared = ticket_header.field(text, 'Recheck-After')
        sources = sorted(closed.get(path.parent, []))
        if declared is not None:
            if not re.fullmatch(r'[0-9]+(?:\s*,\s*[0-9]+)*', declared):
                print(f'{ticket}: Recheck-After blocked: invalid or empty ticket list', flush=True)
                continue
            sources = []
            blocked = None
            for number in dict.fromkeys(int(n.strip()) for n in declared.split(',')):
                matches = by_number.get((path.parent, number), [])
                if len(matches) != 1:
                    blocked = f'#{number} has {len(matches)} matching tickets (expected 1)'
                    break
                if ticket_header.status(matches[0]) != 'resolved':
                    blocked = f'#{number} is {ticket_header.status(matches[0])}, expected resolved'
                    break
                sources.append(matches[0])
            if blocked is not None:
                print(f'{ticket}: Recheck-After blocked: {blocked}', flush=True)
                continue
        fingerprint = hashlib.sha256(
            ((verified or '') + '\n' + '\n'.join(sources) + '\n' + text).encode()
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
    return decider_red.is_red_ticket(REPO, ticket)
def _retire_cleared_red_tickets(verified: str) -> list[str]: return decider_red.retire_cleared_red_tickets(REPO, verified, scheduler=_scheduler, notify=_notify)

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
    snapshot = protocol_config.config_snapshot(REPO)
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
    start_event('audit-', prompt, lane=UPKEEP, undo=undo)


def _lease_stale_idle(now: float) -> tuple[float, float] | None:
    """(閒置小時, 門檻小時)：租約 heartbeat 已過換手門檻時；否則（含沒有 heartbeat）`None`。"""
    try:
        threshold = float(os.environ.get('CLAUDE_DECIDER_STALE_HOURS') or 2)
    except ValueError:
        threshold = 2.0
    try:
        heartbeat = int(_read_decider_lease()['heartbeat'])
    except (KeyError, ValueError):
        return None
    idle = (now - heartbeat) / 3600
    return (idle, threshold) if idle >= threshold else None


_close_freeze: dict | None = None


def run_round(processed: set[InboxKey], red_processed: set[str],
              failed_closes: dict[str, tuple[str, float]],
              info_checks: dict[str, tuple[str, float]] | None = None) -> None:
    global _lease_held, _close_freeze
    if _scheduler is not None:
        _scheduler.reap()
    else:
        _serial.retry_backlog(DEFERRED, EVENT_RETRY_SECONDS, EVENT_MAX_FAILURES)
    holder = _decider_holder()
    if holder is not None:
        stale_idle = _lease_stale_idle(time.time())
        if stale_idle is None:
            _lease_held = True
            print(f'租約在 pid {holder} 手上，交給它的閘門', flush=True)
            return
        hours, threshold = stale_idle
        print(f'租約 pid {holder} heartbeat 閒置 {hours:.1f} 小時，≥ {threshold:g} 小時，不讓路',
              flush=True)
    if _lease_held:
        _lease_held = False
        print('租約回到 decider_loop，由 loop 裁決', flush=True)
    trunk = _trunk_facts(REPO, now=time.time(), runtime=None, state=None)
    trunk_red = trunk['state'] == 'red'
    if trunk_red:
        culprit = trunk['culprit']
        if trunk['red_handler'] is None and culprit not in red_processed:
            if decider_red.red_open_deferred(trunk, culprit, time.monotonic(), _red_wait_since):
                print(f"trunk 紅，但 master 比驗證者上次驗紅的 tip 多 {trunk.get('red_ahead')} 個 commit，"
                      '等驗證完成再決定開不開票', flush=True)
            else:
                red_processed.add(culprit)
                start_event('red-', decider_red.red_prompt(trunk, culprit, origin=decider_red.culprit_origin_ticket(REPO, culprit)),
                           lane=URGENT, undo=lambda: red_processed.discard(culprit))
        print('trunk 紅，只處理 Red: 待裁／審核票', flush=True)
    handle_flake_alerts()
    if not trunk_red:
        red_processed.clear()
        _red_wait_since.clear()
        decider_delivery.forget(_active_delivery(), 'red-')
        recheck_info(info_checks if info_checks is not None else {}, trunk.get('verified'))
        if trunk.get('verified'):
            for rel in _retire_cleared_red_tickets(trunk['verified']):
                print(f'修紅票 {rel}：verified 已含 culprit、尚未開工，送結案路由', flush=True)
    _close_freeze = decider_close.recheck(REPO, _close_freeze, trunk.get('verified'), processed, failed_closes, _notify)
    current = hits()
    keys = {line: _inbox_key(line) for line in current}
    processed.intersection_update(keys.values())
    for line in list(failed_closes):
        if line not in current:
            del failed_closes[line]
            decider_delivery.forget(_active_delivery(), 'close-', line.split(' | ', 1)[0])
    active_tickets = {line.split(' | ', 1)[0] for line in current}
    decider_delivery.forget(_active_delivery(), ('triage-', 'review-'), keep_subjects=active_tickets)
    for ticket in list(_dirty_closes):
        if ticket not in active_tickets:
            del _dirty_closes[ticket]
    for line in current:
        retry = line in failed_closes
        ticket = line.split(' | ', 1)[0]
        if _close_freeze is not None and '| Status: needs-close |' in line:
            _close_freeze['blocked'].add(ticket)
            continue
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
                global _close_freeze
                if rc == 6:
                    name = decider_close.blocker_name(stderr)
                    if _close_freeze is not None or name is not None:
                        processed.discard(line)
                        failed_closes.pop(line, None)
                        _close_freeze = decider_close.freeze(REPO, _close_freeze, ticket, name, stderr, stdout, trunk.get('verified'), _notify, start_event)
                        return
                    message = f'關票 {ticket}：exit 6 但沒有可辨識的共用阻塞名，照一般關票失敗處理'
                    print(message, flush=True)
                    _notify(message)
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
                    if _close_turns_today.get((decider_budget.today_str(), ticket), 0) >= CLOSE_TURNS_PER_TICKET_PER_DAY:
                        decider_budget.park_close_capped_ticket(REPO, ticket, rc, stderr, CLOSE_TURNS_PER_TICKET_PER_DAY, _notify)
                    else:
                        start_event('close-', f'票：{ticket}\nclose_reproduced.py exit: {rc}\n'
                                    f'{CLOSE_TURN_BOUNDARY}\n'
                                    f'stdout:\n{stdout}\nstderr:\n{stderr}\n來源版本：{fingerprint}\n', subject=ticket)
                elif process_change:
                    start_event('skills-', f'事件：流程變更的票已關，做一次技能維護\n票：{ticket}\n'
                                '照 skill `skill-upkeep`（.protocol/docs/agents/skills/skill-upkeep/SKILL.md）。\n'
                                f'來源版本：{fingerprint}\n', subject=ticket, lane=UPKEEP)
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
                began = time.monotonic()
                with in_flight_marker(ticket):
                    try:
                        checked = subprocess.run([close_bin, '--check', ticket], cwd=REPO,
                                                 capture_output=True, text=True)
                    except OSError as error:
                        print(f'關票 {ticket}：檢查無法啟動：{error}', flush=True)
                        processed.discard(line)
                        continue
                    if checked.returncode == 0:
                        checked = subprocess.run([close_bin, '--close-only', ticket], cwd=REPO,
                                                 capture_output=True, text=True)
                finish(checked.returncode, checked.stdout, checked.stderr, time.monotonic() - began)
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
    return source_snapshot.source_fingerprints(Path(__file__), _PRE_IMPORT_FINGERPRINTS)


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
        global _scheduler, _serial
        _scheduler = None if os.environ.get('DECIDER_LOOP_SERIAL') else Scheduler()
        _serial = decider_delivery.SerialDelivery(_run_serial_turn)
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
