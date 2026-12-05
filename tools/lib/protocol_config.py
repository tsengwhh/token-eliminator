#!/usr/bin/env python3
#: role: lib
"""The values a consumer of this protocol has to change, in one place."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import json
from dataclasses import dataclass
import re
import sys
from pathlib import Path
from typing import Any

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()

CONFIG_NAME = '.protocol.json'


DEFAULT_MIN_QUOTA_PERCENT = 1
TOUCHES_MODES = ('soft', 'strict')


class ConfigError(Exception):
    """`.protocol.json` exists but is not a JSON object this module can read."""


_cache: dict[str, Any] | None = None
_cache_doc: dict[str, Any] | None = None
_cache_key: tuple[Path, int, int] | tuple[Path, None] | None = None
_error: str | None = None


def _document(*, refresh: bool = False) -> dict[str, Any]:
    global _cache, _cache_doc, _cache_key, _error
    if _cache is not None and _cache is not _cache_doc:
        return _cache
    path = ROOT / CONFIG_NAME
    try:
        st = path.stat()
    except FileNotFoundError:
        key: tuple[Path, int, int] | tuple[Path, None] = (path, None)
    else:
        key = (path, st.st_mtime_ns, st.st_size)
    if not refresh and _cache is not None and _cache_key == key:
        return _cache
    if key == (path, None):
        _cache = {}
        _cache_doc = _cache
        _cache_key = key
        _error = None
        return _cache
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        _cache = {}
        _cache_doc = _cache
        _cache_key = (path, None)
        _error = None
        return _cache
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        _cache = None
        _cache_doc = None
        _cache_key = None
        raise ConfigError(f'{CONFIG_NAME} is not valid JSON: {exc}') from exc
    if not isinstance(parsed, dict):
        _cache = None
        _cache_doc = None
        _cache_key = None
        raise ConfigError(
            f'{CONFIG_NAME} must be a JSON object at the top level, '
            f'got {type(parsed).__name__}'
        )
    _cache, _cache_key, _error = parsed, key, None
    _cache_doc = _cache
    return _cache


def _valid_agent_weights(value: Any) -> bool:
    return bool(value) and all(
        k in ('claude', 'codex', 'agy') and type(v) is int and v > 0
        for k, v in value.items()
    )


ROLE_WEIGHT_KEYS = ('implement_agent_weights', 'push_agent_weights',
                    'review_agent_weights', 'decider_agent_weights')
DEFAULT_IMPLEMENT_WEIGHTS = {'codex': 8, 'claude': 2}
DEFAULT_DECIDER_AGENTS = ('codex', 'claude')
ROLE_AGENTS = ('codex', 'claude', 'agy')


@dataclass(frozen=True)
class RolePolicy:
    """Resolved role, source, mode, original weights and positive candidates.
    error rejects dispatch; wait_reason describes a valid disabled pool.
    """

    role: str
    source: str
    mode: str
    weights: dict[str, int]
    candidates: tuple[str, ...]
    error: str | None = None
    wait_reason: str | None = None


def _policy_error(role: str, source: str, detail: str) -> RolePolicy:
    return RolePolicy(role, source, 'weighted', {}, (), error=(
        f'{role}: {source}: {detail}；拒絕派工。請修正 .protocol.json 的問題鍵／值；'
        '參閱 .protocol/docs/agents/protocol-config.md'))


def _weighted_policy(role: str, source: str, value: Any) -> RolePolicy:
    if (not isinstance(value, dict) or not value or any(
            agent not in ROLE_AGENTS or type(weight) is not int or weight < 0
            for agent, weight in value.items())):
        return _policy_error(role, source, f'權重須為非空物件、已知 agent 與非負整數，收到 {value!r}')
    weights = dict(value)
    candidates = tuple(agent for agent, weight in weights.items() if weight > 0)
    return RolePolicy(role, source, 'weighted', weights, candidates,
                      wait_reason=(None if candidates else
                                   f'{role}: {source}: 角色已停用自動派工（全 0）；'
                                   '請將所需 agent 權重改回正整數；'
                                   '參閱 .protocol/docs/agents/protocol-config.md'))


def resolve_role_policies() -> dict[str, RolePolicy]:
    """Resolve all roles from one fresh document, without quota or fallback.
    Document errors reject all roles; role errors affect only inheriting roles.
    """
    try:
        document = _document(refresh=True)
    except (ConfigError, OSError, UnicodeError) as exc:
        return {role: _policy_error(role, CONFIG_NAME, str(exc))
                for role in ('implement', 'review', 'decider')}
    new, old, review_key, decider_key = ROLE_WEIGHT_KEYS
    supplied = [key for key in (new, old) if key in document]
    source = ' + '.join(supplied) or 'default'
    implement = _weighted_policy('implement', source, DEFAULT_IMPLEMENT_WEIGHTS)
    for key in supplied:
        implement = _weighted_policy('implement', source, document[key])
        if implement.error:
            break
    if not implement.error and len(supplied) == 2 and document[new] != document[old]:
        implement = _policy_error('implement', source,
                                  f'別名衝突：{document[new]!r} != {document[old]!r}；請統一或移除舊鍵')
    if review_key not in document or document[review_key] == {}:
        review = RolePolicy('review', review_key + ' -> ' + implement.source,
                            implement.mode, dict(implement.weights), implement.candidates,
                            implement.error.replace('implement:', 'review:', 1) if implement.error else None,
                            implement.wait_reason.replace('implement:', 'review:', 1) if implement.wait_reason else None)
    else:
        review = _weighted_policy('review', review_key, document[review_key])
    if decider_key not in document or document[decider_key] == {}:
        order = document.get('decider_agents', list(DEFAULT_DECIDER_AGENTS))
        if not isinstance(order, list) or not order or any(
                not isinstance(agent, str) or agent not in ROLE_AGENTS for agent in order):
            decider = _policy_error('decider', 'decider_agents', f'候選順序非法：{order!r}')
        else:
            decider = RolePolicy('decider', 'decider_agents' if 'decider_agents' in document else 'default',
                                 'ordered', {}, tuple(dict.fromkeys(order)))
    else:
        decider = _weighted_policy('decider', decider_key, document[decider_key])
    return {'implement': implement, 'review': review, 'decider': decider}


def configured(key: str, default: Any) -> Any:
    """Return the configured value for `key`, or `default` if there is none."""
    global _error
    try:
        document = _document()
        if key == 'agent_min_quota_percent' and key not in document:
            value = document.get('decider_min_quota_percent')
        else:
            value = document.get(key)
    except ConfigError as exc:
        _error = str(exc)
        return default
    if value is None:
        return default
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, str):
        if not isinstance(value, str):
            return default
        if key == 'touches_mode' and value not in TOUCHES_MODES:
            return default
        return value
    if isinstance(default, (tuple, frozenset, list)):
        if not isinstance(value, list):
            return default
        return type(default)(value)
    if isinstance(default, dict):
        if not isinstance(value, dict):
            return default
        if key in ('push_agent_weights', 'review_agent_weights', 'decider_agent_weights') and not _valid_agent_weights(value):
            return default
    return value


def configuration_error() -> str | None:
    """Return a diagnostic for a present-but-broken config, if observed."""
    return _error


def touches_mode() -> str:
    """Return configured `touches_mode` ('soft' or 'strict'), defaulting to 'soft'."""
    return configured('touches_mode', 'soft')


def has_override(key: str) -> bool:
    """Return whether a valid config explicitly supplies ``key``."""
    global _error
    try:
        return key in _document()
    except ConfigError as exc:
        _error = str(exc)
        return False


def exemption_regex(entries: tuple[str, ...] | list[str]) -> str:
    """Render the document-exemption list as the alternation `needs_reverify.sh`
    greps with."""
    parts = [
        re.escape(entry) if entry.endswith('/') else re.escape(entry) + '$'
        for entry in entries
    ]
    return '^(' + '|'.join(parts) + ')'


def _print_lines(value: Any) -> None:
    if isinstance(value, str):
        print(value)
    elif isinstance(value, bool):
        pass
    elif isinstance(value, (int, float)):
        print(value)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                print('\t'.join(str(item.get(field, '')) for field in ('path', 'consequence')))
            else:
                print(item)


USAGE = 'usage: protocol_config.py {get <key> [<level>]|exemption-regex}'


def _print_level_choice(key: str, mapping: dict, level: str) -> int:
    """Pick the value for `level` out of a per-`Level:` object (`issues/641`)."""
    normalised: dict[str, str] = {}
    for name, val in mapping.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(val, str):
            print(f'protocol_config.py: {key} 的 Level 物件每個鍵須為非空字串、每個值須為字串，'
                  f'收到：{name!r}: {val!r}', file=sys.stderr)
            return 1
        normalised[name.strip().upper()] = val.strip()
    wanted = level.strip().upper()
    chosen = normalised.get(wanted, '') if wanted else ''
    if wanted not in normalised:
        chosen = normalised.get('DEFAULT', '')
    if chosen:
        print(chosen)
    return 0


def main(argv: list[str]) -> int:
    """Print an override, or nothing at all."""
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if argv[0] == 'exemption-regex':
            entries = _document().get('document_exemptions')
            if isinstance(entries, list) and entries:
                print(exemption_regex(entries))
            return 0
        if argv[0] == 'get' and len(argv) in (2, 3):
            value = _document().get(argv[1])
            if isinstance(value, dict):
                return _print_level_choice(argv[1], value, argv[2] if len(argv) == 3 else '')
            if len(argv) == 3 and value is not None and not isinstance(value, str):
                print(f'protocol_config.py: {argv[1]} 必須是字串或 Level 物件，收到：{type(value).__name__}',
                      file=sys.stderr)
                return 1
            _print_lines(value)
            return 0
    except ConfigError as exc:
        print(f'protocol_config.py: {exc}', file=sys.stderr)
        return 1
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == '__main__':
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception:
        raise SystemExit(0)
