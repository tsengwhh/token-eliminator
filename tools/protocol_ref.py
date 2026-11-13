#!/usr/bin/env python3
#: role: lib
"""Where the protocol's tickets actually live: the transport branch, in git.

`session-workflow/issues/50`. The inbox used to read the main tree's working
copy, so the decider saving a file was the decider publishing it -- and an
implementer, who opens a worktree off the transport branch, read something else.
Nothing on either side could tell. It cost a whole ticket once (`training-system/
issues/03`, worked to completion against a draft that was never committed).

Two properties this module exists to hold:

**The branch is derived, never hard-coded.** A hard-coded `master` is a silent
wrong answer on a repo that names it differently, and silence is the one outcome
this defect cannot afford a second time.

**There is no fallback to the working tree.** A `except: read the file instead`
would make the whole fix inoperative in precisely the state it was written for,
and it would do it quietly. Callers get an exception and are expected to die on
it loudly.
"""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import subprocess
from pathlib import Path
from protocol_roots import repo_root  # noqa: E402


class NoTransportBranch(RuntimeError):
    """The repo cannot say which branch carries the protocol."""


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ['git', '-C', str(repo), *args], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise NoTransportBranch(
            f'git {" ".join(args)} failed in {repo}: {result.stderr.strip()}'
        )
    return result.stdout


def transport_branch(repo: Path) -> str:
    """The branch the *main* worktree has checked out.

    Not `HEAD`: inside a worktree that is the worktree's own branch, so the same
    command would answer differently depending on where it ran -- and this repo
    has been bitten by cwd-dependent answers often enough that `CLAUDE.md` has a
    section of them. The main worktree's HEAD is the right question because
    `CLAUDE.md` pins it: the main tree always sits on the transport branch, and
    that is what every other session reads.

    Read from the common git dir's own HEAD file rather than through a git
    command, because every `git symbolic-ref`-style command answers for the
    worktree it is run in.
    """
    common = _git(repo, 'rev-parse', '--git-common-dir').strip()
    if not common:
        raise NoTransportBranch(f'{repo} has no git common dir')
    common_dir = Path(common)
    if not common_dir.is_absolute():
        common_dir = (repo / common_dir).resolve()
    try:
        head = (common_dir / 'HEAD').read_text().strip()
    except OSError as exc:
        raise NoTransportBranch(f'cannot read {common_dir / "HEAD"}: {exc}') from exc
    if not head.startswith('ref: refs/heads/'):
        # Detached. Deliberately fatal: there is no branch for other sessions to
        # read, so any answer this module gave would be about nobody's inbox.
        raise NoTransportBranch(f'the main worktree is not on a branch: {head!r}')
    return head[len('ref: refs/heads/'):]


def ticket_paths(repo: Path, branch: str) -> list[str]:
    """Repo-relative paths of every ticket file on `branch`."""
    listing = _git(repo, 'ls-tree', '-r', '--name-only', branch, '--', '.scratch')
    return sorted(
        line for line in listing.split('\n')
        if line.endswith('.md') and '/issues/' in line
    )


def ticket_text(repo: Path, branch: str, path: str) -> str | None:
    """The committed content of one ticket, or None if it is unreadable.

    Unreadable reads as absent, the same rule the claim record and the fired
    trace already follow: a ticket nobody can read routes to nobody, which is
    the safe direction -- `QUEUE.md` is the mechanism, waking is the convenience.
    """
    try:
        return _git(repo, 'show', f'{branch}:{path}')
    except NoTransportBranch:
        return None


def uncommitted_tickets(repo: Path) -> list[str]:
    """Ticket files whose working copy differs from what is committed.

    The writing-side counterpart to reading from the branch: once an unpublished
    edit is invisible to the notification path, something has to say so to the
    person who made it. `check_queue.py` says it already -- but nothing runs
    `check_queue.py` automatically, which is why `stop_gate.sh` asks this.
    """
    # `-z`, not plain `--porcelain`: git *quotes* any path it thinks is unusual
    # -- non-ASCII always, and a space even under `core.quotePath=false`. A
    # quoted path ends in `"`, so an `.endswith('.md')` test drops it and this
    # function returns nothing, which the gate reads as "clean". That is the
    # silent shape this whole ticket is about, reproduced inside the guard
    # against it. `-z` is the one output form git never quotes.
    porcelain = _git(repo, 'status', '--porcelain', '-z', '--', '.scratch')
    records = [record for record in porcelain.split('\0') if record]
    out: list[str] = []
    index = 0
    while index < len(records):
        code, path = records[index][:2], records[index][3:]
        index += 1
        if code[:1] in ('R', 'C'):
            # A rename emits the new name, then the old one as its own record.
            # The new name is the file that needs committing; the old one is
            # not a file any more.
            index += 1
        if path.endswith('.md') and '/issues/' in path:
            out.append(path)
    return sorted(out)


if __name__ == '__main__':
    import sys
    repo = repo_root()
    if '--branch' in sys.argv[1:]:
        print(transport_branch(repo))
    elif '--reflog-path' in sys.argv[1:]:
        # For `inbox_watch.sh`: the file git touches on every commit to the
        # transport branch, whether the ref is loose or packed.
        common = _git(repo, 'rev-parse', '--git-common-dir').strip()
        common_dir = Path(common)
        if not common_dir.is_absolute():
            common_dir = (repo / common_dir).resolve()
        print(common_dir / 'logs' / 'refs' / 'heads' / transport_branch(repo))
    elif '--uncommitted' in sys.argv[1:]:
        for path in uncommitted_tickets(repo):
            print(path)
    else:
        print('usage: protocol_ref.py --branch | --reflog-path | --uncommitted', file=sys.stderr)
        raise SystemExit(2)
