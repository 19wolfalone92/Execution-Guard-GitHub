"""Bounded read-only batch with short-lived conservative quota estimate and deduplication."""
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
    unique=list(dict.fromkeys(prepared))
    with api.batch_lock:
        now=time.monotonic()
        with api.request_lock: count=api.request_count
        snapshot=api.batch_budget
        fresh=(snapshot is not None and now-snapshot[0]<5 and snapshot[1]-(count-snapshot[2])>=len(unique)+10)
        if fresh:
            rate=snapshot[1]-(count-snapshot[2])
        else:
            api.batch_budget=None
            rate=api.rate_limit().get("core",{}).get("remaining")
            with api.request_lock: count=api.request_count
            if type(rate) is not int or rate<len(unique)+10:
                raise GuardError("insufficient or unknown REST budget")
            api.batch_budget=(time.monotonic(),rate,count)
        deadline=time.monotonic()+25
        results={}
        halted=False
        for kind,rid in unique:
            item={"kind":kind,"run_id":rid}
            if halted or time.monotonic()>=deadline:
                results[(kind,rid)]={**item,"status":"BLOCKED","error":"batch stopped"}
                continue
            try:
                data=api.run(repo,rid) if kind=="run" else getattr(api,kind)(repo,rid,1,5)
                results[(kind,rid)]={**item,"status":"PASS","result":data}
            except Exception as exc:
                results[(kind,rid)]={**item,"status":"FAIL","error":"read failed"}
                api.batch_budget=None
                # Unknown transport failure can be a secondary rate limit; do not keep sending.
                halted=True
        return {"items":[results[x] for x in prepared],"rate_preflight_remaining":rate,
                "rate_snapshot_reused":fresh,"deduplicated_operations":len(prepared)-len(unique),
                "scope":"local conservative quota estimate; GitHub remains authoritative; no write/retry"}
