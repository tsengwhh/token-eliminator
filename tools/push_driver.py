#!/usr/bin/env python3
#: role: cli, lib
"""Find PUSH tickets nobody is currently working, in either of two ways."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
import hashlib
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ticket_header  # noqa: E402
from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()
CORE = core_root()

import legs_tsv  # noqa: E402
import board_model  # noqa: E402
from run_state import push_records as read_push_records, in_flight_ticket_paths  # noqa: E402
import agent_pick  # noqa: E402
import codex_quota  # noqa: E402
import decider_select  # noqa: E402
import protocol_config  # noqa: E402
import services_registry  # noqa: E402
from quota_state import parse_resets_at  # noqa: E402,F401  (issues/246: one parser, shared)

QUEUE_STALL_SECONDS = protocol_config.configured('queue_stall_seconds', 1800)
QUEUE_STALL_COOLDOWN_SECONDS = protocol_config.configured('queue_stall_cooldown_seconds', 3600)


def _header(path: str) -> dict[str, str]:
    """Read the committed header, never the possibly dirty worktree."""
    try:
        text = subprocess.run(
            ['git', 'show', f'master:{path}'], cwd=REPO,
            capture_output=True, text=True, check=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return _parse_header(text)


def _parse_header(text: str) -> dict[str, str]:
    header = {key: value.lower() for key, value in ticket_header.fields(text).items()
              if key in {'Status', 'Owner', 'Stage', 'Bounces', 'Hits', 'Agent'}}
    model = ticket_header.field(text, 'Model')
    if model:
        header['Model'] = model
    after = board_model.header_value(text, 'After')
    if after:
        header['After'] = after
    return header


def _bounces(header: dict[str, str]) -> int:
    """`issues/147`'s counter, mirrored from `push_one.sh`'s `committed_bounces`:"""
    raw = header.get('Bounces', '')
    return int(raw) if raw.isdigit() else 0


def _hits(header: dict[str, str]) -> int:
    """`issues/168`〈Decision 二〉's counter -- same missing-or-non-numeric-
    folds-to-0 reading as `_bounces` above."""
    raw = header.get('Hits', '')
    return int(raw) if raw.isdigit() else 0


def candidates(*, header_reader=_header, push_runs=board_model.push_runs) -> list[board_model.PushRecord]:
    records = read_push_records(board_model.push_state_dir())
    runs = push_runs()
    in_flight = in_flight_ticket_paths(runs) if runs is not None else set()
    result = []
    for record in records.values():
        if record.ended_cleanly:
            continue
        if record.ticket in in_flight:
            continue
        header = header_reader(record.ticket)
        if header.get('Stage') != record.stage:
            continue
        if header.get('Owner') != 'push':
            continue
        result.append(record)
    return sorted(result, key=lambda item: (item.started_at or 0, item.ticket))


def render(records: list[board_model.PushRecord]) -> str:
    if not records:
        return ''
    return '\n'.join(
        f'{record.ticket} {record.stage} run={record.run_id or "—"}'
        for record in records
    )


def unclaimed(*, header_reader=_header, tickets=None,
              push_runs=board_model.push_runs) -> list[tuple[str, str]]:
    """`(ticket, stage)` pairs routed to `Owner: push` with no lock held."""
    if tickets is None:
        tickets = [t.relative_to(REPO).as_posix() for t in board_model.ISSUES]
    stale = {item.ticket for item in candidates(header_reader=header_reader)}
    runs = push_runs()
    in_flight = in_flight_ticket_paths(runs) if runs is not None else set()
    result = []
    for ticket in tickets:
        if ticket in stale or ticket in in_flight:
            continue
        header = header_reader(ticket)
        if header.get('Owner') != 'push':
            continue
        stage = header.get('Stage')
        if stage not in ticket_header.DISPATCHABLE_STAGES:
            continue
        result.append((ticket, stage))
    return sorted(result)


def render_unclaimed(items: list[tuple[str, str]]) -> str:
    if not items:
        return ''
    return '\n'.join(f'{ticket} {stage}' for ticket, stage in items)


def _driver_env(*, repo: Path, previous_branch: str = '') -> dict[str, str]:
    env = dict(__import__('os').environ)
    env['CLAUDE_PUSH_DRIVER_CHILD'] = '1'
    env['PROTOCOL_REPO_ROOT'] = str(repo)
    env.pop('CLAUDE_PUSH_CHAIN_LEG', None)
    env.pop('CLAUDE_PUSH_PREVIOUS_BRANCH', None)
    if previous_branch:
        env['CLAUDE_PUSH_PREVIOUS_BRANCH'] = previous_branch
    return env


FAST_FAIL_WALL_SECONDS = 60


def _leg_history(ticket: str, directory: Path | None = None) -> list[SimpleNamespace]:
    """Every implement leg of `ticket` in the `.record` files; `_push_records`
    keeps only the latest leg per ticket+stage, too little to see a streak."""
    directory = directory if directory is not None else board_model.push_state_dir()
    started: dict[str, SimpleNamespace] = {}
    finished: dict[str, dict[str, str]] = {}
    for path in directory.glob('*.record'):
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[1] != ticket or fields[2] != 'implement':
                continue
            attrs = dict(f.split('=', 1) for f in fields[4:] if '=' in f)
            run = attrs.get('run')
            if not run:
                continue
            if fields[3] == 'finished':
                finished[run] = attrs
            elif fields[3] == 'started':
                try:
                    at = datetime.fromisoformat(fields[0]).timestamp()
                except ValueError:
                    at = None
                started[run] = SimpleNamespace(run_id=run, ticket=ticket, stage='implement',
                                               agent=attrs.get('agent', 'claude'), started_at=at)
    legs = []
    for run, leg in started.items():
        done = finished.get(run, {})
        try:
            leg.wall = int(done['wall'])
        except (KeyError, ValueError):
            leg.wall = None
        leg.reason = done.get('reason')
        legs.append(leg)
    return legs


def fast_fail_agent(ticket: str, records, history=None) -> str | None:
    """`issues/660`: the agent whose latest `max_leg_hits` implement legs on this
    ticket all ended as 0-token `api_error` within seconds -- whatever agent it is."""
    by_run = {getattr(r, 'run_id', None) or id(r): r for r in
              (_leg_history(ticket) if history is None else history)}
    for record in records.values():
        by_run.setdefault(record.run_id or id(record), record)
    legs = sorted((r for r in by_run.values() if r.ticket == ticket and r.stage == 'implement'),
                  key=lambda r: r.started_at or 0, reverse=True)[:board_model.MAX_LEG_HITS]
    if not legs or len(legs) < board_model.MAX_LEG_HITS or not legs[0].agent:
        return None
    agent = legs[0].agent
    if all(r.agent == agent and r.reason == 'api_error' and r.wall is not None
           and r.wall <= FAST_FAIL_WALL_SECONDS for r in legs):
        return agent
    return None


def _agent_for(ticket: str, records: dict[str, board_model.PushRecord],
               header: dict[str, str], *, stage: str = 'implement',
               quotas: dict | None = None) -> str | None:
    """Prefer the ticket header, then its latest leg (or soft-exclude the
    implement agent for review), then weighted quota."""
    if header.get('Agent'):
        return header['Agent']
    matches = [record for record in records.values() if record.ticket == ticket]
    if stage == 'review':
        impl_matches = [record for record in matches if record.stage == 'implement']
        source = impl_matches or matches
        exclude: tuple[str, ...] = ()
        if source:
            latest = max(source, key=lambda record: record.started_at or 0)
            if latest.agent:
                exclude = (latest.agent,)
        agent, reasons = agent_pick.choose(
            stage='review', exclude=exclude,
            records=list(records.values()), quotas=quotas,
        )
        if agent is None:
            print(f"push_driver: {ticket} 沒有可用的 agent：{'；'.join(reasons)}")
        return agent
    failing = fast_fail_agent(ticket, records)
    if failing:
        agent, reasons = agent_pick.choose(exclude=(failing,), records=list(records.values()),
                                           quotas=quotas)
        if agent == failing:
            agent = None
            reasons = [*reasons, f'{failing}：連續 {board_model.MAX_LEG_HITS} 棒 0 token 速敗']
        if agent is None:
            print(f"push_driver: {ticket} 沒有可用的 agent：{'；'.join(reasons)}")
        else:
            print(f'push_driver: {ticket} {failing} 連續速敗，不再繼承 → 改派 {agent}')
        return agent
    if matches:
        latest = max(matches, key=lambda record: record.started_at or 0)
        if latest.agent:
            return latest.agent
    if records or quotas is not None:
        agent, reasons = agent_pick.choose(records=list(records.values()), quotas=quotas)
    else:
        agent, reasons = agent_pick.choose()
    if agent is None:
        print(f"push_driver: {ticket} 沒有可用的 agent：{'；'.join(reasons)}")
    return agent


def _usable_agent(repo: Path, rel: str, agent: str, records, quotas: dict,
                  paused=lambda agent: False, *, stage='implement', header_model='') -> tuple[str | None, str]:
    """`issues/379`: `agent` as chosen (header, inheritance or weights) unless"""
    import protocol_config
    from decider_select import quota_reason
    supported = agent_pick.PUSH_SUPPORTED
    min_quota = protocol_config.configured('decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT)
    fallback_name = (protocol_config.configured('agy_fallback_model', 'claude-sonnet-5-5-medium')
                     if stage == 'implement' and not header_model else '')
    why = None
    if paused(agent):
        why = '停派中'
    elif agent in supported and agent in quotas:
        why = quota_reason(agent, quotas[agent], min_quota, unknown_allowed=True)
        if agent == 'agy' and agent_pick.agy_fallback_model(
                quotas[agent], min_quota=min_quota, stage=stage,
                header_model=header_model, fallback_model=fallback_name):
            why = None
    if why is None:
        return agent, ''
    weights = protocol_config.configured('push_agent_weights', {'codex': 8, 'claude': 2})
    others = {name: weight for name, weight in weights.items()
              if name != agent and name in supported and name in quotas and not paused(name)}
    chosen, reasons = agent_pick.pick(list(records.values()), quotas, others, min_quota=min_quota,
                                       agy_fallback_model_name=fallback_name)
    if chosen is None:
        return None, '；'.join([f'{agent}：{why}', *reasons])
    print(f'push_driver: {rel} {agent} 不可用（{why}）→ 改派 {chosen}')
    return chosen, ''


def _set_header(text: str, updates: dict[str, str]) -> str:
    """Rewrite the value of named `Key: value` header lines, in place, leaving"""
    wanted = {key.lower(): value for key, value in updates.items()}
    remaining = dict(wanted)
    lines = text.split('\n')
    out = []
    in_header = True
    header_end = None
    for line in lines:
        if in_header:
            head, sep, rest = line.partition(':')
            key = head.strip()
            is_field = bool(line.strip()) and bool(sep) and bool(key) and ' ' not in key
            if not is_field:
                in_header = False
                header_end = len(out)
            else:
                lower = key.lower()
                if lower in remaining:
                    leading_ws = rest[:len(rest) - len(rest.lstrip(' '))]
                    line = f'{head}:{leading_ws}{remaining.pop(lower)}'
        out.append(line)
    if header_end is None:
        header_end = len(out)
    if remaining:
        insertion = [f'{key}: {value}' for key, value in updates.items()
                     if key.lower() in remaining]
        out[header_end:header_end] = insertion
    return '\n'.join(out)


_REARM_NOTE = """## 這張票為什麼停在這裡，以及怎麼放它走

`Hits:` 是這一票這一階段連續撞牆的次數，達到 `max_leg_hits` 之後
`push_driver` 就不再自動重派——`session-workflow/issues/166` 連撞三次、
$18.11 買到一個比第二棒更差的實作，這個閘門是那次的產物。

**過這個閘門有兩條路，而它們說的不是同一件事**（`issues/176`）：

    Hits: 0            這張票卡住的理由消失了（切小了、前置票落地了）——重新武裝。
    --override-hits    理由仍然成立，而我明知如此，只放這一次過（`push_one.sh` 的旗標）。

**先問哪一個是真的。** 兩條都寫在這裡是刻意的：只寫 `Hits: 0` 的話，
一個剛把票切小、正當需要硬派的人會去改那個數字——**而那是對狀態說謊**，
這張票確實撞到了上限。**指名旗標，`Hits: 0` 才保持誠實。**

**要重新武裝就把 header 上 `Hits:` 那一行的數字改成 `0`，不要把整行刪掉**：
沒有 `Hits:` 時判準會退回 `board.leg_hit_streak()`，
而那讀的是 append-only 的執行歷史，答案仍然是同一個數字。

在那之前先看上面那些 branch 那一行，但 `make verify-steps` 只回答一半的問題
（`session-workflow/issues/175`：一個只加程式、不加測試的 WIP commit 必然是綠的）：
**綠 = 這棵樹沒有讓既有測試變紅；它不代表這一棒的工作完成了。
紅 = 至少弄壞了一個既有測試，這一棒大概率是做到一半被砍的。**
併之前仍然要看 commit subject 與有沒有動到 `tests/`——這兩欄現在也印在每一行裡。
"""


def _branch_lines(repo: Path, commits: list['unmerged_work.UnmergedCommit']) -> list[str]:
    """`issues/168`〈leg 5〉: alongside the `git diff --stat` summary, run"""
    import unmerged_work
    lines = []
    for commit in unmerged_work.newest_per_branch(commits):
        stat = (unmerged_work.branch_stat_summary(repo, commit.branch)
                or '（無法讀取 diff --stat）')
        verify = unmerged_work.verify_result(repo, commit.sha)
        tip = unmerged_work.branch_tip(repo, commit.branch)
        subject = unmerged_work.commit_subject(repo, commit.sha) or '（無法讀取 commit subject）'
        touches_tests = unmerged_work.branch_touches_tests(repo, commit.branch)
        drift = ('' if not tip or tip.startswith(commit.sha[:7])
                 else f'\n  ⚠ 這不是 branch tip（tip 是 {tip[:7]}）——'
                      f'上面那個答案不涵蓋你會併的那棵樹')
        tests_field = f'改到 tests/：{"是" if touches_tests else "否"}'
        tests_note = ('' if touches_tests else
                      '\n  ⚠ 這棵樹可能只加了程式,沒加測試')
        lines.append(f'- `{commit.branch}` 最新非文件 commit {commit.sha[:7]}'
                     f'：{stat}\n'
                     f'  commit subject：{subject}\n'
                     f'  {tests_field}\n'
                     f'  {verify}{drift}{tests_note}')
    return lines


def _stranded_branches_note(ticket: str, *, repo: Path = REPO) -> str:
    """`session-workflow/issues/168`〈Decision〉's scripted half: every branch"""
    import unmerged_work
    all_commits = unmerged_work.unmerged_non_document_commits(repo)
    sections: list[str] = []
    commits = unmerged_work.commits_for_ticket(all_commits, ticket)
    if commits:
        lines = ['## 撞牆停派後擱淺的 branch（`push_driver` 機械寫入，未經人審）', '']
        lines += _branch_lines(repo, commits)
        sections.append('\n'.join(lines) + '\n')
    unattributed = unmerged_work.unattributed_commits(all_commits)
    if unattributed:
        branch_count = len({commit.branch for commit in unattributed})
        lines = [f'## 未能歸屬到任何票的擱淺 branch（{branch_count} 條，`branch_slug` 認不出'
                 '舊式命名，不猜——見 `issues/168`〈Decision 二〉③）', '']
        lines += _branch_lines(repo, unattributed)
        sections.append('\n'.join(lines) + '\n')
    if sections:
        sections.append(_REARM_NOTE)
    return '\n'.join(sections)


def _current_stage(text: str) -> str | None:
    """The ticket's own `Stage:` value, read straight off its text before any
    rewrite -- `_route_to_decider` needs to know what stage was hit *before*
    it overwrites `Stage:` to `close`, to compute `Hits:` for that stage."""
    for line in text.split('\n'):
        if not line.strip():
            break
        head, sep, value = line.partition(':')
        if not sep or ' ' in head.strip():
            break
        if head.strip() == 'Stage':
            return value.strip().lower()
    return None


def _route_to_decider(ticket: str, *, repo: Path = REPO) -> None:
    """`session-workflow/issues/168`〈Decision〉: a ticket that has hit"""
    path = repo / ticket
    text = path.read_text(encoding='utf-8')
    updates = {'Status': 'needs-triage', 'Owner': 'decider', 'Stage': 'close'}
    stage = _current_stage(text)
    if stage in ('implement', 'review'):
        updates['Hits'] = str(board_model.leg_hit_streak(ticket, stage))
    text = _set_header(text, updates)
    note = _stranded_branches_note(ticket, repo=repo)
    if note:
        text = text.rstrip('\n') + '\n\n' + note
    path.write_text(text, encoding='utf-8')
    subprocess.run(['git', '-C', str(repo), 'add', '--', ticket], check=True)
    staged_diff = subprocess.run(
        ['git', '-C', str(repo), 'diff', '--cached', '--quiet', '--', ticket])
    if staged_diff.returncode == 0:
        return
    if staged_diff.returncode != 1:
        staged_diff.check_returncode()
    subprocess.run(
        ['git', '-C', str(repo), 'commit', '-m',
         f'chore(session-workflow): route {ticket} to decider, hit max_leg_hits',
         '--', ticket],
        check=True,
    )


def _route_refusal_to_decider(ticket: str, code: int, *, repo: Path = REPO) -> None:
    """Make dispatch refusals visible to the decider without changing stage."""
    path = repo / ticket
    original = path.read_text(encoding='utf-8')
    text = _set_header(original, {'Status': 'needs-triage', 'Owner': 'decider'})
    if text == original:
        return
    reason = ('沒有「## 前提查證」那一節（.protocol/tools/premise_gate.py）' if code == 5
              else '--agent 與票頭 Agent: 不符')
    from datetime import datetime
    text = (text.rstrip('\n') + f'\n\n## 派工被拒（{datetime.now().astimezone().isoformat()}，'
            f'push_one exit {code}）\n\n{reason}\n')
    path.write_text(text, encoding='utf-8')
    subprocess.run(['git', '-C', str(repo), 'add', '--', ticket], check=True)
    staged_diff = subprocess.run(
        ['git', '-C', str(repo), 'diff', '--cached', '--quiet', '--', ticket])
    if staged_diff.returncode == 0:
        return
    if staged_diff.returncode != 1:
        staged_diff.check_returncode()
    subprocess.run(
        ['git', '-C', str(repo), 'commit', '-m',
         f'chore(session-workflow): route {ticket} to decider, push_one refused (exit {code})',
         '--', ticket], check=True)


def _leg_hit_limit_reached(ticket: str, stage: str, header: dict[str, str]) -> bool:
    """`issues/168`〈Decision 二〉①②: the judge reads the ticket's own"""
    if 'Hits' in header:
        return _hits(header) >= board_model.MAX_LEG_HITS
    return board_model.leg_hit_streak(ticket, stage) >= board_model.MAX_LEG_HITS


def _waiting_on_after(rel: str, header: dict[str, str], *, repo: Path = REPO,
                      tickets: list | None = None) -> str | None:
    after = header.get('After', '')
    if not after:
        return None
    if tickets is None:
        tickets = _scan_tickets(repo)
    return board_model.after_blocker(rel, tickets, after, repo=repo)


def _dispatchable_unclaimed(items: list[tuple[str, str]], header_reader,
                            route_ticket, *, repo: Path = REPO, tickets: list | None = None) -> list[tuple[str, str]]:
    """The filter `run_one` and `dispatch_ready` share (`issues/331`): skip a
    ticket waiting on `After:` or bounced twice, and route one at
    `MAX_LEG_HITS` to the decider."""
    dispatchable = []
    for item in items:
        ticket, stage = item
        header = header_reader(ticket)
        if _bounces(header) >= 2:
            continue
        if _leg_hit_limit_reached(ticket, stage, header):
            route_ticket(ticket)
            continue
        if _waiting_on_after(ticket, header, repo=repo, tickets=tickets):
            continue
        dispatchable.append(item)
    return dispatchable


def run_one(records: list[board_model.PushRecord],
            unclaimed_items: list[tuple[str, str]] | None = None,
            *, header_reader=_header,
            push_records=lambda: read_push_records(board_model.push_state_dir()),
            route_ticket=_route_to_decider) -> int:
    for record in records:
        header = header_reader(record.ticket)
        if _leg_hit_limit_reached(record.ticket, record.stage, header):
            route_ticket(record.ticket)
            return 0
        if _waiting_on_after(record.ticket, header):
            continue
        agent = _agent_for(record.ticket, {**push_records(), record.run_id: record},
                           header, stage=record.stage)
        if agent is None:
            continue
        command = [
            'bash', str(CORE / 'tools' / 'push_one.sh'),
            record.ticket, record.stage, '--agent', agent,
        ]
        env = _driver_env(repo=REPO, previous_branch=record.branch)
        completed = subprocess.run(command, cwd=REPO, env=env)
        return completed.returncode
    if not unclaimed_items:
        return 0
    dispatchable = _dispatchable_unclaimed(unclaimed_items, header_reader, route_ticket)
    if not dispatchable:
        return 0
    ticket, stage = dispatchable[0]
    records = push_records()
    agent = _agent_for(ticket, records, header_reader(ticket), stage=stage)
    if agent is None:
        return 0
    command = ['bash', str(CORE / 'tools' / 'push_one.sh'), ticket, stage, '--agent', agent]
    env = _driver_env(repo=REPO, previous_branch=_dead_leg_branch(REPO, ticket, records, stage=stage))
    completed = subprocess.run(command, cwd=REPO, env=env)
    return completed.returncode


def watcher_lock_path(repo: Path = REPO) -> Path:
    """The ONE lock path: `--watch` holds it, the stop gate's `--needs-watcher`
    asks it. Same repo-scope layout as `trunk_verify.sh`."""
    lock = services_registry.lock_path('push_driver', repo)
    assert lock is not None
    return lock


_STARTED_STAGE: dict[int, str] = {}
_STARTED_AT: dict[int, float] = {}


def _active_pause(repo: Path, now: float, agent: str | None = None) -> float | None:
    """The pause deadline that applies to `agent` if still in force (its own
    flag or the legacy every-agent one, whichever ends later); `agent=None`
    asks for the legacy flag alone. Expired flag files are removed."""
    deadlines = []
    for flag_agent in {None, agent}:
        until = board_model.read_paused_until(repo, agent=flag_agent)
        if until is None:
            continue
        if until > now:
            deadlines.append(until)
            continue
        try:
            board_model.paused_until_path(repo, agent=flag_agent).unlink()
        except OSError:
            pass
    return max(deadlines, default=None)


def _notify(repo: Path, message: str) -> None:
    try:
        subprocess.run(['bash', str(CORE / 'tools' / 'notify.sh'), message],
                       cwd=repo, timeout=30, check=False,
                       env={**os.environ, 'PROTOCOL_REPO_ROOT': str(repo)})
    except (OSError, subprocess.SubprocessError):
        pass


def _enter_pause(repo: Path, resets_at: str, *, until: float | None = None,
                 agent: str | None = None) -> None:
    now = time.time()
    if _active_pause(repo, now, agent) is not None:
        return
    if until is None:
        until = parse_resets_at(resets_at, now)
    flag = board_model.paused_until_path(repo, agent=agent)
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(str(until))
    clock = time.strftime('%H:%M', time.localtime(until))
    message = f'push_driver: {agent} 用量上限，停派到 {clock}' if agent else f'push_driver: 用量上限，停派到 {clock}'
    print(message)
    _notify(repo, message)


def _finished_row(rel: str, since: float) -> dict[str, str] | None:
    """Last `finished` row of `legs.tsv` for this ticket written since `since`."""
    from datetime import datetime
    for row in reversed(legs_tsv.rows(legs_tsv.legs_path(REPO))):
        if row.event != 'finished' or row.run != rel:
            continue
        try:
            if datetime.fromisoformat(row.ts).timestamp() < since - 2:
                return None
        except ValueError:
            return None
        return row.kv
    return None


UNCLAIMED_GRACE_SECONDS = 120


def _recently_finished(rel: str, now: float) -> bool:
    """`issues/331`: the ticket's last `finished` row is younger than the grace
    period, so a chained next leg may still be between `exec` and taking its
    lock."""
    row_time = _last_finished_time(rel)
    return row_time is not None and now - row_time < UNCLAIMED_GRACE_SECONDS


def _last_finished_time(rel: str) -> float | None:
    from datetime import datetime
    for row in reversed(legs_tsv.rows(legs_tsv.legs_path(REPO))):
        if row.event != 'finished' or row.run != rel:
            continue
        try:
            return datetime.fromisoformat(row.ts).timestamp()
        except ValueError:
            return None
    return None


def _scan_tickets(repo: Path) -> list[SimpleNamespace]:
    """Tickets in feature/number order, with just what the board's
    classification and the Owner filter need."""
    import check_queue
    from protocol_ref import ticket_paths, ticket_text, transport_branch
    branch = transport_branch(repo)
    out = []
    for rel in ticket_paths(repo, branch):
        text = ticket_text(repo, branch, rel)
        if text is None:
            continue
        status, owner = check_queue.ticket_header_text(text)
        out.append(SimpleNamespace(full_path=rel, status=status, owner=owner,
                                   text=text))
    return out


def needs_watcher(repo: Path = REPO) -> bool:
    """`issues/234`: True when an `Owner: push` + `ready-for-agent` ticket
    exists and nobody holds the dispatcher lock (the stop gate's question)."""
    if not any(t.status == 'ready-for-agent' and t.owner == 'push'
               for t in _scan_tickets(repo)):
        return False
    return not services_registry.lock_held(watcher_lock_path(repo))


def _agent(repo: Path, rel: str, text: str | None = None, *, records=None) -> str | None:
    if text is None:
        from protocol_ref import ticket_text, transport_branch
        text = ticket_text(repo, transport_branch(repo), rel)
    if records is None:
        records = read_push_records(board_model.push_state_dir())
    return _agent_for(rel, records, _parse_header((text or '').split('\n\n', 1)[0]))


_UNSET = object()


def _dead_leg_branch(repo: Path, rel: str,
                     push_records: dict[str, board_model.PushRecord],
                     stage: str = 'implement') -> str:
    """`issues/280`: a ready ticket whose last implement leg died before it"""
    records = [r for r in push_records.values() if r.ticket == rel and r.stage == stage]
    if not records:
        return ''
    branch = max(records, key=lambda r: r.started_at or 0.0).branch
    if not branch:
        return ''
    try:
        ahead = subprocess.run(
            ['git', '-C', str(repo), 'rev-list', '--count', f'master..{branch}'],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''
    return branch if ahead.isdigit() and int(ahead) > 0 else ''


SOFT_OVERLAP_CAP = 2


def _has_touches_overlap(mine: list[str], active_legs: list[list[str]], touches_mod) -> bool:
    return any(
        touches_mod.overlaps(a, b)
        for leg in active_legs
        for a in mine
        for b in leg
    )


def _within_overlap_cap(mine: list[str], active_legs: list[list[str]],
                        limit: int, touches_mod) -> bool:
    if limit <= 1:
        return not _has_touches_overlap(mine, active_legs, touches_mod)
    for a in mine:
        if sum(1 for leg in active_legs if any(touches_mod.overlaps(a, b) for b in leg)) >= limit:
            return False
    for leg in active_legs:
        for b in leg:
            if any(touches_mod.overlaps(a, b) for a in mine):
                if sum(1 for other in active_legs if any(touches_mod.overlaps(b, c) for c in other)) >= limit:
                    return False
    return True


def _dispatch_queue(rows, unclaimed_items, texts, *, allow_clash: bool = False) -> list[tuple[str, str]]:
    """Priority first, then review before implement, then ticket path (issues/394)."""
    allowed = {'ok', 'clash'} if allow_clash else {'ok'}
    items = [(row.ticket.full_path, 'implement') for row in rows
             if row.kind in allowed and row.ticket.owner == 'push'
             and getattr(row.ticket, 'status', 'ready-for-agent') == 'ready-for-agent']
    items.extend(unclaimed_items)
    return sorted(items, key=lambda item: (
        board_model.priority_rank(board_model.header_value(texts.get(item[0], ''), 'Priority')),
        0 if item[1] == 'review' else 1,
        item[0],
    ))


def dispatch_ready(*, repo: Path = REPO, runs=_UNSET, cap: int | None = None,
                   state: Path | None = None,
                   push_one: Path | None = None) -> list[tuple[str, subprocess.Popen]]:
    """One round: rescue candidates, then ready work and reviews by priority."""
    import protocol_config
    import touches
    runs = board_model.push_runs() if runs is _UNSET else runs
    tickets = _scan_tickets(repo)
    plan = board_model.dispatch_plan(
        tickets, runs, repo=repo, cap=cap, state=state,
        ticket_owners={ticket.full_path: ticket.owner for ticket in tickets},
        ticket_texts={ticket.full_path: ticket.text for ticket in tickets})
    if not plan.runs_known:
        print('push_driver: 在飛的棒讀不到，不派')
        return []
    if plan.red:
        print('push_driver: trunk 紅——只派 Red: 票')
    skipped: set[str] = set()

    def paused(agent: str) -> bool:
        until = _active_pause(repo, time.time(), agent)
        if until is not None and agent not in skipped:
            skipped.add(agent)
            print(f"push_driver: {agent} 用量上限，停派到 {time.strftime('%H:%M', time.localtime(until))}")
        return until is not None

    quotas: dict = {}

    def usable(rel: str, agent: str, stage: str) -> str | None:
        if not quotas:
            quotas.update(agent_pick.fetch_quotas(agent_pick.PUSH_SUPPORTED))
        chosen, why = _usable_agent(repo, rel, agent, push_records, quotas, paused,
                                   stage=stage, header_model=header_of(rel).get('Model', ''))
        if chosen is None:
            print(f'push_driver: {rel} 沒有可用的 agent：{why}')
        return chosen

    def add_fallback_model(command: list[str], rel: str, agent: str, stage: str) -> None:
        if agent != 'agy':
            return
        import protocol_config
        model = agent_pick.agy_fallback_model(
            quotas.get('agy'), stage=stage, header_model=header_of(rel).get('Model', ''),
            min_quota=protocol_config.configured(
                'decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT))
        if model:
            command.extend(['--model', model])
            print(f'push_driver: {rel} agy Gemini 額度不足 → 改用 --model {model}')

    script = push_one or CORE / 'tools' / 'push_one.sh'
    mode = protocol_config.touches_mode()
    started: list[tuple[str, subprocess.Popen]] = []
    push_records = read_push_records(board_model.push_state_dir())
    texts = {ticket.full_path: ticket.text for ticket in tickets}
    def header_of(rel: str) -> dict[str, str]:
        return _parse_header(texts.get(rel, ''))

    rescues = candidates(header_reader=header_of, push_runs=lambda: runs)
    rescue_tickets = {record.ticket for record in rescues}
    ready_rows = {row.ticket.full_path: row for row in plan.rows
                  if row.ticket.status == 'ready-for-agent'}
    busy = in_flight_ticket_paths(runs)
    active_legs: list[list[str]] = [touches.declared(repo, rel) for rel in sorted(busy)]
    for row in plan.rows:
        if row.kind == 'fastlane-active':
            active_legs.append(touches.declared(repo, row.ticket.full_path))

    def start_rescues() -> None:
        allowed_ready = {'ok', 'clash'} if mode == 'soft' else {'ok'}
        deferred_rescues = []

        def try_rescue(record, *, allow_overlap: bool) -> bool:
            rel, stage = record.ticket, record.stage
            header = header_of(rel)
            if _leg_hit_limit_reached(rel, stage, header):
                _route_to_decider(rel, repo=repo)
                return False
            if _waiting_on_after(rel, header, repo=repo, tickets=tickets):
                return False
            if plan.red and not board_model.header_value(texts.get(rel, ''), 'Red'):
                return False
            if rel in ready_rows and ready_rows[rel].kind not in allowed_ready:
                return False
            mine = touches.declared(repo, rel)
            if not mine:
                return False
            if not allow_overlap:
                if _has_touches_overlap(mine, active_legs, touches):
                    return True
            elif not _within_overlap_cap(mine, active_legs, SOFT_OVERLAP_CAP, touches):
                return False
            chosen = _agent_for(rel, push_records, header, stage=stage)
            agent = None if chosen is None else usable(rel, chosen, stage)
            if agent is None:
                return False
            command = ['bash', str(script), rel, stage, '--agent', agent]
            add_fallback_model(command, rel, agent, stage)
            if agent != chosen:
                command.append('--override-agent')
            previous_branch = ''
            if record.branch:
                try:
                    exists = subprocess.run(
                        ['git', '-C', str(repo), 'rev-parse', '--verify', '--quiet',
                         f'refs/heads/{record.branch}'],
                        capture_output=True, text=True, timeout=10,
                    ).returncode == 0
                except (OSError, subprocess.SubprocessError):
                    exists = False
                previous_branch = record.branch if exists else ''
            began = time.time()
            try:
                proc = subprocess.Popen(command, cwd=repo, env=_driver_env(repo=repo, previous_branch=previous_branch),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f'push_driver: {rel} 起不來：{exc}')
                return False
            _STARTED_STAGE[proc.pid] = stage
            _STARTED_AT[proc.pid] = began
            push_records[f'round-{proc.pid}-{len(started)}'] = board_model.PushRecord(
                started_at=began, run_id=f'round-{proc.pid}-{len(started)}',
                ticket=rel, stage=stage, agent=agent,
            )
            active_legs.append(mine)
            started.append((rel, proc))
            return False

        for record in rescues:
            if len(started) >= plan.slots:
                break
            if try_rescue(record, allow_overlap=False):
                deferred_rescues.append(record)
        if mode == 'soft':
            for record in deferred_rescues:
                if len(started) >= plan.slots:
                    break
                try_rescue(record, allow_overlap=True)

    start_rescues()
    items = [item for item in unclaimed(header_reader=header_of, tickets=sorted(texts),
                                        push_runs=lambda: runs)
             if header_of(item[0]).get('Status') == 'needs-review']
    reviews = _dispatchable_unclaimed(items, header_of, _route_to_decider, repo=repo, tickets=tickets)
    rows = [row for row in plan.rows if row.ticket.full_path not in rescue_tickets]
    now = time.time()

    def try_dispatch(rel: str, stage: str, *, allow_overlap: bool) -> bool:
        if stage != 'implement' and _recently_finished(rel, now):
            return False
        if plan.red and not board_model.header_value(texts.get(rel, ''), 'Red'):
            return False
        mine = touches.declared(repo, rel)
        if stage == 'implement' and not mine:
            return False
        if not allow_overlap:
            if _has_touches_overlap(mine, active_legs, touches):
                return True
        elif not _within_overlap_cap(mine, active_legs, SOFT_OVERLAP_CAP, touches):
            return False
        if stage == 'implement':
            agent = _agent(repo, rel, texts.get(rel, ''), records=push_records)
        else:
            if not quotas:
                quotas.update(agent_pick.fetch_quotas(agent_pick.PUSH_SUPPORTED))
            agent = _agent_for(rel, push_records, header_of(rel), stage=stage, quotas=quotas)
        chosen = agent
        agent = None if agent is None else usable(rel, agent, stage)
        if agent is None:
            return False
        command = ['bash', str(script), rel, stage, '--agent', agent]
        add_fallback_model(command, rel, agent, stage)
        if agent != chosen:
            command.append('--override-agent')
        began = time.time()
        try:
            proc = subprocess.Popen(command, cwd=repo, env=_driver_env(
                repo=repo, previous_branch=_dead_leg_branch(repo, rel, push_records, stage=stage)),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f'push_driver: {rel} 起不來：{exc}')
            return False
        _STARTED_STAGE[proc.pid] = stage
        _STARTED_AT[proc.pid] = began
        push_records[f'round-{proc.pid}-{len(started)}'] = board_model.PushRecord(
            started_at=began, run_id=f'round-{proc.pid}-{len(started)}',
            ticket=rel, stage=stage, agent=agent,
        )
        active_legs.append(mine)
        started.append((rel, proc))
        return False

    deferred: list[tuple[str, str]] = []
    for rel, stage in _dispatch_queue(rows, reviews, texts, allow_clash=(mode == 'soft')):
        if len(started) >= plan.slots:
            break
        if try_dispatch(rel, stage, allow_overlap=False):
            deferred.append((rel, stage))
    if mode == 'soft':
        for rel, stage in deferred:
            if len(started) >= plan.slots:
                break
            try_dispatch(rel, stage, allow_overlap=True)
    return started


def reap(children: list[tuple[str, subprocess.Popen]],
         repo: Path = REPO) -> list[tuple[str, subprocess.Popen]]:
    """`waitpid(WNOHANG)` via `poll()`: collect finished children (no zombies),
    print a non-zero `push_one.sh` exit summary, return the still-running ones."""
    alive = []
    for rel, proc in children:
        code = proc.poll()
        if code is None:
            alive.append((rel, proc))
        else:
            stage = _STARTED_STAGE.pop(proc.pid, '?')
            if code != 0:
                reasons = {
                    2: '同票同階段已有棒在跑',
                    3: '在飛棒已達併發上限',
                    4: '同階段連續撞牆達上限',
                    5: '缺少前提查證',
                    6: 'Touches 與在飛棒重疊',
                    12: 'agent 子行程失敗（原 exit 與保留碼撞號，見 legs.tsv）',
                }
                reason = reasons.get(code, '')
                print(f'push_driver: {rel} {stage} push_one.sh exit {code} {reason}'.rstrip())
            if code in {5, 9}:
                _route_refusal_to_decider(rel, code, repo=repo)
            row = _finished_row(rel, _STARTED_AT.pop(proc.pid, 0.0))
            if row and row.get('reason') == 'rate_limit':
                resets_at = row.get('resets_at', '')
                until = None
                agent = row.get('agent')
                if agent == 'codex' and not resets_at:
                    try:
                        quota = codex_quota.fetch_quota()
                        reset = max((quota[key]['resets_at']
                                     for key in ('five_hour', 'weekly')
                                     if quota[key]['used_percent'] >= 100
                                     and quota[key]['resets_at'] is not None), default=0)
                        if reset > time.time():
                            until = reset
                    except Exception:
                        until = None
                _enter_pause(repo, resets_at, until=until, agent=agent)
    return alive


def _stop_children(children: list[tuple[str, subprocess.Popen]]) -> None:
    for _rel, proc in children:
        if proc.poll() is None:
            proc.terminate()
    for _rel, proc in children:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _queue_stall_state(repo: Path) -> tuple[int, str]:
    """Return `(waiting_count, reason)` for ready `Owner: push` tickets."""
    try:
        tickets = _scan_tickets(repo)
    except Exception:
        return 0, ''
    waiting = [t for t in tickets if t.status == 'ready-for-agent' and t.owner == 'push']
    waiting_count = len(waiting)
    if waiting_count == 0:
        return 0, ''
    try:
        runs = board_model.push_runs()
        plan = board_model.dispatch_plan(
            tickets, runs, repo=repo,
            ticket_owners={t.full_path: t.owner for t in tickets},
            ticket_texts={t.full_path: t.text for t in tickets},
        )
    except Exception:
        return waiting_count, '無法派工'
    if not plan.runs_known:
        return waiting_count, '無法派工'
    if plan.red:
        return waiting_count, 'trunk 紅'
    ready_rows = [
        r for r in plan.rows
        if r.kind not in {'fastlane', 'fastlane-active'}
        and r.ticket.status == 'ready-for-agent'
        and r.ticket.owner == 'push'
    ]
    if any(r.kind == 'ok' for r in ready_rows):
        paused_map = board_model.read_paused_agents(repo, now=time.time())
        weights = protocol_config.configured('push_agent_weights', {'claude': 1, 'codex': 1, 'agy': 1})
        supported = tuple(weights) or agent_pick.PUSH_SUPPORTED
        if board_model.LEGACY_PAUSE_KEY in paused_map or all(a in paused_map for a in supported):
            return waiting_count, 'agent 暫停或額度不足'
        try:
            quotas = agent_pick.fetch_quotas(supported)
            chosen, _reasons = agent_pick.pick(
                [], quotas, weights, exclude=tuple(paused_map),
                min_quota=protocol_config.configured(
                    'decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT),
            )
            if chosen is None:
                return waiting_count, 'agent 暫停或額度不足'
        except Exception:
            pass
    blocker_labels = (
        ('after', 'After 阻塞'),
        ('clash', 'Touches 重疊'),
        ('undeclared', '缺 Touches'),
    )
    row_kinds = {r.kind for r in ready_rows}
    hits = [label for kind, label in blocker_labels if kind in row_kinds]
    if hits:
        return waiting_count, '、'.join(hits)
    return waiting_count, '無法派工'


def evaluate_queue_stall(
    *,
    now: float,
    last_progress_at: float,
    last_notified_at: float | None,
    has_in_flight: bool,
    waiting_count: int,
    reason: str,
    threshold: float,
    cooldown: float,
) -> tuple[float, float | None, str | None]:
    """Pure stall-notification evaluator bounded by `threshold` and `cooldown`."""
    if has_in_flight or waiting_count == 0:
        return now, last_notified_at, None
    if threshold <= 0:
        return last_progress_at, last_notified_at, None
    if now - last_progress_at < threshold:
        return last_progress_at, last_notified_at, None
    if last_notified_at is not None and now - last_notified_at < cooldown:
        return last_progress_at, last_notified_at, None
    minutes = int((now - last_progress_at) // 60)
    message = f'push_driver: queue 停滯 {minutes} 分鐘（{waiting_count} 張待派，原因：{reason}）'
    return last_progress_at, now, message


def watch(*, interval: int, duration: float, repo: Path = REPO) -> int:
    """`--watch`: one flock for the whole repo, bounded by `duration`."""
    import fcntl
    lock = watcher_lock_path(repo)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print('push_driver: 已經有一個 --watch 在跑')
            return 0
        children: list[tuple[str, subprocess.Popen]] = []

        def on_term(_sig, _frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, on_term)
        fingerprints = _source_fingerprints()
        deadline = time.monotonic() + duration
        last_progress_at = time.monotonic()
        last_sweep_at = last_progress_at
        sweep_interval = float(os.environ.get('SWEEP_INTERVAL', '3600'))
        last_notified_at: float | None = None
        try:
            while time.monotonic() < deadline:
                if time.monotonic() - last_sweep_at >= sweep_interval:
                    try:
                        swept = subprocess.run([str(CORE / 'tools' / 'internal' / 'sweep_worktrees.sh')],
                                               cwd=repo, capture_output=True, text=True, timeout=120)
                        if swept.returncode:
                            print(f'push_driver: sweep exit {swept.returncode}: {swept.stdout} {swept.stderr}', flush=True)
                    except (OSError, subprocess.SubprocessError) as exc:
                        print(f'push_driver: sweep 失敗：{exc}', flush=True)
                    last_sweep_at = time.monotonic()
                children = reap(children, repo)
                new_children = dispatch_ready(repo=repo)
                children.extend(new_children)
                now = time.monotonic()
                if new_children or children:
                    last_progress_at = now
                else:
                    waiting_count, stall_reason = _queue_stall_state(repo)
                    last_progress_at, last_notified_at, stall_message = evaluate_queue_stall(
                        now=now,
                        last_progress_at=last_progress_at,
                        last_notified_at=last_notified_at,
                        has_in_flight=False,
                        waiting_count=waiting_count,
                        reason=stall_reason,
                        threshold=QUEUE_STALL_SECONDS,
                        cooldown=QUEUE_STALL_COOLDOWN_SECONDS,
                    )
                    if stall_message:
                        print(stall_message, flush=True)
                        _notify(repo, stall_message)
                changed = _changed_sources(fingerprints)
                remaining = deadline - time.monotonic()
                if changed and not children and remaining > 0:
                    print(f'push_driver: 原始檔變了，重新載入（{", ".join(changed)}）', flush=True)
                    handle.close()
                    _reexec(remaining)
                time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
        finally:
            _stop_children(children)
    return 0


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
    parser = argparse.ArgumentParser()
    parser.add_argument('--list', action='store_true', help='print stale unrouted runs')
    parser.add_argument('--list-unclaimed', action='store_true',
                         help='print routed tickets nobody is dispatching')
    parser.add_argument('--check-after', metavar='TICKET', help='exit 1 if a committed After dependency has not landed')
    parser.add_argument('--fast-fail-agent', metavar='TICKET',
                        help='print the agent whose recent implement legs all fast-failed (issues/660)')
    parser.add_argument('--run-one', action='store_true', help='start at most one run')
    parser.add_argument('--dispatch-ready', action='store_true',
                       help='dispatch all ready-for-agent Owner:push tickets up to capacity')
    parser.add_argument('--needs-watcher', action='store_true',
                       help='exit 0 if a ready Owner:push ticket exists and no dispatcher holds the lock')
    parser.add_argument('--watch', action='store_true',
                       help='repeatedly dispatch ready tickets (default --for 28800 --interval 60)')
    parser.add_argument('--for', type=float, dest='watch_for', default=28800,
                       help='wall seconds to watch (default 28800)')
    parser.add_argument('--interval', type=int, default=60,
                       help='seconds between dispatch rounds (default 60)')
    args = parser.parse_args()

    if args.fast_fail_agent:
        records = read_push_records(board_model.push_state_dir())
        print(fast_fail_agent(args.fast_fail_agent, records) or '')
        return 0
    if args.check_after:
        waiting = _waiting_on_after(args.check_after, _header(args.check_after))
        if waiting:
            number = Path(waiting).name.split('-', 1)[0]
            print(f'push_driver: {args.check_after} 等 {number} 落地', file=sys.stderr)
            return 1
        return 0
    if args.needs_watcher:
        return 0 if needs_watcher() else 1
    if args.watch:
        return watch(interval=args.interval, duration=args.watch_for)
    if args.dispatch_ready:
        started = dispatch_ready()
        print(f'push_driver: 派了 {len(started)} 棒')
        return 0

    if args.list_unclaimed:
        output = render_unclaimed(unclaimed())
        if output:
            print(output)
        return 0
    records = candidates()
    if args.list or not args.run_one:
        output = render(records)
        if output:
            print(output)
        return 0
    return run_one(records, unclaimed())


if __name__ == '__main__':
    raise SystemExit(main())
