"""Resource-server and ASGI abuse regressions; all identities are test fixtures."""
import asyncio
import json
import threading
import time
import unittest
from unittest.mock import patch
import httpx
from eggithub.core import GuardError
from eggithub.remote import IntrospectionVerifier,BodyLimit,https_url
from tests.remote_http import ISSUER,RESOURCE,OWNER,claims

def verifier(request,**kw):
    return IntrospectionVerifier(ISSUER,RESOURCE,ISSUER+'/introspect',OWNER,'fixture','test-only',request=request,**kw)

class OAuthSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_claim_boundaries(self):
        for override in ({'active':False},{'active':1},{'iss':'https://other.invalid'},
                         {'aud':'https://other.invalid/mcp'},{'aud':[1,RESOURCE+'x']},
                         {'sub':'other'},{'scope':'eg:write'},{'scope':['eg:read']},
                         {'exp':True},{'exp':0},{'exp':1.5},{'client_id':''},
                         {'nbf':int(time.time())+60},{'nbf':True}):
            with self.subTest(override=override):
                self.assertIsNone(await verifier(lambda t:claims(**override)).verify_token('test-token'))
        out=await verifier(lambda t:claims(aud=[RESOURCE,'https://other.invalid'])).verify_token('test-token')
        self.assertEqual(out.scopes,['eg:read']);self.assertEqual(out.resource,RESOURCE)

    async def test_invalid_token_never_reaches_backend(self):
        seen=[];v=verifier(lambda t:seen.append(t))
        for t in ('','x'*8193,'has space','has\nnewline',None,123):
            self.assertIsNone(await v.verify_token(t))
        self.assertEqual(seen,[])

    async def test_rate_cap(self):
        calls=[];v=verifier(lambda t:calls.append(1) or claims())
        for _ in range(120):self.assertIsNotNone(await v.verify_token('test-token'))
        self.assertIsNone(await v.verify_token('test-token'));self.assertEqual(len(calls),120)

    async def test_revoke_not_cached(self):
        active=True;v=verifier(lambda t:claims(active=active))
        self.assertIsNotNone(await v.verify_token('test-token'))
        active=False
        self.assertIsNone(await v.verify_token('test-token'))

    async def test_async_timeout_releases_after_cancellation(self):
        closed=[]
        async def blocked(t):
            try:await asyncio.Event().wait()
            finally:closed.append(True)
        v=verifier(blocked,timeout=.02,concurrency=1)
        self.assertIsNone(await v.verify_token('test-token'))
        self.assertTrue(closed)
        v.request=lambda t:claims()
        self.assertIsNotNone(await v.verify_token('test-token'))

    async def test_cancelled_sync_timeout_retains_capacity(self):
        release=threading.Event();started=threading.Event();ended=threading.Event();calls=[]
        def blocked(t):
            calls.append(1);started.set()
            try:release.wait(2);return claims()
            finally:ended.set()
        v=verifier(blocked,timeout=.02,concurrency=1)
        try:
            self.assertIsNone(await v.verify_token('test-token'))
            self.assertTrue(started.is_set())
            self.assertIsNone(await v.verify_token('test-token'))
            self.assertEqual(len(calls),1)
        finally:release.set();await asyncio.to_thread(ended.wait,2)
        v.request=lambda t:claims()
        self.assertIsNotNone(await v.verify_token('test-token'))

    async def test_concurrent_requests_bounded(self):
        started=0;release=asyncio.Event()
        async def backend(t):
            nonlocal started
            started+=1;await release.wait();return claims()
        v=verifier(backend,concurrency=2,timeout=1)
        a=asyncio.create_task(v.verify_token('test-token'));b=asyncio.create_task(v.verify_token('test-token'))
        for _ in range(100):
            if started==2:break
            await asyncio.sleep(.001)
        self.assertEqual(started,2)
        self.assertIsNone(await v.verify_token('test-token'))
        release.set();self.assertTrue(all(await asyncio.gather(a,b)))

    async def test_backend_error_is_closed(self):
        def error(t):raise RuntimeError('DO_NOT_EXPOSE_FIXTURE')
        self.assertIsNone(await verifier(error).verify_token('test-token'))

    async def test_introspection_does_not_follow_redirect_or_leak_to_github(self):
        seen=[]
        async def handler(req):
            seen.append((str(req.url),req.method))
            return httpx.Response(302,headers={'Location':'https://other.invalid/stolen'})
        real=httpx.AsyncClient
        def client(**kwargs):return real(transport=httpx.MockTransport(handler),**kwargs)
        v=verifier(None)
        with patch('eggithub.remote.httpx.AsyncClient',client):
            self.assertIsNone(await v.verify_token('test-token'))
        self.assertEqual(seen,[(ISSUER+'/introspect','POST')])

    async def test_introspection_response_budget(self):
        real=httpx.AsyncClient
        for body in (b'x'*32769,b'{broken',b'[]'):
            with self.subTest(size=len(body)):
                def client(**kwargs):return real(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=body)),**kwargs)
                with patch('eggithub.remote.httpx.AsyncClient',client):
                    self.assertIsNone(await verifier(None).verify_token('test-token'))

    def test_operator_urls_and_limits(self):
        for u in ('http://host','https://user:pass@host','https://host/x?secret=x',
                  'https://host/#x','https://host:bad','https://[bad','https://host/\npath',None):
            with self.subTest(url=u),self.assertRaises(GuardError):https_url(u)
        for kw in ({'concurrency':0},{'concurrency':True},{'timeout':float('nan')},{'timeout':11}):
            with self.assertRaises(GuardError):verifier(None,**kw)

class HttpAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def request(self,app,receive):
        messages=[]
        async def send(x):messages.append(x)
        await app({'type':'http','method':'POST'},receive,send)
        return messages

    async def test_total_body_deadline_not_per_fragment(self):
        calls=[]
        async def downstream(*args):calls.append(True)
        async def drip():
            await asyncio.sleep(.02)
            return {'type':'http.request','body':b'x','more_body':True}
        app=BodyLimit(downstream,timeout=.05);start=time.monotonic()
        out=await self.request(app,drip)
        self.assertEqual(out[0]['status'],408);self.assertLess(time.monotonic()-start,.25)
        self.assertEqual(calls,[]);self.assertEqual(app.active,0)

    async def test_size_bound_disconnect_and_exact_limit(self):
        observed=[]
        async def downstream(scope,receive,send):observed.append(await receive())
        app=BodyLimit(downstream)
        for size,status in ((65537,413),(65536,None)):
            async def receive():return {'type':'http.request','body':b'x'*size,'more_body':False}
            out=await self.request(app,receive)
            self.assertEqual(out[0]['status'] if out else None,status)
        self.assertEqual(len(observed),1);self.assertEqual(len(observed[0]['body']),65536)
        async def disconnect():return {'type':'http.disconnect'}
        self.assertEqual(await self.request(app,disconnect),[]);self.assertEqual(app.active,0)

    async def test_http_concurrency_backpressure_and_recovery(self):
        entered=asyncio.Event();release=asyncio.Event()
        async def downstream(scope,receive,send):entered.set();await release.wait()
        async def receive():return {'type':'http.request','body':b'{}'}
        app=BodyLimit(downstream,concurrency=1)
        task=asyncio.create_task(self.request(app,receive));await entered.wait()
        out=await self.request(app,receive)
        self.assertEqual(out[0]['status'],429);self.assertIn((b'retry-after',b'1'),out[0]['headers'])
        release.set();await task;self.assertEqual(app.active,0)
        self.assertEqual(await self.request(app,receive),[])

    async def test_downstream_exception_frees_http_slot(self):
        async def broken(*args):raise RuntimeError('fixture')
        async def receive():return {'type':'http.request','body':b'{}'}
        app=BodyLimit(broken,concurrency=1)
        with self.assertRaises(RuntimeError):await self.request(app,receive)
        self.assertEqual(app.active,0)

if __name__=='__main__':unittest.main()
