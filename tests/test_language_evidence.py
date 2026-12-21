from tests.asr_helpers import legacy_pool
"""Automatic LID must not freeze an early Khmer → Vietnamese confusion."""
import threading
import unittest
from server.pipeline.session import Caption,Job,RATE,Session
from tests.test_server import until

KHMER='មនុស្សមួយចំនួនគិតថា គាត់និយាយត្រូវ'
BENGALI='জার্মানির অনেক বেক করা খাবারগুলিতে বাদাম পাওয়া যায়'
ALL=('ko','en','ru','vi','km','bn')

class LanguageEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def pool(self,language='vi',reliable=True,text=KHMER,cancel_verifier=False):
        calls=[]
        class Worker:
            def __init__(self,name):self.name=name
            def call(self,payload,cancel,*args):
                calls.append((self.name,payload))
                if cancel.is_set():return {'type':'cancelled'}
                if payload.get('op')=='detect_language':return dict(type='result',language=language,reliable=reliable)
                if self.name=='omni':
                    if cancel_verifier:cancel.set();return {'type':'cancelled'}
                    return dict(type='result',text=text)
                return dict(type='result',text='recognized speech')
        pool=legacy_pool();pool.policy.update(km='omni',bn='omni')
        pool.workers={n:Worker(n) for n in ['whisper','omni','qwen']};return pool,calls

    def job(self,seconds=1.8,final=False,languages=ALL):
        return Job(Caption('system','ko','en',0),1,final,audio=b'\0\0'*int(seconds*RATE),language_candidates=languages)

    async def test_confident_vietnamese_guess_is_corrected_by_khmer_script_without_second_decode(self):
        pool,calls=self.pool();r=await pool.recognize(self.job())
        self.assertEqual((r['language'],r['text']),('km',KHMER))
        self.assertEqual([n for n,_ in calls],['omni'])

    async def test_first_short_false_vietnamese_guess_does_not_lock_caption(self):
        pool,calls=self.pool(text='a');events=[]
        session=Session(pool,list(ALL),{'mic':'ko','system':'ko'},events.append,auto_language=True)
        self.addAsyncCleanup(session.close)
        caption=Caption('system','ko','en',0,end=RATE);session.captions[caption.identity]=caption
        session.schedule_asr(caption,b'\0\0'*RATE,False)
        await until(lambda:len(calls)>=2 and session.active_asr is None)
        self.assertFalse(caption.language_confirmed)
        self.assertFalse(any(e['type'] in ('source.partial','source.final') for e in events))
        # A longer snapshot now contains actual Khmer script evidence.
        pool.workers=self.pool(text=KHMER)[0].workers
        session.schedule_asr(caption,b'\0\0'*RATE*3,True)
        await until(lambda:caption.locked)
        self.assertEqual(caption.language,'km')
        self.assertEqual(next(e['language'] for e in events if e['type']=='caption.final'),'km')

    async def test_latin_ctc_output_is_not_proof_of_vietnamese_on_short_audio(self):
        for text in ['thank you','a','កក','កកកក abcdefghijklmnop']:
            pool,_=self.pool(text=text);r=await pool.recognize(self.job())
            self.assertEqual(r['type'],'language_pending',text)

    async def test_actual_vietnamese_keeps_whisper_after_sufficient_evidence(self):
        pool,calls=self.pool(text='Xin chào các bạn');r=await pool.recognize(self.job(seconds=3))
        self.assertEqual(r['language'],'vi');self.assertEqual(r['text'],'recognized speech')
        self.assertEqual([n for n,_ in calls],['omni','whisper','whisper'])

    async def test_short_final_vietnamese_is_not_dropped_and_is_not_forced_to_khmer(self):
        pool,_=self.pool(text='Xin chào');r=await pool.recognize(self.job(seconds=1,final=True))
        self.assertEqual(r['language'],'vi')

    async def test_unreliable_three_second_guess_waits_instead_of_becoming_confirmed(self):
        pool,_=self.pool(language='en',reliable=False,text='unknown');r=await pool.recognize(self.job(seconds=3))
        self.assertEqual(r['type'],'language_pending')

    async def test_uncertain_bengali_can_use_same_script_evidence(self):
        pool,calls=self.pool(language='en',reliable=False,text=BENGALI);r=await pool.recognize(self.job(seconds=3))
        self.assertEqual((r['language'],r['text']),('bn',BENGALI));self.assertEqual(len(calls),1)

    async def test_unselected_language_is_never_added_by_verification(self):
        pool,calls=self.pool(text=KHMER);r=await pool.recognize(self.job(languages=('en','vi')))
        self.assertEqual(r['language'],'vi');self.assertFalse(any(n=='omni' for n,_ in calls))
        pool,_=self.pool(language='en',reliable=False,text=BENGALI)
        self.assertEqual((await pool.recognize(self.job(final=True,languages=('en','vi','km'))))['language'],'en')

    async def test_cancelled_verification_does_not_publish_or_fall_back(self):
        pool,calls=self.pool(cancel_verifier=True);r=await pool.recognize(self.job())
        self.assertEqual(r['type'],'cancelled');self.assertEqual(len(calls),1)

    async def test_established_and_explicit_languages_keep_existing_route(self):
        for language in ALL:
            pool,calls=self.pool();job=self.job();job.caption.language=language;job.caption.language_confirmed=True
            r=await pool.recognize(job);self.assertEqual(r['language'],language)
            self.assertEqual(len(calls),1);self.assertEqual(calls[0][0],'omni' if language in ('km','bn') else 'whisper')

    async def test_final_reliable_other_languages_keep_existing_route_on_sufficient_audio(self):
        for language in ['ko','en','ru','bn']:
            pool,calls=self.pool(language=language);r=await pool.recognize(self.job(seconds=3,final=True))
            self.assertEqual(r['language'],language);self.assertEqual(len(calls),2)

    async def test_confident_russian_prefix_can_also_be_khmer(self):
        pool,_=self.pool(language='ru',text=KHMER)
        r=await pool.recognize(self.job())
        self.assertEqual((r['language'],r['text']),('km',KHMER))

    async def test_other_short_guesses_wait_when_script_evidence_is_missing(self):
        for language in ['en','ko','ru','bn']:
            pool,_=self.pool(language=language,text='thank you')
            self.assertEqual((await pool.recognize(self.job()))['type'],'language_pending')

    async def test_short_korean_and_russian_with_script_evidence_need_not_wait(self):
        for language,text in [('ko','회의를 시작하겠습니다'),('ru','Начинаем наше собрание')]:
            pool,calls=self.pool(language=language,text=text)
            r=await pool.recognize(self.job())
            self.assertEqual(r['language'],language)
            self.assertEqual([n for n,_ in calls],['omni','whisper'])
