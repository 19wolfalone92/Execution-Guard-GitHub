"""Protocol test of optional stored-index tool on existing ASGI MCP resource server."""
import asyncio,tempfile
import httpx
from tests.test_workspace import Fixture,REPO
from tests.remote_http import ISSUER,RESOURCE,OWNER,claims
from eggithub.remote import IntrospectionVerifier,make_server,BodyLimit
async def main():
    with tempfile.TemporaryDirectory() as t:
        f=Fixture(t)
        verifier=IntrospectionVerifier(ISSUER,RESOURCE,ISSUER+"/introspect",OWNER,"fixture","secret",request=lambda token:claims() if token=="good" else None)
        mcp=make_server(f.api,f.ledger,verifier,ISSUER,RESOURCE,catalog=f.catalog)
        app=mcp.streamable_http_app()
        async with mcp.session_manager.run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=BodyLimit(app)),base_url="https://eg.example.invalid") as client:
                h={"Accept":"application/json, text/event-stream","Content-Type":"application/json","Authorization":"Bearer good"}
                async def rpc(method,params,id=1,headers=None):
                    r=await client.post("/mcp",json={"jsonrpc":"2.0","id":id,"method":method,"params":params},headers=headers or h)
                    assert r.status_code==200,r.text
                    return r.json()
                v=await rpc("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"fixture","version":"1"}})
                h["MCP-Protocol-Version"]=v["result"]["protocolVersion"]
                ls=await rpc("tools/list",{})
                assert len(ls["result"]["tools"])==5
                args={"repo":REPO,"branch":"main","commit":f.head,"names":["f00001"],"include_source":True}
                out=await rpc("tools/call",{"name":"get_engineering_context","arguments":args})
                assert not out["result"].get("isError"),out
                for bad in ({**args,"repo":"other/repo"},{**args,"commit":"f"*40},{**args,"budget":1}):
                    x=await rpc("tools/call",{"name":"get_engineering_context","arguments":bad})
                    assert "error" in x or x["result"].get("isError"),x
                f.live="f"*40
                x=await rpc("tools/call",{"name":"get_engineering_context","arguments":args})
                assert "error" in x or x["result"].get("isError"),x
        print("HTTP_INDEX_CONTEXT=PASS; one positive, four negative, simulated OAuth and GitHub, actual ASGI MCP")
if __name__=="__main__":asyncio.run(asyncio.wait_for(main(),timeout=30))
