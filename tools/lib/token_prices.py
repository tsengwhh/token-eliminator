#!/usr/bin/env python3
#: role: lib
"""The one price table, and the one API-equivalent cost formula (`issues/583`).

claude and codex are both subscriptions, so no leg is ever billed per token;
`estimate_usd` prices a leg's token counts at published API rates so every
`legs.tsv` row -- PUSH or decider, claude or codex -- carries a comparable
dollar figure. A model with no rate on file, or a required count that is `?`,
gives `None` (the caller writes `?`), never `0`.
"""

from __future__ import annotations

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
    # codex has no cache-write charge. Standard price, 2026-11-25 WebSearch
    # (several third-party sources agree); the official price page was NOT
    # checked directly, and the >272K-request tier (input 4.0, cached 0.2) is
    # deliberately not applied (`issues/583`: 不實作分級價).
    'gpt-6.1-sol': {
        'input': 2.0, 'output': 10.0,
        'cache_read': 0.10, 'cache_write_5m': 0.0, 'cache_write_1h': 0.0,
    },
    # Google AI Studio / Vertex AI Standard Paid Tier, 2026-11-26 WebSearch
    # (`issues/587`): output includes thinking tokens; no cache-write charge.
    'gemini-4-neon': {
        'input': 3.0, 'output': 15.0,
        'cache_read': 0.15, 'cache_write_5m': 0.0, 'cache_write_1h': 0.0,
    },
    # Introductory rate through 2026-12-31 (`issues/587`).
    'gemini-3.8-flash': {
        'input': 0.75, 'output': 3.75,
        'cache_read': 0.075, 'cache_write_5m': 0.0, 'cache_write_1h': 0.0,
    },
}

_EFFORT_SUFFIXES = ('-xhigh', '-high', '-medium', '-low')


def _lookup_rates(model: str | None) -> dict[str, float] | None:
    """Resolve `model` in `RATES_USD_PER_MTOK`, stripping one agy effort suffix if needed."""
    name = model or ''
    rates = RATES_USD_PER_MTOK.get(name)
    if rates is not None:
        return rates
    for suffix in _EFFORT_SUFFIXES:
        if name.endswith(suffix):
            return RATES_USD_PER_MTOK.get(name[:-len(suffix)])
    return None


def _count(value) -> int | None:
    """A token count, or `None` for `?`/missing/non-numeric (never a silent 0)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def estimate_usd(model, *, input_tokens, cached_input_tokens,
                 cache_write_input_tokens=0, output_tokens,
                 input_includes_cached: bool,
                 cache_write_1h_input_tokens=0) -> float | None:
    """API-equivalent USD for one leg, or `None` when it cannot be priced.

    claude (`input_includes_cached=False`): `input_tokens` excludes cache
    reads/writes; each is priced on its own. `cache_write_input_tokens` is
    the 5m-TTL share, `cache_write_1h_input_tokens` the 1h share.

    codex (`input_includes_cached=True`): `input_tokens` already contains the
    cached part, so only `input - cached` is billed at the input rate.
    `output_tokens` already contains reasoning tokens -- they are not added
    again -- and there is no cache-write charge, so a `?` there is ignored.
    """
    rates = _lookup_rates(model)
    if rates is None:
        return None
    inp, cached, out = _count(input_tokens), _count(cached_input_tokens), _count(output_tokens)
    if inp is None or cached is None or out is None:
        return None
    if input_includes_cached:
        if inp < cached:
            return None
        return ((inp - cached) * rates['input'] + cached * rates['cache_read']
                + out * rates['output']) / 1_000_000
    write_5m, write_1h = _count(cache_write_input_tokens), _count(cache_write_1h_input_tokens)
    if write_5m is None or write_1h is None:
        return None
    return (inp * rates['input'] + out * rates['output'] + cached * rates['cache_read']
            + write_5m * rates['cache_write_5m'] + write_1h * rates['cache_write_1h']) / 1_000_000
