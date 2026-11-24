#!/usr/bin/env python3
#: role: hook
"""Status line: rate-limit quota, context occupancy, session cost, armed state.

The order of those four is the order they matter in. `rate_limits` is the quota
`/usage` reports; `context_window` is how full this conversation is right now and
says nothing about consumption -- they are routinely confused, which is why the
second is printed as `ctx` and never bare.

Claude Code runs this on every status-line update (300ms debounce, in-flight runs
are cancelled) and prints whatever it writes to stdout. It exists because the
VSCode extension cannot run `/usage` while agents are working, and a terminal
script cannot be parked next to the panel -- the status line is the one place that
is both persistent and non-blocking.

Three rules this file has to obey, all of them learned elsewhere in this repo:

* **Never fail loudly.** A status line that errors replaces the display with
  garbage on every keystroke. Every field is optional and every lookup is wrapped;
  when something is missing the field is dropped, not guessed. A default is not a
  measurement (`COACH.md` §13) -- an absent cost prints nothing, never `$0.00`.
* **Never be slow.** It runs far more often than anything else here. The usage half
  is pure arithmetic on the JSON already on stdin. The armed half shells out, so it
  is cached per session (see `_armed`); measured 118ms uncached against 29ms for a
  bare interpreter start, which is why the cache exists rather than as a guess.
* **Never write anything.** Except its own cache under the runtime dir. It runs
  during other sessions' turns and must not touch `.scratch/`, git, or `app.db`.

The armed indicator is here because nothing reports "your inbox has no watcher"
unless somebody asks, and on 2026-08-08 the decider was caught unarmed three
separate times -- each time by chance. A standing display turns that from a thing
you remember to check into a thing you cannot miss. Since issues/297 the inbox's watchers
are the two Telegram daemon services, so the field asks them: `services.sh status telegram
remote_chat` (read-only; issues/564). A repo without `.env.notify` never enabled Telegram, so
for it the field is absent, as it is when either service is disabled -- a false alarm is worse
than silence (issues/254; the old `roster.py --my-slots` call died with P4). `telegram_watch.sh
--armed` is no longer asked: no session arms its own watcher now, so it is always 1.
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
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()
CORE = core_root()
#: Whether a poller holds the lock changes only when one is armed or dies, so a short
#: TTL is plenty and keeps the common path off the process table entirely.
ARMED_TTL_SECONDS = 10
def _cache_path(session_id: str) -> Path:
    runtime = os.environ.get('XDG_RUNTIME_DIR') or '/tmp'
    # Keyed on session_id, not pid: the docs are explicit that process identifiers
    # change every invocation and defeat the cache, while session_id is stable for
    # the session's lifetime and unique across concurrent sessions.
    safe = ''.join(c for c in session_id if c.isalnum() or c in '-_')[:64] or 'unknown'
    return Path(runtime) / f'claude-statusline-{safe}.armed'


def _armed(session_id: str) -> str:
    """`services.sh status telegram remote_chat`, cached; '' when there is nothing true to say.

    exit 0 (neither disabled) -> `telegram ✓`; exit 1 -> `telegram ✗（<names> 沒在跑）` with the
    services whose second column is 沒在跑; a 停用 line, no `.env.notify`, a missing script, a
    timeout or any other exit code -> '' (the field is dropped, not guessed).
    """
    if not (REPO / '.env.notify').is_file():
        return ''
    cache = _cache_path(session_id)
    try:
        if time.time() - cache.stat().st_mtime < ARMED_TTL_SECONDS:
            return cache.read_text().strip()
    except OSError:
        pass
    try:
        proc = subprocess.run(
            ['bash', str(CORE / 'tools' / 'services.sh'), 'status', 'telegram', 'remote_chat'],
            capture_output=True, text=True, timeout=3, cwd=REPO,
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    rows = [line.split() for line in proc.stdout.splitlines() if len(line.split()) >= 2]
    down = [row[0] for row in rows if row[1] == '沒在跑']
    if any(row[1] == '停用' for row in rows):
        out = ''
    elif proc.returncode == 0:
        out = 'telegram ✓'
    elif proc.returncode == 1 and down:
        out = f"telegram ✗（{', '.join(down)} 沒在跑）"
    else:
        out = ''
    try:
        cache.write_text(out)
    except OSError:
        pass  # a status line that cannot cache is slow, not broken
    return out


def _until(resets_at: object) -> str:
    """Rough time until a rate-limit window resets, or '' when unknown.

    A percentage without its reset time is unactionable: 7d at 68% means one thing
    six hours before it rolls over and another thing six days before.
    """
    if not isinstance(resets_at, (int, float)):
        return ''
    seconds = float(resets_at) - time.time()
    if seconds <= 0:
        return ''
    if seconds >= 86400:
        return f'{seconds / 86400:.0f}d'
    if seconds >= 3600:
        return f'{seconds / 3600:.0f}h'
    return f'{seconds / 60:.0f}m'


def _save_rate_limits(limits: dict) -> None:
    """Snapshot the quota for other processes (board_serve); silent on any failure.

    Only stdin carries `rate_limits`, so this is the one place it can be saved.
    """
    if not limits:
        return
    try:
        snap = {key: {'used_percentage': (limits.get(key) or {}).get('used_percentage'),
                      'resets_at': (limits.get(key) or {}).get('resets_at')}
                for key in ('five_hour', 'seven_day')}
        snap['saved_at'] = time.time()
        path = Path(os.environ['XDG_RUNTIME_DIR']) / 'claude-rate-limits.json'
        tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(snap))
        os.replace(tmp, path)
    except Exception:
        pass


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0  # nothing to say is better than saying something wrong
    if not isinstance(data, dict):
        return 0

    parts: list[str] = []

    model = (data.get('model') or {}).get('display_name')
    if model:
        parts.append(str(model))

    # Labelled `ctx` on purpose. These fields are "token counts **currently in the
    # context window**, from the most recent API response" -- occupancy, not
    # consumption. A session can burn ten million tokens while this sits at 700k,
    # so an unlabelled percentage here reads as quota used and is simply wrong.
    window = data.get('context_window') or {}
    pct = window.get('used_percentage')
    if isinstance(pct, (int, float)):
        parts.append(f'ctx {float(pct):.0f}%')

    # The actual quota, and what the context window numbers above are routinely
    # mistaken for. Absent for non-subscribers and until the first API response, and
    # each window can be absent independently -- so every one is checked on its own
    # rather than assuming the pair arrives together.
    #
    # How these line up with `/usage`, which uses different words for the same
    # windows -- verified against a real `/usage` run on 2026-08-09:
    #
    #     five_hour  -> "Current session"
    #     seven_day  -> "Current week (all models)"
    #     (nothing)  -> "Current week (<model>)"
    #
    # **The per-model weekly limit has no field here and cannot be shown.** The
    # payload carries exactly two windows. When that one is the binding constraint --
    # it need not be the largest number, only the one you hit first -- this line
    # cannot tell you, and `/usage` remains the only place it appears. Recorded
    # because the gap is invisible from the output: two plausible percentages look
    # like the whole picture.
    limits = data.get('rate_limits') or {}
    for key, label in (('five_hour', '5h'), ('seven_day', '7d')):
        win = limits.get(key) or {}
        used_pct = win.get('used_percentage')
        if not isinstance(used_pct, (int, float)):
            continue
        segment = f'{label} {float(used_pct):.0f}%'
        left = _until(win.get('resets_at'))
        if left:
            segment += f' ({left})'
        parts.append(segment)

    _save_rate_limits(limits)

    cost = (data.get('cost') or {}).get('total_cost_usd')
    # `is not None`, not truthiness: a genuine $0.00 early in a session is a
    # reading, and the same confusion has produced three wrong numbers in this repo.
    if isinstance(cost, (int, float)):
        parts.append(f'${float(cost):.2f}')

    armed = _armed(str(data.get('session_id') or ''))
    if armed:
        parts.append(armed)

    print(' · '.join(parts))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
