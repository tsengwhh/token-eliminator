#!/usr/bin/env python3
#: role: lib
"""Validation and bounded execution helpers for verification benchmarks (#775)."""

from __future__ import annotations

import os
import signal
import statistics
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

FULL_LIMIT_SECONDS = 200.0
DOCS_LIMIT_SECONDS = 30.0
MIN_REPETITIONS_PER_SIDE = 5

KIND_LIMITS: dict[str, float] = {
    'full': FULL_LIMIT_SECONDS,
    'docs': DOCS_LIMIT_SECONDS,
}


@dataclass(frozen=True)
class BenchmarkSample:
    side: str
    repetition: int
    kind: str
    head_sha: str
    data_snapshot: str
    workers: int
    exit_code: int
    timed_out: bool
    elapsed_seconds: float
    selected_count: int
    executed_count: int
    required_nodeids: tuple[str, ...]
    executed_nodeids: tuple[str, ...]
    lingering_pids: tuple[int, ...] = ()
    load_avg: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class BenchmarkVerdict:
    passed: bool
    reasons: tuple[str, ...]
    a_median: float | None
    b_median: float | None
    a_range: tuple[float, float] | None
    b_range: tuple[float, float] | None


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    timed_out: bool
    elapsed_seconds: float
    lingering_pids: tuple[int, ...]
    stdout: str
    stderr: str


def _pgid_live_pids(pgid: int) -> tuple[int, ...]:
    proc_root = Path('/proc')
    if proc_root.is_dir():
        live: list[int] = []
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / 'stat').read_text(encoding='ascii', errors='replace')
                rparen = stat.rfind(')')
                if rparen < 0:
                    continue
                fields = stat[rparen + 2:].split()
                state = fields[0]
                pgrp = int(fields[2])
            except (OSError, ValueError, IndexError):
                continue
            if state != 'Z' and pgrp == pgid:
                live.append(int(entry.name))
        return tuple(sorted(live))
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return ()
    except PermissionError:
        return (pgid,)
    return (pgid,)


def _terminate_process_group(pgid: int, *, grace_seconds: float) -> None:
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        return
    deadline = time.monotonic() + grace_seconds
    while _pgid_live_pids(pgid) and time.monotonic() < deadline:
        time.sleep(0.02)
    if _pgid_live_pids(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return
        kill_deadline = time.monotonic() + 0.2
        while _pgid_live_pids(pgid) and time.monotonic() < kill_deadline:
            time.sleep(0.01)


def _wait_for_descendants(pgid: int, *, deadline: float, poll_interval: float) -> bool:
    while _pgid_live_pids(pgid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)
    return True


def run_bounded_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout_seconds: float,
    env: Mapping[str, str] | None = None,
    poll_interval: float = 0.02,
) -> CommandResult:
    """Run a command in its own process group and measure wall time until all descendants exit."""
    if timeout_seconds <= 0:
        raise ValueError('timeout_seconds must be positive')
    if poll_interval <= 0:
        raise ValueError('poll_interval must be positive')

    started = time.monotonic()
    deadline = started + timeout_seconds
    proc = subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(env) if env is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    pgid = proc.pid
    timed_out = False
    grace = min(0.5, max(0.05, poll_interval * 5))

    remaining = max(0.0, deadline - time.monotonic())
    try:
        stdout, stderr = proc.communicate(timeout=remaining)
        exit_code = proc.returncode if proc.returncode is not None else 1
    except subprocess.TimeoutExpired:
        timed_out = True
        _terminate_process_group(pgid, grace_seconds=grace)
        try:
            stdout, stderr = proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            stdout, stderr = '', ''
        exit_code = proc.returncode if proc.returncode is not None else 124

    if not timed_out:
        if not _wait_for_descendants(pgid, deadline=deadline, poll_interval=poll_interval):
            timed_out = True
            _terminate_process_group(pgid, grace_seconds=grace)

    elapsed = time.monotonic() - started
    lingering = _pgid_live_pids(pgid)
    return CommandResult(
        exit_code=exit_code,
        timed_out=timed_out,
        elapsed_seconds=elapsed,
        lingering_pids=lingering,
        stdout=stdout,
        stderr=stderr,
    )


def _stats(samples: Sequence[BenchmarkSample]) -> tuple[float | None, tuple[float, float] | None]:
    if not samples:
        return None, None
    times = [s.elapsed_seconds for s in samples]
    return statistics.median(times), (min(times), max(times))


def evaluate_benchmark(
    samples: Sequence[BenchmarkSample],
    *,
    kind: str,
    min_reps: int = MIN_REPETITIONS_PER_SIDE,
) -> BenchmarkVerdict:
    """Evaluate A/B verification benchmark samples against strict completeness and time gates."""
    reasons: list[str] = []

    if kind not in KIND_LIMITS:
        return BenchmarkVerdict(
            passed=False,
            reasons=(f'unknown benchmark kind: {kind!r}',),
            a_median=None,
            b_median=None,
            a_range=None,
            b_range=None,
        )

    if min_reps < 1:
        reasons.append(f'min_reps must be >= 1, got {min_reps}')

    if not samples:
        reasons.append('no benchmark samples provided')
        return BenchmarkVerdict(
            passed=False,
            reasons=tuple(reasons),
            a_median=None,
            b_median=None,
            a_range=None,
            b_range=None,
        )

    for idx, sample in enumerate(samples):
        if not isinstance(sample, BenchmarkSample):
            reasons.append(f'sample[{idx}] is not a BenchmarkSample instance')
            return BenchmarkVerdict(
                passed=False,
                reasons=tuple(reasons),
                a_median=None,
                b_median=None,
                a_range=None,
                b_range=None,
            )

    a_samples = [s for s in samples if s.side == 'A']
    b_samples = [s for s in samples if s.side == 'B']

    invalid_sides = [s.side for s in samples if s.side not in ('A', 'B')]
    if invalid_sides:
        reasons.append(f'invalid side values: {sorted(set(invalid_sides))}')

    first_side = samples[0].side
    if first_side in ('A', 'B'):
        other_side = 'B' if first_side == 'A' else 'A'
        for idx, sample in enumerate(samples):
            expected = first_side if idx % 2 == 0 else other_side
            if sample.side != expected:
                reasons.append(
                    f'non-alternating A/B order at index {idx}: expected {expected}, got {sample.side}'
                )
                break

    if len(a_samples) < min_reps:
        reasons.append(f'side A has {len(a_samples)} samples, fewer than required {min_reps}')
    if len(b_samples) < min_reps:
        reasons.append(f'side B has {len(b_samples)} samples, fewer than required {min_reps}')
    if len(a_samples) != len(b_samples):
        reasons.append(f'unequal A/B sample counts: A={len(a_samples)}, B={len(b_samples)}')

    snapshots = {s.data_snapshot for s in samples}
    if any(not s.data_snapshot.strip() for s in samples):
        reasons.append('empty data_snapshot in one or more samples')
    elif len(snapshots) > 1:
        reasons.append(f'mismatched data_snapshot across samples: {sorted(snapshots)}')

    worker_counts = {s.workers for s in samples}
    if any(s.workers <= 0 for s in samples):
        reasons.append('workers must be positive in all samples')
    elif len(worker_counts) > 1:
        reasons.append(f'mismatched workers across samples: {sorted(worker_counts)}')

    for side_name, side_samples in (('A', a_samples), ('B', b_samples)):
        if not side_samples:
            continue
        shas = {s.head_sha for s in side_samples}
        if any(not s.head_sha.strip() for s in side_samples):
            reasons.append(f'side {side_name} has empty head_sha')
        elif len(shas) > 1:
            reasons.append(f'side {side_name} has inconsistent head_sha: {sorted(shas)}')

    for idx, sample in enumerate(samples):
        label = f'sample[{idx}] ({sample.side}#{sample.repetition})'
        if sample.kind != kind:
            reasons.append(f'{label}: kind mismatch {sample.kind!r} != {kind!r}')
        if sample.exit_code != 0:
            reasons.append(f'{label}: non-zero exit_code={sample.exit_code}')
        if sample.timed_out:
            reasons.append(f'{label}: timed_out=True')
        if sample.elapsed_seconds < 0:
            reasons.append(f'{label}: negative elapsed_seconds={sample.elapsed_seconds}')
        if sample.selected_count <= 0:
            reasons.append(f'{label}: empty selection selected_count={sample.selected_count}')
        if sample.executed_count < sample.selected_count:
            reasons.append(
                f'{label}: executed_count ({sample.executed_count}) < selected_count ({sample.selected_count})'
            )
        missing_nodes = sorted(set(sample.required_nodeids) - set(sample.executed_nodeids))
        if missing_nodes:
            reasons.append(f'{label}: missing required nodeids: {missing_nodes}')
        if sample.lingering_pids:
            reasons.append(f'{label}: lingering_pids={sample.lingering_pids}')

    limit = KIND_LIMITS[kind]
    for sample in b_samples:
        if sample.elapsed_seconds > limit:
            reasons.append(
                f'side B rep {sample.repetition}: elapsed_seconds={sample.elapsed_seconds:.3f}s exceeds {kind} limit {limit:.1f}s'
            )

    a_median, a_range = _stats(a_samples)
    b_median, b_range = _stats(b_samples)
    return BenchmarkVerdict(
        passed=not reasons,
        reasons=tuple(reasons),
        a_median=a_median,
        b_median=b_median,
        a_range=a_range,
        b_range=b_range,
    )
