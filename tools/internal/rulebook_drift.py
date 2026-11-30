#!/usr/bin/env python3
#: role: internal
"""Compare each tool's own `#: usage:` header against what CLAUDE.md says."""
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


_USAGE_RE = re.compile(r'^#:\s*usage:\s*(\S.*?)\s*$', re.MULTILINE)


def tool_usages(repo_root: Path | None = None, *, core_root: Path | None = None) -> dict[str, str]:
    """`{'tools/<name>': '<usage string>'}` for every tool that declares one."""
    repo_root, core_root = _roots(repo_root, core_root)
    tools_dir = core_root / 'tools'
    if not tools_dir.is_dir():
        return {}
    out: dict[str, str] = {}
    for path in sorted(tools_dir.glob('*.py')) + sorted(tools_dir.glob('*.sh')):
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        m = _USAGE_RE.search(text)
        if m:
            out[f'tools/{path.name}'] = m.group(1)
    return out


def find_drift(repo_root: Path | None = None, *, core_root: Path | None = None) -> list[str]:
    """Find missing index entries or stale canonical usages in CLAUDE.md."""
    repo_root, core_root = _roots(repo_root, core_root)
    claude_md = repo_root / 'CLAUDE.md'
    try:
        text = claude_md.read_text(encoding='utf-8')
    except OSError:
        return []
    index_path = core_root / 'docs' / 'agents' / 'tools.md'
    index_mode = 'docs/agents/tools.md' in text and index_path.is_file()
    index_text = index_path.read_text(encoding='utf-8') if index_mode else ''
    lines = text.splitlines()
    out: list[str] = []
    for name, usage in sorted(tool_usages(repo_root, core_root=core_root).items()):
        if index_mode:
            basename = Path(name).name
            if basename not in index_text:
                out.append(f'{name}: 已安裝但工具索引從沒提過（用法：{usage}）')
            has_usage_line = any(
                (name in line or basename in line) and ('<' in line or '[' in line)
                for line in lines
            )
            if has_usage_line and usage not in text:
                out.append(f'{name}: 規則書提到它，但沒有這個確切用法：{usage}')
            continue
        if usage in text:
            continue
        if name in text:
            out.append(f'{name}: 規則書提到它，但沒有這個確切用法：{usage}')
        else:
            out.append(f'{name}: 已安裝但規則書從沒提過（用法：{usage}）')
    return out


def main() -> int:
    claude_md = REPO_ROOT / 'CLAUDE.md'
    if not claude_md.is_file():
        print(f'答不出來：{claude_md} 不存在。', file=sys.stderr)
        return 3
    drift = find_drift()
    for line in drift:
        print(line)
    return 1 if drift else 0


if __name__ == '__main__':
    sys.exit(main())
