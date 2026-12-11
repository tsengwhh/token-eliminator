"""Red-ticket classification, event text, and bounded verifier waiting."""
#: role: lib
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
import re
import subprocess

from board_model import header_value
from repo_scope import repo_scope_id
import run_state
import ticket_header

RED_WAIT_SECONDS_DEFAULT = 1800


def _red_wait_seconds() -> float:
    try:
        return float(os.environ.get('CLAUDE_DECIDER_RED_WAIT_SECONDS') or RED_WAIT_SECONDS_DEFAULT)
    except ValueError:
        return float(RED_WAIT_SECONDS_DEFAULT)


def red_open_deferred(trunk: dict, culprit: str, now: float, since: dict[str, float]) -> bool:
    """Wait for the verifier after master advances, bounded by elapsed time."""
    ahead = trunk.get('red_ahead') or 0
    if not trunk.get('verifier_armed') or ahead <= 0:
        since.pop(culprit, None)
        return False
    started = since.setdefault(culprit, now)
    return now - started < _red_wait_seconds()


def is_red_ticket(repo: Path, ticket: str) -> bool:
    try:
        text = (repo / ticket).read_text(encoding='utf-8')
    except OSError:
        return False
    return bool(header_value(text, 'Red'))


def ticket_by_number(repo: Path, feature: str | None, number: int) -> str | None:
    """Repo-relative ticket path for issues/<number>, unique across the features searched."""
    pattern = f'.scratch/{feature}/issues/*.md' if feature else '.scratch/*/issues/*.md'
    matches = sorted(
        p.relative_to(repo).as_posix()
        for p in repo.glob(pattern)
        if (m := re.match(r'(\d+)-', p.name)) and int(m[1]) == number
    )
    return matches[0] if len(matches) == 1 else None


def culprit_origin_ticket(repo: Path, culprit: str) -> str | None:
    """`issues/880`: the ticket whose work introduced `culprit`, from (i) the commit message, else (ii) a push-leg merge."""
    try:
        msg_proc = subprocess.run(
            ['git', 'log', '-1', '--format=%B', culprit],
            cwd=repo, capture_output=True, text=True,
        )
    except OSError:
        return None
    if msg_proc.returncode == 0:
        m = re.search(r'(?<![\w/-])(?:([a-z0-9]+(?:-[a-z0-9]+)*)/)?issues/0*(\d+)(?!\d)', msg_proc.stdout)
        if m:
            found = ticket_by_number(repo, m.group(1), int(m.group(2)))
            if found is not None:
                return found
    try:
        merges_proc = subprocess.run(
            ['git', 'log', '--all', '--merges', '--format=%H%x09%P%x09%s'],
            cwd=repo, capture_output=True, text=True,
        )
    except OSError:
        return None
    if merges_proc.returncode != 0:
        return None
    for line in merges_proc.stdout.splitlines():
        parts = line.split('\t', 2)
        if len(parts) != 3:
            continue
        _sha, parents_str, subject = parts
        parents = parents_str.split()
        if len(parents) != 2:
            continue
        sm = re.match(r'^Merge master \([0-9a-f]+\) into push/(\S+)$', subject)
        if not sm:
            continue
        branch_first = sm.group(1).split('/', 1)[0]
        bm = re.match(r'^-scratch-(.+?)-issues-(\d+)-', branch_first)
        if not bm:
            continue
        p1, p2 = parents
        try:
            in_p1 = subprocess.run(
                ['git', 'merge-base', '--is-ancestor', culprit, p1],
                cwd=repo, capture_output=True,
            ).returncode == 0
            in_p2 = subprocess.run(
                ['git', 'merge-base', '--is-ancestor', culprit, p2],
                cwd=repo, capture_output=True,
            ).returncode == 0
        except OSError:
            return None
        if in_p1 and not in_p2:
            found = ticket_by_number(repo, bm.group(1), int(bm.group(2)))
            if found is not None:
                return found
    return None


def red_prompt(trunk: dict, culprit: str, origin: str | None = None) -> str:
    base = ('事件：trunk 紅，沒有票指名 culprit\n'
            f"culprit: {culprit} {trunk['culprit_subject']}\n"
            + '\n'.join(trunk['red_tests']) + '\n'
            '依 .protocol/docs/agents/integration.md〈master 紅了〉開票指名 culprit 前 7 碼；\n'
            '開的票票頭要有 Red: <culprit 前 7 碼>（看板與派工器只認這個）。\n'
            '開完跑 ./.protocol/tools/services.sh start 讓驗證者重新驗。\n')
    if origin:
        return (base
                + f'原票：{origin}\n'
                + f'在原票票尾追加一行「- <YYYY-MM-DD> trunk 紅：本票的 commit {culprit[:7]} 被二分為 culprit，修紅票 <新票路徑>」（先 ./.protocol/tools/claim_ticket.sh 領原票，領不到就寫進新票的〈只列不擋〉）；新開的修紅票內文寫明原票路徑。\n')
    return base + '原票：查無（commit 訊息沒有 issues/NNN，也不在任何 push 棒的 Merge master 合併裡）\n'


def _unstarted_red_culprit(text: str, rel: str, busy: set[str], scheduler) -> str | None:
    red = ticket_header.field(text, 'Red')
    if not red or ticket_header.status(text) != 'ready-for-agent':
        return None
    if ticket_header.field(text, 'Actor'):
        return None
    if rel in busy:
        return None
    if scheduler is not None and getattr(scheduler, 'is_claimed', None) and scheduler.is_claimed(rel):
        return None
    return red


def _route_cleared_red_ticket(repo: Path, path: Path, rel: str, verified: str, *, scheduler, notify) -> bool:
    lock_path = (Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
                 / f'claude-integration-queue-{repo_scope_id(repo)}' / 'queue.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('w') as lock_handle:
        fcntl.flock(lock_handle, fcntl.LOCK_EX)
        state = run_state.in_flight(repo)
        if not state.known:
            return False
        busy = run_state.in_flight_ticket_paths(list(state.runs))
        try:
            current = path.read_text(encoding='utf-8')
        except OSError:
            return False
        red = _unstarted_red_culprit(current, rel, busy, scheduler)
        if not red:
            return False
        if subprocess.run(['git', 'merge-base', '--is-ancestor', red, verified],
                          cwd=repo, capture_output=True).returncode != 0:
            return False
        updated = ticket_header.set_header(current, status='needs-close', owner='decider', stage='close')
        today = datetime.now().strftime('%Y-%m-%d')
        section = (
            f'\n## 驗證轉綠，自動送結案（{today}）\n\n'
            f'- verified `{verified[:12]}` 已包含 culprit `{red}`，trunk 綠；本票沒有 Actor:、沒有在飛棒，尚未開工。\n'
            '- decider_loop 依 issues/879 送結案路由；關票端若判斷本票還有 culprit 以外的待做事項，改回 ready-for-agent。\n'
        )
        if not updated.endswith('\n'):
            updated += '\n'
        path.write_text(updated + section, encoding='utf-8')
        add = subprocess.run(['git', 'add', '--', rel], cwd=repo, capture_output=True, text=True)
        if add.returncode != 0:
            msg = f'主樹退場修紅票 git add 失敗（{rel}）：{add.stderr.strip()[-200:]}'
            print(msg, flush=True)
            if notify:
                notify(msg)
            return False
        commit = subprocess.run(
            ['git', 'commit', '-m', f'docs: route cleared red ticket {rel} to close (issues/879)', '--only', '--', rel],
            cwd=repo, capture_output=True, text=True,
        )
        if commit.returncode != 0:
            msg = f'主樹退場修紅票 git commit 失敗（{rel}）：{(commit.stderr or commit.stdout).strip()[-200:]}'
            print(msg, flush=True)
            if notify:
                notify(msg)
            return False
        return True


def retire_cleared_red_tickets(repo: Path, verified: str, *, scheduler=None, notify=None) -> list[str]:
    """`issues/879`: trunk is green and `verified` contains the culprit -- route
    never-started `Red:` tickets to the close lane instead of leaving them ready."""
    state = run_state.in_flight(repo)
    if not state.known:
        return []
    busy = run_state.in_flight_ticket_paths(list(state.runs))
    routed = []
    for path in sorted(repo.glob('.scratch/*/issues/*.md')):
        rel = path.relative_to(repo).as_posix()
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        red = _unstarted_red_culprit(text, rel, busy, scheduler)
        if not red:
            continue
        if subprocess.run(['git', 'merge-base', '--is-ancestor', red, verified],
                          cwd=repo, capture_output=True).returncode != 0:
            continue
        if _route_cleared_red_ticket(repo, path, rel, verified, scheduler=scheduler, notify=notify):
            routed.append(rel)
    return routed
