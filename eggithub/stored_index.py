"""Read-only, parser-independent access to a verified index backup.
Operator supplies the expected repository, immutable commit, parser version and database digest.
No source bytes or credentials are required for symbol-location queries."""
import argparse,json,sqlite3
from pathlib import Path
from contextlib import contextmanager
from .core import GuardError,REPO,require_sha
from .segmented import SegmentedIndex
from .state_backup import check,digest_file
class ReadOnlyLedger:
    def __init__(self,path):self.path=Path(path).resolve()
    @contextmanager
    def tx(self):
        db=sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True,timeout=5,isolation_level=None)
        db.row_factory=sqlite3.Row
        try:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield db
            db.commit()
        finally:db.close()
class StoredIndexReader(SegmentedIndex):
    def __init__(self,path,repo,commit,parser_version,expected_sha256):
        require_sha(commit)
        if not isinstance(repo,str) or not REPO.fullmatch(repo):raise GuardError("invalid namespace")
        if not isinstance(parser_version,str) or not 1<=len(parser_version)<=512:raise GuardError("invalid parser identity")
        if digest_file(path)!=expected_sha256:raise GuardError("database digest mismatch")
        check(path)
        self.ledger=ReadOnlyLedger(path);self.version=parser_version;self.multi=None
        self.repo,self.commit=repo.lower(),commit
        with self.ledger.tx() as db:self.state((self.repo,commit,self.version),db)
    def key(self,repo,commit):
        key=super().key(repo,commit)
        if key[:2]!=(self.repo,self.commit):raise GuardError("stored index namespace or commit denied")
        return key
    def build(self,*args,**kwargs):raise GuardError("read-only stored index")
    def extract(self,*args,**kwargs):raise GuardError("source bytes require separate authorized Git object retrieval")
    def relevant(self,name,limit=20):
        if not isinstance(name,str) or not 1<=len(name)<=128 or type(limit)is not int or not 1<=limit<=50:raise GuardError("invalid query")
        definitions=[];references=[];dcount=rcount=0
        # References are syntactic candidates only, not resolved call targets.
        short=name.rsplit(".",1)[-1].casefold()
        for path,item in self.iterate(self.repo,self.commit):
            data=item.get("ast",{})
            for s in data.get("symbols",[]):
                if s["name"].casefold()==name.casefold() or s.get("qualified_name",s["name"]).casefold()==name.casefold() or s["name"].rsplit(".",1)[-1].casefold()==short:
                    dcount+=1
                    if len(definitions)<limit:definitions.append({"path":path,"blob":item["blob"],**s})
            for c in data.get("calls",[]):
                if str(c.get("name","")).rsplit(".",1)[-1].casefold()==short:
                    rcount+=1
                    if len(references)<limit:references.append({"path":path,"blob":item["blob"],"line":c.get("line"),"caller":c.get("caller")})
        return {"repo":self.repo,"commit":self.commit,"definitions":definitions,"candidate_references":references,"definition_count":dcount,"reference_count":rcount,
          "confidence":"syntax candidates; overloads and dynamic dispatch unresolved; FULL regression required","stale":"live branch HEAD not checked"}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True);p.add_argument("--repo",required=True);p.add_argument("--commit",required=True);p.add_argument("--parser",required=True);p.add_argument("--sha256",required=True)
    p.add_argument("--symbol");p.add_argument("--limit",type=int,default=20)
    a=p.parse_args()
    r=StoredIndexReader(a.db,a.repo,a.commit,a.parser,a.sha256)
    print(json.dumps(r.relevant(a.symbol,a.limit) if a.symbol else r.summary(a.repo,a.commit),ensure_ascii=False,indent=2))
if __name__=="__main__":main()
