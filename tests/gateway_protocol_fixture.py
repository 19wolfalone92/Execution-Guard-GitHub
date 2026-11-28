"""Fixture using the same gateway registration as the real local MCP server."""
import json,sys,tempfile,time
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from eggithub.gateway import Gateway,register_gateway
from tests.test_workspace import Fixture,REPO
with tempfile.TemporaryDirectory() as t:
    f=Fixture(t);g=Gateway(f.api,f.ledger,f.catalog,'fixture-owner')
    r=g.authorize(REPO,1,'main',f.head,'protocol','READ_CONTEXT',{'include_source':True},['f00001'],16384,time.time()+300)
    Path(sys.argv[1]).write_text(json.dumps({'repo':REPO,'repository_id':1,'branch':'main','commit':f.head,'workspace_id':r['id'],'mode':'READ_CONTEXT','expected_revision':0}))
    mcp=FastMCP('Execution Guard Gateway Fixture');register_gateway(mcp,g,ToolAnnotations(readOnlyHint=False,destructiveHint=True))
    mcp.run(transport='stdio')
