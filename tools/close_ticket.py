#!/usr/bin/env python3
#: role: lib
"""Close one ticket: the three files that have to agree, done once.

`session-workflow/issues/71`. Closing a ticket is a `Status:` line, a row removed
from `QUEUE.md` with the survivors renumbered, and an index row appended to
`QUEUE-archive.md`. The decider closed four tickets on 2026-08-11 and wrote that
python out by hand four times. `check_queue.py` catches a mismatch, but it catches
it afterwards, and `QUEUE.md` drifting from the ticket headers happened three
times in one day -- the third time the user found it.

Deliberately does not commit and does not `git add`. The person closing the ticket
still has to write the `## 關票` section into the ticket body, and that section
belongs in the same commit as these three files; a tool that committed would split
it in two. It prints the `git add` line instead.

Parsing comes from `check_queue.py` -- `ticket_status`, `CLOSED`, `ROW` -- for the
reason `issues/68` gives for `board.py`: a second parser is a second truth, and
this repo has already paid for one of those (`issues/46`).

    usage: tools/close_ticket.sh <feature>/<NN> [--commit SHA[+SHA...]] [--wontfix]
           tools/close_ticket.sh <path to ticket>.md [...]

`session-workflow/issues/153`: closing also refuses a ticket whose leg left an
unmerged branch behind (`issues/146` made that branch findable by deriving its
name from the ticket) -- closing would otherwise be the one place that makes
progress nobody merged look, from every file this protocol reads, exactly like
progress that never existed.

`session-workflow/issues/188`: the override used to be a bare
`--allow-unmerged-branch` flag -- pressing it recorded nothing, so the one
person who still knew *why* a branch was being left behind never wrote it
down anywhere a later reader could find. `--branch-dropped <branch>=<reason>`
replaces it: one required per unmerged branch this ticket's own leg left
behind, and the reason is copied verbatim into the ticket's own `## 關票`
section, not just printed to a terminal nobody kept.

A branch whose name does not parse back to any ticket at all
(`unmerged_work.branch_slug` returns `None`) is not this ticket's problem
(`issues/168`〈Decision 二〉③) -- it is named in the output and never blocks
the close.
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
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_queue import CLOSED, ROW, ticket_status  # noqa: E402
from session_role import STAGE_CLOSED  # noqa: E402
from unmerged_work import (  # noqa: E402
    commits_for_ticket,
    format_report,
    newest_per_branch,
    unattributed_commits,
    unmerged_non_document_commits,
)

from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()

#: The shape `tests/test_queue_archive_stays_an_index.py` enforces (`issues/67`
#: ruling three). Restated here rather than imported, because a tool importing
#: from `tests/` is backwards -- and
#: `test_the_tool_and_the_guard_agree_on_the_row_shape` asserts the two strings
#: are identical, so this copy is checked rather than believed. If a generated row
#: ever fails to match, the fix is the generator, never this pattern.
INDEX_ROW = re.compile(r'^\| `[^`]+` \| [^|]* \| [^|]* \| .+ \|$')

#: Exact empty-table anchors, also checked against the archive guard.
TABLE_HEADER = '| 票 | 結案日 | commit | 一句話（該票自己的標題） |'
TABLE_SEPARATOR = '|---|---|---|---|'

#: Same ceiling the `issues/67` rewrite used, so hand-written history and
#: generated rows read alike.
TITLE_MAX = 60

CLOSING_STATE = 'needs-close'


class Refused(Exception):
    """A stated assumption is wrong, so stop and say which one.

    No `--force`, for every check but one. Most conditions that raise this mean
    somebody's assumption about the tree is false, and `kill_guard.py`'s
    docstring already settled the repo's position on bypass flags for those:
    the person who wants to skip the check is the person the check is for.

    **The one exception is named, not silent**: an unmerged leg branch
    (`session-workflow/issues/153`) is not always a mistake -- the ticket
    itself may say the branch is meant to be abandoned -- so `close()` takes
    `branch_dropped` rather than pretending every `Refused` here is the same
    shape. Surfacing that gap in this docstring is the point: widening a "no
    bypass" rule silently is exactly what `CLAUDE.md`'s〈不一致要說出來〉asks
    not to do. `session-workflow/issues/188` narrowed the override further:
    it is not a blanket bypass, it is one named reason per branch.
    """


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
    # Both spellings: tickets are `01-...` early on and `67-...` later, and the
    # decider types whichever the ticket is called.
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
    """The ticket's own H1, which is the archive row's sentence.

    Derived rather than hand-written on purpose (`issues/67` step 2): a reviewer
    re-derives every row by running this again, where 141 hand-written summaries
    could only be taken on trust.
    """
    for line in ticket.read_text(encoding='utf-8').splitlines():
        if line.startswith('# '):
            title = line[2:].strip().replace('|', r'\|')
            if len(title) > TITLE_MAX:
                title = title[:TITLE_MAX - 1] + '…'
            return title
    raise Refused(f'{ticket} has no `# ` title, so there is no sentence to index')


def format_commits(commit: str | None) -> str:
    """`a+b` in, `` `a`+`b` `` out. Empty means the em dash, which is legal.

    Never derived from git: `git log -- <ticket>` gives the commits that edited the
    ticket, not the ones that implemented it, and `issues/67` measured that 72 of
    141 archived rows never carried a SHA at all. An em dash is the truth about
    those; a guess would not be.
    """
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
    """Remove `drop`'s row and renumber the survivors from 1.

    The renumbering is the part that was done by hand four times, and it is also
    the part that goes wrong silently: a stale `| **3** |` still reads as an
    ordering, just the wrong one.
    """
    lines = text.splitlines(keepends=True)
    rows = queue_rows(text)
    targets = [index for index, path in rows if path == drop]
    if not targets:
        return text  # Rendered queues have no stored ticket rows (issues/296).
    for index in reversed(targets):
        del lines[index]

    survivors = queue_rows(''.join(lines))
    for position, (index, _) in enumerate(survivors, start=1):
        lines[index] = re.sub(r'^\|\s*\*\*[^*]+\*\*\s*\|',
                              f'| **{position}** |', lines[index], count=1)
    return ''.join(lines)


def append_archive_row(text: str, row: str) -> str:
    """Put the row at the end of the last table, not at the end of the file.

    End-of-file is the same place today, but it stops being the same place the
    moment somebody adds a closing prose section -- and a row stranded below the
    last table still matches `INDEX_ROW`, so nothing would say so.
    """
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
    at the end of the file if it does not exist yet.

    Operates on the same `str.split('\\n')` line list `close()` already
    builds for the header edits, so the header rewrite and this one land in
    a single `'\\n'.join(...)` -- no second read/write round trip.
    """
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


def close(spec: str, *, commit: str | None = None, wontfix: bool = False,
          repo: Path = REPO, today: str | None = None,
          branch_dropped: dict[str, str] | None = None) -> dict:
    """Do the three edits, or raise `Refused` having written nothing."""
    ticket = resolve_ticket(spec, repo)
    queue_path = repo / '.scratch' / 'QUEUE.md'
    archive_path = repo / '.scratch' / 'QUEUE-archive.md'

    status = ticket_status(ticket)

    leg_stage = os.environ.get('CLAUDE_PUSH_STAGE') or '（沒有 CLAUDE_PUSH_STAGE）'
    if os.environ.get('CLAUDE_PUSH_TICKET') and os.environ.get('CLAUDE_PUSH_STAGE') != 'close':
        # `session-workflow/issues/113`: a PUSH leg routed its review to
        # `needs-close` (its real, correct exit) and then called this tool on
        # itself, because nothing here asked who was calling. `CLAUDE_PUSH_TICKET`
        # is the same env var `push_stop_gate.sh` already reads to know "I am a
        # PUSH leg" -- it is set for the whole life of the leg's process tree, not
        # just at routing time, so it is still there for this call too.
        #
        # `session-workflow/issues/170` made `close` a real PUSH stage whose
        # entire job is to independently re-verify and then run exactly this
        # tool -- so the blanket refusal above would make that stage unable to
        # ever do the thing it was dispatched to do. `CLAUDE_PUSH_STAGE` is the
        # same env var `push_one.sh` already exports for its own gate
        # (`push_stop_gate.sh`'s Actor/BASE check); reusing it here rather than
        # inventing a second signal keeps `implement`/`review` refused exactly
        # as before -- only `close` is exempt.
        # `issues/170`〈Decision 三〉乙: the message names the stage, not the
        # role. "Closing is not a PUSH leg's job" stopped being true when
        # `close` became one, and a `review` leg could disprove both stated
        # causes -- it is a PUSH leg, and PUSH legs *can* close -- and conclude
        # the refusal was not about it. That is `issues/113`'s failure shape
        # arriving from the other side. Same principle `push_stop_gate.sh`
        # applies to its own two mechanisms (`issues/177`): two different
        # reasons need two different messages.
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
    # `session-workflow/issues/153`: a killed leg's branch is findable now
    # that its name is derived from the ticket (`issues/146`), so closing can
    # check for one instead of leaving it for nobody to notice. Scanned once
    # (`commits_for_ticket`'s own docstring gives the reason) and split two
    # ways: this ticket's own unmerged branches (which can block), and every
    # branch nobody could attribute to any ticket at all (which never can --
    # `session-workflow/issues/188` Decision 二).
    branch_dropped = branch_dropped or {}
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
        # Defence in depth: the guard in tests/ would catch this on the next
        # `make verify`, but by then the file is already written.
        raise Refused(f'generated row does not match INDEX_ROW, refusing to write:\n{row}')

    old_queue = queue_path.read_text(encoding='utf-8')
    queue_row_removed = any(path == relative for _, path in queue_rows(old_queue))
    new_queue = rewrite_queue(old_queue, relative)
    new_archive = append_archive_row(archive_path.read_text(encoding='utf-8'), row)

    ticket_lines = ticket.read_text(encoding='utf-8').split('\n')
    ticket_lines[0] = 'Status: wontfix' if wontfix else 'Status: resolved'
    # `Owner:` (line 2) is left alone on purpose: on a closed ticket it records who
    # did the work, and check_queue.py skips closed tickets, so it is audit trail.
    #
    # `Stage:` has to move with `Status:` -- `push-lifecycle/issues/02` made
    # check_queue.py compare the two, so closing without this leaves the checker
    # red and the tool's own `run_checks()` would report it. Rewritten in place
    # when present rather than inserted, because the migration put it on line 3
    # and its position is not this tool's business.
    for index, line in enumerate(ticket_lines):
        if not line.strip():
            break
        if line.split(':', 1)[0].strip().lower() == 'stage':
            ticket_lines[index] = f'Stage: {STAGE_CLOSED}'
            break
    else:
        raise Refused(
            f'{ticket.name} has no `Stage:` line, so closing it would leave '
            '`Status:` and `Stage:` disagreeing and check_queue.py red '
            '(push-lifecycle/issues/02).'
        )

    # `session-workflow/issues/188` Decision 三: the reason for dropping a
    # branch has to land in the ticket itself, not only in this call's return
    # value -- a terminal nobody kept is exactly how the last override
    # (`--allow-unmerged-branch`) lost its reasons. Only for branches this
    # ticket actually owns and that were actually named in `branch_dropped`;
    # an unrelated extra key in the dict writes nothing.
    drop_notes = [f'- `{c.branch}` 未併回：{branch_dropped[c.branch]}'
                  for c in own_branches if c.branch in branch_dropped]
    if drop_notes:
        ticket_lines = append_close_notes(ticket_lines, drop_notes)

    ticket.write_text('\n'.join(ticket_lines), encoding='utf-8')
    queue_path.write_text(new_queue, encoding='utf-8')
    archive_path.write_text(new_archive, encoding='utf-8')

    return {
        'ticket': str(ticket.relative_to(repo)),
        'status': ticket_lines[0].split(':', 1)[1].strip(),
        'row': row,
        'queue_rows_left': len(queue_rows(new_queue)),
        'queue_row_removed': queue_row_removed,
        'unattributed': unattributed,
    }


#: `MANIFEST` deliberately never ships `tests/` (its own comment: "協定的測試測的是
#: 協定... 那幾條是消費者自己的、不隨投放來"). `run_checks()` used to build this
#: path as one literal, hardcoded straight into the argv list below, and run it
#: unconditionally -- so every consumer's `close_ticket.sh` printed "the close is
#: not clean" and exited 1 on a close that was actually clean
#: (`session-workflow/issues/139`). Built from `Path` parts and checked with
#: `.is_file()` below instead, so absence is a skip, not a crash.
ARCHIVE_GUARD = Path('tests') / 'test_queue_archive_stays_an_index.py'


def run_checks(repo: Path = REPO, ticket: str | None = None) -> int:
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
        checks.append(('archive guard', [python, '-m', 'pytest', '-q', str(archive_guard)]))
    else:
        print(f'   archive guard: skipped ({ARCHIVE_GUARD} is not shipped to this tree -- '
              'MANIFEST deliberately excludes tests/, see its own comment)')
    for label, argv in checks:
        result = subprocess.run(argv, cwd=repo, capture_output=True, text=True,
                                env={**os.environ, 'PROTOCOL_REPO_ROOT': str(repo)})
        if result.returncode != 0:
            failures += 1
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
    # `session-workflow/issues/200`: without this, an unrecognised flag falls
    # straight into argparse's generic "unrecognized arguments" error, which
    # says nothing about what replaced it. Checked before the parser is built
    # so the old spelling never reaches argparse's own error path.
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

    try:
        result = close(args.ticket, commit=args.commit, wontfix=args.wontfix,
                       branch_dropped=dict(args.branch_dropped))
    except Refused as refusal:
        print(f'refused: {refusal}', file=sys.stderr)
        return 1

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
    failures = run_checks(ticket=result['ticket'])
    print()
    print('Not committed and not staged on purpose: write the `## 關票` section into')
    print('the ticket first -- it belongs in this commit. Then:')
    print(f'  git add {result["ticket"]} .scratch/QUEUE.md .scratch/QUEUE-archive.md')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
