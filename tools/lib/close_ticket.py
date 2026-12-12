#!/usr/bin/env python3
#: role: lib
"""Close one ticket: the three files that have to agree, done once."""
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
import re
import subprocess
import tempfile
from collections.abc import Iterable
from contextvars import ContextVar
from typing import NamedTuple
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_queue import CLOSED, ROW, ticket_status  # noqa: E402
from ticket_header import STAGE_CLOSED, block, set_header  # noqa: E402
from unmerged_work import (  # noqa: E402
    commits_for_ticket,
    format_report,
    newest_per_branch,
    unattributed_commits,
    unmerged_non_document_commits,
)

from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()

INDEX_ROW = re.compile(r'^\| `[^`]+` \| [^|]* \| [^|]* \| .+ \|$')

TABLE_HEADER = '| 票 | 結案日 | commit | 一句話（該票自己的標題） |'
TABLE_SEPARATOR = '|---|---|---|---|'

TITLE_MAX = 60

CLOSING_STATE = 'needs-close'


class Refused(Exception):
    """A stated assumption is wrong, so stop and say which one."""


def resolve_ticket(spec: str, repo: Path = REPO) -> Path:
    """`<feature>/<NN>` or a path to the file. Ambiguity is refused, not guessed."""
    direct = Path(spec)
    for candidate in (direct, repo / spec):
        if candidate.suffix == '.md' and candidate.is_file():
            return candidate.resolve()

    if '/' not in spec:
        raise Refused(f'{spec!r} is neither a ticket path nor <feature>/<NN>')
    feature, _, number = spec.rpartition('/')
    number = number.strip()
    if not number.isdigit():
        raise Refused(f'{spec!r} is neither a ticket path nor <feature>/<NN>')

    issues = repo / '.scratch' / feature / 'issues'
    wanted = {number, number.lstrip('0') or '0', number.zfill(2)}
    matches = sorted(p for p in issues.glob('*.md')
                     if p.name.split('-', 1)[0] in wanted)
    if not matches:
        raise Refused(f'no ticket matches {spec!r} under {issues}')
    if len(matches) > 1:
        listed = '\n'.join(f'  {p.name}' for p in matches)
        raise Refused(f'{spec!r} matches more than one ticket:\n{listed}')
    return matches[0].resolve()


def ticket_title(ticket: Path) -> str:
    """The ticket's own H1, which is the archive row's sentence."""
    for line in ticket.read_text(encoding='utf-8').splitlines():
        if line.startswith('# '):
            title = line[2:].strip().replace('|', r'\|')
            if len(title) > TITLE_MAX:
                title = title[:TITLE_MAX - 1] + '…'
            return title
    raise Refused(f'{ticket} has no `# ` title, so there is no sentence to index')


def format_commits(commit: str | None) -> str:
    """`a+b` in, `` `a`+`b` `` out. Empty means the em dash, which is legal."""
    if not commit:
        return '—'
    parts = [p.strip() for p in commit.split('+') if p.strip()]
    if not parts:
        return '—'
    return '+'.join(f'`{p}`' for p in parts)


def queue_rows(text: str) -> list[tuple[int, str]]:
    """`(line index, ticket path)` for every numbered row, in file order."""
    rows = []
    for index, line in enumerate(text.splitlines()):
        match = ROW.match(line)
        if match:
            rows.append((index, match.group('path')))
    return rows


def rewrite_queue(text: str, drop: str) -> str:
    """Remove `drop`'s row and renumber the survivors from 1."""
    lines = text.splitlines(keepends=True)
    rows = queue_rows(text)
    targets = [index for index, path in rows if path == drop]
    if not targets:
        return text
    for index in reversed(targets):
        del lines[index]

    survivors = queue_rows(''.join(lines))
    for position, (index, _) in enumerate(survivors, start=1):
        lines[index] = re.sub(r'^\|\s*\*\*[^*]+\*\*\s*\|',
                              f'| **{position}** |', lines[index], count=1)
    return ''.join(lines)


def append_archive_row(text: str, row: str) -> str:
    """Put the row at the end of the last table, not at the end of the file."""
    lines = text.splitlines()
    last = max((i for i, line in enumerate(lines) if INDEX_ROW.match(line)),
               default=None)
    if last is None:
        last = max((i + 1 for i in range(len(lines) - 1)
                    if lines[i] == TABLE_HEADER and lines[i + 1] == TABLE_SEPARATOR),
                   default=None)
    if last is None:
        raise Refused('.scratch/QUEUE-archive.md has no index row to append after')
    lines.insert(last + 1, row)
    return '\n'.join(lines) + '\n'


CLOSE_NOTES_HEADING = '## 關票'


def append_close_notes(lines: list[str], notes: list[str]) -> list[str]:
    """Add `notes` at the end of the ticket's `## 關票` section, creating one
    at the end of the file if it does not exist yet."""
    if CLOSE_NOTES_HEADING in lines:
        start = lines.index(CLOSE_NOTES_HEADING)
        end = len(lines)
        for index in range(start + 1, len(lines)):
            if lines[index].startswith('## '):
                end = index
                break
        return lines[:end] + notes + lines[end:]

    tail = lines[:]
    while tail and tail[-1] == '':
        tail.pop()
    return tail + ['', CLOSE_NOTES_HEADING, ''] + notes


class ClosePlan(NamedTuple):
    writes: tuple[tuple[Path, str], ...]
    result: dict


def header_branch_dropped(text: str) -> dict[str, str]:
    """Read per-branch adjudications only from the ticket header."""
    result: dict[str, str] = {}
    for line in block(text):
        if not line.startswith('Close-Branch-Dropped:'):
            continue
        value = line.partition(':')[2].strip()
        try:
            branch, reason = _branch_dropped_entry(value)
        except argparse.ArgumentTypeError as error:
            raise Refused(f'Close-Branch-Dropped: {error}') from error
        if branch in result:
            raise Refused(f'Duplicate Close-Branch-Dropped branch: {branch}')
        result[branch] = reason
    return result


def plan(spec: str, *, commit: str | None = None, wontfix: bool = False,
          repo: Path = REPO, today: str | None = None,
          branch_dropped: dict[str, str] | None = None) -> ClosePlan:
    """Compute all three edits and refusals without writing any files."""
    ticket = resolve_ticket(spec, repo)
    queue_path = repo / '.scratch' / 'QUEUE.md'
    archive_path = repo / '.scratch' / 'QUEUE-archive.md'

    status = ticket_status(ticket)

    leg_stage = os.environ.get('CLAUDE_PUSH_STAGE') or '（沒有 CLAUDE_PUSH_STAGE）'
    if os.environ.get('CLAUDE_PUSH_TICKET') and os.environ.get('CLAUDE_PUSH_STAGE') != 'close':
        raise Refused(
            f'{ticket.name} is `{status}` -- that is already correct, leave it there.\n'
            f'Only a `close` leg may close a ticket, and you are a `{leg_stage}` leg. '
            'A leg that did the work cannot also declare it done -- that is what '
            'the `close` stage exists for. Route the ticket instead: review '
            'passed -> `needs-close`, still undecided -> `needs-triage`.'
        )

    if status in CLOSED:
        raise Refused(
            f'{ticket.name} is already `{status}`.\n'
            'Closing it again would append a second archive row for one ticket, '
            'and the archive has no way to notice.'
        )
    if status != CLOSING_STATE:
        raise Refused(
            f'{ticket.name} is `{status}`, not `{CLOSING_STATE}`.\n'
            'Closing is what the decider does on receiving `needs-close`; before '
            'that the ticket is still somebody\'s work and this tool would be '
            'taking it off them.'
        )
    adjudicated = header_branch_dropped(ticket.read_text(encoding='utf-8'))
    for branch, reason in (branch_dropped or {}).items():
        if branch in adjudicated and adjudicated[branch] != reason:
            raise Refused(f'Conflicting branch-dropped reason for {branch}')
        adjudicated[branch] = reason
    branch_dropped = adjudicated
    scanned = unmerged_non_document_commits(repo)
    ticket_relative_posix = ticket.relative_to(repo).as_posix()
    own_branches = newest_per_branch(commits_for_ticket(scanned, ticket_relative_posix))
    unattributed = newest_per_branch(unattributed_commits(scanned))

    missing = [c for c in own_branches if c.branch not in branch_dropped]
    if missing:
        missing_names = ', '.join(c.branch for c in missing)
        raise Refused(
            f'{ticket.name} has a leg branch nobody merged into master:\n'
            f'{format_report(missing)}\n'
            'Closing would hide progress nobody merged. Pass one '
            '--branch-dropped <branch>=<reason> for each branch above '
            f'(still missing: {missing_names}); otherwise merge them first.'
        )
    if not queue_path.is_file():
        raise Refused(f'{queue_path} does not exist')
    if not archive_path.is_file():
        raise Refused(f'{archive_path} does not exist')

    relative = str(ticket.relative_to(repo / '.scratch'))
    day = today or date.today().isoformat()
    row = f'| `{relative}` | {day} | {format_commits(commit)} | {ticket_title(ticket)} |'
    if not INDEX_ROW.match(row):
        raise Refused(f'generated row does not match INDEX_ROW, refusing to write:\n{row}')

    old_queue = queue_path.read_text(encoding='utf-8')
    queue_row_removed = any(path == relative for _, path in queue_rows(old_queue))
    new_queue = rewrite_queue(old_queue, relative)
    new_archive = append_archive_row(archive_path.read_text(encoding='utf-8'), row)

    ticket_lines = set_header(
        ticket.read_text(encoding='utf-8'),
        status='wontfix' if wontfix else 'resolved', stage=STAGE_CLOSED,
    ).split('\n')

    drop_notes = [f'- `{c.branch}` 未併回：{branch_dropped[c.branch]}'
                  for c in own_branches if c.branch in branch_dropped]
    if drop_notes:
        ticket_lines = append_close_notes(ticket_lines, drop_notes)

    writes = ((ticket, '\n'.join(ticket_lines)),
              (queue_path, new_queue), (archive_path, new_archive))
    return ClosePlan(writes, {
        'ticket': str(ticket.relative_to(repo)),
        'status': ticket_lines[0].split(':', 1)[1].strip(),
        'row': row,
        'queue_rows_left': len(queue_rows(new_queue)),
        'queue_row_removed': queue_row_removed,
        'unattributed': unattributed,
    })


_APPLY_ORIGINALS: ContextVar[dict[Path, bytes] | None] = ContextVar(
    '_APPLY_ORIGINALS', default=None
)


def _restore_originals(
    originals: dict[Path, bytes],
    paths: Iterable[Path] | None = None,
) -> list[tuple[Path, OSError]]:
    errors: list[tuple[Path, OSError]] = []
    for path in (originals if paths is None else paths):
        try:
            path.write_bytes(originals[path])
        except OSError as rollback_error:
            errors.append((path, rollback_error))
    return errors


def apply(planned: ClosePlan) -> dict:
    """Stage every payload before replacing files; restore originals on failure."""
    originals = {path: path.read_bytes() for path, _ in planned.writes}
    staged: list[tuple[Path, Path]] = []
    replaced: list[Path] = []
    try:
        for path, text in planned.writes:
            with tempfile.NamedTemporaryFile(dir=path.parent, mode='w',
                                             encoding='utf-8', delete=False) as temp:
                staged.append((path, Path(temp.name)))
                temp.write(text)
            os.chmod(temp.name, path.stat().st_mode & 0o7777)
        for path, temporary in staged:
            os.replace(temporary, path)
            replaced.append(path)
    except BaseException as error:
        for path, rollback_error in _restore_originals(originals, replaced):
            error.add_note(f'Could not restore {path}: {rollback_error}')
        for _, temporary in staged:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as cleanup_error:
                error.add_note(f'Could not remove {temporary}: {cleanup_error}')
        raise
    captured = _APPLY_ORIGINALS.get()
    if captured is not None:
        captured.update(originals)
    return planned.result


def close(spec: str, *, commit: str | None = None, wontfix: bool = False,
          repo: Path = REPO, today: str | None = None,
          branch_dropped: dict[str, str] | None = None) -> dict:
    """Plan the three edits, then apply them with rollback on failure."""
    return apply(plan(spec, commit=commit, wontfix=wontfix, repo=repo,
                      today=today, branch_dropped=branch_dropped))


ARCHIVE_GUARD = Path('tests') / 'test_queue_archive_stays_an_index.py'
SHARED_BLOCKERS = {'archive-guard': ['-m', 'pytest', '-q', str(ARCHIVE_GUARD)]}


def run_checks(repo: Path = REPO, ticket: str | None = None,
               shared_failures: list[str] | None = None) -> int:
    """The two things that would have caught a bad close, run now instead of later."""
    python = repo / '.venv' / 'bin' / 'python'
    python = str(python) if python.exists() else sys.executable
    failures = 0
    checks: list[tuple[str, list[str]]] = [
        ('check_queue.py', [python, str(core_root() / 'tools' / 'check_queue.py'),
                            *(['--ticket', ticket] if ticket else [])]),
    ]
    archive_guard = repo / ARCHIVE_GUARD
    if archive_guard.is_file():
        checks.extend((name, [python, *command]) for name, command in SHARED_BLOCKERS.items())
    else:
        print(f'   archive guard: skipped ({ARCHIVE_GUARD} is not shipped to this tree -- '
              'MANIFEST deliberately excludes tests/, see its own comment)')
    for label, argv in checks:
        result = subprocess.run(argv, cwd=repo, capture_output=True, text=True,
                                env={**os.environ, 'PROTOCOL_REPO_ROOT': str(repo)})
        if result.returncode != 0:
            if label in SHARED_BLOCKERS:
                failures = 6
                if shared_failures is not None:
                    shared_failures.append(label)
                print(f'共用阻塞：{label}', file=sys.stderr)
            elif failures != 6:
                failures = 1
            print(f'\n!! {label} exited {result.returncode} -- the close is not clean:',
                  file=sys.stderr)
            print((result.stdout + result.stderr).strip(), file=sys.stderr)
        else:
            print(f'   {label}: ok')
    return failures


def _branch_dropped_entry(value: str) -> tuple[str, str]:
    """`BRANCH=REASON` in, `(branch, reason)` out. Both sides required --
    an empty reason is the exact silence `--branch-dropped` exists to end."""
    branch, sep, reason = value.partition('=')
    if not sep or not branch.strip() or not reason.strip():
        raise argparse.ArgumentTypeError(
            f'--branch-dropped expects BRANCH=REASON, got {value!r}')
    return branch.strip(), reason.strip()


LEGACY_ALLOW_UNMERGED_BRANCH_MSG = (
    "`--allow-unmerged-branch` 在 2026-08-30 移除了（issues/188）。\n"
    "換成 `--branch-dropped <branch>=<reason>`——對每個要放行的未併回 branch 各給一個，\n"
    "理由會逐字寫進票的 `## 關票` 那一節，不再只印在終端機。\n"
)


def main(argv: list[str] | None = None) -> int:
    if '--allow-unmerged-branch' in list(argv if argv is not None else sys.argv[1:]):
        print(LEGACY_ALLOW_UNMERGED_BRANCH_MSG, file=sys.stderr)
        raise SystemExit(1)

    parser = argparse.ArgumentParser(
        prog='.protocol/tools/close_ticket.sh',
        description='Close one ticket: header, QUEUE.md row, archive index row.')
    parser.add_argument('ticket', help='<feature>/<NN>, or the path to the ticket')
    parser.add_argument('--commit', default=None,
                        help='implementing commit(s), `a` or `a+b`; omitted writes an em dash')
    parser.add_argument('--wontfix', action='store_true',
                        help='write `wontfix` instead of `resolved`')
    parser.add_argument('--branch-dropped', action='append', default=[],
                        type=_branch_dropped_entry, metavar='BRANCH=REASON',
                        help='close even though BRANCH (this ticket\'s own leg '
                             'branch) never merged into master -- one per '
                             'unmerged branch, REASON is written verbatim into '
                             'the ticket\'s `## 關票` section')
    args = parser.parse_args(argv)

    originals: dict[Path, bytes] = {}
    token = _APPLY_ORIGINALS.set(originals)
    try:
        result = close(args.ticket, commit=args.commit, wontfix=args.wontfix,
                       branch_dropped=dict(args.branch_dropped))
    except Refused as refusal:
        print(f'refused: {refusal}', file=sys.stderr)
        return 1
    finally:
        _APPLY_ORIGINALS.reset(token)

    print(f'{result["ticket"]}  ->  Status: {result["status"]}')
    if result['queue_row_removed']:
        print(f'QUEUE.md: row removed, {result["queue_rows_left"]} row(s) renumbered from 1')
    else:
        print('QUEUE.md: no row for this ticket '
              '(open tickets are listed by ./.protocol/tools/board.py)')
    print(f'QUEUE-archive.md: {result["row"]}')
    if result['unattributed']:
        print()
        print('無主 branch（branch_slug 解析不出票號，算給每一張票，會擋這次關票）：')
        for commit in result['unattributed']:
            print(f'  [{commit.branch}] {commit.sha}')
    print()
    shared_failures: list[str] = []
    failures = run_checks(ticket=result['ticket'], shared_failures=shared_failures)
    if failures:
        restore_errors = _restore_originals(originals)
        for path, rollback_error in restore_errors:
            print(f'!! Could not restore {path}: {rollback_error}', file=sys.stderr)
        print('checks failed -- restored original files', file=sys.stderr)
    else:
        print()
        print('Not committed and not staged on purpose: write the `## 關票` section into')
        print('the ticket first -- it belongs in this commit. Then:')
        print(f'  git add {result["ticket"]} .scratch/QUEUE.md .scratch/QUEUE-archive.md')
    if failures == 6:
        print(json.dumps({"shared_blocker": shared_failures[0]}, ensure_ascii=False), file=sys.stderr)
    return failures


if __name__ == '__main__':
    raise SystemExit(main())
