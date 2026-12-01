#!/usr/bin/env python3
#: role: lib
"""Public structured trunk verifier facts."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import os
import re
import subprocess
from statistics import median

import repo_scope
import services_registry


def trunk_facts(repo: Path, *, now: float, runtime: Path | None,
                 state: Path | None) -> dict:
    """`issues/239`: the structured twin of `trunk_lines` -- same files, same
    git questions, returned as a dict instead of printed."""
    from board_model import red_handler, trunk_state_dir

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
    facts['verifier_armed'] = bool(services_registry.alive('trunk_verify', repo, runtime=runtime))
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

