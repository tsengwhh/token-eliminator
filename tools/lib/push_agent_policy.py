#: role: lib
"""Role-constrained PUSH selection and quota fallback."""

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import agent_pick
import board_model


def review_exclusion(ticket, records):
    matches = [record for record in records.values() if record.ticket == ticket]
    impl_matches = [record for record in matches if record.stage == 'implement']
    source = impl_matches or matches
    latest = max(source, key=lambda record: record.started_at or 0) if source else None
    return (latest.agent,) if latest and latest.agent else ()


def same_agent_as_implement(ticket: str, agent: str, records) -> bool:
    impl_matches = [record for record in records.values()
                    if record.ticket == ticket and record.stage == 'implement']
    if not impl_matches:
        return False
    latest = max(impl_matches, key=lambda record: record.started_at or 0)
    return bool(agent) and latest.agent == agent


def agent_for(ticket: str, records: dict[str, board_model.PushRecord],
               header: dict[str, str], *, stage: str = 'implement',
               quotas: dict | None = None, fast_fail) -> str | None:
    """Prefer the ticket header, then its latest leg (or soft-exclude the
    implement agent for review), then weighted quota."""
    import protocol_config
    policy = protocol_config.resolve_role_policies()[stage]
    if policy.error or policy.wait_reason:
        print(f'push_driver: {ticket} {policy.error or policy.wait_reason}')
        return None
    if header.get('Agent'):
        if header['Agent'] in policy.candidates:
            return header['Agent']
        agent = agent_for(ticket, records, {k: v for k, v in header.items() if k != 'Agent'},
                          stage=stage, quotas=quotas, fast_fail=fast_fail)
        if agent is not None:
            print(f"push_driver: {ticket} 票頭 Agent: {header['Agent']} 不在 {stage} 池，改依政策選 {agent}")
        return agent
    matches = [record for record in records.values() if record.ticket == ticket]
    if stage == 'review':
        exclude = review_exclusion(ticket, records)
        agent, reasons = agent_pick.choose(
            stage='review', exclude=exclude,
            records=list(records.values()), quotas=quotas,
        )
        if agent is None:
            print(f"push_driver: {ticket} 沒有可用的 agent：{'；'.join(reasons)}")
        return agent
    failing = fast_fail(ticket, records)
    if failing:
        agent, reasons = agent_pick.choose(exclude=(failing,), records=list(records.values()),
                                           quotas=quotas)
        if agent == failing:
            agent = None
            reasons = [*reasons, f'{failing}：連續 {board_model.MAX_LEG_HITS} 棒 0 token 速敗']
        if agent is None:
            print(f"push_driver: {ticket} 沒有可用的 agent：{'；'.join(reasons)}")
        else:
            print(f'push_driver: {ticket} {failing} 連續速敗，不再繼承 → 改派 {agent}')
        return agent
    if matches:
        latest = max(matches, key=lambda record: record.started_at or 0)
        if latest.agent in policy.candidates:
            return latest.agent
    if records or quotas is not None:
        agent, reasons = agent_pick.choose(records=list(records.values()), quotas=quotas)
    else:
        agent, reasons = agent_pick.choose()
    if agent is None:
        print(f"push_driver: {ticket} 沒有可用的 agent：{'；'.join(reasons)}")
    return agent


def usable_agent(repo: Path, rel: str, agent: str, records, quotas: dict,
                  paused=lambda agent: False, *, stage='implement', header_model='', fixed=False, fast_fail) -> tuple[str | None, str]:
    """Revalidate the choice; in-pool fixed headers wait, other choices fall back in-role."""
    import protocol_config
    from decider_select import quota_reason
    policy = protocol_config.resolve_role_policies()[stage]
    if policy.error or policy.wait_reason:
        return None, policy.error or policy.wait_reason
    supported = policy.candidates
    min_quota = protocol_config.configured('agent_min_quota_percent', protocol_config.DEFAULT_MIN_QUOTA_PERCENT)
    fallback_name = (protocol_config.configured('agy_fallback_model', 'claude-sonnet-5-5-medium')
                     if stage == 'implement' and not header_model else '')
    if agent in supported and agent not in quotas:
        quotas = {**quotas, **agent_pick.fetch_quotas((agent,))}
    why = None
    if agent not in supported:
        why = f'不在 {stage} 正權重池'
    elif paused(agent):
        why = '停派中'
    elif agent in supported and agent in quotas:
        why = quota_reason(agent, quotas[agent], min_quota, unknown_allowed=(stage == 'implement'))
        if agent == 'agy' and agent_pick.agy_fallback_model(
                quotas[agent], min_quota=min_quota, stage=stage,
                header_model=header_model, fallback_model=fallback_name):
            why = None
    if why is None:
        return agent, ''
    if fixed and agent in supported:
        return None, f'票頭 Agent: {agent}：{why}，等待'
    weights = policy.weights
    failing = fast_fail(rel, records) if stage == 'implement' else None
    others = {name: weight for name, weight in weights.items()
              if name != agent and name != failing and name in supported and not paused(name)}
    if any(name not in quotas for name in others):
        quotas = {**quotas, **agent_pick.fetch_quotas(others)}
    chosen, reasons = agent_pick.pick(list(records.values()), quotas, others, min_quota=min_quota,
                                       exclude=(review_exclusion(rel, records) if stage == 'review'
                                                and protocol_config.configured('review_cross_agent', True) else ()),
                                       unknown_allowed=(stage == 'implement'),
                                       agy_fallback_model_name=fallback_name)
    if chosen is None:
        return None, '；'.join([f'{agent}：{why}', *reasons])
    print(f'push_driver: {rel} {agent} 不可用（{why}）→ 改派 {chosen}')
    return chosen, ''


