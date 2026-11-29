"""Mandatory separate parser qualification; missing dependency fails, never silently skips."""
import csv,json,subprocess,tempfile,time,resource
from pathlib import Path
from eggithub.code_index import CodeIndex
from eggithub.durable import Ledger
from eggithub.core import GuardError
REPO="fixture/multilingual"
FILES={
 "A.kt":"package demo\nimport other.Store\nclass Worker {\n    fun run(): Int { return 1 }\n}\n",
 "B.java":"package other;\nimport java.util.List;\npublic class Store { public int read() { return 1; } }\n",
 "C.ts":"import { add } from './D.js';\nexport interface Port { read(): number; }\nexport class Client { read(): number { return 1; } }\n",
 "D.js":"export function add(x,y) { return x+y; }\n",
 "E.py":"def test():\n    return 1\n",
 "AndroidManifest.xml":"<manifest xmlns:android='http://schemas.android.com/apk/res/android' package='demo'><uses-permission android:name='android.permission.INTERNET'/><application><service android:name='.Worker' android:exported='false'/></application></manifest>",
 "config.json":'{"name":"demo"}'
}
EXPECTED={"A.kt":"Worker","B.java":"Store","C.ts":"Client","D.js":"add","E.py":"test"}
def git(root,*args):
    return subprocess.check_output(["git","-C",str(root),*args],stderr=subprocess.DEVNULL,text=True).strip()
def commit(root):
    git(root,"add",".");git(root,"commit","-qm","fixture");return git(root,"rev-parse","HEAD")
def run():
    rows=[]
    for i in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"repo";root.mkdir();db=Path(tmp)/"db"
            git(root,"init","-q");git(root,"config","user.name","Fixture");git(root,"config","user.email","fixture@example.invalid")
            for path,body in FILES.items():(root/path).write_text(body)
            a=commit(root)
            ix=CodeIndex(Ledger(db),multilingual=True)
            cold=ix.build(REPO,root,a);assert cold["parsed"]==len(FILES)
            snap=ix.load(REPO,a)
            for path,name in EXPECTED.items():
                entry=snap[path]["ast"]
                assert entry["error"] is None,(path,entry)
                assert any(s["name"]==name for s in entry["symbols"]),(path,entry)
                r=ix.extract(REPO,root,a,path,name)
                assert name in r["source"]
            android=snap["AndroidManifest.xml"]["ast"]["android"]
            assert android["permissions"]==["android.permission.INTERNET"] and android["components"][0]["name"]==".Worker"
            warm=CodeIndex(Ledger(db),multilingual=True).build(REPO,root,a)
            assert warm["parsed"]==0 and warm["reused"]==len(FILES)
            (root/"B.java").write_text(FILES["B.java"].replace("return 1","return 2"))
            b=commit(root)
            inc=ix.build(REPO,root,b);assert inc["parsed"]==1 and inc["reused"]==len(FILES)-1
            assert ix.impact(REPO,a,b)["required_mode"]=="FULL"
            impact=ix.impact(REPO,a,b)
            assert impact["changed"]==["B.java"] and "A.kt" in impact["affected"],impact
            assert "AndroidManifest.xml" in impact["affected"],impact
            from eggithub.multilingual import candidate_edges
            edges=candidate_edges(snap)
            assert ("D.js","C.ts","relative_import_candidate") in edges,edges
            assert ("A.kt","AndroidManifest.xml","manifest_component_candidate") in edges,edges
            for mode,data in (("cold",cold),("warm",warm),("incremental",inc)):
                rows.append({"repeat":i+1,"mode":mode,**data,"db_bytes":db.stat().st_size})
            try:ix.load("other/project",a);raise AssertionError("isolation failure")
            except GuardError:pass
            from eggithub.multilingual import parse
            assert parse("AndroidManifest.xml",b"<!DOCTYPE x [<!ENTITY z 'x'>]><x/>")["error"]=="parse_failed"
            assert parse("broken.java",b"class {")["error"] is not None
    data={"scope":"five languages syntax only; Android manifest metadata; no compiler binding, no production project qualification","samples":rows,
          "files":len(FILES),"languages":["python","kotlin","java","typescript","javascript"],"symbols_verified":len(EXPECTED),"full_fallback":"PASS","candidate_dependency_edges":"PASS Java→Kotlin→manifest, JS→TS"}
    out=Path("evidence");out.mkdir(exist_ok=True)
    (out/"multilingual-experiment.json").write_text(json.dumps(data,indent=2)+"\n")
    with (out/"multilingual-experiment.csv").open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    print("MULTILINGUAL="+json.dumps(data,separators=(",",":")))
if __name__=="__main__":run()
