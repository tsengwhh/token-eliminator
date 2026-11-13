#!/usr/bin/env python3
#: usage: ./tools/close_reproduced.py [--check] <票檔>
#: role: cli
"""Replay the last review's mutation commands, then close and commit the ticket.

Commands belong to the reviewer. Parse them as argv, never select a mutation or
run a shell. Failed reproduction leaves closing files untouched.
Exit 3 means retry later: the master worktree is dirty, or the ticket's last
commit is not yet inside `verified` (when that ref exists).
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
from datetime import date
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()


class Refused(Exception):
    """A closing precondition did not hold."""


class DirtyTree(Refused):
    """The master worktree has pending changes; closing can be retried."""


class NotVerified(DirtyTree):
    """The ticket's last commit is not yet in `verified`; closing can be retried."""


def run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=REPO, capture_output=True, text=True)


def git(*args: str) -> str:
    result = run(['git', *args])
    if result.returncode:
        raise Refused(result.stderr.strip())
    return result.stdout.rstrip('\n')


def review_commands(text: str) -> list[tuple[str, list[str]]]:
    if not text.splitlines() or text.splitlines()[0] != 'Status: needs-close':
        raise Refused('票的 Status 必須是 needs-close。')
    if re.search(r'^ {0,3}#{1,6}[ \t]+.*只列不裁', text, re.MULTILINE):
        raise Refused('票含「只列不裁」標題，需要裁決。')
    reviews = list(re.finditer(r'^## Review（[^\n]*）\s*$', text, re.MULTILINE))
    if not reviews:
        raise Refused('找不到最後一個 ## Review（…）段。')
    section = text[reviews[-1].end():]
    section = re.split(r'^## ', section, maxsplit=1, flags=re.MULTILINE)[0]
    commands = []
    for line in section.splitlines():
        if not line.startswith('重現：'):
            continue
        command = line.removeprefix('重現：').strip()
        if command.startswith('`') and command.endswith('`') and command.count('`') == 2:
            command = command[1:-1]
        if re.search(r"(?:^|\s)\$'", command):
            raise Refused("重現指令含 bash $'…' 引號，shlex 不認得；改用一般單引號或 '\"'\"' 拼接")
        try:
            argv = shlex.split(command)
        except ValueError as error:
            raise Refused(f'重現指令無法解析：{error}') from error
        if not argv or argv[0] not in ('./.protocol/tools/mutate.sh', './tools/mutate.sh'):  # mount-literal
            raise Refused('重現指令必須以 ./.protocol/tools/mutate.sh 開頭。')
        commands.append((command, argv))
    if not commands:
        raise Refused('最後一個 Review 沒有重現：./.protocol/tools/mutate.sh 指令。')
    return commands


def require_clean_master() -> None:
    # Check the caller too: invoking the main tree's executable from a linked
    # worktree must not silently close a ticket in the main tree instead.
    caller = subprocess.run(['git', 'rev-parse', '--show-toplevel'],
                            capture_output=True, text=True)
    if caller.returncode or Path(caller.stdout.strip()).resolve() != REPO:
        raise Refused('必須在主樹執行。')
    common = Path(git('rev-parse', '--path-format=absolute', '--git-common-dir'))
    if common.resolve() != (REPO / '.git').resolve() or not (REPO / '.git').is_dir():
        raise Refused('必須在主樹執行，不能在 linked worktree。')
    if git('symbolic-ref', '--short', 'HEAD') != 'master':
        raise Refused('必須在 master 上執行。')
    entries = git('status', '--porcelain', '-z', '--untracked-files=all').split('\0')
    for entry in entries:
        if entry and (entry[3:] != '.scratch/rule-hits.log' or 'R' in entry[:2] or 'C' in entry[:2]):
            raise DirtyTree(f'工作樹不乾淨：{entry}')


def require_verified(spec: str) -> None:
    # No `verified` ref means the consumer does not run trunk_verify: no check.
    if run(['git', 'rev-parse', '--verify', '-q', 'verified^{commit}']).returncode:
        return
    last = git('log', '-1', '--format=%H', 'master', '--', spec)
    if last and run(['git', 'merge-base', '--is-ancestor', last, 'verified']).returncode:
        raise NotVerified(f'票的最後一個 commit {last[:8]} 還不在 verified'
                          f'（{git("rev-parse", "verified")[:8]}）之內。')


def close_reproduced(spec: str) -> None:
    ticket = (REPO / spec).resolve()
    if not ticket.is_relative_to(REPO / '.scratch') or not ticket.is_file():
        raise Refused('票檔必須存在於主樹的 .scratch/。')
    original = ticket.read_bytes()
    commands = review_commands(original.decode('utf-8'))
    require_clean_master()
    require_verified(spec)
    evidence = []
    for command, argv in commands:
        result = run(argv)
        print(result.stdout, end='')
        print(result.stderr, end='', file=sys.stderr)
        if result.returncode != 0:
            raise Refused(f'突變重現失敗（exit {result.returncode}）：{command}')
        summaries = [line for line in result.stdout.splitlines()
                     if line.startswith(('=== 突變後', '=== 還原後'))]
        evidence.append(command + ' → ' + '；'.join(summaries))

    files = [ticket, REPO / '.scratch/QUEUE.md', REPO / '.scratch/QUEUE-archive.md']
    originals = {path: path.read_bytes() if path.exists() else None for path in files}
    note = (f'\n\n## 關票（{date.today().isoformat()}，close_reproduced.py）\n\n'
            f'重現審票棒的 {len(commands)} 發突變，全部被殺（腳本重現，不是關票者自己的突變）：\n'
            + '\n'.join(evidence) + '\n')
    ticket.write_bytes(original + note.encode('utf-8'))
    result = run(['./tools/close_ticket.sh', str(ticket)])  # mount-literal
    print(result.stdout, end='')
    print(result.stderr, end='', file=sys.stderr)
    if result.returncode != 0:
        for path, content in originals.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)
        raise Refused('close_ticket.sh 失敗，已還原關票前的檔案。')

    git('add', '--', *(str(path.relative_to(REPO)) for path in files))
    number = ticket.name.split('-', 1)[0]
    message = f'docs(issues/{number}): close it -- reproduced {len(commands)} review mutations\n'
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as body:
        body.write(message)
        body.flush()
        git('commit', '-F', body.name, '--only', '--',
            *(str(path.relative_to(REPO)) for path in files))


def check_commands(spec: str) -> None:
    # Parse only: no mutation, no clean-tree check, no writes. Reads master's
    # committed copy, the same source the push gate reads the header from.
    review_commands(git('show', f'master:{spec}') + '\n')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ticket')
    parser.add_argument('--check', action='store_true',
                        help='only parse the 重現： lines of master:<ticket>')
    args = parser.parse_args()
    try:
        if args.check:
            check_commands(args.ticket)
        else:
            close_reproduced(args.ticket)
    except DirtyTree as error:
        print(f'拒絕：{error}', file=sys.stderr)
        return 3
    except (Refused, OSError, UnicodeError) as error:
        print(f'拒絕：{error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
