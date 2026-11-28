"""Optional pinned tree-sitter syntax index. No source execution, no semantic binding claim."""
import importlib
import importlib.metadata
import json
import re
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath
from .core import GuardError
PARSERS={
 ".kt":("kotlin","tree_sitter_kotlin","language"),
 ".kts":("kotlin-dsl","tree_sitter_kotlin","language"),
 ".java":("java","tree_sitter_java","language"),
 ".js":("javascript","tree_sitter_javascript","language"),
 ".mjs":("javascript","tree_sitter_javascript","language"),
 ".cjs":("javascript","tree_sitter_javascript","language"),
 ".ts":("typescript","tree_sitter_typescript","language_typescript"),
 ".tsx":("tsx","tree_sitter_typescript","language_tsx"),
}
DEFS={"class_declaration","interface_declaration","enum_declaration","record_declaration","object_declaration",
      "function_declaration","generator_function_declaration","method_declaration","constructor_declaration",
      "method_definition","type_alias_declaration","abstract_class_declaration","function_signature"}
IDENTIFIERS={"identifier","type_identifier","simple_identifier","property_identifier"}
CALLS={"call_expression","method_invocation","object_creation_expression","new_expression"}
IMPORTS={"import","import_header","import_declaration","import_statement","package_header","package_declaration"}
def versions():
    names=["tree-sitter","tree-sitter-kotlin","tree-sitter-java","tree-sitter-javascript","tree-sitter-typescript"]
    try:return "|".join(n+"="+importlib.metadata.version(n) for n in names)
    except importlib.metadata.PackageNotFoundError:raise GuardError("multilingual parser dependencies not installed") from None
def supports(path):
    return PurePosixPath(path).suffix in set(PARSERS)|{".xml",".json"}
def base(language):
    return {"language":language,"symbols":[],"imports":[],"calls":[],"uncertain":True,"error":None,
            "confidence":"syntax_only; unresolved bindings; FULL required"}
def parse(path,raw):
    ext=PurePosixPath(path).suffix
    if ext==".json":
        result=base("json")
        try:
            value=json.loads(raw)
            result["top_level_keys"]=sorted(value)[:100] if isinstance(value,dict) else []
        except (ValueError,RecursionError):result["error"]="parse_failed"
        return result
    if ext==".xml":
        result=base("xml")
        try:
            # No DTD or entity declarations; limit source upstream.
            text=raw.decode("utf-8")
            if re.search(r"<!\s*(DOCTYPE|ENTITY)\b",text,re.I):raise ValueError("DTD denied")
            root=ET.fromstring(text)
            if PurePosixPath(path).name=="AndroidManifest.xml":
                ns="{http://schemas.android.com/apk/res/android}"
                result["android"]={"package":root.get("package"),"permissions":sorted(x.get(ns+"name","") for x in root.findall("uses-permission"))[:100],
                  "components":[{"kind":x.tag,"name":x.get(ns+"name"),"exported":x.get(ns+"exported"),"permission":x.get(ns+"permission")}
                      for x in root.findall("./application/*") if x.tag in {"activity","activity-alias","service","receiver","provider"}][:100]}
        except (UnicodeError,ValueError,ET.ParseError,RecursionError):result["error"]="parse_failed"
        return result
    language,pkg,entry=PARSERS[ext]
    result=base(language)
    from tree_sitter import Language,Parser
    parser=Parser(Language(getattr(importlib.import_module(pkg),entry)()))
    raw.decode("utf-8") # strict UTF-8; caller reports failure
    root=parser.parse(raw).root_node
    if root.has_error:result["error"]="syntax_error_or_unsupported_grammar"
    stack=[(root,())];visited=0
    def text(node):return raw[node.start_byte:node.end_byte].decode("utf-8")
    while stack:
        node,parents=stack.pop()
        visited+=1
        if visited>50000:raise GuardError("syntax node budget exceeded")
        kind=node.type
        sub=parents
        if kind in DEFS:
            name=node.child_by_field_name("name")
            if name is None:name=next((x for x in node.named_children if x.type in IDENTIFIERS),None)
            if name is not None:
                short=text(name)
                if len(short)<=128:
                    sub=parents+(short,)
                    result["symbols"].append({"name":".".join(sub),"kind":kind,
                        "start":node.start_point.row+1,"end":node.end_point.row+1,
                        "start_byte":node.start_byte,"end_byte":node.end_byte,
                        "symbol_id":str(node.start_byte)+":"+str(node.end_byte)})
        if kind in IMPORTS:
            value=text(node).strip()
            if len(value)<=512:result["imports"].append(value)
        if kind in CALLS:
            callee=node.child_by_field_name("function") or node.child_by_field_name("name")
            if callee is None and node.named_children:callee=node.named_children[0]
            if callee is not None:
                value=text(callee)
                if len(value)<=128:result["calls"].append({"name":value,"line":node.start_point.row+1,"caller":".".join(parents),"resolved":False})
        stack.extend((child,sub) for child in reversed(node.named_children))
    result["imports"]=sorted(set(result["imports"]))
    result["nodes"]=visited
    return result

def candidate_edges(snapshot):
    """Candidate file relationships derived from parsed import/manifest nodes; no binding claim."""
    import posixpath
    packages={}
    qualified={}
    file_package={}
    for path,item in snapshot.items():
        data=item.get("ast",{})
        if data.get("language") not in {"kotlin","java"}:continue
        for statement in data.get("imports",[]):
            match=re.fullmatch(r"package\s+([\w$.]+)\s*;?",statement)
            if not match:continue
            pkg=match.group(1)
            file_package[path]=pkg
            packages.setdefault(pkg,set()).add(path)
            for sym in data.get("symbols",[]):
                if "." not in sym["name"]:
                    qualified.setdefault(pkg+"."+sym["name"],set()).add(path)
    edges=set()
    def link(source,dependent,kind):
        if source!=dependent:edges.add((source,dependent,kind))
        if len(edges)>32768:raise GuardError("dependency edge budget exceeded")
    for path,item in snapshot.items():
        data=item.get("ast",{})
        lang=data.get("language")
        if lang in {"java","kotlin","kotlin-dsl"}:
            for src in packages.get(file_package.get(path),()):
                link(src,path,"same_package_candidate")
            for statement in data.get("imports",[]):
                match=re.fullmatch(r"import\s+(?:static\s+)?([\w$.]+(?:\*)?)(?:\s+as\s+\w+)?\s*;?",statement)
                if not match:continue
                spec=match.group(1)
                if spec.endswith(".*"):
                    for src in packages.get(spec[:-2],()):link(src,path,"wildcard_import_candidate")
                else:
                    for q,paths in qualified.items():
                        if spec==q or spec.startswith(q+"."):
                            for src in paths:link(src,path,"qualified_import_candidate")
        if lang in {"javascript","typescript","tsx"}:
            for statement in data.get("imports",[]):
                match=re.search(r"""(?:\bfrom\s+|\bimport\s*)['"](\.{1,2}/[^'"\\]+)['"]""",statement)
                if not match:continue
                target=posixpath.normpath(posixpath.join(posixpath.dirname(path),match.group(1)))
                if target==".." or target.startswith("../"):continue
                options={target}
                for ext in (".ts",".tsx",".js",".mjs",".cjs"):
                    options.update((target+ext,target+"/index"+ext))
                if target.endswith(".js"):options.add(target[:-3]+".ts")
                for src in options.intersection(snapshot):link(src,path,"relative_import_candidate")
        android=data.get("android")
        if isinstance(android,dict) and android.get("package"):
            pkg=android["package"]
            for component in android["components"]:
                name=component.get("name")
                if not name:continue
                fq=pkg+name if name.startswith(".") else pkg+"."+name if "." not in name else name
                for src in qualified.get(fq,()):
                    link(src,path,"manifest_component_candidate")
                    link(path,src,"manifest_configuration_candidate")
    return sorted(edges)
