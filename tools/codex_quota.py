#!/usr/bin/env python3
#: usage: ./.protocol/tools/codex_quota.py [--json]
#: role: cli, lib
"""Read current Codex quota via a short-lived app-server; never redeem credits."""
import argparse
import datetime as dt
import json
import math
import os
import selectors
import signal
import subprocess
import time


def normalize(result):
    limits = result['rateLimits']
    def window(name):
        value = limits[name]
        used, reset = value['usedPercent'], value['resetsAt']
        if (isinstance(used, bool) or not isinstance(used, (int, float))
                or not 0 <= used <= 100 or isinstance(reset, bool)
                or not isinstance(reset, (int, float))):
            raise ValueError('無效的額度視窗')
        dt.datetime.fromtimestamp(reset)
        return {'used_percent': used, 'resets_at': reset}
    return {
        'five_hour': window('primary'), 'weekly': window('secondary'),
        'reached': limits.get('rateLimitReachedType') or (
            'spendControlReached' if limits.get('spendControlReached') is True else None),
        'reset_credits': result['rateLimitResetCredits'], 'source': 'app-server',
    }


def local_time(timestamp):
    return dt.datetime.fromtimestamp(timestamp).strftime('%m-%d %H:%M')


def render(data):
    lines = ['codex 額度（即時，codex app-server）']
    for key, label in [('five_hour', '5h'), ('weekly', '週')]:
        window = data[key]
        remaining = 100 - window['used_percent']
        lines.append(f"  {label}  剩 {remaining:g}%（{local_time(window['resets_at'])} 重置）")
    if data['reached'] is not None:
        lines.append(f"  已到上限：{data['reached']}")
    credits = data['reset_credits']
    if credits['availableCount'] > 0:
        expiry = min(c['expiresAt'] for c in credits['credits'] if c['status'] == 'available')
        lines.append(f"  免費全重置 {credits['availableCount']} 次可用（最早 {local_time(expiry)} 到期）")
    return '\n'.join(lines)


def app_server_request(method, timeout, params=None, *, paginate=False):
    """Request any app-server method, optionally collecting all cursor pages."""
    command = [os.environ.get('CODEX_BIN', 'codex'), 'app-server']
    requests = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
         'params': {'clientInfo': {'name': 'codex_quota', 'version': '1'}}},
        {'jsonrpc': '2.0', 'method': 'initialized', 'params': {}},
        {'jsonrpc': '2.0', 'id': 2, 'method': method, 'params': params or {}},
    ]
    request_id = 2
    pages = []
    deadline = time.monotonic() + timeout
    # run() waits for EOF/process exit. Popen permits stopping on the reply.
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            proc.stdin.write(('\n'.join(json.dumps(r) for r in requests) + '\n').encode())
            proc.stdin.flush()
            buffer = b''
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise subprocess.TimeoutExpired(command, timeout)
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    buffer += chunk
                    while b'\n' in buffer or (not chunk and buffer):
                        if b'\n' in buffer:
                            line, buffer = buffer.split(b'\n', 1)
                        else:
                            line, buffer = buffer, b''
                        response = json.loads(line)
                        if not isinstance(response, dict):
                            raise ValueError('app-server 回應不是物件')
                        if response.get('id') not in (1, request_id):
                            continue
                        if 'error' in response:
                            raise ValueError('app-server 回應 error')
                        if response['id'] == request_id:
                            result = response['result']
                            if paginate:
                                if not isinstance(result, dict):
                                    raise ValueError('app-server result 不是物件')
                                pages.append(result)
                                cursor = result.get('nextCursor')
                                if cursor is not None:
                                    request_id += 1
                                    request = {'jsonrpc': '2.0', 'id': request_id,
                                               'method': method,
                                               'params': {**(params or {}), 'cursor': cursor}}
                                    proc.stdin.write((json.dumps(request) + '\n').encode())
                                    proc.stdin.flush()
                                    continue
                            proc.stdin.close()
                            return pages if paginate else result
                    if not chunk:
                        raise ValueError('app-server 未回傳 id=2')
        finally:
            # Kill the whole private process group (including CLI wrappers),
            # then reap our child even on malformed replies or timeout.
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


def read_quota(timeout):
    return normalize(app_server_request('account/rateLimits/read', timeout))


def fetch_quota():
    """Return the quota dict; raises on any failure (board_serve maps it to JSON)."""
    timeout = float(os.environ.get('CODEX_QUOTA_TIMEOUT', '20'))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('CODEX_QUOTA_TIMEOUT 必須是正有限秒數')
    return read_quota(timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        data = fetch_quota()
        output = render(data)
    except subprocess.TimeoutExpired:
        error = '逾時'
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        error = f'{type(exc).__name__}: {exc}'
    else:
        print(json.dumps(data, ensure_ascii=False) if args.json else output)
        return 0
    print(json.dumps({'error': error}, ensure_ascii=False) if args.json
          else f'codex 額度：查不到（{error}）')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
