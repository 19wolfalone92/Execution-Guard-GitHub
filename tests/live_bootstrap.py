"""One-shot owner-authorized live API qualification. Only fixed bootstrap on main."""
import json,os,time,urllib.request,urllib.error,urllib.parse
from pathlib import Path
REPO="19wolfalone92/Execution-Guard-GitHub"
REPO_ID=1475561872
SHA="f614e6b5db5919e0bb8b14c5d4869e0efb217ea1"
WORKFLOW="eg-bootstrap.yml"
TASKS={"success":"c6c1cc98-50af-46cf-a989-4837527846a1","fail_first_attempt":"c6c1cc98-50af-46cf-a989-4837527846a2","cancellable":"c6c1cc98-50af-46cf-a989-4837527846a3"}
OUT=Path("live-bootstrap-evidence")
OUT.mkdir(exist_ok=True)
report={"repo":REPO,"repository_id":REPO_ID,"main_sha":SHA,"controller_run_id":os.environ.get("GITHUB_RUN_ID"),"operations":[]}
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw):return None
def save():
    (OUT/"report.json").write_text(json.dumps(report,indent=2)+"\n")
def api(method,path,body=None):
    req=urllib.request.Request("https://api.github.com/repos/"+REPO+path,method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization":"Bearer "+os.environ["GH_TOKEN"],"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28","Content-Type":"application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=12) as res:
            data=res.read(4194305)
            if len(data)>4194304:raise RuntimeError("response limit")
            return res.status,json.loads(data) if data else {}
    except urllib.error.HTTPError as e:
        report["operations"].append({"method":method,"path":path,"http_status":e.code})
        save()
        raise RuntimeError("GitHub HTTP "+str(e.code)) from None
def record(op,**kw):
    report["operations"].append({"operation":op,**kw});save()
def verify(run,task):
    assert run["head_sha"]==SHA and run["head_branch"]=="main" and run["event"]=="workflow_dispatch"
    assert run["workflow_id"]==report["workflow_id"] and run["head_repository"]["id"]==REPO_ID
    assert run["display_title"]=="eg:"+task
    return run
def find(task):
    _,r=api("GET","/actions/workflows/"+WORKFLOW+"/runs?branch=main&event=workflow_dispatch&per_page=100")
    assert r["total_count"]<=100,"bounded search incomplete"
    matches=[x for x in r["workflow_runs"] if x.get("display_title")=="eg:"+task]
    assert len(matches)<=1,"duplicate correlation"
    return verify(matches[0],task) if matches else None
def wait(task,predicate,seconds=100):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        r=find(task)
        if r and predicate(r):return r
        time.sleep(3)
    raise RuntimeError("bounded reconciliation timeout; no replay")
def send(mode):
    task=TASKS[mode]
    assert find(task) is None,"existing task: do not replay"
    record("send_fenced",task_id=task,idempotency_key=task,mode=mode)
    status,_=api("POST","/actions/workflows/"+WORKFLOW+"/dispatches",{"ref":"main","inputs":{"eg_task_id":task,"eg_expected_sha":SHA,"mode":mode}})
    assert status in (200,204)
    record("dispatch_accepted",task_id=task,http_status=status)
def observed(mode,run):
    rid=run["id"];attempt=run["run_attempt"]
    _,jobs=api("GET",f"/actions/runs/{rid}/attempts/{attempt}/jobs?per_page=50")
    assert jobs["total_count"]==1 and len(jobs["jobs"])==1
    j=jobs["jobs"][0]
    record("observed",mode=mode,task_id=TASKS[mode],run_id=rid,run_attempt=attempt,job_id=j["id"],status=run["status"],conclusion=run["conclusion"],job_conclusion=j["conclusion"],sha=run["head_sha"])
    if run["conclusion"]=="success":
        _,a=api("GET",f"/actions/runs/{rid}/artifacts?per_page=50")
        expected="eg-bootstrap-"+TASKS[mode]+"-"+str(attempt)
        arr=[x for x in a["artifacts"] if x["name"]==expected and not x["expired"]]
        assert len(arr)==1
        record("artifact_metadata",run_id=rid,artifact_id=arr[0]["id"],digest=arr[0].get("digest"),name=expected)
def main():
    assert os.environ["GITHUB_REPOSITORY"]==REPO and os.environ["GITHUB_REPOSITORY_ID"]==str(REPO_ID)
    assert os.environ["GITHUB_RUN_ATTEMPT"]=="1"
    _,ref=api("GET","/git/ref/heads/main");assert ref["object"]["sha"]==SHA
    _,wf=api("GET","/actions/workflows/"+WORKFLOW);assert wf["path"]==".github/workflows/"+WORKFLOW and wf["state"]=="active"
    report["workflow_id"]=wf["id"];save()
    # Sequential sends are bounded; uncertain writes are never retried.
    for mode in TASKS:send(mode)
    c=wait(TASKS["cancellable"],lambda r:r["status"] in ("queued","in_progress","waiting","pending","requested"))
    status,_=api("POST",f"/actions/runs/{c['id']}/cancel")
    assert status==202
    record("cancel_accepted",run_id=c["id"],run_attempt=c["run_attempt"],http_status=status)
    c=wait(TASKS["cancellable"],lambda r:r["status"]=="completed")
    assert c["conclusion"]=="cancelled";observed("cancellable",c)
    s=wait(TASKS["success"],lambda r:r["status"]=="completed")
    assert s["conclusion"]=="success";observed("success",s)
    f=wait(TASKS["fail_first_attempt"],lambda r:r["status"]=="completed")
    assert f["conclusion"]=="failure" and f["run_attempt"]==1;observed("fail_first_attempt",f)
    status,_=api("POST",f"/actions/runs/{f['id']}/rerun-failed-jobs")
    assert status==201
    record("rerun_accepted",run_id=f["id"],prior_attempt=1,http_status=status)
    f2=wait(TASKS["fail_first_attempt"],lambda r:r["status"]=="completed" and r["run_attempt"]==2)
    assert f2["id"]==f["id"] and f2["conclusion"]=="success";observed("fail_first_attempt",f2)
    assert all(find(task) is not None for task in TASKS.values())
    record("correlation_unique",tasks=len(TASKS))
    report["status"]="PASS";save()
if __name__=="__main__":
    try:main()
    except Exception as e:
        report["status"]="FAIL";report["failure"]=type(e).__name__+": "+str(e)[:256];save();raise
