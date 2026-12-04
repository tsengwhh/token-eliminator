#!/usr/bin/env python3
#: usage: ./.protocol/tools/agent_pick.py [--stage implement|review|close|triage] [--exclude <agent>] [--launch] [--preferred <agent>] [--manual] [--json]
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
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import agy_quota
except ImportError:
    agy_quota = None
import claude_quota
import codex_quota
from decider_select import SUPPORTED, quota_reason
import protocol_config
from protocol_roots import repo_root
from push_state import push_state_dir

PUSH_SUPPORTED = ('claude', 'codex', 'agy')


def agy_fallback_model(quota, *, min_quota, stage='implement', header_model='',
                       fallback_model=None) -> str | None:
    """Select the third-party model only for unpinned implementation legs."""
    if fallback_model is None:
        import protocol_config
        fallback_model = protocol_config.configured('agy_fallback_model', 'claude-sonnet-5-5-medium')
    if stage != 'implement' or header_model or not fallback_model or isinstance(quota, Exception):
        return None
    if not isinstance(quota, dict) or agy_quota is None:
        return None
    gemini = agy_quota.pool_remaining(quota, 'gemini')
    third = agy_quota.pool_remaining(quota, '3p')
    if (gemini is None or gemini < min_quota) and third is not None and third >= min_quota:
        return fallback_model
    return None


def _effective_weight(weight: int, quota) -> float:
    """Scale configured weight by remaining quota; unknown quota falls back to raw weight."""
    if isinstance(quota, Exception):
        return float(weight)
    remaining = max(0.0, 100.0 - max(quota['five_hour']['used_percent'], quota['weekly']['used_percent']))
    return weight * (remaining / 100.0)


def pick(records, quotas, weights, *,
         min_quota=protocol_config.DEFAULT_MIN_QUOTA_PERCENT,
         exclude=(), unknown_allowed=True, agy_fallback_model_name='') -> tuple[str | None, list[str]]:
    """Pure selection by deficit weighted by remaining quota, with soft exclusion.
    Unlike decider selection, unknown quota permits PUSH by default:
    dispatch failures already have a separate rate_limit recovery path."""
    reasons = []
    eligible = {}
    effective_quotas = dict(quotas)
    for agent, weight in weights.items():
        if weight <= 0:
            continue
        reason = quota_reason(agent, quotas[agent], min_quota, unknown_allowed=unknown_allowed)
        if agent == 'agy' and agy_fallback_model_name and not isinstance(quotas[agent], Exception):
            if agy_fallback_model(quotas[agent], min_quota=min_quota,
                                  fallback_model=agy_fallback_model_name):
                remaining = agy_quota.pool_remaining(quotas[agent], '3p')
                effective_quotas[agent] = {
                    'five_hour': {'used_percent': 100 - remaining},
                    'weekly': {'used_percent': 100 - remaining},
                }
                reason = None
            elif reason is not None:
                gemini = agy_quota.pool_remaining(quotas[agent], 'gemini')
                third = agy_quota.pool_remaining(quotas[agent], '3p')
                reason = f'Gemini 剩 {gemini}% / 3p 剩 {third}% < {min_quota}%'
        if reason is not None:
            reasons.append(f'{agent}：{reason}')
        else:
            eligible[agent] = weight
    if not eligible:
        return None, reasons
    excluded = {a.lower() for a in exclude if a}
    pool = {agent: weight for agent, weight in eligible.items() if agent.lower() not in excluded}
    if not pool:
        pool = eligible
    effective = {agent: _effective_weight(weight, effective_quotas[agent]) for agent, weight in pool.items()}
    total = sum(effective.values())
    if total <= 0:
        effective = {agent: float(weight) for agent, weight in pool.items()}
        total = sum(effective.values())
    recent = sorted(records, key=lambda r: r.started_at or 0)[-20:]
    counts = Counter(r.agent for r in recent)
    n = len(recent)
    def score(agent):
        deficit = effective[agent] / total * (n + 1) - counts[agent]
        return (-deficit, -effective[agent], -pool[agent], agent)
    return min(pool, key=score), reasons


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


def _choose_resolved(policy, *, exclude=(), records=None, quotas=None):
    if policy.error or policy.wait_reason:
        return None, [policy.error or policy.wait_reason]
    stage = policy.role
    weights = {agent: policy.weights[agent] for agent in policy.candidates}
    if stage == 'review' and not protocol_config.configured('review_cross_agent', True):
        exclude = ()
    if quotas is None or any(agent not in quotas for agent in weights):
        quotas = fetch_quotas(weights)
    hist = history() if records is None else list(records)
    return pick(hist, quotas, weights,
                min_quota=protocol_config.configured('decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT),
                exclude=exclude, unknown_allowed=(stage == 'implement'),
                agy_fallback_model_name=(protocol_config.configured(
                    'agy_fallback_model', 'claude-sonnet-5-5-medium') if stage == 'implement' else ''))


def choose(*, stage='implement', exclude=(), records=None, quotas=None):
    """Return the compatible (agent, reasons) pair using strict role policy."""
    if stage not in ('implement', 'review'):
        raise ValueError(f'Unsupported PUSH selection stage: {stage}')
    policy = protocol_config.resolve_role_policies()[stage]
    return _choose_resolved(policy, exclude=exclude, records=records, quotas=quotas)


def launch_choice(stage, preferred=None, *, manual=False, model=""):
    """Re-read policy and admit one launch without transferring manual authority."""
    import time
    import board_model
    import decider_select
    role = stage if stage in ('implement', 'review') else 'decider'
    policy = protocol_config.resolve_role_policies()[role]
    if policy.error:
        return None, [policy.error]
    if preferred is not None:
        if preferred not in PUSH_SUPPORTED:
            return None, [f'不支援的 agent：{preferred}']
        if not manual and preferred not in policy.candidates:
            return None, [f'{preferred}：不在 {role} 正權重池，等待']
        if any((board_model.read_paused_until(repo_root(), agent=name) or 0) > time.time()
               for name in (None, preferred)):
            return None, [f'{preferred}：停派中，等待']
        if role == 'decider':
            if not manual:
                return decider_select.choose(preferred=preferred)
            quota = decider_select._quota(preferred, [])
        else:
            quota = fetch_quotas((preferred,))[preferred]
        minimum = protocol_config.configured('decider_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT)
        reason = quota_reason(preferred, quota, minimum, unknown_allowed=(role == 'implement'))
        if (preferred == 'agy' and stage == 'implement' and
                model.startswith(('claude-', 'gpt-oss-')) and not isinstance(quota, Exception)):
            remaining = agy_quota.pool_remaining(quota, '3p')
            reason = None if remaining is not None and remaining >= minimum else '第三方池額度不足'
        return (None, [f'{preferred}：{reason}']) if reason else (preferred, [])
    if policy.wait_reason:
        return None, [policy.wait_reason]
    if role == 'decider':
        return decider_select.choose()
    return choose(stage=stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', choices=('implement', 'review', 'close', 'triage'), default='implement')
    parser.add_argument('--exclude', action='append', default=[])
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--preferred')
    parser.add_argument('--manual', action='store_true')
    parser.add_argument('--launch', action='store_true')
    parser.add_argument('--launch-model', default='')
    args = parser.parse_args()
    policy = protocol_config.resolve_role_policies()[args.stage if args.stage in ('implement', 'review') else 'decider']
    agent, reasons = (launch_choice(args.stage, args.preferred, manual=args.manual, model=args.launch_model)
                      if args.launch or args.stage in ('close', 'triage')
                      else _choose_resolved(policy, exclude=args.exclude))
    if args.json:
        print(json.dumps({'agent': agent, 'reasons': reasons, 'policy': asdict(policy)}, ensure_ascii=False))
    else:
        print(f'{policy.role} 政策來源：{policy.source}；候選：{list(policy.candidates)}')
        for reason in reasons:
            print(reason)
        print(f'選擇實作端：{agent}' if agent else '沒有可用的 agent')
    return 0 if agent else 1


if __name__ == '__main__':
    sys.exit(main())
