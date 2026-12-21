"""Transport regressions use real sockets and a throwaway serialized archive."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus

from server.transport.app import CaptionServer
from server.storage.meetings import SerializedMeetingLibrary
from tests.test_server import FakeModels, packet, until


class ApiBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = await SerializedMeetingLibrary.create(Path(self.tmp.name) / 'meetings.sqlite3')
        self.backend = FakeModels()
        self.app = CaptionServer(self.backend, 'private-api-test-token', library=self.library)
        self.server = await serve(self.app.handle, '127.0.0.1', 0, process_request=self.app.http)
        self.base = f'ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}'
        self.headers = {'Authorization': 'Bearer private-api-test-token'}

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await self.app.auto_notes.close()
        await self.app.backups.close()
        await self.library.close()
        self.tmp.cleanup()

    async def start(self):
        ws = await connect(self.base + '/ws', additional_headers=self.headers)
        await ws.send(json.dumps({'type': 'start', 'languages': ['ko', 'en'],
                                  'sources': {'mic': 'ko', 'system': 'en'}}))
        while json.loads(await asyncio.wait_for(ws.recv(), 2))['type'] != 'session.ready':
            pass
        return ws

    async def rpc(self, raw):
        async with connect(self.base + '/library', additional_headers=self.headers) as ws:
            await ws.send(raw)
            return json.loads(await asyncio.wait_for(ws.recv(), 2))

    async def request(self, op, **values):
        response = await self.rpc(json.dumps({'op': op, **values}))
        self.assertTrue(response['ok'], response)
        return response['result']

    async def seed(self, text='민수: 금요일까지 결과를 정리하겠습니다.', status='ok'):
        from tests.test_meetings import event
        await self.library.call('begin', 'saved', 'session', ['ko', 'en'])
        await self.library.call('event', 'saved', event('source.final', text=text))
        await self.library.call('event', 'saved', event('caption.final', text=text,
                                                       translation='original translation', status=status))
        await self.library.call('finish', 'saved', True)

    async def test_malformed_start_is_protocol_error_and_releases_slot(self):
        raw = '{"type":"start","extra":' + '[' * 1100 + '0' + ']' * 1100 + '}'
        async with connect(self.base + '/ws', additional_headers=self.headers) as ws:
            await ws.send(raw)
            response = json.loads(await asyncio.wait_for(ws.recv(), 2))
            self.assertEqual(response['type'], 'protocol.error')
            await ws.wait_closed()
            self.assertEqual(ws.close_code, 1008)
        await until(lambda: not self.app.busy)
        ws = await self.start()
        await ws.close()

    async def test_nonfinite_duplicate_and_deep_commands_do_not_mutate_live_state(self):
        raws = ['{"type":"pause","unused":NaN}',
                '{"type":"pause","unused":Infinity}',
                '{"type":"pause","unused":1e999}',
                '{"type":"ping","type":"pause"}',
                '{"type":"pause","extra":' + '[' * 1100 + '0' + ']' * 1100 + '}']
        ws = await self.start()
        try:
            for raw in raws:
                with self.subTest(raw=raw[:65]):
                    await ws.send(raw)
                    response = json.loads(await asyncio.wait_for(ws.recv(), 2))
                    self.assertEqual(response['type'], 'protocol.error')
                    self.assertFalse(self.app.live_session.paused)
                    await ws.send('{"type":"ping"}')
                    self.assertEqual(json.loads(await asyncio.wait_for(ws.recv(), 2))['type'], 'pong')
        finally:
            await ws.close()

    async def test_library_bad_json_is_a_format_error_and_preserves_archive(self):
        before = await self.library.call('backup_version')
        raws = ['{"op":"list","unused":NaN}',
                '{"op":"list","unused":1e999}',
                '{"op":"list","op":"catalog"}',
                '{"op":"list","extra":' + '[' * 1100 + '0' + ']' * 1100 + '}']
        for raw in raws:
            with self.subTest(raw=raw[:65]):
                response = await self.rpc(raw)
                self.assertFalse(response['ok'])
                self.assertEqual(response['error'], '기록 요청 형식이 올바르지 않습니다.')
                self.assertFalse(self.app.busy)
        self.assertEqual(before, await self.library.call('backup_version'))
        self.assertTrue((await self.rpc('{"op":"list"}'))['ok'])

    async def test_unsafe_audio_numbers_rejected_before_state_change(self):
        ws = await self.start()
        try:
            for seq, start, frames in [(2**53, 0, 1600), (0, 2**53, 1600),
                                       (0, 2**53 - 100, 1600), (0, 10**100, 1600)]:
                with self.subTest(seq=seq, start=start):
                    await ws.send(json.dumps(packet(seq, start, frames)))
                    response = json.loads(await asyncio.wait_for(ws.recv(), 2))
                    self.assertEqual(response['type'], 'protocol.error')
                    source = self.app.live_session.sources['mic']
                    self.assertEqual((source.seq, source.expected, len(source.pending)), (-1, 0, 0))
            await ws.send(json.dumps(packet(0, 0)))
            await ws.send('{"type":"ping"}')
            while json.loads(await asyncio.wait_for(ws.recv(), 2))['type'] != 'pong':
                pass
            self.assertEqual(self.app.live_session.sources['mic'].expected, 1600)
        finally:
            await ws.close()

    async def test_auth_routes_and_duplicate_headers(self):
        for route in ('/ws', '/library'):
            for headers in ({}, {'Authorization': 'Bearer wrong'},
                            [('Authorization', 'Bearer private-api-test-token'),
                             ('Authorization', 'Bearer private-api-test-token')]):
                with self.subTest(route=route, headers_count=len(headers)):
                    with self.assertRaises(InvalidStatus) as error:
                        await connect(self.base + route, additional_headers=headers)
                    self.assertEqual(error.exception.response.status_code, 401)
        self.assertTrue((await self.rpc('{"op":"list"}'))['ok'])
        self.assertFalse(self.app.busy)

    async def test_preparation_crud_and_stale_revision_over_transport(self):
        from tests.test_preparations import fields
        saved = await self.request('save_preparation', preparation_id='plan', expected_revision=0,
                                   preparation=fields(related_meeting_ids=[]))
        self.assertEqual((await self.request('preparations'))['items'][0]['id'], saved['id'])
        detail = await self.request('get_preparation', preparation_id='plan')
        self.assertFalse(detail['generation_in_progress'])
        changed = await self.request('archive_preparation', preparation_id='plan', expected_revision=1, archived=True)
        self.assertEqual((await self.request('preparations'))['items'], [])
        self.assertEqual(len((await self.request('preparations', archived=True))['items']), 1)
        stale = await self.rpc(json.dumps({'op': 'archive_preparation', 'preparation_id': 'plan',
                                          'expected_revision': 1, 'archived': False}))
        self.assertFalse(stale['ok'])
        self.assertEqual((await self.request('get_preparation', preparation_id='plan'))['revision'], changed['revision'])

    async def test_glossary_and_collection_scope_routes(self):
        from tests.test_meeting_context import TERM
        self.assertEqual((await self.request('glossary'))['revision'], 0)
        await self.request('save_glossary', expected_revision=0, entries=[TERM])
        self.assertEqual((await self.request('glossary'))['entries'][0]['term'], TERM['term'])
        await self.seed('deadline Friday')
        scope = await self.request('collection_scope', selector={})
        self.assertEqual(scope['meeting_count'], 1)
        self.assertEqual(scope['members'][0]['id'], 'saved')
        self.assertEqual((await self.request('collection_history', selector={}))['items'], [])
        self.assertEqual((await self.request('collection_scopes'))['items'], [])

    async def test_auto_notes_status_cancel_and_retry_routes(self):
        # Keep the automatic runner off so the returned queued state is deterministic.
        await self.app.auto_notes.close()
        await self.seed()
        await self.library.call('configure_auto_notes', 'saved', True, 'ko')
        await self.library.call('set_auto_notes_state', 'saved', 'failed')
        self.assertEqual((await self.request('auto_notes_status', meeting_id='saved'))['state'], 'failed')
        self.assertEqual((await self.request('retry_auto_notes', meeting_id='saved'))['state'], 'queued')
        self.assertEqual((await self.request('cancel_auto_notes', meeting_id='saved'))['state'], 'cancelled')

    async def test_media_read_delete_and_cross_meeting_ownership(self):
        import base64
        from tests.test_snapshots import shot
        await self.library.call('begin', 'saved', 'session', ['ko', 'en'])
        snapshot = await self.library.call('add_snapshot', 'saved', 'session', shot())
        pcm = b'\x01\x00' * 1600
        await self.library.call('recording_append', 'saved', 'session', 'mic', 0, pcm)
        await self.library.call('recording_finish', 'session', True)
        await self.library.call('finish', 'saved', True)
        image = await self.request('get_snapshot', meeting_id='saved', snapshot_id=snapshot['id'])
        self.assertTrue(image['jpeg_base64'])
        clip = await self.request('audio_clip', meeting_id='saved', track_id='session:mic', offset=0)
        self.assertEqual(base64.b64decode(clip['wav_base64'])[44:], pcm)
        for op, values in [('get_snapshot', {'snapshot_id': snapshot['id']}),
                           ('audio_clip', {'track_id': 'session:mic'})]:
            bad = await self.rpc(json.dumps({'op': op, 'meeting_id': 'other', **values}))
            self.assertFalse(bad['ok'])
        await self.request('delete_snapshot', meeting_id='saved', snapshot_id=snapshot['id'])
        await self.request('delete_recordings', meeting_id='saved')
        detail = await self.request('get', meeting_id='saved')
        self.assertEqual((detail['snapshots'], detail['recordings']), ([], []))

    async def test_note_proposal_apply_discard_and_repeated_apply(self):
        from tests.test_notes_revision import Backend
        self.app.notes_revisions.backend = Backend()
        await self.seed()
        await self.library.call('save_notes', 'saved', '# 검토\n\n## 논의\n- 금요일까지 정리한다. [C000001]')
        args = {'meeting_id': 'saved', 'expected_revision': 1, 'feedback': '할 일만 남겨줘', 'language': 'ko'}
        proposal = await self.request('revise_notes', request_id='rev-1', **args)
        await self.request('discard_notes_revision', **proposal)
        self.assertFalse(self.app.notes_revisions.proposals)
        proposal = await self.request('revise_notes', request_id='rev-2', **args)
        result = await self.request('apply_notes_revision', **proposal)
        self.assertEqual(result['notes_revision'], 2)
        repeated = await self.rpc(json.dumps({'op': 'apply_notes_revision', **proposal}))
        self.assertFalse(repeated['ok'])
        self.assertEqual((await self.request('get', meeting_id='saved'))['notes_revision'], 2)

    async def test_review_translation_preserves_final_and_offline_recovery_is_idempotent(self):
        await self.seed(status='translation_error')
        detail = await self.request('get', meeting_id='saved')
        original = detail['captions'][0]
        item = detail['review_items'][0]
        retried = await self.request('review_retry', meeting_id='saved', caption_id=original['id'], source_hash=item['source_hash'])
        self.assertEqual(retried['review_items'][0]['retry_translation'], 'one two three')
        self.assertEqual((await self.request('get', meeting_id='saved'))['captions'][0], original)
        args = {'meeting_id': 'saved', 'segment_id': 'offline-1', 'source': 'mic',
                'transcript_revision': detail['transcript_storage'].get('revision', 0),
                'language': 'ko', 'target_language': 'en', 'pcm16': packet(0, 0)['pcm16']}
        first = await self.request('recover_audio', **args)
        count = len(self.backend.calls)
        self.assertEqual(await self.request('recover_audio', **args), first)
        self.assertEqual(len(self.backend.calls), count)
        args['pcm16'] = packet(0, 0, silence=True)['pcm16']
        mismatch = await self.rpc(json.dumps({'op': 'recover_audio', **args}))
        self.assertFalse(mismatch['ok'])
