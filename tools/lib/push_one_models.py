#!/usr/bin/env python3
#: role: lib
"""Pure model, effort and Level decisions for PUSH preflight."""
from __future__ import annotations

import argparse

AGY_CLAUDE_MODELS = frozenset({
    'claude-opus-5-5-low', 'claude-opus-5-5-medium', 'claude-opus-5-5-high',
    'claude-sonnet-5-5-low', 'claude-sonnet-5-5-medium', 'claude-sonnet-5-5-high',
})
CLAUDE_ALIASES = frozenset({'sonnet', 'opus', 'haiku', 'fable'})
CLAUDE_EFFORTS = frozenset({'low', 'medium', 'high', 'xhigh', 'max'})
CLAUDE_DEFAULT_EFFORT = {'opus': 'medium', 'sonnet': 'low', 'haiku': 'low'}


def claude_model_family(model: str) -> str:
    if model in CLAUDE_DEFAULT_EFFORT:
        return model
    if model.startswith('claude-'):
        family = model.split('-', 2)[1]
        if family in CLAUDE_DEFAULT_EFFORT:
            return family
    return ''


def _decide_claude_effort(effort: str, stage: str, effective_model: str,
                          raw_config: object) -> tuple[bool, str, str]:
    if effort:
        if effort not in CLAUDE_EFFORTS:
            return False, '', f'不認得的 --effort 值，收到：{effort}（claude 接受 low／medium／high／xhigh／max）'
        return True, effort, ''
    if stage not in ('implement', 'review'):
        return True, '', ''
    overrides: dict[str, str] = {}
    if raw_config is not None:
        if not isinstance(raw_config, dict):
            return False, '', f'不認得的 claude_effort 值，收到：{raw_config!r}（須為模型族對應強度的物件）'
        for name, val in raw_config.items():
            if not isinstance(name, str) or not isinstance(val, str):
                return False, '', f'不認得的 claude_effort 項目，收到：{name!r}: {val!r}（鍵為 opus／sonnet／haiku，值為 low／medium／high／xhigh／max）'
            family_key, effort_val = name.strip().lower(), val.strip()
            if family_key not in CLAUDE_DEFAULT_EFFORT or effort_val not in CLAUDE_EFFORTS:
                return False, '', f'不認得的 claude_effort 項目，收到：{name!r}: {val!r}（鍵為 opus／sonnet／haiku，值為 low／medium／high／xhigh／max）'
            overrides[family_key] = effort_val
    family = claude_model_family(effective_model)
    if not family:
        return True, '', ''
    return True, overrides.get(family, CLAUDE_DEFAULT_EFFORT[family]), ''


def decide_level_choice(raw: object, key: str, level: str) -> tuple[bool, str, str]:
    value = raw
    if isinstance(value, dict):
        normalised: dict[str, str] = {}
        for name, val in value.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(val, str):
                return False, '', f'protocol_config.py: {key} 的 Level 物件每個鍵須為非空字串、每個值須為字串，收到：{name!r}: {val!r}'
            normalised[name.strip().upper()] = val.strip()
        wanted = level.strip().upper()
        chosen = normalised.get(wanted, '') if wanted else ''
        if wanted not in normalised:
            chosen = normalised.get('DEFAULT', '')
        return True, chosen, ''
    if value is not None and not isinstance(value, str):
        return False, '', f'protocol_config.py: {key} 必須是字串或 Level 物件，收到：{type(value).__name__}'
    return True, value or '', ''


def effort_config_key(stage: str, agent: str, effort: str) -> str:
    if stage == 'implement' and agent == 'codex' and not effort:
        return 'codex_implement_effort'
    return ''


def model_config_key(stage: str, agent: str, model: str, header: str) -> str:
    if agent == 'agy':
        if stage == 'implement' and not model and not header:
            return 'agy_implement_model'
        return ''
    if agent != 'claude' or model:
        return ''
    if stage == 'implement' and not header:
        return 'claude_implement_model'
    if stage == 'review':
        return 'claude_review_model'
    return ''


def decide_models(args: argparse.Namespace, agent: str, committed_level: str,
                  committed_model: str, choice: tuple[bool, str] = (True, ''),
                  claude_effort: object = None) -> tuple[int, dict[str, str], str]:
    stage, model, effort = args.stage, args.model, args.effort
    default_model = 'sonnet' if stage == 'implement' else 'opus'
    header_model = ''
    level = committed_level if (agent == 'claude' and not model and stage in ('implement', 'review')) else ''

    if stage == 'implement' and not model:
        if agent == 'claude' and level.upper() in ('L0', 'L1'):
            default_model = 'claude-haiku-5-5'
        header_model = committed_model
        if header_model and agent == 'agy':
            if not (header_model.startswith(('gemini-', 'gpt-oss-')) or header_model in AGY_CLAUDE_MODELS):
                return 1, {}, f'票頭 Model: 不是 agy 的模型，收到：{header_model}（--agent agy 接受 gemini-*、gpt-oss-*、claude-opus-5-5-*、claude-sonnet-5-5-*）'
        elif header_model and not header_model.startswith('claude-'):
            if header_model in CLAUDE_ALIASES:
                return 1, {}, f'票頭 Model: 只接受完整名稱，收到別名：{header_model}。別名會隨 CLI 版本漂移（haiku 目前是 4-5），請寫完整名稱，例如 claude-haiku-5-5（session-workflow/issues/238）'
            return 1, {}, f'票頭 Model: 不認得，收到：{header_model}（票頭只接受 claude- 開頭的完整模型名稱，例如 claude-haiku-5-5）'
        if agent == 'claude' and not header_model:
            ok, cfg = choice
            if not ok:
                return 1, {}, 'protocol 設定檔無法讀取 claude_implement_model。'
            if cfg:
                if not (cfg in CLAUDE_ALIASES or cfg.startswith('claude-')):
                    return 1, {}, f'不認得的 claude_implement_model 值，收到：{cfg}（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）'
                default_model = cfg

    if stage == 'review' and not model and agent == 'claude':
        ok, cfg = choice
        if not ok:
            return 1, {}, 'protocol 設定檔無法讀取 claude_review_model。'
        if cfg:
            if not (cfg in CLAUDE_ALIASES or cfg.startswith('claude-')):
                return 1, {}, f'不認得的 claude_review_model 值，收到：{cfg}（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）'
            default_model = cfg

    codex_model = agy_model = ''
    cfg_model = cfg_effort = ''
    if stage == 'implement' and agent == 'agy' and not model and not header_model:
        cfg_model = choice[1]
        if cfg_model and not (cfg_model.startswith(('gemini-', 'gpt-oss-')) or cfg_model in AGY_CLAUDE_MODELS):
            return 1, {}, f'不認得的 agy_implement_model 值，收到：{cfg_model}（agy 接受 gemini-*、gpt-oss-*、claude-opus-5-5-*、claude-sonnet-5-5-*）'
    if stage == 'implement' and agent == 'codex' and not effort:
        cfg_effort = choice[1]
        if cfg_effort and not cfg_effort.isidentifier():
            return 1, {}, f'不認得的 codex_implement_effort 值，收到：{cfg_effort}（須為單一識別字，例如 low／medium／high）'
    if agent == 'agy':
        if model and model not in AGY_CLAUDE_MODELS and (model in CLAUDE_ALIASES or model.startswith('claude-')):
            return 1, {}, f'--agent agy 不能用 claude 的模型：{model}（agy 請給 gemini-*／gpt-oss-*，或 claude-opus-5-5-*／claude-sonnet-5-5-*）'
        agy_model = model or header_model or cfg_model or 'gemini-4-neon-medium'
        effective_model = agy_model
    elif agent == 'codex':
        if model and (model in CLAUDE_ALIASES or model.startswith('claude-')):
            return 1, {}, f'--agent codex 不能用 claude 的模型：{model}（這是 claude 的模型；codex 請給 codex 的模型名稱，或不給而交給 ~/.codex/config.toml）'
        codex_model, effective_model = model, default_model
    elif model:
        if not (model in CLAUDE_ALIASES or model.startswith('claude-')):
            return 1, {}, f'不認得的 --model 值，收到：{model}（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）'
        effective_model = model
    else:
        effective_model = header_model or default_model

    effective_effort = effort or cfg_effort
    if agent == 'claude':
        ok_effort, effective_effort, effort_error = _decide_claude_effort(
            effort, stage, effective_model, claude_effort)
        if not ok_effort:
            return 1, {}, effort_error

    runner_model = effective_model if agent == 'claude' else (agy_model if agent == 'agy' else codex_model)
    return 0, {
        'DEFAULT_MODEL': default_model, 'HEADER_MODEL': header_model,
        'EFFECTIVE_MODEL': effective_model, 'AGY_MODEL': agy_model,
        'CODEX_MODEL': codex_model, 'RUNNER_MODEL': runner_model,
        'EFFECTIVE_EFFORT': effective_effort,
    }, ''


