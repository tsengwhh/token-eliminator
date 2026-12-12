#: role: lib
#: usage: Imported by ticket_preflight and test_file_length_ratchet_lint for file length ratchet limits.
"""Shared file length ratchet limits and line counting helpers."""
from __future__ import annotations

from pathlib import Path

TOOLS_MAX_LINES = 800
TESTS_MAX_LINES = 650

FILE_LENGTH_BASELINE: dict[str, int] = {
    'tests/test_board_serve.py': 1235,
    'tests/test_decider_loop.py': 1307,
    'tests/test_integrate_post_merge.py': 1264,
    'tests/test_push_driver.py': 775,
    'tests/test_push_driver_dispatches_ready.py': 798,
    'tests/test_push_one_runs_one_stage_once.py': 2189,
    'tests/test_services_sh.py': 1084,
    'tests/test_trunk_verify.py': 1667,
    'tools/board.py': 891,
    'tools/board_serve.py': 1333,
    'tools/decider_loop.py': 1069,
    'tools/hooks/kill_guard.py': 927,
    'tools/lib/board_model.py': 1675,
    'tools/push_driver.py': 1247,
    'tools/push_one.sh': 1169,
}


def default_limit_for(rel_path: str) -> int | None:
    path = Path(rel_path)
    if not path.parts:
        return None
    if path.parts[0] == 'tools' and path.suffix in ('.py', '.sh'):
        return TOOLS_MAX_LINES
    if path.parts[0] == 'tests' and path.suffix == '.py':
        return TESTS_MAX_LINES
    return None


def count_lines(path: Path) -> int:
    return len(path.read_text(encoding='utf-8', errors='replace').splitlines())
