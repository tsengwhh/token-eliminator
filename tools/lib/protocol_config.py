#!/usr/bin/env python3
#: role: lib
"""The values a consumer of this protocol has to change, in one place.

`session-workflow/issues/94`. Installing this protocol into a second repo
(a Godot project) meant editing the source of seven tools -- and not one of
those edits was "that repo needs different behaviour". Every one of them was
"that repo is called something else": `app.db` instead of `saves/`, `COACH.md`
instead of `AGENTS.md`, `frontend/node_modules` instead of `.godot`. The copy
therefore could not be diffed back against upstream, so every later upstream
change had to be reconciled by hand, line by line.

**What this module buys is that syncing becomes overwriting.** A consumer edits
one file it owns; `tools/` stays byte-identical to upstream.

Three properties it exists to hold:

**A missing config file is not an error and prints nothing.** This repo has no
`.protocol.json` and never will -- it runs the defaults, and that is what keeps
the defaults honest (a default nobody exercises is a default nobody notices
breaking). A warning on every single run of every single tool is a warning
nobody reads.

**Defaults live at the call sites, not here.** `kill_guard.PROTECTED_NAMES` is
still spelled `('app.db',)` in `kill_guard.py`, next to the docstring that
argues for it. Moving the values here would have created the exact thing the
ticket forbids -- two copies of every default, free to drift -- and would have
separated each value from the argument for it. This module knows how to *read
an override*; it does not know what any of the keys mean.

**A missing config file falls back to the default, silently; a present-but-broken
one fails loudly instead** (`session-workflow/issues/95`, decided after the first
release of this module shipped the opposite rule for both cases). The two are
not the same failure: a missing file is this repo's own everyday path, exercised
by every run, so it must stay quiet. A file that exists and cannot be parsed
means a consumer wrote one and it does not say what they think it says -- a tool
that answers "so I'll use my own default" in that case lets the consumer believe
their override took effect when it did not. That is worse than a crash, because
a crash is at least noticed.

Shell tools reach the same values through the CLI at the bottom rather than
growing their own parsers -- seven parsers would be seven things to keep in
agreement. Empty output means "no override, keep your built-in default", which
is why no subcommand here ever prints a default of its own.
"""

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

#: Repo root, derived from this file's location so that a worktree reads its own
#: config rather than the main tree's -- the same reason `app/db.py` compares
#: basenames: a tool that silently consults another tree's settings is a tool
#: whose behaviour cannot be reproduced from the tree you are looking at.
from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()

#: Dot-prefixed and at the repo root, beside `.worktreeinclude`: it is
#: infrastructure the protocol reads, not a document anyone edits daily.
CONFIG_NAME = '.protocol.json'

#: JSON, not TOML, for one measured reason: these tools run under bare `python3`
#: (the hooks deliberately avoid `.venv`, see `pipeline_guard.sh`), so the
#: interpreter version is whatever the machine has. `tomllib` is 3.11+; `json`
#: has always been there. The ticket's other candidate cost a dependency or a
#: version floor to buy comments, and a consumer editing seven values does not
#: need comments badly enough to risk the guard silently not loading.

#: Floor for `decider_min_quota_percent` when no config sets it: the value this
#: repo actually runs (user ruling 2026-11-09, `issues/411`), so the default path
#: is the one exercised every day. Shared by agent_pick, decider_select, push_driver.
DEFAULT_MIN_QUOTA_PERCENT = 1


class ConfigError(Exception):
    """`.protocol.json` exists but is not a JSON object this module can read.

    Never raised for a missing file -- that path is `FileNotFoundError`, handled
    separately, and stays silent by design. This is only for a file that is
    *present* and unreadable: invalid JSON syntax, or valid JSON whose top level
    is not an object. Callers must let this propagate rather than catching it
    down to a default; the whole point (`issues/95`) is that a broken override
    must not look like "no override".
    """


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
    """Return the configured value for `key`, or `default` if there is none.

    The default's *type* is the schema: a tuple default accepts a JSON array and
    is handed back as a tuple, a string default accepts only a string. A config
    file that gets the shape wrong loses to the default rather than handing a
    list where the caller will index a string -- a wrong type here would surface
    as a crash inside a PreToolUse hook, which fails open, which means the guard
    is off and nothing said so.
    """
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
        return value if isinstance(value, str) else default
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
    greps with.

    One list, two renderings: `unmerged_work.py` asks `str.startswith`, the shell
    asks a regex. The distinction that both have to agree on -- a trailing `/`
    means "prefix", anything else means "this exact path" -- is expressed once,
    here. Two parsers would have been free to disagree about `docs/` versus
    `docs`, and the drift is silent in the dangerous direction (one extra
    exemption means a rerun that was needed and did not happen).
    """
    parts = [
        re.escape(entry) if entry.endswith('/') else re.escape(entry) + '$'
        for entry in entries
    ]
    return '^(' + '|'.join(parts) + ')'


def _print_lines(value: Any) -> None:
    if isinstance(value, str):
        print(value)
    elif isinstance(value, bool):
        pass  # not a shape any key uses; printing 'True'/'False' would misread as a string override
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
    """Pick the value for `level` out of a per-`Level:` object (`issues/641`).

    Keys are matched case-insensitively; `default` is the fallback. A malformed
    object is an error, never a silent fall back to the built-in default.
    Empty / unmatched prints nothing so the caller keeps its own default.
    """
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
    """Print an override, or nothing at all.

    Exit status is 0 for "no override" and for "you asked for a key nobody
    set" -- those are the same answer, and neither is a failure. A present but
    malformed `.protocol.json` is a different thing: it exits non-zero with a
    message on stderr rather than being folded into "no override" (`issues/95`).
    """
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
        # Never take a caller down: every consumer of this CLI treats empty
        # output as "use your built-in default", which is the upstream
        # behaviour.
        raise SystemExit(0)
