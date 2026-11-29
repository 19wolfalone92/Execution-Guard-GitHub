"""Owner-bound OAuth resource-server candidate. Loopback only, read-only tools.
External authorization server and TLS reverse proxy must be provisioned by operator.
"""
import asyncio
import inspect
import json
import os
import threading
import time
from urllib.parse import urlsplit
import httpx
from .mcp_guard import StrictMCP
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from .core import GitHub,GuardError
from .durable import Ledger
from .resources import ResourceMeter
from .batch import batch_read

def https_url(value):
    if not isinstance(value,str) or any(c.isspace() or ord(c)<32 or ord(c)==127 for c in value):
        raise GuardError("operator HTTPS URL required")
    try:
        p=urlsplit(value)
        valid=p.scheme=="https" and p.hostname and not (p.username or p.password or p.query or p.fragment) and p.port in (None,443)
    except ValueError:valid=False
    if not valid:
        raise GuardError("operator HTTPS URL required")
    return value

class IntrospectionVerifier:
    def __init__(self,issuer,resource,endpoint,owner,client_id,secret,request=None,*,timeout=5,concurrency=4):
        self.issuer,self.resource,self.endpoint=map(https_url,(issuer,resource,endpoint))
        if not all(isinstance(s,str) and 1<=len(s)<=1024 for s in (owner,client_id,secret)):
            raise GuardError("owner and introspection credentials required")
        self.owner,self.client_id,self.secret=owner,client_id,secret
        self.request=request or self.introspect
        if type(concurrency) is not int or not 1<=concurrency<=16 or type(timeout) not in (int,float) or not 0<timeout<=10:
            raise GuardError("invalid introspection resource policy")
        self.timeout=timeout
        self.slots=threading.BoundedSemaphore(concurrency)
        self.lock=threading.Lock()
        self.window=0
        self.count=0
    async def introspect(self,token):
        # Only the operator's configured endpoint receives the bearer token; redirects denied.
        async with httpx.AsyncClient(timeout=self.timeout,follow_redirects=False,trust_env=False) as client:
            async with client.stream("POST",self.endpoint,auth=(self.client_id,self.secret),
                 data={"token":token,"token_type_hint":"access_token"},headers={"Accept":"application/json"}) as response:
                if response.status_code!=200:return None
                raw=bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw)>32768:return None
                return json.loads(raw)

    async def bounded_request(self,token):
        if not self.slots.acquire(blocking=False):return None
        if inspect.iscoroutinefunction(self.request):
            try:return await asyncio.wait_for(self.request(token),self.timeout)
            finally:self.slots.release()
        # A cancelled thread cannot be killed safely. Retain its slot until it
        # actually exits; never admit replacements based only on a timeout.
        def invoke():
            try:return self.request(token)
            finally:self.slots.release()
        try:future=asyncio.get_running_loop().run_in_executor(None,invoke)
        except BaseException:
            self.slots.release();raise
        # Retrieve late exceptions after a timed-out injected synchronous backend.
        future.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        return await asyncio.wait_for(asyncio.shield(future),self.timeout)
    async def verify_token(self,token):
        if not isinstance(token,str) or not 1<=len(token)<=8192 or any(c.isspace() for c in token):return None
        with self.lock:
            now=time.monotonic()
            if now-self.window>=60:self.window,self.count=now,0
            if self.count>=120:return None
            self.count+=1
        try:
            d=await self.bounded_request(token)
            if not isinstance(d,dict) or d.get("active") is not True:return None
            if d.get("iss")!=self.issuer or d.get("sub")!=self.owner:return None
            aud=d.get("aud")
            if aud!=self.resource and not (isinstance(aud,list) and self.resource in aud):return None
            exp=d.get("exp")
            if type(exp) is not int or exp<=time.time():return None
            nbf=d.get("nbf")
            if nbf is not None and (type(nbf) is not int or nbf>time.time()):return None
            client=d.get("client_id")
            scope=d.get("scope")
            if not isinstance(client,str) or not client or not isinstance(scope,str) or "eg:read" not in scope.split():return None
            # Deliberately never grant remote write scopes in this candidate.
            return AccessToken(token=token,client_id=client,scopes=["eg:read"],expires_at=exp,
                               resource=self.resource,subject=self.owner)
        except Exception:
            return None

class BodyLimit:
    """Bound total upload time, bytes and concurrent requests; never log bodies."""
    def __init__(self,app,limit=65536,*,timeout=5,concurrency=8):
        if type(limit) is not int or not 1<=limit<=65536 or type(concurrency) is not int or not 1<=concurrency<=32 or type(timeout) not in (int,float) or not 0<timeout<=10:
            raise GuardError("invalid HTTP resource policy")
        self.app,self.limit,self.timeout,self.concurrency=app,limit,timeout,concurrency
        self.active=0
    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":return await self.app(scope,receive,send)
        # No await between capacity check and reservation on the ASGI event loop.
        if self.active>=self.concurrency:
            await send({"type":"http.response.start","status":429,"headers":[(b"retry-after",b"1")]})
            await send({"type":"http.response.body","body":b""});return
        self.active+=1
        try:return await self.handle(scope,receive,send)
        finally:self.active-=1

    async def handle(self,scope,receive,send):
        if scope["method"] not in ("POST","PUT","PATCH"):return await self.app(scope,receive,send)
        chunks=[];size=0
        deadline=asyncio.get_running_loop().time()+self.timeout
        while True:
            try: message=await asyncio.wait_for(receive(),timeout=max(0,deadline-asyncio.get_running_loop().time()))
            except asyncio.TimeoutError:
                await send({"type":"http.response.start","status":408,"headers":[]})
                await send({"type":"http.response.body","body":b""});return
            if message["type"]=="http.disconnect":return
            data=message.get("body",b"");size+=len(data)
            if size>self.limit:
                await send({"type":"http.response.start","status":413,"headers":[]})
                await send({"type":"http.response.body","body":b""});return
            chunks.append(data)
            if not message.get("more_body"):break
        sent=False
        async def replay():
            nonlocal sent
            if not sent:
                sent=True
                return {"type":"http.request","body":b"".join(chunks),"more_body":False}
            return await receive()
        return await self.app(scope,replay,send)

def make_server(api,ledger,verifier,issuer,resource,port=8000,catalog=None):
    if api.allow_mutations:raise GuardError("remote candidate requires read-only configuration")
    if len(api.repos)!=1:raise GuardError("remote candidate requires exactly one approved repository")
    issuer,resource=https_url(issuer),https_url(resource)
    if (verifier.issuer,verifier.resource)!=(issuer,resource):raise GuardError("OAuth verifier binding mismatch")
    if urlsplit(resource).path!="/mcp":raise GuardError("resource URL must end in /mcp")
    host=urlsplit(resource).netloc
    mcp=StrictMCP("Execution Guard GitHub Read Only",host="127.0.0.1",port=port,
                stateless_http=True,json_response=True,token_verifier=verifier,
                auth=AuthSettings(issuer_url=issuer,resource_server_url=resource,required_scopes=["eg:read"],validate_token_resource=True),
                transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                    allowed_hosts=[host,"127.0.0.1:*"],allowed_origins=["https://"+host]))
    from starlette.responses import JSONResponse
    from . import __version__
    @mcp.custom_route("/health",methods=["GET"])
    async def health(request):
        return JSONResponse({"status":"ok","version":__version__,"mode":"READ_ONLY"},headers={"Cache-Control":"no-store"})
    read=ToolAnnotations(readOnlyHint=True,destructiveHint=False,openWorldHint=True)
    with ledger.tx() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS remote_audit(seq INTEGER PRIMARY KEY AUTOINCREMENT,
          at REAL NOT NULL,repo TEXT NOT NULL,tool TEXT NOT NULL,ok INTEGER NOT NULL)""")
    from .governor import Governor
    import uuid
    governor=Governor(ledger)
    def checked(tool,repo,fn):
        # Never store request body, raw source, credentials, or GitHub error payloads.
        api.base(repo);repo=repo.lower();ok=False
        reservation=None
        if tool!='get_engineering_context':
            resources={'api_calls':4 if tool=='get_run_summary' else 1,'index_segments':0,'context_bytes':65536}
            reservation=governor.reserve(repo,uuid.uuid4().hex,'api',resources)
        try:
            value=fn()
            if len(json.dumps(value,separators=(",",":"),ensure_ascii=False).encode())>65536:
                raise GuardError("response budget exceeded")
            ok=True
            return value
        except Exception:
            # Neither backend payloads nor exception text belongs in MCP replies.
            raise GuardError("read operation failed") from None
        finally:
            if reservation is not None:
                governor.settle(repo,reservation,resources)
            with ledger.tx() as db:
                db.execute("INSERT INTO remote_audit(at,repo,tool,ok) VALUES (?,?,?,?)",(time.time(),repo,tool,int(ok)))
                db.execute("DELETE FROM remote_audit WHERE seq <= (SELECT coalesce(max(seq),0)-10000 FROM remote_audit)")
    @mcp.tool(annotations=read)
    def get_run(repo:str,run_id:int)->dict:
        return checked("get_run",repo,lambda:api.run(repo,run_id))
    @mcp.tool(annotations=read)
    def list_jobs(repo:str,run_id:int,page:int=1,limit:int=20)->dict:
        return checked("list_jobs",repo,lambda:api.jobs(repo,run_id,page,limit))
    @mcp.tool(annotations=read)
    def list_artifacts(repo:str,run_id:int,page:int=1,limit:int=20)->dict:
        return checked("list_artifacts",repo,lambda:api.artifacts(repo,run_id,page,limit))
    @mcp.tool(annotations=read)
    def get_run_summary(repo:str,run_id:int)->dict:
        return checked("get_run_summary",repo,lambda:batch_read(api,repo,[{"kind":k,"run_id":run_id} for k in ("run","jobs","artifacts")]))
    if catalog is not None:
        from .engineering_context import EngineeringContext
        ctx=EngineeringContext(api,ledger,catalog,governor)
        @mcp.tool(annotations=read)
        def get_engineering_context(repo:str,branch:str,commit:str,names:list[str],paths:list[str]|None=None,budget:int=16384,include_source:bool=False,previous:str|None=None,source_symbol_id:str|None=None,source_offset:int=0)->dict:
            """Read a verified operator-provisioned index, confirm live HEAD, and return bounded syntax context. FULL tests remain mandatory."""
            return checked("get_engineering_context",repo,lambda:ctx.get(repo,branch,commit,names,paths,budget,include_source,previous,source_symbol_id,source_offset))
    return mcp

def main():
    # Environment only; no secrets in example config or command-line arguments.
    import uvicorn
    with open(os.environ["EG_GITHUB_CONFIG"],encoding="utf-8") as f:config=json.load(f)
    ledger=Ledger(os.environ["EG_GITHUB_DB"])
    api=GitHub(os.environ["EG_GITHUB_TOKEN"],config,ResourceMeter(ledger=ledger))
    issuer=os.environ["EG_OAUTH_ISSUER"];resource=os.environ["EG_OAUTH_RESOURCE"]
    verifier=IntrospectionVerifier(issuer,resource,os.environ["EG_OAUTH_INTROSPECTION"],
        os.environ["EG_OAUTH_OWNER_SUB"],os.environ["EG_OAUTH_CLIENT_ID"],os.environ["EG_OAUTH_CLIENT_SECRET"])
    port=int(os.environ.get("EG_REMOTE_PORT","8000"))
    if not 1024<=port<=65535:raise GuardError("invalid loopback port")
    catalog=None
    if os.environ.get("EG_INDEX_CATALOG"):
        from .engineering_context import IndexCatalog
        repo=next(iter(api.repos))
        catalog=IndexCatalog(os.environ["EG_INDEX_CATALOG"],os.environ["EG_INDEX_STORAGE"],os.environ["EG_INDEX_CATALOG_SHA256"],
            {repo:(int(os.environ["EG_INDEX_REPOSITORY_ID"]),os.environ["EG_INDEX_BRANCH"])})
    mcp=make_server(api,ledger,verifier,issuer,resource,port,catalog)
    uvicorn.run(BodyLimit(mcp.streamable_http_app()),host="127.0.0.1",port=port,access_log=False)
if __name__=="__main__":main()
