#!/usr/bin/env python3
#: usage: ./.protocol/tools/close_reproduced.py [--check | --replay-only --tree <worktree> | --close-only] <票檔>
#: role: cli
"""Replay the last review's mutation commands, then close and commit the ticket.

Commands belong to the reviewer. Parse them as argv, never select a mutation or
run a shell. Failed reproduction leaves closing files untouched.
Exit 3 means retry later: the master worktree is dirty, or the ticket's last
commit is not yet inside `verified` (when that ref exists).

Two halves (issues/495): `--replay-only --tree <wt>` replays the mutations in that
worktree and never touches the main tree (exit 0 all killed, 1 survivor, 2 unparsable);
`--close-only` takes the integration queue lock, then closes and commits in the main tree.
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
import fcntl
import os
import time
from datetime import date
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from protocol_roots import repo_root  # noqa: E402
import touches  # noqa: E402
REPO = repo_root()


class Refused(Exception):
    """A closing precondition did not hold."""


class DirtyTree(Refused):
    """The master worktree has pending changes; closing can be retried."""


class NotVerified(DirtyTree):
    """The last commit touching the ticket's `Touches:` paths is not yet in `verified`; closing can be retried."""


def run(argv: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd or REPO, capture_output=True, text=True)


def git(*args: str) -> str:
    result = run(['git', *args])
    if result.returncode:
        raise Refused(result.stderr.strip())
    return result.stdout.rstrip('\n')


def backslash_escape_in_double_quotes(command: str) -> str:
    # Return the escaped char ('$' or '`') when a backslash sits inside double
    # quotes before it: bash expands that pair, shlex does not. Single quotes are literal.
    state = None
    i = 0
    while i < len(command):
        char = command[i]
        if state == "'":
            if char == "'":
                state = None
            i += 1
        elif char == '\\':
            if state == '"' and i + 1 < len(command) and command[i + 1] in '$`':
                return command[i + 1]
            i += 2
        elif state == '"':
            if char == '"':
                state = None
            i += 1
        else:
            if char in '\'"':
                state = char
            i += 1
    return ''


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
        escaped = backslash_escape_in_double_quotes(command)
        if escaped:
            raise Refused(f"重現指令的雙引號內含 \\{escaped}，bash 會解成 {escaped}、shlex 不會；改用單引號或 '\"'\"' 拼接")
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
    # Gate on code, not ticket prose: the last commit touching the declared
    # `Touches:` paths. No code paths declared -> the ticket file itself.
    paths = [p for p in touches.declared(REPO, spec) if not p.startswith('.scratch/')]
    last = git('log', '-1', '--format=%H', 'master', '--', *paths) if paths else ''
    # Declared paths with no commit on master: nothing to compare, same as none.
    if not last:
        paths = []
        last = git('log', '-1', '--format=%H', 'master', '--', spec)
    if last and run(['git', 'merge-base', '--is-ancestor', last, 'verified']).returncode:
        what = '改動程式的 commit' if paths else '票的最後一個 commit'
        raise NotVerified(f'{what} {last[:8]} 還不在 verified'
                          f'（{git("rev-parse", "verified")[:8]}）之內。')


def replay(commands: list[tuple[str, list[str]]], cwd: Path | None = None) -> list[str]:
    evidence = []
    for command, argv in commands:
        result = run(argv, cwd)
        print(result.stdout, end='')
        print(result.stderr, end='', file=sys.stderr)
        if result.returncode != 0:
            raise Refused(f'突變重現失敗（exit {result.returncode}）：{command}')
        summaries = [line for line in result.stdout.splitlines()
                     if line.startswith(('=== 突變後', '=== 還原後'))]
        evidence.append(command + ' → ' + '；'.join(summaries))
    return evidence


class Unparsable(Refused):
    """The ticket's 重現： lines could not be parsed (replay-only exit 2)."""


def replay_only(spec: str, tree: str) -> None:
    # Reads and mutates only inside `tree`; the main tree is never opened for writing.
    root = Path(tree).resolve()
    ticket = (root / spec).resolve()
    if not ticket.is_relative_to(root / '.scratch') or not ticket.is_file():
        raise Unparsable('票檔必須存在於 worktree 的 .scratch/。')
    try:
        commands = review_commands(ticket.read_text(encoding='utf-8'))
    except Refused as error:
        raise Unparsable(str(error)) from error
    replay(commands, root)


def take_queue_lock():
    from repo_scope import repo_scope_id  # only --close-only needs it; --check runs in trimmed fixtures
    # Same address land.sh and integrate.sh queue on (tools/lib/repo_lock_scope.sh).
    path = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / f'claude-integration-queue-{repo_scope_id(REPO)}' / 'queue.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, 'w')
    deadline = time.monotonic() + float(os.environ.get('CLOSE_QUEUE_WAIT', '1800'))
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle  # released at process exit
        except OSError:
            if time.monotonic() >= deadline:
                raise DirtyTree('排隊逾時：整合佇列鎖一直被持有。')
            time.sleep(0.2)


def close_reproduced(spec: str, close_only: bool = False) -> None:
    ticket = (REPO / spec).resolve()
    if not ticket.is_relative_to(REPO / '.scratch') or not ticket.is_file():
        raise Refused('票檔必須存在於主樹的 .scratch/。')
    original = ticket.read_bytes()
    commands = review_commands(original.decode('utf-8'))
    if close_only:
        lock = take_queue_lock()  # noqa: F841 -- held until exit
        original = ticket.read_bytes()
        commands = review_commands(original.decode('utf-8'))
    require_clean_master()
    require_verified(spec)
    evidence = ([c + ' → 已在 detached worktree 重現（--replay-only）' for c, _ in commands]
                if close_only else replay(commands))

    files = [ticket, REPO / '.scratch/QUEUE.md', REPO / '.scratch/QUEUE-archive.md']
    originals = {path: path.read_bytes() if path.exists() else None for path in files}

    def restore_files() -> None:
        for path, content in originals.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)

    note = (f'\n\n## 關票（{date.today().isoformat()}，close_reproduced.py）\n\n'
            f'重現審票棒的 {len(commands)} 發突變，全部被殺（腳本重現，不是關票者自己的突變）：\n'
            + '\n'.join(evidence) + '\n')
    ticket.write_bytes(original + note.encode('utf-8'))
    try:
        result = run(['./.protocol/tools/close_ticket.sh', str(ticket)])
    except OSError:
        restore_files()  # Undo the note even when the child never starts.
        raise
    print(result.stdout, end='')
    print(result.stderr, end='', file=sys.stderr)
    if result.returncode != 0:
        restore_files()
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
    parser.add_argument('--replay-only', action='store_true',
                        help='replay the mutations inside --tree only; never touch the main tree')
    parser.add_argument('--tree', help='worktree for --replay-only')
    parser.add_argument('--close-only', action='store_true',
                        help='skip the replay; close and commit under the integration queue lock')
    args = parser.parse_args()
    if args.replay_only and not args.tree:
        parser.error('--replay-only 需要 --tree')
    if args.replay_only and args.close_only:
        parser.error('--replay-only 與 --close-only 只能選一個')
    try:
        if args.check:
            check_commands(args.ticket)
        elif args.replay_only:
            replay_only(args.ticket, args.tree)
        else:
            close_reproduced(args.ticket, close_only=args.close_only)
    except Unparsable as error:
        print(f'拒絕：{error}', file=sys.stderr)
        return 2
    except DirtyTree as error:
        print(f'拒絕：{error}', file=sys.stderr)
        return 3
    except (Refused, OSError, UnicodeError) as error:
        print(f'拒絕：{error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
