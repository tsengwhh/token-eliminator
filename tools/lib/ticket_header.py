#: role: lib
#: usage: python3 ./.protocol/tools/lib/ticket_header.py set [--status S] [--owner O] [--stage G] <file> | get <Key>
"""Ticket header vocabulary, documented transitions, readers and writes."""
from __future__ import annotations


OWNERS = ('decider', 'push')

STAGE_OPEN = 'open'
STAGE_IMPLEMENT = 'implement'
STAGE_REVIEW = 'review'
STAGE_CLOSE = 'close'
STAGE_PARKED = 'parked'
STAGE_CLOSED = 'closed'
STAGES = (STAGE_OPEN, STAGE_IMPLEMENT, STAGE_REVIEW, STAGE_CLOSE, STAGE_PARKED, STAGE_CLOSED)

STATUS_TO_STAGE = {
    'draft': STAGE_OPEN,
    'ready-for-agent': STAGE_IMPLEMENT,
    'needs-review': STAGE_REVIEW,
    'needs-close': STAGE_CLOSE,
    'needs-triage': STAGE_CLOSE,
    'ready-for-human': STAGE_PARKED,
    'needs-info': STAGE_PARKED,
    'resolved': STAGE_CLOSED,
    'wontfix': STAGE_CLOSED,
}
STATUSES = tuple(STATUS_TO_STAGE)
LEG_STAGES = ('implement', 'review', 'close', 'triage')
MERGEABLE_LEG_STAGES = ('implement', 'review', 'close')
DISPATCHABLE_STAGES = ('implement', 'review')

TRANSITIONS: dict[str, frozenset[str]] = {
    'draft': frozenset({'needs-triage'}),
    'needs-triage': frozenset({'ready-for-agent', 'ready-for-human'}),
    'ready-for-human': frozenset({'ready-for-agent'}),
    'ready-for-agent': frozenset({'needs-review', 'needs-close', 'wontfix', 'needs-triage'}),
    'needs-review': frozenset({'needs-close', 'needs-triage', 'ready-for-agent'}),
    'needs-close': frozenset({'resolved', 'ready-for-agent'}),
    'needs-info': frozenset(),
    'resolved': frozenset(),
    'wontfix': frozenset(),
}


def set_header(text: str, *, status: str | None = None,
               owner: str | None = None, stage: str | None = None) -> str:
    """Replace selected fields verbatim; validate status/owner, not transitions."""
    lines = text.split('\n')
    keys = ('Status', 'Owner', 'Stage')
    if len(lines) < 2 or any(not lines[i].startswith(key + ':')
                             for i, key in enumerate(keys[:2])):
        raise ValueError('Expected Status:, Owner: on the first two lines')
    if len(lines) < 3 or not lines[2].startswith('Stage:'):
        stage = None
    values = [value if value is not None else lines[i].split(':', 1)[1].strip()
              for i, value in enumerate((status, owner))]
    if values[0] not in STATUSES or values[1] not in OWNERS:
        raise ValueError('Invalid ticket status or owner')
    for i, value in enumerate((status, owner, stage)):
        if value is not None:
            ending = '\r' if lines[i].endswith('\r') else ''
            lines[i] = f'{keys[i]}: {value}{ending}'
    return '\n'.join(lines)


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


def stage(text: str) -> str | None:
    """Derive the ticket stage from its status."""
    return STATUS_TO_STAGE.get(status(text) or '')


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


def main() -> None:
    """Read a field from stdin or update a file without newline translation."""
    import argparse
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    get = commands.add_parser('get')
    get.add_argument('key')
    update = commands.add_parser('set')
    for key in ('status', 'owner', 'stage'):
        update.add_argument('--' + key)
    update.add_argument('file', type=Path)
    args = parser.parse_args()
    if args.command == 'get':
        text = sys.stdin.read()
        print((stage(text) if args.key == 'Stage' else field(text, args.key)) or '')
    else:
        try:
            text = args.file.read_bytes().decode('utf-8')
            result = set_header(text, status=args.status, owner=args.owner, stage=args.stage)
        except ValueError as exc:
            parser.error(str(exc))
        args.file.write_bytes(result.encode('utf-8'))


if __name__ == '__main__':
    main()
