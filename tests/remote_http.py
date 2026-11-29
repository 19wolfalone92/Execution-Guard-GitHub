"""Actual MCP JSON-RPC over local ASGI HTTP; simulated OAuth introspection and GitHub."""
import asyncio,json,tempfile,time
from pathlib import Path
import httpx
from eggithub.remote import IntrospectionVerifier,make_server,BodyLimit
from eggithub.core import GitHub,GuardError
from eggithub.durable import Ledger
from tests.protocol_fixture import Transport,REPO
ISSUER="https://issuer.example.invalid"
RESOURCE="https://eg.example.invalid/mcp"
OWNER="fixture-owner"
def claims(**kw):
    return {"active":True,"iss":ISSUER,"aud":RESOURCE,"sub":OWNER,"scope":"eg:read eg:write","exp":int(time.time())+60,"client_id":"fixture",**kw}
async def main():
    fixtures={"good":claims(),"wrong-owner":claims(sub="other"),"wrong-audience":claims(aud="https://wrong.invalid"),
              "wrong-issuer":claims(iss="https://wrong.invalid"),"expired":claims(exp=1),"wrong-scope":claims(scope="other"),
              "inactive":claims(active=False)}
    verifier=IntrospectionVerifier(ISSUER,RESOURCE,ISSUER+"/introspect",OWNER,"fixture","secret",request=fixtures.get)
    assert (await verifier.verify_token("good")).scopes==["eg:read"]
    for token in fixtures:
        if token!="good":assert await verifier.verify_token(token) is None
    with tempfile.TemporaryDirectory() as tmp:
        ledger=Ledger(Path(tmp)/"db")
        api=GitHub("fixture",{"repositories":{REPO:{"workflows":{}}}},Transport())
        mcp=make_server(api,ledger,verifier,ISSUER,RESOURCE)
        app=mcp.streamable_http_app()
        async with mcp.session_manager.run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=BodyLimit(app)),base_url="https://eg.example.invalid") as client:
                health=await client.get('/health')
                from eggithub import __version__
                assert health.status_code==200 and health.json()=={'status':'ok','version':__version__,'mode':'READ_ONLY'}
                assert health.headers['cache-control']=='no-store'
                headers={"Accept":"application/json, text/event-stream","Content-Type":"application/json","Authorization":"Bearer good"}
                init={"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"qualification","version":"1"}}}
                for token in (None,"wrong-owner","wrong-audience","wrong-issuer","expired","wrong-scope","inactive"):
                    h={k:v for k,v in headers.items() if k!="Authorization"}
                    if token:h["Authorization"]="Bearer "+token
                    r=await client.post("/mcp",json=init,headers=h)
                    assert r.status_code==401,(token,r.status_code)
                r=await client.post("/mcp",json=init,headers=headers)
                assert r.status_code==200 and r.json()["result"]["serverInfo"]["name"]=="Execution Guard GitHub Read Only",r.text
                version=r.json()["result"]["protocolVersion"]
                headers["MCP-Protocol-Version"]=version
                r=await client.post("/mcp",json={"jsonrpc":"2.0","id":2,"method":"tools/list"},headers=headers)
                names={t["name"] for t in r.json()["result"]["tools"]}
                assert names=={"get_run","list_jobs","list_artifacts","get_run_summary"},names
                async def call(name,args):
                    r=await client.post("/mcp",json={"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":name,"arguments":args}},headers=headers)
                    assert r.status_code==200,r.text
                    return r.json()
                valid=await call("get_run",{"repo":REPO,"run_id":7})
                assert not valid["result"].get("isError"),valid
                for name,args in [("get_run",{"repo":"other/project","run_id":7}),("dispatch_workflow",{})]:
                    denied=await call(name,args)
                    assert "error" in denied or denied["result"].get("isError"),denied
                big=await client.post("/mcp",content=b"x"*65537,headers=headers)
                assert big.status_code==413
        with Ledger(Path(tmp)/"db").tx() as db:
            assert db.execute("SELECT count(*) FROM remote_audit WHERE tool='get_run' AND ok=1").fetchone()[0]==1
    print("HTTP_MCP=PASS; owner/audience/issuer/scope/expiry denials=7; read tools=4; positive call=1; forbidden calls=2; body limit=PASS; local simulated OAuth only")
if __name__=="__main__":asyncio.run(asyncio.wait_for(main(),timeout=30))
