"""One-time encrypted read-only incremental compiler transport. No target writes."""
import base64,gzip,json,os,subprocess,tempfile
from pathlib import Path
from eggithub.code_index import packed,sha
from eggithub.index_delta import export_delta
from eggithub.index_transport import openssl
from eggithub.kotlin_psi import KotlinPSI
from tests.kotlin_original_qualification import compiler,digest

REPO='19wolfalone92/williams'
BASE='611cf543a125fa8b2de862630f814810ea78db13'
TARGET='8f6cf93fffabb78ea4903756d37a7fcc1f058688'
RECIPIENT='791234d7597c1df069eea21326e9823741b550d8569aebb99e5178692b645cd0'
BRANCH='qualification/index-refresh-20261129-093'

def main():
    assert os.environ['GITHUB_REPOSITORY']=='19wolfalone92/Execution-Guard-GitHub'
    assert os.environ['GITHUB_REF']=='refs/heads/'+BRANCH and os.environ['GITHUB_RUN_ATTEMPT']=='1'
    cert=Path('tests/psi-refresh-093-recipient.pem')
    fp=openssl('x509','-in',cert,'-noout','-fingerprint','-sha256').decode().split('=',1)[1].strip().replace(':','').lower()
    assert fp==RECIPIENT
    openssl('x509','-in',cert,'-noout','-checkend',0)
    out=Path('evidence');out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);repo=root/'repo';repo.mkdir()
        def git(*args):return subprocess.check_output(['git','-C',str(repo),'-c','core.hooksPath=/dev/null',*args],stderr=subprocess.DEVNULL,timeout=120)
        git('init','-q')
        for commit in (BASE,TARGET):git('fetch','--depth=1','--no-tags','--no-recurse-submodules','https://github.com/'+REPO+'.git',commit)
        delta=export_delta(repo,REPO,BASE,TARGET,multilingual=True)
        assert delta['target_tree']=='3b5030098b04b2874c0df59cc135450b70eea1ee'
        assert len(delta['changed_records'])==14 and not delta['deleted']
        toolroot=root/'compiler';toolroot.mkdir()
        _,_,classes,toolchain=compiler(toolroot,'2.3.21')
        home=toolroot/'2.3.21/kotlinc';adapter=KotlinPSI(home,'2.3.21',digest(home/'lib/kotlin-compiler.jar'),classes)
        rows=[]
        for item in delta['changed_records']:
            path,mode,kind,blob,size=item[:5]
            if not path.endswith(('.kt','.kts')):continue
            raw=git('cat-file','blob',blob);assert len(raw)==size
            ast=adapter.parse(REPO,TARGET,path,blob,raw);assert ast['parser_status']=='PSI_PRIMARY_OK',path
            rows.append({'repo':REPO,'commit':TARGET,'path':path,'blob':blob,'raw_base64':base64.b64encode(raw).decode(),'ast':ast})
        assert len(rows)==9
        env={**os.environ,'EG_TEST_KOTLIN_HOME':str(home),'EG_TEST_KOTLIN_VERSION':'2.3.21'}
        subprocess.run([__import__('sys').executable,'-m','unittest','-v','tests.test_psi_migration'],env=env,check=True,timeout=180)
        payload={'schema':1,'run_id':os.environ['GITHUB_RUN_ID'],'source_commit':os.environ['GITHUB_SHA'],'core_commit':'d663e273fa4e56f7aec3ada9801eab1478d19d14','psi':rows,'delta':delta}
        raw=packed(payload).encode();assert len(raw)<32*1024*1024
        plain=root/'transport.gz';plain.write_bytes(gzip.compress(raw,compresslevel=6));sealed=out/'psi-refresh-093.cms'
        openssl('cms','-encrypt','-binary','-aes-256-gcm','-outform','DER','-in',plain,'-out',sealed,'-recip',cert,'-keyopt','rsa_padding_mode:oaep','-keyopt','rsa_oaep_md:sha256')
        report={'schema':1,'run_id':payload['run_id'],'source_commit':payload['source_commit'],'core_commit':payload['core_commit'],'recipient_sha256':fp,'plaintext_sha256':sha(raw),'ciphertext_sha256':sha(sealed.read_bytes()),'ciphertext_bytes':sealed.stat().st_size,'repo':REPO,'base':BASE,'target':TARGET,'tree':delta['target_tree'],'changed_files':len(delta['changed_records']),'source_bytes_read':delta['source_bytes_read'],'psi_files':len(rows),'psi_symbols':sum(len(r['ast']['symbols']) for r in rows),'compiler_fingerprint':adapter.fingerprint,'toolchain':toolchain,'scope':'real read-only Git + official compiler PSI; encrypted transport, not signed attestation'}
        (out/'psi-refresh-093-manifest.json').write_text(json.dumps(report,indent=2)+'\n')
        print('PSI_REFRESH_093='+json.dumps(report,separators=(',',':')))

if __name__=='__main__':main()
