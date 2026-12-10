#!/usr/bin/env python3
#: role: lib
"""Commit a killed PUSH leg's uncommitted work on its own branch (issues/861)."""
from __future__ import annotations

import subprocess
import sys


def salvage_wip(repo: str, branch: str, reason: str, run_id: str) -> str:
    """Commit a killed leg's uncommitted work (excluding .scratch/) on its own branch; '' when nothing done."""
    def git(cwd: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True)
    try:
        listing = git(repo, 'worktree', 'list', '--porcelain')
        if listing.returncode != 0:
            return ''
        wt = ''
        current = ''
        for line in listing.stdout.splitlines():
            if line.startswith('worktree '):
                current = line[len('worktree '):]
            elif line == f'branch refs/heads/{branch}':
                wt = current
                break
        if not wt:
            return ''
        if git(wt, 'add', '-A', '--', '.', ':(exclude).scratch').returncode != 0:
            print(f'salvage: git add failed in {wt}', file=sys.stderr)
            return ''
        if git(wt, 'diff', '--cached', '--quiet').returncode == 0:
            return ''
        done = git(wt, 'commit', '-q', '--no-verify', '-m', f'wip(killed): {reason} {run_id}')
        if done.returncode != 0:
            print(f'salvage: git commit failed in {wt}: {done.stderr.strip()}', file=sys.stderr)
            return ''
        return git(wt, 'rev-parse', 'HEAD').stdout.strip()
    except OSError as exc:
        print(f'salvage: {exc}', file=sys.stderr)
        return ''
