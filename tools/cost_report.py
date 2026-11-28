#!/usr/bin/env python3
#: usage: ./.protocol/tools/cost_report.py [--days N] [--top N] [--json]
#: role: cli, lib
"""Read-only cost report over legs.tsv and ticket headers (issues/614).

Summarizes finished leg rows into six sections:
  1. windows (today since local midnight, last 24h, last N days or all history)
  2. daily trend
  3. breakdown by (agent, model) with codex cli-default resolved from model_usage
  4. breakdown by ticket class (Level, Red tickets, and stage)
  5. top N most expensive tickets
  6. anomalies (negative total_cost_usd rows without mutating raw totals, unpriced counts)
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
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import os
import statistics

import board_model  # noqa: E402
from protocol_roots import repo_root  # noqa: E402
import ticket_header  # noqa: E402


@dataclass(frozen=True)
class LegEntry:
    line: int
    dt: datetime
    ticket: str | None
    stage: str
    agent: str
    model: str
    cost: float | None
    wall: float | None


def _round_usd(val: float) -> float:
    return round(val, 6)


def resolve_model(model: str | None, model_usage: str | None) -> str:
    m = (model or '').strip()
    if not m or m == 'cli-default':
        usage = (model_usage or '').strip()
        if usage:
            first_entry = usage.split(',', 1)[0].strip()
            if ':' in first_entry:
                name = first_entry.split(':', 1)[0].strip()
                if name:
                    return name
    return m if m else '-'


def parse_cost(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s or s == '?':
        return None
    try:
        val = float(s)
    except ValueError:
        return None
    if val != val:
        return None
    return val


def parse_wall(raw: str | None) -> float | None:
    return parse_cost(raw)


def resolve_now(override: str | None = None) -> datetime:
    local_now = datetime.now().astimezone()
    raw = override if override is not None else os.environ.get('COST_REPORT_NOW')
    if not raw or not raw.strip():
        return local_now
    s = raw.strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_now.tzinfo)
    return dt


def parse_ts(raw: str, tz) -> datetime | None:
    s = raw.strip()
    if not s:
        return None
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def load_entries(path: Path, now: datetime) -> list[LegEntry]:
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    entries: list[LegEntry] = []
    for line_no, line in enumerate(lines, start=1):
        fields = line.split('\t')
        if len(fields) < 4 or fields[3].strip() != 'finished':
            continue
        dt = parse_ts(fields[0], now.tzinfo)
        if dt is None:
            continue
        kv = dict(field.split('=', 1) for field in fields[4:] if '=' in field)
        raw_ticket = (kv.get('ticket') or '').strip()
        if not raw_ticket or raw_ticket == '-':
            col2 = fields[1].strip()
            raw_ticket = col2 if col2 and col2 != '-' else ''
        ticket = raw_ticket or None
        stage = fields[2].strip() or '-'
        agent = (kv.get('agent') or '').strip() or '-'
        model = resolve_model(kv.get('model'), kv.get('model_usage'))
        cost = parse_cost(kv.get('total_cost_usd'))
        wall = parse_wall(kv.get('wall'))
        entries.append(LegEntry(
            line=line_no,
            dt=dt,
            ticket=ticket,
            stage=stage,
            agent=agent,
            model=model,
            cost=cost,
            wall=wall,
        ))
    return entries


def read_ticket_meta(repo: Path, ticket: str, cache: dict[str, tuple[str, bool]]) -> tuple[str, bool]:
    if ticket in cache:
        return cache[ticket]
    p = Path(ticket)
    full = p if p.is_absolute() else (repo / p)
    try:
        text = full.read_text(encoding='utf-8', errors='replace')
    except OSError:
        meta = ('L?', False)
    else:
        hdr = ticket_header.fields(text)
        level = (hdr.get('Level') or '').strip() or 'L?'
        is_red = bool((hdr.get('Red') or '').strip())
        meta = (level, is_red)
    cache[ticket] = meta
    return meta


def _window_summary(rows: list[LegEntry]) -> dict[str, object]:
    priced = [r.cost for r in rows if r.cost is not None]
    return {
        'runs': len(rows),
        'priced': len(priced),
        'unpriced': len(rows) - len(priced),
        'total_usd': _round_usd(sum(priced)),
    }


def build_report(
    entries: list[LegEntry],
    *,
    repo: Path,
    now: datetime,
    days: int = 7,
    top: int = 10,
) -> dict[str, object]:
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    last_24h_start = now - timedelta(hours=24)

    today_rows = [r for r in entries if r.dt >= today_start]
    last_24h_rows = [r for r in entries if r.dt >= last_24h_start]
    if days > 0:
        cutoff = now - timedelta(days=days)
        period_rows = [r for r in entries if r.dt >= cutoff]
    else:
        period_rows = list(entries)

    period_summary = _window_summary(period_rows)
    period_summary['days'] = days

    windows = {
        'today': _window_summary(today_rows),
        'last_24h': _window_summary(last_24h_rows),
        'period': period_summary,
    }

    # 2. daily
    daily_groups: dict[str, list[LegEntry]] = {}
    for r in period_rows:
        daily_groups.setdefault(r.dt.date().isoformat(), []).append(r)
    daily = []
    for day in sorted(daily_groups):
        rows = daily_groups[day]
        priced = [r.cost for r in rows if r.cost is not None]
        tickets = {r.ticket for r in rows if r.ticket is not None}
        agent_totals: dict[str, float] = {}
        for r in rows:
            agent_totals.setdefault(r.agent, 0.0)
            if r.cost is not None:
                agent_totals[r.agent] += r.cost
        daily.append({
            'date': day,
            'runs': len(rows),
            'priced': len(priced),
            'tickets': len(tickets),
            'total_usd': _round_usd(sum(priced)),
            'by_agent': {a: _round_usd(v) for a, v in sorted(agent_totals.items())},
        })

    # 3. by_model
    model_groups: dict[tuple[str, str], list[LegEntry]] = {}
    for r in period_rows:
        model_groups.setdefault((r.agent, r.model), []).append(r)
    by_model = []
    for (agent, model), rows in model_groups.items():
        costs = [r.cost for r in rows if r.cost is not None]
        walls = [r.wall for r in rows if r.wall is not None]
        total = _round_usd(sum(costs))
        by_model.append({
            'agent': agent,
            'model': model,
            'runs': len(rows),
            'priced': len(costs),
            'total_usd': total,
            'avg_usd': _round_usd(total / len(costs)) if costs else None,
            'median_usd': _round_usd(statistics.median(costs)) if costs else None,
            'median_wall_s': round(statistics.median(walls), 2) if walls else None,
        })
    by_model.sort(key=lambda item: (-item['total_usd'], item['agent'], item['model']))

    # 4. by_ticket_class & 5. top_tickets
    meta_cache: dict[str, tuple[str, bool]] = {}
    ticket_groups: dict[str, list[LegEntry]] = {}
    for r in period_rows:
        if r.ticket is not None:
            ticket_groups.setdefault(r.ticket, []).append(r)

    ticket_records = []
    for ticket, rows in ticket_groups.items():
        level, is_red = read_ticket_meta(repo, ticket, meta_cache)
        stage_costs: dict[str, float] = {}
        total_cost = 0.0
        for r in rows:
            if r.cost is not None:
                total_cost += r.cost
                stage_costs[r.stage] = stage_costs.get(r.stage, 0.0) + r.cost
            else:
                stage_costs.setdefault(r.stage, 0.0)
        ticket_records.append({
            'ticket': ticket,
            'level': level,
            'is_red': is_red,
            'runs': len(rows),
            'total_usd': _round_usd(total_cost),
            'by_stage': {s: _round_usd(v) for s, v in sorted(stage_costs.items())},
        })

    level_groups: dict[str, list[dict[str, object]]] = {}
    for rec in ticket_records:
        level_groups.setdefault(str(rec['level']), []).append(rec)
    by_level = {}
    for level in sorted(level_groups):
        recs = level_groups[level]
        costs = [float(rec['total_usd']) for rec in recs]
        runs_list = [int(rec['runs']) for rec in recs]
        total = _round_usd(sum(costs))
        by_level[level] = {
            'tickets': len(recs),
            'total_usd': total,
            'avg_usd': _round_usd(total / len(recs)),
            'median_usd': _round_usd(statistics.median(costs)),
            'avg_runs': round(sum(runs_list) / len(recs), 2),
        }

    red_recs = [rec for rec in ticket_records if rec['is_red']]
    red_total = _round_usd(sum(float(rec['total_usd']) for rec in red_recs))
    red_tickets = {
        'tickets': len(red_recs),
        'total_usd': red_total,
        'avg_usd': _round_usd(red_total / len(red_recs)) if red_recs else 0.0,
    }

    stage_groups: dict[str, list[LegEntry]] = {}
    for r in period_rows:
        stage_groups.setdefault(r.stage, []).append(r)
    period_total = float(period_summary['total_usd'])
    by_stage = {}
    for stage in sorted(stage_groups):
        rows = stage_groups[stage]
        stage_total = _round_usd(sum(r.cost for r in rows if r.cost is not None))
        share = round((stage_total / period_total) * 100.0, 2) if period_total != 0.0 else 0.0
        by_stage[stage] = {
            'runs': len(rows),
            'total_usd': stage_total,
            'share_pct': share,
        }

    ticket_records.sort(key=lambda rec: (-float(rec['total_usd']), str(rec['ticket'])))
    top_tickets = ticket_records[:top] if top > 0 else []

    # 6. anomalies
    negative_rows = []
    non_negative_total = 0.0
    unpriced_by_agent: dict[str, int] = {}
    for r in period_rows:
        if r.cost is None:
            unpriced_by_agent[r.agent] = unpriced_by_agent.get(r.agent, 0) + 1
        elif r.cost < 0:
            negative_rows.append({
                'line': r.line,
                'ticket': r.ticket or '-',
                'agent': r.agent,
                'total_cost_usd': r.cost,
            })
        else:
            non_negative_total += r.cost

    anomalies = {
        'negative_rows': negative_rows,
        'total_excluding_negative_usd': _round_usd(non_negative_total),
        'unpriced_by_agent': dict(sorted(unpriced_by_agent.items())),
    }

    return {
        'now': now.isoformat(),
        'days': days,
        'windows': windows,
        'daily': daily,
        'by_model': by_model,
        'by_ticket_class': {
            'by_level': by_level,
            'red_tickets': red_tickets,
            'by_stage': by_stage,
        },
        'top_tickets': top_tickets,
        'anomalies': anomalies,
    }


def _fmt_usd(val: float | None) -> str:
    if val is None:
        return '-'
    return f'${val:.4f}'


def format_text(report: dict[str, object]) -> str:
    lines: list[str] = []
    days = int(report['days'])
    period_label = '全部歷史' if days == 0 else f'近 {days} 天'
    lines.append(f'成本報表（基準時間：{report["now"]}，視窗：{period_label}）')
    lines.append('')

    # 1. windows
    lines.append('## 1. 期間總覽')
    win = report['windows']
    for label, key in (('今天', 'today'), ('近 24h', 'last_24h'), (period_label, 'period')):
        w = win[key]
        lines.append(
            f'  {label:<8} runs={w["runs"]}  priced={w["priced"]}  unpriced={w["unpriced"]}  total={_fmt_usd(w["total_usd"])}'
        )
    lines.append('')

    # 2. daily
    lines.append(f'## 2. 每日趨勢（{period_label}）')
    daily = report['daily']
    if not daily:
        lines.append('  （無資料）')
    else:
        for d in daily:
            agents = ', '.join(f'{a}={_fmt_usd(v)}' for a, v in d['by_agent'].items())
            lines.append(
                f'  {d["date"]}  runs={d["runs"]}  priced={d["priced"]}  tickets={d["tickets"]}  total={_fmt_usd(d["total_usd"])}  [{agents}]'
            )
    lines.append('')

    # 3. by_model
    lines.append(f'## 3. 依 Model／Agent 拆解（{period_label}）')
    by_model = report['by_model']
    if not by_model:
        lines.append('  （無資料）')
    else:
        for m in by_model:
            wall = f'{m["median_wall_s"]:.0f}s' if m['median_wall_s'] is not None else '-'
            lines.append(
                f'  {m["agent"]}/{m["model"]}  runs={m["runs"]}  priced={m["priced"]}  '
                f'total={_fmt_usd(m["total_usd"])}  avg={_fmt_usd(m["avg_usd"])}  '
                f'median={_fmt_usd(m["median_usd"])}  med_wall={wall}'
            )
    lines.append('')

    # 4. by_ticket_class
    lines.append(f'## 4. 依票類與階段拆解（{period_label}）')
    btc = report['by_ticket_class']
    by_level = btc['by_level']
    if not by_level:
        lines.append('  Level：（無資料）')
    else:
        for lvl, info in by_level.items():
            lines.append(
                f'  {lvl:<4} tickets={info["tickets"]}  total={_fmt_usd(info["total_usd"])}  '
                f'avg={_fmt_usd(info["avg_usd"])}  median={_fmt_usd(info["median_usd"])}  avg_runs={info["avg_runs"]}'
            )
    red = btc['red_tickets']
    lines.append(
        f'  修紅票（Red:）  tickets={red["tickets"]}  total={_fmt_usd(red["total_usd"])}  avg={_fmt_usd(red["avg_usd"])}'
    )
    by_stage = btc['by_stage']
    if by_stage:
        for stage, info in by_stage.items():
            lines.append(
                f'  stage={stage:<14} runs={info["runs"]}  total={_fmt_usd(info["total_usd"])}  share={info["share_pct"]:.2f}%'
            )
    lines.append('')

    # 5. top_tickets
    lines.append(f'## 5. 最貴票排行（{period_label}）')
    top = report['top_tickets']
    if not top:
        lines.append('  （無資料）')
    else:
        for i, t in enumerate(top, start=1):
            red_tag = ' [RED]' if t['is_red'] else ''
            stages = ', '.join(f'{s}={_fmt_usd(v)}' for s, v in t['by_stage'].items())
            lines.append(
                f'  {i:>2}. {t["ticket"]} ({t["level"]}{red_tag})  runs={t["runs"]}  total={_fmt_usd(t["total_usd"])}  [{stages}]'
            )
    lines.append('')

    # 6. anomalies
    lines.append('## 6. 資料異常揭露')
    anom = report['anomalies']
    neg = anom['negative_rows']
    lines.append(f'  負值列數：{len(neg)}（排除負值後總額：{_fmt_usd(anom["total_excluding_negative_usd"])}）')
    for row in neg:
        lines.append(
            f'    line {row["line"]}: ticket={row["ticket"]} agent={row["agent"]} total_cost_usd={row["total_cost_usd"]}'
        )
    unpriced = anom['unpriced_by_agent']
    if unpriced:
        summary = ', '.join(f'{a}={c}' for a, c in unpriced.items())
        lines.append(f'  未計費列數（依 agent）：{summary}')
    else:
        lines.append('  未計費列數：無')

    return '\n'.join(lines) + '\n'


def _non_negative_int(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f'invalid integer: {raw!r}') from exc
    if val < 0:
        raise argparse.ArgumentTypeError('must be >= 0')
    return val


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Read-only cost report over legs.tsv and ticket headers.',
    )
    parser.add_argument(
        '--days',
        type=_non_negative_int,
        default=7,
        help='Window in days (default: 7; 0 means all history).',
    )
    parser.add_argument(
        '--top',
        type=_non_negative_int,
        default=10,
        help='Number of top expensive tickets to show (default: 10).',
    )
    parser.add_argument(
        '--json',
        action='store_true',
        dest='as_json',
        help='Output JSON instead of formatted text.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    now = resolve_now()
    override_legs = os.environ.get('COST_REPORT_LEGS_TSV')
    legs_path = Path(override_legs) if override_legs else board_model.legs_tsv_path()
    repo = repo_root()
    entries = load_entries(legs_path, now)
    report = build_report(entries, repo=repo, now=now, days=args.days, top=args.top)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_text(report), end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
