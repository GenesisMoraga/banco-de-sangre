"""Real concurrency on PostgreSQL for integration tests (plan section 7, risk 1).

Each worker runs in its own thread with its own connection, closed when it ends. Threads are
synchronized on the inventory lock as pg_locks shows it, with events, never with fixed sleeps:
the short sleep in wait_until() only paces the polling of that observation. Every wait has a
timeout and fails the test instead of hanging.
"""

import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final

from django.db import connection, connections, transaction

from blood_bank.services.inventory import INVENTORY_LOCK_KEY

TIMEOUT_SECONDS: Final = 20
# How long a LockHolder waits for the inventory lock, below TIMEOUT_SECONDS so the attempt always
# ends first. Read on each use, so a test can lower it.
HOLDER_LOCK_TIMEOUT: Final = "10s"
_POLL_SECONDS: Final = 0.01


class Worker(threading.Thread):
    """Runs a function in its own thread and connection; keeps its result or its exception."""

    def __init__(self, function: Callable[[], object]) -> None:
        super().__init__(daemon=True)
        self._function = function
        self.result: object = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self._function()
        except BaseException as error:
            self.error = error
        finally:
            # Django connections belong to their thread: close this one's.
            connections.close_all()

    def value(self) -> object:
        """The result, or the worker's exception raised here."""
        if self.error is not None:
            raise self.error
        return self.result


def inventory_lock_waiters() -> int:
    """Sessions waiting for the inventory lock in this database (pg_locks spans the cluster)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 0"
            " AND objid = %s AND NOT granted"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
            [INVENTORY_LOCK_KEY],
        )
        return cursor.fetchone()[0]


def other_client_sessions() -> int:
    """Client connections to this database other than this one."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
            " AND backend_type = 'client backend' AND pid <> pg_backend_pid()"
        )
        return cursor.fetchone()[0]


def wait_until(condition: Callable[[], bool], what: str, workers: tuple[Worker, ...] = ()) -> None:
    """Poll condition until it holds; fail on timeout or as soon as a worker ends early."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while not condition():
        for worker in workers:
            if not worker.is_alive():
                raise AssertionError(f"a worker ended while waiting for {what}") from worker.error
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(_POLL_SECONDS)


class LockHolder:
    """Holds the inventory lock from its own thread and connection until release().

    Taking the lock waits at most HOLDER_LOCK_TIMEOUT. If it fails, entering raises with the
    PostgreSQL error as the cause, after the thread has ended and closed its connection.
    """

    def __init__(self) -> None:
        self._attempted = threading.Event()
        self._acquired = threading.Event()
        self._released = threading.Event()
        self._thread = Worker(self._hold)

    def _hold(self) -> None:
        with transaction.atomic(), connection.cursor() as cursor:
            try:
                cursor.execute("SELECT set_config('lock_timeout', %s, true)", [HOLDER_LOCK_TIMEOUT])
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [INVENTORY_LOCK_KEY])
                self._acquired.set()
            finally:
                self._attempted.set()
            if not self._released.wait(TIMEOUT_SECONDS):
                raise TimeoutError("The inventory lock was never released.")

    def __enter__(self) -> "LockHolder":
        self._thread.start()
        self._attempted.wait(TIMEOUT_SECONDS)
        if not self._acquired.is_set():
            self._released.set()
            self._thread.join(TIMEOUT_SECONDS)
            raise AssertionError("Could not take the inventory lock.") from self._thread.error
        return self

    def release(self) -> None:
        self._released.set()
        self._thread.join(TIMEOUT_SECONDS)
        assert not self._thread.is_alive(), "the lock holder did not finish"
        self._thread.value()

    def __exit__(self, exc_type, error, traceback) -> None:
        try:
            self.release()
        except Exception as cleanup_error:
            if error is None:
                raise
            # Keep the test's own failure; the cleanup one only adds to it.
            error.add_note(f"Releasing the inventory lock also failed: {cleanup_error!r}")


def contend(
    *functions: Callable[[], object], while_waiting: Callable[[], None] | None = None
) -> tuple[Worker, ...]:
    """Run each function in its own worker, all blocked on the inventory lock, then let them go.

    The lock is held until every worker waits for it, so they really run under contention, in
    the order PostgreSQL grants the lock, and never one after another by chance. while_waiting
    runs just before the release. Every started worker is joined and its connection closed, even
    when the test fails; a failure to take the lock is raised as it is.
    """
    workers = tuple(Worker(function) for function in functions)
    started = []
    try:
        with LockHolder():
            for worker in workers:
                worker.start()
                started.append(worker)
            wait_until(
                lambda: inventory_lock_waiters() == len(workers),
                f"{len(workers)} workers to wait for the inventory lock",
                workers,
            )
            if while_waiting is not None:
                while_waiting()
    finally:
        for worker in started:
            worker.join(TIMEOUT_SECONDS)
    assert not any(worker.is_alive() for worker in workers), "a worker did not finish"
    wait_until(lambda: other_client_sessions() == 0, "the worker connections to close")
    return workers


class TickingClock:
    """A thread-safe time provider: each call is one second after the previous one, so the
    processed_at of concurrent requests shows the order in which they took the lock."""

    def __init__(self, start: datetime) -> None:
        self._next = start
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            current = self._next
            self._next += timedelta(seconds=1)
            return current
