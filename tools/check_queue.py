#!/usr/bin/env python3
#: usage: .venv/bin/python .protocol/tools/check_queue.py [--fix]
#: role: cli, lib
"""Validate ticket headers and handoff evidence.

Ticket headers are the source of truth. The open-ticket list is rendered by
board.py, so legacy QUEUE.md rows are neither compared nor rewritten (issues/296).
--fix remains accepted as a read-only check; --rows-only keeps skipping the
unmerged-work check during integration. Exit 0 when valid, 1 otherwise.
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ticket_header  # noqa: E402

from premise_gate import has_premise  # noqa: E402
from rule_hit import record  # noqa: E402
from session_role import OWNER_VALUES, STAGES, STATUS_TO_STAGE  # noqa: E402
from touches import declared as declared_touches  # noqa: E402
from unmerged_work import (  # noqa: E402
    commits_for_ticket, format_report, unattributed_commits,
    unmerged_non_document_commits,
)

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()
QUEUE = REPO / '.scratch' / 'QUEUE.md'
ISSUES = sorted((REPO / '.scratch').glob('*/issues/*.md'))

CLOSED = {'resolved', 'wontfix'}
#: Legacy row shape still used by close_ticket to shrink consumer tables.
ROW = re.compile(r'^\|\s*\*\*(?P<num>[^*]+)\*\*\s*\|\s*`(?P<path>[^`]+)`')


def _header_field(path: Path, key: str) -> str | None:
    """A `Key: value` from the header block, or None.

    The header block is the leading run of `Key: value` lines. `Status:` and
    `Owner:` keep their hard line-1/line-2 rule (the mechanism reads them by
    position, and `issues/11` is what happens when that slips), but `Stage:` and
    `Actor:` are looked up by name -- `Actor:` is append-only, so a positional
    rule for what comes after it could not survive its own growth.
    """
    try:
        text = path.read_text()
    except OSError:
        return None
    # Preserve the caller's case-insensitive keys and malformed-header boundary.
    valid = []
    for line in ticket_header.block(text):
        head, sep, value = line.partition(':')
        if not sep or ' ' in head.strip():
            break
        valid.append(head.strip().lower() + ':' + value)
    value = ticket_header.field('\n'.join(valid), key.lower())
    return value.lower() if value is not None else None


def ticket_stage(path: Path) -> str | None:
    """The `Stage:` value, or None when the header has no such line."""
    return _header_field(path, 'Stage')


def ticket_actors(path: Path) -> list[str]:
    """Every `Actor:` line, oldest first. Append-only, so there may be several."""
    try:
        lines = path.read_text().split('\n')
    except OSError:
        return []
    actors = []
    for line in lines:
        if not line.strip():
            break
        head, sep, value = line.partition(':')
        if not sep or ' ' in head.strip():
            break
        if head.strip().lower() == 'actor' and value.strip():
            actors.append(value.strip())
    return actors


def ticket_header_text(text: str) -> tuple[str | None, str | None]:
    """Status and Owner from their required first and second lines."""
    return ticket_header.status(text), ticket_header.owner(text)


def ticket_status(path: Path) -> str | None:
    """The `Status:` value from line 1, or None when the file has no header."""
    try:
        return ticket_header_text(path.read_text())[0]
    except OSError:
        return None


def ticket_owner(path: Path) -> str | None:
    """The `Owner:` value from line 2, or None when the file has no header."""
    try:
        return ticket_header_text(path.read_text())[1]
    except OSError:
        return None


#: `## ` headings, outside fenced code. A ticket body is full of shell and JSON,
#: and a fenced `## something` is a comment, not a section.
_HEADING = re.compile(r'^## +(\S.*)$', re.M)
_FENCE = re.compile(r'^```.*?^```', re.M | re.S)


def tickets_routed_as_review_but_ending_on_a_decision() -> list[str]:
    """`needs-review` tickets whose last section is a `## Decision`.

    `session-workflow/issues/51` refused this check three hours before
    `issues/55`, and the refusal was right at the time: `needs-review` carried
    two meanings -- "review this change" and "read this and close it" -- and the
    second one legitimately ends on the decider's `## Decision`, so the check
    would have gone red on every normally-closed ticket. That is written down in
    that ticket, together with what it would take to make it work:

        要有機械後盾就得先把那兩個意思拆成兩個 `Status:` 值，那是協定定義的變更

    `needs-close` is that change. With the second meaning routed elsewhere,
    `needs-review` says one thing, and a ticket sitting in it whose last word is
    a ruling is a ruling nobody was asked to implement.

    The real event: `issues/51` round two. The decider wrote a Decision asking
    for a rename, changed no code, and routed it `needs-review`. It was caught
    because the next implementer happened to grep first -- the old code was in
    zero log lines, `make verify` was green, and all four slots behaved
    correctly. Nothing but that grep separated it from being closed unread.

    **The question is "is there a round of work nobody reviewed", and it used to
    be "is the last section a ruling"** (`session-workflow/issues/78`). Those two
    come apart, and the second one was wrong twice over:

    * It went red on `issues/75`, whose routing was correct and argued: the last
      hand on the work was the *implementer's* (`Resolution 二`), and the ruling
      after it asked for nothing. `needs-review` is exactly right there, and
      neither branch of the old advice applied.
    * It was unstable. Appending any section -- one that changes nothing about the
      ticket's state -- flipped the answer, because the answer was about which
      heading came last. **A verdict an unrelated append can flip is not evidence
      when it is green either.** The reviewer measured that window: it lasts from
      the decider writing the ruling to the reviewer appending a Review, which is
      exactly when the reviewer runs this checker.

    So: the last `## Resolution` after the last `## Review` means a round of
    implementation is unreviewed, and `needs-review` is where it belongs. Anything
    else -- including a ticket with no `## Resolution` at all, which is
    `issues/51` round two -- still gets reported. Not a widening; a different
    question.
    """
    out: list[str] = []
    for path in ISSUES:
        if ticket_status(path) != 'needs-review':
            continue
        try:
            body = path.read_text()
        except OSError:
            continue
        if _has_an_unreviewed_round(body):
            continue
        headings = _HEADING.findall(_FENCE.sub('', body))
        if headings and headings[-1].strip().lower().startswith('decision'):
            out.append(str(path.relative_to(REPO / '.scratch')))
    return out


#: The two states that mean "somebody is being asked to read this".
#: `needs-close` is included because a review leg can now hand its record to
#: the decider; it is not exempt merely because the next reader closes tickets.
#:
#: `session-workflow/issues/60`. Deliberately not every non-`ready-for-agent`
#: state, and each exclusion is load-bearing:
#:
#: * `resolved` -- five of 139 closed tickets carry no section by either name,
#:   and one of them is the decider's own, complete, under headings it chose.
#:   Including it makes this check red on a clean tree from the day it lands,
#:   and a check that is red on history gets switched off (`two-clients/issues/08`
#:   spent a ticket on that lesson).
#: * `ready-for-agent` -- work in progress. Nobody has been handed anything.
#: * `needs-triage` -- routing a gap back mid-work is what the protocol asks
#:   for: 繼續做不受影響的部分，不要停等.
HANDOFF_STATES = frozenset({'needs-review', 'needs-close'})


def handoffs_with_unmerged_work(only: str | None = None) -> list[str]:
    """Find handoff tickets while a worktree still has unmerged code.

    Work in progress is intentionally allowed.  The invariant becomes
    required only when a ticket says its implementation was handed off or its
    review passed, because those are the lifecycle points at which the code
    must already be on master.

    `only` (repo-relative ticket path, `--ticket`): check just that ticket,
    whatever its status -- closing is exactly when its own work must be on
    master, and other tickets' unmerged branches are not its problem
    (`session-workflow/issues/391`).
    """
    if only is None and not any(ticket_status(path) in HANDOFF_STATES for path in ISSUES):
        return []
    commits = unmerged_non_document_commits(REPO)
    if not commits:
        return []
    unattributed = unattributed_commits(commits)
    out: list[str] = []
    for path in ISSUES:
        ticket = str(path.relative_to(REPO))
        if only is not None:
            if ticket != only:
                continue
        elif ticket_status(path) not in HANDOFF_STATES:
            continue
        relevant = commits_for_ticket(commits, ticket) + unattributed
        if relevant:
            out.append(f'{ticket}\n{format_report(relevant)}')
    return out

#: The only two names this check -- and the PUSH prompt template that tells a
#: session where to write its handoff evidence (`tools/push_one.sh`) -- ever
#: accept. Kept as one tuple rather than two hardcoded lists so a test can
#: assert the prompt and the gate agree (`issues/140`: the prompt never named
#: either heading, so a session guessed `## Implement（…）`, and the gate's own
#: message didn't say what to write instead).
_RECORD_HEADING_NAMES = ('Resolution', 'Review')

#: A heading, never the word. This rule gets quoted in prose inside tickets --
#: this one quotes it -- and matching the word would let a ticket that only
#: *mentions* a Resolution satisfy a check about having written one. Two to six
#: hashes because `### Review（…）` is how several closed tickets are already
#: written.
_RECORD_HEADING = re.compile(
    r'^#{2,6} +(' + '|'.join(_RECORD_HEADING_NAMES) + r')\b', re.M | re.I)
_ANY_HEADING = re.compile(r'^#{1,6} +', re.M)


def _has_an_unreviewed_round(body: str) -> bool:
    """Is the last hand on this ticket's work an implementer's?

    `session-workflow/issues/78`. Ordering, not counting: a ticket can hold three
    Resolutions and two Reviews and still be waiting for the third Review, so what
    matters is which of the two came last.

    Reuses `_RECORD_HEADING` rather than matching the words, for the reason written
    above it -- tickets *quote* these names in prose, this one included -- and
    strips fenced blocks first, because a `## something` inside a code block is a
    comment and `issues/78`'s own file contains several.

    No `## Resolution` at all is False, and that is the case the check exists for:
    `issues/51` round two was a ruling with no implementation behind it.
    """
    kinds = [m.group(1).lower() for m in _RECORD_HEADING.finditer(_FENCE.sub('', body))]
    if 'resolution' not in kinds:
        return False
    last_resolution = max(i for i, k in enumerate(kinds) if k == 'resolution')
    last_review = max((i for i, k in enumerate(kinds) if k == 'review'), default=-1)
    return last_resolution > last_review


def handoffs_with_no_record() -> list[str]:
    """Tickets handed to somebody with nothing written in them.

    `two-clients/issues/05` was implemented, merged and handed on with the
    header's two lines changed and no other edit: no measurement, no trade-off,
    no rejected candidate. Every mechanical check passed, because every one of
    them was about routing and this is about content.

    The rule books now say to write one, and that is not enough twice over:
    `AGENTS.md` is read at session start so a session already running holds the
    old copy, and CLAUDE.md says of rules that they are this repo's weakest form
    of enforcement.
    """
    out: list[str] = []
    for path in ISSUES:
        status = ticket_status(path)
        if status not in HANDOFF_STATES:
            continue
        try:
            body = path.read_text()
        except OSError:
            continue
        clean = _FENCE.sub('', body)
        records = list(_RECORD_HEADING.finditer(clean))
        if not records:
            out.append(str(path.relative_to(REPO / '.scratch')))
            continue
        if status != 'needs-close':
            continue

        # A needs-close ticket can be written by the decider without an Actor,
        # but once a PUSH run touched it, an older round's record must not count
        # as this run's handoff. The actor has to occur in a record's body, not
        # in its heading or in prose elsewhere in the ticket.
        actors = ticket_actors(path)
        if not actors:
            continue
        latest_actor = actors[-1]
        if not any(
            latest_actor in clean[record.end():(next_heading.start() if next_heading else len(clean))]
            for record in records
            for next_heading in [_ANY_HEADING.search(clean, record.end())]
        ):
            out.append(str(path.relative_to(REPO / '.scratch')))
    return out


def draft_tickets() -> list[str]:
    """Tickets still in `draft`, which reach nobody until somebody promotes them.

    `issues/39`. `new_issue.sh` creates every ticket as `draft` because the file
    has to exist for the number to be atomic, and `inotifywait` fires on
    creation -- so without it the decider is woken by a header and a title.

    A warning, never an exit code, for the reason `issues/28` already settled:
    "being written right now" and "forgotten" are indistinguishable on disk, and
    a gate that fires on the normal flow gets routed around until it catches
    nothing. A draft remains an open ticket: board.py lists it from its header,
    without requiring a QUEUE.md row. This check only warns that nobody has
    promoted it yet.
    """
    return [
        str(path.relative_to(REPO))
        for path in ISSUES
        if ticket_status(path) == 'draft'
    ]


def _ready_ticket_texts() -> list[tuple[Path, str]]:
    out = []
    for path in ISSUES:
        if ticket_status(path) != 'ready-for-agent':
            continue
        try:
            out.append((path, path.read_text(encoding='utf-8', errors='replace')))
        except OSError:
            pass
    return out


def _header_raw(text: str, key: str) -> str:
    for line in text.splitlines()[3:]:
        if not line.strip():
            break
        if line.startswith(key + ':'):
            return line[len(key) + 1:].strip()
    return ''


def unrecognised_priority_tickets() -> list[str]:
    """`issues/380`: `ready-for-agent` tickets whose `Priority:` the dispatcher
    cannot rank (it counts them as 中). Warning only."""
    out = []
    for path, text in _ready_ticket_texts():
        head = _header_raw(text, 'Priority').lstrip('*').lstrip().lower()
        if head and not head.startswith(('高', 'high', '中', 'med', '低', 'low')):
            out.append(str(path.relative_to(REPO)))
    return out


def dangling_after_tickets() -> list[tuple[str, str, str]]:
    """`issues/380`: `After:` naming a missing or `wontfix` ticket in the same
    feature -- it would never be dispatched. Warning only."""
    out = []
    for path, text in _ready_ticket_texts():
        for number in [n.strip() for n in _header_raw(text, 'After').split(',') if n.strip()]:
            other = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
            if other is None:
                out.append((str(path.relative_to(REPO)), number, '找不到'))
            elif ticket_status(other) == 'wontfix':
                out.append((str(path.relative_to(REPO)), number, 'wontfix'))
    return out


_PARKED_AFTER_STATUSES = frozenset({'ready-for-human', 'needs-info', 'draft'})


def after_cycle_tickets() -> list[list[str]]:
    """`issues/608`: `After:` cycles among open tickets in the same feature --
    `board_model.after_blocker()` would block every ticket in the cycle forever.
    Warning only."""
    graph: dict[str, list[str]] = {}
    for path in ISSUES:
        if ticket_status(path) in CLOSED:
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        rel = str(path.relative_to(REPO))
        targets: list[str] = []
        for number in [n.strip() for n in _header_raw(text, 'After').split(',') if n.strip()]:
            other = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
            if other is None or ticket_status(other) in CLOSED:
                continue
            target_rel = str(other.relative_to(REPO))
            if target_rel not in targets:
                targets.append(target_rel)
        graph[rel] = targets

    found: set[tuple[str, ...]] = set()
    for start in sorted(graph):
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack:
            node, chain = stack.pop()
            for nxt in graph.get(node, ()):
                if nxt == start:
                    found.add(tuple(chain))
                elif nxt > start and nxt not in chain:
                    stack.append((nxt, [*chain, nxt]))
    return [list(cycle) for cycle in sorted(found)]


def parked_after_tickets() -> list[tuple[str, str, str]]:
    """`issues/608`: `ready-for-agent` ticket whose `After:` points to an
    unlanded parked ticket (`ready-for-human`, `needs-info`, or `draft` without
    a `## Resolution` heading). Warning only."""
    out: list[tuple[str, str, str]] = []
    for path, text in _ready_ticket_texts():
        for number in [n.strip() for n in _header_raw(text, 'After').split(',') if n.strip()]:
            other = next(iter(sorted(path.parent.glob(f'{number}-*.md'))), None)
            if other is None:
                continue
            status = ticket_status(other)
            if status not in _PARKED_AFTER_STATUSES:
                continue
            try:
                other_text = other.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            if re.search(r'^## Resolution', other_text, re.M) is None:
                out.append((str(path.relative_to(REPO)), number, status))
    return out


def uncommitted_open_tickets() -> list[str]:
    """Open tickets git has never seen, which only this tree can therefore read.

    `issues/28`. `inbox_scan.py` walks the filesystem, so an uncommitted ticket
    still wakes the slot it names -- and the session it wakes is usually in a
    worktree, where the file does not exist. The signal arrives, the content does
    not. Measured twice on 2026-08-09: an implementer appended a resolution by
    relative path to a ticket it had read by absolute path, and `cat >>` created a
    second file rather than failing.

    A warning, never an exit code. Running this before committing a new ticket is
    the normal flow -- QUEUE.md itself asks for it -- and at that moment "being
    written right now" and "forgotten" are indistinguishable on disk. A gate that
    has to be routed around stops guarding anything (the same reasoning as
    `kill_guard.py`'s docstring and `stop_gate.sh`'s `pgrep -i`).

    Silent on any git failure: this is a courtesy, not the checker's job.
    """
    try:
        out = subprocess.run(
            ['git', 'ls-files', '-z', '--', '.scratch'],
            cwd=REPO, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    tracked = {REPO / name for name in out.stdout.decode(errors='replace').split('\0') if name}
    # QUEUE.md is deliberately not checked: it is mid-edit almost every time this
    # runs, so warning about it would be permanent noise.
    return [
        str(path.relative_to(REPO))
        for path in ISSUES
        if ticket_status(path) not in CLOSED and path not in tracked
    ]


#: An open ticket quieter than this gets named. Chosen from measurement, not
#: taste, and the measurement is reproducible -- gaps between consecutive commits
#: touching a ticket file, across the real `.scratch/` history (480 gaps, 133
#: tickets, `issues/58` Review):
#:
#:     p50 7min   p75 16min   p90 36min   p95 131min   max 1113min
#:
#: So 90 minutes sits *between* p90 and p95: it is not above the spread, it names
#: the quietest 5% of gaps (26 of 480). A ticket moving at the normal pace (p75 =
#: 16 minutes) never appears here, which is the whole design constraint -- a
#: report that fires on the normal flow is learned and ignored inside two days
#: (`issues/56`), and then it is not there for the case it was written for.
#:
#: The earlier wording claimed 90 was "above the observed spread", derived from a
#: 20-60 minute range for whole tickets. That range was real but it was not this
#: distribution, and p95 = 131 makes the claim false. Corrected rather than
#: deleted because a justification nobody can re-run is the shape this repo keeps
#: paying for: expired prose reads exactly like correct prose.
STALE_AFTER_SECONDS = 90 * 60


def stale_open_tickets(now: float | None = None) -> list[tuple[str, int]]:
    """Open tickets whose content nobody has committed for a long time.

    `issues/58`. Chasing one needs no new channel -- append a line, commit, and
    the owner's watcher wakes, because a commit *is* the wake event
    (`issues/50`). What was missing was noticing, and nothing in the queue could
    say it: `QUEUE.md` records order, and a ticket header records state, and
    neither records time.

    Age is the last commit that touched the file, never its mtime: `git merge`
    rewrites mtimes with nobody having touched the content, so mtime would go
    quiet exactly when several sessions are integrating.

    Returns (path, minutes) newest-last. Silent on any git failure and on a
    ticket git has never seen -- `uncommitted_open_tickets` already owns that
    case, and reporting it twice under two names reads as two problems.
    """
    now = time.time() if now is None else now
    out: list[tuple[str, int]] = []
    for path in ISSUES:
        if ticket_status(path) in CLOSED:
            continue
        try:
            result = subprocess.run(
                ['git', 'log', '-1', '--format=%ct', '--', str(path)],
                cwd=REPO, capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if result.returncode != 0 or not result.stdout.strip():
            continue
        age = now - int(result.stdout.strip())
        if age >= STALE_AFTER_SECONDS:
            out.append((str(path.relative_to(REPO)), int(age // 60)))
    return sorted(out, key=lambda row: -row[1])


def main() -> int:
    # --fix is retained for existing callers; there is no stored state to repair.
    if not QUEUE.exists():
        record('check_queue.py', 'queue-missing')
        print(f'missing {QUEUE.relative_to(REPO)}', file=sys.stderr)
        return 1

    problems: list[str] = []
    #: Firing codes for this run, deduped. Two tickets with the same defect are
    #: one firing of one check: the question the log answers is whether this
    #: check ever catches anything, so a count of problems would say how badly
    #: QUEUE.md broke on one day instead (session-workflow/issues/13).
    codes: set[str] = set()

    def problem(code: str, text: str) -> None:
        problems.append(text)
        codes.add(code)

    # (a2) two tickets claiming the same number inside one folder
    #
    # Numbers are allocated by whoever writes the ticket, with no coordination, so
    # two sessions picking `05` at the same moment is a matter of timing. It is
    # also what happens when someone appends a ruling to a filename they guessed
    # instead of the one that exists -- `cat >>` creates, it does not complain
    # (2026-08-07, mine). Either way the two files then sit side by side, both
    # open, both plausible, until a human notices. Here it fails loudly instead.
    by_number: dict[tuple[str, str], list[str]] = {}
    for path in ISSUES:
        folder = path.parent.parent.name
        number = path.name.split('-', 1)[0]
        by_number.setdefault((folder, number), []).append(path.name)
    for (folder, number), names in sorted(by_number.items()):
        if len(names) > 1:
            joined = ', '.join(sorted(names))
            problem('dup-number', f'duplicate ticket number {folder}/{number}: {joined}')

    # (a3) an `Owner:` nobody can be addressed by
    #
    # issues/11: two tickets were opened with `Owner: implementer`, and
    # `inbox_scan` matches exactly -- so for the only implementer online they did
    # not exist. The mechanism was fine (QUEUE.md still finds them on a cold
    # start) but the fast path was silently switched off. Panel names fail the
    # same way one restart later.
    #
    # Deliberately *not* checked here: whether anyone is currently listening on
    # that address. Tickets get written at night when nobody is, and a checker
    # that cries wolf is a checker that gets ignored within two weeks.
    for path in ISSUES:
        rel = str(path.relative_to(REPO / '.scratch'))
        if ticket_status(path) in CLOSED:
            continue
        owner = ticket_owner(path)
        if owner is None:
            problem('no-owner', f'no `Owner:` on line 2 -> {rel}')
        elif owner not in OWNER_VALUES:
            problem(
                'bad-owner',
                f'`Owner: {owner}` is not an address ({", ".join(OWNER_VALUES)}) -> {rel}',
            )

    for path in ISSUES:
        if (ticket_status(path) == 'ready-for-agent'
                and ticket_owner(path) == 'push'
                and ticket_stage(path) == 'implement'
                and not has_premise(path.read_text(encoding='utf-8'))):
            rel = str(path.relative_to(REPO / '.scratch'))
            problem('push-ticket-without-premise',
                    f'push_one implement 會以 exit 5 拒絕；'
                    f'把查證那節的標題改成「## 前提查證」 -> {rel}')

    for path in ISSUES:
        if (ticket_status(path) == 'ready-for-agent'
                and ticket_owner(path) == 'push'
                and ticket_stage(path) == 'implement'):
            rel = str(path.relative_to(REPO / '.scratch'))
            if not declared_touches(REPO, f'.scratch/{rel}'):
                problem('push-ticket-without-touches',
                        f'push_driver 不會自動派沒有 `Touches:` 的票；'
                        f'補上 `Touches:`（integration.md〈自動派工〉） -> {rel}')

    # `issues/653`: every dispatchable ticket carries a parseable `Level:` --
    # cost reports and the per-Level model settings both key on it. Only
    # `ready-for-agent` is checked (drafts may leave it empty), any Owner/Stage.
    for path, text in _ready_ticket_texts():
        if not re.fullmatch(r'L[0-3]', _header_raw(text, 'Level')):
            rel = str(path.relative_to(REPO / '.scratch'))
            problem('ready-ticket-without-level',
                    f'ready-ticket-without-level: ready-for-agent 的票要有 `Level: L0`–`L3`（L1 單檔或微調、'
                    f'L2 跨檔或含邏輯、L3 架構；skill open-ticket 步驟 2） -> {rel}')

    # (a4) `Stage:` must be present, legal, and agree with `Status:`
    #
    # `push-lifecycle/issues/02` (P1): two fields describing one ticket drift
    # silently unless something compares them, and that comparison is the only new
    # guard this stage of the migration adds. Closed tickets are checked too --
    # `Stage: closed` is where 167 of the 169 sit, and a closed ticket whose stage
    # says `review` is exactly the drift this exists to catch.
    for path in ISSUES:
        rel = str(path.relative_to(REPO / '.scratch'))
        status = ticket_status(path)
        stage = ticket_stage(path)
        if stage is None:
            problem('no-stage', f'no `Stage:` in the header -> {rel}')
            continue
        if stage not in STAGES:
            problem(
                'bad-stage',
                f'`Stage: {stage}` is not one of ({", ".join(STAGES)}) -> {rel}',
            )
            continue
        if status is None:
            continue  # already reported by the `no-status` check below
        expected = STATUS_TO_STAGE.get(status)
        if expected is None:
            problem(
                'unmapped-status',
                f'`Status: {status}` has no `Stage:` mapping, so nothing can check '
                f'this ticket\'s two fields against each other -> {rel}',
            )
        elif stage != expected:
            problem(
                'stage-status-drift',
                f'`Stage: {stage}` but `Status: {status}` maps to `{expected}` -> {rel}',
            )

    # (b) tickets whose Status header is unreadable
    for path in ISSUES:
        rel = str(path.relative_to(REPO / '.scratch'))
        status = ticket_status(path)
        if status is None:
            # Do NOT skip. A ticket whose header cannot be parsed is invisible to
            # this checker and to the decider-inbox monitor alike, so silence would
            # look like success -- exactly the failure this tool exists to catch.
            # Found on 2026-08-07: one ticket had its title on line 1 and `Status:`
            # on line 3, predating the lines-1-and-2 rule.
            problem('no-status', f'no `Status:` on line 1 (invisible to tooling) -> {rel}')
            continue

    drafts = draft_tickets()
    if drafts:
        print('warning: draft ticket (nobody will be woken for it):')
        for rel in drafts:
            print(f'  - {rel}')
        print('  寫完內容之後把 Status: draft 改成 needs-triage / ready-for-agent（issues/39）。')

    for rel in unrecognised_priority_tickets():
        print(f'warning: Priority 認不出來，派工當作「中」：{rel}')
    for rel, number, why in dangling_after_tickets():
        print(f'warning: After 指向 {number}（{why}），這張票不會被派：{rel}')
    for cycle in after_cycle_tickets():
        chain = ' -> '.join([*cycle, cycle[0]])
        print(f'warning: After 循環相依，這些票不會被派：{chain}')
    for rel, number, status in parked_after_tickets():
        print(f'warning: After 指向 {number}（{status}，尚未落地），這張票正被阻塞：{rel}')

    uncommitted = uncommitted_open_tickets()
    if uncommitted:
        print('warning: open ticket not committed (only this tree can see it):')
        for rel in uncommitted:
            print(f'  - {rel}')
        print('  一張未 commit 的票會叫醒別人，但他們的樹裡沒有那個檔案（issues/28）。')

    misrouted = tickets_routed_as_review_but_ending_on_a_decision()
    if misrouted:
        record('check_queue.py', 'decision-routed-as-review')
        print('`needs-review` 的票，最後一段卻是 `## Decision`：')
        for rel in misrouted:
            print(f'  - {rel}')
        print('  `needs-review` 現在只有一個意思：有人改了東西，請審那份改動（issues/55）。')
        print('  Decision 要求了新的工作 → 寫 `Status: ready-for-agent` / `Owner: <實作端槽>`；')
        print('  只是判定通過、沒有要求任何改動 → 寫 `Status: needs-close` / `Owner: decider`。')

    unrecorded = handoffs_with_no_record()
    for rel in unrecorded:
        problem('handoff-with-no-record',
                f'{rel}：交接狀態，但檔案裡沒有本輪 `## Resolution` 或 `## Review` 證據——'
                '交接證據要寫在 `## Resolution（…）` 這個標題底下'
                '（review 那一棒是 `## Review（…）`），不是別的標題')

    # `--rows-only` (issues/243): mid-integration, the handoff being merged is
    # by definition not on master yet, so this check answers "yes" every time.
    # Existing integration callers still use this flag for the remaining checks.
    argv = sys.argv[1:]
    only = argv[argv.index('--ticket') + 1] if '--ticket' in argv[:-1] else None
    unmerged = [] if '--rows-only' in argv else handoffs_with_unmerged_work(only)
    for report in unmerged:
        problem(
            'handoff-with-unmerged-work',
            '交接票存在仍未併入 master 的非文件 commit：\n' + report,
        )

    stale = stale_open_tickets()
    if stale:
        # Recorded even though it is only information: this is the one check here
        # whose threshold is a guess, so the 2026-08-14 review has to be able to
        # ask how often it spoke and whether anything came of it (issues/13).
        record('check_queue.py', 'stale-open-ticket')
        print(f'安靜超過 {STALE_AFTER_SECONDS // 60} 分鐘的未結案票：')
        for rel, minutes in stale:
            print(f'  - {rel}（{minutes} 分鐘）')
        print('  催單不需要新管道：在票檔底部 append 一行再 commit，那個 commit 就會叫醒對方（issues/50）。')
        print('  停著不一定有問題（對方可能正在跑 make verify），所以這是資訊，不影響 exit code。')

    if problems:
        for code in sorted(codes):
            record('check_queue.py', code)
        print('Ticket validation failed:')
        for p in problems:
            print(f'  - {p}')
        print('\nTicket headers are the source of truth: fix the reported tickets.')
        if unrecorded:
            # Printed here rather than where the check runs: `problem()` collects
            # and this block prints, so an explanation emitted at check time
            # floats above the heading of the list it explains (measured, on the
            # first version of this).
            print('\n交接的傳輸就是票檔本身——沒有寫下來的量測與取捨，收到的人拿不到（issues/60）。')
            print('補一段就過，這個檢查會跟著消失，所以它不會變成長期噪音。')
        return 1

    if misrouted:
        return 1

    print(f'Ticket headers and handoffs are valid ({len(ISSUES)} tickets).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
