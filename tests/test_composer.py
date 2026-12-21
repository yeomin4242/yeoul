import asyncio,json,tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus
from server.transport.app import CaptionServer
from server.translation.models import ModelPool
from server.storage.meetings import SerializedMeetingLibrary,storage_call,LibraryError
from server.intelligence.meeting_context import make_context
from tests.test_server import FakeModels,until,packet

def request(identity='one',**fields):return {'op':'compose','request_id':identity,'source':'ko','target':'en','text':'내일 확인하겠습니다.',**fields}
class Backend(FakeModels):
    def __init__(self):
        super().__init__();self.draft_jobs=[];self.drain=asyncio.Event();self.started=asyncio.Event();self.allow=asyncio.Event();self.allow.set()
    async def prepare_summary(self):pass
    async def translate_draft(self,job,callback):
        async def work():
            self.draft_jobs.append(job);self.started.set();callback({'text_delta':'draft '})
            while not self.allow.is_set() and not job.cancel.is_set():await asyncio.sleep(.002)
            if job.cancel.is_set():
                await asyncio.sleep(.025);self.drain.set();callback({'text_delta':'STALE'});return {'type':'cancelled'}
            callback({'text_delta':'translation'});return {'type':'result','text':'draft translation'}
        task=asyncio.create_task(work())
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            job.cancel.set();await asyncio.shield(task);raise

class ComposerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend=Backend();self.app=CaptionServer(self.backend,'test-token')
    async def asyncTearDown(self):await self.app.auto_notes.close()
    async def test_validation_and_ephemeral_six_language_translation_without_archive(self):
        for source,target in [('ko','en'),('en','ru'),('ru','vi'),('vi','km'),('km','bn'),('bn','ko')]:
            events=[];result=await self.app.composer.run(request(source=source,target=target),events.append)
            self.assertEqual(result['status'],'done');self.assertEqual(result['target'],target);self.assertEqual(events[0]['phase'],'waiting');self.assertEqual(events[-1]['phase'],'translating')
        for fields in [{'text':''},{'text':'a'*1001},{'text':'bad\x00text'},{'target':'ko'},{'source':'xx'},{'request_id':'bad id'},{'session_id':'old'}]:
            with self.assertRaises(LibraryError):await self.app.composer.run(request(**fields),lambda _:None)
        self.assertFalse(self.app.busy)
    async def test_newer_request_cancels_and_drains_old_and_discards_its_late_deltas(self):
        self.backend.allow.clear();old_events=[]
        old=asyncio.create_task(self.app.composer.run(request('old'),old_events.append));await self.backend.started.wait()
        new=asyncio.create_task(self.app.composer.run(request('new'),lambda _:None));await self.backend.drain.wait();self.backend.allow.set()
        self.assertEqual((await old)['status'],'cancelled');self.assertEqual((await new)['status'],'done')
        self.assertFalse(any('STALE' in e['text'] for e in old_events));self.assertIsNone(self.app.composer.current);self.assertFalse(self.app.busy)
    async def test_live_priority_waits_then_retries_only_latest_draft(self):
        self.backend.allow.clear();events=[];draft=asyncio.create_task(self.app.composer.run(request(),events.append));await self.backend.started.wait()
        self.app.composer.yield_to_captions();self.app.busy=True;self.app.busy_reason='meeting'
        self.app.live_session=SimpleNamespace(identity='live',stopping=False,closed=False,active_asr=True,active_translation=None,asr_queue=False,translation_queue=False,awaiting_final_asr=set(),captions={},languages=['ko','en'],context=make_context())
        await self.backend.drain.wait();self.backend.allow.set();await asyncio.sleep(.03);self.assertFalse(draft.done());self.assertEqual(len(self.backend.draft_jobs),1)
        self.app.live_session.active_asr=False;self.app.composer.last_live=0
        self.assertEqual((await draft)['status'],'done');self.assertEqual(len(self.backend.draft_jobs),2);self.assertEqual(self.app.busy_reason,'meeting')
    async def test_a_waiting_manual_draft_preempts_resumed_automatic_notes(self):
        self.app.busy=True;self.app.busy_reason='auto_summary';drained=[]
        original=self.app.auto_notes.preempt
        async def preempt():
            await asyncio.sleep(.01);drained.append(True);self.app.busy=False;self.app.busy_reason=None
        self.app.auto_notes.preempt=preempt
        try:
            result=await self.app.composer.run(request(),lambda _:None)
            self.assertEqual(result['status'],'done');self.assertEqual(drained,[True])
        finally:self.app.auto_notes.preempt=original
    async def test_scoped_draft_uses_pinned_meeting_context_and_refuses_a_replaced_session(self):
        ctx=make_context(True,'Original');self.app.busy=True;self.app.busy_reason='meeting'
        self.app.live_session=SimpleNamespace(identity='live',stopping=False,closed=False,active_asr=True,active_translation=None,asr_queue=False,translation_queue=False,awaiting_final_asr=set(),captions={},languages=['ko','en'],context=ctx)
        task=asyncio.create_task(self.app.composer.run(request(session_id='live'),lambda _:None));await asyncio.sleep(.01);self.app.live_session.identity='other'
        self.assertEqual((await task)['status'],'session_changed');self.assertFalse(self.backend.draft_jobs)
        self.app.live_session.identity='live';self.app.live_session.active_asr=False
        await self.app.composer.run(request(session_id='live',meeting_topic='Never override'),lambda _:None)
        self.assertEqual(self.backend.draft_jobs[-1].context,ctx);self.assertIsNot(self.backend.draft_jobs[-1].context,ctx)
    async def test_rpc_auth_progress_and_disconnect_cooperatively_cancel_work(self):
        async with serve(self.app.handle,'127.0.0.1',0,process_request=self.app.http) as server:
            url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
            with self.assertRaises(InvalidStatus):await connect(url+'/library')
            async with connect(url+'/library',additional_headers={'Authorization':'Bearer test-token'}) as ws:
                await ws.send(json.dumps(request()));frames=[]
                while True:
                    value=json.loads(await ws.recv());frames.append(value)
                    if 'ok' in value:break
                self.assertTrue(frames[-1]['ok']);self.assertTrue(any(v.get('type')=='compose.progress' for v in frames))
            self.backend.allow.clear();self.backend.started.clear()
            async with connect(url+'/library',additional_headers={'Authorization':'Bearer test-token'}) as ws:
                await ws.send(json.dumps(request('cancelled')));await self.backend.started.wait()
            await self.backend.drain.wait();await until(lambda:self.app.composer.current is None);self.assertFalse(self.app.busy)
    async def test_live_connection_preempts_an_idle_draft_without_rejecting_meeting(self):
        self.backend.allow.clear();draft=asyncio.create_task(self.app.composer.run(request(),lambda _:None));await self.backend.started.wait()
        async with serve(self.app.handle,'127.0.0.1',0) as server:
            async with connect(f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws') as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'}}))
                while True:
                    value=json.loads(await ws.recv());self.assertNotEqual(value['type'],'server.busy')
                    if value['type']=='session.ready':break
                await self.backend.drain.wait();self.backend.allow.set();await ws.send('{"type":"stop"}')
                async for _ in ws:pass
        self.app.composer.last_live=0;self.assertEqual((await draft)['status'],'done')

class ComposerModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancellation_drains_worker_before_returning_and_concurrent_prepare_is_serial(self):
        pool=ModelPool();entered=asyncio.Event();drained=asyncio.Event();job=SimpleNamespace(cancel=threading.Event())
        async def translate(job,callback):
            entered.set()
            while not job.cancel.is_set():await asyncio.sleep(.002)
            await asyncio.sleep(.025);drained.set();return {'type':'cancelled'}
        pool.translate=translate;task=asyncio.create_task(pool.translate_draft(job,lambda _:None));await entered.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertTrue(drained.is_set())
        active=peak=0
        async def prepare(languages):
            nonlocal active,peak
            active+=1;peak=max(peak,active);await asyncio.sleep(.01);active-=1;return {}
        pool._prepare=prepare;await asyncio.gather(pool.prepare(['ko']),pool.prepare(['bn']),pool.prepare_summary());self.assertEqual(peak,1)

class ComposerRealTranslationContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_draft_reaches_actual_model_pool_translation_snapshot(self):
        pool=ModelPool();calls=[]
        async def prepare():return {}
        pool.prepare_summary=prepare
        class Worker:
            def call(self,payload,cancel,delta):
                calls.append(payload);delta({'text_delta':'I will check tomorrow.'})
                return {'type':'result','text':'I will check tomorrow.'}
        pool.workers={'qwen':Worker()}
        app=CaptionServer(pool,'test-token')
        self.addAsyncCleanup(app.auto_notes.close)
        result=await app.composer.run(request(),lambda _:None)
        self.assertEqual(result['status'],'done')
        self.assertEqual(result['text'],'I will check tomorrow.')
        self.assertEqual(calls[0]['text'],'내일 확인하겠습니다.')
        self.assertEqual(calls[0]['language_name'],'Korean')
        self.assertEqual(calls[0]['target_language_name'],'English')
        self.assertFalse(app.busy)
