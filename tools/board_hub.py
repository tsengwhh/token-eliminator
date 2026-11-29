#!/usr/bin/env python3
#: role: cli
"""issues/649: one fixed entry page for every repo's board, redirecting to the right one.

    ./tools/board_hub.py [--port 8765] [--for 28800] [--state-root DIR]

Each repo runs its own `board_serve` on a port derived from its scope (issues/647). This hub is the
one address worth remembering: it reads the registry on every request (no cache, so a board that
came or went shows up at once) and only ever *redirects* -- it never proxies a board's content and
writes no state.

* `/`: no board -> a page saying so; one board -> 302 to it; several -> a list.
* `/<name>/` (or `/<name>`): exactly one board with that name -> 302; otherwise 404 with the list.
* `/boards.json`: the registry as JSON.

Binds 127.0.0.1 only. If the port is taken it exits 1 and does not probe upward: the point of this
entry is that the address never moves. `--port 0` picks an ephemeral port (tests).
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
import json
import os
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import board_registry  # noqa: E402

HOST = '127.0.0.1'


def default_state_root() -> Path:
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state')


def render_page(boards: list[dict]) -> str:
    if not boards:
        body = ('<p>沒有看板在跑。</p>'
                '<p>在任一 repo 執行 <code>./.protocol/tools/services.sh start</code> 啟動它。</p>')
    else:
        rows = ''.join(
            f'<li><a href="/{escape(b["name"], quote=True)}/">{escape(b["name"])}</a> '
            f'<small>{escape(b["repo"])}</small></li>'
            for b in boards)
        body = f'<ul>{rows}</ul>'
    return ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            '<title>看板入口</title></head><body><h1>看板入口</h1>' + body + '</body></html>')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # the services log stays free of per-request noise
        pass

    def _send(self, code: int, body: bytes, content_type: str, location: str | None = None) -> None:
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if location is not None:
            self.send_header('Location', location)
        self.end_headers()
        self.wfile.write(body)

    def _page(self, code: int, boards: list[dict]) -> None:
        self._send(code, render_page(boards).encode(), 'text/html; charset=utf-8')

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        boards = board_registry.discover_boards(self.server.state_root)
        if path == '/boards.json':
            self._send(200, json.dumps(boards, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
        elif path == '/':
            if len(boards) == 1:
                self._send(302, b'', 'text/plain; charset=utf-8', location=boards[0]['url'])
            else:
                self._page(200, boards)
        else:
            name = unquote(path.strip('/'))
            matches = [b for b in boards if b['name'] == name]
            if '/' not in name and len(matches) == 1:
                self._send(302, b'', 'text/plain; charset=utf-8', location=matches[0]['url'])
            else:
                self._page(404, boards)


def main() -> int:
    parser = argparse.ArgumentParser(description='全機一個看板入口：列出各 repo 的看板並轉址過去。')
    parser.add_argument('--port', type=int, default=8765, help='0 = 讓系統挑（測試用）；被佔用就失敗，不往上找')
    parser.add_argument('--for', dest='seconds', type=float, default=28800,
                        help='跑這麼多秒後自己結束（預設 28800 = 8 小時）')
    parser.add_argument('--state-root', type=Path, default=None,
                        help='看板登記的根目錄（預設 ${XDG_STATE_HOME:-~/.local/state}）')
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer((HOST, args.port), Handler)
    except OSError as exc:
        print(f'board_hub: 無法綁定 {HOST}:{args.port}：{exc}', file=sys.stderr)
        return 1
    server.state_root = args.state_root or default_state_root()
    server.daemon_threads = True
    print(f'dashboard: http://{HOST}:{server.server_address[1]}/', flush=True)
    stopper = threading.Timer(args.seconds, server.shutdown)
    stopper.daemon = True
    stopper.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopper.cancel()
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
