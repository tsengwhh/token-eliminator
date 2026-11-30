#!/usr/bin/env python3
#: role: internal
"""Prune spent PUSH-leg transcripts from `~/.claude/projects/*/*.jsonl`."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

CLAUDE_HOME = Path.home() / '.claude'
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
                        help=argparse.SUPPRESS)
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
