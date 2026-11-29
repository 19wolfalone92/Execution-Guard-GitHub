"""Actual API accepted POST followed by deliberate process crash; recovery never writes."""
import json,os,subprocess,sys,time,uuid
from pathlib import Path
from unittest.mock import patch
from eggithub.core import GitHub,http_transport,GuardError
from eggithub.durable import Ledger,DurableDispatch
from eggithub.reconcile_worker import ReconcileWorker
REPO="19wolfalone92/Execution-Guard-GitHub"
SHA="f614e6b5db5919e0bb8b14c5d4869e0efb217ea1"
TASK="44d72321-345a-4db4-b269-9dbe01e05b01"
DB=Path("live-recovery-state.db")
OUT=Path("live-recovery-evidence")
def api(write,transport=http_transport):
    return GitHub(os.environ["GH_TOKEN"],{"repositories":{REPO:{"workflows":{"eg-bootstrap.yml":["main"]}}},"allow_mutations":write},transport)
def child():
    def crash(method,path,body,token):
        status,data=http_transport(method,path,body,token)
        if method=="POST":
            assert status==204 and path.endswith("/actions/workflows/eg-bootstrap.yml/dispatches")
            os._exit(77) # deliberate loss of accepted response before ledger acknowledgement
        return status,data
    a=api(True,crash)
    existing=a.call("GET",a.base(REPO)+"/actions/workflows/eg-bootstrap.yml/runs?branch=main&event=workflow_dispatch&per_page=100")
    assert existing["total_count"]<=100
    assert not any(x.get("display_title")=="eg:"+TASK for x in existing["workflow_runs"]),"already exists; no resend"
    with patch("eggithub.durable.uuid.uuid4",return_value=uuid.UUID(TASK)):
        DurableDispatch(a,Ledger(DB)).submit(REPO,"eg-bootstrap.yml","main",SHA,"live-recovery-v050")
    raise AssertionError("POST did not reach deliberate crash")
def recovery():
    def read_only(method,path,body,token):
        if method!="GET":raise GuardError("recovery attempted write")
        return http_transport(method,path,body,token)
    ledger=Ledger(DB);a=api(False,read_only);worker=ReconcileWorker(a,ledger,max_attempts=16)
    initial=ledger.get(REPO.lower(),TASK)
    assert initial["state"]=="DISPATCHING"
    end=time.monotonic()+150
    while time.monotonic()<end:
        worker.step(REPO,1)
        row=ledger.get(REPO.lower(),TASK)
        if row["state"] in {"SUCCEEDED","FAILED","BLOCKED","CANCELLED"}:break
        time.sleep(3)
    assert row["state"]=="SUCCEEDED",row
    arts=a.artifacts(REPO,row["run_id"],1,10)
    expected="eg-bootstrap-"+TASK+"-1"
    found=[x for x in arts["items"] if x["name"]==expected and not x["expired"]]
    assert len(found)==1
    result={"scope":"actual GitHub API, deliberately lost accepted POST response, fresh recovery process, persistent runner SQLite; no replay; not multi-host",
        "task_id":TASK,"repository_id":1475561872,"sha":SHA,"run_id":row["run_id"],"initial_state":initial["state"],
        "final_state":row["state"],"history":ledger.history(REPO.lower(),TASK),"queue":worker.status(REPO,TASK),"artifact":found[0],"controller_run_id":os.environ["GITHUB_RUN_ID"]}
    OUT.mkdir(exist_ok=True);(OUT/"recovery.json").write_text(json.dumps(result,indent=2)+"\n")
    print("LIVE_RECOVERY="+json.dumps(result,separators=(",",":")))
def main():
    assert os.environ["GITHUB_REPOSITORY"]==REPO and os.environ["GITHUB_REPOSITORY_ID"]=="1475561872" and os.environ["GITHUB_RUN_ATTEMPT"]=="1"
    assert not DB.exists()
    p=subprocess.run([sys.executable,"-m","tests.live_recovery","child"],timeout=30)
    assert p.returncode==77,p.returncode
    subprocess.run([sys.executable,"-m","tests.live_recovery","recover"],check=True,timeout=170)
if __name__=="__main__":
    if len(sys.argv)==2 and sys.argv[1]=="child":child()
    elif len(sys.argv)==2 and sys.argv[1]=="recover":recovery()
    else:main()
