#!/usr/bin/env python3
#: role: lib
"""The one price table, and the one API-equivalent cost formula (`issues/583`)."""

from __future__ import annotations

RATES_USD_PER_MTOK: dict[str, dict[str, float]] = {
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
    'gpt-6.1-sol': {
        'input': 2.0, 'output': 10.0,
        'cache_read': 0.10, 'cache_write_5m': 0.0, 'cache_write_1h': 0.0,
    },
    'gemini-4-neon': {
        'input': 3.0, 'output': 15.0,
        'cache_read': 0.15, 'cache_write_5m': 0.0, 'cache_write_1h': 0.0,
    },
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
    """API-equivalent USD for one leg, or `None` when it cannot be priced."""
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
