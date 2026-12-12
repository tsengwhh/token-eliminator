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


import importlib.util
import re
import sys
from pathlib import Path

from file_length_limits import FILE_LENGTH_BASELINE, count_lines, default_limit_for
from premise_drift import drift
from related_tests import related_changes
from ticket_level import estimate, header_level, summary
from touches import declared

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()

HEADROOM_WARN_LINES = 20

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


def headroom(
    root: Path, paths: list[str], baseline: dict[str, int]
) -> list[tuple[str, int, int, bool]]:
    rows: list[tuple[str, int, int, bool]] = []
    for p in paths:
        default_limit = default_limit_for(p)
        if default_limit is None:
            continue
        target = root / p
        if not target.is_file():
            continue
        actual = count_lines(target)
        allowed = baseline.get(p, default_limit)
        tight = allowed - actual < HEADROOM_WARN_LINES
        rows.append((p, actual, allowed, tight))
    return rows


def doubles(root: Path, paths: list[str]) -> list[tuple[str, int]]:
    tool_mods = [
        (p, Path(p).stem)
        for p in paths
        if Path(p).parts and Path(p).parts[0] == 'tools' and Path(p).suffix == '.py'
    ]
    tests_dir = root / 'tests'
    if not tool_mods or not tests_dir.is_dir():
        return []
    touched = set(paths)
    patterns = [
        (
            p,
            re.compile(
                rf'(?:\bimport\s+(?:[\w.]+\.)?{re.escape(mod)}\b'
                rf'|\bfrom\s+(?:[\w.]+\.)?{re.escape(mod)}\s+import\b'
                rf'|import_module\(\s*[\'"](?:[\w.]+\.)?{re.escape(mod)}[\'"])'
            ),
        )
        for p, mod in tool_mods
    ]
    found: list[tuple[str, int]] = []
    for test_file in sorted(tests_dir.rglob('*.py')):
        rel = test_file.relative_to(root).as_posix()
        if rel in touched:
            continue
        text = test_file.read_text(encoding='utf-8', errors='replace')
        patch_count = text.count('monkeypatch.setattr') + text.count('mock.patch')
        if patch_count == 0:
            continue
        if any(p in text or pat.search(text) for p, pat in patterns):
            found.append((rel, patch_count))
    return found


def tla_drift(
    root: Path, paths: list[str]
) -> tuple[str, list[str], dict[str, object] | None]:
    coverage_path = root / 'spec/tla/coverage.yaml'
    checker_path = root / 'spec/tla/check_drift.py'
    if not (coverage_path.is_file() and checker_path.is_file()):
        return ('absent', [], None)
    spec = importlib.util.spec_from_file_location('_tla_check_drift', checker_path)
    if spec is None or spec.loader is None:
        return ('absent', [], None)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    coverage = module.load_coverage(coverage_path)
    status, matched = module.evaluate_drift(coverage, paths)
    return (status, matched, coverage)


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
    print('\n行數餘裕（只警告）')
    if not (root / 'tests/test_file_length_ratchet_lint.py').is_file():
        print('（本 repo 沒有行數棘輪）')
    else:
        hr = headroom(root, paths, FILE_LENGTH_BASELINE)
        for p, actual, allowed, tight in hr:
            print(f'{p}：{actual}／{allowed}，剩 {allowed - actual}')
            if tight:
                print(f'警告：{p} 餘裕不到 {HEADROOM_WARN_LINES} 行，Decision 要寫明新程式放在哪個檔；不可放寬棘輪')
        if not hr:
            print('（無）')
    print('\n會受介面改動影響的測試替身（只提示）')
    dbl = doubles(root, paths)
    for test_path, count in dbl:
        print(f'{test_path}：替換 {count} 處')
    if dbl:
        print('Decision 改介面時，逐檔寫明「准改替身、不改斷言」或「不准改」')
    else:
        print('（無）')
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
    print('\nTLA+ 模型漂移提示（只提示，不阻擋）')
    tla_status, tla_matched, tla_cov = tla_drift(root, paths)
    if tla_status == 'absent':
        print('（本 repo 沒有 TLA+ 覆蓋清單）')
    elif tla_status == 'drift' and tla_cov is not None:
        model = tla_cov['model']
        tla = tla_cov['tla']
        print(
            f"{model}（{tla}）：Touches 命中覆蓋檔 {', '.join(tla_matched)}，"
            f'同步檢查模型並重跑 ./spec/tla/run_tlc.sh {tla}'
        )
    else:
        print('（無）')
    print('\n前提查證之後的改動（只警告）')
    sha, count, commits = drift(root, text, paths)
    if sha is None:
        print('前提查證沒寫 sha，無法判斷是否過期')
    elif count < 0:
        print(f'前提查證的 sha {sha} 在本 repo 找不到，無法判斷是否過期')
    elif count == 0:
        print('（無）')
    else:
        print(f'警告：前提查證 {sha} 之後 Touches 被改過 {count} 次，引用行號前先重讀：')
        for line in commits:
            print(line)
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
