"""Live read-only REST/GraphQL + compact context measurement on real CI job logs."""
import csv
import json
import os
import subprocess
import time
from pathlib import Path
from eggithub.core import GitHub,GuardError
from eggithub.resources import ResourceMeter
from eggithub.batch import batch_read
from eggithub.graphql import repository_identity
from eggithub.logs import fetch_job_log
from eggithub.context import summarize

def main():
    repo=os.environ["GITHUB_REPOSITORY"]
    rid=int(os.environ["EG_COMPARE_RUN_ID"])
    current_run=int(os.environ["GITHUB_RUN_ID"])
    meter=ResourceMeter()
    api=GitHub(os.environ["EG_GITHUB_TOKEN"],{"repositories":{repo:{"workflows":{}}}},meter)
    assert api.run(repo,rid)["status"]=="completed", "comparison requires completed immutable run attempt"
    items=[{"kind":k,"run_id":rid} for k in ("run","jobs","artifacts")]
    comparisons=[]
    for i in range(3):
        before=meter.snapshot()
        start=time.perf_counter()
        separate=[api.run(repo,rid),api.jobs(repo,rid,1,5),api.artifacts(repo,rid,1,5)]
        seq_time=time.perf_counter()-start
        seq_requests=meter.snapshot()["api_calls"]-before["api_calls"]
        before=meter.snapshot()
        start=time.perf_counter()
        batch=batch_read(api,repo,items)
        batch_time=time.perf_counter()-start
        batch_requests=meter.snapshot()["api_calls"]-before["api_calls"]
        assert all(x["status"]=="PASS" for x in batch["items"])
        assert [x["result"] for x in batch["items"]]==separate
        comparisons.append({"iteration":i+1,"separate_api_requests":seq_requests,"batch_api_requests":batch_requests,
            "separate_wall_seconds":seq_time,"batch_wall_seconds":batch_time,
            "conceptual_mcp_calls_separate":3,"conceptual_mcp_calls_batch":1})
    result={"batch":{"status":"PASS","samples":comparisons,
                     "note":"API calls measured; MCP call counts architectural, not observed in this test"}}
    try:
        identity=repository_identity(api,repo)
        result["graphql"]={"status":"PASS","identity":identity}
    except GuardError as exc:
        result["graphql"]={"status":"BLOCKED","reason":str(exc)}
    jobs=api.jobs(repo,rid,1,50)["items"]
    job=next(j for j in jobs if j["status"]=="completed" and j["name"].startswith("matrix-tests"))
    sha=api.run(repo,rid)["head_sha"]
    try:
        log=fetch_job_log(api,repo,rid,job["id"])
        context=[]
        for level in range(5):
            out=summarize(repo.lower(),sha,rid,job["id"],log,level)
            n=len(json.dumps(out,separators=(",",":"),ensure_ascii=False).encode())
            context.append({"level":level,"original_bytes":len(log.encode()),"output_bytes":n,
                            "approx_tokens":(n+3)//4,"original_approx_tokens":(len(log.encode())+3)//4})
        result["context"]={"status":"PASS","job_id":job["id"],"log_sha256":out["source"]["log_sha256"],
                           "warnings":out["warnings"],"unknown_errors":out["unknown_errors"],"levels":context,
                           "note":"log source is live GitHub; original bytes not persisted; estimates bytes/4"}
    except GuardError as exc:
        result["context"]={"status":"BLOCKED","reason":str(exc)}
    result["meter"]=meter.snapshot()
    result["meter_note"]="raw log redirect HTTP requests not included in JSON transport meter"
    result["commit"]=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    result["run_id"]=current_run
    result["compared_run_id"]=rid
    Path("evidence").mkdir(exist_ok=True)
    Path("evidence/live-experiments.json").write_text(json.dumps(result,indent=2)+"\n")
    with open("evidence/batch-experiment.csv","w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(comparisons[0]))
        writer.writeheader();writer.writerows(comparisons)
    if result["context"]["status"]=="PASS":
        with open("evidence/context-experiment.csv","w",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(context[0]))
            writer.writeheader();writer.writerows(context)
    print("LIVE_EXPERIMENTS="+json.dumps(result,separators=(",",":")))

if __name__=="__main__":main()
