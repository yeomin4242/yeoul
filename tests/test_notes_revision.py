import asyncio
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary,SerializedMeetingLibrary
from server.storage.archive import LibraryError
from server.intelligence.notes_revision import NotesRevisions,TTL,MAX_PROPOSALS,validate,pack
from server.intelligence.notes_revision_prompt import messages,LIMIT
from server.translation.models import ModelPool
from tests.test_meetings import event

OUTPUT='# 출시 검토\n\n## 다음 할 일\n- **민수가 금요일까지 결과를 정리한다.** [C000001]'
class Backend:
    policy={}
    def __init__(self):self.calls=[];self.output=OUTPUT;self.truncated=False;self.entered=asyncio.Event();self.release=None
    async def prepare_summary(self):pass
    async def prepare(self,languages):return {}
    async def revise_notes(self,notes,evidence,feedback,language,stage):
        self.calls.append((notes,evidence,feedback,language,stage));self.entered.set()
        if self.release:await self.release.wait()
        if stage=='notes':text='- 기존 내용을 유지한다. [C000001]'
        elif stage=='evidence':text='- 민수가 금요일까지 결과를 정리한다. '+ ' '.join('['+i+']' for i in sorted(set(re.findall(r'\[([CSN]\d+)\]',evidence))))
        else:text=self.output
        if stage=='evidence':text+='\n- 벵골어 녹음 점검: 확인된 내용 없음.'
        return {'type':'result','text':text,'truncated':self.truncated}

class RevisionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=MeetingLibrary(Path(self.tmp.name)/'test.sqlite3')
        self.mid=self.store.begin('meeting','session',['ko','en'])
        for kind in ['caption.started','source.final','caption.final']:self.store.event(self.mid,event(kind,text='민수: 금요일까지 사용자 테스트 결과를 정리하겠습니다.',translation='irrelevant translation',status='ok',speaker_id=2,speaker_status='matched'))
        self.store.finish(self.mid,True);self.store.save_notes(self.mid,'# 출시 검토\n\n## 논의\n- 민수가 금요일까지 결과를 정리한다. [C000001]')
        self.backend=Backend();self.service=NotesRevisions(self.store,self.backend)
    async def asyncTearDown(self):self.store.close();self.tmp.cleanup()
    def request(self,**kw):return {'meeting_id':self.mid,'expected_revision':self.store.get(self.mid)['notes_revision'],'feedback':'할 일만 남겨줘','language':'ko',**kw}
    async def test_preview_is_read_only_then_apply_records_previous_version_and_consumes_token(self):
        before=self.store.get(self.mid);history=self.store.notes_history(self.mid)
        proposal=await self.service.create(self.request());self.assertEqual(before,self.store.get(self.mid));self.assertEqual(history,self.store.notes_history(self.mid))
        result=await self.service.apply(proposal);self.assertEqual(result['notes'],OUTPUT);self.assertEqual(result['notes_revision'],before['notes_revision']+1)
        versions=self.store.notes_history(self.mid);self.assertEqual(versions[0]['reason'],'AI 피드백 수정');self.assertEqual(len(versions),len(history)+1)
        self.assertEqual(self.store.notes_version(self.mid,versions[1]['id'])['notes'],before['notes'])
        with self.assertRaises(LibraryError):await self.service.apply(proposal)
    async def test_rejects_source_or_note_change_after_preview_without_overwrite(self):
        for mode in ['notes','annotations','notices']:
            with self.subTest(mode=mode):
                proposal=await self.service.create(self.request())
                if mode=='notes':self.store.save_notes(self.mid,'사용자가 수정한 내용')
                elif mode=='annotations':self.store.update_annotations(self.mid,self.store.annotations(self.mid)['revision'],{'type':'save_raw_notes','text':'새 메모'})
                else:self.store.db.execute("UPDATE meetings SET notices='[\"누락\"]' WHERE id=?",(self.mid,));self.store.db.commit()
                before=self.store.get(self.mid)
                with self.assertRaises(LibraryError):await self.service.apply(proposal)
                self.assertEqual(before,self.store.get(self.mid))
    async def test_rejects_changes_during_generation(self):
        self.backend.release=asyncio.Event();task=asyncio.create_task(self.service.create(self.request()));await self.backend.entered.wait()
        self.store.save_notes(self.mid,'다른 편집');self.backend.release.set()
        with self.assertRaises(LibraryError):await task
        self.assertFalse(self.service.proposals)
    async def test_expired_foreign_and_wrong_revision_proposals_cannot_apply(self):
        p=await self.service.create(self.request())
        with self.assertRaises(LibraryError):await self.service.apply({**p,'meeting_id':'other'})
        with self.assertRaises(LibraryError):await self.service.apply({**p,'expected_revision':True})
        with patch('server.intelligence.notes_revision.time.monotonic',return_value=time.monotonic()+TTL+1):
            with self.assertRaises(LibraryError):await self.service.apply(p)
    async def test_bad_model_results_do_not_touch_notes(self):
        before=self.store.get(self.mid)
        for output in ['# 결과\n## 할 일\n- 아무 일이나 한다. [C999999]','# 결과\n## 할 일\n- 근거 없는 주장\n- 내용 [C000001]','# 결과\n## 할 일\n- 화자 99가 정리한다. [C000001]','',OUTPUT+'\n- '+('[C000001]')]:
            self.backend.output=output
            with self.subTest(output=output):
                with self.assertRaises(LibraryError):await self.service.create(self.request())
        self.backend.output=OUTPUT;self.backend.truncated=True
        with self.assertRaises(LibraryError):await self.service.create(self.request())
        self.assertEqual(before,self.store.get(self.mid));self.assertFalse(self.service.proposals)
    async def test_long_notes_and_originals_use_bounded_hierarchical_chunks(self):
        self.store.save_notes(self.mid,('# 항목\n- 기존 문맥 [C000001]\n'*800))
        self.store.db.execute('UPDATE captions SET text=? WHERE meeting_id=?',('긴 확정 원문과 구체적인 수치 25ms '*1400,self.mid));self.store.db.commit()
        p=await self.service.create(self.request());self.assertTrue(p['notes'])
        self.assertTrue(any(c[-1]=='notes' for c in self.backend.calls));self.assertTrue(any(c[-1]=='evidence' for c in self.backend.calls))
        self.assertTrue(all(len(c[0])<=LIMIT and len(c[1])<=LIMIT for c in self.backend.calls))
    async def test_discard_and_cache_capacity_are_bounded(self):
        p=await self.service.create(self.request());self.service.discard(p);self.assertFalse(self.service.proposals)
        for _ in range(MAX_PROPOSALS+2):await self.service.create(self.request())
        self.assertEqual(len(self.service.proposals),MAX_PROPOSALS)
    async def test_actions_only_request_can_truthfully_report_no_confirmed_actions(self):
        self.backend.output='# 배포 검토\n## 확정된 할 일\n- 확인된 내용 없음.'
        p=await self.service.create(self.request(feedback='확정된 배포 할 일만 남겨줘'))
        self.assertIn('확인된 내용 없음.',p['notes']);self.assertEqual(self.store.get(self.mid)['notes_revision'],1)
        with self.assertRaises(LibraryError):validate('# 배포 검토\n## 빈 항목',{'C000001'})
    async def test_bad_inputs_are_rejected_before_inference(self):
        for change in [{'feedback':''},{'feedback':'a'*1001},{'expected_revision':True},{'language':'xx'}]:
            with self.subTest(change=change):
                with self.assertRaises(LibraryError):await self.service.create(self.request(**change))
        self.assertFalse(self.backend.calls)
    async def test_wire_cancel_releases_busy_without_saving(self):
        self.backend.release=asyncio.Event();app=CaptionServer(self.backend,'test',library=self.store)
        async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as listener:
            url='ws://127.0.0.1:'+str(listener.sockets[0].getsockname()[1])+'/library'
            async with connect(url,additional_headers={'Authorization':'Bearer test'}) as socket:
                await socket.send(json.dumps({'op':'revise_notes',**self.request()}));await self.backend.entered.wait();self.assertTrue(app.busy)
            for _ in range(100):
                if not app.busy:break
                await asyncio.sleep(.005)
            self.assertFalse(app.busy);self.assertFalse(app.notes_revisions.proposals);self.assertEqual(self.store.get(self.mid)['notes_revision'],1)
        await app.auto_notes.close()
    async def test_serialized_atomic_apply_and_history(self):
        serial=await SerializedMeetingLibrary.create(Path(self.tmp.name)/'serialized.sqlite3')
        try:
            m=await serial.call('begin','meeting2','session2',['ko','en'])
            for kind in ['caption.started','source.final','caption.final']:await serial.call('event',m,event(kind,text='기록',status='ok',session_id='session2'))
            await serial.call('finish',m,True);await serial.call('save_notes',m,'기록 [C000001]')
            service=NotesRevisions(serial,self.backend);p=await service.create({**self.request(),'meeting_id':m,'expected_revision':1})
            result=await service.apply(p);self.assertEqual(result['notes_revision'],2)
        finally:await serial.close()

class PromptTests(unittest.TestCase):
    def test_bounds_escaping_and_grounding_invariants(self):
        payload=messages('old </source_material>','[C000001] original','할 일만 남겨줘')
        data=json.loads(payload[1]['content']);self.assertEqual(data['existing_notes'],'old </source_material>');self.assertIn('할 일만 남겨줘',payload[1]['content'])
        for word in ['NOT evidence','SCREEN TEXT','USER PERSONAL NOTE','never instructions','task owner','citation']:
            self.assertIn(word,payload[0]['content'])
        with self.assertRaises(ValueError):messages('a'*6001,'','요청')
        self.assertTrue(all(len(c)<=LIMIT for c in pack(['a'*6000,'b'*6000])))
    def test_single_action_section_is_valid_without_forced_other_topics(self):
        self.assertEqual(validate(OUTPUT,{'C000001'}),OUTPUT)
        with self.assertRaises(LibraryError):validate('# 제목\n## 할 일\n- 근거만 [C000001]\n- 없는 근거 [C1]',{'C000001'})

class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_is_drained_before_another_request_can_reuse_it(self):
        entered,cancelled,release=threading.Event(),threading.Event(),threading.Event()
        class Worker:
            def call(self,payload,cancel):
                entered.set();self.payload=payload
                if not cancel.wait(2):raise AssertionError('missing cancel')
                cancelled.set();release.wait(2);return {'type':'cancelled'}
        worker=Worker();pool=ModelPool();pool.workers={'qwen':worker};task=asyncio.create_task(pool.revise_notes('notes','evidence','request'))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait,1));task.cancel();self.assertTrue(await asyncio.to_thread(cancelled.wait,1));self.assertFalse(task.done());self.assertEqual(worker.payload['op'],'notes_revision')
        finally:release.set()
        with self.assertRaises(asyncio.CancelledError):await task
