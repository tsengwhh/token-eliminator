#!/usr/bin/env python3
#: role: cli
"""Per (agent, model, Level) scorecard of implement legs. Read-only; prints a table.

`session-workflow/issues/287`. One ticket = one sample, taken from its implement
leg (the last one with commits rebuilt from `Merge master (x) into push/<branch>` merges; else the last one). Columns: ticket
count, first-pass rate (`Bounces: 0` and last review verdict `pass`), tickets
whose commit turned trunk red, tickets that touched non-doc files outside their
`Touches:`, median cost, median wall. Groups under 5 tickets are marked.
A second table groups finished decider-turn/decider-close rows from legs.tsv by agent.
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
import os
import re
import statistics
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ticket_header  # noqa: E402
import repo_scope  # noqa: E402
import touches  # noqa: E402
from protocol_roots import repo_root  # noqa: E402

#: Same list as `needs_reverify.sh` (`tests/test_agent_scorecard.py` compares them).
DOC_EXEMPT_PATTERN = r'^(\.scratch/|docs/|CLAUDE\.md$|COACH\.md$|CONTEXT\.md$|FITTER\.md$|TRAINING_STATE\.md$)'
MIN_SAMPLES = 5


def git(repo: Path, *args: str) -> str | None:
    r = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def fields(line: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in line.split('\t')[4:]:
        if '=' in f:
            k, v = f.split('=', 1)
            out.setdefault(k, v)
    return out


def header(repo: Path, rel: str) -> dict[str, str] | None:
    try:
        text = (repo / rel).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    return ticket_header.fields(text)


@dataclass
class Row:
    agent: str
    model: str
    level: str
    tickets: int = 0
    first_pass: float = 0.0
    reds: int = 0
    out_of_scope: int = 0
    cost_median: float | None = None
    wall_median: float | None = None
    _firsts: list[bool] = field(default_factory=list, repr=False)
    _costs: list[float] = field(default_factory=list, repr=False)
    _walls: list[float] = field(default_factory=list, repr=False)


def _num(s: str | None) -> float | None:
    try:
        return float(s)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def red_culprits(repo: Path, red_history: Path) -> dict[str, list[str]]:
    """Full sha -> messages that record it: `red-history.tsv` column 2, plus every `trunk red at <sha>` commit message.

    The recording message is kept because legs integrated by plain fast-forward (before
    `integrate.sh` left merge commits) can only be tied to a ticket by its `issues/NN`.
    """
    try:
        cols = [ln.split('\t') for ln in red_history.read_text(encoding='utf-8').splitlines()]
    except OSError:
        cols = []
    candidates = [(c[1], '') for c in cols if len(c) > 1]
    for msg in (git(repo, 'log', '--all', '--format=%B%x1e') or '').split('\x1e'):
        candidates += [(sha, msg) for sha in re.findall(r'trunk red at ([0-9a-f]{7,40})\b', msg)]
    found: dict[str, list[str]] = {}
    for c, msg in candidates:
        full = (git(repo, 'rev-parse', '--verify', '-q', c + '^{commit}') or '').strip()
        if full:
            found.setdefault(full, []).append(msg)
    return found


MERGE_RE = re.compile(r'^Merge master \([0-9a-f]+\) into push/(\S+)$')


def run_commits(repo: Path) -> dict[str, set[str]]:
    """run id -> the commits that leg made, rebuilt from `Merge master (x) into push/<branch>` merges.

    The branch is deleted after integration and `legs.tsv` only has `finished` rows,
    so the merge commits `integrate.sh` leaves on master are the one surviving record.
    """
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


def build(repo: Path, legs: Path, red_history: Path) -> list[Row]:
    repo = Path(repo)
    try:
        lines = Path(legs).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        lines = []
    runs: dict[str, dict[str, dict]] = {}   # ticket -> run -> finished fields
    verdict: dict[str, str] = {}
    for line in lines:
        p = line.split('\t')
        if len(p) < 5:
            continue
        ticket, stage, event = p[1], p[2], p[3]
        f = fields(line)
        if stage == 'implement' and event == 'finished' and f.get('run'):
            runs.setdefault(ticket, {})[f['run']] = f
        elif stage == 'review' and event == 'finished' and 'verdict' in f:
            verdict[ticket] = f['verdict']
    culprits = red_culprits(repo, red_history)
    commits_of = run_commits(repo)
    groups: dict[tuple[str, str, str], Row] = {}
    for ticket, by_run in runs.items():
        head = header(repo, ticket)
        if head is None:
            continue
        fin, commits = _implement_run(by_run, commits_of)
        if fin is None:
            continue
        agent = fin.get('agent') or '?'
        model = fin.get('model') or '?'
        model = MODEL_ALIASES.get(model, model)
        level = head.get('Level') or 'L?'
        row = groups.setdefault((agent, model, level), Row(agent, model, level))
        row.tickets += 1
        bounces = head.get('Bounces', '0')
        row._firsts.append((int(bounces) if bounces.isdigit() else 0) == 0
                           and verdict.get(ticket) == 'pass')
        hit = bool(commits & set(culprits))
        m = re.search(r'/issues/(\d+)-', ticket)
        if m and not hit:
            feat = ticket.split('/')[1] if ticket.startswith('.scratch/') else ''
            pat = re.compile(rf'(?<![\w/-])(?:{re.escape(feat)}/)?issues/0*{int(m.group(1))}(?!\d)')
            hit = any(pat.search(git(repo, 'log', '-1', '--format=%B', c) or '') or any(pat.search(t) for t in texts)
                      for c, texts in culprits.items())
        row.reds += hit
        decl = touches.declared(repo, ticket)
        if commits and decl:
            names: set[str] = set()
            for c in commits:
                names.update((git(repo, 'show', '--name-only', '--format=', c) or '').split())
            code = [n for n in names if not re.match(DOC_EXEMPT_PATTERN, n)]
            row.out_of_scope += any(not any(touches.overlaps(n, d) for d in decl) for n in code)
        for lst, key in ((row._costs, 'total_cost_usd'), (row._walls, 'wall')):
            v = _num(fin.get(key))
            if v is not None:
                lst.append(v)
    rows = sorted(groups.values(), key=lambda r: (r.agent, r.model, r.level))
    for r in rows:
        r.first_pass = sum(r._firsts) / len(r._firsts) if r._firsts else 0.0
        r.cost_median = statistics.median(r._costs) if r._costs else None
        r.wall_median = statistics.median(r._walls) if r._walls else None
    return rows


def render(rows: list[Row]) -> str:
    head = ['agent', 'model', 'Level', '票數', '一次過', '弄紅trunk', '越界', '成本中位數', '牆鐘中位數']
    out = ['\t'.join(head)]
    for r in rows:
        cost = '—' if r.cost_median is None else f'${r.cost_median:.2f}'
        wall = '—' if r.wall_median is None else f'{r.wall_median:.0f}s'
        line = '\t'.join([r.agent, r.model, r.level, str(r.tickets), f'{r.first_pass:.0%}',
                          str(r.reds), str(r.out_of_scope), cost, wall])
        out.append(line + ('（樣本不足）' if r.tickets < MIN_SAMPLES else ''))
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


def build_decider(legs: Path) -> list[DeciderRow]:
    try:
        lines = Path(legs).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        lines = []
    groups: dict[str, DeciderRow] = {}
    for line in lines:
        p = line.split('\t')
        if len(p) < 4 or p[2] not in ('decider-turn', 'decider-close') or p[3] != 'finished':
            continue
        f = fields(line)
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default=str(repo_root()))
    ap.add_argument('--legs')
    ap.add_argument('--red-history')
    a = ap.parse_args()
    repo = Path(a.repo)
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state')
    scope = repo_scope.repo_scope_id(repo)
    legs = Path(a.legs or os.environ.get('CLAUDE_PUSH_LEGS_FILE')
                or state / f'claude-push-one-{scope}' / 'legs.tsv')
    red = Path(a.red_history or state / f'claude-trunk-verify-{scope}' / 'red-history.tsv')
    print(render(build(repo, legs, red)))
    print()
    print('裁決端（decider-turn／decider-close）')
    print(render_decider(build_decider(legs)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
