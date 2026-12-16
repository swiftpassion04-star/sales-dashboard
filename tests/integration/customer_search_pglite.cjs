const {PGlite}=require(process.env.SALES_TEST_PGLITE || '@electric-sql/pglite');
const fs=require('node:fs'), assert=require('node:assert/strict');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
(async()=>{
 const db=await PGlite.create();
 await db.exec(input.schema);
 await db.exec(`
 insert into crm_user_roles values ('a@example.invalid','พนักงาน','A','Alpha',true),('u@example.invalid','พนักงาน','U','Open',true),('i@example.invalid','พนักงาน','I','Inactive',false);
 insert into crm_user_team_assignments values('a@example.invalid','CRM_TEAM','2026-01-01',null),('u@example.invalid','UPSELL_TEAM','2026-01-01',null),('i@example.invalid','CRM_TEAM','2026-01-01',null);
 insert into crm_data_imports(order_id,phone1,phone2,customer_name,owner,staff_code,uploaded_by,order_date,uploaded_at,sku,import_status) values
 ('txn-82345','0100000001','0100000002','Alpha test','Alpha','A','a@example.invalid','2026-12-01',now(),'old-sku','valid'),
 ('txn-2','0100000002','0100000003','Updated','Alpha','A','a@example.invalid','2026-12-02',now(),'new-sku','valid'),
 ('txn-open','0100000003','','Open test','Open','U','u@example.invalid','2026-12-03',now(),'other','valid'),
 ('ignored','0100000001','0100000777','Ignored','Open','U','u@example.invalid','2026-12-04',now(),'invalid','invalid'),
 ('inactive-owner','0100000777','','Inactive test','Inactive','I','i@example.invalid','2026-12-04',now(),'lost','valid'),
 ('no-phone','','','No phone test','Alpha','A','a@example.invalid','2026-12-04',now(),'other','valid');
 insert into crm_lead_followups(customer_key,crm_data_import_id,phone1,followup_status,created_at,updated_at)
 values('marker-test',2,'0100000002','RESET',now(),now());
 insert into crm_data_imports(order_id,phone1,phone2,customer_name,owner,staff_code,uploaded_by,order_date,uploaded_at,sku)
 select 'bulk-'||i,'08'||lpad(i::text,8,'0'),'','Person '||i,'Alpha','A','a@example.invalid','2026-12-05',now(),'ordinary'
 from generate_series(1,3000) i;
 `);
 const q=async ([sql,args])=>{ let i=0; return (await db.query(sql.replace(/%s/g,()=>'$'+(++i)),args)).rows; };
 const performance=[];
 let resets=0;
 for (const c of input.cases) {
   let start=performanceNow();
   const first=(await q(c.old[0]))[0];
   const old=await q(c.old[1]);
   const oldMs=performanceNow()-start; start=performanceNow();
   const newer=await q(c.new[0]);
   const newMs=performanceNow()-start;
   assert.equal(c.new.length,1);
   assert.equal(newer[0].customer_result_total,first.total,JSON.stringify(c.filters));
   const visible=newer.filter(x=>x.id!==null).map(({customer_result_total,...row})=>row);
   assert.deepEqual(visible,old,JSON.stringify([c.filters,c.page,c.enforce]));
   resets+=visible.filter(x=>x.followup_status==="RESET").length;
   performance.push([oldMs,newMs]);
 }
 assert(resets>0,'fixture must verify RESET marker');
 const median=a=>[...a].sort((x,y)=>x-y)[Math.floor(a.length/2)].toFixed(1);
 console.log(JSON.stringify({cases:input.cases.length,fixtureOrders:3006,markerCases:resets,baselineMedianMs:median(performance.slice(3).map(x=>x[0])),newMedianMs:median(performance.slice(3).map(x=>x[1]))}));
 await db.close();
})().catch(e=>{console.error(e);process.exitCode=1});
function performanceNow(){return Number(process.hrtime.bigint())/1e6;}
