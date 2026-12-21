import tempfile
from pathlib import Path
import unittest
from server.storage.meetings import MeetingLibrary,LibraryError
from tests.test_meetings import event

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'library.sqlite3';self.store=MeetingLibrary(self.path)
        for meeting,session,text in [('a','sa','A special needle in speech'),('b','sb','ОБСУЖДЕНИЕ ПРОЕКТА')]:
            self.store.begin(meeting,session,['ko','en'])
            self.store.event(meeting,{**event('source.final',text=text),'session_id':session})
            self.store.event(meeting,{**event('caption.final',translation='번역에서 찾기',status='ok'),'session_id':session})
            self.store.finish(meeting,True)
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def test_organization_filters_exact_search_hit_and_restart(self):
        self.store.update_metadata('a',0,{'title':'Captions review','folder':'Product','tags':['ASR','asr','Weekly'],'favorite':True})
        with self.assertRaises(LibraryError):self.store.update_metadata('a',0,{'title':'stale'})
        self.assertEqual(len(self.store.list('',{'folder':'Product','tag':'asr','favorite':True})),1)
        hit=self.store.list('NEEDLE')[0]['match'];self.assertEqual(hit['kind'],'transcript');self.assertTrue(hit['reference'].startswith('C'));self.assertIn('needle',hit['snippet'])
        self.assertEqual(self.store.list('번역에서')[0]['match']['kind'],'translation')
        self.assertEqual(len(self.store.list('обсуждение')),1)
        self.store.close();self.store=MeetingLibrary(self.path)
        self.assertEqual(self.store.get('a')['tags'],['ASR','Weekly']);self.assertTrue(self.store.get('a')['favorite'])
        self.assertEqual(self.store.catalog()['folders'],['Product'])
        self.store.save_notes('a','x'*1000+'needle at end')
        self.assertLessEqual(len(self.store.list('needle at end')[0]['notes']),180)
        self.assertTrue(self.store.get('a')['notes'].endswith('needle at end'))
        start=self.store.get('a')['started_at']
        with self.store.db:self.store.db.execute('UPDATE meetings SET started_at=? WHERE id=?',(start+3600,'b'))
        self.assertEqual([r['id'] for r in self.store.list('',{'date_from':start+1,'date_to':start+3601})],['b'])
        self.assertEqual([r['id'] for r in self.store.list('',{'sort':'oldest'})],['a','b'])
    def test_history_restore_keeps_memo_evidence_and_rejects_stale_or_foreign_restore(self):
        first=self.store.save_generated_notes('a','first [N000001]',{'N000001':'old memo'},0)
        self.store.save_generated_notes('a','second [N000001]',{'N000001':'new memo'},1)
        version=self.store.notes_history('a')[-1];restored=self.store.restore_version('a',version['id'],2)
        self.assertEqual(restored['notes'],'first [N000001]');self.assertEqual(restored['note_sources'],{'N000001':'old memo'});self.assertEqual(restored['notes_revision'],3)
        self.assertEqual(len(self.store.notes_history('a')),3)
        with self.assertRaises(LibraryError):self.store.restore_version('a',version['id'],2)
        with self.assertRaises(LibraryError):self.store.restore_version('b',version['id'],0)
        self.assertEqual([c['text'] for c in restored['captions']],['A special needle in speech'])
    def test_trash_restore_preserves_data_and_only_permanent_delete_cascades(self):
        self.store.save_notes('a','kept summary');self.store.update_annotations('a',0,{'type':'save_raw_notes','text':'kept memo'})
        self.store.set_trash('a',True);self.assertEqual([r['id'] for r in self.store.list()],['b']);self.assertEqual(self.store.list('',{'trash':True})[0]['id'],'a')
        with self.assertRaises(LibraryError):self.store.save_notes('a','bad')
        self.store.set_trash('a',False);self.assertEqual(self.store.get('a')['annotations']['raw_notes'],'kept memo')
        self.assertEqual(len(self.store.notes_history('a')),1)
        self.store.set_trash('a',True);self.store.delete('a');self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM notes_versions WHERE meeting_id=?',('a',)).fetchone()[0],0)
    def test_history_limit_bad_filters_and_bad_metadata(self):
        for n in range(34):self.store.save_notes('a',str(n))
        self.assertEqual(len(self.store.notes_history('a')),30)
        for filters in [{'sort':'sql'},{'favorite':1},{'date_from':float('nan')},{'date_from':2,'date_to':1}]:
            with self.assertRaises(LibraryError):self.store.list('',filters)
        for patch in [{'title':''},{'tags':['x']*21},{'favorite':1},{'title':'bad\nname'}]:
            with self.assertRaises(LibraryError):self.store.update_metadata('a',0,patch)

class ArchiveTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_collection_and_version_management_over_authenticated_rpc(self):
        import json
        from websockets.asyncio.client import connect
        from websockets.asyncio.server import serve
        from server.transport.app import CaptionServer
        from tests.test_server import FakeModels
        with tempfile.TemporaryDirectory() as directory:
            store=MeetingLibrary(Path(directory)/'library.sqlite3');store.begin('m','s',['ko','en']);store.finish('m',True)
            store.save_generated_notes('m','first [N000001]',{'N000001':'old memo'});store.save_notes('m','second [N000001]')
            app=CaptionServer(FakeModels(),'a'*32,library=store);server=await serve(app.handle,'127.0.0.1',0,process_request=app.http)
            url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/library'
            async def request(op,**payload):
                async with connect(url,additional_headers={'Authorization':'Bearer '+'a'*32}) as ws:
                    await ws.send(json.dumps({'op':op,**payload}));response=json.loads(await ws.recv());self.assertTrue(response['ok'],response);return response['result']
            try:
                await request('update_metadata',meeting_id='m',expected_revision=0,patch={'folder':'Product','favorite':True})
                self.assertEqual((await request('catalog'))['folders'],['Product'])
                self.assertEqual(len(await request('list',filters={'favorite':True})),1)
                history=await request('notes_history',meeting_id='m');first=history[-1]['id']
                self.assertEqual((await request('notes_version',meeting_id='m',version_id=first))['notes'],'first [N000001]')
                restored=await request('restore_version',meeting_id='m',version_id=first,expected_revision=2)
                self.assertEqual(restored['notes_revision'],3);self.assertEqual(restored['note_sources'],{'N000001':'old memo'})
                await request('trash',meeting_id='m');self.assertEqual(await request('list'),[])
                self.assertEqual(len(await request('list',filters={'trash':True})),1)
                await request('restore_trash',meeting_id='m');self.assertEqual(len(await request('list')),1)
            finally:server.close();await server.wait_closed();store.close()
