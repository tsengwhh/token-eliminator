#!/usr/bin/env python3
#: usage: ./.protocol/tools/rule_anchor_scan.py
#: role: cli, lib
"""Facts about tickets whose bounce/escalate signal does not name a rule."""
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

import protocol_roots  # noqa: E402
REPO_ROOT = protocol_roots.repo_root()
CORE_ROOT = protocol_roots.core_root()


def _roots(repo_root: Path | None, core_root: Path | None) -> tuple[Path, Path]:
    """Explicit single-root calls retain the legacy combined-tree layout."""
    if repo_root is None:
        return REPO_ROOT, CORE_ROOT if core_root is None else core_root
    return repo_root, repo_root if core_root is None else core_root


_HEADING_RE = re.compile(r'^#{2,3}\s+(.*?)\s*$', re.MULTILINE)

_RULE_RE = re.compile(r'^Rule:\s*(.*?)\s*$', re.MULTILINE)

_REVIEW_HEADING_RE = re.compile(r'^## Review')

_NO_RULE = 'none'

_CLOSED_STATUSES = {'resolved', 'wontfix'}


def claude_md_headings(repo_root: Path | None = None, *, core_root: Path | None = None) -> set[str] | None:
    """Every `##`/`###` heading text in `CLAUDE.md`, or `None` if it cannot
    be read."""
    repo_root, core_root = _roots(repo_root, core_root)
    try:
        text = (repo_root / 'CLAUDE.md').read_text(encoding='utf-8')
    except OSError:
        return None
    return {match.group(1) for match in _HEADING_RE.finditer(text)}


_SKILL_GLOB = 'docs/agents/skills/*/SKILL.md'  # mount-literal
_SKILL_HEADING_RE = re.compile(r'^#{1,3}\s+(.*?)\s*$', re.MULTILINE)


def rule_headings(repo_root: Path | None = None, *, core_root: Path | None = None) -> set[str] | None:
    """`claude_md_headings()` plus every `#`/`##`/`###` heading of each
    `docs/agents/skills/*/SKILL.md`."""
    repo_root, core_root = _roots(repo_root, core_root)
    headings = claude_md_headings(repo_root, core_root=core_root)
    if headings is None:
        return None
    for skill in sorted(core_root.glob(_SKILL_GLOB)):
        try:
            text = skill.read_text(encoding='utf-8')
        except OSError:
            continue
        headings |= {match.group(1) for match in _SKILL_HEADING_RE.finditer(text)}
    return headings


def ticket_bounces(path: Path) -> int:
    """`Bounces:` from the ticket's header block (the leading run of
    `Key: value` lines, ending at the first blank line), 0 if absent or
    non-numeric."""
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return 0
    for line in text.split('\n'):
        if not line.strip():
            break
        head, sep, value = line.partition(':')
        if sep and head.strip() == 'Bounces':
            try:
                return int(value.strip())
            except ValueError:
                return 0
    return 0


def _ticket_status(path: Path) -> str | None:
    """`Status:` from line 1, same read as `check_queue.ticket_status` --
    kept local for the same standalone-tool reason `ticket_bounces` above
    gives, rather than imported."""
    try:
        first = path.read_text(encoding='utf-8').split('\n', 1)[0]
    except OSError:
        return None
    if not first.lower().startswith('status:'):
        return None
    return first.split(':', 1)[1].strip().lower()


def _last_review_section(text: str) -> str | None:
    """Text of the last `## Review...` section, or `None` if there is none."""
    lines = text.split('\n')
    starts = [index for index, line in enumerate(lines) if _REVIEW_HEADING_RE.match(line)]
    if not starts:
        return None
    start = starts[-1]
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith('## '):
            end = index
            break
    return '\n'.join(lines[start:end])


def missing_rule_findings(repo_root: Path | None = None, *, core_root: Path | None = None) -> list[str]:
    """One line per ticket whose bounce/escalate signal does not name a
    rule: `Bounces: >= 1`, and its last Review section either carries no
    `Rule:` line, or names a heading `CLAUDE.md` does not have."""
    repo_root, core_root = _roots(repo_root, core_root)
    headings = rule_headings(repo_root, core_root=core_root)
    tickets = sorted((repo_root / '.scratch').glob('*/issues/*.md'))
    findings: list[str] = []
    for path in tickets:
        if _ticket_status(path) in _CLOSED_STATUSES:
            continue
        if ticket_bounces(path) < 1:
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        rel = path.relative_to(repo_root).as_posix()
        section = _last_review_section(text)
        rules = _RULE_RE.findall(section) if section is not None else []
        if not rules:
            findings.append(f'{rel}：Bounces ≥ 1 但最後一段 Review 沒有 Rule: 行')
            continue
        for rule in rules:
            if rule.lower() == _NO_RULE:
                continue
            if headings is not None and rule not in headings:
                findings.append(f'{rel}：Rule: 指到 CLAUDE.md 與 skill 都沒有的標題「{rule}」')
    return findings


def main() -> int:
    findings = missing_rule_findings()
    print(f'訊號沒指到規則的票（Bounces ≥ 1 且缺 Rule: 或指錯標題）：{len(findings)} 張')
    for line in findings:
        print(f'  {line}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
