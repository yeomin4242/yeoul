import unittest
import tempfile
from pathlib import Path
from server.storage.meetings import MeetingLibrary

from server.asr.language_policy import selection,destination
from server.translation.models import ModelPool
from server.pipeline.session import Caption, Job, Session, RATE
from tests.test_server import until


class LanguagePolicyTests(unittest.TestCase):
    def test_detected_languages_are_saved_and_cannot_be_overwritten_after_source_final(self):
        with tempfile.TemporaryDirectory() as directory:
            library=MeetingLibrary(Path(directory)/'meetings.sqlite3')
            try:
                library.begin('meeting','session',['ko','en','ru'])
                event={'session_id':'session','utterance_id':'caption','source':'system','language':'en','target_language':'ko','start_sample':0,'end_sample':RATE}
                library.event('meeting',{**event,'type':'caption.started'})
                library.event('meeting',{**event,'type':'source.final','language':'ko','target_language':'ru','text':'원문'})
                library.event('meeting',{**event,'type':'source.final','text':'late'})
                library.event('meeting',{**event,'type':'caption.final','translation':'translation','status':'ok'})
                saved=library.get('meeting')['captions'][0]
                self.assertEqual((saved['language'],saved['target_language'],saved['text']),('ko','ru','원문'))
            finally:library.close()

    def test_one_to_six_languages_and_primary_fallback(self):
        codes=['ko','en','ru','vi','km','bn']
        for count in range(1,7):
            chosen=codes[:count];primary,fallback=selection(chosen)
            for source in chosen:
                self.assertEqual(destination(source,chosen,primary,fallback),source if count==1 else fallback if source==primary else primary)
        self.assertEqual(selection(codes,'ru','bn'),('ru','bn'))
        for bad in [[],['ko','ko'],['xx'],'ko',[{}],list(range(7))]:
            with self.assertRaises(ValueError):selection(bad)
        with self.assertRaises(ValueError):selection(['ko','en'],'ru')
        with self.assertRaises(ValueError):selection(['ko','en'],'ko','ko')


class AutomaticRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_mode_does_not_require_or_trust_input_language_hints(self):
        pool,_=self.pool('ko');session=Session(pool,['ko'],{'mic':'en','system':'ru'},lambda e:None,auto_language=True)
        self.addAsyncCleanup(session.close)
        self.assertEqual({source.language for source in session.sources.values()},{'ko'})
        with self.assertRaises(ValueError):Session(pool,['ko'],{'mic':'en','system':'ru'},lambda e:None)

    def pool(self,language,reliable=True):
        calls=[]
        class Worker:
            def __init__(self,name):self.name=name
            def call(self,payload,cancel,callback=None):
                calls.append((self.name,payload))
                if cancel.is_set():return {'type':'cancelled'}
                if self.name in ('qwen_asr','cohere_asr'):
                    return {'type':'result','text':'recognized speech','language':language if payload.get('auto_language') else payload['language'],'reliable':reliable}
                if self.name=='omni' and language in ('km','bn','ru'):
                    return {'type':'result','text':'មនុស្សមួយចំនួនគិតថា' if language=='km' else 'জার্মানির অনেক খাবার' if language=='bn' else 'привет это тест'}
                if callback:callback({'text_delta':'translated'})
                return {'type':'result','text':'translated' if self.name=='qwen' else 'recognized speech'}
        pool=ModelPool();pool.workers={name:Worker(name) for name in ['cohere_asr','qwen_asr','omni','qwen']}
        return pool,calls

    async def test_all_six_detected_languages_route_to_their_asr(self):
        selected=['ko','en','ru','vi','km','bn']
        for language in selected:
            pool,calls=self.pool(language)
            result=await pool.recognize(Job(Caption('system','en','ko',0),1,True,audio=b'\0\0'*RATE,language_candidates=tuple(selected)))
            self.assertEqual(result['language'],language)
            route=pool.policy[language]
            asr=[payload for name,payload in calls if name==route and payload.get('op')!='detect_language']
            self.assertTrue(asr)
            self.assertFalse(any(name=='whisper' for name,_ in calls))

    async def test_uncertain_short_audio_waits_without_wrong_language_text(self):
        pool,calls=self.pool('ko',False)
        caption=Caption('system','en','ko',0)
        result=await pool.recognize(Job(caption,1,False,audio=b'\0\0'*9600,language_candidates=('ko','en')))
        self.assertEqual(result['type'],'language_pending');self.assertEqual(len(calls),1)
        result=await pool.recognize(Job(caption,2,False,audio=b'\0\0'*RATE*3,language_candidates=('ko','en')))
        self.assertEqual(result['type'],'language_pending');self.assertEqual(len(calls),2)
        self.assertTrue(all(name=='cohere_asr' and payload['auto_language'] for name,payload in calls))
        result=await pool.recognize(Job(caption,3,True,audio=b'\0\0'*RATE*3,language_candidates=('ko','en')))
        self.assertEqual(result['language'],'ko');self.assertEqual(calls[-1][1]['language'],'ko')

    async def test_single_language_skips_detection_and_translation(self):
        pool,calls=self.pool('ko');events=[]
        session=Session(pool,['ko'],{'mic':'ko','system':'ko'},events.append,auto_language=True)
        self.addAsyncCleanup(session.close)
        caption=Caption('system','ko','ko',0,end=RATE);session.captions[caption.identity]=caption
        session.schedule_asr(caption,b'\0\0'*RATE,True)
        await until(lambda:caption.locked)
        self.assertFalse(any(name=='qwen' or payload.get('op')=='detect_language' for name,payload in calls))
        final=next(e for e in events if e['type']=='caption.final')
        self.assertTrue(final['transcription_only']);self.assertEqual(final['translation'],'');self.assertEqual(final['status'],'ok')

    async def test_three_language_session_ignores_input_hint_for_translation_direction(self):
        for spoken,expected in [('ko','ru'),('en','ko'),('ru','ko')]:
            pool,calls=self.pool(spoken);events=[]
            session=Session(pool,['ko','en','ru'],{'mic':'ko','system':'en'},events.append,auto_language=True,translation_language='ko',fallback_language='ru')
            self.addAsyncCleanup(session.close)
            caption=Caption('system','en','ko',0,end=RATE);session.captions[caption.identity]=caption
            session.schedule_asr(caption,b'\0\0'*RATE,True)
            await until(lambda:caption.locked)
            final=next(e for e in events if e['type']=='caption.final')
            self.assertEqual(final['language'],spoken);self.assertEqual(final['target_language'],expected)

