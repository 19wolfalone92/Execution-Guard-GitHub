"""Operator-only import of compiler results from a separately verified CI artifact.
Artifact origin and recipient certificate must be verified before instantiation.
This class checks source identity and range consistency, not compiler provenance.
"""
import base64, bisect, hashlib, json, re
from .core import GuardError, require_sha, REPO
from .code_index import packed, sha
from .kotlin_psi import MAX_SOURCE, KINDS

class TransportedPSI:
    def __init__(self,repo,version,rows):
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError('invalid PSI transport repo')
        self.repo=repo.lower();self.version=version;self.rows={};fingerprints=set()
        if not isinstance(rows,list) or not 1<=len(rows)<=256:raise GuardError('PSI transport rows')
        for r in rows:
            if r.get('repo')!=self.repo:raise GuardError('foreign PSI transport record')
            path=r.get('path');blob=require_sha(r.get('blob'));commit=require_sha(r.get('commit'))
            if not isinstance(path,str) or not path.endswith(('.kt','.kts')) or path.startswith('/') or '\\' in path or '..' in path.split('/') or path in self.rows:raise GuardError('PSI transport path')
            enc=r.get('raw_base64');data=r.get('ast')
            if not isinstance(enc,str) or len(enc)>2*MAX_SOURCE or not isinstance(data,dict):raise GuardError('PSI transport budget')
            raw=base64.b64decode(enc,validate=True)
            if len(raw)>MAX_SOURCE or hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()!=blob:raise GuardError('transport Git blob mismatch')
            raw.decode('utf-8','strict')
            fp=data.get('parser_fingerprint');prefix='kotlin-psi-1:'+version+':'
            if not isinstance(fp,str) or not re.fullmatch(re.escape(prefix)+r'[a-f0-9]{64}:[a-f0-9]{64}',fp):raise GuardError('COMPILER_VERSION_UNAVAILABLE')
            if data.get('parser_status')!='PSI_PRIMARY_OK' or data.get('semantic_status')!='SEMANTIC_BINDING_UNRESOLVED' or data.get('error') is not None or not isinstance(data.get('imports'),list) or not isinstance(data.get('calls'),list):raise GuardError('PSI transport status')
            starts=[0]+[i+1 for i,c in enumerate(raw) if c==10]
            syms=data.get('symbols');ids=set()
            if not isinstance(syms,list) or len(syms)>20000:raise GuardError('PSI transport symbols')
            for s in syms:
                a,b=s.get('start_byte'),s.get('end_byte');kind=s.get('kind')
                if kind not in KINDS or type(a)is not int or type(b)is not int or not 0<=a<b<=len(raw):raise GuardError('PSI transport range')
                raw[a:b].decode('utf-8','strict')
                if s.get('start')!=bisect.bisect_right(starts,a) or s.get('end')!=bisect.bisect_right(starts,b-1):raise GuardError('PSI transport line range')
                sid=sha(packed([self.repo,path,blob,kind,a,b]).encode())
                if s.get('symbol_id')!=sid or sid in ids or s.get('blob')!=blob or s.get('commit')!=commit or s.get('parser_fingerprint')!=fp or s.get('provenance')!='official Kotlin PSI syntax':raise GuardError('PSI transport symbol identity')
                ids.add(sid)
            if any(s.get('parent_symbol') is not None and s['parent_symbol'] not in ids for s in syms):raise GuardError('PSI transport parent identity')
            fingerprints.add(fp);self.rows[path]=(blob,commit,raw,data)
        if len(fingerprints)!=1:raise GuardError('mixed compiler fingerprints')
        self.fingerprint=fingerprints.pop()
    def read_blob(self,path,blob,size):
        r=self.rows.get(path)
        if not r or r[0]!=blob or len(r[2])!=size:raise GuardError('PSI source missing or changed')
        return r[2]
    def parse(self,repo,commit,path,blob,raw):
        require_sha(commit);r=self.rows.get(path)
        if repo.lower()!=self.repo or not r or r[0]!=blob or r[2]!=raw:raise GuardError('PSI source or namespace mismatch')
        # A later commit may reuse this exact blob: current index commit and original
        # compiler observation are distinct. Migration independently checks target tree.
        data=json.loads(packed(r[3]));data['parsed_commit']=r[1]
        for s in data['symbols']:s['commit']=commit;s['parsed_commit']=r[1]
        return data
