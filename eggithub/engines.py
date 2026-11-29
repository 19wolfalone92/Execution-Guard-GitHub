"""Bounded deterministic helpers; no arbitrary commands or archive extraction."""
import hashlib
import io
import json
import re
import stat
import zipfile
from pathlib import PurePosixPath
from .core import GuardError, require_sha

def fingerprint(repo, sha, adapter, inputs):
    require_sha(sha)
    if not isinstance(adapter,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",adapter):
        raise GuardError("invalid adapter")
    if not isinstance(inputs,dict) or len(inputs)>1000:
        raise GuardError("invalid fingerprint inputs")
    if any(not isinstance(k,str) or not 1<=len(k)<=256 or not isinstance(v,str) or not re.fullmatch(r"[0-9a-f]{64}",v) for k,v in inputs.items()):
        raise GuardError("input values must be SHA-256 digests")
    return hashlib.sha256(json.dumps([repo.lower(),sha,adapter,inputs],sort_keys=True,separators=(",",":")).encode()).hexdigest()

def dag_batches(graph, parallelism=4):
    if type(parallelism) is not int or not 1<=parallelism<=16 or not isinstance(graph,dict) or len(graph)>256:
        raise GuardError("invalid DAG or parallelism")
    if any(not isinstance(k,str) or not isinstance(v,list) or any(not isinstance(x,str) or x not in graph for x in v) for k,v in graph.items()):
        raise GuardError("unknown dependency")
    done=set()
    batches=[]
    while len(done)<len(graph):
        ready=sorted(k for k,v in graph.items() if k not in done and set(v)<=done)
        if not ready: raise GuardError("cyclic DAG")
        batch=ready[:parallelism]
        batches.append(batch)
        done.update(batch)
    return batches

def verify_zip(blob, expected_sha, max_total=64*1024*1024):
    if not isinstance(blob,bytes) or len(blob)>64*1024*1024:
        raise GuardError("archive size limit")
    digest=hashlib.sha256(blob).hexdigest()
    if digest!=expected_sha: raise GuardError("SHA-256 mismatch")
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            members=archive.infolist()
            if len(members)>2048: raise GuardError("archive member limit")
            total=0
            seen=set()
            for item in members:
                name=item.filename
                p=PurePosixPath(name)
                normalized=str(p).casefold()
                if (not name or p.is_absolute() or ".." in p.parts or "\\" in name
                        or ":" in name or normalized in seen or stat.S_ISLNK(item.external_attr>>16)
                        or item.flag_bits & 1):
                    raise GuardError("unsafe archive entry")
                seen.add(normalized)
                total+=item.file_size
                if total>max_total or item.file_size>200*max(1,item.compress_size):
                    raise GuardError("archive expansion limit")
            if archive.testzip() is not None: raise GuardError("archive CRC failure")
            return {"sha256":digest,"bytes":len(blob),"uncompressed_bytes":total,"members":len(members)}
    except (zipfile.BadZipFile,RuntimeError,NotImplementedError, OSError) as exc:
        if isinstance(exc,GuardError): raise
        raise GuardError("invalid or unsupported ZIP") from None

PATTERNS = [
    ("AUTHORIZATION_ERROR",r"\b(?:401|403)\b|permission denied|unauthorized"),
    ("RESOURCE_LIMIT",r"rate limit|out of memory|no space left|quota exceeded"),
    ("NETWORK_ERROR",r"connection (?:reset|refused|timed out)|could not resolve|dns failure"),
    ("DEPENDENCY_ERROR",r"no matching distribution|could not resolve dependency|module not found"),
    ("TEST_ERROR",r"assertionerror|\bfailed test\b|\bFAIL:"),
    ("BUILD_ERROR",r"compilation failed|build failed|syntaxerror"),
    ("CONFIGURATION_ERROR",r"invalid workflow|configuration error"),
    ("INFRASTRUCTURE_ERROR",r"runner lost|runner unavailable"),
    ("SOURCE_ERROR",r"traceback|typeerror|nameerror"),
]
def diagnose(log):
    if not isinstance(log,str) or len(log)>262144: raise GuardError("log size limit")
    counts={}
    for line in log.splitlines():
        # Return counts only: logs are untrusted and may contain secrets/instructions.
        for category,pattern in PATTERNS:
            if re.search(pattern,line,re.I):
                counts[category]=counts.get(category,0)+1
                break
    return {"candidates":counts or {"UNKNOWN":1},"root_cause_verified":False,
            "log_sha256":hashlib.sha256(log.encode()).hexdigest()}
