"""Trusted operator PSI adapter. Syntax only; no source compilation or execution."""
import base64, bisect, hashlib, os, re, subprocess, tempfile
from pathlib import Path
from .core import GuardError, require_sha, REPO
from .code_index import packed, sha
from .state_backup import digest_file

MAX_SOURCE=2*1024*1024
KINDS={'class','interface','annotation_class','object','function','extension_function','method','property','constructor','type_alias','annotation'}

class KotlinPSI:
    def __init__(self,home,version,jar_sha256,classes):
        self.home=Path(home).resolve(strict=True); self.classes=Path(classes).resolve(strict=True)
        if not re.fullmatch(r'\d+\.\d+\.\d+',version): raise GuardError('invalid compiler version')
        jar=self.home/'lib/kotlin-compiler.jar'
        if digest_file(jar)!=jar_sha256: raise GuardError('compiler digest mismatch')
        self.version=version
        self.fingerprint='kotlin-psi-1:'+version+':'+jar_sha256+':'+digest_file(self.classes/'EGPsiIndex.class')
    def parse(self,repo,commit,path,blob,raw):
        require_sha(commit);require_sha(blob)
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError('invalid repository')
        if not path.endswith(('.kt','.kts')) or len(raw)>MAX_SOURCE:raise GuardError('Kotlin source budget')
        if hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()!=blob:raise GuardError('Kotlin blob mismatch')
        source=raw.decode('utf-8','strict')
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/('source.kts' if path.endswith('.kts') else 'source.kt');p.write_bytes(raw)
            with tempfile.TemporaryFile() as out:
                try:
                    subprocess.run(['java','-Xmx512m','-cp',str(self.home/'lib/*')+os.pathsep+str(self.classes),'EGPsiIndex',str(p)],stdout=out,stderr=subprocess.DEVNULL,check=True,timeout=45)
                except (OSError,subprocess.SubprocessError):raise GuardError('PARSER_UNAVAILABLE') from None
                if out.tell()>8*1024*1024:raise GuardError('PSI output budget')
                out.seek(0); lines=out.read().decode('utf-8').splitlines()
        if not lines:raise GuardError('PARSER_UNAVAILABLE')
        header=lines.pop(0).split('\t')
        if len(header)!=3 or header[:2]!=['VERSION',self.version]:raise GuardError('COMPILER_VERSION_UNAVAILABLE')
        errors=int(header[2]); data={'language':'kotlin','symbols':[],'imports':[],'calls':[],'uncertain':True,'error':None,'parser_status':'PSI_PRIMARY_OK','parser_fingerprint':self.fingerprint,'semantic_status':'SEMANTIC_BINDING_UNRESOLVED'}
        if errors:
            data.update(error='SOURCE_SYNTAX_ERROR',parser_status='SOURCE_SYNTAX_ERROR',error_offsets=[int(l.split('\t')[1]) for l in lines if l.startswith('ERROR\t')]);return data
        # PSI offsets are UTF-16 code units, not Python code points or UTF-8 bytes.
        offsets={0:0}; u=b=0
        for c in source:
            u+=2 if ord(c)>65535 else 1;b+=len(c.encode());offsets[u]=b
        starts=[0]+[i+1 for i,c in enumerate(raw) if c==10]
        items={}
        def decode(s):return base64.b64decode(s,validate=True).decode('utf-8')
        for l in lines:
            fields=l.split('\t')
            if fields[0]=='IMPORT' and len(fields)==2:data['imports'].append(decode(fields[1]));continue
            if len(fields)!=7 or fields[0]!='DEF' or fields[1] not in KINDS:raise GuardError('PSI protocol')
            _,kind,name,a,z,pa,pz=fields;a,z,pa,pz=map(int,(a,z,pa,pz));name=decode(name)
            if a not in offsets or z not in offsets or not a<z or len(name)>512:raise GuardError('PSI range')
            start,end=offsets[a],offsets[z]
            key=(a,z,kind); sid=sha(packed([repo.lower(),path,blob,kind,start,end]).encode())
            item={'name':name,'kind':kind,'start':bisect.bisect_right(starts,start),'end':bisect.bisect_right(starts,end-1),'start_byte':start,'end_byte':end,'symbol_id':sid,'parent_range':(pa,pz),'parser_fingerprint':self.fingerprint,'blob':blob,'commit':commit,'provenance':'official Kotlin PSI syntax'}
            if key in items:raise GuardError('duplicate PSI range')
            items[key]=item
        parents={}
        for (a,z,k),v in items.items():
            parents.setdefault((a,z),[]).append(v)
        for v in items.values():
            p=tuple(v.pop('parent_range')); matches=parents.get(p,[])
            if p!=(-1,-1) and len(matches)!=1:raise GuardError('ambiguous PSI parent')
            v['parent_symbol']=matches[0]['symbol_id'] if matches else None
        by_id={v['symbol_id']:v for v in items.values()}
        for v in items.values():
            names=[v['name']]; parent=v['parent_symbol']; seen={v['symbol_id']}
            while parent is not None:
                if parent in seen or len(names)>64:raise GuardError('PSI parent cycle or depth')
                seen.add(parent); a=by_id[parent];names.append(a['name']);parent=a['parent_symbol']
            v['qualified_name']='.'.join(reversed(names))
        data['symbols']=sorted(items.values(),key=lambda x:(x['start_byte'],x['end_byte'],x['kind']))
        data['imports']=sorted(set(data['imports']));return data
