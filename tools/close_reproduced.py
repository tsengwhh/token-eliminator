#!/usr/bin/env python3
#: usage: ./.protocol/tools/close_reproduced.py [--check [--require-review] | --preflight | --replay-only --tree <worktree> | --close-only] <票檔>
#: role: cli
"""Check the last review's 重現： lines and red/green output (no replay), then close and commit the ticket."""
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
import fcntl
import os
import time
from datetime import date
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from protocol_roots import repo_root  # noqa: E402
import review_policy
import ticket_header
import touches  # noqa: E402
REPO = repo_root()


class Refused(Exception):
    """A closing precondition did not hold."""


class SharedBlocker(Refused):
    """The close transaction hit a repository-wide guard."""

    def __init__(self, message: str, name: str | None = None):
        super().__init__(message)
        self.name = name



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


_EXEMPT = re.compile(r'^重現：不適用 — (\S.*)$', re.MULTILINE)


def mutation_exempt(text: str) -> bool:
    """Header `Mutation: none`, written by the decider when the ticket was opened."""
    value = ticket_header.field('\n'.join(ticket_header.block(text)[3:]), 'Mutation') or ''
    return value.strip().lower() == 'none'


def evidence_commands(text: str, *, require_review: bool = False) -> tuple[str, list[tuple[str, list[str]]]]:
    """Return (source, commands); source is 'Review' when any Review section exists, else 'Resolution'."""
    if ticket_header.status(text) != 'needs-close':
        raise Refused('票的 Status 必須是 needs-close。')
    undecided = list(re.finditer(r'^ {0,3}#{1,6}[ \t]+.*只列不裁', text, re.MULTILINE))
    if undecided and not re.search(r'^ {0,3}#{1,6}[ \t]+(?:Decision|裁決)', text[undecided[-1].end():], re.MULTILINE):
        raise Refused('票含「只列不裁」標題，需要裁決。')
    reviews = list(re.finditer(r'^## Review（[^\n]*）\s*$', text, re.MULTILINE))
    source = 'Review'
    if reviews:
        found = reviews[-1]
    elif require_review:
        raise Refused('找不到最後一個 ## Review（…）段。')
    else:
        resolutions = list(re.finditer(r'^## Resolution[^\n]*$', text, re.MULTILINE))
        if not resolutions:
            raise Refused('找不到最後一個 ## Review（…）段，也沒有 ## Resolution 段。')
        found, source = resolutions[-1], 'Resolution'
    section = text[found.end():]
    section = re.split(r'^## ', section, maxsplit=1, flags=re.MULTILINE)[0]
    if _EXEMPT.search(section):
        if source != 'Review' or not mutation_exempt(text):
            raise Refused('「重現：不適用」需要票頭 Mutation: none（裁決端開票時授權），且只能寫在 ## Review 段。')
        if sum(1 for line in section.splitlines() if line.startswith('重現：')) > 1:
            raise Refused('「重現：不適用」不可與其他 重現： 行並存。')
        return source, []
    return source, section_commands(section, source)


def review_commands(text: str) -> list[tuple[str, list[str]]]:
    return evidence_commands(text)[1]


def section_commands(section: str, source: str) -> list[tuple[str, list[str]]]:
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
        raise Refused(f'最後一個 {source} 沒有重現：./.protocol/tools/mutate.sh 指令。')
    if not re.search(r'突變被殺：紅 -> 綠', section):
        raise Refused(f'最後一個 {source} 沒有貼突變被殺：紅 -> 綠 的輸出。')
    return commands


def require_clean_master() -> None:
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
    if run(['git', 'rev-parse', '--verify', '-q', 'verified^{commit}']).returncode:
        return
    paths = [p for p in touches.declared(REPO, spec) if not p.startswith('.scratch/')]
    last = git('log', '-1', '--format=%H', 'master', '--', *paths) if paths else ''
    if not last:
        paths = []
        last = git('log', '-1', '--format=%H', 'master', '--', spec)
    if last and run(['git', 'merge-base', '--is-ancestor', last, 'verified']).returncode:
        what = '改動程式的 commit' if paths else '票的最後一個 commit'
        raise NotVerified(f'{what} {last[:8]} 還不在 verified'
                          f'（{git("rev-parse", "verified")[:8]}）之內。')


class Unparsable(Refused):
    """The ticket's 重現： lines could not be parsed (replay-only exit 2)."""


def replay_only(spec: str, tree: str) -> None:
    root = Path(tree).resolve()
    ticket = (root / spec).resolve()
    if not ticket.is_relative_to(root / '.scratch') or not ticket.is_file():
        raise Unparsable('票檔必須存在於 worktree 的 .scratch/。')
    try:
        review_commands(ticket.read_text(encoding='utf-8'))
    except Refused as error:
        raise Unparsable(str(error)) from error


def take_queue_lock():
    from repo_scope import repo_scope_id
    path = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / f'claude-integration-queue-{repo_scope_id(REPO)}' / 'queue.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, 'w')
    deadline = time.monotonic() + float(os.environ.get('CLOSE_QUEUE_WAIT', '1800'))
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= deadline:
                raise DirtyTree('排隊逾時：整合佇列鎖一直被持有。')
            time.sleep(0.2)


class ReplayFailed(Refused):
    """A Resolution 重現： line did not exit 0 when replayed in the isolated tree."""


def replay_in_isolated_tree(commands: list[tuple[str, list[str]]]) -> list[tuple[str, int]]:
    """Run every argv with cwd = a temporary detached worktree of master; always remove that tree (never --force)."""
    parent = REPO / '.worktrees'
    parent.mkdir(exist_ok=True)
    tree = Path(tempfile.mkdtemp(prefix='close-replay-', dir=parent))
    try:
        git('worktree', 'add', '-q', '--detach', str(tree), 'master')
    except Refused:
        tree.rmdir()
        raise
    made: list[Path] = []
    results: list[tuple[str, int]] = []
    failure: Refused | None = None
    try:
        config = _tools_dir / 'lib/protocol_config.py'
        links = subprocess.run(['python3', '-S', str(config), 'get', 'worktree_links'],
                               capture_output=True, text=True, env={**os.environ, 'PROTOCOL_REPO_ROOT': str(REPO)}
                               ).stdout.strip() if config.is_file() else ''
        for rel in [line.split('\t')[0] for line in links.splitlines()] if links else ['.venv']:
            source, dest = REPO / rel, tree / rel
            if source.exists() and not dest.exists() and not dest.is_symlink():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(source)
                made.append(dest)
        mount = REPO / '.protocol'
        if mount.is_symlink() and mount.exists() and not (tree / '.protocol').exists() \
                and not (tree / '.protocol').is_symlink() and not git('ls-files', '.protocol'):
            (tree / '.protocol').symlink_to(mount.resolve())
            made.append(tree / '.protocol')
        if (REPO / '.env').is_file() and not (tree / '.env').exists():
            shutil.copyfile(REPO / '.env', tree / '.env')
            made.append(tree / '.env')
        for command, argv in commands:
            try:
                done = subprocess.run(argv, cwd=tree, capture_output=True, text=True,
                                      timeout=float(os.environ.get('CLOSE_REPLAY_TIMEOUT', '1800')))
                code, output = done.returncode, done.stdout + done.stderr
            except subprocess.TimeoutExpired as error:
                code, output = 124, f'replay timed out after {error.timeout}s'
            except OSError as error:
                code, output = 127, str(error)
            if code != 0:
                tail = '\n'.join(output.strip().splitlines()[-20:])
                failure = ReplayFailed(f'重跑重現指令失敗（exit={code}）：{command}\n{tail}')
                break
            results.append((command, code))
    finally:
        for path in made:
            path.unlink(missing_ok=True)
        removed = run(['git', 'worktree', 'remove', str(tree)])
        if removed.returncode:
            raise Refused(f'臨時樹 {tree} 無法移除：{removed.stderr.strip()}'
                          + (f'\n（重跑結果：{failure}）' if failure else ''))
    if failure:
        raise failure
    return results


def close_reproduced(spec: str, close_only: bool = False) -> None:
    ticket = (REPO / spec).resolve()
    if not ticket.is_relative_to(REPO / '.scratch') or not ticket.is_file():
        raise Refused('票檔必須存在於主樹的 .scratch/。')
    original = ticket.read_bytes()
    source, commands = evidence_commands(original.decode('utf-8'))
    if close_only:
        lock = take_queue_lock()  # noqa: F841 -- held until exit
        original = ticket.read_bytes()
        source, commands = evidence_commands(original.decode('utf-8'))
    require_clean_master()
    require_verified(spec)
    if source == 'Resolution':
        import ticket_level
        text = original.decode('utf-8')
        level = (ticket_header.field('\n'.join(ticket_header.block(text)[3:]), 'Level') or '').strip()
        estimated = ticket_level.estimate(ticket, REPO).level
        if review_policy.review_required(level, touches.declared(REPO, spec), estimated):
            raise Refused(f'這張票需要審票棒：Level={level or "(未填)"}、估算={estimated} 不都是 L1，或 Touches 含例外清單路徑（見 review_policy.py）。')
        replayed = replay_in_isolated_tree(commands)
        evidence = [f'{c} → exit={code}' for c, code in replayed]
        summary = f'關票端在隔離樹重跑 {len(replayed)} 發，皆突變被殺：\n'
        subject = 'resolution mutation evidence replayed in isolated tree'
    elif not commands:
        evidence = []
        summary = '票頭 Mutation: none，最後一個 Review 宣告重現不適用（理由見該段），關票不跑突變。\n'
        subject = 'review declared mutation not applicable under Mutation: none'
    else:
        evidence = [c + ' → 未重跑（審票棒已貼紅綠輸出）' for c, _ in commands]
        summary = (f'審票棒貼了 {len(commands)} 行重現：與紅綠輸出，關票不重跑'
                   '（只檢查有貼，突變由審票棒自己重跑）：\n')
        subject = 'review mutation evidence checked, not replayed'

    files = [ticket, REPO / '.scratch/QUEUE.md', REPO / '.scratch/QUEUE-archive.md']
    originals = {path: path.read_bytes() if path.exists() else None for path in files}

    def restore_files() -> None:
        for path, content in originals.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)

    note = (f'\n\n## 關票（{date.today().isoformat()}，close_reproduced.py）\n\n'
            + summary + '\n'.join(evidence) + '\n')
    ticket.write_bytes(original + note.encode('utf-8'))
    try:
        result = run(['./.protocol/tools/close_ticket.sh', str(ticket)])
    except OSError:
        restore_files()
        raise
    print(result.stdout, end='')
    print(result.stderr, end='', file=sys.stderr)
    if result.returncode != 0:
        restore_files()
        if result.returncode == 6:
            try:
                payload = json.loads(result.stderr.rstrip().splitlines()[-1])
                name = payload.get('shared_blocker') if isinstance(payload, dict) else None
            except (ValueError, IndexError):
                name = None
            if not isinstance(name, str):
                name = None
            raise SharedBlocker('close_ticket.sh 共用阻塞，已還原關票前的檔案。', name)
        raise Refused('close_ticket.sh 失敗，已還原關票前的檔案。')

    git('add', '--', *(str(path.relative_to(REPO)) for path in files))
    number = ticket.name.split('-', 1)[0]
    message = f'docs(issues/{number}): close it -- {subject}\n'
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8') as body:
        body.write(message)
        body.flush()
        git('commit', '-F', body.name, '--only', '--',
            *(str(path.relative_to(REPO)) for path in files))


def check_commands(spec: str, require_review: bool = False) -> None:
    evidence_commands(git('show', f'master:{spec}') + '\n', require_review=require_review)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ticket')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true',
                      help='only parse the 重現： lines of master:<ticket>')
    parser.add_argument('--require-review', action='store_true',
                        help='with --check, require a ## Review section instead of falling back to ## Resolution')
    mode.add_argument('--preflight', action='store_true',
                      help='only check master cleanliness and verified status')
    mode.add_argument('--replay-only', action='store_true',
                      help='check the 重現： lines inside --tree only (no mutation is run); never touch the main tree')
    parser.add_argument('--tree', help='worktree for --replay-only')
    mode.add_argument('--close-only', action='store_true',
                      help='skip the replay; close and commit under the integration queue lock')
    args = parser.parse_args()
    if args.replay_only and not args.tree:
        parser.error('--replay-only 需要 --tree')
    if args.require_review and not args.check:
        parser.error('--require-review 只能和 --check 一起用')
    try:
        if args.check:
            check_commands(args.ticket, require_review=args.require_review)
        elif args.preflight:
            require_clean_master()
            require_verified(args.ticket)
        elif args.replay_only:
            replay_only(args.ticket, args.tree)
        else:
            close_reproduced(args.ticket, close_only=args.close_only)
    except SharedBlocker as error:
        print(f'拒絕：{error}', file=sys.stderr)
        if error.name is not None:
            print(json.dumps({"shared_blocker": error.name}, ensure_ascii=False), file=sys.stderr)
        return 6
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
