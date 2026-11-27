#!/usr/bin/env python3
#: usage: ./.protocol/tools/decider_select.py
#: role: cli, lib
"""Choose a decider by configured weights or candidate order, requiring known quota."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


from datetime import datetime
from types import SimpleNamespace
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import agy_quota
except ImportError:
    agy_quota = None
import claude_quota
import codex_quota
import protocol_config
import legs_tsv
from protocol_roots import repo_root
from repo_scope import repo_scope_id

SUPPORTED = ('claude', 'codex', 'agy')
CACHE_SECONDS_DEFAULT = 600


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


def _cache_path() -> Path:
    if os.environ.get('DECIDER_QUOTA_CACHE'):
        return Path(os.environ['DECIDER_QUOTA_CACHE'])
    base = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    return base / f'claude-decider-select-{repo_scope_id(repo_root())}' / 'quota-cache.json'


def _cache_ttl() -> float:
    return float(os.environ.get('DECIDER_QUOTA_CACHE_SECONDS', CACHE_SECONDS_DEFAULT))


def _read_cache() -> dict:
    try:
        data = json.loads(_cache_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _store_quota(agent: str, quota) -> None:
    """Atomically record a successful reading; a failed write only loses the cache."""
    path = _cache_path()
    data = _read_cache()
    data[agent] = {'fetched_at': time.time(), 'quota': quota}
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data))
        os.replace(tmp, path)
    except OSError:
        pass


def _cached_quota(agent: str):
    """Return (age_seconds, quota) for a reading within the TTL, else None."""
    entry = _read_cache().get(agent)
    if not isinstance(entry, dict) or not isinstance(entry.get('quota'), dict):
        return None
    fetched_at = entry.get('fetched_at')
    if not isinstance(fetched_at, (int, float)):
        return None
    age = time.time() - fetched_at
    return (age, entry['quota']) if age <= _cache_ttl() else None


def _quota(agent, reasons):
    try:
        source = {'claude': claude_quota, 'codex': codex_quota, 'agy': agy_quota}[agent]
        if source is None:
            raise ImportError(f'{agent}_quota 模組不存在')
        quota = source.fetch_quota()
    except Exception as error:
        cached = _cached_quota(agent)
        if cached is None:
            return error
        age, quota = cached
        reasons.append(f'{agent}：沿用 {age:.0f} 秒前的額度讀數（本次查詢失敗：{error}）')
    else:
        _store_quota(agent, quota)
    return quota


def _history():
    records = []
    for row in legs_tsv.rows(legs_tsv.legs_path(repo_root())):
        if row.stage != 'decider-turn':
            continue
        try:
            stamp = datetime.fromisoformat(row.ts).timestamp()
        except ValueError:
            continue
        records.append(SimpleNamespace(started_at=stamp, agent=row.get('agent', 'claude')))
    return records


def choose() -> tuple[str | None, list[str]]:
    weights = protocol_config.configured('decider_agent_weights', {})
    min_quota = protocol_config.configured('decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT)
    reasons = []
    if weights:
        from agent_pick import pick
        weights = {a: w for a, w in weights.items() if a in SUPPORTED}
        quotas = {agent: _quota(agent, reasons) for agent in weights}
        selected, excluded = pick(_history(), quotas, weights, min_quota=min_quota, unknown_allowed=False)
        return selected, reasons + excluded
    allowed = protocol_config.configured('decider_agents', ('codex', 'claude'))
    for agent in allowed:
        quotas = {agent: _quota(agent, reasons)} if agent in SUPPORTED else {}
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
