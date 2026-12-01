#!/usr/bin/env python3
#: role: lib
"""Read-only ticket level estimate (issues/682)."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import fnmatch
import re
from typing import NamedTuple

import ticket_header
from protocol_config import configured
from touches import declared

from protocol_roots import repo_root  # noqa: E402
ROOT = repo_root()

EXCLUDED_PREFIXES = ('.scratch/', 'docs/', 'tests/')
LANGUAGES = {
    '.py': 'python', '.sh': 'shell', '.bash': 'shell', '.js': 'javascript',
    '.jsx': 'javascript', '.ts': 'typescript', '.tsx': 'typescript',
    '.go': 'go', '.rs': 'rust', '.c': 'c', '.h': 'c', '.cpp': 'cpp',
    '.java': 'java', '.rb': 'ruby', '.css': 'css', '.html': 'html',
    '.sql': 'sql',
}
DEFAULT_THRESHOLDS = {
    'l4_mod': 3, 'l4_lang': 2, 'l4_acceptance': 9, 'l4_mutations': 7,
    'l3_mod': 2, 'l3_acceptance': 7, 'l3_mutations': 6,
    'l1_files': 2, 'l1_acceptance': 3, 'l1_mutations': 3,
}
_ITEM = re.compile(r'^(?:[-*]\s*)?([a-zA-Z]|\d+)[.)、]\s')


class LevelEstimate(NamedTuple):
    level: str
    mod: int
    lang: int
    files: int
    acceptance: int
    mutations: int
    reasons: tuple[str, ...]


def _module_for(path: str, rules: dict) -> tuple[str, str | None]:
    for pattern, spec in rules.items():
        if isinstance(spec, dict) and (
                path.startswith(pattern) or fnmatch.fnmatch(path, pattern)):
            return str(spec.get('module', pattern)), spec.get('lang')
    parts = Path(path).parts
    if len(parts) >= 3:
        module = '/'.join(parts[:2])
    elif len(parts) == 2:
        module = f'{parts[0]}/{Path(parts[1]).stem}'
    else:
        module = Path(path).stem
    return module, LANGUAGES.get(Path(path).suffix)


def _is_group(path: str) -> bool:
    return path.endswith('/') or any(c in path for c in '*?[')


def _section(text: str, title: str) -> str:
    lines: list[str] = []
    active = False
    fence = ''
    for line in text.splitlines():
        marker = re.match(r'^\s{0,3}(`{3,}|~{3,})(.*)$', line)
        if fence:
            if marker and not marker[2].strip() and re.fullmatch(
                    re.escape(fence[0]) + '{' + str(len(fence)) + ',}', marker[1]):
                fence = ''
            continue
        if marker:
            fence = marker[1]
            continue
        if re.match(r'^##\s+', line):
            if active:
                break
            active = line[3:].strip().startswith(title)
        if active:
            lines.append(line)
    return '\n'.join(lines)


def _counts(text: str) -> tuple[int, int]:
    acceptance = mutations = 0
    in_mutation = False
    in_table = False
    for line in _section(text, '驗收條件').splitlines()[1:]:
        label = line.strip()
        if re.fullmatch(r'(?:反向)?突變[：:]|###\s+(?:反向)?突變', label):
            in_mutation = True
            in_table = False
            continue
        if re.fullmatch(r'###\s+驗收條件(?:（續）)?', label):
            in_mutation = False
            in_table = False
            continue
        item = _ITEM.match(line)
        if item:
            in_table = False
            if item[1].isalpha():
                in_mutation = False
            if in_mutation:
                mutations += 1
            else:
                acceptance += 1
            continue
        if line[:1].isspace() and _ITEM.match(line.lstrip()):
            continue
        if in_mutation and '|' in line:
            cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
            if all(re.fullmatch(r':?-{3,}:?', cell) for cell in cells):
                in_table = True
            elif in_table:
                mutations += 1
            continue
        in_table = False
    return acceptance, mutations


def estimate(ticket: Path, root: Path = ROOT) -> LevelEstimate:
    ticket = Path(ticket)
    text = ticket.read_text(encoding='utf-8', errors='replace')
    rules = configured('level_modules', {})
    limits = {**DEFAULT_THRESHOLDS, **configured('level_thresholds', {})}
    modules: set[str] = set()
    langs: set[str] = set()
    files = 0
    for path in declared(root, str(ticket)):
        if path.startswith(EXCLUDED_PREFIXES):
            continue
        if _is_group(path) or (root / path).is_dir():
            files += 3
            module, lang = _module_for(path.rstrip('/*?[').rstrip('/'), rules)
            modules.add(module)
            if lang:
                langs.add(lang)
            continue
        module, lang = _module_for(path, rules)
        if lang is None:
            continue
        files += 1
        modules.add(module)
        langs.add(lang)
    mod, lang_n = len(modules), len(langs)
    acceptance, mutations = _counts(text)
    reasons: list[str] = []
    if mod == 0:
        level = 'L0'
        reasons.append('沒有程式檔')
    else:
        l4 = [(lang_n >= limits['l4_lang'], f'語言 {lang_n} 種'),
              (mod >= limits['l4_mod'], f'模組 {mod} 個'),
              (acceptance >= limits['l4_acceptance'], f'驗收 {acceptance} 條'),
              (mutations >= limits['l4_mutations'], f'突變 {mutations} 發')]
        l3 = [(mod >= limits['l3_mod'], f'模組 {mod} 個'),
              (acceptance >= limits['l3_acceptance'], f'驗收 {acceptance} 條'),
              (mutations >= limits['l3_mutations'], f'突變 {mutations} 發')]
        if any(hit for hit, _ in l4):
            level, reasons = 'L4', [why for hit, why in l4 if hit]
        elif any(hit for hit, _ in l3):
            level, reasons = 'L3', [why for hit, why in l3 if hit]
        elif (files <= limits['l1_files'] and acceptance <= limits['l1_acceptance']
                and mutations <= limits['l1_mutations']):
            level, reasons = 'L1', ['單一小範圍']
        else:
            level, reasons = 'L2', ['其餘']
    return LevelEstimate(level, mod, lang_n, files, acceptance, mutations,
                         tuple(reasons))


def header_level(ticket: Path) -> str:
    text = Path(ticket).read_text(encoding='utf-8', errors='replace')
    return (ticket_header.field('\n'.join(ticket_header.block(text)[3:]), 'Level')
            or '').strip()


def summary(est: LevelEstimate) -> str:
    return (f'{est.level}（Mod={est.mod} Lang={est.lang} F={est.files} '
            f'A={est.acceptance} M={est.mutations}；{"、".join(est.reasons)}）')
