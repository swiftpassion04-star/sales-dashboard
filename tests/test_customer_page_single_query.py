from contextlib import contextmanager
from copy import deepcopy

import neon_utils as neon


class Cursor:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))

    def fetchall(self):
        return deepcopy(self.result)

    def fetchone(self):
        return {"total": 7}


def configure(monkeypatch, result):
    cur = Cursor(result)
    @contextmanager
    def connection():
        class Connection:
            @contextmanager
            def cursor(self):
                yield cur
        yield Connection()
    monkeypatch.setattr(neon, "neon_connection", connection)
    monkeypatch.setattr(neon, "ensure_crm_data_imports_schema", lambda: True)
    return cur


def test_search_runs_one_query_and_does_not_return_internal_total(monkeypatch):
    cur = configure(monkeypatch, [{"id": "7", "team_side": "CRM", "customer_result_total": 7}])
    rows, total = neon.fetch_customer_page({"keyword": "sample"}, 25, 1, enforce_user_scope=False)
    assert total == 7
    assert rows == [{"id": "7", "team_side": "CRM"}]
    assert len(cur.calls) == 1
    sql, args = cur.calls[0]
    assert sql.count("with recursive") == 1
    assert sql.count("%s") == len(args)


def test_no_rows_on_later_page_still_returns_total(monkeypatch):
    cur = configure(monkeypatch, [{"id": None, "customer_result_total": 7}])
    assert neon.fetch_customer_page({"staff": "Alpha", "keyword": "sample"}, 25, 99, enforce_user_scope=False) == ([], 7)
    assert len(cur.calls) == 1
    assert cur.calls[0][0].count("%s") == len(cur.calls[0][1])
