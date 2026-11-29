"""Bounded error localization without returning raw source."""
import ast,json,re,xml.etree.ElementTree as ET,importlib
from pathlib import PurePosixPath
from .multilingual import PARSERS
def locate(path,raw,observed):
    ext=PurePosixPath(path).suffix
    try:text=raw.decode("utf-8")
    except UnicodeError as e:return {"classification":"ENCODING_ERROR","offset":e.start,"root_cause_verified":True}
    if ext==".py":
        try:ast.parse(text)
        except SyntaxError as e:return {"classification":"PYTHON_SYNTAX_REJECTED_BY_CURRENT_RUNTIME","line":e.lineno,"column":e.offset,"root_cause_verified":False}
    elif ext==".json":
        try:json.loads(text)
        except json.JSONDecodeError as e:return {"classification":"INVALID_JSON","line":e.lineno,"column":e.colno,"root_cause_verified":True}
        except RecursionError:return {"classification":"PARSER_RESOURCE_LIMIT","root_cause_verified":True}
    elif ext==".xml":
        if re.search(r"<!\s*(DOCTYPE|ENTITY)\b",text,re.I):return {"classification":"DTD_OR_ENTITY_POLICY_REJECTION","root_cause_verified":True}
        try:ET.fromstring(text)
        except ET.ParseError as e:return {"classification":"INVALID_XML","line":e.position[0],"column":e.position[1],"root_cause_verified":True}
    elif ext in PARSERS:
        from tree_sitter import Language,Parser
        _,pkg,entry=PARSERS[ext];root=Parser(Language(getattr(importlib.import_module(pkg),entry)())).parse(raw).root_node
        locations=[];stack=[root];visited=0
        while stack and len(locations)<16 and visited<50000:
            node=stack.pop();visited+=1
            if node.is_error or node.is_missing:
                locations.append({"kind":"MISSING" if node.is_missing else "ERROR","node_type":node.type,
                    "line":node.start_point.row+1,"column":node.start_point.column,"end_line":node.end_point.row+1})
            if node.has_error:stack.extend(reversed(node.children))
        return {"classification":"SYNTAX_OR_GRAMMAR_UNRESOLVED","locations":locations,"root_cause_verified":False,
                "note":"Tree-sitter rejection alone cannot distinguish invalid Kotlin from grammar defect"}
    return {"classification":"UNKNOWN_OR_RESOURCE_LIMIT","observed":observed,"root_cause_verified":False}
