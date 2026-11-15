#!/usr/bin/env python3
#: usage: ./.protocol/tools/rulebook_churn.py [--repo <path>] [--file <name>]
#: role: cli
"""Per-`##`/`###` section churn in `CLAUDE.md`, from `git log`.

`session-workflow/issues/216`: Sutton's per-weight step size (IDBD) grows the
step when consecutive updates agree, shrinks it when they disagree. The
rulebook's entry criterion (`issues/97`) already gives every new section a
threshold to get in; nothing gives an existing section a *lower* threshold
for the next edit because it has already been rewritten and reverted once.
Git history already has instances of exactly that oscillation: `3b7141e` cut
the dispatch-parameter section down, `6fb64ed` restored it the same day;
`66947cc` restored a response-language table that had gone missing. Nothing
before this file could point at which sections those are.

This is a read-only measurement, not a gate. The Decision (2026-09-08) is
explicit that a section printing a low step size here is *state*, not
*advice* -- the same "facts, not recommendations" stance `issues/97` already
took for `board.py`. It is also explicit that this does not run inside
`board.py`: a cold-start `git log` walk over `CLAUDE.md`'s whole history
costs a few seconds and a few dozen lines every session, and that cost
should only be paid when someone asks for it -- `./tools/rulebook_churn.py`,
by hand.

## What a "section" is

A section is the text strictly between one `## `/`### ` heading line and the
next (of either level) -- an H3 does not carry its parent H2's prose, and an
H2's own body stops the moment a child H3 begins. The heading's own address
is its text, verbatim, the same address space `issues/214` picked for
`Rule:` lines: no numbering, no synthetic ID, because line numbers move and
nothing else is stable across a rewrite.

## What gets counted, walking `git log --reverse -- <file>` oldest to newest

For every commit that touched the file, this diffs each heading's body
against what it was in the *previous* file-touching commit (absent counts as
a distinct body from present):

* **change count** -- incremented whenever a heading's body differs from the
  previous commit's, for every commit after the file's first. (The very
  first commit that introduces the file has no prior commit to diff
  against, so nothing it adds counts as a "change" -- only edits from then
  on do. A brand-new heading appearing later, one the file's history has
  never carried before, still counts as one change: it is new content
  differing from "absent".)
* **restore count** -- a strict subset of the above: only when a heading
  goes from absent back to present *and* that heading had been present at
  some earlier commit before it disappeared. First-ever appearances are not
  restores; this is the mechanical form of "removed once, then it came
  back", `issues/216`'s premise.
* **last-change date** -- the date of the most recent commit that
  incremented the change count for that heading; `-` if the heading has
  never changed since whichever commit first introduced it.

Only headings present in the current (`HEAD`, or the working tree if it
differs -- this reads `git show HEAD:<file>`, not the on-disk file) version
of the file are printed; a heading's full history is still walked to compute
its counts even if it spent time absent along the way, but a heading that
is *not* present right now prints no row -- the report is "what should I be
more careful editing today", and you cannot be careful editing something
that no longer exists.

## Whether the cited incident resolves

Each section's HEAD body is scanned, in reading order, for the first
`issues/NN` reference or the first 7-to-40-character run of `[0-9a-f]`
containing at least one letter (`a`-`f`) -- the letter requirement is what
keeps a decimal literal like a Unix timestamp (`1700518400`, all digits,
zero letters) from being mistaken for an abbreviated commit hash; every real
hash this rulebook cites so far (`3b7141e`, `673297ef`, ...) already
satisfies it, since git hashes are effectively random hex. An `issues/NN`
citation resolves if `.scratch/*/issues/NN-*.md` exists anywhere under the
repo; a hash citation resolves if `git cat-file -e` finds it *in this
repo* -- a hash minted before the 2026-08-16 split (this repo's own
`673297ef`, cited in its "入口判準" section, is exactly that case: it is a
commit in `~/20260223-FTP-trainning`, not here, and correctly reads as
unresolved) does not resolve here, on purpose. A section citing neither
prints `-`, not "no" -- absence of a citation and an unresolved citation are
different findings and this does not collapse them.

## Explicitly out of scope (`issues/216`'s "明確不要做的")

* This never feeds `board.py`; it is a standalone, manually-run report.
* No hit-count-driven decision of any kind (`issues/97`): the marker is a
  fact about restore count, not a recommendation to act on it.
* No gate, no hook. Whether "restore count >= 1" should ever block anything
  is left to a future ticket, once this has run for a few weeks and there
  is data to decide with.
* Never edits `CLAUDE.md`; read-only, the same stance `rulebook_drift.py`
  already takes on the same file.

Exit 0 always -- this is a report, not a check with a pass/fail verdict.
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
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from protocol_roots import repo_root  # noqa: E402
REPO_ROOT = repo_root()

#: Heading lines: exactly `## ` or `### ` (not `#`, not `####`) followed by
#: at least one non-blank character. The heading text is kept verbatim,
#: including any inline `**bold**` markup, because that text is the address.
_HEADING_RE = re.compile(r'^(#{2,3})[ \t]+(\S.*)$')

#: `issues/NN` anywhere in a section's body -- the address space `issues/214`
#: picked for `Rule:` lines, reused here for "what incident does this cite".
_ISSUE_RE = re.compile(r'issues/(\d+)')

#: A candidate abbreviated commit hash: 7-40 lowercase hex characters, word
#: bounded. Filtered further (see `_hash_candidates`) to require at least one
#: `a`-`f` letter, so a bare decimal literal is never mistaken for one.
_HASH_RE = re.compile(r'\b[0-9a-f]{7,40}\b')


@dataclass
class SectionStats:
    """Churn counters for one heading, accumulated oldest-to-newest."""

    change_count: int = 0
    restore_count: int = 0
    last_change_date: str | None = None
    last_present_index: int | None = None  # chronological index this heading was last seen present at
    has_gap: bool = False  # True once it has gone absent since last_present_index


def parse_sections(text: str) -> dict[str, str]:
    """Split `text` into `{heading: body}` on `## `/`### ` lines.

    A body is everything strictly between one heading line and the next (of
    either level) -- a child `###` ends its parent `##`'s body the moment it
    starts. Text before the first `##`/`###` heading (the `# ` title, the
    intro paragraph) belongs to no section and is dropped. If the same
    heading text appears more than once in one snapshot (true for this
    repo's own history before `501f15e` deduplicated it), the bodies are
    joined in document order rather than the second silently overwriting the
    first -- the same "keep every sentence" stance that merge commit took.
    """
    sections: dict[str, str] = {}
    heading: str | None = None
    body: list[str] = []
    for line in text.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            if heading is not None:
                sections[heading] = _append_body(sections.get(heading), body)
            heading = m.group(2).rstrip()
            body = []
        else:
            if heading is not None:
                body.append(line)
    if heading is not None:
        sections[heading] = _append_body(sections.get(heading), body)
    return sections


def _append_body(existing: str | None, new_lines: list[str]) -> str:
    new_text = '\n'.join(new_lines)
    if existing is None:
        return new_text
    return existing + '\n' + new_text


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True, text=True,
    )


def file_commits(repo: Path, file_name: str) -> list[tuple[str, str]]:
    """`[(commit_hash, YYYY-MM-DD), ...]` touching `file_name`, oldest first.

    Only commits that changed the file are relevant: nothing else can have
    changed its section content, so diffing consecutive entries in this list
    is diffing the file's entire history.
    """
    proc = _run_git(
        repo, 'log', '--format=%H %cd', '--date=short', '--reverse',
        '--', file_name,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    out: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        commit_hash, date = line.split(' ', 1)
        out.append((commit_hash, date))
    return out


def commit_content(repo: Path, commit_hash: str, file_name: str) -> str:
    proc = _run_git(repo, 'show', f'{commit_hash}:{file_name}')
    if proc.returncode != 0:
        return ''
    return proc.stdout


def compute_churn(
    repo: Path, file_name: str = 'CLAUDE.md',
) -> tuple[dict[str, str], dict[str, SectionStats]]:
    """`(head_sections, stats)` -- the current sections and their history.

    `head_sections` is the last commit's parse, in that commit's document
    order; `stats` carries every heading ever seen, but only headings also
    present in `head_sections` are meant to be printed (see `main`) -- a
    heading's history is still walked in full even if it is currently
    absent, since a later restore needs to know it existed before.
    """
    commits = file_commits(repo, file_name)
    stats: dict[str, SectionStats] = {}
    prev_bodies: dict[str, str] = {}
    head_sections: dict[str, str] = {}
    for index, (commit_hash, date) in enumerate(commits):
        text = commit_content(repo, commit_hash, file_name)
        cur_bodies = parse_sections(text)
        all_headings = set(prev_bodies) | set(cur_bodies)
        for heading in all_headings:
            prev = prev_bodies.get(heading)
            cur = cur_bodies.get(heading)
            st = stats.setdefault(heading, SectionStats())
            if index > 0 and prev != cur:
                st.change_count += 1
                st.last_change_date = date
                if (
                    prev is None and cur is not None
                    and st.has_gap and st.last_present_index is not None
                    # The mechanical definition of "restore" (`issues/216`'s
                    # Decision): commit A is where the heading was last seen
                    # present, commit B is this one -- a restore only counts
                    # if B is chronologically *after* A. In this forward,
                    # oldest-to-newest walk that is always true (`index` only
                    # grows), but the comparison is kept explicit rather than
                    # relying on iteration order alone, so it is the literal
                    # target acceptance criterion 2 names for a reverse
                    # mutation.
                    and index > st.last_present_index
                ):
                    st.restore_count += 1
            if cur is not None:
                st.last_present_index = index
                st.has_gap = False
            elif st.last_present_index is not None:
                st.has_gap = True
        prev_bodies = cur_bodies
        head_sections = cur_bodies
    return head_sections, stats


def _hash_candidates(body: str) -> list[tuple[int, str]]:
    """`[(position, hash), ...]`, filtered to strings containing an a-f letter.

    A pure-decimal run (a timestamp literal, a byte count) matches the same
    `[0-9a-f]{7,40}` shape but is not a plausible abbreviated git hash --
    see the module docstring's "1700518400" example.
    """
    out = []
    for m in _HASH_RE.finditer(body):
        candidate = m.group(0)
        if any(c in 'abcdef' for c in candidate):
            out.append((m.start(), candidate))
    return out


def resolve_incident(repo: Path, body: str) -> str | None:
    """`True`/`False` if `body` cites a resolvable/unresolvable incident,
    `None` if it cites neither an `issues/NN` reference nor a hash."""
    issue_matches = [(m.start(), m.group(1)) for m in _ISSUE_RE.finditer(body)]
    hash_matches = _hash_candidates(body)
    candidates = sorted(
        [(pos, 'issue', val) for pos, val in issue_matches]
        + [(pos, 'hash', val) for pos, val in hash_matches],
    )
    if not candidates:
        return None
    _, kind, value = candidates[0]
    if kind == 'issue':
        return any(repo.glob(f'.scratch/*/issues/{value}-*.md'))
    return _run_git(repo, 'cat-file', '-e', value).returncode == 0


@dataclass
class Row:
    heading: str
    change_count: int
    restore_count: int
    last_change_date: str
    resolves: str
    marker: str


def build_rows(repo: Path, file_name: str = 'CLAUDE.md') -> list[Row]:
    head_sections, stats = compute_churn(repo, file_name)
    rows: list[Row] = []
    for heading, body in head_sections.items():
        st = stats.get(heading, SectionStats())
        resolves = resolve_incident(repo, body)
        resolves_text = '-' if resolves is None else ('是' if resolves else '否')
        marker = '步長: 小' if st.restore_count >= 1 else ''
        rows.append(Row(
            heading=heading,
            change_count=st.change_count,
            restore_count=st.restore_count,
            last_change_date=st.last_change_date or '-',
            resolves=resolves_text,
            marker=marker,
        ))
    return rows


def render(rows: list[Row]) -> str:
    lines = []
    for row in rows:
        line = (
            f'{row.heading} | 改動 {row.change_count} | 還原 {row.restore_count} | '
            f'最後改動 {row.last_change_date} | 事故解析 {row.resolves}'
        )
        if row.marker:
            line += f' | {row.marker}'
        lines.append(line)
    return '\n'.join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description='Per-section churn in CLAUDE.md, from git log.',
    )
    parser.add_argument('--repo', default=str(REPO_ROOT),
                         help='repo root to walk (default: this tool\'s own repo)')
    parser.add_argument('--file', default='CLAUDE.md',
                         help='file to walk, relative to --repo (default: CLAUDE.md)')
    args = parser.parse_args()
    repo = Path(args.repo)
    rows = build_rows(repo, args.file)
    output = render(rows)
    if output:
        print(output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
