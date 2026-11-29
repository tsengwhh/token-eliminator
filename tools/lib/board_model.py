#!/usr/bin/env python3
#: role: lib
"""The board's data layer: everything that reads files, asks git, probes locks or"""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import os
import json
import re
import subprocess
from statistics import median
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ticket_header import block as _header_block, field as _header_value, status as _header_status  # noqa: E402

from push_state import push_state_dir as _push_state_dir  # noqa: E402
import repo_scope  # noqa: E402
import legs_tsv  # noqa: E402
import roster  # noqa: E402
import unmerged_work  # noqa: E402
try:
    from protocol_config import configured  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default
from check_queue import CLOSED, ISSUES, _header_field, ticket_owner, ticket_stage, ticket_status  # noqa: E402

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()

STATUS_LABELS = {
    'needs-triage': '退回待裁',
    'ready-for-agent': '開發中',
    'needs-review': '審核中',
    'needs-close': '待關票',
    'needs-info': '等資訊',
    'ready-for-human': '等使用者',
    'draft': '草稿',
    'resolved': '已結',
    'wontfix': '不做',
}

_NO_HEADER = '（無 Status:）'
_NO_OWNER = '（無 Owner:）'
_NO_STAGE = '（無 Stage:）'


def last_touched() -> dict[str, int]:
    """Commit time of the last commit touching each path under `.scratch/`."""
    try:
        out = subprocess.run(
            ['git', '-c', 'core.quotepath=off', 'log', '--format=%ct', '--name-only', '--', '.scratch'],
            cwd=REPO, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if out.returncode != 0:
        return {}
    seen: dict[str, int] = {}
    stamp: int | None = None
    for line in out.stdout.splitlines():
        if not line:
            continue
        if line.isdigit():
            stamp = int(line)
        elif stamp is not None:
            seen.setdefault(line, stamp)
    return seen


def age_text(stamp: int | None, *, now: float) -> str:
    if stamp is None:
        return '—'
    minutes = int((now - stamp) // 60)
    if minutes < 60:
        return f'{max(minutes, 0)} 分鐘'
    if minutes < 60 * 24:
        return f'{minutes // 60} 小時'
    return f'{minutes // (60 * 24)} 天'


class Ticket:
    def __init__(self, path: Path, ages: dict[str, int], now: float) -> None:
        self.path = path
        self.rel = path.relative_to(REPO / '.scratch').as_posix()
        self.full_path = path.relative_to(REPO).as_posix()
        self.status = ticket_status(path)
        self.owner = ticket_owner(path)
        self.stage = ticket_stage(path)
        self.agent = _header_field(path, 'Agent') or None
        self.age = age_text(ages.get(path.relative_to(REPO).as_posix()), now=now)
        self.title = self.read_title(path)

    @staticmethod
    def read_title(path: Path) -> str:
        """`issues/325`: the first `# ` line of a ticket without its marker or
        backticks; empty when the file has none or cannot be read. A method, not
        a module function, so `board.py` keeps re-exporting everything by `Ticket`."""
        try:
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.startswith('# '):
                    return line[2:].replace('`', '').strip()
        except OSError:
            pass
        return ''

    @property
    def closed(self) -> bool:
        return self.status in CLOSED

    @property
    def status_text(self) -> str:
        if self.status is None:
            return _NO_HEADER
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def owner_text(self) -> str:
        return self.owner or _NO_OWNER

    @property
    def stage_text(self) -> str:
        return self.stage or _NO_STAGE


MAX_LANDED_LEGS: int = configured('max_landed_legs', 6)
MAX_LEG_HITS: int = configured('max_leg_hits', 2)
MAX_TICKET_COST_USD: float = configured('max_ticket_cost_usd', 30.0)


def _dedupe_by_branch(commits: list['unmerged_work.UnmergedCommit']) -> dict[str, Path]:
    """One worktree path per branch, first commit wins -- `unmerged_non_document_
    commits` can return several commits on the same branch, and every caller
    here only wants to name the branch once."""
    by_branch: dict[str, Path] = {}
    for commit in commits:
        by_branch.setdefault(commit.branch, commit.worktree)
    return by_branch


def _board_now() -> float:
    """Allow deterministic display tests without making time another data source."""
    override = os.environ.get('BOARD_NOW')
    if override:
        try:
            return datetime.fromisoformat(override).timestamp()
        except ValueError:
            pass
    return time.time()


SEGMENTS: tuple[tuple[str, str, str | None], ...] = (
    ('Decision Wait Time', 'needs-triage', None),
    ('Implementation Time', 'ready-for-agent', 'needs-review'),
    ('Review Time', 'needs-review', 'needs-close'),
    ('Close Time', 'needs-close', 'resolved'),
)

LEAD_TIME = 'Ticket Lead Time'

PROTOCOL_FEATURES: tuple[str, ...] = configured('protocol_features', (
    'session-workflow',
    'push-lifecycle',
    'two-clients',
))

PRODUCT_FEATURES: tuple[str, ...] = configured('product_features', (
    'architecture',
    'frontend-ui',
    'p2-model-retirement',
    'plan-calendar-ui',
    'plan-detail-honesty',
    'planner-serves-prescription',
    'planner-two-modules',
    'readiness-signals',
    'training-system',
    'weekly-report-readonly',
))

_ISSUE_PATH = re.compile(r'^\.scratch/[^/]+/issues/[^/]+\.md$')


def _commits_touching_scratch() -> list[tuple[int, str, list[str]]]:
    """(commit time, sha, paths) oldest first, from **one** `git log`."""
    try:
        out = subprocess.run(
            ['git', '-c', 'core.quotepath=off', 'log', '--format=@%ct %H', '--name-only', '--reverse',
             '--', '.scratch'],
            cwd=REPO, capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    commits: list[tuple[int, str, list[str]]] = []
    for line in out.stdout.splitlines():
        if not line:
            continue
        if line.startswith('@'):
            stamp, _, sha = line[1:].partition(' ')
            commits.append((int(stamp), sha, []))
        elif commits:
            commits[-1][2].append(line)
    return commits


def _statuses_at(pairs: list[tuple[int, str, str]], *, repo: Path = REPO) -> list[str | None]:
    """The `Status:` value for each (time, sha, path), in **one** subprocess."""
    if not pairs:
        return []
    request = ''.join(f'{sha}:{path}\n' for _, sha, path in pairs).encode()
    try:
        out = subprocess.run(['git', 'cat-file', '--batch'], cwd=repo,
                             input=request, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return [None] * len(pairs)
    if out.returncode != 0:
        return [None] * len(pairs)

    data = out.stdout
    statuses: list[str | None] = []
    cursor = 0
    for _ in pairs:
        end = data.find(b'\n', cursor)
        if end < 0:
            break
        fields = data[cursor:end].split()
        if len(fields) < 3 or fields[1] != b'blob':
            statuses.append(None)
            cursor = end + 1
            continue
        size = int(fields[2])
        body = data[end + 1:end + 1 + size]
        cursor = end + 1 + size + 1
        first = body.split(b'\n', 1)[0].decode('utf-8', 'replace')
        statuses.append(first.split(':', 1)[1].strip().lower()
                        if first.lower().startswith('status:') else None)
    statuses += [None] * (len(pairs) - len(statuses))
    return statuses


def header_history() -> tuple[dict[str, list[tuple[int, str | None]]], int, int]:
    """Per ticket, its `Status:` at every commit that touched it, oldest first."""
    live = {path.relative_to(REPO).as_posix() for path in ISSUES}
    pairs: list[tuple[int, str, str]] = []
    gone: set[str] = set()
    for stamp, sha, paths in _commits_touching_scratch():
        for path in paths:
            if path in live:
                pairs.append((stamp, sha, path))
            elif _ISSUE_PATH.match(path):
                gone.add(path)

    history: dict[str, list[tuple[int, str | None]]] = {}
    for (stamp, _, path), status in zip(pairs, _statuses_at(pairs)):
        history.setdefault(path, []).append((stamp, status))
    return history, len(pairs), len(gone)


def displayed_model(model: str | None, model_actual: str | None, model_usage: str | None) -> str:
    """The model to show for a legs.tsv row (issues/652)."""
    shown = (model or '').strip()
    if shown and shown != 'cli-default':
        return shown
    actual = (model_actual or '').strip()
    if actual:
        return actual
    first = (model_usage or '').split(',', 1)[0].partition(':')[0].strip()
    return first or (model or '')


def ticket_replay(
    ticket_rel: str,
    *,
    repo: Path = REPO,
    legs_file: Path | None = None,
) -> dict:
    """Read-only chronological replay of one ticket's status transitions and legs."""
    repo_path = Path(repo)
    raw = ticket_rel.strip() if isinstance(ticket_rel, str) else ''
    scratch_rel = raw[len('.scratch/'):] if raw.startswith('.scratch/') else raw
    full_rel = f'.scratch/{scratch_rel}'
    scratch_root = (repo_path / '.scratch').resolve()
    resolved = (repo_path / full_rel).resolve()
    if (
        not scratch_rel
        or Path(raw).is_absolute()
        or '..' in Path(raw).parts
        or not resolved.is_relative_to(scratch_root)
        or resolved == scratch_root
    ):
        raise ValueError('invalid ticket path')

    events: list[dict] = []

    try:
        out = subprocess.run(
            ['git', 'log', '--reverse', '--format=%ct%x09%H%x09%s', '--', full_rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        out = None

    if out is not None and out.returncode == 0 and out.stdout:
        commits: list[tuple[int, str, str]] = []
        for line in out.stdout.splitlines():
            parts = line.split('\t', 2)
            if len(parts) < 3:
                continue
            try:
                stamp = int(parts[0])
            except ValueError:
                continue
            commits.append((stamp, parts[1], parts[2]))
        pairs = [(stamp, sha, full_rel) for stamp, sha, _ in commits]
        statuses = _statuses_at(pairs, repo=repo_path)
        last_status: str | None = None
        for (stamp, sha, subject), status in zip(commits, statuses):
            if status is None:
                continue
            if status == last_status:
                continue
            last_status = status
            events.append({
                'ts': datetime.fromtimestamp(stamp, tz=timezone.utc).astimezone().isoformat(timespec='seconds'),
                'epoch': stamp,
                'kind': 'status',
                'status': status,
                'sha': sha[:8],
                'subject': subject,
            })

    target_legs = legs_file if legs_file is not None else legs_tsv.legs_path(repo_path)
    for row in legs_tsv.rows(target_legs):
        if row.run not in (full_rel, scratch_rel):
            continue
        try:
            parsed_epoch = int(datetime.fromisoformat(row.ts).timestamp())
        except ValueError:
            parsed_epoch = 0
        events.append({
            'ts': row.ts,
            'epoch': parsed_epoch,
            'kind': 'leg',
            'event': row.event,
            'stage': row.stage,
            'agent': row.get('agent', '') or '',
            'model': displayed_model(row.get('model'), row.get('model_actual'), row.get('model_usage')),
            'wall': row.get('wall', '') or '',
            'exit': row.get('exit', '') or '',
            'reason': row.get('reason', '') or '',
        })

    events.sort(key=lambda e: (e['epoch'], e['kind'] != 'status'))
    return {'ticket': scratch_rel, 'events': events}


def segment_samples(
    history: dict[str, list[tuple[int, str | None]]],
) -> tuple[dict[str, list[int]], dict[str, int]]:
    """Gap lengths per named segment, plus a census of every other transition."""
    named: dict[str, list[int]] = {LEAD_TIME: []}
    named.update({label: [] for label, _, _ in SEGMENTS})
    unnamed: dict[str, int] = {}

    for entries in history.values():
        opened_at = entries[0][0]
        closed_at: int | None = None
        previous: tuple[int, str] | None = None
        for stamp, status in entries:
            if status is None:
                continue
            if previous is None:
                previous = (stamp, status)
            elif status != previous[1]:
                gap = stamp - previous[0]
                for label, source, target in SEGMENTS:
                    if previous[1] == source and target in (None, status):
                        named[label].append(gap)
                        break
                else:
                    key = f'{previous[1]} → {status}'
                    unnamed[key] = unnamed.get(key, 0) + 1
                previous = (stamp, status)
            if closed_at is None and status in CLOSED:
                closed_at = stamp
        if closed_at is not None:
            named[LEAD_TIME].append(closed_at - opened_at)
    return named, unnamed


@dataclass(frozen=True)
class PushCostSample:
    cost: float
    reason: str


@dataclass(frozen=True)
class ReviewVerdictSample:
    """One review leg's outcome, read from `legs.tsv`'s `stage=review` lines."""

    verdict: str


@dataclass(frozen=True)
class DeciderCostSample:
    """One decider-side turn, read from `legs.tsv`'s `stage=decide` lines."""

    cost: float


@dataclass(frozen=True)
class SeizeSample:
    """One `./tools/seize.sh` event, read from `legs.tsv`'s `stage=seize`"""

    ticket: str
    reason: str


def legs_tsv_path() -> Path:
    return legs_tsv.legs_path(REPO)


def decider_cost_samples() -> list[DeciderCostSample]:
    """Read decider-side costs from `legs.tsv`'s `stage=decide` lines only."""
    samples: list[DeciderCostSample] = []
    for row in legs_tsv.rows(legs_tsv_path(), first=True):
        if row.stage != 'decide' or row.event != 'finished':
            continue
        cost_field = row.get('total_cost_usd')
        if cost_field is None:
            continue
        try:
            cost = float(cost_field)
        except ValueError:
            continue
        samples.append(DeciderCostSample(cost=cost))
    return samples

PUSH_LEG_STAGES = ('implement', 'review', 'close', 'triage')


def push_legs_cost_samples() -> list[PushCostSample]:
    """PUSH-side costs read from `legs.tsv`, not `.record`."""
    samples: list[PushCostSample] = []
    for row in legs_tsv.rows(legs_tsv_path(), first=True):
        if row.stage not in PUSH_LEG_STAGES or row.event != 'finished':
            continue
        cost_field = row.get('total_cost_usd')
        if cost_field is None:
            continue
        try:
            cost = float(cost_field)
        except ValueError:
            continue
        reason_field = row.get('reason')
        samples.append(PushCostSample(cost=cost,
                                      reason=reason_field
                                      if reason_field is not None else 'unknown'))
    return samples


def verify_wait_pct(*, window: int = 20) -> tuple[float | None, int]:
    """`sum(verify_wait) / sum(wall)` across the last `window` finished PUSH"""
    samples: list[tuple[float, float]] = []
    for row in legs_tsv.rows(legs_tsv_path(), first=True):
        if row.stage not in PUSH_LEG_STAGES or row.event != 'finished':
            continue
        wall_field = row.get('wall')
        wait_field = row.get('verify_wait')
        if wall_field is None or wait_field is None:
            continue
        try:
            samples.append((float(wall_field), float(wait_field)))
        except ValueError:
            continue
    if window > 0:
        samples = samples[-window:]
    total_wall = sum(wall for wall, _ in samples)
    if total_wall <= 0:
        return None, len(samples)
    total_wait = sum(wait for _, wait in samples)
    return total_wait / total_wall * 100, len(samples)


def cap_saturation_pct(cap: int, *, now: float,
                        window_seconds: float = 3 * 3600) -> tuple[float | None, int]:
    """Fraction of the last `window_seconds` during which `cap` or more PUSH"""
    cutoff = now - window_seconds
    intervals: list[tuple[float, float]] = []
    for row in legs_tsv.rows(legs_tsv_path(), first=True):
        if row.stage not in PUSH_LEG_STAGES or row.event != 'finished':
            continue
        wall_field = row.get('wall')
        if wall_field is None:
            continue
        try:
            wall = float(wall_field)
            end = datetime.fromisoformat(row.ts).timestamp()
        except ValueError:
            continue
        if end < cutoff:
            continue
        start = end - wall
        intervals.append((max(start, cutoff), min(end, now)))
    if not intervals:
        return None, 0
    events = sorted((point, delta)
                     for start, end in intervals for point, delta in ((start, 1), (end, -1)))
    count = 0
    prev_t = cutoff
    saturated = 0.0
    for t, delta in events:
        if count >= cap:
            saturated += t - prev_t
        count += delta
        prev_t = t
    if count >= cap:
        saturated += now - prev_t
    total_span = now - cutoff
    if total_span <= 0:
        return None, len(intervals)
    return saturated / total_span * 100, len(intervals)


def review_verdict_samples() -> list[ReviewVerdictSample]:
    """Review-leg verdicts, read from `legs.tsv`'s `stage=review` lines."""
    samples: list[ReviewVerdictSample] = []
    for row in legs_tsv.rows(legs_tsv_path(), first=True):
        if row.stage != 'review' or row.event != 'finished':
            continue
        verdict_field = row.get('verdict')
        if verdict_field is None:
            continue
        samples.append(ReviewVerdictSample(verdict=verdict_field))
    return samples


def seize_samples() -> list[SeizeSample]:
    """Seize events, read from `legs.tsv`'s `stage=seize` lines"""
    samples: list[SeizeSample] = []
    for row in legs_tsv.rows(legs_tsv_path(), first=True):
        if row.stage != 'seize' or row.event != 'finished':
            continue
        reason_field = row.get('reason')
        if reason_field is None:
            continue
        samples.append(SeizeSample(ticket=row.run, reason=reason_field))
    return samples


def _legacy_ticket(reason: str) -> str:
    """issues/338: rows from before `ticket=` existed name their ticket only in the
    loop's event file, as a `票：<path>` line. Empty when the file or the line is gone."""
    if not reason:
        return ''
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    event = runtime / f'claude-decider-loop-{repo_scope.repo_scope_id(REPO)}' / 'events' / Path(reason).name
    try:
        lines = event.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return ''
    return next((line[len('票：'):].strip() for line in lines if line.startswith('票：')), '')


def decider_turn_samples(limit: int = 6) -> list[dict]:
    """Latest finished decider turns from the shared legs log (issues/317)."""
    samples = []
    for row in legs_tsv.rows(legs_tsv_path()):
        if row.stage not in ('decider-turn', 'decider-close') or row.event != 'finished':
            continue
        values = row.kv
        try:
            ticket = values.get('ticket') or _legacy_ticket(values.get('reason', ''))
            if not ticket:
                continue
            samples.append({'time': row.ts, 'agent': values['agent'],
                            'exit': int(values['exit']), 'wall': int(values.get('wall', 0)),
                            'event': Path(values.get('reason', '')).name,
                            'action': '關票' if row.stage == 'decider-close' or Path(values.get('reason', '')).name.startswith('close-') else '裁決',
                            'ticket': ticket,
                            'title': Ticket.read_title(REPO / ticket),
                            'outcome': values.get('outcome', '')})
        except (KeyError, ValueError):
            continue
    return sorted(samples, key=lambda sample: datetime.fromisoformat(sample['time']),
                  reverse=True)[:max(0, limit)]


def decider_in_flight(runtime: Path, repo: Path, now: float) -> list[dict]:
    """Decider turns and closes running now: `turns/*.running` markers whose flock is held (issues/461)."""
    directory = runtime / f'claude-decider-loop-{repo_scope.repo_scope_id(repo)}' / 'turns'
    try:
        markers = sorted(directory.glob('*.running'))
    except OSError:
        return []
    found = []
    for marker in markers:
        if not _lock_is_held(marker):
            continue
        try:
            fields = dict(f.split('=', 1) for f in marker.read_text(encoding='utf-8').rstrip('\n').split('\t') if '=' in f)
        except (OSError, ValueError):
            continue
        try:
            minutes = max(0, int((now - datetime.fromisoformat(fields['started']).timestamp()) // 60))
        except (KeyError, ValueError):
            minutes = None
        found.append({'ticket': fields.get('ticket', ''), 'agent': fields.get('agent', ''),
                      'action': fields.get('action', ''), 'minutes': minutes,
                      'model': fields.get('model', '')})
    return found


def decider_loop_facts(*, repo: Path = REPO, runtime: Path | None = None) -> dict:
    """Probe the loop's singleton lock, using the same runtime scope as the loop."""
    runtime = runtime or Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    lock = runtime / f'claude-decider-loop-{repo_scope.repo_scope_id(repo)}' / 'loop.lock'
    turns = decider_turn_samples()
    facts = {'running': _lock_is_held(lock), 'turns': turns,
             'in_flight': decider_in_flight(runtime, repo, time.time())}
    if not turns and os.environ.get('DECIDER_LOOP_AGENT'):
        facts['agent'] = os.environ['DECIDER_LOOP_AGENT']
    return facts


def _dispatch_agents(repo: Path, paths: list[str]) -> dict[str, str]:
    """Read Agent only in the ticket header, with the dispatcher's default."""
    agents = {}
    for rel in paths:
        agents[rel] = 'claude'
        try:
            lines = (repo / rel).read_text(encoding='utf-8').splitlines()
        except OSError:
            continue
        for line in lines[3:]:
            if not line.strip():
                break
            if line.startswith('Agent:'):
                agents[rel] = line[len('Agent:'):].strip() or 'claude'
                break
    return agents


def push_cost_samples() -> list[PushCostSample]:
    """Read authoritative costs from finished PUSH records only."""
    samples: list[PushCostSample] = []
    directory = push_state_dir()
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return samples
    for path in entries:
        if path.suffix != '.record':
            continue
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'finished':
                continue
            cost_field = next((field for field in fields if field.startswith('total_cost_usd=')), None)
            if not cost_field:
                continue
            try:
                cost = float(cost_field.split('=', 1)[1])
            except ValueError:
                continue
            reason_field = next((field for field in fields if field.startswith('reason=')), None)
            samples.append(PushCostSample(cost=cost,
                                          reason=reason_field.split('=', 1)[1]
                                          if reason_field else 'unknown'))
    return samples


def push_token_runs() -> int:
    """Count completed Codex runs whose usage is denominated in tokens."""
    count = 0
    directory = push_state_dir()
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return 0
    for path in entries:
        if path.suffix != '.record':
            continue
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        count += sum(
            1 for line in lines
            if len(line.split('\t')) >= 4
            and line.split('\t')[3] == 'finished'
            and 'agent=codex' in line
        )
    return count


_repo_scope_id = repo_scope.repo_scope_id


def push_state_dir() -> Path:
    return _push_state_dir(REPO)


@dataclass(frozen=True)
class PushRecord:
    """What a `.record`'s `started` line knows. Display material, not a verdict."""

    started_at: float | None
    run_id: str | None
    ticket: str
    stage: str
    agent: str = 'claude'
    ended_cleanly: bool = False
    model: str | None = None
    branch: str | None = None
    cost: float | None = None
    cost_unknown: bool = False
    wall: int | None = None
    reason: str | None = None
    terminal_reason: str | None = None
    session: str | None = None
    model_usage: str | None = None


@dataclass(frozen=True)
class PushRun:
    """A `push_one.sh` run, and whether anybody is still holding its lock."""

    ticket: str
    stage: str
    lock: Path
    holder_pid: int | None
    started_at: float | None
    run_id: str | None
    agent: str = ''
    record_found: bool = False
    ended_cleanly: bool = False
    model: str | None = None
    cost: float | None = None
    cost_unknown: bool = False
    wall: int | None = None
    reason: str | None = None
    terminal_reason: str | None = None

    progress: str | None = None

    @property
    def in_flight(self) -> bool:
        return self.holder_pid is not None

    @property
    def ending_unknown(self) -> bool:
        """Nobody holds the lock and the run never said how it ended."""
        return not self.in_flight and self.started_at is not None and not self.ended_cleanly


def _codex_progress(path: Path) -> str | None:
    """Read at most 64 KiB from a live leg, tolerating a partial final event."""
    try:
        with path.open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 65536))
            tail = stream.read(65536)
        lines = tail.splitlines()
        if not lines:
            return None
        event = json.loads(lines[-1])
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(event, dict):
        return None
    kind = event.get('type')
    item = event.get('item')
    if isinstance(item, dict):
        if kind in ('item.started', 'item.completed') and item.get('type') == 'command_execution':
            return '跑：' + str(item.get('command', ''))[:60]
        if item.get('type') == 'agent_message':
            return '說：' + str(item.get('text', ''))[:60]
    return kind if isinstance(kind, str) else None


def _no_commit_progress(directory: Path, run_id: str) -> str | None:
    marker = directory / (run_id.translate(str.maketrans('/.', '--')) + '.no-commit')
    try:
        baseline = float(marker.read_text())
    except (OSError, ValueError):
        return None
    minutes = max(0, int((time.time() - baseline) / 60))
    return f'⚠ {minutes} 分鐘沒 commit'


def push_runs() -> list[PushRun] | None:
    """Every `<ticket>-<stage>.lock` in the push state directory, with its holder."""
    directory = push_state_dir()
    runs: list[PushRun] = []
    if not directory.exists():
        return runs
    try:
        with os.scandir(directory) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return None
    locks = [directory / name for name in names if name.endswith('.lock')]
    records = _push_records(directory)
    slug_index = _lock_slug_index()
    holders_by_lock = roster._holders_of(locks)
    for lock in locks:
        slug = lock.name[: -len('.lock')]
        holders = holders_by_lock[lock]
        record = records.get(slug)
        if _lock_is_for_closed_ticket(slug, record, slug_index):
            continue
        runs.append(PushRun(
            ticket=record.ticket if record else slug,
            stage=record.stage if record else '?',
            lock=lock,
            holder_pid=holders[0] if holders else None,
            started_at=record.started_at if record else None,
            run_id=record.run_id if record else None,
            agent=record.agent if record else '',
            record_found=record is not None,
            ended_cleanly=record.ended_cleanly if record else False,
            model=model_display(record, holders_alive=bool(holders),
                                stream=directory / (record.run_id.translate(str.maketrans('/.', '--')) + '.jsonl')
                                if record.run_id else None) if record else None,
            progress=(_no_commit_progress(directory, record.run_id)
                      or (_codex_progress(directory / (record.run_id.translate(str.maketrans('/.', '--')) + '.jsonl'))
                          if record.agent == 'codex' else None)
                      if holders and record and record.run_id else None),
            cost=record.cost if record else None,
            cost_unknown=record.cost_unknown if record else False,
            wall=record.wall if record else None,
            reason=record.reason if record else None,
            terminal_reason=record.terminal_reason if record else None,
        ))
    return runs


def _ticket_lock_slug(path: Path, stage: str) -> str:
    """Match the spelling used by push_one.sh for a repository-relative ticket."""
    text, root = str(path), str(REPO)
    rel = text[len(root) + 1:] if text.startswith(root + '/') else path.relative_to(REPO).as_posix()
    return f'{rel}-{stage}'.replace('/', '-').replace('.', '-')


def _in_flight_ticket_paths(runs: list[PushRun]) -> set[str]:
    """Repo-relative paths of tickets a `PushRun` is currently holding the lock for."""
    paths: set[str] = set()
    for run in runs:
        if not run.in_flight:
            continue
        if run.record_found:
            paths.add(run.ticket)
            continue
        slug = run.lock.name[: -len('.lock')]
        for ticket in ISSUES:
            if any(_ticket_lock_slug(ticket, stage) == slug
                   for stage in unmerged_work._LEG_STAGES):
                paths.add(ticket.relative_to(REPO).as_posix())
                break
    return paths


def _latest_finished_run_by_ticket(runs: list[PushRun]) -> dict[str, PushRun]:
    """Each ticket's most recent leg that actually finished, keyed by ticket path."""
    latest: dict[str, PushRun] = {}
    for run in runs:
        if not run.record_found or not run.ended_cleanly:
            continue
        current = latest.get(run.ticket)
        if current is None or (run.started_at or 0) >= (current.started_at or 0):
            latest[run.ticket] = run
    return latest


@dataclass(frozen=True)
class LegOutcome:
    """Two independent facts about one leg, never merged into one number."""

    landed: bool
    hit_limit: bool


def classify_leg(*, ended_cleanly: bool, routed: bool, reason: str | None,
                 terminal_reason: str | None = None) -> LegOutcome:
    """`issues/152`〈Decision〉第 1 點的兩個界限，各自獨立算。"""
    landed = ended_cleanly and routed
    hit_limit = ((not ended_cleanly) or reason == 'budget_exhausted'
                 or terminal_reason in ('wall_clock', 'stalled'))
    return LegOutcome(landed=landed, hit_limit=hit_limit)


def leg_hit_streak(ticket: str, stage: str, *, directory: Path | None = None) -> int:
    """How many of this exact ticket+stage's most recent legs hit_limit"""
    directory = directory if directory is not None else push_state_dir()
    try:
        with os.scandir(directory) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return 0
    files = [directory / name for name in names if name.endswith('.record')]
    finished_runs: set[str] = set()
    finished_reason: dict[str, str | None] = {}
    finished_terminal: dict[str, str | None] = {}
    for path in files:
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'finished':
                continue
            run = next((f[4:] for f in fields if f.startswith('run=')), None)
            if not run:
                continue
            finished_runs.add(run)
            finished_terminal[run] = next(
                (f[len('terminal_reason='):] for f in fields if f.startswith('terminal_reason=')), None)
            finished_reason[run] = next(
                (f[len('reason='):] for f in fields if f.startswith('reason=')), None)
    legs: list[tuple[float, bool, str | None, str | None]] = []
    for path in files:
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'started':
                continue
            if fields[1] != ticket or fields[2] != stage:
                continue
            run_id = next((f[4:] for f in fields if f.startswith('run=')), None)
            try:
                stamp = datetime.fromisoformat(fields[0]).timestamp()
            except ValueError:
                stamp = 0.0
            legs.append((stamp, run_id in finished_runs, finished_reason.get(run_id or ''),
                         finished_terminal.get(run_id or '')))
    legs.sort(key=lambda item: item[0])
    streak = 0
    for _, ended_cleanly, reason, terminal_reason in reversed(legs):
        if not classify_leg(ended_cleanly=ended_cleanly, routed=False, reason=reason,
                            terminal_reason=terminal_reason).hit_limit:
            break
        streak += 1
    return streak


def _lock_slug_index() -> dict[str, list[Path]]:
    """`<ticket>-<stage>` lock slug -> tickets, built once per `push_runs()` call
    (`issues/326`: rebuilt per lock it was ~85k `relative_to` calls, 12 s)."""
    index: dict[str, list[Path]] = {}
    for ticket in ISSUES:
        for stage in unmerged_work._LEG_STAGES:
            index.setdefault(_ticket_lock_slug(ticket, stage), []).append(ticket)
    return index


def _lock_is_for_closed_ticket(slug: str, record: PushRecord | None,
                               index: dict[str, list[Path]] | None = None) -> bool:
    """Hide stale locks only when the associated ticket is demonstrably closed."""
    candidates: list[Path] = []
    if record:
        candidates.append(REPO / record.ticket)
        candidates.append(REPO / '.scratch' / record.ticket)
    if index is None:
        index = _lock_slug_index()
    candidates.extend(index.get(slug, []))
    for ticket in candidates:
        try:
            if ticket.exists() and ticket_status(ticket) in CLOSED:
                return True
        except OSError:
            continue
    return False


def _push_records(directory: Path) -> dict[str, PushRecord]:
    """`started` lines by ticket-and-stage slug: the age, the run id, the path."""
    found: dict[str, PushRecord] = {}
    try:
        with os.scandir(directory) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return found
    files = [directory / name for name in names if name.endswith('.record')]
    finished_runs: set[str] = set()
    finished_details: dict[str, dict[str, str | None]] = {}
    for path in files:
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'finished':
                continue
            run = next((f[4:] for f in fields if f.startswith('run=')), None)
            if not run:
                continue
            finished_runs.add(run)
            cost_field = next((f[len('total_cost_usd='):] for f in fields
                               if f.startswith('total_cost_usd=')), None)
            cost: float | None = None
            cost_unknown = False
            if cost_field == '?':
                cost_unknown = True
            elif cost_field is not None:
                try:
                    cost = float(cost_field)
                except ValueError:
                    cost = None
            wall_field = next((f[len('wall='):] for f in fields if f.startswith('wall=')), None)
            wall: int | None = None
            if wall_field is not None:
                try:
                    wall = int(wall_field)
                except ValueError:
                    wall = None
            reason_field = next((f[len('reason='):] for f in fields if f.startswith('reason=')), None)
            terminal_field = next((f[len('terminal_reason='):] for f in fields
                                   if f.startswith('terminal_reason=')), None)
            usage_field = next((f[len('model_usage='):] for f in fields
                                if f.startswith('model_usage=')), None)
            finished_details[run] = {
                'model_usage': usage_field,
                'cost': cost, 'cost_unknown': cost_unknown, 'wall': wall,
                'reason': reason_field, 'terminal_reason': terminal_field,
            }
    for path in files:
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'started':
                continue
            ticket, stage = fields[1], fields[2]
            slug = f'{ticket}-{stage}'.replace('/', '-').replace('.', '-')
            run_id = next((f[4:] for f in fields if f.startswith('run=')), None)
            agent = next((f[6:] for f in fields if f.startswith('agent=')), 'claude')
            model = next((f[6:] for f in fields if f.startswith('model=')), None)
            branch = next((f[len('branch='):] for f in fields if f.startswith('branch=')), None)
            session = next((f[len('session='):] for f in fields if f.startswith('session=')), None)
            try:
                stamp = datetime.fromisoformat(fields[0]).timestamp()
            except ValueError:
                stamp = None
            previous = found.get(slug)
            if previous is None or (stamp is not None and previous.started_at is not None
                                    and stamp >= previous.started_at) or previous.started_at is None:
                details = finished_details.get(run_id or '', {})
                found[slug] = PushRecord(started_at=stamp, run_id=run_id,
                                         ticket=ticket, stage=stage,
                                         agent=agent or 'claude',
                                         ended_cleanly=run_id in finished_runs,
                                         model=model,
                                         branch=branch,
                                         session=session or None,
                                         model_usage=details.get('model_usage') or None,
                                         cost=details.get('cost'),
                                         cost_unknown=bool(details.get('cost_unknown')),
                                         wall=details.get('wall'),
                                         reason=details.get('reason'),
                                         terminal_reason=details.get('terminal_reason'))
    return found


TRANSCRIPT_TAIL_BYTES = 256 * 1024


def _short_model(name: str) -> str:
    return name[len('claude-'):] if name.startswith('claude-') else name


def format_model_usage(usage: str) -> str | None:
    """`opus-5-5 +haiku-5-5 3%` from `claude-opus-5-5:0.97,claude-haiku-5-5:0.03`."""
    pairs: list[tuple[str, float | None]] = []
    for item in usage.split(','):
        name, _, cost = item.rpartition(':')
        if not name:
            continue
        try:
            pairs.append((name, float(cost)))
        except ValueError:
            pairs.append((name, None))
    if not pairs:
        return None
    pairs.sort(key=lambda pair: -(pair[1] if pair[1] is not None else -1.0))
    total = sum(cost for _, cost in pairs if cost is not None)
    parts = [_short_model(pairs[0][0])]
    for name, cost in pairs[1:]:
        if cost is None or total <= 0:
            share = '?'
        else:
            pct = round(cost / total * 100)
            share = '<1%' if cost > 0 and pct < 1 else f'{pct}%'
        parts.append(f'+{_short_model(name)} {share}')
    return ' '.join(parts)


def _last_assistant_model(path: Path) -> str | None:
    """The `message.model` of the last assistant turn in one transcript file."""
    try:
        with path.open('rb') as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - TRANSCRIPT_TAIL_BYTES))
            tail = handle.read().decode('utf-8', errors='replace')
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get('type') == 'assistant':
            message = entry.get('message')
            model = message.get('model') if isinstance(message, dict) else None
            if isinstance(model, str) and model and not model.startswith('<'):
                return _short_model(model)
    return None


def _projects_dir() -> Path:
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects'


def transcript_model(session: str) -> str | None:
    """The model of the last assistant turn in a session's transcript."""
    if not re.fullmatch(r'[0-9A-Za-z-]+', session):
        return None
    path = next(iter(sorted(_projects_dir().glob(f'*/{session}.jsonl'))), None)
    return _last_assistant_model(path) if path is not None else None


def fastlane_model(worktree: Path) -> str | None:
    """`issues/563`: the model working a fast-lane ticket, or None when unknown."""
    import fastlane_session
    import list_claude_sessions
    session = fastlane_session.read(worktree)
    if session is None or not re.fullmatch(r'[0-9A-Za-z-]+', session):
        return None
    if not any(row['session_id'] == session and row['alive'] for row in list_claude_sessions.sessions()):
        return None
    main = transcript_model(session)
    if main is None:
        return None
    marker = fastlane_session.session_file(worktree)
    try:
        since = marker.stat().st_mtime if marker else None
    except OSError:
        since = None
    newest: tuple[float, Path] | None = None
    if since is not None:
        for path in _projects_dir().glob(f'*/{session}/subagents/agent-*.jsonl'):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime >= since and (newest is None or mtime > newest[0]):
                newest = (mtime, path)
    sub = _last_assistant_model(newest[1]) if newest else None
    return f'{main} + {sub} subagent' if sub else main


def model_display(record: 'PushRecord', holders_alive: bool, *, stream: Path | None = None) -> str | None:
    """The one model string both `board.py` and `board_serve` show for a run."""
    if record.model_usage:
        shown = format_model_usage(record.model_usage)
        if shown:
            return shown
    if record.agent == 'codex' and stream is not None:
        from codex_session import thread_id, rollout_model
        session = thread_id(stream)
        shown = rollout_model(session) if session else None
        if shown:
            return shown
    if holders_alive and record.session:
        shown = transcript_model(record.session)
        if shown:
            return shown
    return record.model


def _lock_is_held(lock: Path) -> bool:
    """Asks the lock, not `ps` (`session-workflow/issues/29`): a process list
    matches the very command that is asking."""
    import fcntl
    try:
        with open(lock, 'a') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(handle, fcntl.LOCK_UN)
            return False
    except OSError:
        return False


def _max_concurrent() -> int:
    """Same source order as `push_one.sh`: env, then `.protocol.json`, then 3."""
    raw = os.environ.get('CLAUDE_PUSH_MAX_CONCURRENT') or configured('max_concurrent', 3)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 3


@dataclass(frozen=True)
class DispatchRow:
    """One `ready-for-agent` ticket's classification. `kind` is `ok`,"""
    ticket: object
    kind: str
    blocker: tuple[str, str, str] | None = None


@dataclass(frozen=True)
class DispatchPlan:
    """The structured answer behind `dispatchable_lines`; `push_driver.py
    --dispatch-ready` consumes this same object so the 可派 criteria live in
    exactly one place (`session-workflow/issues/233`, `234`)."""
    runs_known: bool
    cap: int = 0
    slots: int = 0
    red: bool = False
    rows: tuple[DispatchRow, ...] = ()


_LANDED = ('needs-review', 'needs-close', 'resolved')


def header_value(text: str, key: str) -> str:
    """Raw `Key: value` from the ticket header block (line 4 on, to the first
    blank line -- the same rule as `touches.declared`); '' when absent."""
    return _header_value('\n'.join(_header_block(text)[3:]), key) or ''


def priority_rank(value: str) -> int:
    """`issues/380`: 高/high 0, 中/med 1, 低/low 2; anything else counts as 中."""
    head = value.lstrip().lstrip('*').lstrip().lower()
    if head.startswith(('高', 'high')):
        return 0
    if head.startswith('低') or head.startswith('low'):
        return 2
    return 1


def after_numbers(value: str) -> list[str]:
    return [n.strip() for n in value.split(',') if n.strip()]


_PARKED_AFTER_REVIEW = ('needs-triage', 'ready-for-human', 'needs-info')


def _merged_after_review(other, *, repo: Path | None = None) -> bool:
    """`issues/513`: a ticket parked for a ruling after it was implemented, whose
    changes are all on master, counts as landed for `After:`."""
    if other.status not in _PARKED_AFTER_REVIEW:
        return False
    repo = REPO if repo is None else repo
    from protocol_ref import ticket_text
    text = ticket_text(repo, 'master', other.full_path)
    if text is None or _header_status(text) not in _PARKED_AFTER_REVIEW:
        return False
    if _header_value(text, 'Stage') not in ('review', 'close', 'parked'):
        return False
    if not re.search(r'^## Resolution', text, re.M):
        return False
    return not unmerged_work.unmerged_commits_for_ticket(repo, other.full_path)


def after_blocker(path: str, tickets: list, after: str, *, repo: Path | None = None) -> str | None:
    """Path of the first `After:` ticket that has not landed, else None."""
    feature_dir = path.rsplit('/', 1)[0] + '/'
    for number in after_numbers(after):
        other = next((t for t in tickets if t.full_path.startswith(feature_dir)
                      and Path(t.full_path).name.split('-', 1)[0] == number), None)
        if other is None:
            return feature_dir + number
        if other.status not in _LANDED and not _merged_after_review(other, repo=repo):
            return other.full_path
    return None


def _fastlane_active(ticket, owner: str | None, repo: Path) -> bool:
    """Use the same active-worktree criterion for classification and Touches blockers."""
    if ticket.status != 'ready-for-agent' or owner != 'decider':
        return False
    number = re.search(r'/issues/([0-9]+)-', ticket.full_path)
    return number is not None and (repo / '.worktrees' / f'fix-{number[1]}').is_dir()


def dispatch_plan(tickets: list, runs: list[PushRun] | None, *, repo: Path = REPO,
                  cap: int | None = None, state: Path | None = None,
                  ticket_owners: dict[str, str | None] | None = None,
                  ticket_texts: dict[str, str] | None = None) -> DispatchPlan:
    """Classify ready tickets and blocked review legs. `tickets` need only `.full_path` and"""
    import touches

    def text_of(ticket) -> str:
        if ticket_texts is not None:
            return ticket_texts.get(ticket.full_path, '')
        try:
            return (repo / ticket.full_path).read_text(encoding='utf-8', errors='replace')
        except OSError:
            return ''

    def owner_of(ticket) -> str | None:
        return (ticket_owners[ticket.full_path] if ticket_owners is not None
                else ticket_owner(repo / ticket.full_path))

    if runs is None:
        return DispatchPlan(runs_known=False)
    cap = _max_concurrent() if cap is None else cap
    flying = [run for run in runs if run.in_flight]
    slots = max(0, cap - len(flying))

    scope = repo_scope.repo_scope_id(repo)
    state = state or Path(os.environ.get('XDG_STATE_HOME')
                          or Path.home() / '.local' / 'state')
    red = (state / f'claude-trunk-verify-{scope}' / 'red').exists()

    busy = _in_flight_ticket_paths(runs)
    busy_declared = {rel: touches.declared(repo, rel) for rel in sorted(busy)}
    for ticket in tickets:
        if _fastlane_active(ticket, owner_of(ticket), repo):
            busy_declared[ticket.full_path] = touches.declared(repo, ticket.full_path)
    rows: list[DispatchRow] = []
    for ticket in tickets:
        if ticket.status == 'needs-review' and ticket.full_path not in busy:
            owner = owner_of(ticket)
            if owner == 'push':
                waiting = after_blocker(ticket.full_path, tickets,
                                        header_value(text_of(ticket), 'After'), repo=repo)
                if waiting:
                    rows.append(DispatchRow(ticket, 'after', (waiting, '', '')))
                    continue
                mine = touches.declared(repo, ticket.full_path)
                review_clash = next(((other, a, b) for other, theirs in busy_declared.items()
                                     for a in mine for b in theirs if touches.overlaps(a, b)), None)
                if review_clash:
                    rows.append(DispatchRow(ticket, 'clash', review_clash))
        if ticket.status != 'ready-for-agent' or ticket.full_path in busy:
            continue
        owner = owner_of(ticket)
        if owner == 'decider':
            active = _fastlane_active(ticket, owner, repo)
            rows.append(DispatchRow(ticket, 'fastlane-active' if active else 'fastlane'))
            continue
        text = text_of(ticket)
        if red and not header_value(text, 'Red'):
            rows.append(DispatchRow(ticket, 'red-held'))
            continue
        waiting = after_blocker(ticket.full_path, tickets, header_value(text, 'After'), repo=repo)
        if waiting:
            rows.append(DispatchRow(ticket, 'after', (waiting, '', '')))
            continue
        mine = touches.declared(repo, ticket.full_path)
        if not mine:
            rows.append(DispatchRow(ticket, 'undeclared'))
            continue
        clash = next(((other, a, b) for other, theirs in busy_declared.items()
                      for a in mine for b in theirs if touches.overlaps(a, b)), None)
        rows.append(DispatchRow(ticket, 'clash', clash) if clash else DispatchRow(ticket, 'ok'))
    rows.sort(key=lambda row: priority_rank(header_value(text_of(row.ticket), 'Priority')))
    return DispatchPlan(runs_known=True, cap=cap, slots=slots, rows=tuple(rows), red=red)


def fastlane_progress(repo: Path, plan: DispatchPlan, now: float) -> dict[str, dict]:
    """Read unmerged progress from each active worktree's HEAD, including detached trees."""
    progress = {}
    for row in plan.rows:
        if row.kind != 'fastlane-active':
            continue
        rel = row.ticket.full_path
        values = {'ahead': None, 'last_commit_minutes': None, 'model': None}
        progress[rel] = values
        number = re.search(r'/issues/([0-9]+)-', rel)
        if number is None:
            continue
        worktree = repo / '.worktrees' / f'fix-{number[1]}'
        try:
            def git(*args: str) -> str:
                return subprocess.check_output(
                    ['git', '-C', str(worktree), *args], text=True,
                    stderr=subprocess.DEVNULL, timeout=5).strip()

            ahead = int(git('rev-list', '--count', 'master..HEAD'))
            minutes = (max(0, int((now - int(git('log', '-1', '--format=%ct', 'master..HEAD'))) // 60))
                       if ahead else None)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        values.update(ahead=ahead, last_commit_minutes=minutes, model=fastlane_model(worktree))
    return progress


def fastlane_progress_text(progress: dict) -> str:
    """Human-readable progress shared by terminal views."""
    ahead = progress.get('ahead')
    if ahead is None:
        return ''
    text = ('還沒有 commit' if ahead == 0
            else f"領先 {ahead} · 最後 commit {progress['last_commit_minutes']} 分前")
    model = progress.get('model')
    return f'{model} · {text}' if model else text


def ticket_status_labels(tickets: list, runs: list[PushRun] | None,
                         plan: DispatchPlan) -> dict[str, str]:
    """Display labels shared by the snapshot and terminal (`issues/295`)."""
    busy = _in_flight_ticket_paths(runs or [])
    blocked = {row.ticket.full_path: row for row in plan.rows if row.kind in ('clash', 'after')}
    active = {row.ticket.full_path for row in plan.rows if row.kind == 'fastlane-active'}
    labels = {}
    for ticket in tickets:
        label = ticket.status_text
        if ticket.status in ('ready-for-agent', 'needs-review'):
            row = blocked.get(ticket.full_path)
            number = Path(row.blocker[0]).name.split('-', 1)[0] if row else ''
            if ticket.full_path in busy:
                label = '開發中' if ticket.status == 'ready-for-agent' else '審核中'
            elif ticket.full_path in active:
                label = '開發中'
            elif row is not None and row.kind == 'after':
                label = f'等 {number} 落地'
            elif row is not None:
                label = f'撞到 {number}（{row.blocker[1]}）'
            else:
                label = '待派' if ticket.status == 'ready-for-agent' else '待審'
        labels[ticket.rel] = label
    return labels


@dataclass(frozen=True)
class RuleHit:
    stamp: float
    tool: str
    code: str


def read_rule_hits(path: Path) -> list[RuleHit]:
    """Read the append-only evidence without changing its format or state."""
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    hits: list[RuleHit] = []
    for line in lines:
        if not line or line.startswith('#'):
            continue
        fields = line.split('\t')
        if len(fields) != 3:
            continue
        try:
            stamp = datetime.fromisoformat(fields[0]).timestamp()
        except ValueError:
            continue
        tool, code = fields[1:]
        if tool and code:
            hits.append(RuleHit(stamp, tool, code))
    return hits


_INBOX_STATUSES = ('needs-triage', 'needs-review', 'needs-close')


def red_handler(repo: Path, culprit: str) -> str | None:
    """`issues/389`: the lowest-numbered open ticket whose header `Red:` names"""
    handlers = []
    open_reds = []
    for path in (repo / '.scratch').glob('*/issues/*.md'):
        if ticket_status(path) in CLOSED:
            continue
        red = header_value(path.read_text(encoding='utf-8', errors='replace'), 'Red')
        number = re.match(r'(\d+)', path.name)
        if number and red and culprit and (culprit.startswith(red) or red.startswith(culprit)):
            handlers.append((int(number[1]), path.relative_to(repo).as_posix()))
        if number and red:
            open_reds.append((int(number[1]), path.relative_to(repo).as_posix(), red))
    if handlers:
        return min(handlers)[1]

    def git_stdout(*args: str) -> str | None:
        done = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    def is_ancestor(ancestor: str, descendant: str) -> bool:
        return subprocess.run(['git', '-C', str(repo), 'merge-base', '--is-ancestor',
                               ancestor, descendant], capture_output=True).returncode == 0

    def brought_in_by_merge(parents: list[str], red: str) -> bool:
        """`red` resolves to a commit that is an ancestor of a non-first parent
        of the merge and not of its first parent. Git failure is not a hit."""
        commit = git_stdout('rev-parse', '-q', '--verify', f'{red}^{{commit}}')
        if not commit or is_ancestor(commit, parents[1]):
            return False
        return any(is_ancestor(commit, other) for other in parents[2:])

    parents = git_stdout('rev-list', '--parents', '-n1', culprit) if culprit else None
    if not parents or len(parents.split()) < 3:
        return None
    merged = [(number, rel) for number, rel, red in sorted(open_reds)
              if brought_in_by_merge(parents.split(), red)]
    return merged[0][1] if merged else None


def trunk_state_dir(repo: Path, state: Path | None = None) -> Path:
    """Persistent verifier state shared by the board and decider loop."""
    state = state or Path(os.environ.get('XDG_STATE_HOME')
                          or Path.home() / '.local' / 'state')
    return state / f'claude-trunk-verify-{repo_scope.repo_scope_id(repo)}'


def _trunk_facts(repo: Path, *, now: float, runtime: Path | None,
                 state: Path | None) -> dict:
    """`issues/239`: the structured twin of `trunk_lines` -- same files, same
    git questions, returned as a dict instead of printed."""
    def git(*args: str) -> str | None:
        done = subprocess.run(['git', '-C', str(repo), *args],
                              capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    facts: dict = {'state': 'disabled', 'verified': None, 'master': None,
                   'behind': None, 'culprit': None, 'culprit_subject': None,
                   'running_sha': None, 'running_minutes': None,
                   'verifier_armed': False, 'verifier_pid': None,
                   'running_seconds': None, 'current_unreadable': False,
                   'red_tests': [], 'red_tip': None, 'red_handler': None,
                   'red_ahead': None, 'expected_seconds': None, 'bisect_step': 0,
                   'round_kind': None, 'progress_pct': None}
    verified = git('rev-parse', '-q', '--verify', 'refs/heads/verified')
    if not verified:
        return facts
    scope = repo_scope.repo_scope_id(repo)
    runtime = runtime or Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    lock_dir = runtime / f'claude-trunk-verify-{scope}'
    state_dir = trunk_state_dir(repo, state)
    def read_lines(path: Path) -> list[str]:
        try:
            return path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return []

    def estimate(kind: str) -> float | None:
        durations = []
        for line in read_lines(state_dir / ('durations-docs' if kind == 'docs' else 'durations'))[-5:]:
            try:
                value = float(line)
                if 0 <= value < float('inf'):
                    durations.append(value)
            except ValueError:
                pass
        return median(durations) if durations else None

    def progress_pct(started: int) -> int | None:
        best: tuple[float, Path] | None = None
        for name in ('verify-output', 'tip-output'):
            path = lock_dir / name
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime >= started and (best is None or mtime > best[0]):
                best = (mtime, path)
        if best is None:
            return None
        try:
            with open(best[1], 'rb') as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 65536))
                tail = handle.read().decode('utf-8', errors='replace')
        except OSError:
            return None
        marks = re.findall(r'\[\s*(\d{1,3})%\]', tail)
        return int(marks[-1]) if marks else None

    facts['expected_seconds'] = estimate('full')
    facts['state'] = 'green'
    facts['verified'] = verified
    facts['master'] = git('rev-parse', 'master')
    behind = git('rev-list', '--first-parent', '--count', f'{verified}..master')
    facts['behind'] = int(behind) if behind and behind.isdigit() else None
    facts['verifier_armed'] = _lock_is_held(lock_dir / 'trunk.lock')
    if facts['verifier_armed']:
        pid_file = lock_dir / 'trunk.pid'
        facts['verifier_pid'] = pid_file.read_text().strip() if pid_file.exists() else '?'
    current = lock_dir / 'current'
    if current.exists():
        try:
            fields = current.read_text().strip().split('\t')
            sha, started = fields[:2]
            facts['bisect_step'] = int(fields[2]) if len(fields) > 2 else 0
            facts['round_kind'] = 'docs' if len(fields) > 3 and fields[3] == 'docs' else 'full'
            facts['expected_seconds'] = estimate(facts['round_kind'])
            facts['running_sha'] = sha
            facts['progress_pct'] = progress_pct(int(started))
            facts['running_seconds'] = max(0.0, now - int(started))
            facts['running_minutes'] = int(facts['running_seconds'] // 60)
            facts['state'] = 'verifying'
        except (ValueError, OSError):
            facts['current_unreadable'] = True
    red = state_dir / 'red'
    if red.exists():
        fields = red.read_text().strip().split('\t')
        culprit = fields[0]
        facts['red_tip'] = fields[1] if len(fields) > 1 else None
        facts['red_tests'] = read_lines(state_dir / 'red-tests')
        if facts['red_tip']:
            ahead = git('rev-list', '--count', f"{facts['red_tip']}..master")
            facts['red_ahead'] = int(ahead) if ahead and ahead.isdigit() else None
        facts['red_handler'] = red_handler(repo, culprit)
        facts['state'] = 'red'
        facts['culprit'] = culprit
        facts['culprit_subject'] = git('log', '-1', '--format=%s', culprit) or '?'
    return facts


def paused_until_path(repo: Path = REPO, runtime: Path | None = None,
                      agent: str | None = None) -> Path:
    """`issues/241`: the dispatcher's usage-limit pause flag, next to its lock"""
    runtime = runtime or Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    name = f'paused_until.{agent}' if agent else 'paused_until'
    return Path(runtime) / f'claude-push-driver-{_repo_scope_id(repo)}' / name


def read_paused_until(repo: Path = REPO, runtime: Path | None = None,
                      agent: str | None = None) -> float | None:
    try:
        return float(paused_until_path(repo, runtime, agent).read_text().strip())
    except (OSError, ValueError):
        return None


LEGACY_PAUSE_KEY = '*'


def read_paused_agents(repo: Path = REPO, runtime: Path | None = None,
                       now: float | None = None) -> dict[str, float]:
    """`issues/335`: {agent: epoch} for every pause flag still in force; the
    legacy agent-less flag shows as `LEGACY_PAUSE_KEY` (it pauses every agent)."""
    legacy = paused_until_path(repo, runtime)
    found: dict[str, float] = {}
    for path in sorted(legacy.parent.glob('paused_until*')):
        agent = path.name[len('paused_until.'):] if path.name.startswith('paused_until.') else (
            LEGACY_PAUSE_KEY if path.name == 'paused_until' else None)
        if not agent:
            continue
        try:
            until = float(path.read_text().strip())
        except (OSError, ValueError):
            continue
        if now is None or until > now:
            found[agent] = until
    return found


CONTEXT_CLEAR_TOKENS = 200_000
_TAIL_CHUNK = 256 * 1024
_PROMPT_MIN = 8
_PROMPT_MAX = 24


def _tail_records(path: Path):
    """Parsed JSON records from the end of `path` back to its head, reading
    `_TAIL_CHUNK` bytes at a time so a 26 MB transcript is never read whole."""
    with path.open('rb') as handle:
        pos = handle.seek(0, 2)
        carry = b''
        while pos > 0:
            step = min(_TAIL_CHUNK, pos)
            pos -= step
            handle.seek(pos)
            lines = (handle.read(step) + carry).split(b'\n')
            carry = lines[0]
            for line in reversed(lines[1:]):
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
        try:
            yield json.loads(carry)
        except ValueError:
            pass


def _prompt_text(record: dict) -> str | None:
    """What a person typed, shortened for the board, or None if this record is
    not a prompt worth showing (meta, sidechain, only command tags, or too short)."""
    if record.get('type') != 'user' or record.get('isMeta') or record.get('isSidechain'):
        return None
    content = (record.get('message') or {}).get('content')
    if isinstance(content, str):
        pieces = [content]
    elif isinstance(content, list):
        pieces = [block.get('text') for block in content
                  if isinstance(block, dict) and block.get('type') == 'text']
    else:
        return None
    text = next((' '.join(p.split()) for p in pieces
                 if isinstance(p, str) and p.strip() and not p.lstrip().startswith('<')), None)
    if text is None or len(text) < _PROMPT_MIN:
        return None
    return text if len(text) <= _PROMPT_MAX else text[:_PROMPT_MAX] + '…'


def _transcript_facts(path: Path) -> dict:
    """One backward pass that stops as soon as it has all four facts: the last
    main-chain usage, the last custom title, the last AI title, the last prompt."""
    facts = {'tokens': None, 'custom': None, 'ai': None, 'prompt': None}
    for record in _tail_records(path):
        if not isinstance(record, dict):
            continue
        kind = record.get('type')
        if facts['tokens'] is None and kind == 'assistant' and not record.get('isSidechain'):
            usage = (record.get('message') or {}).get('usage')
            if isinstance(usage, dict):
                total = sum(usage.get(key) or 0 for key in (
                    'input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
                facts['tokens'] = total or None
        elif facts['custom'] is None and kind == 'custom-title':
            facts['custom'] = record.get('customTitle') or None
        elif facts['ai'] is None and kind == 'ai-title':
            facts['ai'] = record.get('aiTitle') or None
        if facts['prompt'] is None:
            facts['prompt'] = _prompt_text(record)
        if all(value is not None for value in facts.values()):
            break
    return facts


def _argv(pid: int) -> list[str] | None:
    try:
        raw = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return None
    return [part.decode('utf-8', 'replace') for part in raw.split(b'\0') if part]


def session_contexts(*, repo: Path = REPO, sessions: list[dict] | None = None,
                     transcripts: dict[str, Path] | None = None,
                     cmdline=_argv, decider_pid: int | None = None) -> list[dict]:
    """`issues/340`: one row per live interactive session in `repo`, with the"""
    import list_claude_sessions
    import session_role
    if sessions is None:
        sessions = list_claude_sessions.sessions()
    if transcripts is None:
        transcripts = list_claude_sessions._transcripts()
    if decider_pid is None:
        decider_pid = session_role._decider_holder()
    root = str(repo)
    rows = []
    for row in sessions:
        cwd = row['cwd']
        if not row['alive'] or not (cwd == root or cwd.startswith(root + '/')):
            continue
        argv = cmdline(row['pid'])
        if argv is not None and any(arg in ('-p', '--print') for arg in argv):
            continue
        path = transcripts.get(row['session_id'])
        facts = _transcript_facts(path) if path else {'tokens': None, 'custom': None,
                                                      'ai': None, 'prompt': None}
        name = (facts['custom'] or facts['ai'] or facts['prompt']
                or row['name'].removesuffix(' (derived)'))
        rows.append({'pid': row['pid'], 'name': name, 'tokens': facts['tokens'],
                     'decider': row['pid'] == decider_pid})
    rows.sort(key=lambda r: (r['tokens'] is None, -(r['tokens'] or 0)))
    return rows


def _active_worktree_names(flying, decider_facts, trunk_facts, repo: Path,
                           runtime: Path | None) -> set[str]:
    """Worktree directory names currently owned by an active worker or service (issues/617)."""
    names = {run.run_id for run in flying if getattr(run, 'run_id', None)}
    if trunk_facts.get('running_sha'):
        names.add('trunk-verify')
    rt = runtime or Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    remote_lock = rt / f'claude-remote-chat-{repo_scope.repo_scope_id(repo)}' / 'loop.lock'
    if _lock_is_held(remote_lock):
        names.add('remote-chat')
    return names


def snapshot(*, repo: Path = REPO, now: float, runtime: Path | None = None,
             state: Path | None = None, tickets: list | None = None,
             runs: list[PushRun] | None | str = 'scan', unmerged: list | None = None,
             dirty: list | None = None, cap: int | None = None) -> dict:
    """`issues/239`: everything the board already computes, as one"""
    if tickets is None:
        ages = last_touched()
        tickets = [Ticket(path, ages, now) for path in ISSUES]
    if isinstance(runs, str):
        runs = push_runs()
    if unmerged is None:
        unmerged = unmerged_work.unmerged_non_document_commits(repo)
    if dirty is None:
        dirty = unmerged_work.dirty_worktrees(repo)
    paused_agents = read_paused_agents(repo, runtime, now)
    paused = max(paused_agents.values(), default=None)
    owners = None
    if tickets and all(isinstance(t, Ticket) for t in tickets) and Path(repo).resolve() == REPO.resolve():
        owners = {t.full_path: t.owner for t in tickets}
    plan = dispatch_plan(tickets, runs, repo=repo, cap=cap, state=state, ticket_owners=owners)
    labels = ticket_status_labels(tickets, runs, plan)
    cap_value = plan.cap if plan.runs_known else (_max_concurrent() if cap is None else cap)
    flying = [run for run in (runs or []) if run.in_flight]
    in_flight = [{'ticket': run.ticket, 'stage': run.stage,
                  'minutes': int((now - run.started_at) // 60) if run.started_at else None,
                  'agent': run.agent, 'model': run.model, 'progress': run.progress} for run in flying]
    groups: dict[str, list] = {'ok': [], 'uncertain': [], 'clash': [], 'fastlane': [], 'fastlane_active': [],
                                'after': []}
    for row in plan.rows:
        if row.kind == 'red-held':
            continue
        if row.kind == 'clash':
            blocker, mine, theirs = row.blocker
            groups['clash'].append({'ticket': row.ticket.full_path, 'blocker': blocker,
                                    'mine': mine, 'theirs': theirs})
        elif row.kind in ('fastlane', 'fastlane-active'):
            groups[row.kind.replace('-', '_')].append(row.ticket.full_path)
        elif row.kind == 'after':
            groups['after'].append({'ticket': row.ticket.full_path, 'blocker': row.blocker[0]})
        else:
            groups['ok' if row.kind == 'ok' else 'uncertain'].append(row.ticket.full_path)
    trunk_facts = _trunk_facts(repo, now=now, runtime=runtime, state=state)
    decider_facts = decider_loop_facts(repo=repo, runtime=runtime)
    active_worktrees = _active_worktree_names(flying, decider_facts, trunk_facts, repo, runtime)
    decider_busy = bool(decider_facts.get('in_flight'))
    dirty_trees = sum(
        1 for item in dirty
        if item.path.name not in active_worktrees
        and not (decider_busy and item.path.name.startswith(('dl-', 'close-')))
    )
    return {
        'trunk': trunk_facts,
        'decider_loop': decider_facts,
        'paused_until': paused,
        'paused_agents': paused_agents,
        'runs_known': plan.runs_known,
        'in_flight': in_flight,
        'cap': cap_value,
        'free': plan.slots,
        'dispatchable': {**groups, 'blocked_by_red': plan.red,
                         'fastlane_progress': fastlane_progress(repo, plan, now),
                         'agents': _dispatch_agents(repo, groups['ok'])},
        'decider_inbox': [{'ticket': t.full_path, 'status': t.status}
                          for t in tickets
                          if t.owner == 'decider' and t.status in _INBOX_STATUSES],
        'waiting_on_user': [{'ticket': t.full_path, 'status': t.status}
                            for t in tickets if t.status == 'ready-for-human'],
        'open_tickets': sum(1 for t in tickets if t.status not in CLOSED),
        'open': [{'status': labels[t.rel], 'stage': t.stage_text, 'owner': t.owner_text,
                  'age': t.age, 'ticket': t.rel, 'title': t.title,
                  'agent': getattr(t, 'agent', None)}
                 for t in sorted(tickets, key=lambda t: t.rel) if t.status not in CLOSED],
        'unmerged_branches': len(_dedupe_by_branch(unmerged)),
        'dirty_trees': dirty_trees,
        'sessions': session_contexts(repo=repo),
        'context_clear_tokens': CONTEXT_CLEAR_TOKENS,
    }
