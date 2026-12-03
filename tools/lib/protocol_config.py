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


def _document() -> dict[str, Any]:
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
    if _cache is not None and _cache_key == key:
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


def configured(key: str, default: Any) -> Any:
    """Return the configured value for `key`, or `default` if there is none."""
    global _error
    try:
        value = _document().get(key)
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
