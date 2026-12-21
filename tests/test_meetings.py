import asyncio
import base64
import json
import os
from pathlib import Path
from unittest.mock import patch
import re
import tempfile
import threading
import sqlite3
import unittest

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, InvalidStatus

from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary, SerializedMeetingLibrary, LibraryError, generate_notes, SUMMARY_LIMIT, reduce_groups, storage_call, validate_notes
from tests.test_server import FakeModels, packet, until


def event(kind, utterance='u', start=0, **values):
    return {'type': kind, 'session_id': 'session', 'utterance_id': utterance,
            'source': 'mic', 'language': 'ko', 'target_language': 'en',
            'start_sample': start, 'end_sample': start + 16000, **values}


class NotesBackend:
    policy = {}
    def __init__(self):
        self.calls = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.block = False
        self.truncated = False
        self.cancelled = False

    async def prepare(self, languages):
        return {}

    async def prepare_summary(self):
        pass

    async def summarize(self, text, stage):
        self.calls.append((text, stage))
        self.entered.set()
        if self.block:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        ids = ' '.join('[' + item + ']' for item in sorted(set(re.findall(r'C\d{6,}', text))))
        return {'type': 'result', 'text': '\n'.join('### ' + title + '\n확인된 전사 ' + ids for title in ('요약', '주요 논의', '결정 사항', '할 일', '미정 사항')),
                'truncated': self.truncated}


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'private' / 'meetings.sqlite3'
        self.library = MeetingLibrary(self.path)
        self.meeting = self.library.begin('meeting', 'session', ['ko', 'en'])
        self.backend = NotesBackend()

    async def asyncTearDown(self):
        self.library.close()
        self.tmp.cleanup()

    def add(self, text='확인된 사실', utterance='u', start=0, final=True):
        self.library.event(self.meeting, event('caption.started', utterance, start))
        self.library.event(self.meeting, event('source.final', utterance, start, text=text))
        if final:
            self.library.event(self.meeting, event('caption.final', utterance, start, text=text, translation='translated', status='ok'))

    async def test_private_immutable_idempotent_and_capture_order(self):
        self.add('later', 'late', 16000)
        self.add('earlier', 'early', 0)
        self.library.event(self.meeting, event('source.final', 'early', text='stale overwrite'))
        self.library.event(self.meeting, event('caption.final', 'early', translation='stale', status='error'))
        detail = self.library.get(self.meeting)
        self.assertEqual([c['text'] for c in detail['captions']], ['earlier', 'later'])
        self.assertEqual(detail['captions'][0]['translation'], 'translated')
        self.assertEqual(detail['caption_count'], 2)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.path.parent).st_mode & 0o777, 0o700)
        self.library.finish(self.meeting, True)
        notes = await generate_notes(self.library, self.backend, self.meeting)
        self.assertIn('C000001', notes['notes'])
        self.assertEqual(len(self.library.list('later')), 1)
        self.assertEqual(len(self.library.list('미정 사항')), 1)

    async def test_real_socket_disconnect_seals_translation_pending_in_archive(self):
        from tests.test_server import until
        class BlockedTranslation(FakeModels):
            async def translate(self, job, callback):
                while not job.cancel.is_set():
                    await asyncio.sleep(.005)
                return {'type':'cancelled'}
        app = CaptionServer(BlockedTranslation(), 'a'*32, library=self.library)
        async with serve(app.handle, '127.0.0.1', 0, process_request=app.http) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f'ws://127.0.0.1:{port}/ws', additional_headers={'Authorization':'Bearer '+'a'*32}) as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],
                    'sources':{'mic':'en','system':'ko'},'save_transcript':True,'meeting_id':'socket-disconnect'}))
                while json.loads(await asyncio.wait_for(ws.recv(),3))['type']!='session.ready':
                    pass
                for i in range(5):
                    await ws.send(json.dumps(packet(i,i*1600)))
                await ws.send(json.dumps({'type':'flush','source':'mic'}))
                while json.loads(await asyncio.wait_for(ws.recv(),3))['type']!='source.final':
                    pass
                await ws.close()
            await until(lambda:not app.busy,seconds=3)
        detail = self.library.get('socket-disconnect')
        self.assertEqual(detail['status'],'interrupted')
        self.assertEqual(len(detail['captions']),1)
        self.assertEqual(detail['captions'][0]['status'],'cancelled')
        self.assertTrue(detail['captions'][0]['text'])

    async def test_more_than_memory_limit_and_source_only_survive_restart(self):
        for index in range(1005):
            self.add(f'원문 {index}', f'u{index}', index * 16000, final=False)
        self.library.close()
        self.library = MeetingLibrary(self.path)
        detail = self.library.get(self.meeting)
        self.assertEqual(detail['status'], 'interrupted')
        self.assertEqual(detail['caption_count'], 1005)
        self.assertEqual(len(detail['captions']), 1005)
        self.assertTrue(detail['notices'])
        self.assertEqual(detail['captions'][-1]['text'], '원문 1004')

    async def test_resume_same_meeting_and_gap_notice(self):
        self.add()
        self.library.finish(self.meeting, False)
        identity = self.library.begin(self.meeting, 'second', ['ko', 'en'])
        self.assertEqual(identity, self.meeting)
        self.library.event(self.meeting, {'type': 'audio.gap', 'source':'system', 'start_sample': 16000, 'end_sample':32000})
        self.library.finish(self.meeting, True)
        self.assertEqual(self.library.get(self.meeting)['caption_count'], 1)
        self.assertTrue(any('누락' in x for x in self.library.get(self.meeting)['notices']))
        with self.assertRaises(LibraryError):
            self.library.begin(self.meeting, 'third', ['ko', 'en'])

    async def test_disconnect_locks_unfinished_translation_without_promoting_mutable_draft(self):
        parts = [dict(index=i, text=text, start_sample=i*8000, end_sample=(i+1)*8000,
                      speaker_id=None, speaker_status='unavailable', translation='', status='translation_pending')
                 for i, text in enumerate(['확정된 ', '원문'])]
        self.library.event(self.meeting, event('source.final', 'unfinished', text='확정된 원문', parts=parts))
        self.add('이미 완료된 원문', 'done', 16000)
        self.library.event(self.meeting, event('caption.started', 'mutable', 32000))
        self.library.finish(self.meeting, False)
        before = self.library.get(self.meeting)
        self.assertEqual(len(before['captions']), 2)
        unfinished, done = before['captions']
        self.assertEqual(unfinished['status'], 'cancelled')
        self.assertEqual([p['status'] for p in unfinished['parts']], ['cancelled', 'cancelled'])
        self.assertEqual(unfinished['text'], '확정된 원문')
        self.assertEqual(unfinished['translation'], '')
        self.assertEqual(done['status'], 'ok')
        self.library.begin(self.meeting, 'reconnected', ['ko', 'en'])
        self.library.event(self.meeting, event('source.final', 'unfinished', text='오래된 원문'))
        self.library.event(self.meeting, event('caption.final', 'unfinished', translation='late stale translation', status='ok'))
        self.library.finish(self.meeting, True)
        after = self.library.get(self.meeting)
        self.assertEqual(after['captions'], before['captions'])

    async def test_long_original_is_chunked_without_truncation_and_reduced(self):
        original = ''.join(f'발언{i:05d}|' for i in range(4000))
        self.add(original)
        self.library.finish(self.meeting, True)
        await generate_notes(self.library, self.backend, self.meeting)
        self.assertGreater(len(self.backend.calls), 2)
        self.assertTrue(all(len(text) <= SUMMARY_LIMIT for text, _ in self.backend.calls))
        initial = [text for text, stage in self.backend.calls if stage == 'chunk']
        recovered = ''.join(text.split(') ', 1)[1].rstrip('\n') for text in initial)
        self.assertEqual(recovered, original)
        self.assertEqual(self.backend.calls[-1][1], 'final')

    async def test_generation_failures_keep_good_notes_and_reject_empty_recording(self):
        with self.assertRaises(LibraryError):
            await generate_notes(self.library, self.backend, self.meeting)
        self.library.finish(self.meeting, True)
        with self.assertRaises(LibraryError):
            await generate_notes(self.library, self.backend, self.meeting)
        # New fixture can hold original text before a successful first generation.
        self.add()
        self.library.save_notes(self.meeting, 'previous good notes')
        self.backend.truncated = True
        with self.assertRaises(LibraryError):
            await generate_notes(self.library, self.backend, self.meeting)
        self.assertEqual(self.library.get(self.meeting)['notes'], 'previous good notes')
        self.assertEqual(self.library.delete(self.meeting), {'deleted': True})
        self.assertEqual(self.library.list(), [])

    async def test_unknown_evidence_or_oversized_input_does_not_replace_notes(self):
        self.add('확정 원문이지만 회의록을 임의로 바꿔서는 안 됩니다.')
        self.library.finish(self.meeting, True)
        self.library.save_notes(self.meeting, 'good notes')
        original = self.backend.summarize
        async def unknown(text, stage):
            result = await original(text, stage)
            result['text'] += '\n허위 결정 [C1]'
            return result
        self.backend.summarize = unknown
        with self.assertRaises(LibraryError):
            await generate_notes(self.library, self.backend, self.meeting)
        self.assertEqual(self.library.get(self.meeting)['notes'], 'good notes')
        with patch('server.storage.meetings.MAX_TRANSCRIPT_CHARS', 10):
            with self.assertRaises(LibraryError):
                await generate_notes(self.library, self.backend, self.meeting)
        self.assertEqual(self.library.get(self.meeting)['notes'], 'good notes')

    async def test_product_codes_are_text_but_malformed_notes_are_rejected(self):
        self.add('C300 제품을 C2025와 비교했다.')
        self.library.finish(self.meeting, True)
        self.library.save_notes(self.meeting, 'good notes')
        valid = '\n'.join('### ' + title + '\n- C300과 C2025 검토 [C000001]' for title in ('요약','주요 논의','결정 사항','할 일','미정 사항'))
        async def response(text, stage):
            return {'type': 'result', 'text': valid}
        self.backend.summarize = response
        self.assertIn('C300', (await generate_notes(self.library, self.backend, self.meeting))['notes'])
        self.library.save_notes(self.meeting, 'good notes')
        malformed = [valid.replace('### 요약', '요약'), valid + '\n- 근거 없는 추가 결정', valid + '\n- 조작 [C1]', valid.replace('### 할 일\n- C300과 C2025 검토 [C000001]', '### 할 일'), valid.replace('- C300과 C2025 검토 [C000001]', '[C000001]', 1)]
        for value in malformed:
            async def response(text, stage, value=value):
                return {'type': 'result', 'text': value}
            self.backend.summarize = response
            with self.assertRaises(LibraryError):
                await generate_notes(self.library, self.backend, self.meeting)
            self.assertEqual(self.library.get(self.meeting)['notes'], 'good notes')

    async def test_each_chunk_can_only_cite_its_own_evidence(self):
        self.add('첫 발화 ' * 1300, 'first')
        self.add('둘째 발화', 'second', 16000)
        self.library.finish(self.meeting, True)
        self.library.save_notes(self.meeting, 'good notes')
        async def response(text, stage):
            return {'type':'result', 'text':'\n'.join('### ' + title + '\n- 다른 부분의 근거 [C000002]' for title in ('요약','주요 논의','결정 사항','할 일','미정 사항'))}
        self.backend.summarize = response
        with self.assertRaises(LibraryError):
            await generate_notes(self.library, self.backend, self.meeting)
        self.assertEqual(self.library.get(self.meeting)['notes'], 'good notes')

    async def test_casefold_search_and_secure_deletion(self):
        marker = 'unique_private_transcript_403e7f8b'
        self.add('ОБСУЖДЕНИЕ ПРОЕКТА ' + marker)
        self.library.finish(self.meeting, True)
        self.assertEqual(len(self.library.list('обсуждение проекта')), 1)
        self.assertEqual(self.library.db.execute('PRAGMA secure_delete').fetchone()[0], 1)
        self.assertTrue(self.library.db.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='captions_meeting'").fetchone())
        self.library.delete(self.meeting)
        self.assertNotIn(marker.encode(), self.path.read_bytes())

    async def test_nested_task_and_wrapped_paragraph_share_block_evidence(self):
        text = """### 요약
영어 소개 문구를 준비하며
수요일까지 초안을 작성한다. [C000015]

### 주요 논의
* 영어 소개 문구를 준비한다. [C000015]

### 결정 사항
* 확인된 결정 사항 없음

### 할 일
* 영어 소개 문구 초안 작성
    * 담당자: 미정
    * 기한: 수요일
    * 근거: [C000015]

### 미정 사항
* 담당자는 미정이다. [C000015]
"""
        validate_notes(text, {'C000015'})
        with self.assertRaises(LibraryError):
            validate_notes(text.replace('    * 근거: [C000015]', ''), {'C000015'})
        with self.assertRaises(LibraryError):
            validate_notes(text + '\n* 인용 없는 별도 결정', {'C000015'})

    async def test_reducer_separator_never_exceeds_bound(self):
        for size in (5999, 6000):
            groups = reduce_groups(['a' * size + '\n\n', 'b' * 10, 'c' * 10])
            self.assertTrue(all(len(group) <= SUMMARY_LIMIT for group in groups))
            self.assertEqual(groups[0], 'a' * size)
            self.assertEqual(groups[1], 'b' * 10 + '\n\n' + 'c' * 10)

    async def test_mutable_draft_not_promoted_by_asr_error(self):
        self.library.event(self.meeting, event('caption.final', text='mutable draft', translation='old', status='asr_error'))
        self.library.finish(self.meeting, True)
        self.assertEqual(self.library.get(self.meeting)['captions'][0]['text'], '')
        with self.assertRaises(LibraryError):
            await generate_notes(self.library, self.backend, self.meeting)


class LibraryApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = MeetingLibrary(Path(self.tmp.name) / 'library' / 'meetings.sqlite3')
        self.backend = NotesBackend()
        self.app = CaptionServer(self.backend, 'a' * 32, library=self.library)
        self.server = await serve(self.app.handle, '127.0.0.1', 0, process_request=self.app.http)
        self.url = f'ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}'
        self.headers = {'Authorization': 'Bearer ' + 'a' * 32}
        self.library.begin('saved', 'session', ['ko', 'en'])
        self.library.event('saved', event('source.final', text='회의를 다음 주에 재개한다.'))
        self.library.event('saved', event('caption.final', translation='Resume next week', status='ok'))
        self.library.finish('saved', True)

    async def asyncTearDown(self):
        self.backend.release.set()
        self.server.close()
        await self.server.wait_closed()
        self.library.close()
        self.tmp.cleanup()

    async def request(self, **payload):
        async with connect(self.url + '/library', additional_headers=self.headers) as ws:
            await ws.send(json.dumps(payload))
            return json.loads(await ws.recv())

    async def test_auth_read_generation_and_edits(self):
        with self.assertRaises(InvalidStatus):
            async with connect(self.url + '/library'):
                pass
        self.assertTrue((await self.request(op='list'))['ok'])
        response = await self.request(op='generate', meeting_id='saved')
        self.assertIn('### 요약', response['result']['notes'])
        self.assertTrue((await self.request(op='save_notes', meeting_id='saved', notes='편집본'))['ok'])
        self.assertEqual((await self.request(op='get', meeting_id='saved'))['result']['notes'], '편집본')
        self.assertTrue((await self.request(op='delete', meeting_id='saved'))['result']['deleted'])

    async def test_active_live_session_allows_reads_but_rejects_mutations(self):
        async with connect(self.url + '/ws', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'type':'start', 'languages':['ko','en'], 'sources':{'mic':'ko','system':'en'}, 'save_transcript':True, 'meeting_id':'live'}))
            while True:
                message = json.loads(await ws.recv())
                if message['type'] == 'session.ready':
                    self.assertEqual(message['meeting_id'], 'live')
                    break
            self.assertTrue((await self.request(op='list'))['ok'])
            for op in ('generate', 'delete', 'save_notes'):
                response = await self.request(op=op, meeting_id='saved', notes='edit')
                self.assertFalse(response['ok'])
            await ws.send(json.dumps({'type':'stop'}))
            while json.loads(await ws.recv())['type'] != 'session.finished':
                pass
        await asyncio.sleep(.03)
        self.assertEqual(self.library.get('live')['status'], 'completed')

    async def test_disconnect_cancels_summary_and_releases_gate(self):
        self.backend.block = True
        async with connect(self.url + '/library', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'op':'generate', 'meeting_id':'saved'}))
            await asyncio.wait_for(self.backend.entered.wait(), 1)
            self.assertTrue(self.app.busy)
            self.assertTrue((await self.request(op='list'))['ok'])
            self.assertFalse((await self.request(op='generate', meeting_id='saved'))['ok'])
            async with connect(self.url + '/ws', additional_headers=self.headers) as live:
                busy = json.loads(await live.recv())
                self.assertEqual(busy['type'], 'server.busy')
                self.assertEqual(busy['reason'], 'summary')
        for _ in range(100):
            if not self.app.busy:
                break
            await asyncio.sleep(.01)
        self.assertFalse(self.app.busy)
        self.assertTrue(self.backend.cancelled)
        self.assertIsNone(self.library.get('saved')['notes'])

    async def test_storage_failure_is_visible_and_preserves_live_server(self):
        original_event = self.library.event
        def fail(*args):
            raise OSError('disk unavailable')
        self.library.event = fail
        async with connect(self.url + '/ws', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'type':'start', 'languages':['ko','en'], 'sources':{'mic':'ko','system':'en'}, 'save_transcript':True, 'meeting_id':'failed'}))
            seen = []
            while not any(item['type'] == 'session.ready' for item in seen):
                seen.append(json.loads(await ws.recv()))
            self.assertTrue(any(item['type'] == 'storage.error' for item in seen))
            await ws.send(json.dumps({'type':'stop'}))
            while json.loads(await ws.recv())['type'] != 'session.finished':
                pass
        self.library.event = original_event
        await until(lambda:not self.app.busy)
        self.assertFalse(self.app.busy)
        self.assertEqual(self.library.get('failed')['status'], 'interrupted')
        self.assertTrue(any('저장에 실패' in notice for notice in self.library.get('failed')['notices']))

    async def test_saving_is_opt_in(self):
        async with connect(self.url + '/ws', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'type':'start', 'languages':['ko','en'], 'sources':{'mic':'ko','system':'en'}}))
            while True:
                message = json.loads(await ws.recv())
                if message['type'] == 'session.ready':
                    self.assertNotIn('meeting_id', message)
                    break
            await ws.send(json.dumps({'type':'stop'}))
            while json.loads(await ws.recv())['type'] != 'session.finished':
                pass
        self.assertEqual(len(self.library.list()), 1)


class ActorSocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.entered, self.release = threading.Event(), threading.Event()
        parent = self
        class SlowStore(MeetingLibrary):
            def event(self, meeting_id, event):
                if event['type'] == 'caption.started':
                    parent.entered.set()
                    if not parent.release.wait(3):
                        raise OSError('test storage wait timed out')
                return super().event(meeting_id, event)
        self.library = await SerializedMeetingLibrary.create(Path(self.tmp.name) / 'db' / 'meetings.sqlite3', store_factory=SlowStore)
        self.backend = FakeModels()
        self.app = CaptionServer(self.backend, 'a' * 32, library=self.library)
        self.server = await serve(self.app.handle, '127.0.0.1', 0, process_request=self.app.http)
        self.url = f'ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}'
        self.headers = {'Authorization': 'Bearer ' + 'a' * 32}

    async def asyncTearDown(self):
        self.release.set()
        self.server.close()
        await self.server.wait_closed()
        await self.library.close()
        self.tmp.cleanup()

    async def test_slow_storage_does_not_block_audio_ping_and_actual_final_archive(self):
        async with connect(self.url + '/ws', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'meeting_id':'audio'}))
            while json.loads(await ws.recv())['type'] != 'session.ready':
                pass
            for sequence in range(4):
                await ws.send(json.dumps(packet(sequence, sequence * 1600)))
            await ws.send(json.dumps({'type':'flush'}))
            await ws.send(json.dumps({'type':'ping'}))
            received = []
            async def consume():
                while not (any(e['type']=='pong' for e in received) and any(e['type']=='caption.final' for e in received)):
                    received.append(json.loads(await ws.recv()))
            await asyncio.wait_for(consume(), .5)
            self.assertTrue(self.entered.is_set())
            self.assertFalse(self.release.is_set())
            self.assertTrue(any(e['type']=='source.final' for e in received))
            self.release.set()
            await ws.send(json.dumps({'type':'stop'}))
            while json.loads(await ws.recv())['type'] != 'session.finished':
                pass
        # Read queues behind all event writes and close's finish; wait only for its
        # serial gate to settle, not a guessed disk timing.
        for _ in range(100):
            if not self.app.busy:
                break
            await asyncio.sleep(.005)
        async with connect(self.url + '/library', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'op':'get','meeting_id':'audio'}))
            response = json.loads(await ws.recv())
        detail = response['result']
        self.assertEqual(detail['status'], 'completed')
        self.assertEqual(detail['caption_count'], 1)
        caption = detail['captions'][0]
        self.assertTrue(caption['text'].startswith('hello stable sentence'))
        self.assertEqual(caption['translation'], 'one two three')
        self.assertEqual((caption['source'],caption['language'],caption['target_language']), ('mic','ko','en'))
        self.assertEqual((caption['start_sample'],caption['end_sample'],caption['status']), (0,6400,'ok'))

    async def test_storage_write_queue_is_bounded_and_drain_preserves_order(self):
        self.library.write_limit = 1
        await storage_call(self.library, 'begin', 'bounded', 'session', ['ko','en'])
        failures = []
        self.library.offer_event('bounded', event('caption.started'), lambda: failures.append(True))
        with self.assertRaises(LibraryError):
            self.library.offer_event('bounded', event('source.final', text='second'), lambda: failures.append(True))
        self.release.set()
        await self.library.drain()
        self.assertEqual(failures, [])
        self.library.offer_event('bounded', event('source.final', text='saved'), lambda: failures.append(True))
        # get is serialized after the queued final source, even without manual drain.
        detail = await storage_call(self.library, 'get', 'bounded')
        self.assertEqual(detail['captions'][0]['text'], 'saved')

    async def test_cancelled_commit_drains_and_restores_previous_notes_before_gate_release(self):
        # Cover both SQL NULL and an existing good document. The save starts on
        # the worker, cancellation arrives, then that otherwise uncancellable
        # commit is released and compensated before generation can finish.
        self.release.set()
        for index, previous in enumerate((None, 'previous good notes')):
            meeting_id = f'cancel-{index}'
            await storage_call(self.library, 'begin', meeting_id, f'session-{index}', ['ko','en'])
            await storage_call(self.library, 'event', meeting_id, {**event('source.final', text='확정 원문'), 'session_id': f'session-{index}'})
            await storage_call(self.library, 'event', meeting_id, {**event('caption.final', translation='final', status='ok'), 'session_id':f'session-{index}'})
            await storage_call(self.library, 'finish', meeting_id, True)
            await storage_call(self.library, 'restore_notes', meeting_id, previous)
            commit_entered, commit_release = threading.Event(), threading.Event()
            def install():
                original = self.library.store.save_generated_notes
                def blocked_save(*args):
                    commit_entered.set()
                    if not commit_release.wait(3):
                        raise OSError('test commit wait timed out')
                    return original(*args)
                self.library.store.save_generated_notes = blocked_save
                return original
            original = await self.library.loop.run_in_executor(self.library.executor, install)
            backend = NotesBackend()
            self.app.backend = backend
            async with connect(self.url + '/library', additional_headers=self.headers) as ws:
                await ws.send(json.dumps({'op':'generate','meeting_id':meeting_id}))
                for _ in range(200):
                    if commit_entered.is_set():
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(commit_entered.is_set())
                self.assertTrue(self.app.busy)
            await asyncio.sleep(.02)
            self.assertTrue(self.app.busy, 'cancelled waiter must drain the live commit')
            commit_release.set()
            for _ in range(200):
                if not self.app.busy:
                    break
                await asyncio.sleep(.005)
            self.assertFalse(self.app.busy)
            detail = await storage_call(self.library, 'get', meeting_id)
            self.assertEqual(detail['notes'], previous)
            await self.library.loop.run_in_executor(self.library.executor, setattr, self.library.store, 'save_notes', original)

    async def test_finish_storage_failure_is_delivered_before_terminal_event(self):
        def fail_finish(*args):
            raise OSError('private disk failure')
        # Replace the method on the storage worker, never access its connection here.
        await self.library.loop.run_in_executor(self.library.executor, setattr, self.library.store, 'finish', fail_finish)
        async with connect(self.url + '/ws', additional_headers=self.headers) as ws:
            await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'meeting_id':'finish-fails'}))
            while json.loads(await ws.recv())['type'] != 'session.ready':
                pass
            await ws.send(json.dumps({'type':'stop'}))
            received = []
            while 'session.finished' not in received:
                received.append(json.loads(await ws.recv())['type'])
            self.assertIn('storage.error', received)
            self.assertLess(received.index('storage.error'), received.index('session.finished'))

    async def test_missing_archive_still_starts_live_and_does_not_ack_saving(self):
        self.app.library = None
        for save in (False, True):
            async with connect(self.url + '/ws', additional_headers=self.headers) as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':save}))
                received = []
                while not any(e['type']=='session.ready' for e in received):
                    received.append(json.loads(await ws.recv()))
                ready = next(e for e in received if e['type']=='session.ready')
                self.assertNotIn('meeting_id', ready)
                self.assertEqual(any(e['type']=='storage.error' for e in received), save)
                await ws.send(json.dumps({'type':'stop'}))
                while json.loads(await ws.recv())['type'] != 'session.finished':
                    pass
            for _ in range(100):
                if not self.app.busy:
                    break
                await asyncio.sleep(.005)


if __name__ == '__main__':
    unittest.main()
