#!/usr/bin/env python3
#: role: internal
"""Prune spent PUSH-leg transcripts from `~/.claude/projects/*/*.jsonl`.

`session-workflow/issues/189`: a PUSH leg (`push_one.sh`) is a one-shot
session whose transcript never disappears on its own -- 2026-08-30 measured
509 of 644 stored sessions on this machine (79%, 331 MB) as spent PUSH legs,
deletable only one at a time in the panel.

`--apply` is deletion; `stop_gate.sh` runs it once a day for the decider
(`issues/213`). Not at leg end -- an auto-clean there would delete the
evidence at the exact moment someone needs it to see why a leg got stuck
(`issues/188`'s lesson, same shape: automatic cleanup erases the ability to
notice a problem). A daily sweep on the decider's own Stop hook is a
different moment: any leg still running is untouched (criterion 2 below),
and the same never-blocks-the-turn shape as `sweep_worktrees.sh` applies.

A transcript qualifies only when all three hold (conjunction, Decision two):

1. its first `type: "user"` record's text starts with a shared protocol prompt
   marker: the PUSH marker in `push_prompt_marker.txt` (the file `push_one.sh`
   reads) or the decider marker in `decider_prompt_marker.txt` (the file
   `decider_turn.sh` reads), so neither can drift silently out of step
   (`issues/450`).
2. its session id is not currently registered under `~/.claude/sessions/`
   (removed by Claude Code when the process exits; a live client still holds
   it).
3. its mtime is older than `--older-than` days (default 7).

A full-file search for the marker is deliberately not done -- it would also
match a decider transcript that merely quotes or greps the phrase somewhere
in the middle, which is not a PUSH leg (see the ticket's Decision two).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

CLAUDE_HOME = Path.home() / '.claude'
# PUSH legs first, decider turns second (issues/450). Each file is the one the
# script that writes that opening line reads, so the two cannot drift apart.
MARKER_FILES = (
    Path(__file__).resolve().parent / 'push_prompt_marker.txt',
    Path(__file__).resolve().parent / 'decider_prompt_marker.txt',
)
DEFAULT_OLDER_THAN_DAYS = 7


def load_marker() -> str:
    return MARKER_FILES[0].read_text(encoding='utf-8').rstrip('\n')


def load_markers() -> tuple[str, ...]:
    return tuple(path.read_text(encoding='utf-8').rstrip('\n') for path in MARKER_FILES)


def _first_user_text(path: Path) -> str | None:
    try:
        with path.open(encoding='utf-8') as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get('type') != 'user':
                    continue
                message = record.get('message') or {}
                content = message.get('content')
                if isinstance(content, list):
                    return ''.join(
                        part.get('text', '') for part in content if isinstance(part, dict)
                    )
                if isinstance(content, str):
                    return content
                # issues/191 (2): a record whose content is neither a list nor
                # a string (e.g. a dict) used to be returned as-is, and
                # `text.startswith(marker)` in candidates() blew up on it --
                # aborting the whole scan mid-batch. Say so and skip this one.
                print(f'SKIP {path}: 第一則 user 訊息的 content 不是文字（{type(content).__name__}）',
                      file=sys.stderr)
                return None
    except OSError:
        return None
    return None


def _live_session_ids(claude_home: Path) -> set[str]:
    ids: set[str] = set()
    for path in claude_home.glob('sessions/*.json'):
        try:
            entry = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        session_id = entry.get('sessionId')
        if session_id:
            ids.add(str(session_id))
    return ids


def candidates(*, older_than_days: int, now: float | None = None,
                claude_home: Path = CLAUDE_HOME) -> list[dict]:
    markers = load_markers()
    live = _live_session_ids(claude_home)
    cutoff = (now if now is not None else time.time()) - older_than_days * 86400
    out = []
    # One level under `projects/`: `projects/*/*.jsonl`, not `projects/**/*.jsonl`.
    # A subagent's transcript lives one level deeper
    # (`projects/*/*/subagents/*.jsonl`) and is explicitly out of scope --
    # it never appears in the panel, and it is evidence for something else.
    for path in claude_home.glob('projects/*/*.jsonl'):
        session_id = path.stem
        if session_id in live:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        if stat.st_mtime >= cutoff:
            continue
        text = _first_user_text(path)
        if not text or not text.startswith(markers):
            continue
        out.append({
            'path': path,
            'mtime': stat.st_mtime,
            'size': stat.st_size,
            'preview': text[:60],
        })
    return out


def _format_row(row: dict) -> str:
    stamp = time.strftime('%Y-%m-%d %H:%M', time.localtime(row['mtime']))
    return f"{stamp}  {row['size']:>10}  {row['path']}  {row['preview']}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='.protocol/tools/prune_push_sessions.sh', description=__doc__)
    parser.add_argument('--apply', action='store_true',
                        help='刪除 dry-run 列出的那些檔案（預設只列不刪）')
    parser.add_argument('--older-than', type=int, default=DEFAULT_OLDER_THAN_DAYS,
                        help=f'只列 mtime 早於這麼多天前的（預設 {DEFAULT_OLDER_THAN_DAYS}）')
    parser.add_argument('--claude-home', type=Path, default=None,
                        help=argparse.SUPPRESS)  # tests point this at a fake tree
    args = parser.parse_args(argv)

    claude_home = args.claude_home if args.claude_home is not None else CLAUDE_HOME
    rows = candidates(older_than_days=args.older_than, claude_home=claude_home)
    rows.sort(key=lambda row: row['mtime'])

    for row in rows:
        print(_format_row(row))

    total_bytes = sum(row['size'] for row in rows)
    if args.apply:
        deleted = 0
        freed = 0
        for row in rows:
            try:
                row['path'].unlink()
            except OSError as exc:
                # issues/191 (3): a file that can't be deleted used to vanish
                # from the output with no trace, and "刪除 N 條" gave no way
                # to tell whether N counted it.
                print(f"刪不掉 {row['path']} :: {exc}")
                continue
            deleted += 1
            freed += row['size']
        print(f"刪除 {deleted} 條，釋出 {freed} bytes")
    else:
        print(f"{len(rows)} 條，共 {total_bytes} bytes（dry-run，--apply 才會刪除）")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
