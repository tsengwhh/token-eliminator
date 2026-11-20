#: role: lib
"""Locate the per-run state shared by PUSH tools."""

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import os

from repo_scope import repo_scope_id


#: Where `push_one.sh` keeps its per-run state. Read from the same environment it
#: writes from, so a test can point both at a `tmp_path` without either side
#: knowing (`session-workflow/issues/79`).
def push_state_dir(repo: Path) -> Path:
    override = os.environ.get('CLAUDE_PUSH_STATE_DIR')
    if override:
        return Path(override)
    runtime = os.environ.get('XDG_RUNTIME_DIR') or '/tmp'
    return Path(runtime.rstrip('/')) / f'claude-push-one-{repo_scope_id(repo)}'
