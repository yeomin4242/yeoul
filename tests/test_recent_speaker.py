"""Closed-region feedback is separate from live activity and caption evidence."""
import copy,unittest
from types import SimpleNamespace
from server.speakers.native_session_speakers import NativeSessionSpeakers
from server.speakers.speaker_tracking_service import SpeakerTrackingService
class RecentSpeakerTests(unittest.TestCase):
 def make(self):
  events=[];caption=SimpleNamespace(source='system',start=37,end=32037,speaker_id=9,speaker_status='matched',locked=True)
  session=SimpleNamespace(sources={'system':None,'mic':None},captions={'locked':caption},annotations={'merges':{}},closed=False,paused=False,stopping=False,speakers=None)
  session.event=lambda kind,c=None,**values:events.append({'type':kind,**values})
  return session,NativeSessionSpeakers(session,lambda *args:None),events,caption
 def event(self,**patch):return {'type':'speaker.region','source':'system','stream_id':'slow:1','start_sample':37,'end_sample':32037,'input_through_sample':38000,'origin_sample':37,'speaker_id':4,'speaker_status':'matched','provisional':False,**patch}
 def test_known_closed_region_is_a_past_cue_without_changing_locked_caption(self):
  session,a,events,caption=self.make();before=copy.copy(caption);a.observe(self.event())
  self.assertEqual([e['type'] for e in events],['speaker.recent']);self.assertEqual(events[0]['speaker_id'],4);self.assertNotIn('active',events[0]);self.assertEqual(vars(caption),vars(before));self.assertEqual(len(a.regions['system']),1)
 def test_pending_reference_stays_provisional_and_inputs_stay_separate(self):
  session,a,events,_=self.make();a.observe(self.event(speaker_status='reserved',provisional=True));self.assertTrue(events[0]['provisional']);self.assertEqual(events[0]['source'],'system');self.assertFalse(a.regions['mic'])
 def test_unknown_mixed_short_stale_and_malformed_regions_are_not_cues(self):
  for patch in [{'speaker_id':None},{'speaker_id':True},{'speaker_id':1000001},{'speaker_status':'mixed'},{'end_sample':3000},{'input_through_sample':65000},{'origin_sample':38},{'end_sample':True},{'input_through_sample':32000}]:
   session,a,events,_=self.make();a.observe(self.event(**patch));self.assertFalse(events,patch)
 def test_pause_stop_close_and_tracking_failure_suppress_cues(self):
  for key in ['paused','stopping','closed']:
   session,a,events,_=self.make();setattr(session,key,True);a.observe(self.event());self.assertFalse(events,key)
  session,a,events,_=self.make();a.observe({'type':'speaker.tracking_error'});a.observe(self.event());self.assertEqual([e['type'] for e in events],['speaker.tracking_error'])
 def test_gap_overlap_and_pre_gap_late_region_are_not_published(self):
  for gap in [(100,200),(33000,40000)]:
   session,a,events,_=self.make();a.gaps['system'].append(gap);a.observe(self.event());self.assertFalse(events)
 def test_service_region_and_activity_carry_absolute_origin_and_input_clock(self):
  service=SpeakerTrackingService.__new__(SpeakerTrackingService);service._events=[];service.registry=SimpleNamespace(scope='meeting');service.preview_native=None
  stream=SimpleNamespace(origin_sample=37,input_samples=40000,identity='slow:1')
  service._event('speaker.region','system',stream,{'start':0.,'end':2.,'speaker_id':4});e=service._events[0]
  self.assertEqual((e['origin_sample'],e['start_sample'],e['end_sample'],e['input_through_sample']),(37,37,32037,40037))
  service._event('speaker.activity','system',stream,{'active':False});self.assertEqual(service._events[1]['origin_sample'],37)
