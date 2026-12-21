"""Live preview must never own identities or final-caption attribution."""
import copy,threading,unittest
from types import SimpleNamespace
import numpy as np
from server.speakers.native_diarization import NativeDiarizer,NativeDiarizationStream
from server.speakers.native_session_speakers import NativeSessionSpeakers
from server.speakers.speaker_preview import ReadOnlyGallery
from server.speakers.speaker_tracking_service import SpeakerTrackingService
from server.speakers.tracking_registry import TrackingRegistry
from tests.test_speaker_tracking import Encoder,analysis
from tests.test_speaker_tracking_service import Native,Speech

class FastNative(Native):
 first_samples,chunk_samples,step_frames=5120,5376,16
 def infer(self,wave,first,last,cache):
  frames=0 if cache is None else cache['frames'];start=0 if first else self.audio_chunk_start(frames)
  count=(start+len(wave))//160-frames if last else self.step_frames
  p=np.full((count,8),.1,np.float32);p[:,0]=.9
  return p,{'frames':frames+count}

class ReadOnlyTests(unittest.TestCase):
 def test_preview_cannot_enroll_reserve_or_adapt_a_reference(self):
  registry=TrackingRegistry();view=ReadOnlyGallery(registry)
  self.assertIsNone(view.probe_identify(analysis(),('system','fast',0),True,True)['speaker_id']);self.assertEqual(registry.next_number,1)
  registry.identify(analysis(),True);stamp=registry.revision;before=copy.deepcopy(registry.voices)
  self.assertEqual(view.identify(analysis(),True,allow_new=True)['speaker_id'],1)
  self.assertEqual(registry.revision,stamp);self.assertFalse(registry.reserved)
  for prior,current in zip(before,registry.voices):
   self.assertEqual(len(prior.samples),len(current.samples))
   for a,b in zip(prior.samples,current.samples):np.testing.assert_array_equal(a,b)
 def test_preview_sees_new_causal_enrollments_and_merge_undo(self):
  registry=TrackingRegistry();view=ReadOnlyGallery(registry);self.assertIsNone(view.identify(analysis(1))['speaker_id'])
  registry.identify(analysis(1),True);self.assertEqual(view.identify(analysis(1))['speaker_id'],1)
  registry.merges={'2':1};self.assertEqual(view.merges,{'2':1});registry.merges={};self.assertEqual(view.merges,{})
 def test_native_views_share_weights_but_keep_distinct_processors(self):
  class Processor:
   num_samples_first_audio_chunk=16640;num_samples_per_audio_chunk=16640;num_mel_frames_per_step=72;streaming_latency_ms=1040
   def set_streaming_mode(self,mode):self.mode=mode;self.streaming_latency_ms=320
  native=NativeDiarizer.__new__(NativeDiarizer);native.processor=Processor();native.model=object();native.lock=threading.Lock();native.fingerprint='weights'
  fast=native.view('ultra_low_latency');self.assertIs(fast.model,native.model);self.assertIs(fast.lock,native.lock);self.assertIsNot(fast.processor,native.processor);self.assertEqual(native.processor.streaming_latency_ms,1040);self.assertEqual(fast.input_latency_ms,320)
  with self.assertRaises(ValueError):native.view('invented')

class ServiceTests(unittest.IsolatedAsyncioTestCase):
 async def make(self,fast=None):
  events=[];s=SpeakerTrackingService(Native(),Encoder(),Speech(),events.append,preview_native=fast or FastNative())
  self.addAsyncCleanup(s.finish);return s,events
 async def feed(self,s,seconds=4):
  raw=(np.ones(1600,dtype='<i2')*100).tobytes()
  for k in range(round(seconds*10)):
   for source in ['mic','system']:self.assertTrue(s.offer_audio(source,raw,k*1600))
   await s.barrier()
 async def test_two_inputs_use_separate_display_caches_and_one_gallery(self):
  s,events=await self.make();await self.feed(s)
  baseline=SpeakerTrackingService(Native(),Encoder(),Speech(),lambda e:None);self.addAsyncCleanup(baseline.finish);await self.feed(baseline)
  self.assertEqual(len(s.registry.voices),1);self.assertEqual(s.registry.next_number,baseline.registry.next_number);self.assertEqual(s.registry.revision,baseline.registry.revision)
  slow={e['stream_id'] for e in events if e['type']=='speaker.activity'};quick={e['stream_id'] for e in events if e['type']=='speaker.preview_activity'}
  self.assertEqual(len(slow),2);self.assertEqual(len(quick),2);self.assertFalse(slow&quick)
  self.assertTrue(all(e.get('preview_internal') for e in events if e['type']=='speaker.activity'))
  self.assertTrue(any(e.get('speaker_id')==1 for e in events if e['type']=='speaker.preview_activity'))
  await s.finish();self.assertFalse(s._owned);self.assertFalse(s._preview_owned)
 async def test_preview_failure_falls_back_without_failing_caption_owner(self):
  class Broken(FastNative):
   def infer(self,*args):raise RuntimeError('private preview details')
  s,events=await self.make(Broken());await self.feed(s)
  self.assertFalse(s._failure);self.assertFalse(s._preview_owned);self.assertEqual(len(s.registry.voices),1)
  self.assertTrue(any(e['type']=='speaker.preview_fallback' for e in events));self.assertFalse(any(e['type']=='speaker.tracking_error' for e in events))
  self.assertTrue(any(e['type']=='speaker.activity' and not e.get('preview_internal') and e.get('speaker_id')==1 for e in events));self.assertNotIn('private preview',str(events))
 async def test_preview_finalization_failure_does_not_break_stop(self):
  class BadFinal(FastNative):
   def infer(self,wave,first,last,cache):
    if last:raise RuntimeError('private finalization')
    return super().infer(wave,first,last,cache)
  s,events=await self.make(BadFinal());await self.feed(s);await s.finish()
  self.assertFalse(s._failure);self.assertFalse(s._owned);self.assertFalse(s._preview_owned);self.assertTrue(any(e['type']=='speaker.preview_fallback' for e in events))
 async def test_reset_retires_both_caches_and_releases_pcm(self):
  s,events=await self.make();await self.feed(s);pairs=[*s._owned.values(),*s._preview_owned.values()];old={e['stream_id'] for e in events if 'stream_id' in e}
  await s.reset_source('mic',80000);self.assertNotIn('mic',s._owned);self.assertNotIn('mic',s._preview_owned)
  self.assertTrue(all(t.retained_audio_samples==0 for native,t in pairs if t.source=='mic'))
  mark=len(events);raw=b'\0'*3200
  for k in range(12):s.offer_audio('mic',raw,80000+k*1600);await s.barrier()
  self.assertTrue(all(e['stream_id'] not in old for e in events[mark:] if e.get('source')=='mic' and 'stream_id' in e))

 async def test_queued_audio_drops_only_the_stale_preview_and_keeps_primary_clock(self):
  s,events=await self.make();await self.feed(s)
  primary=s._owned['mic'][0];old_native,old_tracker=s._preview_owned['mic'];raw=(np.ones(1600,dtype='<i2')*100).tobytes()
  for k in range(40,52):self.assertTrue(s.offer_audio('mic',raw,k*1600))
  await s.barrier()
  self.assertIs(s._owned['mic'][0],primary);self.assertEqual(s._processed_end['mic'],52*1600);self.assertEqual(s.accepted_end['mic'],52*1600)
  self.assertTrue(old_native.closed);self.assertIsNone(old_native.cache);self.assertFalse(len(old_native.buffer));self.assertEqual(old_tracker.retained_audio_samples,0)
  self.assertTrue(any(e['type']=='speaker.preview_skipped' and e['source']=='mic' for e in events));self.assertFalse(s._failure)
  self.assertNotEqual(s._preview_owned['mic'][0].identity,old_native.identity)

class IntegrationTests(unittest.TestCase):
 def make(self):
  events=[];caption=SimpleNamespace(source='mic',start=0,end=32000,speaker_id=None,speaker_status='pending',locked=False)
  parent=SimpleNamespace(sources={'mic':None},captions={'c':caption},annotations={'merges':{}},closed=False,paused=False,stopping=False,speakers=None)
  parent.event=lambda kind,c=None,**kw:events.append({'type':kind,**kw,**({'caption_id':c.speaker_id} if c else {})})
  adapter=NativeSessionSpeakers(parent,lambda *args:None)
  return parent,caption,adapter,events
 def event(self,kind,number,**kw):return {'type':kind,'source':'mic','stream_id':'preview' if kind=='speaker.preview_activity' else 'slow','version':1,'active':True,'overlap':False,'provisional':True,'speaker_id':number,'region_start_sample':0,'observed_through_sample':32000,'input_through_sample':32000,**kw}
 def test_preview_updates_display_without_changing_unlocked_or_final_caption_evidence(self):
  parent,caption,a,events=self.make();a.observe(self.event('speaker.activity',1,preview_internal=True));self.assertEqual(caption.speaker_id,1)
  before=(dict(a.live),list(a.regions['mic']),list(a.overlaps['mic']))
  a.observe(self.event('speaker.preview_activity',2,overlap_spans=[(0,32000)],overlap=True));self.assertEqual(caption.speaker_id,1);self.assertEqual(before,(dict(a.live),list(a.regions['mic']),list(a.overlaps['mic'])))
  self.assertEqual([e['speaker_id'] for e in events if e['type']=='speaker.activity'],[2]);caption.locked=True;a.observe(self.event('speaker.preview_activity',3));self.assertEqual(caption.speaker_id,1)
 def test_pause_gap_and_stop_cannot_publish_a_stale_preview_number(self):
  parent,caption,a,events=self.make();parent.paused=True;a.observe(self.event('speaker.preview_activity',2));self.assertFalse(events)
  parent.paused=False;a.gaps['mic'].append((0,32000));a.observe(self.event('speaker.preview_activity',2));self.assertFalse(events[-1]['active']);self.assertIsNone(events[-1]['speaker_id'])
  parent.stopping=True;size=len(events);a.observe(self.event('speaker.preview_activity',2));self.assertEqual(len(events),size)
