#!/usr/bin/env python3
#: role: cli, lib
"""Read agy's quota pools via `agy -p /usage`; the command never calls a model."""
import datetime as dt
import json
import os
import subprocess


def fetch_quota():
    command = [os.environ.get('AGY_BIN', 'agy'), '-p', '/usage', '--output-format', 'json']
    # `agy -p` waits for stdin to close; a caller started from a terminal would
    # hand it the tty and every query would time out.
    result = subprocess.run(command, capture_output=True, text=True, timeout=20,
                            stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise RuntimeError(f'agy exit {result.returncode}')
    groups = []
    for group in json.loads(result.stdout)['command']['data']['groups']:
        bucket = group['buckets'][0]
        reset = dt.datetime.fromisoformat(bucket['reset_time'].replace('Z', '+00:00'))
        groups.append({'name': group['name'],
                       'remaining_percent': round(bucket['remaining_fraction'] * 100),
                       'resets_at': int(reset.timestamp())})
    return {'groups': groups}


if __name__ == '__main__':
    print(json.dumps(fetch_quota(), ensure_ascii=False, indent=2))
