#: role: lib
#: usage: Imported by decider_red and decider_budget to commit a single main-tree ticket file or restore it on failure.
"""Commit a single ticket file on the main tree, or restore it cleanly on failure."""
# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import subprocess


def commit_or_restore(repo: Path, rel: str, before: str, message: str) -> str | None:
    """Stage and commit `rel` on `repo`; on failure restore `before` and unstage `rel`."""
    steps = (
        ('git add', ['git', 'add', '--', rel]),
        ('git commit', ['git', 'commit', '-m', message, '--only', '--', rel]),
    )
    for step, cmd in steps:
        res = subprocess.run(cmd, cwd=repo, capture_output=True, text=True)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip()[-200:]
            (repo / rel).write_text(before, encoding='utf-8')
            subprocess.run(['git', 'reset', '-q', '--', rel], cwd=repo, capture_output=True, text=True)
            return f'{step} 失敗（{rel}）：{detail}'
    return None
