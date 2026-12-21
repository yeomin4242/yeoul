"""Versioned envelopes and payload-free diagnostics shared by both transports."""
import hashlib
import json
import logging
from pathlib import Path
import re
import secrets
import time

CONTRACT = json.loads((Path(__file__).resolve().parents[2] / 'config/api-contract.json').read_text())
API_VERSION = CONTRACT['x-api-version']
OPERATIONS = CONTRACT['x-operations']
ERRORS = CONTRACT['x-errors']
CONTRACT_HASH = hashlib.sha256(json.dumps(CONTRACT, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
LOG = logging.getLogger('yeoul.api')


class ApiError(ValueError):
    def __init__(self, message, code='invalid_request'):
        super().__init__(message)
        self.code = code


class RequestTrace:
    def __init__(self):
        self.identity = secrets.token_hex(16)
        self.operation = 'unknown'
        self.started = time.monotonic()
        self.code = 'ok'

    def bind(self, value, *, live=False):
        identity = value.get('request_id')
        if identity is not None:
            if not isinstance(identity, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identity):
                raise ApiError('요청 번호 형식이 올바르지 않습니다.')
            self.identity = identity
        version = value.get('api_version', API_VERSION)
        if type(version) is not int or version != API_VERSION:
            raise ApiError('앱과 서버의 API 버전이 다릅니다. 같은 버전으로 업데이트해 주세요.', 'unsupported_version')
        op = value.get('type' if live else 'op')
        allowed = ('start', 'audio', 'flush', 'pause', 'resume', 'stop', 'ping', 'voice.checkpoint_ack') if live else OPERATIONS
        if not isinstance(op, str) or op not in allowed:
            raise ApiError('지원하지 않는 요청입니다.', 'unsupported_operation')
        self.operation = op
        return self

    def envelope(self, value):
        return {**value, 'api_version': API_VERSION, 'request_id': value.get('request_id', self.identity)}

    def failure(self, message, code):
        self.code = code
        return self.envelope({'ok': False, 'error': message, 'code': code,
                              'retryable': ERRORS.get(code, {}).get('retryable', False)})

    def finish(self, code=None):
        # Only bounded identifiers and metadata; never log request bodies or exceptions.
        LOG.info(json.dumps({'event': 'api.request', 'request_id': self.identity,
                             'operation': self.operation, 'code': code or self.code,
                             'duration_ms': round((time.monotonic() - self.started) * 1000, 2)}))


def capabilities():
    return {'api_version': API_VERSION, 'contract_version': CONTRACT['x-contract-version'],
            'contract_sha256': CONTRACT_HASH, 'features': CONTRACT['x-features'],
            'operations': sorted(OPERATIONS), 'page_size': {'default': 50, 'maximum': 100}}


class TracedConnection:
    """Decorate JSON frames, including progress/manifests; preserve binary transfers."""
    def __init__(self, connection, trace):
        self.connection, self.trace = connection, trace

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def __aiter__(self):
        return self.connection.__aiter__()

    async def send(self, value):
        if isinstance(value, str):
            frame = json.loads(value)
            code = {'model.error':'model_error', 'storage.error':'storage_error', 'protocol.error':'invalid_request',
                    'server.error':'internal_error', 'preparation.error':'invalid_argument',
                    'recording.error':'storage_error', 'server.busy':'busy'}.get(frame.get('type'))
            if code:
                frame.setdefault('code', code)
                frame.setdefault('retryable', ERRORS[frame['code']]['retryable'])
                if frame.get('request_id', self.trace.identity) == self.trace.identity:
                    self.trace.code = frame['code']
            value = json.dumps(self.trace.envelope(frame), ensure_ascii=False)
        await self.connection.send(value)
