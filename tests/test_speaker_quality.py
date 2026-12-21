import asyncio,json,threading,unittest
from pathlib import Path
import numpy as np
from server.speakers.speaker_quality import SpeechQuality,frame_summary,SHIFT,RATE
from server.speakers.speakers import SpeakerEncoder,SpeakerRegistry,unit,narrow_profile
from server.pipeline.session import Session,Caption
from tests.test_server import FakeModels,packet,until


def scores(classes):
    result=np.full((len(classes),7),-30.,dtype=np.float32)
    result[np.arange(len(classes)),classes]=0
    return result


class SegmentationTests(unittest.TestCase):
    def test_padding_does_not_become_recorded_speech(self):
        value=frame_summary(scores([0]*80+[1]*509),16000)
        self.assertEqual(value['speech_s'],0)
        with self.assertRaises(ValueError):frame_summary(np.zeros((10,8)),16000)
        with self.assertRaises(ValueError):frame_summary(np.full((10,7),np.nan),16000)

    def quality(self,classes):
        class Runtime:
            def __init__(self):self.calls=[]
            def run(self,outputs,values):
                self.calls.append(values['x'].shape)
                return [scores(classes[min(len(self.calls)-1,len(classes)-1)])[None,:,:]]
        quality=SpeechQuality.__new__(SpeechQuality);quality.session=Runtime();return quality

    def test_long_turn_is_bounded_and_padding_never_extends_speech_time(self):
        quality=self.quality([[1]*589])
        result=quality.analyze(np.ones(20*RATE,dtype=np.float32),True)
        self.assertEqual(quality.session.calls,[(1,1,160000)]*3);self.assertLessEqual(result['speech_s'],3.)
        quality=self.quality([[1]*589]);result=quality.analyze(np.ones(int(3.2*RATE),dtype=np.float32),True)
        self.assertLessEqual(result['speech_s'],3.)

    def test_overlap_is_checked_in_each_window_not_diluted_by_a_cleaner_window(self):
        quality=self.quality([[4]*25+[1]*20+[0]*544,[1]*589,[1]*589])
        result=quality.analyze(np.ones(20*RATE,dtype=np.float32),True)
        self.assertEqual(result['status'],'mixed');self.assertGreater(result['overlap_s'],.35)
        self.assertEqual(self.quality([[0]*589]).analyze(np.ones(3*RATE,dtype=np.float32),True)['status'],'insufficient')
        with self.assertRaises(FileNotFoundError):SpeechQuality(Path('/this-model-is-not-installed.onnx'))

    def test_low_volume_features_do_not_modify_the_original_asr_pcm(self):
        class Quality:
            def analyze(self,wave,check):return {'status':'ok','regions':[(16000,32000)],'voiced_duration':1.,'speech_s':1.,'overlap_s':0.}
        class Encoder(SpeakerEncoder):
            def _embedding(self,wave):self.seen.append(wave.copy());return unit([1,0])
        encoder=Encoder.__new__(Encoder);encoder.quality=Quality();encoder.lock=threading.Lock();encoder.seen=[]
        original=np.full(48000,10,dtype='<i2').tobytes();before=bytes(original);value=encoder.encode(original,True)
        self.assertEqual(original,before);self.assertEqual(value['duration'],3.);self.assertEqual(len(encoder.seen),2);self.assertEqual(len(encoder.seen[0]),48000);self.assertGreater(float(abs(encoder.seen[0]).max()),10/32768)
        encoder.seen=[];encoder.quality.analyze=lambda *args:{'status':'mixed'}
        self.assertEqual(encoder.encode(original,True)['status'],'mixed');self.assertEqual(encoder.seen,[])


    def test_quiet_edges_are_examined_before_issuing_full_input_non_speech_evidence(self):
        class Quality:
            def __init__(self):self.lengths=[]
            def analyze(self,wave,check):
                self.lengths.append(len(wave))
                return {'status':'insufficient','speech_s':0. if len(self.lengths)==1 else .2,'overlap_s':0.}
        encoder=SpeakerEncoder.__new__(SpeakerEncoder);encoder.quality=Quality()
        pcm=np.concatenate([np.zeros(16000,dtype='<i2'),np.full(48000,2000,dtype='<i2'),np.zeros(16000,dtype='<i2')]).tobytes()
        result=encoder.encode(pcm,True)
        self.assertEqual(encoder.quality.lengths,[48000,80000]);self.assertFalse(result['full_input_checked'])


class RecordedNoiseEvidenceTests(unittest.TestCase):
    def test_amplified_full_input_does_not_invent_speech_against_both_recorded_and_trimmed_audio(self):
        class Quality:
            def __init__(self):self.calls=[]
            def analyze(self,wave,check):
                self.calls.append(wave.copy())
                # Trimmed boosted decay and original complete PCM are non-speech;
                # only the amplified full input produces the spurious voice.
                return {'status':'insufficient','speech_s':.3 if len(wave)==16000 and wave.max()>.01 else 0.,'overlap_s':0.}
        encoder=SpeakerEncoder.__new__(SpeakerEncoder);encoder.quality=Quality()
        raw=np.concatenate([np.zeros(1600,dtype='<i2'),np.full(14400,100,dtype='<i2')]).tobytes()
        result=encoder.encode(raw,True)
        self.assertTrue(result['full_input_checked'])
        self.assertEqual([len(x)for x in encoder.quality.calls],[14400,16000,16000])
        self.assertAlmostEqual(float(encoder.quality.calls[-1].max()),100/32768)

    def test_recorded_positive_speech_keeps_the_short_reply(self):
        class Quality:
            calls=0
            def analyze(self,wave,check):
                self.calls+=1
                return {'status':'insufficient','speech_s':0. if self.calls==1 else .3,'overlap_s':0.}
        encoder=SpeakerEncoder.__new__(SpeakerEncoder);encoder.quality=Quality()
        raw=np.concatenate([np.zeros(1600,dtype='<i2'),np.full(14400,100,dtype='<i2')]).tobytes()
        self.assertFalse(encoder.encode(raw,True)['full_input_checked'])


class ChannelRegistryTests(unittest.TestCase):
    def analysis(self,raw,channel,narrow=False,duration=3):
        return {'status':'ok','embedding':unit(raw),'channel_embedding':unit(channel),'narrowband':narrow,'duration':duration}
    def test_phone_view_matches_the_original_voice_instead_of_a_wrong_raw_neighbor(self):
        registry=SpeakerRegistry()
        self.assertEqual(registry.identify(self.analysis([1,0],[0,1]))['speaker_id'],1)
        self.assertEqual(registry.identify(self.analysis([0,1],[1,0]))['speaker_id'],2)
        self.assertEqual(registry.identify(self.analysis([0,1],[0,1],True))['speaker_id'],1)
        self.assertEqual(registry.next_number,3)
    def test_first_phone_reference_can_upgrade_to_fullband_without_poisoning_raw_samples(self):
        registry=SpeakerRegistry();registry.identify(self.analysis([0,1],[1,0],True),True)
        self.assertFalse(registry.voices[0].fullband)
        self.assertEqual(registry.identify(self.analysis([1,0],[1,0]),True)['speaker_id'],1)
        self.assertTrue(registry.voices[0].fullband);self.assertEqual(len(registry.voices[0].samples),1);self.assertEqual(registry.voices[0].samples[0].tolist(),[1.,0.])
        for _ in range(100):registry.identify(self.analysis([1,0],[1,0]),True)
        self.assertLessEqual(len(registry.voices[0].samples),6);self.assertLessEqual(len(registry.voices[0].channel_samples),6)
    def test_short_phone_match_requires_stronger_evidence_and_never_creates_a_new_person(self):
        registry=SpeakerRegistry();registry.identify(self.analysis([1,0],[1,0]))
        weak=[.7,np.sqrt(1-.7**2)]
        self.assertIsNone(registry.identify(self.analysis(weak,weak,True,1.2))['speaker_id'])
        self.assertEqual(registry.identify(self.analysis(weak,weak,False,1.2))['speaker_id'],1)
        self.assertEqual(registry.identify(self.analysis([1,0],[1,0],True,1.2))['speaker_id'],1)
        self.assertEqual(registry.next_number,2)

    def test_weak_inferred_channel_match_cannot_override_a_novel_original_voice(self):
        registry=SpeakerRegistry();registry.identify(self.analysis([1,0],[1,0]),True)
        weak=[.67,np.sqrt(1-.67**2)]
        query=self.analysis([0,1],weak,True)
        before=registry.revision
        self.assertEqual(registry.identify(query,True),{'speaker_id':None,'speaker_status':'uncertain'})
        self.assertEqual(registry.revision,before);self.assertEqual(registry.next_number,2)
        self.assertEqual(len(registry.voices[0].samples),1)
        # A genuine channel conversion can change the original feature space.
        self.assertEqual(registry.identify({**query,'narrowband_resampled':True})['speaker_id'],1)
        # Strong channel evidence and agreeing original features still match.
        self.assertEqual(registry.identify(self.analysis([0,1],[.9,.436],True))['speaker_id'],1)
        self.assertEqual(registry.identify(self.analysis([.5,.866],weak,True))['speaker_id'],1)

    def test_low_upper_band_energy_is_distinct_from_exact_linear_resampling(self):
        rng=np.random.default_rng(20261016)
        original=rng.normal(0,.03,24000).astype(np.float32)
        converted=np.empty(len(original)*2-1,dtype=np.float32)
        converted[::2]=original;converted[1::2]=(original[:-1]+original[1:])/2
        self.assertEqual(narrow_profile(converted),(True,True))
        # Low-pass speech-like energy alone does not prove interpolation.
        t=np.arange(48000,dtype=np.float32)/16000
        wave=(.05*np.sin(2*np.pi*220*t)+.02*np.sin(2*np.pi*1600*t)).astype(np.float32)
        self.assertEqual(narrow_profile(wave),(True,False))


class LiveQualityTests(unittest.IsolatedAsyncioTestCase):
    async def test_overlapping_probe_withdraws_old_number_and_leaves_no_stale_change_candidate(self):
        class Backend(FakeModels):
            async def embed_speaker(self,audio,check_turns=False):return {'status':'mixed'}
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            session.audio(packet(0,0,16000));session.audio(packet(1,16000,16000));source=session.sources['mic'];caption=source.caption
            caption.speaker_id=1;caption.speaker_status='matched';caption.voice_reference=unit([1,0]);source.voice_candidate=(0,unit([0,1]))
            session.voice_pending['mic']=(caption,b'\x01\0'*25600,0);session.voice_changed.set()
            await until(lambda:any(e['type']=='speaker.updated' and e['speaker_status']=='mixed' for e in events))
            self.assertIsNone(caption.speaker_id);self.assertIsNone(source.voice_candidate)
            await session.stop()
            text=json.dumps(events);self.assertNotIn('embedding',text);self.assertNotIn('channel_samples',text)
            self.assertTrue(any(e['type']=='caption.final' and e['status']=='ok' for e in events))
        finally:await session.close()

    async def test_slow_old_asr_cannot_restore_a_number_after_a_newer_mixed_probe(self):
        class Backend(FakeModels):
            def __init__(self):super().__init__();self.entered=asyncio.Event();self.release=asyncio.Event()
            async def recognize(self,job):self.entered.set();await self.release.wait();return {'type':'result','text':'older ASR text still arrives'}
            async def embed_speaker(self,audio,check_turns=False):
                if len(audio)==51200:return {'status':'mixed'}
                return {'status':'ok','embedding':unit([1,0]),'duration':len(audio)/32000}
        events=[];backend=Backend();session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            caption=Caption('mic','ko','en',0,end=32000);session.captions[caption.identity]=caption
            source=session.sources['mic'];source.caption=caption;source.audio=bytearray(b'\x01\0'*48000)
            session.schedule_asr(caption,bytes(source.audio[:64000]),False)
            await backend.entered.wait()
            caption.end=48000;session.voice_pending['mic']=(caption,b'\x01\0'*25600,22400);session.voice_changed.set()
            await until(lambda:any(e['type']=='speaker.updated' and e['speaker_status']=='mixed' for e in events))
            backend.release.set();await until(lambda:caption.text=='older ASR text still arrives')
            self.assertEqual(caption.speaker_status,'mixed');self.assertIsNone(caption.speaker_id);self.assertEqual(caption.speaker_observed_end,48000);self.assertEqual(session.speakers.voices,[])
        finally:backend.release.set();await session.close()

    async def test_only_fully_examined_zero_speech_can_remove_a_noise_hallucination(self):
        class Backend(FakeModels):
            async def embed_speaker(self,audio,check_turns=False):return {'status':'insufficient','speech_s':0.,'overlap_s':0.,'full_input_checked':check_turns and len(audio)<=9*32000}
        for seconds,previous_speech,expected_empty in [(2,False,True),(10,False,False),(2,True,False)]:
            events=[];backend=Backend();session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
            try:
                for seq in range(seconds):session.audio(packet(seq,seq*16000,16000))
                if previous_speech:session.sources['mic'].caption.speech_observed=True
                session.flush();await until(lambda:any(e['type']=='caption.final' for e in events))
                final=next(e for e in events if e['type']=='caption.final')
                self.assertEqual(final['text']=='',expected_empty)
                self.assertEqual(final['speaker_status'],'insufficient')
                if expected_empty:
                    self.assertEqual(final['status'],'no_speech');self.assertFalse(any(kind=='translation' for kind,job in backend.calls))
                else:self.assertEqual(final['status'],'ok')
            finally:await session.close()

    async def test_confirmed_non_speech_is_hidden_without_reassigning_archive_reference_ids(self):
        import tempfile
        from server.storage.meetings import MeetingLibrary
        from tests.test_meetings import event
        with tempfile.TemporaryDirectory() as folder:
            store=MeetingLibrary(Path(folder)/'archive.sqlite3');store.begin('m','session',['ko','en'])
            store.event('m',event('source.final',utterance='noise',text=''))
            store.event('m',event('caption.final',utterance='noise',translation='',status='no_speech',speaker_status='insufficient'))
            store.event('m',event('source.final',utterance='speech',text='Actual words',speaker_id=1))
            store.event('m',event('caption.final',utterance='speech',translation='실제 발언',status='ok',speaker_id=1))
            evidence='C'+str(store.db.execute("SELECT row_id FROM captions WHERE utterance_id='speech'").fetchone()[0]).zfill(6)
            store.finish('m',True);detail=store.get('m')
            self.assertEqual(detail['caption_count'],1);self.assertEqual(len(detail['captions']),1);self.assertEqual(detail['captions'][0]['id'],evidence);self.assertEqual(store.db.execute('SELECT COUNT(*) FROM captions').fetchone()[0],2)
            exported=json.loads(store.export_meeting('m','json',dict(notes=True,transcript=True,memo=False,screens=False))['content']);self.assertEqual([c['id'] for c in exported['captions']],[evidence])
            store.close()

class SubsecondEvidenceTests(unittest.TestCase):
 def test_short_real_speech_is_examined_instead_of_becoming_silence_by_length(self):
  q=SegmentationTests().quality([[1]*589]);r=q.analyze(np.ones(9600,dtype=np.float32),True,allow_short=True)
  self.assertEqual(len(q.session.calls),1);self.assertGreater(r['speech_s'],.4)
  q=SegmentationTests().quality([[0]*589]);r=q.analyze(np.ones(9600,dtype=np.float32),True,allow_short=True)
  self.assertEqual(len(q.session.calls),1);self.assertEqual(r['speech_s'],0)
