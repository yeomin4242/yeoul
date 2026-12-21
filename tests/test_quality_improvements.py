import asyncio
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from server.asr.asr_recognition import recognize
from server.pipeline.caption_state import AudioSpan, RecognitionState
from server.intelligence.meeting_context import translation_messages
from server.speakers.native_session_speakers import attribution
from server.speakers.speakers import SpeakerRegistry, unit


class TranslationRegisterPromptTests(unittest.TestCase):
    def test_en_to_ko_prompt_requests_consistent_polite_spoken_register(self):
        msgs = translation_messages('There are clues around the room.', 'English', 'Korean', source='en', target='ko')
        self.assertIn('해요체', msgs[0]['content'])
        self.assertIn('avoid written plain diary endings', msgs[0]['content'])
        self.assertEqual(msgs[1]['content'], 'There are clues around the room.')

    def test_ko_to_en_prompt_requests_natural_spoken_english(self):
        msgs = translation_messages('약간 다른 프로그램 나온 것 같은데.', 'Korean', 'English', source='ko', target='en')
        self.assertIn('natural, idiomatic spoken English', msgs[0]['content'])
        self.assertEqual(msgs[1]['content'], '약간 다른 프로그램 나온 것 같은데.')


class ShortUtteranceSpeakerTests(unittest.TestCase):
    def test_short_match_only_returns_provisional_without_updating_or_enrolling(self):
        registry = SpeakerRegistry()
        v1 = unit([1.0, 0.0, 0.0])
        v2 = unit([0.0, 1.0, 0.0])
        self.assertEqual(registry.identify({'status': 'ok', 'embedding': v1, 'duration': 3.0})['speaker_id'], 1)
        self.assertEqual(registry.identify({'status': 'ok', 'embedding': v2, 'duration': 3.0})['speaker_id'], 2)
        rev_before = registry.revision

        # High similarity short match -> provisional, no revision bump
        res = registry.identify({'status': 'ok', 'embedding': unit([0.96, 0.05, 0.0]), 'duration': 0.6, 'short_match_only': True}, update=True)
        self.assertEqual(res['speaker_id'], 1)
        self.assertEqual(res['speaker_status'], 'provisional')
        self.assertEqual(registry.revision, rev_before)

        # Borderline similarity (0.62 < 0.66 stricter threshold) -> uncertain, never enrolls
        borderline = registry.identify({'status': 'ok', 'embedding': unit([0.62, 0.0, 0.78]), 'duration': 0.6, 'short_match_only': True}, update=True)
        self.assertIsNone(borderline['speaker_id'])
        self.assertEqual(borderline['speaker_status'], 'uncertain')
        self.assertEqual(registry.next_number, 3)

    def test_short_clean_caption_accepts_200ms_provisional_region(self):
        region = {'start_sample': 1600, 'end_sample': 5200, 'speaker_id': 1, 'provisional': True}
        res = attribution(0, 14400, [region])
        self.assertEqual(res['speaker_id'], 1)
        self.assertEqual(res['speaker_status'], 'provisional')

    def test_brief_boundary_tail_bleed_does_not_discard_dominant_speaker(self):
        # 0.3s trailing bleed of S1 (15% of 2.0s observed) + 1.7s of S4 (85%) -> S4 matched
        r1 = {'start_sample': 0, 'end_sample': 4800, 'speaker_id': 1, 'provisional': False}
        r4 = {'start_sample': 16000, 'end_sample': 43200, 'speaker_id': 4, 'provisional': False}
        res = attribution(0, 43200, [r1, r4])
        self.assertEqual(res['speaker_id'], 4)
        self.assertEqual(res['speaker_status'], 'matched')
        # True 50/50 multi-speaker caption remains strictly mixed
        r_a = {'start_sample': 0, 'end_sample': 32000, 'speaker_id': 1, 'provisional': False}
        r_b = {'start_sample': 32000, 'end_sample': 64000, 'speaker_id': 2, 'provisional': False}
        self.assertEqual(attribution(0, 64000, [r_a, r_b])['speaker_status'], 'mixed')


class FallbackServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_identify_fallback_reserves_clean_short_new_speaker_and_rematches(self):
        from server.speakers.speaker_tracking_service import SpeakerTrackingService
        vec = unit([0.0, 0.0, 1.0])

        class FakeEncoder:
            def encode(self, pcm, check_turns=False, *, allow_short_match=False):
                return {'status': 'ok', 'embedding': vec, 'duration': 1.9, 'speech_s': 1.7, 'overlap_s': 0.0}

        class FakeNative:
            pass

        class FakeDet:
            pass

        svc = SpeakerTrackingService(FakeNative(), FakeEncoder(), FakeDet(), lambda ev: None)
        try:
            r1 = await svc.identify_fallback(b'\x01\x00' * 16000, allow_new=True)
            self.assertEqual(r1['speaker_id'], 1)
            self.assertEqual(r1['speaker_status'], 'reserved')
            self.assertEqual(len(svc.registry.pending_voices), 1)
            self.assertEqual(len(svc.registry.voices), 0)

            r2 = await svc.identify_fallback(b'\x01\x00' * 16000, allow_new=True)
            self.assertEqual(r2['speaker_id'], 1)
            self.assertEqual(r2['speaker_status'], 'reserved')
        finally:
            await svc.finish()


class OmniHybridRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_bn_partial_uses_ctc_and_final_refines_with_llm_lang_hint(self):
        calls = []

        class FakeOmniWorker:
            def call(self, payload, cancel):
                calls.append(dict(payload))
                if payload.get('partial') or payload.get('script_probe'):
                    return {'type': 'result', 'text': 'জার্মানির বেগ', 'omni_stage': 'ctc'}
                return {'type': 'result', 'text': 'জার্মানির বেক করা খাবার', 'omni_stage': 'llm'}

        pool = SimpleNamespace(
            policy={'ko': 'cohere_asr', 'en': 'cohere_asr', 'ru': 'cohere_asr', 'vi': 'cohere_asr', 'bn': 'omni', 'km': 'omni'},
            workers={'omni': FakeOmniWorker()},
        )
        audio = b'\x01\x00' * 16000
        cap = SimpleNamespace(source='mic', start=0, language='bn', language_confirmed=True, text='', speech_observed=True)

        # Live partial -> partial=True -> CTC stage
        partial_job = SimpleNamespace(
            final=False,
            audio=audio,
            caption=cap,
            language_candidates=('bn',),
            cancel=threading.Event(),
            request=SimpleNamespace(caption=cap, audio=audio, language_candidates=('bn',), span=AudioSpan('mic', 0, 16000), preview_probes_allowed=True, sentence_alignment=None),
        )
        p_res = await recognize(pool, partial_job)
        self.assertEqual(p_res['omni_stage'], 'ctc')
        self.assertTrue(calls[-1]['partial'])

        # Final -> partial=False + ben_Beng -> LLM stage
        final_job = SimpleNamespace(
            final=True,
            audio=audio,
            caption=cap,
            language_candidates=('bn',),
            cancel=threading.Event(),
            request=SimpleNamespace(caption=cap, audio=audio, language_candidates=('bn',), span=AudioSpan('mic', 0, 16000), preview_probes_allowed=True, sentence_alignment=None),
        )
        f_res = await recognize(pool, final_job)
        self.assertEqual(f_res['omni_stage'], 'llm')
        self.assertFalse(calls[-1]['partial'])
        self.assertEqual(calls[-1]['omni_lang'], 'ben_Beng')

    async def test_multilingual_final_bn_probes_with_ctc_then_refines_with_llm(self):
        calls = []

        class FakeOmniWorker:
            def call(self, payload, cancel):
                calls.append(dict(payload))
                if payload.get('script_probe'):
                    return {'type': 'result', 'text': 'বাংলা পরীক্ষা', 'omni_stage': 'ctc'}
                return {'type': 'result', 'text': 'বাংলা চূড়ান্ত পরীক্ষা', 'omni_stage': 'llm'}

        class FakePrimary:
            instance_id = 'p1'
            def call(self, payload, cancel):
                return {'type': 'result', 'text': 'english', 'language': 'en'}

        pool = SimpleNamespace(
            policy={'ko': 'cohere_asr', 'en': 'cohere_asr', 'ru': 'cohere_asr', 'vi': 'cohere_asr', 'bn': 'omni', 'km': 'omni'},
            workers={'omni': FakeOmniWorker(), 'cohere_asr': FakePrimary()},
        )
        audio = b'\x01\x00' * 32000
        cap = SimpleNamespace(source='mic', start=0, language='ko', language_confirmed=False, text='', speech_observed=True, script_probe_frames=0)
        job = SimpleNamespace(
            final=True,
            audio=audio,
            caption=cap,
            language_candidates=('ko', 'en', 'bn'),
            cancel=threading.Event(),
            request=SimpleNamespace(caption=cap, audio=audio, language_candidates=('ko', 'en', 'bn'), span=AudioSpan('mic', 0, 32000), preview_probes_allowed=True, sentence_alignment=None),
        )
        res = await recognize(pool, job)
        self.assertEqual(res['language'], 'bn')
        self.assertEqual(res['omni_stage'], 'llm')
        self.assertEqual(res['text'], 'বাংলা চূড়ান্ত পরীক্ষা')
        self.assertTrue(calls[0].get('script_probe'))
        self.assertFalse(calls[1].get('script_probe', False))
        self.assertEqual(calls[1].get('omni_lang'), 'ben_Beng')


if __name__ == '__main__':
    unittest.main()
