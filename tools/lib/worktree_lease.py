#!/usr/bin/env python3
#: role: lib
"""Per-repo, per-worktree lifetime ownership leases with flock + /proc starttime."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import argparse  # noqa: E402
import errno  # noqa: E402
import fcntl  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from typing import NamedTuple, Sequence  # noqa: E402

from repo_scope import repo_scope_id  # noqa: E402

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_HELD = 10
EXIT_UNREADABLE = 11

LEASE_VERSION = 1


class LeaseError(RuntimeError):
    """Base error for worktree lease operations."""


class LeaseHeldError(LeaseError):
    """Raised when a worktree lease is already held by another live holder."""


class LeaseStatus(NamedTuple):
    held: bool
    unreadable: bool
    reason: str
    owner: str
    pid: int | None


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not name or name in ('.', '..') or '/' in name or '\\' in name or '\x00' in name:
        raise ValueError(f'invalid worktree name: {name!r}')
    return name


def lease_dir(repo: Path | str) -> Path:
    override = os.environ.get('WORKTREE_LEASE_DIR')
    if override:
        return Path(override)
    runtime = os.environ.get('XDG_RUNTIME_DIR') or '/tmp'
    return Path(runtime.rstrip('/')) / f'claude-worktree-leases-{repo_scope_id(repo)}'


def lock_path(repo: Path | str, name: str) -> Path:
    return lease_dir(repo) / f'{_validate_name(name)}.lock'


def meta_path(repo: Path | str, name: str) -> Path:
    return lease_dir(repo) / f'{_validate_name(name)}.json'


def process_start_ticks(pid: int) -> int | None:
    """Return Linux /proc/<pid>/stat field 22 (starttime in clock ticks), or None."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        raw = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    rparen = raw.rfind(')')
    if rparen < 0:
        return None
    fields = raw[rparen + 1:].split()
    if len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def _is_lock_busy(exc: OSError) -> bool:
    return isinstance(exc, BlockingIOError) or exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES)


def _atomic_write_json(target: Path, payload: dict[str, object]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=target.parent,
            prefix=f'.{target.name}.',
            suffix='.tmp',
            delete=False,
        ) as handle:
            tmp_path = handle.name
            json.dump(payload, handle, ensure_ascii=False)
            handle.write('\n')
            handle.flush()
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _peek_meta(meta: Path) -> tuple[str, int | None]:
    """Best-effort metadata read for diagnostics while lock is held by another process."""
    try:
        data = json.loads(meta.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return '', None
    if not isinstance(data, dict):
        return '', None
    owner = data.get('owner') if isinstance(data.get('owner'), str) else ''
    pid = data.get('pid')
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        pid = None
    return owner, pid


def _inspect_metadata(meta: Path) -> LeaseStatus:
    """Inspect <name>.json while holding LOCK_EX on <name>.lock."""
    try:
        raw = meta.read_text(encoding='utf-8')
    except FileNotFoundError:
        return LeaseStatus(held=False, unreadable=False, reason='no lease', owner='', pid=None)
    except (OSError, UnicodeDecodeError) as exc:
        return LeaseStatus(held=True, unreadable=True, reason=f'metadata unreadable: {exc}', owner='', pid=None)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return LeaseStatus(held=True, unreadable=True, reason=f'metadata corrupt: {exc}', owner='', pid=None)

    if not isinstance(data, dict):
        return LeaseStatus(held=True, unreadable=True, reason='metadata invalid: root is not an object', owner='', pid=None)

    pid = data.get('pid')
    recorded_ticks = data.get('start_ticks')
    owner = data.get('owner', '')

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return LeaseStatus(held=True, unreadable=True, reason='metadata invalid: bad pid', owner='', pid=None)
    if isinstance(recorded_ticks, bool) or not isinstance(recorded_ticks, int) or recorded_ticks < 0:
        return LeaseStatus(held=True, unreadable=True, reason='metadata invalid: bad start_ticks', owner='', pid=None)
    if not isinstance(owner, str):
        return LeaseStatus(held=True, unreadable=True, reason='metadata invalid: bad owner', owner='', pid=None)

    current_ticks = process_start_ticks(pid)
    if current_ticks is not None and current_ticks == recorded_ticks:
        return LeaseStatus(
            held=True,
            unreadable=False,
            reason=f'live holder pid={pid} owner={owner}',
            owner=owner,
            pid=pid,
        )
    if current_ticks is None:
        return LeaseStatus(
            held=False,
            unreadable=False,
            reason=f'dead holder pid={pid} owner={owner}',
            owner=owner,
            pid=pid,
        )
    return LeaseStatus(
        held=False,
        unreadable=False,
        reason=(
            f'stale holder pid={pid} reused '
            f'(recorded_ticks={recorded_ticks}, current_ticks={current_ticks})'
        ),
        owner=owner,
        pid=pid,
    )


class WorktreeLease:
    """Exclusive per-worktree lease backed by an open flock fd and metadata JSON."""

    def __init__(
        self,
        *,
        fd: int,
        lock_file: Path,
        meta_file: Path,
        name: str,
        owner: str,
        pid: int,
        start_ticks: int,
        tree: str,
    ) -> None:
        self._fd: int | None = fd
        self.lock_path = lock_file
        self.meta_path = meta_file
        self.name = name
        self.owner = owner
        self.pid = pid
        self.start_ticks = start_ticks
        self.tree = tree
        self._released = False

    def release(self) -> None:
        """Idempotently remove own metadata and release the flock."""
        if self._released or self._fd is None:
            return
        self._released = True
        fd = self._fd
        self._fd = None
        try:
            self._remove_own_metadata()
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def _remove_own_metadata(self) -> None:
        try:
            data = json.loads(self.meta_path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return
        if (
            isinstance(data, dict)
            and data.get('name') == self.name
            and data.get('owner') == self.owner
            and data.get('pid') == self.pid
            and data.get('start_ticks') == self.start_ticks
        ):
            try:
                self.meta_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __enter__(self) -> WorktreeLease:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def acquire(
    repo: Path,
    name: str,
    owner: str,
    *,
    pid: int | None = None,
    tree: Path | None = None,
) -> WorktreeLease:
    """Acquire an exclusive non-blocking lease for (repo, name)."""
    _validate_name(name)
    actual_pid = os.getpid() if pid is None else pid
    ticks = process_start_ticks(actual_pid)
    if ticks is None:
        raise ValueError(f'cannot determine start_ticks for pid {actual_pid}')

    lpath = lock_path(repo, name)
    mpath = meta_path(repo, name)
    lpath.parent.mkdir(parents=True, exist_ok=True)

    fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if _is_lock_busy(exc):
                held_owner, held_pid = _peek_meta(mpath)
                detail = f' (owner={held_owner} pid={held_pid})' if held_owner or held_pid is not None else ''
                raise LeaseHeldError(f'worktree lease already held for {name}{detail}') from exc
            raise

        existing = _inspect_metadata(mpath)
        if existing.unreadable:
            raise LeaseError(f'worktree lease metadata unreadable for {name}: {existing.reason}')
        if existing.held:
            raise LeaseHeldError(f'worktree lease already held for {name}: {existing.reason}')

        tree_str = str(tree) if tree is not None else ''
        payload = {
            'version': LEASE_VERSION,
            'name': name,
            'owner': owner,
            'pid': actual_pid,
            'start_ticks': ticks,
            'tree': tree_str,
        }
        _atomic_write_json(mpath, payload)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise

    return WorktreeLease(
        fd=fd,
        lock_file=lpath,
        meta_file=mpath,
        name=name,
        owner=owner,
        pid=actual_pid,
        start_ticks=ticks,
        tree=tree_str,
    )


def inspect(repo: Path, name: str) -> LeaseStatus:
    """Non-blocking inspection of a worktree lease."""
    _validate_name(name)
    lpath = lock_path(repo, name)
    mpath = meta_path(repo, name)

    if not lpath.exists() and not mpath.exists():
        return LeaseStatus(held=False, unreadable=False, reason='no lease', owner='', pid=None)

    try:
        lpath.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        return LeaseStatus(held=True, unreadable=True, reason=f'lock unreadable: {exc}', owner='', pid=None)

    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if _is_lock_busy(exc):
                owner, pid = _peek_meta(mpath)
                reason = f'lock held pid={pid} owner={owner}' if pid is not None or owner else 'lock held'
                return LeaseStatus(held=True, unreadable=False, reason=reason, owner=owner, pid=pid)
            return LeaseStatus(held=True, unreadable=True, reason=f'lock probe failed: {exc}', owner='', pid=None)

        return _inspect_metadata(mpath)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def guard_remove(
    repo: Path,
    name: str,
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
) -> tuple[str, int, str, str]:
    """Run cmd while holding the per-worktree LOCK_EX if and only if no live holder exists."""
    _validate_name(name)
    cmd_list = list(cmd)
    if not cmd_list:
        raise ValueError('cmd must not be empty')

    lpath = lock_path(repo, name)
    mpath = meta_path(repo, name)

    try:
        lpath.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        return ('unreadable', EXIT_UNREADABLE, '', f'lock unreadable: {exc}')

    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if _is_lock_busy(exc):
                owner, pid = _peek_meta(mpath)
                reason = f'lock held pid={pid} owner={owner}' if pid is not None or owner else 'lock held'
                return ('held', EXIT_HELD, '', reason)
            return ('unreadable', EXIT_UNREADABLE, '', f'lock probe failed: {exc}')

        status = _inspect_metadata(mpath)
        if status.unreadable:
            return ('unreadable', EXIT_UNREADABLE, '', status.reason)
        if status.held:
            return ('held', EXIT_HELD, '', status.reason)

        try:
            mpath.unlink(missing_ok=True)
        except OSError as exc:
            return ('unreadable', EXIT_UNREADABLE, '', f'cannot remove stale metadata: {exc}')

        proc = subprocess.run(
            cmd_list,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        return ('ran', proc.returncode, proc.stdout, proc.stderr)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _cli_check(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog='worktree_lease.py check')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--name', required=True)
    args = parser.parse_args(argv)
    try:
        status = inspect(Path(args.repo), args.name)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    print(status.reason)
    if status.unreadable:
        return EXIT_UNREADABLE
    if status.held:
        return EXIT_HELD
    return EXIT_OK


def _cli_guard_remove(argv: Sequence[str]) -> int:
    argv_list = list(argv)
    if '--' not in argv_list:
        print('usage: worktree_lease.py guard-remove --repo <repo> --name <name> -- <cmd...>', file=sys.stderr)
        return EXIT_USAGE
    sep = argv_list.index('--')
    opt_args = argv_list[:sep]
    cmd_args = argv_list[sep + 1:]
    if not cmd_args:
        print('guard-remove requires a command after --', file=sys.stderr)
        return EXIT_USAGE

    parser = argparse.ArgumentParser(prog='worktree_lease.py guard-remove')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--cwd', default=None)
    args = parser.parse_args(opt_args)

    try:
        state, rc, stdout, stderr = guard_remove(
            Path(args.repo),
            args.name,
            cmd_args,
            cwd=Path(args.cwd) if args.cwd else None,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE

    if state in ('held', 'unreadable'):
        if stderr:
            print(stderr, file=sys.stderr)
        return rc

    if stdout:
        sys.stdout.write(stdout)
        sys.stdout.flush()
    if stderr:
        sys.stderr.write(stderr)
        sys.stderr.flush()
    return rc


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        print(
            'usage: worktree_lease.py {check,guard-remove} ...\n'
            '  check --repo <repo> --name <name>\n'
            '  guard-remove --repo <repo> --name <name> [--cwd <dir>] -- <cmd...>',
            file=sys.stderr if not args else sys.stdout,
        )
        return EXIT_OK if args else EXIT_USAGE

    subcmd, rest = args[0], args[1:]
    if subcmd == 'check':
        return _cli_check(rest)
    if subcmd == 'guard-remove':
        return _cli_guard_remove(rest)

    print(f'unknown subcommand: {subcmd}', file=sys.stderr)
    return EXIT_USAGE


if __name__ == '__main__':
    raise SystemExit(main())
