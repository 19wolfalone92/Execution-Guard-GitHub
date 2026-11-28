"""Bounded read-only batch. One MCP call, not necessarily fewer REST requests."""
import time
from .core import GuardError, positive_id
def batch_read(api,repo,items):
    api.base(repo)
    if not isinstance(items,list) or not 1<=len(items)<=8:
        raise GuardError("batch supports 1..8 operations")
    prepared=[]
    for item in items:
        if not isinstance(item,dict) or set(item)!={"kind","run_id"} or item["kind"] not in ("run","jobs","artifacts"):
            raise GuardError("unsupported batch operation")
        positive_id(item["run_id"])
        prepared.append((item["kind"],item["run_id"]))
    # Reject low or unavailable rate budget before any batch requests.
    rate=api.rate_limit().get("core",{}).get("remaining")
    if type(rate) is not int or rate<len(prepared)+1:
        raise GuardError("insufficient or unknown REST budget")
    deadline=time.monotonic()+25
    results=[]
    for kind,rid in prepared:
        if time.monotonic()>=deadline:
            results.append({"kind":kind,"run_id":rid,"status":"BLOCKED","error":"batch deadline"})
            continue
        try:
            data=api.run(repo,rid) if kind=="run" else getattr(api,kind)(repo,rid,1,5)
            results.append({"kind":kind,"run_id":rid,"status":"PASS","result":data})
        except Exception:
            results.append({"kind":kind,"run_id":rid,"status":"FAIL","error":"read failed"})
    return {"items":results,"rate_preflight_remaining":rate,"scope":"bounded REST; no write/retry; deadline checked between calls"}
