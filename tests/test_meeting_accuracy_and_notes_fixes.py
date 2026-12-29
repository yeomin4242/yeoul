import asyncio
import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from server.asr.cohere_asr import transcribe as cohere_transcribe
from server.asr.qwen_sentences import candidates as sentence_candidates
from server.intelligence.summary_prompt import summary_messages
from server.pipeline.session import Caption, Job, RATE, Session
from server.storage.meetings import (
    LibraryError,
    MeetingLibrary,
    generate_notes,
    normalize_citations,
    validate_topic_notes,
)
from server.translation.models import ModelPool
from tests.test_meetings import event
from tests.test_server import FakeModels


class NotesNormalizationAndRetryTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize_citations_repairs_leading_zeros_and_grouped_brackets_safely(self):
        allowed = {'C000001', 'C000022', 'C000038'}
        raw = '```markdown\n# 회의 제목\n## 논의\n- 항목 A [C000001, C00022]\n- 항목 B [C00038][C0000001]\n```'
        normalized = normalize_citations(raw, allowed)
        self.assertNotIn('```', normalized)
        self.assertIn('[C000001][C000022]', normalized)
        self.assertIn('[C000038][C000001]', normalized)

        # Unpadded [C1] and unknown [C00099] must remain untouched so validation rejects them.
        self.assertEqual(normalize_citations('- 조작 [C1]', allowed), '- 조작 [C1]')
        self.assertEqual(normalize_citations('- 미존재 [C00099]', allowed), '- 미존재 [C00099]')

    def test_validate_topic_notes_accepts_korean_next_steps_placeholder_variant(self):
        text = '# 주간 논의\n## 주요 안건\n- 일정 조율 [C000001]\n## 다음 할 일\n- 확인된 다음 할 일 없음.'
        validate_topic_notes(text, {'C000001'}, 'ko')

    def test_normalize_topic_headings_demotes_duplicate_h1_from_merged_chunks(self):
        from server.storage.meetings import normalize_topic_headings
        merged = (
            '# 전체 회의\n'
            '## 안건 1\n- 내용 1 [C000001]\n'
            '# 중복 배너 제목\n'
            '## 안건 2\n- 내용 2 [C000001]\n'
            '# 본문이 바로 오는 중복 제목\n- 내용 3 [C000001]\n'
            '## 다음 할 일\n- 확인된 할 일 없음.'
        )
        fixed = normalize_topic_headings(merged, 'ko')
        self.assertNotIn('중복 배너 제목', fixed)
        self.assertIn('## 본문이 바로 오는 중복 제목', fixed)
        validate_topic_notes(fixed, {'C000001'}, 'ko')

        # Duplicate/mid-body Next Steps from chunk merges consolidate at the end
        dup_next = (
            '# 통합 회의\n'
            '## 안건 1\n- 내용 1 [C000001]\n'
            '## 다음 할 일\n- **작업 A** [C000001]\n'
            '## 안건 2\n- 내용 2 [C000001]\n'
            '## 다음 할 일\n- 확인된 할 일 없음.\n'
        )
        fixed_next = normalize_topic_headings(dup_next, 'ko')
        self.assertEqual(fixed_next.count('## 다음 할 일'), 1)
        self.assertNotIn('확인된 할 일 없음', fixed_next)
        validate_topic_notes(fixed_next, {'C000001'}, 'ko')

    async def test_generate_notes_retries_with_temperature_and_hint_on_validation_error(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MeetingLibrary(Path(directory) / 'db')
            store.begin('m', 'session', ['ko', 'en'])
            store.event('m', event('source.final', text='금요일 회의는 취소하고 목요일에 텔레그램으로 논의하기로 했다.'))
            store.finish('m', True)

            seen = []

            class RetryingBackend:
                async def prepare_summary(self):
                    pass

                async def summarize(self, text, stage, style='structured', language='ko', template=None, personal_context=None, *, temperature=None, retry_hint=None):
                    seen.append((temperature, retry_hint))
                    if len(seen) == 1:
                        return {'type': 'result', 'text': '# 회의 정리\n## 일정\n- 근거가 누락된 문장\n## 다음 할 일\n- 확인된 할 일 없음.'}
                    return {'type': 'result', 'text': '# 회의 정리\n## 일정\n- 금요일 회의 취소 [C00001]\n## 다음 할 일\n- 확인된 할 일 없음.'}

            result = await generate_notes(store, RetryingBackend(), 'm', 'topics', 'ko')
            self.assertEqual(len(seen), 2)
            self.assertIsNone(seen[0][0])
            self.assertEqual(seen[1][0], 0.25)
            self.assertIn('근거', seen[1][1])
            self.assertIn('[C000001]', result['notes'])
            store.close()

    def test_summary_prompt_includes_retry_hint_when_provided(self):
        msgs = summary_messages('[C000001] hello', 'final', 'topics', 'ko', retry_hint='근거 누락')
        self.assertIn('근거 누락', msgs[0]['content'])
        self.assertIn('[C000001][C000002]', msgs[0]['content'])


class AsrAndVadAccuracyTests(unittest.IsolatedAsyncioTestCase):
    def test_cohere_defaults_to_clean_mode_and_allows_verbatim_override(self):
        seen_modes = []

        class FakeCohere:
            def generate(self, audio, **kwargs):
                seen_modes.append(kwargs.get('transcript_mode'))
                return SimpleNamespace(text='Clean sentence.', generation_tokens=3, segments=[])

        cohere_transcribe(FakeCohere(), np.zeros(RATE, dtype=np.float32), {'language': 'en', 'languages': ['en']}, lambda: None)
        cohere_transcribe(FakeCohere(), np.zeros(RATE, dtype=np.float32), {'language': 'en', 'languages': ['en'], 'transcript_mode': 'verbatim'}, lambda: None)
        self.assertEqual(seen_modes, ['clean', 'verbatim'])

    def test_english_dangling_sentence_endings_are_not_cut_candidates(self):
        self.assertEqual(sentence_candidates('I will stay there until. The early of January.', 'en'), [46])
        self.assertEqual(sentence_candidates('We have reserve around fifteen hundred. Hectares for non compliant.', 'en'), [67])
        self.assertTrue(sentence_candidates('We know how acidic the chemical is. And it works.', 'en'))

    async def test_cohere_rolling_context_dedupes_multi_word_tail_leak_and_trims_to_20s(self):
        policy = {'ko': 'cohere_asr', 'en': 'cohere_asr', 'ru': 'qwen_asr', 'vi': 'cohere_asr', 'km': 'omni', 'bn': 'omni'}
        pool = ModelPool(asr_policy=policy)
        seen_payloads = []

        class Worker:
            instance_id = 'inst-cohere'
            ready = {'warmup_s': 0.1}

            def call(self, payload, cancel):
                seen_payloads.append(payload)
                if payload.get('left_context_frames'):
                    return {
                        'type': 'result',
                        'text': 'three hundred something Now we work with the farmer.',
                        'language': 'en',
                        'reliable': True,
                        'word_timings': [
                            {'word': 'three', 'start_s': 0.02, 'end_s': 0.2},
                            {'word': 'hundred', 'start_s': 0.2, 'end_s': 0.45},
                            {'word': 'something', 'start_s': 0.45, 'end_s': 0.7},
                            {'word': 'Now', 'start_s': 0.75, 'end_s': 0.95},
                            {'word': 'we', 'start_s': 0.95, 'end_s': 1.1},
                            {'word': 'work', 'start_s': 1.1, 'end_s': 1.3},
                            {'word': 'with', 'start_s': 1.3, 'end_s': 1.45},
                            {'word': 'the', 'start_s': 1.45, 'end_s': 1.55},
                            {'word': 'farmer.', 'start_s': 1.55, 'end_s': 1.9},
                        ],
                    }
                return {'type': 'result', 'text': 'Now we work with the farmer.', 'language': 'en', 'reliable': True}

        pool.workers['cohere_asr'] = Worker()
        cap = Caption('mic', 'en', 'ko', 16 * RATE)
        cap.left_context = b'\1\0' * (16 * RATE)
        cap.right_context = b'\1\0' * (1 * RATE)
        cap.left_context_language = 'en'
        cap.left_context_prefix = 'more than five thousand three hundred something'
        # 15s owned + 1s right + 16s left = 32s > 30s -> left trims to 14s and right=1s is preserved!
        job = Job(cap, 1, final=True, audio=b'\1\0' * (15 * RATE), end=31 * RATE, language_candidates=('ko', 'en'))
        res = await pool.recognize(job)
        self.assertTrue(res.get('rolling_context_refined'))
        self.assertEqual(seen_payloads[-1]['left_context_frames'], 14 * RATE)
        self.assertEqual(seen_payloads[-1]['right_context_frames'], 1 * RATE)
        self.assertEqual(res['text'], 'Now we work with the farmer.')

    async def test_cohere_rolling_context_accepts_shorter_non_hallucinated_correction(self):
        policy = {'ko': 'cohere_asr', 'en': 'cohere_asr', 'ru': 'qwen_asr', 'vi': 'cohere_asr', 'km': 'omni', 'bn': 'omni'}
        pool = ModelPool(asr_policy=policy)

        class Worker:
            instance_id = 'inst-cohere'
            ready = {'warmup_s': 0.1}

            def call(self, payload, cancel):
                if payload.get('left_context_frames'):
                    return {
                        'type': 'result',
                        'text': 'as soon as possible.',
                        'language': 'en',
                        'reliable': True,
                        'word_timings': [
                            {'word': 'as', 'start_s': 0.05, 'end_s': 0.2},
                            {'word': 'soon', 'start_s': 0.2, 'end_s': 0.4},
                            {'word': 'as', 'start_s': 0.4, 'end_s': 0.55},
                            {'word': 'possible.', 'start_s': 0.55, 'end_s': 1.1},
                        ],
                    }
                return {'type': 'result', 'text': 'Absolutely not possible.', 'language': 'en', 'reliable': True}

        pool.workers['cohere_asr'] = Worker()
        cap = Caption('mic', 'en', 'ko', 10 * RATE)
        cap.left_context = b'\1\0' * (8 * RATE)
        cap.left_context_language = 'en'
        job = Job(cap, 1, final=True, audio=b'\1\0' * (2 * RATE), end=12 * RATE, language_candidates=('ko', 'en'))
        res = await pool.recognize(job)
        self.assertTrue(res.get('rolling_context_refined'))
        self.assertEqual(res['text'], 'as soon as possible.')

    def test_cohere_right_context_slicing_and_highpass_rumble(self):
        from server.asr.asr_utils import highpass_rumble
        t = np.arange(RATE, dtype=np.float32) / RATE
        wave = 0.5 * np.sin(2 * np.pi * 30 * t) + 0.5 * np.sin(2 * np.pi * 500 * t)
        filtered = highpass_rumble(wave)
        # 30Hz rumble attenuated strongly while 500Hz vocal tone stays intact
        spec_before = np.abs(np.fft.rfft(wave))
        spec_after = np.abs(np.fft.rfft(filtered))
        freqs = np.fft.rfftfreq(len(wave), 1.0 / RATE)
        low_i = int(np.argmin(np.abs(freqs - 30)))
        mid_i = int(np.argmin(np.abs(freqs - 500)))
        self.assertLess(spec_after[low_i], spec_before[low_i] * 0.25)
        self.assertGreater(spec_after[mid_i], spec_before[mid_i] * 0.95)

        class FakeCohere:
            def generate(self, audio, **kwargs):
                return SimpleNamespace(
                    text='left word owned one owned two right word',
                    generation_tokens=8,
                    segments=[{
                        'words': [
                            {'text': 'left', 'start': 0.2, 'end': 0.5},
                            {'text': 'word', 'start': 0.5, 'end': 0.9},
                            {'text': 'owned', 'start': 1.05, 'end': 1.4},
                            {'text': 'one', 'start': 1.4, 'end': 1.8},
                            {'text': 'owned', 'start': 1.8, 'end': 2.2},
                            {'text': 'two', 'start': 2.2, 'end': 2.8},
                            {'text': 'right', 'start': 3.1, 'end': 3.5},
                            {'text': 'word', 'start': 3.5, 'end': 3.9},
                        ]
                    }],
                )

        res = cohere_transcribe(
            FakeCohere(),
            np.zeros(4 * RATE, dtype=np.float32),
            {'language': 'en', 'languages': ['en'], 'left_context_frames': 1 * RATE, 'right_context_frames': 1 * RATE},
            lambda: None,
        )
        self.assertEqual(res['text'], 'owned one owned two')
        self.assertEqual(res['audio_prefix_frames'], 2 * RATE)


if __name__ == '__main__':
    unittest.main()
