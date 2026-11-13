#!/usr/bin/env python3
#: role: lib
"""Two roots that used to be one: where the protocol's own files are, and where
the repo being worked on is.

`session-workflow/issues/429`. Tools used to take `Path(__file__)` two levels up
as "the repo", which held while the tools lived inside the repo. Once the
protocol is mounted elsewhere, that path names the protocol, not the repo, and
`.scratch/`, `.protocol.json`, `CLAUDE.md` and `.git` are all looked up in the
wrong place.

`core_root()` pins code to a version. Marked version directories discover the
consumer from cwd; explicit overrides always win. Unmarked checkouts keep the
historical core-root default.
"""
import os
import subprocess
import sys
from pathlib import Path


def core_root() -> Path:
    return Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    override = os.environ.get('PROTOCOL_REPO_ROOT')
    if override:
        return Path(override).resolve()
    core = core_root()
    if (core / '.protocol-core').is_file():
        result = subprocess.run(['git', '-C', os.getcwd(), 'rev-parse', '--show-toplevel'],
                                capture_output=True, text=True)
        if result.returncode != 0:
            print('不在任何 git repo 裡，協定不知道要服務哪個 repo', file=sys.stderr)
            raise SystemExit(2)
        return Path(result.stdout.strip()).resolve()
    return core
