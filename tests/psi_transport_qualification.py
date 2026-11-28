"""One-time encrypted transport of exact compiler observations and changed Williams ASTs.
Public source only. No target code execution, credentials, or unencrypted index upload.
"""
import gzip, hashlib, json, os, subprocess, tempfile
from pathlib import Path
from eggithub.code_index import packed, sha
from eggithub.index_delta import export_delta
from eggithub.index_transport import openssl
from tests.kotlin_original_qualification import main as qualify
REPO='19wolfalone92/williams'
BASE='72ed032516d48ce01f4d9515aa9d20787eb8dace'
TARGET='2c166e75c2b7cf5a5e4071c7f58e4100a78b76b7'
TARGET_TREE='f09108f99b95d1e5e723b4a124804ea99f354a9f'
RECIPIENT='10b58902322b2db403b7a8f3bc0f0e9eb3c35d3f58010f451bcde57ff243009b'
def main():
    if os.environ.get('GITHUB_REPOSITORY','').lower()!='19wolfalone92/execution-guard-github':raise RuntimeError('qualification namespace')
    if os.environ.get('GITHUB_REF')!='refs/heads/qualification/psi-transport-20261128':raise RuntimeError('qualification branch')
    out=Path('evidence');out.mkdir(exist_ok=True)
    cert=Path('tests/psi-transport-recipient.pem');fp=openssl('x509','-in',cert,'-noout','-fingerprint','-sha256').decode().split('=',1)[1].strip().replace(':','').lower()
    if fp!=RECIPIENT:raise RuntimeError('recipient mismatch')
    openssl('x509','-in',cert,'-noout','-checkend',0)
    rows=[];qualify(rows);assert len(rows)==17
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)/'repo';root.mkdir()
        env={'PATH':os.environ['PATH'],'HOME':tmp,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_ASKPASS':'/bin/false','GIT_LFS_SKIP_SMUDGE':'1'}
        def git(*args):return subprocess.check_output(['git','-C',str(root),'-c','core.hooksPath=/dev/null',*args],env=env,stderr=subprocess.DEVNULL,timeout=120).decode().strip()
        git('init','-q')
        for c in (BASE,TARGET):git('fetch','--depth=1','--no-tags','--no-recurse-submodules','https://github.com/'+REPO+'.git',c)
        delta=export_delta(root,REPO,BASE,TARGET,multilingual=True);assert delta['target_tree']==TARGET_TREE
        deltas={REPO:delta}
        # Only known, explicitly authorized public repositories, exact commits.
        targets=[('19wolfalone92/execution-guard','097466cd33842f6dafabc5e3411c84fb6f1e5d52','9d716060334f709eb20794867fd0a3318ade9603','87f7cb3b276aca345892cc0d1ed5c81b4cf163b6'),
                 ('19wolfalone92/execution-guard-lab','f2c0178ed7219136f47fa3298296fcd2d326cc5b','6e60a6e0e9c7f820cebae35cf31bf9254738e0cc','51b1b5fdafbf56fd6662c612e04ca648cb08d5a1'),
                 ('19wolfalone92/execution-guard-github','a0f684b5993400ef97e4df2b32df62ca8125c655',os.environ['GITHUB_SHA'],None)]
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
