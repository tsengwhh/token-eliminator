#!/usr/bin/env python3
#: usage: ./tools/decider_select.py
#: role: cli, lib
"""Choose the first supported decider with enough known quota."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_quota
import codex_quota
import protocol_config

SUPPORTED = ('claude', 'codex')


def quota_reason(agent: str, quota, min_quota: float, *, unknown_allowed=False) -> str | None:
    """Shared quota exclusion; PUSH alone permits unavailable quota."""
    if isinstance(quota, Exception):
        return None if unknown_allowed else f'額度未知：{quota}'
    if agent == 'codex' and quota.get('reached') is not None:
        return f"已到上限：{quota['reached']}"
    remaining = 100 - max(quota['five_hour']['used_percent'], quota['weekly']['used_percent'])
    return None if remaining >= min_quota else f'剩 {remaining:g}% < {min_quota:g}%'


def select(quotas: dict, allowed, min_quota: float) -> tuple[str | None, list[str]]:
    reasons = []
    for agent in allowed:
        if agent not in SUPPORTED:
            reason = '不支援的 agent'
        else:
            quota = quotas[agent]
            reason = quota_reason(agent, quota, min_quota)
            if reason is None:
                return agent, reasons
        reasons.append(f'{agent}：{reason}')
    return None, reasons


def choose() -> tuple[str | None, list[str]]:
    allowed = protocol_config.configured('decider_agents', ('codex', 'claude'))
    min_quota = protocol_config.configured('decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT)
    reasons = []
    for agent in allowed:
        quotas = {}
        if agent in SUPPORTED:
            try:
                quotas[agent] = {'claude': claude_quota, 'codex': codex_quota}[agent].fetch_quota()
            except Exception as error:
                quotas[agent] = error
        selected, excluded = select(quotas, (agent,), min_quota)
        reasons.extend(excluded)
        if selected is not None:
            return selected, reasons
    return None, reasons


def main() -> int:
    agent, reasons = choose()
    for reason in reasons:
        print(reason)
    print(f'選擇裁決端：{agent}' if agent is not None else '沒有有額度的裁決端')
    return 0 if agent is not None else 1


if __name__ == '__main__':
    sys.exit(main())
