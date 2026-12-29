"""Tests for persistent cross-meeting voice profiles and shareable Markdown export."""
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from server.speakers.speakers import Voice
from server.storage.meetings import LibraryError, MeetingLibrary, SerializedMeetingLibrary
from server.storage.retranscribe import retranscribe_meeting
from server.storage.voice_profiles import (
    enroll_speaker_profile,
    match_voice_profile,
    match_voice_to_profiles,
)
from tests import test_api_boundary as fixtures
from tests.test_meetings import event


def _sine_pcm(duration_s=1.5, amp=4000, freq=220.0, rate=16000):
    n = int(duration_s * rate)
    return b''.join(
        struct.pack('<h', int(amp * math.sin(2 * math.pi * freq * i / rate)))
        for i in range(n)
    )


class _StubVoiceBackend:
    speaker_encoder = object()

    def __init__(self, embedding_by_call=None):
        self.embedding_by_call = embedding_by_call or []
        self.calls = 0

    async def prepare(self, _languages):
        return None

    async def recognize(self, _job):
        return {'type': 'result', 'text': 'Hello team, let us review the release.', 'language': 'en'}

    async def translate(self, _job, _on_delta=None):
        return {'type': 'result', 'text': '안녕하세요 팀, 릴리즈를 점검합시다.'}

    async def embed_speaker(self, _pcm, check_turns=False):
        idx = min(self.calls, len(self.embedding_by_call) - 1) if self.embedding_by_call else 0
        self.calls += 1
        vec = self.embedding_by_call[idx] if self.embedding_by_call else np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        return {
            'status': 'ok',
            'embedding': vec,
            'channel_embedding': vec,
            'narrowband': False,
            'duration': 2.0,
        }


class VoiceProfileUnitTests(unittest.TestCase):
    def test_save_blend_rename_delete_and_match_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = MeetingLibrary(Path(tmp) / 'meetings.sqlite3')
            try:
                v_alex = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
                v_mina = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)

                p1 = lib.save_voice_profile('Alex', v_alex, v_alex, sample_count=2)
                self.assertEqual(p1['name'], 'Alex')
                self.assertEqual(p1['sample_count'], 2)

                # Re-saving same name blends & increments sample_count instead of duplicating
                p1b = lib.save_voice_profile('alex', np.array([0.98, 0.1, 0.0, 0.0], dtype=np.float32), sample_count=3)
                self.assertEqual(p1b['id'], p1['id'])
                self.assertEqual(p1b['sample_count'], 5)

                p2 = lib.save_voice_profile('Mina', v_mina, v_mina, sample_count=2)
                self.assertEqual(len(lib.list_voice_profiles()), 2)

                vectors = lib.voice_profile_vectors()
                self.assertEqual(
                    match_voice_profile({'status': 'ok', 'embedding': v_alex}, vectors),
                    'alex',
                )
                self.assertEqual(
                    match_voice_to_profiles(Voice(number=1, samples=[v_mina], channel_samples=[v_mina]), vectors),
                    'Mina',
                )
                # Ambiguous midpoint vector must not falsely match
                mid = np.array([0.707, 0.707, 0.0, 0.0], dtype=np.float32)
                self.assertIsNone(match_voice_profile({'status': 'ok', 'embedding': mid}, vectors))

                # Rename & delete
                renamed = lib.rename_voice_profile(p1['id'], 'Alex Kim')
                self.assertTrue(any(p['name'] == 'Alex Kim' for p in renamed))
                after_del = lib.delete_voice_profile(p2['id'])
                self.assertEqual([p['name'] for p in after_del], ['Alex Kim'])
                with self.assertRaises(LibraryError):
                    lib.delete_voice_profile('vp-missing')
            finally:
                lib.close()

    def test_share_markdown_export_renders_clean_notion_slack_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = MeetingLibrary(Path(tmp) / 'meetings.sqlite3')
            try:
                lib.begin('m-share', 's1', ['ko', 'en'], None, 'Q3 Mobile Release')
                lib.event(
                    'm-share',
                    event(
                        'source.final',
                        session_id='s1', utterance='u1', start=16000 * 9, end=16000 * 14,
                        text='GraphQL latency dropped by 40%.',
                        language='en', target_language='ko', speaker_id=1, speaker_status='matched',
                    ),
                )
                lib.event(
                    'm-share',
                    event(
                        'caption.final',
                        session_id='s1', utterance='u1', start=16000 * 9, end=16000 * 14,
                        text='GraphQL latency dropped by 40%.',
                        translation='GraphQL 지연 시간이 40% 줄었습니다.',
                        language='en', target_language='ko', speaker_id=1, speaker_status='matched',
                    ),
                )
                lib.finish('m-share', True)
                lib.update_annotations('m-share', 0, {'type': 'rename_speaker', 'speaker_id': 1, 'name': 'Alex'})

                exported = lib.export_meeting(
                    'm-share',
                    'share_markdown',
                    {'notes': False, 'transcript': True, 'memo': False, 'screens': False},
                )
                self.assertEqual(exported['extension'], 'md')
                content = exported['content']
                self.assertIn('# Q3 Mobile Release', content)
                self.assertIn('**화자 1 · Alex** `00:09`', content)
                self.assertIn('GraphQL latency dropped by 40%.', content)
                self.assertIn('> GraphQL 지연 시간이 40% 줄었습니다.', content)
                self.assertNotIn('```text', content)
            finally:
                lib.close()


class VoiceProfileIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_enroll_in_meeting1_and_auto_match_speaker_name_in_meeting2_retranscribe(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = await SerializedMeetingLibrary.create(Path(tmp) / 'meetings.sqlite3')
            try:
                v_alex = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
                pcm = _sine_pcm(1.5, amp=4000)

                # Meeting 1: enroll speaker 1 as "Alex"
                await library.call('begin', 'm1', 's1', ['ko', 'en'], None, 'Meeting 1')
                await library.call(
                    'event', 'm1',
                    event('source.final', session_id='s1', utterance='u1', start=0, end=24000,
                          text='First meeting speech', language='en', target_language='ko', speaker_id=1, speaker_status='matched'),
                )
                await library.call(
                    'event', 'm1',
                    event('caption.final', session_id='s1', utterance='u1', start=0, end=24000,
                          text='First meeting speech', translation='첫 회의 발화', language='en', target_language='ko', speaker_id=1, speaker_status='matched'),
                )
                await library.call('recording_append', 'm1', 's1', 'mic', 0, pcm)
                await library.call('recording_finish', 's1', True)
                await library.call('finish', 'm1', True)

                backend = _StubVoiceBackend([v_alex])
                enrolled = await enroll_speaker_profile(library, backend, 'm1', 1, 'Alex')
                self.assertEqual(enrolled['profile']['name'], 'Alex')
                self.assertEqual(enrolled['annotations']['aliases']['1'], 'Alex')

                # Meeting 2: no manual alias set; retranscribe diarization auto-matches "Alex"
                await library.call('begin', 'm2', 's2', ['ko', 'en'], None, 'Meeting 2')
                await library.call('recording_append', 'm2', 's2', 'mic', 0, pcm)
                await library.call('recording_finish', 's2', True)
                await library.call('finish', 'm2', True)

                detail2 = await retranscribe_meeting(library, backend, {'meeting_id': 'm2'})
                self.assertEqual(detail2['annotations']['aliases'].get('1'), 'Alex')
            finally:
                await library.close()


class VoiceProfileRpcTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.ApiBoundaryTests.asyncSetUp
    asyncTearDown = fixtures.ApiBoundaryTests.asyncTearDown
    rpc = fixtures.ApiBoundaryTests.rpc

    async def test_voice_profiles_rpc_lifecycle(self):
        initial = await self.rpc(json.dumps({'op': 'voice_profiles'}))
        self.assertTrue(initial['ok'], initial)
        self.assertEqual(initial['result'], [])

        saved = await self.library.call('save_voice_profile', 'Jordan', np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32))
        listed = await self.rpc(json.dumps({'op': 'voice_profiles'}))
        self.assertTrue(listed['ok'])
        self.assertEqual([p['name'] for p in listed['result']], ['Jordan'])

        renamed = await self.rpc(json.dumps({'op': 'rename_voice_profile', 'profile_id': saved['id'], 'name': 'Jordan Lee'}))
        self.assertTrue(renamed['ok'], renamed)
        self.assertEqual([p['name'] for p in renamed['result']], ['Jordan Lee'])

        deleted = await self.rpc(json.dumps({'op': 'delete_voice_profile', 'profile_id': saved['id']}))
        self.assertTrue(deleted['ok'], deleted)
        self.assertEqual(deleted['result'], [])


if __name__ == '__main__':
    unittest.main()
