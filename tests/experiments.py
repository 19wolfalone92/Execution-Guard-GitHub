"""Real source-manifest computations: repeated cache and restart experiments."""
import csv
import hashlib
import json
import os
import resource
import subprocess
import tempfile
import time
from pathlib import Path
from eggithub.scheduler import Scheduler
from eggithub.durable import Ledger

def measure(s,repo,sha,key,nodes,width=2):
    start=time.perf_counter()
    cpu=time.process_time()
    graph=s.create(repo,sha,key,nodes,width)
    result=s.tick(repo,graph)
    wall=time.perf_counter()-start
    cpu=time.process_time()-cpu
    assert result["state"]=="SUCCEEDED"
    hits=sum(n["cache_status"]=="HIT" for n in result["nodes"])
    return {"wall_seconds":wall,"cpu_seconds":cpu,"hits":hits,"misses":len(nodes)-hits,
            "result_digest":next(n["result"]["digest"] for n in result["nodes"] if n["name"]=="manifest")}

def measure_parts(s,repo,sha,key,parts):
    rows=[measure(s,repo,sha,key+"-"+str(i),nodes) for i,nodes in enumerate(parts)]
    return {"wall_seconds":sum(r["wall_seconds"] for r in rows),"cpu_seconds":sum(r["cpu_seconds"] for r in rows),
            "hits":sum(r["hits"] for r in rows),"misses":sum(r["misses"] for r in rows),
            "result_digest":hashlib.sha256(json.dumps([r["result_digest"] for r in rows],separators=(",",":")).encode()).hexdigest()}

def main():
    repo=os.environ["GITHUB_REPOSITORY"].lower()
    sha=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    nodes={}
    for i,path in enumerate(sorted(Path("eggithub").glob("*.py"))):
        raw=path.read_text()
        # Real source chunks, each independently verified against original text bytes.
        for j in range(0,len(raw),8000):
            piece=raw[j:j+8000]
            key=f"source_{i}_{j}"
            nodes[key]={"kind":"verify_sha256","payload":{"text":piece,"expected":hashlib.sha256(piece.encode()).hexdigest()},"deps":[],"priority":1}
    # Partition by the real serialized graph budget, not by truncating source bytes.
    from eggithub.cache import canonical
    parts=[];current={}
    def complete(part):
        return {**part,"manifest":{"kind":"aggregate","payload":{},"deps":list(part),"priority":0}}
    for name,node in nodes.items():
        trial={**current,name:node}
        if current and (len(trial)>31 or len(canonical(complete(trial)))>131072):
            parts.append(complete(current));current={}
        current[name]=node
    if current:parts.append(complete(current))
    assert all(len(canonical(p))<=131072 and len(p)<=32 for p in parts)
    count=sum(map(len,parts))
    assert count<=256,"cache capacity exceeded; qualify a separate larger policy"
    samples=[]
    for i in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"scheduler.db"
            s=Scheduler(Ledger(path))
            cold=measure_parts(s,repo,sha,"cold",parts)
            s=Scheduler(Ledger(path))
            warm=measure_parts(s,repo,sha,"warm",parts)
            assert warm["hits"]==count and cold["misses"]==count
            assert cold["result_digest"]==warm["result_digest"]
            samples.extend([{"iteration":i+1,"mode":"cold",**cold},{"iteration":i+1,"mode":"warm_after_reopen",**warm}])
    output={"source_commit":sha,"run_id":os.environ.get("GITHUB_RUN_ID"),"nodes":count,"source_chunks":len(nodes),"graphs":len(parts),
            "samples":samples,"scope":"real source hash verification; SQLite overhead included; not build/CI reuse"}
    Path("evidence").mkdir(exist_ok=True)
    Path("evidence/cache-experiment.json").write_text(json.dumps(output,indent=2)+"\n")
    with open("evidence/cache-experiment.csv","w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(samples[0]));w.writeheader();w.writerows(samples)
    print("CACHE_EXPERIMENT="+json.dumps(output,separators=(",",":")))

if __name__=="__main__":main()
