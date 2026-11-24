#!/usr/bin/env python3
#: usage: ./.protocol/tools/board.py
#: role: cli, lib
"""A board for the human: open tickets, what is running, and what the protocol costs.

`session-workflow/issues/68`, and **half of what it was written for is gone**.
The original join -- *a ticket points at a slot, and nobody is listening on that
slot* -- cannot be computed any more and does not need to be: P4
(`push-lifecycle/issues/07`) deleted the slots along with the watcher that
listened on them, so there is one address and nothing holds it. The slot table
and its two markers went with them.

What is left is still the join nothing else computes, only between different
sources: `check_queue.py` knows the tickets and nothing about what is running,
and the PUSH state directory knows what is running and nothing about tickets.
This file puts the two on one screen:

    a ticket is in a stage, and the stage lock says whether anything is doing it.

Read-only, one shot, no `--watch` and no HTML: a snapshot that keeps refreshing
itself reads exactly like live state, and a saved one reads exactly like a fresh
one. Run it again instead -- the same reason `roster.py` derives what it reports
and reads no written list.

`--stats` (`session-workflow/issues/73`) answers a different question with the
same two sources: **is the protocol protecting the system, or is it now the
thing slowing it down?** It is a flag rather than a second tool because
`board.py` was already reading `Status:`/`Owner:` and already asking git how old
a ticket is -- a separate tool would be a second implementation of "what state
is this ticket in", and this repo has paid for that shape before.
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
import re
import statistics
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import repo_scope  # noqa: E402
from protocol_roots import core_root  # noqa: E402
import roster  # noqa: E402
import unmerged_work  # noqa: E402
# `issues/214`: same shape as `close_ticket`/`protocol_config` below --
# `tests/test_push_one_runs_one_stage_once.py`'s `_tree()` copies `board.py`
# from a named file list that does not include `rule_anchor_scan.py`, and
# that fixture invokes `board.py` itself (via `push_one.sh`'s embedded
# Python), so a hard import here would take down every test in that file
# over a section it never asked for.
try:
    import rule_anchor_scan  # noqa: E402
except ImportError:
    rule_anchor_scan = None  # type: ignore[assignment]
# Same shape as `rule_anchor_scan` above: `close_ticket.py` in turn imports
# `session_role`, and a fake tree built from a named file list
# (`tests/test_push_one_runs_one_stage_once.py`'s `_tree()`) copies `board.py`
# without either -- board.py's own orphaned-branch reporting is not what that
# fixture is testing, and a hard import would fail the whole module at load
# time over a section those tests never touch. The literal below is the one
# `close_ticket.append_close_notes` writes (`session-workflow/issues/193`).
try:
    from close_ticket import CLOSE_NOTES_HEADING  # noqa: E402
except ImportError:
    CLOSE_NOTES_HEADING = '## 關票'
from board_model import (  # noqa: E402,F401  -- re-export: `board.X` keeps working
    _fastlane_active,
    TRANSCRIPT_TAIL_BYTES, _short_model, format_model_usage, model_display, transcript_model,
    CLOSED,
    ISSUES,
    configured,
    ticket_owner,
    ticket_stage,
    ticket_status,
    REPO,
    STATUS_LABELS,
    _NO_HEADER,
    _NO_OWNER,
    _NO_STAGE,
    last_touched,
    age_text,
    Ticket,
    MAX_LANDED_LEGS,
    MAX_LEG_HITS,
    MAX_TICKET_COST_USD,
    _dedupe_by_branch,
    _board_now,
    CONTEXT_CLEAR_TOKENS,
    _TAIL_CHUNK,
    _PROMPT_MIN,
    _PROMPT_MAX,
    _argv,
    _tail_records,
    _prompt_text,
    _transcript_facts,
    session_contexts,
    SEGMENTS,
    LEAD_TIME,
    PROTOCOL_FEATURES,
    PRODUCT_FEATURES,
    _ISSUE_PATH,
    _commits_touching_scratch,
    _statuses_at,
    header_history,
    segment_samples,
    PushCostSample,
    ReviewVerdictSample,
    DeciderCostSample,
    SeizeSample,
    legs_tsv_path,
    decider_cost_samples,
    PUSH_LEG_STAGES,
    push_legs_cost_samples,
    verify_wait_pct,
    cap_saturation_pct,
    review_verdict_samples,
    seize_samples,
    decider_turn_samples,
    decider_loop_facts,
    decider_in_flight,
    _legacy_ticket,
    _dispatch_agents,
    push_cost_samples,
    push_token_runs,
    _repo_scope_id,
    push_state_dir,
    PushRecord,
    PushRun,
    _codex_progress,
    _no_commit_progress,
    push_runs,
    _ticket_lock_slug,
    _in_flight_ticket_paths,
    _latest_finished_run_by_ticket,
    LegOutcome,
    classify_leg,
    leg_hit_streak,
    _lock_is_for_closed_ticket,
    _lock_slug_index,
    _push_records,
    _lock_is_held,
    _max_concurrent,
    DispatchRow,
    DispatchPlan,
    _LANDED,
    after_blocker,
    _merged_after_review,
    _PARKED_AFTER_REVIEW,
    after_numbers,
    dispatch_plan,
    header_value,
    priority_rank,
    ticket_status_labels,
    fastlane_progress,
    fastlane_progress_text,
    fastlane_model,
    _last_assistant_model,
    _projects_dir,
    RuleHit,
    read_rule_hits,
    _INBOX_STATUSES,
    _trunk_facts,
    trunk_state_dir,
    red_handler,
    paused_until_path,
    read_paused_until,
    read_paused_agents,
    LEGACY_PAUSE_KEY,
    snapshot,
)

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
    """`Bounces:` and `Hits:` off a ticket's header block, or `''`.

    `session-workflow/issues/168`〈Decision 三〉②: both counters are written
    into the header and both stop a ticket from moving -- `Bounces: 2` means
    review will not send it back to implement again (`issues/147`), `Hits:`
    at `max_leg_hits` means `push_driver` will not redispatch it at all
    (`issues/168`). Neither appeared on the board, so a ticket held still by a
    counter looked exactly like one nobody had picked up yet.

    Zero and absent both print nothing: zero is the re-armed state a decider
    has already cleared, and a note on every cleared ticket is noise. A
    non-numeric value folds to zero, the same forgiving read as
    `push_one.sh`'s `committed_bounces` -- a hand-edited header must not take
    the board down with it. The block ends at the first blank line, so the
    same words further down the prose are not the header.
    """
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


#: The note printed against a ticket that could be dispatched right now and
#: is not being worked. Its own constant so the reverse-mutation the ticket
#: asks for (drop the `not in in_flight` guard) has one string to grep for
#: rather than a literal duplicated at the call site.
_NOT_RUNNING_NOTE = '  ← 可以派，沒有人在跑'

#: `docs/agents/decider-role.md`〈派工參數〉's own numbers -- `total_cost_usd` ≥ this means "那張
#: 票太大" (cap is $6), and the codex side of the same table names `wall` ≥ this
#: (cap 900s) as the equivalent signal for a leg with no dollar cost at all.
#: Read from here rather than re-picked (`session-workflow/issues/129`): a
#: second number in the code that happens to agree with the rulebook today is a
#: rule that can silently drift from it tomorrow.
CAP_HIT_COST = 5.40
CAP_HIT_WALL = 810



def unmerged_branch_note(commits: list['unmerged_work.UnmergedCommit']) -> list[str]:
    """Names the branch(es) so the reader does not have to `git branch -a` to
    find what a killed leg left behind (`session-workflow/issues/153`).

    One line per branch (`session-workflow/issues/182`): joining every branch
    with `、` onto a single line was unreadable once a ticket had more than a
    couple of stray legs -- five branches from one ticket wrapped mid-name in
    a terminal, and the wall of text carried only five distinct timestamps,
    because the ticket-and-stage prefix is identical across a ticket's own
    legs. The shared prefix is computed from the branches actually present,
    not assumed to be `push/<slug>/` -- `branch_slug`'s format is `146`'s
    ticket-and-stage derivation, not a guarantee about what these particular
    branches share.

    Each branch's disk path is the one `unmerged_work._worktrees` already
    resolved from `git worktree list --porcelain` onto `UnmergedCommit.
    worktree`, printed alongside it rather than reconstructed from the branch
    name -- printing a guessed path is the bug this exists to fix: a user
    matched a printed branch name against the wrong worktree layout and could
    not find the tree it actually lived in (`session-workflow/issues/182`).
    `unmerged_work.NO_WORKTREE` prints as an explicit "沒有樹" rather than
    that sentinel's own placeholder text.

    `commonprefix` cuts character-by-character, not on path boundaries, so on
    `179`'s real branches it stopped mid run-id (`…/push-20260822T21`) and
    left each remainder an unusable fragment (`0810-1783768`, not a name
    anyone could `git branch -d`) -- caught by this ticket's own review.
    Backing the cut off to the last `/` keeps it on a path boundary, so every
    remainder is the branch's full run-id segment.
    """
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
    """Raw text of a ticket's `## 關票` section, or `''` if it has none yet.

    Read-only counterpart to `close_ticket.append_close_notes`: same heading
    constant (`CLOSE_NOTES_HEADING`, imported from `close_ticket` when
    available), same line-based split, so a heading that tool would find and
    one this finds are the same heading.
    """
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
    """The stage a push-derived branch was cut for, found by re-deriving each
    of `ticket`'s own stage slugs and matching -- the same shape
    `_in_flight_ticket_paths` above already uses rather than inverting
    `ticket_stage_slug`'s `/`-and-`.`-collapsing by hand. Every `branch`
    reaching here came from `commits_for_ticket`, which only keeps commits
    whose slug already matches one of `ticket`'s own `_LEG_STAGES` slugs, so
    exactly one always matches."""
    slug = unmerged_work.branch_slug(branch)
    return next(stage for stage in unmerged_work._LEG_STAGES
                if unmerged_work.ticket_stage_slug(ticket.full_path, stage) == slug)


def _named_branch_summary(named_by_ticket: list[tuple['Ticket', str]]) -> str:
    """`session-workflow/issues/205`: one `票號·階段` entry per (ticket, stage)
    pair, folding repeats of the same pair into `×N` -- the full branch names
    this used to print unconditionally were 440 characters of "already
    handled" noise on a board whose first page exists to answer "what needs
    doing now". The full names are still available; `render()` prints them
    too when `--all` asks for them."""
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
    """The counterpart to `unmerged_branch_note` above (`session-workflow/
    issues/190`): that note only hangs off a ticket's row in the `shown`
    table, and a closed ticket drops out of `shown` the moment it closes --
    so a stray branch a killed leg left behind stops being printed anywhere
    the instant the ticket that owned it gets closed, even though the branch
    itself is still sitting there unmerged. Unconditional and not gated on
    `show_all`: closed tickets are looked up here regardless of whether the
    caller asked to see them in the main table. `show_all` only controls
    whether the *already-adjudicated* group below also prints full branch
    names (`session-workflow/issues/205`) -- the not-yet-adjudicated group's
    format is unaffected either way (`205`〈明確不要做的〉2).

    `session-workflow/issues/193`〈缺口 A〉: `close_ticket.py --branch-dropped`
    already forces a named reason for a dropped branch into the closing
    ticket's own `## 關票` section, and this function never read that section
    -- so a branch whose disposal was already adjudicated kept nagging here
    forever, indistinguishable from one nobody had looked at. Split into two
    groups by one mechanical question, "does the ticket's `## 關票` section
    mention this branch's name" -- not by parsing what the reason says, only
    whether it is there (`193`〈明確不要做的〉3). A branch with no owning
    ticket at all (`unmerged_work.unattributed_commits`) can never have been
    named this way -- there is no ticket to write it into -- so it always
    lands in the not-yet-adjudicated group.
    """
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

    # `session-workflow/issues/202`〈④〉(`193` review ②): a sum, not a union,
    # of three sets that a reader cannot see are disjoint from the arithmetic
    # alone. They are: `named_branches`/`unnamed_by_ticket` partition each
    # closed ticket's own branches (a branch is in notes or it is not), and
    # `orphaned_by_branch` only holds commits with no owning ticket at all
    # (`unattributed_commits`) -- a branch counted there was never a
    # candidate for either of the other two. No branch can land in more than
    # one group, so the sum cannot double-count (confirmed by re-reading this
    # arithmetic, not re-derived here).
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
    """`session-workflow/issues/193`〈缺口 B〉: `unmerged_non_document_commits`
    only sees commits, so a worktree with edits still sitting in its index or
    working tree is invisible everywhere else on this board. Reports counts
    only -- judging whether the changes are worth keeping is a human call
    this deliberately does not make (`193`〈明確不要做的〉5).
    """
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

    # P4 (`push-lifecycle/issues/07`) removed the slot table that used to open
    # this display, along with the `← 這一槽沒人在聽` note below it. Both answered
    # "is anyone waiting on this address", and after P4 nobody waits: one address
    # is left and it is reached by the Stop gate reading `inbox_scan`, not by a
    # watcher holding a lock. The PUSH section further down is where "is something
    # running right now" is answered, and it asks the stage lock.
    #
    # `session-workflow/issues/116`: that PUSH section and this one used to be
    # two tables that never joined -- a ticket said `ready-for-agent` here while
    # nothing ran down there, and neither table said so. `runs` is threaded in
    # from `main()` rather than asked for again here (`issues/75`'s ruling: two
    # scans of the same state directory can disagree with each other about what
    # is running, and this file already paid for that once). `None` means
    # `push_runs()` could not read the state directory at all, and the honest
    # answer there is silence, not a claim that nobody is running.
    in_flight = _in_flight_ticket_paths(runs) if runs is not None else None
    # `session-workflow/issues/129`: same shape as `in_flight` above -- derived
    # once from the same `runs` this function already received, never asked for
    # again, and `{}` (not a claim of "no cap hits") when `runs` is `None`.
    cap_hits = _latest_finished_run_by_ticket(runs) if runs is not None else {}
    lines = []
    heading = '所有的票' if show_all else '未結的票'
    lines += [f'{heading}（{len(shown)}）']
    if not shown:
        lines.append('  （沒有）')
    else:
        # Headers count toward the width: `停多久` is wider than every value in
        # a tree where git cannot date anything, and the columns came out ragged.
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
            # `issues/454`: only rows nothing blocks; a `撞到`／`等 N 落地` row is not dispatchable now.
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

    # After 摘要, not before: 摘要 is the "how many tickets" answer and this is
    # a different question ("what unmerged work is nobody's row can show
    # anymore") -- `session-workflow/issues/190`.
    orphaned = orphaned_branch_lines(tickets, unmerged, show_all=show_all)
    if orphaned:
        lines += [''] + orphaned

    # Same reason as `orphaned` above -- a dirty worktree is not any ticket's
    # row, so it needs its own place after 摘要 too (`session-workflow/
    # issues/193`〈缺口 B〉).
    dirty_lines = dirty_worktree_lines(dirty)
    if dirty_lines:
        lines += [''] + dirty_lines
    return lines


def rule_anchor_lines(repo: Path = REPO) -> list[str]:
    """`session-workflow/issues/214`: `rule_anchor_scan`'s own facts, printed
    on every cold start (not gated behind `--stats` or `--all`) so a decider
    reading this board sees -- without a separate command -- which bounced
    tickets never got their Review section's `Rule:` line attributed to a
    `CLAUDE.md` heading, or attributed to one that does not exist.

    `None` when the sibling module was not copied into this tree (the
    `try`/`except` above): silence, not a crash, the same stance
    `protocol_config`/`close_ticket` already take for a fixture that vendors
    a subset of `tools/`.
    """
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
    """A gap, in the coarsest unit that still says something.

    Deliberately not `age_text`: that one takes a timestamp and answers "how
    long has this been sitting", and its buckets stop at whole hours, which would
    print every sub-hour handoff in this repo's history as `0 小時`.
    """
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
            # Said, not skipped. A segment with no sample is a fact about this
            # history (nothing has gone through `needs-close` twice yet), and
            # hiding the row would make the table look complete.
            rows.append((label, '0', _EMPTY, _EMPTY))

    head = ('區間', '樣本', '中位數', '最大值')
    widths = [max(_width(row[i]) for row in (*rows, head)) for i in range(4)]

    def line(cells: tuple[str, str, str, str]) -> str:
        # The sample count is the only numeric column, and a left-justified count
        # puts `163` and `87` under different digits, which reads as a different
        # order of magnitude at a glance.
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
              # The membership list is printed, not just applied: the numerator
              # is a judgement about which directories count, and a denominator
              # that changed while the reader could not see it is the silent
              # shape this repo keeps writing down.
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
                   f'    總額       ${total_cost:.4f}',
                   f'    中位數     ${statistics.median(sample.cost for sample in push_costs):.4f}',
                   f'    撞到預算上限 {exhausted} 次',
                   '    此段與 Protocol Overhead Ratio 不可比（不同單位、不同分母）']
    if decider_costs:
        decider_total = sum(sample.cost for sample in decider_costs)
        lines += ['', f'  裁決端執行成本（{len(decider_costs)} 次；下界）',
                   f'    總額       ${decider_total:.4f}',
                   f'    中位數     ${statistics.median(sample.cost for sample in decider_costs):.4f}']
    legs_push_costs = push_legs_cost_samples()
    if legs_push_costs or decider_costs:
        # PUSH side reads `legs.tsv`, not `push_costs` (tmpfs) -- the two
        # numbers below have to come from the same file and the same time
        # window as each other, or `合計` silently adds windows that don't
        # match (`issues/160` review, defect two).
        push_total = sum(sample.cost for sample in legs_push_costs)
        decider_total = sum(sample.cost for sample in decider_costs)
        # Three numbers, not one blended figure (`issues/160`): PUSH-too-
        # expensive and decider-too-expensive have different remedies (split
        # the ticket vs. a verification-depth judgment call), so collapsing
        # them into a single total would erase the distinction the reader
        # needs to act on.
        #
        # Zero `decide` lines means "nobody has recorded a decider leg yet",
        # not "$0" -- same shape `issues/161` already ruled on for a
        # different field ("取不到時仍然寫 ?，不要寫 0"), just in a new
        # place (`issues/160` Decision). And `合計` gets the same 下界
        # caveat the two sections above it already carry, because it is the
        # line that reads most authoritative and previously had none.
        # Same rule as the decider line, applied to the other half of the
        # same block (`issues/160` Decision, stop-loss round): zero
        # measurable PUSH-side legs reads as "nobody has recorded one yet",
        # not "$0" -- whether that's because `legs.tsv` has no PUSH line in
        # this window, or every PUSH line here is a codex leg whose
        # `total_cost_usd` is the named unknown `?` (`CLAUDE.md`).
        push_line = (f'    PUSH 棒     ${push_total:.4f}' if legs_push_costs
                     else '    PUSH 棒     尚未記錄')
        decider_line = (f'    裁決端       ${decider_total:.4f}' if decider_costs
                         else '    裁決端       尚未記錄')
        lines += ['', '  協定總成本（PUSH + 裁決端，legs.tsv 同一個檔案、同一個時間窗；下界）',
                   push_line,
                   decider_line,
                   f'    合計         ${push_total + decider_total:.4f}']
    token_runs = push_token_runs()
    if token_runs:
        lines += ['', f'  PUSH token 使用（{token_runs} 次；Codex token 單位）',
                   '    此段不與 PUSH 執行成本或 Protocol Overhead Ratio 比較（不同單位、不同分母）']

    # A judgement-call count, not a cost figure -- kept in its own section
    # rather than folded into the cost summary above (`session-workflow/
    # issues/163`), so a reader scanning for "how much did this cost" and a
    # reader scanning for "did review catch anything" aren't sharing one
    # block that answers neither question cleanly.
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

    # `session-workflow/issues/184`：裁決端搶票之前完全不在任何數字裡（同一段
    # 話 `issues/171` 量到的 19.7% 是推出來的，不是記出來的）。這裡跟
    # `review 判決分佈` 一樣是事件計數，不是金額——`SeizeSample` 沒有 `cost` 欄。
    #
    # 標頭刻意不說「成本已算在裁決端那一筆裡」（`issues/184` 的審票棒抓到，
    # 那是這一段自己印的第三行的反面）：`record_decider.py` 從來沒被跑過，所以
    # 上面那一段印的是「裁決端　尚未記錄」，而「已算在」對讀 board 的人是假的。
    # 準確的說法是「不在這裡算」——該算的地方是 `stage=decide`，而把它變成量測
    # 是 `issues/171` 的題目。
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

    # Everything counted here is self-referential, not just `pairs`: pasting this
    # output into a ticket is itself a commit touching `.scratch`, and every commit
    # that edits a header adds a transition -- so the pasted `pairs`, the sample
    # counts of the segments a header change falls into, and the unnamed-transition
    # census are all one behind the moment anybody re-runs it. Measured across
    # `issues/73`'s two reviews: medians, maxima and the ratio reproduced verbatim
    # while `Decision Wait`, `Implementation` and one census row each drifted by
    # one, and the reviewer's own header edits on `71`/`72` were part of that drift.
    # That is honest rather than wrong -- but the first version of this note said
    # only `pairs`, so the next reader saw three mismatches and an explanation for
    # one (`issues/73` review two, item 4).
    lines += ['', '  資料範圍',
              f'    現在的票 {len(ISSUES)} 張，其中 {tracked} 張在 git 史裡'
              f'（差額是還沒 commit 的）',
              f'    commit×票 {pairs} 對，一次 git log + 一次 git cat-file',
              f'    歷史上像票、而現在的 glob 找不到的路徑 {gone} 條'
              '（改名或刪除；它們的區間沒有被算進去）',
              f'  耗時 {elapsed:.2f} 秒']
    return lines




def cap_hit_note(run: PushRun) -> str | None:
    """`docs/agents/decider-role.md`〈派工參數〉's ruling, printed instead of silently sitting in a
    record file (`session-workflow/issues/129`).

    Priority, not concatenation (design point 2): `reason=budget_exhausted` /
    `terminal_reason=wall_clock` is the CLI or `timeout` itself saying a leg was
    actually cut off, which is a stronger claim than "the number crossed the
    line copied from the rulebook" -- a leg that spent $5.80 and stopped on its
    own said neither, and folding both into one sentence would make a graze
    read the same as a kill.

    `terminal_reason=killed_by_<who>` (`issues/127`) is a third kind of
    stronger claim, and it sits beside the other two rather than inside the
    threshold checks below: `tools/record_kill.py` is the only writer of that
    value, and it only ever runs after `PushRun.ending_unknown` was true for
    this run -- there is no cost or wall reading to have raced against, so it
    is checked on its own rather than folded into "reads the record" priority.
    """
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
        rows = path.with_name('version-history').read_text().splitlines()  # read-version-history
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
    """`session-workflow/issues/227`: the post-merge verifier at a glance --
    armed or not, what it is verifying right now, how far `verified` trails
    master, and the culprit if master is red. Rendered from `_trunk_facts`
    (`issues/239`), the single reader of the files `trunk_verify.sh` writes."""
    facts = _trunk_facts(repo, now=now, runtime=runtime, state=state)
    lines = ['', '合併後驗證（trunk_verify.sh）']
    if facts['state'] == 'disabled':
        lines.append('  未啟用（沒有 verified ref；第一次用 ./.protocol/tools/trunk_verify.sh --once 建立）')
        return lines

    # `issues/229`: first line under the heading, so `grep -A1` already shows it.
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
        expected = facts['expected_seconds']
        elapsed = (f"{int(facts['running_seconds'])} 秒／約 {expected:g} 秒" if expected is not None
                   else duration_text(facts['running_seconds']))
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
    """The section, and it prints even when empty.

    A section that disappears when there is nothing to show is indistinguishable
    from a tool that does not know the thing exists -- which is exactly the state
    this ticket was opened from: the user asked where a running PUSH is visible
    and the answer was `ps`.
    """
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
    """One line per run that nobody holds and that never said how it ended.

    `issues/79`'s Decision picked the smallest thing that removes the asymmetry the
    ticket opened on: **silence means normal, a line means "I do not know"**. A run
    that exits cleanly writes `finished` and prints nothing here; one that was
    killed writes nothing at all, and used to be indistinguishable from it.

    Deliberately absent: `exit`, `wall`, `model`, `num_turns`, `total_cost_usd`.
    Those exist as a statistics sample and belong to `issues/82`; printing them
    would turn this section into a log viewer, and a reader looking for what is
    running now would have to scroll past history to find it -- which is the
    question the section exists to answer.
    """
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


# --- overridden hit-cap review (`session-workflow/issues/215`) --------------
#
# `issues/97` already ruled hit counts alone cannot decide a rule's fate --
# "never violated" and "never useful" read the same in that data. An override
# does have a direction, though: a human looked at a hit-capped ticket and
# said "this wall is wrong, push anyway" -- that is a refuted firing, and the
# plain `leg-hit-cap` code logged right next to it (`push_one.sh`) is how many
# times the same guard fired and was left standing. Only codes with both
# halves present get a line; a bare hit with no override says nothing about
# whether the guard was right, which is exactly why `issues/117` dropped the
# old always-on lookback -- this section does not bring that back.
#
# Numbers only, no verdict (`issues/97` Decision 二, and this ticket's
# `明確不要做的`): no "建議放寬", nothing that reads as a recommendation.



def render_overridden_hits(path: Path | None = None) -> list[str]:
    """One line per code that has both a plain firing and an `:overridden` twin.

    `否決 N`（N = how many times `<code>:overridden` was logged) against
    `命中 M`（M = how many times the plain `<code>` was logged) -- nothing else.
    """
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
        head = f"✗ trunk 紅：{(trunk['culprit'] or '')[:12]} {trunk['culprit_subject']}"
    elif trunk['state'] == 'verifying':
        head = f"◐ trunk 驗證中（{(trunk['running_sha'] or '')[:12]}，{trunk['running_minutes']} 分）"
    elif trunk['state'] == 'disabled':
        head = '· trunk 未啟用'
    else:
        head = '● trunk 綠'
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
        loop_text = '裁決 loop 停了'
    elif deciding:
        loop_text = f'裁決 loop：處理中 {deciding}'
    else:
        loop_text = '裁決 loop：閒置'
    return [('trunk', head), ('在跑', running), ('可派', can),
            ('等使用者', f"等使用者 {len(snap['waiting_on_user'])}"),
            ('裁決 loop', loop_text),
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
    out += decider_loop_lines(snap['decider_loop'])
    return out


def board_status(status: str | None) -> str:
    return STATUS_LABELS.get(status, status) if status else _NO_HEADER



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
    args = parser.parse_args()

    if args.in_flight_tickets:
        # Its own early return, same shape as `--stats` below: a query interface
        # for a shell caller (`session-workflow/issues/116`'s design point 2),
        # not a mode of the human-facing display. `push_runs()` returning `None`
        # (state directory exists but is unreadable) has to stay tellable apart
        # from "nothing is in flight" at the call site, so this exits 2 with no
        # stdout rather than printing an empty list either way.
        runs = push_runs()
        if runs is None:
            return 2
        print('\n'.join(sorted(_in_flight_ticket_paths(runs))))
        return 0

    if args.stats:
        # Before the runtime-directory check on purpose: these numbers are about
        # ticket history and touch no runtime state, so an unreadable directory is
        # not a reason to refuse to answer.
        started = time.monotonic()
        history, pairs, gone = header_history()
        named, unnamed = segment_samples(history)
        print('\n'.join(render_stats(named, unnamed, pairs=pairs, gone=gone,
                                     tracked=len(history),
                                     elapsed=time.monotonic() - started)))
        return 0

    # Same refusal as `roster.py`: a directory it cannot read is not the same
    # fact as nothing running (`two-clients/issues/04`), and a board is exactly
    # where that difference would be lost.
    #
    # Asks for the reason rather than the boolean (`session-workflow/issues/75`):
    # there are two ways the state directory cannot answer, and printing
    # `讀不到` for a directory that does not exist sends the reader looking for a
    # permissions bug instead of at `enable-linger`.
    unusable = roster.state_unusable_reason()
    if unusable is not None:
        print(unusable)
        return 2

    now = _board_now()
    ages = last_touched()
    tickets = [Ticket(path, ages, now) for path in ISSUES]
    # One scan, fed to both sections (`issues/116`): the ticket table's "沒有人
    # 在跑" note and the PUSH section's own count must agree with each other,
    # and asking `push_runs()` twice is exactly the shape that let them
    # disagree (`issues/75`).
    runs = push_runs()
    # One scan for every ticket rather than one per ticket
    # (`session-workflow/issues/153`) -- the same reason `last_touched()` above
    # is one `git log` instead of one per ticket.
    unmerged = unmerged_work.unmerged_non_document_commits(REPO)
    # Same one-scan reasoning as `unmerged` above -- one `git status` per
    # worktree here, not repeated per section (`session-workflow/issues/193`
    # 〈缺口 B〉).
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
    # PUSH last, because it is the newest actor and the ticket section above
    # are what a reader looks at first (`session-workflow/issues/79`).
    print('\n'.join(render_push(runs, now=now)))
    print('\n'.join(dispatchable_lines(tickets, runs)))
    print('\n'.join(trunk_lines(REPO, now=now)))
    print('\n'.join(decider_loop_lines(snap['decider_loop'])))
    # Cold start only (same as the two sections above, not gated behind
    # `--stats`/`--all`) -- `session-workflow/issues/214`〈Decision 3〉.
    print()
    print('\n'.join(rule_anchor_lines(REPO)))
    overridden = render_overridden_hits()
    if overridden:
        print('\n'.join(overridden))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
