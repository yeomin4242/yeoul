import asyncio,threading,unittest
import numpy as np
from server.speakers.native_diarization import NativeDiarizationStream
from server.speakers.speaker_tracking_service import SpeakerTrackingService
from tests.test_native_diarization import Model
from tests.test_speaker_tracking import Encoder,Detector
class Native(Model):
 def stream(self,**kwargs):return NativeDiarizationStream(self,**kwargs)
class Speech:
 def stream(self):return Detector()
class ServiceTests(unittest.IsolatedAsyncioTestCase):
 async def make(self,native=None):
  events=[];thread_ids=[]
  s=SpeakerTrackingService(native or Native(),Encoder(),Speech(),lambda e:(events.append(e),thread_ids.append(threading.get_ident())))
  async def cleanup():
   try:await s.finish()
   except asyncio.CancelledError:
    if not s._task.cancelled():raise
  self.addAsyncCleanup(cleanup)
  return s,events,thread_ids
 async def test_bounded_refusal_does_not_advance_the_input_clock(self):
  s,events,_=await self.make();raw=(np.ones(16000,dtype='<i2')*100).tobytes()
  self.assertTrue(s.offer_audio('mic',raw,0));self.assertTrue(s.offer_audio('mic',raw,16000))
  self.assertFalse(s.offer_audio('mic',raw,32000));self.assertEqual(s.accepted_end['mic'],32000)
  self.assertEqual((await s.barrier())['mic'],32000);self.assertEqual(s.pending_samples['mic'],0)
  self.assertTrue(s.offer_audio('mic',raw,32000));await s.finish()
  self.assertEqual(s.pending_samples,{'mic':0,'system':0})
 async def test_two_sources_share_numbers_and_callbacks_stay_on_event_loop(self):
  s,events,threads=await self.make();raw=(np.ones(1600,dtype='<i2')*100).tobytes()
  for k in range(40):
   for source in ['mic','system']:self.assertTrue(s.offer_audio(source,raw,k*1600))
   await s.barrier()
  await s.finish();self.assertEqual(len(s.registry.voices),1)
  self.assertEqual(set(threads),{threading.get_ident()})
  self.assertEqual([e['event_seq'] for e in events],list(range(1,len(events)+1)))
  finals=[e for e in events if e['type']=='speaker.activity' and e.get('final')]
  self.assertEqual({e['source'] for e in finals},{'mic','system'})
 async def test_reset_closes_old_stream_before_new_origin_and_rejects_old_audio(self):
  s,events,_=await self.make();raw=b'\0'*3200
  for k in range(12):self.assertTrue(s.offer_audio('mic',raw,k*1600))
  await s.barrier();old=[e['stream_id'] for e in events if e['type']=='speaker.activity'][-1]
  await s.reset_source('mic',32000)
  with self.assertRaises(ValueError):s.offer_audio('mic',raw,19200)
  start=len(events)
  for k in range(12):self.assertTrue(s.offer_audio('mic',raw,32000+k*1600))
  await s.finish();new=[e for e in events[start:] if e['type']=='speaker.activity']
  self.assertTrue(new);self.assertTrue(all(e['stream_id']!=old for e in new))
  self.assertTrue(all(e['input_through_sample']>=32000 for e in new))
 async def test_invalid_packet_is_rejected_before_queue_mutation(self):
  s,_,_=await self.make()
  for source,raw,start in [('bad',b'\0\0',0),('mic',b'\0',0),('mic',b'\0\0',2)]:
   with self.assertRaises(ValueError):s.offer_audio(source,raw,start)
  self.assertEqual(s.accepted_end,{'mic':0,'system':0});self.assertEqual(s._queue.qsize(),0)
 async def test_failure_clears_owned_pcm_and_fails_waiters_without_private_error(self):
  class Broken(Native):
   def infer(self,*args):raise RuntimeError('private model details')
  s,events,_=await self.make(Broken());raw=b'\0'*32000
  s.offer_audio('mic',raw,0);s.offer_audio('mic',raw,16000)
  with self.assertRaisesRegex(RuntimeError,'Speaker tracking failed'):await s.barrier()
  await s.finish();self.assertTrue(s.closed);self.assertFalse(s._owned)
  self.assertEqual(s.pending_samples,{'mic':0,'system':0})
  self.assertEqual(events[-1]['type'],'speaker.tracking_error')
  self.assertNotIn('private',str(events))
 async def test_finish_is_idempotent_and_prevents_late_offers(self):
  s,_,_=await self.make();await s.finish();await s.finish()
  with self.assertRaises(ValueError):s.offer_audio('mic',b'\0\0',0)

 async def test_cancelled_finish_while_queue_full_still_closes(self):
  s,_,_=await self.make();entered=threading.Event();release=threading.Event()
  self.addCleanup(release.set)
  process=s._process
  def blocked(*args):
   entered.set();release.wait(2)
   return process(*args)
  s._process=blocked
  self.assertTrue(s.offer_audio('mic',b'\0\0',0))
  async with asyncio.timeout(2):
   while not entered.is_set():await asyncio.sleep(.001)
  for i in range(1,65):self.assertTrue(s.offer_audio('mic',b'\0\0',i))
  self.assertTrue(s._queue.full())
  first=asyncio.create_task(s.finish())
  await asyncio.sleep(.01)
  first.cancel()
  with self.assertRaises(asyncio.CancelledError):await first
  release.set()
  await asyncio.wait_for(s.finish(),2)
  self.assertTrue(s.closed)
  self.assertEqual(s.pending_samples,{'mic':0,'system':0})

 async def test_cancelled_reset_still_commits_its_clock_before_reopening_input(self):
  gate=threading.Event()
  class Slow(Native):
   def infer(self,*args):
    gate.wait(2)
    return super().infer(*args)
  s,events,_=await self.make(Slow());raw=b'\0'*32000
  s.offer_audio('mic',raw,0);s.offer_audio('mic',raw,16000)
  reset=asyncio.create_task(s.reset_source('mic',64000));await asyncio.sleep(.01)
  reset.cancel()
  with self.assertRaises(ValueError):s.offer_audio('mic',b'\0\0',32000)
  gate.set()
  with self.assertRaises(asyncio.CancelledError):await reset
  await s.barrier()
  self.assertEqual(s.accepted_end['mic'],64000)
  self.assertTrue(s.offer_audio('mic',b'\0\0',64000))

 async def test_owner_cancellation_waits_for_inference_then_releases_all_pcm(self):
  gate=threading.Event();entered=threading.Event()
  class Slow(Native):
   def infer(self,*args):
    entered.set();gate.wait(2)
    return super().infer(*args)
  s,events,_=await self.make(Slow());raw=b'\0'*32000
  s.offer_audio('mic',raw,0);s.offer_audio('mic',raw,16000)
  waiter=asyncio.create_task(s.barrier())
  async with asyncio.timeout(2):
   while not entered.is_set():await asyncio.sleep(.001)
  s._task.cancel();gate.set()
  with self.assertRaises(asyncio.CancelledError):await s._task
  with self.assertRaises(RuntimeError):await waiter
  self.assertFalse(s._owned);self.assertTrue(s.closed)
  self.assertEqual(s.pending_samples,{'mic':0,'system':0})
  self.assertFalse(events)

 async def test_merge_updates_and_undo_are_owned_snapshots(self):
  s,_,_=await self.make();merges={'2':1};await s.set_merges(merges);merges.clear()
  self.assertEqual(s.registry.merges,{'2':1})
  await s.set_merges({});self.assertEqual(s.registry.merges,{})
 async def test_invalid_merge_graph_is_rejected_before_queue_mutation(self):
  s,_,_=await self.make()
  for value in [{'1':2,'2':1},{'01':2},{'1':True},{'1':1000001},[]]:
   with self.assertRaises(ValueError):await s.set_merges(value)
  self.assertFalse(s.registry.merges);self.assertEqual(s._queue.qsize(),0)
