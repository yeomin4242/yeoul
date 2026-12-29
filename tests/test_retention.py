import asyncio,copy,json,os,tempfile,time,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from server.storage.meetings import MeetingLibrary,LibraryError
from server.storage.retention import DAY,COOLDOWN,NOTICE,RetentionControls
from server.storage.annotations import empty_annotations
from server.transport.app import CaptionServer
from server.speakers.continuity import VoiceContinuity
from server.speakers.voice_recovery import VoiceRecovery
from server.speakers.speakers import SpeakerRegistry
from tests.test_server import FakeModels
from tests.test_meetings import event

BASE=1_000_000_000
class RetentionStoreTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'meetings.sqlite3';self.store=MeetingLibrary(self.path);self.clock=patch('server.storage.retention.time.time',return_value=BASE);self.now=self.clock.start()
 def tearDown(self):self.store.close();self.clock.stop();self.tmp.cleanup()
 def add(self,identity='old',ended=BASE-40*DAY,status='completed',speaker=10):
  session='session-'+identity;self.store.begin(identity,session,['ko','en'])
  for kind,values in [('caption.started',{}),('source.final',{'text':'SOURCE-UNIQUE-'+identity}),('caption.final',{'text':'SOURCE-UNIQUE-'+identity,'translation':'TRANSLATION-'+identity,'status':'ok'})]:self.store.event(identity,{**event(kind,**values),'session_id':session,'speaker_id':speaker})
  self.store.finish(identity,True)
  with self.store.db:self.store.db.execute('UPDATE meetings SET ended_at=?,status=? WHERE id=?',(ended,status,identity))
  return self.store.get(identity)
 def enable(self,period=30):
  p=self.store.retention_preview(period);return self.store.retention_configure(period,p['policy']['revision'],p['version'],True)
 def mature(self):self.now.return_value=BASE+COOLDOWN
 def tables(self):return {r[0]:[tuple(x) for x in self.store.db.execute('SELECT * FROM "'+r[0]+'" ORDER BY rowid')] for r in self.store.db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE '%_fts%' AND name!='schema_migrations' ORDER BY name")}
 def test_default_off_creates_no_policy_or_rows_and_never_erases(self):
  self.add();before=self.tables();self.assertIsNone(self.store.retention_policy()['days']);self.assertFalse(self.store.retention_path.exists());self.assertEqual(self.store.retention_sweep()['meetings'],0);self.assertEqual(self.tables(),before);self.assertFalse(self.store.retention_path.exists());self.assertEqual(len(before),26);self.assertTrue(all(not before[name] for name in ('review_gaps','review_translations','offline_recoveries','retranscribe_backups','voice_profiles')))
 def test_review_is_paged_and_configure_requires_confirmation_and_unchanged_archive(self):
  self.add();p=self.store.retention_preview(30);self.assertEqual(p['meeting_count'],1);self.assertEqual(p['items'][0]['id'],'old')
  with self.assertRaises(LibraryError):self.store.retention_configure(30,0,p['version'],False)
  self.store.update_metadata('old',0,{'title':'changed'})
  with self.assertRaises(LibraryError):self.store.retention_configure(30,0,p['version'],True)
  value=self.enable();self.assertEqual(value['active_at'],BASE+COOLDOWN);self.assertEqual(self.store.retention_path.stat().st_mode&0o777,0o600)
 def test_exact_cooldown_and_age_boundaries_recording_and_unfinished_meetings(self):
  self.add('old');self.add('boundary',BASE+COOLDOWN-30*DAY);self.add('recording',BASE-100*DAY,'recording');self.add('interrupted',BASE-40*DAY,'interrupted');self.enable()
  self.now.return_value=BASE+COOLDOWN-1;self.assertEqual(self.store.retention_sweep()['meetings'],0)
  self.mature();result=self.store.retention_sweep();self.assertEqual(set(result['meeting_ids']),{'old','interrupted'});self.assertEqual(self.store.get('boundary')['caption_count'],1);self.assertEqual(self.store.get('recording')['caption_count'],1)
 def test_off_cancel_and_period_change_restart_cooldown_without_same_period_reset(self):
  self.add();one=self.enable(1);self.now.return_value=BASE+DAY;self.assertEqual(self.enable(1),one);two=self.enable(7);self.assertEqual(two['active_at'],BASE+DAY+COOLDOWN);off=self.enable(None);self.assertIsNone(off['active_at']);self.now.return_value=BASE+100*DAY;self.assertEqual(self.store.retention_sweep()['meetings'],0)
 def test_invalid_values_corrupt_file_and_clock_rollback_fail_without_erasing(self):
  self.add()
  for invalid in [True,0,-1,31,'30',float('nan')]:
   with self.assertRaises(LibraryError):self.store.retention_preview(invalid)
  self.enable();self.now.return_value=BASE-DAY;self.assertEqual(self.store.retention_sweep()['meetings'],0)
  self.store.retention_path.write_text('{broken');self.store.retention_path.chmod(0o600)
  with self.assertRaises(LibraryError):self.store.retention_sweep()
  self.assertEqual(self.store.get('old')['caption_count'],1)
 def test_bounded_sweeps_and_restart_do_not_reset_policy_or_touch_other_records(self):
  self.add('a');self.add('b');policy=self.enable();self.store.close();self.store=MeetingLibrary(self.path);self.assertEqual(self.store.retention_policy(),policy);self.mature();self.assertEqual(self.store.retention_sweep(1)['meetings'],1);self.assertEqual(self.store.retention_sweep(1)['meetings'],1);self.assertEqual(self.store.retention_sweep(1)['meetings'],0)
 def test_keeps_notes_memo_versions_and_images_but_removes_source_links_in_annotation_history(self):
  d=self.add();key=d['captions'][0]['key'];legacy=d['captions'][0]['id'];self.store.save_notes('old','KEEP NOTES',0)
  self.store.update_annotations('old',0,{'type':'save_raw_notes','text':'KEEP MEMO'})
  self.store.update_annotations('old',1,{'type':'bookmark','caption_key':key,'enabled':True})
  self.store.update_annotations('old',2,{'type':'assign_caption','caption_key':key,'speaker_id':10})
  with self.store.db:
   state=self.store.annotations('old');state['bookmarks'].append(legacy);state['overrides'][legacy]=10;self.store.db.execute('UPDATE meeting_annotations SET data=? WHERE meeting_id=?',(json.dumps(state),'old'))
   self.store.db.execute('INSERT INTO snapshots(meeting_id,session_id,capture_id,captured_at,elapsed_ms,app_name,window_title,ocr_text,width,height,jpeg,thumbnail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('old','session-old','screen',BASE,0,'Test','Keep','KEEP SCREEN TEXT',1,1,b'KEEP JPEG',b'KEEP THUMB'))
  keep_notes=[tuple(r) for r in self.store.db.execute('SELECT * FROM notes_versions')];images=[tuple(r) for r in self.store.db.execute('SELECT * FROM snapshots')];self.enable();self.mature();self.store.retention_sweep();after=self.store.get('old');self.assertEqual(after['notes'],'KEEP NOTES');self.assertEqual(after['annotations']['raw_notes'],'KEEP MEMO');self.assertEqual(after['captions'],[]);self.assertEqual(after['annotations']['bookmarks'],[]);self.assertEqual(after['annotations']['overrides'],{});self.assertIn(NOTICE,after['notices']);self.assertEqual([tuple(r) for r in self.store.db.execute('SELECT * FROM notes_versions')],keep_notes);self.assertEqual([tuple(r) for r in self.store.db.execute('SELECT * FROM snapshots')],images)
  while self.store.annotations('old')['can_undo']:
   current=self.store.annotations('old');state=self.store.update_annotations('old',current['revision'],{'type':'undo'});self.assertEqual(state['bookmarks'],[]);self.assertEqual(state['overrides'],{})
  self.assertNotIn(b'SOURCE-UNIQUE-old',self.path.read_bytes());self.assertNotIn(b'TRANSLATION-old',self.path.read_bytes())
 def test_dependent_questions_and_briefs_removed_user_agendas_kept(self):
  self.add();self.add('recent',BASE+COOLDOWN);self.store.save_question('q',['old','recent'],'question','en',{'found':True,'items':[{'text':'SOURCE-UNIQUE-old'}]});self.store.save_question('safe',['recent'],'other','en',{'found':True,'items':[]})
  prep=self.store.save_preparation('prep',0,{'title':'Plan','agenda':'KEEP AGENDA','language':'ko','scheduled_at':None,'related_meeting_ids':['old']})
  with self.store.db:self.store.db.execute('UPDATE meeting_preparations SET brief=? WHERE id=?',(json.dumps({'items':['SOURCE-UNIQUE-old']}),'prep'))
  self.enable();self.mature();result=self.store.retention_sweep();self.assertEqual(result['questions'],1);self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM meeting_questions WHERE id="q"').fetchone()[0],0);self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM meeting_questions WHERE id="safe"').fetchone()[0],1);p=self.store.get_preparation('prep');self.assertEqual(p['agenda'],'KEEP AGENDA');self.assertIsNone(p['brief']);self.assertIsNone(self.store.db.execute('SELECT brief FROM meeting_preparations WHERE id="prep"').fetchone()[0])
 def test_delete_transaction_rolls_back_all_dependents_on_failure(self):
  self.add();self.enable();self.mature();before=self.tables()
  with patch.object(self.store,'notice',side_effect=RuntimeError('test rollback')):
   with self.assertRaises(RuntimeError):self.store.retention_sweep()
  self.assertEqual(self.tables(),before);self.assertEqual(self.store.retention_policy()['days'],30)
 def test_metadata_reader_retires_only_old_connections_and_never_returns_text(self):
  before=self.add(status='interrupted');version=self.store.retention_read_state(['session-old'])['source_version']
  self.store.update_annotations('old',0,{'type':'rename_speaker','speaker_id':99,'name':'KEEP PERSON'})
  with self.store.db:self.store.db.execute('UPDATE sessions SET ordinal=7 WHERE meeting_id=?',('old',))
  self.enable();self.mature();self.store.retention_sweep()
  state=self.store.retention_read_state(['session-old']);self.assertEqual(state['retired_session_ids'],['session-old']);self.assertNotEqual(state['source_version'],version);self.assertNotIn('SOURCE-UNIQUE',json.dumps(state));self.assertEqual(self.store.get('old')['metadata_revision'],before['metadata_revision']);self.assertEqual(self.store.transcript_storage('old')['next_speaker_number'],100)
  self.store.begin('old','resumed',['ko','en']);self.assertEqual(self.store.retention_read_state(['session-old','resumed'])['retired_session_ids'],['session-old'])
  self.assertEqual(self.store.annotations('old')['aliases'],{'99':'KEEP PERSON'})
  with self.assertRaises(LibraryError):self.store.retention_read_state(['bad:id'])
  with self.assertRaises(LibraryError):self.store.retention_read_state(['s']*1001)
 def test_review_pages_all_targets_and_rejects_changes_between_pages(self):
  for i in range(51):self.add(str(i))
  first=self.store.retention_preview(30);second=self.store.retention_preview(30,first['cutoff'],first['next_offset'],first['version']);self.assertEqual(len(first['items']),50);self.assertEqual(len(second['items']),1);self.assertIsNone(second['next_offset']);self.assertEqual(len({r['id'] for r in first['items']+second['items']}),51)
  self.store.update_metadata('0',0,{'title':'changed'})
  with self.assertRaises(LibraryError):self.store.retention_preview(30,first['cutoff'],50,first['version'])
 def test_restore_disables_server_local_retention_choice(self):
  self.add();snapshot=self.store.backup_create();self.enable();self.store.backup_restore(snapshot['path'],snapshot['manifest'],self.store.backup_version());self.assertIsNone(self.store.retention_policy()['days']);self.assertEqual(self.store.get('old')['caption_count'],1)

class RetentionAsyncTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=MeetingLibrary(Path(self.tmp.name)/'archive.sqlite3');self.app=CaptionServer(FakeModels(),'x'*32,library=self.store)
 async def asyncTearDown(self):await self.app.retention.close();await self.app.auto_notes.close();self.store.close();self.tmp.cleanup()
 async def test_review_expiry_consumed_receipt_and_busy_guard(self):
  r=self.app.retention;p=await r.handle({'op':'retention_preview','days':30})
  with self.assertRaises(LibraryError):await r.handle({'op':'retention_configure','review_token':p['review_token'],'confirmed':False})
  self.app.busy=True
  with self.assertRaises(LibraryError):await r.handle({'op':'retention_configure','review_token':p['review_token'],'confirmed':True})
  self.app.busy=False;value=await r.handle({'op':'retention_configure','review_token':p['review_token'],'confirmed':True});self.assertEqual(value,await r.handle({'op':'retention_configure','review_token':p['review_token'],'confirmed':True}));r.reviews[p['review_token']]['expires']=0
  with self.assertRaises(LibraryError):await r.handle({'op':'retention_preview','days':30,'review_token':p['review_token'],'offset':50})
 async def test_idle_worker_holds_off_for_reader_and_live_captions(self):
  r=self.app.retention;self.app.busy=True;self.assertIsNone(await r.sweep());self.app.busy=False;r.hold();self.assertIsNone(await r.sweep());r.held_until=0;self.assertIsNone(await r.sweep());self.assertFalse(self.store.retention_path.exists())
 async def test_reader_drain_and_shutdown_wait_for_storage_before_releasing_gate(self):
  import threading
  from server.storage.meetings import SerializedMeetingLibrary
  entered=threading.Event();release=threading.Event()
  class SlowStore(MeetingLibrary):
   def retention_policy(self):return {'version':1,'revision':1,'days':30,'configured_at':0,'active_at':0}
   def retention_sweep(self,limit=100):
    entered.set()
    if not release.wait(5):raise RuntimeError('test release timed out')
    return {'meetings':0,'captions':0,'questions':0,'preparations':0}
  library=await SerializedMeetingLibrary.create(Path(self.tmp.name)/'worker.sqlite3',store_factory=SlowStore)
  app=CaptionServer(FakeModels(),'x'*32,library=library)
  try:
   app.retention.start();self.assertTrue(await asyncio.to_thread(entered.wait,2));self.assertTrue(app.busy)
   drain=asyncio.create_task(app.retention.drain());close=asyncio.create_task(app.retention.close());await asyncio.sleep(0)
   self.assertFalse(drain.done());self.assertFalse(close.done());self.assertTrue(app.busy)
   release.set();await asyncio.gather(drain,close);self.assertFalse(app.busy);self.assertTrue(app.retention.runner.done())
  finally:
   release.set();await app.retention.close();await app.auto_notes.close();await library.close()
 async def test_erasure_revokes_previous_recovery_and_retains_number_floor(self):
  self.store.begin('saved','session',['ko','en']);self.store.event('saved',event('source.final',text='old',speaker_id=10));self.store.event('saved',event('caption.final',translation='old',speaker_id=10,status='ok'));self.store.finish('saved',False)
  with self.store.db:self.store.db.execute('UPDATE meetings SET ended_at=? WHERE id=?',(BASE-40*DAY,'saved'))
  memory=VoiceContinuity();s=SimpleNamespace(languages=['ko','en'],speakers=None,annotation_scope='saved',annotations=empty_annotations(),annotation_history=[],known_caption_keys=set());key,_=await memory.attach(s,'saved',{'meeting_id':'saved','save_transcript':True},self.store);s.speakers=SpeakerRegistry(10);s.speakers.identify({'status':'ok','embedding':np.array([1.,0.]),'duration':3});codec=VoiceRecovery('test-secret',model='test');token=codec.seal(s,'saved',True);memory.remember(key,s,'saved')
  with patch('server.storage.retention.time.time',return_value=BASE):p=self.store.retention_preview(30);self.store.retention_configure(30,0,p['version'],True)
  with patch('server.storage.retention.time.time',return_value=BASE+COOLDOWN):self.store.retention_sweep()
  new=SimpleNamespace(languages=['ko','en'],speakers=None,annotation_scope='saved',annotations=self.store.annotations('saved'),annotation_history=[],known_caption_keys=set());_,kind=await memory.attach(new,'saved',{'meeting_id':'saved','save_transcript':True,'resuming':True,'voice_checkpoint':token},self.store,codec)
  self.assertEqual(kind,'reset');self.assertEqual(new.speakers.next_number,11);self.assertEqual(list(new.question_evidence.captions.values()),[])

class RetentionWireTests(unittest.IsolatedAsyncioTestCase):
 async def test_authenticated_review_idle_erasure_and_restart_over_real_sockets(self):
  from websockets.asyncio.server import serve
  from websockets.asyncio.client import connect
  from websockets.exceptions import InvalidStatus
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)/'archive.sqlite3';store=MeetingLibrary(path)
   store.begin('wire','wire-session',['ko','en']);store.event('wire',event('source.final',text='WIRE SOURCE',speaker_id=3,session_id='wire-session'));store.event('wire',event('caption.final',translation='WIRE TRANSLATION',speaker_id=3,status='ok',session_id='wire-session'));store.finish('wire',True);store.save_notes('wire','KEEP NOTES',0)
   with store.db:store.db.execute('UPDATE meetings SET ended_at=? WHERE id=?',(BASE-40*DAY,'wire'))
   store.save_question('wire-q',['wire'],'What?','en',{'found':True,'items':[{'text':'WIRE SOURCE'}]})
   app=CaptionServer(FakeModels(),'w'*32,library=store)
   try:
    async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as listener:
     uri=f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/library"
     async def rpc(op,**values):
      async with connect(uri,additional_headers={'Authorization':'Bearer '+'w'*32}) as socket:
       await socket.send(json.dumps({'op':op,**values}));return json.loads(await socket.recv())
     with self.assertRaises(InvalidStatus):await connect(uri)
     self.assertIsNone((await rpc('retention_state'))['result']['policy']['days'])
     with patch('server.storage.retention.time.time',return_value=BASE):
      review=(await rpc('retention_preview',days=30))['result'];self.assertEqual(review['meeting_count'],1)
      self.assertFalse((await rpc('retention_configure',review_token=review['review_token'],confirmed=False))['ok'])
      configured=await rpc('retention_configure',review_token=review['review_token'],confirmed=True);self.assertTrue(configured['ok']);self.assertEqual(configured['result']['policy']['active_at'],BASE+COOLDOWN)
     self.assertEqual((await rpc('get',meeting_id='wire'))['result']['caption_count'],1)
     with patch('server.storage.retention.time.time',return_value=BASE+COOLDOWN):
      app.retention.held_until=0;app.busy=True;self.assertIsNone(await app.retention.sweep());app.busy=False
      result=await app.retention.sweep();self.assertEqual(result['captions'],1)
     after=(await rpc('get',meeting_id='wire'))['result'];self.assertEqual(after['captions'],[]);self.assertEqual(after['notes'],'KEEP NOTES');self.assertEqual((await rpc('retention_touch',session_ids=['wire-session']))['result']['retired_session_ids'],['wire-session'])
     self.assertEqual((await rpc('question_history',meeting_ids=['wire']))['result']['items'],[]);self.assertEqual((await rpc('list',query='WIRE SOURCE'))['result'],[])
     # Policy corruption stops deletion, but cannot prevent old text being evicted.
     store.retention_path.write_text('{broken');store.retention_path.chmod(0o600)
     corrupt=(await rpc('retention_touch',session_ids=['wire-session']))['result'];self.assertIsNone(corrupt['policy']);self.assertTrue(corrupt['error']);self.assertEqual(corrupt['retired_session_ids'],['wire-session'])
     store._write_retention(configured['result']['policy'])
   finally:
    await app.retention.close();await app.auto_notes.close();store.close()
   reopened=MeetingLibrary(path)
   try:self.assertEqual(reopened.retention_policy()['days'],30);self.assertEqual(reopened.get('wire')['captions'],[]);self.assertEqual(reopened.retention_read_state(['wire-session'])['retired_session_ids'],['wire-session'])
   finally:reopened.close()
