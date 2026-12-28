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
                     id bigserial primary key, sku text, product_group text not null, product_name text not null,
                     sort_order integer, is_active bool not null, created_by text, updated_by text,
                     created_at timestamptz default now(), updated_at timestamptz, archived_at timestamptz,
                     image_url text, price integer, unique(sku,product_group,product_name));
                   insert into public.crm_product_options
                    (sku,product_name,image_url,is_active,product_group,price) values
                    ('SP001','Pink','old-image',true,'existing group',123),
                    ('SP002','Old name','kept-image',true,'g',5),
                    ('SP003','General',null,true,'g',6),
                    ('SP004','Off',null,false,'g',7);
                """)

            def row(sku, name, image=""):
                return {"row": 2, "sku": sku, "product_name": name, "image_url": image}

            editor = {"role": "EDITOR", "email": "editor@example.invalid"}
            rows = [row("SP001", "Pink", "https://example.com/p.png"), row("SP001", "Blue"), row("SP002", "New name"),
                    row("SP003", "General red"), row("SP003", "General blue"), row("SP004", "Off"),
                    row("SP099", "It's new", "https://example.com/n.png")]
            with patch.object(neon_utils, "neon_connection", connection):
                with self.assertRaises(PermissionError):
                    sheet_catalog.preview(rows, {"role": "ADMIN"})
                plan = sheet_catalog.preview(rows, editor)
                self.assertEqual(sorted(p["action"] for p in plan),
                                 ["add", "add", "picture", "rename", "skip", "variant", "variant"])
                with connection() as conn:
                    conn.execute("update public.crm_product_options set image_url='intervening' where id=1")
                    before = conn.execute("select * from public.crm_product_options order by id").fetchall()
                stale = [dict(p, ids=[]) for p in plan]
                with self.assertRaises(sheet_catalog.SheetError):
                    sheet_catalog.apply(rows, stale, editor)
                with connection() as conn:
                    self.assertEqual(conn.execute("select * from public.crm_product_options order by id").fetchall(), before)
                self.assertEqual(sheet_catalog.apply(rows, sheet_catalog.preview(rows, editor), editor), 4)
                self.assertEqual({p["action"] for p in sheet_catalog.preview(rows, editor)}, {"skip", "variant"})

            with connection() as conn:
                saved = conn.execute("""select sku, product_name, image_url, product_group, price, is_active
                                        from public.crm_product_options order by sku, id""").fetchall()
            self.assertEqual([tuple(r.values()) for r in saved], [
                ("SP001", "Pink", "https://example.com/p.png", "existing group", 123, True),
                ("SP001", "Blue", None, "existing group", None, True),
                ("SP002", "New name", "kept-image", "g", 5, True),
                ("SP003", "General", None, "g", 6, True),
                ("SP004", "Off", None, "g", 7, False),
                ("SP099", "It's new", "https://example.com/n.png", "ทั่วไป", None, True),
            ])


if __name__ == "__main__":
    unittest.main()
