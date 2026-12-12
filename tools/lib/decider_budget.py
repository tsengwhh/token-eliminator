#: role: lib
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

from datetime import datetime
import fcntl
import os
import subprocess

import protocol_config
import ticket_header
from repo_scope import repo_scope_id

CLOSE_TURNS_PER_TICKET_PER_DAY = 2
DEFAULT_MAX_TURNS_PER_HOUR = 20
HOURLY_WINDOW_SECONDS = 3600
DEFER_NOTIFY_AFTER_SECONDS = 1800
_invalid_budget_notified = False
_serial_deferred_since: dict[tuple, float] = {}
_serial_deferred_notified: set[tuple] = set()


def today_str() -> str:
    return datetime.now().strftime('%Y-%m-%d')


def max_turns_per_hour() -> int:
    global _invalid_budget_notified
    val = protocol_config.configured('decider_max_turns_per_hour', DEFAULT_MAX_TURNS_PER_HOUR)
    if isinstance(val, int) and not isinstance(val, bool):
        if val > 0:
            return val
        if not _invalid_budget_notified:
            print(f'decider_max_turns_per_hour={val} 無效（必須是正整數），改用預設 {DEFAULT_MAX_TURNS_PER_HOUR}', flush=True)
            _invalid_budget_notified = True
    return DEFAULT_MAX_TURNS_PER_HOUR


def hourly_budget_exceeded(turn_window: list[tuple[float, str]], now: float,
                           notified: bool, notify) -> tuple[int | None, bool]:
    turn_window[:] = [(ts, pfx) for ts, pfx in turn_window if now - ts < HOURLY_WINDOW_SECONDS]
    limit = max_turns_per_hour()
    if len(turn_window) >= limit:
        if not notified:
            notified = True
            counts: dict[str, int] = {}
            for _, pfx in turn_window:
                counts[pfx] = counts.get(pfx, 0) + 1
            breakdown = '、'.join(f'{k}{v}' for k, v in sorted(counts.items()))
            notify(f'decider_loop 達每小時回合上限 {limit}（近 60 分鐘 {len(turn_window)} 次：{breakdown}），新回合暫緩')
        return limit, notified
    return None, False


def park_close_capped_ticket(repo: Path, ticket: str, rc: int, stderr: str,
                             limit: int, notify) -> None:
    ticket_path = repo / ticket
    lock_path = (Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
                 / f'claude-integration-queue-{repo_scope_id(repo)}' / 'queue.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    tail_lines = '\n'.join(stderr.splitlines()[-20:])
    section = (f'\n## 關票回合達上限（{today_str()}）\n\n'
               f'close_reproduced.py exit: {rc}\n\n'
               f'```text\n{tail_lines}\n```\n')
    with lock_path.open('w') as lock_handle:
        fcntl.flock(lock_handle, fcntl.LOCK_EX)
        try:
            text = ticket_path.read_text(encoding='utf-8')
        except OSError as error:
            print(f'關票達上限但無法讀取 {ticket}：{error}', flush=True)
            return
        if ticket_header.status(text) != 'needs-close':
            print(f'關票達上限但 {ticket} 已不是 needs-close，不改', flush=True)
            return
        out: list[str] = []
        in_header = True
        targets = {'Status': 'ready-for-human', 'Owner': 'decider', 'Stage': 'parked'}
        for line in text.splitlines():
            if in_header and line.strip() == '':
                in_header = False
            if in_header:
                matched = False
                for field, value in targets.items():
                    if line.startswith(f'{field}:'):
                        out.append(f'{field}: {value}')
                        matched = True
                        break
                if matched:
                    continue
            out.append(line)
        ticket_path.write_text('\n'.join(out).rstrip('\n') + '\n' + section, encoding='utf-8')
        add = subprocess.run(['git', 'add', '--', ticket], cwd=repo, capture_output=True, text=True)
        if add.returncode != 0:
            print(f'關票達上限 git add 失敗（{ticket}）：{add.stderr.strip()[-200:]}', flush=True)
            return
        commit = subprocess.run(
            ['git', 'commit', '-m', f'docs: park {ticket} after close turn limit', '--only', '--', ticket],
            cwd=repo, capture_output=True, text=True)
        if commit.returncode != 0:
            print(f'關票達上限 git commit 失敗（{ticket}）：{(commit.stderr or commit.stdout).strip()[-200:]}',
                  flush=True)
            return
    msg = f'關票回合達上限：{ticket} 今日已起 {limit} 次仍失敗（exit {rc}），已改為 ready-for-human'
    print(msg, flush=True)
    notify(msg)


def record_defer(deferred_since: dict[tuple, float], deferred_notified: set[tuple],
                 prefix: str, subject: str | None, lane: str, reason: str,
                 now: float, notify) -> None:
    key = (prefix, subject, lane)
    waited = now - deferred_since.setdefault(key, now)
    msg = f'延後 {prefix} subject={subject}：{reason}，已等 {int(waited // 60)} 分'
    print(msg, flush=True)
    if waited >= DEFER_NOTIFY_AFTER_SECONDS and key not in deferred_notified:
        deferred_notified.add(key)
        notify(msg)


def record_serial_defer(prefix: str, limit: int, now: float, notify) -> None:
    record_defer(_serial_deferred_since, _serial_deferred_notified, prefix, None,
                 'serial', f'每小時回合上限 {limit}', now, notify)


def clear_serial_defer(prefix: str) -> None:
    key = (prefix, None, 'serial')
    _serial_deferred_since.pop(key, None)
    _serial_deferred_notified.discard(key)


def maybe_close_on_master(repo: Path, subject: str, close_ticket_bin: str,
                          ticket_header_mod, notify) -> None:
    ticket_path = repo / subject
    try:
        text = ticket_path.read_text(encoding='utf-8')
        lines = text.splitlines()
    except OSError:
        return
    if ticket_header_mod.status(text) != 'needs-close' or not any(line.startswith('## 關票') for line in lines):
        return
    lock_path = (Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
                 / f'claude-integration-queue-{repo_scope_id(repo)}' / 'queue.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('w') as lock_handle:
        fcntl.flock(lock_handle, fcntl.LOCK_EX)
        try:
            current = ticket_path.read_text(encoding='utf-8')
        except OSError:
            return
        if ticket_header_mod.status(current) != 'needs-close':
            return
        res = subprocess.run([close_ticket_bin, subject], cwd=repo, capture_output=True, text=True)
        if res.returncode != 0:
            msg = f'主樹關票失敗（{subject}，exit {res.returncode}）：{(res.stderr or res.stdout).strip()[-200:]}'
            print(msg, flush=True)
            notify(msg)
            return
        paths = [p for p in (subject, '.scratch/QUEUE.md', '.scratch/QUEUE-archive.md') if (repo / p).exists()]
        add = subprocess.run(['git', 'add', '--', *paths], cwd=repo, capture_output=True, text=True)
        if add.returncode != 0:
            msg = f'主樹關票 git add 失敗（{subject}）：{add.stderr.strip()[-200:]}'
            print(msg, flush=True)
            notify(msg)
            return
        commit = subprocess.run(['git', 'commit', '-m', f'docs: close {subject}', '--only', '--', *paths],
                                cwd=repo, capture_output=True, text=True)
        if commit.returncode != 0:
            msg = f'主樹關票 git commit 失敗（{subject}）：{(commit.stderr or commit.stdout).strip()[-200:]}'
            print(msg, flush=True)
            notify(msg)


def flush_record(record: Path | None, outcome: str, legs_tsv_path) -> None:
    if record is None or not record.exists():
        return
    try:
        lines = record.read_text(encoding='utf-8').splitlines()
    except OSError as error:
        print(f'裁決記錄無法讀取：{error}', file=sys.stderr, flush=True)
        return
    finally:
        record.unlink(missing_ok=True)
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
