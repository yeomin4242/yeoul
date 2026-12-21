"""Tests for model-agnostic ASR language routing and pluggable ASR engines."""
import base64
import http.server
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from server.asr.http_asr import OpenAIHttpAsrBackend
from server.asr.routing import AsrRouter
from server.pipeline.models import Caption, Job
from server.translation.models import LANGUAGES, ModelPool
from server.workers.base import WORKER_REGISTRY, register_worker


class AsrRoutingConfigTests(unittest.TestCase):
    def test_default_config_file_loads_cleanly(self):
        router = AsrRouter.load(supported_languages=set(LANGUAGES))
        self.assertEqual(router.route('ko'), 'cohere_asr')
        self.assertEqual(router.route('ru'), 'qwen_asr')
        self.assertEqual(router.route('km'), 'omni')
        self.assertEqual(router.language_code_for('omni', 'bn'), 'ben_Beng')
        self.assertEqual(router.language_code_for('omni', 'km'), 'khm_Khmr')

    def test_default_engine_fills_unlisted_languages_for_custom_engines(self):
        cfg = {
            'default_engine': 'my_http_asr',
            'routes': {'ko': 'my_cmd_asr'},
            'engines': {
                'my_http_asr': {
                    'kind': 'openai_http',
                    'base_url': 'http://127.0.0.1:8080',
                    'model': 'whisper-large-v3-turbo',
                },
                'my_cmd_asr': {
                    'kind': 'command',
                    'command': ['python3', 'my_worker.py'],
                },
            },
        }
        router = AsrRouter.from_config(cfg, set(LANGUAGES))
        self.assertEqual(router.route('ko'), 'my_cmd_asr')
        self.assertEqual(router.route('en'), 'my_http_asr')
        self.assertEqual(router.route('bn'), 'my_http_asr')
        self.assertEqual(router.engine('my_http_asr').kind, 'openai_http')
        self.assertEqual(router.engine('my_cmd_asr').command, ('python3', 'my_worker.py'))

    def test_env_routing_file_override(self):
        cfg = {
            'default_engine': 'custom_py',
            'routes': {},
            'engines': {
                'custom_py': {
                    'kind': 'python',
                    'entrypoint': 'my_pkg.asr:CustomAsr',
                },
            },
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'custom-routing.json'
            p.write_text(json.dumps(cfg), encoding='utf-8')
            with patch.dict(os.environ, {'YEOUL_ASR_ROUTING_FILE': str(p)}):
                router = AsrRouter.load(supported_languages=set(LANGUAGES))
        self.assertEqual(router.route('en'), 'custom_py')
        self.assertEqual(router.engine('custom_py').entrypoint, 'my_pkg.asr:CustomAsr')

    def test_validation_rejects_incomplete_engine_specs(self):
        bad_configs = [
            {'default_engine': 'a', 'engines': {'a': {'kind': 'openai_http'}}},
            {'default_engine': 'a', 'engines': {'a': {'kind': 'command'}}},
            {'default_engine': 'a', 'engines': {'a': {'kind': 'python', 'entrypoint': 'no_colon'}}},
            {'default_engine': 'missing', 'engines': {}},
        ]
        for cfg in bad_configs:
            with self.assertRaises(ValueError):
                AsrRouter.from_config(cfg, set(LANGUAGES))

    def test_register_worker_extends_registry(self):
        register_worker('test_custom_asr', 'example.mod:Worker')
        try:
            self.assertEqual(WORKER_REGISTRY['test_custom_asr'], 'example.mod:Worker')
        finally:
            WORKER_REGISTRY.pop('test_custom_asr', None)


class OpenAIHttpAsrTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.received = []
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = self.rfile.read(length)
                parent.received.append({
                    'path': self.path,
                    'auth': self.headers.get('Authorization'),
                    'content_type': self.headers.get('Content-Type'),
                    'body_len': len(body),
                    'has_wav_riff': b'RIFF' in body and b'WAVE' in body,
                    'has_model': b'parakeet-tdt' in body,
                })
                reply = json.dumps({
                    'text': 'Hello from custom HTTP ASR',
                    'language': 'english',
                    'words': [{'word': 'Hello', 'start': 0.0, 'end': 0.4}],
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    async def test_model_pool_prepares_and_recognizes_via_pluggable_openai_http_asr(self):
        cfg = {
            'default_engine': 'custom_asr',
            'routes': {'en': 'custom_asr'},
            'engines': {
                'custom_asr': {
                    'kind': 'openai_http',
                    'base_url': f'http://127.0.0.1:{self.port}',
                    'model': 'parakeet-tdt',
                    'api_key': 'local-secret',
                },
            },
        }
        pool = ModelPool(asr_policy=cfg, speech_activity='energy', speaker_tracking='legacy')
        try:
            ready = await pool.prepare(['en'], transcription_only=True)
            self.assertIn('custom_asr', ready)
            self.assertIsInstance(pool.workers['custom_asr'], OpenAIHttpAsrBackend)
            pcm = b'\x01\x00' * 16000
            job = Job(Caption('mic', 'en', 'ko', 0), 1, True, audio=pcm, language_candidates=('en',))
            result = await pool.recognize(job)
            self.assertEqual(result['type'], 'result')
            self.assertEqual(result['text'], 'Hello from custom HTTP ASR')
            self.assertEqual(result['language'], 'en')
            self.assertEqual(result['words'][0]['word'], 'Hello')
            self.assertEqual(len(self.received), 1)
            self.assertEqual(self.received[0]['path'], '/v1/audio/transcriptions')
            self.assertEqual(self.received[0]['auth'], 'Bearer local-secret')
            self.assertTrue(self.received[0]['has_wav_riff'])
            self.assertTrue(self.received[0]['has_model'])
        finally:
            await pool.close()

    def test_cancelled_http_asr_returns_cancelled_immediately(self):
        backend = OpenAIHttpAsrBackend('custom_asr', f'http://127.0.0.1:{self.port}', model='parakeet-tdt')
        try:
            cancel = threading.Event()
            cancel.set()
            res = backend.call({'pcm16': base64.b64encode(b'\x00\x00' * 1600).decode(), 'language': 'en'}, cancel)
            self.assertEqual(res['type'], 'cancelled')
            self.assertEqual(len(self.received), 0)
        finally:
            backend.close()
