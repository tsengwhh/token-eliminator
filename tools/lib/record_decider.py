#!/usr/bin/env python3
#: role: lib
"""Append one decider-side leg to `legs.tsv`, `stage=decide` (`issues/160`).

`push_one.sh`'s `record_finished` writes PUSH legs only -- the decider's own
turns (triage, independent verification, mutation, close) never reach
`legs.tsv`, so every cost total built from it undercounts by the decider's
share. This appends the same line format, read from a session transcript
(`~/.claude/projects/<scope>/<session-id>.jsonl`) instead of a CLI's own
`--output-format json`.

**Not wired to any hook.** A decider session has no `Stop` boundary the way a
PUSH leg does -- it runs many rounds -- so automating this would write a pile
of half-turn samples. This is a tool to be called, not a thing that calls
itself.
"""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import repo_scope
import legs_tsv

#: USD per million tokens. Named here, in one place, so a rate change never
#: hides inside the arithmetic below (`issues/160`'s "不要去猜價格"). Source:
#: the published first-party per-model rates, cross-checked against the
#: 2026-08-22 measurement in `issues/160` (Opus 5, 1h-TTL cache) -- that
#: measurement's own numbers reproduce exactly at these rates.
RATES_USD_PER_MTOK: dict[str, dict[str, float]] = {
    # legs.tsv 的 CLI 自報成本擬合，2026-11-25。
    'claude-opus-5-5': {
        'input': 8.0, 'output': 20.0,
        'cache_read': 0.2, 'cache_write_5m': 8.0, 'cache_write_1h': 8.0,
    },
    'claude-sonnet-5-5': {
        'input': 4.0, 'output': 10.0,
        'cache_read': 0.1, 'cache_write_5m': 4.0, 'cache_write_1h': 4.0,
    },
    'claude-opus-5': {
        'input': 5.0, 'output': 25.0,
        'cache_read': 0.5, 'cache_write_5m': 6.25, 'cache_write_1h': 10.0,
    },
    'claude-sonnet-5': {
        'input': 3.0, 'output': 15.0,
        'cache_read': 0.3, 'cache_write_5m': 3.75, 'cache_write_1h': 6.0,
    },
    'claude-haiku-4-5': {
        'input': 1.0, 'output': 5.0,
        'cache_read': 0.1, 'cache_write_5m': 1.25, 'cache_write_1h': 2.0,
    },
}


#: `tools/lib/repo_scope.py` is the one place this hash is computed
#: (`session-workflow/issues/172` -- this used to be a third, hand-written
#: copy that drifted from the other two once already). `--repo` defaults to
#: `Path.cwd()`, so running this from a worktree relies on `repo_scope_id`
#: anchoring on `--git-common-dir`'s parent rather than `repo` itself, which
#: is `repo_scope.py`'s job now, not this file's.
repo_scope_id = repo_scope.repo_scope_id


def legs_tsv_path(repo: Path) -> Path:
    return legs_tsv.legs_path(repo)


def sum_usage(transcript_path: Path) -> dict:
    """Sum `message.usage` across every unique assistant message.

    Claude Code's transcript writes one line per *streamed content block*,
    and every block of the same assistant message repeats the same
    `message.id` carrying a byte-identical `usage` dict (`issues/160`
    review, 2026-08-22: 0 of 893 real messages had a disagreeing duplicate
    line). Counting every line instead of every unique id over-counted a
    real session 1.85-3.13x. A line with no `id` (e.g. a hand-built
    transcript) is never treated as a duplicate of anything.
    """
    totals = {
        'model': None, 'turns': 0,
        'input_tokens': 0, 'cache_read_input_tokens': 0,
        'cache_creation_input_tokens': 0, 'output_tokens': 0,
        'thinking_tokens': 0, 'cache_write_5m': 0, 'cache_write_1h': 0,
    }
    seen_ids: set[str] = set()
    with transcript_path.open(encoding='utf-8', errors='replace') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            msg = doc.get('message') if isinstance(doc, dict) else None
            usage = msg.get('usage') if isinstance(msg, dict) else None
            if not isinstance(usage, dict):
                continue
            msg_id = msg.get('id')
            if msg_id is not None:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            totals['turns'] += 1
            totals['model'] = msg.get('model') or totals['model']
            totals['input_tokens'] += usage.get('input_tokens', 0) or 0
            totals['cache_read_input_tokens'] += usage.get('cache_read_input_tokens', 0) or 0
            totals['cache_creation_input_tokens'] += usage.get('cache_creation_input_tokens', 0) or 0
            totals['output_tokens'] += usage.get('output_tokens', 0) or 0
            details = usage.get('output_tokens_details') or {}
            totals['thinking_tokens'] += details.get('thinking_tokens', 0) or 0
            creation = usage.get('cache_creation') or {}
            totals['cache_write_5m'] += creation.get('ephemeral_5m_input_tokens', usage.get('cache_creation_input_tokens', 0) if not creation else 0) or 0
            totals['cache_write_1h'] += creation.get('ephemeral_1h_input_tokens', 0) or 0
    return totals


def cost_usd(totals: dict) -> float | None:
    """`None` when the model has no rate on file -- caller prints `?`, the
    same "we don't know" spelling `push_one.sh` uses for a codex leg's
    fields, rather than silently pricing it at $0."""
    rates = RATES_USD_PER_MTOK.get(totals['model'] or '')
    if rates is None:
        return None
    return (
        totals['input_tokens'] * rates['input']
        + totals['output_tokens'] * rates['output']
        + totals['cache_read_input_tokens'] * rates['cache_read']
        + totals['cache_write_5m'] * rates['cache_write_5m']
        + totals['cache_write_1h'] * rates['cache_write_1h']
    ) / 1_000_000


def build_line(totals: dict, *, session_id: str, timestamp: str) -> str:
    """Same field shape as `push_one.sh`'s `record_finished` -- `board.py`'s
    parser only scans for `total_cost_usd=` and checks `fields[2]`/`fields[3]`
    by position, so column alignment (not just field presence) is what a
    consumer reading both stages side by side depends on."""
    cost = cost_usd(totals)
    fields = (
        f"model={totals['model'] or 'unknown'}",
        f"num_turns={totals['turns']}",
        f"total_cost_usd={cost if cost is not None else '?'}",
        f"input_tokens={totals['input_tokens']}",
        f"cached_input_tokens={totals['cache_read_input_tokens']}",
        f"cache_write_input_tokens={totals['cache_creation_input_tokens']}",
        f"output_tokens={totals['output_tokens']}",
        f"reasoning_output_tokens={totals['thinking_tokens']}",
        'reason=decider_session',
    )
    return '\t'.join((
        timestamp, '-', 'decide', 'finished',
        f'run={session_id}', 'exit=0', 'wall=0', 'verify_wait=0', 'agent=claude', '',
        *fields,
    ))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('transcript', type=Path,
                         help='~/.claude/projects/<scope>/<session-id>.jsonl')
    parser.add_argument('--repo', type=Path, default=Path.cwd(),
                         help='repo root used to derive legs.tsv\'s location (default: cwd)')
    parser.add_argument('--session-id', default=None,
                         help='defaults to the transcript filename without .jsonl')
    args = parser.parse_args(argv)

    if not args.transcript.is_file():
        print(f'record_decider.py: 找不到 transcript {args.transcript}', file=sys.stderr)
        return 1

    totals = sum_usage(args.transcript)
    if totals['turns'] == 0:
        print(f'record_decider.py: {args.transcript} 裡沒有任何 message.usage，沒有東西可記',
              file=sys.stderr)
        return 1

    session_id = args.session_id or args.transcript.stem
    line = build_line(totals, session_id=session_id,
                       timestamp=datetime.now().astimezone().isoformat(timespec='seconds'))

    path = legs_tsv_path(args.repo)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    except OSError as exc:
        # No `|| true` here (`issues/148`'s own rule for the persistent
        # copy): a decider leg that silently isn't recorded is exactly the
        # failure this ticket exists to remove.
        print(f'record_decider.py: 無法寫入 {path}：{exc}', file=sys.stderr)
        return 1

    print(line)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
