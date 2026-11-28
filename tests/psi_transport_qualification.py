"""One-time encrypted transport of exact compiler observations and changed Williams ASTs.
Public source only. No target code execution, credentials, or unencrypted index upload.
"""
import gzip, hashlib, json, os, subprocess, tempfile
from pathlib import Path
from eggithub.code_index import packed, sha
from eggithub.index_delta import export_delta
from eggithub.index_transport import openssl
from tests.kotlin_original_qualification import compiler,digest
from eggithub.kotlin_psi import KotlinPSI
import base64
REPO='19wolfalone92/williams'
BASE='2c166e75c2b7cf5a5e4071c7f58e4100a78b76b7'
TARGET='611cf543a125fa8b2de862630f814810ea78db13'
TARGET_TREE='7ee0bdacf3d3c1b48fd2aa86ab198e63e3f42640'
RECIPIENT='678daf260e332748481bfaad3107c619e8c0bc81e36902ca17b4931973a96e90'
def main():
    if os.environ.get('GITHUB_REPOSITORY','').lower()!='19wolfalone92/execution-guard-github':raise RuntimeError('qualification namespace')
    if os.environ.get('GITHUB_REF')!='refs/heads/qualification/index-refresh-20261128-092':raise RuntimeError('qualification branch')
    out=Path('evidence');out.mkdir(exist_ok=True)
    cert=Path('tests/psi-transport-recipient.pem');fp=openssl('x509','-in',cert,'-noout','-fingerprint','-sha256').decode().split('=',1)[1].strip().replace(':','').lower()
    if fp!=RECIPIENT:raise RuntimeError('recipient mismatch')
    openssl('x509','-in',cert,'-noout','-checkend',0)
    rows=[]
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/'repo';root.mkdir()
        env={'PATH':os.environ['PATH'],'HOME':tmp,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_ASKPASS':'/bin/false','GIT_LFS_SKIP_SMUDGE':'1'}
        def git(*args):return subprocess.check_output(['git','-C',str(root),'-c','core.hooksPath=/dev/null',*args],env=env,stderr=subprocess.DEVNULL,timeout=120).decode().strip()
        git('init','-q')
        for c in (BASE,TARGET):git('fetch','--depth=1','--no-tags','--no-recurse-submodules','https://github.com/'+REPO+'.git',c)
        delta=export_delta(root,REPO,BASE,TARGET,multilingual=True);assert delta['target_tree']==TARGET_TREE
        deltas={REPO:delta}
        toolroot=Path(tmp)/'compiler';toolroot.mkdir()
        _,_,classes,_=compiler(toolroot,'2.3.21')
        home=toolroot/'2.3.21'/'kotlinc';adapter=KotlinPSI(home,'2.3.21',digest(home/'lib/kotlin-compiler.jar'),classes)
        for r in delta['changed_records']:
            path,mode,kind,blob,size=r[:5]
            if not path.endswith(('.kt','.kts')):continue
            raw=subprocess.check_output(['git','-C',str(root),'cat-file','blob',blob],env=env,timeout=60)
            assert len(raw)==size and hashlib.sha1(f'blob {size}\0'.encode()+raw).hexdigest()==blob
            ast=adapter.parse(REPO,TARGET,path,blob,raw)
            assert ast['parser_status']=='PSI_PRIMARY_OK',path
            rows.append({'repo':REPO,'commit':TARGET,'path':path,'blob':blob,'raw_base64':base64.b64encode(raw).decode(),'ast':ast})
        assert len(rows)==5
        os.environ['EG_TEST_KOTLIN_HOME']=str(home);os.environ['EG_TEST_KOTLIN_VERSION']='2.3.21'
        subprocess.run([__import__('sys').executable,'-m','unittest','tests.test_psi_migration'],check=True,timeout=180)
        # Only known, explicitly authorized public repositories, exact commits.
        targets=[('19wolfalone92/execution-guard','9d716060334f709eb20794867fd0a3318ade9603','107b572c4daead9312ed86027d04205de421d880','54b0844e3a718d179b473f777aacbf33e8916df2'),
                 ('19wolfalone92/execution-guard-lab','6e60a6e0e9c7f820cebae35cf31bf9254738e0cc','ee31f26331d8e7303f7f1b691d461326551f9658','41592edfe55082aecdc6c979129945692bf42a4c')]
        for name,base,target,tree in targets:
            from eggithub.core import require_sha
            require_sha(base);require_sha(target)
            root=Path(tmp)/name.rsplit('/',1)[1];root.mkdir();git('init','-q')
            for c in (base,target):git('fetch','--depth=1','--no-tags','--no-recurse-submodules','https://github.com/'+name+'.git',c)
            d=export_delta(root,name,base,target,multilingual=True)
            if tree is not None and d['target_tree']!=tree:raise RuntimeError('target tree mismatch')
            deltas[name]=d
        payload={'schema':1,'run_id':os.environ['GITHUB_RUN_ID'],'source_commit':os.environ['GITHUB_SHA'],'psi':rows,'deltas':deltas}
        raw=packed(payload).encode();assert len(raw)<32*1024*1024
        plain=Path(tmp)/'transport.gz';plain.write_bytes(gzip.compress(raw,compresslevel=6));sealed=out/'psi-transfer.cms'
        openssl('cms','-encrypt','-binary','-aes-256-gcm','-outform','DER','-in',plain,'-out',sealed,'-recip',cert,'-keyopt','rsa_padding_mode:oaep','-keyopt','rsa_oaep_md:sha256')
        report={'schema':1,'run_id':payload['run_id'],'source_commit':payload['source_commit'],'recipient_sha256':fp,'plaintext_sha256':sha(raw),'ciphertext_sha256':sha(sealed.read_bytes()),'ciphertext_bytes':sealed.stat().st_size,'psi_files':len(rows),'psi_symbols':sum(len(r['ast']['symbols']) for r in rows),'williams_base':BASE,'williams_target':TARGET,'williams_target_tree':TARGET_TREE,'delta_changed':len(delta['changed_records']),'delta_parser':delta['parser'],'delta_projects':{k:{'base':v['base'],'target':v['target'],'tree':v['target_tree'],'changed':len(v['changed_records'])} for k,v in deltas.items()},'scope':'authenticated CI artifact metadata + encrypted transport; not signature or attestation'}
        (out/'psi-transfer-manifest.json').write_text(json.dumps(report,indent=2)+'\n');print('PSI_TRANSFER='+json.dumps(report,separators=(',',':')))
if __name__=='__main__':main()
