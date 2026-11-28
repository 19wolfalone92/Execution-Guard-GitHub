"""Measured process-local transport counters; no claim of billed usage."""
import json
import threading
import time
from .core import http_transport

class ResourceMeter:
    def __init__(self,transport=http_transport):
        self.transport=transport
        self.lock=threading.Lock()
        self.requests=0
        self.errors=0
        self.elapsed=0.0
        self.json_bytes=0

    def __call__(self,method,path,body,token):
        start=time.perf_counter()
        error=False
        size=0
        try:
            status,data=self.transport(method,path,body,token)
            size=len(json.dumps(data,separators=(",",":"),ensure_ascii=False).encode())
            error=status>=400
            return status,data
        except Exception:
            error=True
            raise
        finally:
            with self.lock:
                self.requests+=1
                self.errors+=int(error)
                self.elapsed+=time.perf_counter()-start
                self.json_bytes+=size

    def snapshot(self):
        with self.lock:
            return {"api_calls":self.requests,"api_errors":self.errors,
                    "transport_seconds":round(self.elapsed,6),"decoded_json_bytes":self.json_bytes,
                    "scope":"process_local_not_billing"}
