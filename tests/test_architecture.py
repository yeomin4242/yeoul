"""Tests for multi-session concurrency, decoupled OpenAI-compatible HTTP LLM backend, and SQLite storage migrations."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from server.translation.llm_backend import OpenAIHttpBackend
from server.transport.app import CaptionServer
from tests.test_server import FakeModels, packet, until


class MultiSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = FakeModels()
        self.token = 't' * 40
        self.app = CaptionServer(self.models, self.token, max_sessions=2)
        self.server = await serve(self.app.handle, '127.0.0.1', 0, process_request=self.app.http)
        self.port = self.server.sockets[0].getsockname()[1]
        self.ws_uri = f'ws://127.0.0.1:{self.port}/ws'
        self.lib_uri = f'ws://127.0.0.1:{self.port}/library'
        self.headers = {'Authorization': f'Bearer {self.token}'}

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def _start_live(self):
        ws = await connect(self.ws_uri, additional_headers=self.headers)
        await ws.send(json.dumps({'type': 'start', 'languages': ['ko', 'en'], 'sources': {'mic': 'ko', 'system': 'en'}}))
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if frame['type'] == 'session.ready':
                return ws, frame

    async def test_two_concurrent_live_sessions_run_and_third_hits_capacity(self):
        ws1, ready1 = await self._start_live()
        ws2, ready2 = await self._start_live()
        self.assertNotEqual(ready1['session_id'], ready2['session_id'])
        self.assertEqual(self.app.sessions.active_count, 2)

        # Capabilities reports live active_sessions and max_sessions
        async with connect(self.lib_uri, additional_headers=self.headers) as lib:
            await lib.send(json.dumps({'op': 'capabilities', 'request_id': 'cap-multi'}))
            reply = json.loads(await asyncio.wait_for(lib.recv(), 5))
            self.assertEqual(reply['result']['active_sessions'], 2)
            self.assertEqual(reply['result']['max_sessions'], 2)

        # Third concurrent session hits capacity (1013)
        ws3 = await connect(self.ws_uri, additional_headers=self.headers)
        with self.assertRaises(ConnectionClosed):
            await ws3.recv()
        self.assertEqual(ws3.close_code, 1013)

        # Both active sessions independently receive audio and finalize
        for ws in (ws1, ws2):
            await ws.send(json.dumps(packet(0, 0, 8000)))
            await ws.send(json.dumps({'type': 'stop'}))
        for ws in (ws1, ws2):
            events = [json.loads(raw) async for raw in ws]
            self.assertTrue(any(e['type'] == 'caption.final' for e in events))
            self.assertEqual(events[-1]['type'], 'session.finished')

        await until(lambda: self.app.sessions.active_count == 0)


class OpenAIHttpBackendTests(unittest.TestCase):
    def setUp(self):
        self.received_auth = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                outer.received_auth.append(self.headers.get('Authorization'))
                length = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                user_text = body['messages'][-1]['content']
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                chunks = ['<think>hidden</think>', 'Hello ', 'world']
                for idx, piece in enumerate(chunks):
                    frame = {
                        'choices': [{
                            'delta': {'content': piece},
                            'finish_reason': 'stop' if idx == len(chunks) - 1 else None,
                        }]
                    }
                    self.wfile.write(f'data: {json.dumps(frame)}\n\n'.encode('utf-8'))
                    self.wfile.flush()
                self.wfile.write(b'data: [DONE]\n\n')
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.backend = OpenAIHttpBackend(
            f'http://127.0.0.1:{self.port}',
            api_key='secret-key',
            model='qwen3.8-27b',
        )

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_streaming_strips_think_tokens_and_supports_parallel_calls(self):
        deltas = []
        payload = {
            'text': '안녕하세요',
            'language_name': 'Korean',
            'target_language_name': 'English',
            'source_language': 'ko',
            'target_language': 'en',
        }
        res = self.backend.call(payload, threading.Event(), on_delta=lambda d: deltas.append(d['text_delta']))
        self.assertEqual(res['type'], 'result')
        self.assertEqual(res['text'], 'Hello world')
        self.assertEqual(''.join(deltas), 'Hello world')
        self.assertEqual(self.received_auth[0], 'Bearer secret-key')

        # Parallel calls execute without serialization lock
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.backend.call(payload, threading.Event()), range(3)))
        self.assertTrue(all(r['type'] == 'result' and r['text'] == 'Hello world' for r in results))

    def test_cancellation_and_empty_short_circuit(self):
        cancel = threading.Event()
        cancel.set()
        cancelled = self.backend.call({'text': 'hi', 'language_name': 'English', 'target_language_name': 'Korean'}, cancel)
        self.assertEqual(cancelled['type'], 'cancelled')
        empty = self.backend.call({'text': '   ', 'language_name': 'English', 'target_language_name': 'Korean'}, threading.Event())
        self.assertTrue(empty['skipped_empty_asr'])
        prefixes = self.backend.call({'op': 'prepare_translation_prefixes', 'pairs': []}, threading.Event())
        self.assertEqual(prefixes['prepared_prefixes'], 0)


class StorageMigrationTests(unittest.TestCase):
    def test_schema_wal_fts5_triggers_and_backup_migration(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from server.storage.meetings import MeetingLibrary
        from server.storage.migrations import SCHEMA_VERSION

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / 'meetings.sqlite3'
            # Seed a synthetic v1 database (user_version == 0, no FTS5, no schema_migrations)
            raw = sqlite3.connect(db_path)
            raw.executescript('''
                CREATE TABLE meetings (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, started_at REAL NOT NULL,
                    ended_at REAL, status TEXT NOT NULL, languages TEXT NOT NULL,
                    notes TEXT, notices TEXT NOT NULL DEFAULT '[]'
                );
                INSERT INTO meetings(id, title, started_at, status, languages, notes)
                VALUES ('m-legacy', 'Tailscale Architecture Sync', 1700000000.0, 'completed', '["ko","en"]', 'Decided on WAL FTS5');
            ''')
            raw.commit()
            raw.close()

            lib = MeetingLibrary(db_path)
            try:
                bak = db_path.with_name('meetings.sqlite3.v1.bak')
                self.assertTrue(bak.is_file())
                self.assertEqual(lib.schema_version, SCHEMA_VERSION)
                self.assertEqual(lib.db.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(lib.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
                # Backfilled FTS5 finds legacy meeting
                hits = lib.db.execute("SELECT meeting_id FROM meetings_fts WHERE meetings_fts MATCH 'Tailscale'").fetchall()
                self.assertEqual([r[0] for r in hits], ['m-legacy'])
                # FTS5 triggers keep live inserts/updates synced
                lib.begin('m-new', 's-new', ['ko', 'en'], title='Quarterly Planning')
                hits2 = lib.db.execute("SELECT meeting_id FROM meetings_fts WHERE meetings_fts MATCH 'Quarterly'").fetchall()
                self.assertEqual([r[0] for r in hits2], ['m-new'])
                self.assertEqual(lib.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(lib.db.execute('PRAGMA synchronous').fetchone()[0], 1)  # NORMAL
            finally:
                lib.close()

    def test_batched_summaries_avoid_n_plus_one_queries(self):
        import tempfile
        from pathlib import Path
        from server.storage.meetings import MeetingLibrary
        from tests.test_meetings import event

        with tempfile.TemporaryDirectory() as td:
            lib = MeetingLibrary(Path(td) / 'batch.sqlite3')
            try:
                for i in range(40):
                    mid = f'm{i:02d}'
                    sid = f's{i:02d}'
                    lib.begin(mid, sid, ['ko', 'en'], title=f'Meeting {i}')
                    lib.event(mid, {**event('source.final', text=f'hello {i}'), 'session_id': sid})
                    lib.finish(mid, True)

                queries = []
                lib.db.set_trace_callback(queries.append)
                page = lib.list_page(limit=40)
                lib.db.set_trace_callback(None)

                self.assertEqual(len(page['items']), 40)
                self.assertTrue(all(item['caption_count'] == 1 for item in page['items']))
                # Previously 2*40 + 3 = 83+ queries; batched should stay well under 15.
                self.assertLess(len(queries), 15, f'Expected batched queries, saw {len(queries)}')
            finally:
                lib.close()


class CliLauncherTests(unittest.TestCase):
    def test_load_dotenv_sets_missing_keys_without_overriding_shell(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from server.cli import load_dotenv

        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / '.env'
            env_file.write_text(
                '# comment\n'
                'YEOUL_TEST_A=hello\n'
                'export YEOUL_TEST_B="quoted value"\n'
                'YEOUL_TEST_KEEP=from_file\n',
                encoding='utf-8',
            )
            with patch.dict(os.environ, {'YEOUL_TEST_KEEP': 'from_shell'}, clear=False):
                os.environ.pop('YEOUL_TEST_A', None)
                os.environ.pop('YEOUL_TEST_B', None)
                load_dotenv(env_file)
                self.assertEqual(os.environ.get('YEOUL_TEST_A'), 'hello')
                self.assertEqual(os.environ.get('YEOUL_TEST_B'), 'quoted value')
                self.assertEqual(os.environ.get('YEOUL_TEST_KEEP'), 'from_shell')

    def test_default_start_command_uses_smart_defaults(self):
        import os
        from unittest.mock import patch
        from server import cli

        captured = {}
        def fake_execv(executable, argv):
            captured['exec'] = executable
            captured['argv'] = argv

        with patch.dict(os.environ, {}, clear=False), \
             patch.object(cli, 'load_dotenv'), \
             patch('os.execv', side_effect=fake_execv):
            for k in ('YEOUL_HOST', 'YEOUL_PORT', 'YEOUL_MAX_SESSIONS', 'YEOUL_PREWARM_LANGUAGES'):
                os.environ.pop(k, None)
            cli.main(['--no-caffeinate'])
        self.assertIn('--prewarm-languages', captured['argv'])
        self.assertIn('ko,en', captured['argv'])
        self.assertIn('--prewarm-transcription-only', captured['argv'])
        self.assertIn('--max-sessions', captured['argv'])
        self.assertIn('4', captured['argv'])



