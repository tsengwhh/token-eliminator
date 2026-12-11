#: role: lib
import hashlib
from pathlib import Path
import subprocess
import time


class Turn:
    def __init__(self, proc, lane, subject, tree, claims, snapshot, owner, on_success, undo, on_failure=None,
                 record: Path | None = None):
        self.proc, self.lane, self.subject, self.tree = proc, lane, subject, tree
        self.claims, self.snapshot, self.owner = claims, snapshot, owner
        self.on_success, self.undo, self.on_failure = on_success, undo, on_failure
        self.record = record


def submit(scheduler, prefix, content, subject, lane, on_success, undo, on_failure,
           deferred, retry_seconds, max_failures):
    item = (prefix, content, subject, lane, on_success, undo, on_failure)
    key = hashlib.sha256(repr(item[:4]).encode()).hexdigest()
    state = scheduler.deliveries.setdefault(
        key, dict(status='pending', failures=0, retry_at=0, prefix=prefix, subject=subject))

    def retain():
        if undo is None and not any(entry[:4] == item[:4] for entry in scheduler.backlog):
            scheduler.backlog.append(item)

    def pending():
        state['status'] = 'pending'
        print(f'event {key} pending {prefix} subject={subject}', flush=True)
        if undo is not None:
            undo()
        retain()

    if state['status'] in ('running', 'confirmed'):
        return deferred
    if state['status'] == 'failed' or time.monotonic() < state['retry_at']:
        if undo is not None:
            undo()
        retain()
        return deferred
    if subject is not None and any(t.subject == subject for t in scheduler.turns):
        pending()
        return deferred

    def succeeded():
        state['status'] = 'confirmed'
        print(f'event {key} confirmed {prefix} subject={subject}', flush=True)
        if on_success is not None:
            on_success()

    def failed():
        state['failures'] += 1
        state['retry_at'] = time.monotonic() + retry_seconds
        state['status'] = 'failed' if state['failures'] >= max_failures else 'pending'
        print(f'event {key} {state["status"]} {prefix} subject={subject} '
              f'failures={state["failures"]} retry_at={state["retry_at"]}'
              + (' 人工處理；事件與工作樹保留' if state['status'] == 'failed' else ''), flush=True)
        callback = on_failure if on_failure is not None else undo
        if callback is not None:
            callback()
        retain()

    state['status'] = 'running'
    print(f'event {key} starting {prefix} subject={subject}', flush=True)
    return scheduler._submit(prefix, content, subject, lane, succeeded, pending, failed)


def forget(scheduler, prefix, subject=None, *, keep_subjects=None):
    deliveries = getattr(scheduler, 'deliveries', None)
    if deliveries is None:
        return
    prefixes = (prefix,) if isinstance(prefix, str) else prefix
    for key, state in list(deliveries.items()):
        if state.get('prefix') not in prefixes:
            continue
        if subject is not None and state.get('subject') != subject:
            continue
        if keep_subjects is not None and state.get('subject') in keep_subjects:
            continue
        del deliveries[key]

    deferred_since = getattr(scheduler, '_deferred_since', {})
    deferred_notified = getattr(scheduler, '_deferred_notified', set())
    for key in set(deferred_since) | deferred_notified:
        event_prefix, event_subject, _lane = key
        if event_prefix not in prefixes:
            continue
        if subject is not None and event_subject != subject:
            continue
        if keep_subjects is not None and event_subject in keep_subjects:
            continue
        deferred_since.pop(key, None)
        deferred_notified.discard(key)


class SerialDelivery:
    def __init__(self, runner):
        self.turns = []
        self.backlog = []
        self.deliveries = {}
        self._runner = runner

    def submit(self, prefix, content, subject, lane, on_success, undo, on_failure,
               deferred, retry_seconds, max_failures):
        return submit(self, prefix, content, subject, lane, on_success, undo, on_failure,
                      deferred, retry_seconds, max_failures)

    def _submit(self, prefix, content, subject, lane, succeeded, pending, failed):
        return self._runner(prefix, content, subject, lane, succeeded, pending, failed)

    def retry_backlog(self, deferred, retry_seconds, max_failures):
        pending, self.backlog = self.backlog, []
        for item in pending:
            self.submit(*item, deferred, retry_seconds, max_failures)


def unchanged(tree):
    for args in (['status', '--porcelain'], ['diff', '--name-only', 'master...HEAD']):
        check = subprocess.run(['git', '-C', str(tree), *args],
                               capture_output=True, text=True)
        if check.returncode != 0 or check.stdout.strip():
            return False
    return True


def report_lost_tickets(repo: Path, branch: str, notify) -> list[str]:
    result = subprocess.run(
        ['git', '-C', str(repo), 'diff', '--name-only', '--diff-filter=A',
         f'master...{branch}', '--', '.scratch/*/issues/*.md'],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    tickets = [line for line in result.stdout.splitlines() if line.strip()]
    if not tickets:
        return []
    message = f'裁決回合 {branch} 落地被丟棄，新開的票沒有落地（分支保留）：{" ".join(tickets)}'
    print(message, flush=True)
    notify(message)
    return tickets
