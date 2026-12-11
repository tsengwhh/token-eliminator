#!/usr/bin/env python3
#: role: cli
"""Per (agent, model, Level) scorecard of implement legs. Read-only; prints a table."""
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
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ticket_header  # noqa: E402
import legs_tsv  # noqa: E402
from board_model import displayed_model  # noqa: E402
import protocol_config  # noqa: E402
import repo_scope  # noqa: E402
import touches  # noqa: E402
from protocol_roots import repo_root  # noqa: E402

DOC_EXEMPT_PATTERN = protocol_config.exemption_regex(
    protocol_config.configured('document_exemptions', ('.scratch/', 'docs/', 'CLAUDE.md'))
)
TEST_PATTERN = r'(^tests/|(^|/)test_[^/]*\.py$|\.test\.[jt]sx?$)'
MIN_SAMPLES = 5


def _doc_exempt_pattern(repo: Path) -> str:
    cfg_path = repo / '.protocol.json'
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return DOC_EXEMPT_PATTERN
    if isinstance(data, dict):
        entries = data.get('document_exemptions')
        if isinstance(entries, list) and entries and all(isinstance(e, str) and e for e in entries):
            return protocol_config.exemption_regex(entries)
    return DOC_EXEMPT_PATTERN


def git(repo: Path, *args: str) -> str | None:
    r = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


SPEC_GAP_SECTIONS = ('前提查證', 'Decision', '驗收條件', '明確不要做的', 'header')
SPEC_GAP_RE = re.compile(r'^(?:[-*]\s+)?規格缺口：(.*)')


def spec_gaps(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        m = SPEC_GAP_RE.match(line)
        if not m:
            continue
        section, sep, _ = m.group(1).partition('｜')
        out.append(section if sep and section in SPEC_GAP_SECTIONS else '格式不符')
    return out


@dataclass(frozen=True)
class FirstPassFacts:
    bounces: int
    verdict: str | None
    spec_gaps: tuple[str, ...]
    red: bool = False


FIRST_PASS_RULES: tuple[tuple[str, Callable[[FirstPassFacts], bool]], ...] = (
    ('bounced', lambda f: f.bounces != 0),
    ('not-passed', lambda f: f.verdict != 'pass'),
    ('spec-gap', lambda f: bool(f.spec_gaps)),
    ('trunk-red', lambda f: f.red),
)


def first_pass_misses(facts: FirstPassFacts) -> list[str]:
    """Sole definition of right-first-pass via FIRST_PASS_RULES; extend FirstPassFacts and rules, not build()."""
    return [name for name, pred in FIRST_PASS_RULES if pred(facts)]


def _ticket_text(repo: Path, rel: str) -> str | None:
    try:
        return (repo / rel).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None


def header(repo: Path, rel: str) -> dict[str, str] | None:
    text = _ticket_text(repo, rel)
    return None if text is None else ticket_header.fields(text)


@dataclass
class Row:
    agent: str
    model: str
    level: str
    tickets: int = 0
    first_pass: float = 0.0
    right_first: float = 0.0
    reds: int = 0
    out_of_scope_code: int = 0
    out_of_scope_tests: int = 0
    cost_median: float | None = None
    wall_median: float | None = None
    _firsts: list[bool] = field(default_factory=list, repr=False)
    _rights: list[bool] = field(default_factory=list, repr=False)
    _costs: list[float] = field(default_factory=list, repr=False)
    _walls: list[float] = field(default_factory=list, repr=False)


def _num(s: str | None) -> float | None:
    try:
        return float(s)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def red_culprits(repo: Path, red_history: Path) -> dict[str, list[str]]:
    """Full sha -> messages that record it: `red-history.tsv` column 2, plus every `trunk red at <sha>` commit message."""
    try:
        cols = [ln.split('\t') for ln in red_history.read_text(encoding='utf-8').splitlines()]
    except OSError:
        cols = []
    candidates = [(c[1], '') for c in cols if len(c) > 1]
    for msg in (git(repo, 'log', '--all', '--format=%B%x1e') or '').split('\x1e'):
        candidates += [(sha, msg) for sha in re.findall(r'trunk red at ([0-9a-f]{7,40})\b', msg)]
    found: dict[str, list[str]] = {}
    resolved: dict[str, str] = {}
    for c, msg in candidates:
        if c not in resolved:
            resolved[c] = (git(repo, 'rev-parse', '--verify', '-q', c + '^{commit}') or '').strip()
        full = resolved[c]
        if full:
            found.setdefault(full, []).append(msg)
    return found


MERGE_RE = re.compile(r'^Merge master \([0-9a-f]+\) into push/(\S+)$')


def run_commits(repo: Path) -> dict[str, set[str]]:
    """run id -> the commits that leg made, rebuilt from `Merge master (x) into push/<branch>` merges."""
    out: dict[str, set[str]] = {}
    log = git(repo, 'log', '--all', '--merges', '--format=%H\t%P\t%s') or ''
    for line in log.splitlines():
        sha, parents, subject = (line.split('\t', 2) + ['', ''])[:3]
        m = MERGE_RE.match(subject)
        ps = parents.split()
        if not m or len(ps) != 2:
            continue
        mine = git(repo, 'rev-list', '--no-merges', ps[0], '--not', ps[1]) or ''
        out.setdefault(m.group(1).rsplit('/', 1)[-1], set()).update(mine.split())
    return out


def _implement_run(runs: dict[str, dict], commits_of: dict[str, set[str]]) -> tuple[dict | None, set[str]]:
    """The last run that has commits; else the last run."""
    chosen, commits = None, set()
    for rid, run in runs.items():
        shas = commits_of.get(rid, set())
        if shas or chosen is None or not commits:
            chosen, commits = run, shas
    return chosen, commits


MODEL_ALIASES = {'sonnet': 'claude-sonnet-5-5', 'opus': 'claude-opus-5-5', 'haiku': 'claude-haiku-5-5'}


@dataclass
class Ctx:
    """What the three ticket-based tables share: computed once per `main()`, from git."""
    commits_of: dict[str, set[str]]
    culprits: dict[str, list[str]]
    own_msgs: dict[str, str]
    show_names: dict[str, list[str]] = field(default_factory=dict)


def _own_messages(repo: Path, shas: list[str]) -> dict[str, str]:
    """Each sha's own commit message, read with one `git log --no-walk` instead of one call per sha."""
    out: dict[str, str] = {}
    if not shas:
        return out
    log = git(repo, 'log', '--no-walk=unsorted', '--format=%H%x1f%B%x1e', *shas) or ''
    for rec in log.split('\x1e'):
        sha, sep, msg = rec.lstrip('\n').partition('\x1f')
        if sep:
            out[sha] = msg
    return out


def _load(repo: Path, red_history: Path) -> Ctx:
    """Compute the shared git-derived inputs once. Looks `run_commits`/`red_culprits` up by module name at call time."""
    repo = Path(repo)
    commits_of = run_commits(repo)
    culprits = red_culprits(repo, red_history)
    return Ctx(commits_of, culprits, _own_messages(repo, sorted(culprits)))


def _ticket_red(repo: Path, ticket: str, commits: set[str], culprits: dict[str, list[str]],
                own_msgs: dict[str, str] | None = None) -> bool:
    hit = bool(commits & set(culprits))
    m = re.search(r'/issues/(\d+)-', ticket)
    if m and not hit:
        feat = ticket.split('/')[1] if ticket.startswith('.scratch/') else ''
        pat = re.compile(rf'(?<![\w/-])(?:{re.escape(feat)}/)?issues/0*{int(m.group(1))}(?!\d)')
        hit = any(pat.search((own_msgs[c] if own_msgs is not None and c in own_msgs
                              else git(repo, 'log', '-1', '--format=%B', c)) or '')
                  or any(pat.search(t) for t in texts)
                  for c, texts in culprits.items())
    return hit


def _window_rows(legs: Path, days: int, now: datetime | None):
    """Filter log rows before aggregation; preserve unparseable legacy rows at days=0."""
    if days < 0:
        raise ValueError('--days must be >= 0')
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    cutoff = now - timedelta(days=days)
    for leg in legs_tsv.rows(legs, first=True):
        if days > 0:
            try:
                ts = datetime.fromisoformat(leg.ts)
            except ValueError:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=now.tzinfo)
            if ts < cutoff:
                continue
        yield leg


def build(repo: Path, legs: Path, red_history: Path, *, days: int = 0, now: datetime | None = None,
          ctx: Ctx | None = None) -> list[Row]:
    repo = Path(repo)
    ctx = ctx or _load(repo, red_history)
    runs: dict[str, dict[str, dict]] = {}
    verdict: dict[str, str] = {}
    for leg in _window_rows(legs, days, now):
        ticket, stage, event = leg.run, leg.stage, leg.event
        f = leg.kv
        if stage == 'implement' and event == 'finished' and f.get('run'):
            runs.setdefault(ticket, {})[f['run']] = f
        elif stage == 'review' and event == 'finished' and 'verdict' in f:
            verdict[ticket] = f['verdict']
    culprits, commits_of = ctx.culprits, ctx.commits_of
    doc_exempt_pattern = _doc_exempt_pattern(repo)
    groups: dict[tuple[str, str, str], Row] = {}
    for ticket, by_run in runs.items():
        text = _ticket_text(repo, ticket)
        if text is None:
            continue
        head = ticket_header.fields(text)
        fin, commits = _implement_run(by_run, commits_of)
        if fin is None:
            continue
        agent = fin.get('agent') or '?'
        model = displayed_model(fin.get('model'), fin.get('model_actual'), fin.get('model_usage')) or '?'
        model = MODEL_ALIASES.get(model, model)
        level = head.get('Level') or 'L?'
        row = groups.setdefault((agent, model, level), Row(agent, model, level))
        row.tickets += 1
        bounces = head.get('Bounces', '0')
        bounces_int = int(bounces) if bounces.isdigit() else 0
        row._firsts.append(bounces_int == 0 and verdict.get(ticket) == 'pass')
        hit = _ticket_red(repo, ticket, commits, culprits, ctx.own_msgs)
        facts = FirstPassFacts(bounces=bounces_int, verdict=verdict.get(ticket), spec_gaps=tuple(spec_gaps(text)),
                               red=bool(hit))
        row._rights.append(not first_pass_misses(facts))
        row.reds += hit
        decl = touches.declared(repo, ticket)
        if commits and decl:
            names: set[str] = set()
            for c in commits:
                if c not in ctx.show_names:
                    ctx.show_names[c] = (git(repo, 'show', '--name-only', '--format=', c) or '').split()
                names.update(ctx.show_names[c])
            code = [n for n in names if not re.match(doc_exempt_pattern, n)]
            oos = [n for n in code if not any(touches.overlaps(n, d) for d in decl)]
            row.out_of_scope_code += any(not re.search(TEST_PATTERN, n) for n in oos)
            row.out_of_scope_tests += any(re.search(TEST_PATTERN, n) for n in oos)
        for lst, key in ((row._costs, 'total_cost_usd'), (row._walls, 'wall')):
            v = _num(fin.get(key))
            if v is not None:
                lst.append(v)
    rows = sorted(groups.values(), key=lambda r: (r.agent, r.model, r.level))
    for r in rows:
        r.first_pass = sum(r._firsts) / len(r._firsts) if r._firsts else 0.0
        r.right_first = sum(r._rights) / len(r._rights) if r._rights else 0.0
        r.cost_median = statistics.median(r._costs) if r._costs else None
        r.wall_median = statistics.median(r._walls) if r._walls else None
    return rows


def render(rows: list[Row]) -> str:
    head = ['agent', 'model', 'Level', '票數', '一次過', '一次做對', '弄紅trunk', '越界程式', '越界測試', '成本中位數', '牆鐘中位數']
    out = ['\t'.join(head)]
    for r in rows:
        cost = '—' if r.cost_median is None else f'${r.cost_median:.2f}'
        wall = '—' if r.wall_median is None else f'{r.wall_median:.0f}s'
        line = '\t'.join([r.agent, r.model, r.level, str(r.tickets), f'{r.first_pass:.0%}', f'{r.right_first:.0%}',
                          str(r.reds), str(r.out_of_scope_code), str(r.out_of_scope_tests), cost, wall])
        out.append(line + ('（樣本不足）' if r.tickets < MIN_SAMPLES else ''))
    return '\n'.join(out)


@dataclass
class ReviewRow:
    agent: str
    runs: int = 0
    passed: int = 0
    bounced: int = 0
    escalated: int = 0
    unknown: int = 0
    pass_tickets: int = 0
    leaked_red: int = 0
    wall_median: float | None = None
    cost_median: float | None = None


@dataclass
class CrossRow:
    impl_agent: str
    review_agent: str
    runs: int = 0
    passed: int = 0
    bounced: int = 0
    escalated: int = 0
    pass_tickets: int = 0
    leaked_red: int = 0


def _review_samples(repo: Path, legs: Path, red_history: Path, days: int, now: datetime | None,
                    ctx: Ctx | None = None):
    """Share ticket attribution and red detection across both review tables."""
    ctx = ctx or _load(repo, red_history)
    commits_of, culprits = ctx.commits_of, ctx.culprits
    runs: dict[str, dict[str, dict]] = {}
    reviews = []
    ticket_commits: dict[str, set[str]] = {}
    for i, leg in enumerate(_window_rows(legs, days, now)):
        if leg.event != 'finished':
            continue
        ticket_commits.setdefault(leg.run, set()).update(commits_of.get(leg.kv.get('run'), set()))
        if leg.stage == 'implement':
            runs.setdefault(leg.run, {})[leg.kv.get('run') or f'missing-{i}'] = leg.kv
        elif leg.stage == 'review':
            reviews.append(leg)
    context = {}
    for leg in reviews:
        ticket = leg.run
        if ticket not in context:
            by_run = runs.get(ticket, {})
            chosen, _ = _implement_run(by_run, commits_of)
            commits = ticket_commits.get(ticket, set())
            context[ticket] = ((chosen or {}).get('agent') or '?',
                               _ticket_red(repo, ticket, commits, culprits, ctx.own_msgs))
        impl_agent, red = context[ticket]
        yield leg, impl_agent, red


def _count_review(row: ReviewRow | CrossRow, verdict: str | None) -> None:
    row.runs += 1
    row.passed += verdict == 'pass'
    row.bounced += verdict == 'bounce'
    row.escalated += verdict == 'escalate'
    if isinstance(row, ReviewRow):
        row.unknown += verdict not in ('pass', 'bounce', 'escalate')


def build_review(repo: Path, legs: Path, red_history: Path, *, days: int = 0,
                 now: datetime | None = None, ctx: Ctx | None = None) -> list[ReviewRow]:
    groups: dict[str, ReviewRow] = {}
    passes: dict[str, set[str]] = {}
    leaked: dict[str, set[str]] = {}
    walls: dict[str, list[float]] = {}
    costs: dict[str, list[float]] = {}
    for leg, _, red in _review_samples(Path(repo), legs, red_history, days, now, ctx):
        f = leg.kv
        agent = f.get('agent') or '?'
        row = groups.setdefault(agent, ReviewRow(agent))
        _count_review(row, f.get('verdict'))
        if f.get('verdict') == 'pass':
            passes.setdefault(agent, set()).add(leg.run)
            if red:
                leaked.setdefault(agent, set()).add(leg.run)
        for values, key in ((walls, 'wall'), (costs, 'total_cost_usd')):
            value = _num(f.get(key))
            if value is not None:
                values.setdefault(agent, []).append(value)
    for agent, row in groups.items():
        row.pass_tickets = len(passes.get(agent, set()))
        row.leaked_red = len(leaked.get(agent, set()))
        row.wall_median = statistics.median(walls[agent]) if walls.get(agent) else None
        row.cost_median = statistics.median(costs[agent]) if costs.get(agent) else None
    return sorted(groups.values(), key=lambda r: r.agent)


def build_cross(repo: Path, legs: Path, red_history: Path, *, days: int = 0,
                now: datetime | None = None, ctx: Ctx | None = None) -> list[CrossRow]:
    groups: dict[tuple[str, str], CrossRow] = {}
    passes: dict[tuple[str, str], set[str]] = {}
    leaked: dict[tuple[str, str], set[str]] = {}
    for leg, impl_agent, red in _review_samples(Path(repo), legs, red_history, days, now, ctx):
        review_agent = leg.kv.get('agent') or '?'
        key = (impl_agent, review_agent)
        row = groups.setdefault(key, CrossRow(impl_agent, review_agent))
        _count_review(row, leg.kv.get('verdict'))
        if leg.kv.get('verdict') == 'pass':
            passes.setdefault(key, set()).add(leg.run)
            if red:
                leaked.setdefault(key, set()).add(leg.run)
    for key, row in groups.items():
        row.pass_tickets = len(passes.get(key, set()))
        row.leaked_red = len(leaked.get(key, set()))
    return sorted(groups.values(), key=lambda r: (r.impl_agent, r.review_agent))


def _leak_rate(row: ReviewRow | CrossRow) -> str:
    return f'{row.leaked_red / row.pass_tickets:.1%}' if row.pass_tickets else '—'


def render_review(rows: list[ReviewRow]) -> str:
    out = ['agent\t審核棒\tpass\tbounce\tescalate\tunknown\t放行票數\t漏網弄紅\t漏網率\t牆鐘中位數']
    for r in rows:
        wall = '—' if r.wall_median is None else f'{r.wall_median:.0f}s'
        out.append('\t'.join([r.agent, str(r.runs), str(r.passed), str(r.bounced), str(r.escalated),
                              str(r.unknown), str(r.pass_tickets), str(r.leaked_red), _leak_rate(r), wall]))
    return '\n'.join(out)


def render_cross(rows: list[CrossRow]) -> str:
    out = ['開發→審核\t審核棒\tpass\tbounce\tescalate\t放行票數\t漏網弄紅\t漏網率']
    for r in rows:
        out.append('\t'.join([f'{r.impl_agent}→{r.review_agent}', str(r.runs), str(r.passed),
                              str(r.bounced), str(r.escalated), str(r.pass_tickets),
                              str(r.leaked_red), _leak_rate(r)]))
    return '\n'.join(out)


@dataclass
class DeciderRow:
    agent: str
    turns: int = 0
    exit0: int = 0
    timeouts: int = 0
    handbacks: int = 0
    wall_median: float | None = None
    _walls: list[float] = field(default_factory=list, repr=False)


def build_decider(legs: Path, *, days: int = 0, now: datetime | None = None) -> list[DeciderRow]:
    groups: dict[str, DeciderRow] = {}
    for leg in _window_rows(legs, days, now):
        if leg.stage not in ('decider-turn', 'decider-close') or leg.event != 'finished':
            continue
        f = leg.kv
        agent = f.get('agent') or '?'
        row = groups.setdefault(agent, DeciderRow(agent))
        row.turns += 1
        row.exit0 += f.get('exit') == '0'
        row.timeouts += f.get('exit') == '124'
        row.handbacks += f.get('outcome') == 'ready-for-human'
        wall = _num(f.get('wall'))
        if wall is not None:
            row._walls.append(wall)
    rows = sorted(groups.values(), key=lambda r: r.agent)
    for row in rows:
        row.wall_median = statistics.median(row._walls) if row._walls else None
    return rows


def render_decider(rows: list[DeciderRow]) -> str:
    out = ['\t'.join(['agent', '次數', 'exit0', '逾時', '停給人', '牆鐘中位數'])]
    for r in rows:
        wall = '—' if r.wall_median is None else f'{r.wall_median:.0f}s'
        line = '\t'.join([r.agent, str(r.turns), str(r.exit0), str(r.timeouts), str(r.handbacks), wall])
        out.append(line + ('（樣本不足）' if r.turns < MIN_SAMPLES else ''))
    return '\n'.join(out)


def build_spec_gaps(repo: Path, legs: Path, red_history: Path, *, days: int = 0,
                    now: datetime | None = None, ctx: Ctx | None = None) -> list[tuple[str, int]]:
    repo = Path(repo)
    tickets: set[str] = set()
    for leg in _window_rows(legs, days, now):
        if leg.stage == 'implement' and leg.event == 'finished' and leg.kv.get('run'):
            tickets.add(leg.run)
    counts: dict[str, int] = {}
    for ticket in tickets:
        text = _ticket_text(repo, ticket)
        if text is None:
            continue
        for sec in set(spec_gaps(text)):
            counts[sec] = counts.get(sec, 0) + 1
    return [(sec, counts.get(sec, 0)) for sec in (*SPEC_GAP_SECTIONS, '格式不符')]


def render_spec_gaps(rows: list[tuple[str, int]]) -> str:
    out = ['章節\t票數']
    for sec, n in rows:
        out.append(f'{sec}\t{n}')
    return '\n'.join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default=str(repo_root()))
    ap.add_argument('--legs')
    ap.add_argument('--red-history')
    ap.add_argument('--days', type=int, default=0, help='look back N days; 0 = all history')
    a = ap.parse_args()
    if a.days < 0:
        ap.error('--days must be >= 0')
    now = datetime.now().astimezone()
    repo = Path(a.repo)
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state')
    scope = repo_scope.repo_scope_id(repo)
    legs = Path(a.legs) if a.legs else legs_tsv.legs_path(repo)
    red = Path(a.red_history or state / f'claude-trunk-verify-{scope}' / 'red-history.tsv')
    ctx = _load(repo, red)
    print(render(build(repo, legs, red, days=a.days, now=now, ctx=ctx)))
    print()
    print('審核端（review）')
    print(render_review(build_review(repo, legs, red, days=a.days, now=now, ctx=ctx)))
    print()
    print('開發 → 審核交叉表')
    print(render_cross(build_cross(repo, legs, red, days=a.days, now=now, ctx=ctx)))
    print()
    print('裁決端（decider-turn／decider-close）')
    print(render_decider(build_decider(legs, days=a.days, now=now)))
    print()
    print('規格缺口（按章節）')
    print(render_spec_gaps(build_spec_gaps(repo, legs, red, days=a.days, now=now, ctx=ctx)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
