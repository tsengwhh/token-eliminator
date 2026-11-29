#!/usr/bin/env python3
#: role: cli
"""issues/240: a read-only local web dashboard over `board_model.snapshot()`.

    ./tools/board_serve.py [--port 8765] [--for 28800]

Binds 127.0.0.1 only, optionally registers its address, decides nothing: `/api/snapshot` calls
`board_model.snapshot()` fresh on every request and `/` is one self-contained page
(inline CSS/JS, no external resources) that polls it every 5 seconds.
`--port 0` picks an ephemeral port; `--for` bounds the process lifetime.
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import tempfile
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))

from protocol_roots import core_root  # noqa: E402
CORE = core_root()

import agy_quota  # noqa: E402
import board_model  # noqa: E402
import claude_quota  # noqa: E402
import codex_quota  # noqa: E402
import unmerged_work  # noqa: E402

HOST = '127.0.0.1'
PORT_ATTEMPTS = 10
# issues/272: the page polls /api/codex_quota once a minute; the app-server
# query (~2 s, one subprocess) runs at most once per QUOTA_TTL seconds.
QUOTA_TTL = 60
# issues/566: the CLI fallback for claude costs ~25 s and a whole claude session,
# so it is refreshed far less often than the cheap sources.
CLAUDE_CLI_TTL = 300
CLAUDE_SNAPSHOT_MAX_AGE = 600
_quota_lock = threading.Lock()
_quota_cache: dict = {}  # name -> (monotonic time of the query, payload, ttl)
_quota_refreshing: dict = {}  # name -> the background refresh thread (tests may join it)
_quota_fetch_locks = {name: threading.Lock() for name in ('codex', 'claude', 'agy')}


def _quota_fetch_store(name: str, fetch, ttl_of) -> dict:
    """Run `fetch` and write the result (or an error payload) to the cache."""
    try:
        payload = dict(fetch())
    except Exception as exc:  # the server must outlive a failed query
        payload = {'error': f'{type(exc).__name__}: {exc}'}
    payload['fetched_at'] = time.time()
    with _quota_lock:
        _quota_cache[name] = (time.monotonic(), payload, ttl_of(payload))
    return payload


def _quota_refresh_behind(name: str, fetch, ttl_of) -> None:
    """Start one background refresh unless one is already running. Caller holds `_quota_lock`."""
    running = _quota_refreshing.get(name)
    if running is not None and running.is_alive():
        return

    def run():
        with _quota_fetch_locks[name]:
            _quota_fetch_store(name, fetch, ttl_of)

    thread = threading.Thread(target=run, daemon=True, name=f'quota-refresh-{name}')
    _quota_refreshing[name] = thread
    thread.start()


def _quota_serve(name: str, fetch, ttl_of) -> dict:
    """Serve the cached payload at once; refresh behind it when it is stale.

    Only an empty cache (never queried) waits for the query, single-flight per source."""
    with _quota_lock:
        entry = _quota_cache.get(name)
        if entry is not None:
            if time.monotonic() - entry[0] >= entry[2]:
                _quota_refresh_behind(name, fetch, ttl_of)
            return entry[1]
    with _quota_fetch_locks[name]:
        with _quota_lock:
            entry = _quota_cache.get(name)
        if entry is not None:
            return entry[1]
        return _quota_fetch_store(name, fetch, ttl_of)


def _quota_prewarm(name: str, fetch, ttl_of) -> None:
    with _quota_lock:
        if name not in _quota_cache:
            _quota_refresh_behind(name, fetch, ttl_of)


def _fixed_ttl(_payload: dict) -> int:
    return QUOTA_TTL


def _codex_fetch() -> dict:
    return codex_quota.fetch_quota()


def codex_quota_payload() -> dict:
    return _quota_serve('codex', _codex_fetch, _fixed_ttl)


# `issues/327`: one snapshot serves every request for SNAPSHOT_TTL seconds;
# requests that arrive while one is being computed wait for it instead of
# each computing their own (several tabs polling used to pile up).
SNAPSHOT_TTL = 2
_snapshot_lock = threading.Lock()
_snapshot_cache = None  # (monotonic time it was computed, JSON bytes)


# `issues/565`: what does not change between two snapshots is not recomputed.
# `ages` (one `git log` over all history) is reused while HEAD is the same; a
# `Ticket` is reused while its file's (mtime, size) is the same -- only `age`
# depends on `now`, and it is reset on every reuse.
_ages_cache = None  # (HEAD sha, ages)
_ticket_cache: dict = {}  # path -> (st_mtime_ns, st_size, Ticket)


def _head_sha() -> str | None:
    try:
        out = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=board_model.REPO,
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and sha else None


def _cached_ages() -> dict:
    global _ages_cache
    head = _head_sha()
    if head is not None and _ages_cache is not None and _ages_cache[0] == head:
        return _ages_cache[1]
    ages = board_model.last_touched()
    _ages_cache = (head, ages) if head is not None else None
    return ages


def _cached_tickets(ages: dict, now: float) -> list:
    tickets = []
    seen = set()
    for path in _ticket_paths():
        seen.add(path)
        try:
            st = path.stat()
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        hit = _ticket_cache.get(path) if key is not None else None
        if hit is not None and hit[:2] == key:
            ticket = hit[2]
            ticket.age = board_model.age_text(ages.get(ticket.full_path), now=now)
        else:
            ticket = board_model.Ticket(path, ages, now)
            if key is not None:
                _ticket_cache[path] = (*key, ticket)
        tickets.append(ticket)
    for path in [p for p in _ticket_cache if p not in seen]:
        del _ticket_cache[path]
    return tickets


# `issues/569`: `unmerged_non_document_commits` (22 git subprocesses, ~0.25 s) is a
# pure function of the branches and the worktree list: master's sha, each
# branch's sha and the diff against master are all decided by the
# `refs/heads` (name, sha) pairs, `DOCUMENT_PREFIXES` is read once at import.
# So the result is reused while both stay the same. A key that cannot be read
# is never cached -- the scan then runs fresh, as before.
_unmerged_cache = None  # (key, unmerged list)


def _unmerged_key(repo) -> tuple[str, str] | None:
    parts = []
    for args in (['for-each-ref', '--format=%(refname) %(objectname)', 'refs/heads'],
                 ['worktree', 'list', '--porcelain']):
        try:
            out = subprocess.run(['git', *args], cwd=repo, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode != 0:
            return None
        parts.append(out.stdout)
    return (parts[0], parts[1])


def _cached_unmerged() -> list:
    global _unmerged_cache
    key = _unmerged_key(board_model.REPO)
    if key is not None and _unmerged_cache is not None and _unmerged_cache[0] == key:
        return _unmerged_cache[1]
    unmerged = unmerged_work.unmerged_non_document_commits(board_model.REPO)
    _unmerged_cache = (key, unmerged) if key is not None else None
    return unmerged


def snapshot_body() -> bytes:
    global _snapshot_cache
    with _snapshot_lock:
        if _snapshot_cache is not None and time.monotonic() - _snapshot_cache[0] < SNAPSHOT_TTL:
            return _snapshot_cache[1]
        # Same single `git log` scan `board.main()` does, injected so
        # `snapshot()` does not scan again itself (issues/153, issues/240).
        now = board_model._board_now()
        ages = _cached_ages()
        tickets = _cached_tickets(ages, now)
        snap = board_model.snapshot(now=now, tickets=tickets, unmerged=_cached_unmerged())
        _snapshot_cache = (time.monotonic(), json.dumps(snap, ensure_ascii=False).encode())
        return _snapshot_cache[1]


_AGY_SNAPSHOT_GROUPS = (
    ('gemini-', 'Gemini Models'),
    ('3p-', 'Claude and GPT models'),
)


def _agy_statusline_snapshot() -> dict | None:
    """The agy status line's `agy-rate-limits.json`, when it is fresh and complete."""
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime:
        return None
    try:
        data = json.loads((Path(runtime) / 'agy-rate-limits.json').read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    saved_at = data.get('saved_at')
    if not _is_number(saved_at) or time.time() - saved_at > CLAUDE_SNAPSHOT_MAX_AGE:
        return None
    quota = data.get('quota')
    if not isinstance(quota, dict) or not quota:
        return None
    groups = []
    for prefix, display in _AGY_SNAPSHOT_GROUPS:
        parsed = {}
        for suffix, key in (('weekly', 'weekly'), ('5h', 'five_hour')):
            info = quota.get(prefix + suffix)
            if not isinstance(info, dict):
                continue
            if not _is_number(info.get('remaining_fraction')) or not isinstance(info.get('reset_time'), str):
                return None
            try:
                parsed[key] = agy_quota._parse_bucket(info)
            except (ValueError, KeyError, TypeError):
                return None
        if not parsed:
            continue
        weekly = parsed.get('weekly')
        five_hour = parsed.get('five_hour')
        ref = weekly or five_hour
        entry = {
            'name': display,
            'remaining_percent': ref['remaining_percent'],
            'resets_at': ref['resets_at'],
        }
        if weekly is not None:
            entry['weekly'] = weekly
        if five_hour is not None:
            entry['five_hour'] = five_hour
        groups.append(entry)
    if not groups:
        return None
    primary = next((g for g in groups if 'gemini' in g['name'].lower()), groups[0])
    five_src = primary.get('five_hour')
    week_src = primary.get('weekly') or primary
    return {
        'groups': groups,
        'five_hour': {
            'used_percent': 100 - five_src['remaining_percent'] if five_src else 0,
            'resets_at': five_src['resets_at'] if five_src else None,
        },
        'weekly': {
            'used_percent': 100 - week_src['remaining_percent'] if week_src else 0,
            'resets_at': week_src['resets_at'] if week_src else None,
        },
        'source': 'statusline',
    }


def _agy_fetch() -> dict:
    return _agy_statusline_snapshot() or agy_quota.fetch_quota()


def agy_quota_payload() -> dict:
    return _quota_serve('agy', _agy_fetch, _fixed_ttl)


def _claude_statusline_snapshot() -> dict | None:
    """The status line's `claude-rate-limits.json`, when it is fresh and complete."""
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if not runtime:
        return None
    try:
        data = json.loads((Path(runtime) / 'claude-rate-limits.json').read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    saved_at = data.get('saved_at')
    if not _is_number(saved_at) or time.time() - saved_at > CLAUDE_SNAPSHOT_MAX_AGE:
        return None
    out = {}
    for key, name in (('five_hour', 'five_hour'), ('seven_day', 'weekly')):
        window = data.get(key)
        if not isinstance(window, dict):
            return None
        used = window.get('used_percentage')
        if not _is_number(used):
            return None
        resets_at = window.get('resets_at')
        out[name] = {'used_percent': round(used),
                     'resets_at': int(resets_at) if _is_number(resets_at) else None}
    out['source'] = 'statusline'
    return out


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _claude_fetch() -> dict:
    return _claude_statusline_snapshot() or claude_quota.fetch_quota()


def _claude_ttl(payload: dict) -> int:
    return QUOTA_TTL if payload.get('source') == 'statusline' else CLAUDE_CLI_TTL


def claude_quota_payload() -> dict:
    return _quota_serve('claude', _claude_fetch, _claude_ttl)


PAGE = r"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>board · {{repo_name}}</title>
<style>
:root {
  --bg: #f6f7f9; --fg: #1d2330; --muted: #667085; --card: #ffffff; --line: #dde1e8;
  --green: #1a7f4b; --red: #c0342b; --amber: #b7791f; --blue: #2b6cb0; --on-color: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #12151b; --fg: #e6e9ef; --muted: #98a2b3; --card: #1b2029; --line: #2c3340;
    --green: #3fb27f; --red: #e5584d; --amber: #e0a43a; --blue: #63a4e8; --on-color: #0e1116;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", "Microsoft JhengHei", "PingFang TC", "Noto Sans TC", "Noto Sans CJK TC", sans-serif; }
main { margin: 0 auto; padding: 0 24px 32px; }
#boards { display: flex; gap: 8px; overflow-x: auto; padding: 8px 24px;
  border-bottom: 1px solid var(--line); background: var(--card); }
#boards a { flex: none; color: var(--fg); text-decoration: none; padding: 4px 12px;
  border-radius: 6px; border: 1px solid var(--line); }
#boards a[aria-current="page"] { color: var(--on-color); background: var(--blue); border-color: var(--blue); }
#bar { padding: 12px 24px; border-bottom: 1px solid var(--line); background: var(--card); }
#bar .inner { display: flex; flex-wrap: wrap; gap: 8px; }
.pill { padding: 4px 12px; border-radius: 999px; font-weight: 600; border: 1px solid var(--line);
  background: var(--card); color: var(--fg); }
.pill.green { background: var(--green); color: var(--on-color); border-color: var(--green); }
.pill.red { background: var(--red); color: var(--on-color); border-color: var(--red); }
.pill.amber { background: var(--amber); color: var(--on-color); border-color: var(--amber); }
#sessions .sess { display: grid; grid-template-columns: minmax(0, 200px) 1fr auto; align-items: center;
  gap: 12px; padding: 4px 0 4px 10px; border-left: 3px solid transparent; }
#sessions .sess.over { border-left-color: var(--amber); }
#sessions .sess-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#sessions .sess-name.decider { font-weight: 700; }
#sessions .sess-meter { position: relative; height: 10px; border-radius: 5px; background: var(--line); }
#sessions .sess-fill { height: 100%; border-radius: 5px; }
#sessions .sess-marker { position: absolute; top: -4px; bottom: -4px; border-left: 1px dashed var(--amber); }
#sessions .sess-label { position: absolute; bottom: 14px; transform: translateX(-50%); white-space: nowrap;
  font-size: 12px; color: var(--muted); }
#sessions .sess-head .sess-meter { background: none; }
#sessions .sess-num { text-align: right; min-width: 6.5em; font-variant-numeric: tabular-nums; }
#sessions .sess.over .sess-num { color: var(--amber); font-weight: 700; }
#sessions .sess-hint { margin-left: 6px; color: var(--amber); font-weight: 600; }
#culprit { margin: 8px 0 0; font-weight: 600; word-break: break-word; color: var(--red); }
#trunk-details, #verify-progress { margin: 8px 0 0; word-break: break-word; }
#verify-progress progress { width: min(100%, 360px); margin-right: 8px; accent-color: var(--amber); }
#trunk-compare, #quota { margin: 6px 0 0; font-size: 13px; word-break: break-word; }
#quota { font-size: 12px; line-height: 20px; }
#bar .left { min-width: 0; }
.qrow, .qhead { display: grid; grid-template-columns: 52px 194px 194px; align-items: center; }
.qhead { color: var(--muted); font-weight: 600; font-size: 11px; line-height: 18px; }
.qname { font-weight: 600; color: var(--fg); }
.qcell { display: flex; align-items: center; gap: 6px; min-width: 0; }
.qbar { flex: none; width: 70px; height: 6px; border-radius: 3px; background: var(--line); overflow: hidden; }
.qfill { height: 100%; min-width: 2px; border-radius: 3px; }
.qfill.green { background: var(--green); } .qfill.amber { background: var(--amber); } .qfill.red { background: var(--red); }
.qpct { font-weight: 700; flex: none; }
.qpct.green { color: var(--green); } .qpct.amber { color: var(--amber); } .qpct.red { color: var(--red); }
.qreset, .qnote, .qlegend, .qerr, .qdash { font-size: 11px; color: var(--muted); }
.qreset { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qerr { grid-column: 2 / span 2; font-size: 12px; }
.qnote { line-height: 16px; }
.qlegend { display: none; line-height: 16px; }
@media (min-width: 1101px) {
  #bar { display: grid; grid-template-columns: minmax(0, 1fr) auto; min-height: 112px; }
  #bar .left { padding-right: 24px; border-right: 1px solid var(--line); }
  #bar #quota { margin: 0 0 0 24px; width: 440px; }
}
#banner { display: none; margin: 12px 0 0; padding: 6px 12px; border-radius: 8px; font-size: 13px;
  background: var(--amber); color: var(--on-color); }
h2 { font-size: 16px; margin: 24px 0 8px; }
#kanban { display: flex; align-items: flex-start; gap: 10px; overflow-x: auto; padding-bottom: 8px; }
.col { flex: 0 0 220px; min-width: 0; background: color-mix(in srgb, var(--line) 45%, var(--bg));
  border: 1px solid var(--line); border-radius: 10px; padding: 8px; }
.colhead { display: flex; justify-content: space-between; padding: 0 2px 8px; font-weight: 700; font-size: 14px; }
.colhead .count { color: var(--muted); font-weight: 400; font-size: 13px; }
.col.extra .colname { color: var(--red); }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 8px 10px; margin-bottom: 8px; cursor: pointer; }
.card:last-child { margin-bottom: 0; }
.replay { display: none; margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--line); font-size: 11.5px; color: var(--muted); }
.replay.open { display: block; }
.replay-line { line-height: 1.45; overflow-wrap: anywhere; }
.cardnum { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 12px; font-weight: 700; color: var(--muted); }
.replay-toggle { background: transparent; border: 1px solid var(--line); border-radius: 6px; padding: 1px 6px; font-size: 11px; color: var(--muted); cursor: pointer; }
.ticket-link { color: inherit; text-decoration: none; }
.ticket-link:hover { color: var(--blue); text-decoration: underline; }
.chip { float: right; font-size: 12px; color: var(--muted); border: 1px solid var(--line); border-radius: 999px; padding: 0 8px; background: var(--bg); }
.title { font-weight: 700; font-size: 13.5px; line-height: 1.4; overflow-wrap: anywhere;
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.meta { font-size: 12px; color: var(--muted); margin-top: 2px; }
.running { margin-top: 6px; padding: 6px 8px; border-radius: 6px; font-size: 12px;
  border: 1px solid var(--blue); background: color-mix(in srgb, var(--blue) 10%, var(--card)); }
.running b { color: var(--blue); }
.running .progress { color: var(--muted); overflow-wrap: anywhere; }
.empty { text-align: center; color: var(--muted); font-size: 12px; padding: 12px 0; }
.muted { color: var(--muted); }
table { width: 100%; border-collapse: collapse; background: var(--card);
  border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--line);
  vertical-align: top; word-break: break-word; }
th { color: var(--muted); font-weight: 600; font-size: 13px; }
tr:last-child td { border-bottom: 0; }
.cmd { display: flex; gap: 8px; align-items: center; background: var(--card);
  border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; margin: 4px 0; }
.cmd code { flex: 1; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13px; }
button { font: inherit; border: 1px solid var(--line); background: var(--bg); color: var(--fg);
  border-radius: 6px; padding: 2px 10px; cursor: pointer; }
.dispatch-tag { display: inline-block; max-width: 100%; box-sizing: border-box; overflow-wrap: anywhere;
  margin-top: 6px; padding: 0 6px; border: 1px solid; border-radius: 4px; font-size: 11px; }
.dispatch-tag.amber, .decision-result.amber { color: var(--amber); }
.dispatch-tag.red { color: var(--red); }
.dispatch-tag.blue, .decision-result.blue { color: var(--blue); }
.decision-result.green { color: var(--green); }
.decision-result.red, .decision-note.red { color: var(--red); }
.decisions { font-size: 12px; }
.decision-title { width: 60%; }
.decision-result { font-weight: 600; }
.decision-ticket, .decision-action, .decision-result, .decision-note, .decision-time { white-space: nowrap; }
.decision-time { text-align: right; }
.decision-running-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.decision-running-chip { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
  border-radius: 999px; font-size: 12px; font-weight: 600; color: var(--blue);
  border: 1px solid var(--blue); background: color-mix(in srgb, var(--blue) 10%, var(--card)); }
footer { margin-top: 28px; font-size: 13px; color: var(--muted); }
@media (max-width: 700px) {
  main, #bar { padding-left: 16px; padding-right: 16px; }
  .qrow, .qhead { grid-template-columns: 46px 140px 140px; }
  .qbar { width: 40px; }
  .qhead { display: none; }
  .qlegend { display: block; }
  .qreset { display: none; }
  #sessions .sess { grid-template-columns: minmax(0, 1fr); gap: 4px; }
  #sessions .sess-head { display: none; }
  #sessions .sess-num { text-align: left; }
  th, td { padding: 6px 6px; }
  .decisions, .decisions tbody { display: block; }
  .decisions tr { display: flex; flex-wrap: wrap; padding: 8px; border-bottom: 1px solid var(--line); gap: 4px; }
  .decisions td { display: block; border: 0; padding: 0; }
  .decisions .decision-title { flex: 1; width: auto; min-width: 0; }
  .decisions .decision-action { flex-basis: auto; }
  .decisions .decision-action::after { content: ' →'; }
  .decisions .decision-result::after { content: ' ·'; }
  .decisions tr::before { content: ''; flex-basis: 100%; order: 1; }
  .decisions .decision-action, .decisions .decision-result, .decisions .decision-note, .decisions .decision-time { order: 2; }

}
</style>
</head>
<body>
<nav id="boards" aria-label="Repo 看板"></nav>
<div id="bar"><div class="left"><div class="inner" id="pills"></div><div id="culprit"></div><div id="trunk-details"></div><div id="verify-progress"></div><div id="trunk-compare" class="muted"></div></div><div id="quota" class="muted"></div></div>
<main>
<div id="banner">連不到 board_serve（資料可能已過期）</div>
<h2>看板 · {{repo_name}}</h2><div id="kanban"></div>
<h2>Session context</h2><div id="sessions"></div>
<h2>最近裁決</h2><div id="recent-decisions"></div>
<footer id="foot">載入中…</footer>
</main>
<script>
const $ = (id) => document.getElementById(id);

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}
function renderBoards(boards) {
  const links = boards.map((board) => {
    const link = el('a', '', board.name);
    link.href = board.url;
    if (board.current) link.setAttribute('aria-current', 'page');
    return link;
  });
  $('boards').replaceChildren(...links);
}
async function pollBoards() {
  if (document.hidden) { setTimeout(pollBoards, 60000); return; }
  try {
    const response = await fetch('/boards.json', {cache: 'no-store'});
    if (response.ok) renderBoards(await response.json());
  } catch (_) { /* Keep existing links during a transient failure. */ }
  setTimeout(pollBoards, 60000);
}
function shortTicket(rel) {
  const base = String(rel).split('/').pop();
  const found = base.match(/^(\d+)/);
  return found ? found[1] : base;
}
function baseName(rel) { return String(rel).split('/').pop(); }
function sha(value) { return value ? String(value).slice(0, 12) : '?'; }
function pad2(n) { return String(n).padStart(2, '0'); }
function sameDay(at, now) { return at.getFullYear() === now.getFullYear() && at.getMonth() === now.getMonth() && at.getDate() === now.getDate(); }
// Reset times read HH:MM when they fall today and MM/DD otherwise.
function resetFromEpoch(epoch, now) {
  const at = new Date(epoch * 1000);
  return sameDay(at, now) ? pad2(at.getHours()) + ':' + pad2(at.getMinutes()) : pad2(at.getMonth() + 1) + '/' + pad2(at.getDate());
}
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
// claude reports e.g. "Nov 1, 6:49pm (Asia/Taipei)"; anything else is shown as received.
function resetFromClaudeText(text, now) {
  const found = /^([A-Z][a-z]{2}) (\d{1,2}), (\d{1,2})(?::(\d{2}))?\s*([ap]m)\b/i.exec(text || '');
  const month = found ? MONTHS.indexOf(found[1]) : -1;
  if (month < 0) return text || '?';
  const day = Number(found[2]);
  if (month === now.getMonth() && day === now.getDate()) {
    return pad2(Number(found[3]) % 12 + (found[5].toLowerCase() === 'pm' ? 12 : 0)) + ':' + pad2(Number(found[4] || 0));
  }
  return pad2(month + 1) + '/' + pad2(day);
}
function quotaCell(remaining, reset) {
  const cls = remaining < 15 ? 'red' : remaining < 40 ? 'amber' : 'green';
  const cell = el('div', 'qcell');
  const bar = el('div', 'qbar');
  const fill = el('div', 'qfill ' + cls);
  fill.style.width = Math.max(0, Math.min(100, remaining)) + '%';
  bar.appendChild(fill);
  cell.appendChild(bar);
  cell.appendChild(el('span', 'qpct ' + cls, remaining + '%'));
  cell.appendChild(el('span', 'qreset', reset));
  return cell;
}
function quotaRow(name, cells) {
  const row = el('div', 'qrow');
  row.appendChild(el('span', 'qname', name));
  cells.forEach((cell) => row.appendChild(cell));
  return row;
}
function quotaErrorRow(name, q) {
  return quotaRow(name, [el('span', 'qerr', '查不到（' + q.error + '）')]);
}
function remainingOf(window_) { return window_ && typeof window_.used_percent === 'number' ? 100 - window_.used_percent : null; }
function dashCell() { return el('span', 'qdash', '—'); }
function codexRow(q, now) {
  if (q.error) return quotaErrorRow('codex', q);
  const cell = (w) => remainingOf(w) === null ? dashCell() : quotaCell(remainingOf(w), resetFromEpoch(w.resets_at, now));
  return quotaRow('codex', [cell(q.five_hour), cell(q.weekly)]);
}
function claudeRow(q, now) {
  if (q.error) return quotaErrorRow('claude', q);
  const reset = (w) => typeof w.resets_at === 'number' ? resetFromEpoch(w.resets_at, now) : resetFromClaudeText(w.resets_text, now);
  const cell = (w) => remainingOf(w) === null ? dashCell() : quotaCell(remainingOf(w), reset(w));
  return quotaRow('claude', [cell(q.five_hour), cell(q.weekly)]);
}
function agyGroupName(g) { return g.name.replace(' Models', '').replace('Claude and GPT', 'Claude/GPT'); }
function agyResetText(ts, now) { return typeof ts === 'number' && ts > 0 ? resetFromEpoch(ts, now) : ''; }
function agyRow(q, now) {
  if (q.error) return quotaErrorRow('agy', q);
  const groups = q.groups || [];
  const primary = groups.find((g) => /gemini/i.test(g.name || '')) || groups[0];
  if (!primary) return quotaRow('agy', [dashCell(), dashCell()]);
  const label = agyGroupName(primary);
  const fiveReset = primary.five_hour ? agyResetText(primary.five_hour.resets_at, now) : '';
  const five = primary.five_hour ? quotaCell(primary.five_hour.remaining_percent, fiveReset ? label + ' ' + fiveReset : label) : dashCell();
  const weekSrc = primary.weekly || primary;
  const weekReset = agyResetText(weekSrc.resets_at, now);
  const week = quotaCell(weekSrc.remaining_percent, weekReset ? label + ' ' + weekReset : label);
  return quotaRow('agy', [five, week]);
}
function quotaNote(payloads) {
  const credits = payloads.codex && payloads.codex.reset_credits;
  return credits && credits.availableCount > 0 ? 'codex 免費重置 ' + credits.availableCount + ' 次' : '';
}
function renderQuotaPanel(payloads, now) {
  const panel = $('quota');
  panel.replaceChildren();
  const head = el('div', 'qhead');
  head.appendChild(el('span', '', ''));
  head.appendChild(el('span', '', '5 小時'));
  head.appendChild(el('span', '', '每週'));
  panel.appendChild(head);
  panel.appendChild(codexRow(payloads.codex, now));
  panel.appendChild(claudeRow(payloads.claude, now));
  panel.appendChild(agyRow(payloads.agy, now));
  const note = quotaNote(payloads, now);
  if (note) panel.appendChild(el('div', 'qnote', note));
  panel.appendChild(el('div', 'qlegend', '左欄 5 小時 ｜ 右欄每週'));
}
async function quotaPayload(url) {
  try {
    const resp = await fetch(url, { cache: 'no-store' });
    return await resp.json();
  } catch (err) {
    return { error: '連不到 board_serve' };
  }
}
async function tickQuota() {
  const [codex, claude, agy] = await Promise.all([
    quotaPayload('/api/codex_quota'), quotaPayload('/api/claude_quota'), quotaPayload('/api/agy_quota'),
  ]);
  renderQuotaPanel({ codex, claude, agy }, new Date());
}

function copyText(text, button) {
  const done = () => { button.textContent = '已複製'; setTimeout(() => { button.textContent = '複製'; }, 1200); };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
  } else {
    fallbackCopy(text, done);
  }
}
function fallbackCopy(text, done) {
  const area = document.createElement('textarea');
  area.value = text;
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  try { document.execCommand('copy'); done(); } catch (err) { /* nothing more to try */ }
  document.body.removeChild(area);
}

function table(headers, rows) {
  const tbl = el('table');
  const head = el('tr');
  headers.forEach((h) => head.appendChild(el('th', '', h)));
  tbl.appendChild(head);
  rows.forEach((row) => {
    const tr = el('tr');
    row.forEach((cell) => tr.appendChild(el('td', '', cell)));
    tbl.appendChild(tr);
  });
  return tbl;
}

// Column order lives here and only here; a status outside it gets its own last column.
const KANBAN_COLUMNS = ['待派', '開發中', '審核中', '待關票', '退回待裁', '等資訊', '等使用者', '草稿'];
const CLASH_LABEL = /^撞到 \d+（.*）$/;
function columnOf(status, stage) {
  if (KANBAN_COLUMNS.includes(status)) return status;
  if (status === '待審') return '審核中';
  if (CLASH_LABEL.test(status)) return stage === 'review' ? '審核中' : KANBAN_COLUMNS[0];
  return /^等 .* 落地$/.test(status) ? KANBAN_COLUMNS[0] : status;
}
function ticketKey(rel) { return String(rel).replace(/^\.scratch\//, ''); }
const STAGE_LABELS = {implement: '開發', review: '審核', close: '關票'};
function stageLabel(stage) {
  if (!stage) return '';
  return Object.prototype.hasOwnProperty.call(STAGE_LABELS, stage) ? STAGE_LABELS[stage] : stage;
}
function replayTime(ts) {
  const at = new Date(ts);
  if (Number.isNaN(at.getTime())) return '--:--';
  return pad2(at.getHours()) + ':' + pad2(at.getMinutes());
}
function formatReplayEvent(ev) {
  const t = replayTime(ev.ts);
  if (ev.kind === 'status') return t + ' · 狀態 → ' + ev.status + ' (' + ev.sha + ')';
  const details = [
    ev.agent || '',
    ev.model || '',
    ev.wall ? ev.wall + 's' : '',
    ev.exit !== '' && ev.exit !== undefined && ev.exit !== null ? 'exit=' + ev.exit : '',
    ev.reason || '',
  ].filter(Boolean);
  return t + ' · ' + ev.stage + ' ' + ev.event + (details.length ? ' · ' + details.join(' ') : '');
}
function ticketLink(rel) {
  const link = el('a', 'ticket-link', '#' + shortTicket(rel));
  link.href = '/ticket?ticket=' + encodeURIComponent(rel);
  link.target = '_blank';
  link.rel = 'noopener';
  return link;
}
// `issues/639`: the 5-second refresh rebuilds every card, so expansion state and
// the fetched replay live here, keyed by ticketKey, instead of on the DOM node.
const expandedTickets = new Set();
const replayCache = new Map();
const replayScrollTop = new Map();
const replayNodes = new Map();
const replayInFlight = new Set();
const replayToggles = new Map();
const REPLAY_REFRESH_MS = 15000;
function renderReplayContent(replay, events) {
  replay.replaceChildren();
  if (!events || !events.length) {
    replay.appendChild(el('div', 'replay-line', '（無紀錄）'));
    return;
  }
  events.forEach((ev) => replay.appendChild(el('div', 'replay-line', formatReplayEvent(ev))));
}
async function fetchTicketReplay(ticket, key, replay, { silent } = {}) {
  if (!silent) replay.replaceChildren(el('div', 'replay-line', '載入中…'));
  if (replayInFlight.has(key)) return;
  replayInFlight.add(key);
  try {
    const resp = await fetch('/api/ticket_replay?ticket=' + encodeURIComponent(ticket), {cache: 'no-store'});
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const data = await resp.json();
    replayCache.set(key, { events: data.events || [], fetchedAt: Date.now() });
    const current = replayNodes.get(key);
    if (current && expandedTickets.has(key)) {
      const top = current.scrollTop;
      renderReplayContent(current, data.events || []);
      current.scrollTop = top;
    }
  } catch (_) {
    const current = replayNodes.get(key);
    if (!silent && current && expandedTickets.has(key) && !replayCache.has(key))
      current.replaceChildren(el('div', 'replay-line', '載入失敗'));
  } finally {
    replayInFlight.delete(key);
  }
}
// `issues/640`: the explicit toggle button mirrors whether the replay is open.
function syncToggleButton(btn, opened) {
  if (!btn) return;
  btn.textContent = opened ? '收合 ▾' : '歷程 ▸';
  btn.setAttribute('aria-expanded', opened ? 'true' : 'false');
}
function showReplay(ticket, key, replay, live) {
  const cached = replayCache.get(key);
  if (!cached) {
    fetchTicketReplay(ticket, key, replay, { silent: false });
    return;
  }
  renderReplayContent(replay, cached.events);
  replay.scrollTop = replayScrollTop.get(key) || 0;
  if (live || Date.now() - cached.fetchedAt >= REPLAY_REFRESH_MS)
    fetchTicketReplay(ticket, key, replay, { silent: true });
}
function kanbanCard(t, leg, label, dispatchable, decide) {
  const card = el('div', 'card');
  if (t.status !== label && !CLASH_LABEL.test(t.status)) card.appendChild(el('span', 'chip', t.status));
  const cardnum = el('div', 'cardnum');
  const link = ticketLink(t.ticket);
  link.addEventListener('click', (e) => e.stopPropagation());
  cardnum.appendChild(link);
  const toggle = el('button', 'replay-toggle');
  toggle.setAttribute('type', 'button');
  syncToggleButton(toggle, false);
  cardnum.appendChild(toggle);
  card.appendChild(cardnum);
  card.appendChild(el('div', 'title', t.title || baseName(t.ticket).replace(/\.md$/, '')));
  card.appendChild(el('div', 'meta', (t.agent ? t.agent + ' · ' : '') + t.owner + ' · ' + stageLabel(t.stage) + ' · 停 ' + t.age));
  if (CLASH_LABEL.test(t.status)) card.appendChild(el('span', 'dispatch-tag red', t.status));
  if (label === '待派') {
    if (dispatchable.uncertain.some((rel) => ticketKey(rel) === ticketKey(t.ticket)))
      card.appendChild(el('span', 'dispatch-tag amber', '缺 Touches'));
    if (dispatchable.fastlane.some((rel) => ticketKey(rel) === ticketKey(t.ticket)))
      card.appendChild(el('span', 'dispatch-tag blue', '快車道沒人接'));
  }
  if ((dispatchable.fastlane_active || []).some((rel) => ticketKey(rel) === ticketKey(t.ticket))) {
    const progress = Object.entries(dispatchable.fastlane_progress || {}).find(([rel]) => ticketKey(rel) === ticketKey(t.ticket))?.[1];
    let detail = '';
    const model = progress?.model ? ' · ' + progress.model : '';
    if (progress?.ahead === 0) detail = ' · 還沒有 commit';
    else if (progress?.ahead != null && progress.last_commit_minutes != null)
      detail = ' · 領先 ' + progress.ahead + ' · 最後 commit ' + progress.last_commit_minutes + ' 分前';
    if (model && detail) detail = model + detail;
    card.appendChild(el('span', 'dispatch-tag blue', '快車道進行中' + detail));
  }
  if (leg) {
    const run = el('div', 'running');
    run.appendChild(el('b', '', '● 在跑 · 已跑 ' + (leg.minutes === null ? '?' : leg.minutes) + ' 分'));
    run.appendChild(el('div', '', (leg.agent || '—') + ' · ' + (leg.model || '—') + ' · ' + stageLabel(leg.stage)));
    if (leg.progress) run.appendChild(el('div', 'progress', leg.progress));
    card.appendChild(run);
  }
  if (decide) {
    const run = el('div', 'running');
    run.appendChild(el('b', '', '● 裁決中 · 已跑 ' + (decide.minutes === null ? '?' : decide.minutes) + ' 分'));
    run.appendChild(el('div', '', (decide.agent || '—') + (decide.model ? ' · ' + decide.model : '') + ' · ' + decide.action));
    card.appendChild(run);
  }
  const replay = el('div', 'replay');
  const key = ticketKey(t.ticket);
  const live = Boolean(leg || decide);
  replay.setAttribute('data-ticket-key', key);
  replayNodes.set(key, replay);
  replayToggles.set(key, toggle);
  card.appendChild(replay);
  const toggleReplay = () => {
    const opened = replay.classList.toggle('open');
    syncToggleButton(toggle, opened);
    if (!opened) {
      expandedTickets.delete(key);
      replayScrollTop.delete(key);
      return;
    }
    expandedTickets.add(key);
    showReplay(t.ticket, key, replay, live);
  };
  // `issues/639`: clicking or selecting text inside the replay must not collapse the card.
  replay.addEventListener('click', (e) => e.stopPropagation());
  // `issues/640`: the explicit button always toggles, whatever text is selected.
  toggle.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleReplay();
  });
  card.addEventListener('click', () => {
    const selection = typeof window !== 'undefined' && window.getSelection ? window.getSelection() : null;
    const sel = selection ? String(selection) : '';
    // `issues/640`: only a selection anchored inside this card (or one we cannot locate) blocks the toggle.
    if (sel && (!selection.anchorNode || card.contains(selection.anchorNode))) return;
    toggleReplay();
  });
  return card;
}
function renderKanban(snap) {
  const names = KANBAN_COLUMNS.slice();
  const placed = {};
  snap.open.forEach((t) => {
    const name = columnOf(t.status, t.stage);
    if (!names.includes(name)) names.push(name);
    (placed[name] = placed[name] || []).push(t);
  });
  const running = {};
  snap.in_flight.forEach((leg) => { running[ticketKey(leg.ticket)] = leg; });
  const deciding = {};
  (snap.decider_loop.in_flight || []).forEach((d) => { deciding[ticketKey(d.ticket)] = d; });
  const kanban = $('kanban');
  replayNodes.forEach((node, key) => {
    if (expandedTickets.has(key) && node.classList.contains('open')) replayScrollTop.set(key, node.scrollTop);
  });
  replayNodes.clear();
  replayToggles.clear();
  const openKeySet = new Set(snap.open.map((t) => ticketKey(t.ticket)));
  [expandedTickets, replayCache, replayScrollTop].forEach((store) => {
    [...store.keys()].forEach((key) => { if (!openKeySet.has(key)) store.delete(key); });
  });
  kanban.replaceChildren();
  names.forEach((name) => {
    const tickets = placed[name] || [];
    const col = el('div', 'col' + (KANBAN_COLUMNS.includes(name) ? '' : ' extra'));
    const head = el('div', 'colhead');
    head.appendChild(el('span', 'colname', name));
    head.appendChild(el('span', 'count', String(tickets.length)));
    col.appendChild(head);
    if (!tickets.length) col.appendChild(el('div', 'empty', '（空）'));
    tickets.forEach((t) => {
      const key = ticketKey(t.ticket);
      const leg = running[key], decide = deciding[key];
      const card = col.appendChild(kanbanCard(t, leg, name, snap.dispatchable, decide));
      if (expandedTickets.has(key)) {
        const replay = replayNodes.get(key);
        replay.classList.add('open');
        syncToggleButton(replayToggles.get(key), true);
        showReplay(t.ticket, key, replay, Boolean(leg || decide));
      }
    });
    kanban.appendChild(col);
  });
}
// `issues/640`: Escape collapses every expanded replay at once.
if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !expandedTickets.size) return;
    expandedTickets.clear();
    replayScrollTop.clear();
    replayNodes.forEach((node, key) => {
      if (!node.classList.contains('open')) return;
      node.classList.remove('open');
      syncToggleButton(replayToggles.get(key), false);
    });
  });
}

function ago(time) {
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(time).getTime()) / 60000));
  if (!Number.isFinite(minutes)) return '—';
  return minutes < 1 ? '剛剛' : minutes < 60 ? minutes + ' 分鐘前' : Math.floor(minutes / 60) + ' 小時前';
}
function renderDecisions(loop, openTickets = []) {
  const root = $('recent-decisions');
  root.replaceChildren();
  const openKeys = new Set((openTickets || []).map((t) => ticketKey(t.ticket)));
  const orphanInFlight = (loop.in_flight || []).filter((d) => !(d.ticket && openKeys.has(ticketKey(d.ticket))));
  if (orphanInFlight.length) {
    const row = el('div', 'decision-running-row');
    orphanInFlight.forEach((d) => {
      const parts = ['● ' + (d.action || '裁決'), d.agent || '—'];
      if (d.model) parts.push(d.model);
      if (d.ticket) parts.push('#' + shortTicket(d.ticket));
      parts.push((d.minutes ?? '?') + ' 分');
      row.appendChild(el('span', 'decision-running-chip', parts.join(' · ')));
    });
    root.appendChild(row);
  }
  const outcomes = {resolved: ['已關', 'green'], 'needs-review': ['送審', 'blue'],
    'needs-close': ['待關', 'amber'], 'ready-for-human': ['停給使用者', 'amber']};
  const tbl = el('table', 'decisions');
  // issues/575: turns are newest-first; fold only ADJACENT rows with the same
  // ticket and the same displayed result into one row (newest time, ` ×N`).
  const groups = [];
  loop.turns.forEach((t) => {
    const failed = t.exit !== 0;
    const result = failed ? ['失敗', 'red'] : (outcomes[t.outcome] || [t.outcome || '—', 'muted']);
    const last = groups[groups.length - 1];
    if (last && last.t.ticket === t.ticket && last.result[0] === result[0]) last.count += 1;
    else groups.push({t, failed, result, count: 1});
  });
  groups.forEach(({t, failed, result, count}) => {
    const row = el('tr');
    const ticketCell = el('td', 'decision-ticket muted');
    if (t.ticket) ticketCell.appendChild(ticketLink(t.ticket));
    row.appendChild(ticketCell);
    row.appendChild(el('td', 'decision-title', t.title || ''));
    row.appendChild(el('td', 'decision-action muted', t.action || '裁決'));
    row.appendChild(el('td', 'decision-result ' + result[1], result[0] + (count > 1 ? ' ×' + count : '')));
    row.appendChild(el('td', 'decision-note ' + (failed ? 'red' : 'muted'), failed ? 'exit ' + t.exit : ''));
    row.appendChild(el('td', 'decision-time muted', ago(t.time)));
    tbl.appendChild(row);
  });
  if (loop.turns.length) root.appendChild(tbl);
  else if (!orphanInFlight.length) root.appendChild(el('div', 'muted', '（沒有）'));
}

function tokensText(tokens) {
  return tokens === null || tokens === undefined ? '—' : (tokens / 10000).toFixed(1) + ' 萬';
}
function renderSessions(snap) {
  // `issues/340`: one bar per interactive session. Scale is 2.5x the clear
  // threshold, or the largest session if that is bigger, so the dashed marker
  // always sits inside the bar.
  const box = $('sessions');
  box.replaceChildren();
  const rows = snap.sessions || [];
  if (!rows.length) { box.appendChild(el('div', 'muted', '沒有互動 session 在跑')); return; }
  const limit = snap.context_clear_tokens;
  const ceiling = Math.max(limit * 2.5, ...rows.map(s => s.tokens || 0));
  const at = (tokens) => (tokens / ceiling * 100) + '%';
  const head = el('div', 'sess sess-head');
  head.appendChild(el('span'));
  const headMeter = el('div', 'sess-meter');
  const label = el('span', 'sess-label', '門檻 ' + String(limit / 10000) + ' 萬');
  label.style.left = at(limit);
  headMeter.appendChild(label);
  head.appendChild(headMeter);
  head.appendChild(el('span', 'sess-num'));
  box.appendChild(head);
  for (const s of rows) {
    const over = s.tokens !== null && s.tokens >= limit;
    const line = el('div', 'sess' + (over ? ' over' : ''));
    line.appendChild(el('span', 'sess-name' + (s.decider ? ' decider' : ''), (s.decider ? '裁決端 · ' : '') + s.name));
    const meter = el('div', 'sess-meter');
    const fill = el('div', 'sess-fill');
    fill.style.width = s.tokens === null ? '0%' : at(s.tokens);
    fill.style.background = over ? 'var(--amber)' : 'var(--blue)';
    meter.appendChild(fill);
    const marker = el('div', 'sess-marker');
    marker.style.left = at(limit);
    meter.appendChild(marker);
    line.appendChild(meter);
    const num = el('span', 'sess-num', tokensText(s.tokens));
    if (over) num.appendChild(el('span', 'sess-hint', '該 /clear 了'));
    line.appendChild(num);
    box.appendChild(line);
  }
}

function render(snap) {
  const trunk = snap.trunk;
  const bar = $('bar');
  bar.className = '';
  const pills = $('pills');
  pills.replaceChildren();
  let trunkText = '● 主線綠', trunkCls = 'green';
  if (trunk.culprit) { trunkText = '✗ 主線紅'; trunkCls = 'red'; }
  else if (trunk.state === 'verifying') { trunkText = trunk.expected_seconds ? '◐ 主線驗證中' : '◐ 主線驗證中（' + (trunk.running_minutes ?? '?') + ' 分）'; trunkCls = 'amber'; }
  else if (trunk.state === 'disabled') { trunkText = '· 主線未啟用'; trunkCls = ''; }
  if (trunk.verifier_armed === false) {
    trunkText += ' · 驗證服務停了';
    if (trunkCls !== 'red') trunkCls = 'amber';
  }
  pills.appendChild(el('span', 'pill ' + trunkCls, trunkText));
  pills.appendChild(el('span', 'pill', '在跑 ' + snap.in_flight.length + '/' + snap.cap));
  const maybe = snap.dispatchable.uncertain.length;
  pills.appendChild(el('span', 'pill', '可派 ' + snap.dispatchable.ok.length + (maybe ? '（' + maybe + ' 缺 Touches 不派）' : '') + Object.entries(snap.paused_agents || {}).map(([a, t]) => '（' + (a === '*' ? '全部' : a) + ' 停派到 ' + new Date(t * 1000).toTimeString().slice(0, 5) + '：用量上限）').join('')));
  if (snap.waiting_on_user.length) pills.appendChild(el('span', 'pill amber', '等使用者 ' + snap.waiting_on_user.length));
  if (snap.dirty_trees > 0) pills.appendChild(el('span', 'pill amber', '未提交改動 ' + snap.dirty_trees));
  if (snap.unmerged_branches > 0) pills.appendChild(el('span', 'pill amber', '未併回 ' + snap.unmerged_branches));
  const decidingInFlight = snap.decider_loop.in_flight || [];
  const decidingCount = decidingInFlight.length;
  const decidingActions = [...new Set(decidingInFlight.map((d) => d.action).filter(Boolean))];
  const deciderText = snap.decider_loop.running
    ? (decidingCount
      ? '裁決：處理中 ' + decidingCount + (decidingActions.length ? '（' + decidingActions.join('、') + '）' : '')
      : '裁決：閒置')
    : '裁決服務停了';
  pills.appendChild(el('span', 'pill' + (snap.decider_loop.running ? '' : ' red'), deciderText));
  const overLimit = (snap.sessions || []).filter(s => s.tokens !== null && s.tokens >= snap.context_clear_tokens).length;
  if (overLimit) pills.appendChild(el('span', 'pill amber', '該 /clear ' + overLimit));
  renderSessions(snap);
  $('culprit').textContent = trunk.culprit ? sha(trunk.culprit) + ' ' + (trunk.culprit_subject || '') : '';

  const details = $('trunk-details');
  details.replaceChildren();
  if (trunk.culprit) {
    const tests = trunk.red_tests || [];
    const extra = tests.length ? tests[tests.length - 1].match(/^…另外 (\d+) 條$/) : null;
    const count = extra ? tests.length - 1 + Number(extra[1]) : tests.length;
    details.appendChild(el('div', '', tests.length
      ? '紅的測試：' + tests[0] + '（共 ' + count + ' 條）' : '紅的測試：沒有 FAILED 紀錄'));
    if (trunk.red_ahead > 0) details.appendChild(el('div', '',
      '紅之後 master 又前進了 ' + trunk.red_ahead + ' 個 commit；'
      + (trunk.running_sha ? '正在驗 ' + sha(trunk.running_sha) : '等下一輪驗證')));
    details.appendChild(el('div', '', trunk.red_handler
      ? '處理中：' + shortTicket(trunk.red_handler) + '（' + trunk.red_handler + '）'
      : '沒有票指名這個 commit'));
  }
  const progress = $('verify-progress');
  progress.replaceChildren();
  progress.style.display = trunk.running_sha ? 'block' : 'none';
  if (trunk.running_sha) {
    const elapsed = Math.floor(trunk.running_seconds || 0);
    const pct = trunk.progress_pct;
    const meter = el('progress');
    meter.max = 100;
    meter.setAttribute('aria-label', '驗證進度');
    if (pct !== null && pct !== undefined) meter.value = Math.min(100, pct);
    progress.appendChild(meter);
    let label = '正在驗 ' + sha(trunk.running_sha) + (trunk.round_kind === 'docs' ? '（文件輪）' : '') + '（已 ' + elapsed + ' 秒'
      + (pct !== null && pct !== undefined ? ' · ' + pct + '%' : '') + '）';
    if (trunk.bisect_step > 0) label += ' · 二分中，第 ' + trunk.bisect_step + ' 個 commit';
    progress.appendChild(el('span', '', label));
  }

  renderDecisions(snap.decider_loop, snap.open || []);

  renderKanban(snap);

  const behind = trunk.behind === null || trunk.behind === undefined ? '?' : trunk.behind;
  $('trunk-compare').textContent = 'verified ' + sha(trunk.verified)
    + ' · master ' + sha(trunk.master) + ' · 落後 ' + behind + ' 個 commit · 未併回 ' + snap.unmerged_branches;
  $('foot').textContent = '更新 ' + new Date().toLocaleTimeString();
}

async function tick() {
  try {
    const resp = await fetch('/api/snapshot', { cache: 'no-store' });
    if (!resp.ok) throw new Error('status ' + resp.status);
    render(await resp.json());
    $('banner').style.display = 'none';
  } catch (err) {
    $('banner').style.display = 'block';
  }
}
// `issues/327`: the next poll is scheduled only after this one returns, so a
// slow snapshot slows the refresh instead of stacking requests up.
async function pollSnapshot() { if (!document.hidden) await tick(); setTimeout(pollSnapshot, 5000); }
async function fetchBoards() {
  try {
    const response = await fetch('/boards.json', {cache: 'no-store'});
    if (response.ok) renderBoards(await response.json());
  } catch (_) { /* Keep existing links during a transient failure. */ }
}
tick();
pollBoards();
setTimeout(pollSnapshot, 5000);
// `issues/565`: a hidden tab does not fetch; coming back refreshes at once
// (that one run does not schedule a second polling chain).
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { tick(); fetchBoards(); }
});
tickQuota();
setInterval(tickQuota, 60000);
</script>
</body>
</html>
""".replace('{{repo_name}}', escape(board_model.REPO.name))


def _ticket_paths() -> list[Path]:
    """`issues/275`: globbed per request. `board_model.ISSUES` is computed once at
    import, which is fine for the one-shot `board.py` but froze this long-running
    server on the tickets that existed when it started."""
    return sorted((board_model.REPO / '.scratch').glob('*/issues/*.md'))


def _resolve_ticket_file(repo: Path, raw: str) -> Path:
    """Validate and resolve a ticket path strictly inside `<repo>/.scratch/*/issues/*.md`."""
    text = (raw or '').strip()
    if not text or '\\' in text:
        raise ValueError('invalid ticket path')
    rel = Path(text)
    if rel.is_absolute() or '..' in rel.parts:
        raise ValueError('invalid ticket path')
    parts = rel.parts
    if parts and parts[0] == '.scratch':
        parts = parts[1:]
    if len(parts) != 3 or parts[1] != 'issues' or not parts[2].endswith('.md'):
        raise ValueError('invalid ticket path')
    scratch_root = (repo / '.scratch').resolve()
    candidate = (scratch_root / Path(*parts)).resolve()
    try:
        rel_resolved = candidate.relative_to(scratch_root)
    except ValueError as exc:
        raise ValueError('ticket path escapes .scratch') from exc
    if (
        len(rel_resolved.parts) != 3
        or rel_resolved.parts[1] != 'issues'
        or not rel_resolved.name.endswith('.md')
    ):
        raise ValueError('invalid ticket path')
    return candidate


_HEADER_RE = re.compile(r'^([A-Za-z][A-Za-z0-9_-]*):\s*(.*)$')
_FENCE_RE = re.compile(r'^\s*(`{3,})\s*(.*)$')
_FENCE_LANG_ALLOW_RE = re.compile(r'[^A-Za-z0-9_+-]')
_HEADING_RE = re.compile(r'^(#{1,4})\s+(.*)$')
_HR_RE = re.compile(r'^\s*(?:-{3,}|\*{3,})\s*$')
_UL_RE = re.compile(r'^(\s*)[-*]\s+(.*)$')
_OL_RE = re.compile(r'^(\s*)(\d+)\.\s+(.*)$')
_TABLE_SEP_RE = re.compile(r'^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$')
_TABLE_SEP_SINGLE_RE = re.compile(r'^\s*\|\s*:?-{3,}:?\s*\|\s*$')
_INLINE_CODE_RE = re.compile(r'`([^`]+)`')
_BOLD_RE = re.compile(r'\*\*([^*\n]+)\*\*')
_LINK_RE = re.compile(r'\[([^\]]+)\]\(([^)\s]+)\)')


def _render_inline_markdown(text: str) -> str:
    """Escape raw HTML and render inline code, bold, and safe links."""
    if '`' not in text:
        return _render_inline_plain(text)
    sentinel = '\x00'
    while sentinel in text:
        sentinel += '\x00'
    code_spans: list[tuple[str, str]] = []

    def _stash_code(match: re.Match[str]) -> str:
        token = f'{sentinel}CODE{len(code_spans)}{sentinel}'
        code_spans.append((token, f'<code>{escape(match.group(1), quote=True)}</code>'))
        return token

    stashed = _INLINE_CODE_RE.sub(_stash_code, text)
    if not code_spans:
        return _render_inline_plain(text)
    rendered = _render_inline_plain(stashed, forbidden_url_token=sentinel)
    for token, code_html in code_spans:
        rendered = rendered.replace(token, code_html, 1)
    return rendered


def _render_inline_plain(text: str, *, forbidden_url_token: str = '') -> str:
    escaped = escape(text, quote=True)
    escaped = _BOLD_RE.sub(r'<strong>\1</strong>', escaped)

    def _replace_link(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        if forbidden_url_token and forbidden_url_token in url:
            return match.group(0)
        if url.startswith(('http://', 'https://', '/')):
            return f'<a href="{url}" target="_blank" rel="noopener">{label}</a>'
        return match.group(0)

    return _LINK_RE.sub(_replace_link, escaped)


def _is_table_start(lines: list[str], idx: int) -> bool:
    if idx + 1 >= len(lines) or '|' not in lines[idx]:
        return False
    sep = lines[idx + 1]
    return bool(_TABLE_SEP_RE.match(sep) or _TABLE_SEP_SINGLE_RE.match(sep))


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split('|')]


_BADGE_KEYS = frozenset({'status', 'priority', 'owner', 'stage', 'after', 'red'})


def _classify_status_pill(value: str) -> str:
    lower = value.strip().lower()
    if lower in ('ready-for-agent', 'ready'):
        return 'status-ready'
    if lower in ('closed', 'resolved'):
        return 'status-closed'
    if lower in ('needs-review', 'needs-close'):
        return 'status-review'
    if lower in ('needs-info', 'needs-triage', 'draft', 'ready-for-human'):
        return 'status-warn'
    if 'red' in lower:
        return 'status-red'
    return 'status-neutral'


def _classify_header_pill(key: str, value: str) -> str:
    k = key.strip().lower()
    v = value.strip()
    vl = v.lower()
    if k == 'status':
        return _classify_status_pill(v)
    if k == 'red':
        return 'pill-red'
    if k == 'priority':
        if '高' in v or 'high' in vl:
            return 'pill-red'
        if '中' in v or 'medium' in vl:
            return 'pill-amber'
        return 'pill-neutral'
    if k == 'owner':
        return 'pill-green' if vl == 'push' else 'pill-blue'
    if k == 'stage':
        return 'pill-purple'
    return 'pill-neutral'


def _classify_h2(heading_text: str) -> str:
    lower = heading_text.lower()
    if '前提查證' in heading_text:
        return 'sec-premise'
    if 'decision' in lower or '裁決' in heading_text:
        return 'sec-decision'
    if '驗收' in heading_text or '突變' in heading_text:
        return 'sec-verify'
    if '不要做' in heading_text or '不做' in heading_text:
        return 'sec-avoid'
    if 'review' in lower or '審' in heading_text:
        return 'sec-review'
    if 'resolution' in lower or 'close' in lower:
        return 'sec-close'
    return 'sec-default'


def _match_list_item(line: str) -> tuple[int, str, int | None, str] | None:
    um = _UL_RE.match(line)
    if um:
        return (len(um.group(1).expandtabs(4)), 'ul', None, um.group(2))
    om = _OL_RE.match(line)
    if om:
        return (len(om.group(1).expandtabs(4)), 'ol', int(om.group(2)), om.group(3))
    return None


def _render_list_block(lines: list[str], idx: int) -> tuple[str, int]:
    n = len(lines)
    first = _match_list_item(lines[idx])
    assert first is not None
    base_indent, list_tag, start_num, _ = first
    items_html: list[str] = []
    while idx < n:
        m = _match_list_item(lines[idx])
        if not m:
            break
        indent, tag, _num, text = m
        if indent < base_indent:
            break
        if indent == base_indent and tag != list_tag:
            break
        if indent > base_indent:
            break
        item_parts = [_render_inline_markdown(text)]
        idx += 1
        while idx < n:
            sub = _match_list_item(lines[idx])
            if sub is None:
                break
            sub_indent = sub[0]
            if sub_indent > base_indent:
                sub_html, idx = _render_list_block(lines, idx)
                item_parts.append(sub_html)
            else:
                break
        items_html.append('<li>' + ''.join(item_parts) + '</li>')
    if list_tag == 'ol':
        open_tag = f'<ol start="{start_num}">' if start_num != 1 else '<ol>'
        return open_tag + ''.join(items_html) + '</ol>', idx
    return '<ul>' + ''.join(items_html) + '</ul>', idx


def _render_markdown_parts(md_text: str) -> tuple[str, list[tuple[str, str, str]], dict[str, str]]:
    """Lightweight, stdlib-only Markdown renderer returning (body_html, toc_items, header_map)."""
    lines = md_text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    n = len(lines)
    idx = 0
    parts: list[str] = []
    toc_items: list[tuple[str, str, str]] = []
    header_map: dict[str, str] = {}

    # Leading ticket header `Key: Value` lines before first blank line or heading.
    header_rows: list[tuple[str, str]] = []
    while idx < n:
        line = lines[idx]
        if not line.strip() or line.startswith('#'):
            break
        m = _HEADER_RE.match(line)
        if not m:
            break
        key, val = m.group(1), m.group(2)
        header_rows.append((key, val))
        if val.strip():
            header_map[key.lower()] = val.strip()
        idx += 1
    if header_rows:
        badge_items: list[str] = []
        meta_items: list[str] = []
        for k, v in header_rows:
            v_clean = v.strip()
            if k.lower() in _BADGE_KEYS:
                if v_clean:
                    pill_cls = _classify_header_pill(k, v_clean)
                    badge_items.append(
                        f'<span class="meta-pill {pill_cls}">'
                        f'{escape(k, quote=True)}: {escape(v_clean, quote=True)}</span>'
                    )
            elif v_clean:
                meta_items.append(
                    f'<dt>{escape(k, quote=True)}</dt><dd>{escape(v_clean, quote=True)}</dd>'
                )
        if badge_items:
            parts.append(f'<div class="ticket-badges">{"".join(badge_items)}</div>')
        if meta_items:
            parts.append(f'<dl class="ticket-meta">{"".join(meta_items)}</dl>')

    sec_idx = 0
    while idx < n:
        line = lines[idx]
        if not line.strip():
            idx += 1
            continue

        fence_match = _FENCE_RE.match(line)
        if fence_match:
            fence_len = len(fence_match.group(1))
            info = fence_match.group(2).strip()
            raw_lang = info.split()[0] if info else ''
            lang = _FENCE_LANG_ALLOW_RE.sub('', raw_lang)
            close_re = re.compile(rf'^\s*`{{{fence_len},}}\s*$')
            idx += 1
            code_lines: list[str] = []
            while idx < n and not close_re.match(lines[idx]):
                code_lines.append(lines[idx])
                idx += 1
            if idx < n:
                idx += 1
            code_body = escape('\n'.join(code_lines), quote=True)
            if lang:
                parts.append(
                    f'<div class="code-block">'
                    f'<span class="code-lang">{escape(lang, quote=True)}</span>'
                    f'<pre><code>{code_body}</code></pre></div>'
                )
            else:
                parts.append(f'<pre><code>{code_body}</code></pre>')
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            raw_heading = heading_match.group(2).strip()
            if level == 2:
                sec_idx += 1
                sec_id = f'sec-{sec_idx}'
                sec_cls = _classify_h2(raw_heading)
                toc_items.append((sec_id, raw_heading, sec_cls))
                cls_attr = f' class="{sec_cls}"' if sec_cls else ''
                parts.append(f'<h2 id="{sec_id}"{cls_attr}>{_render_inline_markdown(raw_heading)}</h2>')
            else:
                parts.append(f'<h{level}>{_render_inline_markdown(raw_heading)}</h{level}>')
            idx += 1
            continue

        if _HR_RE.match(line):
            parts.append('<hr>')
            idx += 1
            continue

        if line.lstrip().startswith('>'):
            quote_lines: list[str] = []
            while idx < n and lines[idx].lstrip().startswith('>'):
                quote_lines.append(re.sub(r'^\s*>\s?', '', lines[idx]))
                idx += 1
            rendered_quote = '<br>'.join(_render_inline_markdown(q) for q in quote_lines)
            parts.append(f'<blockquote><p>{rendered_quote}</p></blockquote>')
            continue

        if _is_table_start(lines, idx):
            headers = _split_table_row(lines[idx])
            idx += 2
            body_rows: list[list[str]] = []
            while idx < n and lines[idx].strip() and '|' in lines[idx]:
                body_rows.append(_split_table_row(lines[idx]))
                idx += 1
            thead = ''.join(f'<th>{_render_inline_markdown(cell)}</th>' for cell in headers)
            tbody = ''.join(
                '<tr>' + ''.join(f'<td>{_render_inline_markdown(cell)}</td>' for cell in row) + '</tr>'
                for row in body_rows
            )
            parts.append(f'<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>')
            continue

        if _match_list_item(line) is not None:
            list_html, idx = _render_list_block(lines, idx)
            parts.append(list_html)
            continue

        para_lines: list[str] = []
        while idx < n and lines[idx].strip():
            cur = lines[idx]
            if (
                _FENCE_RE.match(cur)
                or _HEADING_RE.match(cur)
                or _HR_RE.match(cur)
                or cur.lstrip().startswith('>')
                or _is_table_start(lines, idx)
                or _UL_RE.match(cur)
                or _OL_RE.match(cur)
            ):
                break
            para_lines.append(_render_inline_markdown(cur))
            idx += 1
        parts.append('<p>' + '\n'.join(para_lines) + '</p>')

    return '\n'.join(parts), toc_items, header_map


def _render_markdown_html(md_text: str) -> str:
    """Lightweight, stdlib-only Markdown to safe HTML renderer for ticket files."""
    body, _, _ = _render_markdown_parts(md_text)
    return body


_TICKET_PAGE_TEMPLATE = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · board</title>
<style>
:root {{
  --bg: #f5f7fb; --fg: #1e2430; --heading-fg: #0f172a; --muted: #647082;
  --card: #ffffff; --line: #d8dee8; --blue: #2563eb;
  --code-bg: #eef2ff; --code-border: #dbe4ff; --code-fg: #3730a3;
  --th-bg: #f1f5f9; --zebra: #f8fafc; --table-border: #e2e8f0;
  --quote-bar: #d97706; --quote-bg: #fffbeb; --quote-fg: #78350f;
  --pill-green-bg: #dcfce7; --pill-green-bd: #bbf7d0; --pill-green-fg: #15803d;
  --pill-closed-bg: #ecfdf5; --pill-closed-bd: #a7f3d0; --pill-closed-fg: #047857;
  --pill-blue-bg: #dbeafe; --pill-blue-bd: #bfdbfe; --pill-blue-fg: #1d4ed8;
  --pill-purple-bg: #f3e8ff; --pill-purple-bd: #e9d5ff; --pill-purple-fg: #7e22ce;
  --pill-amber-bg: #fef3c7; --pill-amber-bd: #fde68a; --pill-amber-fg: #b45309;
  --pill-red-bg: #fee2e2; --pill-red-bd: #fecaca; --pill-red-fg: #b91c1c;
  --pill-neutral-bg: #f5f7fb; --pill-neutral-bd: #d8dee8; --pill-neutral-fg: #647082;
  --sec-premise-bar: #64748b; --sec-premise-bg: #f8fafc; --sec-premise-fg: #334155;
  --sec-decision-bar: #2563eb; --sec-decision-bg: #f5f9ff; --sec-decision-fg: #1e3a8a;
  --sec-verify-bar: #16a34a; --sec-verify-bg: #f4fbf6; --sec-verify-fg: #14532d;
  --sec-avoid-bar: #d97706; --sec-avoid-bg: #fffbf2; --sec-avoid-fg: #78350f;
  --sec-review-bar: #9333ea; --sec-review-bg: #faf5ff; --sec-review-fg: #581c87;
  --sec-close-bar: #0d9488; --sec-close-bg: #f0fdfa; --sec-close-fg: #115e59;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0f131a; --fg: #e2e8f0; --heading-fg: #f8fafc; --muted: #94a3b8;
    --card: #161b24; --line: #2a3344; --blue: #60a5fa;
    --code-bg: #232a3b; --code-border: #334155; --code-fg: #c7d2fe;
    --th-bg: #212836; --zebra: #1a202c; --table-border: #2a3344;
    --quote-bar: #fbbf24; --quote-bg: #262015; --quote-fg: #fde68a;
    --pill-green-bg: #14261c; --pill-green-bd: #166534; --pill-green-fg: #4ade80;
    --pill-closed-bg: #152420; --pill-closed-bd: #2a4a3f; --pill-closed-fg: #86efac;
    --pill-blue-bg: #16233b; --pill-blue-bd: #1e40af; --pill-blue-fg: #93c5fd;
    --pill-purple-bg: #241736; --pill-purple-bd: #6b21a8; --pill-purple-fg: #d8b4fe;
    --pill-amber-bg: #2a2112; --pill-amber-bd: #92400e; --pill-amber-fg: #fcd34d;
    --pill-red-bg: #2d1619; --pill-red-bd: #991b1b; --pill-red-fg: #fca5a5;
    --pill-neutral-bg: #1e2430; --pill-neutral-bd: #334155; --pill-neutral-fg: #cbd5e1;
    --sec-premise-bar: #94a3b8; --sec-premise-bg: #1e2430; --sec-premise-fg: #cbd5e1;
    --sec-decision-bar: #60a5fa; --sec-decision-bg: #162033; --sec-decision-fg: #bfdbfe;
    --sec-verify-bar: #4ade80; --sec-verify-bg: #14261c; --sec-verify-fg: #bbf7d0;
    --sec-avoid-bar: #fbbf24; --sec-avoid-bg: #262015; --sec-avoid-fg: #fde68a;
    --sec-review-bar: #c084fc; --sec-review-bg: #231932; --sec-review-fg: #e9d5ff;
    --sec-close-bar: #2dd4bf; --sec-close-bg: #132626; --sec-close-fg: #99f6e4;
  }}
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{ margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.65 system-ui, -apple-system, "Segoe UI", "Microsoft JhengHei", "PingFang TC", "Noto Sans TC", "Noto Sans CJK TC", sans-serif; }}
header.ticket-path {{ position: sticky; top: 0; z-index: 10; display: flex; align-items: center;
  justify-content: space-between; gap: 12px; padding: 10px 24px; border-bottom: 1px solid var(--line);
  background: var(--card); color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px; }}
.ticket-path-text {{ word-break: break-all; }}
main.ticket-layout {{ max-width: 1120px; margin: 0 auto; padding: 24px 24px 48px;
  display: grid; grid-template-columns: minmax(0, 1fr) 220px; gap: 20px; align-items: start; }}
main.ticket-layout.single-col {{ max-width: 880px; grid-template-columns: minmax(0, 1fr); }}
article.md {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 24px 28px; min-width: 0; }}
.ticket-badges {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 14px; }}
.meta-pill {{ display: inline-flex; align-items: center; padding: 2px 10px; border-radius: 999px;
  font-size: 12px; font-weight: 600; line-height: 1.5; white-space: nowrap;
  font-family: system-ui, -apple-system, "Segoe UI", "Microsoft JhengHei", "Noto Sans TC", sans-serif;
  background: var(--pill-neutral-bg); border: 1px solid var(--pill-neutral-bd); color: var(--pill-neutral-fg); }}
.status-ready, .pill-green {{ background: var(--pill-green-bg); border-color: var(--pill-green-bd); color: var(--pill-green-fg); }}
.status-closed {{ background: var(--pill-closed-bg); border-color: var(--pill-closed-bd); color: var(--pill-closed-fg); }}
.status-review, .pill-blue {{ background: var(--pill-blue-bg); border-color: var(--pill-blue-bd); color: var(--pill-blue-fg); }}
.pill-purple {{ background: var(--pill-purple-bg); border-color: var(--pill-purple-bd); color: var(--pill-purple-fg); }}
.status-warn, .pill-amber {{ background: var(--pill-amber-bg); border-color: var(--pill-amber-bd); color: var(--pill-amber-fg); }}
.status-red, .pill-red {{ background: var(--pill-red-bg); border-color: var(--pill-red-bd); color: var(--pill-red-fg); }}
.ticket-meta {{ display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; margin: 0 0 18px; padding: 10px 14px;
  background: var(--bg); border: 1px solid var(--line); border-radius: 8px; font-size: 13px; }}
.ticket-meta dt {{ font-weight: 700; color: var(--muted); }}
.ticket-meta dd {{ margin: 0; overflow-wrap: anywhere; }}
h1, h2, h3, h4 {{ margin: 22px 0 10px; line-height: 1.35; color: var(--heading-fg); }}
h1 {{ font-size: 22px; font-weight: 800; margin-top: 0; padding-bottom: 10px; border-bottom: 1px solid var(--line); }}
h2 {{ font-size: 16.5px; font-weight: 700; padding: 6px 12px; border-radius: 6px;
  border-left: 4px solid var(--sec-decision-bar); background: var(--sec-decision-bg); color: var(--sec-decision-fg);
  scroll-margin-top: 64px; }}
h2.sec-premise {{ border-left-color: var(--sec-premise-bar); background: var(--sec-premise-bg); color: var(--sec-premise-fg); }}
h2.sec-decision {{ border-left-color: var(--sec-decision-bar); background: var(--sec-decision-bg); color: var(--sec-decision-fg); }}
h2.sec-verify {{ border-left-color: var(--sec-verify-bar); background: var(--sec-verify-bg); color: var(--sec-verify-fg); }}
h2.sec-avoid {{ border-left-color: var(--sec-avoid-bar); background: var(--sec-avoid-bg); color: var(--sec-avoid-fg); }}
h2.sec-review {{ border-left-color: var(--sec-review-bar); background: var(--sec-review-bg); color: var(--sec-review-fg); }}
h2.sec-close {{ border-left-color: var(--sec-close-bar); background: var(--sec-close-bg); color: var(--sec-close-fg); }}
h3 {{ font-size: 15.5px; }}
h4 {{ font-size: 14.5px; }}
p {{ margin: 10px 0; overflow-wrap: anywhere; }}
ul, ol {{ margin: 10px 0; padding-left: 24px; }}
li > ul, li > ol {{ margin: 4px 0; }}
li {{ margin: 4px 0; overflow-wrap: anywhere; }}
blockquote {{ margin: 12px 0; padding: 8px 14px; border-left: 4px solid var(--quote-bar);
  background: var(--quote-bg); color: var(--quote-fg); border-radius: 0 6px 6px 0; }}
blockquote p {{ margin: 0; }}
code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.88em;
  background: var(--code-bg); color: var(--code-fg); padding: 1px 5px; border-radius: 4px; border: 1px solid var(--code-border); }}
.code-block {{ position: relative; margin: 12px 0; }}
.code-block pre {{ margin: 0; }}
.code-lang {{ position: absolute; top: 8px; right: 10px; padding: 1px 7px; border-radius: 4px;
  background: #2a3344; color: #94a3b8; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px; line-height: 1.4; pointer-events: none; }}
pre {{ margin: 12px 0; padding: 14px 16px; background: #181e29; color: #e2e8f0; border: 1px solid #2a3344;
  border-radius: 8px; overflow-x: auto; line-height: 1.5; }}
pre code {{ background: none; color: inherit; padding: 0; border: 0; font-size: 13px; }}
table {{ width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 14px; }}
th, td {{ text-align: left; padding: 7px 10px; border: 1px solid var(--table-border); vertical-align: top; word-break: break-word; }}
th {{ background: var(--th-bg); color: var(--muted); font-weight: 700; }}
tbody tr:nth-child(even) {{ background: var(--zebra); }}
hr {{ border: 0; border-top: 1px solid var(--line); margin: 20px 0; }}
a {{ color: var(--blue); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
aside.ticket-toc {{ position: sticky; top: 64px; background: var(--card); border: 1px solid var(--line);
  border-radius: 10px; padding: 14px; max-height: calc(100vh - 88px); overflow-y: auto; }}
.toc-title {{ font-size: 12px; font-weight: 700; color: var(--muted); margin: 0 0 10px; }}
.toc-list {{ display: flex; flex-direction: column; gap: 6px; }}
.toc-link {{ display: block; padding: 3px 6px 3px 10px; border-left: 3.5px solid var(--sec-decision-bar);
  border-radius: 0 4px 4px 0; font-size: 12.5px; line-height: 1.4; color: var(--muted);
  overflow-wrap: anywhere; }}
.toc-link:hover {{ color: var(--fg); background: var(--bg); text-decoration: none; }}
.toc-link.sec-premise {{ border-left-color: var(--sec-premise-bar); }}
.toc-link.sec-decision {{ border-left-color: var(--sec-decision-bar); }}
.toc-link.sec-verify {{ border-left-color: var(--sec-verify-bar); }}
.toc-link.sec-avoid {{ border-left-color: var(--sec-avoid-bar); }}
.toc-link.sec-review {{ border-left-color: var(--sec-review-bar); }}
.toc-link.sec-close {{ border-left-color: var(--sec-close-bar); }}
@media (max-width: 1079px) {{
  main.ticket-layout {{ grid-template-columns: minmax(0, 1fr); max-width: 900px; }}
  aside.ticket-toc {{ display: none; }}
}}
</style>
</head>
<body>
<header class="ticket-path"><span class="ticket-path-text">{rel_path}</span>{header_pill}</header>
<main class="{layout_cls}"><article class="md">{body}</article>{toc_html}</main>
</body>
</html>
"""


def _render_ticket_page(rel_path: str, md_text: str) -> str:
    body, toc_items, header_map = _render_markdown_parts(md_text)
    status_val = header_map.get('status', '')
    if status_val:
        status_cls = _classify_status_pill(status_val)
        header_pill = f'<span class="meta-pill {status_cls}">{escape(status_val, quote=True)}</span>'
    else:
        header_pill = ''
    if toc_items:
        toc_links = ''.join(
            f'<a href="#{sec_id}" class="toc-link {sec_cls}">{escape(title, quote=True)}</a>'
            for sec_id, title, sec_cls in toc_items
        )
        toc_html = (
            '<aside class="ticket-toc" aria-label="目錄">'
            '<div class="toc-title">目錄</div>'
            f'<nav class="toc-list">{toc_links}</nav>'
            '</aside>'
        )
        layout_cls = 'ticket-layout'
    else:
        toc_html = ''
        layout_cls = 'ticket-layout single-col'
    return _TICKET_PAGE_TEMPLATE.format(
        title=escape(Path(rel_path).name, quote=True),
        rel_path=escape(rel_path, quote=True),
        header_pill=header_pill,
        layout_cls=layout_cls,
        body=body,
        toc_html=toc_html,
    )


def register_board(state_dir: Path, record: dict) -> None:
    """Publish only a complete record; readers never see a partial JSON file."""
    state_dir.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=state_dir, delete=False) as out:
            temporary = Path(out.name)
            json.dump(record, out)
        temporary.replace(state_dir / 'board.json')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def unregister_board(state_dir: Path) -> None:
    try:
        path = state_dir / 'board.json'
        if json.loads(path.read_text()).get('pid') == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def discover_boards(state_dir: Path) -> list[dict]:
    boards = []
    for path in state_dir.parent.glob('claude-services-*/board.json'):
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in ('repo', 'name', 'url')):
                continue
            pid = record.get('pid')
            if type(pid) is not int or pid <= 0:
                continue
            try:
                os.kill(pid, 0)
            except PermissionError:
                pass  # The process exists, but belongs to another user.
            boards.append(record)
        except (OSError, ValueError):
            continue
    return sorted(boards, key=lambda b: b['name'])


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        path = self.path.split('?', 1)[0]
        if path == '/api/snapshot':
            # Same single `git log` scan `board.main()` does, injected so
            # `snapshot()` does not scan again itself (issues/153, issues/240).
            self._send(200, snapshot_body(), 'application/json; charset=utf-8')
        elif path == '/api/agy_quota':
            self._send(200, json.dumps(agy_quota_payload(), ensure_ascii=False).encode(),
                       'application/json; charset=utf-8')
        elif path == '/api/claude_quota':
            self._send(200, json.dumps(claude_quota_payload(), ensure_ascii=False).encode(),
                       'application/json; charset=utf-8')
        elif path == '/api/codex_quota':
            self._send(200, json.dumps(codex_quota_payload(), ensure_ascii=False).encode(),
                       'application/json; charset=utf-8')
        elif path == '/api/ticket_replay':
            query = self.path.split('?', 1)[1] if '?' in self.path else ''
            ticket = (parse_qs(query).get('ticket') or [''])[0]
            try:
                payload = board_model.ticket_replay(ticket, repo=board_model.REPO)
            except ValueError:
                self._send(400, json.dumps({'error': 'invalid ticket'}, ensure_ascii=False).encode(),
                           'application/json; charset=utf-8')
            else:
                self._send(200, json.dumps(payload, ensure_ascii=False).encode(),
                           'application/json; charset=utf-8')
        elif path == '/ticket':
            query = self.path.split('?', 1)[1] if '?' in self.path else ''
            ticket = (parse_qs(query).get('ticket') or [''])[0]
            try:
                ticket_file = _resolve_ticket_file(board_model.REPO, ticket)
            except ValueError:
                self._send(400, b'invalid ticket path', 'text/plain; charset=utf-8')
            else:
                if not ticket_file.is_file():
                    self._send(404, b'not found', 'text/plain; charset=utf-8')
                else:
                    rel_path = ticket_file.relative_to(board_model.REPO.resolve()).as_posix()
                    md_text = ticket_file.read_text(encoding='utf-8', errors='replace')
                    page = _render_ticket_page(rel_path, md_text)
                    self._send(200, page.encode('utf-8'), 'text/html; charset=utf-8')
        elif path == '/boards.json':
            own = self.server.board_record
            state_dir = self.server.board_state_dir
            boards = discover_boards(state_dir) if state_dir is not None else [own]
            payload = [{**b, 'current': b['repo'] == own['repo']} for b in boards]
            self._send(200, json.dumps(payload, ensure_ascii=False).encode(),
                       'application/json; charset=utf-8')
        elif path == '/':
            self._send(200, PAGE.encode(), 'text/html; charset=utf-8')
        else:
            self._send(404, b'not found', 'text/plain; charset=utf-8')

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def _source_fingerprints() -> dict[Path, str]:
    """Snapshot loaded tools; transient read failures never request a restart."""
    tools = Path(__file__).resolve().parent
    paths = {Path(__file__).resolve()}
    for module in list(sys.modules.values()):
        filename = getattr(module, '__file__', None)
        if filename:
            path = Path(filename).resolve()
            if path.is_relative_to(tools):
                paths.add(path)
    result = {}
    for path in paths:
        try:
            result[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            pass
    return result


def _mounted_entry() -> Path | None:
    """Follow the consumer mount only when it moved from the loaded core."""
    mount = board_model.REPO / '.protocol'
    if mount.exists() and mount.resolve() != CORE:
        return mount / 'tools' / Path(__file__).name
    return None


def _changed_sources(original: dict[Path, str]) -> list[str]:
    changed = ['.protocol'] if _mounted_entry() is not None else []
    for path, digest in original.items():
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                changed.append(path.name)
        except OSError:
            pass
    return sorted(changed)


def _reexec(remaining: float, port: int) -> None:
    # Preserve other options, replacing lifetime and the actual bound port.
    args = []
    skip = False
    for arg in sys.argv[1:]:
        if skip:
            skip = False
        elif arg in ('--for', '--port'):
            skip = True
        elif not arg.startswith(('--for=', '--port=')):
            args.append(arg)
    args.extend(['--port', str(port), '--for', str(remaining)])
    os.execv(sys.executable, [sys.executable, str(_mounted_entry() or Path(__file__).resolve()), *args])


def main() -> int:
    parser = argparse.ArgumentParser(description='board.snapshot() 的本機網頁 dashboard（唯讀）。')
    parser.add_argument('--port', type=int, default=8765, help='0 = 讓系統挑（測試用）')
    parser.add_argument('--for', dest='seconds', type=float, default=28800,
                        help='跑這麼多秒後自己結束（預設 28800 = 8 小時）')
    parser.add_argument('--state-dir', type=Path, help='服務登記目錄；省略則只顯示自己')
    args = parser.parse_args()
    fingerprints = _source_fingerprints()
    deadline = time.monotonic() + args.seconds
    ports = range(args.port, min(args.port + PORT_ATTEMPTS, 65536)) if args.port else [0]
    for port in ports:
        try:
            server = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError as exc:
            if args.port == 0 or exc.errno != errno.EADDRINUSE:
                raise
    else:
        print(f'board_serve: ports {ports.start}..{ports.stop - 1} are all in use', file=sys.stderr)
        return 1
    server.board_state_dir = args.state_dir
    server.board_record = {'repo': str(board_model.REPO), 'name': board_model.REPO.name,
                           'url': f'http://{HOST}:{server.server_address[1]}/', 'pid': os.getpid()}
    if args.state_dir is not None:
        register_board(args.state_dir, server.board_record)
    server.daemon_threads = True
    print(f'dashboard: http://{HOST}:{server.server_address[1]}/', flush=True)
    stopper = threading.Timer(args.seconds, server.shutdown)
    stopper.daemon = True
    stopper.start()
    stopped = threading.Event()
    changed = []
    def check_sources():
        while not stopped.wait(5):
            changed.extend(_changed_sources(fingerprints))
            if changed:
                server.shutdown()
                return
    checker = threading.Thread(target=check_sources, daemon=True)
    checker.start()
    # issues/566, issues/586: fill the quota caches now so the first page load does not wait on a CLI.
    _quota_prewarm('codex', _codex_fetch, _fixed_ttl)
    _quota_prewarm('claude', _claude_fetch, _claude_ttl)
    _quota_prewarm('agy', _agy_fetch, _fixed_ttl)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        checker.join()
        stopper.cancel()
        server.server_close()
        if args.state_dir is not None:
            unregister_board(args.state_dir)
    remaining = deadline - time.monotonic()
    if changed and remaining > 0:
        print(f'board_serve: 原始檔變了，重新載入（{", ".join(changed)}）', flush=True)
        _reexec(remaining, server.server_address[1])
    return 0


if __name__ == '__main__':
    sys.exit(main())
