#!/usr/bin/env python3
#: role: internal, lib
"""Version cache and per-repo lock for the protocol (`session-workflow/issues/432`).

materialize <upstream> <sha>   unpack the MANIFEST file set of <sha> into the version dir
lock-read <repo>               print the two lines of the repo's lock file
lock-write <repo> <sha> <upstream> [<trigger>]
consumers [--include <repo>]    list existing registered repos with services.sh
gc                             drop version dirs nobody points at or uses

The version dir is only a `git archive` cache: a missing one is re-unpacked.
exit: 0 ok, 2 bad arguments, 3 no lock file, 1 other failure.
"""
from __future__ import annotations

import fcntl
from datetime import datetime, timezone
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MARKER = '.protocol-core'
OLD_LOCK = Path('tools') / '.protocol-version'


def data_root() -> Path:
    base = os.environ.get('XDG_DATA_HOME') or str(Path.home() / '.local' / 'share')
    return Path(base) / 'session-workflow'


def _git(repo: str | Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True,
                          check=True).stdout


def ship_set(upstream: str, sha: str) -> list[str]:
    entries = [ln.strip() for ln in _git(upstream, 'show', f'{sha}:MANIFEST').splitlines()]
    entries = [e for e in entries if e and not e.startswith('#')]
    excludes = [e[1:] for e in entries if e.startswith('!')]
    tree = _git(upstream, 'ls-tree', '-r', '--name-only', sha).splitlines()
    out: list[str] = []
    for e in entries:
        if e.startswith('!'):
            continue
        hits = [p for p in tree if p.startswith(e)] if e.endswith('/') else [p for p in tree if p == e]
        out += hits
    def excluded(p: str) -> bool:
        return any(p.startswith(x) if x.endswith('/') else p == x for x in excludes)
    return sorted({p for p in out if not excluded(p)})


# These names identify a file's role rather than a particular protocol tool.
GENERIC_BASENAMES = {'__init__.py', '__main__.py', 'README', 'README.md',
                     'README.rst', 'LICENSE', 'LICENSE.md', '.gitignore', '.gitkeep'}


def report_consumer_references(upstream: Path, target: Path, removed: list[str]) -> None:
    """Report migration hazards before deleting any proven old ship-set file."""
    retired = set(removed)
    tracked = _git(target, 'ls-files', '-z').split('\0')
    consumers = [rel for rel in tracked if rel and rel not in retired
                 and not rel.startswith(('.scratch/', 'docs/plans/', 'docs/report/'))]
    needles = {(rel if Path(rel).name in GENERIC_BASENAMES else Path(rel).name,
                Path(rel).name) for rel in removed}
    references = []
    for rel in consumers:
        path = target / rel
        # Do not read through consumer symlinks (including directory symlinks).
        if any(p.is_symlink() for p in (path, *path.parents) if p != target and target in p.parents):
            continue
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b'\0' in data:
            continue
        for line_no, line in enumerate(data.decode('utf-8', errors='replace').splitlines(), 1):
            for needle, basename in sorted(needles):
                if needle in line:  # match-retired-reference
                    references.append(f'{rel}:{line_no}  {basename}')
    if references:
        print('移除後會失效的引用：')
        print('\n'.join('  ' + entry for entry in references))
    upstream_tests = {Path(rel).name for rel in _git(upstream, 'ls-files', '-z', '--', 'tests/').split('\0') if rel}
    duplicates = [rel for rel in consumers if rel.startswith('tests/')
                  and Path(rel).name in upstream_tests]
    if duplicates:  # report-test-copies
        print('可能殘留的協定測試複本：')
        print('\n'.join('  ' + rel for rel in duplicates))


class _Lock:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, 'a')

    def __enter__(self):
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *exc):
        self.f.close()


def materialize(upstream: str, sha: str) -> Path:
    root = data_root()
    target = root / sha
    with _Lock(root / '.lock'):
        if (target / MARKER).is_file():
            return target
        files = ship_set(upstream, sha)
        tmp = Path(tempfile.mkdtemp(prefix=f'.{sha}.', dir=root))
        try:
            archive = subprocess.run(['git', '-C', upstream, 'archive', sha, '--', *files],
                                     capture_output=True, check=True).stdout
            subprocess.run(['tar', '-x', '-C', str(tmp)], input=archive, check=True)
            (tmp / MARKER).write_text(f'{sha}\n# 上游：{Path(upstream).resolve()}\n')
            try:
                os.rename(tmp, target)
            except OSError:
                if not (target / MARKER).is_file():
                    raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return target


def lock_path(repo: str | Path) -> Path | None:
    r = subprocess.run(['git', '-C', str(repo), 'rev-parse', '--path-format=absolute',
                        '--git-common-dir'], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return Path(r.stdout.strip()) / 'session-workflow' / 'version'


def lock_read(repo: str | Path) -> str | None:
    new = lock_path(repo)
    for p in (new, Path(repo) / OLD_LOCK):
        if p is not None and p.is_file():
            return p.read_text()
    return None


def lock_write(repo: str, sha: str, upstream: str, trigger: str = 'install.sh') -> None:
    p = lock_path(repo)
    if p is None:
        raise RuntimeError(f'not a git repo: {repo}')
    p.parent.mkdir(parents=True, exist_ok=True)
    with _Lock(p.parent / '.version.lock'):
        old = lock_read(repo)
        old_sha = old.splitlines()[0].strip() if old and old.splitlines() else '-'
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix='.version.')
        with os.fdopen(fd, 'w') as f:
            f.write(f'{sha}\n# 上游：{upstream}\n')
        os.replace(tmp, p)
        if old_sha != sha:  # record-version-switch
            with (p.parent / 'version-history').open('a') as history:
                history.write(f'{datetime.now(timezone.utc).isoformat()}\t{old_sha}\t{sha}\t{trigger}\n')
    root = data_root()
    with _Lock(root / '.lock'):
        cons = root / 'consumers'
        have = cons.read_text().splitlines() if cons.is_file() else []
        me = str(Path(repo).resolve())
        if me not in have:
            cons.write_text('\n'.join(have + [me]) + '\n')


def consumers(include: str | None = None) -> list[str]:
    registry = data_root() / 'consumers'
    candidates = ([include] if include else [])
    candidates += registry.read_text().splitlines() if registry.is_file() else []
    result: list[str] = []
    for raw in candidates:
        if not raw.strip():
            continue
        repo = Path(raw).resolve()
        if not repo.is_dir() or not (repo / '.protocol/tools/services.sh').is_file():
            continue
        if str(repo) not in result:  # deduplicate-consumers
            result.append(str(repo))
    return result


def _in_use(dirs: list[Path]) -> set[Path]:
    used: set[Path] = set()
    def check(raw: str) -> None:
        if not raw.startswith('/'):
            return
        real = Path(os.path.realpath(raw))
        for d in dirs:
            if real == d or d in real.parents:
                used.add(d)
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        base = f'/proc/{pid}'
        try:
            check(os.readlink(f'{base}/cwd'))
        except OSError:
            pass
        try:
            for fd in os.listdir(f'{base}/fd'):
                try:
                    check(os.readlink(f'{base}/fd/{fd}'))
                except OSError:
                    pass
        except OSError:
            pass
        try:
            for a in Path(f'{base}/cmdline').read_bytes().split(b'\0'):
                check(a.decode(errors='replace'))
        except OSError:
            pass
    return used


def gc() -> list[str]:
    root = data_root()
    cons = root / 'consumers'
    alive = [c for c in (cons.read_text().splitlines() if cons.is_file() else []) if Path(c).is_dir()]
    if cons.is_file():
        cons.write_text(''.join(c + '\n' for c in alive))
    pointed = set()
    for c in alive:
        text = lock_read(c)
        if text:
            pointed.add(text.splitlines()[0].strip())
    versions = [d for d in root.iterdir() if d.is_dir() and (d / MARKER).is_file()] if root.is_dir() else []
    versions.sort(key=lambda d: (d / MARKER).stat().st_mtime, reverse=True)
    newest = {d.name for d in versions[:2]}
    cand = [d.resolve() for d in versions if d.name not in pointed and d.name not in newest]
    busy = _in_use(cand) if cand else set()
    removed = []
    for d in cand:
        if d not in busy:
            shutil.rmtree(d)
            removed.append(d.name)
    return removed


def main(argv: list[str]) -> int:
    cmd, args = (argv[0] if argv else ''), argv[1:]
    try:
        if cmd == 'materialize' and len(args) == 2:
            print(materialize(*args))
        elif cmd == 'lock-read' and len(args) == 1:
            text = lock_read(args[0])
            if text is None:
                print(f'no lock file for {args[0]}', file=sys.stderr)
                return 3
            sys.stdout.write(text)
        elif cmd == 'lock-write' and len(args) in (3, 4):
            lock_write(*args)
        elif cmd == 'consumers' and (not args or (len(args) == 2 and args[0] == '--include')):
            for repo in consumers(args[1] if args else None):
                print(repo)
        elif cmd == 'gc' and not args:
            for name in gc():
                print(f'removed {name}')
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (subprocess.CalledProcessError, OSError, RuntimeError) as e:
        print(f'protocol_core: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
