#!/usr/bin/env python3
#: role: lib
"""Pure output, recording and handoff decisions for PUSH postflight."""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

RESERVED_EXITS = frozenset({2, 3, 4, 5, 6, 9, 10, 11})
AGENT_FAILED_EXIT = 12


def parse_runner_output(raw: bytes, rc: int) -> tuple[bool, dict, bytes]:
    last_line = raw.rstrip(b'\n').rsplit(b'\n', 1)[-1] if raw else b''
    if rc == 5 and not last_line.startswith(b'RESULT '):
        return True, {}, raw
    payload: dict = {}
    if last_line.startswith(b'RESULT '):
        body, result_bytes = (b'', raw) if raw.startswith(b'RESULT ') else (raw[:(idx := raw.rfind(b'\nRESULT ')) + 1], raw[idx + 1:])
        try:
            loaded = json.loads(result_bytes[len(b'RESULT '):].decode('utf-8'))
            if isinstance(loaded, dict):
                payload = loaded
            if payload.get('stdout_padded_newline') and body.endswith(b'\n'):
                body = body[:-1]
        except Exception:
            payload = {}
        return False, payload, body
    return False, payload, raw



def finished_record(args: argparse.Namespace, payload: dict, committed_status: str,
                    verify_wait: int, stamp: str, *, same_agent: bool = False) -> tuple[str, tuple[str, ...]]:
    messages: list[str] = []

    def emit(*lines: str) -> None:
        messages.extend(lines)

    usage = payload.get('usage') if isinstance(payload.get('usage'), dict) else {}
    cost_usd = payload.get('cost_usd')
    cost_value = '?' if cost_usd is None else cost_usd
    cost_source = usage.get('cost_source') or ('cli' if args.agent == 'claude' else 'estimate')
    model = usage.get('model') or args.runner_model or 'cli-default'
    model_actual = usage.get('model_actual', '')
    fields = '\t'.join((
        f'model={model}', f"num_turns={usage.get('num_turns', '?')}",
        f'total_cost_usd={cost_value}', f"input_tokens={usage.get('input_tokens', '?')}",
        f"cached_input_tokens={usage.get('cached_input_tokens', '?')}",
        f"cache_write_input_tokens={usage.get('cache_write_input_tokens', '?')}",
        f"output_tokens={usage.get('output_tokens', '?')}",
        f"reasoning_output_tokens={usage.get('reasoning_output_tokens', '?')}",
        f"reason={usage.get('reason', 'unknown')}", f'model_actual={model_actual}',
        f"model_usage={usage.get('model_usage', '')}", f"resets_at={usage.get('resets_at', '')}",
    ))
    ctx_keys = ('prefix_first_turn', 'ctx_last_turn', 'cache_read_per_turn', 'tool_result_tokens_est', 'prefix_x_turns')
    ctx_fields = '\t'.join(f'{k}={usage.get(k, "?")}' for k in ctx_keys)
    ctx_reason = usage.get('ctx_reason')
    if ctx_reason is None:
        ctx_reason = 'agent 不是 claude' if args.agent != 'claude' else 'payload 沒有 session_id'
    if ctx_reason:
        emit(f'[push] 這一棒沒有 context profile：{ctx_reason}')
    if args.agent == 'claude' and model_actual:
        eff = args.effective_model
        if not (eff.startswith('claude-') and str(model_actual).startswith(eff)):
            emit(f'[push] 要求 model={eff}，實際跑的是 {model_actual}')

    terminal_field = f'terminal_reason={args.terminal_reason}' if args.terminal_reason else ''
    verdict_map = {'needs-close': 'verdict=pass', 'ready-for-agent': 'verdict=bounce', 'needs-triage': 'verdict=escalate'}
    verdict_field = verdict_map.get(committed_status, 'verdict=unknown') if args.stage == 'review' else ''
    same_agent_field = '\t' + 'same_agent=1' if args.stage == 'review' and same_agent else ''

    line = (
        f'{stamp}\t{args.ticket}\t{args.stage}\tfinished\trun={args.run_id}\t'
        f'exit={args.rc}\twall={args.wall}\tverify_wait={verify_wait}\tagent={args.agent}\t'
        f'{terminal_field}\t{fields}\t{verdict_field}{same_agent_field}\t{ctx_fields}\tcost_source={cost_source}\n'
    )
    return line, tuple(messages)



@dataclass(frozen=True)
class ChainDecision:
    driver: bool = False
    release_lock: bool = True
    chain: bool = False
    agent: str = ''
    source: str = 'auto'
    messages: tuple[str, ...] = ()



def decide_chain_gate(args: argparse.Namespace, next_owner: str, next_stage: str,
                      bounces: int, unmerged: int) -> ChainDecision | None:
    messages: list[str] = []

    def emit(*lines: str) -> None:
        messages.extend(lines)

    if next_owner == 'push' and next_stage == args.stage and unmerged > 0:
        return ChainDecision(driver=True, messages=(
            f'[push] 這一棒的改動沒有併回 master（{args.branch} 領先 {unmerged} 個 commit）——不從頭再跑，交給派工器帶著這個 branch 接續。',))
    if next_owner != 'push':
        if next_owner:
            emit(f'[push] 鏈到此為止：下一棒是 {next_owner}（不是 push），不接。')
        return ChainDecision(driver=True, messages=tuple(messages))

    if next_stage == 'implement':
        if bounces >= 2:
            emit(f'[push] 鏈到此為止：這個階段已經退回 {bounces} 次（上限 1）——這代表票問錯了問題，不接下一棒，需要裁決。')
            return ChainDecision(driver=True, messages=tuple(messages))
    elif next_stage != 'review':
        emit(f'[push] 鏈到此為止：Stage 現在是 {next_stage or "（讀不到）"}，沒有對應的下一棒。')
        return ChainDecision(driver=True, messages=tuple(messages))

    if args.chain_leg >= args.max_chain_legs:
        emit(
            f'[push] 鏈的上限到了（{args.chain_leg} 棒，MAX_CHAIN_LEGS={args.max_chain_legs}）——停在這裡，不接下一棒。',
            f'  票現在是 Owner: {next_owner} / Stage: {next_stage}，要接就手動跑：',
            f'  {args.self_script} {args.ticket} {next_stage}',
        )
        return ChainDecision(driver=True, release_lock=False, messages=tuple(messages))

    return None



def decide_after(ticket: str, waiting: str | None) -> ChainDecision | None:
    if waiting:
        return ChainDecision(messages=(f'push_driver: {ticket} 等 {Path(waiting).name.split("-", 1)[0]} 落地',))
    return None



def decide_chain_agent(stage: str, current: str, pinned: str, picked: str) -> ChainDecision:
    if pinned:
        return ChainDecision(chain=True, agent=pinned, source='header')
    if stage == 'review':
        if not picked:
            return ChainDecision(messages=('[push] review 沒有可用的 agent，停止交棒、保留票等待。',))
        return ChainDecision(chain=True, agent=picked)
    return ChainDecision(chain=True, agent=current)



def decide_fast_fail(failing: str, selected: str) -> ChainDecision | None:
    if failing and failing == selected:
        return ChainDecision(driver=True, messages=(f'[push] 鏈到此為止：{failing} 在這張票連續速敗（0 token），不再沿用，交給派工器重選。',))
    return None



def decide_exit(rc: int) -> tuple[int, tuple[str, ...]]:
    if rc in RESERVED_EXITS:
        return AGENT_FAILED_EXIT, (f'[push] agent 子行程 exit {rc} 與 push_one 保留碼撞號，改以 exit {AGENT_FAILED_EXIT} 回報',)
    return rc, ()



def chain_overrides(current: str, next_agent: str, model: str, effort: str) -> tuple[str, str]:
    return (model, effort) if current == next_agent else ('', '')

