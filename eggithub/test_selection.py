"""Fixed internal fixture test policy. No caller-supplied test command or production selection."""
from .core import GuardError
FILES={"calc.py","formatting.py","test_calc.py","test_formatting.py","test_integration.py"}
DIRECT={"calc.py":{"test_calc.py"},"formatting.py":{"test_formatting.py"}}
ALL=("test_calc.py","test_formatting.py","test_integration.py")
def select_fixture(changed,mode):
    if mode not in ("QUICK","TARGETED","FULL") or not isinstance(changed,list) or any(not isinstance(p,str) for p in changed):
        raise GuardError("invalid test selection")
    if mode=="FULL" or not changed or any(p not in DIRECT for p in changed):
        return {"mode":"FULL","tests":list(ALL),"release_qualified":False}
    selected=set().union(*(DIRECT[p] for p in changed))
    if mode=="TARGETED":selected.add("test_integration.py")
    return {"mode":mode,"tests":sorted(selected),"release_qualified":False}
