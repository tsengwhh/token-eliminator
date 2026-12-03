#!/usr/bin/env python3
#: usage: python3 ./.protocol/tools/lib/record_fastlane.py <票檔> [--now <ISO>]
#: role: lib, cli
"""Record one fast-lane leg, attributing main-session work by ticket content."""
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
import re
from datetime import datetime

import fastlane_session
import legs_tsv
import record_decider


def timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def take_path(repo: Path, number: str) -> Path:
    return legs_tsv.legs_path(repo).parent / 'fastlane-take' / number


def record_take(repo: Path, worktree: Path, number: str) -> None:
    session = fastlane_session.read(worktree)
    if not session:
        raise ValueError('找不到 Claude session')
    path = take_path(repo, number)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'{session}\t{datetime.now().astimezone().isoformat()}\n', encoding='utf-8')


def read_events(path: Path) -> list[dict]:
    events = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            item = json.loads(line)
            if isinstance(item, dict) and item.get('timestamp'):
                item['_time'] = timestamp(item['timestamp'])
                events.append(item)
        except (ValueError, TypeError):
            continue
    return events


def real_user(event: dict) -> bool:
    content = event.get('message', {}).get('content', [])
    return event.get('type') == 'user' and not (
        isinstance(content, list) and any(isinstance(b, dict) and b.get('type') == 'tool_result'
                                         for b in content))


def references(event: dict) -> set[str]:
    content = event.get('message', {}).get('content', [])
    inputs = [b.get('input') for b in content if isinstance(b, dict) and b.get('type') == 'tool_use'] if isinstance(content, list) else []
    return set(re.findall(r'(?:issues/|fix-|close-)(\d{3,})(?=-|\b)', json.dumps(inputs)))


def _has_tokens(usage: dict, creation: dict) -> bool:
    return any((
        usage.get('input_tokens'),
        usage.get('output_tokens'),
        usage.get('cache_read_input_tokens'),
        usage.get('cache_creation_input_tokens'),
        creation.get('ephemeral_5m_input_tokens'),
        creation.get('ephemeral_1h_input_tokens'),
    ))


def message_cost(message: dict) -> float | None:
    usage = message.get('usage') or {}
    creation = usage.get('cache_creation') or {}
    if message.get('model') == '<synthetic>' and not _has_tokens(usage, creation):
        return 0.0
    return record_decider.cost_usd(dict(
        model=message.get('model'), input_tokens=usage.get('input_tokens', 0) or 0,
        output_tokens=usage.get('output_tokens', 0) or 0,
        cache_read_input_tokens=usage.get('cache_read_input_tokens', 0) or 0,
        cache_write_5m=creation.get('ephemeral_5m_input_tokens',
            usage.get('cache_creation_input_tokens', 0) if not creation else 0) or 0,
        cache_write_1h=creation.get('ephemeral_1h_input_tokens', 0) or 0))


def union_seconds(intervals: list[tuple[datetime, datetime]]) -> float:
    total = 0.0
    end = None
    for start, stop in sorted(intervals):
        if end is None or start > end:
            total += (stop - start).total_seconds()
        elif stop > end:
            total += (stop - end).total_seconds()
        end = max(end, stop) if end else stop
    return total


def measure(path: Path, number: str, start: datetime, stop: datetime) -> dict:
    events = [e for e in read_events(path)
              if not e.get('isSidechain') and start <= e['_time'] <= stop]
    refs_by_id: dict[str, set[str]] = {}
    for event in events:
        if event.get('type') == 'assistant':
            ident = event.get('message', {}).get('id')
            if ident is not None:
                refs_by_id.setdefault(ident, set()).update(references(event))
    assigned: set[str] = set()
    seen = set()
    main = unattributed = 0.0
    main_known = unassigned_known = True
    intervals = []
    model = None
    for i, event in enumerate(events):
        if real_user(event):
            assigned = set()
        elif event.get('type') == 'assistant':
            message = event.get('message', {})
            explicit = refs_by_id.get(message.get('id'), references(event))
            assigned = explicit or assigned
            m = message.get('model')
            if m and m != '<synthetic>':
                model = m
            ident = message.get('id')
            if ident is None or ident not in seen:
                if ident is not None:
                    seen.add(ident)
                cost = message_cost(message)
                if number in assigned:
                    if cost is None:
                        main_known = False
                    else:
                        main += cost / len(assigned)
                elif not assigned:
                    if cost is None:
                        unassigned_known = False
                    else:
                        unattributed += cost
        if i + 1 < len(events) and not real_user(events[i + 1]) and number in assigned:
            intervals.append((event['_time'], events[i + 1]['_time']))
    sub_cost = 0.0
    sub_known = True
    subagents = 0
    for sub in sorted(path.with_suffix('').glob('subagents/agent-*.jsonl')):
        rows = read_events(sub)
        first_user = next((r for r in rows if r.get('type') == 'user'), {})
        if not rows or not re.search(r'issues/' + re.escape(number) + '-',
                                    json.dumps(first_user.get('message', {}).get('content', ''))):
            continue
        subagents += 1
        cost = record_decider.cost_usd(record_decider.sum_usage(sub))
        if cost is None:
            sub_known = False
        else:
            sub_cost += cost
        intervals.append((rows[0]['_time'], rows[-1]['_time']))
    return dict(model=model or 'unknown', main_cost_usd=round(main, 6) if main_known else '?',
                subagent_cost_usd=round(sub_cost, 6) if sub_known else '?',
                total_cost_usd=round(main + sub_cost, 6) if main_known and sub_known else '?',
                main_unattributed_cost_usd=round(unattributed, 6) if unassigned_known else '?',
                subagents=subagents, wall=round(union_seconds(intervals)))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ticket')
    parser.add_argument('--now', default=None)
    args = parser.parse_args(argv)
    try:
        match = re.search(r'(?:^|/)issues/(\d+)-', args.ticket)
        if not match:
            raise ValueError('票路徑必須包含 issues/<票號>-')
        number = match[1]
        repo = Path.cwd()
        take = take_path(repo, number)
        session, since = take.read_text(encoding='utf-8').strip().split('\t')
        now = timestamp(args.now) if args.now else datetime.now().astimezone()
        start = timestamp(since)
        if now < start:
            raise ValueError('終點早於領票起點')
        paths = list((Path.home() / '.claude/projects').glob(f'*/{session}.jsonl'))
        if len(paths) != 1:
            raise ValueError(f'找不到唯一 transcript：{session}')
        values = measure(paths[0], number, start, now)
        wall = values.pop('wall')
        line = '\t'.join([now.isoformat(), args.ticket, 'fastlane', 'finished',
            f'run=fastlane-{session}', 'exit=0', f'wall={wall}', 'verify_wait=0',
            'agent=claude', '', *(f'{k}={v}' for k, v in values.items())])
        legs = legs_tsv.legs_path(repo)
        legs.parent.mkdir(parents=True, exist_ok=True)
        with legs.open('a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except (OSError, ValueError, TypeError) as exc:
        print(f'record_fastlane.py: {exc}', file=sys.stderr)
        return 1
    print(line)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
