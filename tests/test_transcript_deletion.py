import asyncio,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus
from server.storage.meetings import MeetingLibrary,LibraryError
from server.transport.app import CaptionServer
from tests.test_meetings import event
from tests.test_server import FakeModels

class SelectedTranscriptTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'archive.sqlite3';self.store=MeetingLibrary(self.path)
  for mid,sid in [('chosen','session'),('other','other-session')]:
   self.store.begin(mid,sid,['ko','en'])
   for i in range(3):
    for kind,values in [('source.final',{'text':('SECRET_ONLY' if i==1 and mid=='chosen' else f'KEEP {mid} {i}')}),('caption.final',{'translation':f'TRANSLATION {mid} {i}','status':'ok'})]:self.store.event(mid,{**event(kind,utterance='u'+str(i),start=i*16000,**values),'session_id':sid,'speaker_id':i+1})
   self.store.finish(mid,True)
  self.caption=self.store.get('chosen')['captions'][1]
 def tearDown(self):self.store.close();self.tmp.cleanup()
 def select(self):return self.store.transcript_delete_preview('chosen',[self.caption['id']])
 def delete(self):return self.store.transcript_delete('chosen',[self.caption['id']],self.select()['version'])
 def tables(self):return {r[0]:[tuple(x) for x in self.store.db.execute('SELECT * FROM "'+r[0]+'" ORDER BY rowid')] for r in self.store.db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%' AND name!='schema_migrations' ORDER BY name")}
 def test_preview_never_writes_and_scopes_only_selected_utterance(self):
  before=self.tables();p=self.select();self.assertEqual(p['caption_count'],1);self.assertEqual(p['remaining_count'],2);self.assertEqual(p['items'][0]['text'],'SECRET_ONLY');self.assertEqual(self.tables(),before)
  for ids in [[],[self.caption['id']]*2,['C999999'],['bad'],[1],None,['C000001']*201]:
   with self.assertRaises(LibraryError):self.store.transcript_delete_preview('chosen',ids)
  foreign=self.store.get('other')['captions'][0]['id']
  with self.assertRaises(LibraryError):self.store.transcript_delete_preview('chosen',[foreign])
 def test_keeps_remaining_sources_notes_versions_memo_images_and_other_meeting(self):
  self.store.save_notes('chosen','KEEP NOTES ['+self.caption['id']+']',0);self.store.update_annotations('chosen',0,{'type':'save_raw_notes','text':'KEEP MEMO'})
  self.store.update_annotations('chosen',1,{'type':'bookmark','caption_key':self.caption['key'],'enabled':True})
  keep=self.store.get('chosen')['captions'][0];self.store.update_annotations('chosen',2,{'type':'bookmark','caption_key':keep['key'],'enabled':True})
  self.store.update_annotations('chosen',3,{'type':'assign_caption','caption_key':self.caption['key'],'speaker_id':99})
  with self.store.db:self.store.db.execute('INSERT INTO snapshots(meeting_id,session_id,capture_id,captured_at,elapsed_ms,app_name,window_title,ocr_text,width,height,jpeg,thumbnail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('chosen','session','screen',1.,0,'Test','Keep','KEEP SCREEN TEXT',1,1,b'KEEP JPEG',b'KEEP THUMB'))
  before=self.tables();other=self.store.get('other');result=self.delete();after=self.store.get('chosen');self.assertEqual(result['deleted_count'],1);self.assertEqual([c['id'] for c in after['captions']],[keep['id'],self.store.get('chosen')['captions'][1]['id']]);self.assertEqual(after['caption_count'],2)
  self.assertEqual(after['notes'],'KEEP NOTES ['+self.caption['id']+']');self.assertEqual(after['annotations']['raw_notes'],'KEEP MEMO');self.assertEqual(after['annotations']['bookmarks'],[keep['key']]);self.assertNotIn(self.caption['key'],after['annotations']['overrides']);self.assertEqual(after['transcript_storage']['next_speaker_number'],100)
  self.assertEqual(self.store.get('other'),other);self.assertEqual(self.tables()['notes_versions'],before['notes_versions']);self.assertEqual(self.tables()['snapshots'],before['snapshots']);self.assertEqual(after['metadata_revision'],other['metadata_revision'])
  for row in self.store.db.execute('SELECT data FROM annotation_history WHERE meeting_id=?',('chosen',)):self.assertNotIn(self.caption['key'],row[0])
  self.assertNotIn(b'SECRET_ONLY',self.path.read_bytes());self.assertNotIn(b'TRANSLATION chosen 1',self.path.read_bytes());self.assertFalse(self.store.retention_path.exists())
 def test_deletes_related_question_turns_and_briefs_but_not_user_agenda(self):
  self.store.save_question('mixed',['chosen','other'],'question','en',{'found':True,'items':[{'text':'SECRET_ONLY'}]});self.store.save_question('keep',['other'],'other','en',{'found':True,'items':[]})
  self.store.save_preparation('prep',0,{'title':'Plan','agenda':'KEEP AGENDA','language':'ko','scheduled_at':None,'related_meeting_ids':['chosen']})
  with self.store.db:self.store.db.execute('UPDATE meeting_preparations SET brief=? WHERE id=?',(json.dumps({'items':['SECRET_ONLY']}),'prep'))
  self.delete();self.assertEqual(self.store.question_history(['chosen'])['items'],[]);self.assertEqual(self.store.db.execute('SELECT id FROM meeting_questions').fetchone()[0],'keep');p=self.store.get_preparation('prep');self.assertEqual(p['agenda'],'KEEP AGENDA');self.assertIsNone(p['brief']);self.assertNotIn(b'SECRET_ONLY',self.path.read_bytes())
 def test_cas_busy_trash_and_transaction_rollback(self):
  p=self.select();self.store.update_metadata('other',0,{'title':'Other edit'})
  with self.assertRaises(LibraryError):self.store.transcript_delete('chosen',[self.caption['id']],p['version'])
  p=self.select();before=self.tables()
  with patch.object(self.store,'notice',side_effect=RuntimeError('storage failure')):
   with self.assertRaises(RuntimeError):self.store.transcript_delete('chosen',[self.caption['id']],p['version'])
  self.assertEqual(self.tables(),before)
  self.store.set_trash('chosen',True)
  with self.assertRaises(LibraryError):self.select()
  self.store.set_trash('chosen',False)
  with self.store.db:self.store.db.execute("UPDATE meetings SET status='recording' WHERE id='chosen'")
  with self.assertRaises(LibraryError):self.select()
 def test_partial_invalidation_no_false_eviction_and_late_events_cannot_recreate(self):
  kept=self.store.get('chosen')['captions'][0];keys=[kept['key'],self.caption['key'],'session:future']
  self.assertEqual(self.store.retention_read_state(['session'],keys)['retired_caption_keys'],[])
  version=self.store.retention_read_state()['source_version'];self.delete();state=self.store.retention_read_state(['session'],keys)
  self.assertEqual(state['retired_session_ids'],[]);self.assertEqual(state['retired_caption_keys'],[self.caption['key'],'session:future']);self.assertNotEqual(state['source_version'],version);self.assertNotIn('SECRET_ONLY',json.dumps(state))
  self.store.event('chosen',event('source.final',utterance='u1',text='SECRET_ONLY'));self.assertEqual(self.store.get('chosen')['caption_count'],2)
  self.store.close();self.store=MeetingLibrary(self.path);self.assertEqual(self.store.retention_read_state(['session'],keys)['retired_caption_keys'],[self.caption['key'],'session:future'])
  with self.store.db:self.store.db.execute("UPDATE meetings SET status='interrupted' WHERE id='chosen'")
  self.store.begin('chosen','resumed',['ko','en']);self.store.event('chosen',{**event('source.final',text='NEW SOURCE'),'session_id':'resumed','speaker_id':4});self.assertEqual(self.store.get('chosen')['caption_count'],3);self.assertEqual(self.store.retention_read_state(['resumed'],['resumed:u'])['retired_caption_keys'],[])
 def test_multiple_deletions_increment_source_revision_and_full_retention_still_works(self):
  self.delete();self.assertEqual(self.store.transcript_storage('chosen')['revision'],1);c=self.store.get('chosen')['captions'][0];p=self.store.transcript_delete_preview('chosen',[c['id']]);self.store.transcript_delete('chosen',[c['id']],p['version']);self.assertEqual(self.store.transcript_storage('chosen')['revision'],2)
  p=self.store.retention_preview(1)
  with patch('server.storage.retention.time.time',return_value=1_000_000_000):self.store._erase_transcripts(['chosen'],1_000_000_000)
  self.assertEqual(self.store.transcript_storage('chosen')['revision'],3);self.assertEqual(self.store.get('chosen')['captions'],[]);self.assertEqual(self.store.retention_read_state(['session'])['retired_session_ids'],['session'])

class SelectedTranscriptWireTests(unittest.IsolatedAsyncioTestCase):
 async def test_authenticated_preview_confirmation_receipt_busy_expiry_and_reopen(self):
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)/'archive.sqlite3';store=MeetingLibrary(path);store.begin('wire','session',['ko','en'])
   for i in range(3):store.event('wire',event('source.final',utterance='u'+str(i),text='WIRE '+str(i),speaker_id=i+1))
   store.finish('wire',False);caption=store.get('wire')['captions'][1];app=CaptionServer(FakeModels(),'w'*32,library=store)
   try:
    async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as listener:
     uri=f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/library"
     async def rpc(op,**v):
      async with connect(uri,additional_headers={'Authorization':'Bearer '+'w'*32}) as socket:
       await socket.send(json.dumps({'op':op,**v}));return json.loads(await socket.recv())
     with self.assertRaises(InvalidStatus):await connect(uri)
     p=(await rpc('transcript_delete_preview',meeting_id='wire',caption_ids=[caption['id']]))['result'];token=p['review_token']
     self.assertFalse((await rpc('transcript_delete_confirm',review_token=token,confirmed=False))['ok']);self.assertEqual(store.get('wire')['caption_count'],3)
     app.busy=True;self.assertFalse((await rpc('transcript_delete_confirm',review_token=token,confirmed=True))['ok']);app.busy=False
     result=await rpc('transcript_delete_confirm',review_token=token,confirmed=True);self.assertTrue(result['ok']);self.assertEqual(result['result']['meeting']['caption_count'],2)
     retried=await rpc('transcript_delete_confirm',review_token=token,confirmed=True);self.assertEqual(retried['result'],result['result']);self.assertNotEqual(retried['request_id'],result['request_id'])
     self.assertNotIn('WIRE 1',json.dumps(app.transcript_deletion.reviews));self.assertEqual((await rpc('list',query='WIRE 1'))['result'],[])
     state=(await rpc('retention_touch',session_ids=['session'],caption_keys=[caption['key']]))['result'];self.assertEqual(state['retired_caption_keys'],[caption['key']])
     app.transcript_deletion.reviews[token]['expires']=0;self.assertFalse((await rpc('transcript_delete_confirm',review_token=token,confirmed=True))['ok'])
   finally:await app.retention.close();await app.auto_notes.close();store.close()
   store=MeetingLibrary(path)
   try:self.assertEqual(store.get('wire')['caption_count'],2)
   finally:store.close()
