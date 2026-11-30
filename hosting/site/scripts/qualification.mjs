import assert from 'node:assert/strict';
import {readFile,writeFile,mkdir} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {createHash} from 'node:crypto';
import {gunzipSync} from 'node:zlib';
import {Miniflare,Log,LogLevel} from 'miniflare';

const root=fileURLToPath(new URL('..',import.meta.url));
const snapshot=process.argv[2];const evidence=process.argv[3];
if(!snapshot || !evidence) throw Error('snapshot and evidence paths required');
const manifest=JSON.parse(await readFile(snapshot+'/deployment.json','utf8'));
const dbPath=evidence+'/miniflare-d1';const r2Path=evidence+'/miniflare-r2';
const source=await readFile(root+'/worker/index.js','utf8');
const options={modules:true,script:source,compatibilityDate:'2026-07-28',d1Databases:['DB'],r2Buckets:['BUCKET'],
  d1Persist:dbPath,r2Persist:r2Path,bindings:{EG_OWNER_EMAIL:'fixture-owner@example.invalid'},log:new Log(LogLevel.ERROR)};
const auth={'oai-authenticated-user-id':'fixture-owner','oai-authenticated-user-email':'fixture-owner@example.invalid'};
const records=[];const sha=b=>createHash('sha256').update(b).digest('hex');
const record=(id,passed,detail={})=>{records.push({id,passed,...detail});assert.ok(passed,id+': '+JSON.stringify(detail));};
let mf=new Miniflare(options);let db=await mf.getD1Database('DB');let bucket=await mf.getR2Bucket('BUCKET');
let seq=0;
async function rpc(method,params={},headers=auth){
  const started=performance.now();const response=await mf.dispatchFetch('https://local.test/mcp',{method:'POST',headers:{'Content-Type':'application/json',...headers},body:JSON.stringify({jsonrpc:'2.0',id:++seq,method,params})});
  const text=await response.text();return {http:response.status,body:JSON.parse(text),bytes:Buffer.byteLength(text),ms:performance.now()-started,sha256:sha(text)};
}
const call=(name,args={},headers=auth)=>rpc('tools/call',{name,arguments:args},headers);
const val=r=>JSON.parse(r.body.result.content[0].text);
try{
  for(const sql of (await readFile(root+'/drizzle/0000_gateway.sql','utf8')).split('--> statement-breakpoint')) await db.exec(sql.trim());
  let r=await rpc('server/discover');record('discovery',r.body.result.supportedVersions.includes('2026-07-28'));
  const definitions=(await rpc('tools/list')).body.result.tools;record('schemas',definitions.length===7);
  const init=await rpc('initialize');record('release_initialize_version',init.body.result.serverInfo.version===manifest.adapter_version);
  const versionResponse=await mf.dispatchFetch('https://local.test/health');record('release_http_version',(await versionResponse.json()).version===manifest.adapter_version);
  r=await call('eggithub_health');record('unactivated_snapshot_denied',r.body.result.isError && val(r).error==='SNAPSHOT_NOT_ACTIVATED');
  const firstHash=Object.keys(manifest.objects)[0];
  let response=await mf.dispatchFetch('https://local.test/internal/objects/'+firstHash,{method:'PUT',body:Buffer.from('bad')});
  record('corrupt_upload_denied',response.status===400 || response.status===413);
  response=await mf.dispatchFetch('https://local.test/internal/objects/'+'0'.repeat(64),{method:'PUT',body:'x'});record('unlisted_object_denied',response.status===403);
  for(const [h,m]of Object.entries(manifest.objects)){
    const bytes=await readFile(snapshot+'/objects/'+h);assert.equal(sha(bytes),h);assert.equal(bytes.length,m.bytes);
    response=await mf.dispatchFetch('https://local.test/internal/objects/'+h,{method:'PUT',body:bytes});
    record('write_read_'+h.slice(0,12),response.status===200,{bytes:bytes.length});
  }
  const activate=revision=>mf.dispatchFetch('https://local.test/internal/activate',{method:'POST',body:JSON.stringify({manifest_sha256:manifest.manifest_sha256,expected_revision:revision})});
  response=await activate(8);record('activation_cas_denied',response.status===409);
  const races=await Promise.all([activate(0),activate(0),activate(0)]);
  const raceRows=await Promise.all(races.map(r=>r.json()));record('atomic_idempotent_activation',raceRows.every(r=>r.revision===1),{rows:raceRows});
  const first=manifest.projects[0];const view=JSON.parse(await readFile(snapshot+'/objects/'+first.view_sha256,'utf8'));
  const valid={eggithub_health:{},eggithub_projects:{},eggithub_read_context:{project:first.repo},
    eggithub_find_symbol:{project:first.repo,name:first.examples[0]},eggithub_file_dependencies:{project:first.repo,path:Object.keys(view.files)[0]},
    eggithub_engineering_memory:{project:first.repo},eggithub_workspace:{project:first.repo}};
  for(const t of definitions){
    const args=valid[t.name];r=await call(t.name,args);record(t.name+'/positive',!r.body.result.isError,{bytes:r.bytes,ms:r.ms,result_sha256:r.sha256});
    if(t.name==='eggithub_health') record('release_mcp_version',val(r).version===manifest.adapter_version);
    if(t.name==='eggithub_projects') record('projects_freshness_not_live',val(r).projects.every(p=>p.freshness==='UNKNOWN' && Object.hasOwn(p,'snapshot_freshness')));
    else if(t.name!=='eggithub_health') record(t.name+'/freshness_not_live',val(r).freshness==='UNKNOWN' && Object.hasOwn(val(r),'snapshot_freshness'));
    r=await rpc('tools/call',{name:t.name,arguments:args,_meta:{progressToken:'transport-fixture','example.org/client':{request:'metadata'}}});
    record(t.name+'/standard_transport_metadata',!r.body.result.isError);
    r=await call(t.name,args,{});record(t.name+'/no_owner',r.body.result.isError && val(r).error==='OWNER_REQUIRED');
    r=await call(t.name,args,{'oai-authenticated-user-id':'foreign','oai-authenticated-user-email':'foreign@example.invalid'});record(t.name+'/foreign_owner',r.body.result.isError && val(r).error==='OWNER_REQUIRED');
    r=await call(t.name,{...args,unexpected:true});record(t.name+'/unknown_field',r.body.result.isError && val(r).error==='INVALID_ARGUMENTS');
    if(t.inputSchema.required.length){
      const bad={...args};delete bad[t.inputSchema.required[0]];r=await call(t.name,bad);record(t.name+'/required',r.body.result.isError);
      r=await call(t.name,{...args,[t.inputSchema.required[0]]:17});record(t.name+'/type',r.body.result.isError);
      r=await call(t.name,{...args,project:'foreign/project'});record(t.name+'/foreign_project',r.body.result.isError && val(r).error==='PROJECT_DENIED');
    }
  }
  r=await rpc('tools/call',{name:'eggithub_health',arguments:{},unexpected:true});record('unknown_rpc_parameter_denied',r.body.result.isError);
  r=await rpc('tools/call',{name:'eggithub_health',arguments:{},_meta:'invalid'});record('malformed_metadata_denied',r.body.result.isError);
  r=await rpc('tools/call',{name:'eggithub_health',arguments:{},_meta:{'oai-authenticated-user-email':'fixture-owner@example.invalid'}},{});
  record('metadata_cannot_supply_identity',r.body.result.isError && val(r).error==='OWNER_REQUIRED');
  for(const p of manifest.projects){
    r=await call('eggithub_find_symbol',{project:p.repo,name:p.examples[0]});const v=val(r);
    record('seven_projects/'+p.repository_id,!r.body.result.isError && v.repo===p.repo && v.commit===p.commit && v.definition_count>0,{result_sha256:r.sha256,ms:r.ms});
  }
  r=await call('dispatch_workflow',{project:first.repo});record('read_only_mutation_denied',r.body.result.isError && val(r).error==='TOOL_DENIED');
  r=await call('eggithub_workspace',{project:first.repo,workspace_id:'foreign-workspace'});record('workspace_isolation',r.body.result.isError && val(r).error==='WORKSPACE_DENIED');
  r=await call('eggithub_find_symbol',{project:first.repo,name:'x',limit:21});record('boundary_limit',r.body.result.isError);
  response=await mf.dispatchFetch('https://local.test/mcp',{method:'POST',body:'x'.repeat(32769)});record('request_stream_limit',response.status===413);
  response=await mf.dispatchFetch('https://local.test/mcp',{method:'POST',body:'{'});record('malformed_json',response.status===400);
  const good=await readFile(snapshot+'/objects/'+first.view_sha256);const corrupt=Buffer.from(good);corrupt[20]^=1;await bucket.put(first.view_sha256,corrupt);
  r=await call('eggithub_read_context',{project:first.repo});record('corrupt_object_fails_closed',r.body.result.isError && val(r).error==='SNAPSHOT_CORRUPT');await bucket.put(first.view_sha256,good);
  r=await call('eggithub_read_context',{project:first.repo});record('corruption_recovery',!r.body.result.isError);
  await db.exec('DELETE FROM gw_rate');
  for(let i=0;i<4;i++) await db.prepare('INSERT INTO gw_lease VALUES(?,?,?)').bind('hold-'+i,'fixture',Date.now()+30000).run();
  const denied=await Promise.all(Array.from({length:28},()=>call('eggithub_health')));
  record('shared_d1_backpressure_28',denied.every(r=>val(r).error==='CONCURRENCY_LIMIT'));
  await db.exec('DELETE FROM gw_lease');await db.exec('DELETE FROM gw_rate');
  let passed=0,limited=0;
  for(let i=0;i<121;i++){r=await call('eggithub_health');if(r.body.result.isError){assert.equal(val(r).error,'RATE_LIMIT');limited++;}else passed++;}
  record('shared_rate_limit',passed===120 && limited===1,{passed,limited});await db.exec('DELETE FROM gw_rate');
  const pending=(await db.prepare('SELECT COUNT(*) AS n FROM gw_lease').first()).n;record('lease_cleanup',pending===0);
  for(const p of manifest.projects){
    response=await mf.dispatchFetch('https://local.test/internal/objects/'+p.backup_sha256);
    const compressed=Buffer.from(await response.arrayBuffer());const raw=gunzipSync(compressed);
    record('sqlite_backup_roundtrip/'+p.repository_id,response.status===200 && sha(compressed)===p.backup_sha256 && sha(raw)===p.db_sha256,{bytes:raw.length});
  }
  await mf.dispose();mf=new Miniflare(options);db=await mf.getD1Database('DB');bucket=await mf.getR2Bucket('BUCKET');
  r=await call('eggithub_health');record('worker_restart_recovery',!r.body.result.isError && val(r).storage.revision===1,{ms:r.ms});
  r=await call('eggithub_find_symbol',{project:first.repo,name:first.examples[0]});record('persistent_index_reconnect',!r.body.result.isError && val(r).definition_count>0);
}finally{
  await mf.dispose();await mkdir(evidence,{recursive:true});await writeFile(evidence+'/gateway-workerd-qualification.json',JSON.stringify({scope:'local workerd + real SQLite D1/R2 emulation; authentication headers are fixtures; not OAuth or ChatGPT live proof',records,passed:records.filter(r=>r.passed).length,total:records.length},null,2));
}
console.log(JSON.stringify({passed:records.length,total:records.length}));
