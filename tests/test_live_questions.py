import asyncio,copy,json,unittest
from types import SimpleNamespace
from server.transport.app import CaptionServer
from server.intelligence.live_questions import MeetingEvidence,LiveQuestions
from server.storage.annotations import empty_annotations
from server.speakers.continuity import VoiceContinuity
from server.storage.archive import LibraryError
from tests.test_server import FakeModels

def source(identity='one',text='We agreed to review the proposal.',speaker=1,session='connection',kind='source.final'):
 return {'type':kind,'session_id':session,'utterance_id':identity,'text':text,'language':'en','start_sample':16000,'source':'system','speaker_id':speaker,'speaker_status':'matched'}
def live(memory=None):
 return SimpleNamespace(identity='connection',annotation_scope='logical',languages=['ko','en'],question_evidence=memory or MeetingEvidence(),annotations=empty_annotations(),annotation_history=[],known_caption_keys=set(),speakers=None,stopping=False,closed=False,active_asr=None,active_translation=None,asr_queue=[],translation_queue=[],awaiting_final_asr=set(),captions={})
def request(identity='ask',**kw):return {'op':'ask_live','request_id':identity,'session_id':'connection','question':'What was agreed?','language':'en',**kw}
class Backend(FakeModels):
 def __init__(self):
  super().__init__();self.calls=[];self.allow=asyncio.Event();self.allow.set();self.started=asyncio.Event();self.drained=asyncio.Event();self.hold_call=None;self.trace=[]
 async def prepare_summary(self):pass
 async def question(self,entries,question,stage,language,history,live=False):
  self.calls.append((copy.deepcopy(entries),stage));number=len(self.calls)
  if self.hold_call==number:self.allow.clear()
  self.started.set();self.trace.append(('started',number))
  cancelled=asyncio.Event()
  async def work():
   while not self.allow.is_set() and not cancelled.is_set():await asyncio.sleep(.002)
   if cancelled.is_set():await asyncio.sleep(.025);self.trace.append(('drained',number));self.drained.set();return
   self.trace.append(('done',number))
   sources=[{'id':e['id'],'quote':e['text'][:60]} for e in entries]
   data={'sources':sources} if stage=='extract' else {'found':True,'items':[{'text':sources[0]['quote'],'sources':sources[:1]}]}
   return {'type':'result','text':json.dumps(data),'truncated':False}
  task=asyncio.create_task(work())
  try:return await asyncio.shield(task)
  except asyncio.CancelledError:cancelled.set();await asyncio.shield(task);raise

class LiveQuestionTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.backend=Backend();self.server=CaptionServer(self.backend,'test-token');self.session=live();self.session.question_evidence.observe(source());self.server.live_session=self.session;self.server.busy=True;self.server.busy_reason='meeting'
 async def asyncTearDown(self):await self.server.auto_notes.close()
 async def test_question_snapshot_is_server_owned_frozen_and_never_persisted(self):
  self.backend.allow.clear();events=[];task=asyncio.create_task(self.server.live_questions.run(request(entries=[{'text':'injected'}]),events.append));await self.backend.started.wait()
  self.session.question_evidence.observe(source('later','New decision after the question.'));self.session.annotations['raw_notes']='later private memo';self.backend.allow.set();answer=await task
  self.assertEqual(answer['status'],'done');self.assertEqual(answer['snapshot']['caption_count'],1);self.assertEqual(answer['items'][0]['sources'][0]['reference'],'connection:one');self.assertEqual(len(self.backend.calls[0][0]),1);self.assertEqual(self.session.question_evidence.answers,[answer]);self.assertIsNone(self.server.library);self.assertEqual(self.server.busy_reason,'meeting')
 async def test_caption_preemption_drains_once_then_resumes(self):
  self.backend.allow.clear();events=[];task=asyncio.create_task(self.server.live_questions.run(request(),events.append));await self.backend.started.wait()
  self.session.active_asr=True
  for _ in range(5):self.server.live_questions.yield_to_captions()
  await self.backend.drained.wait();await asyncio.sleep(.04);self.assertEqual(len(self.backend.calls),1)
  self.session.active_asr=None;self.backend.allow.set();self.server.composer.last_live=0;self.server.live_questions.last_live=0
  result=await task;self.assertEqual(result['status'],'done');self.assertEqual(result['preemptions'],1);self.assertLess(self.backend.trace.index(('drained',1)),self.backend.trace.index(('started',2)));self.assertTrue(any(e['phase']=='waiting' for e in events))
 async def test_completed_extraction_chunks_are_not_repeated_on_preemption(self):
  self.session.question_evidence=MeetingEvidence()
  for i in range(8):self.session.question_evidence.observe(source(str(i),'Evidence about the proposal. '*35))
  self.backend.hold_call=2
  task=asyncio.create_task(self.server.live_questions.run(request(),lambda _:None))
  while len(self.backend.calls)<2:await asyncio.sleep(.005)
  first_ids=[e['id'] for e in self.backend.calls[0][0]];self.server.live_questions.yield_to_captions();await self.backend.drained.wait();self.backend.allow.set();self.server.live_questions.last_live=0
  self.assertEqual((await task)['status'],'done');self.assertEqual(sum([e['id'] for e in c]==first_ids for c,stage in self.backend.calls if stage=='extract'),1)
 async def test_socket_cancellation_drains_and_does_not_record_answer(self):
  self.backend.allow.clear();task=asyncio.create_task(self.server.live_questions.run(request(),lambda _:None));await self.backend.started.wait();task.cancel()
  with self.assertRaises(asyncio.CancelledError):await task
  self.assertTrue(self.backend.drained.is_set());self.assertFalse(self.session.question_evidence.answers);self.assertIsNone(self.server.live_questions.current);self.assertFalse(self.server.auxiliary_lock.locked())
 async def test_newer_question_replaces_older_without_stale_result(self):
  self.backend.allow.clear();old=asyncio.create_task(self.server.live_questions.run(request('old'),lambda _:None));await self.backend.started.wait();new=asyncio.create_task(self.server.live_questions.run(request('new'),lambda _:None));await self.backend.drained.wait();self.backend.allow.set()
  self.assertEqual((await old)['status'],'cancelled');self.assertEqual((await new)['request_id'],'new');self.assertEqual([a['request_id'] for a in self.session.question_evidence.answers],['new'])
 async def test_reconnect_invalidates_request_but_reuses_evidence_and_answer_memory(self):
  continuity=VoiceContinuity();_,_=await continuity.attach(self.session,None,{'meeting_id':'meeting'},None);self.session.question_evidence.observe(source());key='memory:meeting'
  self.backend.allow.clear();task=asyncio.create_task(self.server.live_questions.run(request(),lambda _:None));await self.backend.started.wait();continuity.release(key,self.session,None,False)
  resumed=live();resumed.identity='new-connection';await continuity.attach(resumed,None,{'meeting_id':'meeting'},None);self.server.live_session=resumed;self.server.live_questions.yield_to_captions();await self.backend.drained.wait()
  self.assertEqual((await task)['status'],'session_changed');self.assertIn('connection:one',resumed.question_evidence.captions)
  self.backend.allow.set();self.server.live_questions.last_live=0;self.assertEqual((await self.server.live_questions.run(request(session_id=resumed.identity),lambda _:None))['snapshot']['caption_count'],1)
 async def test_initial_clock_alignment_is_not_reported_as_loss_but_real_gaps_are(self):
  from server.pipeline.session import Session
  from tests.test_server import packet
  from server.storage.meetings import MeetingLibrary
  from pathlib import Path
  import tempfile
  events=[];session=Session(FakeModels(),['ko','en'],{'mic':'ko','system':'en'},events.append)
  try:
   session.audio({**packet(0,16000),'initial_alignment':True})
   self.assertTrue(events[0]['initial_alignment']);self.assertFalse(session.question_evidence.notices)
   session.audio({**packet(0,16000),'initial_alignment':True});self.assertEqual(events[-1]['type'],'audio.duplicate')
   with self.assertRaises(ValueError):session.audio({**packet(1,20000),'initial_alignment':True})
   session.audio(packet(2,20000));self.assertFalse(events[-1].get('initial_alignment',False));self.assertEqual(session.question_evidence.notices,['음성 누락 구간이 있습니다.'])
   with tempfile.TemporaryDirectory() as directory:
    library=MeetingLibrary(Path(directory)/'archive.sqlite3');library.begin('alignment','connection',['ko','en'])
    for e in events:
     if e['type']=='audio.gap':library.event('alignment',e)
    self.assertEqual(len(library.get('alignment')['notices']),1);library.close()
  finally:await session.close()

 async def test_resume_without_recognized_voices_still_reports_missing_earlier_evidence(self):
  memory=VoiceContinuity();session=live();await memory.attach(session,None,{'meeting_id':'cache-lost','resuming':True,'next_speaker_number':1},None)
  self.assertFalse(session.question_evidence.history_complete)
  with self.assertRaises(ValueError):await memory.attach(live(),None,{'meeting_id':'bad','resuming':1},None)

 async def test_invalid_input_unknown_session_empty_or_overflow_evidence_fail(self):
  for patch in [{'question':''},{'question':'x'*1501},{'request_id':'bad id'},{'session_id':'old'},{'language':'xx'},{'question':'a\0b'}]:
   with self.assertRaises(LibraryError):await self.server.live_questions.run(request(**patch),lambda _:None)
  self.session.question_evidence=MeetingEvidence()
  with self.assertRaises(LibraryError):await self.server.live_questions.run(request(),lambda _:None)
  self.session.question_evidence.overflow=True
  with self.assertRaises(LibraryError):await self.server.live_questions.run(request(),lambda _:None)
 async def test_original_is_frozen_and_alias_override_notes_are_applied_at_question_time(self):
  self.session.question_evidence.observe(source(text='a stale final fallback',kind='caption.final'))
  self.session.annotations.update(aliases={'2':'Reviewer'},overrides={'connection:one':2},raw_notes='My private note, not a participant agreement.')
  answer=await self.server.live_questions.run(request(),lambda _:None);entries=self.backend.calls[0][0]
  self.assertEqual(entries[0]['text'],'We agreed to review the proposal.');self.assertEqual(entries[0]['speaker'],{'number':2,'user_alias':'Reviewer'});self.assertEqual(entries[1]['kind'],'personal_note');self.assertEqual(answer['snapshot']['annotation_revision'],0)
 async def test_no_quiet_window_returns_explicit_busy_and_keeps_meeting_running(self):
  self.server.live_questions=LiveQuestions(self.server,timeout=.02);self.session.active_translation=True
  result=await self.server.live_questions.run(request(),lambda _:None);self.assertEqual(result['status'],'busy');self.assertFalse(self.backend.calls);self.assertEqual(self.server.busy_reason,'meeting')
 def test_cited_speaker_numbers_are_metadata_but_invented_numbers_remain_rejected(self):
  from server.intelligence.questions import validate_answer,question_messages
  entry={'id':'E000001','meeting_id':'logical','meeting_title':'현재 회의','kind':'transcript','reference':'connection:one','text':'We agreed to review the proposal.','speaker':{'number':1}}
  def result(text):return {'type':'result','text':json.dumps({'found':True,'items':[{'text':text,'sources':[{'id':'E000001','quote':entry['text']}]}]})}
  self.assertTrue(validate_answer(result('화자 1은 제안을 검토하기로 했다고 말했다.'),{'E000001':entry})['found'])
  for text in ['화자 2는 제안을 검토하기로 했다.','화자 1은 20개의 제안을 검토하기로 했다.']:
   with self.assertRaises(LibraryError):validate_answer(result(text),{'E000001':entry})
  policy=question_messages([entry],'Summarize',live=True)[0]['content'];self.assertIn('narrative rather than business decisions',policy)

 def test_memory_bound_never_silently_drops_prefix_and_nonfinal_is_not_evidence(self):
  memory=MeetingEvidence();memory.observe(source(kind='caption.final'));memory.observe(source(kind='source.partial'));self.assertFalse(memory.captions)
  memory.observe(source());memory.observe(source('one','changed final'));self.assertEqual(memory.characters,len('We agreed to review the proposal.'))
  memory.observe({'type':'audio.gap'});self.assertEqual(len(memory.notices),1);memory.add('big','x'*2_000_001,{})
  with self.assertRaises(LibraryError):memory.snapshot('logical',empty_annotations())

 async def test_closing_question_socket_cancels_and_drains_real_handler(self):
  from websockets.asyncio.client import connect
  from websockets.asyncio.server import serve
  from tests.test_server import until
  self.backend.allow.clear()
  async with serve(self.server.handle,'127.0.0.1',0,process_request=self.server.http) as server:
   url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/library'
   async with connect(url,additional_headers={'Authorization':'Bearer test-token'}) as ws:
    await ws.send(json.dumps(request()));await self.backend.started.wait()
   await until(lambda:self.backend.drained.is_set());await until(lambda:self.server.live_questions.current is None)
  self.assertFalse(self.session.question_evidence.answers);self.assertFalse(self.server.auxiliary_lock.locked())

class LiveQuestionTransportTests(unittest.IsolatedAsyncioTestCase):
 async def test_authenticated_unsaved_pcm_to_question_reconnect_and_empty_archive(self):
  from websockets.asyncio.client import connect
  from websockets.asyncio.server import serve
  from tests.test_server import packet,until
  from server.storage.meetings import MeetingLibrary
  import tempfile
  from pathlib import Path
  with tempfile.TemporaryDirectory() as directory:
   library=MeetingLibrary(Path(directory)/'meeting.sqlite3');backend=Backend();app=CaptionServer(backend,'t'*32,library=library)
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
    url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
    async with connect(url+'/ws',additional_headers={'Authorization':'Bearer '+'t'*32}) as ws:
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'live-question'}))
     while True:
      event=json.loads(await ws.recv())
      if event['type']=='session.ready':session_id=event['session_id'];break
     for i in range(20):await ws.send(json.dumps(packet(i,i*1600,silence=i>=12)))
     while True:
      event=json.loads(await ws.recv())
      if event['type']=='caption.final':break
     async with connect(url+'/library',additional_headers={'Authorization':'Bearer '+'t'*32}) as ask:
      await ask.send(json.dumps(request(session_id=session_id,evidence_scope={"kind":"recent","count":10})))
      progress=[]
      while True:
       response=json.loads(await ask.recv())
       if response.get('type')=='live_question.progress':progress.append(response);continue
       self.assertTrue(response['ok'],response);answer=response['result'];break
     self.assertEqual(answer['status'],'done');self.assertTrue(progress);self.assertEqual(answer['snapshot']['evidence_scope'],{'kind':'recent','count':10});self.assertFalse(answer['snapshot']['include_notes']);self.assertEqual(answer['snapshot']['caption_count'],1);self.assertEqual(answer['items'][0]['sources'][0]['reference'],session_id+':'+event['utterance_id']);self.assertEqual(library.list(),[])
     old_evidence=app.live_session.question_evidence
    await until(lambda:not app.busy)
    async with connect(url+'/ws',additional_headers={'Authorization':'Bearer '+'t'*32}) as ws:
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'live-question'}))
     while json.loads(await ws.recv())['type']!='session.ready':pass
     self.assertIs(app.live_session.question_evidence,old_evidence);self.assertEqual(len(old_evidence.answers),1);await ws.send('{"type":"stop"}')
     async for _ in ws:pass
    await until(lambda:not app.busy);self.assertFalse(app.speaker_registries);self.assertEqual(library.list(),[]);self.assertEqual(library.db.execute('SELECT COUNT(*) FROM meeting_questions').fetchone()[0],0)
   await app.auto_notes.close();await app.backups.close();library.close()

class LiveEvidenceScopeTests(unittest.TestCase):
 def memory(self):
  memory=MeetingEvidence()
  # Completion order differs from audio order, and the second clock restarts at zero.
  for connection,count in [('old',35),('new',5)]:
   for index in reversed(range(count)):
    e=source(str(index),f'{connection} statement {index}',session=connection);e['start_sample']=index*16000;memory.observe(e)
  return memory
 def test_recent_uses_audio_order_across_restarted_connection_clocks(self):
  memory=self.memory();entries,total,meta=memory.snapshot('logical',{**empty_annotations(),'raw_notes':'outside time range'},{'kind':'recent','count':10})
  self.assertEqual([e['reference'] for e in entries],[f'old:{i}' for i in range(30,35)]+[f'new:{i}' for i in range(5)])
  self.assertEqual(meta['caption_count'],10);self.assertEqual(meta['available_caption_count'],40);self.assertFalse(meta['include_notes']);self.assertEqual(meta['first_caption_key'],'old:30');self.assertEqual(total,sum(len(e['text']) for e in entries))
 def test_from_caption_is_inclusive_and_memo_requires_explicit_selection(self):
  memory=self.memory();scope={'kind':'from_caption','caption_key':'new:2'};annotations={**empty_annotations(),'raw_notes':'Personal note, not a spoken agreement.'}
  entries,total,meta=memory.snapshot('logical',annotations,scope)
  self.assertEqual([e['reference'] for e in entries],['new:2','new:3','new:4']);self.assertFalse(meta['includes_personal_notes'])
  with_notes,_,meta=memory.snapshot('logical',annotations,scope,True);self.assertEqual(with_notes[-1]['kind'],'personal_note');self.assertEqual(meta['caption_count'],3);self.assertTrue(meta['includes_personal_notes'])
  memory.observe(source('later',session='new'));annotations['raw_notes']='changed';scope['caption_key']='new:4';self.assertEqual(len(entries),3);self.assertNotEqual(with_notes[-1]['text'],'changed')
 def test_bad_or_missing_selection_never_falls_back_to_all(self):
  memory=self.memory()
  for scope in ['recent',{},True,{'kind':'all','count':10},{'kind':'recent','count':True},{'kind':'recent','count':0},{'kind':'recent','count':11},{'kind':'recent','count':'10'},{'kind':'from_caption','caption_key':'missing'},{'kind':'from_caption','caption_key':''},{'kind':'from_caption','caption_key':'old:1','entries':[]}]:
   with self.subTest(scope=scope),self.assertRaises(LibraryError):memory.snapshot('logical',{},scope)
  with self.assertRaises(LibraryError):memory.snapshot('logical',{},include_notes='yes')
 def test_empty_or_overflow_recent_scope_is_explicit_even_when_old_notes_exist(self):
  memory=MeetingEvidence()
  with self.assertRaises(LibraryError):memory.snapshot('logical',{'raw_notes':'old note'},{'kind':'recent','count':30})
  memory=self.memory();memory.overflow=True
  with self.assertRaises(LibraryError):memory.snapshot('logical',{}, {'kind':'recent','count':10})

class ScopedLiveQuestionTests(unittest.IsolatedAsyncioTestCase):
 asyncSetUp=LiveQuestionTests.asyncSetUp
 asyncTearDown=LiveQuestionTests.asyncTearDown
 async def test_scope_is_frozen_and_does_not_reuse_broader_answer_history(self):
  memory=self.session.question_evidence
  memory.answers=[{'question':'old budget','items':[{'text':'EXCLUDED HISTORY'}],'snapshot':{'evidence_scope':{'kind':'all'},'include_notes':True}}]
  memory.observe(source('two','I always speak frankly.'));self.session.annotations['raw_notes']='EXCLUDED NOTE'
  histories=[];original=self.backend.question
  async def question(*args,**kw):histories.append(args[4]);return await original(*args,**kw)
  self.backend.question=question;self.backend.allow.clear();events=[]
  task=asyncio.create_task(self.server.live_questions.run(request(evidence_scope={'kind':'from_caption','caption_key':'connection:two'}),events.append));await self.backend.started.wait()
  memory.observe(source('three','Later source after snapshot.'));self.backend.allow.set();answer=await task
  self.assertEqual(histories,[[]]);self.assertEqual([e['text'] for e in self.backend.calls[0][0]],['I always speak frankly.']);self.assertEqual(answer['snapshot']['caption_count'],1);self.assertEqual(answer['snapshot']['available_caption_count'],2);self.assertFalse(answer['snapshot']['include_notes']);self.assertEqual(answer['items'][0]['sources'][0]['reference'],'connection:two')
  self.assertEqual(events[0]['snapshot'],answer['snapshot']);self.assertEqual(len(memory.captions),3)
 async def test_scope_survives_unsaved_resume_and_rejects_a_lost_anchor(self):
  continuity=VoiceContinuity();await continuity.attach(self.session,None,{'meeting_id':'scoped'},None);self.session.question_evidence.observe(source());self.session.question_evidence.observe(source('two','The latest fact.'));continuity.release('memory:scoped',self.session,None,False)
  resumed=live();resumed.identity='new';await continuity.attach(resumed,None,{'meeting_id':'scoped'},None);self.server.live_session=resumed
  answer=await self.server.live_questions.run(request(session_id='new',evidence_scope={'kind':'from_caption','caption_key':'connection:two'}),lambda _:None)
  self.assertEqual(answer['snapshot']['caption_count'],1);self.assertEqual(answer['items'][0]['sources'][0]['reference'],'connection:two')
  resumed.question_evidence=MeetingEvidence(history_complete=False)
  with self.assertRaises(LibraryError):await self.server.live_questions.run(request(session_id='new',evidence_scope={'kind':'from_caption','caption_key':'connection:two'}),lambda _:None)
