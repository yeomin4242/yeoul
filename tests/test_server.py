import asyncio
import base64
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

import numpy as np
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus, ConnectionClosed

from server.transport.app import CaptionServer, Outbox, read_token
from server.pipeline.session import Session, Caption, Job, Mailbox, StreamingPolicy, stable_prefix


class StartupTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_startup_oserror_is_not_a_storage_failure(self):
        from types import SimpleNamespace
        class Connection:
            request = SimpleNamespace(path='/ws')
            def __init__(self):self.sent=[];self.closed=None
            async def recv(self):
                return json.dumps({'type':'start','languages':['ko','en'],
                                   'sources':{'mic':'ko','system':'en'}})
            async def send(self, value):self.sent.append(json.loads(value))
            async def close(self, code, reason):self.closed=code
        for stage in ('prepare', 'prefixes'):
            with self.subTest(stage=stage):
                class FailingModels(FakeModels):
                    async def prepare(self, languages):
                        if stage=='prepare':raise OSError('PRIVATE_MODEL_PATH')
                        return await super().prepare(languages)
                    async def prepare_translation_prefixes(self, *args, **kwargs):
                        raise OSError('PRIVATE_MODEL_PATH')
                app=CaptionServer(FailingModels(), 'a'*32);connection=Connection()
                await app.handle(connection)
                self.assertEqual(connection.closed, 1011)
                self.assertIn('server.error',[e['type'] for e in connection.sent])
                self.assertNotIn('storage.error',[e['type'] for e in connection.sent])
                self.assertNotIn('PRIVATE_MODEL_PATH',json.dumps(connection.sent))
                self.assertFalse(app.busy)

    async def test_missing_start_is_a_protocol_timeout_not_a_storage_failure(self):
        from types import SimpleNamespace
        class TimedOutConnection:
            request = SimpleNamespace(path='/ws')
            def __init__(self, error):
                self.sent = []
                self.closed = None
                self.error = error
            async def recv(self):
                # asyncio.wait_for raises this same exception at its deadline.
                raise self.error
            async def send(self, value):
                self.sent.append(json.loads(value))
            async def close(self, code, reason):
                self.closed = code
        for error, kind, code in [(asyncio.TimeoutError(), 'protocol.error', 1008),
                                  (OSError('synthetic storage failure'), 'storage.error', 1011)]:
            with self.subTest(kind=kind):
                connection = TimedOutConnection(error)
                app = CaptionServer(FakeModels(), 'a' * 32)
                await app.handle(connection)
                self.assertEqual([e['type'] for e in connection.sent], [kind])
                self.assertEqual(connection.closed, code)
                self.assertFalse(app.busy)
                self.assertIsNone(app.live_session)


class FakeModels:
    policy = {'ko': 'whisper', 'en': 'whisper', 'km': 'omni', 'bn': 'omni'}
    def __init__(self):
        self.calls = []
        self.cancelled = []
        self.delay = .003

    async def prepare(self, languages):
        return {'qwen': {}, 'whisper': {}}

    async def recognize(self, job):
        await asyncio.sleep(self.delay)
        self.calls.append(('asr', job))
        return {'type': 'result', 'text': f'hello stable sentence {len(job.audio)}'}

    async def translate(self, job, callback):
        self.calls.append(('translation', job))
        for piece in ('one ', 'two ', 'three'):
            await asyncio.sleep(.02)
            if job.cancel.is_set():
                self.cancelled.append(job)
                return {'type': 'cancelled', 'generation_tokens': 1}
            callback({'text_delta': piece})
        return {'type': 'result', 'text': 'one two three'}


def packet(seq, start, frames=1600, source='mic', silence=False):
    wave = np.zeros(frames, dtype='<i2') if silence else np.full(frames, 4000, dtype='<i2')
    return {'type': 'audio', 'source': source, 'seq': seq, 'sample_start': start,
            'pcm16': base64.b64encode(wave.tobytes()).decode()}


async def until(predicate, seconds=2):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('condition timed out')
        await asyncio.sleep(.002)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = FakeModels()
        self.events = []
        self.session = Session(self.backend, ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, self.events.append)

    async def asyncTearDown(self):
        await self.session.close()

    async def test_final_is_immutable_against_late_asr_and_delta(self):
        session = self.session
        caption = Caption('mic', 'ko', 'en', 0)
        session.captions[caption.identity] = caption
        old = Job(caption, 1, False, text='old')
        caption.desired = old
        caption.text = 'final source'
        caption.translation = 'final translation'
        session.finish(caption)
        snapshot = dict(self.events[-1])
        session.delta(old, {'text_delta': 'stale'})
        session.finish(caption, 'error')
        session.schedule_asr(caption, b'\0\0' * 1000, False)
        session.schedule_translation(caption, 'late final', True)
        await asyncio.sleep(.05)
        self.assertEqual(self.events[-1], snapshot)
        self.assertEqual(caption.text, 'final source')
        self.assertEqual(caption.translation, 'final translation')

    async def test_partial_streams_during_speech_before_endpoint(self):
        s = self.session
        s.audio(packet(0, 0, 9600))
        await until(lambda: any(e['type'] == 'source.partial' for e in self.events))
        first = next(e for e in self.events if e['type'] == 'source.partial')
        self.assertEqual(first['end_sample'], 9600)
        self.assertIsNotNone(s.sources['mic'].caption)
        self.assertFalse(any(e['type'] == 'source.final' for e in self.events))
        s.audio(packet(1, 9600, 6400))
        await until(lambda: sum(e['type'] == 'source.partial' for e in self.events) == 2)
        latest = [e for e in self.events if e['type'] == 'source.partial'][-1]
        self.assertEqual(latest['utterance_id'], first['utterance_id'])
        self.assertEqual(latest['end_sample'], 16000)
        self.assertGreater(latest['source_revision'], first['source_revision'])

    async def test_slow_model_backs_off_drafts_without_losing_final_audio(self):
        s = self.session
        s.audio(packet(0, 0, 9600))
        await until(lambda: s.active_asr is None and any(e['type'] == 'source.partial' for e in self.events))
        s.asr_seconds['whisper'] = 2
        s.audio(packet(1, 9600, 16000))
        await asyncio.sleep(.02)
        self.assertEqual(sum(e['type'] == 'source.partial' for e in self.events), 1)
        s.audio(packet(2, 25600, 8000))
        await until(lambda: sum(e['type'] == 'source.partial' for e in self.events) == 2)
        await s.stop()
        finals = [job for kind, job in self.backend.calls if kind == 'asr' and job.final]
        self.assertEqual(sum(len(job.audio) // 2 for job in finals), 33600)
        self.assertTrue(any(e['type'] == 'caption.final' for e in self.events))

    async def test_balanced_profile_preserves_previous_cadence(self):
        s = self.session
        s.streaming = StreamingPolicy.profile('balanced')
        s.audio(packet(0, 0, 9600))
        await asyncio.sleep(.02)
        self.assertFalse(any(e['type'] == 'source.partial' for e in self.events))
        s.audio(packet(1, 9600, 6400))
        await until(lambda: any(e['type'] == 'source.partial' for e in self.events))
        self.assertEqual(next(e['end_sample'] for e in self.events if e['type'] == 'source.partial'), 16000)

    async def test_new_snapshot_actually_cancels_generation_then_final_locks(self):
        s = self.session
        caption = Caption('mic', 'ko', 'en', 0)
        s.captions[caption.identity] = caption
        s.schedule_translation(caption, 'old stable sentence', False)
        await until(lambda: s.active_translation is not None)
        old = caption.desired
        caption.source_final = True
        caption.text = 'new final sentence'
        s.schedule_translation(caption, caption.text, True)
        await until(lambda: caption.locked)
        self.assertTrue(old.cancel.is_set())
        self.assertIn(old, self.backend.cancelled)
        final_index = next(i for i, e in enumerate(self.events) if e['type'] == 'caption.final')
        self.assertFalse(any(e['type'] == 'translation.delta' for e in self.events[final_index + 1:]))
        self.assertEqual(self.events[final_index]['text'], 'new final sentence')
        self.assertTrue(any(e['type'] == 'translation.cancelled' for e in self.events))

    async def test_new_partial_never_cancels_an_accepted_final(self):
        s = self.session
        first, second = Caption('mic', 'ko', 'en', 0), Caption('system', 'en', 'ko', 0)
        s.schedule_translation(first, 'final', True)
        await until(lambda: s.active_translation is not None)
        final_job = first.desired
        s.schedule_translation(second, 'draft', False)
        await until(lambda: first.locked)
        self.assertFalse(final_job.cancel.is_set())

    async def test_completed_identical_draft_promotes_without_repeat_inference(self):
        s = self.session
        caption = Caption('mic', 'ko', 'en', 0)
        s.schedule_translation(caption, 'same text', False)
        await until(lambda: caption.desired.completed)
        count = len(self.backend.calls)
        caption.source_final = True
        s.schedule_translation(caption, 'same text', True)
        self.assertTrue(caption.locked)
        self.assertEqual(len(self.backend.calls), count)

    async def test_gap_duplicate_pause_and_silence_endpoint(self):
        s = self.session
        s.audio(packet(0, 0))
        s.audio(packet(0, 0))
        s.audio(packet(1, 3200))
        self.assertTrue(any(e['type'] == 'audio.gap' and e['missing_frames'] == 1600 for e in self.events))
        self.assertEqual(sum(e['type'] == 'audio.duplicate' for e in self.events), 1)
        s.audio(packet(2, 4800))
        for i in range(3, 6):
            s.audio(packet(i, (i + 1) * 1600, silence=True))
        self.assertIsNotNone(s.sources['mic'].caption, 'A 300ms pause must not prematurely finish the utterance')
        for i in range(6, 11):
            s.audio(packet(i, (i + 1) * 1600, silence=True))
        await until(lambda: any(e['type'] == 'caption.final' and e['status'] == 'ok' for e in self.events))
        s.pause()
        with self.assertRaises(ValueError):
            s.audio(packet(11, 19200))
        s.resume()
        with self.assertRaises(ValueError):
            s.audio(packet(12, 0))

    async def test_segment_bound_keeps_every_frame(self):
        s = self.session
        # Deliberately non-aligned network packet sizes.
        total = 330000
        start = seq = 0
        while start < total:
            frames = min(1337, total - start)
            s.audio(packet(seq, start, frames))
            start += frames
            seq += 1
        s.flush()
        await s.stop()
        finals = [job for kind, job in self.backend.calls if kind == 'asr' and job.final]
        self.assertEqual(sum(len(job.audio) // 2 for job in finals), total)
        self.assertTrue(all(len(job.audio) <= 640000 for job in finals))

    async def test_invalid_frames_do_not_advance_sequence(self):
        for value in (packet(True, 0), packet(0, -1), {**packet(0, 0), 'pcm16': '###'},
                      {**packet(0, 0), 'pcm16': 'AA=='}, packet(0, 0, 16001)):
            with self.assertRaises(ValueError):
                self.session.audio(value)
        self.assertEqual(self.session.sources['mic'].seq, -1)

    async def test_disconnect_cancels_and_drains_active_work(self):
        caption = Caption('mic', 'ko', 'en', 0)
        self.session.schedule_translation(caption, 'active', False)
        await until(lambda: self.session.active_translation is not None)
        job = caption.desired
        await self.session.close()
        self.assertIn(job, self.backend.cancelled)
        self.assertTrue(all(task.done() for task in self.session.tasks))
        before = len(self.events)
        self.session.delta(job, {'text_delta': 'late'})
        self.assertEqual(len(self.events), before)


class QueueTests(unittest.TestCase):
    def test_latest_only_bounded_partials_and_final_priority(self):
        box = Mailbox()
        for i in range(50):
            for source in ('mic', 'system'):
                box.offer(Job(Caption(source, 'ko', 'en', 0), i, False))
        self.assertEqual(len(box.partials), 2)
        for i in range(8):
            self.assertTrue(box.offer(Job(Caption('mic', 'ko', 'en', i), i, True)))
        self.assertFalse(box.offer(Job(Caption('mic', 'ko', 'en', 9), 9, True)))
        self.assertEqual(len(box.finals), 8)

    def test_older_final_preserves_newer_caption_partial_on_same_input(self):
        box=Mailbox()
        older=Caption('system','ko','en',0)
        newer=Caption('system','ko','en',16000)
        pending=Job(newer,1,False)
        final=Job(older,2,True)
        box.offer(pending);box.offer(final)
        self.assertIs(box.partials.get('system'),pending)
        self.assertFalse(pending.cancel.is_set())
        self.assertIs(box.finals[0],final)

    def test_final_discards_only_its_own_pending_draft(self):
        box=Mailbox();caption=Caption('mic','ko','en',0);pending=Job(caption,1,False)
        box.offer(pending);box.offer(Job(caption,2,True))
        self.assertNotIn('mic',box.partials)

    def test_stable_prefix_respects_unicode_graphemes(self):
        self.assertEqual(stable_prefix('hello there', 'hello then'), 'hello')
        self.assertEqual(stable_prefix('កម្ពុជាអ', 'កម្ពុជាប', 'km'), 'កម្ពុជា')
        self.assertEqual(stable_prefix('translating', 'translation'), '')
        self.assertNotIn('\u0301', stable_prefix('a\u0301', 'a\u0300'))

    def test_token_is_private_and_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'token'
            value = read_token(path)
            self.assertEqual(value, read_token(path))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class SocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = FakeModels()
        self.app = CaptionServer(self.backend, 'x' * 40)
        self.server = await serve(self.app.handle, '127.0.0.1', 0, process_request=self.app.http, max_size=65536)
        port = self.server.sockets[0].getsockname()[1]
        self.uri = f'ws://127.0.0.1:{port}/ws'

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def start(self):
        ws = await connect(self.uri, additional_headers={'Authorization': 'Bearer ' + 'x' * 40})
        await ws.send(json.dumps({'type': 'start', 'languages': ['ko', 'en'], 'sources': {'mic': 'ko', 'system': 'en'}}))
        while json.loads(await ws.recv())['type'] != 'session.ready':
            pass
        return ws

    async def test_auth_busy_and_live_final_over_real_socket(self):
        with self.assertRaises(InvalidStatus):
            await connect(self.uri)
        prev_max = self.app.sessions.max_sessions
        self.app.sessions.max_sessions = 1
        try:
            ws = await self.start()
            second = await connect(self.uri, additional_headers={'Authorization': 'Bearer ' + 'x' * 40})
            with self.assertRaises(ConnectionClosed):
                await second.recv()
            self.assertEqual(second.close_code, 1013)
        finally:
            self.app.sessions.max_sessions = prev_max
        await ws.send(json.dumps(packet(0, 0, 8000)))
        await ws.send(json.dumps({'type': 'stop'}))
        events = []
        async for raw in ws:
            events.append(json.loads(raw))
        self.assertTrue(any(e['type'] == 'caption.final' for e in events))
        self.assertEqual(events[-1]['type'], 'session.finished')
        self.assertEqual([e['event_seq'] for e in events], sorted(e['event_seq'] for e in events))
        await until(lambda: not self.app.busy)
        next_ws = await self.start()
        await next_ws.close()

    async def test_protocol_error_does_not_kill_valid_session(self):
        ws = await self.start()
        await ws.send('[]')
        self.assertEqual(json.loads(await ws.recv())['type'], 'protocol.error')
        await ws.send(json.dumps({'type': 'ping'}))
        self.assertEqual(json.loads(await ws.recv())['type'], 'pong')
        await ws.close()


class ReviewRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_writer_failure_closes_session_and_releases_busy(self):
        class Connection:
            def __init__(self):
                self.closed = asyncio.Event()
                self.code = None
            async def recv(self):
                return json.dumps({'type': 'start', 'languages': ['ko', 'en'],
                                   'sources': {'mic': 'ko', 'system': 'en'}})
            async def send(self, raw):
                raise TimeoutError('simulated blocked transport')
            async def close(self, code, reason):
                self.code = code
                self.closed.set()
            def __aiter__(self):
                return self
            async def __anext__(self):
                await self.closed.wait()
                raise StopAsyncIteration
        backend = FakeModels()
        app, connection = CaptionServer(backend, 'x' * 40), Connection()
        await asyncio.wait_for(app.handle(connection), 1)
        self.assertEqual(connection.code, 1013)
        self.assertFalse(app.busy)
        self.assertEqual(backend.calls, [])

    async def test_outbox_coalesces_drafts_and_fails_explicitly_for_reliable_backlog(self):
        class Connection:
            closed = False
            async def close(self, code, reason):
                self.closed = code
        connection = Connection()
        outbox = Outbox(connection, limit=2)
        outbox.emit({'type': 'source.partial'})
        outbox.emit({'type': 'caption.final', 'utterance_id': 'one'})
        outbox.emit({'type': 'caption.final', 'utterance_id': 'two'})
        self.assertEqual([e['utterance_id'] for e in outbox.items], ['one', 'two'])
        outbox.emit({'type': 'caption.final', 'utterance_id': 'three'})
        await until(lambda: connection.closed)
        self.assertEqual(connection.closed, 1013)
        self.assertTrue(outbox.failed)

    async def test_empty_asr_finishes_without_translation(self):
        class Empty(FakeModels):
            async def recognize(self, job):
                return {'type': 'result', 'text': ''}
        backend, events = Empty(), []
        s = Session(backend, ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, events.append)
        try:
            s.audio(packet(0, 0, 8000))
            await s.stop()
            self.assertTrue(any(e['type'] == 'caption.final' and e['status'] == 'empty_asr' for e in events))
            self.assertFalse(any(kind == 'translation' for kind, _ in backend.calls))
        finally:
            await s.close()

    async def test_outbox_preserves_final_when_part_snapshots_fill_backlog(self):
        class Connection:
            closed = False
            async def close(self, code, reason):
                self.closed = code
        connection = Connection()
        outbox = Outbox(connection, limit=3)
        outbox.emit({'type': 'source.final', 'utterance_id': 'one'})
        outbox.emit({'type': 'translation.part_delta', 'part_index': 0, 'text': '헬'})
        outbox.emit({'type': 'translation.part_delta', 'part_index': 0, 'text': '헬로'})
        outbox.emit({'type': 'translation.part_delta', 'part_index': 1, 'text': '안녕'})
        outbox.emit({'type': 'caption.final', 'utterance_id': 'one', 'parts': [
            {'translation': '헬로'}, {'translation': '안녕'}]})
        self.assertFalse(outbox.failed)
        self.assertFalse(connection.closed)
        self.assertEqual([event['type'] for event in outbox.items], [
            'source.final', 'translation.part_delta', 'caption.final'])
        self.assertEqual(outbox.items[-1]['parts'][0]['translation'], '헬로')

    async def test_outbox_drain_waits_for_inflight_send(self):
        gate = asyncio.Event()
        class Connection:
            async def send(self, value):
                await gate.wait()
        outbox = Outbox(Connection())
        outbox.emit({'type': 'session.finished'})
        writer = asyncio.create_task(outbox.run())
        await until(lambda: outbox.sending)
        drain = asyncio.create_task(outbox.drain())
        await asyncio.sleep(.02)
        self.assertFalse(drain.done())
        gate.set()
        await drain
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)

    async def test_source_result_reports_snapshot_endpoint(self):
        backend, events = FakeModels(), []
        backend.delay = .05
        s = Session(backend, ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, events.append)
        try:
            s.audio(packet(0, 0, 16000))
            await until(lambda: s.active_asr is not None)
            s.audio(packet(1, 16000, 16000))
            await until(lambda: any(e['type'] == 'source.partial' for e in events))
            event = next(e for e in events if e['type'] == 'source.partial')
            self.assertEqual(event['end_sample'], 16000)
        finally:
            await s.close()

    async def test_started_ranges_valid_after_leading_silence(self):
        events = []
        s = Session(FakeModels(), ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, events.append)
        try:
            s.audio(packet(0, 0, 12800, silence=True))
            s.audio(packet(1, 12800))
            started = next(e for e in events if e['type'] == 'caption.started')
            self.assertGreaterEqual(started['end_sample'], started['start_sample'])
        finally:
            await s.close()

    async def test_vad_independent_of_packet_size(self):
        async def replay(size):
            events = []
            s = Session(FakeModels(), ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, events.append)
            raw = np.full(2400, 4000, dtype='<i2').tobytes() + b'\0\0' * 9600
            try:
                for seq, offset in enumerate(range(0, len(raw), size * 2)):
                    s.audio({'source': 'mic', 'seq': seq, 'sample_start': offset // 2,
                             'pcm16': base64.b64encode(raw[offset:offset + size * 2]).decode()})
                await s.stop()
                return [(e['start_sample'], e['end_sample'], e['status']) for e in events if e['type'] == 'caption.final']
            finally:
                await s.close()
        self.assertEqual(await replay(12000), await replay(800))
        self.assertEqual(await replay(1337), await replay(800))

    async def test_expired_draft_does_not_expire_fresh_final(self):
        s = Session(FakeModels(), ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, lambda _: None)
        try:
            c = Caption('mic', 'ko', 'en', 0)
            s.schedule_translation(c, 'matching', False)
            old = c.desired
            old.created -= 25
            await until(lambda: old.cancel.is_set())
            c.source_final = True
            s.schedule_translation(c, 'matching', True)
            await until(lambda: c.locked)
            self.assertEqual(c.translation, 'one two three')
        finally:
            await s.close()

    async def test_empty_translation_has_explicit_status(self):
        class Empty(FakeModels):
            async def translate(self, job, callback):
                return {'type': 'result', 'text': '  '}
        events = []
        s = Session(Empty(), ['ko', 'en'], {'mic': 'ko', 'system': 'en'}, events.append)
        try:
            c = Caption('mic', 'ko', 'en', 0, text='source')
            s.schedule_translation(c, c.text, True)
            await until(lambda: c.locked)
            self.assertEqual(events[-1]['status'], 'empty_translation')
        finally:
            await s.close()



class SourceFlushSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_flush_finalizes_only_muted_source_and_validates_input(self):
        backend = FakeModels()
        app = CaptionServer(backend, 'x' * 32)
        async with serve(app.handle, '127.0.0.1', 0, process_request=app.http) as listener:
            port = listener.sockets[0].getsockname()[1]
            async with connect(f'ws://127.0.0.1:{port}/ws', additional_headers={
                'Authorization': 'Bearer ' + 'x' * 32}) as ws:
                await ws.send(json.dumps({'type': 'start', 'languages': ['ko', 'en'],
                    'sources': {'mic': 'ko', 'system': 'en'}}))
                seen = []
                async def receive_until(kind, source=None):
                    while True:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 2))
                        seen.append(event)
                        if event['type'] == kind and (source is None or event.get('source') == source):
                            return event
                await receive_until('session.ready')
                for seq in range(5):
                    for source in ('mic', 'system'):
                        await ws.send(json.dumps(packet(seq, seq * 1600, source=source)))
                await ws.send(json.dumps({'type': 'flush', 'source': 'mic'}))
                mic = await receive_until('caption.final', 'mic')
                self.assertEqual(mic['status'], 'ok')
                self.assertEqual(mic['end_sample'], 8000)
                self.assertFalse(any(e['type'] in ('source.final', 'caption.final')
                    and e.get('source') == 'system' for e in seen))
                for seq in range(5, 7):
                    await ws.send(json.dumps(packet(seq, seq * 1600, source='system')))
                await ws.send(json.dumps({'type': 'flush', 'source': []}))
                await receive_until('protocol.error')
                await ws.send(json.dumps({'type': 'flush', 'source': 'system'}))
                system = await receive_until('caption.final', 'system')
                self.assertEqual(system['status'], 'ok')
                self.assertEqual(system['end_sample'], 11200)
                self.assertEqual(sum(e['type'] == 'caption.started' and e.get('source') == 'system'
                    for e in seen), 1)
                await ws.send(json.dumps({'type': 'stop'}))
                await receive_until('session.finished')
        await until(lambda: not app.busy)


if __name__ == '__main__':
    unittest.main()
