"""Reproduce the 11 original Kotlin grammar rejections and inspect six large source files.
Uses exact public commits and verified Git blobs. No target code execution, no full index,
no publication of source or full symbol tables. Compiler PSI is syntax, not type checking.
"""
import hashlib,json,os,subprocess,tempfile,time,zipfile,shutil
from pathlib import Path
from eggithub.multilingual import parse
from eggithub.parse_diagnostics import locate
from eggithub.kotlin_psi import KotlinPSI
BASE="app/src/main/java/com/williamsbot/"
TEST="app/src/test/java/com/williamsbot/"
MOBILE="mobile/overlay/app/src/"
CASES={
"Williams":("72ed032516d48ce01f4d9515aa9d20787eb8dace","2.3.21",[
(BASE+"FuturesNativeStopReplacement.kt","7f375fbaab18fad0d9765f01e6ada8357ec63fbc"),
(BASE+"WilliamsCourseCorrection.kt","a0f2b8f29357127e869cbc64875f3424b094aa91"),
(BASE+"WilliamsSignalLifecycle.kt","0b82dc117afaf320c2590f15ff6085c7f377d7a2"),
(BASE+"WilliamsSignedStopJoinAudit.kt","ab239f25339760ec4b28d2e271a7bfa7f6273f0c"),
(TEST+"CockpitDiagnosticsTest.kt","dc29c59a2fef39b3f78483881d19aff8b1ba07cb"),
(BASE+"MainActivity.kt","8bd1f22cf947bcc82896395eaeb4e37860176905"),
(BASE+"NativeFuturesCampaignCoordinator.kt","02be980b9edbf27b8d8e7bb298131022122387c7"),
(BASE+"StandaloneRuntime.kt","90a376115ac4d76489ec92376b4fa2d36e35ebe3")]),
"Williams-AI":("35c6bde9b31d5cfde16d34e682031c35b6ba36f8","2.3.21",[
(BASE+"WilliamsSignalLifecycle.kt","68a82974c4c1ac7e5a6da4c4061e30d4a5f631aa"),
(TEST+"CockpitDiagnosticsTest.kt","e9d0fc18bf2d45500ecf8f9ac0cc9ed8cf027860"),
(MOBILE+"main/java/com/example/llama/BookPractice.kt","0d97d591d696bcd8f2896fcd09294f99966a190a"),
(MOBILE+"main/java/com/example/llama/StudyMemory.kt","095c59435ec0bebb1fcaeadbecaa7dcb5f0bc590"),
(MOBILE+"test/java/com/example/llama/NativeFuturesMetadataTest.kt","ed1f40ef0f3a577a242445f7a6f581e215c36154"),
(BASE+"MainActivity.kt","27d387993a6279e47b608ab4f618115bf9f154d2"),
(BASE+"NativeFuturesCampaignCoordinator.kt","c64392cf5e0211f39e1d81a11d221d8f89a9cc54"),
(BASE+"StandaloneRuntime.kt","932587398cc930317dd81235e9ee74d2dde43ef1")]),
"Execution-Bridge":("d2a7e3359750435b189cc1ec8387a79b47270135","2.0.21",[
("app/src/main/java/io/executionbridge/android/ArchiveVerifier.kt","73d479d238321339ecd20361c32443013a1d5271")])}
PIN={"2.3.21":"a8cfc1d62cd4d0de4d04f42575e40135bd620588c17d568a20eb9c7c259af14f"}
def digest(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()
def run(args,**kw):
    return subprocess.run(list(map(str,args)),check=True,capture_output=True,timeout=kw.pop("timeout",90),**kw).stdout
def compiler(root,version):
    dst=root/version;dst.mkdir()
    url="https://github.com/JetBrains/kotlin/releases/download/v"+version+"/kotlin-compiler-"+version+".zip"
    archive=dst/"compiler.zip"
    run(["curl","--fail","--location","--silent","--show-error","--proto","=https","--proto-redir","=https","--max-time","120",url,"-o",archive],timeout=130)
    h=digest(archive)
    expected=PIN.get(version)
    if expected is None:
        expected=run(["curl","--fail","--location","--silent","--show-error","--proto","=https","--proto-redir","=https","--max-time","30",url+".sha256"]).decode().strip()
    if h!=expected:raise RuntimeError("official compiler digest mismatch")
    with zipfile.ZipFile(archive) as z:
        if len(z.infolist())>2048 or sum(x.file_size for x in z.infolist())>300*1024*1024:raise RuntimeError("compiler archive budget")
        for x in z.infolist():
            if x.filename.startswith("/") or ".." in Path(x.filename).parts or "\\" in x.filename:raise RuntimeError("unsafe compiler archive")
        z.extractall(dst)
    home=dst/"kotlinc";bin=home/"bin"
    for p in bin.iterdir():p.chmod(0o700)
    cp=home/"lib/kotlin-compiler.jar"
    if not cp.is_file():raise RuntimeError("compiler API jar absent")
    with zipfile.ZipFile(cp) as z:
        shaded="org/jetbrains/kotlin/com/intellij/openapi/util/Disposer.class" in z.namelist()
    src=dst/"EGKotlinProbe.kt"
    source=Path("tests/EGKotlinProbe.kt").read_text()
    if shaded:source=source.replace("import com.intellij.","import org.jetbrains.kotlin.com.intellij.")
    src.write_text(source)
    probe=subprocess.run([str(bin/"kotlinc"),"-J-Xmx512m","-cp",str(cp),str(src),"-d",str(dst/"probe.jar")],capture_output=True,timeout=90)
    diagnostic=probe.stderr.decode("utf-8","replace")[:4000].replace(str(dst),"<compiler>")
    print("KOTLIN_HELPER_ORIGINAL="+json.dumps({"version":version,"exit":probe.returncode,"stderr":diagnostic}),flush=True)
    # Java uses the same official PSI APIs, avoids Kotlin compile-time restrictions.
    java_src=dst/"EGKotlinProbe.java"
    java_text=Path("tests/EGKotlinProbe.java").read_text()
    if shaded:java_text=java_text.replace("import com.intellij.","import org.jetbrains.kotlin.com.intellij.")
    java_src.write_text(java_text)
    classes=dst/"classes";classes.mkdir()
    allcp=str(home/"lib")+"/*"
    compiled=subprocess.run(["javac","-proc:none","-cp",allcp,"-d",str(classes),str(java_src)],capture_output=True,timeout=90)
    if compiled.returncode:
        print("JAVA_HELPER_ERROR="+compiled.stderr.decode("utf-8","replace")[:4000].replace(str(dst),"<compiler>"),flush=True)
        raise RuntimeError("Java PSI helper compilation failed")
    # Compile the production adapter against this exact verified compiler distribution.
    psi_text=Path("eggithub/psi/EGPsiIndex.java").read_text()
    if shaded:psi_text=psi_text.replace("import com.intellij.","import org.jetbrains.kotlin.com.intellij.")
    psi_src=dst/"EGPsiIndex.java";psi_src.write_text(psi_text)
    run(["javac","-proc:none","-cp",allcp,"-d",classes,psi_src])
    return ("java",allcp,classes,{"version":version,"sha256":h,"digest_source":"pinned release asset metadata" if version in PIN else "official release checksum asset","shaded":shaded,"original_helper_exit":probe.returncode,"original_helper_diagnostic":diagnostic,"helper":"Java PSI"})
def main(export=None):
    out=[];toolchains={};started=time.perf_counter()
    with tempfile.TemporaryDirectory() as t:
        root=Path(t)
        for repo,(commit,version,files) in CASES.items():
            if version not in toolchains:toolchains[version]=compiler(root,version)
            kotlin,cp,helper,info=toolchains[version]
            home=root/version/"kotlinc"
            adapter=KotlinPSI(home,version,digest(home/"lib/kotlin-compiler.jar"),helper)
            mirror=root/repo;mirror.mkdir();srcdir=mirror/"sources";srcdir.mkdir()
            env={"PATH":os.environ["PATH"],"HOME":t,"GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0","GIT_ASKPASS":"/bin/false","GIT_LFS_SKIP_SMUDGE":"1"}
            def git(*args):return run(["git","-C",mirror,"-c","core.hooksPath=/dev/null",*args],env=env)
            git("init","-q");git("fetch","--depth=1","--no-tags","--no-recurse-submodules","https://github.com/19wolfalone92/"+repo+".git",commit)
            assert git("rev-parse","FETCH_HEAD").decode().strip()==commit
            for i,(path,blob) in enumerate(files):
                assert git("rev-parse",commit+":"+path).decode().strip()==blob
                size=int(git("cat-file","-s",blob))
                assert 0<size<=2*1024*1024
                raw=git("cat-file","blob",blob)
                assert len(raw)==size and hashlib.sha1(("blob "+str(size)+"\0").encode()+raw).hexdigest()==blob
                raw.decode("utf-8","strict")
                target=srcdir/(str(i)+"-"+Path(path).name);target.write_bytes(raw)
                begin=time.perf_counter()
                result=run([kotlin,"-Xmx512m","-cp",str(cp)+os.pathsep+str(helper),"EGKotlinProbe",target],timeout=90).decode()
                lines=result.splitlines();header=next(x.split("\t") for x in lines if x.startswith("FILE\t"))
                errors=int(header[2]);defs=int(header[3]);ranges=[]
                for l in lines:
                    if l.startswith("DEF\t"):
                        _,name,a,b=l.split("\t");a,b=int(a),int(b)
                        assert 1<=a<=b<=raw.count(b"\n")+1
                        ranges.append((name,a,b))
                integrated=adapter.parse("19wolfalone92/"+repo,commit,path,blob,raw)
                assert integrated["parser_status"]=="PSI_PRIMARY_OK" and integrated["semantic_status"]=="SEMANTIC_BINDING_UNRESOLVED"
                assert len({s["symbol_id"] for s in integrated["symbols"]})==len(integrated["symbols"])
                assert all(0<=s["start_byte"]<s["end_byte"]<=len(raw) for s in integrated["symbols"])
                # Match legacy named classes/functions on the same line range, not simply counts.
                actual={(s["name"],s["start"],s["end"]) for s in integrated["symbols"]}
                missing=set(ranges)-actual
                assert not missing, (repo,path,len(missing))
                if export is not None:
                    import base64
                    export.append({"repo":("19wolfalone92/"+repo).lower(),"commit":commit,"path":path,"blob":blob,"raw_base64":base64.b64encode(raw).decode(),"ast":integrated})
                big=size>128*1024
                observed=None;locations=[]
                if not big:
                    observed=parse(path,raw).get("error")
                    locations=locate(path,raw,observed).get("locations",[]) if observed else []
                classification="LARGE_PSI_SYNTAX" if big and errors==0 else "TREE_SITTER_GRAMMAR_REJECTION_CONFIRMED" if not big and observed and errors==0 else "COMPILER_PSI_SYNTAX_REJECTION" if errors else "NOT_REPRODUCED"
                # Return counts and only source locations of public top-level filename declaration if present.
                # Full AST and private per-file symbol tables never uploaded.
                matches=[{"name":n,"start":a,"end":b} for n,a,b in ranges if n==Path(path).stem][:3]
                out.append({"repo":repo,"commit":commit,"path":path,"blob":blob,"bytes":size,"compiler":version,"toolchain":info,
                    "category":"large" if big else "original_error","tree_sitter_error":observed,"tree_sitter_locations":locations,
                    "psi_errors":errors,"psi_error_locations":[l.split("\t")[1:] for l in lines if l.startswith("ERROR\t")],
                    "psi_definition_count":defs,"bounded_ranges_verified":len(ranges),"selected_ranges":matches,
                    "integrated_symbol_count":len(integrated["symbols"]),"integrated_parser":adapter.fingerprint,
                    "integrated_legacy_ranges_missing":len(missing),"integrated_semantic_status":integrated["semantic_status"],"classification":classification,
                    "wall_seconds":time.perf_counter()-begin,"scope":"compiler PSI syntax only; no symbol binding, no change to original index parser identity"})
        assert len(out)==17
        if export is not None:
            import sys
            for version in toolchains:
                env={**os.environ,"EG_TEST_KOTLIN_HOME":str(root/version/"kotlinc"),"EG_TEST_KOTLIN_VERSION":version}
                result=subprocess.run([sys.executable,"-m","unittest","tests.test_psi_migration","-v"],env=env,capture_output=True,timeout=120)
                print("PSI_FIXTURE_TESTS="+version+"\n"+result.stdout.decode("utf-8","replace")+result.stderr.decode("utf-8","replace"),flush=True)
                result.check_returncode()
    Path("evidence/kotlin-original-qualification.json").write_text(json.dumps({"files":out,"wall_seconds":time.perf_counter()-started},indent=2)+"\n")
    print("KOTLIN_PSI="+json.dumps([{"repo":r["repo"],"path":r["path"],"category":r["category"],"psi_errors":r["psi_errors"],"definitions":r["psi_definition_count"],"classification":r["classification"]} for r in out],separators=(",",":")))
if __name__=="__main__":main()
