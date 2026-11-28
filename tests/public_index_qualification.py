"""Read-only public repository qualification; does not execute target project code."""
import json,os,subprocess,tempfile
from pathlib import Path
from eggithub.code_index import CodeIndex
from eggithub.durable import Ledger
REPO="19wolfalone92/Execution-Guard"
SHA="a61f1061b91dbabce2bb3ccf66ba710589b21808"
def main():
    report={"repo":REPO,"expected_commit":SHA,"scope":"public source read only; no target execution; no private token"}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"repo";root.mkdir()
            env={**os.environ,"GIT_TERMINAL_PROMPT":"0","GIT_CONFIG_GLOBAL":"/dev/null","GIT_CONFIG_SYSTEM":"/dev/null","GIT_ASKPASS":"/bin/false"}
            def git(*args):
                return subprocess.run(["git","-C",str(root),*args],env=env,capture_output=True,check=True,timeout=45).stdout.decode().strip()
            git("init","-q")
            git("fetch","--depth=1","--no-tags","https://github.com/"+REPO+".git",SHA)
            assert git("rev-parse","FETCH_HEAD")==SHA
            db=Path(tmp)/"state.db";ix=CodeIndex(Ledger(db),multilingual=True)
            cold=ix.build(REPO.lower(),root,SHA)
            warm=CodeIndex(Ledger(db),multilingual=True).build(REPO.lower(),root,SHA)
            assert warm["reused"]==cold["parsed"] and warm["parsed"]==0 and cold["parsed"]>0
            snapshot=ix.load(REPO.lower(),SHA)
            report.update({"status":"PASS","cold":cold,"warm":warm,"db_bytes":db.stat().st_size,
              "syntax_languages":sorted({x["ast"].get("language","python") for x in snapshot.values() if "ast" in x}),
              "symbols":sum(len(x.get("ast",{}).get("symbols",[])) for x in snapshot.values()),
              "parse_errors":sum(bool(x.get("ast",{}).get("error")) for x in snapshot.values())})
    except (subprocess.SubprocessError,OSError) as exc:
        report.update({"status":"BLOCKED","reason":"public Git fetch failed: "+type(exc).__name__})
    out=Path("evidence");out.mkdir(exist_ok=True)
    (out/"public-index-experiment.json").write_text(json.dumps(report,indent=2)+"\n")
    print("PUBLIC_INDEX="+json.dumps(report,separators=(",",":")))
if __name__=="__main__":main()
