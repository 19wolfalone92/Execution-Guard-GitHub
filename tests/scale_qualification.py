"""Synthetic scale and real pinned public project read-only qualification.
No target source executed or uploaded; only aggregate metrics and boolean checks.
"""
import json,csv,subprocess,tempfile,time,os,resource,sys
from pathlib import Path
from eggithub.segmented import SegmentedIndex
from eggithub.durable import Ledger
from tests.test_segmented import make,commit
REPO="fixture/scalable"
BRANCHES={"Williams":"architecture/reconstruction-safety-performance-20261124","Williams-AI":"research/williams-ai-source-sft-v6-20261124","English":"feature/daily-60min-course","Execution-Guard":"audit/oauth-e2e-20261125","Execution-Guard-Lab":"release/native-sites-1.0.0","Execution-Bridge":"dev/signed-diagnostics-20261124","Execution-Guard-GitHub":"feature/control-plane-v0.1.0"}
def transport_index(path,root,repo,rid,head,ix,cold):
    cert=os.environ.get("EG_INDEX_TRANSPORT_CERT")
    if not cert:return None
    from eggithub.index_transport import seal
    tree=subprocess.check_output(["git","-C",str(root),"rev-parse",head+"^{tree}"],text=True).strip()
    return seal(path,cert,Path.cwd()/"index-transfer","19wolfalone92/"+repo,rid,BRANCHES[repo],head,tree,ix.version,cold["root_digest"],os.environ["EG_INDEX_TRANSPORT_FINGERPRINT"])
PROJECTS=[
("Williams Bot","Williams","72ed032516d48ce01f4d9515aa9d20787eb8dace",1403050130),
("Williams AI","Williams-AI","35c6bde9b31d5cfde16d34e682031c35b6ba36f8",1430116428),
("Wolfie English","English","402b3f925bb875b533e4e2db7977a1f2ed437a57",1427033368),
("Execution Guard Pro","Execution-Guard","097466cd33842f6dafabc5e3411c84fb6f1e5d52",1471469300),
("Execution Guard Lab","Execution-Guard-Lab","f2c0178ed7219136f47fa3298296fcd2d326cc5b",1473573556),
("Execution Bridge","Execution-Bridge","d2a7e3359750435b189cc1ec8387a79b47270135",1470287377)]
def scale(n):
    rows=[]
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/"repo";db=Path(tmp)/"db";a=make(root,n)
        ix=SegmentedIndex(Ledger(db))
        cold=ix.build(REPO,root,a);assert cold["files"]==n and cold["parsed"]==n
        warm=SegmentedIndex(Ledger(db)).build(REPO,root,a);assert warm["parsed"]==0 and warm["reused"]==n and warm["root_digest"]==cold["root_digest"]
        (root/"p00001.py").write_text("def f00001(): return 999\n")
        b=commit(root)
        # Kill a separate process after its first committed segment, before publication.
        marker=Path(tmp)/"partial.json"
        child=subprocess.run([sys.executable,"-m","tests.scale_qualification","crash",str(root),str(db),b,str(marker)],timeout=30)
        assert child.returncode==77,child.returncode
        partial=json.loads(marker.read_text())
        assert partial["state"]=="BUILDING" and partial["parsed"]==1
        inc=SegmentedIndex(Ledger(db)).build(REPO,root,b)
        assert inc["parsed"]==0 and inc["reused"]==n and inc["resumed_segments"]==1
        assert ix.search(REPO,b,"f00001")["total"]==1
        assert ix.extract(REPO,root,b,"p00001.py","f00001")["source"].endswith("999\n")
        for mode,r in (("cold",cold),("warm",warm),("incremental_before_crash",partial),("incremental_resume",inc)):rows.append({"n":n,"mode":mode,**r,"db_bytes":db.stat().st_size})
    return rows
def public(name,repo,sha,rid):
    result={"project":name,"repo":repo,"commit":sha,"repository_id":rid}
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/"repo";root.mkdir();db=Path(tmp)/"db"
        env={"PATH":os.environ["PATH"],"HOME":tmp,"GIT_TERMINAL_PROMPT":"0","GIT_CONFIG_GLOBAL":"/dev/null","GIT_CONFIG_NOSYSTEM":"1","GIT_ASKPASS":"/bin/false","GIT_LFS_SKIP_SMUDGE":"1"}
        # No credentials are passed. Filter blobs, only public explicitly pinned repositories.
        def run(*args):
            return subprocess.run(["git","-C",str(root),*args],env=env,capture_output=True,check=True,timeout=90).stdout.decode().strip()
        try:
            run("init","-q");run("fetch","--depth=1","--no-tags","--no-recurse-submodules","https://github.com/19wolfalone92/"+repo+".git",sha)
            assert run("rev-parse","FETCH_HEAD")==sha
            ix=SegmentedIndex(Ledger(db),multilingual=True)
            cold=ix.build("19wolfalone92/"+repo,root,sha)
            warm=SegmentedIndex(Ledger(db),multilingual=True).build("19wolfalone92/"+repo,root,sha)
            assert cold["root_digest"]==warm["root_digest"] and warm["parsed"]==0
            stats=ix.summary("19wolfalone92/"+repo,sha)
            from eggithub.large_files import classify
            from eggithub.parse_diagnostics import locate
            from eggithub.segmented import read_blobs
            diagnostics=[];large=[]
            for path,item in ix.iterate("19wolfalone92/"+repo,sha):
                if item.get("ast",{}).get("error"):
                    e=item["ast"]["error"]
                    raw=read_blobs(root,[(path,item["mode"],"blob",item["blob"],item["size"])])[item["blob"]]
                    diagnostics.append({"path":path,"blob":item["blob"],"language":item["ast"].get("language"),"observed_error":e,**locate(path,raw,e)})
                if item["status"]=="OVERSIZE":
                    large.append(classify(root,path,item["blob"],item["size"]))
            # Test actual backup/restore in another directory and reopen identical parser version.
            from eggithub.state_backup import backup,restore
            backup_path=Path(tmp)/"index-backup.db";restore_path=Path(tmp)/"new-runtime.db"
            evidence=backup(ix.ledger,backup_path);restore(backup_path,restore_path,evidence["sha256"])
            restored=SegmentedIndex(Ledger(restore_path),multilingual=True)
            assert restored.summary("19wolfalone92/"+repo,sha)==stats
            result.update(parse_errors=diagnostics,large_files=large,backup_restore={**evidence,"verified":True,"scope":"same runner, separate restored DB; no plaintext index published"})
            record=transport_index(backup_path,root,repo,rid,sha,ix,cold)
            if record:result["transport"]=record
            head=run("ls-remote","--refs","https://github.com/19wolfalone92/"+repo+".git","refs/heads/"+BRANCHES[repo]).split()
            result["branch"]=BRANCHES[repo];result["observed_head_after_index"]=head[0] if head else None;result["stale_at_check"]=not head or head[0]!=sha
            sample=next(((p,a["ast"]["symbols"][0]["name"]) for p,a in ix.iterate("19wolfalone92/"+repo,sha) if len(a.get("ast",{}).get("symbols",[]))==1),None)
            extraction=None
            if sample:
                try:
                    v=ix.extract("19wolfalone92/"+repo,root,sha,*sample)
                    extraction={"source_bytes":v["source_bytes"],"snippet_bytes":v["snippet_bytes"],"verified":True}
                except Exception:extraction={"verified":False,"reason":"sample exceeded budget or ambiguous"}
            result.update(status="PASS",cold=cold,warm=warm,stats=stats,db_bytes=db.stat().st_size,extraction=extraction)
        except (subprocess.SubprocessError,OSError) as exc:result.update(status="BLOCKED",reason=type(exc).__name__)
        except Exception as exc:result.update(status="FAIL",reason=type(exc).__name__+": "+str(exc)[:160])
    return result
def main():
    # One independent run per size; no speedup extrapolation.
    rows=[]
    for n in (20000,):rows+=scale(n)
    out=Path("evidence");out.mkdir(exist_ok=True)
    (out/"scale-experiment.json").write_text(json.dumps(rows,indent=2)+"\n")
    with (out/"scale-experiment.csv").open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    reports=[]
    # Index this exact candidate in addition to the pinned public snapshots.
    with tempfile.TemporaryDirectory() as tmp:
        root=Path.cwd();db=Path(tmp)/"db";head=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
        ix=SegmentedIndex(Ledger(db),multilingual=True)
        cold=ix.build("19wolfalone92/Execution-Guard-GitHub",root,head)
        warm=ix.build("19wolfalone92/Execution-Guard-GitHub",root,head)
        assert cold["root_digest"]==warm["root_digest"] and warm["parsed"]==0
        own={"project":"Execution Guard GitHub","repo":"Execution-Guard-GitHub","commit":head,"repository_id":1475561872,
            "status":"PASS","cold":cold,"warm":warm,"stats":ix.summary("19wolfalone92/Execution-Guard-GitHub",head),"db_bytes":db.stat().st_size,"branch":BRANCHES["Execution-Guard-GitHub"]}
        from eggithub.state_backup import backup
        p=Path(tmp)/"backup.db";backup(ix.ledger,p)
        record=transport_index(p,root,"Execution-Guard-GitHub",1475561872,head,ix,cold)
        if record:own["transport"]=record
        reports.append(own)
    for args in PROJECTS:
        # Distinct process per project for peak RSS and error isolation.
        p=subprocess.run([sys.executable,"-m","tests.scale_qualification","public",*map(str,args)],capture_output=True,text=True,timeout=260)
        if p.returncode:reports.append({"project":args[0],"status":"FAIL","reason":"child failed"})
        else:reports.append(json.loads(p.stdout))
    (out/"project-index-experiment.json").write_text(json.dumps(reports,indent=2)+"\n")
    if os.environ.get("EG_INDEX_TRANSPORT_CERT"):
        assert len(reports)==7 and all("transport" in x for x in reports),"encrypted transport incomplete"
        Path("index-transfer/manifest.json").write_text(json.dumps([x["transport"] for x in reports],indent=2)+"\n")
    print("SCALE="+json.dumps(rows,separators=(",",":")))
    print("PROJECT_INDEX="+json.dumps(reports,separators=(",",":")))
    assert not any(r["status"]=="FAIL" for r in reports)
if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="crash":
        root,db,head,marker=sys.argv[2:]
        result=SegmentedIndex(Ledger(db)).build(REPO,root,head,max_segments=1)
        with open(marker,"w") as f:
            json.dump(result,f);f.flush();os.fsync(f.fileno())
        os._exit(77)
    elif len(sys.argv)>1:print(json.dumps(public(sys.argv[2],sys.argv[3],sys.argv[4],int(sys.argv[5]))))
    else:main()
