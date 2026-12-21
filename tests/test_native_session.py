import asyncio,hashlib,unittest
import numpy as np
from server.speakers.native_session_speakers import attribution
from server.pipeline.session import Session
from server.speakers.tracking_registry import TrackingRegistry
from server.speakers.speaker_tracking_service import SpeakerTrackingService
from server.speakers.voice_recovery import VoiceRecovery
from tests.test_server import FakeModels,packet
from tests.test_speaker_tracking_service import Native,Speech
from tests.test_speaker_tracking import Encoder

class Backend(FakeModels):
 native_speaker_status='ready'
 def create_speaker_tracking(self,emit,registry,on_registry):
  return SpeakerTrackingService(Native(),Encoder(),Speech(),emit,registry=TrackingRegistry.from_registry(registry),on_registry=on_registry)
 async def embed_speaker(self,audio,check_turns=False):
  return {'status':'ok','embedding':np.array([0.,1.]),'duration':len(audio)/32000,'speech_s':len(audio)/32000}

def region(start,end,number,**extra):return {'start_sample':round(start*16000),'end_sample':round(end*16000),'speaker_id':number,**extra}

class AttributionTests(unittest.TestCase):
 def test_mixed_caption_does_not_get_the_last_persons_number(self):
  self.assertEqual(attribution(0,64000,[region(0,2,1),region(2,4,2)])['speaker_status'],'mixed')
 def test_unknown_live_tail_is_included_in_purity(self):
  self.assertIsNone(attribution(0,64000,[region(0,1,1)],region(1,4,None))['speaker_id'])
 def test_tracking_gap_overrides_number_without_changing_transcript(self):
  self.assertEqual(attribution(0,64000,[region(0,4,1)],gaps=[(100,200)])['speaker_status'],'unavailable')
 def test_small_silence_and_provisional_number_are_distinct_from_confirmed(self):
  self.assertEqual(attribution(0,64000,[region(.2,3.5,1,provisional=True)])['speaker_status'],'provisional')
 def test_user_merge_is_resolved_without_rewriting_raw_regions(self):
  regions=[region(0,2,1),region(2,4,2)]
  self.assertEqual(attribution(0,64000,regions,merges={'2':1})['speaker_id'],1)
  self.assertEqual(attribution(0,64000,regions)['speaker_status'],'mixed')

 def test_short_known_span_cannot_label_a_long_unobserved_caption(self):
  self.assertIsNone(attribution(0,160000,[region(0,.5,1)])['speaker_id'])
 def test_sustained_native_overlap_does_not_get_one_persons_number(self):
  self.assertEqual(attribution(0,64000,[region(0,4,1)],overlaps=[(10000,15000)])['speaker_status'],'mixed')
 def test_final_metadata_updates_question_evidence_without_replacing_source_text(self):
  from server.intelligence.live_questions import MeetingEvidence
  evidence=MeetingEvidence();evidence.observe({'type':'source.final','session_id':'s','utterance_id':'u','text':'original','speaker_id':1,'speaker_status':'matched'})
  evidence.observe({'type':'caption.final','session_id':'s','utterance_id':'u','text':'late draft','speaker_id':None,'speaker_status':'mixed'})
  value=evidence.captions['s:u'];self.assertEqual(value['text'],'original');self.assertIsNone(value['speaker_id']);self.assertEqual(value['speaker_status'],'mixed')

class NativeSessionTests(unittest.IsolatedAsyncioTestCase):
 async def run_session(self,backend,native=True):
  events=[];s=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
  self.addAsyncCleanup(s.close)
  if native:await s.start_speakers()
  for k in range(40):
   await s.receive_audio(packet(k,k*1600,silence=k>=32))
   if s.native_speakers and k%3==0:await s.native_speakers.barrier()
  await s.stop();return s,events
 async def test_native_activity_and_caption_use_one_registry_without_legacy_overwrite(self):
  s,events=await self.run_session(Backend())
  final=[e for e in events if e['type']=='caption.final' and e.get('text')]
  self.assertTrue(final);self.assertEqual({e['speaker_id'] for e in final},{1})
  self.assertEqual(len(s.speakers.voices),1)
  self.assertTrue(any(e['type']=='speaker.activity' and e.get('speaker_id')==1 for e in events))
  self.assertTrue(any(e['type']=='speaker.updated' for e in events))
  self.assertFalse(s.native_speakers.service._owned)
 async def test_native_processing_does_not_change_final_asr_pcm(self):
  before=FakeModels();after=Backend()
  await self.run_session(before,False);await self.run_session(after)
  def audio(model):return [hashlib.sha256(job.audio).hexdigest() for kind,job in model.calls if kind=='asr' and job.final]
  self.assertEqual(audio(before),audio(after));self.assertTrue(audio(after))
 async def test_registry_checkpoint_is_a_stable_copy_and_recovers_same_people(self):
  s,events=await self.run_session(Backend());owner=s.native_speakers.service.registry
  self.assertIsNot(s.speakers,owner);self.assertIsNot(s.speakers.voices[0].samples[0],owner.voices[0].samples[0])
  token=VoiceRecovery('x'*32,model='test').seal(s,'meeting',False)
  registry,*_=VoiceRecovery('x'*32,model='test').open(token,'meeting',False,['ko','en'],s.speakers.next_number)
  self.assertEqual(registry.scope,s.speakers.scope)
  self.assertEqual(registry.identify({'status':'ok','embedding':np.array([1.,0.]),'duration':3})['speaker_id'],1)
 async def test_late_native_regions_cannot_mutate_a_final_caption(self):
  s,events=await self.run_session(Backend());caption=next(c for c in s.captions.values() if c.locked)
  before=(caption.speaker_id,caption.speaker_status,caption.text,caption.translation)
  s.native_speakers.observe({'type':'speaker.region','source':caption.source,'start_sample':caption.start,'end_sample':caption.end,'speaker_id':99})
  self.assertEqual((caption.speaker_id,caption.speaker_status,caption.text,caption.translation),before)
 async def test_pause_and_input_gap_recreate_streams_but_keep_the_gallery(self):
  events=[];s=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append);self.addAsyncCleanup(s.close);await s.start_speakers()
  for k in range(35):
   await s.receive_audio(packet(k,k*1600))
   if k%3==0:await s.native_speakers.barrier()
  await s.native_speakers.barrier();scope=s.speakers.scope
  s.pause();await s.pause_speakers();s.resume()
  for k in range(35,70):
   await s.receive_audio(packet(k,k*1600+16000))
   if k%3==0:await s.native_speakers.barrier()
  await s.stop();self.assertEqual(s.speakers.scope,scope);self.assertEqual(len(s.speakers.voices),1)

class IndependentSpeechEvidenceTests(unittest.IsolatedAsyncioTestCase):
 async def test_real_native_regions_certify_speech_but_preview_gaps_and_old_regions_do_not(self):
  from server.pipeline.session import Caption
  s=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},lambda e:None);self.addAsyncCleanup(s.close);await s.start_speakers();n=s.native_speakers
  c=Caption('mic','ko','en',0,end=16000)
  n.apply(c);self.assertFalse(c.speech_observed)
  n.regions['mic'].append(region(0,1,1));n.apply(c);self.assertTrue(c.speech_observed);self.assertEqual(c.speaker_id,1)
  c=Caption('mic','ko','en',32000,end=48000);n.apply(c);self.assertFalse(c.speech_observed)
  n.overlaps['mic'].append((32000,40000));n.apply(c);self.assertTrue(c.speech_observed);self.assertIsNone(c.speaker_id)
  c=Caption('mic','ko','en',0,end=16000);n.gaps['mic'].append((0,100));n.apply(c);self.assertFalse(c.speech_observed)
