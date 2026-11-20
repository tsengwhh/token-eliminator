#!/usr/bin/env python3
#: role: cli
"""Give the person who kills a PUSH leg on purpose a place to write that down.

`session-workflow/issues/127`. `PushRun.ending_unknown`'s own docstring is right
that a run's `.record` cannot tell a kill from a crash -- both leave the same
trace, a `started` line and no `finished` one. But the person holding the
terminal *does* know, and until this tool existed the only way to write it down
was a hand edit of the `.record` file -- which is how `issues/111`'s stuck review
leg actually got cleared off the board. This does that one edit, guarded the way
a hand edit never is:

  * refuses a run whose lock is still held (design point 3 -- a live run is not
    this tool's business, and "make the board look better" is not a reason to
    touch one)
  * never invents `wall=` or `total_cost_usd=` (design point 2 -- unknown stays
    unknown rather than being written as zero)
  * leaves `PushRun.ending_unknown`'s criterion untouched (design point 4): this
    only ever supplies the same `finished` line a clean exit would have written,
    it does not change what counts as "ended cleanly"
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
import sys
from datetime import datetime
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from protocol_roots import repo_root  # noqa: E402
from push_state import push_state_dir  # noqa: E402
import roster  # noqa: E402


class RecordKillError(Exception):
    """A run this tool refuses to touch, or cannot find."""


def _find_started(directory: Path, run_id: str) -> tuple[Path, str, str] | None:
    """The `.record` file, ticket and stage for `run_id`'s own `started` line.

    Scans every `*.record` file rather than guessing the filename from `run_id`:
    `push_one.sh` names the file after the run id with `tr '/.' '--'` applied,
    but nothing here should have to re-derive that mangling to find the file --
    `board.py`'s own `_push_records` reads this way for the same reason.
    """
    try:
        names = sorted(p.name for p in directory.iterdir())
    except OSError:
        return None
    for name in names:
        if not name.endswith('.record'):
            continue
        path = directory / name
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'started':
                continue
            if f'run={run_id}' in fields:
                return path, fields[1], fields[2]
    return None


def _already_finished(path: Path, run_id: str) -> bool:
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        fields = line.split('\t')
        if len(fields) < 4 or fields[3] != 'finished':
            continue
        if f'run={run_id}' in fields:
            return True
    return False


def record_kill(run_id: str, reason: str, *, directory: Path | None = None) -> str:
    """Append a `finished` line for `run_id` saying it was killed by `reason`.

    Returns the `terminal_reason` value written. Raises `RecordKillError` --
    and writes nothing -- when `run_id` cannot be found, already has a
    `finished` line, or its lock is still held by somebody.
    """
    directory = directory or push_state_dir(repo_root())
    found = _find_started(directory, run_id)
    if found is None:
        raise RecordKillError(f'找不到 run={run_id} 的 started 行（{directory}）')
    path, ticket, stage = found
    if _already_finished(path, run_id):
        raise RecordKillError(f'run={run_id} 已經有 finished 行了，不要重複記')

    # The same slug `push_one.sh` names the lock after (`TICKET-STAGE`, `/` and
    # `.` collapsed to `-`) -- matched here rather than reusing `_ticket_lock_slug`,
    # which takes a repo-relative `Path` and would need the ticket resolved back
    # into one first for no benefit, since the `started` line already carries
    # the exact string `push_one.sh` used.
    slug = f'{ticket}-{stage}'.replace('/', '-').replace('.', '-')
    lock = directory / f'{slug}.lock'
    holders = roster._holders(lock)
    if holders:
        raise RecordKillError(
            f'run={run_id} 的鎖（{lock}）還有人持有（pid {holders}）——這棒還活著，拒絕記錄')

    terminal_reason = f'killed_by_{reason}'
    line = (f'{datetime.now().astimezone().isoformat(timespec="seconds")}'
            f'\t{ticket}\t{stage}\tfinished\trun={run_id}\texit=143'
            f'\tterminal_reason={terminal_reason}\n')
    with path.open('a', encoding='utf-8') as handle:
        handle.write(line)
    return terminal_reason


def main() -> int:
    parser = argparse.ArgumentParser(
        description='替一個被人為終止、自己不會寫 finished 的 PUSH run 補上這一行。')
    parser.add_argument('run_id', help='那一棒的 run id（.record 的 started 行裡的 run=）')
    parser.add_argument('--reason', default='decider',
                        help='誰殺的，寫進 terminal_reason=killed_by_<reason>（預設 decider）')
    args = parser.parse_args()

    try:
        terminal_reason = record_kill(args.run_id, args.reason)
    except RecordKillError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f'已記錄：run={args.run_id} → terminal_reason={terminal_reason}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
