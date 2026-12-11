#!/usr/bin/env python3
#: usage: ./.protocol/tools/ticket_preflight.py <票檔>
#: role: cli
"""List the guards a ticket's declared changes will meet (issues/298)."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import sys
from pathlib import Path

from related_tests import related_changes
from ticket_level import estimate, header_level, summary
from touches import declared

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()

ARCHITECTURE_SECTIONS: dict[str, str] = {
    'premise_gate': '§4',
    'review_policy': '§1、§2',
    'push_driver': '§0、§1、§3、§6、§7',
    'close_reproduced': '§0、§1、§2、§3、§4、§7',
    'trunk_verify': '§0、§1、§3、§7、§11',
}


def _test_file_limit() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'hooks'))
    try:
        import push_suite_guard
    except ImportError:
        return 30
    return getattr(push_suite_guard, 'PUSH_TEST_FILE_LIMIT', 30)


def preflight(ticket: Path, root: Path = ROOT) -> int:
    text = ticket.read_text(encoding='utf-8')
    paths = declared(root, str(ticket))
    rows = [('M' if (root / path).exists() else 'A', path) for path in paths]
    tests = [name for name in related_changes(rows, root) if name not in paths]
    new_tools = [path for status, path in rows if status == 'A'
                 and Path(path).parent == Path('tools')
                 and Path(path).suffix in ('.py', '.sh')]
    exclusions = '\n'.join(
        section for section in re.split(r'^##\s+', text, flags=re.MULTILINE)[1:]
        if section.splitlines()[0].strip() == '明確不要做的'
    )
    conflicts = [name for name in ('CLAUDE.md', 'docs/agents/tools.md')  # mount-literal
                 if new_tools and name in exclusions]

    print('合併前會跑的相關測試')
    print('\n'.join(tests) if tests else '（無）')
    print('\n新工具要登記用法')
    for path in new_tools:
        print(f'{path}：CLAUDE.md 要有它的 #: usage: 字串（rulebook_drift.py）；'
              '.protocol/docs/agents/tools.md 要登記。')
    if not new_tools:
        print('（無）')
    est = estimate(ticket, root)
    print('\n估算等級（唯讀，只警告）')
    print(summary(est))
    declared_level = header_level(ticket)
    if est.level == 'L4':
        print('警告：估算為 L4，應拆票，不要以 ready-for-agent 直接派工')
    if declared_level and declared_level != est.level:
        print(f'警告：票頭 Level: {declared_level} 與估算 {est.level} 不一致')
    limit = _test_file_limit()
    if len(tests) > limit:
        print(f'警告：相關測試共 {len(tests)} 檔超過合併前上限 {limit}，'
              f'合併前僅跑前 {limit} 檔，建議拆票或於驗收點名關鍵測試')
    drift_hints = [
        (path, ARCHITECTURE_SECTIONS[Path(path).stem])
        for path in paths
        if Path(path).stem in ARCHITECTURE_SECTIONS
    ]
    print('\n文件漂移提示（只提示，不阻擋）')
    for path, sections in drift_hints:
        print(f'{path}：同步檢查 .protocol/docs/agents/architecture.md 的 {sections}')
    if not drift_hints:
        print('（無）')
    print('\n與「明確不要做的」衝突')
    for name in conflicts:
        print(f'衝突：{name}')
    if not conflicts:
        print('（無）')
    return 1 if conflicts else 0


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print('usage: ./.protocol/tools/ticket_preflight.py <票檔>', file=sys.stderr)
        return 2
    try:
        return preflight(Path(argv[0]).resolve())
    except (OSError, UnicodeError) as exc:
        print(f'無法讀取票檔：{exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
