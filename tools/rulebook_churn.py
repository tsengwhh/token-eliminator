#!/usr/bin/env python3
#: usage: ./.protocol/tools/rulebook_churn.py [--repo <path>] [--file <name>]
#: role: cli
"""Per-`##`/`###` section churn in `CLAUDE.md`, from `git log`."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from protocol_roots import repo_root  # noqa: E402
REPO_ROOT = repo_root()

_HEADING_RE = re.compile(r'^(#{2,3})[ \t]+(\S.*)$')

_ISSUE_RE = re.compile(r'issues/(\d+)')

_HASH_RE = re.compile(r'\b[0-9a-f]{7,40}\b')


@dataclass
class SectionStats:
    """Churn counters for one heading, accumulated oldest-to-newest."""

    change_count: int = 0
    restore_count: int = 0
    last_change_date: str | None = None
    last_present_index: int | None = None
    has_gap: bool = False


def parse_sections(text: str) -> dict[str, str]:
    """Split `text` into `{heading: body}` on `## `/`### ` lines."""
    sections: dict[str, str] = {}
    heading: str | None = None
    body: list[str] = []
    for line in text.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            if heading is not None:
                sections[heading] = _append_body(sections.get(heading), body)
            heading = m.group(2).rstrip()
            body = []
        else:
            if heading is not None:
                body.append(line)
    if heading is not None:
        sections[heading] = _append_body(sections.get(heading), body)
    return sections


def _append_body(existing: str | None, new_lines: list[str]) -> str:
    new_text = '\n'.join(new_lines)
    if existing is None:
        return new_text
    return existing + '\n' + new_text


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True, text=True,
    )


def file_commits(repo: Path, file_name: str) -> list[tuple[str, str]]:
    """`[(commit_hash, YYYY-MM-DD), ...]` touching `file_name`, oldest first."""
    proc = _run_git(
        repo, 'log', '--format=%H %cd', '--date=short', '--reverse',
        '--', file_name,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    out: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        commit_hash, date = line.split(' ', 1)
        out.append((commit_hash, date))
    return out


def commit_content(repo: Path, commit_hash: str, file_name: str) -> str:
    proc = _run_git(repo, 'show', f'{commit_hash}:{file_name}')
    if proc.returncode != 0:
        return ''
    return proc.stdout


def compute_churn(
    repo: Path, file_name: str = 'CLAUDE.md',
) -> tuple[dict[str, str], dict[str, SectionStats]]:
    """`(head_sections, stats)` -- the current sections and their history."""
    commits = file_commits(repo, file_name)
    stats: dict[str, SectionStats] = {}
    prev_bodies: dict[str, str] = {}
    head_sections: dict[str, str] = {}
    for index, (commit_hash, date) in enumerate(commits):
        text = commit_content(repo, commit_hash, file_name)
        cur_bodies = parse_sections(text)
        all_headings = set(prev_bodies) | set(cur_bodies)
        for heading in all_headings:
            prev = prev_bodies.get(heading)
            cur = cur_bodies.get(heading)
            st = stats.setdefault(heading, SectionStats())
            if index > 0 and prev != cur:
                st.change_count += 1
                st.last_change_date = date
                if (
                    prev is None and cur is not None
                    and st.has_gap and st.last_present_index is not None
                    and index > st.last_present_index
                ):
                    st.restore_count += 1
            if cur is not None:
                st.last_present_index = index
                st.has_gap = False
            elif st.last_present_index is not None:
                st.has_gap = True
        prev_bodies = cur_bodies
        head_sections = cur_bodies
    return head_sections, stats


def _hash_candidates(body: str) -> list[tuple[int, str]]:
    """`[(position, hash), ...]`, filtered to strings containing an a-f letter."""
    out = []
    for m in _HASH_RE.finditer(body):
        candidate = m.group(0)
        if any(c in 'abcdef' for c in candidate):
            out.append((m.start(), candidate))
    return out


def resolve_incident(repo: Path, body: str) -> str | None:
    """`True`/`False` if `body` cites a resolvable/unresolvable incident,
    `None` if it cites neither an `issues/NN` reference nor a hash."""
    issue_matches = [(m.start(), m.group(1)) for m in _ISSUE_RE.finditer(body)]
    hash_matches = _hash_candidates(body)
    candidates = sorted(
        [(pos, 'issue', val) for pos, val in issue_matches]
        + [(pos, 'hash', val) for pos, val in hash_matches],
    )
    if not candidates:
        return None
    _, kind, value = candidates[0]
    if kind == 'issue':
        return any(repo.glob(f'.scratch/*/issues/{value}-*.md'))
    return _run_git(repo, 'cat-file', '-e', value).returncode == 0


@dataclass
class Row:
    heading: str
    change_count: int
    restore_count: int
    last_change_date: str
    resolves: str
    marker: str


def build_rows(repo: Path, file_name: str = 'CLAUDE.md') -> list[Row]:
    head_sections, stats = compute_churn(repo, file_name)
    rows: list[Row] = []
    for heading, body in head_sections.items():
        st = stats.get(heading, SectionStats())
        resolves = resolve_incident(repo, body)
        resolves_text = '-' if resolves is None else ('是' if resolves else '否')
        marker = '步長: 小' if st.restore_count >= 1 else ''
        rows.append(Row(
            heading=heading,
            change_count=st.change_count,
            restore_count=st.restore_count,
            last_change_date=st.last_change_date or '-',
            resolves=resolves_text,
            marker=marker,
        ))
    return rows


def render(rows: list[Row]) -> str:
    lines = []
    for row in rows:
        line = (
            f'{row.heading} | 改動 {row.change_count} | 還原 {row.restore_count} | '
            f'最後改動 {row.last_change_date} | 事故解析 {row.resolves}'
        )
        if row.marker:
            line += f' | {row.marker}'
        lines.append(line)
    return '\n'.join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description='Per-section churn in CLAUDE.md, from git log.',
    )
    parser.add_argument('--repo', default=str(REPO_ROOT),
                         help='repo root to walk (default: this tool\'s own repo)')
    parser.add_argument('--file', default='CLAUDE.md',
                         help='file to walk, relative to --repo (default: CLAUDE.md)')
    args = parser.parse_args()
    repo = Path(args.repo)
    rows = build_rows(repo, args.file)
    output = render(rows)
    if output:
        print(output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
