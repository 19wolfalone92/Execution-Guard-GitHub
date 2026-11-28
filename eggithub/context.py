"""Privacy-preserving log evidence index. Original logs remain at GitHub."""
import hashlib
import re
import json
from .core import GuardError, positive_id, require_sha
from .engines import PATTERNS

def summarize(repo,sha,run_id,job_id,log,level=1,offset=0,limit=20):
    require_sha(sha)
    positive_id(run_id)
    positive_id(job_id)
    if not isinstance(log,str) or len(log.encode())>262144:
        raise GuardError("log exceeds 256 KiB; split at caller")
    if type(level) is not int or not 0<=level<=4 or type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=50:
        raise GuardError("invalid detail level or pagination")
    raw=log.encode()
    groups={}
    warnings=0
    unknown_errors=0
    for i,line in enumerate(log.splitlines(),1):
        category=next((c for c,p in PATTERNS if re.search(p,line,re.I)),None)
        if re.search(r"warning|deprecated",line,re.I):
            warnings+=1
            if category is None: category="WARNING"
        if category is None and re.search(r"error|failed|fatal|exception",line,re.I):
            category="UNKNOWN"
            unknown_errors+=1
        if category:
            # Hash the category only; never output/store raw secret-bearing line text.
            key=hashlib.sha256(category.encode()).hexdigest()[:16]
            row=groups.setdefault(key,{"id":key,"category":category,"count":0,"first_line":i,"last_line":i})
            row["count"]+=1
            row["last_line"]=i
    original={"repo":repo,"commit":sha,"run_id":run_id,"job_id":job_id,
              "log_sha256":hashlib.sha256(raw).hexdigest(),"original_bytes":len(raw),
              "original_url":f"https://github.com/{repo}/actions/runs/{run_id}/job/{job_id}",
              "provenance":"caller-supplied log; reference not independently authenticated"}
    rows=sorted(groups.values(),key=lambda x:x["first_line"])
    result={"source":original,"warnings":warnings,"unknown_errors":unknown_errors,
            "root_cause_verified":False,"groups_total":len(rows),
            "classification":"heuristic category counts, not full error identities"}
    if level>=1: result["counts"]={r["category"]:r["count"] for r in rows}
    if level>=2:
        result["groups"]=rows[offset:offset+limit]
        result["next_offset"]=offset+limit if offset+limit<len(rows) else None
    if level>=3: result["evidence_policy"]="line spans are in the supplied text; fetch original authorized GitHub log for exact evidence"
    if level==4: result["original_inline"]=False
    n=len(json.dumps(result,separators=(",",":"),ensure_ascii=False).encode())
    result["measurement"]={"payload_bytes_before_measurement":n,"original_bytes":len(raw),
                           "approx_token_method":"ceil(UTF-8 bytes / 4), heuristic, not ChatGPT usage",
                           "original_approx_tokens":(len(raw)+3)//4,"payload_approx_tokens":(n+3)//4}
    return result

def delta(previous,current):
    if not isinstance(previous,dict) or not isinstance(current,dict): raise GuardError("invalid snapshot")
    old=previous.get("source",{})
    new=current.get("source",{})
    if not isinstance(old,dict) or not isinstance(new,dict) or not old.get("repo") or old.get("repo")!=new.get("repo"):
        raise GuardError("cross-repository delta denied")
    a,b=previous.get("counts",{}),current.get("counts",{})
    if not isinstance(a,dict) or not isinstance(b,dict) or len(a)>32 or len(b)>32:
        raise GuardError("invalid counts")
    if any(not isinstance(k,str) or len(k)>64 or type(v) is not int or not 0<=v<=1000000 for d in (a,b) for k,v in d.items()):
        raise GuardError("invalid count")
    return {"changes":{k:b.get(k,0)-a.get(k,0) for k in sorted(set(a)|set(b)) if a.get(k,0)!=b.get(k,0)},
            "same_log":old.get("log_sha256")==new.get("log_sha256"),"causal_attribution_verified":False}
