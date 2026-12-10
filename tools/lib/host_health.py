#!/usr/bin/env python3
#: role: lib
"""`issues/776`: push_driver guard on host load ratio and consecutive wall-clock timeouts."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass, replace
from typing import Callable

DEFAULT_PAUSE_RATIO = 0.85
DEFAULT_RESUME_RATIO = 0.60
DEFAULT_ALERT_SECONDS = 120.0
DEFAULT_BREAKER_LIMIT = 2
TOP_N = 5
PS_TIMEOUT_SECONDS = 5

REASON_BREAKER = '連續撞牆鐘熔斷'
REASON_LOAD = '主機高負載暫緩'
RESET_HINT = '解除：push_driver.py --reset-health-breaker 或重啟 push_driver'


@dataclass(frozen=True)
class HostHealthConfig:
    enabled: bool = True
    pause_ratio: float = DEFAULT_PAUSE_RATIO
    resume_ratio: float = DEFAULT_RESUME_RATIO
    alert_seconds: float = DEFAULT_ALERT_SECONDS
    breaker_limit: int = DEFAULT_BREAKER_LIMIT


@dataclass(frozen=True)
class ProcessSample:
    pid: int
    cpu_percent: float
    elapsed_seconds: int
    command: str


@dataclass(frozen=True)
class HostHealthState:
    load_paused: bool = False
    unexplained_since: float | None = None
    load_alert_sent: bool = False
    wall_clock_streak: int = 0
    breaker_tripped: bool = False
    breaker_tripped_at: float | None = None
    breaker_last_ticket: str | None = None
    breaker_alert_sent: bool = False
    loadavg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    nproc: int = 1
    top_processes: tuple[ProcessSample, ...] = ()


@dataclass(frozen=True)
class HealthDecision:
    state: HostHealthState
    blocked: bool
    reason: str
    alert: str | None


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def make_config(*, enabled: object = True, pause_ratio: object = DEFAULT_PAUSE_RATIO,
                resume_ratio: object = DEFAULT_RESUME_RATIO,
                alert_seconds: object = DEFAULT_ALERT_SECONDS,
                breaker_limit: object = DEFAULT_BREAKER_LIMIT) -> HostHealthConfig:
    """Validate raw values; anything illegal falls back to its safe default."""
    enabled_v = enabled if isinstance(enabled, bool) else True
    pause, resume = DEFAULT_PAUSE_RATIO, DEFAULT_RESUME_RATIO
    if (_number(pause_ratio) and _number(resume_ratio) and pause_ratio > 0
            and 0 <= resume_ratio < pause_ratio):
        pause, resume = float(pause_ratio), float(resume_ratio)
    alert = float(alert_seconds) if _number(alert_seconds) and alert_seconds >= 0 else DEFAULT_ALERT_SECONDS
    limit = breaker_limit if isinstance(breaker_limit, int) and not isinstance(breaker_limit, bool) else DEFAULT_BREAKER_LIMIT
    return HostHealthConfig(enabled_v, pause, resume, alert, limit)


def load_config() -> HostHealthConfig:
    import protocol_config
    values = {
        'enabled': protocol_config.configured('host_health_guard_enabled', None),
        'pause_ratio': protocol_config.configured('host_load_pause_ratio', None),
        'resume_ratio': protocol_config.configured('host_load_resume_ratio', None),
        'alert_seconds': protocol_config.configured('host_load_alert_seconds', None),
        'breaker_limit': protocol_config.configured('wall_clock_breaker_limit', None),
    }
    raw = {name: value for name, value in values.items() if value is not None}
    return make_config(**raw)


def state_path(repo: Path) -> Path:
    import services_registry
    lock = services_registry.lock_path('push_driver', repo)
    assert lock is not None
    return lock.parent / 'host_health.json'


def _state_from_dict(data: dict) -> HostHealthState:
    base = HostHealthState()
    fields = {}
    for name in ('load_paused', 'load_alert_sent', 'breaker_tripped', 'breaker_alert_sent'):
        if isinstance(data.get(name), bool):
            fields[name] = data[name]
    for name in ('unexplained_since', 'breaker_tripped_at'):
        if _number(data.get(name)):
            fields[name] = float(data[name])
    if isinstance(data.get('wall_clock_streak'), int) and not isinstance(data['wall_clock_streak'], bool):
        fields['wall_clock_streak'] = data['wall_clock_streak']
    if isinstance(data.get('nproc'), int) and not isinstance(data['nproc'], bool):
        fields['nproc'] = data['nproc']
    if isinstance(data.get('breaker_last_ticket'), str):
        fields['breaker_last_ticket'] = data['breaker_last_ticket']
    load = data.get('loadavg')
    if isinstance(load, list) and len(load) == 3 and all(_number(x) for x in load):
        fields['loadavg'] = tuple(float(x) for x in load)
    procs = []
    for item in data.get('top_processes') or []:
        try:
            procs.append(ProcessSample(int(item['pid']), float(item['cpu_percent']),
                                       int(item['elapsed_seconds']), str(item['command'])))
        except (KeyError, TypeError, ValueError):
            continue
    fields['top_processes'] = tuple(procs)
    return replace(base, **fields)


def load_state(repo: Path) -> HostHealthState:
    """Read-only loader (also for the board, `issues/777`); never raises."""
    try:
        data = json.loads(state_path(repo).read_text())
    except (OSError, ValueError):
        return HostHealthState()
    if not isinstance(data, dict):
        return HostHealthState()
    return _state_from_dict(data)


def state_summary_dict(state: HostHealthState) -> dict:
    data = asdict(state)
    data['loadavg'] = list(state.loadavg)
    data['top_processes'] = [asdict(p) for p in state.top_processes]
    return data


def save_state(repo: Path, state: HostHealthState) -> None:
    path = state_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix='.host_health.',
                                     suffix='.tmp', delete=False) as handle:
        json.dump(state_summary_dict(state), handle)
        tmp = handle.name
    os.replace(tmp, path)


def parse_ps(text: str) -> tuple[ProcessSample, ...]:
    samples = []
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            samples.append(ProcessSample(int(parts[0]), float(parts[1]), int(parts[2]), parts[3].strip()))
        except ValueError:
            continue
        if len(samples) >= TOP_N:
            break
    return tuple(samples)


def top_processes(runner: Callable = subprocess.run) -> tuple[ProcessSample, ...]:
    """Top CPU processes by command NAME only (`comm`, never `args`)."""
    try:
        done = runner(['ps', '-eo', 'pid=,pcpu=,etimes=,comm=', '--sort=-pcpu'],
                      capture_output=True, text=True, timeout=PS_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return ()
    if done.returncode != 0:
        return ()
    return parse_ps(done.stdout)


def sample_load() -> tuple[tuple[float, float, float], int]:
    override = os.environ.get('HOST_HEALTH_LOADAVG')
    if override:
        load = tuple(float(x) for x in override.split()[:3])
    else:
        load = os.getloadavg()
    return (load[0], load[1], load[2]), os.cpu_count() or 1


def _alert(kind: str, state: HostHealthState, *, in_flight: int | None = None,
           trunk_running: bool | None = None) -> str:
    l1, l5, l15 = state.loadavg
    lines = [f'push_driver: {kind}',
             f'loadavg {l1:.2f}/{l5:.2f}/{l15:.2f}，nproc {state.nproc}']
    if in_flight is not None:
        lines.append(f'在飛棒數 {in_flight}，trunk_verify 執行中：{"是" if trunk_running else "否"}')
    if state.breaker_last_ticket and kind == REASON_BREAKER:
        lines.append(f'最後一棒：{state.breaker_last_ticket}（連續 {state.wall_clock_streak} 次牆鐘超時）')
    for p in state.top_processes:
        lines.append(f'  PID {p.pid} {p.cpu_percent:.1f}% {p.elapsed_seconds}s {p.command}')
    if kind == REASON_BREAKER:
        lines.append(RESET_HINT)
    return '\n'.join(lines)


def _blocked(state: HostHealthState, config: HostHealthConfig) -> tuple[bool, str]:
    if not config.enabled:
        return False, ''
    if state.breaker_tripped:
        return True, REASON_BREAKER
    if state.load_paused:
        return True, REASON_LOAD
    return False, ''


def evaluate_load(state: HostHealthState, config: HostHealthConfig, *,
                  loadavg: tuple[float, float, float], nproc: int,
                  in_flight_count: int, trunk_running: bool, now: float,
                  sampler: Callable[[], tuple[ProcessSample, ...]] = top_processes) -> HealthDecision:
    state = replace(state, loadavg=tuple(loadavg), nproc=nproc)
    if not config.enabled:
        return HealthDecision(state, False, '', None)
    ratio = loadavg[0] / max(nproc, 1)
    alert = None
    if not state.load_paused:
        if ratio >= config.pause_ratio:
            state = replace(state, load_paused=True)
    elif ratio <= config.resume_ratio:
        state = replace(state, load_paused=False, unexplained_since=None, load_alert_sent=False)
    known_busy = in_flight_count > 0 or trunk_running
    if state.load_paused and not known_busy:
        if state.unexplained_since is None:
            state = replace(state, unexplained_since=now)
        if now - state.unexplained_since >= config.alert_seconds and not state.load_alert_sent:
            state = replace(state, load_alert_sent=True, top_processes=sampler())
            alert = _alert('不明高負載（' + REASON_LOAD + '）', state,
                           in_flight=in_flight_count, trunk_running=trunk_running)
    blocked, reason = _blocked(state, config)
    return HealthDecision(state, blocked, reason, alert)


def is_wall_clock(row: dict | None, exit_code: int | None = None) -> bool:
    row = row or {}
    reason = row.get('terminal_reason')
    if reason == 'wall_clock':
        return True
    code = exit_code
    if code is None:
        try:
            code = int(row.get('exit', ''))
        except ValueError:
            code = None
    return code == 124 and reason not in ('stalled', 'letgo_grace')


def record_leg_end(state: HostHealthState, config: HostHealthConfig, *,
                   row: dict | None, exit_code: int | None, ticket: str, now: float,
                   loadavg: tuple[float, float, float], nproc: int,
                   sampler: Callable[[], tuple[ProcessSample, ...]] = top_processes) -> HealthDecision:
    if not config.enabled:
        return HealthDecision(state, False, '', None)
    if not is_wall_clock(row, exit_code):
        state = replace(state, wall_clock_streak=0)
        blocked, reason = _blocked(state, config)
        return HealthDecision(state, blocked, reason, None)
    state = replace(state, wall_clock_streak=state.wall_clock_streak + 1)
    alert = None
    if config.breaker_limit > 0 and state.wall_clock_streak >= config.breaker_limit:
        if not state.breaker_tripped:
            state = replace(state, breaker_tripped=True, breaker_tripped_at=now,
                            breaker_last_ticket=ticket, loadavg=tuple(loadavg),
                            nproc=nproc, top_processes=sampler())
        if not state.breaker_alert_sent:
            state = replace(state, breaker_alert_sent=True)
            alert = _alert(REASON_BREAKER, state)
    blocked, reason = _blocked(state, config)
    return HealthDecision(state, blocked, reason, alert)


def reset_breaker(state: HostHealthState) -> HostHealthState:
    return replace(state, breaker_tripped=False, breaker_tripped_at=None,
                   breaker_last_ticket=None, breaker_alert_sent=False,
                   wall_clock_streak=0)


def current_block(repo: Path) -> str:
    """Reason string if the persisted state blocks dispatch, else ''."""
    return _blocked(load_state(repo), load_config())[1]


def trunk_running(repo: Path) -> bool:
    try:
        import time
        import trunk_state
        return trunk_state.trunk_facts(repo, now=time.time(), runtime=None,
                                       state=None).get('running_sha') is not None
    except Exception:
        return False


def gate(repo: Path, in_flight_count: int, notify: Callable[[str], None]) -> str:
    """Evaluate + persist; return the block reason or ''."""
    import time
    config = load_config()
    if not config.enabled:
        return ''
    loadavg, nproc = sample_load()
    decision = evaluate_load(load_state(repo), config, loadavg=loadavg, nproc=nproc,
                             in_flight_count=in_flight_count,
                             trunk_running=trunk_running(repo), now=time.time())
    save_state(repo, decision.state)
    if decision.alert:
        print(decision.alert, flush=True)
        notify(decision.alert)
    if decision.blocked:
        print(f'push_driver: {decision.reason}，不派', flush=True)
    return decision.reason if decision.blocked else ''


REFUSAL_CODES = frozenset({2, 3, 4, 5, 6, 9})


def leg_end(repo: Path, rel: str, code: int, row: dict | None,
            notify: Callable[[str], None]) -> None:
    import time
    config = load_config()
    if not config.enabled or (row is None and code in REFUSAL_CODES):
        return
    loadavg, nproc = sample_load()
    decision = record_leg_end(load_state(repo), config, row=row, exit_code=code, ticket=rel,
                              now=time.time(), loadavg=loadavg, nproc=nproc)
    save_state(repo, decision.state)
    if decision.alert:
        print(decision.alert, flush=True)
        notify(decision.alert)


def reset(repo: Path, *, announce: bool = False) -> int:
    save_state(repo, reset_breaker(load_state(repo)))
    if announce:
        print('push_driver: 已解除連續撞牆鐘熔斷')
    return 0
