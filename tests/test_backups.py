import asyncio,copy,hashlib,json,os,sqlite3,tempfile,unittest,uuid,threading
from unittest.mock import patch
from pathlib import Path
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.storage.backups import CHUNK,digest,check_manifest
from server.storage.annotations import empty_annotations
from server.intelligence.meeting_context import make_context
from tests.test_templates import CUSTOM
from tests.test_saved_questions import CONTENT
from server.storage.meetings import MeetingLibrary,SerializedMeetingLibrary,storage_call
from server.storage.archive import LibraryError
from server.transport.app import CaptionServer
from tests.test_meetings import event
from tests.test_snapshots import shot
from tests.test_server import FakeModels,until

def populate(store,name='a'):
    store.begin(name,'s-'+name,['ko','en']);store.event(name,{**event('source.final',text='বাংলা Khmer 크메르어 original',speaker_id=2,speaker_status='matched'),'session_id':'s-'+name});store.event(name,{**event('caption.final',translation='Translation',status='ok'),'session_id':'s-'+name})
    image=store.add_snapshot(name,'s-'+name,shot());store.finish(name,True)
    store.save_generated_notes(name,'회의록 [C000001] [S000001]',{'C000001':'বাংলা Khmer 크메르어 original','S000001':'screen evidence'},0)
    store.save_generated_notes(name,'다음 버전 [C000001]',{'C000001':'বাংলা Khmer 크메르어 original'},1)
    store.update_metadata(name,0,{'title':'검증 '+name,'folder':'Product','tags':['ASR'],'favorite':True})
    store.save_glossary(0,[{'term':'Whisper','translations':{'ko':'위스퍼'},'enabled':True}])
    annotation={**empty_annotations(),'revision':2,'raw_notes':'private memo','aliases':{'2':'연구자'},'bookmarks':['C000001']}
    with store.db:
        store.db.execute('INSERT OR REPLACE INTO meeting_annotations VALUES(?,?,?)',(name,2,json.dumps(annotation,ensure_ascii=False)))
        store.db.execute('INSERT INTO annotation_history VALUES(?,?,?)',(name,1,json.dumps({**annotation,'raw_notes':'previous memo'},ensure_ascii=False)))
    store.attach_context(name,make_context(True,'Reference context',[{'title':'Reference','text':'Not actual speech'}],store.glossary()))
    store.save_template(None,None,CUSTOM)
    store.save_saved_question('custom-'+uuid.uuid4().hex,0,CONTENT)
    store.save_preparation(None,None,{'title':'Next meeting','agenda':'Review next action','language':'ko','scheduled_at':None,'related_meeting_ids':[name]})
    store.save_question('q-'+name,[name],'What was said?','ko',{'found':True,'items':[{'text':'original statement','sources':[]}],'meetings':[]})
    store.begin('trash-'+name,'s-trash-'+name,['ko','en']);store.finish('trash-'+name,True);store.set_trash('trash-'+name,True)
    return image

def table_data(db):
    names=[r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%' AND name!='schema_migrations' ORDER BY name")]
    return {n:[tuple(r) for r in db.execute('SELECT * FROM "'+n+'" ORDER BY rowid')] for n in names}

def assert_context_rotation(case,actual,expected):
    # Physical archive data stays exact except a new internal recovery generation.
    # Check that exception explicitly instead of dropping the context table.
    expected_context={mid:json.loads(data) for mid,data in expected['meeting_contexts']}
    actual_context={mid:json.loads(data) for mid,data in actual['meeting_contexts']}
    case.assertEqual(set(actual_context),{row[0] for row in expected['meetings']})
    for mid,value in actual_context.items():
        case.assertEqual(value.get('version'),1);case.assertRegex(value.get('voice_epoch',''),'^[a-f0-9]{32}$')
        previous=expected_context.get(mid,make_context(False))
        if previous.get('version')==1:
            case.assertEqual(value['reference_context'],previous['reference_context']);case.assertEqual(value.get('personal_context'),previous.get('personal_context'))
            if previous.get('voice_epoch'):case.assertNotEqual(value['voice_epoch'],previous['voice_epoch'])
        else:case.assertEqual(value['reference_context'],previous);case.assertIsNone(value.get('personal_context'))
    normalized={**actual,'meeting_contexts':expected['meeting_contexts']}
    case.assertEqual(normalized,expected)

class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name);self.a=MeetingLibrary(root/'a/archive.sqlite3');self.b=MeetingLibrary(root/'b/archive.sqlite3');self.image=populate(self.a);populate(self.b,'old')
    def tearDown(self):self.a.close();self.b.close();self.tmp.cleanup()
    def test_whole_database_roundtrip_preserves_original_blobs_ids_history_and_recovery(self):
        original=table_data(self.a.db);old=table_data(self.b.db);backup=self.a.backup_create();preview=self.b.backup_inspect(backup['path'],backup['manifest']);self.assertEqual(preview['incoming']['counts']['screens'],1);self.assertEqual(preview['incoming']['counts']['versions'],2)
        result=self.b.backup_restore(backup['path'],backup['manifest'],preview['target_version']);actual=table_data(self.b.db)
        # Only the global glossary revision deliberately advances to reject stale clients.
        original['meeting_vocabulary'][0]=(1,2,original['meeting_vocabulary'][0][2]);assert_context_rotation(self,actual,original)
        self.assertEqual(self.b.get_snapshot('a',self.image['id'])['jpeg_base64'],self.a.get_snapshot('a',self.image['id'])['jpeg_base64']);self.assertEqual(self.b.get('a')['notes_revision'],2)
        recoveries=self.b.backup_recoveries();self.assertEqual(recoveries[0]['id'],result['recovery_id']);r=self.b.backup_recovery(result['recovery_id']);review=self.b.backup_inspect(r['path'],r['manifest']);self.b.backup_restore(r['path'],r['manifest'],review['target_version']);restored=table_data(self.b.db);old['meeting_vocabulary'][0]=(1,3,old['meeting_vocabulary'][0][2]);assert_context_rotation(self,restored,old)
    def test_corrupt_hash_unknown_schema_and_relations_leave_current_archive_intact(self):
        old=table_data(self.b.db);backup=self.a.backup_create();meta=backup['manifest'];bad={**meta,'sha256':'0'*64}
        with self.assertRaises(LibraryError):self.b.backup_inspect(backup['path'],bad)
        with sqlite3.connect(backup['path']) as db:db.execute('CREATE TRIGGER unexpected AFTER INSERT ON meetings BEGIN DELETE FROM captions;END;')
        changed={**meta,'sha256':digest(backup['path']),'bytes':Path(backup['path']).stat().st_size}
        with self.assertRaises(LibraryError):self.b.backup_inspect(backup['path'],changed)
        self.assertEqual(table_data(self.b.db),old);self.assertEqual(self.b.backup_recoveries(),[])
    def test_review_rejects_intervening_writes_and_recording(self):
        backup=self.a.backup_create();preview=self.b.backup_inspect(backup['path'],backup['manifest']);self.b.update_metadata('old',1,{'title':'Changed during review'});old=table_data(self.b.db)
        with self.assertRaises(LibraryError):self.b.backup_restore(backup['path'],backup['manifest'],preview['target_version'])
        self.assertEqual(table_data(self.b.db),old)
        self.b.begin('live','s-live',['ko','en'])
        with self.assertRaises(LibraryError):self.b.backup_create()
    def test_pending_auto_notes_resume_only_with_explicit_retry_and_glossary_cas_changes(self):
        with self.a.db:self.a.db.execute("INSERT INTO auto_notes_jobs VALUES('a','queued','ko',2,'',0,0)")
        backup=self.a.backup_create();p=self.b.backup_inspect(backup['path'],backup['manifest']);out=self.b.backup_restore(backup['path'],backup['manifest'],p['target_version']);self.assertEqual(out['paused_jobs'],1);self.assertEqual(self.b.auto_notes_status('a')['state'],'cancelled')
        with self.assertRaises(LibraryError):self.b.save_glossary(1,[])
    def test_online_snapshot_includes_committed_wal_and_excludes_uncommitted_changes(self):
        self.a.db.execute('PRAGMA journal_mode=WAL')
        other=sqlite3.connect(self.a.path)
        try:
            other.execute("UPDATE meetings SET title='WAL committed' WHERE id='a'");other.commit()
            other.execute("UPDATE meetings SET title='not committed' WHERE id='a'")
            backup=self.a.backup_create();preview=self.b.backup_inspect(backup['path'],backup['manifest']);self.b.backup_restore(backup['path'],backup['manifest'],preview['target_version'])
            self.assertEqual(self.b.get('a')['title'],'WAL committed')
        finally:other.rollback();other.close()
    def test_broken_foreign_keys_are_rejected_even_with_a_matching_hash(self):
        backup=self.a.backup_create();old=table_data(self.b.db)
        with sqlite3.connect(backup['path']) as db:db.execute("DELETE FROM sessions WHERE meeting_id='a'")
        manifest={**backup['manifest'],'sha256':digest(backup['path'])}
        with self.assertRaises(LibraryError):self.b.backup_inspect(backup['path'],manifest)
        self.assertEqual(table_data(self.b.db),old)
    def test_failure_before_replacement_keeps_current_data_and_a_recovery_copy(self):
        backup=self.a.backup_create();p=self.b.backup_inspect(backup['path'],backup['manifest']);old=table_data(self.b.db)
        with patch('server.storage.backups.shutil.copyfile',side_effect=OSError('disk full')):
            with self.assertRaises(LibraryError):self.b.backup_restore(backup['path'],backup['manifest'],p['target_version'])
        self.assertEqual(table_data(self.b.db),old);self.assertEqual(len(self.b.backup_recoveries()),1)
    def test_manifest_bounds_and_recovery_path_validation(self):
        backup=self.a.backup_create()
        for patch in [{'bytes':-1},{'bytes':True},{'version':True},{'created_at':float('nan')},{'sha256':'no'}]:
            with self.assertRaises(LibraryError):check_manifest({**backup['manifest'],**patch})
        with self.assertRaises(LibraryError):self.b.backup_recovery('../a/archive.sqlite3')
        self.assertEqual(os.stat(backup['path']).st_mode&0o777,0o600)

class BackupWireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.library=await SerializedMeetingLibrary.create(Path(self.tmp.name)/'archive.sqlite3');await self.library.call('begin','m','session',['ko','en']);await self.library.call('event','m',event('source.final',text='original'));await self.library.call('finish','m',True)
        self.app=CaptionServer(FakeModels(),'test-token',library=self.library);self.server=await serve(self.app.handle,'127.0.0.1',0,process_request=self.app.http,max_size=2*1024*1024);self.url=f'ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/library';self.headers={'Authorization':'Bearer test-token'}
    async def asyncTearDown(self):
        self.server.close();await self.server.wait_closed();await self.app.backups.close();await self.library.close();self.tmp.cleanup()
    async def rpc(self,value):
        async with connect(self.url,additional_headers=self.headers) as ws:await ws.send(json.dumps(value));return json.loads(await ws.recv())
    async def export(self):
        async with connect(self.url,additional_headers=self.headers) as ws:
            await ws.send('{"op":"backup_export"}');meta=json.loads(await ws.recv())['manifest'];data=b''
            while len(data)<meta['bytes']:
                block=await ws.recv();self.assertIsInstance(block,bytes);self.assertLessEqual(len(block),CHUNK);data+=block
            end=json.loads(await ws.recv());self.assertTrue(end['ok']);self.assertEqual(hashlib.sha256(data).hexdigest(),meta['sha256']);return meta,data
    async def inspect(self,meta,data):
        async with connect(self.url,additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'op':'backup_inspect','manifest':meta}));self.assertEqual(json.loads(await ws.recv())['type'],'backup.ready')
            for start in range(0,len(data),CHUNK):await ws.send(data[start:start+CHUNK])
            return json.loads(await ws.recv())
    async def test_download_review_confirm_restore_recovery_and_idempotent_receipt(self):
        meta,data=await self.export();self.assertEqual(meta['counts']['captions'],1);self.assertFalse(self.app.busy)
        await self.library.call('update_metadata','m',0,{'title':'later'})
        review=await self.inspect(meta,data);self.assertTrue(review['ok']);token=review['result']['restore_token'];before=await self.library.call('get','m')
        denied=await self.rpc({'op':'backup_restore','restore_token':token,'request_id':'r1','confirmed':False});self.assertFalse(denied['ok']);self.assertEqual((await self.library.call('get','m'))['title'],before['title'])
        value={'op':'backup_restore','restore_token':token,'request_id':'r1','confirmed':True};out=await self.rpc(value);self.assertTrue(out['ok']);self.assertEqual(out['result']['state'],'done');self.assertNotEqual((await self.library.call('get','m'))['title'],before['title'])
        self.assertEqual((await self.rpc(value))['result'],out['result']);self.assertEqual((await self.rpc({'op':'backup_status','request_id':'r1'}))['result']['state'],'done');self.assertEqual(len((await self.rpc({'op':'backup_recoveries'}))['result']['items']),1)
    async def test_failed_hash_disconnect_and_expiry_cleanup_without_changing_archive(self):
        meta,data=await self.export();bad={**meta,'sha256':'0'*64};self.assertFalse((await self.inspect(bad,data))['ok']);self.assertFalse(self.app.busy)
        async with connect(self.url,additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'op':'backup_inspect','manifest':meta}));await ws.recv();await ws.send(data[:100])
        await until(lambda:not self.app.busy);self.assertEqual(list((Path(self.tmp.name)/'transfers').glob('upload-*')),[])
        preview=(await self.inspect(meta,data))['result'];token=preview['restore_token'];self.app.backups.pending[token]['expires']=0
        out=await self.rpc({'op':'backup_restore','request_id':'expired','restore_token':token,'confirmed':True});self.assertFalse(out['ok']);await self.rpc({'op':'backup_discard','restore_token':token});self.assertNotIn(token,self.app.backups.pending)
    async def test_disconnect_during_commit_keeps_receipt_and_source_even_if_discard_is_requested(self):
        meta,data=await self.export();preview=(await self.inspect(meta,data))['result'];token=preview['restore_token'];entered=threading.Event();release=threading.Event();original=self.library.store.backup_restore
        def blocked(*args):entered.set();release.wait(5);return original(*args)
        self.library.store.backup_restore=blocked
        try:
            async with connect(self.url,additional_headers=self.headers) as ws:
                await ws.send(json.dumps({'op':'backup_restore','restore_token':token,'request_id':'lost-reply','confirmed':True}));self.assertTrue(await asyncio.to_thread(entered.wait,2))
                await self.rpc({'op':'backup_discard','restore_token':token});self.assertIn(token,self.app.backups.pending);self.assertTrue(Path(self.app.backups.pending[token]['path']).exists())
            release.set();await until(lambda:not self.app.busy)
            receipt=await self.rpc({'op':'backup_status','request_id':'lost-reply'});self.assertEqual(receipt['result']['state'],'done');self.assertNotIn(token,self.app.backups.pending)
        finally:release.set();self.library.store.backup_restore=original
    async def test_capture_busy_rejects_before_copy(self):
        self.app.busy=True
        try:self.assertFalse((await self.rpc({'op':'backup_export'}))['ok'])
        finally:self.app.busy=False
