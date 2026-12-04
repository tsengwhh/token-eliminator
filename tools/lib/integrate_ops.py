#!/usr/bin/env python3
#: role: lib
"""Post-merge policy and subprocess adapter for integrate.sh."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import os
import re
import subprocess
import tempfile
import time
import traceback


def preflight(branch, dirty):
    if not branch or branch == 'HEAD':
        return 2
    return 10 if dirty else 0


def ff_outcome(success, before, after, merged_master, attempt, retries=3):
    if success:
        return ('unchanged', 15) if before == after else ('landed', 0)
    if before == merged_master:
        return 'blocked', 13
    if attempt + 1 > retries:
        return 'exhausted', 13
    return 'retry', 0


def reuse_tests(tested, master, changed, exempt):
    return bool(tested and tested != master and changed and exempt and
                all(re.search(exempt, path) for path in changed))


def queue_check_needed(changed, available):
    return available and any(path.startswith('.scratch/') for path in changed)


def related_files(selected, covering):
    return [path for path in selected if not any(
        arg == path or arg == Path(path).name or arg.endswith('/' + Path(path).name)
        for arg in covering)]


def split_related(files, limit):
    return (files[:limit], files[limit:]) if limit is not None else (files, [])


def failed_nodes(output):
    nodes = [re.sub(r' - .*', '', line[7:]) for line in output.splitlines()
             if line.startswith('FAILED ')]
    return nodes if 1 <= len(nodes) <= 20 else []


def related_limit(guard, files, env):
    check = getattr(guard, 'suite_too_large', None)
    if check is None:
        return None, '舊協定沒有 suite_too_large，未套用自動相關測試上限，沿用原行為。'
    return (getattr(guard, 'PUSH_TEST_FILE_LIMIT', 30) if check(files, env) else None), ''


def test_steps(skip, static_available, command):
    if skip:
        return []
    return ([('static', ['python3', 'tests/run_static_guards.py'])] if static_available else []) + (
        [('cover', command)] if command else [])



class Stopped(Exception):
    def __init__(self, code):
        self.code = code


class Runtime:
    def __init__(self, core, wt, repo, branch, command, *, companion=None):
        self.core = Path(core)
        self.wt = Path(wt)
        self.repo = Path(repo)
        self.branch = branch
        self.command = command
        self.wt_core = Path(companion) if companion is not None else self.wt
        self.tools = self.core / 'tools'
        self.py = str(self.repo / '.venv/bin/python')
        if not os.access(self.py, os.X_OK):
            self.py = 'python3'

    def run(self, argv, *, cwd=None, capture=False, env=None):
        return subprocess.run([str(a) for a in argv], cwd=cwd, env=env,
                              text=True, stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.STDOUT if capture else None)

    def git(self, tree, *args, capture=True):
        return self.run(['git', '-C', tree, *args], capture=capture)

    def value(self, tree, *args):
        result = self.git(tree, *args)
        if result.returncode:
            raise Stopped(2)
        return result.stdout.strip()

    def say(self, text, *, error=False):
        print(text, file=sys.stderr if error else sys.stdout, flush=True)

    def stop(self, text, code):
        self.say(text, error=True)
        raise Stopped(code)

    def wt_env(self):
        return {**os.environ, 'PROTOCOL_REPO_ROOT': str(self.wt)}

    def configured(self, key, default):
        script = self.wt_core / 'tools/lib/protocol_config.py'
        if not script.is_file():
            return ''
        result = self.run(['python3', '-S', script, 'get', key], capture=True, env=self.wt_env())
        if result.returncode:
            self.say(result.stdout, error=True)
            self.stop(f'protocol 設定檔無法讀取（{key}）。', 2)
        return result.stdout.rstrip('\n')

    def conflict(self):
        unmerged = self.value(self.wt, 'diff', '--name-only', '--diff-filter=U')
        check = self.wt_core / 'tools/check_queue.py'
        if unmerged == '.scratch/QUEUE.md':
            if (self.run(['python3', '-S', self.tools / 'internal/queue_merge.py',
                          self.wt / '.scratch/QUEUE.md', self.wt]).returncode == 0
                    and check.is_file()
                    and self.run(['python3', '-S', check, '--rows-only'], env=self.wt_env()).returncode == 0
                    and self.git(self.wt, 'add', '.scratch/QUEUE.md', capture=False).returncode == 0
                    and self.git(self.wt, 'commit', '--no-edit', capture=False).returncode == 0):
                self.say('QUEUE.md 列衝突已自動解')
                return
        recent = self.git(self.wt, 'log', '--oneline', '-n', '5', 'HEAD..MERGE_HEAD').stdout.strip()
        self.say(f'\nmerge 衝突，衝突狀態原樣留著：{self.wt}', error=True)
        if unmerged:
            self.say(f'衝突檔：\n{unmerged}', error=True)
        if recent:
            self.say(f'master 最近併入的 commit：\n{recent}', error=True)
        self.stop('指引：解衝突、commit 並重跑覆蓋測試後重跑 integrate.sh --post-merge（最多 2 次；語意不明則 git merge --abort 交 needs-triage）。', 11)

    def flake(self, output, rpy):
        nodes = failed_nodes(output)
        if not nodes:
            return False
        env = dict(os.environ)
        env.pop('PYTEST_ADDOPTS', None)
        for attempt in range(1, 4):
            self.say(f'\n== 相關測試單跑確認 {attempt}/3（{len(nodes)} 條）==')
            if self.run(['timeout', '600', rpy, '-m', 'pytest', '-q', '-p', 'no:xdist', *nodes],
                        cwd=self.wt, env=env).returncode:
                return False
        self.say(f'相關測試 flake：{len(nodes)} 條，單跑 3 次皆綠，照常整合')
        for node in nodes:
            self.say(f'  {node}')
        scope = self.run(['bash', '-c', 'source "$1/lib/repo_lock_scope.sh"; repo_scope_id "$2"',
                          '_', self.tools, self.repo], capture=True).stdout.strip()
        state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / f'claude-trunk-verify-{scope}'
        state.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        head = self.value(self.wt, 'rev-parse', 'HEAD')
        with (state / 'integrate-flakes.tsv').open('a') as out:
            for node in nodes:
                out.write(f'{stamp}\t{head}\t{node}\n')
        return True

    def related(self, master):
        rpy = next((str(p) for p in (self.wt / '.venv/bin/python', self.repo / '.venv/bin/python')
                    if os.access(p, os.X_OK)), 'python3')
        script = self.wt_core / 'tools/lib/related_tests.py'
        if not (script.is_file() and (self.wt / 'tests').is_dir()
                and self.run([rpy, '-c', 'import pytest'], capture=True).returncode == 0):
            self.say(f'\n（{self.wt} 沒有 .protocol/tools/lib/related_tests.py、tests/ 或 .venv，略過相關測試）')
            return
        env = self.wt_env()
        if self.run(['python3', '-S', script, '--enabled'], cwd=self.wt, env=env).returncode:
            self.say('\n（premerge_related_tests 設為 false，略過相關測試）')
            return
        result = self.run(['python3', '-S', script, '--ranked', master, 'HEAD'], capture=True, env=env)
        if result.returncode:
            result = self.run(['python3', '-S', script, master, 'HEAD'], capture=True, env=env)
            if result.returncode:
                self.say(result.stdout, error=True)
                self.stop(f'related_tests.py 失敗：{self.wt}', 2)
        files = related_files([s for s in result.stdout.splitlines() if s], self.command)
        if not files:
            self.say('\n（沒有需要加跑的相關測試）')
            return
        sys.path.insert(0, str(self.tools / 'hooks'))
        try:
            try:
                import push_suite_guard
            except ModuleNotFoundError as exc:
                if exc.name != 'push_suite_guard':
                    raise
                push_suite_guard = None
            limit, notice = related_limit(push_suite_guard, files, os.environ)
        except Exception:
            traceback.print_exc()
            self.stop('自動相關測試上限判斷失敗，停止整合。', 2)
        if notice:
            self.say(notice, error=True)
        running, deferred = split_related(files, limit)
        if deferred:
            self.say(f'\n自動相關測試超過上限（共 {len(files)} 個檔，上限 {limit}）：先跑前 {len(running)} 個高優先檔，其餘 {len(deferred)} 個延後交給 trunk_verify.sh')
            for path in deferred:
                self.say(f'延後：{path}')
        if not running:
            return
        self.say(f'\n== 相關測試（{len(running)} 個檔，issues/278）（在 {self.wt}）==')
        started = time.monotonic()
        xdist = []
        if self.run([rpy, '-c', 'import xdist'], capture=True).returncode == 0:
            result = self.run(['bash', '-c', 'source "$1/lib/pytest_par.sh"; pytest_par "$2" "$3"',
                               '_', self.tools, rpy, self.wt_core], capture=True, env=env)
            if result.returncode:
                self.stop('protocol 設定檔無法讀取（push_pytest_addopts）。', 2)
            xdist = result.stdout.split()
        rc, output = self.stream([rpy, '-m', 'pytest', '-q', *xdist, *running])
        if rc and not self.flake(output, rpy):
            self.stop('\n相關測試紅：merge commit 留著，master 沒動。', 12)
        self.say(f'相關測試：{len(running)} 個檔，{int(time.monotonic() - started)} 秒')

    def stream(self, argv):
        with tempfile.TemporaryFile(mode='w+') as out:
            proc = subprocess.Popen(argv, cwd=self.wt, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            for line in proc.stdout:
                print(line, end='', flush=True)
                out.write(line)
            rc = proc.wait()
            out.seek(0)
            return rc, out.read()

    def integrate(self):
        tested = ''
        attempt = 0
        while True:
            master = self.value(self.repo, 'rev-parse', '--verify', 'master')
            self.say(f'\n== git -C {self.wt} merge {master[:7]} ==')
            if self.git(self.wt, 'merge', master, '-m', f'Merge master ({master[:7]}) into {self.branch}', capture=False).returncode:
                self.conflict()
            changed = []
            exempt = ''
            if tested and tested != master:
                result = self.run(['bash', self.tools / 'needs_reverify.sh', '--exempt-regex'], capture=True)
                diff = self.git(self.repo, '-c', 'core.quotepath=off', 'diff', '--name-only', tested, master)
                if result.returncode == diff.returncode == 0:
                    exempt = result.stdout.strip()
                    changed = diff.stdout.splitlines()
            skip = reuse_tests(tested, master, changed, exempt)
            if skip:
                self.say(f'\nmaster 只多了文件類改動（{len(changed)} 個檔），沿用上一輪的測試結果（{tested[:7]}）')
            touched = self.value(self.wt, '-c', 'core.quotepath=off', 'diff', '--name-only', f'{master}...HEAD').splitlines()
            check = self.wt_core / 'tools/check_queue.py'
            if queue_check_needed(touched, check.is_file()):
                self.say(f'\n== check_queue.py --rows-only（在 {self.wt}）==')
                if self.run(['python3', '-S', check, '--rows-only'], env=self.wt_env()).returncode:
                    self.stop('\n票頭與 QUEUE.md 不一致：merge commit 留著，master 沒動，不自動 --fix。', 16)
            elif any(p.startswith('.scratch/') for p in touched):
                self.say(f'\n（{self.wt} 沒有 .protocol/tools/check_queue.py，略過票頭與 QUEUE.md 的一致性檢查）')
            for check in self.configured('premerge_fast_checks', []).splitlines():
                if not check:
                    continue
                self.say(f'\n== premerge_fast_checks：{check}（在 {self.wt}）==')
                if self.run(['bash', '-c', check], cwd=self.wt).returncode:
                    self.stop(f'\npremerge_fast_checks 紅：{check}\nmerge commit 留著，master 沒動。', 12)
            for kind, command in test_steps(skip, (self.wt / 'tests/run_static_guards.py').is_file(), self.command):
                label = 'tests/run_static_guards.py' if kind == 'static' else ' '.join(command)
                self.say(f'\n== {label}（在 {self.wt}）==')
                if self.run(command, cwd=self.wt).returncode:
                    message = ('靜態守衛紅：tests/run_static_guards.py\nmerge commit 留著，master 沒動。'
                               if kind == 'static' else '測試指令紅：merge commit 留著，master 沒動。')
                    self.stop('\n' + message, 12)
            if not skip:
                self.related(master)
                tested = master
            before = self.value(self.repo, 'rev-parse', 'master')
            self.say(f'\n== git -C {self.repo} merge --ff-only {self.branch} ==')
            success = self.git(self.repo, 'merge', '--ff-only', self.branch, capture=False).returncode == 0
            after = self.value(self.repo, 'rev-parse', 'master') if success else before
            outcome, code = ff_outcome(success, before, after, master, attempt)
            if outcome == 'landed':
                break
            if outcome == 'unchanged':
                self.stop(f'\n什麼都沒有合併進去（Already up to date）——不清理，十之八九是忘了 commit：{self.wt}', code)
            if outcome == 'blocked':
                self.stop('\n--ff-only 失敗，但 master 沒有動過——不是 race，人工核對（主樹是否有未提交的改動？）。', code)
            attempt += 1
            if outcome == 'exhausted':
                self.stop(f'\n--ff-only 連輸 {attempt} 次 race，放棄。', code)
            self.say(f'\nmaster 在期間前進了，重試（第 {attempt} 次）。')
        self.say(f'\n== git -C {self.repo} worktree remove {self.wt} ==')
        if self.git(self.repo, 'worktree', 'remove', self.wt, capture=False).returncode:
            self.stop('\nworktree remove 被 git 拒絕——它自己的檢查就是安全網，這支工具不加旗標繞過。', 14)
        self.say(f'\n== git -C {self.repo} branch -d {self.branch} ==')
        if self.git(self.repo, 'branch', '-d', self.branch, capture=False).returncode:
            self.stop(f'\nbranch -d 被 git 拒絕——worktree 已經清掉，只剩這條 branch，手動核對：{self.branch}', 14)
        self.say(f'\n完成：master = {self.value(self.repo, "rev-parse", "master")}，{self.wt} 與 branch {self.branch} 都清掉了。')
        result = self.run([self.py, '-S', self.tools / 'lib/services_registry.py', '--repo', self.repo, '--tsv'], capture=True)
        line = next((line.split('\t') for line in result.stdout.splitlines() if line.startswith('trunk_verify\t')), [])
        lock = line[1] if len(line) > 1 else ''
        alive = line[3] if len(line) > 3 else ''
        if alive != '1':
            why = '不存在' if not Path(lock).exists() else '沒有人持有'
            self.say(f'沒有驗證者在跑（{lock} {why}）：./.protocol/tools/trunk_verify.sh --watch')


def main(argv):
    if argv[0] == '--preflight':
        _, wt, branch = argv
        result = subprocess.run(['git', '-C', wt, 'status', '--porcelain'],
                                text=True, capture_output=True)
        code = preflight(branch, result.stdout.strip())
        if code == 2:
            print(f'這棵樹是 detached HEAD，沒有具名 branch 可以 --ff-only：{wt}', file=sys.stderr)
        elif code == 10:
            print(f'工作區沒 commit 乾淨，先處理再跑這支工具：\n{result.stdout.strip()}', file=sys.stderr)
        return code
    core, companion, wt, repo, branch, *command = argv
    try:
        Runtime(core, wt, repo, branch, command, companion=companion).integrate()
    except Stopped as exc:
        return exc.code
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
