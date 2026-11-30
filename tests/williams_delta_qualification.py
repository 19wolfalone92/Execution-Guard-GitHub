"""One-time owner-encrypted delta for an exact public Williams commit.
Only Git object reads and pinned compiler PSI; no target code execution."""
import base64,gzip,hashlib,json,os,subprocess,tempfile,time,sys
from pathlib import Path
from eggithub.code_index import packed,sha
from eggithub.index_delta import export_delta,trees
from eggithub.index_transport import openssl
from eggithub.kotlin_psi import KotlinPSI
from tests.kotlin_original_qualification import compiler,digest
REPO='19wolfalone92/williams'
BASE='79a4ab62974344d44baa39e9b4d5f6db07b0dc7d'
TARGET='0531832eafd5c8ba17c32eb2ef72ffc77c9c9a66'
BASE_TREE='123e21a7231d5dca9e3a87850467f56c0b4d758f'
TARGET_TREE='d8c33a1530efebcd8c0611a3a6851dbcdd35cf1c'
OLD_FP='kotlin-psi-1:2.3.21:e4348091143f7077be6816f75992216bc94c065649441f9f7f6af0eed0a9b3a7:cba91e1f258a0450ddb9d8c3c1398551f66d6ad045774ee1e22a4e84da6a9ca6'
RECIPIENT='28958a99d732b8ed23f980c308c2b359a004c0b4f1ef3df2c7036d556b18ed72'
MAIN='app/src/main/java/com/williamsbot/'
TEST='app/src/test/java/com/williamsbot/'
PRIOR=["app/build.gradle.kts","app/src/androidTest/java/com/williamsbot/HistoryStoreInstrumentation.kt","app/src/androidTest/java/com/williamsbot/OutboxCrashQualification.kt","app/src/main/java/com/williamsbot/FuturesNativeStopReplacement.kt","app/src/main/java/com/williamsbot/FuturesProtectionSupervisor.kt","app/src/main/java/com/williamsbot/MainActivity.kt","app/src/main/java/com/williamsbot/NativeFuturesCampaignCoordinator.kt","app/src/main/java/com/williamsbot/StandaloneRuntime.kt","app/src/main/java/com/williamsbot/WilliamsBookH1EntryPolicy.kt","app/src/main/java/com/williamsbot/WilliamsCourseCorrection.kt","app/src/main/java/com/williamsbot/WilliamsFractalReanchor.kt","app/src/main/java/com/williamsbot/WilliamsMtfEntryPolicy.kt","app/src/main/java/com/williamsbot/WilliamsScannerH1Readiness.kt","app/src/main/java/com/williamsbot/WilliamsScenarioLifecycle.kt","app/src/main/java/com/williamsbot/WilliamsSignalLifecycle.kt","app/src/main/java/com/williamsbot/WilliamsSignedStopJoinAudit.kt","app/src/test/java/com/williamsbot/CockpitDiagnosticsTest.kt","app/src/test/java/com/williamsbot/FuturesProtectionSupervisorTest.kt","app/src/test/java/com/williamsbot/NativeFuturesCoordinatorLifecycleTest.kt","app/src/test/java/com/williamsbot/ProtectionOwnershipTest.kt","app/src/test/java/com/williamsbot/ScannerH1ReadinessR55Test.kt","app/src/test/java/com/williamsbot/WilliamsFractalReanchorTest.kt","app/src/test/java/com/williamsbot/WilliamsScenarioLifecycleTest.kt","app/src/testShared/java/com/williamsbot/CoordinatorTestExchange.kt"]
def main():
    start=time.monotonic()
    assert os.environ.get('GITHUB_REPOSITORY_ID')=='1475561872'
    assert os.environ.get('GITHUB_REF')=='refs/heads/qualification/williams-delta-20261130'
    assert sys.version_info[:3]==(3,14,4)
    cert=Path('tests/williams-delta-recipient.pem')
    assert openssl('x509','-in',cert,'-noout','-fingerprint','-sha256').decode().split('=',1)[1].strip().replace(':','').lower()==RECIPIENT
    openssl('x509','-in',cert,'-noout','-checkend',0)
    out=Path('delta-evidence');out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/'repo';root.mkdir()
        env={'PATH':os.environ['PATH'],'HOME':tmp,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_ASKPASS':'/bin/false','GIT_LFS_SKIP_SMUDGE':'1'}
        def git(*args):
            return subprocess.check_output(['git','-C',str(root),'-c','core.hooksPath=/dev/null',*args],env=env,stderr=subprocess.DEVNULL,timeout=120)
        git('init','-q')
        git('fetch','--depth=16','--no-tags','--no-recurse-submodules','https://github.com/'+REPO+'.git',TARGET)
        git('merge-base','--is-ancestor',BASE,TARGET)
        delta=export_delta(root,REPO,BASE,TARGET,multilingual=True)
        assert delta['base_tree']==BASE_TREE and delta['target_tree']==TARGET_TREE
        assert len(delta['changed_records'])==12
        toolroot=Path(tmp)/'compiler';toolroot.mkdir()
        _,_,classes,_=compiler(toolroot,'2.3.21')
        home=toolroot/'2.3.21'/'kotlinc'
        adapter=KotlinPSI(home,'2.3.21',digest(home/'lib/kotlin-compiler.jar'),classes)
        assert adapter.fingerprint.rsplit(':',1)[0]==OLD_FP.rsplit(':',1)[0]
        def parse_rows(commit,rows):
            result=[]
            for path,mode,kind,blob,size in rows:
                assert mode in ('100644','100755') and kind=='blob'
                raw=git('cat-file','blob',blob)
                assert len(raw)==size and hashlib.sha1(f'blob {size}\0'.encode()+raw).hexdigest()==blob
                ast=adapter.parse(REPO,commit,path,blob,raw)
                assert ast['parser_status']=='PSI_PRIMARY_OK',path
                result.append({'repo':REPO,'commit':commit,'path':path,'blob':blob,'raw_base64':base64.b64encode(raw).decode(),'ast':ast})
            return result
        base_rows=[]
        if adapter.fingerprint!=OLD_FP:
            selected=[r for r in trees(root,BASE) if r[0] in PRIOR]
            assert len(PRIOR)==len(selected)==24
            base_rows=parse_rows(BASE,selected)
        changed=[r[:5] for r in delta['changed_records'] if r[0].endswith(('.kt','.kts'))]
        assert len(changed)==7
        target_rows=parse_rows(TARGET,changed)
        payload={'schema':1,'run_id':os.environ['GITHUB_RUN_ID'],'source_commit':os.environ['GITHUB_SHA'],'repository_id':1403050130,'delta':delta,'base_psi':base_rows,'target_psi':target_rows,'compiler_fingerprint':adapter.fingerprint,'python':sys.version}
        raw=packed(payload).encode();assert len(raw)<32*1024*1024
        plain=Path(tmp)/'payload.gz';plain.write_bytes(gzip.compress(raw,compresslevel=6))
        sealed=out/'williams-delta.cms'
        openssl('cms','-encrypt','-binary','-aes-256-gcm','-outform','DER','-in',plain,'-out',sealed,'-recip',cert,'-keyopt','rsa_padding_mode:oaep','-keyopt','rsa_oaep_md:sha256')
        report={'schema':1,'run_id':payload['run_id'],'source_commit':payload['source_commit'],'repository_id':1403050130,'base':BASE,'target':TARGET,'target_tree':TARGET_TREE,'recipient_sha256':RECIPIENT,'plaintext_sha256':sha(raw),'ciphertext_sha256':sha(sealed.read_bytes()),'ciphertext_bytes':sealed.stat().st_size,'base_psi_count':len(base_rows),'target_psi_count':len(target_rows),'delta_changed':len(delta['changed_records']),'compiler_fingerprint':adapter.fingerprint,'python':sys.version,'seconds':time.monotonic()-start,'scope':'owner-encrypted parser transport; not deployment'}
        (out/'williams-delta-manifest.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,separators=(',',':')))
if __name__=='__main__':main()
