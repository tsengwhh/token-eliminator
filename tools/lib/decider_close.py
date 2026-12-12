#: role: lib
#: usage: Imported by decider_loop for close logging and the shared circuit breaker.
"""Freeze the close lane until a new verified ref passes its shared guard."""
# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import json
import os
import subprocess
import time
from datetime import datetime
import ticket_header

from close_ticket import SHARED_BLOCKERS


def _blocker_ticket(repo: Path, name: str) -> str | None:
    result = subprocess.run(['git', 'ls-tree', '-r', '--name-only', 'master', '--', '.scratch'], cwd=repo, capture_output=True, text=True)
    for path in result.stdout.splitlines():
        if not Path(path).match('.scratch/*/issues/*.md'):
            continue
        text = subprocess.run(['git', 'show', f'master:{path}'], cwd=repo,
                              capture_output=True, text=True).stdout
        if (ticket_header.field(text, 'Blocker') == name
                and ticket_header.status(text) not in ('resolved', 'wontfix', None)):
            return path
    return None


def blocker_name(stderr: str) -> str | None:
    try:
        payload = json.loads(stderr.rstrip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    value = payload.get('shared_blocker') if isinstance(payload, dict) else None
    if not isinstance(value, str):
        return None
    return value if value in SHARED_BLOCKERS else None


def freeze(repo: Path, frozen: dict | None, ticket: str, name: str | None, stderr: str, stdout: str,
           verified: str | None, notify, start_event) -> dict:
    if frozen is not None:
        frozen['blocked'].add(ticket)
        return frozen
    frozen = dict(name=name, since=time.monotonic(), blocked={ticket}, verified=verified)
    repair = _blocker_ticket(repo, name)
    if repair is None:
        start_event('blocker-', f'事件：關票共用阻塞 {name}\n'
                    '照 skill open-ticket（.protocol/docs/agents/skills/open-ticket/SKILL.md）開一張修復票。\n'
                    f'票頭寫 Blocker: {name} 和 Origin: <本事件檔名>；'
                    '路由 ready-for-agent / push / implement。不要直接修復。\n'
                    f'第一次失敗的票：{ticket}\nstdout:\n{stdout}\nstderr:\n{stderr}\n', subject=name)
    notify(f'關票熔斷：{name}，被擋的票：{ticket}，修復票：{repair or "已起 blocker- 回合開票"}')
    return frozen


def recheck(repo: Path, frozen: dict | None, verified: str | None, processed: set,
            failed_closes: dict, notify) -> dict | None:
    if frozen is None or not verified or verified == frozen['verified']:
        return frozen
    frozen['verified'] = verified
    python = repo / '.venv/bin/python'
    try:
        checked = subprocess.run([str(python) if python.exists() else sys.executable,
                                  *SHARED_BLOCKERS[frozen['name']]], cwd=repo,
                                 capture_output=True, text=True,
                                 env={**os.environ, 'PROTOCOL_REPO_ROOT': str(repo)})
    except OSError as error:
        print(f'關票阻塞重查失敗：{error}', flush=True)
        return frozen
    if checked.returncode != 0:
        return frozen
    blocked = frozen['blocked']
    for key in list(processed):
        if isinstance(key, str) and key.split(' | ', 1)[0] in blocked:
            processed.discard(key)
    for line in list(failed_closes):
        if line.split(' | ', 1)[0] in blocked:
            del failed_closes[line]
    notify(f"關票解凍：{frozen['name']}，熔斷 {int(time.monotonic() - frozen['since'])} 秒，恢復關票 {len(blocked)} 張")
    return None


def record_close(repo: Path, ticket: str, rc: int, wall: float, legs_tsv_path) -> None:
    try:
        first = (repo / ticket).read_text(encoding='utf-8').splitlines()[0]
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

