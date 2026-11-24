#!/usr/bin/env python3
#: usage: ./.protocol/tools/remote_chat.py --once | --watch [--interval N] [--for SECONDS]
#: role: cli
"""Consume the Telegram pending file in its own turns, apart from decider_loop (issues/485).

The pending file has exactly one consumer: this tool. A round first settles the
previous turn's tree (land.sh), then turns everything pending into one event and
runs one turn in the fixed worktree `.worktrees/remote-chat`. It never looks at
the decider lease, the inbox or trunk state. The turn writes only in its tree;
its changes reach master through land.sh with ticket claims.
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
import json
import os
import subprocess
import time
import uuid

import loop_lock

from repo_scope import repo_scope_id

from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()
CORE = core_root()
NAME = 'remote-chat'
CLAIM_RULE = (
    '改任何票之前先 ./.protocol/tools/claim_ticket.sh <票檔>；領不到就不改，'
    '用 notify.sh 告訴使用者那張票正在被處理。所有改動 commit 在這棵樹的分支上，不碰主樹。'
    'notify.sh 一律用主樹的絕對路徑：' + str(REPO / '.protocol/tools/notify.sh') + '。'
)


def runtime_dir() -> Path:
    return Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / f'claude-remote-chat-{repo_scope_id(REPO)}'


def state_path() -> Path:
    base = os.environ.get('XDG_STATE_HOME') or str(Path.home() / '.local/state')
    return Path(base) / f'claude-remote-chat-{repo_scope_id(REPO)}' / 'session.json'


def idle_seconds() -> float:
    return float(os.environ.get('REMOTE_CHAT_IDLE_SECONDS') or 21600)


def load_state() -> dict | None:
    """The current session, or None when the file is missing or broken (then the next turn starts fresh)."""
    try:
        data = json.loads(state_path().read_text(encoding='utf-8'))
        if isinstance(data['session_id'], str) and data['session_id']:
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def save_state(session_id: str, last_turn_at: float | None) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    temp.write_text(json.dumps({'session_id': session_id, 'last_turn_at': last_turn_at}), encoding='utf-8')
    os.replace(temp, path)


SESSION_LOST = ('No conversation found', 'session not found', 'Session not found')
WRAP_UP = ('這段對話即將換新。把這段對話裡還沒收斂成票或 Decision 的想法，條列 append 到 '
           '.scratch/remote-notes/<YYYY-MM-DD>.md 並 commit；沒有就什麼都不寫。')


def pending_path() -> Path:
    return Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / 'claude-telegram-pending'


def _bin(env: str, name: str) -> str:
    return os.environ.get(env) or str(CORE / 'tools' / name)  # mount-literal


def _notify(message: str) -> None:
    try:
        subprocess.run([_bin('REMOTE_CHAT_NOTIFY_BIN', 'notify.sh'), message], cwd=REPO)
    except OSError as error:
        print(f'通知失敗：{error}', flush=True)


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', *args], cwd=REPO, capture_output=True, text=True)


def _tree() -> Path:
    return REPO / '.worktrees' / NAME


def _release(claims: Path) -> None:
    subprocess.run([_bin('REMOTE_CHAT_CLAIM_BIN', 'claim_ticket.sh'), '--release', str(claims)],
                   cwd=REPO, capture_output=True, text=True)


def _ahead() -> int:
    """Commits the tree's branch has beyond the trunk; land.sh's exit 2 also means usage, so ask git."""
    trunk = _git('rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()
    counted = _git('rev-list', '--count', f'{trunk}..{NAME}')
    return int(counted.stdout.strip()) if counted.returncode == 0 and counted.stdout.strip() else 1


def _land(claims: Path, snapshot: Path) -> bool:
    """Land the tree; True when it is gone or parked, False when the next round must retry."""
    tree = _tree()
    result = subprocess.run([_bin('REMOTE_CHAT_LAND_BIN', 'land.sh'), str(tree), '--claims', str(claims),
                             '--snapshot', str(snapshot)], cwd=REPO, capture_output=True, text=True)
    rc = result.returncode
    if rc == 3:
        print(f'落地 {NAME}：exit 3，下一輪重試', flush=True)
        return False
    if rc == 0:
        print(f'落地 {NAME}：完成', flush=True)
    elif rc == 2 and _ahead() == 0:
        print(f'落地 {NAME}：沒有改動', flush=True)
        _git('worktree', 'remove', str(tree))
        _git('branch', '-d', NAME)
    else:
        stuck = f'{NAME}-stuck-{time.time_ns()}'
        _git('worktree', 'move', str(tree), str(REPO / '.worktrees' / stuck))
        _git('branch', '-m', NAME, stuck)
        message = (f'遠端對話的改動沒能落地（exit {rc}），已原封不動留在 '
                   f'{REPO / ".worktrees" / stuck}：{result.stderr.strip()[-200:]}')
        print(message, flush=True)
        _notify(message)
    return True


def _paths(stamp: str) -> tuple[Path, Path]:
    directory = runtime_dir() / 'claims'
    directory.mkdir(parents=True, exist_ok=True)
    claims, snapshot = directory / f'{stamp}.claims', directory / f'{stamp}.snapshot'
    claims.touch()  # land.sh dies on a --claims/--snapshot file that does not exist
    snapshot.touch()
    return claims, snapshot


def _settle_leftover() -> bool:
    """Land a tree an earlier round left behind; False means retry next round, no new turn."""
    if not _tree().exists():
        return True
    marker = runtime_dir() / 'leftover-stamp'
    stamp = marker.read_text(encoding='utf-8').strip() if marker.exists() else 'leftover'
    claims, snapshot = _paths(stamp)
    done = _land(claims, snapshot)
    if done:
        _release(claims)
        marker.unlink(missing_ok=True)
    return done


def retry_path() -> Path:
    return runtime_dir() / 'telegram-retry'


def defer_lines(lines: list[str]) -> None:
    """Put taken-but-unprocessed lines back; a private file, because telegram_watch.sh appends to pending."""
    path = retry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    temp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.replace(temp, path)


def take_pending() -> str | None:
    events = runtime_dir() / 'events'
    parts = []
    for source in (retry_path(), pending_path()):
        if source.exists() and source.stat().st_size > 0:
            events.mkdir(parents=True, exist_ok=True)
            captured = events / f'telegram-{time.time_ns()}.txt'
            os.replace(source, captured)
            body = captured.read_text(encoding='utf-8')
            parts.append(body if body.endswith('\n') else body + '\n')
    return ''.join(parts) if parts else None


def write_event(body: str) -> Path:
    events = runtime_dir() / 'events'
    events.mkdir(parents=True, exist_ok=True)
    event = events / f'telegram-{time.time_ns()}.txt'
    event.write_text('事件：使用者從 Telegram 傳來訊息\n' + body.rstrip('\n')
                     + '\n' + CLAIM_RULE + '\n', encoding='utf-8')
    return event


def run_turn(event: Path, session_id: str, mode: str) -> str:
    stamp = str(time.time_ns())
    claims, snapshot = _paths(stamp)
    _notify('收到，處理中')
    env = {**os.environ, 'CLAUDE_PUSH_TICKET': NAME}
    made = subprocess.run([_bin('REMOTE_CHAT_WORKTREE_BIN', 'new_worktree.sh'), NAME, '--branch'],
                          cwd=REPO, capture_output=True, text=True, env=env)
    if made.returncode != 0:
        message = f'遠端對話的 worktree 開不起來：{made.stderr.strip()[-200:]}'
        print(message, flush=True)
        _notify(message)
        return 'no-tree'
    env = {**os.environ, 'DECIDER_TURN_OWNER': f'remote-chat-{stamp}',
           'DECIDER_CLAIMS_FILE': str(claims), 'DECIDER_SNAPSHOT_FILE': str(snapshot)}
    env.pop('DECIDER_CLAIMS_DIR', None)
    print(f'起 turn：事件 {event}，樹 {_tree()}', flush=True)
    output = ''
    try:
        result = subprocess.run([_bin('REMOTE_CHAT_TURN_BIN', 'remote_chat_turn.sh'), str(_tree()),
                                 str(event), session_id, mode], cwd=REPO, env=env,
                                capture_output=True, text=True)
        output = result.stdout + result.stderr
        print(output, end='', flush=True)
        if mode == 'resume' and result.returncode != 0 and any(m in output for m in SESSION_LOST):
            print(f'session {session_id} 找不到，下一則訊息改走新 session', flush=True)
            state_path().unlink(missing_ok=True)
            output = 'lost'
        else:
            output = ''
    except OSError as error:
        print(f'turn 無法啟動：{error}', flush=True)
    done = False
    try:
        done = _land(claims, snapshot)
    finally:
        if done:
            _release(claims)
        else:  # exit 3: the retry next round must present the same claims
            (runtime_dir() / 'leftover-stamp').write_text(stamp, encoding='utf-8')
    return output


def _turn(body: str, session_id: str, mode: str) -> None:
    outcome = run_turn(write_event(body), session_id, mode)
    if outcome not in ('lost', 'no-tree'):
        save_state(session_id, time.time())


def _rotate() -> None:
    """Wrap up the old session (when there is a resumable one), then switch to a fresh id."""
    state = load_state()
    if state is not None and state.get('last_turn_at') is not None:
        if _settle_leftover():
            _turn(WRAP_UP, state['session_id'], 'resume')
    save_state(str(uuid.uuid4()), None)


def _converse(lines: list[str]) -> None:
    body = '\n'.join(lines)
    state = load_state()
    if state is not None and state.get('last_turn_at') is not None \
            and time.time() - state['last_turn_at'] > idle_seconds():
        _rotate()
        state = load_state()
    if state is None:
        state = {'session_id': str(uuid.uuid4()), 'last_turn_at': None}
    mode = 'new' if state.get('last_turn_at') is None else 'resume'
    _turn(body, state['session_id'], mode)


def run_round() -> None:
    if not _settle_leftover():
        return
    text = take_pending()
    if text is None:
        return
    group: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip() == '/new':
            if group:
                _converse(group)
                group = []
            if not _settle_leftover():
                defer_lines(lines[index:])
                return
            _rotate()
            _notify('已開新對話')
        else:
            group.append(line)
    if group:
        _converse(group)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--once', action='store_true')
    mode.add_argument('--watch', action='store_true')
    parser.add_argument('--interval', type=float, default=10)
    parser.add_argument('--for', type=float, dest='duration', default=28800)
    args = parser.parse_args()
    if args.interval <= 0 or args.duration < 0:
        parser.error('--interval 必須大於 0，--for 必須至少 0')
    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'loop.lock').open('a') as handle:
        if not loop_lock.acquire(handle, float(os.environ.get('CLAUDE_LOOP_LOCK_WAIT_SECONDS', '2'))):
            print('已有另一個 remote_chat.py 在跑', flush=True)
            return 4
        deadline = time.monotonic() + args.duration
        while True:
            run_round()
            if args.once or time.monotonic() >= deadline:
                return 0
            time.sleep(max(0, min(args.interval, deadline - time.monotonic())))


if __name__ == '__main__':
    sys.exit(main())
