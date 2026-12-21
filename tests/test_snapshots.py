import asyncio
import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from PIL import Image
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary, LibraryError, generate_notes, validate_topic_notes
from server.intelligence.summary_prompt import summary_messages, summary_token_limit
from tests.test_meetings import NotesBackend, event


def jpeg(width=64, height=48):
    data = io.BytesIO()
    Image.new('RGB', (width, height), (0, 100, 200)).save(data, 'JPEG')
    return base64.b64encode(data.getvalue()).decode('ascii')


def shot(**values):
    return dict(capture_id=str(uuid.uuid4()), captured_at=1700000000.25, elapsed_ms=1234,
                app_name='Microsoft Teams', window_title='Screen sharing', ocr_text='Vertica PR #260 비용 $10.5',
                jpeg_base64=jpeg(), thumbnail_base64=jpeg(16, 12), width=64, height=48, **values)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'db.sqlite3'
        self.store = MeetingLibrary(self.path)
        self.store.begin('meeting', 'session', ['ko', 'en'])

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_roundtrip_idempotent_private_metadata_and_ocr_search(self):
        value = shot()
        first = self.store.add_snapshot('meeting', 'session', value)
        self.assertEqual(first['id'], self.store.add_snapshot('meeting', 'session', value)['id'])
        self.assertEqual(len(self.store.get('meeting')['snapshots']), 1)
        self.assertNotIn('jpeg_base64', json.dumps(self.store.get('meeting')))
        self.assertEqual(self.store.get_snapshot('meeting', first['id'])['jpeg_base64'], value['jpeg_base64'])
        self.assertEqual(self.store.get_snapshot('meeting', first['id'], True)['jpeg_base64'], value['thumbnail_base64'])
        self.assertEqual(len(self.store.list('vertica')), 1)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_invalid_images_metadata_and_dimensions_are_not_saved(self):
        for change in ({'jpeg_base64':'/9j/2Q=='}, {'thumbnail_base64':'not JPEG'},
                       {'width':128}, {'width':True}, {'ocr_text':'x'*20001},
                       {'app_name':'x'*129}, {'window_title':'x'*513}, {'elapsed_ms':-1},
                       {'captured_at':float('nan')}, {'captured_at':True}, {'capture_id':'../../tmp'},
                       {'jpeg_base64':'A'*(512*1024*4//3+10)}, {'height':999999}):
            value = shot()
            value.update(change)
            with self.subTest(change=list(change)):
                with self.assertRaises(LibraryError):
                    self.store.add_snapshot('meeting', 'session', value)
        # A valid header with truncated scan data is rejected by actual decoding.
        value = shot()
        value['jpeg_base64'] = base64.b64encode(base64.b64decode(value['jpeg_base64'])[:64]+b'\xff\xd9').decode()
        with self.assertRaises(LibraryError):
            self.store.add_snapshot('meeting', 'session', value)
        self.assertEqual(self.store.get('meeting')['snapshots'], [])

    def test_bomb_header_cannot_allocate_large_pixels(self):
        value = shot()
        data = base64.b64decode(value['jpeg_base64'])
        # Rewrite baseline SOF dimensions to 8192x8192 without allocating that image.
        marker = data.index(b'\xff\xc0')
        data = data[:marker+5] + b'\x20\x00\x20\x00' + data[marker+9:]
        value['jpeg_base64'] = base64.b64encode(data).decode()
        with self.assertRaises(LibraryError):
            self.store.add_snapshot('meeting', 'session', value)

    def test_ownership_latest_session_end_and_meeting_cascade(self):
        value = shot()
        result = self.store.add_snapshot('meeting', 'session', value)
        self.store.begin('other', 'other-session', ['ko','en'])
        with self.assertRaises(LibraryError):
            self.store.add_snapshot('other', 'other-session', value)
        for meeting in ('other', 'missing'):
            with self.assertRaises(LibraryError):
                self.store.get_snapshot(meeting, result['id'])
        with self.assertRaises(LibraryError):
            self.store.delete_snapshot('meeting', result['id'])
        self.store.finish('meeting', False)
        self.store.begin('meeting', 'new-session', ['ko','en'])
        with self.assertRaises(LibraryError):
            self.store.add_snapshot('meeting', 'session', shot())
        self.store.finish('meeting', True)
        with self.assertRaises(LibraryError):
            self.store.add_snapshot('meeting', 'new-session', shot())
        self.store.delete('meeting')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0], 0)

    def test_quota_retry_and_delete_remove_ocr_and_warn_existing_notes(self):
        value = shot()
        result = self.store.add_snapshot('meeting', 'session', value)
        with patch('server.storage.meetings.MAX_SNAPSHOTS', 1):
            self.assertEqual(self.store.add_snapshot('meeting', 'session', value)['id'], result['id'])
            with self.assertRaises(LibraryError):
                self.store.add_snapshot('meeting', 'session', shot())
        with patch('server.storage.meetings.MAX_MEETING_BYTES', 100):
            with self.assertRaises(LibraryError):
                self.store.add_snapshot('meeting', 'session', shot())
        self.store.finish('meeting', True)
        self.store.save_notes('meeting', 'Evidence [' + result['id'] + ']')
        self.store.delete_snapshot('meeting', result['id'])
        self.assertFalse(self.store.list('Vertica'))
        self.assertTrue(self.store.get('meeting')['notices'])
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],0)
        # secure_delete zeroes deleted content, including OCR and JPEG payload.
        self.assertNotIn('Vertica PR #260'.encode(), self.path.read_bytes())

    def test_detail_preview_does_not_truncate_evidence(self):
        value = shot()
        value['ocr_text'] = '가'*19999 + '끝'
        result = self.store.add_snapshot('meeting', 'session', value)
        preview = self.store.get('meeting')['snapshots'][0]
        self.assertTrue(preview['ocr_truncated'])
        self.assertEqual(len(preview['ocr_text']), 2000)
        self.assertEqual(self.store.snapshot_evidence('meeting')[0]['ocr_text'], value['ocr_text'])
        self.assertEqual(self.store.get_snapshot('meeting', result['id'])['ocr_text'], value['ocr_text'])


class TopicTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_topic_generation_preserves_c_and_s_sources_and_language(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MeetingLibrary(Path(directory)/'db')
            store.begin('meeting','session',['ko','en'])
            store.event('meeting',event('source.final',text='Keep low thinking; PR #260 latency 14.6 seconds, cost $10.5.'))
            value = shot()
            store.add_snapshot('meeting','session',value)
            store.finish('meeting', True)
            class Backend(NotesBackend):
                async def summarize(self, text, stage, style='structured', language='ko'):
                    self.calls.append((text, stage, style, language))
                    return {'type':'result','text': '# Asker token and voice testing\n\n## Voice comparison\n- Keep low thinking. [C000001]\n  - 14.6 seconds, cost $10.5. [C000001]\n- Screen text: Vertica PR #260. [S000001]\n\n## '+('Next Steps' if language=='en' else '다음 할 일')+'\n- **Check real Bengali recordings** [C000001]'}
            backend = Backend()
            for language in ('en','ko'):
                result = await generate_notes(store, backend, 'meeting','topics',language)
                self.assertIn('$10.5', result['notes'])
                self.assertIn('[S000001]', result['notes'])
                self.assertIn('SCREEN TEXT', backend.calls[-1][0])
                self.assertEqual(backend.calls[-1][2:], ('topics', language))
            store.close()

    async def test_generation_normalizes_leading_zero_spelling_but_not_unknown_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MeetingLibrary(Path(directory)/'db')
            store.begin('meeting','session',['ko','en'])
            store.event('meeting', event('source.final', text='Keep low.'))
            store.finish('meeting', True)
            class Backend(NotesBackend):
                identity = 'C0000001'
                async def summarize(self, text, stage, **kwargs):
                    return {'type':'result','text': '# Actual meeting topic\n## Thinking\n- Keep low ['+self.identity+'].\n## Next Steps\n- **Test recordings** ['+self.identity+'].'}
            backend = Backend()
            result = await generate_notes(store, backend, 'meeting', 'topics', 'en')
            self.assertIn('[C000001]', result['notes'])
            self.assertNotIn('[C0000001]', result['notes'])
            backend.identity = 'C0000002'
            with self.assertRaises(LibraryError):
                await generate_notes(store, backend, 'meeting', 'topics', 'en')
            self.assertEqual(store.get('meeting')['notes'], result['notes'])
            store.close()

    def test_topic_validation_rejects_hallucinated_uncited_empty_and_unbold_actions(self):
        valid = '# Voice testing and token costs\n## Actual topic\n- Main claim [C000001]\n  - Screen text: PR #260 [S000001]\n\n## Next Steps\n- **Upload token PR** [C000001][S000001]'
        validate_topic_notes(valid, {'C000001','S000001'}, 'en')
        for bad in (valid.replace('S000001','S999999'), valid.replace('Main claim [C000001]','Main claim').replace(' [S000001]',''),
                    valid.replace('## Actual topic\n- Main claim [C000001]\n  - Screen text: PR #260 [S000001]', '## Actual topic'),
                    valid.replace('**Upload token PR**','Upload token PR'), valid.replace('## Next Steps','## Tasks'),
                    valid+'\n## Another topic\n- Unwanted [C000001]'):
            with self.subTest(bad=bad):
                with self.assertRaises(LibraryError):
                    validate_topic_notes(bad, {'C000001','S000001'}, 'en')

    def test_real_prompt_builder_preserves_metrics_authority_and_layout(self):
        for language in ('ko','en'):
            messages = summary_messages('[C000001] 14.6 s, $10.5, PR #260\n[S000001] SCREEN TEXT proposal', 'final','topics',language)
            system = messages[0]['content']
            self.assertIn('original ASR transcript as the authority', system)
            self.assertIn('NOT evidence that anyone agreed', system)
            self.assertIn('Do not force a short final character limit',system)
            self.assertIn('## Next Steps' if language=='en' else '## 다음 할 일',system)
            self.assertIn('$10.5', messages[1]['content'])
        self.assertEqual(summary_token_limit('final','topics'),4096)
        self.assertEqual(summary_token_limit('chunk','topics'),2048)
        self.assertIn('1200 characters', summary_messages('text','chunk','topics')[0]['content'])
        with self.assertRaises(ValueError):
            summary_messages('x'*6001)


class SnapshotSocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = MeetingLibrary(Path(self.temp.name)/'db')
        self.backend = NotesBackend()
        self.app = CaptionServer(self.backend,'a'*32,library=self.store)
        self.server = await serve(self.app.handle,'127.0.0.1',0,process_request=self.app.http,max_size=2097152)
        self.url = f'ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}'
        self.headers = {'Authorization':'Bearer '+'a'*32}

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        self.store.close()
        self.temp.cleanup()

    async def request(self, **value):
        async with connect(self.url+'/library',additional_headers=self.headers) as ws:
            await ws.send(json.dumps(value))
            return json.loads(await ws.recv())

    async def receive(self, ws, kind):
        while True:
            value = json.loads(await ws.recv())
            if value['type']==kind:
                return value

    async def test_live_matching_only_pause_resume_disconnect_and_no_transcript(self):
        for save in (True, False):
            async with connect(self.url+'/ws',additional_headers=self.headers) as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':save}))
                ready = await self.receive(ws,'session.ready')
                payload = dict(op='add_snapshot',meeting_id=ready.get('meeting_id'),session_id=ready['session_id'],**shot())
                self.assertEqual((await self.request(**payload))['ok'],save)
                if save:
                    payload['session_id']='stale'
                    self.assertFalse((await self.request(**payload))['ok'])
                    payload['session_id']=ready['session_id']
                    await ws.send(json.dumps({'type':'pause'}))
                    await self.receive(ws,'session.paused')
                    self.assertFalse((await self.request(**payload))['ok'])
                    await ws.send(json.dumps({'type':'resume'}))
                    await self.receive(ws,'session.resumed')
                    self.assertTrue((await self.request(**payload))['ok'])
                await ws.send(json.dumps({'type':'stop'}))
                await self.receive(ws,'session.finished')
            await asyncio.sleep(.01)
            self.assertFalse((await self.request(**payload))['ok'])
