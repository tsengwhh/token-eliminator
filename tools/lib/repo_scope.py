#!/usr/bin/env python3
#: role: lib
"""The one derivation of `repo_scope_id`: repo root -> twelve hex characters.

`tools/lib/repo_lock_scope.sh`'s bash `repo_scope_id`, `tools/board.py`'s
`_repo_scope_id` and `tools/lib/record_decider.py`'s `repo_scope_id` used to be
three separate copies of this formula, and they drifted apart once already
(`session-workflow/issues/167` fixed two of the three and left the third on
the old formula -- `session-workflow/issues/172` is that drift, priced at two
legs, $7.40). This module is now the only place the hash is computed; every
other caller shells into or imports this one.

`--git-common-dir`'s parent is the anchor, not the path given, so a worktree
and its main tree agree: a main tree is its own `--git-common-dir` parent, so
its id is unchanged by this. Outside a git repo (or if `git` is unavailable),
fall back to hashing the resolved path itself -- the pre-`issues/167` formula,
kept so nothing already on disk becomes an orphaned state dir.

Run directly, for the bash side:

    python3 repo_scope.py <repo>   -> prints the twelve hex characters
"""

from __future__ import annotations

import functools
import hashlib
import subprocess
import sys
from pathlib import Path


def repo_scope_id(repo: Path | str) -> str:
    # `issues/565`: cached per resolved path -- one snapshot asked 15 times.
    return _repo_scope_id(str(Path(repo).resolve()))


@functools.lru_cache(maxsize=None)
def _repo_scope_id(repo_path: str) -> str:
    repo = Path(repo_path)
    result = subprocess.run(
        ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        cwd=repo, capture_output=True, text=True, timeout=10,
    )
    if result.returncode == 0 and result.stdout.strip():
        anchor = Path(result.stdout.strip()).parent.resolve()
    else:
        anchor = repo.resolve()
    return hashlib.sha256(str(anchor).encode()).hexdigest()[:12]


if __name__ == '__main__':
    print(repo_scope_id(sys.argv[1]))
