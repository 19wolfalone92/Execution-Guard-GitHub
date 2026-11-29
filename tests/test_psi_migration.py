import hashlib, os, subprocess, tempfile, unittest
from pathlib import Path
from eggithub.core import GuardError
from eggithub.durable import Ledger
from eggithub.segmented import SegmentedIndex
from eggithub.state_backup import digest_file
from eggithub.stored_index import StoredIndexReader
from eggithub.kotlin_psi import KotlinPSI
from eggithub.psi_migration import migrate

SOURCE='''package sample
import kotlin.String
annotation class Mark
@Mark class A(val x: Int) {
  constructor(): this(0)
  fun same(a: Int) = a
  fun same(a: String) = a
  fun local() {
    val emoji = "😀"
    fun inner() = emoji
    inner()
  }
  interface Nested { fun call(): Int }
  val obj = object { fun f() = 1 }
}
fun String.ext() = length
suspend fun waitFor() = 1
'''.encode()
class TestPSI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home=os.environ.get('EG_TEST_KOTLIN_HOME');version=os.environ.get('EG_TEST_KOTLIN_VERSION')
        if not home or not version:raise unittest.SkipTest('operator Kotlin toolchain not configured')
        cls.tmp=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.tmp.cleanup)
        cls.root=Path(cls.tmp.name);classes=cls.root/'classes';classes.mkdir()
        subprocess.run(['javac','-proc:none','-cp',str(Path(home)/'lib/*'),'-d',str(classes),'eggithub/psi/EGPsiIndex.java'],check=True,capture_output=True,timeout=60)
        cls.psi=KotlinPSI(home,version,digest_file(Path(home)/'lib/kotlin-compiler.jar'),classes)
    def setUp(self):
        self.tmp2=tempfile.TemporaryDirectory(dir=self.root);self.addCleanup(self.tmp2.cleanup);self.p=Path(self.tmp2.name);self.git=self.p/'git';self.git.mkdir()
        def git(*args):return subprocess.check_output(['git','-C',str(self.git),*args]).decode().strip()
        self.g=git;git('init','-q');git('config','user.email','fixture@example.invalid');git('config','user.name','fixture')
        (self.git/'A.kt').write_bytes(SOURCE);(self.git/'plain.py').write_text('def keep():\n    return 1\n');git('add','.');git('commit','-qm','fixture');self.commit=git('rev-parse','HEAD');self.blob=git('rev-parse','HEAD:A.kt')
        self.db=self.p/'base.db';idx=SegmentedIndex(Ledger(self.db));res=idx.build('fixture/repo',self.git,self.commit)
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.db)) as c:c.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.rec={'repository_id':1,'repo':'fixture/repo','commit':self.commit,'parser':idx.version,'db_sha256':digest_file(self.db),'root_digest':res['root_digest']}
    def parse(self,raw=SOURCE):
        b=hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest();return self.psi.parse('fixture/repo',self.commit,'A.kt',b,raw)
    def test_delta_preserves_compiler_symbols_and_fails_closed(self):
        import base64
        from eggithub.index_delta import export_delta,apply_delta
        from eggithub.psi_transport import TransportedPSI
        from eggithub.code_index import packed,sha
        self.rec['git_tree']=self.g('rev-parse',self.commit+'^{tree}')
        dest=self.p/'mixed.db';mixed=migrate(self.rec,self.db,dest,self.psi,lambda p,b,n:SOURCE,['A.kt'])
        (self.git/'plain.py').write_text('def keep(): return 42\n');self.g('add','.');self.g('commit','-qm','python change');target=self.g('rev-parse','HEAD');tree=self.g('rev-parse','HEAD^{tree}')
        d=export_delta(self.git,'fixture/repo',self.commit,target);raw=packed(d).encode();p=self.p/'delta.json';p.write_bytes(raw)
        first=apply_delta(dest,mixed,p,sha(raw),target,tree,self.p/'next.db')
        self.assertEqual(first['delta_psi_reused'],1)
        self.assertEqual(first['delta_psi_reparsed'],0)
        rd=StoredIndexReader(self.p/'next.db','fixture/repo',target,first['parser'],first['db_sha256'])
        self.assertEqual(rd.relevant('same')['definition_count'],2)
        # A changed Kotlin file cannot silently lose its prior compiler AST.
        changed=SOURCE+b'\nfun fresh() = 42\n';(self.git/'A.kt').write_bytes(changed);self.g('add','.');self.g('commit','-qm','kotlin change');next_head=self.g('rev-parse','HEAD');next_tree=self.g('rev-parse','HEAD^{tree}')
        d=export_delta(self.git,'fixture/repo',target,next_head);raw=packed(d).encode();p.write_bytes(raw)
        with self.assertRaisesRegex(GuardError,'require complete matching PSI delta'):
            apply_delta(self.p/'next.db',first,p,sha(raw),next_head,next_tree,self.p/'bad.db')
        blob=self.g('rev-parse','HEAD:A.kt');ast=self.psi.parse('fixture/repo',next_head,'A.kt',blob,changed)
        tr=TransportedPSI('fixture/repo',self.psi.version,[{'repo':'fixture/repo','commit':next_head,'path':'A.kt','blob':blob,'raw_base64':base64.b64encode(changed).decode(),'ast':ast}])
        result=apply_delta(self.p/'next.db',first,p,sha(raw),next_head,next_tree,self.p/'updated.db',tr)
        self.assertEqual(result['delta_psi_reparsed'],1)
        r=StoredIndexReader(self.p/'updated.db','fixture/repo',next_head,result['parser'],result['db_sha256']);self.assertEqual(r.relevant('fresh')['definition_count'],1)

    def test_ranges_and_types(self):
        d=self.parse();self.assertEqual(d['parser_status'],'PSI_PRIMARY_OK');s=d['symbols'];self.assertIn('import kotlin.String',d['imports']);self.assertEqual(len([x for x in s if x['name']=='same']),2)
        self.assertTrue({'class','interface','annotation_class','annotation','constructor','extension_function','object','property','method','function'}.issubset({x['kind'] for x in s}));self.assertEqual(len({x['symbol_id'] for x in s}),len(s))
        inner=next(x for x in s if x['name']=='inner');self.assertIn('fun inner()',SOURCE[inner['start_byte']:inner['end_byte']].decode());self.assertIsNotNone(inner['parent_symbol']);self.assertEqual(d,self.parse())
    def test_helper_rebuild_replaces_identity_and_requires_complete_selection(self):
        from types import SimpleNamespace
        mixed_path=self.p/'mixed-helper.db'
        mixed=migrate(self.rec,self.db,mixed_path,self.psi,lambda p,b,n:SOURCE,['A.kt'])
        fingerprint=self.psi.fingerprint.rsplit(':',1)[0]+':'+'b'*64
        def parse(*args):
            d=self.psi.parse(*args);d['parser_fingerprint']=fingerprint
            for s in d['symbols']:s['parser_fingerprint']=fingerprint
            return d
        rebuilt=SimpleNamespace(fingerprint=fingerprint,parse=parse)
        with self.assertRaisesRegex(GuardError,'every prior PSI'):
            migrate(mixed,mixed_path,self.p/'incomplete.db',rebuilt,lambda p,b,n:SOURCE,['absent.kt'])
        incompatible=SimpleNamespace(fingerprint=fingerprint.replace(':'+self.psi.version+':',':0.0.0:',1),parse=parse)
        with self.assertRaisesRegex(GuardError,'compiler distribution'):
            migrate(mixed,mixed_path,self.p/'incompatible.db',incompatible,lambda p,b,n:SOURCE,['A.kt'])
        new=migrate(mixed,mixed_path,self.p/'rebound.db',rebuilt,lambda p,b,n:SOURCE,['A.kt'])
        self.assertEqual(new['parser'].count('|kotlin-psi-1:'),1)
        self.assertTrue(new['parser'].endswith(fingerprint))
        old=StoredIndexReader(mixed_path,'fixture/repo',self.commit,mixed['parser'],mixed['db_sha256'])
        self.assertEqual(old.relevant('same')['definition_count'],2)
    def test_syntax_error_and_blob(self):
        self.assertEqual(self.parse(b'fun bad( {')['parser_status'],'SOURCE_SYNTAX_ERROR')
        with self.assertRaises(GuardError):self.psi.parse('fixture/repo',self.commit,'A.kt','a'*40,SOURCE)
    def test_migration_and_recovery(self):
        dest=self.p/'new.db'
        def bad(*args):raise RuntimeError('interrupted')
        with self.assertRaises(RuntimeError):migrate(self.rec,self.db,dest,self.psi,bad,['A.kt'])
        self.assertFalse(dest.exists());self.assertEqual(digest_file(self.db),self.rec['db_sha256'])
        r=migrate(self.rec,self.db,dest,self.psi,lambda *args:SOURCE,['A.kt']);self.assertEqual(r['migration']['reparsed'],1);self.assertEqual(r['migration']['reused'],1)
        rd=StoredIndexReader(dest,r['repo'],r['commit'],r['parser'],r['db_sha256']);self.assertEqual(rd.search(r['repo'],r['commit'],'same')['total'],2)
        self.assertEqual(rd.search(r['repo'],r['commit'],'keep')['total'],1)
        with self.assertRaises(GuardError):migrate(self.rec,self.db,dest,self.psi,lambda *args:SOURCE,['A.kt'])
        other=self.p/'second.db';r2=migrate(self.rec,self.db,other,self.psi,lambda *args:SOURCE,['A.kt']);self.assertEqual(r['root_digest'],r2['root_digest']);self.assertEqual(r['symbols'],r2['symbols'])

    def test_large_source_extraction(self):
        import base64
        from eggithub.engineering_context import snippet
        raw=b'fun target() = 1\n//'+b'x'*140000+b'\n'
        d=self.parse(raw);self.assertEqual(d['parser_status'],'PSI_PRIMARY_OK')
        sym=next(x for x in d['symbols'] if x['name']=='target');sym['path']='A.kt'
        class API:
            def base(self,repo):return '/repos/fixture/repo'
            def call(self,method,path):
                assert path.endswith('/git/blobs/'+sym['blob'])
                return {'sha':sym['blob'],'size':len(raw),'encoding':'base64','content':base64.b64encode(raw).decode()}
        self.assertEqual(snippet(API(),self.rec,sym)['source'],'fun target() = 1')
    def test_large_class_continuation(self):
        import base64
        from eggithub.engineering_context import snippet
        raw=('class Large {\n'+''.join('  fun f%d() = "😀"\n'%i for i in range(600))+'}\n').encode()
        d=self.parse(raw);self.assertEqual(d['parser_status'],'PSI_PRIMARY_OK')
        sym=next(x for x in d['symbols'] if x['name']=='Large');sym['path']='A.kt'
        class API:
            def base(self,repo):return '/repos/fixture/repo'
            def call(self,method,path):return {'sha':sym['blob'],'size':len(raw),'encoding':'base64','content':base64.b64encode(raw).decode()}
        p=snippet(API(),self.rec,sym);self.assertFalse(p['complete']);self.assertIsNotNone(p['next_offset']);chunks=[p['source']]
        while p['next_offset'] is not None:
            p=snippet(API(),self.rec,sym,p['next_offset']);chunks.append(p['source'])
        self.assertEqual(''.join(chunks).encode(),raw[sym['start_byte']:sym['end_byte']])
        with self.assertRaises(GuardError):snippet(API(),self.rec,sym,len(raw)+1)
    def test_verified_transport(self):
        import base64, copy
        from eggithub.psi_transport import TransportedPSI
        r={'repo':'fixture/repo','commit':self.commit,'path':'A.kt','blob':self.blob,'raw_base64':base64.b64encode(SOURCE).decode(),'ast':self.parse()}
        p=TransportedPSI('fixture/repo',self.psi.version,[r]);dest=self.p/'transport.db'
        d=migrate(self.rec,self.db,dest,p,p.read_blob,['A.kt']);self.assertGreater(d['symbols'],1)
        tampered=copy.deepcopy(r);tampered['ast']['symbols'][0]['start_byte']+=1
        with self.assertRaises(GuardError):TransportedPSI('fixture/repo',self.psi.version,[tampered])
        with self.assertRaises(GuardError):TransportedPSI('foreign/repo',self.psi.version,[r])
