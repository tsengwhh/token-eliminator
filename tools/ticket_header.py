#: role: lib
"""Shared readers for the leading ticket header block."""
from __future__ import annotations


def block(text: str) -> list[str]:
    """Lines before the first blank line, without CR line endings."""
    lines = []
    for line in text.split('\n'):
        line = line.rstrip('\r')
        if not line.strip():
            break
        lines.append(line)
    return lines


def status(text: str) -> str | None:
    """Lowercase Status from line one only."""
    first = text.split('\n', 1)[0]
    if first.lower().startswith('status:'):
        return first.split(':', 1)[1].strip().lower()
    return None


def owner(text: str) -> str | None:
    """Lowercase Owner from line two only."""
    lines = text.split('\n', 2)
    if len(lines) > 1 and lines[1].lower().startswith('owner:'):
        return lines[1].split(':', 1)[1].strip().lower()
    return None


def field(text: str, key: str) -> str | None:
    """First exact Key in the block, preserving value case."""
    for line in block(text):
        if line.startswith(key + ':'):
            return line[len(key) + 1:].strip()
    return None


def fields(text: str) -> dict[str, str]:
    """All colon-separated fields; the first occurrence of each key wins."""
    result: dict[str, str] = {}
    for line in block(text):
        key, sep, value = line.partition(':')
        if sep:
            result.setdefault(key.strip(), value.strip())
    return result
