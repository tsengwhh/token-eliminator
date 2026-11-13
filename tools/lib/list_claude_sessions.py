#!/usr/bin/env python3
#: role: lib
"""Who else is working in this repo right now.

`git worktree list` does not answer this. A session can be live without holding a
worktree — that happened on 2026-08-02, where checking worktrees alone suggested a
single session while a second one was active, and only `ps` revealed it.

Claude Code keeps a live registry instead: one file per running process under
`~/.claude/sessions/<pid>.json`, removed when the process exits.

The name in that file is NOT the one shown in the panel. It is derived from the
working directory (`nameSource: "derived"`) and never changes when you rename a
session. Renaming appends a record to the session's own transcript:

    {"type": "custom-title", "customTitle": "小幫手2號"}

so the display name has to be read from there, taking the last such record because
a session can be renamed repeatedly. Reading only the registry reports a stale
auto-generated name and looks like nothing was ever renamed.

Usage: python tools/lib/list_claude_sessions.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CLAUDE_HOME = Path.home() / '.claude'


def _transcripts() -> dict[str, Path]:
    """Session id -> transcript path, across every project directory.

    A session's transcript moves with its working directory, so a session that
    entered a worktree is filed under the worktree's project slug, not the repo's.
    """
    return {path.stem: path for path in CLAUDE_HOME.glob('projects/*/*.jsonl')}


def _custom_title(path: Path) -> str | None:
    """The most recent panel rename, or None if the session was never renamed."""
    title = None
    with path.open(encoding='utf-8') as handle:
        for line in handle:
            if '"custom-title"' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get('type') == 'custom-title':
                title = record.get('customTitle') or title
    return title


def sessions() -> list[dict]:
    transcripts = _transcripts()
    out = []
    for path in sorted(CLAUDE_HOME.glob('sessions/*.json')):
        try:
            entry = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        session_id = str(entry.get('sessionId') or '')
        transcript = transcripts.get(session_id)
        title = _custom_title(transcript) if transcript else None
        out.append(
            {
                'name': title or f"{entry.get('name')} (derived)",
                'renamed': title is not None,
                'pid': int(entry.get('pid') or 0),
                'session_id': session_id,
                'cwd': str(entry.get('cwd') or ''),
                'alive': Path(f"/proc/{entry.get('pid')}").exists(),
            }
        )
    return out


def ancestor_pids(start: int | None = None) -> set[int]:
    """Every pid from `start` (default: this process) up to init, via /proc.

    A tool invoked by an agent runs inside that session's shell, so the session's
    own pid is somewhere up this chain. That is how `--me` answers "which of these
    am I" without anyone having to be told their own name -- and a session that
    has to ask its own name is a session that will mount the wrong inbox.

    `start` exists so the same walk answers a second question: which session a
    *watcher* belongs to. `roster.slots_held_here()` uses it to tell a slot this
    session holds from one another session holds, and the two answers have to come
    from one implementation -- two derivations of "who am I" is how issues/11
    happened (session-workflow/issues/18).
    """
    return set(ancestor_chain(start))


def ancestor_chain(start: int | None = None) -> list[int]:
    """The same walk, in order, nearest first.

    Order matters to exactly one caller and it matters a lot: `roster.session_pid`
    has to pick the *nearest* client process, because Codex started from a shell
    inside a Claude session has both up its chain and the slot belongs to the one
    running the tool (`two-clients/issues/01`). A set cannot say which is nearer.

    One walk, two shapes -- `ancestor_pids` is this with the order thrown away.
    Two implementations of "who am I" is how `session-workflow/issues/11`
    happened, so the duplication is refused here rather than debated later.
    """
    chain: list[int] = []
    seen: set[int] = set()
    pid = os.getpid() if start is None else start
    while pid > 1 and pid not in seen:
        chain.append(pid)
        seen.add(pid)
        try:
            stat = Path(f'/proc/{pid}/stat').read_text()
        except OSError:
            break
        # Field 4 is ppid, but field 2 (comm) may contain spaces or parens, so
        # split after the last ')'.
        try:
            pid = int(stat[stat.rindex(')') + 1:].split()[1])
        except (ValueError, IndexError):
            break
    return chain


#: The three things `--me` can print instead of a panel name.
#:
#: `stop_gate.sh` matches these literally to tell a diagnostic apart from a name
#: (`issues/65`): a sentence it fails to recognise becomes `ME`, which makes
#: `INBOXES` non-empty, which skips the identity block entirely -- so the process
#: that could not be identified is told nothing at all, which is the defect that
#: ticket removed. They live here because this tool owns the wording;
#: `tests/test_identity_causes_are_not_silent.py` asserts the gate carries it.
NO_SESSIONS = 'No Claude Code sessions registered.'
ANCESTRY_FAILURE = 'Could not identify this session from its process ancestry.'
NO_PANEL_NAME_PREFIX = 'This session has no panel name yet '


def main() -> int:
    rows = sessions()
    if not rows:
        print(NO_SESSIONS)
        return 0

    if '--me' in sys.argv[1:]:
        chain = ancestor_pids()
        mine = [row for row in rows if row['pid'] in chain]
        if not mine:
            print(ANCESTRY_FAILURE, file=sys.stderr)
            return 1
        # Only a name a human chose. The registry's derived name exists from the
        # first millisecond, so without this check `--me` answers confidently at
        # startup with something like `20260223-ftp-trainning-f9` -- and a session
        # that mounts an inbox under that name listens to a channel nobody ever
        # addresses. Silence is the failure mode, which is the worst kind here.
        # Measured 2026-08-07: the same session reported the derived name at
        # `startup` and `小幫手3號` forty seconds later at `resume`.
        if not mine[0]['renamed']:
            print(
                f"{NO_PANEL_NAME_PREFIX}(registry still reports the "
                f"derived name {mine[0]['name']!r}).",
                file=sys.stderr,
            )
            return 1
        print(mine[0]['name'])
        return 0

    width = max(len(row['name']) for row in rows)
    for row in rows:
        mark = '●' if row['alive'] else '○'
        print(f"{mark} {row['name']:<{width}}  pid={row['pid']:<7} {row['session_id'][:8]}  {row['cwd']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
