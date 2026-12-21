"""Generic OpenAI-compatible HTTP ASR backend (/v1/audio/transcriptions).

Allows routing any language to any external or local OpenAI-compatible speech
server (e.g. whisper.cpp server, faster-whisper-server, mlx-audio server, vLLM)
without tying Yeoul to a single ASR model family.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import queue
import threading
import time
import urllib.parse
import uuid
import wave

from server.asr.audio_prefix import MISSING_ENDPOINT, prefix_frame_count

# Map common full language names returned by verbose_json back to ISO-639-1 codes
_NAME_TO_CODE = {
    'korean': 'ko', 'ko': 'ko',
    'english': 'en', 'en': 'en',
    'russian': 'ru', 'ru': 'ru',
    'vietnamese': 'vi', 'vi': 'vi',
    'khmer': 'km', 'km': 'km',
    'bengali': 'bn', 'bn': 'bn',
    'japanese': 'ja', 'ja': 'ja',
    'chinese': 'zh', 'zh': 'zh',
    'spanish': 'es', 'es': 'es',
    'french': 'fr', 'fr': 'fr',
    'german': 'de', 'de': 'de',
}


def _pcm16_to_wav(pcm16: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


def _build_multipart(fields: list[tuple[str, str]], file_field: str, filename: str, content_type: str, data: bytes):
    boundary = f'----yeoul-{uuid.uuid4().hex}'
    body = bytearray()
    for name, value in fields:
        body.extend(f'--{boundary}\r\n'.encode('ascii'))
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
        body.extend(value.encode('utf-8'))
        body.extend(b'\r\n')
    body.extend(f'--{boundary}\r\n'.encode('ascii'))
    body.extend(f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode('utf-8'))
    body.extend(f'Content-Type: {content_type}\r\n\r\n'.encode('ascii'))
    body.extend(data)
    body.extend(f'\r\n--{boundary}--\r\n'.encode('ascii'))
    return boundary, bytes(body)


def _extract_words(data: dict) -> list[dict]:
    words = []
    raw_words = data.get('words') or []
    if not raw_words and isinstance(data.get('segments'), list):
        for seg in data['segments']:
            if isinstance(seg, dict) and isinstance(seg.get('words'), list):
                raw_words.extend(seg['words'])
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        text = str(item.get('word') or item.get('text') or '').strip()
        start = item.get('start')
        end = item.get('end')
        if text and isinstance(start, (int, float)) and isinstance(end, (int, float)):
            words.append({'word': text, 'start': float(start), 'end': float(end)})
    return words


class OpenAIHttpAsrBackend:
    """Thread-safe HTTP/1.1 Keep-Alive client implementing Yeoul's ASR worker interface."""

    def __init__(self, name: str, base_url: str, *, model: str = '', api_key: str = '', timeout: float = 30.0):
        self.name = name
        self.instance_id = uuid.uuid4().hex
        self.completed_speech_calls = 0
        self.broken = False
        self.process = None
        self.base_url = base_url.rstrip('/')
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            raise ValueError(f'Invalid ASR HTTP base URL: {base_url!r}')
        self._scheme = parsed.scheme
        self._host = parsed.hostname or '127.0.0.1'
        self._port = parsed.port or (443 if self._scheme == 'https' else 80)
        base_path = parsed.path.rstrip('/')
        if base_path.endswith('/v1/audio/transcriptions'):
            self._path = base_path
        elif base_path.endswith('/v1'):
            self._path = f'{base_path}/audio/transcriptions'
        else:
            self._path = f'{base_path}/v1/audio/transcriptions'
        self.model = model or 'whisper-1'
        self.api_key = api_key
        self.timeout = timeout
        self._pool: queue.LifoQueue = queue.LifoQueue(maxsize=8)
        self._closed = False
        self._lock = threading.Lock()
        self.ready = {
            'type': 'ready',
            'model': name,
            'backend': 'openai_http_asr',
            'endpoint': self.base_url,
            'checkpoint': self.model,
            'warmup_s': 0.0,
        }

    def _borrow(self):
        try:
            conn = self._pool.get_nowait()
            if conn.sock is not None:
                return conn
            conn.close()
        except queue.Empty:
            pass
        cls = http.client.HTTPSConnection if self._scheme == 'https' else http.client.HTTPConnection
        return cls(self._host, self._port, timeout=self.timeout)

    def _release(self, conn, *, reusable: bool):
        if not reusable or self._closed:
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass

    def call(self, payload: dict, cancel: threading.Event, progress=None) -> dict:
        if cancel.is_set():
            return {'type': 'cancelled'}
        pcm = base64.b64decode(payload['pcm16'], validate=True)
        total_frames = len(pcm) // 2
        keep_frames = prefix_frame_count(total_frames, payload.get('audio_end_s', MISSING_ENDPOINT))
        pcm = pcm[:keep_frames * 2]
        wav_bytes = _pcm16_to_wav(pcm)

        fields = [
            ('model', self.model),
            ('response_format', 'verbose_json'),
        ]
        if not payload.get('auto_language') and payload.get('language'):
            fields.append(('language', str(payload['language'])))

        boundary, body = _build_multipart(fields, 'file', 'audio.wav', 'audio/wav', wav_bytes)
        headers = {
            'Content-Type': f'multipart/form-data; boundary={boundary}',
            'Content-Length': str(len(body)),
            'Connection': 'keep-alive',
        }
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'

        started = time.perf_counter()
        last_error: Exception | None = None
        for attempt in range(2):
            if cancel.is_set():
                return {'type': 'cancelled'}
            conn = self._borrow()
            reusable = False
            try:
                conn.request('POST', self._path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                reusable = resp.status < 500 and not resp.will_close
                if resp.status >= 400:
                    raise RuntimeError(f'ASR HTTP {resp.status}: {raw.decode("utf-8", "replace")[:200]}')
                data = json.loads(raw.decode('utf-8'))
                if cancel.is_set():
                    return {'type': 'cancelled'}
                text = str(data.get('text', '')).strip()
                raw_lang = str(data.get('language') or payload.get('language') or '').strip().lower()
                lang = _NAME_TO_CODE.get(raw_lang, raw_lang or str(payload.get('language', '')))
                self.completed_speech_calls += 1
                result = {
                    'type': 'result',
                    'text': text,
                    'language': lang,
                    'reliable': bool(raw_lang),
                    'words': _extract_words(data),
                    'audio_prefix_s': keep_frames / 16000,
                    'audio_prefix_frames': keep_frames,
                    'elapsed_s': time.perf_counter() - started,
                }
                return result
            except (http.client.HTTPException, OSError) as exc:
                last_error = exc
                if attempt == 0:
                    continue
                raise RuntimeError(f'ASR HTTP request failed for {self.name}: {exc}') from exc
            finally:
                self._release(conn, reusable=reusable)
        raise RuntimeError(f'ASR HTTP request failed for {self.name}: {last_error}')

    def close(self):
        with self._lock:
            self._closed = True
        while True:
            try:
                conn = self._pool.get_nowait()
                conn.close()
            except queue.Empty:
                break
            except Exception:
                pass
