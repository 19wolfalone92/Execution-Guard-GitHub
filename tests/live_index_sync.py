"""Actual read-only public GitHub source and API sync, no remote write or real daemon."""
import json,os,subprocess,tempfile,time
from pathlib import Path
from eggithub.core import GitHub
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.index_sync import Synchronizer,PublicSource
from eggithub.governor import Governor
def main():
    repo=os.environ["GITHUB_REPOSITORY"].lower()
    branch=os.environ.get("GITHUB_HEAD_REF") or os.environ.get("GITHUB_REF_NAME")
    if repo!="19wolfalone92/execution-guard-github" or branch not in {"feature/control-plane-v0.1.0","qualification/freshness-safety-20261129"}:
        raise RuntimeError("live sync qualification requires an explicitly allowed own-repository branch")
    expected=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    api=GitHub(os.environ["EG_GITHUB_TOKEN"],{"repositories":{repo:{"workflows":{}}}})
    with tempfile.TemporaryDirectory() as t:
        root=Path(t);now=time.time()
        def open_sync():
            l=Ledger(root/"db");ix=SegmentedIndex(l,multilingual=True)
            g=Governor(l,clock=lambda:now)
            return Synchronizer(l,ix,PublicSource(api,root/"mirrors"),g,clock=lambda:now)
        sync=open_sync();sync.configure(repo,1475561872,branch,now+3600)
        first=sync.tick(repo,branch)
        assert first["state"]=="READY" and first["head"]==expected,{"state":first.get("state"),"observed":first.get("head"),"expected":expected,"branch":branch,"error":first.get("error")}
        now+=301 # simulated passage of poll interval; API and Git fetch are real
        sync=open_sync();second=sync.tick(repo,branch)
        assert second["work"]=="UNCHANGED" and second["head"]==expected
        assert second["source_bytes_read"]==0 and second["parsed"]==0
        out={"first":first,"second":second,"api_calls":api.request_count,"scope":"real public read-only Git and REST; simulated clock advance; same runner persistent SQLite; no deployed scheduler"}
        Path("evidence/live-index-sync.json").write_text(json.dumps(out,indent=2)+"\n")
        print("LIVE_INDEX_SYNC="+json.dumps(out,separators=(",",":")))
if __name__=="__main__":main()
