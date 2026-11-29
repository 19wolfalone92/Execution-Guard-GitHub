"""Strict MCP transport admission shared by the existing stdio and HTTP servers.
SDK v1 disables low-level input validation to allow legacy coercion. Validate the
advertised JSON schema *before* FastMCP's coercion, and reject unknown fields.
No authorization is inferred from annotations or user-supplied prose.
"""
import json
from copy import deepcopy
from jsonschema import Draft202012Validator
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.server.fastmcp.exceptions import ToolError

MAX_ARGUMENT_BYTES=512*1024
LEGACY_MUTATIONS=frozenset({'dispatch_workflow','cancel_run','rerun_failed_jobs','reconcile_task',
    'reconcile_mutation','create_graph','execute_graph','cancel_graph','index_commit'})

# SDK 1.28.0 Settings refers to FastMCP before it is declared. Rebuild only
# after importing the complete module, rather than suppressing the warning.
Settings.model_rebuild()


def strict_schema(schema):
    schema=deepcopy(schema)
    if schema.get('type')!='object':raise ToolError('tool input schema must be an object')
    schema['additionalProperties']=False
    Draft202012Validator.check_schema(schema)
    return schema


def admit(schema,args):
    try:
        if not isinstance(args,dict) or len(json.dumps(args,ensure_ascii=False,allow_nan=False).encode())>MAX_ARGUMENT_BYTES:
            raise ToolError('tool argument budget or format denied')
        if not Draft202012Validator(schema).is_valid(args):raise ToolError('tool argument schema denied')
    except (ValueError,TypeError,UnicodeError,RecursionError):
        raise ToolError('tool argument budget or format denied') from None


class StrictMCP(FastMCP):
    def __init__(self,*args,gateway_only=False,**kwargs):
        self.gateway_only=gateway_only
        super().__init__(*args,**kwargs)

    async def list_tools(self):
        tools=await super().list_tools()
        return [t.model_copy(update={'inputSchema':strict_schema(t.inputSchema)}) for t in tools]

    async def call_tool(self,name,arguments):
        tool=next((x for x in await self.list_tools() if x.name==name),None)
        if tool is None:raise ToolError('unknown tool')
        admit(tool.inputSchema,arguments)
        if self.gateway_only and name!='run_engineering_workspace':
            raise ToolError('legacy mutation disabled when operator gateway is active (all direct tools denied)')
        return await super().call_tool(name,arguments)
