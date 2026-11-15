#!/usr/bin/env python3
#: usage: ./.protocol/tools/rule_anchor_scan.py
#: role: cli, lib
"""Facts about tickets whose bounce/escalate signal does not name a rule.

`session-workflow/issues/214`: the rulebook wants to learn a per-rule step
size eventually, and that needs signals it can attribute to a section of
`CLAUDE.md` -- today none of the four signal kinds (a human's decision, a
ticket bounce, a guard firing, an outside audit) carry that address.
`issues/176`'s eight legs across four rounds were attributed to
〈退回的判準〉only after a human read the whole ticket after the fact; the
attribution step is mechanical and was only ever done by hand.

The Decision (2026-09-08) puts the attribution where the signal is written,
not in a human's head afterwards: a Review section that bounces a ticket
(`Bounces:` incremented) or routes it to `needs-triage` now carries a line

    Rule: <CLAUDE.md heading, verbatim>

one per section it draws on, or `Rule: none` when no section covers it --
`none` is itself a signal (the rulebook has a gap), not a missing answer.

This scanner is the read-only other half: every ticket with `Bounces: >= 1`
whose *last* `## Review` section either has no `Rule:` line at all, or names
a heading `CLAUDE.md` does not have. `CLAUDE.md`'s own `##`/`###` heading
text is the only address scheme in use (per this ticket's `明確不要做的`) --
no rule IDs, no numbering bolted onto headings, because line numbers move
and headings are the one thing that does not.

Facts only, exit 0 always: this never blocks anything (it is not wired into
`stop_gate.sh` or `check_queue.py`'s error path -- explicitly out of scope
for `issues/214`), so a ticket showing up here is something for a decider to
read, not something that stops a leg.
"""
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


#: A heading line in `CLAUDE.md`: `##` or `###` only, the two levels the
#: ticket's own front matter names as the stable address ("行號會動，沒有
#: 其他 ID 制度，也不要發明一個"). Anchored at line start so a `##` that
#: shows up inside a fenced code block deep in a ticket's own prose is never
#: mistaken for one of CLAUDE.md's own headings.
_HEADING_RE = re.compile(r'^#{2,3}\s+(.*?)\s*$', re.MULTILINE)

#: A `Rule:` line inside a Review section's body. Not confined to a leading
#: header block the way `ticket_bounces` below is -- the Decision puts this
#: line inside prose, after the section's first paragraph, not at the top of
#: the file.
_RULE_RE = re.compile(r'^Rule:\s*(.*?)\s*$', re.MULTILINE)

_REVIEW_HEADING_RE = re.compile(r'^## Review')

#: The Decision's own escape hatch for "no section of CLAUDE.md covers
#: this" -- a deliberate value, not a heading that could ever exist in
#: CLAUDE.md, so it is never checked against `claude_md_headings()`.
_NO_RULE = 'none'

#: `Status:` values a ticket exits through and never comes back from
#: (`board.CLOSED` in `check_queue.py` is the same set). Not reimported --
#: same standalone stance as `ticket_bounces` -- but kept equal on purpose.
_CLOSED_STATUSES = {'resolved', 'wontfix'}


def claude_md_headings(repo_root: Path | None = None, *, core_root: Path | None = None) -> set[str] | None:
    """Every `##`/`###` heading text in `CLAUDE.md`, or `None` if it cannot
    be read.

    `None` rather than `set()`: several `board.py` fixture trees have no
    `CLAUDE.md` at all, and treating "cannot check" the same as "checked,
    nothing there" would flag every `Rule:` line in sight as pointing to a
    missing heading, which is a false claim this scanner never makes.
    """
    repo_root, core_root = _roots(repo_root, core_root)
    try:
        text = (repo_root / 'CLAUDE.md').read_text(encoding='utf-8')
    except OSError:
        return None
    return {match.group(1) for match in _HEADING_RE.finditer(text)}


#: Skill files whose headings are also valid `Rule:` anchors (`issues/324`):
#: sections moved out of `CLAUDE.md` into a skill keep their old tickets valid.
_SKILL_GLOB = 'docs/agents/skills/*/SKILL.md'  # mount-literal
_SKILL_HEADING_RE = re.compile(r'^#{1,3}\s+(.*?)\s*$', re.MULTILINE)


def rule_headings(repo_root: Path | None = None, *, core_root: Path | None = None) -> set[str] | None:
    """`claude_md_headings()` plus every `#`/`##`/`###` heading of each
    `docs/agents/skills/*/SKILL.md`.

    `None` when `CLAUDE.md` cannot be read (same reason as above); a missing
    skills directory just contributes nothing.
    """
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
    non-numeric.

    Same forgiving read as `board.counter_note` -- kept here rather than
    imported so this stays the standalone tool `rulebook_drift.py`'s own
    docstring argues for: no sibling to drift from.
    """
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
    """Text of the last `## Review...` section, or `None` if there is none.

    The last one, not the first: the Decision asks for `Rule:` on the
    section that actually bounced or escalated the ticket most recently, and
    a ticket bounced more than once has more than one `## Review` section.
    """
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
    `Rule:` line, or names a heading `CLAUDE.md` does not have.

    A ticket with `Bounces: 0` (never bounced, or a decider already re-armed
    it) is not scanned at all -- `Rule:` only means something on a section
    that actually bounced or escalated something.

    Closed tickets (`resolved`/`wontfix`) are not scanned either -- a gap the
    Decision's own wording ("掃所有 `Bounces: ≥ 1` 的票") does not name, but
    that its acceptance criterion 3 requires: every ticket in this repo with
    `Bounces: >= 1` today is `resolved` (25, all pre-2026-09-08 and covered
    by `明確不要做的`'s "不回填"), so counting them would never let this
    scanner or `board.py`'s cold-start section reach the `0 張` that
    criterion states. Closed tickets are also not routable any more --
    nothing left to attribute a stale bounce to -- so this reads as the
    scanner's intended scope rather than the ticket's literal wording, but
    the two disagree on paper and this docstring says so rather than
    leaving it to be found by reading a diff.
    """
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
