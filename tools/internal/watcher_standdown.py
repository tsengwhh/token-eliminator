#!/usr/bin/env python3
#: role: internal
"""Watchers that are down on purpose, declared in a file rather than a flag.

`session-workflow/issues/24`. `stop_gate.sh` blocks on three things and two of
them already had an escape hatch -- a ticket becomes `ready-for-human` and
`inbox_scan` stops routing it. A missing watcher had none, so the gate could not
tell "you forgot" from "you stood down on purpose", and during the `issues/20`
rename obeying it would have destroyed the migration's own precondition: the
`coach` slot had to be empty for the cut to be safe.

Three properties this file is shaped by:

  * **It is a file in the repo, not a flag or an environment variable.** A
    declaration that exists only inside one invocation is not a declaration --
    nobody else sees it, and the next session cannot know the stand-down was
    deliberate.
  * **It fails closed.** No expiry, an unparseable one, an expired one, or an
    empty reason all mean "no declaration", and the gate blocks. Forgetting to
    withdraw one is expected, and expiry returning to the blocking state is
    itself the reminder.
  * **It silences the gate, never the diagnosis.** `roster.py` still reports the
    missing watcher as an anomaly and merely adds that it is deliberate. An
    escape hatch that also switched off visibility would be buying the silent
    failure back.
"""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repo_scope  # noqa: E402

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()
DECLARATION_PATH = REPO / '.scratch' / 'WATCHER-STANDDOWN.md'


@dataclass(frozen=True)
class StandDown:
    #: The watcher name as `stop_gate.sh` names it -- `inbox_watch.sh decider`,
    #: `telegram_watch.sh`. Not a slot: `MISSING` is computed per watcher, and an
    #: escape hatch at a coarser grain would cover things nobody declared.
    watcher: str
    until: datetime
    reason: str


def _parse_moment(text: str) -> datetime | None:
    """ISO first, then `date -d`, because the file is written by hand.

    Rejecting `2026-08-09 15:00 +0800` for not being ISO would fail closed and be
    correct, but silently -- the declaration would simply not be there. `date -d`
    is what the ticket names, and accepting both means the common shapes work.
    """
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    try:
        out = subprocess.run(
            ['date', '-d', text, '+%Y-%m-%dT%H:%M:%S%z'],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        return datetime.fromisoformat(out.stdout.strip())
    except ValueError:
        return None


def load(*, now: datetime, path: Path | None = None) -> dict[str, StandDown]:
    """Every declaration still in force, keyed by watcher name.

    Anything malformed is dropped rather than reported: the gate's answer to a
    broken declaration has to be the same as its answer to no declaration, or the
    breakage becomes a way through.
    """
    source = DECLARATION_PATH if path is None else path
    try:
        lines = source.read_text().splitlines()
    except OSError:
        return {}

    live: dict[str, StandDown] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        parts = [part.strip() for part in stripped.split('|')]
        if len(parts) != 3:
            continue
        watcher, when, reason = parts
        # An empty reason is not a declaration. A hatch that costs nothing to
        # write is blank by the second time somebody uses it.
        if not watcher or not reason:
            continue
        until = _parse_moment(when)
        if until is None:
            continue
        # Naive and aware never compare, and mixing them raises rather than
        # lying; `now` comes from one place now, so the file's own format is the
        # only thing that decides which kind this is.
        #
        # No `if now else` here: `now` is required (`issues/41`), and a leftover
        # None-branch reads as if it were still optional -- which is the exact
        # belief the ruling removed from the signature.
        if until.tzinfo != now.tzinfo and until.tzinfo is not None:
            until = until.replace(tzinfo=None) if now.tzinfo is None else until
        if until <= now:
            continue
        live[watcher] = StandDown(watcher=watcher, until=until, reason=reason)
    return live


def describe(watcher: str, *, now: datetime, path: Path | None = None) -> str | None:
    """One clause `roster.py` can append to an anomaly it still reports.

    `now` is required and keyword-only (`session-workflow/issues/41`). It used to
    default to the wall clock, and two callers then forgot to pass it -- each time
    producing a declaration that read as expired while the caller believed it had
    pinned the clock, and each time the symptom was a *missing* clause, which is
    what a session with no declaration looks like. An optional `now` that silently
    falls back is a parameter whose absence cannot be detected; required makes the
    omission a `TypeError` at the call site instead of a wrong answer downstream.
    """
    entry = load(path=path, now=now).get(watcher)
    if entry is None:
        return None
    return (
        f'（`.scratch/WATCHER-STANDDOWN.md` 說這是刻意的，'
        f'到 {entry.until.isoformat()}：{entry.reason}）'
    )


#: The watchers `services.sh` starts and `stop_gate.sh` checks (issues/367).
SERVICES_MANAGED = ('telegram_watch.sh', 'trunk_verify.sh', 'push_driver.py')


def services_stop_marker() -> Path:
    """`$STATE/stopped` exactly as `services.sh` computes it, worktree-safe."""
    result = subprocess.run(
        ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        cwd=Path(__file__).resolve().parent, capture_output=True, text=True, timeout=10,
    )
    main_repo = Path(result.stdout.strip()).parent if result.returncode == 0 and result.stdout.strip() else REPO
    base = os.environ.get('XDG_STATE_HOME') or str(Path.home() / '.local' / 'state')
    return Path(base) / f'claude-services-{repo_scope.repo_scope_id(main_repo)}' / 'stopped'


def services_stopped(watcher: str) -> str | None:
    """`services.sh stop` is standing: no expiry, `start` withdraws it."""
    if watcher not in SERVICES_MANAGED:
        return None
    try:
        return services_stop_marker().read_text().strip()
    except OSError:
        return None


def main() -> int:
    if '--is-down' not in sys.argv:
        for entry in load(now=datetime.now()).values():
            print(f'{entry.watcher} | {entry.until.isoformat()} | {entry.reason}')
        return 0
    index = sys.argv.index('--is-down')
    if index + 1 >= len(sys.argv):
        return 2
    entry = load(now=datetime.now()).get(sys.argv[index + 1])
    if entry is None:
        stopped = services_stopped(sys.argv[index + 1])
        if stopped is None:
            return 1
        print(f'services.sh stop | {stopped}')
        return 0
    print(f'{entry.until.isoformat()} | {entry.reason}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
