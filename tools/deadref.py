#!/usr/bin/env python3
#: role: cli
"""Find dead references in `docs/agents/*.md` (the files this repo ships to consumers).

`legacy/` is excluded on purpose -- it is frozen history, and pointing at the
upstream repo is its whole point.

The scan looks for backtick-quoted tokens that read as a file path (contain a
`/` or end in a file extension), then asks whether that path resolves in this
tree. Two kinds of hits are excluded, both named and reasoned rather than
pattern-matched away:

- **Ticket numbers** (`<feature>/issues/NN`, `<feature>/NN`). They are ticket
  IDs, not paths, and most point at tickets that live upstream (this repo was
  carved out of `~/20260223-FTP-trainning` on 2026-08-16 without bringing its
  94 tickets along -- see `CLAUDE.md`). Counting them would keep the scan from
  ever reaching zero, and the only "fix" would be rewriting them as absolute
  paths that only resolve on one machine, which `session-workflow/issues/110`
  already ruled out.
- **13 named correct absences** (`NAMED_FALSE_POSITIVES` below), each with the
  reason it is not a bug. Most are consumer-only files this repo intentionally
  does not have, or runtime artifacts that exist only while held.

Known weakness, load-bearing for how you read a clean run: the key this scanner
matches on is the **token itself**, not "token + which document it appears
in". A prose instruction that names no path at all -- e.g. a routing sentence
in `triage-labels.md` telling implementers to write an `Owner:` value this
tree no longer accepts -- has nothing backtick-quoted for the regex to catch,
so it sails through invisibly. `docs/agents/cross-session-decisions.md`'s own
`COACH.md` / `TRAINING_STATE.md` references were also missed by an earlier
version of this scan and had to be found and fixed by hand against a written
table, not by scan output. **A scan reaching zero does not mean the scan can
see everything.**

Exit code 0 when no unresolved references remain, 1 otherwise. Read-only.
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

from protocol_roots import core_root  # noqa: E402
REPO_ROOT = core_root()
DOCS_DIR = REPO_ROOT / 'docs' / 'agents'

#: Ticket IDs look like `<feature>/issues/NN` or `<feature>/NN` -- a number,
#: not a path. See the module docstring for why these are excluded outright
#: rather than resolved.
TICKET_ID_RE = re.compile(r'^[A-Za-z0-9_-]+/(issues/)?\d+$')

#: A path-shaped token has no whitespace and either contains a directory
#: separator or is a `name.ext` basename with a short extension (or trailing
#: slash for a directory reference like `.codex/`). This intentionally does
#: not match shell fragments like `git commit -F <file>` (has spaces),
#: placeholders like `<file>` (angle brackets are not in the allowed
#: character class), or bare numbers like `0.01` (no letter in the basename).
_PATH_CHARS_RE = re.compile(r'^[A-Za-z0-9_./-]+$')
_BASENAME_EXTENSION_RE = re.compile(r'^[A-Za-z0-9_-]+\.[A-Za-z0-9]{1,5}$')
_DECIMAL_NUMBER_RE = re.compile(r'^\d+\.\d+$')

BACKTICK_RE = re.compile(r'`([^`]+)`')

#: Prose in these docs names tool scripts, sibling docs, and `.scratch/`
#: files by bare filename and expects the reader to know where they live.
#: A bare token resolves if it exists in the repo root or in any of these.
BARE_NAME_SEARCH_DIRS = ('tools', 'docs/agents', '.scratch')

#: 22 named correct absences (`session-workflow/issues/111`'s Resolution).
#: Keyed by the literal token as it appears in the docs (trailing slash kept
#: where the doc writes one); matched with the slash stripped on both sides.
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
    # 2026-09-08: eleven more, all found by running this scan on a clean master
    # (`make verify` does not run deadref, so the count had been silent).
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
        return False  # slash commands (`/usage`) are not repo-relative paths
    return '/' in token or bool(_BASENAME_EXTENSION_RE.match(token))


def _candidate_tokens(path: Path):
    for lineno, line in enumerate(path.read_text().splitlines(), start=1):
        for token in BACKTICK_RE.findall(line):
            token = token.strip()
            if _looks_like_path(token):
                yield lineno, token


def _resolves(token: str) -> bool:
    stripped = token.rstrip('/')  # a trailing slash alone does not make it a full path
    # `.protocol/` is the mount point (issues/431): it names the protocol root, so it
    # resolves the same whether or not the symlink exists in this tree.
    if stripped in ('.protocol', './.protocol'):
        return REPO_ROOT.exists()
    if stripped.startswith('./.protocol/'):
        stripped = stripped[2:]
    if stripped.startswith('.protocol/'):
        stripped = stripped[len('.protocol/'):]
    if (REPO_ROOT / stripped).exists():
        return True
    if '/' in stripped:
        return False  # an internal directory separator must resolve as written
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
