#!/usr/bin/env python3
#: role: lib
"""PUSH watcher decisions and the process observation boundary."""
from __future__ import annotations


def termination_reason(now_wall: float, first_letgo: float | None,
                       letgo_grace: float) -> str:
    if first_letgo is not None and now_wall - first_letgo >= letgo_grace:
        return 'letgo_grace'
    return ''


def first_letgo_time(lines: list[str], ticket: str, stage: str) -> float | None:
    from datetime import datetime

    try:
        for line in lines:
            fields = line.split('\t')
            if (len(fields) >= 4 and fields[1] == ticket
                    and fields[2] == stage and fields[3].startswith('let-go:')):
                return datetime.fromisoformat(fields[0]).timestamp()
    except ValueError:
        pass
    return None


def activity_decision(now: float, activity: float,
                      last_sig: tuple[int, int] | None,
                      sig: tuple[int, int] | None,
                      stall: float) -> tuple[float, tuple[int, int] | None, str]:
    if sig is not None and sig != last_sig:
        if last_sig is not None or sig[1] > 0:
            activity = now
        last_sig = sig
    return activity, last_sig, 'stalled' if now - activity > stall else ''


def commit_decision(last_commit: str | None, fields: list[str]) -> tuple[str | None, bool]:
    commit = fields[0] if fields else None
    return commit, commit != last_commit


def commit_baseline(started_wall: float, fields: list[str]) -> float:
    return max(started_wall, float(fields[1])) if fields else started_wall


def stall_check_due(now: float, next_check: float) -> bool:
    return now >= next_check


def warning_due(now_wall: float, baseline: float, no_commit: float,
                warning_exists: bool) -> bool:
    return now_wall - baseline > no_commit and not warning_exists


def main() -> None:
    import os, re, signal, subprocess, sys, time
    from pathlib import Path
    pid = int(sys.argv[1])
    repo, session, marker, ticket, run, core_notify, activity_file, gate_record = sys.argv[2:]
    clock = time.monotonic
    started = clock()
    started_wall = time.time()
    activity = started
    poll = float(os.environ.get('CLAUDE_PUSH_STALL_POLL_SECONDS', '60'))
    stall = float(os.environ.get('CLAUDE_PUSH_STALL_SECONDS', '660'))
    letgo_poll = float(os.environ.get('CLAUDE_PUSH_LETGO_POLL_SECONDS', '5'))
    letgo_grace = float(os.environ.get('CLAUDE_PUSH_LETGO_GRACE_SECONDS', '30'))
    first_letgo = None
    next_stall_check = started + poll
    no_commit = float(os.environ.get('CLAUDE_PUSH_NO_COMMIT_SECONDS', '1200'))
    project = re.sub(r'[^a-zA-Z0-9]', '-', repo)
    transcript = Path(activity_file) if activity_file else Path(os.environ.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude'))) / 'projects' / project / (session + '.jsonl')
    try:
        _st = transcript.stat()
        last_sig = (_st.st_mtime_ns, _st.st_size)
    except FileNotFoundError:
        last_sig = None
    warning = Path(marker + '.no-commit')
    notify = os.environ.get('CLAUDE_PUSH_NOTIFY_BIN', core_notify)
    last_commit = None

    def alive():
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def tell(message):
        try:
            subprocess.run([notify, message], timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def terminate(reason):
        Path(marker + '.' + reason).touch()
        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 5
            while alive() and time.monotonic() < deadline:
                time.sleep(.1)
            if alive():
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    while alive():
        time.sleep(min(poll, letgo_poll))
        if not alive():
            break
        now = clock()
        now_wall = time.time()
        if first_letgo is None:
            try:
                first_letgo = first_letgo_time(
                    Path(gate_record).read_text().splitlines(), ticket,
                    os.environ['CLAUDE_PUSH_STAGE'])
            except (OSError, ValueError):
                pass
        reason = termination_reason(now_wall, first_letgo, letgo_grace)
        if reason:
            terminate(reason)
            break
        if not stall_check_due(now, next_stall_check):
            continue
        next_stall_check = now + poll
        try:
            st = transcript.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            sig = None
        activity, last_sig, reason = activity_decision(now, activity, last_sig, sig, stall)
        if reason:
            terminate(reason)
            tell(f'{ticket} PUSH 棒 {run} 已 {int((now - activity) / 60)} 分鐘沒有動靜（輸出／transcript 沒長），已收掉')
            break
        baseline = started_wall
        try:
            result = subprocess.run(['git', '-C', repo, 'log', '-1', '--format=%H %ct',
                                     'master..' + os.environ['CLAUDE_PUSH_BRANCH']],
                                    capture_output=True, text=True, timeout=5)
            fields = result.stdout.split()
            commit, reset_warning = commit_decision(last_commit, fields)
            if reset_warning:
                warning.unlink(missing_ok=True)
                last_commit = commit
            baseline = commit_baseline(started_wall, fields)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        if warning_due(now_wall, baseline, no_commit, warning.exists()):
            warning.write_text(str(baseline))
            tell(f'{ticket} PUSH 棒 {run} 已 {int((now_wall - baseline) / 60)} 分鐘沒有 commit')


if __name__ == "__main__":
    main()
