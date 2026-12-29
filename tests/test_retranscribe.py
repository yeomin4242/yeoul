"""Tests for post-meeting re-transcription, LLM ASR proofreading, and translation glitch guard."""
import asyncio
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

from server.intelligence.transcript_refine import (
    batch_translate_messages,
    parse_refined_and_translated_batch,
    parse_refined_batch,
    parse_translated_batch,
    refine_and_translate_messages,
    refine_messages,
)
from server.storage.archive import LibraryError
from server.storage.meetings import MeetingLibrary, SerializedMeetingLibrary
from server.storage.retranscribe import (
    _dedupe_boundary_words,
    _group_words_into_segments,
    _pcm_rms,
    retranscribe_meeting,
)
from server.translation.translation_fidelity import has_mixed_script_glitch
from server.workers.qwen_llm import build_llm_messages, compute_token_limit
from tests import test_api_boundary as fixtures
from tests.test_meetings import event


def _sine_pcm(seconds, freq=300.0, amp=4000):
    samples = int(seconds * 16000)
    return b''.join(
        struct.pack('<h', int(amp * math.sin(2.0 * math.pi * freq * i / 16000.0)))
        for i in range(samples)
    )


class TranscriptRefineTests(unittest.TestCase):
    def test_refine_messages_includes_context_and_glossary(self):
        msgs = refine_messages(
            [{'id': 0, 'text': 'Please check graph cue L latency.'}],
            language='English',
            meeting_title='Q3 릴리즈 미팅',
            topic='Mobile WebRTC upgrade',
            resources=[{'title': 'Doc', 'text': 'GraphQL edge caching'}],
            glossary_entries=[{'term': 'GraphQL', 'translations': {'ko': 'GraphQL'}, 'enabled': True}],
        )
        self.assertEqual(len(msgs), 2)
        payload = json.loads(msgs[1]['content'])
        self.assertEqual(payload['meeting_title'], 'Q3 릴리즈 미팅')
        self.assertEqual(payload['glossary'][0]['term'], 'GraphQL')
        self.assertEqual(payload['items'][0]['text'], 'Please check graph cue L latency.')

    def test_build_llm_messages_supports_refine_transcript_op(self):
        req, msgs, subj = build_llm_messages({
            'op': 'refine_transcript',
            'items': [{'id': 0, 'text': 'Hello world'}],
            'language': 'English',
            'meeting_title': 'Release Sync',
        })
        self.assertIsNone(subj)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(compute_token_limit(req), 3072)

    def test_parse_refined_batch_accepts_safe_fixes_and_rejects_drift(self):
        originals = [
            {'id': 0, 'text': 'We deployed to cube net ease cluster.'},
            {'id': 1, 'text': 'We expect fifty milliseconds for the edge cache.'},
            {'id': 2, 'text': 'Okay, thank you very much for joining today.'},
            {'id': 3, 'text': '오늘은 모바일 릴리즈 일정을 공유하겠습니다.'},
        ]
        llm_out = '```json\n' + json.dumps([
            {'id': 0, 'text': 'We deployed to Kubernetes cluster.'},
            {'id': 1, 'text': '우리는 엣지 캐시에 대해 50밀리초를 예상합니다.'},  # accidental translation -> reject
            {'id': 2, 'text': 'OK.'},  # wildly truncated -> reject
            {'id': 3, 'text': 'Today we will share the mobile release schedule.'},  # accidental translation -> reject
        ], ensure_ascii=False) + '\n```'
        parsed = parse_refined_batch(llm_out, originals)
        self.assertEqual(parsed[0], 'We deployed to Kubernetes cluster.')
        self.assertEqual(parsed[1], originals[1]['text'])
        self.assertEqual(parsed[2], originals[2]['text'])
        self.assertEqual(parsed[3], originals[3]['text'])

    def test_parse_refined_batch_falls_back_on_invalid_json(self):
        originals = [{'id': 0, 'text': 'Original sentence.'}]
        self.assertEqual(parse_refined_batch('not json at all', originals), {0: 'Original sentence.'})

    def test_batch_translate_messages_and_validator(self):
        msgs = batch_translate_messages(
            [{'id': 0, 'text': 'Deploy the Kubernetes cluster in Seoul.'}],
            source_language='English',
            target_language='Korean',
            meeting_title='Q3 릴리즈 미팅',
            glossary_entries=[{'term': 'Kubernetes', 'translations': {'ko': '쿠버네티스'}, 'enabled': True}],
        )
        self.assertEqual(len(msgs), 2)
        req, built, _ = build_llm_messages({
            'op': 'batch_translate',
            'items': [{'id': 0, 'text': 'Hello.'}],
            'source_language_name': 'English',
            'target_language_name': 'Korean',
        })
        self.assertEqual(len(built), 2)
        self.assertEqual(compute_token_limit(req), 3072)

        originals = [
            {'id': 0, 'text': 'We already deployed the Kubernetes cluster.'},
            {'id': 1, 'text': 'The project starts next Monday morning.'},
            {'id': 2, 'text': 'Please confirm the beta release schedule.'},
        ]
        raw = json.dumps([
            {'id': 0, 'text': '우리는 얼ready 쿠버네티스 클러스터를 배포했습니다.'},  # mixed-script glitch -> excluded for fallback
            {'id': 1, 'text': 'The project starts next Monday morning.'},  # untranslated copy -> excluded
            {'id': 2, 'text': '베타 릴리즈 일정을 확인해 주세요.'},  # valid
        ], ensure_ascii=False)
        parsed = parse_translated_batch(raw, originals, 'en', 'ko')
        self.assertEqual(parsed, {2: '베타 릴리즈 일정을 확인해 주세요.'})

        rt_msgs = refine_and_translate_messages(
            originals[:2],
            source_language='English',
            target_language='Korean',
            meeting_title='Q3 릴리즈 미팅',
        )
        self.assertEqual(len(rt_msgs), 2)
        rt_req, rt_built, _ = build_llm_messages({
            'op': 'refine_and_translate',
            'items': originals[:2],
            'source_language_name': 'English',
            'target_language_name': 'Korean',
        })
        self.assertEqual(len(rt_built), 2)
        self.assertEqual(compute_token_limit(rt_req), 3072)

        rt_raw = json.dumps([
            {'id': 0, 'text': 'We already deployed the Kubernetes cluster.', 'translation': '우리는 이미 쿠버네티스(Kubernetes)와 오디오(RTC)를 배포했습니다.'},
            {'id': 1, 'translation': '프로젝트(project)는 다음 월요일 아침에 시작합니다.'},
        ], ensure_ascii=False)
        ref_map, trn_map = parse_refined_and_translated_batch(rt_raw, originals[:2], 'en', 'ko')
        self.assertEqual(ref_map[0], 'We already deployed the Kubernetes cluster.')
        self.assertEqual(ref_map[1], originals[1]['text'])  # unchanged when "text" omitted
        self.assertEqual(trn_map[0], '우리는 이미 쿠버네티스와 오디오(RTC)를 배포했습니다.')
        self.assertEqual(trn_map[1], '프로젝트는 다음 월요일 아침에 시작합니다.')


class MixedScriptGlitchTests(unittest.TestCase):
    def test_detects_bpe_hangul_latin_glitches_without_false_positives(self):
        self.assertTrue(has_mixed_script_glitch('We are already done.', '우리는 얼ready 끝났습니다.', 'en', 'ko'))
        self.assertTrue(has_mixed_script_glitch('It is basically finished.', '그것은 베basically 끝났습니다.', 'en', 'ko'))
        self.assertFalse(has_mixed_script_glitch('API is ready.', 'API는 준비되었습니다.', 'en', 'ko'))
        self.assertFalse(has_mixed_script_glitch('50ms latency.', '50ms입니다.', 'en', 'ko'))
        self.assertFalse(has_mixed_script_glitch('Use iPhone Pro.', 'iPhone Pro를 사용하세요.', 'en', 'ko'))
        self.assertFalse(has_mixed_script_glitch('이미 끝났습니다.', 'We are already done.', 'ko', 'en'))


class RetranscribeHelperTests(unittest.TestCase):
    def test_dedupe_boundary_words_and_grouping(self):
        prev = [
            {'word': 'in', 'start_sample': 0, 'end_sample': 4000, 'language': 'en'},
            {'word': 'Seoul', 'start_sample': 4000, 'end_sample': 8000, 'language': 'en'},
            {'word': 'today.', 'start_sample': 8000, 'end_sample': 12000, 'language': 'en'},
        ]
        curr = [
            {'word': 'Seoul', 'start_sample': 12000, 'end_sample': 16000, 'language': 'en'},
            {'word': 'today.', 'start_sample': 16000, 'end_sample': 20000, 'language': 'en'},
            {'word': 'Next', 'start_sample': 20000, 'end_sample': 24000, 'language': 'en'},
            {'word': 'step.', 'start_sample': 24000, 'end_sample': 28000, 'language': 'en'},
        ]
        deduped = _dedupe_boundary_words(prev, curr)
        self.assertEqual([w['word'] for w in deduped], ['Next', 'step.'])

        # Pause gap > 1.4s splits into two segments.
        words = [
            {'word': 'First', 'start_sample': 0, 'end_sample': 8000},
            {'word': 'sentence.', 'start_sample': 8000, 'end_sample': 16000},
            {'word': 'Second', 'start_sample': 48000, 'end_sample': 56000},
            {'word': 'sentence.', 'start_sample': 56000, 'end_sample': 64000},
        ]
        segs = _group_words_into_segments(words, 'en')
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0]['text'], 'First sentence.')
        self.assertEqual(segs[1]['text'], 'Second sentence.')

        # Do not strand a 1-2 word dangling lead ("I") across a brief 1.8s pause.
        brief_pause_words = [
            {'word': 'I', 'start_sample': 0, 'end_sample': 4000},
            {'word': 'need', 'start_sample': 4000 + int(1.8 * 16000), 'end_sample': 4000 + int(2.1 * 16000)},
            {'word': 'to', 'start_sample': 4000 + int(2.1 * 16000), 'end_sample': 4000 + int(2.3 * 16000)},
            {'word': 'share.', 'start_sample': 4000 + int(2.3 * 16000), 'end_sample': 4000 + int(2.7 * 16000)},
        ]
        merged = _group_words_into_segments(brief_pause_words, 'en')
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['text'], 'I need to share.')

    def test_pcm_rms_distinguishes_silence_from_signal(self):
        self.assertLess(_pcm_rms(b'\x00\x00' * 1600), 0.001)
        self.assertGreater(_pcm_rms(_sine_pcm(0.2, amp=3000)), 0.05)

    def test_decode_pcm16_accepts_30s_window_for_retranscribe_and_cohere(self):
        import base64
        from server.workers.base import decode_pcm16
        pcm30 = b'\x00\x00' * (30 * 16000)
        wave, extra = decode_pcm16({'pcm16': base64.b64encode(pcm30).decode('ascii')})
        self.assertEqual(len(wave), 30 * 16000)
        self.assertEqual(extra['audio_prefix_frames'], 30 * 16000)
        pcm36 = b'\x00\x00' * (36 * 16000)
        with self.assertRaises(ValueError):
            decode_pcm16({'pcm16': base64.b64encode(pcm36).decode('ascii')}, max_seconds=35)


class _StubRetranscribeBackend:
    def __init__(self):
        self.workers = {'cohere_asr': self._CohereWorker()}
        self.refine_calls = []
        self.translate_calls = []

    class _CohereWorker:
        def call(self, payload, _cancel):
            return {
                'type': 'result',
                'language': 'en',
                'text': 'We met for Graph cue L.',
                'word_timings': [
                    {'word': 'We', 'start_s': 0.1, 'end_s': 0.3},
                    {'word': 'met', 'start_s': 0.3, 'end_s': 0.6},
                    {'word': 'for', 'start_s': 0.6, 'end_s': 0.8},
                    {'word': 'Graph', 'start_s': 0.8, 'end_s': 1.2},
                    {'word': 'cue', 'start_s': 1.2, 'end_s': 1.6},
                    {'word': 'L.', 'start_s': 1.6, 'end_s': 2.0},
                ],
            }

    async def prepare(self, _languages):
        return {}

    async def prepare_summary(self):
        return {}

    async def refine_transcript(self, items, **kwargs):
        self.refine_calls.append((items, kwargs))
        return {
            'type': 'result',
            'text': json.dumps([
                {'id': item['id'], 'text': item['text'].replace('Graph cue L', 'GraphQL')}
                for item in items
            ]),
        }

    async def translate(self, job, _on_delta):
        self.translate_calls.append((job.text, getattr(job, 'temperature', None)))
        if getattr(job, 'temperature', None) is None:
            return {'type': 'result', 'text': '우리는 GraphQL을 위해 얼ready 만났습니다.'}
        return {'type': 'result', 'text': '우리는 GraphQL을 위해 이미 만났습니다.'}


class RetranscribeIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_retranscribe_replaces_captions_inherits_speaker_refines_and_retries_glitch(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = await SerializedMeetingLibrary.create(Path(tmp) / 'meetings.sqlite3')
            try:
                await library.call('begin', 'm1', 's1', ['ko', 'en'], None, 'Q3 릴리즈 미팅')
                await library.call(
                    'save_glossary',
                    0,
                    [{'term': 'GraphQL', 'translations': {'ko': 'GraphQL'}, 'enabled': True}],
                )
                # Prior low-accuracy caption with speaker_id=2.
                await library.call(
                    'event', 'm1',
                    event('source.final', session_id='s1', utterance='u1', start=0, end=48000,
                          text='wrong old text', language='en', target_language='ko', speaker_id=2, speaker_status='matched'),
                )
                await library.call(
                    'event', 'm1',
                    event('caption.final', session_id='s1', utterance='u1', start=0, end=48000,
                          text='wrong old text', translation='틀린 번역', language='en', target_language='ko', speaker_id=2, speaker_status='matched'),
                )
                # Store 3s active mic PCM and 3s silent system PCM.
                mic_pcm = _sine_pcm(1.5, amp=4000)
                await library.call('recording_append', 'm1', 's1', 'mic', 0, mic_pcm)
                await library.call('recording_append', 'm1', 's1', 'mic', len(mic_pcm) // 2, mic_pcm)
                silent_pcm = b'\x00\x00' * (len(mic_pcm) // 2)
                await library.call('recording_append', 'm1', 's1', 'system', 0, silent_pcm)
                await library.call('recording_finish', 's1', True)
                await library.call('finish', 'm1', True)

                backend = _StubRetranscribeBackend()
                detail = await retranscribe_meeting(library, backend, {'meeting_id': 'm1'})

                self.assertEqual(len(detail['captions']), 1)
                cap = detail['captions'][0]
                self.assertEqual(cap['text'], 'We met for GraphQL.')
                self.assertEqual(cap['translation'], '우리는 GraphQL을 위해 이미 만났습니다.')
                self.assertEqual(cap['speaker_id'], 2)
                self.assertEqual(cap['speaker_status'], 'matched')
                # Glitch retry happened once at temperature=0.2.
                self.assertEqual(len(backend.translate_calls), 2)
                self.assertEqual(backend.translate_calls[1][1], 0.2)
                # Glossary entry was forwarded to refine_transcript.
                self.assertEqual(len(backend.refine_calls), 1)
                self.assertEqual(backend.refine_calls[0][1]['glossary_entries'][0]['term'], 'GraphQL')
                # FTS5 / search sees new text and no longer matches deleted old text.
                self.assertEqual(len(await library.call('list', 'GraphQL')), 1)
                self.assertEqual(len(await library.call('list', 'wrong old text')), 0)
            finally:
                await library.close()

    async def test_retranscribe_batch_translate_and_offline_diarization(self):
        import numpy as np

        class _DiarizeBatchBackend(_StubRetranscribeBackend):
            speaker_encoder = object()

            def __init__(self):
                super().__init__()
                self.batch_calls = 0
                self.embed_calls = 0

            async def embed_speaker(self, _pcm, check_turns=False):
                self.embed_calls += 1
                vec = np.zeros(8, dtype=np.float32)
                vec[0 if self.embed_calls % 2 == 1 else 1] = 1.0
                return {'status': 'ok', 'embedding': vec, 'channel_embedding': vec, 'narrowband': False, 'duration': 2.0}

            async def batch_translate(self, items, **kwargs):
                self.batch_calls += 1
                return {
                    'type': 'result',
                    'text': json.dumps([
                        {'id': item['id'], 'text': '배치 번역: ' + item['text']}
                        for item in items
                    ], ensure_ascii=False),
                }

        with tempfile.TemporaryDirectory() as tmp:
            library = await SerializedMeetingLibrary.create(Path(tmp) / 'meetings.sqlite3')
            try:
                await library.call('begin', 'm2', 's1', ['ko', 'en'], None, 'Q3 릴리즈 미팅')
                pcm = _sine_pcm(1.5, amp=4000)
                await library.call('recording_append', 'm2', 's1', 'mic', 0, pcm)
                await library.call('recording_append', 'm2', 's1', 'mic', len(pcm) // 2, pcm)
                await library.call('recording_finish', 's1', True)
                await library.call('finish', 'm2', True)

                backend = _DiarizeBatchBackend()
                progress_events = []
                detail = await retranscribe_meeting(library, backend, {'meeting_id': 'm2'}, on_progress=progress_events.append)
                self.assertEqual(backend.batch_calls, 1)
                self.assertEqual(backend.translate_calls, [])
                self.assertGreaterEqual(backend.embed_calls, 1)
                self.assertEqual(detail['captions'][0]['speaker_id'], 1)
                self.assertEqual(detail['captions'][0]['speaker_status'], 'matched')
                self.assertTrue(detail['captions'][0]['translation'].startswith('배치 번역:'))
                phases = {e['phase'] for e in progress_events}
                self.assertTrue({'asr', 'diarize', 'refine', 'translate', 'saving'} <= phases)
            finally:
                await library.close()

    async def test_retranscribe_rejects_meeting_without_recordings(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = MeetingLibrary(Path(tmp) / 'meetings.sqlite3')
            try:
                lib.begin('m1', 's1', ['ko', 'en'])
                lib.finish('m1', True)
                with self.assertRaises(LibraryError):
                    lib.retranscribe_scope('m1')
            finally:
                lib.close()


class RetranscribeRpcTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.ApiBoundaryTests.asyncSetUp
    asyncTearDown = fixtures.ApiBoundaryTests.asyncTearDown
    rpc = fixtures.ApiBoundaryTests.rpc
    request = fixtures.ApiBoundaryTests.request

    async def test_retranscribe_rpc_endpoint_works_end_to_end(self):
        from websockets.asyncio.client import connect

        await self.library.call('begin', 'saved', 'session', ['ko', 'en'])
        pcm = _sine_pcm(1.0, amp=4000)
        await self.library.call('recording_append', 'saved', 'session', 'mic', 0, pcm)
        await self.library.call('recording_finish', 'session', True)
        await self.library.call('finish', 'saved', True)

        progress = []
        async with connect(self.base + '/library', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'op': 'retranscribe', 'meeting_id': 'saved', 'request_id': 'rt-prog-1'}))
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if frame.get('type') == 'retranscribe.progress':
                    self.assertEqual(frame['request_id'], 'rt-prog-1')
                    progress.append(frame)
                    continue
                self.assertTrue(frame['ok'], frame)
                detail = frame['result']
                break
        self.assertGreaterEqual(len(detail['captions']), 1)
        self.assertGreaterEqual(len(progress), 2)
        self.assertTrue(any('고정밀 재전사' in n for n in detail['notices']))
        self.assertTrue(detail['can_undo_retranscribe'])

    async def test_retranscribe_language_override_and_undo_rpc_restores_original(self):
        await self.library.call('begin', 'saved-undo', 'session', ['ko', 'en'])
        await self.library.call(
            'event', 'saved-undo',
            event('source.final', session_id='session', utterance='u1', start=0, end=16000,
                  text='Original caption text', language='en', target_language='ko', speaker_id=1, speaker_status='matched'),
        )
        await self.library.call(
            'event', 'saved-undo',
            event('caption.final', session_id='session', utterance='u1', start=0, end=16000,
                  text='Original caption text', translation='원래 번역 텍스트', language='en', target_language='ko', speaker_id=1, speaker_status='matched'),
        )
        pcm = _sine_pcm(1.0, amp=4000)
        await self.library.call('recording_append', 'saved-undo', 'session', 'mic', 0, pcm)
        await self.library.call('recording_finish', 'session', True)
        await self.library.call('finish', 'saved-undo', True)

        before = await self.library.call('get', 'saved-undo')
        self.assertFalse(before['can_undo_retranscribe'])
        self.assertEqual(before['languages'], ['ko', 'en'])

        # Reject invalid language override
        bad = await self.rpc(json.dumps({'op': 'retranscribe', 'meeting_id': 'saved-undo', 'languages': ['xx']}))
        self.assertFalse(bad['ok'])

        # Run retranscribe with language override ['ko', 'vi']
        res = await self.rpc(json.dumps({'op': 'retranscribe', 'meeting_id': 'saved-undo', 'languages': ['ko', 'vi']}))
        self.assertTrue(res['ok'], res)
        after = res['result']
        self.assertEqual(after['languages'], ['ko', 'vi'])
        self.assertTrue(after['can_undo_retranscribe'])
        self.assertNotEqual(after['captions'][0]['text'], 'Original caption text')

        # Undo retranscribe restores original captions, languages, and clears backup
        undone = await self.rpc(json.dumps({'op': 'retranscribe_undo', 'meeting_id': 'saved-undo'}))
        self.assertTrue(undone['ok'], undone)
        restored = undone['result']
        self.assertFalse(restored['can_undo_retranscribe'])
        self.assertEqual(restored['languages'], ['ko', 'en'])
        self.assertEqual(len(restored['captions']), 1)
        self.assertEqual(restored['captions'][0]['text'], 'Original caption text')
        self.assertEqual(restored['captions'][0]['translation'], '원래 번역 텍스트')
        self.assertEqual(restored['captions'][0]['speaker_id'], 1)

        # Second undo cleanly errors because backup was consumed
        again = await self.rpc(json.dumps({'op': 'retranscribe_undo', 'meeting_id': 'saved-undo'}))
        self.assertFalse(again['ok'])


if __name__ == '__main__':
    unittest.main()
