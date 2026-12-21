"""A pending identity belongs to the meeting, never to a reusable native slot."""
import copy,json,unittest,zlib
import numpy as np
from server.speakers.speakers import Voice
from server.speakers.tracking_registry import TrackingRegistry
from server.speakers.speaker_preview import ReadOnlyGallery
from server.speakers.voice_recovery import VoiceRecovery
from tests.test_speaker_tracking import analysis
from tests.test_voice_recovery import state

class PendingVoiceTests(unittest.TestCase):
 def reserve(self,registry,index=1,slot=('mic','old',0)):
  result=registry.probe_identify(analysis(index,1.8),slot,False,True)
  self.assertEqual(result['speaker_status'],'reserved');return result['speaker_id']
 def test_reconnect_and_later_confirmation_retain_the_original_number(self):
  registry=TrackingRegistry();registry.identify(analysis(0),True)
  number=self.reserve(registry);registry.release_reservations('mic','old')
  restored=TrackingRegistry.from_registry(registry)
  self.assertFalse(restored.reserved);self.assertEqual(len(restored.voices),1)
  self.assertEqual(restored.probe_identify(analysis(1,1.8),('system','new',7),False,False)['speaker_id'],number)
  self.assertEqual(restored.probe_identify(analysis(1),('system','new',7),True,False),{'speaker_id':number,'speaker_status':'new'})
  self.assertEqual([v.number for v in restored.voices],[1,2]);self.assertFalse(restored.pending_voices);self.assertEqual(restored.next_number,3)
 def test_slot_reuse_does_not_turn_a_different_voice_into_the_reserved_person(self):
  registry=TrackingRegistry();slot=('system','one',0);number=self.reserve(registry,1,slot)
  other=registry.probe_identify(analysis(2),slot,True,True)
  self.assertEqual(other['speaker_id'],2);self.assertNotEqual(other['speaker_id'],number)
  self.assertEqual(registry.probe_identify(analysis(1),('system','two',6),True,False)['speaker_id'],number)
  self.assertEqual({v.number for v in registry.voices},{1,2});self.assertEqual(registry.next_number,3)
 def test_a_reused_slot_matching_an_existing_person_does_not_erase_the_other_identity(self):
  registry=TrackingRegistry();registry.identify(analysis(0),True);number=self.reserve(registry)
  self.assertEqual(registry.probe_identify(analysis(0),('mic','old',0),True,False)['speaker_id'],1)
  self.assertFalse(registry.reserved);self.assertEqual(registry.pending_voices[0].number,number)
  self.assertEqual(registry.probe_identify(analysis(1),('system','new',2),True,False)['speaker_id'],number)
 def test_subthreshold_similarity_neither_confirms_a_pending_person_nor_allocates_a_duplicate(self):
  registry=TrackingRegistry();self.reserve(registry,0)
  item={**analysis(0),'embedding':np.array([.55,np.sqrt(1-.55**2),*([0.]*8)])}
  self.assertIsNone(registry.identify(item,True)['speaker_id']);self.assertEqual(registry.next_number,2);self.assertFalse(registry.voices)
 def test_close_pending_candidates_are_not_disambiguated_by_slot_number(self):
  registry=TrackingRegistry();registry.pending_voices=[Voice(1,[np.array([1.,0.])]),Voice(2,[np.array([.98,np.sqrt(1-.98**2)])])];registry.next_number=3
  item={**analysis(0),'embedding':np.array([1.,0.])}
  self.assertIsNone(registry.probe_identify(item,('mic','new',0),True,True)['speaker_id']);self.assertEqual(registry.next_number,3)
 def test_preview_can_read_pending_number_without_enrollment_or_reference_drift(self):
  registry=TrackingRegistry();number=self.reserve(registry);view=ReadOnlyGallery(registry)
  before=copy.deepcopy(registry.pending_voices);revision=registry.revision
  item={**analysis(1,1.),'context_quality':{'status':'insufficient'}}
  self.assertEqual(view.probe_identify(item,('system','fast',0),True,True)['speaker_id'],number)
  self.assertFalse(registry.voices);self.assertEqual(registry.revision,revision);self.assertEqual(registry.next_number,2)
  np.testing.assert_array_equal(before[0].samples[0],registry.pending_voices[0].samples[0])
 def test_clone_keeps_pending_evidence_independent_of_retired_input_state(self):
  registry=TrackingRegistry();self.reserve(registry);copy_registry=TrackingRegistry.from_registry(registry)
  registry.pending_voices[0].samples[0][:]=0
  self.assertEqual(copy_registry.preview_identify(analysis(1))['speaker_id'],1)
  self.assertFalse(copy_registry.reserved)
 def test_mixed_or_insufficient_context_never_creates_a_pending_reference(self):
  for status in ['mixed','insufficient']:
   registry=TrackingRegistry();item={**analysis(1,1.8),'context_quality':{'status':status,'speech_s':1.8}}
   self.assertIsNone(registry.probe_identify(item,('mic','old',0),False,True)['speaker_id']);self.assertFalse(registry.pending_voices);self.assertEqual(registry.next_number,1)

class PendingRecoveryTests(unittest.TestCase):
 def codec(self):return VoiceRecovery('pending-test-secret'*3,model='unit-pending')
 def session(self):
  source=state();source.speakers=TrackingRegistry();source.speakers.probe_identify(analysis(0,1.8),('mic','old',0),False,True);return source
 def test_pending_only_roundtrip_preserves_features_and_confirms_the_same_number(self):
  source=self.session();codec=self.codec();token=codec.seal(source,'logical',False)
  registry,_,_,_=codec.open(token,'logical',False,['ko','en'],2)
  self.assertFalse(registry.voices);self.assertEqual(registry.pending_voices[0].number,1)
  np.testing.assert_array_equal(registry.pending_voices[0].samples[0],source.speakers.pending_voices[0].samples[0])
  restored=TrackingRegistry.from_registry(registry);self.assertEqual(restored.probe_identify(analysis(0),('system','new',5),True,True)['speaker_id'],1);self.assertEqual(restored.next_number,2)
 def test_legacy_recovery_frames_without_pending_state_still_open(self):
  source=state();codec=self.codec();token=codec.seal(source,'logical',False)
  payload=json.loads(zlib.decompress(codec.cipher.decrypt(token.encode())));payload['version']=1;payload.pop('pending')
  legacy=codec.cipher.encrypt(zlib.compress(json.dumps(payload).encode())).decode()
  restored,_,_,_=codec.open(legacy,'logical',False,['ko','en']);self.assertEqual(len(restored.voices),2);self.assertFalse(restored.pending_voices)
 def test_pending_frames_reject_duplicates_dimensions_and_unbounded_reference_samples(self):
  source=self.session();codec=self.codec();token=codec.seal(source,'logical',False);payload=json.loads(zlib.decompress(codec.cipher.decrypt(token.encode())))
  for mutate in [lambda p:p['pending'].append(copy.deepcopy(p['pending'][0])),lambda p:p.update(dimension=1),lambda p:p['pending'][0]['samples'].append(p['pending'][0]['samples'][0]),lambda p:p['voices'].append(copy.deepcopy(p['pending'][0]))]:
   bad=copy.deepcopy(payload);mutate(bad);frame=codec.cipher.encrypt(zlib.compress(json.dumps(bad).encode())).decode()
   with self.assertRaises(ValueError):codec.open(frame,'logical',False,['ko','en'])

class PendingTransportTests(unittest.IsolatedAsyncioTestCase):
 async def test_native_pending_number_survives_a_new_server_instance_and_then_confirms(self):
  import asyncio
  from websockets.asyncio.server import serve
  from websockets.asyncio.client import connect
  from server.transport.app import CaptionServer
  from server.speakers.speaker_tracking_service import SpeakerTrackingService
  from tests.test_native_session import Backend
  from tests.test_speaker_tracking import Encoder
  from tests.test_speaker_tracking_service import Native,Speech
  from tests.test_speaker_preview import FastNative
  from tests.test_server import packet,until
  class PreviewBackend(Backend):
   def create_speaker_tracking(self,emit,registry,on_registry):
    return SpeakerTrackingService(Native(),Encoder(),Speech(),emit,registry=TrackingRegistry.from_registry(registry),on_registry=on_registry,preview_native=FastNative())
  token=None;scope=None
  for index in range(2):
   app=CaptionServer(PreviewBackend(),'p'*32)
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as host:
    port=host.sockets[0].getsockname()[1]
    async with connect(f'ws://127.0.0.1:{port}/ws',additional_headers={'Authorization':'Bearer '+'p'*32}) as socket:
     ready=asyncio.Event();events=[]
     async def read():
      nonlocal token
      async for raw in socket:
       e=json.loads(raw)
       if e['type']=='voice.checkpoint':
        if e.get('status')=='ready':token=e['token'];await socket.send(json.dumps({'type':'voice.checkpoint_ack','checkpoint_id':e['checkpoint_id']}))
        continue
       events.append(e)
       if e['type']=='session.ready':ready.set()
     reader=asyncio.create_task(read())
     await socket.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'pending-transport','resuming':bool(index),'next_speaker_number':2 if index else 1,'voice_recovery':2,**({'voice_checkpoint':token} if token else {})}))
     await asyncio.wait_for(ready.wait(),3);r=next(e for e in events if e['type']=='session.ready')
     if index:self.assertEqual(r['speaker_continuity'],'recovered');self.assertEqual(r['speaker_scope'],scope)
     scope=r['speaker_scope']
     for k in range(36 if index else 26):
      await socket.send(json.dumps(packet(k,k*1600)));await until(lambda:app.live_session.sources['mic'].expected>=(k+1)*1600)
      if k%3==0:await app.live_session.native_speakers.barrier()
     await app.live_session.native_speakers.barrier()
     if not index:
      self.assertFalse(app.live_session.speakers.voices);self.assertEqual([v.number for v in app.live_session.speakers.pending_voices],[1])
      await until(lambda:token is not None and len(app.voice_recovery.open(token,'pending-transport',False,['ko','en'])[0].pending_voices)==1)
      await until(lambda:any(e['type']=='speaker.activity' and e.get('speaker_id')==1 and e.get('provisional') for e in events))
      await socket.close();await reader
     else:
      self.assertEqual([v.number for v in app.live_session.speakers.voices],[1]);self.assertFalse(app.live_session.speakers.pending_voices);self.assertEqual(app.live_session.speakers.next_number,2)
      await socket.send('{"type":"stop"}');await reader
     self.assertFalse(any(e.get('speaker_id') not in (None,1) for e in events))
