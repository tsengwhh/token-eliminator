#!/usr/bin/env python3
#: role: lib
"""Read a Codex run's actual model from its own session files."""

import json
import os
import re
from pathlib import Path


def thread_id(stream: Path) -> str | None:
    """Read the first thread.started event from a bounded stream prefix."""
    try:
        with stream.open('rb') as handle:
            prefix = handle.read(65536)
        for line in prefix.splitlines():
            event = json.loads(line)
            if isinstance(event, dict) and event.get('type') == 'thread.started':
                value = event.get('thread_id')
                return value if isinstance(value, str) and re.fullmatch(r'[0-9A-Za-z-]+', value) else None
    except (OSError, ValueError, UnicodeError):
        pass
    return None


def rollout_model(thread_id: str, codex_home: Path | None = None) -> str | None:
    """Return the last nonempty model in the matching rollout's turn contexts."""
    if not re.fullmatch(r'[0-9A-Za-z-]+', thread_id):
        return None
    if codex_home is None:
        codex_home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    model = None
    try:
        paths = sorted(codex_home.glob(f'sessions/*/*/*/rollout-*-{thread_id}.jsonl'))
        if not paths:
            return None
        with paths[0].open(encoding='utf-8', errors='replace') as handle:
            for line in handle:
                if 'turn_context' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get('type') == 'turn_context':
                    payload = event.get('payload')
                    value = payload.get('model') if isinstance(payload, dict) else None
                    if isinstance(value, str) and value:
                        model = value
    except OSError:
        return None
    return model


def configured_model(codex_home: Path | None = None) -> str | None:
    """The top-level `model` in `config.toml` -- the fallback when a run's own
    rollout cannot be found (`issues/583`)."""
    import tomllib
    if codex_home is None:
        codex_home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    try:
        value = tomllib.loads((codex_home / 'config.toml').read_text(encoding='utf-8')).get('model')
    except (OSError, ValueError, UnicodeError):
        return None
    return value if isinstance(value, str) and value else None
