#!/usr/bin/env python3
#: role: lib
"""Where the protocol's tickets actually live: the transport branch, in git."""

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
    """The branch the *main* worktree has checked out."""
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
    """The committed content of one ticket, or None if it is unreadable."""
    try:
        return _git(repo, 'show', f'{branch}:{path}')
    except NoTransportBranch:
        return None


def uncommitted_tickets(repo: Path) -> list[str]:
    """Ticket files whose working copy differs from what is committed."""
    porcelain = _git(repo, 'status', '--porcelain', '-z', '--', '.scratch')
    records = [record for record in porcelain.split('\0') if record]
    out: list[str] = []
    index = 0
    while index < len(records):
        code, path = records[index][:2], records[index][3:]
        index += 1
        if code[:1] in ('R', 'C'):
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
