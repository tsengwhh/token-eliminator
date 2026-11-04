#!/usr/bin/env python3
#: role: internal
"""Read a getUpdates response on stdin; print allowlisted message texts.

Split out of `telegram_watch.sh` because inlining it was the bug. The shell had
`printf '%s' "$BODY" | python - ... <<'PY'`, and a heredoc wins over a pipe: the
program was read from stdin, so `json.load(sys.stdin)` got an empty stream, threw,
and the caller's `except ValueError` turned that into "no messages". Four real
messages sat unread for half an hour while the watcher looked healthy -- and the
`2>/dev/null` on that call is what kept the traceback from saying so.

Two rules from this repo were broken in one line: silencing the evidence, and a
failure path that resembles the quiet success path.

`issues/187`: a message with only an attachment used to be fully consumed
(offset advanced, logged ACCEPT) while `text` -- the only thing this module
read -- was empty, so nothing reached the session. Attachments are now
downloaded to `$CLAUDE_TELEGRAM_FILE_DIR` and delivered as a path line; a
download failure is still delivered (as `[附件下載失敗] ...`) because the
update is already confirmed by the time we know it failed.

Exit codes: 0 wrote whatever was allowlisted (possibly nothing), 3 the API
returned an error (already logged), 4 the body was not JSON.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request

ATTACHMENT_KINDS = ('document', 'photo', 'audio', 'video', 'voice')

# Kept alongside ASCII word characters when sanitizing a user-supplied filename
# (issues/187 Decision 三): Han, Hiragana/Katakana, Hangul -- "CJK" as the
# ticket names it. Everything else becomes '_'.
_KEEP_RE = re.compile(
    '[A-Za-z0-9._\\-'
    '\u4e00-\u9fff'   # CJK Unified Ideographs
    '\u3400-\u4dbf'   # CJK Extension A
    '\uf900-\ufaff'   # CJK Compatibility Ideographs
    '\u3040-\u30ff'   # Hiragana + Katakana
    '\uac00-\ud7a3'   # Hangul syllables
    ']'
)


class DownloadError(Exception):
    """A Telegram file could not be fetched; the message is the reason."""


def _sanitize_component(name: str) -> str:
    # Basename only -- `document.file_name` is attacker-controlled and can be
    # `../../.ssh/authorized_keys`.
    base = name.rsplit('/', 1)[-1].rsplit('\\', 1)[-1] or '_'
    cleaned = ''.join(ch if _KEEP_RE.match(ch) else '_' for ch in base)
    if cleaned.startswith('.'):
        cleaned = '_' + cleaned[1:]
    return _truncate_keep_ext(cleaned, 100)


def _truncate_keep_ext(name: str, limit: int) -> str:
    if len(name) <= limit:
        return name
    stem, dot, ext = name.rpartition('.')
    if dot and 0 < len(ext) < limit:
        return stem[: limit - len(ext) - 1] + '.' + ext
    return name[:limit]


def _dest_filename(update_id: int, file_name: str, file_unique_id: str, file_path: str) -> str:
    # The `<update_id>-` prefix guarantees uniqueness: two attachments with the
    # same original name must not overwrite each other.
    if file_name:
        return f'{update_id}-{_sanitize_component(file_name)}'
    ext = ''
    tail = file_path.rsplit('/', 1)[-1]
    if '.' in tail:
        ext = '.' + tail.rsplit('.', 1)[-1]
    return f'{update_id}-{file_unique_id}{ext}'


def _pick_attachment(msg: dict):
    for kind in ATTACHMENT_KINDS:
        val = msg.get(kind)
        if not val:
            continue
        entry = val[-1] if kind == 'photo' else val
        return kind, entry
    return None


def _get_file_path(token: str, file_id: str) -> str:
    url = (
        f'https://api.telegram.org/bot{token}/getFile'
        f'?file_id={urllib.parse.quote(file_id)}'
    )
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            data = json.loads(resp.read())
    except (urllib.error.URLError, ValueError, OSError) as exc:
        raise DownloadError(str(exc)) from exc
    if not data.get('ok'):
        raise DownloadError(data.get('description') or 'getFile failed')
    file_path = (data.get('result') or {}).get('file_path')
    if not file_path:
        raise DownloadError('getFile 沒有回傳 file_path')
    return file_path


def _download_file(token: str, file_path: str, dest: str) -> None:
    url = f'https://api.telegram.org/file/bot{token}/{file_path}'
    try:
        with urllib.request.urlopen(url, timeout=30) as resp, open(dest, 'wb') as fh:
            shutil.copyfileobj(resp, fh)
    except (urllib.error.URLError, OSError) as exc:
        raise DownloadError(str(exc)) from exc


def _attach_line(token: str, file_dir: str, update_id: int, kind: str, entry: dict) -> tuple[bool, str]:
    file_id = entry.get('file_id') or ''
    file_name = entry.get('file_name') or ''
    file_unique_id = entry.get('file_unique_id') or file_id or 'unknown'
    label = file_name or file_unique_id
    try:
        file_path = _get_file_path(token, file_id)
        dest_name = _dest_filename(update_id, file_name, file_unique_id, file_path)
        os.makedirs(file_dir, exist_ok=True)
        dest = os.path.join(file_dir, dest_name)
        _download_file(token, file_path, dest)
        size = os.path.getsize(dest)
    except DownloadError as exc:
        return False, f'[附件下載失敗] {label} :: {exc}'
    except OSError as exc:
        # os.makedirs/os.path.getsize around the download, not the download
        # itself (issues/191 (1)) -- e.g. CLAUDE_TELEGRAM_FILE_DIR points at
        # a file, not a directory.
        return False, f'[附件處理失敗] {label} :: {exc}'
    return True, f'[附件] {dest} ({kind}, {size})'


def _default_file_dir() -> str:
    env = os.environ.get('CLAUDE_TELEGRAM_FILE_DIR')
    if env:
        return os.path.abspath(env)
    return os.path.join(os.path.expanduser('~'), '.claude-telegram-files')


def _process(
    data: dict,
    allowed: str,
    offset_file: str,
    log: str,
    token: str,
    file_dir: str,
    stamp: str,
) -> tuple[list[str], int]:
    # An API error is not an empty inbox. 409 (a second poller), 401 (revoked
    # token) and rate limits all arrive here, and all of them used to look
    # identical to "nobody wrote to you".
    if not data.get('ok'):
        with open(log, 'a') as fh:
            fh.write(f"{stamp} API-ERROR {data.get('error_code')} {data.get('description')}\n")
        return [], 3

    updates = data.get('result') or []
    if not updates:
        return [], 0

    # Confirm every update, including rejected ones: leaving a stranger's message
    # unconfirmed would make the poller replay it forever. Position is
    # deliberate -- it stays before selection (issues/187 Decision 四).
    with open(offset_file, 'w') as fh:
        fh.write(str(max(int(u['update_id']) for u in updates) + 1))

    out: list[str] = []
    with open(log, 'a') as fh:
        for update in updates:
            update_id = update.get('update_id')
            msg = update.get('message') or update.get('edited_message') or {}
            chat = str((msg.get('chat') or {}).get('id') or '')
            text = msg.get('text') or ''
            caption = msg.get('caption') or ''
            piece = text or caption
            if chat != allowed:
                sender = (msg.get('from') or {}).get('username')
                fh.write(f'{stamp} REJECT chat={chat} from=@{sender} :: {piece[:60]}\n')
                continue

            attachment = _pick_attachment(msg)
            if attachment is not None:
                kind, entry = attachment
                ok, line = _attach_line(token, file_dir, update_id, kind, entry)
                delivered = f'{piece}\n{line}' if piece else line
                tag = 'ACCEPT' if ok else 'ATTACH-FAIL'
                fh.write(f'{stamp} {tag} :: {delivered[:120]}\n')
                out.append(delivered)
                continue

            if not piece:
                fh.write(f'{stamp} EMPTY chat={chat}\n')
                continue
            fh.write(f'{stamp} ACCEPT :: {piece[:120]}\n')
            out.append(piece)

    return out, 0


def main() -> int:
    allowed, offset_file, log = sys.argv[1], sys.argv[2], sys.argv[3]
    token = sys.argv[4] if len(sys.argv) > 4 else ''
    stamp = datetime.datetime.now().isoformat(timespec='seconds')
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        with open(log, 'a') as fh:
            fh.write(f'{stamp} BAD-JSON :: {raw[:120]!r}\n')
        return 4

    out, code = _process(data, allowed, offset_file, log, token, _default_file_dir(), stamp)
    if code:
        return code
    if out:
        print('\n'.join(out))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
