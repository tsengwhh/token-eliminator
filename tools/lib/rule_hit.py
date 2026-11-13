#!/usr/bin/env python3
#: role: lib
"""Append one line when a mechanical check actually stops or warns someone.

Why this exists: `docs/agents/cross-session-decisions.md` schedules a review of
the protocol rules around 2026-08-14, and the only subtraction criterion anyone
wrote down is "drop whichever rule never caught anything". Nobody was collecting
that. `CLAUDE.md` went from 201 lines to 496 in a week, so on 08-14 the choice
would have been made from memory -- the method this repo trusts least.

`tools/board.py` used to print a 7-day lookback over this log (`issues/68`).
2026-08-17 dropped that display: `CLAUDE.md` line 369 later ruled that hit
counts cannot decide whether a rule stays or goes -- "never violated" and
"never useful" look identical in this data -- which is exactly the criterion
this file's display existed to serve (`session-workflow/issues/117`). The log
itself stays. Its purpose narrowed from "feed a board section" to "answer one
grep about one guard" (`grep <code> .scratch/rule-hits.log`), which is still
the only answer to "has this guard ever caught anyone".

What is deliberately *not* recorded (session-workflow/issues/13):

* Not every call, only the firings. A file that grows on every green run is a
  file nobody reads by the end of the week, and then the criterion fails again
  for a second reason. `check_queue.py` running clean must leave no trace.
* No content: no ticket titles, no message bodies, no paths. A stable short code
  plus a timestamp answers "did this ever catch anything", and nothing else is
  needed to answer it.
* Not tools that only *display*. `roster.py` reports a standing condition and
  blocks nothing, so "has it ever caught something" has no answer for it -- and
  logging it would write the same line every time anyone ran the diagnostic
  (issues/13 Decision, and issues/14 for why the freeze does not apply here).

Writing must never affect the check that called it. Every failure here is
swallowed: an observer that can block work is an observer the next person rips
out.

**Any verification -- automated or by hand -- must go through `RULE_HIT_LOG`.
The real log accepts real firings only.** `tests/conftest.py` already redirects
every test, but the hole this closes was opened by hand: staging a broken
`Owner:` to watch a line appear leaves a synthetic hit that nothing in the file
distinguishes from a real one, and the 2026-08-14 review would read it as "this
rule saved someone". A fabricated measurement is worse than a thin one because
it is not auditable (issues/13 Review; same shape as `COACH.md` §13's "a default
is not a measurement").
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import os
import sys
from datetime import datetime
from pathlib import Path
from protocol_roots import repo_root  # noqa: E402

#: Where to write instead of the repo's log. Set by `tests/conftest.py` for every
#: test, because a test that exercises a guard would otherwise append a fake
#: firing to real evidence -- which is worse than no evidence, since the 08-14
#: review cannot tell the two apart. An environment variable rather than a
#: monkeypatch: the shell callers need the same seam, and it removes any question
#: of fixture ordering.
ENV_OVERRIDE = 'RULE_HIT_LOG'

HEADER = (
    '# 有機械後盾的檢查「實際擋下或警告」的那一刻，一行一次。格式：時間\\t工具\\t代號\n'
    '# 由 .protocol/tools/lib/rule_hit.py 寫入，只在觸發時 append，全綠的執行不留下任何一行。\n'
    '# 用途：2026-08-14 的協定規則回看（判準是「哪一條從來沒攔下任何東西」），\n'
    '# 以及 session-workflow/issues/12 的退役判斷（常攔到 = 官方沒在做這件事）。\n'
    '# 合併衝突時**兩邊都留**——這是 append-only 的證據，不是狀態。\n'
)


def _repo_root() -> Path:
    """The main tree, even when called from inside a worktree.

    A worktree's `.git` is a file pointing at `<main>/.git/worktrees/<name>`.
    Following it keeps every session appending to one file; anchoring on
    `__file__` instead would scatter the evidence across trees and lose whatever
    sat in a worktree that got removed before its commit -- which is precisely
    the data this file exists to accumulate.
    """
    here = repo_root()
    dotgit = here / '.git'
    try:
        if dotgit.is_file():
            gitdir = dotgit.read_text().split('gitdir:', 1)[1].strip()
            return Path(gitdir).parent.parent.parent
    except (OSError, IndexError):
        pass  # fall back to this tree; a scattered log beats no log
    return here


def log_path() -> Path:
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        return Path(override)
    return _repo_root() / '.scratch' / 'rule-hits.log'


def record(tool: str, code: str) -> None:
    """Append one firing. Never raises."""
    try:
        path = log_path()
        stamp = datetime.now().astimezone().isoformat(timespec='seconds')
        # One `write` of a short line under O_APPEND is atomic on Linux, so
        # concurrent sessions cannot interleave halves of a line. No lock: a lock
        # here could block a check, and the whole point is that it cannot.
        with path.open('a', encoding='utf-8') as handle:
            if path.stat().st_size == 0:
                handle.write(HEADER)
            handle.write(f'{stamp}\t{tool}\t{code}\n')
    except Exception:  # noqa: BLE001 -- see module docstring
        pass


def main() -> int:
    """CLI form for the shell callers: `rule_hit.py <tool> <code>`."""
    if len(sys.argv) != 3:
        return 0  # silence is the contract even when misused
    record(sys.argv[1], sys.argv[2])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
