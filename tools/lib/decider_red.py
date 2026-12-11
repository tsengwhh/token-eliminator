"""Red-ticket classification, event text, and bounded verifier waiting."""
#: role: lib
# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import os

from board_model import header_value

RED_WAIT_SECONDS_DEFAULT = 1800


def _red_wait_seconds() -> float:
    try:
        return float(os.environ.get('CLAUDE_DECIDER_RED_WAIT_SECONDS') or RED_WAIT_SECONDS_DEFAULT)
    except ValueError:
        return float(RED_WAIT_SECONDS_DEFAULT)


def red_open_deferred(trunk: dict, culprit: str, now: float, since: dict[str, float]) -> bool:
    """Wait for the verifier after master advances, bounded by elapsed time."""
    ahead = trunk.get('red_ahead') or 0
    if not trunk.get('verifier_armed') or ahead <= 0:
        since.pop(culprit, None)
        return False
    started = since.setdefault(culprit, now)
    return now - started < _red_wait_seconds()


def is_red_ticket(repo: Path, ticket: str) -> bool:
    try:
        text = (repo / ticket).read_text(encoding='utf-8')
    except OSError:
        return False
    return bool(header_value(text, 'Red'))


def red_prompt(trunk: dict, culprit: str) -> str:
    return ('事件：trunk 紅，沒有票指名 culprit\n'
                       f"culprit: {culprit} {trunk['culprit_subject']}\n"
                       + '\n'.join(trunk['red_tests']) + '\n'
                       '依 .protocol/docs/agents/integration.md〈master 紅了〉開票指名 culprit 前 7 碼；\n'
                       '開的票票頭要有 Red: <culprit 前 7 碼>（看板與派工器只認這個）。\n'
                       '開完跑 ./.protocol/tools/services.sh start 讓驗證者重新驗。\n')
