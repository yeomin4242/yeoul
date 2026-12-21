import asyncio, base64, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
from server.speakers.speech_activity import SpeechActivityDetector, SpeechActivityStream
from server.pipeline.session import Session
from tests.test_server import FakeModels, packet, until


class Runtime:
    def __init__(self, values):self.values=iter(values);self.calls=[]
    def run(self, _, values):
        self.calls.append({k:v.copy() for k,v in values.items()})
        return np.array([[next(self.values, 0)]],np.float32),values['state']+1


class SpeechActivityTests(unittest.TestCase):
    def test_known_model_hash_required_before_runtime_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'model.onnx';path.write_bytes(b'unknown')
            with self.assertRaisesRegex(ValueError,'checksum'):SpeechActivityDetector(path)
        with self.assertRaises(FileNotFoundError):SpeechActivityDetector('/not-installed.onnx')

    def test_streams_share_runtime_but_never_share_context_state_or_pending_pcm(self):
        runtime=Runtime([.8,.8]);one,two=SpeechActivityStream(runtime),SpeechActivityStream(runtime)
        one.classify(np.full(512,100,dtype='<i2').tobytes())
        two.classify(np.full(512,200,dtype='<i2').tobytes())
        self.assertEqual(runtime.calls[0]['input'].shape,(1,576))
        np.testing.assert_array_equal(runtime.calls[1]['state'],np.zeros((2,1,128)))
        np.testing.assert_array_equal(runtime.calls[1]['input'][:,:64],np.zeros((1,64)))
        self.assertFalse(np.shares_memory(one.context,two.context))
        one.reset();self.assertTrue(two.active);self.assertFalse(one.active)

    def test_frame_carry_keeps_identical_pcm_model_inputs_across_packet_sizes(self):
        wave=np.arange(1600,dtype='<i2').tobytes();runtimes=[]
        for sizes in [[1600],[100,400,2,1098]]:
            runtime=Runtime([.8]*4);stream=SpeechActivityStream(runtime);offset=0
            for size in sizes:stream.classify(wave[offset*2:(offset+size)*2]);offset+=size
            self.assertEqual(len(stream.pending),64);runtimes.append(runtime)
        self.assertEqual(len(runtimes[0].calls),3)
        for a,b in zip(*[r.calls for r in runtimes]):
            np.testing.assert_array_equal(a['input'],b['input']);np.testing.assert_array_equal(a['state'],b['state'])

    def test_hysteresis_needs_a_stronger_onset_and_expires_after_observed_silence(self):
        stream=SpeechActivityStream(Runtime([.4,.8,.4]+[0]*19+[.4]));raw=np.full(512,100,dtype='<i2').tobytes()
        self.assertFalse(stream.classify(raw)[0]);self.assertTrue(stream.classify(raw)[0]);self.assertTrue(stream.classify(raw)[0])
        for _ in range(19):self.assertFalse(stream.classify(raw)[0])
        self.assertFalse(stream.active);self.assertFalse(stream.classify(raw)[0])

    def test_confirmation_requires_at_least_200ms_and_resets_on_a_gap(self):
        stream=SpeechActivityStream(Runtime([.9]*7));raw=np.full(512,3,dtype='<i2').tobytes();before=bytes(raw)
        for _ in range(6):self.assertFalse(stream.classify(raw)[1])
        self.assertTrue(stream.classify(raw)[1]);self.assertEqual(raw,before)
        stream.reset();self.assertEqual(stream.speech_frames,0);self.assertEqual(len(stream.pending),0)
        self.assertTrue((stream.context==0).all());self.assertTrue((stream.state==0).all())

    def test_bad_runtime_output_and_inference_failure_cannot_be_speech(self):
        for out,state in [(np.array([[np.nan]]),np.zeros((2,1,128))), (np.array([[1.2]]),np.zeros((2,1,128))), (np.ones(2),np.zeros((2,1,128))), (np.ones((1,1)),np.zeros((1,1,128)))]:
            class Bad:
                def run(self,*args):return out,state
            with self.assertRaises(ValueError):SpeechActivityStream(Bad()).classify(b'\1\0'*512)
        class Failed:
            def run(self,*args):raise Exception('runtime error')
        with self.assertRaises(RuntimeError):SpeechActivityStream(Failed()).classify(b'\1\0'*512)
        for raw in [b'',b'x',b'\0'*3202]:
            with self.assertRaises(ValueError):SpeechActivityStream(Runtime([])).classify(raw)


class SpeechActivitySessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_quiet_speech_reaches_asr_unchanged_with_isolated_input_streams(self):
        class Backend(FakeModels):
            def __init__(self):super().__init__();self.streams=[]
            def create_speech_activity_stream(self):
                gate=SpeechActivityStream(Runtime([.9]*100));self.streams.append(gate);return gate
        backend=Backend();session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},lambda _:None)
        raw=np.full(16000,3,dtype='<i2').tobytes()
        try:
            for source in ['mic','system']:
                session.audio({'source':source,'seq':0,'sample_start':0,'pcm16':base64.b64encode(raw).decode()})
            session.flush();await until(lambda:sum(kind=='asr' and job.final for kind,job in backend.calls)==2)
            finals=[job for kind,job in backend.calls if kind=='asr' and job.final]
            self.assertEqual([j.audio for j in finals],[raw,raw]);self.assertTrue(all(j.caption.speech_observed for j in finals))
            self.assertEqual(len(backend.streams),2);self.assertIsNot(backend.streams[0],backend.streams[1])
        finally:await session.close()

    async def test_detector_failure_falls_back_once_without_stopping_loud_input(self):
        class Bad:
            def classify(self,raw):raise RuntimeError('runtime')
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Bad()
        events=[];backend=Backend();session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            session.audio(packet(0,0,16000));session.flush();await until(lambda:any(e['type']=='caption.final' for e in events))
            self.assertEqual(sum(e['type']=='speech.activity_fallback' for e in events),1)
            self.assertTrue(any(kind=='asr' and job.final for kind,job in backend.calls))
        finally:await session.close()

    async def test_energy_gate_survives_a_neural_false_negative_and_pause_gap_clear_state(self):
        class Gate:
            def __init__(self):self.resets=0
            def classify(self,raw):return False,False
            def reset(self):self.resets+=1
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Gate()
        session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},lambda _:None)
        try:
            session.audio(packet(0,0,16000,source='system'));gate=session.sources['system'].speech_activity
            self.assertIsNotNone(session.sources['system'].caption)
            session.pause();self.assertEqual(gate.resets,1);session.resume()
            session.audio(packet(1,32000,16000,source='system'));self.assertEqual(gate.resets,2)
            self.assertIsNotNone(session.sources['system'].caption)
        finally:await session.close()

class SpeechActivityLoadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_model_falls_back_and_explicit_energy_skips_loading(self):
        from server.translation.models import ModelPool
        class Worker:
            ready={'warmup_s':0}
            class process:
                @staticmethod
                def poll():return None
        for mode in ['hybrid','energy']:
            pool=ModelPool(speech_activity=mode);pool.speaker_status='unavailable';pool.workers={'cohere_asr':Worker(),'qwen':Worker()}
            with patch('server.speakers.speech_activity.SpeechActivityDetector',side_effect=FileNotFoundError('missing')) as load:
                result=await pool.prepare(['en'])
            self.assertEqual(set(result),{'cohere_asr','qwen'});self.assertIsNone(pool.create_speech_activity_stream())
            self.assertEqual(pool.speech_status,'energy_fallback' if mode=='hybrid' else 'energy');self.assertEqual(load.call_count,int(mode=='hybrid'))

class SpeechEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_confirmed_speech_blocks_a_conflicting_whole_input_noise_rejection(self):
        for confirmed in [False,True]:
            class Gate:
                def classify(self,raw):return True,confirmed
                def reset(self):pass
            class Backend(FakeModels):
                def create_speech_activity_stream(self):return Gate()
                async def embed_speaker(self,audio,check_turns=False):
                    return {'status':'insufficient','speech_s':0.,'full_input_checked':True}
            events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
            try:
                session.audio({'source':'system','seq':0,'sample_start':0,'pcm16':base64.b64encode(b'\3\0'*16000).decode()});session.flush()
                await until(lambda:any(e['type']=='caption.final' for e in events))
                final=next(e for e in events if e['type']=='caption.final')
                self.assertEqual(bool(final['text']),confirmed)
                if not confirmed:self.assertEqual(final['status'],'no_speech')
            finally:await session.close()
