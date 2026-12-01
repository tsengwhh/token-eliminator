#!/usr/bin/env python3
#: role: lib
"""Service names, availability and read-only singleton lock probes."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import argparse
import fcntl
import json
import os
import shutil
import subprocess
from typing import NamedTuple

from repo_scope import repo_scope_id
from protocol_roots import core_root

NAMES: tuple[str, ...] = (
    'push_driver', 'trunk_verify', 'board_serve', 'board_hub', 'telegram',
    'remote_chat', 'decider_loop', 'import_issues', 'inbox_wait',
)


class ServiceState(NamedTuple):
    name: str
    lock: Path | None
    managed: bool
    enabled: bool
    alive: bool | None


def managed(name: str) -> bool:
    return name != 'inbox_wait'


def lock_path(name: str, repo: Path | str, *, runtime: Path | str | None = None) -> Path | None:
    """Preserve existing global locks and the decider override."""
    if name == 'import_issues':
        return None
    override = os.environ.get('CLAUDE_DECIDER_LOOP_LOCK')
    if name == 'decider_loop' and runtime is None and override:
        return Path(override)
    runtime_dir = Path(runtime) if runtime is not None else Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    global_locks = {
        'board_hub': 'claude-board-hub.lock',
        'telegram': 'claude-telegram-watch.lock',
        'inbox_wait': 'claude-inbox-wait.lock',
    }
    if name in global_locks:
        return runtime_dir / global_locks[name]
    scope = repo_scope_id(repo)
    scoped_locks = {
        'push_driver': f'claude-push-driver-{scope}/dispatcher.lock',
        'trunk_verify': f'claude-trunk-verify-{scope}/trunk.lock',
        'board_serve': f'claude-board-serve-{scope}.lock',
        'remote_chat': f'claude-remote-chat-{scope}/loop.lock',
        'decider_loop': f'claude-decider-loop-{scope}/loop.lock',
    }
    return runtime_dir / scoped_locks[name]


def enabled(name: str, repo: Path | str) -> bool:
    """Local prerequisites only; authentication belongs to the launcher."""
    repo = Path(repo)
    if name == 'trunk_verify':
        return subprocess.run(
            ['git', '-C', str(repo), 'rev-parse', '-q', '--verify', 'refs/heads/verified'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        ).returncode == 0
    if name in ('telegram', 'remote_chat'):
        return (repo / '.env.notify').is_file()
    if name == 'import_issues':
        return (core_root() / 'tools/import_issues.py').is_file() and shutil.which('gh') is not None
    return True


def lock_held(path: Path) -> bool:
    """Probe an existing lock without creating or writing any file."""
    try:
        handle = path.open('r')
    except OSError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def alive(name: str, repo: Path | str, *, runtime: Path | str | None = None) -> bool | None:
    path = lock_path(name, repo, runtime=runtime)
    return None if path is None else lock_held(path)


def describe(repo: Path | str) -> list[ServiceState]:
    return [ServiceState(name, lock_path(name, repo), managed(name),
                         enabled(name, repo), alive(name, repo)) for name in NAMES]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path)
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument('--json', action='store_true')
    output.add_argument('--tsv', action='store_true')
    output.add_argument('--lock', choices=NAMES)
    args = parser.parse_args(argv)
    repo = args.repo
    if repo is None:
        common = subprocess.run(
            ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            check=True, capture_output=True, text=True, timeout=10,
        )
        repo = Path(common.stdout.strip()).parent.resolve()
    if args.lock:
        path = lock_path(args.lock, repo)
        if path is None:
            return 1
        print(path)
        return 0
    states = describe(repo)
    if args.json:
        print(json.dumps([state._asdict() for state in states], default=str))
    else:
        for state in states:
            running = '-' if state.alive is None else str(int(state.alive))
            print(f'{state.name}\t{state.lock if state.lock is not None else "-"}'
                  f'\t{int(state.enabled)}\t{running}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
