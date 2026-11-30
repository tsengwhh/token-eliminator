#!/usr/bin/env python3
#: role: cli, lib
"""Read agy's quota pools via `agy -p /usage`; the command never calls a model."""
import datetime as dt
import json
import os
import subprocess


def _parse_bucket(bucket: dict) -> dict:
    """issues/660: a `disabled` bucket (the 5h one once the weekly pool is out)
    has no `reset_time`; it parses with `resets_at=None` and is marked disabled."""
    epoch = None
    if bucket.get('reset_time'):
        reset = dt.datetime.fromisoformat(bucket['reset_time'].replace('Z', '+00:00'))
        epoch = int(reset.timestamp())
    parsed = {
        'remaining_percent': round(bucket['remaining_fraction'] * 100),
        'resets_at': epoch if epoch and epoch > 0 else None,
    }
    if bucket.get('disabled'):
        parsed['disabled'] = True
    return parsed


def pool_remaining(quota: dict, pool: str) -> float | None:
    """Return the tighter window of the requested quota pool."""
    for group in quota.get('groups', []):
        gemini = 'gemini' in group['name'].lower()
        if (pool == 'gemini' and gemini) or (pool == '3p' and not gemini):
            weekly = group.get('weekly') or group
            values = [bucket['remaining_percent'] for bucket in
                      (group.get('five_hour', {}), weekly)
                      if 'remaining_percent' in bucket and not bucket.get('disabled')]
            return min(values) if values else None
    return None


def fetch_quota():
    command = [os.environ.get('AGY_BIN', 'agy'), '-p', '/usage', '--output-format', 'json']
    result = subprocess.run(command, capture_output=True, text=True, timeout=20,
                            stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise RuntimeError(f'agy exit {result.returncode}')
    groups = []
    for group in json.loads(result.stdout)['command']['data']['groups']:
        buckets = group.get('buckets') or []
        by_window = {b.get('window'): _parse_bucket(b) for b in buckets if b.get('window')}
        weekly = by_window.get('weekly') or (_parse_bucket(buckets[0]) if buckets else None)
        five_hour = by_window.get('5h')
        entry = {
            'name': group['name'],
            'remaining_percent': weekly['remaining_percent'] if weekly else 100,
            'resets_at': weekly['resets_at'] if weekly else None,
        }
        if weekly is not None:
            entry['weekly'] = weekly
        if five_hour is not None:
            entry['five_hour'] = five_hour
        groups.append(entry)
    primary = next((g for g in groups if 'gemini' in g['name'].lower()), None)
    if primary is None and groups:
        primary = min(groups, key=lambda g: g['remaining_percent'])
    five_src = primary.get('five_hour') if primary else None
    if five_src and five_src.get('disabled'):
        five_src = None
    week_src = (primary.get('weekly') or primary) if primary else None
    return {
        'groups': groups,
        'five_hour': {
            'used_percent': 100 - five_src['remaining_percent'] if five_src else 0,
            'resets_at': five_src['resets_at'] if five_src else None,
        },
        'weekly': {
            'used_percent': 100 - week_src['remaining_percent'] if week_src else 0,
            'resets_at': week_src['resets_at'] if week_src else None,
        },
    }


if __name__ == '__main__':
    print(json.dumps(fetch_quota(), ensure_ascii=False, indent=2))
