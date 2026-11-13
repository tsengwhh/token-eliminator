#!/usr/bin/env python3
#: role: cli
"""Print a decider session's context-cost breakdown from one transcript.

`session-workflow/issues/221`: a real turn's cost is dominated by the fixed
prefix (`cache_read` + `cache_creation` on the first turn) multiplied by the
number of turns, not by tool I/O -- measured on six decider transcripts
(75-148k token/turn prefix vs. 40-137k *characters* of `tool_result` text
across the whole session, i.e. roughly 10-35k token). The first half of that
measurement (turn counting and token totals) already had a tool
(`record_decider.py`'s `sum_usage`); the second half (`tool_result` chars
grouped by tool name) was hand-written Python. This is that second half,
made reusable and combined with the first.

## Dedupe

Claude Code's transcript writes one line per *streamed content block*, and
every block of the same assistant message repeats the same `message.id`
carrying a byte-identical `usage` dict (see `record_decider.py`'s own
docstring for the measurement backing that). `turns` and every aggregate
token total below come from `record_decider.sum_usage`, imported rather than
reimplemented, so this file never drifts from that dedupe rule. Per-turn
first/last values (not available from a plain sum) are read by iterating the
transcript directly, applying the identical rule: a repeated `message.id` is
the same turn, and a missing id is never treated as a duplicate of anything.

## What this deliberately does not do

* No USD. `record_decider.py` already prices tokens; this counts tokens and
  characters only.
* No directory scan. This takes one transcript path; iterating a project
  directory is the caller's `for` loop.
* No routing, no second model, no hook. This is a read-only measurement.

Read-only. Never writes anything.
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
import sys
from collections import Counter
from pathlib import Path

import record_decider


def _iter_docs(path: Path):
    """Yield every parsed JSON line, skipping garbage the same way
    `record_decider.sum_usage` does -- a fabricated fixture or a truncated
    real transcript must not blow this up."""
    with path.open(encoding='utf-8', errors='replace') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if isinstance(doc, dict):
                yield doc


def per_turn_cache_usage(path: Path) -> list[tuple[int, int]]:
    """`(cache_read_input_tokens, cache_creation_input_tokens)` for every
    unique assistant turn, in first-seen order.

    Reimplemented rather than derived from `sum_usage` because `sum_usage`
    only returns an aggregate -- but it applies the exact same dedupe rule
    `sum_usage` documents (a repeated `message.id` is the same turn; a
    missing id is never a duplicate of anything), so the length of the
    returned list matches `sum_usage(path)['turns']`.
    """
    seen_ids: set[str] = set()
    turns: list[tuple[int, int]] = []
    for doc in _iter_docs(path):
        msg = doc.get('message')
        usage = msg.get('usage') if isinstance(msg, dict) else None
        if not isinstance(usage, dict):
            continue
        msg_id = msg.get('id')
        if msg_id is not None:
            if msg_id in seen_ids:
                continue
            seen_ids.add(msg_id)
        turns.append((
            usage.get('cache_read_input_tokens', 0) or 0,
            usage.get('cache_creation_input_tokens', 0) or 0,
        ))
    return turns


def build_tool_use_index(path: Path) -> dict[str, tuple[str, str | None]]:
    """`tool_use_id -> (tool name, Bash command's first whitespace token)`.

    A `tool_result` block only carries `tool_use_id`, not the tool's name --
    the name lives on the matching `tool_use` block, keyed by its own `id`.
    The Bash first token (e.g. `ls`, `git`, `cd`) is captured here too, so
    the per-tool pass below does not need to walk the transcript twice.
    """
    index: dict[str, tuple[str, str | None]] = {}
    for doc in _iter_docs(path):
        msg = doc.get('message')
        content = msg.get('content') if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_use':
                continue
            use_id = block.get('id')
            name = block.get('name')
            if use_id is None or name is None:
                continue
            token = None
            if name == 'Bash':
                command = (block.get('input') or {}).get('command') or ''
                parts = command.split()
                token = parts[0] if parts else ''
            index[use_id] = (name, token)
    return index


def _result_text_chars(content) -> int:
    """A `tool_result` block's `content` is a string in the common case
    (checked against real transcripts, `session-workflow/issues/221`), or a
    list of content blocks in others -- counts visible text either way; a
    non-text block or an unrecognised shape contributes 0 rather than
    guessing."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict):
                total += len(block.get('text', '') or '')
        return total
    return 0


def tool_result_chars(path: Path, tool_index: dict[str, tuple[str, str | None]]) -> tuple[Counter, Counter]:
    """`(chars per tool name, chars per Bash first token)`, both built from
    every `tool_result` block, mapped back to its tool via `tool_use_id`.
    A `tool_use_id` this session never issued a matching `tool_use` for
    (truncated transcript, or a fixture that only builds one side) is
    counted under `'unknown'` rather than dropped."""
    by_tool: Counter = Counter()
    by_bash_token: Counter = Counter()
    for doc in _iter_docs(path):
        msg = doc.get('message')
        content = msg.get('content') if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_result':
                continue
            use_id = block.get('tool_use_id')
            chars = _result_text_chars(block.get('content'))
            name, token = tool_index.get(use_id, ('unknown', None))
            by_tool[name] += chars
            if name == 'Bash':
                by_bash_token[token or ''] += chars
    return by_tool, by_bash_token


def text_chars_by_role(path: Path) -> dict[str, int]:
    """Visible text characters for `assistant` and `user` messages (`type ==
    'text'` content blocks, or a plain string `content`). Does not count
    `thinking` blocks or `tool_use`/`tool_result` blocks -- those are
    counted elsewhere."""
    totals = {'assistant': 0, 'user': 0}
    for doc in _iter_docs(path):
        msg = doc.get('message')
        if not isinstance(msg, dict):
            continue
        role = msg.get('role')
        if role not in totals:
            continue
        content = msg.get('content')
        if isinstance(content, str):
            totals[role] += len(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get('type') == 'text':
                    totals[role] += len(block.get('text', '') or '')
    return totals


def profile(path: Path) -> dict:
    """Everything the printed report needs, as plain data -- kept separate
    from formatting so a test can assert on numbers without parsing text."""
    totals = record_decider.sum_usage(path)
    turns = totals['turns']

    per_turn = per_turn_cache_usage(path)
    if per_turn:
        first_read, first_creation = per_turn[0]
        last_read, last_creation = per_turn[-1]
        mean_cache_read = sum(read for read, _ in per_turn) / len(per_turn)
    else:
        first_read = first_creation = last_read = last_creation = 0
        mean_cache_read = 0.0

    first_turn_prefix = first_read + first_creation
    last_turn_total = last_read + last_creation
    growth = last_turn_total - first_turn_prefix

    tool_index = build_tool_use_index(path)
    by_tool, by_bash_token = tool_result_chars(path, tool_index)
    text_chars = text_chars_by_role(path)

    tool_result_total_chars = sum(by_tool.values())
    prefix_times_turns_tokens = first_turn_prefix * turns
    tool_result_tokens_est = tool_result_total_chars / 4
    ratio = (
        prefix_times_turns_tokens / tool_result_tokens_est
        if tool_result_tokens_est else float('inf')
    )

    return {
        'turns': turns,
        'cache_read_per_turn_mean': mean_cache_read,
        'cache_read_per_turn_first': first_read,
        'cache_read_per_turn_last': last_read,
        'first_turn_prefix': first_turn_prefix,
        'last_turn_total': last_turn_total,
        'growth': growth,
        'tool_result_chars_by_tool': dict(by_tool),
        'tool_result_chars_by_bash_token': dict(by_bash_token),
        'tool_result_total_chars': tool_result_total_chars,
        'assistant_text_chars': text_chars['assistant'],
        'user_text_chars': text_chars['user'],
        'prefix_times_turns_tokens': prefix_times_turns_tokens,
        'tool_result_tokens_est': tool_result_tokens_est,
        'ratio': ratio,
    }


def format_report(p: dict) -> str:
    """Traditional Chinese, for a human reading the terminal -- the data
    itself (`profile()`) has no language in it."""
    lines = [
        f"turns: {p['turns']}",
        (
            f"cache_read/turn：平均 {p['cache_read_per_turn_mean']:.0f}"
            f"、第一個 turn {p['cache_read_per_turn_first']}"
            f"、最後一個 turn {p['cache_read_per_turn_last']}"
        ),
        f"第一個 turn 前綴（cache_read + cache_creation，近似固定前綴）：{p['first_turn_prefix']}",
        (
            f"最後一個 turn 總量：{p['last_turn_total']}"
            f"（這個 session 自己長出來的 context：{p['growth']:+}）"
        ),
        '',
        'tool_result 字元數（按工具名）：',
    ]
    total = p['tool_result_total_chars'] or 1
    for name, chars in sorted(p['tool_result_chars_by_tool'].items(), key=lambda kv: -kv[1]):
        pct = chars / total * 100
        lines.append(f'  {name}: {chars} 字元（{pct:.0f}%）')
    bash_tokens = p['tool_result_chars_by_bash_token']
    if bash_tokens:
        lines.append('  Bash 細分（指令第一個 token，前 5 名）：')
        top5 = sorted(bash_tokens.items(), key=lambda kv: -kv[1])[:5]
        for token, chars in top5:
            lines.append(f'    {token or "(空)"}: {chars} 字元')
    lines += [
        '',
        f"assistant 文字字元：{p['assistant_text_chars']}",
        f"user 文字字元：{p['user_text_chars']}",
        '',
        (
            f"前綴×turns = {p['prefix_times_turns_tokens']} token；"
            f"tool_result ≈ {p['tool_result_tokens_est']:.0f} token（÷4 估）；"
            f"比值 {p['ratio']:.1f}"
        ),
    ]
    return '\n'.join(lines)


def summary_line(path: Path) -> str | None:
    """One tab-separated `key=value` line for `legs.tsv` (`issues/222`):
    `prefix_first_turn`, `ctx_last_turn`, `cache_read_per_turn`,
    `tool_result_tokens_est`, `prefix_x_turns`, in that fixed order.

    `None` when the transcript has no usable `message.usage` at all (an
    unreadable or truncated transcript, or a fixture with none) -- the
    caller's job is to print nothing and exit non-zero, not this
    function's, so it stays a pure query.

    Reuses `profile()` rather than recomputing anything: every number here
    is already one of `profile()`'s fields, or a one-line derivation of it.
    """
    totals = record_decider.sum_usage(path)
    if totals['turns'] == 0:
        return None

    p = profile(path)
    per_turn = per_turn_cache_usage(path)
    prefix_x_turns = sum(read for read, _ in per_turn)
    fields = (
        f"prefix_first_turn={p['first_turn_prefix']}",
        f"ctx_last_turn={p['last_turn_total']}",
        f"cache_read_per_turn={round(p['cache_read_per_turn_mean'])}",
        f"tool_result_tokens_est={round(p['tool_result_tokens_est'])}",
        f"prefix_x_turns={prefix_x_turns}",
    )
    return '\t'.join(fields)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('transcript', type=Path,
                         help='~/.claude/projects/<scope>/<session-id>.jsonl')
    parser.add_argument('--summary', action='store_true',
                         help='print one tab-separated key=value line for legs.tsv instead '
                              'of the human-readable report (issues/222)')
    args = parser.parse_args(argv)

    if not args.transcript.is_file():
        print(f'context_profile.py: 找不到 transcript {args.transcript}', file=sys.stderr)
        return 1

    if args.summary:
        line = summary_line(args.transcript)
        if line is None:
            print(f'context_profile.py: {args.transcript} 裡沒有任何 message.usage，沒有東西可算',
                  file=sys.stderr)
            return 1
        print(line)
        return 0

    print(format_report(profile(args.transcript)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
