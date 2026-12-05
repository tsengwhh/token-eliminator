#!/usr/bin/env python3
#: role: lib
"""Trunk verification decisions and their process/filesystem adapter."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import re
from collections.abc import Callable, Sequence


def failed_nodes(output: str) -> list[str]:
    return [line[7:].split(' - ', 1)[0] for line in output.splitlines()
            if line.startswith('FAILED ')]


def bounded_failures(nodes: Sequence[str]) -> list[str]:
    return list(nodes[:20]) + ([f'…另外 {len(nodes) - 20} 條'] if len(nodes) > 20 else [])


def round_action(tip: str, verified: str, last_red: str) -> str:
    if tip == verified:
        return 'caught-up'
    if tip == last_red:
        return 'stale-red'
    return 'verify'


def docs_only(verified: str, files: Sequence[str], exempt: str, available: bool) -> bool:
    return bool(verified and files and exempt and available
                and all(re.search(exempt, path) for path in files))


def nodes_eligible(nodes: Sequence[str], maximum: int, prefix: str | None) -> bool:
    return bool(prefix and 1 <= len(nodes) <= maximum)


def node_result(rc: int) -> str:
    if rc == 124:
        return 'unknown'
    return 'green' if rc in (0, 4, 5) else 'red'


def reuse_culprit(known: str, ancestor: bool, previous: Sequence[str], current: Sequence[str]) -> bool:
    return bool(known and ancestor and set(current) <= set(previous))


def first_red(candidates: Sequence[str], check: Callable[[str, int], bool]) -> str:
    lo, hi, step = 0, len(candidates) - 1, 0
    while lo < hi:
        mid = (lo + hi) // 2
        step += 1
        if check(candidates[mid], step):
            lo = mid + 1
        else:
            hi = mid
    return candidates[lo]


def reload_args(args: Sequence[str], remaining: int) -> list[str]:
    result, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg == '--for':
            skip = True
        else:
            result.append(arg)
    return [*result, '--for', str(remaining)]


import fcntl
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime

from repo_scope import repo_scope_id
from services_registry import lock_path


def configured(key: str, *, repo: Path, core: Path) -> str:
    config = core / 'tools/lib/protocol_config.py'
    if not config.is_file():
        return ''
    return subprocess.check_output(['python3', '-S', str(config), 'get', key], text=True,
                                   env={**os.environ, 'PROTOCOL_REPO_ROOT': str(repo)}).strip()


def link_list(repo: Path, core: Path) -> list[str]:
    value = configured('worktree_links', repo=repo, core=core)
    return [line.split('\t')[0] for line in value.splitlines()] if value else [
        '.venv', 'frontend/node_modules']


def read(path: Path) -> str:
    try:
        return path.read_text()
    except FileNotFoundError:
        return ''


def stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


class Verifier:
    def __init__(self, repo: Path, core: Path):
        self.repo, self.core = repo, core
        self.tools = core / 'tools'
        self.scope = repo_scope_id(repo)
        self.lock = lock_path('trunk_verify', repo)
        self.lock_dir = self.lock.parent
        self.state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / f'claude-trunk-verify-{self.scope}'
        self.tree = repo / '.worktrees/trunk-verify'
        self.cmd = os.environ.get('TRUNK_VERIFY_CMD') or 'make verify-steps'
        self.docs_cmd = os.environ.get('TRUNK_VERIFY_DOCS_CMD') or 'make verify-docs'
        self.active_cmd, self.kind = self.cmd, 'full'
        self.limit = os.environ.get('TRUNK_VERIFY_TIMEOUT') or '1800'
        self.nodes_max = int(os.environ.get('TRUNK_RED_NODES_MAX') or 200)
        self.child = None
        self.missing = []
        self.bisect_nodes = []
        self.prefix = None
        self.step = 0
        red = read(self.state / 'red').split('\t')
        self.last_red = red[1] if len(red) > 1 else ''
        self.new_red, self.said_stale = False, False

    def git(self, *args: str, tree: bool = False, check: bool = True) -> str:
        return subprocess.run(['git', '-C', str(self.tree if tree else self.repo), *args],
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=check).stdout.strip()

    def ancestor(self, known: str, tip: str) -> bool:
        return bool(known) and subprocess.run(['git', '-C', str(self.repo), 'merge-base',
                                              '--is-ancestor', known, tip],
                                             stderr=subprocess.DEVNULL).returncode == 0

    def append(self, name: str, line: str):
        self.state.mkdir(parents=True, exist_ok=True)
        with (self.state / name).open('a') as out:
            out.write(line + '\n')

    def write(self, name: str, body: str):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / name).write_text(body)

    def notify(self, message: str):
        subprocess.run(['bash', str(self.tools / 'notify.sh'), message],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def ensure_links(self):
        self.missing = []
        try:
            links = link_list(self.repo, self.core)
        except subprocess.CalledProcessError:
            print('protocol 設定檔無法讀取（worktree_links）。', file=sys.stderr)
            raise
        for rel in links:
            source, dest = self.repo / rel, self.tree / rel
            if not source.exists():
                if source.parent.is_dir():
                    self.missing.append(rel)
                continue
            if not dest.exists() and not dest.is_symlink():
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.symlink_to(source)
                except OSError:
                    pass
        if (self.repo / '.env').is_file() and not (self.tree / '.env').exists():
            try:
                shutil.copyfile(self.repo / '.env', self.tree / '.env')
            except OSError:
                pass

    def prepare_tree(self, sha: str):
        if not (self.tree / '.git').exists():
            self.tree.parent.mkdir(parents=True, exist_ok=True)
            self.git('worktree', 'add', '-q', '--detach', str(self.tree), sha)
        self.git('checkout', '-q', '-f', '--detach', sha, tree=True)
        self.git('clean', '-q', '-ffdx', tree=True)
        mount = self.repo / '.protocol'
        dest = self.tree / '.protocol'
        if (mount.is_symlink() and mount.exists() and not dest.exists() and not dest.is_symlink()
                and not self.git('ls-files', '.protocol')):
            dest.symlink_to(mount.resolve())
        self.ensure_links()

    def candidate_env(self):
        mount = self.tree / '.protocol'
        core = mount.resolve() if mount.exists() else (
            self.core if (self.core / '.protocol-core').is_file() else self.tree)
        return {**os.environ, 'PROTOCOL_REPO_ROOT': str(self.tree), 'PROTOCOL_CORE_ROOT': str(core)}

    def interrupt(self, *_):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        if self.child is not None:
            try:
                os.killpg(self.child.pid, signal.SIGTERM)
                deadline = time.monotonic() + 10
                while os.waitpid(self.child.pid, os.WNOHANG)[0] == 0:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(.05)
                else:
                    self.child = None
                if self.child is not None:
                    os.killpg(self.child.pid, signal.SIGKILL)
                    os.waitpid(self.child.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
        (self.lock_dir / 'current').unlink(missing_ok=True)
        raise SystemExit(143)

    def command(self, cmd: str, output: Path, limit: str = '600') -> int:
        with output.open('w') as out:
            self.child = subprocess.Popen(['timeout', limit, 'bash', '-c', cmd], cwd=self.tree,
                                          env=self.candidate_env(), stdout=out,
                                          stderr=subprocess.STDOUT, start_new_session=True)
            rc = self.child.wait()
            self.child = None
        print(read(output), end='', file=sys.stderr, flush=True)
        return rc

    def admit(self):
        file = Path(os.environ.get('TRUNK_LOADAVG_FILE') or '/proc/loadavg')
        maximum = float(os.environ.get('TRUNK_ADMIT_MAX_WAIT') or 1200)
        poll = float(os.environ.get('TRUNK_ADMIT_POLL') or 15)
        cpus = os.environ.get('TRUNK_ADMIT_CPUS') or subprocess.check_output(['nproc'], text=True).strip()
        threshold = os.environ.get('TRUNK_ADMIT_LOAD') or f'{float(cpus) * .75:g}'
        started, announced = time.monotonic(), False
        while True:
            try:
                load = file.read_text().split()[0]
            except (OSError, IndexError):
                return
            if float(load) < float(threshold):
                if announced:
                    print(f'准入：等了 {int(time.monotonic() - started)} 秒', file=sys.stderr)
                return
            waited = int(time.monotonic() - started)
            if waited >= maximum:
                print(f'准入逾時（{waited} 秒），照跑', file=sys.stderr)
                return
            if not announced:
                print(f'等負載降下來：load {load} ≥ {threshold}', file=sys.stderr)
                announced = True
            time.sleep(poll)

    def yield_to_integration(self):
        lock = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / f'claude-integration-yield-{self.scope}/yield.lock'
        try:
            lock.parent.mkdir(parents=True, exist_ok=True)
            handle = lock.open('w')
        except OSError:
            return
        started = time.monotonic()
        with handle:
            self.child = subprocess.Popen(['flock', '-x', '-w', os.environ.get('TRUNK_YIELD_MAX') or '900',
                                          str(handle.fileno())], pass_fds=(handle.fileno(),),
                                         start_new_session=True)
            rc = self.child.wait()
            self.child = None
        waited = int(time.monotonic() - started)
        if rc:
            print(f'讓路逾時（{waited} 秒），照跑', file=sys.stderr)
        elif waited > 1:
            print(f'讓路給整合：等了 {waited} 秒', file=sys.stderr)

    def green_at(self, sha: str, output: Path | None = None) -> int:
        try:
            self.prepare_tree(sha)
        except (OSError, subprocess.CalledProcessError):
            print(f'建不出驗證用的樹：{self.tree}', file=sys.stderr)
            return 2
        self.admit()
        self.yield_to_integration()
        started = int(time.time())
        current = self.lock_dir / 'current'
        current.write_text(f'{sha}\t{started}\t{self.step}\t{self.kind}\n')
        rc = self.command(self.active_cmd, output or self.lock_dir / 'verify-output', self.limit)
        current.unlink(missing_ok=True)
        name = 'durations' if self.kind == 'full' else 'durations-docs'
        times = [*read(self.state / name).splitlines(), str(int(time.time()) - started)]
        self.write(name, '\n'.join(times[-20:]) + '\n')
        return rc

    def node_prefix(self) -> str | None:
        try:
            prefix = configured('trunk_flake_rerun', repo=self.repo, core=self.core)
        except subprocess.CalledProcessError:
            self.prefix = None
            return None
        py = self.tree / '.venv/bin/python'
        self.prefix = None if prefix == 'off' else prefix or (
            f'env -u PYTEST_ADDOPTS {py if os.access(py, os.X_OK) else "python3"} -m pytest -q -p no:xdist')
        return self.prefix

    def run_nodes(self, sha: str, nodes: Sequence[str]) -> int:
        try:
            self.prepare_tree(sha)
        except (OSError, subprocess.CalledProcessError):
            return 125
        return self.command(f'{self.prefix} {shlex.join(nodes)}', self.lock_dir / 'rerun-output')

    def bisect(self, candidates: Sequence[str]) -> str:
        def check(sha, step):
            self.step = step
            if self.bisect_nodes:
                result = node_result(self.run_nodes(sha, self.bisect_nodes))
                if result != 'unknown':
                    return result == 'green'
                self.bisect_nodes = []
                print('紅的節點單跑逾時，改跑全套')
            return self.green_at(sha) == 0
        result = first_red(candidates, check)
        self.step = 0
        return result

    def confirm_flake(self, tip: str) -> bool:
        nodes = failed_nodes(read(self.lock_dir / 'tip-output'))
        if not nodes_eligible(nodes, 20, 'configured') or not self.node_prefix():
            return False
        for _ in range(3):
            if self.run_nodes(tip, nodes) != 0:
                return False
        print(f'trunk flake：{len(nodes)} 條單跑 3 次皆綠，視為綠（{",".join(nodes)}）')
        for node in nodes:
            now = stamp()
            self.append('flakes.tsv', f'{now}\t{tip}\t{node}')
            count = sum(line.split('\t')[2:] == [node] for line in read(self.state / 'flakes.tsv').splitlines())
            if count % 3 == 0:
                self.append('flake-alerts.tsv', f'{now}\t{node}\t{count}\t{tip}')
                self.notify(f'trunk flake ×{count}: {node}')
        return True

    def choose_round(self, ver: str, tip: str):
        self.kind, self.active_cmd = 'full', self.cmd
        script = self.tools / 'needs_reverify.sh'
        if not ver or not script.is_file():
            return
        result = subprocess.run(['bash', str(script), '--exempt-regex'], cwd=self.repo,
                                env={**os.environ, 'PROTOCOL_REPO_ROOT': str(self.repo)},
                                capture_output=True, text=True)
        files = self.git('diff', '--name-only', ver, tip).splitlines()
        if result.returncode or not docs_only(ver, files, result.stdout.strip(), True):
            return
        if not os.environ.get('TRUNK_VERIFY_DOCS_CMD'):
            try:
                self.prepare_tree(tip)
            except (OSError, subprocess.CalledProcessError):
                return
            if subprocess.run(['make', '-n', 'verify-docs'], cwd=self.tree, env=self.candidate_env(),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
                return
        self.kind, self.active_cmd = 'docs', self.docs_cmd

    def known_red_still_red(self, tip: str) -> bool:
        if self.kind != 'full' or not (self.state / 'red').exists() or not (self.state / 'red-nodes').exists():
            return False
        nodes = read(self.state / 'red-nodes').splitlines()
        red = read(self.state / 'red').rstrip('\n').split('\t')
        known = red[0]
        if not nodes_eligible(nodes, self.nodes_max, 'configured') or not self.ancestor(known, tip) or not self.node_prefix():
            return False
        result = node_result(self.run_nodes(tip, nodes))
        if result == 'green':
            return False
        if result == 'unknown':
            print('紅的節點單跑逾時，改跑全套')
            return False
        note = red[3] if len(red) > 3 else ''
        self.write('red', f'{known}\t{tip}\t{stamp()}\t{note}\n')
        subject = self.git('log', '-1', '--format=%s', known)
        self.append('red-history.tsv', f'{stamp()}\t{known}\t{tip}\t{len(nodes)}\t{subject}')
        self.last_red = tip
        print(f'trunk red（沿用 culprit {known[:12]}：紅的 {len(nodes)} 條在新 tip 仍紅，不跑全套）')
        return True

    def round(self) -> int:
        while True:
            tip = self.git('rev-parse', 'master')
            ver = self.git('rev-parse', '-q', '--verify', 'refs/heads/verified', check=False)
            action = round_action(tip, ver, self.last_red)
            if action == 'caught-up':
                print(f'verified 已追上 master（{tip[:12]}）。')
                return 0
            if action == 'stale-red':
                if not self.said_stale:
                    print(f'master 仍停在已報過的紅（{tip[:12]}）——不重驗，等 master 前進。')
                    self.said_stale = True
                return 1
            self.choose_round(ver, tip)
            print(f'驗證 {tip[:12]}（文件輪：只跑 reads_repo_docs）…' if self.kind == 'docs' else
                  f'驗證 {tip[:12]}（verified={ver[:12]}）…', flush=True)
            if self.known_red_still_red(tip):
                return 1
            if self.green_at(tip, self.lock_dir / 'tip-output') == 0 or self.confirm_flake(tip):
                old = ver or '0' * 40
                try:
                    self.git('update-ref', 'refs/heads/verified', tip, old)
                except subprocess.CalledProcessError:
                    print(f'verified 被別人動過，CAS 失敗，不覆寫（期望舊值 {old}）。', file=sys.stderr)
                    return 6
                for name in ('red', 'red-tests', 'red-nodes'):
                    (self.state / name).unlink(missing_ok=True)
                print(f'verified -> {tip}')
                publish = self.repo / 'tools/publish_release.sh'  # mount-literal
                if os.access(publish, os.X_OK):
                    subprocess.run([str(publish), '--repo', str(self.repo)])
                if self.git('rev-parse', 'master') == tip:
                    return 0
                continue
            nodes = failed_nodes(read(self.lock_dir / 'tip-output'))
            known = read(self.state / 'red').split('\t')[0]
            previous = read(self.state / 'red-nodes').splitlines()
            if not ((self.state / 'red-nodes').exists() and reuse_culprit(known, self.ancestor(known, tip), previous, nodes)):
                known = ''
            candidates = self.git('rev-list', '--first-parent', '--reverse', f'{ver}..{tip}').splitlines() if ver else [tip]
            if known:
                culprit = known
            else:
                self.bisect_nodes = []
                if nodes_eligible(nodes, self.nodes_max, 'configured') and self.node_prefix():
                    result = node_result(self.run_nodes(tip, nodes))
                    if result == 'green':
                        print('紅的節點單跑不紅，二分改跑全套')
                    elif result == 'unknown':
                        print('紅的節點單跑逾時，改跑全套')
                    else:
                        self.bisect_nodes = nodes
                        print(f'二分只跑紅的 {len(nodes)} 條節點')
                culprit = self.bisect(candidates or [tip])
                self.bisect_nodes = []
            subject = self.git('log', '-1', '--format=%s', culprit)
            note = f'（驗證環境缺 {" ".join(self.missing)}，可能不是 trunk 紅）' if self.missing else ''
            if known:
                print(f'trunk red（沿用 culprit {culprit[:12]}：失敗集合未超出上次，不重新二分）')
            else:
                print(f'trunk red: {culprit} {subject}{note}')
            self.write('red', f'{culprit}\t{tip}\t{stamp()}\t{note}\n')
            self.write('red-tests', ''.join(n + '\n' for n in bounded_failures(nodes)))
            self.write('red-nodes', ''.join(n + '\n' for n in nodes))
            self.append('red-history.tsv', f'{stamp()}\t{culprit}\t{tip}\t{len(nodes)}\t{subject}')
            self.last_red = tip
            if not known:
                self.notify(f'trunk red at {culprit[:8]}: {subject}{note}')
                self.new_red = True
            return 1


def source_fingerprints(paths: Sequence[Path]) -> dict[Path, str]:
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}


def watch(verifier: Verifier, entry: Path, args: Sequence[str], interval: int, duration: int,
          release: Callable[[], None]) -> int:
    watched = [entry, verifier.tools / 'lib/repo_lock_scope.sh', Path(__file__).resolve()]
    fingerprints = source_fingerprints(watched)
    started = time.monotonic()
    while True:
        rc = verifier.round()
        if rc == 1 and verifier.new_red:
            print('（watch 繼續：發現新的紅燈，已通知；等 master 前進）')
            verifier.new_red = False
        if rc == 6:
            print('（watch 繼續：下一輪會重讀 verified）')
        elapsed = int(time.monotonic() - started)
        if elapsed + interval >= duration:
            return 0
        changed, next_entry = [], entry
        mount = verifier.repo / '.protocol/tools'
        if mount.exists() and mount.resolve() != verifier.tools.resolve():
            changed.append('.protocol')
            next_entry = mount / 'trunk_verify.sh'
        current = source_fingerprints(watched)
        changed.extend(p.name for p, digest in fingerprints.items() if p in current and current[p] != digest)
        if changed:
            print(f'trunk_verify: 原始檔變了，重新載入（{" ".join(changed)}）', flush=True)
            release()
            os.execv(str(next_entry), [str(next_entry), *reload_args(args, duration - elapsed)])
        time.sleep(interval)


def main(entry: Path, args: Sequence[str]) -> int:
    mode, interval, duration = 'once', 30, 28800
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ('--once', '--watch'):
            mode = arg[2:]
        elif arg in ('--interval', '--for'):
            index += 1
            if index == len(args) or not args[index]:
                print(f'{arg} 要給秒數', file=sys.stderr)
                return 2
            if arg == '--interval':
                interval = int(args[index])
            else:
                duration = int(args[index])
        elif arg in ('-h', '--help'):
            print('\n'.join(entry.read_text().splitlines()[1:3]))
            return 0
        else:
            print(f'不認得的參數：{arg}（用法：trunk_verify.sh [--once | --watch [--interval N] [--for SECONDS]]）', file=sys.stderr)
            return 2
        index += 1
    common = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'], capture_output=True, text=True)
    if common.returncode:
        print('目前所在目錄不是 git repo——這支工具用 cwd 判斷要操作哪個 repo。', file=sys.stderr)
        return 2
    verifier = Verifier(Path(common.stdout.strip()).parent, entry.resolve().parents[1])
    verifier.lock_dir.mkdir(parents=True, exist_ok=True)
    with verifier.lock.open('w') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f'已有驗證者在跑（pid {read(verifier.lock_dir / "trunk.pid").strip() or "?"}）——這一支什麼都不做。')
            return 0
        (verifier.lock_dir / 'trunk.pid').write_text(f'{os.getpid()}\n')
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, verifier.interrupt)
        return verifier.round() if mode == 'once' else watch(verifier, entry, args, interval, duration, handle.close)


if __name__ == '__main__':
    try:
        raise SystemExit(main(Path(sys.argv[1]), sys.argv[2:]))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
