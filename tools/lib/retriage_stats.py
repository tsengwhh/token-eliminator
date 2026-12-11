#!/usr/bin/env python3
#: role: lib
"""Re-triage rate for `board.py --stats`: how often a ticket decided out of needs-triage comes back."""

from __future__ import annotations


def retriage_counts(history: dict) -> tuple[int, int]:
    """(returned, exits): needs-triage exits, and those followed by another needs-triage."""
    returned = exits = 0
    for states in history.values():
        states = [s for s in states if s is not None]
        for i, state in enumerate(states):
            if state != 'needs-triage' or i + 1 >= len(states) or states[i + 1] == 'needs-triage':
                continue
            exits += 1
            rest = states[i + 1:]
            if 'needs-triage' in rest:
                returned += 1
    return returned, exits


def retriage_line(retriage: tuple[int, int]) -> str:
    returned, exits = retriage
    rate = f'{returned / exits * 100:.1f}%' if exits else '-'
    return f'  Re-triage Rate  裁決後再回 needs-triage {returned} / {exits} 次 = {rate}'
