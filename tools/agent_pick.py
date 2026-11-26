#!/usr/bin/env python3
#: usage: ./.protocol/tools/agent_pick.py [--json]
#: role: cli, lib
"""Choose PUSH agents by recent weighted deficit and available quota."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import agy_quota
except ImportError:
    agy_quota = None  # minimal test trees copy only claude/codex quota tools
import claude_quota
import codex_quota
from decider_select import SUPPORTED, quota_reason
import protocol_config
from protocol_roots import repo_root
from push_state import push_state_dir

PUSH_SUPPORTED = ('claude', 'codex', 'agy')


def pick(records, quotas, weights, *, min_quota=protocol_config.DEFAULT_MIN_QUOTA_PERCENT) -> tuple[str | None, list[str]]:
    """Pure selection. Unlike decider selection, unknown quota permits PUSH:
    dispatch failures already have a separate rate_limit recovery path.
    """
    reasons = []
    eligible = {}
    for agent, weight in weights.items():
        reason = quota_reason(agent, quotas[agent], min_quota, unknown_allowed=True)
        if reason is not None:
            reasons.append(f'{agent}：{reason}')
        else:
            eligible[agent] = weight
    if not eligible:
        return None, reasons
    recent = sorted(records, key=lambda r: r.started_at or 0)[-20:]
    counts = Counter(r.agent for r in recent)
    n = len(recent)
    total = sum(eligible.values())
    def score(agent):
        deficit = eligible[agent] / total * (n + 1) - counts[agent]
        return (-deficit, -eligible[agent], agent)
    return min(eligible, key=score), reasons


def history(directory=None):
    """Read every started leg, including repeated runs of the same stage."""
    directory = directory if directory is not None else push_state_dir(repo_root())
    found = {}
    for path in directory.glob('*.record'):
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'started':
                continue
            attrs = dict(f.split('=', 1) for f in fields[4:] if '=' in f)
            try:
                stamp = datetime.fromisoformat(fields[0]).timestamp()
            except ValueError:
                continue
            run = attrs.get('run', line)
            found[run] = SimpleNamespace(started_at=stamp, agent=attrs.get('agent', 'claude'))
    return list(found.values())


def fetch_quotas(agents) -> dict:
    """One quota (or the exception that fetching raised) per agent."""
    sources = {'codex': codex_quota, 'claude': claude_quota, 'agy': agy_quota}
    quotas = {}
    for agent in agents:
        try:
            source = sources[agent]
            if source is None:
                raise ImportError(f'{agent}_quota 模組不存在')
            quotas[agent] = source.fetch_quota()
        except Exception as error:
            quotas[agent] = error
    return quotas


def choose():
    weights = protocol_config.configured('push_agent_weights', {'codex': 8, 'claude': 2})
    quotas = fetch_quotas(weights)
    return pick(history(), quotas, weights,
                min_quota=protocol_config.configured('decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    agent, reasons = choose()
    if args.json:
        print(json.dumps({'agent': agent, 'reasons': reasons}, ensure_ascii=False))
    else:
        for reason in reasons:
            print(reason)
        print(f'選擇實作端：{agent}' if agent else '沒有可用的 agent')
    return 0 if agent else 1


if __name__ == '__main__':
    sys.exit(main())
