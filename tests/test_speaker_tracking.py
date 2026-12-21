import copy
import numpy as np
from unittest import TestCase
from server.speakers.speaker_tracking import SpeakerTracker, WindowExpired, _History
from server.speakers.tracking_registry import TrackingRegistry

class Detector:
    def classify(self, raw):
        return True, True
class QualityRuntime:
    def run(self, names, payload):
        out = np.zeros((1,589,7),np.float32)
        out[:,:,1] = 1
        return [out]
class Encoder:
    quality = type('Quality',(),{'session':QualityRuntime()})()
    def encode(self, raw, check_turns=False):
        x = np.frombuffer(raw,dtype='<i2')
        return {'status':'ok','embedding':np.array([1.,0.]) if x.mean()>=0 else np.array([0.,1.]),
                'duration':len(x)/16000,'speech_s':max(0.,len(x)/16000-.05)}

def tracker(**kw):
    return SpeakerTracker('system','current',Encoder(),Detector(),**kw)

def analysis(index=0,duration=3.):
    return {'status':'ok','embedding':np.eye(10)[index], 'duration':duration,
            'speech_s':duration-.05,'context_quality':{'status':'ok','speech_s':duration-.05}}

class SpeakerTrackingTests(TestCase):
    def test_wrapped_activity_history_keeps_absolute_column_access(self):
        h = _History(3,8)
        h.append(np.eye(8,dtype=bool)[:4])
        assert h.floor == 1
        assert h[1:4,2].tolist() == [False,True,False]
        with self.assertRaises(WindowExpired):
            h[0:2]

    def test_old_stream_cannot_change_new_stream_or_allocate_number(self):
        t = tracker()
        t.append_audio(b'\0'*32000,0)
        active = np.ones((72,8),bool)
        with self.assertRaisesRegex(ValueError,'Stale'):
            t.consume('retired',0,active,active,16000)
        assert len(t.mask)==0 and t.registry.next_number==1

    def test_unavailable_or_invalid_activity_is_rejected_before_mutation(self):
        t = tracker()
        t.append_audio(b'\0'*32000,0)
        active = np.zeros((72,8),bool)
        with self.assertRaisesRegex(ValueError,'unavailable'):
            t.consume('current',0,active,active,100)
        strong = active.copy();strong[0,0] = True
        with self.assertRaisesRegex(ValueError,'Invalid'):
            t.consume('current',0,active,strong,16000)
        assert len(t.mask)==0 and t.registry.next_number==1

    def test_lagging_observation_is_not_silently_padded_with_missing_audio(self):
        t = tracker()
        for n in range(15):t.append_audio(b'\0'*32000,n*16000)
        assert t.retained_audio_samples == 12*16000
        active = np.zeros((72,8),bool)
        with self.assertRaises(WindowExpired):t.consume('current',0,active,active,16000)
        assert len(t.mask)==0 and not t.registry.voices

    def test_two_inputs_local_slot_zero_reserve_different_global_numbers(self):
        r = TrackingRegistry()
        mic,system = ('mic','one',0),('system','two',0)
        assert r.probe_identify(analysis(0,1.8),mic,False,True)['speaker_id']==1
        assert r.probe_identify(analysis(1,1.8),system,False,True)['speaker_id']==2
        r.release_reservations('mic','one')
        assert system in r.reserved and mic not in r.reserved
        assert r.probe_identify(analysis(1),system,True,False)['speaker_id']==2
        assert r.next_number==3

    def test_native_slot_reuse_keeps_the_distinct_pending_identity(self):
        r = TrackingRegistry()
        assert r.probe_identify(analysis(0),('mic','a',0),True,True)['speaker_id']==1
        assert r.probe_identify(analysis(1,1.8),('system','b',0),False,True)['speaker_id']==2
        assert r.probe_identify(analysis(0),('system','b',0),True,False)['speaker_id']==1
        assert not r.reserved
        assert r.probe_identify(analysis(1),('system','b',0),True,False)['speaker_id']==2
        assert r.next_number==3

    def test_global_gallery_accepts_more_people_than_native_slots(self):
        r = TrackingRegistry()
        for n in range(9):assert r.probe_identify(analysis(n),('system','stream',n%8),True,True)['speaker_id']==n+1
        assert len(r.voices)==9 and r.next_number==10
        assert r.identify(analysis(0),allow_new=False)['speaker_id']==1

    def test_closed_regions_stay_fixed_and_active_versions_increase(self):
        regions,events = [],[]
        t = tracker(on_region=regions.append,on_activity=events.append)
        for k in range(7):t.append_audio((np.ones(16000,dtype='<i2')*(100 if k<4 else -100)).tobytes(),k*16000,final=k==6)
        frame=0
        for slot,frames in [(0,200),(0,100),(None,50),(1,200),(1,150)]:
            a=np.zeros((frames,8),bool)
            if slot is not None:a[:,slot]=True
            t.consume('current',frame,a,a,7*16000);frame+=frames
            if frame==350:closed=copy.deepcopy(regions)
        t.finish();t.finish()
        assert regions[:len(closed)]==closed
        assert len(regions)==2 and [r['speaker_id'] for r in regions]==[1,2]
        assert [e['version'] for e in events]==list(range(1,len(events)+1))
        with self.assertRaises(ValueError):t.append_audio(b'\0\0',7*16000)

    def test_confirmed_and_reserved_profiles_share_the_capacity_limit(self):
        from server.speakers.speakers import Voice
        r=TrackingRegistry()
        r.voices=[Voice(n,[np.array([1.,0.])]) for n in range(1,1024)]
        r.next_number=1024
        def item(v,d):return {'status':'ok','embedding':np.array(v),'duration':d,'speech_s':d-.05,'context_quality':{'status':'ok','speech_s':d-.05}}
        key=('mic','stream',0)
        assert r.probe_identify(item([0.,1.],1.8),key,False,True)['speaker_id']==1024
        result=r.probe_identify(item([-1.,0.],3.),('system','other',0),True,True)
        assert result['speaker_id'] is None and result['speaker_status']=='capacity'
        assert r.probe_identify(item([0.,1.],3.),key,True,False)['speaker_id']==1024
        assert len(r.voices)==1024 and not r.reserved

    def test_user_merge_and_undo_change_slot_ambiguity_without_rewriting_regions(self):
        r=TrackingRegistry(merges={'3':1})
        t=tracker(registry=r)
        t.bindings[0]={'speaker_id':3,'observed_s':0.}
        t.slot_members[0]={1,3}
        t.append_audio(b'\0'*32000,0)
        active=np.zeros((50,8),bool);active[:,0]=True
        assert t.consume('current',0,active,active,16000)['speaker_id']==3
        r.merges.clear()
        assert t.consume('current',50,active,active,16000)['speaker_id'] is None

    def test_final_feature_failure_releases_audio_and_closes_stream(self):
        t=tracker()
        for k in range(4):t.append_audio((np.ones(16000,dtype='<i2')*100).tobytes(),k*16000)
        a=np.zeros((200,8),bool);a[:,0]=True
        t.consume('current',0,a,a,4*16000)
        a=np.zeros((100,8),bool);a[:,0]=True
        t.consume('current',200,a,a,4*16000)
        def broken(*args,**kwargs):raise RuntimeError('feature failed')
        t.E.encode=broken
        with self.assertRaisesRegex(RuntimeError,'feature failed'):t.finish()
        assert t.closed and t.retained_audio_samples==0 and not t._neural_pending
        assert t.current is None and t.switch_candidate is None
        assert all(not len(h.data) for h in [t.mask,t.strong,t.neural])
        with self.assertRaises(ValueError):t.append_audio(b'\0\0',4*16000)
