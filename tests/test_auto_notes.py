import asyncio
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary,SerializedMeetingLibrary,storage_call,LibraryError
from tests.test_server import FakeModels,until,packet
from tests.test_meetings import event

class Backend(FakeModels):
    def __init__(self):
        super().__init__();self.summary_entered=asyncio.Event();self.summary_release=asyncio.Event();self.block=False;self.fail=False;self.summary_calls=0;self.summary_cancelled=0
    async def prepare_summary(self):pass
    async def summarize(self,text,stage,**kwargs):
        self.summary_calls+=1;self.summary_entered.set()
        if self.block:
            try:await self.summary_release.wait()
            except asyncio.CancelledError:self.summary_cancelled+=1;raise
        if self.fail:raise RuntimeError('private input must not reach client errors')
        identity=re.search(r'\[(C\d+)\]',text)[1];english=kwargs.get('language')=='en'
        return {'type':'result','text':f"# Meeting result\n## Discussion\n- Confirmed result [{identity}]\n## {'Next Steps' if english else '다음 할 일'}\n- {'No confirmed next steps.' if english else '확인된 할 일 없음.'}"}

class AutoNotesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'store.sqlite3';self.library=await SerializedMeetingLibrary.create(self.path);self.backend=Backend();self.app=CaptionServer(self.backend,'test-token',library=self.library)
    async def asyncTearDown(self):
        await self.app.auto_notes.close();await self.library.close();self.tmp.cleanup()
    async def call(self,name,*args):return await storage_call(self.library,name,*args)
    async def fixture(self,identity='m',enabled=True,language='ko',text='Confirmed result'):
        await self.call('begin',identity,'session-'+identity,['ko','en']);await self.call('configure_auto_notes',identity,enabled,language)
        if text:await self.call('event',identity,{**event('source.final',text=text),'session_id':'session-'+identity})
        await self.call('finish',identity,True)
    async def state(self,identity='m'):return (await self.call('auto_notes_status',identity))['state']
    async def settled(self,state,identity='m'):
        async with asyncio.timeout(5):
            while await self.state(identity)!=state:await asyncio.sleep(.005)
    async def test_opt_in_only_completed_nonempty_and_citations_language_persist(self):
        await self.fixture(enabled=False);await self.fixture('empty',text='');await self.fixture('yes',language='en');self.app.auto_notes.kick();await self.settled('completed','yes')
        self.assertEqual(await self.state(),'off');self.assertEqual(await self.state('empty'),'skipped');self.assertEqual(self.backend.summary_calls,1)
        detail=await self.call('get','yes');self.assertIn('[C000002]',detail['notes']);self.assertEqual(detail['notes_format'],{'style':'topics','language':'en'});self.assertEqual(len(await self.call('notes_history','yes')),1)
    async def test_reconnect_cannot_reenable_cancelled_choice_or_queue_interrupted_meeting(self):
        await self.call('begin','m','session',['ko','en']);await self.call('configure_auto_notes','m',True,'ko');await self.app.auto_notes.cancel('m');await self.call('finish','m',False)
        await self.call('begin','m','again',['ko','en']);await self.call('configure_auto_notes','m',True,'en');await self.call('finish','m',True);self.app.auto_notes.kick();await asyncio.sleep(.03)
        self.assertEqual(await self.state(),'cancelled');self.assertEqual((await self.call('auto_notes_status','m'))['language'],'ko');self.assertEqual(self.backend.summary_calls,0)
    async def test_interruption_waits_for_reconnection_and_explicit_stop(self):
        await self.call('begin','m','session',['ko','en']);await self.call('configure_auto_notes','m',True,'ko');await self.call('event','m',event('source.final',text='Confirmed result'));await self.call('finish','m',False)
        self.app.auto_notes.kick();await asyncio.sleep(.03);self.assertEqual(await self.state(),'awaiting');self.assertEqual(self.backend.summary_calls,0)
        await self.call('begin','m','resumed',['ko','en']);await self.call('finish','m',True);self.app.auto_notes.kick();await self.settled('completed');self.assertEqual(self.backend.summary_calls,1)
    async def test_trash_cancels_queued_work_and_restore_requires_an_explicit_retry(self):
        await self.fixture();await self.call('set_trash','m',True);self.assertEqual(await self.state(),'cancelled');self.assertIsNone(await self.call('next_auto_notes'))
        await self.call('set_trash','m',False);self.assertEqual(await self.state(),'cancelled');self.assertIsNone(await self.call('next_auto_notes'))
        await self.call('retry_auto_notes','m');self.app.auto_notes.kick();await self.settled('completed')
    async def test_failed_retry_and_cancel_are_persistent_and_previous_notes_never_overwritten(self):
        await self.fixture();self.backend.fail=True;self.app.auto_notes.kick();await self.settled('failed');job=await self.call('auto_notes_status','m');self.assertNotIn('private input',job['error']);self.assertIsNone((await self.call('get','m'))['notes'])
        self.backend.fail=False;await self.call('retry_auto_notes','m');self.app.auto_notes.kick();await self.settled('completed')
        with self.assertRaises(LibraryError):await self.call('retry_auto_notes','m')
        await self.fixture('edited');await self.call('save_notes','edited','My manual notes',0);self.app.auto_notes.kick();await self.settled('skipped','edited');self.assertEqual((await self.call('get','edited'))['notes'],'My manual notes')
    async def test_live_preempts_model_and_job_resumes_after_live_finishes(self):
        await self.fixture();self.backend.block=True;self.app.auto_notes.kick();await self.backend.summary_entered.wait()
        async with serve(self.app.handle,'127.0.0.1',0) as server:
            port=server.sockets[0].getsockname()[1]
            async with connect(f'ws://127.0.0.1:{port}/ws') as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False}))
                while json.loads(await ws.recv())['type']!='session.ready':pass
                self.assertEqual(self.app.busy_reason,'meeting');self.assertEqual(self.backend.summary_cancelled,1);self.assertEqual(await self.state(),'queued')
                self.backend.block=False;await ws.send('{"type":"stop"}')
                async for raw in ws:pass
        await self.settled('completed');self.assertEqual(self.backend.summary_calls,2)
    async def test_cancel_running_and_simultaneous_preempt_does_not_resume_cancelled_job(self):
        await self.fixture();self.backend.block=True;self.app.auto_notes.kick();await self.backend.summary_entered.wait()
        await asyncio.gather(self.app.auto_notes.preempt(),self.app.auto_notes.cancel('m'));self.assertEqual(await self.state(),'cancelled');self.assertFalse(self.app.busy);self.assertEqual(self.backend.summary_cancelled,1)
        await asyncio.sleep(.02);self.assertEqual(self.backend.summary_calls,1)
    async def test_cancel_before_task_first_instruction_releases_model_gate(self):
        await self.fixture();self.app.busy=True;self.app.busy_reason='auto_summary';self.app.auto_notes.meeting_id='m';self.app.auto_notes.task=asyncio.create_task(asyncio.sleep(999))
        await self.app.auto_notes.preempt();self.assertFalse(self.app.busy);self.assertEqual(await self.state(),'queued')
    async def test_restart_requeues_unfinished_but_keeps_completed_commit(self):
        await self.fixture();await self.call('set_auto_notes_state','m','running');await self.fixture('done');await self.call('save_notes','done','Already committed',0);await self.call('set_auto_notes_state','done','running')
        await self.library.close();self.library=await SerializedMeetingLibrary.create(self.path);self.app.library=self.library
        self.assertEqual(await self.state(),'queued');self.assertEqual(await self.state('done'),'completed');self.app.auto_notes.kick();await self.settled('completed');self.assertEqual(self.backend.summary_calls,1)
    async def test_cancel_during_commit_drains_and_rolls_back_before_releasing_live_gate(self):
        await self.library.close();entered=threading.Event();release=threading.Event()
        class SlowStore(MeetingLibrary):
            def save_generated_notes(self,*args):
                value=super().save_generated_notes(*args);entered.set();release.wait(3);return value
        self.library=await SerializedMeetingLibrary.create(self.path,store_factory=SlowStore);self.app.library=self.library;await self.fixture();self.app.auto_notes.kick()
        await asyncio.to_thread(entered.wait,2);self.assertTrue(entered.is_set());cancel=asyncio.create_task(self.app.auto_notes.cancel('m'));await asyncio.sleep(.02);self.assertTrue(self.app.busy);self.assertFalse(cancel.done());release.set();await cancel
        self.assertFalse(self.app.busy);detail=await self.call('get','m');self.assertIsNone(detail['notes']);self.assertEqual(detail['notes_revision'],0);self.assertEqual(await self.call('notes_history','m'),[]);self.assertEqual(await self.state(),'cancelled')
    async def test_protocol_requires_saved_transcript_and_normal_stop_queues_only_opted_in(self):
        async with serve(self.app.handle,'127.0.0.1',0) as server:
            url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws'
            async with connect(url) as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'auto_notes':True}))
                self.assertEqual(json.loads(await ws.recv())['type'],'protocol.error')
            await until(lambda:not self.app.busy)
            self.assertEqual(await self.call('list',''),[])
            async with connect(url) as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'auto_notes':True,'meeting_id':'m'}))
                while json.loads(await ws.recv())['type']!='session.ready':pass
                for seq in range(10):await ws.send(json.dumps(packet(seq,seq*1600)))
                await ws.send('{"type":"stop"}')
                async for raw in ws:pass
            await self.settled('completed');self.assertIn('[C',(await self.call('get','m'))['notes'])
