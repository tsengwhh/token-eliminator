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


from ticket_header import MERGEABLE_LEG_STAGES

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from protocol_roots import repo_root  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from protocol_config import configured  # noqa: E402
except ImportError:
    def configured(key, default):  # type: ignore[misc]
        return default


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
    """A trailing `/` in an entry means prefix; anything else means exact path."""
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


NO_WORKTREE = Path('（無樹）')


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
    """Return commits in worktree branches that are not reachable from master."""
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
            continue
        commits = _git(repo, 'rev-list', f'{master}..{branch}')
        if commits is None:
            continue
        for sha in commits.splitlines():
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
    """One entry per branch -- its newest *non-document* commit."""
    seen: set[str] = set()
    tips: list[UnmergedCommit] = []
    for commit in commits:
        if commit.branch in seen:
            continue
        seen.add(commit.branch)
        tips.append(commit)
    return tips


def branch_tip(repo: Path, branch: str) -> str | None:
    """The sha `git merge --ff-only <branch>` would move master to."""
    out = _git(repo, 'rev-parse', branch)
    return out.strip() if out else None


def branch_stat_summary(repo: Path, branch: str) -> str | None:
    """`git diff --stat`'s trailing summary for a whole branch against master,
    the branch-level summary for the routing note
    (`issues/168`〈Decision 三〉①: once the note is one line per branch, the"""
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
    passes that trivially (`170`'s fifth leg, subject `... (WIP, issue-170)`,"""
    out = _git(repo, 'log', '-1', '--format=%s', sha)
    return out.strip() if out else ''


def branch_touches_tests(repo: Path, branch: str) -> bool:
    """Whether this branch's diff against master touches anything under
    `tests/` -- `session-workflow/issues/175`: red-green requires a failing
    test before the fix, and a branch with no `tests/` diff cannot have"""
    out = _git(repo, 'diff', '--name-only', f'master...{branch}')
    if not out:
        return False
    return any(path.startswith('tests/') for path in out.splitlines())


def verify_result(repo: Path, sha: str) -> str:
    """Run `make verify-steps` against a stranded commit, for `session-workflow/
    issues/168`〈leg 5〉's routing note: a leg killed by the budget wall can
    have finished cleanly (`166`'s second leg, verified fine) or died mid-edit"""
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


def ticket_stage_slug(ticket: str, stage: str) -> str:
    return f'{ticket}-{stage}'.replace('/', '-').replace('.', '-')


_LEG_STAGES = MERGEABLE_LEG_STAGES


def branch_slug(branch: str) -> str | None:
    """The `<slug>` in a push-derived branch `push/<slug>/<run_id>`."""
    parts = branch.split('/', 2)
    if len(parts) != 3 or parts[0] != 'push':
        return None
    return parts[1]


_FIX_BRANCH = re.compile(r'fix-(\d+)')


def fix_branch_number(branch: str) -> str | None:
    match = _FIX_BRANCH.fullmatch(branch)
    return match.group(1) if match else None


def commits_for_ticket(commits: list[UnmergedCommit], ticket: str) -> list[UnmergedCommit]:
    """Filter an already-scanned list down to one ticket's own branches."""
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
    ticket (`session-workflow/issues/168`〈Decision 二〉③, choosing "at least"""
    return [commit for commit in commits
            if branch_slug(commit.branch) is None
            and fix_branch_number(commit.branch) is None]


def unmerged_commits_for_ticket(repo: Path, ticket: str) -> list[UnmergedCommit]:
    """Non-document commits on a branch this ticket's `implement`/`review` leg
    derived, per `issues/146`'s naming -- and not on any other unmerged branch."""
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
    """Worktrees other than `repo` itself that have uncommitted changes."""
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
