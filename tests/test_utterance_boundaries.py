import unittest
from server.pipeline.session import Session
from tests.test_server import FakeModels,packet,until

class Gate:
    def __init__(self, speech_blocks):self.remaining=speech_blocks
    def classify(self,raw):
        speech=self.remaining>0;self.remaining-=1
        return speech,speech
    def reset(self):pass

class BackgroundEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_speech_ends_despite_continuous_loud_background(self):
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Gate(10)
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            for n in range(30):session.audio(packet(n,n*1600,1600,source='system'))
            ended=[e for e in events if e['type']=='caption.ended']
            self.assertTrue(ended,'Loud non-speech masks the end of a verified utterance')
            self.assertLessEqual(ended[0]['end_sample'],int(1.8*16000))
        finally:await session.close()

    async def test_background_neural_dropout_does_not_split_loud_speech(self):
        class Stream:
            index=0
            def classify(self,raw):
                self.index+=1;positive=not 11<=self.index<=14
                return positive,positive
            def reset(self):pass
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Stream()
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            for n in range(24):session.audio(packet(n,n*1600,1600,source='system'))
            self.assertFalse(any(e['type']=='caption.ended'for e in events))
        finally:await session.close()

    async def test_stale_speech_confirmation_cannot_turn_a_new_noise_tail_into_you(self):
        class Stream:
            def classify(self,raw):return False,True
            def reset(self):pass
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Stream()
            async def recognize(self,job):return {'type':'result','text':'you'}
            async def embed_speaker(self,audio,check_turns=False):
                return {'status':'insufficient',**({'speech_s':0.,'full_input_checked':True}if check_turns and len(audio)>=25600 else {})}
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            for n in range(8):session.audio(packet(n,n*1600,1600,source='system',silence=n>=3))
            await session.stop()
            self.assertFalse(any(e.get('text')=='you'for e in events if e['type']=='caption.final'))
            self.assertTrue(any(e.get('status')=='no_speech'for e in events if e['type']=='caption.final'))
        finally:await session.close()

    async def test_unconfirmed_audio_keeps_context_instead_of_creating_short_noise_words(self):
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Gate(0)
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            for n in range(7):session.audio(packet(n,n*1600,1600,source='system',silence=n>=3))
            self.assertIsNotNone(session.sources['system'].caption)
            for n in range(7,11):session.audio(packet(n,n*1600,1600,source='system',silence=True))
            self.assertIsNone(session.sources['system'].caption)
        finally:await session.close()

    async def test_genuine_repeat_remains_two_distinct_utterances(self):
        class Backend(FakeModels):
            async def recognize(self,job):return {'type':'result','text':'you'}
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            for n in range(30):
                session.audio(packet(n,n*1600,1600,source='system',silence=not(n<5 or 15<=n<20)))
            await session.stop()
            finals=[e for e in events if e['type']=='caption.final' and e.get('text')]
            self.assertEqual([e['text']for e in finals],['you','you'])
            self.assertNotEqual(finals[0]['utterance_id'],finals[1]['utterance_id'])
        finally:await session.close()

class PhrasePauseTests(unittest.IsolatedAsyncioTestCase):
    async def test_keeps_300ms_pause_and_ends_by_400ms(self):
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Gate(10)
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            session.audio(packet(0,0,16000,source='system'))
            identity=session.sources['system'].caption.identity
            for n in range(3):session.audio(packet(n+1,16000+n*1600,1600,source='system',silence=True))
            self.assertIsNotNone(session.sources['system'].caption)
            self.assertEqual(session.sources['system'].caption.identity,identity)
            session.audio(packet(4,20800,1600,source='system',silence=True))
            self.assertIsNone(session.sources['system'].caption, '400ms silence must close the caption')
            session.audio(packet(5,22400,1600,source='system'))
            self.assertNotEqual(session.sources['system'].caption.identity,identity)
        finally:await session.close()

class ShortInputEvidenceTests(unittest.TestCase):
    def encoder(self,speech_s):
        import numpy as np
        from server.speakers.speakers import SpeakerEncoder
        class Quality:
            calls=[]
            def analyze(self,wave,check,*,allow_short=False):
                self.calls.append((len(wave),check))
                return {'status':'insufficient','speech_s':speech_s,'overlap_s':0.}
        encoder=SpeakerEncoder.__new__(SpeakerEncoder);encoder.quality=Quality();return encoder
    def test_short_trimmed_noise_gets_full_input_evidence(self):
        import numpy as np
        encoder=self.encoder(0.)
        raw=np.concatenate([np.full(3200,1000,dtype='<i2'),np.zeros(16000,dtype='<i2')]).tobytes()
        result=encoder.encode(raw,True)
        self.assertTrue(result.get('full_input_checked'), 'Early voice-duration exit bypassed non-speech verification')
        self.assertEqual(encoder.quality.calls,[(19200,True)])
    def test_actual_short_speech_is_not_certified_as_non_speech(self):
        import numpy as np
        encoder=self.encoder(.2)
        raw=np.concatenate([np.full(3200,1000,dtype='<i2'),np.zeros(16000,dtype='<i2')]).tobytes()
        result=encoder.encode(raw,True)
        self.assertEqual(result.get('speech_s'),.2)
        self.assertFalse(result.get('full_input_checked'))
    def test_untestable_short_input_and_partial_do_not_claim_zero_speech(self):
        encoder=self.encoder(0.)
        for raw,check in [(b'\0\0'*1600,True),(b'\0\0'*19200,False),(b'\0\0'*160000,True)]:
            self.assertFalse(encoder.encode(raw,check).get('full_input_checked'))
        self.assertEqual(encoder.quality.calls,[])

class ShortInputPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_keeps_a_spoken_you_but_rejects_a_noise_you_after_it(self):
        import numpy as np
        from server.speakers.speakers import SpeakerEncoder
        class Quality:
            def analyze(self,wave,check):
                speech=.3 if np.count_nonzero(wave) >= 4800 else 0.
                return {'status':'insufficient','speech_s':speech,'overlap_s':0.}
        encoder=SpeakerEncoder.__new__(SpeakerEncoder);encoder.quality=Quality()
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Gate(0)
            async def recognize(self,job):return {'type':'result','text':'you'}
            async def embed_speaker(self,audio,check_turns=False):return encoder.encode(audio,check_turns)
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            for n in range(36):
                audible=n<6 or 22<=n<24
                session.audio(packet(n,n*1600,1600,source='system',silence=not audible))
            await session.stop()
            finals=[e for e in events if e['type']=='caption.final']
            self.assertEqual([e['text']for e in finals if e.get('text')],['you'])
            self.assertTrue(any(e['status']=='no_speech'for e in finals))
        finally:await session.close()

class CtcEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_ctc_keeps_context_when_neural_detection_misses_loud_continuous_speech(self):
        class Backend(FakeModels):
            def create_speech_activity_stream(self):return Gate(10)
        events=[];session=Session(Backend(),['ko','bn'],{'mic':'ko','system':'bn'},events.append)
        try:
            for n in range(30):session.audio(packet(n,n*1600,1600,source='system'))
            self.assertFalse(any(e['type']=='caption.ended'for e in events))
            self.assertEqual(len(session.sources['system'].audio)//2,48000)
        finally:await session.close()
