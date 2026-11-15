#!/usr/bin/env python3
#: usage: ./.protocol/tools/premise_gate.py <票檔>
#: role: cli, lib
"""Share push_one's heading-only premise check with the routing gate."""
import re
import sys
from pathlib import Path


def has_premise(text: str) -> bool:
    return re.search(r'^## 前提查證', text, re.MULTILINE) is not None


def main() -> int:
    path = Path(sys.argv[1])
    if has_premise(path.read_text(encoding='utf-8')):
        return 0
    print(f'{path}: 沒有「## 前提查證」那一節', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
