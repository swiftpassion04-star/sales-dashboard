from contextlib import contextmanager
from unittest.mock import Mock
import neon_utils as neon


def test_manual_order_capabilities_are_read_together_and_reused(monkeypatch):
    query = neon._manual_order_schema_capabilities
    query.clear()
    cursor = Mock()
    cursor.fetchone.return_value = {"import_columns": ["quantity", "address"], "order_tables": ["crm_orders"]}
    opens = []

    @contextmanager
    def open_cursor():
        yield cursor

    @contextmanager
    def connect():
        opens.append(True)
        yield Mock(cursor=open_cursor)

    monkeypatch.setattr(neon, "neon_connection", connect)
    try:
        expected = (frozenset({"quantity", "address"}), frozenset({"crm_orders"}))
        assert query() == expected
        assert query() == expected
        assert len(opens) == 1
        assert cursor.execute.call_count == 1
        statement = cursor.execute.call_args.args[0]
        assert "information_schema.columns" in statement and "information_schema.tables" in statement
    finally:
        query.clear()
