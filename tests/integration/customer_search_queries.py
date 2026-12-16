from pathlib import Path
from contextlib import contextmanager
from subprocess import check_output
from unittest.mock import patch
import ast, json
import neon_utils as n
source = check_output(["git", "show", "a019f37:neon_utils.py"], text=True)
f = next(v for v in ast.parse(source).body if isinstance(v, ast.FunctionDef) and v.name == "fetch_customer_page")
ns = dict(vars(n))
exec(compile(ast.Module(body=[f], type_ignores=[]), "<deployed>", "exec"), ns)
class Recorder:
    def execute(self, sql, params): self.calls.append((sql, params))
    def fetchone(self): return {"total": 0}
    def fetchall(self): return []
    @contextmanager
    def cursor(self): yield self

def record(fn, filters, page_size, page, user, enforce):
    rec = Recorder()
    rec.calls = []
    @contextmanager
    def conn(): yield rec
    with patch.dict(fn.__globals__, {"neon_connection":conn,"ensure_crm_data_imports_schema":lambda:True}):
        fn(filters, page_size, page, user, enforce_user_scope=enforce)
    return rec.calls

cases = []
for filters in [
  {}, {"keyword":"Alpha"}, {"keyword":"zzzz-no-results"},
  {"keyword":"old-sku","staff":"Alpha"}, {"staff":"Alpha"},
  {"staff":"ไม่มีผู้ดูแล"}, {"keyword":"0100000002"}, {"keyword":"82345"},
  {"staff":"Alpha","keyword":"0100000002"}
]:
  for page in [1,2,901]:
    for user, enforce in [(None,False), ({"role":"พนักงาน","staff_code":"A"},True)]:
      args = (filters, 5, page, user, enforce)
      cases.append({"filters":filters,"page":page,"enforce":enforce,
          "old":record(ns["fetch_customer_page"], *args), "new":record(n.fetch_customer_page,*args)})
f=Path("tests/integration/owner_claims.py").read_text()
schema=f.split('conn.execute("""',1)[1].split('""")',1)[0]
print(json.dumps({"cases":cases,"schema":schema}))
