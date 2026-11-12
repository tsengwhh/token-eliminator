#!/usr/bin/env python3
#: role: lib
"""Two roots that used to be one: where the protocol's own files are, and where
the repo being worked on is.

`session-workflow/issues/429`. Tools used to take `Path(__file__)` two levels up
as "the repo", which held while the tools lived inside the repo. Once the
protocol is mounted elsewhere, that path names the protocol, not the repo, and
`.scratch/`, `.protocol.json`, `CLAUDE.md` and `.git` are all looked up in the
wrong place.

`core_root()` is for `tools/`, `docs/agents/`, `.claude/agents/`, `MANIFEST`,
`install.sh`. `repo_root()` is for everything else. With `PROTOCOL_REPO_ROOT`
unset the two are the same directory, which is the only case that exists today.

Deliberately reads no cwd and runs no git: an "auto-detect" here would be a
silent wrong answer in precisely the layout this exists for.
"""
import os
from pathlib import Path


def core_root() -> Path:
    return Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    override = os.environ.get('PROTOCOL_REPO_ROOT')
    if override:
        return Path(override).resolve()
    return core_root()
