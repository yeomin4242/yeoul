import asyncio,base64,copy,json,tempfile,unittest,zlib
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.speakers.voice_recovery import VoiceRecovery,MAX_TOKEN
from server.speakers.speakers import SpeakerRegistry
from server.transport.app import CaptionServer,Outbox
from server.storage.annotations import empty_annotations
from server.speakers.continuity import VoiceContinuity
from tests.test_speakers import voice
from tests.test_server import FakeModels,packet,until

def state():
 registry=SpeakerRegistry();registry.identify(voice([1,0]));registry.identify(voice([0,1]));registry.identify(voice([1,0]),True)
 return SimpleNamespace(speakers=registry,languages=['ko','en'],annotation_scope='memory:logical:'+registry.scope,annotations={**empty_annotations(),'revision':2,'aliases':{'1':'연구자'},'raw_notes':'PRIVATE NOTE','can_undo':True},annotation_history=[],known_caption_keys={'old:one'})
class RecoveryCodecTests(unittest.TestCase):
 def test_encrypted_roundtrip_is_lossless_and_binds_meeting_model_languages_and_floor(self):
  source=state();clock=[10000];codec=VoiceRecovery('a'*32,model='unit-model',clock=lambda:clock[0]);token=codec.seal(source,'logical',False)
  self.assertNotIn('PRIVATE NOTE',token);self.assertNotIn('연구자',token)
  restored,scope,annotations,keys=codec.open(token,'logical',False,['en','ko'],3,2)
  self.assertEqual(scope,source.annotation_scope);self.assertEqual(restored.scope,source.speakers.scope);self.assertEqual(keys,{'old:one'});self.assertFalse(annotations['can_undo']);self.assertEqual(annotations['raw_notes'],'PRIVATE NOTE')
  for old,new in zip(source.speakers.voices,restored.voices):
   self.assertEqual(old.number,new.number)
   for a,b in zip(old.samples,new.samples):self.assertEqual(a.tobytes(),b.tobytes())
  self.assertEqual([restored.identify(voice(v))['speaker_id'] for v in [[1,0],[0,1]]],[1,2]);self.assertEqual(restored.next_number,3)
  for args in [('other',False,['ko','en'],3,2),('logical',True,['ko','en'],3,2),('logical',False,['ko','bn'],3,2),('logical',False,['ko','en'],4,2),('logical',False,['ko','en'],3,3)]:
   with self.subTest(args=args),self.assertRaises(ValueError):codec.open(token,*args)
  for other in [VoiceRecovery('b'*32,model='unit-model',clock=lambda:10000),VoiceRecovery('a'*32,model='changed',clock=lambda:10000)]:
   with self.assertRaises(ValueError):other.open(token,'logical',False,['ko','en'])
  clock[0]+=3601
  with self.assertRaises(ValueError):codec.open(token,'logical',False,['ko','en'])
 def test_tampering_malformed_vectors_and_payload_bounds_are_rejected(self):
  codec=VoiceRecovery('a'*32,model='unit');token=codec.seal(state(),'logical',False)
  oversized=state();oversized.known_caption_keys={str(i) for i in range(100001)}
  with self.assertRaises(ValueError):codec.seal(oversized,'logical',False)
  for bad in ['',123,'x'*(MAX_TOKEN+1),token[:-8]+'AAAAAA==']:
   with self.assertRaises(ValueError):codec.open(bad,'logical',False,['ko','en'])
  data=json.loads(zlib.decompress(codec.cipher.decrypt(token.encode())))
  for mutate in [lambda d:d.update(dimension=513),lambda d:d['voices'][0].update(number=3),lambda d:d['voices'][0].update(fullband=1),lambda d:d['voices'][0].update(samples=['AAAA']),lambda d:d['voices'].append(copy.deepcopy(d['voices'][0]))]:
   changed=copy.deepcopy(data);mutate(changed);bad=codec.cipher.encrypt(zlib.compress(json.dumps(changed).encode())).decode()
   with self.assertRaises(ValueError):codec.open(bad,'logical',False,['ko','en'])
 def test_outbox_coalesces_private_frames_before_any_exposed_identity(self):
  out=Outbox(None);out.emit({'type':'voice.checkpoint','token':'first'});out.emit({'type':'speaker.updated','speaker_id':1});out.emit({'type':'voice.checkpoint','token':'latest'});out.emit({'type':'source.final','speaker_id':2})
  self.assertEqual([e['type'] for e in out.items],['voice.checkpoint','speaker.updated','source.final']);self.assertEqual(out.items[0]['token'],'latest')

class RecoveryTransportTests(unittest.IsolatedAsyncioTestCase):
 async def test_new_server_instance_recovers_same_unsaved_people_and_private_metadata_without_disk(self):
  class Backend(FakeModels):
   vector=[1,0,0]
   async def embed_speaker(self,audio,check_turns=False):return voice(self.vector)
  with tempfile.TemporaryDirectory() as directory:
   from server.storage.meetings import MeetingLibrary
   library=MeetingLibrary(Path(directory)/'meeting.sqlite3');backend=Backend();token=None;ready=None;events=[]
   async def speak(ws,seq=0):
    await ws.send(json.dumps(packet(seq,seq*16000,16000)));await ws.send(json.dumps(packet(seq+1,(seq+1)*16000,16000)));await ws.send('{"type":"flush"}')
    nonlocal token
    while True:
     event=json.loads(await ws.recv());events.append(event)
     if event['type']=='voice.checkpoint':token=event['token']
     if event['type']=='caption.final':return event
   for round in range(2):
    app=CaptionServer(backend,'a'*32,library=library)
    async with serve(app.handle,'127.0.0.1',0,process_request=app.http,max_size=16*1024*1024) as server:
     url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
     async with connect(url+'/ws',additional_headers={'Authorization':'Bearer '+'a'*32}) as ws:
      await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'logical','voice_recovery':1,'resuming':bool(round),'next_speaker_number':3 if round else 1,'voice_checkpoint':token}))
      while True:
       e=json.loads(await ws.recv());events.append(e)
       if e['type']=='session.ready':current=e;break
      if not round:
       ready=current;self.assertEqual((await speak(ws))['speaker_id'],1);backend.vector=[0,1,0];self.assertEqual((await speak(ws,2))['speaker_id'],2)
       async with connect(url+'/library',additional_headers={'Authorization':'Bearer '+'a'*32}) as rpc:
        await rpc.send(json.dumps({'op':'update_annotations','session_id':current['session_id'],'expected_revision':0,'operation':{'type':'save_raw_notes','text':'RAM NOTE'}}));self.assertTrue(json.loads(await rpc.recv())['ok'])
       while True:
        e=json.loads(await ws.recv())
        if e['type']=='voice.checkpoint':token=e['token'];break
      else:
       self.assertEqual(current['speaker_continuity'],'recovered');self.assertEqual(current['speaker_scope'],ready['speaker_scope']);self.assertEqual(current['annotation_scope'],ready['annotation_scope']);self.assertEqual(current['annotations']['raw_notes'],'RAM NOTE')
       self.assertFalse(app.live_session.question_evidence.history_complete);self.assertFalse(any('서버 재시작 전의 질문 원문' in note for note in app.live_session.question_evidence.notices))
       backend.vector=[1,0,0];self.assertEqual((await speak(ws))['speaker_id'],1);backend.vector=[0,0,1];self.assertEqual((await speak(ws,2))['speaker_id'],3);backend.vector=[0,1,0];self.assertEqual((await speak(ws,4))['speaker_id'],2)
       await ws.send('{"type":"stop"}')
       async for _ in ws:pass
     await until(lambda:not app.busy)
    await app.auto_notes.close();await app.backups.close()
   self.assertEqual(library.list(),[]);self.assertFalse(any('voice.checkpoint' in str(row) for row in library.db.execute('SELECT * FROM meeting_annotations')));library.close()

class SavedRecoveryTests(unittest.IsolatedAsyncioTestCase):
 async def test_saved_recovery_keeps_archive_authority_and_maximum_number(self):
  from server.storage.meetings import MeetingLibrary
  from tests.test_meetings import event
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)/'meeting.sqlite3';library=MeetingLibrary(path);library.begin('saved','old',['ko','en']);library.event('saved',event('source.final',session_id='old',text='Original confirmed words.',speaker_id=7));library.event('saved',event('caption.final',session_id='old',status='ok',speaker_id=7));library.update_annotations('saved',0,{'type':'save_raw_notes','text':'NEWER ARCHIVE NOTE'});library.close();library=MeetingLibrary(path)
   source=state();source.annotation_scope='saved';codec=VoiceRecovery('a'*32);token=codec.seal(source,'saved',True)
   resumed=SimpleNamespace(languages=['ko','en'],speakers=None,annotation_scope='new',annotations=library.annotations('saved'),annotation_history=[],known_caption_keys=set());_,kind=await VoiceContinuity().attach(resumed,'saved',{'meeting_id':'saved','resuming':True,'next_speaker_number':3,'voice_checkpoint':token},library,codec)
   self.assertEqual(kind,'recovered');self.assertEqual(resumed.annotations['raw_notes'],'NEWER ARCHIVE NOTE');self.assertTrue(resumed.question_evidence.history_complete);self.assertEqual(len(resumed.question_evidence.captions),1);self.assertEqual(resumed.speakers.identify(voice([1,0]))['speaker_id'],1);self.assertEqual(resumed.speakers.identify(voice([-1,0]))['speaker_id'],8)
   self.assertNotIn(token,'\n'.join(library.db.iterdump()));library.close()
 async def test_checkpoint_never_changes_a_fresh_start_or_wrong_meeting(self):
  codec=VoiceRecovery('a'*32);token=codec.seal(state(),'logical',False)
  for message in [{'meeting_id':'new-meeting','resuming':True},{'meeting_id':'logical','resuming':False}]:
   session=state();session.speakers=None;_,kind=await VoiceContinuity().attach(session,None,{**message,'next_speaker_number':3,'voice_checkpoint':token},None,codec);self.assertEqual(kind,'reset');self.assertEqual(session.speakers.identify(voice([1,0]))['speaker_id'],3)

class RecoveryDeliveryTests(unittest.IsolatedAsyncioTestCase):
 async def test_coalesced_later_snapshot_acknowledges_latest_metadata_and_closed_delivery_never_succeeds(self):
  from server.speakers.voice_recovery import CheckpointDelivery
  from server.storage.archive import LibraryError
  delivery=CheckpointDelivery(timeout=.05);delivery.register('a'*32,1);delivery.register('b'*32,2)
  waiting=asyncio.create_task(delivery.wait(2));delivery.acknowledge('a'*32);await asyncio.sleep(.005);self.assertFalse(waiting.done());delivery.acknowledge('b'*32);await waiting
  waiting=asyncio.create_task(delivery.wait(3));delivery.close()
  with self.assertRaises(LibraryError):await waiting
  with self.assertRaises(ValueError):delivery.acknowledge('wrong')
 async def test_unacknowledged_metadata_is_not_reported_as_success(self):
  from server.speakers.voice_recovery import CheckpointDelivery
  from server.storage.archive import LibraryError
  delivery=CheckpointDelivery(timeout=.01);delivery.register('a'*32,1)
  with self.assertRaises(LibraryError):await delivery.wait(1)
 async def test_rpc_waits_until_client_caches_metadata_even_before_first_voice(self):
  backend=FakeModels();app=CaptionServer(backend,'a'*32)
  try:
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
    url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}';headers={'Authorization':'Bearer '+'a'*32}
    async with connect(url+'/ws',additional_headers=headers) as ws:
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'acknowledged','voice_recovery':2}))
     while True:
      e=json.loads(await ws.recv())
      if e['type']=='session.ready':sid=e['session_id']
      if e['type']=='voice.checkpoint':await ws.send(json.dumps({'type':'voice.checkpoint_ack','checkpoint_id':e['checkpoint_id']}));break
     async with connect(url+'/library',additional_headers=headers) as rpc:
      await rpc.send(json.dumps({'op':'update_annotations','session_id':sid,'expected_revision':0,'operation':{'type':'save_raw_notes','text':'LATEST BEFORE RESTART'}}));response=asyncio.create_task(rpc.recv())
      while True:
       frame=json.loads(await ws.recv())
       if frame['type']=='voice.checkpoint':break
      await asyncio.sleep(.01);self.assertFalse(response.done());registry,_,annotations,_=app.voice_recovery.open(frame['token'],'acknowledged',False,['ko','en']);self.assertEqual(registry.voices,[]);self.assertEqual(annotations['raw_notes'],'LATEST BEFORE RESTART')
      await ws.send(json.dumps({'type':'voice.checkpoint_ack','checkpoint_id':frame['checkpoint_id']}));self.assertTrue(json.loads(await response)['ok'])
     await ws.send('{"type":"stop"}')
     async for _ in ws:pass
  finally:await app.auto_notes.close();await app.backups.close()

class ArchiveGenerationRecoveryTests(unittest.IsolatedAsyncioTestCase):
 async def test_saved_checkpoint_and_live_memory_cannot_cross_a_replaced_archive_generation(self):
  from server.storage.meetings import MeetingLibrary
  from server.intelligence.meeting_context import rotate_voice_epochs,make_context
  with tempfile.TemporaryDirectory() as d:
   path=Path(d)/'db.sqlite3';library=MeetingLibrary(path);library.begin('saved','old',['ko','en']);library.finish('saved',False)
   source=state();source.annotation_scope='saved';source.archive_voice_epoch=None
   codec=VoiceRecovery('a'*32,model='unit');old=codec.seal(source,'saved',True)
   continuity=VoiceContinuity();continuity.remember('saved',source,'saved')
   with library.db:rotate_voice_epochs(library.db,['saved'])
   epoch=library.meeting_voice_epoch('saved');self.assertRegex(epoch,'^[a-f0-9]{32}$')
   resumed=state();resumed.speakers=None;resumed.annotations=library.annotations('saved')
   _,kind=await continuity.attach(resumed,'saved',{'meeting_id':'saved','resuming':True,'next_speaker_number':3,'voice_checkpoint':old},library,codec)
   self.assertEqual(kind,'reset');self.assertEqual(resumed.speakers.next_number,3);self.assertFalse(resumed.speakers.voices)
   fresh=codec.seal(resumed,'saved',True);library.close();library=MeetingLibrary(path)
   self.assertEqual(library.meeting_voice_epoch('saved'),epoch)
   next_session=state();next_session.speakers=None;next_session.annotations=library.annotations('saved')
   _,kind=await VoiceContinuity().attach(next_session,'saved',{'meeting_id':'saved','resuming':True,'next_speaker_number':3,'voice_checkpoint':fresh},library,codec)
   self.assertEqual(kind,'recovered');self.assertEqual(next_session.speakers.scope,resumed.speakers.scope)
   self.assertNotIn(old,'\n'.join(library.db.iterdump()));library.close()
