import base64
import threading
from types import SimpleNamespace
import unittest

import numpy as np

from server.translation.models import ModelPool
from server.asr.qwen_asr import transcribe
from server.pipeline.session import Caption, Job, RATE


class QwenDecodeTests(unittest.TestCase):
    def test_sentence_alignment_preserves_transcription_and_language_selection(self):
        class Model:
            def stream_transcribe(self, audio, **kwargs):
                yield SimpleNamespace(text='We have finished testing.',language='English',generation_tokens=5)
        class Aligner:
            def generate(self, audio, text, language):
                return [SimpleNamespace(text=word,start_time=i*.3,end_time=(i+1)*.3)
                        for i,word in enumerate(('We','have','finished','testing'))]
        result=transcribe(Model(),np.zeros(4*RATE),{'language':'en','align_sentences':True},lambda:None,Aligner())
        self.assertTrue(result['reliable'])
        self.assertEqual(result['text'],'We have finished testing.')
        self.assertEqual(result['sentence_alignment']['text'],result['text'])

    def test_alignment_failure_keeps_the_independent_transcript(self):
        class Model:
            def stream_transcribe(self, audio, **kwargs):
                yield SimpleNamespace(text='We have finished testing.',language='English',generation_tokens=5)
        class Aligner:
            def generate(self,*args):raise ValueError('Invalid alignment')
        result=transcribe(Model(),np.zeros(4*RATE),{'language':'en','align_sentences':True},lambda:None,Aligner())
        self.assertEqual(result['text'],'We have finished testing.')
        self.assertTrue(result['reliable'])
        self.assertEqual(result['sentence_alignment_error'],'ValueError')

    def test_auto_language_and_visible_text_are_returned_without_translating(self):
        options = []
        class Model:
            def stream_transcribe(self, audio, **kwargs):
                options.append(kwargs)
                for text in ('Hello', ' world.'):
                    yield SimpleNamespace(text=text, language='English', generation_tokens=2)
        result = transcribe(Model(), np.zeros(RATE),
            {'language':'ko', 'auto_language':True, 'languages':['ko','en']}, lambda:None)
        self.assertEqual((result['text'], result['language'], result['reliable']), ('Hello world.','en',True))
        self.assertIsNone(options[0]['language'])
        self.assertEqual(options[0]['max_tokens'],48)

    def test_cancellation_closes_token_generator_before_more_tokens(self):
        stopped = []
        cancel = threading.Event()
        class Cancelled(Exception):pass
        class Model:
            def stream_transcribe(self, audio, **kwargs):
                try:
                    cancel.set()
                    yield SimpleNamespace(text='late', language='English', generation_tokens=1)
                    raise AssertionError('must not advance after cancellation')
                finally:stopped.append(True)
        def check():
            if cancel.is_set():raise Cancelled()
        with self.assertRaises(Cancelled):
            transcribe(Model(), np.zeros(RATE), {'language':'en'}, check)
        self.assertEqual(stopped,[True])

    def test_unsupported_languages_are_rejected_before_inference(self):
        with self.assertRaises(ValueError):
            transcribe(None, np.zeros(RATE), {'language':'km'}, lambda:None)


class QwenRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_sentence_verifies_bounded_pcm_instead_of_waiting_for_a_growing_mixed_tail(self):
        from server.pipeline.caption_state import ASRRequest
        from tests.test_qwen_sentences import aligned, TEXT, UNITS
        from server.asr.qwen_sentences import snapshot
        calls=[];prefix=TEXT.split('. ')[0]+'.'
        def callback(name,payload,cancel):
            calls.append((name,payload));frames=len(base64.b64decode(payload['pcm16']))//2
            if frames<6*RATE:
                clocks=snapshot(prefix,[SimpleNamespace(text=w,start_time=a,end_time=b)for w,a,b in UNITS[:6]],frames)
                return {'type':'result','text':prefix,'language':'en','reliable':True,'sentence_alignment':clocks}
            return {'type':'result','text':'The mixed tail changed the entire hypothesis.','language':'ko','reliable':True}
        job=self.job(candidates=('ko','en'),final=False)
        job.audio=b'\1\0'*(6*RATE);job.end=job.caption.start+6*RATE
        job.caption.language_confirmed=True;job.caption.speech_observed=True
        job.caption.last_sentence_alignment=aligned();job.request=ASRRequest.capture(job)
        result=await self.pool(callback).recognize(job)
        self.assertEqual(result['type'],'sentence_probe')
        self.assertEqual(len(calls),1)
        self.assertLess(len(base64.b64decode(calls[0][1]['pcm16'])),len(job.audio))
        self.assertTrue(calls[0][1]['auto_language'])

    async def test_failed_sentence_probe_falls_back_to_full_pcm_and_is_not_retried_for_the_same_prefix(self):
        from server.pipeline.caption_state import ASRRequest
        from tests.test_qwen_sentences import aligned
        calls=[]
        def callback(name,payload,cancel):
            calls.append(payload)
            return {'type':'result','text':'A different hypothesis.','language':'en','reliable':True}
        job=self.job(candidates=('ko','en'),final=False);job.audio=b'\1\0'*(6*RATE);job.end=job.caption.start+6*RATE
        job.caption.language_confirmed=True;job.caption.speech_observed=True;job.caption.last_sentence_alignment=aligned()
        job.request=ASRRequest.capture(job)
        pool=self.pool(callback);result=await pool.recognize(job)
        self.assertEqual(result['type'],'result');self.assertEqual(len(calls),2)
        self.assertEqual(base64.b64decode(calls[-1]['pcm16']),job.audio)
        job.caption.sentence_probe_key=result['sentence_probe_key'];job.request=ASRRequest.capture(job)
        first_key=result['sentence_probe_key']
        calls.clear();result=await pool.recognize(job)
        self.assertEqual(len(calls),2)
        self.assertEqual(base64.b64decode(calls[-1]['pcm16']),job.audio)
        self.assertNotEqual(result['sentence_probe_key'],first_key)
        self.assertTrue(result['sentence_probe_key'].startswith(first_key))
        job.caption.sentence_probe_key=result['sentence_probe_key'];job.request=ASRRequest.capture(job)
        calls.clear();await pool.recognize(job)
        self.assertEqual(len(calls),1);self.assertEqual(base64.b64decode(calls[0]['pcm16']),job.audio)

    async def test_sentence_probe_cancellation_does_not_start_another_decode(self):
        from server.pipeline.caption_state import ASRRequest
        from tests.test_qwen_sentences import aligned
        calls=[]
        def callback(name,payload,cancel):
            calls.append(name);cancel.set();return {'type':'cancelled'}
        job=self.job(candidates=('ko','en'),final=False);job.audio=b'\1\0'*(6*RATE);job.end=job.caption.start+6*RATE
        job.caption.language_confirmed=True;job.caption.speech_observed=True;job.caption.last_sentence_alignment=aligned()
        job.request=ASRRequest.capture(job)
        result=await self.pool(callback).recognize(job)
        self.assertEqual(result['type'],'cancelled');self.assertEqual(calls,['qwen_asr'])

    async def test_confirmed_primary_ctc_probe_reads_only_the_latest_two_seconds(self):
        calls=[]
        def callback(name,payload,cancel):
            calls.append((name,payload));return {'type':'result','text':'original English speech','language':'en','reliable':True}
        job=self.job(candidates=('ko','en','km','bn'),final=False)
        job.audio=b'\1\0'*(4*RATE)+b'\2\0'*(2*RATE)
        job.caption.language_confirmed=True;job.caption.script_probe_frames=4*RATE
        await self.pool(callback).recognize(job)
        self.assertEqual(base64.b64decode(calls[0][1]['pcm16']),job.audio[-2*RATE*2:])
        self.assertEqual(base64.b64decode(calls[1][1]['pcm16']),job.audio)

    async def test_ctc_suffix_covers_all_new_audio_and_confirms_full_owner_before_routing(self):
        for full_is_bengali in (False,True):
            calls=[]
            def callback(name,payload,cancel):
                calls.append((name,payload))
                if name=='omni':
                    suffix=len([x for x,_ in calls if x=='omni'])==1
                    return {'type':'result','text':'জার্মানির অনেক খাবার'if suffix or full_is_bengali else 'original English speech'}
                return {'type':'result','text':'original English speech','language':'en','reliable':True}
            job=self.job(candidates=('ko','en','km','bn'),final=False)
            job.audio=b'\1\0'*(4*RATE)+b'\2\0'*(4*RATE)
            job.caption.language_confirmed=True;job.caption.script_probe_frames=4*RATE
            result=await self.pool(callback).recognize(job)
            self.assertEqual(base64.b64decode(calls[0][1]['pcm16']),job.audio[4*RATE*2:])
            self.assertEqual(base64.b64decode(calls[1][1]['pcm16']),job.audio)
            self.assertEqual(result['language'],'bn'if full_is_bengali else'en')
            self.assertEqual([name for name,_ in calls],['omni','omni']if full_is_bengali else['omni','omni','qwen_asr'])

    async def test_confirmed_short_multilingual_child_still_detects_its_own_language(self):
        calls=[]
        def callback(name,payload,cancel):
            calls.append((name,payload))
            return {'type':'result','text':'다음 언어의 실제 발화입니다','language':'ko','reliable':True}
        job=self.job(candidates=('ko','en','ru','vi'),final=False)
        job.audio=b'\1\0'*round(1.8*RATE);job.caption.language_confirmed=True
        result=await self.pool(callback).recognize(job)
        self.assertTrue(calls[0][1]['auto_language'])
        self.assertEqual(result['language'],'ko')

    async def test_ctc_primary_script_cannot_force_qwen_into_a_different_language(self):
        calls=[]
        def callback(name,payload,cancel):
            calls.append((name,payload))
            if name=='omni':return {'type':'result','text':'지금 이 부분은 한국어입니다'}
            automatic=payload['auto_language']
            return {'type':'result','text':'Original English speech.' if automatic else '번역된 한국어 문장입니다',
                    'language':'en' if automatic else payload['language'],'reliable':True}
        result=await self.pool(callback).recognize(self.job(candidates=('ko','en','ru','vi','km','bn')))
        self.assertEqual(result['language'],'en')
        self.assertTrue(calls[-1][1]['auto_language'])
        self.assertFalse(any(e.method=='omni_script' for e in result['language_evidence']))

    def test_mixed_primary_families_are_rejected_before_loading(self):
        policy={'ko':'qwen_asr','en':'whisper','ru':'qwen_asr','vi':'qwen_asr','km':'omni','bn':'omni'}
        with self.assertRaises(ValueError):ModelPool(asr_policy=policy)

    def job(self, language='en', candidates=('ko','en','ru','vi'), final=True):
        return Job(Caption('mic',language,'ko',100),1,final,
            audio=b'\1\0'*(RATE*4),language_candidates=candidates)

    def pool(self, callback):
        from tests.asr_helpers import qwen_pool
        class Worker:
            def __init__(self,name):self.name=name
            def call(self,payload,cancel):return callback(self.name,payload,cancel)
        pool=qwen_pool()
        pool.workers={name:Worker(name) for name in ('qwen_asr','omni')}
        return pool

    async def test_supported_auto_languages_need_one_qwen_pass_on_entire_original_audio(self):
        for language in ('ko','en','ru','vi'):
            calls=[]
            def callback(name,payload,cancel):
                calls.append((name,payload))
                return {'type':'result','text':'recognized speech','language':language,'reliable':True}
            pool=self.pool(callback);job=self.job()
            result=await pool.recognize(job)
            self.assertEqual(result['language'],language)
            self.assertEqual([name for name,_ in calls],['qwen_asr'])
            self.assertTrue(calls[0][1]['auto_language'])
            self.assertEqual(base64.b64decode(calls[0][1]['pcm16']),job.audio)
            self.assertEqual(job.caption.language,'en')

    async def test_khmer_and_bengali_script_use_ctc_without_qwen_or_whisper(self):
        for language,text in [('km','មនុស្សមួយចំនួនគិតថា'),('bn','জার্মানির অনেক খাবার')]:
            calls=[]
            def callback(name,payload,cancel):
                calls.append(name)
                return {'type':'result','text':text}
            pool=self.pool(callback);job=self.job(candidates=('ko','en','ru','vi','km','bn'))
            result=await pool.recognize(job)
            self.assertEqual((result['language'],result['text']),(language,text))
            self.assertEqual(calls,['omni'])

    async def test_ctc_cancellation_does_not_start_primary_asr(self):
        calls=[]
        def callback(name,payload,cancel):
            calls.append(name);cancel.set();return {'type':'cancelled'}
        result=await self.pool(callback).recognize(self.job(candidates=('en','km')))
        self.assertEqual(result['type'],'cancelled');self.assertEqual(calls,['omni'])

    async def test_unselected_auto_language_waits_or_retries_once_on_same_pcm(self):
        for final in (False,True):
            calls=[]
            def callback(name,payload,cancel):
                calls.append(payload)
                return {'type':'result','text':'hello','language':None if payload['auto_language'] else 'en','reliable':not payload['auto_language']}
            job=self.job(final=final)
            result=await self.pool(callback).recognize(job)
            self.assertEqual(result['type'],'result' if final else 'language_pending')
            self.assertEqual(len(calls),2 if final else 1)
            self.assertTrue(all(base64.b64decode(p['pcm16'])==job.audio for p in calls))
            if final:self.assertFalse(calls[-1]['auto_language'])

    async def test_single_language_skips_auto_detection_and_independent_ctc(self):
        calls=[]
        def callback(name,payload,cancel):
            calls.append((name,payload));return {'type':'result','text':'hello','language':'en','reliable':True}
        await self.pool(callback).recognize(self.job(candidates=('en',)))
        self.assertEqual([name for name,_ in calls],['qwen_asr'])
        self.assertFalse(calls[0][1]['auto_language'])

    async def test_confirmed_primary_language_rechecks_ctc_on_audio_cadence_and_every_final(self):
        for seconds,final,expected in [(4.4,False,['qwen_asr']),(6,False,['omni','qwen_asr']),(4.4,True,['omni','qwen_asr'])]:
            calls=[]
            def callback(name,payload,cancel):
                calls.append(name)
                return {'type':'result','text':'recognized English speech','language':'en','reliable':True}
            job=self.job(candidates=('ko','en','km','bn'),final=final)
            job.audio=b'\1\0'*round(seconds*RATE)
            job.caption.language_confirmed=True;job.caption.script_probe_frames=4*RATE
            result=await self.pool(callback).recognize(job)
            self.assertEqual(calls,expected)
            self.assertEqual(result['script_probe_frames'],round(seconds*RATE) if 'omni'in calls else 4*RATE)
            if 'omni'not in calls:
                self.assertTrue(all(e.method!='omni_script' for e in result['language_evidence']))
