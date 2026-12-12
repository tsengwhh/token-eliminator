#!/usr/bin/env python3
#: usage: .venv/bin/python .protocol/tools/check_queue.py [--fix]
#: role: cli, lib
"""Validate ticket headers and handoff evidence."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ticket_header  # noqa: E402

from premise_gate import has_premise, spec_problems, template_version  # noqa: E402
from rule_hit import record  # noqa: E402
from session_role import OWNER_VALUES, STAGES, STATUS_TO_STAGE  # noqa: E402
from touches import declared as declared_touches  # noqa: E402
from unmerged_work import (  # noqa: E402
    commits_for_ticket, format_report, unattributed_commits,
    unmerged_non_document_commits,
)

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()
QUEUE = REPO / '.scratch' / 'QUEUE.md'
ISSUES = sorted((REPO / '.scratch').glob('*/issues/*.md'))

CLOSED = {'resolved', 'wontfix'}
ROW = re.compile(r'^\|\s*\*\*(?P<num>[^*]+)\*\*\s*\|\s*`(?P<path>[^`]+)`')


def _header_field(path: Path, key: str) -> str | None:
    """A `Key: value` from the header block, or None."""
    try:
        text = path.read_text()
    except OSError:
        return None
    valid = []
    for line in ticket_header.block(text):
        head, sep, value = line.partition(':')
        if not sep or ' ' in head.strip():
            break
        valid.append(head.strip().lower() + ':' + value)
    value = ticket_header.field('\n'.join(valid), key.lower())
    return value.lower() if value is not None else None


def ticket_stage(path: Path) -> str | None:
    """Derive stage from status; unreadable tickets have no stage."""
    try:
        return ticket_header.stage(path.read_text())
    except OSError:
        return None


def written_stage(path: Path) -> str | None:
    """The legacy written Stage value for compatibility warnings."""
    return _header_field(path, 'Stage')


def ticket_actors(path: Path) -> list[str]:
    """Every `Actor:` line in file order (normally oldest first). Append-only, so there may be several."""
    try:
        lines = path.read_text().split('\n')
    except OSError:
        return []
    actors = []
    for line in lines:
        if not line.strip():
            break
        head, sep, value = line.partition(':')
        if not sep or ' ' in head.strip():
            break
        if head.strip().lower() == 'actor' and value.strip():
            actors.append(value.strip())
    return actors


def ticket_header_text(text: str) -> tuple[str | None, str | None]:
    """Status and Owner from their required first and second lines."""
    return ticket_header.status(text), ticket_header.owner(text)


def ticket_status(path: Path) -> str | None:
    """The `Status:` value from line 1, or None when the file has no header."""
    try:
        return ticket_header_text(path.read_text())[0]
    except OSError:
        return None


def ticket_owner(path: Path) -> str | None:
    """The `Owner:` value from line 2, or None when the file has no header."""
    try:
        return ticket_header_text(path.read_text())[1]
    except OSError:
        return None


_HEADING = re.compile(r'^## +(\S.*)$', re.M)
_FENCE = re.compile(r'^```.*?^```', re.M | re.S)


def tickets_routed_as_review_but_ending_on_a_decision() -> list[str]:
    """`needs-review` tickets whose last section is a `## Decision`."""
    out: list[str] = []
    for path in ISSUES:
        if ticket_status(path) != 'needs-review':
            continue
        try:
            body = path.read_text()
        except OSError:
            continue
        if _has_an_unreviewed_round(body):
            continue
        headings = _HEADING.findall(_FENCE.sub('', body))
        if headings and headings[-1].strip().lower().startswith('decision'):
            out.append(str(path.relative_to(REPO / '.scratch')))
    return out


HANDOFF_STATES = frozenset({'needs-review', 'needs-close'})
_PUSH_RUN_TS = re.compile(r'^push-(\d{8}T\d{6})-')


def _push_run_timestamp(name: str) -> str | None:
    match = _PUSH_RUN_TS.match(name)
    return match.group(1) if match else None


def _newest_actor(actors: list[str]) -> str:
    """Newest run: by push-YYYYMMDDTHHMMSS when every Actor has one, else the last line."""
    stamped = [(_push_run_timestamp(actor), actor) for actor in actors]
    if all(ts for ts, _ in stamped):
        return max(stamped)[1]
    return actors[-1]


def _filter_superseded_push_commits(
    path: Path, relevant: list,
) -> tuple[list, list[str]]:
    """Exclude older push-YYYYMMDDTHHMMSS-... commits superseded by a newer Actor."""
    if not relevant or ticket_status(path) not in HANDOFF_STATES:
        return relevant, []
    actor_ts = [ts for actor in ticket_actors(path) if (ts := _push_run_timestamp(actor))]
    if not actor_ts:
        return relevant, []
    latest_ts = max(actor_ts)
    tagged = [(c, _push_run_timestamp(c.branch.rsplit('/', 1)[-1])) for c in relevant]
    push_ts = [ts for _, ts in tagged if ts is not None]
    if not push_ts or not all(ts < latest_ts for ts in push_ts):
        return relevant, []
    remaining = [c for c, ts in tagged if ts is None]
    superseded = list(dict.fromkeys(c.branch for c, ts in tagged if ts is not None))
    return remaining, superseded


def handoffs_with_unmerged_work(
    only: str | None = None,
    *,
    superseded: list[tuple[str, list[str]]] | None = None,
) -> list[str]:
    """Find handoff tickets while a worktree still has unmerged code."""
    if only is None and not any(ticket_status(path) in HANDOFF_STATES for path in ISSUES):
        return []
    commits = unmerged_non_document_commits(REPO)
    if not commits:
        return []
    unattributed = unattributed_commits(commits)
    out: list[str] = []
    for path in ISSUES:
        ticket = str(path.relative_to(REPO))
        if only is not None:
            if ticket != only:
                continue
        elif ticket_status(path) not in HANDOFF_STATES:
            continue
        relevant = commits_for_ticket(commits, ticket)
        if (relevant and ticket_status(path) in CLOSED | {'needs-close'}
                and ticket_header.field(path.read_text(encoding='utf-8'),
                                        'Close-Branch-Dropped') is not None):
            from close_ticket import Refused, header_branch_dropped
            try:
                dropped = header_branch_dropped(path.read_text(encoding='utf-8'))
            except Refused as error:
                out.append(f'{ticket}\n{error}')
                continue
            relevant = [c for c in relevant if c.branch not in dropped]
        relevant, ignored = _filter_superseded_push_commits(path, relevant)
        if ignored and superseded is not None:
            superseded.append((ticket, ignored))
        relevant += unattributed
        if relevant:
            out.append(f'{ticket}\n{format_report(relevant)}')
    return out

_RECORD_HEADING_NAMES = ('Resolution', 'Review')

_RECORD_HEADING = re.compile(
    r'^#{2,6} +(' + '|'.join(_RECORD_HEADING_NAMES) + r')\b', re.M | re.I)
_ANY_HEADING = re.compile(r'^#{1,6} +', re.M)


def _has_an_unreviewed_round(body: str) -> bool:
    """Is the last hand on this ticket's work an implementer's?"""
    kinds = [m.group(1).lower() for m in _RECORD_HEADING.finditer(_FENCE.sub('', body))]
    if 'resolution' not in kinds:
        return False
    last_resolution = max(i for i, k in enumerate(kinds) if k == 'resolution')
    last_review = max((i for i, k in enumerate(kinds) if k == 'review'), default=-1)
    return last_resolution > last_review


def handoffs_with_no_record() -> list[str]:
    """Tickets handed to somebody with nothing written in them."""
    out: list[str] = []
    for path in ISSUES:
        status = ticket_status(path)
        if status not in HANDOFF_STATES:
            continue
        try:
            body = path.read_text()
        except OSError:
            continue
        clean = _FENCE.sub('', body)
        records = list(_RECORD_HEADING.finditer(clean))
        if not records:
            out.append(str(path.relative_to(REPO / '.scratch')))
            continue
        if status != 'needs-close':
            continue

        actors = ticket_actors(path)
        if not actors:
            continue
        latest_actor = _newest_actor(actors)
        if not any(
            latest_actor in clean[record.end():(next_heading.start() if next_heading else len(clean))]
            for record in records
            for next_heading in [_ANY_HEADING.search(clean, record.end())]
        ):
            out.append(str(path.relative_to(REPO / '.scratch')))
    return out


def draft_tickets() -> list[str]:
    """Tickets still in `draft`, which reach nobody until somebody promotes them."""
    return [
        str(path.relative_to(REPO))
        for path in ISSUES
        if ticket_status(path) == 'draft'
    ]


def _ready_ticket_texts() -> list[tuple[Path, str]]:
    out = []
    for path in ISSUES:
        if ticket_status(path) != 'ready-for-agent':
            continue
        try:
            out.append((path, path.read_text(encoding='utf-8', errors='replace')))
        except OSError:
            pass
    return out


def _header_raw(text: str, key: str) -> str:
    for line in text.splitlines()[2:]:
        if not line.strip():
            break
        if line.startswith(key + ':'):
            return line[len(key) + 1:].strip()
    return ''


def unrecognised_priority_tickets() -> list[str]:
    """`issues/380`: `ready-for-agent` tickets whose `Priority:` the dispatcher
    cannot rank (it counts them as 中). Warning only."""
    out = []
    for path, text in _ready_ticket_texts():
        head = _header_raw(text, 'Priority').lstrip('*').lstrip().lower()
        if head and not head.startswith(('高', 'high', '中', 'med', '低', 'low')):
            out.append(str(path.relative_to(REPO)))
    return out


def dangling_after_tickets() -> list[tuple[str, str, str]]:
    """`issues/380`: `After:` naming a missing or `wontfix` ticket in the same
    feature -- it would never be dispatched. Warning only."""
    out = []
    for path, text in _ready_ticket_texts():
        for number in [n.strip() for n in _header_raw(text, 'After').split(',') if n.strip()]:
            other = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
            if other is None:
                out.append((str(path.relative_to(REPO)), number, '找不到'))
            elif ticket_status(other) == 'wontfix':
                out.append((str(path.relative_to(REPO)), number, 'wontfix'))
    return out


def invalid_parent_tickets() -> list[tuple[str, str, str]]:
    """Open children naming a missing or closed parent in the same feature.
    Warning only."""
    out: list[tuple[str, str, str]] = []
    for path in ISSUES:
        if ticket_status(path) in CLOSED:
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        number = _header_raw(text, 'Parent').lstrip('#')
        if not number:
            continue
        parent = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
        if parent is None:
            out.append((str(path.relative_to(REPO)), number, '找不到'))
        else:
            status = ticket_status(parent)
            if status in CLOSED:
                out.append((str(path.relative_to(REPO)), number, status))
    return out


_PARKED_AFTER_STATUSES = frozenset({'ready-for-human', 'needs-info', 'draft'})


def after_cycle_tickets() -> list[list[str]]:
    """`issues/608`: `After:` cycles among open tickets in the same feature --
    `board_model.after_blocker()` would block every ticket in the cycle forever.
    Warning only."""
    graph: dict[str, list[str]] = {}
    for path in ISSUES:
        if ticket_status(path) in CLOSED:
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        rel = str(path.relative_to(REPO))
        targets: list[str] = []
        for number in [n.strip() for n in _header_raw(text, 'After').split(',') if n.strip()]:
            other = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
            if other is None or ticket_status(other) in CLOSED:
                continue
            target_rel = str(other.relative_to(REPO))
            if target_rel not in targets:
                targets.append(target_rel)
        graph[rel] = targets

    found: set[tuple[str, ...]] = set()
    for start in sorted(graph):
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack:
            node, chain = stack.pop()
            for nxt in graph.get(node, ()):
                if nxt == start:
                    found.add(tuple(chain))
                elif nxt > start and nxt not in chain:
                    stack.append((nxt, [*chain, nxt]))
    return [list(cycle) for cycle in sorted(found)]


def parked_after_tickets() -> list[tuple[str, str, str]]:
    """`issues/608`: `ready-for-agent` ticket whose `After:` points to an
    unlanded parked ticket (`ready-for-human`, `needs-info`, or `draft` without
    a `## Resolution` heading). Warning only."""
    out: list[tuple[str, str, str]] = []
    for path, text in _ready_ticket_texts():
        for number in [n.strip() for n in _header_raw(text, 'After').split(',') if n.strip()]:
            other = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
            if other is None:
                continue
            status = ticket_status(other)
            if status not in _PARKED_AFTER_STATUSES:
                continue
            try:
                other_text = other.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            if re.search(r'^## Resolution', other_text, re.M) is None:
                out.append((str(path.relative_to(REPO)), number, status))
    return out


def uncommitted_open_tickets() -> list[str]:
    """Open tickets git has never seen, which only this tree can therefore read."""
    try:
        out = subprocess.run(
            ['git', 'ls-files', '-z', '--', '.scratch'],
            cwd=REPO, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    tracked = {REPO / name for name in out.stdout.decode(errors='replace').split('\0') if name}
    return [
        str(path.relative_to(REPO))
        for path in ISSUES
        if ticket_status(path) not in CLOSED and path not in tracked
    ]


STALE_AFTER_SECONDS = 90 * 60


def stale_open_tickets(now: float | None = None) -> list[tuple[str, int]]:
    """Open tickets whose content nobody has committed for a long time."""
    now = time.time() if now is None else now
    out: list[tuple[str, int]] = []
    for path in ISSUES:
        if ticket_status(path) in CLOSED:
            continue
        try:
            result = subprocess.run(
                ['git', 'log', '-1', '--format=%ct', '--', str(path)],
                cwd=REPO, capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if result.returncode != 0 or not result.stdout.strip():
            continue
        age = now - int(result.stdout.strip())
        if age >= STALE_AFTER_SECONDS:
            out.append((str(path.relative_to(REPO)), int(age // 60)))
    return sorted(out, key=lambda row: -row[1])


def main() -> int:
    if not QUEUE.exists():
        record('check_queue.py', 'queue-missing')
        print(f'missing {QUEUE.relative_to(REPO)}', file=sys.stderr)
        return 1

    problems: list[str] = []
    codes: set[str] = set()

    def problem(code: str, text: str) -> None:
        problems.append(text)
        codes.add(code)

    by_number: dict[tuple[str, str], list[str]] = {}
    for path in ISSUES:
        folder = path.parent.parent.name
        number = path.name.split('-', 1)[0]
        by_number.setdefault((folder, number), []).append(path.name)
    for (folder, number), names in sorted(by_number.items()):
        if len(names) > 1:
            joined = ', '.join(sorted(names))
            problem('dup-number', f'duplicate ticket number {folder}/{number}: {joined}')

    for path in ISSUES:
        rel = str(path.relative_to(REPO / '.scratch'))
        if ticket_status(path) in CLOSED:
            continue
        owner = ticket_owner(path)
        if owner is None:
            problem('no-owner', f'no `Owner:` on line 2 -> {rel}')
        elif owner not in OWNER_VALUES:
            problem(
                'bad-owner',
                f'`Owner: {owner}` is not an address ({", ".join(OWNER_VALUES)}) -> {rel}',
            )

    for path in ISSUES:
        if ticket_status(path) == 'ready-for-agent':
            text = path.read_text(encoding='utf-8')
            issues = spec_problems(text)
            if issues:
                rel = str(path.relative_to(REPO / '.scratch'))
                joined = '；'.join(issues)
                if template_version(text) == 'v2':
                    problem('ready-ticket-spec-incomplete', f'ready-ticket-spec-incomplete: {rel}：{joined}')
                else:
                    print(f'warning: 舊票規格章節不全（無 Template: v2，只警告）：{rel}：{joined}')

    for path in ISSUES:
        if (ticket_status(path) == 'ready-for-agent'
                and ticket_owner(path) == 'push'
                and ticket_stage(path) == 'implement'
                and not has_premise(path.read_text(encoding='utf-8'))):
            rel = str(path.relative_to(REPO / '.scratch'))
            problem('push-ticket-without-premise',
                    f'push_one implement 會以 exit 5 拒絕；'
                    f'把查證那節的標題改成「## 前提查證」 -> {rel}')

    for path in ISSUES:
        if (ticket_status(path) == 'ready-for-agent'
                and ticket_owner(path) == 'push'
                and ticket_stage(path) == 'implement'):
            rel = str(path.relative_to(REPO / '.scratch'))
            if not declared_touches(REPO, f'.scratch/{rel}'):
                problem('push-ticket-without-touches',
                        f'push_driver 不會自動派沒有 `Touches:` 的票；'
                        f'補上 `Touches:`（integration.md〈自動派工〉） -> {rel}')

    for path in ISSUES:
        if (ticket_owner(path) == 'push'
                and ticket_status(path) in ('ready-for-agent', 'needs-review')):
            raw = _header_raw(path.read_text(encoding='utf-8', errors='replace'), 'Bounces')
            bounces = int(raw) if raw.isdigit() else 0
            if bounces >= 2:
                rel = str(path.relative_to(REPO / '.scratch'))
                problem('push-ticket-bounces-capped',
                        f'push-ticket-bounces-capped: push_driver 不會自動派 Bounces >= 2 的票；'
                        f'重路由回 push 前請將 Bounces 歸零，或改交 needs-triage / decider -> {rel}')

    for path, text in _ready_ticket_texts():
        if not re.fullmatch(r'L[0-3]', _header_raw(text, 'Level')):
            rel = str(path.relative_to(REPO / '.scratch'))
            problem('ready-ticket-without-level',
                    f'ready-ticket-without-level: ready-for-agent 的票要有 `Level: L0`–`L3`（L1 單檔或微調、'
                    f'L2 跨檔或含邏輯、L3 架構；skill open-ticket 步驟 2） -> {rel}')

    for path in ISSUES:
        rel = str(path.relative_to(REPO / '.scratch'))
        status = ticket_status(path)
        stage = written_stage(path)
        if stage is not None and stage not in STAGES:
            print(
                f'warning: `Stage: {stage}` is not one of ({", ".join(STAGES)}) -> {rel}',
            )
            continue
        if status is None:
            continue
        expected = STATUS_TO_STAGE.get(status)
        if expected is None:
            problem(
                'unmapped-status',
                f'`Status: {status}` has no `Stage:` mapping, so nothing can check '
                f'this ticket\'s two fields against each other -> {rel}',
            )
        elif stage is not None and stage != expected:
            print(
                f'warning: `Stage: {stage}` but `Status: {status}` maps to `{expected}` -> {rel}',
            )

    for path in ISSUES:
        rel = str(path.relative_to(REPO / '.scratch'))
        status = ticket_status(path)
        if status is None:
            problem('no-status', f'no `Status:` on line 1 (invisible to tooling) -> {rel}')
            continue

    drafts = draft_tickets()
    if drafts:
        print('warning: draft ticket (nobody will be woken for it):')
        for rel in drafts:
            print(f'  - {rel}')
        print('  寫完內容之後把 Status: draft 改成 needs-triage / ready-for-agent（issues/39）。')

    for rel in unrecognised_priority_tickets():
        print(f'warning: Priority 認不出來，派工當作「中」：{rel}')
    for rel, number, why in dangling_after_tickets():
        print(f'warning: After 指向 {number}（{why}），這張票不會被派：{rel}')
    for rel, number, why in invalid_parent_tickets():
        print(f'warning: Parent 指向 {number}（{why}）：{rel}')
    for cycle in after_cycle_tickets():
        chain = ' -> '.join([*cycle, cycle[0]])
        print(f'warning: After 循環相依，這些票不會被派：{chain}')
    for rel, number, status in parked_after_tickets():
        print(f'warning: After 指向 {number}（{status}，尚未落地），這張票正被阻塞：{rel}')

    level_gaps = []
    try:
        from ticket_level import estimate as estimate_level, header_level
    except ImportError as exc:
        print(f'warning: 等級估算無法使用：{exc}', file=sys.stderr)
        estimate_level = header_level = None
    for path, _text in _ready_ticket_texts() if estimate_level else ():
        try:
            est = estimate_level(path, REPO)
            declared_level = header_level(path)
        except OSError:
            continue
        if est.level == 'L4' or (declared_level and declared_level != est.level):
            level_gaps.append((str(path.relative_to(REPO)), declared_level, est))
    if level_gaps:
        print('warning: ready-for-agent 票的估算等級與票頭不符或為 L4（只警告，不影響 exit code；issues/682）：')
        for rel, declared_level, est in level_gaps:
            print(f'  - {rel}：票頭 {declared_level or "（無）"}，估算 {est.level}'
                  f'（Mod={est.mod} Lang={est.lang} F={est.files} A={est.acceptance} M={est.mutations}）')

    uncommitted = uncommitted_open_tickets()
    if uncommitted:
        print('warning: open ticket not committed (only this tree can see it):')
        for rel in uncommitted:
            print(f'  - {rel}')
        print('  一張未 commit 的票會叫醒別人，但他們的樹裡沒有那個檔案（issues/28）。')

    misrouted = tickets_routed_as_review_but_ending_on_a_decision()
    if misrouted:
        record('check_queue.py', 'decision-routed-as-review')
        print('`needs-review` 的票，最後一段卻是 `## Decision`：')
        for rel in misrouted:
            print(f'  - {rel}')
        print('  `needs-review` 現在只有一個意思：有人改了東西，請審那份改動（issues/55）。')
        print('  Decision 要求了新的工作 → 寫 `Status: ready-for-agent` / `Owner: <實作端槽>`；')
        print('  只是判定通過、沒有要求任何改動 → 寫 `Status: needs-close` / `Owner: decider`。')

    unrecorded = handoffs_with_no_record()
    for rel in unrecorded:
        problem('handoff-with-no-record',
                f'{rel}：交接狀態，但檔案裡沒有本輪 `## Resolution` 或 `## Review` 證據——'
                '交接證據要寫在 `## Resolution（…）` 這個標題底下'
                '（review 那一棒是 `## Review（…）`），不是別的標題')

    argv = sys.argv[1:]
    only = argv[argv.index('--ticket') + 1] if '--ticket' in argv[:-1] else None
    superseded_branches: list[tuple[str, list[str]]] = []
    unmerged = [] if '--rows-only' in argv else handoffs_with_unmerged_work(
        only, superseded=superseded_branches,
    )
    for ticket, branches in superseded_branches:
        print(
            f'warning: {ticket} 存在已被新棒取代的舊 PUSH 分支（可清理）：'
            + ', '.join(branches)
        )
    for report in unmerged:
        problem(
            'handoff-with-unmerged-work',
            '交接票存在仍未併入 master 的非文件 commit：\n' + report,
        )

    stale = stale_open_tickets()
    if stale:
        record('check_queue.py', 'stale-open-ticket')
        print(f'安靜超過 {STALE_AFTER_SECONDS // 60} 分鐘的未結案票：')
        for rel, minutes in stale:
            print(f'  - {rel}（{minutes} 分鐘）')
        print('  催單不需要新管道：在票檔底部 append 一行再 commit，那個 commit 就會叫醒對方（issues/50）。')
        print('  停著不一定有問題（對方可能正在跑 make verify），所以這是資訊，不影響 exit code。')

    if problems:
        for code in sorted(codes):
            record('check_queue.py', code)
        print('Ticket validation failed:')
        for p in problems:
            print(f'  - {p}')
        print('\nTicket headers are the source of truth: fix the reported tickets.')
        if unrecorded:
            print('\n交接的傳輸就是票檔本身——沒有寫下來的量測與取捨，收到的人拿不到（issues/60）。')
            print('補一段就過，這個檢查會跟著消失，所以它不會變成長期噪音。')
        return 1

    if misrouted:
        return 1

    print(f'Ticket headers and handoffs are valid ({len(ISSUES)} tickets).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
