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
import os
import subprocess
from functools import lru_cache
from dataclasses import dataclass
import re
import sys
from pathlib import Path
from typing import Any

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()

CONFIG_NAME = '.protocol.json'
LOCAL_CONFIG_NAME = '.protocol.local.json'
LOCAL_OVERRIDE_KEYS = (
    'implement_agent_weights', 'review_agent_weights', 'decider_agent_weights',
    'claude_implement_model', 'claude_review_model', 'claude_effort',
    'codex_implement_effort', 'agent_wall_clock_seconds', 'agent_stall_seconds',
    'max_concurrent', 'max_landed_legs', 'max_leg_hits', 'max_ticket_cost_usd',
    'host_health_guard_enabled', 'host_load_pause_ratio', 'host_load_resume_ratio',
    'host_load_alert_seconds', 'queue_stall_seconds', 'queue_stall_cooldown_seconds',
    'audit_interval_days', 'decider_max_turns_per_hour',
)
_local_warning_printed = False


@lru_cache(maxsize=None)
def _main_tree(root: Path) -> Path:
    result = subprocess.run(
        ['git', '-C', str(root), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        capture_output=True, text=True,
    )
    return Path(result.stdout.strip()).parent if result.returncode == 0 else root


def local_config_path() -> Path:
    """Locate operator overrides shared by every worktree."""
    override = os.environ.get('PROTOCOL_LOCAL_CONFIG_PATH')
    return Path(override) if override else _main_tree(ROOT) / LOCAL_CONFIG_NAME



DEFAULT_MIN_QUOTA_PERCENT = 1
TOUCHES_MODES = ('soft', 'strict')


class ConfigError(Exception):
    """`.protocol.json` exists but is not a JSON object this module can read."""


_cache: dict[str, Any] | None = None
_cache_doc: dict[str, Any] | None = None
_cache_key: tuple | None = None
_error: str | None = None


def _file_key(path: Path) -> tuple:
    try:
        st = path.stat()
    except FileNotFoundError:
        return (path, None)
    return (path, st.st_mtime_ns, st.st_size)


def _read_document(path: Path, name: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f'{name} is not valid JSON: {exc}') from exc
    if not isinstance(parsed, dict):
        raise ConfigError(
            f'{name} must be a JSON object at the top level, '
            f'got {type(parsed).__name__}'
        )
    return parsed


def _document(*, refresh: bool = False) -> dict[str, Any]:
    global _cache, _cache_doc, _cache_key, _error, _local_warning_printed
    if _cache is not None and _cache is not _cache_doc:
        return _cache
    path, local_path = ROOT / CONFIG_NAME, local_config_path()
    key = (_file_key(path), _file_key(local_path))
    if not refresh and _cache is not None and _cache_key == key:
        return _cache
    try:
        merged = _read_document(path, CONFIG_NAME)
        local = _read_document(local_path, LOCAL_CONFIG_NAME)
    except ConfigError:
        _cache = _cache_doc = _cache_key = None
        raise
    unknown = [k for k in local if k not in LOCAL_OVERRIDE_KEYS]
    if unknown and not _local_warning_printed:
        print(f'protocol_config.py: .protocol.local.json 的 {",".join(unknown)} '
              '不在本機覆寫白名單，已忽略（見 protocol-config.md）', file=sys.stderr)
        _local_warning_printed = True
    merged.update({k: v for k, v in local.items() if k in LOCAL_OVERRIDE_KEYS})
    _cache, _cache_key, _error = merged, key, None
    _cache_doc = _cache
    return _cache


def _valid_agent_weights(value: Any) -> bool:
    return bool(value) and all(
        k in ('claude', 'codex', 'agy') and type(v) is int and v > 0
        for k, v in value.items()
    )


ROLE_WEIGHT_KEYS = ('implement_agent_weights', 'push_agent_weights',
                    'review_agent_weights', 'decider_agent_weights')
DEFAULT_IMPLEMENT_WEIGHTS = {'codex': 1, 'claude': 1}
DEFAULT_DECIDER_WEIGHTS = {'codex': 1, 'claude': 1}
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
    if 'decider_agents' in document:
        decider = _policy_error('decider', 'decider_agents', '已退場，請改用 decider_agent_weights')
    elif decider_key not in document:
        decider = _weighted_policy('decider', 'default', DEFAULT_DECIDER_WEIGHTS)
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


def config_snapshot(repo: Path) -> str:
    config = repo / '.protocol.json'
    snapshot = config.read_text(encoding='utf-8') if config.exists() else '走預設值'
    local = local_config_path()
    if local.exists():
        snapshot += f'\n.protocol.local.json（本機覆寫，{local}）：\n{local.read_text(encoding="utf-8")}'
    return snapshot
