import base64
from types import SimpleNamespace
import unittest

import numpy as np

from server.asr.cohere_asr import detect_language, transcribe
from server.intelligence.meeting_context import make_context
from server.translation.models import ModelPool
from server.pipeline.session import Caption, Job, RATE
from server.translation.translation_dialogue import TermMemory


class CohereDecodeTests(unittest.TestCase):
    def test_detect_language_handles_ko_en_vi_mixed_and_rejects_kana(self):
        cands = ('ko', 'en', 'vi')
        self.assertEqual(detect_language('그 굴 향이랑 아주 살짝 들어오는데.', cands), 'ko')
        self.assertEqual(detect_language('The flavor from this is really rich.', cands), 'en')
        self.assertEqual(detect_language('Xin chào mọi người, hôm nay thế nào?', cands), 'vi')
        self.assertEqual(detect_language('Ah, 순무. But they have different texture and flavor than Korean 순무.', cands), 'en')
        self.assertEqual(detect_language('아침에 질레트 Labs 면도기로 면도했어요.', cands), 'ko')
        self.assertIsNone(detect_language('많이 다르だろう。', cands))

    def test_built_in_word_timestamps_produce_sentence_alignment(self):
        class Model:
            def generate(self, audio, **kwargs):
                return SimpleNamespace(
                    text='We have finished testing.',
                    generation_tokens=5,
                    segments=[{
                        'words': [
                            {'text': 'We', 'start': 0.1, 'end': 0.3},
                            {'text': 'have', 'start': 0.3, 'end': 0.6},
                            {'text': 'finished', 'start': 0.6, 'end': 1.1},
                            {'text': 'testing.', 'start': 1.1, 'end': 1.6},
                        ]
                    }],
                )
        res = transcribe(Model(), np.zeros(4 * RATE, dtype=np.float32),
                         {'language': 'en', 'auto_language': True, 'languages': ['ko', 'en'], 'align_sentences': True},
                         lambda: None)
        self.assertTrue(res['reliable'])
        self.assertEqual(res['language'], 'en')
        self.assertEqual(res['sentence_alignment']['text'], 'We have finished testing.')
        self.assertEqual(len(res['word_timings']), 4)

    def test_kana_drift_retries_with_forced_candidate_language(self):
        calls = []
        class Model:
            def generate(self, audio, **kwargs):
                calls.append(kwargs['language'])
                if kwargs['language'] == 'auto':
                    return SimpleNamespace(text='많이 다르だろう。', generation_tokens=4, segments=[])
                return SimpleNamespace(text='많이 다르더라고요.', generation_tokens=5, segments=[])
        res = transcribe(Model(), np.zeros(RATE, dtype=np.float32),
                         {'language': 'ko', 'auto_language': True, 'languages': ['ko', 'en']},
                         lambda: None)
        self.assertEqual(calls, ['auto', 'ko'])
        self.assertEqual(res['text'], '많이 다르더라고요.')
        self.assertEqual(res['language'], 'ko')
        self.assertTrue(res['reliable'])

    def test_left_context_frames_slices_only_owned_words_and_rebases_clocks(self):
        class Model:
            def generate(self, audio, **kwargs):
                return SimpleNamespace(
                    text='질레트 한 20년을 썼는데 질레트 수염 날 때부터 질레트 썼는데.',
                    generation_tokens=12,
                    segments=[{
                        'words': [
                            {'text': '질레트', 'start': 0.5, 'end': 0.9},
                            {'text': '한', 'start': 0.9, 'end': 1.1},
                            {'text': '20년을', 'start': 1.1, 'end': 1.5},
                            {'text': '썼는데', 'start': 1.5, 'end': 1.98},
                            {'text': '질레트', 'start': 2.02, 'end': 2.5},
                            {'text': '수염', 'start': 2.5, 'end': 2.8},
                            {'text': '썼는데.', 'start': 2.8, 'end': 3.3},
                        ]
                    }],
                )
        res = transcribe(Model(), np.zeros(4 * RATE, dtype=np.float32),
                         {'language': 'ko', 'auto_language': True, 'languages': ['ko', 'en'], 'left_context_frames': 2 * RATE},
                         lambda: None)
        self.assertEqual(res['text'], '질레트 수염 썼는데.')
        self.assertEqual(res['audio_prefix_frames'], 2 * RATE)
        self.assertAlmostEqual(res['word_timings'][0]['start_s'], 0.02, places=2)


class CohereRoutingAndContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_cohere_routing_rolling_context_recovers_owned_final_and_rejects_empty_drop(self):
        policy = {'ko': 'cohere_asr', 'en': 'cohere_asr', 'ru': 'qwen_asr', 'vi': 'cohere_asr', 'km': 'omni', 'bn': 'omni'}
        pool = ModelPool(asr_policy=policy)
        calls = []

        class Worker:
            def __init__(self, name, fn):
                self.name = name
                self.instance_id = f'inst-{name}'
                self.ready = {'warmup_s': 0.1}
                self.fn = fn
            def call(self, payload, cancel):
                calls.append((self.name, payload))
                return self.fn(payload)

        def cohere_fn(payload):
            if payload.get('left_context_frames'):
                return {
                    'type': 'result', 'text': '질레트 수염 날 때부터 질레트 썼는데.', 'language': 'ko', 'reliable': True,
                    'word_timings': [{'word': '질레트', 'start_s': 0.0, 'end_s': 0.5}],
                    'audio_prefix_frames': 2 * RATE,
                }
            return {
                'type': 'result', 'text': '질레트 수염 날 때부터 질레트 샀는데.', 'language': 'ko', 'reliable': True,
                'audio_prefix_frames': 2 * RATE,
            }

        pool.workers['cohere_asr'] = Worker('cohere_asr', cohere_fn)
        pool.workers['omni'] = Worker('omni', lambda p: {'type': 'result', 'text': 'hello'})
        pool.workers['qwen_asr'] = Worker('qwen_asr', lambda p: {'type': 'result', 'text': '', 'language': 'ru', 'reliable': False})

        cap = Caption('system', 'ko', 'en', 4 * RATE)
        cap.left_context = b'\1\0' * (2 * RATE)
        cap.left_context_language = 'ko'
        job = Job(cap, 1, final=True, audio=b'\1\0' * (2 * RATE), end=6 * RATE, language_candidates=('ko', 'en', 'ru', 'vi', 'km', 'bn'))
        res = await pool.recognize(job)
        self.assertEqual(res['text'], '질레트 수염 날 때부터 질레트 썼는데.')
        self.assertTrue(res.get('rolling_context_refined'))

        # Verify empty/dropped context decode is rejected cleanly
        def cohere_drop_fn(payload):
            if payload.get('left_context_frames'):
                return {'type': 'result', 'text': '', 'language': None, 'reliable': False, 'audio_prefix_frames': 2 * RATE}
            return {'type': 'result', 'text': '그럼 그냥 무면 무고.', 'language': 'ko', 'reliable': True, 'audio_prefix_frames': 2 * RATE}

        pool.workers['cohere_asr'] = Worker('cohere_asr', cohere_drop_fn)
        res2 = await pool.recognize(job)
        self.assertEqual(res2['text'], '그럼 그냥 무면 무고.')
        self.assertFalse(res2.get('rolling_context_refined', False))


class HomonymContextTests(unittest.TestCase):
    def test_recent_food_context_attaches_only_for_ambiguous_korean_homonyms(self):
        mem = TermMemory()
        mem.observe('system', 'en', 'Ah, oyster emulsion and egg yolk.', 70 * RATE)
        ctx = mem.context(make_context(), 'system', 'ko', 'en', 86 * RATE, '그 굴 향이랑 그게 살짝 들어오는데.')
        self.assertTrue(ctx['enabled'])
        self.assertIn('oyster emulsion', ctx['topic'])

        # Unrelated Korean utterance without homonym must NOT trigger context
        plain = mem.context(make_context(), 'system', 'ko', 'en', 86 * RATE, '면도기라고 다 똑같은 면도기 아니잖아요.')
        self.assertFalse(plain['enabled'])


class MultilingualTranscriptionOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_multilingual_transcription_only_loads_only_cohere_asr_without_llm(self):
        from unittest.mock import patch
        from server.translation.model_prewarm import ModelPrewarm
        from server.pipeline.session import Session

        loaded = []
        class FakeWorker:
            def __init__(self, name):
                loaded.append(name)
                self.name = name
                self.ready = {}
                self.process = self
            def poll(self): return None
            def close(self): pass
            def call(self, payload, cancel):
                return {'type': 'result', 'text': '안녕하세요', 'language': 'ko', 'reliable': True}

        pool = ModelPool(speech_activity='energy', speaker_tracking='legacy')
        pool.speaker_status = 'unavailable'
        with patch('server.translation.models.ModelWorker', FakeWorker):
            warm = ModelPrewarm(pool)
            warm.start(['ko', 'en'], transcription_only=True)
            await warm.task
            self.assertEqual(warm.status, 'ready')
            self.assertEqual(loaded, ['cohere_asr'])
            self.assertEqual(pool.required_models(['ko', 'en'], transcription_only=True), {'cohere_asr'})
            self.assertEqual(pool.required_models(['ko', 'en', 'vi'], transcription_only=True), {'cohere_asr'})

            events = []
            session = Session(pool, ['ko', 'en'], {'mic': 'ko', 'system': 'ko'}, events.append,
                              auto_language=True, transcription_only=True)
            self.addAsyncCleanup(session.close)
            cap = Caption('system', 'ko', 'en', 0, end=RATE)
            session.captions[cap.identity] = cap
            session.schedule_asr(cap, b'\1\0' * RATE, True)
            import asyncio
            for _ in range(100):
                if cap.locked:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(cap.locked)
            self.assertEqual(loaded, ['cohere_asr'])
            final = next(e for e in events if e['type'] == 'caption.final')
            self.assertTrue(final['transcription_only'])
            self.assertEqual(final['translation'], '')
            self.assertEqual(final['text'], '안녕하세요')
        await pool.close()

    async def test_confirmed_bn_km_passes_omni_lang_hint(self):
        pool = ModelPool(speech_activity='energy', speaker_tracking='legacy')
        seen = []
        class OmniWorker:
            name = 'omni'
            ready = {'warmup_s': 0.1, 'checkpoint': 'omniASR_LLM_1B_v2'}
            def call(self, payload, cancel):
                seen.append(payload)
                return {'type': 'result', 'text': 'ok'}
        pool.workers['omni'] = OmniWorker()
        for lang, expected in [('bn', 'ben_Beng'), ('km', 'khm_Khmr')]:
            cap = Caption('system', lang, 'ko', 0)
            job = Job(cap, 1, True, audio=b'\1\0' * RATE, language_candidates=(lang,))
            res = await pool.recognize(job)
            self.assertEqual(res['language'], lang)
            self.assertEqual(seen[-1]['omni_lang'], expected)
