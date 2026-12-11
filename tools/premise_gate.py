#!/usr/bin/env python3
#: usage: ./.protocol/tools/premise_gate.py <票檔>
#: role: cli, lib
"""Share push_one's heading-only premise check and v2 section gate."""
from __future__ import annotations

import re
import sys
from pathlib import Path

REQUIRED_SECTIONS = ('問題', '前提查證', 'Decision', '驗收條件', '明確不要做的')
COLD_READ_LEVELS = ('L2', 'L3')


def has_premise(text: str) -> bool:
    return re.search(r'^## 前提查證', text, re.MULTILINE) is not None


def _header(text: str) -> str:
    return re.split(r'^# ', text, maxsplit=1, flags=re.MULTILINE)[0]


def template_version(text: str) -> str | None:
    m = re.search(r'^Template:\s*(\S+)', _header(text), re.MULTILINE)
    return m.group(1) if m else None


def section_body(text: str, name: str) -> str | None:
    m = re.search(rf'^## {re.escape(name)}(?=$|[\s（(])[^\n]*', text, re.MULTILINE)
    if not m:
        return None
    rest = text[m.end():]
    next_h = re.search(r'^## ', rest, re.MULTILINE)
    raw = rest[:next_h.start()] if next_h else rest
    cleaned = re.sub(r'<!--.*?-->', '', raw, flags=re.DOTALL)
    lines = [line for line in cleaned.splitlines() if line.strip()]
    return '\n'.join(lines)


def spec_problems(text: str) -> list[str]:
    problems: list[str] = []
    bodies: dict[str, str | None] = {}
    for name in REQUIRED_SECTIONS:
        body = section_body(text, name)
        bodies[name] = body
        if body is None:
            problems.append(f'缺「## {name}」')
        elif not body:
            problems.append(f'「## {name}」是空的')

    decision_body = bodies['Decision']
    if decision_body:
        last_line = decision_body.splitlines()[-1].strip()
        if last_line != '未裁事項：無':
            problems.append('Decision 最後一行不是「未裁事項：無」（有未裁事項的票留 needs-triage）')

    dont_body = bodies['明確不要做的']
    if dont_body and re.fullmatch(r'(?:[-*]\s+)?無', dont_body.strip()):
        problems.append('「明確不要做的」只寫「無」，要寫「無：<理由>」')

    if template_version(text) == 'v2':
        level_m = re.search(r'^Level:\s*(L\d)', _header(text), re.MULTILINE)
        if level_m and level_m.group(1) in COLD_READ_LEVELS:
            cr_body = section_body(text, '冷讀')
            if cr_body is None:
                problems.append('L2／L3 票缺「## 冷讀」')
            elif not cr_body:
                problems.append('「## 冷讀」是空的')

    return problems


def main() -> int:
    path = Path(sys.argv[1])
    if has_premise(path.read_text(encoding='utf-8')):
        return 0
    print(f'{path}: 沒有「## 前提查證」那一節', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
