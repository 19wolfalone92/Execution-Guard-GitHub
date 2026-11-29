/* Thin, stateless Sites MCP transport over verified immutable Python exports.
 * Sites dispatch is the HTTPS/OAuth trust boundary. This module is not a
 * standalone public HTTP server. Never publish it outside that boundary.
 */
const DEPLOYMENT = /* SNAPSHOT_MANIFEST */ null;
const VERSION = '0.9.4';
const enc = new TextEncoder();
const MAX_BODY = 32768;
const MAX_RESULT = 65536;
const hex = b => [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, '0')).join('');
const digest = async b => hex(await crypto.subtle.digest('SHA-256', b));
class Denied extends Error { constructor(code, status = 400) { super(code); this.status = status; } }
const response = (x, status = 200, extra = {}) => new Response(JSON.stringify(x), {status, headers: {'Content-Type': 'application/json', 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff', ...extra}});
const str = (maxLength = 128) => ({type: 'string', minLength: 1, maxLength});
const integer = (maximum = 20) => ({type: 'integer', minimum: 1, maximum});
const schema = (properties = {}, required = []) => ({type: 'object', properties, required, additionalProperties: false});
const projectArg = {project: str(80)};
const TOOLS = [
  ['eggithub_health', 'Read deployed adapter version, immutable snapshot identity and READ_ONLY capabilities.', schema()],
  ['eggithub_projects', 'List seven pinned snapshots and historical HEAD observations; current freshness requires a live check.', schema()],
  ['eggithub_read_context', 'Read existing Python-generated project context. Syntax candidates require FULL regression.', schema(projectArg, ['project'])],
  ['eggithub_find_symbol', 'Read canonical symbol locations and syntactic candidate references from a verified index.', schema({...projectArg, name: str(), limit: integer()}, ['project', 'name'])],
  ['eggithub_file_dependencies', 'Read stored imports for one indexed file. Does not claim compiler binding or inferred edges.', schema({...projectArg, path: str(1024)}, ['project', 'path'])],
  ['eggithub_engineering_memory', 'Read digest-verified engineering facts; historical commits remain explicit.', schema({...projectArg, limit: integer()}, ['project'])],
  ['eggithub_workspace', 'List historical workspace summaries or restore one existing result by its immutable ID.', schema({...projectArg, workspace_id: str(80)}, ['project'])]
].map(([name, description, inputSchema]) => ({name, description, inputSchema, annotations: {readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false}}));
function validate(s, x) {
  if (!x || typeof x !== 'object' || Array.isArray(x)) throw new Denied('INVALID_ARGUMENTS');
  if (Object.keys(x).some(k => !Object.hasOwn(s.properties, k)) || s.required.some(k => !Object.hasOwn(x, k))) throw new Denied('INVALID_ARGUMENTS');
  for (const [k, v] of Object.entries(x)) {
    const p = s.properties[k];
    if (p.type === 'string' && (typeof v !== 'string' || v.length < p.minLength || v.length > p.maxLength || /[\u0000-\u001f\u007f]/u.test(v))) throw new Denied('INVALID_ARGUMENTS');
    if (p.type === 'integer' && (!Number.isInteger(v) || v < p.minimum || v > p.maximum)) throw new Denied('INVALID_ARGUMENTS');
  }
}
async function bytes(request, maximum) {
  const declared = request.headers.get('content-length');
  if (declared && (!/^\d+$/.test(declared) || Number(declared) > maximum)) throw new Denied('REQUEST_LIMIT', 413);
  const stream = request.body?.getReader();
  if (!stream) throw new Denied('EMPTY_REQUEST');
  const parts = []; let total = 0;
  try {
    for (;;) { const {value, done} = await stream.read(); if (done) break; total += value.byteLength;
      if (total > maximum) throw new Denied('REQUEST_LIMIT', 413); parts.push(value); }
  } finally { await stream.cancel().catch(() => {}); }
  const b = new Uint8Array(total); let at = 0;
  for (const part of parts) { b.set(part, at); at += part.byteLength; }
  return b;
}
function owner(request, env) {
  const id = request.headers.get('oai-authenticated-user-id');
  const email = request.headers.get('oai-authenticated-user-email');
  if (!env.EG_OWNER_EMAIL) throw new Denied('OWNER_NOT_CONFIGURED', 503);
  if (!id || id.length > 200 || !email || email.toLowerCase() !== env.EG_OWNER_EMAIL.toLowerCase()) throw new Denied('OWNER_REQUIRED', 403);
  return id;
}
function configuration(env) {
  if (!DEPLOYMENT || !env.DB || !env.BUCKET) throw new Denied('BACKEND_NOT_CONFIGURED', 503);
}
const deadline = (promise, ms) => {
  let timer; return Promise.race([promise, new Promise((_, reject) => {timer = setTimeout(() => reject(new Denied('BACKEND_TIMEOUT', 504)), ms);})]).finally(() => clearTimeout(timer));
};
async function object(env, sha256) {
  const meta = DEPLOYMENT.objects[sha256];
  if (!meta) throw new Denied('OBJECT_DENIED', 403);
  const o = await deadline(env.BUCKET.get(sha256), 5000);
  if (!o || o.size !== meta.bytes) throw new Denied('SNAPSHOT_UNAVAILABLE', 503);
  const raw = await o.arrayBuffer();
  if (await digest(raw) !== sha256) throw new Denied('SNAPSHOT_CORRUPT', 503);
  return raw;
}
async function active(env) {
  const row = await env.DB.prepare('SELECT digest, revision FROM gw_snapshot WHERE id=1').first();
  if (!row || row.digest !== DEPLOYMENT.manifest_sha256) throw new Denied('SNAPSHOT_NOT_ACTIVATED', 503);
  return row;
}
async function admit(env, ownerHash, requestId) {
  const now = Date.now(); const bucket = Math.floor(now / 60000);
  // Atomic shared D1 counter; admission limits work across Worker isolates.
  const rate = await env.DB.prepare('INSERT INTO gw_rate(bucket, n) VALUES(?,1) ON CONFLICT(bucket) DO UPDATE SET n=n+1 WHERE n<120 RETURNING n').bind(bucket).first();
  if (!rate) throw new Denied('RATE_LIMIT', 429);
  const lease = await env.DB.prepare('INSERT INTO gw_lease(id, owner, expires) SELECT ?,?,? WHERE (SELECT COUNT(*) FROM gw_lease WHERE expires>?)<4 RETURNING id').bind(requestId, ownerHash, now + 30000, now).first();
  if (!lease) throw new Denied('CONCURRENCY_LIMIT', 429);
}
// Snapshot observations are immutable; a read-only transport cannot infer live HEAD.
const freshness = project => ({observed_head:project.observed_head, snapshot_freshness:project.final_ref_check,
  freshness:'UNKNOWN', freshness_scope:'snapshot_export_only; live HEAD not checked'});
async function invoke(name, args, env) {
  if (name === 'eggithub_health') return {version: VERSION, mode: 'READ_ONLY', manifest_sha256: DEPLOYMENT.manifest_sha256,
    storage: await active(env), tools: TOOLS.length, heavy_executor: 'NOT_CONNECTED', github_writes: false};
  await active(env);
  if (name === 'eggithub_projects') return {projects: DEPLOYMENT.projects.map(r => ({repo:r.repo, repository_id:r.repository_id, branch:r.branch, commit:r.commit, ...freshness(r),
    files:r.files, symbols:r.symbols, examples:r.examples})), freshness_scope: 'observations at snapshot export; not continuous synchronization'};
  const project = DEPLOYMENT.projects.find(r => r.repo === args.project.toLowerCase() || String(r.repository_id) === args.project);
  if (!project) throw new Denied('PROJECT_DENIED', 403);
  const view = JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(await object(env, project.view_sha256)));
  if (view.project.repo !== project.repo || view.project.commit !== project.commit || view.project.repository_id !== project.repository_id) throw new Denied('NAMESPACE_MISMATCH', 503);
  const base = {repo:project.repo, commit:project.commit, ...freshness(project), limitations:view.limitations};
  const limit = args.limit ?? 10;
  if (name === 'eggithub_read_context') return {...base, context:view.context};
  if (name === 'eggithub_find_symbol') {
    const key = args.name.split('.').at(-1).toLowerCase();
    const shardKey=(await digest(enc.encode(key)))[0];
    const symbols=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(await object(env,view.symbol_shards[shardKey])));
    const v = Object.hasOwn(symbols, key) ? symbols[key] : {definitions:[], candidate_references:[], definition_count:0, reference_count:0};
    return {...base, ...v, definitions:v.definitions.slice(0,limit), candidate_references:v.candidate_references.slice(0,limit)};
  }
  if (name === 'eggithub_file_dependencies') {
    if (!Object.hasOwn(view.files, args.path)) throw new Denied('PATH_NOT_INDEXED', 404);
    return {...base, path:args.path, ...view.files[args.path], confidence:'stored imports; target resolution is UNRESOLVED'};
  }
  if (name === 'eggithub_engineering_memory') return {...base, total:view.memory.length, facts:view.memory.slice(0,limit)};
  if (name === 'eggithub_workspace') {
    if (!args.workspace_id) return {...base, workspaces:view.workspaces.map(r => ({id:r.id, state:r.state, revision:r.revision, commit:JSON.parse(r.spec).commit}))};
    const w = view.workspaces.find(r => r.id === args.workspace_id);
    if (!w) throw new Denied('WORKSPACE_DENIED', 403);
    return {...base, workspace:{...w, spec:JSON.parse(w.spec), result:w.result ? JSON.parse(w.result) : null}, scope:'historical result restored; no remote operation executed'};
  }
  throw new Denied('TOOL_DENIED', 403);
}
async function mcp(request, env) {
  if (request.method !== 'POST') return response({error:'METHOD_NOT_ALLOWED'},405,{Allow:'POST'});
  let rpc;
  try {rpc=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(await bytes(request,MAX_BODY)));}
  catch(e) {return response({jsonrpc:'2.0',id:null,error:{code:-32700,message:e instanceof Denied ? e.message : 'PARSE_ERROR'}},e.status ?? 400);}
  if (!rpc || Array.isArray(rpc) || rpc.jsonrpc !== '2.0' || typeof rpc.method !== 'string' || Object.keys(rpc).some(k=>!['jsonrpc','id','method','params'].includes(k)) || (Object.hasOwn(rpc,'id') && !((typeof rpc.id==='string' && rpc.id.length<=100) || Number.isSafeInteger(rpc.id)))) return response({jsonrpc:'2.0',id:null,error:{code:-32600,message:'INVALID_REQUEST'}},400);
  const id=rpc.id ?? null; const result=x=>response({jsonrpc:'2.0',id,result:x});
  // Schema/discovery contains no owner data. Sites dispatch authenticates the route.
  if (rpc.method==='server/discover') return result({supportedVersions:['2026-07-28'],capabilities:{tools:{}}});
  if (rpc.method==='initialize') return result({protocolVersion:'2025-11-25',capabilities:{tools:{}},serverInfo:{name:'execution-guard-github',version:VERSION}});
  if (rpc.method==='tools/list') return result({tools:TOOLS});
  if (rpc.method==='notifications/initialized') return new Response(null,{status:202});
  if (rpc.method==='ping') return result({});
  if (rpc.method!=='tools/call') return response({jsonrpc:'2.0',id,error:{code:-32601,message:'METHOD_NOT_FOUND'}},400);
  const trace=crypto.randomUUID();let acquired=false;let oh='';let tool='unknown';let outcome='DENIED';
  try {
    configuration(env);oh=await digest(enc.encode(owner(request,env)));
    const p=rpc.params;
    // MCP reserves params._meta for client transport metadata. It is never
    // an authorization source or tool argument; body limits still bound it.
    if (!p || typeof p!=='object' || Array.isArray(p) || Object.keys(p).some(k=>!['name','arguments','_meta'].includes(k)) ||
        (Object.hasOwn(p,'_meta') && (!p._meta || typeof p._meta!=='object' || Array.isArray(p._meta)))) throw new Denied('INVALID_ARGUMENTS');
    const definition=TOOLS.find(t=>t.name===p.name);
    if (!definition) throw new Denied('TOOL_DENIED',403);
    tool=definition.name;const args=p.arguments ?? {};validate(definition.inputSchema,args);
    await admit(env,oh,trace);acquired=true;
    const value=await deadline(invoke(tool,args,env),10000);
    const text=JSON.stringify({...value,request_id:trace});
    if (enc.encode(text).length>MAX_RESULT) throw new Denied('RESULT_LIMIT',413);
    outcome='OK';return result({content:[{type:'text',text}],isError:false});
  } catch(e) {return result({content:[{type:'text',text:JSON.stringify({error:e instanceof Denied?e.message:'BACKEND_UNAVAILABLE',request_id:trace})}],isError:true});}
  finally {
    if (acquired) {
      await env.DB.batch([
        env.DB.prepare('DELETE FROM gw_lease WHERE id=? OR expires<?').bind(trace,Date.now()-60000),
        env.DB.prepare('INSERT INTO gw_audit(id,created,owner,tool,outcome) VALUES(?,?,?,?,?)').bind(trace,Date.now(),oh,tool,outcome),
        env.DB.prepare('DELETE FROM gw_rate WHERE bucket<?').bind(Math.floor(Date.now()/60000)-2),
        env.DB.prepare('DELETE FROM gw_audit WHERE created<?').bind(Date.now()-7*86400000)
      ]).catch(()=>{});
    }
  }
}
async function internal(request, env, path) {
  configuration(env);
  // Only the confirmed owner-private Sites dispatch may reach this maintenance
  // route. It admits only digest-pinned bytes, never arbitrary commands or URLs.
  if (request.headers.has('Origin') && request.headers.get('Origin')!==new URL(request.url).origin) throw new Denied('ORIGIN_DENIED',403);
  if (path.startsWith('/internal/objects/')) {
    const h=path.slice('/internal/objects/'.length);const meta=DEPLOYMENT.objects[h];
    if (!meta || !/^[a-f0-9]{64}$/.test(h)) throw new Denied('OBJECT_DENIED',403);
    if (request.method==='GET') return new Response(await object(env,h),{headers:{'Content-Type':'application/octet-stream','Cache-Control':'private, no-store','X-EG-SHA256':h}});
    if (request.method!=='PUT') throw new Denied('METHOD_NOT_ALLOWED',405);
    const raw=await bytes(request,Math.min(meta.bytes,12*1024*1024));
    if (raw.length!==meta.bytes || await digest(raw)!==h) throw new Denied('DIGEST_MISMATCH');
    const exists=await env.BUCKET.head(h);
    if (exists && exists.size!==meta.bytes) throw new Denied('OBJECT_COLLISION',409);
    if (!exists) await env.BUCKET.put(h,raw,{sha256:h,onlyIf:{etagDoesNotMatch:'*'}});
    await object(env,h);
    await env.DB.prepare('INSERT INTO gw_object(digest,bytes) VALUES(?,?) ON CONFLICT(digest) DO NOTHING').bind(h,meta.bytes).run();
    return response({sha256:h,bytes:meta.bytes,reused:!!exists});
  }
  if (path==='/internal/activate' && request.method==='POST') {
    const body=JSON.parse(new TextDecoder().decode(await bytes(request,4096)));
    if (Object.keys(body).sort().join(',')!=='expected_revision,manifest_sha256' || body.manifest_sha256!==DEPLOYMENT.manifest_sha256 || !Number.isSafeInteger(body.expected_revision) || body.expected_revision<0) throw new Denied('ACTIVATION_DENIED',403);
    // Each bounded upload verifies R2 bytes before recording this durable marker.
    // Activation uses one bounded D1 read, so it cannot exceed a 50-subrequest
    // Worker limit by re-reading every shard in one invocation. Reads continue
    // to check object digests after activation, detecting later corruption.
    const uploaded=(await env.DB.prepare('SELECT digest,bytes FROM gw_object LIMIT 2000').all()).results;
    const known=new Map(uploaded.map(r=>[r.digest,r.bytes]));
    if(Object.entries(DEPLOYMENT.objects).some(([h,m])=>known.get(h)!==m.bytes)) throw new Denied('UPLOADS_INCOMPLETE',409);
    const row=await env.DB.prepare('SELECT digest,revision FROM gw_snapshot WHERE id=1').first();
    if(row?.digest===DEPLOYMENT.manifest_sha256) return response({digest:row.digest,revision:row.revision,reused:true});
    const statement=row
      ?env.DB.prepare('UPDATE gw_snapshot SET digest=?, revision=revision+1 WHERE id=1 AND revision=? RETURNING digest,revision').bind(DEPLOYMENT.manifest_sha256,body.expected_revision)
      :env.DB.prepare('INSERT INTO gw_snapshot(id,digest,revision) SELECT 1,?,1 WHERE ?=0 ON CONFLICT DO NOTHING RETURNING digest,revision').bind(DEPLOYMENT.manifest_sha256,body.expected_revision);
    const updated=await statement.first();if(!updated) throw new Denied('REVISION_CONFLICT',409);return response({...updated,reused:false});
  }
  if(path==='/internal/state' && request.method==='GET') return response(await env.DB.prepare('SELECT digest,revision FROM gw_snapshot WHERE id=1').first());
  throw new Denied('NOT_FOUND',404);
}
export default {async fetch(request,env) {
  const url=new URL(request.url);if(url.search) return response({error:'QUERY_DENIED'},400);
  try {
    if(url.pathname==='/mcp') return await mcp(request,env);
    if(url.pathname.startsWith('/internal/')) return await internal(request,env,url.pathname);
    if(url.pathname==='/health' && request.method==='GET') return response({version:VERSION,mode:'READ_ONLY',snapshot:DEPLOYMENT?.manifest_sha256 ?? null});
    if(url.pathname==='/' && request.method==='GET') return new Response(`<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Execution Guard GitHub</title><style>body{background:#101820;color:#e8edf1;font:17px system-ui;max-width:820px;margin:8vh auto;padding:24px}h1{font-size:34px}p{line-height:1.6}code{color:#86daca}article{border:1px solid #34454f;padding:24px;border-radius:12px}small{color:#a0aeb8}</style><h1>Execution Guard GitHub</h1><article><p>Приватный MCP Gateway <code>${VERSION} · READ-ONLY</code></p><p>Доступ к сохранённым индексам, символам, инженерной памяти и рабочим пространствам семи проектов.</p><p>Подключите плагин этого Site в ChatGPT. Инструмент <code>eggithub_projects</code> показывает commit и историческое наблюдение HEAD; текущая актуальность требует отдельной проверки.</p><small>Компиляторные связи, удалённые сборки и промышленная запись пока не квалифицированы. Синтаксические связи требуют полного регрессионного прогона.</small></article></html>`,{headers:{'Content-Type':'text/html;charset=utf-8','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors https://chatgpt.com",'Cache-Control':'private, no-store'}});
    return response({error:'NOT_FOUND'},404);
  } catch(e) {return response({error:e instanceof Denied?e.message:'BACKEND_UNAVAILABLE'},e.status ?? 503);}
}};
