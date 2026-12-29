"""Decoupled OpenAI-compatible HTTP LLM backend with keep-alive pooling, SSE, and cancel."""
import http.client
import json
import queue
import time
import urllib.parse
import uuid

from server.translation.model_output import VisibleText
from server.workers.qwen_llm import build_llm_messages, compute_token_limit


class OpenAIHttpBackend:
    """Drop-in concurrent LLM backend compatible with ModelWorker('qwen').call()."""

    def __init__(self, base_url, api_key='', model='', timeout=120.0, pool_size=8):
        self.name = 'qwen'
        self.instance_id = uuid.uuid4().hex
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key or ''
        self.model = model or ''
        self.timeout = float(timeout)
        self.broken = False
        self.process = None
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            raise ValueError(f'Invalid LLM base URL: {self.base_url}')
        self._conn_cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        base_path = parsed.path.rstrip('/')
        self._endpoint_path = base_path if base_path.endswith('/chat/completions') else (
            f'{base_path}/chat/completions' if base_path.endswith('/v1') else f'{base_path}/v1/chat/completions'
        )
        self._pool: queue.LifoQueue = queue.LifoQueue(maxsize=max(1, int(pool_size)))
        self.ready = {
            'type': 'ready',
            'model': 'qwen',
            'backend': 'openai_http',
            'base_url': self.base_url,
            'model_name': self.model or 'default',
            'warmup_s': 0.0,
        }

    def _borrow_connection(self):
        try:
            return self._pool.get_nowait(), True
        except queue.Empty:
            return self._conn_cls(self._host, self._port, timeout=self.timeout), False

    def _return_connection(self, conn):
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            conn.close()

    def _send_and_get_response(self, encoded_body, headers):
        conn, reused = self._borrow_connection()
        try:
            conn.request('POST', self._endpoint_path, body=encoded_body, headers=headers)
            return conn, conn.getresponse()
        except (http.client.HTTPException, OSError):
            conn.close()
            if not reused:
                raise
            fresh = self._conn_cls(self._host, self._port, timeout=self.timeout)
            try:
                fresh.request('POST', self._endpoint_path, body=encoded_body, headers=headers)
                return fresh, fresh.getresponse()
            except Exception:
                fresh.close()
                raise

    def call(self, payload, cancel, on_delta=None):
        if cancel.is_set():
            return {'type': 'cancelled', 'generation_tokens': 0}

        op = payload.get('op')
        if op == 'prepare_translation_prefixes':
            return {
                'type': 'result',
                'text': '',
                'elapsed_s': 0.0,
                'prepared_prefixes': 0,
                'prefix_token_counts': [],
            }
        if op not in ('question', 'notes_revision', 'refine_transcript', 'batch_translate', 'refine_and_translate') and not str(payload.get('text', '')).strip():
            return {
                'type': 'result',
                'text': '',
                'elapsed_s': 0.0,
                'first_token_s': None,
                'first_visible_text_s': None,
                'skipped_empty_asr': True,
            }

        request, messages, _ = build_llm_messages(payload)
        token_limit = compute_token_limit(request, live=True)
        raw_temp = request.get('temperature', 0.0)
        temp = float(raw_temp) if isinstance(raw_temp, (int, float)) and not isinstance(raw_temp, bool) and 0.0 <= float(raw_temp) <= 1.0 else 0.0
        body = {
            'messages': messages,
            'temperature': temp,
            'max_tokens': token_limit,
            'stream': True,
            'chat_template_kwargs': {'enable_thinking': False},
        }
        if self.model:
            body['model'] = self.model

        headers = {
            'Content-Type': 'application/json',
            'Accept': 'text/event-stream',
            'Connection': 'keep-alive',
        }
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'

        encoded = json.dumps(body, ensure_ascii=False).encode('utf-8')
        begin = time.perf_counter()
        conn, response = self._send_and_get_response(encoded, headers)
        pieces = []
        visible = VisibleText()
        first_token = None
        first_visible = None
        finish_reason = None
        gen_tokens = 0
        callback_error = None
        reusable = False

        try:
            if response.status >= 400:
                detail = response.read(512).decode('utf-8', errors='replace')
                raise RuntimeError(f'LLM HTTP {response.status}: {detail}')

            while True:
                if cancel.is_set():
                    return {
                        'type': 'cancelled',
                        'generation_tokens': gen_tokens,
                        'elapsed_s': time.perf_counter() - begin,
                    }
                raw_line = response.readline()
                if not raw_line:
                    break
                line = raw_line.decode('utf-8', errors='replace').strip()
                if not line or not line.startswith('data:'):
                    continue
                data = line[5:].strip()
                if data == '[DONE]':
                    reusable = not response.will_close
                    break
                chunk = json.loads(data)
                choices = chunk.get('choices') or ()
                if not choices:
                    continue
                choice = choices[0]
                if choice.get('finish_reason'):
                    finish_reason = choice['finish_reason']
                delta = choice.get('delta') or {}
                token_text = delta.get('content') or ''
                if not token_text:
                    continue
                gen_tokens += 1
                if first_token is None:
                    first_token = time.perf_counter() - begin
                cleaned = visible.push(token_text)
                if not cleaned:
                    continue
                if first_visible is None and cleaned.strip():
                    first_visible = time.perf_counter() - begin
                pieces.append(cleaned)
                if on_delta is not None and not cancel.is_set() and callback_error is None:
                    try:
                        on_delta({
                            'type': 'delta',
                            'text_delta': cleaned,
                            'elapsed_s': time.perf_counter() - begin,
                        })
                    except Exception as err:
                        callback_error = err
                        break
        finally:
            if reusable and callback_error is None and not cancel.is_set():
                # Drain any trailing newline so the keep-alive socket is clean.
                try:
                    response.read()
                    self._return_connection(conn)
                except Exception:
                    conn.close()
            else:
                conn.close()

        if callback_error is not None:
            raise callback_error
        if cancel.is_set():
            return {
                'type': 'cancelled',
                'generation_tokens': gen_tokens,
                'elapsed_s': time.perf_counter() - begin,
            }
        return {
            'type': 'result',
            'text': ''.join(pieces).strip(),
            'elapsed_s': time.perf_counter() - begin,
            'first_token_s': first_token,
            'first_visible_text_s': first_visible,
            'generation_tokens': gen_tokens,
            'finish_reason': finish_reason,
            'truncated': finish_reason == 'length',
            'backend': 'openai_http',
        }

    def close(self):
        self.broken = False
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            conn.close()
