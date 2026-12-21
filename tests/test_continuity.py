import asyncio,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.transport.app import CaptionServer
from server.speakers.continuity import VoiceContinuity,validate_resume
from server.storage.annotations import empty_annotations
from server.storage.meetings import MeetingLibrary
from tests.test_speakers import voice
from tests.test_server import FakeModels,packet,until

def session():return SimpleNamespace(languages=['ko','en'],speakers=None,annotation_scope='connection',annotations=empty_annotations(),annotation_history=[],known_caption_keys=set())
class ContinuityTests(unittest.IsolatedAsyncioTestCase):
 async def test_unsaved_resume_retains_voice_numbers_aliases_notes_and_prior_caption_keys(self):
  memory=VoiceContinuity();first=session();key,kind=await memory.attach(first,None,{'meeting_id':'same'},None);scope=first.annotation_scope
  self.assertEqual(kind,'new');self.assertEqual(first.speakers.identify(voice([1,0]))['speaker_id'],1)
  first.annotations['aliases']={'1':'연구자'};first.annotations['raw_notes']='작성한 메모';first.known_caption_keys={'old:key'};first.annotation_history=[empty_annotations()];memory.release(key,first,None,False)
  again=session();newkey,kind=await memory.attach(again,None,{'meeting_id':'same','next_speaker_number':2},None)
  self.assertEqual((newkey,kind,again.annotation_scope),(key,'resumed',scope));self.assertEqual(again.annotations,first.annotations);self.assertIsNot(again.annotations,first.annotations);self.assertEqual(again.known_caption_keys,{'old:key'});self.assertEqual(again.annotation_history,first.annotation_history)
  self.assertEqual(again.speakers.identify(voice([0,1]))['speaker_id'],2);self.assertEqual(again.speakers.identify(voice([1,0]))['speaker_id'],1)
 async def test_completed_and_distinct_meetings_start_independently(self):
  memory=VoiceContinuity();a=session();key,_=await memory.attach(a,None,{'meeting_id':'a'},None);a.speakers.identify(voice([1,0]));memory.release(key,a,None,True);self.assertFalse(memory.entries)
  b=session();_,kind=await memory.attach(b,None,{'meeting_id':'b'},None);self.assertEqual(kind,'new');self.assertEqual(b.speakers.identify(voice([1,0]))['speaker_id'],1)
 async def test_expiration_and_eviction_never_recycle_seen_numbers_and_reset_annotation_scope(self):
  now=[0.];memory=VoiceContinuity(ttl=10,capacity=1,clock=lambda:now[0]);a=session();key,_=await memory.attach(a,None,{'meeting_id':'a'},None);a.speakers.identify(voice([1,0]));scope=a.annotation_scope;memory.release(key,a,None,False);now[0]=10
  resumed=session();_,kind=await memory.attach(resumed,None,{'meeting_id':'a','next_speaker_number':2},None);self.assertEqual(kind,'reset');self.assertNotEqual(scope,resumed.annotation_scope);self.assertEqual(resumed.speakers.identify(voice([1,0]))['speaker_id'],2)
  await memory.attach(session(),None,{'meeting_id':'b'},None);self.assertNotIn(key,memory.entries)
  evicted=session();_,kind=await memory.attach(evicted,None,{'meeting_id':'a','next_speaker_number':3},None);self.assertEqual(kind,'reset');self.assertEqual(evicted.speakers.identify(voice([0,1]))['speaker_id'],3)
 async def test_storage_namespace_and_changed_languages_cannot_reuse_an_unsaved_identity(self):
  memory=VoiceContinuity();a=session();key,_=await memory.attach(a,None,{'meeting_id':'same'},None);a.speakers.identify(voice([1,0]));memory.release(key,a,None,False)
  saved=session();library=SimpleNamespace(transcript_storage=lambda _: {},meeting_voice_epoch=lambda _:None,get=lambda _: {'captions':[{'speaker_id':7}]},snapshot_evidence=lambda _:[]);_,kind=await memory.attach(saved,'same',{'meeting_id':'same'},library);self.assertEqual(kind,'reset');self.assertEqual(saved.speakers.next_number,8);self.assertIsNot(a.speakers,saved.speakers)
  bad=session();bad.languages=['ko','bn']
  with self.assertRaises(ValueError):await memory.attach(bad,None,{'meeting_id':'same'},None)
  self.assertIn(key,memory.entries)
 async def test_missing_reference_cache_still_honors_a_valid_number_floor(self):
  memory=VoiceContinuity();a=session();key,kind=await memory.attach(a,None,{'meeting_id':'new','next_speaker_number':9},None);self.assertEqual(kind,'reset');self.assertEqual(a.speakers.identify(voice([1,0]))['speaker_id'],9);memory.entries.clear()
  b=session();_,kind=await memory.attach(b,None,{'meeting_id':'new','next_speaker_number':10},None);self.assertEqual(kind,'reset');self.assertEqual(b.speakers.identify(voice([0,1]))['speaker_id'],10)
 def test_resume_input_validation(self):
  for value in [True,0,-1,1.5,'2',1_000_002]:
   with self.assertRaises(ValueError):validate_resume({'next_speaker_number':value})
  for value in [True,'../x','x:y','a'*129]:
   with self.assertRaises(ValueError):validate_resume({'meeting_id':value})
  self.assertEqual(validate_resume({}),(None,1))
 async def test_storage_failure_recovery_keeps_the_requested_meeting_voice_namespace(self):
  memory=VoiceContinuity();a=session();key,kind=await memory.attach(a,None,{'meeting_id':'saved-intent','save_transcript':True},None)
  self.assertEqual(key,'saved-intent');self.assertEqual(a.speakers.identify(voice([1,0]))['speaker_id'],1);memory.release(key,a,None,False)
  recovered=session();library=SimpleNamespace(transcript_storage=lambda _: {},meeting_voice_epoch=lambda _:None,get=lambda _: {'captions':[]});_,kind=await memory.attach(recovered,'saved-intent',{'meeting_id':'saved-intent','save_transcript':True,'next_speaker_number':2},library)
  self.assertEqual(kind,'resumed');self.assertEqual(recovered.annotation_scope,a.annotation_scope);self.assertEqual(recovered.speakers.identify(voice([1,0]))['speaker_id'],1);self.assertEqual(recovered.speakers.identify(voice([0,1]))['speaker_id'],2)

 async def test_number_exhaustion_keeps_known_voices_without_reusing_or_emitting_invalid_numbers(self):
  memory=VoiceContinuity();a=session();key,_=await memory.attach(a,None,{'meeting_id':'limit','next_speaker_number':1_000_000},None)
  self.assertEqual(a.speakers.identify(voice([1,0]))['speaker_id'],1_000_000);self.assertEqual(a.speakers.identify(voice([0,1]))['speaker_status'],'capacity');self.assertEqual(a.speakers.identify(voice([1,0]))['speaker_id'],1_000_000)
  memory.entries.clear();b=session();_,kind=await memory.attach(b,None,{'meeting_id':'limit','next_speaker_number':1_000_001},None);self.assertEqual(kind,'reset');self.assertIsNone(b.speakers.identify(voice([1,0]))['speaker_id'])


class UnsavedSocketTests(unittest.IsolatedAsyncioTestCase):
 async def test_unsaved_real_socket_reconnect_keeps_people_metadata_and_writes_no_meetings(self):
  class Backend(FakeModels):
   vector=[1,0]
   async def embed_speaker(self,audio,check_turns=False):return voice(self.vector)
  backend=Backend()
  with tempfile.TemporaryDirectory() as directory:
   library=MeetingLibrary(Path(directory)/'archive.sqlite3');app=CaptionServer(backend,'a'*32,library=library)
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
    base=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}';headers={'Authorization':'Bearer '+'a'*32}
    async def ready(ws,floor=1):
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'same','next_speaker_number':floor}))
     while True:
      event=json.loads(await ws.recv())
      if event['type']=='session.ready':return event
    async def speak(ws,index):
     await ws.send(json.dumps(packet(index*2,index*32000,16000)));await ws.send(json.dumps(packet(index*2+1,index*32000+16000,16000)));await ws.send('{"type":"flush"}')
     while True:
      event=json.loads(await ws.recv())
      if event['type']=='caption.final':return event
    async def annotate(sid,revision,operation):
     async with connect(base+'/library',additional_headers=headers) as rpc:
      await rpc.send(json.dumps({'op':'update_annotations','session_id':sid,'expected_revision':revision,'operation':operation}));return json.loads(await rpc.recv())
    async with connect(base+'/ws',additional_headers=headers) as ws:
     original=await ready(ws);first=await speak(ws,0);self.assertEqual(first['speaker_id'],1);self.assertNotIn('meeting_id',original)
     self.assertTrue((await annotate(original['session_id'],0,{'type':'rename_speaker','speaker_id':1,'name':'연구자'}))['ok'])
     self.assertTrue((await annotate(original['session_id'],1,{'type':'save_raw_notes','text':'연결 전 메모'}))['ok'])
    await until(lambda:not app.busy)
    async with connect(base+'/ws',additional_headers=headers) as ws:
     resumed=await ready(ws,2);self.assertEqual(resumed['speaker_continuity'],'resumed');self.assertEqual(resumed['annotation_scope'],original['annotation_scope']);self.assertEqual(resumed['speaker_scope'],original['speaker_scope']);self.assertEqual(resumed['annotations']['aliases'],{'1':'연구자'});self.assertEqual(resumed['annotations']['raw_notes'],'연결 전 메모')
     marked=await annotate(resumed['session_id'],2,{'type':'bookmark','caption_key':first['session_id']+':'+first['utterance_id'],'enabled':True});self.assertTrue(marked['ok'],marked)
     ids=[]
     for index,vector in enumerate([[0,1],[1,0]]):backend.vector=vector;ids.append((await speak(ws,index))['speaker_id'])
     self.assertEqual(ids,[2,1]);await ws.send('{"type":"stop"}')
     async for _ in ws:pass
    await until(lambda:not app.busy);self.assertFalse(app.speaker_registries);self.assertEqual(library.list(),[]);self.assertEqual(library.db.execute('SELECT COUNT(*) FROM meeting_annotations').fetchone()[0],0)
   await app.backups.close();library.close()

 async def test_invalid_resume_hint_is_rejected_before_creating_an_archive_record(self):
  with tempfile.TemporaryDirectory() as directory:
   library=MeetingLibrary(Path(directory)/'archive.sqlite3');app=CaptionServer(FakeModels(),'a'*32,library=library)
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
    url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws'
    async with connect(url,additional_headers={'Authorization':'Bearer '+'a'*32}) as ws:
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'meeting_id':'invalid-hint','next_speaker_number':True}))
     reply=json.loads(await ws.recv());self.assertEqual(reply['type'],'protocol.error')
    await until(lambda:not app.busy);self.assertEqual(library.list(),[])
   await app.backups.close();library.close()
