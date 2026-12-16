"""Opt-in disposable PostgreSQL integration test (never uses live DSNs)."""
import os
import tempfile
import json
import subprocess
import re
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from crm_data import sheet_catalog


@contextmanager
def pglite_connections(module_path):
    code = """
    const { PGlite } = require(process.argv[1]);
    const readline = require('readline');
    const db = new PGlite();
    (async () => {
      for await (const line of readline.createInterface({input:process.stdin})) {
        try {
          const [sql, params] = JSON.parse(line);
          const result = params.length ? await db.query(sql, params) : (await db.exec(sql)).at(-1);
          console.log(JSON.stringify({rows:result?.rows ?? []}));
        } catch (e) { console.log(JSON.stringify({error:e.message})); }
      }
      await db.close();
    })();
    """
    process = subprocess.Popen(["node", "-e", code, module_path], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True)
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def execute(self, sql, params=()):
            indexes = iter(range(1, len(params) + 1))
            sql = re.sub("%s", lambda _: f"${next(indexes)}", sql)
            process.stdin.write(json.dumps([sql, list(params)]) + "\n")
            process.stdin.flush()
            result = json.loads(process.stdout.readline())
            if "error" in result:
                raise RuntimeError(result["error"])
            self.rows = result["rows"]
            return self
        def cursor(self):
            return self
        def fetchall(self):
            return self.rows
        def fetchone(self):
            return self.rows[0] if self.rows else None
        def commit(self):
            self.execute("commit")

    @contextmanager
    def connect():
        conn = Connection()
        conn.execute("begin")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.execute("rollback")
            raise
    try:
        yield connect
    finally:
        process.stdin.close()
        process.wait(timeout=20)
        process.stdout.close()


@contextmanager
def native_connections():
    import pgserver
    import psycopg
    from psycopg.rows import dict_row
    with tempfile.TemporaryDirectory() as tmp, pgserver.get_server(Path(tmp) / "db") as server:
        @contextmanager
        def connection():
            with psycopg.connect(server.get_uri(), row_factory=dict_row) as conn:
                yield conn
        yield connection


@unittest.skipUnless(os.environ.get("SALES_TEST_DISPOSABLE_PG") == "1" or os.environ.get("SALES_TEST_PGLITE"),
                     "needs disposable pgserver or PGlite module path")
class CatalogPostgresTest(unittest.TestCase):
    def test_sync_roles_and_transaction(self):
        import neon_utils
        path = os.environ.get("SALES_TEST_PGLITE")
        with (pglite_connections(path) if path else native_connections()) as connection:
            with connection() as conn:
                conn.execute("""
                   create table public.crm_product_options (
                     id bigserial primary key, sku text, product_name text not null,
                     image_url text, is_active bool not null, archived_at timestamptz,
                     updated_at timestamptz, product_group text not null, price integer,
                     unique(sku,product_group,product_name));
                   insert into public.crm_product_options
                    (sku,product_name,image_url,is_active,product_group,price)
                    values ('SP001','Pink','old-image',true,'existing group',123);
                   create table public.crm_data_imports (id bigint primary key, sku text, product_name text);
                   insert into public.crm_data_imports values (9,'OLD-SKU','Historical raw');
                """)
                migration = Path(__file__).resolve().parents[1] / "neon/migrations/202612160001_create_catalog_sheet_bindings.sql"
                conn.execute(migration.read_text())

            editor = {"role":"EDITOR"}
            rows = [["SP001","Pink","","JST-Pink"], ["SP099","New","","JST-New"], ["SP001","Blue","",""]]
            with patch.object(neon_utils, "neon_connection", connection):
                with self.assertRaises(PermissionError):
                    sheet_catalog.preview(rows, {"role":"ADMIN"})
                plan = sheet_catalog.preview(rows, editor)
                self.assertEqual([r["action"] for r in plan], ["link","add","review"])
                self.assertEqual(sheet_catalog.apply(rows, plan, editor), 2)

                changed = [["SP002","Renamed","","JST-Pink"]]
                before = sheet_catalog.preview(changed, editor)
                with self.assertRaisesRegex(ValueError, "Catalog changed"):
                    sheet_catalog.apply([["SP002","Changed source","","JST-Pink"]], before, editor)
                with connection() as conn:
                    conn.execute("update public.crm_product_options set image_url='intervening' where id=1")
                with self.assertRaisesRegex(ValueError, "Catalog changed"):
                    sheet_catalog.apply(changed, before, editor)
                self.assertEqual(sheet_catalog.apply(changed,sheet_catalog.preview(changed,editor),editor), 1)

            with connection() as conn:
                self.assertEqual(conn.execute("select sku, product_name, image_url, product_group, price from public.crm_product_options where id=1").fetchone(),
                                 dict(sku="SP002", product_name="Renamed", image_url="intervening", product_group="existing group", price=123))
                self.assertEqual(conn.execute("select * from public.crm_data_imports").fetchall(),
                                 [dict(id=9, sku="OLD-SKU", product_name="Historical raw")])
