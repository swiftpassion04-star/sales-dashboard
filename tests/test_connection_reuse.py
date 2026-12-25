"""One connection serves many queries, and never carries anything over."""

import socket
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from psycopg.pq import TransactionStatus

import neon_utils
from crm_data import connection_reuse
from crm_data.connection_reuse import ConnectionReuse


class FakeConnection:
    """A real socket pair, so "the server hung up" is the real thing."""

    def __init__(self):
        self.ours, self.server = socket.socketpair()
        self.closed = False
        self.rollbacks = 0
        self.commits = 0
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

    def fileno(self):
        return self.ours.fileno()

    def query(self, status=TransactionStatus.INTRANS):
        self.info.transaction_status = status

    def commit(self):
        self.commits += 1
        self.info.transaction_status = TransactionStatus.IDLE

    def rollback(self):
        self.rollbacks += 1
        self.info.transaction_status = TransactionStatus.IDLE

    def close(self):
        self.closed = True
        self.ours.close()
        self.server.close()


class ConnectionReuseTest(unittest.TestCase):
    def setUp(self):
        self.opened = []
        self.options = []
        self.dsn = "postgresql://first"

        def connect(dsn, **options):
            conn = FakeConnection()
            self.opened.append(conn)
            self.options.append(options)
            return conn

        for patcher in (
            patch.object(neon_utils, "_connection_reuse", ConnectionReuse()),
            patch.object(neon_utils, "require_neon_config", lambda: None),
            patch.object(neon_utils, "get_neon_database_url", lambda: self.dsn),
            patch.object(neon_utils.psycopg, "connect", connect),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(lambda: [c.close() for c in self.opened if not c.closed])

    def use(self, status=TransactionStatus.INTRANS):
        with neon_utils.neon_connection() as conn:
            conn.query(status)
        return conn

    def test_queries_in_a_row_share_one_connection(self):
        self.assertEqual(len({id(self.use()) for _ in range(5)}), 1)
        self.assertEqual(len(self.opened), 1)

    def test_prepared_statements_are_off(self):
        self.use()
        self.assertIsNone(self.options[0]["prepare_threshold"])

    def test_uncommitted_work_is_rolled_back(self):
        self.assertEqual(self.use().rollbacks, 1)

    def test_committed_work_is_not_rolled_back(self):
        with neon_utils.neon_connection() as conn:
            conn.query()
            conn.commit()
        self.assertEqual((conn.commits, conn.rollbacks), (1, 0))

    def test_an_error_reaches_the_caller_and_leaves_a_clean_connection(self):
        with self.assertRaisesRegex(ValueError, "the real problem"):
            with neon_utils.neon_connection() as conn:
                conn.query(TransactionStatus.INERROR)
                raise ValueError("the real problem")
        self.assertEqual(conn.rollbacks, 1)
        self.assertIs(self.use(), conn)

    def test_a_failed_rollback_does_not_replace_the_result_or_the_error(self):
        def lost():
            raise OSError("connection lost")

        with neon_utils.neon_connection() as conn:
            conn.query()
            conn.rollback = lost
        self.assertTrue(conn.closed)
        with self.assertRaisesRegex(ValueError, "the real problem"):
            with neon_utils.neon_connection() as second:
                second.query()
                second.rollback = lost
                raise ValueError("the real problem")
        self.assertTrue(second.closed)

    def test_a_connection_interrupted_mid_query_is_not_kept(self):
        for status in (TransactionStatus.ACTIVE, TransactionStatus.UNKNOWN):
            self.assertTrue(self.use(status).closed)

    def test_a_connection_the_caller_closed_is_not_kept(self):
        with neon_utils.neon_connection() as conn:
            conn.close()
        self.assertIsNot(self.use(), conn)

    def test_nested_blocks_get_separate_connections(self):
        with neon_utils.neon_connection() as outer, neon_utils.neon_connection() as inner:
            self.assertIsNot(outer, inner)

    def test_a_connection_the_server_closed_is_replaced(self):
        first = self.use()
        first.server.close()
        self.assertIsNot(self.use(), first)
        self.assertTrue(first.closed)

    def test_a_connection_with_unread_data_is_replaced(self):
        first = self.use()
        first.server.sendall(b"terminating connection")
        self.assertIsNot(self.use(), first)

    def test_a_connection_idle_for_too_long_is_replaced(self):
        with patch.object(connection_reuse.time, "monotonic", return_value=1000.0) as clock:
            first = self.use()
            clock.return_value += connection_reuse.MAX_IDLE_SECONDS
            self.assertIs(self.use(), first)
            clock.return_value += connection_reuse.MAX_IDLE_SECONDS + 1
            self.assertIsNot(self.use(), first)
        self.assertTrue(first.closed)

    def test_another_database_address_gets_its_own_connection(self):
        first = self.use()
        self.dsn = "postgresql://second"
        self.assertIsNot(self.use(), first)
        self.assertTrue(first.closed)

    def test_only_a_few_idle_connections_are_kept(self):
        blocks = [neon_utils.neon_connection() for _ in range(9)]
        for block in blocks:
            block.__enter__()
        for block in blocks:
            block.__exit__(None, None, None)
        still_open = [conn for conn in self.opened if not conn.closed]
        self.assertEqual(len(still_open), connection_reuse.MAX_IDLE_CONNECTIONS)
        self.assertEqual(still_open, self.opened[-connection_reuse.MAX_IDLE_CONNECTIONS:])

    def test_two_users_never_hold_the_same_connection(self):
        busy, clashes, guard = set(), [], threading.Lock()
        start = threading.Barrier(8)

        def user():
            start.wait()
            for _ in range(200):
                with neon_utils.neon_connection() as conn:
                    with guard:
                        clashes.extend([1] if id(conn) in busy else [])
                        busy.add(id(conn))
                    conn.query()
                    with guard:
                        busy.discard(id(conn))

        threads = [threading.Thread(target=user) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(clashes, [])


if __name__ == "__main__":
    unittest.main()
