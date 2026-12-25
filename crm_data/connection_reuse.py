"""Keep a few finished database connections open for the next query.

Opening a connection takes several network round trips, and a page runs many
short queries. A caller still has a connection to itself while it uses it, and
still opens a new one when none is free, so nobody ever waits for a connection.
"""

import selectors
import threading
import time

MAX_IDLE_CONNECTIONS = 5
# Older ones are replaced, not tested: the database suspends after minutes
# without queries, and a network may drop a quiet connection without telling us.
MAX_IDLE_SECONDS = 120


class ConnectionReuse:
    def __init__(self, max_idle: int = MAX_IDLE_CONNECTIONS, max_idle_seconds: float = MAX_IDLE_SECONDS):
        self._max_idle = max_idle
        self._max_idle_seconds = max_idle_seconds
        self._lock = threading.Lock()
        self._idle: list[tuple[float, str, object]] = []

    def take(self, dsn: str):
        """The most recently used connection that is still good, or None."""
        while True:
            with self._lock:
                if not self._idle:
                    return None
                since, conn_dsn, conn = self._idle.pop()
            fresh = time.monotonic() - since <= self._max_idle_seconds
            if fresh and conn_dsn == dsn and _is_open_and_quiet(conn):
                return conn
            _close(conn)

    def give_back(self, dsn: str, conn) -> None:
        """Undo whatever the caller did not commit, then keep or close it.

        Never raises: the caller's own result or error is what matters.
        """
        if not _reset(conn):
            _close(conn)
            return
        now = time.monotonic()
        with self._lock:
            self._idle.append((now, dsn, conn))
            expired = [entry for entry in self._idle if now - entry[0] > self._max_idle_seconds]
            kept = [entry for entry in self._idle if now - entry[0] <= self._max_idle_seconds]
            surplus = max(len(kept) - self._max_idle, 0)
            self._idle = kept[surplus:]
        for _, _, old in expired + kept[:surplus]:
            _close(old)


def _reset(conn) -> bool:
    """Closing used to end an open transaction; a kept connection must do it itself."""
    try:
        from psycopg.pq import TransactionStatus

        if conn.closed:
            return False
        if conn.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR):
            conn.rollback()
        return conn.info.transaction_status == TransactionStatus.IDLE
    except Exception:
        return False


def _is_open_and_quiet(conn) -> bool:
    """False once the server hung up. An idle connection has nothing to read,
    so anything waiting on its socket is a goodbye; this costs no round trip."""
    try:
        if conn.closed:
            return False
        with selectors.DefaultSelector() as selector:
            selector.register(conn.fileno(), selectors.EVENT_READ)
            return not selector.select(timeout=0)
    except Exception:
        return False


def _close(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass
