#!/usr/bin/env python3
#: role: lib
"""Find non-document commits on local branches not merged into master."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from protocol_roots import repo_root  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

# `issues/94`: a tool copied without its neighbour still has to run. Several
# tests stage a fake repo from a named list of files, and a consumer may vendor
# a subset -- in both cases the honest answer is the behaviour these files had
# before the config file existed, which is exactly what the defaults below are.
# Failing loudly here would instead turn a PreToolUse hook into a no-op, and a
# guard that is off is the one failure this repo has already paid for twice.
try:
    from protocol_config import configured  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default


# Keep this list named and exact.  Adding an entry changes the meaning of the
# guard and therefore belongs to a separate decision.
# Configurable as `document_exemptions` (`issues/94`) -- the same key
# `needs_reverify.sh` reads, because the two guards answer the same question
# ("did anything that changes what `make verify` decides move?") and a consumer
# who exempted a file from one and not the other would get a silent
# disagreement. `protocol_config.exemption_regex` renders the shell's half.
DOCUMENT_PREFIXES = configured('document_exemptions', (
    '.scratch/',
    'docs/',
    'CLAUDE.md',
    'COACH.md',
    'CONTEXT.md',
    'FITTER.md',
    'TRAINING_STATE.md',
))


@dataclass(frozen=True)
class UnmergedCommit:
    worktree: Path
    branch: str
    sha: str
    paths: tuple[str, ...]


def is_document_path(path: str) -> bool:
    """A trailing `/` in an entry means prefix; anything else means exact path.

    `session-workflow/issues/95`: this used to be a bare `path.startswith(...)`,
    which treats every entry as a prefix -- so `'COACH.md'` exempted
    `'COACH.md.bak'` too. `protocol_config.exemption_regex` renders the same
    list for `needs_reverify.sh` with the opposite rule for a non-slash entry
    (`re.escape(entry) + '$'`, an exact match), and a fixture-built repo with a
    `.protocol.json` proved the two disagreed on exactly that shape. This is the
    Python half of the one distinction both renderings must agree on.
    """
    for entry in DOCUMENT_PREFIXES:
        if entry.endswith('/'):
            if path.startswith(entry):
                return True
        elif path == entry:
            return True
    return False


def _git(repo: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ['git', '-c', 'core.quotepath=off', '-C', str(repo), *args],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout


#: `session-workflow/issues/182`: a named sentinel rather than the literal
#: string repeated at every comparison site -- `board.py` needs to tell "no
#: worktree" apart from a real path without guessing at the placeholder text.
NO_WORKTREE = Path('（無樹）')


#: `session-workflow/issues/360`: `tools/cut_release.py` hardcodes
#: `refs/heads/release`, an independent tools-only history that master never
#: catches up with by design, so it is not unmerged work. Exact name only.
RELEASE_BRANCH = 'release'


def _worktrees(repo: Path) -> list[tuple[Path, str]]:
    listing = _git(repo, 'worktree', 'list', '--porcelain')
    branches = _git(repo, 'for-each-ref', '--format=%(refname:short)',
                    'refs/heads')
    if listing is None or branches is None:
        return []
    paths: dict[str, Path] = {}
    path: Path | None = None
    branch: str | None = None
    for line in listing.splitlines() + ['']:
        if line.startswith('worktree '):
            path = Path(line.removeprefix('worktree '))
            branch = None
        elif line.startswith('branch '):
            branch = line.removeprefix('branch refs/heads/')
        elif not line and path is not None:
            if branch is not None:
                paths[branch] = path
            path = None
            branch = None
    return [(paths.get(branch, NO_WORKTREE), branch)
            for branch in branches.splitlines() if branch]


def unmerged_non_document_commits(repo: Path) -> list[UnmergedCommit]:
    """Return commits in worktree branches that are not reachable from master.

    A commit is non-document when at least one changed path is outside the
    named document exemptions. A three-dot diff first excludes branches with
    no non-document changes of their own: `issues/395`'s `upkeep-377` merged
    master into document-only work and wrongly blocked unrelated closures.
    If that diff fails, retain the per-commit scan rather than skip the branch.
    Failures are treated as an empty diagnostic;
    the caller's normal queue checks remain authoritative.
    """
    master = _git(repo, 'rev-parse', '--verify', 'master')
    if not master:
        return []
    master = master.strip()
    out: list[UnmergedCommit] = []
    for worktree, branch in _worktrees(repo):
        if branch == RELEASE_BRANCH:
            continue
        branch_paths = _git(repo, 'diff', '--name-only', f'master...{branch}')
        if branch_paths is not None and not any(
            not is_document_path(path) for path in branch_paths.splitlines() if path
        ):
            continue  # No non-document work on the branch's own side.
        commits = _git(repo, 'rev-list', f'{master}..{branch}')
        if commits is None:
            continue
        for sha in commits.splitlines():
            # `session-workflow/issues/169`: without `-m`/`--diff-merges`, git
            # prints nothing for a merge commit's diff-tree at all. Bounced
            # once for `-m --first-parent`: `--first-parent` is a `rev-list`
            # walk option, a no-op on `diff-tree`, so that spelling silently
            # fell back to `-m` alone -- one diff per parent, double-counting
            # a merge's own-branch content as if master had brought it in.
            # `--diff-merges=first-parent` is the `diff-tree` option that
            # actually keeps it to one diff per commit.
            paths = _git(repo, 'diff-tree', '--diff-merges=first-parent',
                         '--root', '--no-commit-id', '--name-only', '-r', sha)
            if paths is None:
                continue
            changed = tuple(path for path in paths.splitlines() if path)
            non_documents = tuple(path for path in changed if not is_document_path(path))
            if non_documents:
                out.append(UnmergedCommit(worktree, branch, sha, non_documents))
    return out


def newest_per_branch(commits: list[UnmergedCommit]) -> list[UnmergedCommit]:
    """One entry per branch -- its newest *non-document* commit.

    `session-workflow/issues/168`〈Decision 三〉①: `unmerged_non_document_commits`
    yields one entry per commit, and the routing note's `verify_result` column
    exists to answer one question per *branch* ("did this leg finish, or die
    mid-edit?"). Run per commit, one branch can answer both -- an older commit
    green, the tip red -- with nothing marking which is which, which is the
    reverse of what that column buys.

    The first entry seen for a branch is the newest one, because
    `unmerged_non_document_commits` walks `git rev-list master..<branch>`,
    which is newest-first. Order between branches is preserved.

    **Not the branch tip, and the difference is the common case, not an edge**
    (`issues/168`〈Decision 四〉①). The input is already filtered to commits
    touching something outside `DOCUMENT_PREFIXES`, and a PUSH leg's last
    commit is almost always the routing edit to its ticket -- a document.
    Measured on this repo while the name still said `tip`: two of three
    stranded branches would have been printed with a sha that was not their
    tip, and this column exists so a decider does not have to check the
    branch out.

    **What `verify_result` then answers is scoped to that commit's tree, not
    the branch's** (`issues/168`〈Decision 五〉). Two measurements refuted the
    weaker claim this docstring used to make:

    - `docs/` is in `DOCUMENT_PREFIXES`, and `make verify` has three tests
      that read the real `docs/` tree -- so a document commit *can* turn
      verify red.
    - `unmerged_non_document_commits` could not see merge commits at all: its
      `git diff-tree` had no `-m`, which reports nothing for a merge. Measured
      on `166`'s review branch, kept and tip differed in `tools/push_one.sh`.
      That was `issues/169`; its input no longer misses those commits.

    `_branch_lines` names the tip when it differs, because `--ff-only` merges
    the tip and a green answer about another tree is worse than no answer.
    """
    seen: set[str] = set()
    tips: list[UnmergedCommit] = []
    for commit in commits:
        if commit.branch in seen:
            continue
        seen.add(commit.branch)
        tips.append(commit)
    return tips


def branch_tip(repo: Path, branch: str) -> str | None:
    """The sha `git merge --ff-only <branch>` would move master to.

    `issues/168`〈Decision 五〉(b): the routing note verifies the newest
    non-document commit, which is not always the tip, and a decider reading a
    green answer for a different tree is the failure this column exists to
    prevent. One `rev-parse` -- a lookup, not a judgement.
    """
    out = _git(repo, 'rev-parse', branch)
    return out.strip() if out else None


def branch_stat_summary(repo: Path, branch: str) -> str | None:
    """`git diff --stat`'s trailing summary for a whole branch against master,
    the branch-level summary for the routing note
    (`issues/168`〈Decision 三〉①: once the note is one line per branch, the
    summary on that line has to cover the branch, not whichever commit
    happened to be the tip).

    Three dots on purpose, same reason as `needs_reverify.sh`: only the
    branch's own side, not everything master gained meanwhile.
    """
    text = _git(repo, 'diff', '--stat', f'master...{branch}')
    if not text:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else None


def _last_line(text: str | None) -> str:
    if not text:
        return ''
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ''


def commit_subject(repo: Path, sha: str) -> str:
    """`session-workflow/issues/175`: `make verify-steps` only answers "did
    this break an existing test" -- a commit with no test changes at all
    passes that trivially (`170`'s fifth leg, subject `... (WIP, issue-170)`,
    verified 綠 with no `tests/` diff). The subject is the cheapest lookup
    that lets a decider judge that for themselves without checking the
    branch out. One `git log`, not a judgement.
    """
    out = _git(repo, 'log', '-1', '--format=%s', sha)
    return out.strip() if out else ''


def branch_touches_tests(repo: Path, branch: str) -> bool:
    """Whether this branch's diff against master touches anything under
    `tests/` -- `session-workflow/issues/175`: red-green requires a failing
    test before the fix, and a branch with no `tests/` diff cannot have
    followed that shape no matter what `make verify-steps` says.

    Three dots, same reason as `branch_stat_summary`: only the branch's own
    side, not everything master gained meanwhile.
    """
    out = _git(repo, 'diff', '--name-only', f'master...{branch}')
    if not out:
        return False
    return any(path.startswith('tests/') for path in out.splitlines())


def verify_result(repo: Path, sha: str) -> str:
    """Run `make verify-steps` against a stranded commit, for `session-workflow/
    issues/168`〈leg 5〉's routing note: a leg killed by the budget wall can
    have finished cleanly (`166`'s second leg, verified fine) or died mid-edit
    (this ticket's own fifth leg, which left six tests red) -- and the two
    look identical on the board, in `legs.tsv`, and in
    `reason=budget_exhausted`. Telling them apart is not a judgement call, it
    is running one command, so this runs it once per stranded branch and
    writes the answer into the note instead of asking the decider to check
    each one out by hand.

    `verify-steps` rather than `verify`: the wrapping locks
    (`verify_lock.sh`/`verify_head_guard.sh`) exist to protect a live
    integration attempt on this tree, and taking that lock here would
    contend with (or block on) an actual merge in progress elsewhere for a
    read-only check on a commit that never touches master.

    Never raises -- a missing Makefile, an unreadable sha, or a worktree that
    cannot be created all come back as a one-line "紅" answer, the same as a
    genuine test failure, because the note is written unconditionally once
    `MAX_LEG_HITS` is hit and a routing crash is worse than an approximate
    answer.
    """
    worktree = repo / '.worktrees' / f'verify-check-{sha[:12]}'
    if worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)
    try:
        add = subprocess.run(
            ['git', '-C', str(repo), 'worktree', 'add', '--detach', str(worktree), sha],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f'`make verify-steps`：無法建立檢查用 worktree -- {exc}'
    if add.returncode != 0:
        return f'`make verify-steps`：無法建立檢查用 worktree -- {_last_line(add.stderr) or "?"}'
    try:
        venv = repo / '.venv'
        link = worktree / '.venv'
        if venv.exists() and not link.exists():
            link.symlink_to(venv)
        try:
            # `--no-print-directory`: without it, a `make` invoked while this
            # process is itself already running under `make` (exactly what
            # happens when `make verify` exercises this code's own test
            # suite) inherits `MAKEFLAGS` and prints `Entering/Leaving
            # directory` noise to stdout ahead of the real recipe output --
            # which `_last_line` then picks up instead of the pytest summary.
            result = subprocess.run(
                ['make', '--no-print-directory', 'verify-steps'], cwd=worktree,
                capture_output=True, text=True, timeout=600,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f'`make verify-steps`：跑不起來 -- {exc}'
        tail = _last_line(result.stdout) or _last_line(result.stderr) or '(無輸出)'
        status = '綠' if result.returncode == 0 else '紅'
        return f'`make verify-steps`：{status}（exit={result.returncode}）-- {tail}'
    finally:
        subprocess.run(['git', '-C', str(repo), 'worktree', 'remove', str(worktree)],
                       capture_output=True, text=True, timeout=30)


#: `push_one.sh`'s own mangling (`SLUG="$(printf '%s' "$TICKET-$STAGE" | tr
#: '/.' '--')"`), restated here rather than shelled out to, so a branch can be
#: matched back to the ticket it belongs to. `board.py`'s `_ticket_lock_slug`
#: computes the same string for lock filenames -- this is the one other place
#: that needs it, not a second definition of it: both take a repo-relative
#: ticket path and a stage and produce the string `push_one.sh` derives
#: `CLAUDE_PUSH_BRANCH` from (`session-workflow/issues/146`).
def ticket_stage_slug(ticket: str, stage: str) -> str:
    return f'{ticket}-{stage}'.replace('/', '-').replace('.', '-')


#: The stages a leg actually branches for. Used to be just `implement`/
#: `review` (`CLAUDE.md`'s daily commands), but `session-workflow/issues/170`
#: made `push_one.sh` dispatch a `close` leg too, and its branch parses the
#: same way -- `commits_for_ticket` was blind to it without also being blind
#: to `unattributed_commits`, which is worse than looking unattributed
#: (`issues/178`). Still named here rather than imported from
#: `session_role.STAGES`, which also lists `open`/`parked`/`closed` -- stages
#: no leg ever branches for.
_LEG_STAGES = ('implement', 'review', 'close')


def branch_slug(branch: str) -> str | None:
    """The `<slug>` in a push-derived branch `push/<slug>/<run_id>`.

    `None` for anything else -- a hand-named worktree branch was not derived
    from a ticket, and guessing would attribute somebody else's branch to one.
    """
    parts = branch.split('/', 2)
    if len(parts) != 3 or parts[0] != 'push':
        return None
    return parts[1]


#: The fast lane's worktree/branch is named `fix-<N>` after the ticket number
#: (`board_model.py` already reads `.worktrees/fix-N` as ticket N's fast lane).
#: Whole-name match only: `fix-39` is not 390's, `fix-390-extra` is nobody's
#: (`session-workflow/issues/391`).
_FIX_BRANCH = re.compile(r'fix-(\d+)')


def fix_branch_number(branch: str) -> str | None:
    match = _FIX_BRANCH.fullmatch(branch)
    return match.group(1) if match else None


def commits_for_ticket(commits: list[UnmergedCommit], ticket: str) -> list[UnmergedCommit]:
    """Filter an already-scanned list down to one ticket's own branches.

    Split from `unmerged_commits_for_ticket` below so a caller checking many
    tickets (`board.py`) scans git **once** and filters in memory, rather than
    repeating the worktree/branch walk per ticket -- the same shape
    `last_touched()` above already uses this file for ("~160 tickets the
    per-ticket form is ~160 processes").

    `ticket` is repo-relative, the same spelling `push_one.sh` writes to
    `CLAUDE_PUSH_TICKET` and `board.py`'s `Ticket.full_path` carries.
    """
    wanted = {ticket_stage_slug(ticket, stage) for stage in _LEG_STAGES}
    prefix = Path(ticket).name.split('-', 1)[0]

    def owns(branch: str) -> bool:
        number = fix_branch_number(branch)
        if number is not None:
            return prefix.isdigit() and number == prefix
        return branch_slug(branch) in wanted

    return [commit for commit in commits if owns(commit.branch)]


def unattributed_commits(commits: list[UnmergedCommit]) -> list[UnmergedCommit]:
    """The counterpart to `commits_for_ticket`: commits on a branch whose name
    `branch_slug` cannot parse at all, so they cannot be attributed to any
    ticket (`session-workflow/issues/168`〈Decision 二〉③, choosing "at least
    make it visible" over teaching this module to guess an owner from
    `legs.tsv`).
    """
    return [commit for commit in commits
            if branch_slug(commit.branch) is None
            and fix_branch_number(commit.branch) is None]


def unmerged_commits_for_ticket(repo: Path, ticket: str) -> list[UnmergedCommit]:
    """Non-document commits on a branch this ticket's `implement`/`review` leg
    derived, per `issues/146`'s naming -- and not on any other unmerged branch.

    For a single ticket. A caller checking several should scan once with
    `unmerged_non_document_commits` and call `commits_for_ticket` itself.
    """
    return commits_for_ticket(unmerged_non_document_commits(repo), ticket)


@dataclass(frozen=True)
class DirtyWorktree:
    path: Path
    changed: int
    non_document: int


def _status_path(line: str) -> str:
    """`git status --porcelain`'s path field: two status characters, a space,
    then the path -- and, for a rename, ` -> ` followed by the destination,
    which is the name that matters for `is_document_path`."""
    path = line[3:]
    if ' -> ' in path:
        path = path.rsplit(' -> ', 1)[1]
    return path


def dirty_worktrees(repo: Path) -> list[DirtyWorktree]:
    """Worktrees other than `repo` itself that have uncommitted changes.

    `unmerged_non_document_commits` above only sees committed work -- a
    worktree with edits still sitting in its index or working tree does not
    exist as far as this module is concerned, and a killed leg can leave
    exactly that behind (`session-workflow/issues/193`〈缺口 B〉). This asks a
    different question of the same worktree list `_worktrees` already derives
    from `git worktree list --porcelain`, one `git status --porcelain` per
    worktree rather than one per branch, because "is this tree dirty" does
    not care what branch is checked out.

    Reports counts only. Whether the changes are worth keeping is a human
    judgement this deliberately does not make (`193`〈明確不要做的〉5) -- the
    same restraint `unmerged_non_document_commits` already applies to
    committed work.
    """
    listing = _git(repo, 'worktree', 'list', '--porcelain')
    if listing is None:
        return []
    paths = [Path(line.removeprefix('worktree '))
             for line in listing.splitlines() if line.startswith('worktree ')]
    out: list[DirtyWorktree] = []
    for path in paths:
        if path == repo:
            continue
        status = _git(path, 'status', '--porcelain')
        if not status:
            continue
        lines = [line for line in status.splitlines() if line.strip()]
        if not lines:
            continue
        non_document = sum(1 for line in lines if not is_document_path(_status_path(line)))
        out.append(DirtyWorktree(path, len(lines), non_document))
    return out


def format_report(commits: list[UnmergedCommit]) -> str:
    lines: list[str] = []
    for item in commits:
        lines.append(f'{item.worktree} [{item.branch}] {item.sha}')
        for path in item.paths:
            lines.append(f'  {path}')
    return '\n'.join(lines)


def main() -> int:
    repo = repo_root()
    commits = unmerged_non_document_commits(repo)
    if commits:
        print(format_report(commits))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
