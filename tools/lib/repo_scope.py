#!/usr/bin/env python3
#: role: lib
"""The one derivation of `repo_scope_id`: repo root -> twelve hex characters."""

from __future__ import annotations

import functools
import hashlib
import subprocess
import sys
from pathlib import Path


def repo_scope_id(repo: Path | str) -> str:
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
