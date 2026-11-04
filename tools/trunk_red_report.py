#!/usr/bin/env python3
#: usage: ./tools/trunk_red_report.py [--reruns N]
#: role: cli
"""Print trunk red evidence without routing tickets or changing services.

State follows trunk_verify.sh's XDG directories and cwd's git common root.
TRUNK_RED_REPORT_PYTHON overrides the rerun interpreter for isolated tests.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

from check_queue import CLOSED, ticket_status
from repo_scope import repo_scope_id


def git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], check=True,
                          capture_output=True, text=True, timeout=30).stdout.strip()


def red_handler(repo: Path, culprit: str) -> str:
    handlers = []
    for path in (repo / '.scratch').glob('*/issues/*.md'):
        if ticket_status(path) in CLOSED:
            continue
        body = path.read_text().split('\n\n', 1)
        number = re.match(r'(\d+)', path.name)
        if number and len(body) > 1 and culprit[:7] in body[1]:
            handlers.append((int(number[1]), path.relative_to(repo).as_posix()))
    return min(handlers)[1] if handlers else '無票接手'


def failure_section(output: str, node: str) -> list[str]:
    """Select pytest's exact failure heading, including class/parameter names."""
    name = node.split('::', 1)[-1].replace('::', '.')
    lines = output.splitlines()
    for start, line in enumerate(lines):
        heading = re.fullmatch(r'_+\s+(.+?)\s+_+', line)
        if heading and heading[1] == name:
            end = start + 1
            while end < len(lines):
                if re.fullmatch(r'_+\s+.+?\s+_+', lines[end]) or re.match(r'=+ .* =+', lines[end]):
                    break
                end += 1
            return lines[start:min(end, start + 40)]
    return ['（tip-output 沒有此節點的 FAILURES 區段）']


def report(reruns: int) -> None:
    common = git(Path.cwd(), 'rev-parse', '--path-format=absolute', '--git-common-dir')
    repo = Path(common).parent
    scope = repo_scope_id(repo)
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    state = state / f'claude-trunk-verify-{scope}'
    red = state / 'red'
    if not red.exists():
        print('沒有紅')
        return
    fields = red.read_text().strip().split('\t')
    if not fields[0]:
        raise ValueError(f'{red}：缺少 culprit')
    culprit = git(repo, 'rev-parse', '--verify', fields[0] + '^{commit}')
    nodes = [line for line in (state / 'red-tests').read_text().splitlines()
             if line and not line.startswith('…')]
    output = (runtime / f'claude-trunk-verify-{scope}' / 'tip-output').read_text(errors='replace')
    print(f'culprit: {culprit}')
    print(f'subject: {git(repo, "show", "-s", "--format=%s", culprit)}')
    print(f'red_handler: {red_handler(repo, culprit)}')
    print(git(repo, 'show', '--stat', '--format=', culprit))
    files = git(repo, 'show', '--format=', '--name-only', '--diff-merges=first-parent', culprit).splitlines()
    docs_only = all(path.startswith(('.scratch/', 'docs/')) for path in files)
    print('只動 .scratch/ 與 docs/' if docs_only else '有動非文件檔')
    python = os.environ.get('TRUNK_RED_REPORT_PYTHON') or str(repo / '.venv/bin/python')
    for node in nodes:
        print(f'\n{node}')
        print('\n'.join(failure_section(output, node)))
        codes = []
        for count in range(1, reruns + 1):
            done = subprocess.run(['timeout', '300', python, '-m', 'pytest', '-q', node],
                                  cwd=repo, capture_output=True, text=True)
            codes.append(done.returncode)
            lines = (done.stdout + done.stderr).splitlines()
            print(f'第 {count} 次 exit={done.returncode}：{lines[-1] if lines else "（無輸出）"}')
        print(f'{reruns} 次全綠 → 可能是負載下的 flake' if all(code == 0 for code in codes) else '單跑也紅')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reruns', type=int, default=3)
    args = parser.parse_args()
    if args.reruns < 1:
        parser.error('--reruns 必須是正整數')
    try:
        report(args.reruns)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'無法產生報告：{exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
