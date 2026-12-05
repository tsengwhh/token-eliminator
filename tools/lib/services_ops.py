#!/usr/bin/env python3
#: role: lib
"""Service control decisions and the process adapter used by services.sh."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import fcntl
import os
import re
import signal
import subprocess
import time
from datetime import datetime

from repo_scope import repo_scope_id
from services_registry import lock_held

NAMES = ('push_driver', 'trunk_verify', 'board_serve', 'board_hub', 'telegram',
         'remote_chat', 'decider_loop', 'import_issues')
GLOBAL = ('telegram', 'board_hub')
USAGE = '用法：./.protocol/tools/services.sh [--all] start|stop|status [<service>...]'


def parse_args(args, push=False):
    args = list(args)
    all_repos = bool(args and args[0] == '--all')
    if all_repos:
        args.pop(0)
    if not args or args[0] not in ('start', 'stop', 'status'):
        raise ValueError(USAGE)
    action, *names = args
    for name in names:
        if name not in NAMES:
            raise ValueError(f'不認得的服務：{name}；可用：{" ".join(NAMES)}')
    if action != 'status' and push:
        raise ValueError('PUSH 棒不可以啟停常駐服務；請由裁決端執行。')
    return all_repos, action, names


def select_services(names, first=True):
    return [name for name in NAMES if (not names or name in names)
            and (first or name not in GLOBAL)]


def duration_seconds(value):
    if not re.fullmatch(r'[0-9]+', value) or int(value) <= 0:
        raise ValueError('SERVICES_FOR 必須是正整數秒數。')
    return int(value)


def parse_registry(text):
    rows = {}
    for row in text.splitlines():
        match = re.fullmatch(r'([a-z_]+)\t([^\t]+)\t([01])\t([01-])', row)
        if not match:
            raise ValueError('services registry 讀不到，無法管理背景服務')
        name, lock, enabled, alive = match.groups()
        if (name not in (*NAMES, 'inbox_wait') or name in rows
                or ((lock == '-' or alive == '-') if name != 'import_issues'
                    else (lock != '-' or alive != '-'))):
            raise ValueError('services registry 讀不到，無法管理背景服務')
        rows[name] = (lock, enabled == '1')
    if len(rows) != 9:
        raise ValueError('services registry 讀不到，無法管理背景服務')
    return rows


def log_summary(text):
    last, url, started = '', '', False
    for line in text.splitlines():
        if line.startswith('== services.sh start '):
            last, url, started = '', '', True
        else:
            last = line
            if line.startswith('dashboard: '):
                fields = line.split()
                url = fields[1] if len(fields) > 1 else ''
    return last or ('（這次啟動後還沒有輸出）' if started else ''), url


def status_label(name, enabled, running, owned):
    if not enabled:
        return '停用', 0
    if running:
        return ('活著' if owned else '活著（不是 services.sh 起的）'), 0
    if owned:
        return ('等待拿鎖（--follow 寬限期）' if name == 'telegram' else '等待拿鎖'), 1
    return '沒在跑', 1


def start_message(name, pid, running, live, url):
    if not running and live:
        suffix = '（--follow 寬限期中，期滿自動拿鎖）' if name == 'telegram' else '（還沒拿到鎖）'
    else:
        suffix = f' {url}' if url else ''
    return f'{name} 已啟動 pid={pid}{suffix}'


def service_command(name, tools, python, duration, lock, port, state):
    watch = ['--watch', '--for', duration]
    if name == 'trunk_verify':
        return [str(tools / 'trunk_verify.sh'), *watch]
    if name == 'telegram':
        return [str(tools / 'telegram_watch.sh'), '--follow']
    if name in ('board_serve', 'board_hub'):
        args = ['--port', str(port if name == 'board_serve' else 8765)]
        if name == 'board_serve':
            args += ['--state-dir', str(state)]
        return ['flock', '-n', lock, python, str(tools / f'{name}.py'), *args, '--for', duration]
    return [python, str(tools / f'{name}.py'), *watch]


def read_text(path):
    try:
        return path.read_text(errors='replace')
    except OSError:
        return ''


def start_ticks(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(') ', 1)[1].split()
        return fields[19] if fields[0] != 'Z' else None
    except (OSError, IndexError):
        return None


def owned_pid(record, ticks=start_ticks):
    fields = record.split()
    if len(fields) != 2 or not all(re.fullmatch(r'[0-9]+', f) for f in fields):
        return None
    pid, expected = fields
    return int(pid) if int(pid) > 1 and ticks(int(pid)) == expected else None


def reexec_path(core, repo, exists):
    if not (core / '.protocol-core').is_file() and core != repo:
        main = repo / '.protocol/tools/services.sh'
        if exists(main):
            return main, f'services.sh：改用主樹的程式（{repo}）'
        return None, f'services.sh：找不到主樹的程式（{main}），沿用目前這份'
    return None, ''


def run_all(targets, action, names, invoke):
    result = 0
    for i, target in enumerate(targets):
        selected = select_services(names, first=i == 0)
        if not selected:
            continue
        print(f'=== {target} ===', flush=True)
        code = invoke(target, action, selected)
        if code:
            print(f'services.sh：{target} {action} 失敗（exit={code}），繼續其餘 repo', file=sys.stderr)
            result = 1
    return result


class Controller:
    def __init__(self, repo, core, duration, rows, python_root=None):
        self.repo, self.tools, self.duration, self.rows = repo, core / 'tools', duration, rows
        scope = repo_scope_id(repo)
        self.port = 8800 + (int(scope[:8], 16) % 100) * 10
        self.state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / f'claude-services-{scope}'
        python = Path(python_root or os.environ.get('PROTOCOL_REPO_ROOT', str(core))) / '.venv/bin/python'
        self.python = str(python) if os.access(python, os.X_OK) else 'python3'

    def owned(self, name):
        return owned_pid(read_text(self.state / f'{name}.pid'))

    def running(self, name):
        lock = self.rows[name][0]
        return lock_held(Path(lock)) if lock != '-' else bool(self.owned(name))

    def summary(self, name):
        last, url = log_summary(read_text(self.state / f'{name}.log'))
        return last, url if name in ('board_serve', 'board_hub') else ''

    def wait(self, check, count, delay):
        for _ in range(count):
            if check():
                break
            time.sleep(delay)

    def control(self, action, name):
        lock, enabled = self.rows[name]
        if name == 'import_issues':
            try:
                enabled = enabled and subprocess.run(['gh', 'auth', 'status'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
            except FileNotFoundError:
                enabled = False
        if action == 'status':
            pid = self.owned(name)
            label, code = status_label(name, enabled, self.running(name), bool(pid))
            if '不是 services.sh' in label or label == '沒在跑':
                pid = None
            last, url = self.summary(name)
            print(f'{name} {label} pid={pid or "-"}{" " + url if url else ""} log={last}')
            return code
        if action == 'stop':
            pid = self.owned(name)
            if pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                self.wait(lambda: not self.running(name), 150, .1)
                if self.running(name):
                    print(f'{name} 送了 SIGTERM 但 15 秒後仍在跑（lock 仍被握著）')
                    return 1
                print(f'{name} 已送 SIGTERM pid={pid}')
            else:
                print(f'{name} 不是 services.sh 起的，沒有動')
            return 0
        if not enabled:
            print(f'{name} 停用')
            return 0
        if self.running(name):
            url = self.summary(name)[1]
            print(f'{name} 已在跑{" " + url if url else ""}')
            return 0
        cmd = service_command(name, self.tools, self.python, self.duration, lock, self.port, self.state)
        with (self.state / f'{name}.log').open('a') as log:
            log.write(f'== services.sh start {timestamp()} ==\n')
            log.flush()
            proc = subprocess.Popen(['timeout', '--signal=TERM', '--kill-after=5', self.duration, *cmd],
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True)
        pid = proc.pid
        ticks = start_ticks(pid)
        if ticks is None:
            print(f'{name} 啟動失敗')
            return 1
        (self.state / f'{name}.pid').write_text(f'{pid}\t{ticks}\n')
        self.wait(lambda: self.running(name) or start_ticks(pid) is None, 250, .02)
        if name in ('board_serve', 'board_hub'):
            self.wait(lambda: bool(self.summary(name)[1]) or start_ticks(pid) is None, 60, .05)
        url = self.summary(name)[1]
        print(start_message(name, pid, self.running(name), start_ticks(pid) is not None, url))
        if name in ('board_serve', 'board_hub') and not url:
            print(f'  網址還沒出來：./.protocol/tools/services.sh status {name}')
        return 0

    def execute(self, action, names):
        self.state.mkdir(parents=True, exist_ok=True)
        with (self.state / 'control.lock').open('w') as control:
            fcntl.flock(control, fcntl.LOCK_EX)
            if action == 'start':
                from unmerged_work import newest_per_branch, unattributed_commits, unmerged_non_document_commits
                pending = newest_per_branch(unattributed_commits(unmerged_non_document_commits(self.repo)))
                for commit in pending:
                    print(f'無主分支 {commit.branch} worktree={commit.worktree}：先併回或丟棄', file=sys.stderr)
                if pending:
                    return 2
                if not names:
                    (self.state / 'stopped').unlink(missing_ok=True)
            result = 0
            for name in select_services(names):
                result = max(result, self.control(action, name))
            role = self.tools / 'lib/session_role.py'
            if action == 'start' and role.is_file() and (not names or 'decider_loop' in names):
                self.wait(lambda: lock_held(Path(self.rows['decider_loop'][0])), 250, .02)
                subprocess.run([self.python, '-S', str(role), '--claim-decider'], close_fds=True)
            if action == 'stop' and not names:
                (self.state / 'stopped').write_text(timestamp() + '\n')
            return result


def timestamp():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def main(args=None, root=None):
    args = sys.argv[1:] if args is None else args
    core = Path(os.environ['PROTOCOL_CORE_ROOT'])
    root = Path(root or os.environ.get('PROTOCOL_REPO_ROOT', str(core)))
    common = subprocess.check_output(['git', '-C', str(root), 'rev-parse', '--path-format=absolute', '--git-common-dir'], text=True).strip()
    repo = Path(common).parent.resolve()
    entry, message = reexec_path(core, repo, Path.is_file)
    if message:
        print(message, file=sys.stderr, flush=True)
    if entry:
        os.execv(str(entry), [str(entry), *args])
    try:
        all_repos, action, names = parse_args(args, bool(os.environ.get('CLAUDE_PUSH_TICKET')))
        if all_repos:
            targets = subprocess.check_output(['python3', '-S', str(core / 'tools/internal/protocol_core.py'), 'consumers', '--include', str(repo)], text=True).splitlines()
            def invoke(target, action, selected):
                env = dict(os.environ)
                env.pop('PROTOCOL_REPO_ROOT', None)
                script = Path(target) / '.protocol/tools/services.sh'
                try:
                    return subprocess.run([str(script), action, *selected], cwd=target, env=env).returncode
                except OSError as error:
                    print(f'{error.filename}: {error.strerror}', file=sys.stderr)
                    if error.filename == target:
                        return 1
                    return 127 if isinstance(error, FileNotFoundError) else 126
            return run_all(targets, action, names, invoke)
        os.chdir(repo)
        duration = os.environ.get('SERVICES_FOR') or '86400'
        duration_seconds(duration)
        registry = os.environ.get('SERVICES_REGISTRY_BIN', str(core / 'tools/lib/services_registry.py'))
        try:
            snapshot = subprocess.run([registry, '--repo', str(repo), '--tsv'], capture_output=True, text=True)
        except OSError:
            raise ValueError('services registry 讀不到，無法管理背景服務') from None
        if snapshot.returncode:
            raise ValueError('services registry 讀不到，無法管理背景服務')
        return Controller(repo, core, duration, parse_registry(snapshot.stdout), python_root=root).execute(action, names)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[2:], root=sys.argv[1]))
