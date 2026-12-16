const { PGlite } = require(process.env.SALES_TEST_PGLITE || '@electric-sql/pglite');
const assert = require('node:assert/strict');
const inputs = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));

(async () => {
 const db = await PGlite.create();
 await db.exec(`
  create table crm_data_imports (
    id bigserial primary key, created_at timestamptz, sale_type text,
    order_id text, sku text default 'SP001', product_name text default 'Example',
    owner text, staff_code text, phone1 text, phone2 text,
    amount numeric default 10, raw_data jsonb, source_type text,
    source_file_name text, import_status text default 'valid'
  );
  create table crm_user_roles (email text, staff_name text);
  insert into crm_data_imports(created_at,sale_type,order_id,owner,staff_code,phone1,phone2) values
   ('2026-12-16T02:00:00Z','NEW_ORDER','111','Alpha','T01','0810000001','0610000002'),
   ('2026-12-16T02:00:01Z','NEW_ORDER','111','Alpha','T01','0810000002','0610000003'),
   ('2026-12-16T03:00:00Z','NEW_ORDER','222','Alpha','T01',' ','0920000001'),
   ('2026-12-16T04:00:00Z','⭐UPSELL','333','Beta','T02',null,null),
   ('2026-12-16T05:00:00Z','⭐UPSELL','444','Beta','T02','0810000003',null),
   ('2026-12-16T17:00:00Z','NEW_ORDER','later','Alpha','T01','0810000004',null);
 `);
 const run = async name => {
   let i = 0;
   const [sql, args] = inputs[name];
   return (await db.query(sql.replace(/%s/g, () => '$' + (++i)), args)).rows;
 };
 const editor = await run('editor');
 assert.deepEqual(editor.map(r => [r.order_id, r.order_phone]), [
   ['111','0810000001'], ['222','0920000001'], ['333',null], ['444','0810000003'],
 ]);
 assert.deepEqual(editor[0].record_ids,['1','2']);
 assert.equal(Number(editor[0].report_totals.find(r=>r.sale_type==='NEW_ORDER').order_count),2);
 assert.deepEqual(await run('admin'),editor.map(({order_phone,...row}) => row));
 const staff = await run('staff');
 assert.deepEqual(staff.map(r => r.order_id), ['111','222']);
 assert.ok(staff.every(r => !Object.hasOwn(r,'order_phone')));
 const selected = await run('editor_filtered');
 assert.equal(selected.length,1);
 assert.equal(selected[0].order_phone,'0810000001');
 assert.equal(Number(selected[0].report_totals[0].order_count),2);
 await db.close();
 console.log('4 role/filter scenarios passed with PostgreSQL and synthetic contacts');
})().catch(e => {console.error(e);process.exitCode=1});
