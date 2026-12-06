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
import subprocess
import sqlite3
from urllib.parse import unquote, urlsplit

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
_SS_TIMEOUT = 0.8


def _socket_inode(target: str) -> str | None:
    """Extract a positive socket inode from a /proc/<pid>/fd symlink target."""
    if not (target.startswith('socket:[') and target.endswith(']')):
        return None
    inode = target[8:-1]
    return inode if inode.isdigit() and inode != '0' else None


def _unix_stream_peers(*, timeout: float = _SS_TIMEOUT) -> dict[str, set[str]]:
    """Read established Unix stream socket peer inodes via ss -xHn; fail open."""
    try:
        result = subprocess.run(
            ['ss', '-xHn'], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    if result.returncode != 0:
        return {}
    peers: dict[str, set[str]] = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 8 or fields[0] != 'u_str' or fields[1] != 'ESTAB':
            continue
        local, peer = fields[5], fields[7]
        if local.isdigit() and peer.isdigit() and local != '0' and peer != '0' and local != peer:
            peers.setdefault(local, set()).add(peer)
            peers.setdefault(peer, set()).add(local)
    return peers


def _connected_cli_pids(cli_sockets: dict[int, set[str]], backend_sockets: set[str]) -> set[int]:
    """Return Codex CLI PIDs connected to a proven app-server backend socket."""
    if not cli_sockets or not backend_sockets:
        return set()
    peers = _unix_stream_peers()
    if not peers:
        return set()
    return {
        pid for pid, inodes in cli_sockets.items()
        if any(peers.get(inode, set()) & backend_sockets for inode in inodes)
    }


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


def _agy_candidates(process: Path) -> list[tuple[Path, str]]:
    """Identify conversations only from this process's open database or presence lock paths."""
    candidates = []
    try:
        fds = sorted((process / 'fd').iterdir(), key=lambda p: p.name)
    except OSError:
        return candidates
    for fd in fds:
        try:
            target = Path(os.readlink(fd))
        except OSError:
            continue
        is_conversation_db = target.parent.name == 'conversations' and target.suffix == '.db'
        is_presence_lock = target.parent.name == 'presence' and target.suffix == '.lock'
        if (is_conversation_db or is_presence_lock) and target.stem:
            candidate = (target.parent.parent, target.stem)
            if candidate not in candidates:
                candidates.append(candidate)
    return candidates


def _agy_summaries(app: Path, cids: set[str]) -> dict[str, tuple]:
    """One read-only query per app directory, restricted to open conversations."""
    db = app / 'conversation_summaries.db'
    try:
        connection = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=0.2)
        try:
            placeholders = ','.join('?' for _ in cids)
            return {row[0]: row[1:] for row in connection.execute(
                'SELECT conversation_id, title, workspace_uris, parent_conversation_id, '
                f'nesting_depth FROM conversation_summaries WHERE conversation_id IN ({placeholders})',
                sorted(cids))}
        finally:
            connection.close()
    except sqlite3.Error:
        return {}


def _agy_workspaces(value) -> list[str]:
    try:
        uris = json.loads(value)
        if not isinstance(uris, list) or not all(isinstance(uri, str) for uri in uris):
            return []
        paths = []
        for uri in uris:
            parsed = urlsplit(uri)
            if parsed.scheme == 'file' and parsed.netloc in ('', 'localhost') and parsed.path.startswith('/'):
                paths.append(unquote(parsed.path))
        return paths
    except (TypeError, ValueError):
        return []


def _agy_token(value) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            pass
    return None


def _agy_transcript(path: Path) -> tuple[int | None, str | None]:
    """Latest planner context and explicit user title from one bounded tail."""
    try:
        with path.open('rb') as stream:
            end = stream.seek(0, 2)
            stream.seek(max(0, end - _ROLLOUT_TAIL_BYTES))
            lines = stream.read(_ROLLOUT_TAIL_BYTES).split(b'\n')
            if end > _ROLLOUT_TAIL_BYTES:
                lines = lines[1:]
    except OSError:
        return None, None
    tokens, prompt = None, None
    planner_seen = False
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        if not planner_seen and record.get('type') == 'PLANNER_RESPONSE':
            planner_seen = True
            values = [record.get('input_tokens'), record.get('cache_read_tokens')]
            parsed = [_agy_token(value) for value in values]
            if any(value is not None for value in values) and all(
                    value is None or number is not None for value, number in zip(values, parsed)):
                input_tokens, cache_read_tokens = (number or 0 for number in parsed)
                tokens = input_tokens + cache_read_tokens
        if (prompt is None and record.get('type') == 'USER_INPUT'
                and record.get('source') == 'USER_EXPLICIT'):
            content = record.get('content')
            if isinstance(content, str):
                _, start, rest = content.partition('<USER_REQUEST>')
                text, end_tag, _ = rest.partition('</USER_REQUEST>')
                if start and end_tag:
                    prompt = ' '.join(text.split()) or None
        if planner_seen and prompt is not None:
            break
    return tokens, prompt


def _agy_rows(candidates: list[tuple[Path, int, Path, str]], repo: Path) -> list[dict]:
    apps: dict[Path, set[str]] = {}
    for _, _, app, cid in candidates:
        apps.setdefault(app, set()).add(cid)
    summaries = {app: _agy_summaries(app, cids) for app, cids in apps.items()}
    rows: dict[str, dict] = {}
    for process, pid, app, cid in candidates:
        title, workspace, parent, depth = summaries[app].get(cid, (None, None, None, None))
        if parent or (isinstance(depth, (int, float)) and depth > 0):
            continue
        paths = _agy_workspaces(workspace)
        if paths:
            if not any(_within(path, repo) for path in paths):
                continue
        else:
            try:
                if not _within(os.readlink(process / 'cwd'), repo):
                    continue
            except OSError:
                continue
        tokens, prompt = _agy_transcript(
            app / 'brain' / cid / '.system_generated' / 'logs' / 'transcript.jsonl')
        name = ' '.join(title.split()) if isinstance(title, str) else ''
        name = name or prompt or cid
        name = name[:48] + '…' if len(name) > 48 else name
        row = {'pid': pid, 'agent': 'agy', 'session_id': cid, 'name': f'AGY {name}',
               'tokens': tokens, 'decider': False}
        if cid not in rows or (rows[cid]['tokens'] is None and tokens is not None):
            rows[cid] = row
    return list(rows.values())


def discover(*, repo: Path = REPO, proc_root: Path = Path('/proc'),
             session_index: Path | None = None) -> list[dict]:
    """Rows for proven Codex/AGY interactive processes; inaccessible facts fail closed."""
    repo = Path(repo).resolve()
    rows = []
    seen = set()
    agy_candidates = []
    backend_sockets: set[str] = set()
    cli_sockets: dict[int, set[str]] = {}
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
            if agent == 'agy':
                candidates = _agy_candidates(process)
                if candidates:
                    agy_candidates.extend((process, pid, app_dir, cid) for app_dir, cid in candidates)
                    continue
            threads = []
            sockets: set[str] = set()
            if agent == 'codex':
                try:
                    fds = list((process / 'fd').iterdir())
                except OSError:
                    fds = []
                for fd in fds:
                    try:
                        raw_target = os.readlink(fd)
                    except OSError:
                        continue
                    inode = _socket_inode(raw_target)
                    if inode is not None:
                        sockets.add(inode)
                        continue
                    target = Path(raw_target)
                    if not (target.name.startswith('rollout-') and target.suffix == '.jsonl'):
                        continue
                    facts = _rollout(target, repo)
                    if facts is not None:
                        threads.append(facts)
            if not threads:
                if app or not _within(os.readlink(process / 'cwd'), repo):
                    continue
                if agent == 'codex' and sockets:
                    cli_sockets[pid] = sockets
                threads = [(None, None)]
            elif app:
                backend_sockets.update(sockets)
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
    rows.extend(_agy_rows(agy_candidates, repo))
    hidden_cli = _connected_cli_pids(cli_sockets, backend_sockets)
    rows = [row for row in rows
            if not (row['agent'] == 'codex' and row['session_id'] is None and row['pid'] in hidden_cli)]
    session_ids = {row['session_id'] for row in rows
                   if row['agent'] == 'codex' and row['session_id']}
    titles = _codex_titles(session_index if session_index is not None else
                           Path.home() / '.codex' / 'session_index.jsonl', session_ids)
    for row in rows:
        if row['agent'] == 'codex' and titles.get(row['session_id']):
            row['name'] = f"Codex {titles[row['session_id']]}"
    return rows
