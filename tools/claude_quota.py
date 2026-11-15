#!/usr/bin/env python3
#: role: cli, lib
"""Read Claude's quota via `claude -p /usage`; the command never calls a model."""
from __future__ import annotations

import json
import os
import re
import subprocess


def fetch_quota() -> dict:
    command = [os.environ.get('CLAUDE_BIN', 'claude'), '-p', '/usage', '--output-format', 'json',
               '--no-session-persistence']
    # `claude -p` waits for stdin to close; a caller started from a terminal would
    # hand it the tty and every query would time out.
    result = subprocess.run(command, capture_output=True, text=True, timeout=30,
                            stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise RuntimeError(f'claude exit {result.returncode}')
    try:
        data = json.loads(result.stdout)
        text = data.get('result', '')
    except Exception as exc:
        raise RuntimeError(f'failed to parse claude output: {exc}') from exc

    session_match = re.search(r'Current session: (\d+)% used(?: · resets (.+))?', text)
    week_match = re.search(r'Current week \(all models\): (\d+)% used(?: · resets (.+))?', text)
    if not session_match or not week_match:
        raise RuntimeError(f'could not parse quota lines from: {text[:200]}')

    return {
        'five_hour': {
            'used_percent': int(session_match.group(1)),
            'resets_text': (session_match.group(2) or '').strip(),
        },
        'weekly': {
            'used_percent': int(week_match.group(1)),
            'resets_text': (week_match.group(2) or '').strip(),
        },
        'source': 'claude /usage',
    }


if __name__ == '__main__':
    print(json.dumps(fetch_quota(), ensure_ascii=False, indent=2))
