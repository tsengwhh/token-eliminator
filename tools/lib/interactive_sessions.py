#!/usr/bin/env python3
#: role: lib
"""Read-only interactive client discovery and board context facts."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import json
import math
import os

from protocol_roots import repo_root

REPO = repo_root()

_TAIL_CHUNK = 256 * 1024
_PROMPT_MIN = 8
_PROMPT_MAX = 24


def _tail_records(path: Path):
    """Parsed JSON records from the end of `path` back to its head, reading
    `_TAIL_CHUNK` bytes at a time so a 26 MB transcript is never read whole."""
    with path.open('rb') as handle:
        pos = handle.seek(0, 2)
        carry = b''
        while pos > 0:
            step = min(_TAIL_CHUNK, pos)
            pos -= step
            handle.seek(pos)
            lines = (handle.read(step) + carry).split(b'\n')
            carry = lines[0]
            for line in reversed(lines[1:]):
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
        try:
            yield json.loads(carry)
        except ValueError:
            pass


def _prompt_text(record: dict) -> str | None:
    """What a person typed, shortened for the board, or None if this record is
    not a prompt worth showing (meta, sidechain, only command tags, or too short)."""
    if record.get('type') != 'user' or record.get('isMeta') or record.get('isSidechain'):
        return None
    content = (record.get('message') or {}).get('content')
    if isinstance(content, str):
        pieces = [content]
    elif isinstance(content, list):
        pieces = [block.get('text') for block in content
                  if isinstance(block, dict) and block.get('type') == 'text']
    else:
        return None
    text = next((' '.join(p.split()) for p in pieces
                 if isinstance(p, str) and p.strip() and not p.lstrip().startswith('<')), None)
    if text is None or len(text) < _PROMPT_MIN:
        return None
    return text if len(text) <= _PROMPT_MAX else text[:_PROMPT_MAX] + '…'


def _transcript_facts(path: Path) -> dict:
    """One backward pass that stops as soon as it has all four facts: the last
    main-chain usage, the last custom title, the last AI title, the last prompt."""
    facts = {'tokens': None, 'custom': None, 'ai': None, 'prompt': None}
    for record in _tail_records(path):
        if not isinstance(record, dict):
            continue
        kind = record.get('type')
        if facts['tokens'] is None and kind == 'assistant' and not record.get('isSidechain'):
            usage = (record.get('message') or {}).get('usage')
            if isinstance(usage, dict):
                total = sum(usage.get(key) or 0 for key in (
                    'input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
                facts['tokens'] = total or None
        elif facts['custom'] is None and kind == 'custom-title':
            facts['custom'] = record.get('customTitle') or None
        elif facts['ai'] is None and kind == 'ai-title':
            facts['ai'] = record.get('aiTitle') or None
        if facts['prompt'] is None:
            facts['prompt'] = _prompt_text(record)
        if all(value is not None for value in facts.values()):
            break
    return facts


def argv(pid: int) -> list[str] | None:
    try:
        raw = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return None
    return [part.decode('utf-8', 'replace') for part in raw.split(b'\0') if part]


def claude_contexts(*, repo: Path = REPO, sessions: list[dict] | None = None,
                     transcripts: dict[str, Path] | None = None,
                     cmdline=argv, decider_pid: int | None = None) -> list[dict]:
    """`issues/340`: one row per live interactive session in `repo`, with the"""
    import list_claude_sessions
    import session_role
    if sessions is None:
        sessions = list_claude_sessions.sessions()
    if transcripts is None:
        transcripts = list_claude_sessions._transcripts()
    if decider_pid is None:
        decider_pid = session_role._decider_holder()
    root = str(repo)
    rows = []
    for row in sessions:
        cwd = row['cwd']
        if not row['alive'] or not (cwd == root or cwd.startswith(root + '/')):
            continue
        argv = cmdline(row['pid'])
        if argv is not None and any(arg in ('-p', '--print') for arg in argv):
            continue
        path = transcripts.get(row['session_id'])
        facts = _transcript_facts(path) if path else {'tokens': None, 'custom': None,
                                                      'ai': None, 'prompt': None}
        name = (facts['custom'] or facts['ai'] or facts['prompt']
                or row['name'].removesuffix(' (derived)'))
        rows.append({'pid': row['pid'], 'name': name, 'tokens': facts['tokens'],
                     'decider': row['pid'] == decider_pid})
    return rows


_META_BYTES = 64 * 1024
_ROLLOUT_TAIL_BYTES = 256 * 1024
_MARKERS = {b'CLAUDE_PUSH_TICKET', b'DECIDER_TURN', b'DECIDER_TURN_PID'}


def _within(cwd: str, repo: Path) -> bool:
    try:
        return Path(cwd).is_absolute() and Path(cwd).resolve().is_relative_to(repo)
    except (OSError, ValueError):
        return False


def _interactive_args(agent: str, args: list[str]) -> bool:
    """Recognize TUI options, rather than treating every helper as a client."""
    values = {'-m', '--model', '-c', '--config', '-p', '--profile', '-C', '--cd',
              '-s', '--sandbox', '-a', '--ask-for-approval', '--add-dir',
              '--enable', '--disable', '-i', '--image', '--local-provider',
              '--remote', '--remote-auth-token-env'}
    flags = {'--search', '--full-auto', '--no-alt-screen', '--no-daemon', '--oss',
             '--dangerously-bypass-approvals-and-sandbox', '--dangerously-bypass-hook-trust',
             '--worktree', '--strict-config', '--approve-for-me'}
    if agent == 'agy':
        values = {'-m', '--model', '--conversation', '-r', '--resume', '-i', '--prompt-interactive',
                  '--agent', '--effort', '--mode', '--project', '--settings', '--add-dir'}
        flags = {'--yolo', '-c', '--continue', '--dangerously-skip-permissions'}
    skip = False
    resumed = False
    positionals = 0
    for arg in args:
        if skip:
            skip = False
            continue
        key = arg.split('=', 1)[0]
        if key in values:
            skip = '=' not in arg
        elif arg in flags:
            continue
        elif agent == 'codex' and not resumed and arg in ('resume', 'fork', 'exec', 'e'):
            if arg in ('exec', 'e'):
                return False
            resumed = True
            flags.update({'--last', '--all', '--include-non-interactive'})
        elif resumed and not arg.startswith('-') and positionals < 2:
            positionals += 1
        else:
            return False
    return not skip


def _rollout(path: Path, repo: Path) -> tuple[str, int | float | None] | None:
    """Validate user ownership at the head and take the latest context at the tail."""
    try:
        with path.open('rb') as stream:
            head = stream.read(_META_BYTES).split(b'\n', 1)[0]
            record = json.loads(head)
            if not isinstance(record, dict) or record.get('type') != 'session_meta':
                return None
            meta = record.get('payload')
            if not isinstance(meta, dict):
                return None
            sid = meta.get('id')
            if (not isinstance(sid, str) or not sid or meta.get('thread_source') != 'user'
                    or meta.get('source') not in ('cli', 'vscode')
                    or not isinstance(meta.get('cwd'), str) or not _within(meta['cwd'], repo)):
                return None
            end = stream.seek(0, 2)
            stream.seek(max(0, end - _ROLLOUT_TAIL_BYTES))
            lines = stream.read(_ROLLOUT_TAIL_BYTES).split(b'\n')
            if end > _ROLLOUT_TAIL_BYTES:
                lines = lines[1:]
    except (OSError, ValueError):
        return None
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get('type') != 'event_msg':
            continue
        payload = record.get('payload')
        if not isinstance(payload, dict) or payload.get('type') != 'token_count':
            continue
        info = payload.get('info')
        usage = info.get('last_token_usage') if isinstance(info, dict) else None
        value = usage.get('input_tokens') if isinstance(usage, dict) else None
        valid = (type(value) is int and value >= 0 or
                 type(value) is float and value >= 0 and math.isfinite(value))
        return sid, value if valid else None
    return sid, None


_INDEX_TAIL_BYTES = 1024 * 1024


def _codex_titles(path: Path, session_ids: set[str]) -> dict[str, str]:
    """Read one bounded index tail, keeping only proven sessions' latest titles."""
    titles = {}
    if not session_ids:
        return titles
    try:
        with path.open('rb') as stream:
            end = stream.seek(0, 2)
            stream.seek(max(0, end - _INDEX_TAIL_BYTES))
            lines = stream.read(_INDEX_TAIL_BYTES).split(b'\n')
            if end > _INDEX_TAIL_BYTES:
                lines = lines[1:]
    except OSError:
        return titles
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        sid = record.get('id')
        if not isinstance(sid, str) or sid not in session_ids:
            continue
        name = record.get('thread_name')
        name = ' '.join(name.split()) if isinstance(name, str) else ''
        titles[sid] = name[:48] + '…' if len(name) > 48 else name
    return titles


def discover(*, repo: Path = REPO, proc_root: Path = Path('/proc'),
             session_index: Path | None = None) -> list[dict]:
    """Rows for proven Codex/AGY interactive processes; inaccessible facts fail closed."""
    repo = Path(repo).resolve()
    rows = []
    seen = set()
    try:
        processes = sorted(proc_root.iterdir(), key=lambda p: int(p.name) if p.name.isdigit() else -1)
    except OSError:
        return rows
    for process in processes:
        if not process.name.isdigit():
            continue
        try:
            agent = (process / 'comm').read_text().strip()
            if agent not in ('codex', 'agy'):
                continue
            raw = (process / 'cmdline').read_bytes()
            args = [part.decode('utf-8', 'replace') for part in raw.split(b'\0') if part]
            if not args:
                continue
            env = (process / 'environ').read_bytes().split(b'\0')
            if any(item.partition(b'=')[0] in _MARKERS and item.partition(b'=')[2] for item in env):
                continue
            if any(item in (b'SESSION_ROLE=remote',) for item in env):
                continue
            app = agent == 'codex' and args[1:2] == ['app-server']
            if not app and not _interactive_args(agent, args[1:]):
                continue
            pid = int(process.name)
            threads = []
            if agent == 'codex':
                for fd in (process / 'fd').iterdir():
                    try:
                        target = Path(os.readlink(fd))
                    except OSError:
                        continue
                    if not (target.name.startswith('rollout-') and target.suffix == '.jsonl'):
                        continue
                    facts = _rollout(target, repo)
                    if facts is not None:
                        threads.append(facts)
            if not threads:
                if app or not _within(os.readlink(process / 'cwd'), repo):
                    continue
                threads = [(None, None)]
            for sid, tokens in threads:
                identity = (agent, sid) if sid else (agent, pid)
                if identity in seen:
                    continue
                seen.add(identity)
                label = 'Codex' if agent == 'codex' else 'AGY'
                rows.append({'pid': pid, 'agent': agent, 'session_id': sid,
                             'name': f'{label} {sid or pid}', 'tokens': tokens, 'decider': False})
        except (OSError, ValueError):
            continue
    session_ids = {row['session_id'] for row in rows
                   if row['agent'] == 'codex' and row['session_id']}
    titles = _codex_titles(session_index if session_index is not None else
                           Path.home() / '.codex' / 'session_index.jsonl', session_ids)
    for row in rows:
        if row['agent'] == 'codex' and titles.get(row['session_id']):
            row['name'] = f"Codex {titles[row['session_id']]}"
    return rows
