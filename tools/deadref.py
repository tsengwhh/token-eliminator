#!/usr/bin/env python3
#: role: cli
"""Find dead references in `docs/agents/*.md` (the files this repo ships to consumers)."""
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

from protocol_roots import core_root  # noqa: E402
REPO_ROOT = core_root()
DOCS_DIR = REPO_ROOT / 'docs' / 'agents'

TICKET_ID_RE = re.compile(r'^[A-Za-z0-9_-]+/(issues/)?\d+$')

_PATH_CHARS_RE = re.compile(r'^[A-Za-z0-9_./-]+$')
_BASENAME_EXTENSION_RE = re.compile(r'^[A-Za-z0-9_-]+\.[A-Za-z0-9]{1,5}$')
_DECIMAL_NUMBER_RE = re.compile(r'^\d+\.\d+$')

BACKTICK_RE = re.compile(r'`([^`]+)`')

BARE_NAME_SEARCH_DIRS = ('tools', 'docs/agents', '.scratch')

NAMED_FALSE_POSITIVES: dict[str, str] = {
    '.protocol.json': 'consumer-only config file; this repo intentionally has none (MANIFEST excludes it)',
    '.protocol/tools/.protocol-version': "written only on a consumer's tree, never on the protocol's own",
    '.scratch/merge.lock': 'runtime artifact -- exists only while the merge lock is held',
    'claude-push-one/': 'runtime artifact under $XDG_RUNTIME_DIR, created only while PUSH is running',
    '.git/objects': 'git internal; content-addressed, not guaranteed resolvable as an ordinary path',
    '.codex/': "this tree has no codex hooks config (that absence is issues/121's own defect, not this scan's job)",
    'domain.md': "README.md's reference is the struck-through row for a file issues/111 deleted on purpose",
    'COACH.md': "protocol-config.md's example value -- names a key a consumer fills in, not a file here",
    'CONTEXT.md': 'same as COACH.md',
    'FITTER.md': 'same as COACH.md',
    'TRAINING_STATE.md': 'same as COACH.md',
    'app.db': 'same as COACH.md',
    'frontend/node_modules': 'same as COACH.md',
    'legs.tsv': 'runtime artifact under $XDG_RUNTIME_DIR/claude-push-one-<scope>/ (record_decider.legs_tsv_path), never in the tree',
    'docs/plans/': "upstream path, cited as history in docs/refs/cross-session-decisions-audit.md",
    'docs/report/': 'same as docs/plans/',
    'docs/plans/2026-08-12-push-lifecycle-migration.md': 'same as docs/plans/',
    'docs/report/2026-08-12-pull-baseline-frozen.md': 'same as docs/plans/',
    'inbox_watch.sh': 'tool deleted in P4; the audit doc names it as the thing that was removed',
    'three-actor-models.md': 'same as docs/plans/',
    'turn/start': 'a hook event name in the audit doc, not a path',
    '.protocol/docs/agents/PORTING.md': 'moved to .protocol/docs/agents/legacy/2026-08-11-PORTING-pull-era.md; the audit doc cites the old name as history',
}


def _looks_like_path(token: str) -> bool:
    if not _PATH_CHARS_RE.match(token):
        return False
    if TICKET_ID_RE.match(token) or _DECIMAL_NUMBER_RE.match(token):
        return False
    if token.startswith('/'):
        return False
    return '/' in token or bool(_BASENAME_EXTENSION_RE.match(token))


def _candidate_tokens(path: Path):
    for lineno, line in enumerate(path.read_text().splitlines(), start=1):
        for token in BACKTICK_RE.findall(line):
            token = token.strip()
            if _looks_like_path(token):
                yield lineno, token


def _resolves(token: str) -> bool:
    stripped = token.rstrip('/')
    if stripped in ('.protocol', './.protocol'):
        return REPO_ROOT.exists()
    if stripped.startswith('./.protocol/'):
        stripped = stripped[2:]
    if stripped.startswith('.protocol/'):
        stripped = stripped[len('.protocol/'):]
    if (REPO_ROOT / stripped).exists():
        return True
    if '/' in stripped:
        return False
    return any((REPO_ROOT / d / stripped).exists() for d in BARE_NAME_SEARCH_DIRS)


def _is_named_false_positive(token: str) -> bool:
    return token in NAMED_FALSE_POSITIVES or token.rstrip('/') in NAMED_FALSE_POSITIVES


def scan() -> tuple[list[tuple[Path, int, str]], int]:
    """Return (unresolved hits, count of named-false-positive hits)."""
    unresolved = []
    false_positive_hits = 0
    for path in sorted(DOCS_DIR.glob('*.md')):
        for lineno, token in _candidate_tokens(path):
            if _is_named_false_positive(token):
                false_positive_hits += 1
                continue
            if _resolves(token):
                continue
            unresolved.append((path.relative_to(REPO_ROOT), lineno, token))
    return unresolved, false_positive_hits


def main() -> int:
    unresolved, false_positive_hits = scan()
    for path, lineno, token in unresolved:
        print(f'{path}:{lineno}\t{token}')
    print(f'dead references: {len(unresolved)} (named-false-positive hits: {false_positive_hits})')
    return 1 if unresolved else 0


if __name__ == '__main__':
    sys.exit(main())
