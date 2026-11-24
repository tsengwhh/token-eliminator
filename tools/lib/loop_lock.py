#: role: lib
"""Bound singleton startup waits so a brief lock probe cannot evict a service."""
import fcntl
import time


def acquire(handle, wait_seconds: float) -> bool:
    """Try immediately, then retry nonblocking acquisition until the deadline."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.05, remaining))
