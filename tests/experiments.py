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
    assert len(nodes)<=31
    nodes["manifest"]={"kind":"aggregate","payload":{},"deps":list(nodes),"priority":0}
    samples=[]
    for i in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"scheduler.db"
            s=Scheduler(Ledger(path))
            cold=measure(s,repo,sha,"cold",nodes)
            s=Scheduler(Ledger(path))
            warm=measure(s,repo,sha,"warm",nodes)
            assert warm["hits"]==len(nodes) and cold["misses"]==len(nodes)
            assert cold["result_digest"]==warm["result_digest"]
            samples.extend([{"iteration":i+1,"mode":"cold",**cold},{"iteration":i+1,"mode":"warm_after_reopen",**warm}])
    output={"source_commit":sha,"run_id":os.environ.get("GITHUB_RUN_ID"),"nodes":len(nodes),
            "samples":samples,"scope":"real source hash verification; SQLite overhead included; not build/CI reuse"}
    Path("evidence").mkdir(exist_ok=True)
    Path("evidence/cache-experiment.json").write_text(json.dumps(output,indent=2)+"\n")
    with open("evidence/cache-experiment.csv","w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(samples[0]));w.writeheader();w.writerows(samples)
    print("CACHE_EXPERIMENT="+json.dumps(output,separators=(",",":")))

if __name__=="__main__":main()
