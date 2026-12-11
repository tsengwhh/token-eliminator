#!/usr/bin/env python3
#: usage: ./.protocol/tools/board.py
#: role: cli, lib
"""A board for the human: open tickets, what is running, and what the protocol costs."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse, json, os, re, statistics, subprocess, time, unicodedata
from dataclasses import dataclass
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent))

import repo_scope  # noqa: E402
from protocol_roots import core_root  # noqa: E402
import roster  # noqa: E402
import unmerged_work  # noqa: E402
try:
    import rule_anchor_scan  # noqa: E402
except ImportError:
    rule_anchor_scan = None  # type: ignore[assignment]
try:
    from close_ticket import CLOSE_NOTES_HEADING  # noqa: E402
except ImportError:
    CLOSE_NOTES_HEADING = '## 關票'
from board_model import (  # noqa: E402  -- only what board.py uses or a consumer reaches as `board.X`;
    ISSUES,
    REPO,
    last_touched,
    Ticket,
    MAX_LANDED_LEGS,
    MAX_LEG_HITS,
    MAX_TICKET_COST_USD,
    _dedupe_by_branch,
    _board_now,
    SEGMENTS,
    LEAD_TIME,
    PROTOCOL_FEATURES,
    PRODUCT_FEATURES,
    header_history,
    segment_samples,
    decider_cost_samples,
    push_legs_cost_samples,
    verify_wait_pct,
    cap_saturation_pct,
    review_verdict_samples,
    seize_samples,
    push_cost_samples,
    push_token_runs,
    _repo_scope_id,
    push_state_dir,
    PushRecord,
    PushRun,
    _codex_progress,
    push_runs,
    _in_flight_ticket_paths,
    _latest_finished_run_by_ticket,
    classify_leg,
    leg_hit_streak,
    DispatchPlan,
    dispatch_plan,
    ticket_status_labels,
    fastlane_progress,
    fastlane_progress_text,
    read_rule_hits,
    _trunk_facts,
    snapshot,
)

import board_model  # noqa: E402
import retriage_stats  # noqa: E402


def __getattr__(name: str):
    """Forward any other `board_model` name, so `board.X` keeps resolving without a
    hand-copied re-export list (`issues/562`: one missing name turned trunk red)."""
    try:
        return getattr(board_model, name)
    except AttributeError:
        raise AttributeError(f"module 'board' has no attribute {name!r}") from None

_TICKET_WIDTH = 62
def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in 'WF' else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    """Left-justify by *display* width -- panel names and labels are CJK, and
    `str.ljust` counts code points."""
    return text + ' ' * max(width - _width(text), 0)


def _clip(text: str, width: int) -> str:
    """Truncate by display width, marking that something was cut."""
    if _width(text) <= width:
        return text
    kept: list[str] = []
    used = 0
    for ch in text:
        step = 2 if unicodedata.east_asian_width(ch) in 'WF' else 1
        if used + step > width - 1:
            break
        kept.append(ch)
        used += step
    return ''.join(kept) + '…'


def counter_note(path: Path) -> str:
    """`Bounces:` and `Hits:` off a ticket's header block, or `''`."""
    try:
        text = path.read_text()
    except OSError:
        return ''
    values: list[str] = []
    for line in text.split('\n'):
        if not line.strip():
            break
        head, sep, value = line.partition(':')
        if not sep or head.strip() not in ('Bounces', 'Hits'):
            continue
        try:
            count = int(value.strip())
        except ValueError:
            continue
        if count > 0:
            values.append(f'{head.strip()}: {count}')
    return ('⚠ ' + ' · '.join(values)) if values else ''


_NOT_RUNNING_NOTE = '  ← 可以派，沒有人在跑'

CAP_HIT_COST = 5.40
CAP_HIT_WALL = 810


def unmerged_branch_note(commits: list['unmerged_work.UnmergedCommit']) -> list[str]:
    """Names the branch(es) so the reader does not have to `git branch -a` to"""
    by_branch = _dedupe_by_branch(commits)
    branches = sorted(by_branch)

    if len(branches) == 1:
        branch = branches[0]
        return [f'⚠ 有未併回的 branch：{branch}   {_tree_text(by_branch[branch])}']

    prefix = os.path.commonprefix(branches)
    prefix = prefix[:prefix.rfind('/') + 1]
    lines = [f'⚠ 有未併回的 branch（{len(branches)} 條，共同前綴 {prefix}）：']
    for branch in branches:
        lines.append(f'    {branch[len(prefix):]}   {_tree_text(by_branch[branch])}')
    return lines


def _tree_text(path: Path) -> str:
    return '這個 branch 沒有樹' if path == unmerged_work.NO_WORKTREE else str(path)


def _close_notes_section(path: Path) -> str:
    """Raw text of a ticket's `## 關票` section, or `''` if it has none yet."""
    lines = path.read_text(encoding='utf-8').split('\n')
    heading = CLOSE_NOTES_HEADING
    if heading not in lines:
        return ''
    start = lines.index(heading)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith('## '):
            end = index
            break
    return '\n'.join(lines[start:end])


def _ticket_number(ticket: 'Ticket') -> str:
    """The leading digits in a ticket's own filename, for display -- not
    reconstructed from a branch slug (`branch_slug`'s docstring on why
    guessing is the wrong direction here)."""
    match = re.search(r'/issues/(\d+)-', ticket.rel)
    return match.group(1) if match else ticket.rel


def _stage_for_branch(ticket: 'Ticket', branch: str) -> str:
    """The stage a push-derived branch was cut for, found by re-deriving each"""
    slug = unmerged_work.branch_slug(branch)
    return next(stage for stage in unmerged_work._LEG_STAGES
                if unmerged_work.ticket_stage_slug(ticket.full_path, stage) == slug)


def _named_branch_summary(named_by_ticket: list[tuple['Ticket', str]]) -> str:
    """`session-workflow/issues/205`: one `票號·階段` entry per (ticket, stage)"""
    counts: dict[tuple[str, str], int] = {}
    for ticket, branch in named_by_ticket:
        key = (_ticket_number(ticket), _stage_for_branch(ticket, branch))
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts, key=lambda pair: (int(pair[0]), unmerged_work._LEG_STAGES.index(pair[1])))
    return ', '.join(
        f'{number}·{stage}' + (f' ×{counts[(number, stage)]}' if counts[(number, stage)] > 1 else '')
        for number, stage in ordered
    )


def orphaned_branch_lines(tickets: list['Ticket'],
                           unmerged: list['unmerged_work.UnmergedCommit'] | None, *,
                           show_all: bool = False) -> list[str]:
    """The counterpart to `unmerged_branch_note` above (`session-workflow/"""
    if not unmerged:
        return []

    by_closed_ticket: list[tuple['Ticket', list['unmerged_work.UnmergedCommit']]] = []
    for ticket in tickets:
        if not ticket.closed:
            continue
        stray = unmerged_work.commits_for_ticket(unmerged, ticket.full_path)
        if stray:
            by_closed_ticket.append((ticket, stray))
    orphaned = unmerged_work.unattributed_commits(unmerged)

    named_branches: set[str] = set()
    named_by_ticket: list[tuple['Ticket', str]] = []
    unnamed_by_ticket: list[tuple['Ticket', dict[str, Path]]] = []
    for ticket, commits in by_closed_ticket:
        notes = _close_notes_section(ticket.path)
        by_branch = _dedupe_by_branch(commits)
        unnamed = {branch: path for branch, path in by_branch.items() if branch not in notes}
        for branch in by_branch:
            if branch not in unnamed:
                named_branches.add(branch)
                named_by_ticket.append((ticket, branch))
        if unnamed:
            unnamed_by_ticket.append((ticket, unnamed))
    orphaned_by_branch = _dedupe_by_branch(orphaned)

    branch_count = (len(named_branches) + len(orphaned_by_branch)
                    + len({branch for _, by_branch in unnamed_by_ticket for branch in by_branch}))
    if branch_count == 0:
        return []

    lines = [f'未併回的 branch，沒有票在看著它們（{branch_count} 條）']
    if named_branches:
        header = f'  已具名放棄（{len(named_branches)} 條，理由在票的 ## 關票 段）'
        summary = _named_branch_summary(named_by_ticket)
        lines.append(f'{header}：{summary}' if summary else header)
        if show_all:
            for branch in sorted(named_branches):
                lines.append(f'    {branch}')

    unnamed_count = branch_count - len(named_branches)
    if unnamed_count:
        lines.append(f'  尚未有人裁過（{unnamed_count} 條）')
        if unnamed_by_ticket:
            lines.append('    已結的票留下的')
            for ticket, by_branch in unnamed_by_ticket:
                lines.append(f'      {ticket.rel}（{ticket.status_text}）')
                for branch in sorted(by_branch):
                    lines.append(f'        {branch}   {_tree_text(by_branch[branch])}')
        if orphaned_by_branch:
            lines.append('    歸屬不到任何票的')
            for branch in sorted(orphaned_by_branch):
                lines.append(f'      {branch}   {_tree_text(orphaned_by_branch[branch])}')
    return lines


def dirty_worktree_lines(dirty: list['unmerged_work.DirtyWorktree'] | None) -> list[str]:
    """`session-workflow/issues/193`〈缺口 B〉: `unmerged_non_document_commits`"""
    if not dirty:
        return []
    lines = [f'有未提交改動的樹（{len(dirty)} 棵）']
    for item in dirty:
        lines.append(f'    {item.path}   {item.changed}   {item.non_document}')
    return lines


def _ticket_key(rel: str) -> str:
    return rel.removeprefix('.scratch/')


def _minutes_text(minutes: int | None) -> str:
    return '? 分' if minutes is None else f'{minutes} 分'


def render(tickets: list[Ticket], runs: list['PushRun'] | None, *, show_all: bool,
           unmerged: list['unmerged_work.UnmergedCommit'] | None = None,
           dirty: list['unmerged_work.DirtyWorktree'] | None = None,
           status_labels: dict[str, str] | None = None,
           decider_busy: list[dict] | None = None) -> list[str]:
    busy_by_ticket = {_ticket_key(d['ticket']): d for d in decider_busy or []}
    if status_labels is None:
        status_labels = ticket_status_labels(tickets, runs, dispatch_plan(tickets, runs, repo=REPO))
    shown = tickets if show_all else [t for t in tickets if not t.closed]
    open_tickets = [t for t in tickets if not t.closed]

    in_flight = _in_flight_ticket_paths(runs) if runs is not None else None
    cap_hits = _latest_finished_run_by_ticket(runs) if runs is not None else {}
    lines = []
    heading = '所有的票' if show_all else '未結的票'
    lines += [f'{heading}（{len(shown)}）']
    if not shown:
        lines.append('  （沒有）')
    else:
        status_width = max([_width(status_labels[t.rel]) for t in shown] + [_width('狀態')])
        stage_width = max([_width(t.stage_text) for t in shown] + [_width('階段')])
        owner_width = max([_width(t.owner_text) for t in shown] + [_width('在誰手上')])
        age_width = max([_width(t.age) for t in shown] + [_width('停多久')])
        lines.append(f'  {_pad("狀態", status_width)}  {_pad("階段", stage_width)}  '
                     f'{_pad("在誰手上", owner_width)}  '
                     f'{_pad("停多久", age_width)}  票')
        for ticket in sorted(shown, key=lambda t: (t.closed, t.rel)):
            note = ''
            extra_lines: list[str] = []
            if in_flight is not None and status_labels[ticket.rel] in ('待派', '待審'):
                note = _NOT_RUNNING_NOTE
            counters = counter_note(ticket.path)
            if counters:
                note += f'  {counters}'
            cap_run = cap_hits.get(ticket.full_path)
            if cap_run is not None:
                cap_note = cap_hit_note(cap_run)
                if cap_note:
                    note += f'  {cap_note}'
            if unmerged is not None:
                stray = unmerged_work.commits_for_ticket(unmerged, ticket.full_path)
                if stray:
                    branch_lines = unmerged_branch_note(stray)
                    note += f'  {branch_lines[0]}'
                    extra_lines = branch_lines[1:]
            busy = busy_by_ticket.get(_ticket_key(ticket.rel))
            if busy:
                note += f"  ⚙ 裁決端處理中（{busy['agent']}，{_minutes_text(busy['minutes'])}）"
            lines.append(f'  {_pad(status_labels[ticket.rel], status_width)}  '
                         f'{_pad(ticket.stage_text, stage_width)}  '
                         f'{_pad(ticket.owner_text, owner_width)}  '
                         f'{_pad(ticket.age, age_width)}  {_clip(ticket.rel, _TICKET_WIDTH)}{note}')
            lines.extend(f'  {line}' for line in extra_lines)

    by_status: dict[str, int] = {}
    for ticket in open_tickets:
        label = status_labels[ticket.rel]
        by_status[label] = by_status.get(label, 0) + 1
    breakdown = ' · '.join(f'{label} {count}' for label, count in sorted(by_status.items()))
    closed = [t for t in tickets if t.closed]
    resolved = sum(1 for t in closed if t.status == 'resolved')
    wontfix = sum(1 for t in closed if t.status == 'wontfix')

    lines += ['', '摘要',
              f'  未結 {len(open_tickets)} 張' + (f' · {breakdown}' if breakdown else '')
              + f' · 已結 {len(closed)}（resolved {resolved} / wontfix {wontfix}）']

    orphaned = orphaned_branch_lines(tickets, unmerged, show_all=show_all)
    if orphaned:
        lines += [''] + orphaned

    dirty_lines = dirty_worktree_lines(dirty)
    if dirty_lines:
        lines += [''] + dirty_lines
    return lines


def rule_anchor_lines(repo: Path = REPO) -> list[str]:
    """`session-workflow/issues/214`: `rule_anchor_scan`'s own facts, printed"""
    if rule_anchor_scan is None:
        return []
    findings = rule_anchor_scan.missing_rule_findings(repo, core_root=core_root())
    lines = [f'訊號沒指到規則的票（Bounces ≥ 1 且缺 Rule: 或指錯標題）（{len(findings)}）']
    if not findings:
        lines.append('  （沒有）')
    else:
        lines.extend(f'  {finding}' for finding in findings)
    return lines


_EMPTY = '—'


def duration_text(seconds: float) -> str:
    """A gap, in the coarsest unit that still says something."""
    total = int(seconds)
    if total < 60:
        return '<1 分鐘'
    minutes = total // 60
    if minutes < 60:
        return f'{minutes} 分鐘'
    hours, rest = divmod(minutes, 60)
    if hours < 24:
        return f'{hours} 小時' + (f' {rest} 分鐘' if rest else '')
    days, rest_hours = divmod(hours, 24)
    return f'{days} 天' + (f' {rest_hours} 小時' if rest_hours else '')


def render_stats(named: dict[str, list[int]], unnamed: dict[str, int],
                 *, pairs: int, gone: int, tracked: int, elapsed: float) -> list[str]:
    rows = []
    for label in [LEAD_TIME] + [name for name, _, _ in SEGMENTS]:
        samples = named[label]
        if samples:
            rows.append((label, str(len(samples)),
                         duration_text(statistics.median(samples)),
                         duration_text(max(samples))))
        else:
            rows.append((label, '0', _EMPTY, _EMPTY))

    head = ('區間', '樣本', '中位數', '最大值')
    widths = [max(_width(row[i]) for row in (*rows, head)) for i in range(4)]

    def line(cells: tuple[str, str, str, str]) -> str:
        counted = ' ' * max(widths[1] - _width(cells[1]), 0) + cells[1]
        return (f'  {_pad(cells[0], widths[0])}  {counted}  '
                f'{_pad(cells[2], widths[2])}  {cells[3]}')

    lines = ['協定成本（每次都從 git 的 header 變更史當下算出來，不新增任何狀態）', '',
             line(head)]
    lines += [line(row) for row in rows]

    features = [path.parent.parent.name for path in ISSUES]
    protocol = sum(1 for name in features if name in PROTOCOL_FEATURES)
    total = len(ISSUES)
    share = f'{protocol / total * 100:.1f}%' if total else _EMPTY
    lines += ['', f'  Protocol Overhead Ratio  協定 {protocol} / 全部 {total} 張 = {share}',
              f'    （協定 = {", ".join(PROTOCOL_FEATURES)}）']
    unclassified = sorted(set(features) - set(PROTOCOL_FEATURES) - set(PRODUCT_FEATURES))
    if unclassified:
        lines.append(f'    ⚠ 未分類的 feature 目錄：{"、".join(unclassified)}'
                     '（沒有算進任何一邊）')

    push_costs = push_cost_samples()
    decider_costs = decider_cost_samples()
    if push_costs:
        total_cost = sum(sample.cost for sample in push_costs)
        exhausted = sum(sample.reason == 'budget_exhausted' for sample in push_costs)
        lines += ['', f'  PUSH 執行成本（{len(push_costs)} 次；下界）',
                   f'    總額       ${total_cost:.2f}',
                   f'    中位數     ${statistics.median(sample.cost for sample in push_costs):.2f}',
                   f'    撞到預算上限 {exhausted} 次',
                   '    此段與 Protocol Overhead Ratio 不可比（不同單位、不同分母）']
    if decider_costs:
        decider_total = sum(sample.cost for sample in decider_costs)
        lines += ['', f'  裁決端執行成本（{len(decider_costs)} 次；下界）',
                   f'    總額       ${decider_total:.2f}',
                   f'    中位數     ${statistics.median(sample.cost for sample in decider_costs):.2f}']
    legs_push_costs = push_legs_cost_samples()
    if legs_push_costs or decider_costs:
        push_total = sum(sample.cost for sample in legs_push_costs)
        decider_total = sum(sample.cost for sample in decider_costs)
        push_line = (f'    PUSH 棒     ${push_total:.2f}' if legs_push_costs
                     else '    PUSH 棒     尚未記錄')
        decider_line = (f'    裁決端       ${decider_total:.2f}' if decider_costs
                         else '    裁決端       尚未記錄')
        lines += ['', '  協定總成本（PUSH + 裁決端，legs.tsv 同一個檔案、同一個時間窗；下界）',
                   push_line,
                   decider_line,
                   f'    合計         ${push_total + decider_total:.2f}']
    token_runs = push_token_runs()
    if token_runs:
        lines += ['', f'  PUSH token 使用（{token_runs} 次；Codex token 單位）',
                   '    此段不與 PUSH 執行成本或 Protocol Overhead Ratio 比較（不同單位、不同分母）']

    review_verdicts = review_verdict_samples()
    if review_verdicts:
        passed = sum(1 for sample in review_verdicts if sample.verdict == 'pass')
        bounced = sum(1 for sample in review_verdicts if sample.verdict == 'bounce')
        escalated = sum(1 for sample in review_verdicts if sample.verdict == 'escalate')
        other = len(review_verdicts) - passed - bounced - escalated
        lines += ['', f'  review 判決分佈（{len(review_verdicts)} 棒；只數 stage=review）',
                   f'    通過 pass       {passed}',
                   f'    退回 bounce     {bounced}',
                   f'    升級 escalate   {escalated}']
        if other:
            lines.append(f'    其他/讀不到     {other}')

    seize_events = seize_samples()
    if seize_events:
        lines += ['', f'  裁決端搶票（{len(seize_events)} 次；只數 stage=seize。'
                   '成本不在這一段算——該算的地方是 stage=decide）']
        for sample in seize_events:
            lines.append(f'    {sample.ticket}  {sample.reason}')

    lines += ['', '  其他轉換（不屬於上面任何一段——列出來而不是丟掉）']
    if not unnamed:
        lines.append(f'    {_EMPTY}')
    else:
        key_width = max(_width(key) for key in unnamed)
        for key, count in sorted(unnamed.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f'    {_pad(key, key_width)}  {count}')

    lines += ['', '  資料範圍',
              f'    現在的票 {len(ISSUES)} 張，其中 {tracked} 張在 git 史裡'
              f'（差額是還沒 commit 的）',
              f'    commit×票 {pairs} 對，一次 git log + 一次 git cat-file',
              f'    歷史上像票、而現在的 glob 找不到的路徑 {gone} 條'
              '（改名或刪除；它們的區間沒有被算進去）',
              f'  耗時 {elapsed:.2f} 秒']
    return lines


def cap_hit_note(run: PushRun) -> str | None:
    """`docs/agents/decider-role.md`〈派工參數〉's ruling, printed instead of silently sitting in a"""
    if run.reason == 'budget_exhausted':
        return '⚠ 上一棒撞到預算上限（budget_exhausted）'
    if run.terminal_reason == 'stalled':
        return '⚠ 上一棒停滯被收掉（stalled）'
    if run.terminal_reason == 'wall_clock':
        return '⚠ 上一棒撞到牆鐘上限（wall_clock）'
    if run.terminal_reason and run.terminal_reason.startswith('killed_by_'):
        return f'⚠ 上一棒被人為終止（{run.terminal_reason}）'
    if not run.cost_unknown and run.cost is not None and run.cost >= CAP_HIT_COST:
        return f'⚠ 上一棒接近預算上限（${run.cost:.2f} ≥ ${CAP_HIT_COST:.2f}）'
    if run.cost_unknown and run.wall is not None and run.wall >= CAP_HIT_WALL:
        return f'⚠ 上一棒接近牆鐘上限（wall={run.wall}s ≥ {CAP_HIT_WALL}s）'
    return None


def core_version_lines(repo: Path, *, now: float) -> list[str]:
    """Show the consumer's latest core switch, including recent-change notice."""
    from protocol_core import lock_path
    path = lock_path(repo)
    if path is None:
        return []
    try:
        rows = path.with_name('version-history').read_text().splitlines()
        if not rows:
            return []
        timestamp, old, new, trigger = rows[-1].split('\t')
        age = now - datetime.fromisoformat(timestamp).timestamp()
    except (OSError, ValueError):
        return []
    notice = '⚠ 24 小時內換版；' if 0 <= age < 24 * 3600 else ''
    return [f'core 最近換版：{notice}{timestamp}  {old} → {new}（{trigger}）']


def trunk_lines(repo: Path = REPO, *, now: float, runtime: Path | None = None,
                state: Path | None = None) -> list[str]:
    """`session-workflow/issues/227`: the post-merge verifier at a glance --"""
    facts = _trunk_facts(repo, now=now, runtime=runtime, state=state)
    lines = ['', '合併後驗證（trunk_verify.sh）']
    if facts['state'] == 'disabled':
        lines.append('  未啟用（沒有 verified ref；第一次用 ./.protocol/tools/trunk_verify.sh --once 建立）')
        return lines

    if facts['culprit'] is not None:
        lines.append(f"  紅：{facts['culprit'][:12]} {facts['culprit_subject']}")
        tests = facts['red_tests']
        if tests:
            extra = re.fullmatch(r'…另外 (\d+) 條', tests[-1])
            count = len(tests) - 1 + int(extra[1]) if extra else len(tests)
            lines.append(f'  紅的測試：{tests[0]}（共 {count} 條）')
        else:
            lines.append('  紅的測試：沒有 FAILED 紀錄')
        if facts['red_ahead']:
            progress = (f"正在驗 {facts['running_sha'][:12]}" if facts['running_sha']
                        else '等下一輪驗證')
            lines.append(f"  紅之後 master 又前進了 {facts['red_ahead']} 個 commit；{progress}")
        handler = facts['red_handler']
        lines.append(f"  處理中：{Path(handler).name.split('-')[0]}（{handler}）" if handler
                     else '  沒有票指名這個 commit')

    if facts['verifier_armed']:
        lines.append(f"  驗證者：掛著（pid {facts['verifier_pid']}）")
    else:
        lines.append('  驗證者：沒掛 —— ./.protocol/tools/trunk_verify.sh --watch（背景任務）')

    if facts['running_sha'] is not None:
        pct = facts['progress_pct']
        elapsed = f"{int(facts['running_seconds'])} 秒" + (f' · {pct}%' if pct is not None else '')
        kind = '（文件輪）' if facts['round_kind'] == 'docs' else ''
        lines.append(f"  正在驗 {facts['running_sha'][:12]}{kind}（已 {elapsed}）")
        if facts['bisect_step']:
            lines.append(f"  二分中，第 {facts['bisect_step']} 個 commit")
    elif facts['current_unreadable']:
        lines.append('  正在驗（current 檔讀不懂）')
    else:
        lines.append('  目前沒有測試在跑')

    behind = '?' if facts['behind'] is None else facts['behind']
    lines.append(f"  verified {facts['verified'][:12]}，落後 {behind} 個 commit"
                 f"（master {(facts['master'] or '?')[:12]}）")
    return lines


def decider_loop_lines(facts: dict) -> list[str]:
    """The loop lock and recent turn outcomes, shared by both terminal views."""
    lines = ['', '裁決 loop', '  loop：' + ('在跑' if facts['running'] else '沒在跑')]
    lines += [f"  在跑：{d['action']} {d['ticket']} · {d['agent']} · {_minutes_text(d['minutes'])}"
              for d in facts.get('in_flight', [])]
    lines += [f"  {t['time']} {t['agent']} exit={t['exit']} wall={t['wall']}s {t['event']}"
              for t in facts['turns']]
    if not facts['turns']:
        lines.append('  （沒有）')
    return lines


def dispatchable_lines(tickets: list, runs: list[PushRun] | None, *, repo: Path = REPO,
                       cap: int | None = None, state: Path | None = None) -> list[str]:
    """`session-workflow/issues/233`: the printed form of `dispatch_plan`."""
    lines = ['', '現在可以派']
    plan = dispatch_plan(tickets, runs, repo=repo, cap=cap, state=state)
    if not plan.runs_known:
        return lines + ['  （在飛的棒讀不到，問不出空位與可派的票）']
    lines.append(f'  空位 {plan.slots}／上限 {plan.cap}')
    if plan.red:
        lines.append('  trunk 紅——只派票頭有 Red: 的票（issues/389）')
    rows = [row for row in plan.rows if row.kind != 'red-held']
    if not rows:
        return lines + ['  （沒有 Red: 票可派）' if plan.red else '  （沒有待派的票）']
    progress = fastlane_progress(repo, plan, _board_now())
    for row in rows:
        path = row.ticket.full_path
        command = f'./.protocol/tools/push_one.sh {path} implement'
        if row.kind == 'undeclared':
            lines.append(f'  不會自動派（缺 Touches:）  {path}  {command}')
        elif row.kind == 'after':
            lines.append(f'  等 {row.blocker[0]} 落地  {path}')
        elif row.kind == 'clash':
            other, a, b = row.blocker
            lines.append(f'  撞到 {other}（{a} ~ {b}）  {path}')
        elif row.kind == 'fastlane-active':
            detail = fastlane_progress_text(progress[path])
            lines.append(f'  快車道進行中（.worktrees/fix-N）：{path}' + (f' · {detail}' if detail else ''))
        elif row.kind == 'fastlane':
            lines.append(f'  快車道沒人接（當場做，不然改 Owner: push）：{path}')
        else:
            lines.append(f'  可派  {path}  {command}')
    return lines


def render_push(runs: list[PushRun] | None, *, now: float) -> list[str]:
    """The section, and it prints even when empty."""
    if runs is None:
        return ['', '在飛的 PUSH 執行（讀不到）',
                f'  {push_state_dir()} 存在但讀不到，所以「有幾個在飛」問不出來。',
                '  這不是「0 個」——讀不到與沒有是兩件事'
                '（two-clients/issues/04、session-workflow/issues/75）。']
    flying = [run for run in runs if run.in_flight]
    stale = [run for run in runs if not run.in_flight]
    missing_record = [run for run in stale if not run.record_found]
    lines = ['', f'在飛的 PUSH 執行（{len(flying)}）']
    if not flying:
        if stale:
            lines.append(f'  （沒有）（有 {len(stale)} 個舊鎖檔，沒有人持有——那是歷史不是現況）')
            if missing_record:
                lines.append(f'  其中 {len(missing_record)} 個有鎖、沒人持有、沒有 record——那一棒中途死了')
        else:
            lines.append('  （沒有）')
        return lines + _unknown_ending_lines(runs, now=now)
    head = ('票', '階段', '已跑', 'run', 'agent', 'model', '進度')
    rows = [(_clip(run.ticket, _TICKET_WIDTH), run.stage,
             duration_text(now - run.started_at) if run.started_at else '—',
             run.run_id or '—', run.agent, run.model or '—', run.progress or '—')
            for run in flying]
    widths = [max(_width(row[i]) for row in (*rows, head)) for i in range(7)]
    lines.append('  ' + '  '.join(_pad(head[i], widths[i]) for i in range(7)).rstrip())
    for row in rows:
        lines.append('  ' + '  '.join(_pad(row[i], widths[i]) for i in range(7)).rstrip())
    if missing_record:
        lines.append(f'  另有 {len(missing_record)} 個有鎖、沒人持有、沒有 record——那一棒中途死了')
    return lines + _unknown_ending_lines(runs, now=now)


def _unknown_ending_lines(runs: list[PushRun], *, now: float) -> list[str]:
    """One line per run that nobody holds and that never said how it ended."""
    unknown = [run for run in runs if run.ending_unknown]
    if not unknown:
        return []
    lines = ['', f'不知道它怎麼結束的（{len(unknown)}）'
                 '——有 started 沒有 finished，而被 kill 的 run 不會寫 finished']
    for run in unknown:
        started = (datetime.fromtimestamp(run.started_at).strftime('%m-%d %H:%M')
                   if run.started_at else '—')
        age = duration_text(now - run.started_at) if run.started_at else '—'
        lines.append(f'  {run.ticket} / {run.stage}  run={run.run_id or "—"}  '
                     f'started {started}（{age}前）')
    return lines


def render_overridden_hits(path: Path | None = None) -> list[str]:
    """One line per code that has both a plain firing and an `:overridden` twin."""
    log = path or (REPO / '.scratch' / 'rule-hits.log')
    counts: dict[str, int] = {}
    for hit in read_rule_hits(log):
        counts[hit.code] = counts.get(hit.code, 0) + 1
    lines = [f'  {code}：否決 {counts[f"{code}:overridden"]} / 命中 {counts[code]}'
             for code in sorted(counts)
             if not code.endswith(':overridden') and f'{code}:overridden' in counts]
    if not lines:
        return []
    return ['', '守衛否決回看（只列有 :overridden 配對的代號）'] + lines


def _short_ticket(rel: str) -> str:
    base = Path(rel).name
    found = re.match(r'(\d+)', base)
    return found.group(1) if found else base


def _summary_parts(snap: dict) -> list[tuple[str, str]]:
    trunk = snap['trunk']
    if trunk['state'] == 'red':
        head = f"✗ 主線紅：{(trunk['culprit'] or '')[:12]} {trunk['culprit_subject']}"
    elif trunk['state'] == 'verifying':
        head = f"◐ 主線驗證中（{(trunk['running_sha'] or '')[:12]}，{trunk['running_minutes']} 分）"
    elif trunk['state'] == 'disabled':
        head = '· 主線未啟用'
    else:
        head = '● 主線綠'
    flying = snap['in_flight']
    running = f"在跑 {len(flying)}/{snap['cap']}"
    if flying:
        running += '：' + '；'.join(
            f"{_short_ticket(f['ticket'])} {f['stage']} · {f['model'] or '—'} · "
            f"{f['minutes'] if f['minutes'] is not None else '?'} 分" for f in flying)
    dispatchable = snap['dispatchable']
    maybe = len(dispatchable['uncertain'])
    can = f"可派 {len(dispatchable['ok'])}" + (f'（{maybe} 缺 Touches 不派）' if maybe else '')
    for agent, until in (snap.get('paused_agents') or {}).items():
        who = '全部' if agent == '*' else agent
        can += f"（{who} 停派到 {time.strftime('%H:%M', time.localtime(until))}：用量上限）"
    loop = snap['decider_loop']
    deciding = len(loop.get('in_flight', []))
    if not loop['running']:
        loop_text = '裁決服務停了'
    elif deciding:
        loop_text = f'裁決：處理中 {deciding}'
    else:
        loop_text = '裁決：閒置'
    return [('trunk', head), ('在跑', running), ('可派', can + board_model.host_health_label(snap)),
            ('等使用者', f"等使用者 {len(snap['waiting_on_user'])}"),
            ('裁決', loop_text),
            ('未併回', f"未併回 {snap['unmerged_branches']}")]


def use_color(*, isatty: bool, env: dict) -> bool:
    return isatty and not env.get('NO_COLOR')


def summary_line(snap: dict, *, color: bool) -> str:
    parts = [text for _, text in _summary_parts(snap)]
    if color:
        code = {'green': '32', 'red': '31', 'verifying': '33', 'disabled': '33'}[
            snap['trunk']['state']]
        parts[0] = f'\x1b[{code}m{parts[0]}\x1b[0m'
    return ' │ '.join(parts)


def choose_view(*, pretty: bool, plain: bool, isatty: bool) -> str:
    if pretty:
        return 'pretty'
    if plain:
        return 'plain'
    return 'pretty' if isatty else 'plain'


_TABLE_MAX = 120


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    """ASCII-framed table; every line has the same display width and the whole
    thing stays within `_TABLE_MAX` columns (widest column clipped first)."""
    if not rows:
        rows = [['（沒有）'] + [''] * (len(head) - 1)]
    widths = [max(_width(r[i]) for r in (head, *rows)) for i in range(len(head))]
    while sum(widths) + 3 * len(widths) + 1 > _TABLE_MAX:
        widest = max(range(len(widths)), key=lambda i: widths[i])
        widths[widest] -= 1
    rule = '+' + '+'.join('-' * (w + 2) for w in widths) + '+'

    def line(cells: list[str]) -> str:
        return '| ' + ' | '.join(_pad(_clip(c, w), w) for c, w in zip(cells, widths)) + ' |'

    return [rule, line(head), rule, *[line(r) for r in rows], rule]


def render_pretty(snap: dict) -> list[str]:
    """`issues/239`: the human table view, drawn from the snapshot alone."""
    trunk = snap['trunk']
    out = ['總覽', *_table(['項目', '內容'], [[k, v] for k, v in _summary_parts(snap)])]
    out += ['', '未結的票', *_table(
        ['狀態', '階段', '在誰手上', '停多久', '票'],
        [[o['status'], o['stage'], o['owner'], o['age'], o['ticket']] for o in snap['open']])]
    out += ['', '在飛的棒', *_table(
        ['票', '階段', '模型', 'agent', '已跑', '進度'],
        [[f['ticket'], f['stage'], f['model'] or '—', f['agent'] or '—',
          f"{f['minutes']} 分" if f['minutes'] is not None else '—', f.get('progress') or '—']
         for f in snap['in_flight']])]
    dispatchable = snap['dispatchable']
    labels = {'ok': '可派', 'uncertain': '不會自動派（缺 Touches:）'}
    rows = [[labels[k], path, f'./.protocol/tools/push_one.sh {path} implement']
            for k in ('ok', 'uncertain') for path in dispatchable[k]]
    rows += [[f"撞到 {_short_ticket(c['blocker'])}（{c['mine']} ~ {c['theirs']}）",
              c['ticket'], ''] for c in dispatchable['clash']]
    rows += [['快車道', path, ''] for path in dispatchable['fastlane']]
    rows += [['快車道進行中', path, ''] for path in dispatchable['fastlane_active']]
    if dispatchable['blocked_by_red']:
        rows.insert(0, ['trunk 紅', '只派票頭有 Red: 的票', ''])
    out += ['', '現在可以派', *_table(['分類', '票', '指令'], rows)]
    out += ['', 'trunk', *_table(
        ['verified', 'master', '落後', 'culprit'],
        [[(trunk['verified'] or '—')[:12], (trunk['master'] or '—')[:12],
          '—' if trunk['behind'] is None else str(trunk['behind']),
          (trunk['culprit'] or '—')[:12]]])]
    out += decider_loop_lines(snap['decider_loop']) + board_model.host_health_lines(snap, _table)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description='未結的票、在飛的 PUSH 執行，以及協定自己的成本。')
    parser.add_argument('--all', action='store_true',
                        help='連已結的票一起印（預設只印未結）')
    parser.add_argument('--stats', action='store_true',
                        help='改印協定成本（Lead Time 等），從 git 的 header 變更史推導')
    parser.add_argument('--pretty', action='store_true',
                        help='表格版（ASCII 框線）；tty 且沒給旗標時預設')
    parser.add_argument('--plain', action='store_true',
                        help='純文字（含第一行總覽）；非 tty 的預設')
    parser.add_argument('--json', action='store_true',
                        help='印 snapshot() 的 JSON')
    parser.add_argument('--in-flight-tickets', action='store_true',
                        help='印目前有 PUSH run 在飛的票路徑，一行一個（給 stop_gate.sh 過濾用）')
    parser.add_argument('--red-handler', metavar='CULPRIT',
                        help='印接手指定 culprit 的未結 Red: 票（主樹優先，其次未落地分支）；沒有就 exit 1')
    args = parser.parse_args()
    if args.in_flight_tickets:
        runs = push_runs()
        if runs is None:
            return 2
        print('\n'.join(sorted(_in_flight_ticket_paths(runs))))
        return 0
    if args.red_handler is not None:
        handler = board_model.red_handler(REPO, args.red_handler) or board_model.pending_red_handler(REPO, args.red_handler)
        if handler:
            print(handler)
            return 0
        return 1

    if args.stats:
        started = time.monotonic()
        history, pairs, gone = header_history()
        named, unnamed = segment_samples(history)
        print('\n'.join(render_stats(named, unnamed, pairs=pairs, gone=gone,
                                     tracked=len(history),
                                     elapsed=time.monotonic() - started)
                         + [retriage_stats.retriage_line(retriage_stats.retriage_counts(history))]))
        return 0

    unusable = roster.state_unusable_reason()
    if unusable is not None:
        print(unusable)
        return 2

    now = _board_now()
    ages = last_touched()
    tickets = [Ticket(path, ages, now) for path in ISSUES]
    runs = push_runs()
    unmerged = unmerged_work.unmerged_non_document_commits(REPO)
    dirty = unmerged_work.dirty_worktrees(REPO)
    snap = snapshot(repo=REPO, now=now, tickets=tickets, runs=runs,
                    unmerged=unmerged, dirty=dirty)
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0
    for line in core_version_lines(REPO, now=now):
        print(line)
    isatty = sys.stdout.isatty()
    if choose_view(pretty=args.pretty, plain=args.plain, isatty=isatty) == 'pretty':
        print('\n'.join(render_pretty(snap)))
        return 0
    print(summary_line(snap, color=use_color(isatty=isatty, env=os.environ)))
    print('\n'.join(render(tickets, runs, show_all=args.all, unmerged=unmerged, dirty=dirty,
                           decider_busy=snap['decider_loop']['in_flight'],
                           status_labels={t['ticket']: t['status'] for t in snap['open']}
                           | {t.rel: t.status_text for t in tickets if t.closed})))
    print('\n'.join(render_push(runs, now=now)))
    print('\n'.join(dispatchable_lines(tickets, runs)))
    print('\n'.join(trunk_lines(REPO, now=now)))
    print('\n'.join(decider_loop_lines(snap['decider_loop'])))
    print()
    print('\n'.join(rule_anchor_lines(REPO)))
    overridden = render_overridden_hits()
    if overridden:
        print('\n'.join(overridden))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
