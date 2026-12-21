import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from server.storage.meetings import MeetingLibrary,LibraryError,generate_notes
from server.storage.annotations import empty_annotations,change_annotations
from tests.test_meetings import event

class AnnotationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'archive.sqlite3';self.store=MeetingLibrary(self.path)
        self.store.begin('m','session',['ko','en'])
        for n in (1,2,3):
            self.store.event('m',event('source.final',utterance=str(n),text=f'original {n}',speaker_id=n,speaker_status='matched'))
            self.store.event('m',event('caption.final',utterance=str(n),translation=f'translation {n}',speaker_id=n,speaker_status='matched',status='ok'))
    async def asyncTearDown(self):self.store.close();self.tmp.cleanup()
    def change(self,**operation):return self.store.update_annotations('m',self.store.annotations('m')['revision'],operation)
    async def test_alias_merge_override_undo_preserve_raw_and_survive_restart(self):
        self.change(type='rename_speaker',speaker_id=1,name='민수')
        self.change(type='merge_speaker',from_id=3,into_id=1)
        self.change(type='assign_caption',caption_key='session:2',speaker_id=1)
        self.change(type='bookmark',caption_key='session:2',enabled=True)
        detail=self.store.get('m');self.assertEqual([c['effective_speaker_id'] for c in detail['captions']],[1,1,1]);self.assertEqual([c['speaker_id'] for c in detail['captions']],[1,2,3])
        self.assertEqual(detail['captions'][1]['speaker_name'],'민수');self.assertTrue(detail['captions'][1]['bookmarked'])
        for _ in range(2):self.change(type='undo')
        self.assertEqual([c['effective_speaker_id'] for c in self.store.get('m')['captions']],[1,2,1])
        self.store.close();self.store=MeetingLibrary(self.path)
        self.assertEqual(self.store.get('m')['captions'][2]['speaker_name'],'민수')
        self.assertEqual([c['text'] for c in self.store.get('m')['captions']],[f'original {n}' for n in (1,2,3)])
    async def test_stale_foreign_caption_and_merge_cycle_are_rejected_atomically(self):
        self.change(type='save_raw_notes',text='keep draft')
        with self.assertRaises(LibraryError):self.store.update_annotations('m',0,{'type':'save_raw_notes','text':'stale'})
        with self.assertRaises(LibraryError):self.change(type='assign_caption',caption_key='other:1',speaker_id=1)
        self.change(type='merge_speaker',from_id=3,into_id=1)
        with self.assertRaises(LibraryError):self.change(type='merge_speaker',from_id=1,into_id=3)
        self.assertEqual(self.store.annotations('m')['raw_notes'],'keep draft')
    async def test_personal_note_evidence_is_snapshotted_with_summary_and_searchable(self):
        self.change(type='save_raw_notes',text='내 메모: 다음 주 검증할 질문, 합의 아님')
        self.store.finish('m',True)
        calls=[]
        class Backend:
            async def prepare_summary(self):pass
            async def summarize(self,text,stage):
                calls.append(text)
                return {'type':'result','text':'\n'.join('### '+title+'\n- 개인 메모 확인 [N000001]' for title in ('요약','주요 논의','결정 사항','할 일','미정 사항'))}
        result=await generate_notes(self.store,Backend(),'m')
        self.assertIn('USER PERSONAL NOTE',calls[0]);self.assertEqual(result['note_sources']['N000001'],'내 메모: 다음 주 검증할 질문, 합의 아님')
        self.change(type='save_raw_notes',text='메모 편집 후')
        self.assertEqual(self.store.get('m')['note_sources']['N000001'],'내 메모: 다음 주 검증할 질문, 합의 아님')
        self.assertEqual(len(self.store.list('메모 편집 후')),1)
    async def test_undo_history_is_bounded_and_delete_cascades(self):
        for n in range(25):self.change(type='save_raw_notes',text=str(n))
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM annotation_history').fetchone()[0],20)
        self.store.finish('m',True);self.store.delete('m')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM meeting_annotations').fetchone()[0],0)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM annotation_history').fetchone()[0],0)

class ValidationTests(unittest.TestCase):
    def test_invalid_values_do_not_mutate_source(self):
        state=empty_annotations()
        for op in [{'type':'rename_speaker','speaker_id':True,'name':'bad'}, {'type':'rename_speaker','speaker_id':1,'name':'bad\nname'}, {'type':'save_raw_notes','text':'x'*50001}]:
            with self.assertRaises(ValueError):change_annotations(state,op,set())
        self.assertEqual(state,empty_annotations())

class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_saved_and_unsaved_metadata_use_same_revision_protocol(self):
        from websockets.asyncio.client import connect
        from websockets.asyncio.server import serve
        from server.transport.app import CaptionServer
        from tests.test_server import FakeModels,packet,until
        with tempfile.TemporaryDirectory() as directory:
            store=MeetingLibrary(Path(directory)/'library.sqlite3');app=CaptionServer(FakeModels(),'a'*32,library=store)
            server=await serve(app.handle,'127.0.0.1',0,process_request=app.http)
            url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}';headers={'Authorization':'Bearer '+'a'*32}
            try:
                for save in [False,True]:
                    async with connect(url+'/ws',additional_headers=headers) as live:
                        await live.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':save}))
                        while True:
                            ready=json.loads(await live.recv())
                            if ready['type']=='session.ready':break
                        request={'op':'update_annotations','expected_revision':0,'operation':{'type':'save_raw_notes','text':'live memo'}}
                        request.update({'meeting_id':ready['meeting_id']} if save else {'session_id':ready['session_id']})
                        async with connect(url+'/library',additional_headers=headers) as library:
                            await library.send(json.dumps(request));response=json.loads(await library.recv())
                        self.assertTrue(response['ok']);self.assertEqual(response['result']['raw_notes'],'live memo')
                        update=json.loads(await live.recv());self.assertEqual(update['type'],'meeting.annotations');self.assertEqual(update['annotations']['revision'],1)
                        async with connect(url+'/library',additional_headers=headers) as library:
                            await library.send(json.dumps(request));stale=json.loads(await library.recv())
                        self.assertFalse(stale['ok'])
                        await live.send('{"type":"stop"}')
                        async for raw in live:pass
                    await until(lambda:not app.busy)
            finally:server.close();await server.wait_closed();store.close()

class GeneratedMemoCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_commit_restores_notes_and_original_memo_sources(self):
        from server.storage.meetings import SerializedMeetingLibrary,storage_call
        import threading
        with tempfile.TemporaryDirectory() as directory:
            library=await SerializedMeetingLibrary.create(Path(directory)/'library.sqlite3')
            await storage_call(library,'begin','m','session',['ko','en'])
            await storage_call(library,'event','m',event('source.final',text='transcript'))
            await storage_call(library,'event','m',event('caption.final',translation='translation',status='ok'))
            await storage_call(library,'finish','m',True)
            await storage_call(library,'update_annotations','m',0,{'type':'save_raw_notes','text':'new memo'})
            await storage_call(library,'save_generated_notes','m','old summary [N000001]',{'N000001':'old memo'})
            entered=threading.Event();release=threading.Event();original=library.store.save_generated_notes
            def blocked(*args):
                result=original(*args);entered.set();release.wait(timeout=5);return result
            library.store.save_generated_notes=blocked
            class Backend:
                async def prepare_summary(self):pass
                async def summarize(self,text,stage):return {'type':'result','text':'\n'.join('### '+title+'\n- memo [N000001]' for title in ('요약','주요 논의','결정 사항','할 일','미정 사항'))}
            task=asyncio.create_task(generate_notes(library,Backend(),'m'))
            try:
                await asyncio.to_thread(entered.wait,3);self.assertTrue(entered.is_set());task.cancel();release.set()
                with self.assertRaises(asyncio.CancelledError):await task
                detail=await storage_call(library,'get','m');self.assertEqual(detail['notes'],'old summary [N000001]');self.assertEqual(detail['note_sources'],{'N000001':'old memo'})
                history=await storage_call(library,'notes_history','m');self.assertEqual(len(history),1)
                self.assertEqual((await storage_call(library,'notes_version','m',history[0]['id']))['note_sources'],{'N000001':'old memo'})
            finally:release.set();await library.close()
