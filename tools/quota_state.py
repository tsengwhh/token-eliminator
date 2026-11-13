#!/usr/bin/env python3
#: role: internal, lib
"""Is the usage limit out right now, and when does it reset? (`issues/246`)

`--json` prints {"limited", "resets_at", "source", "text"}. Two readable sources,
both already on disk: the dispatcher's `paused_until` flag (`issues/241`) and the
last assistant entry of THIS session's transcript. It never asks the account for
a percentage -- it only reports "already hit" (`issues/99`).

`parse_resets_at` lives here and `push_driver` imports it: one parser, not two.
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
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()

import board_model  # noqa: E402

_RESET_RE = re.compile(r'(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*\(([^)]+)\)', re.IGNORECASE)
_FALLBACK_BACKOFF = 15 * 60


def parse_resets_at(text: str, now: float) -> float:
    """`issues/241`: "10:40pm (Asia/Taipei)" -> epoch of the next occurrence of
    that wall-clock time in that zone; unparsable -> now + 15 minutes."""
    found = _RESET_RE.search(text or '')
    if found:
        try:
            zone = ZoneInfo(found.group(4).strip())
            hour = int(found.group(1)) % 12 + (12 if found.group(3).lower() == 'pm' else 0)
            local = datetime.fromtimestamp(now, zone)
            target = local.replace(hour=hour, minute=int(found.group(2) or 0),
                                   second=0, microsecond=0)
            if target <= local:
                target += timedelta(days=1)
            return target.timestamp()
        except (ValueError, KeyError, OSError):
            pass
    return now + _FALLBACK_BACKOFF


def _epoch(stamp: str) -> float | None:
    try:
        return datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone(
            timezone.utc).timestamp()
    except (ValueError, AttributeError):
        return None


def last_assistant(path: Path) -> dict | None:
    """The last line of the transcript whose `type` is `assistant`."""
    last = None
    try:
        with path.open(encoding='utf-8', errors='replace') as handle:
            for line in handle:
                if '"assistant"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get('type') == 'assistant':
                    last = record
    except OSError:
        return None
    return last


def session_transcript(claude_home: Path | None = None, pid: int | None = None) -> Path | None:
    """This session's transcript: nearest client pid up the ancestry ->
    `sessions/<pid>.json` sessionId -> `projects/*/<id>.jsonl`."""
    import list_claude_sessions
    import roster
    if claude_home is not None:
        list_claude_sessions.CLAUDE_HOME = claude_home
    home = list_claude_sessions.CLAUDE_HOME
    pid = pid or roster.session_pid()
    if not pid:
        return None
    try:
        entry = json.loads((home / 'sessions' / f'{pid}.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return list_claude_sessions._transcripts().get(str(entry.get('sessionId') or ''))


def _from_transcript(path: Path | None, now: float) -> tuple[float, str] | None:
    record = last_assistant(path) if path else None
    if not record or record.get('error') != 'rate_limit':
        return None
    try:
        text = str(record['message']['content'][0]['text'])
    except (KeyError, IndexError, TypeError):
        text = ''
    # Anchored at when the limit was hit, not at `now`: "resets 10:40pm" read
    # after 10:40pm would otherwise roll to tomorrow and claim a limit that ended.
    hit = _epoch(str(record.get('timestamp') or '')) or now
    resets_at = parse_resets_at(text, hit)
    return (resets_at, text) if resets_at > now else None


def quota_state(now: float, repo: Path = REPO, transcript: Path | None = None) -> dict:
    found: list[tuple[float, str, str]] = []
    # `issues/339`: Claude's own pause flag (`paused_until.claude`, written by reap()
    # since `issues/335`) and the legacy agent-less flag both mean Claude is limited.
    # Other agents' flags (codex) do not: they never stop Claude answering Telegram.
    paused_by_agent = board_model.read_paused_agents(repo, now=now)
    paused = max(paused_by_agent.get('claude', 0.0),
                 paused_by_agent.get(board_model.LEGACY_PAUSE_KEY, 0.0))
    if paused > now:
        found.append((paused, 'push_driver', ''))
    hit = _from_transcript(transcript, now)
    if hit:
        found.append((hit[0], 'session', hit[1]))
    if not found:
        return {'limited': False, 'resets_at': None, 'source': None, 'text': None}
    resets_at, source, text = max(found, key=lambda item: item[0])
    return {'limited': True, 'resets_at': resets_at, 'source': source,
            'text': text or None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--now', type=float, default=None)
    parser.add_argument('--repo', type=Path, default=REPO)
    parser.add_argument('--transcript', default=None,
                        help="transcript path; '' means none (tests); default: this session's")
    parser.add_argument('--claude-home', type=Path, default=None)
    args = parser.parse_args(argv)
    now = time.time() if args.now is None else args.now
    if args.transcript is None:
        transcript = session_transcript(args.claude_home)
    else:
        transcript = Path(args.transcript) if args.transcript else None
    state = quota_state(now, args.repo, transcript)
    print(json.dumps(state, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
