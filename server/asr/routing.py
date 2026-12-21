"""Model-agnostic language-to-ASR routing and pluggable engine registry.

Supports both flat routing maps (``{"ko": "cohere_asr", ...}``) and extensible
structured configs (``{"default_engine": "...", "routes": {...}, "engines": {...}}``).
Any language can be routed to:
- ``builtin``: local resident workers (cohere_asr, qwen_asr, omni, whisper)
- ``openai_http``: any OpenAI-compatible ``/v1/audio/transcriptions`` HTTP server
- ``command``: any external executable speaking Yeoul's JSONL worker protocol
- ``python``: any custom Python worker class (``module.path:ClassName``)
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROUTING_PATH = ROOT / 'config/asr-routing.json'
VALID_KINDS = frozenset({'builtin', 'openai_http', 'command', 'python'})
VALID_ROLES = frozenset({'primary', 'specialist'})


@dataclass(frozen=True)
class AsrEngineSpec:
    name: str
    kind: str = 'builtin'
    role: str = 'primary'
    worker: str = ''
    base_url: str = ''
    model: str = ''
    api_key: str = ''
    api_key_env: str = ''
    timeout_s: float = 30.0
    command: tuple[str, ...] = ()
    entrypoint: str = ''
    auto_lid: bool = True
    script_probe: bool = False
    lang_codes: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)

    @property
    def builtin_worker(self) -> str:
        return self.worker or self.name

    def resolved_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.environ.get(self.api_key_env, '').strip()
        return ''


BUILTIN_ENGINES: dict[str, AsrEngineSpec] = {
    'cohere_asr': AsrEngineSpec(
        name='cohere_asr',
        kind='builtin',
        role='primary',
        worker='cohere_asr',
        auto_lid=True,
    ),
    'qwen_asr': AsrEngineSpec(
        name='qwen_asr',
        kind='builtin',
        role='primary',
        worker='qwen_asr',
        auto_lid=True,
    ),
    'omni': AsrEngineSpec(
        name='omni',
        kind='builtin',
        role='specialist',
        worker='omni',
        auto_lid=False,
        script_probe=True,
        lang_codes={'bn': 'ben_Beng', 'km': 'khm_Khmr'},
    ),
    'whisper': AsrEngineSpec(
        name='whisper',
        kind='builtin',
        role='primary',
        worker='whisper',
        auto_lid=True,
    ),
}


def _parse_engine(name: str, raw: dict[str, Any]) -> AsrEngineSpec:
    if not isinstance(raw, dict):
        raise ValueError(f'ASR engine {name!r} must be a JSON object')
    kind = str(raw.get('kind', 'builtin')).strip()
    if kind not in VALID_KINDS:
        raise ValueError(f'Unsupported ASR engine kind {kind!r} for {name!r}')
    role = str(raw.get('role', 'specialist' if name == 'omni' else 'primary')).strip()
    if role not in VALID_ROLES:
        raise ValueError(f'Unsupported ASR engine role {role!r} for {name!r}')

    base = BUILTIN_ENGINES.get(name)
    worker = str(raw.get('worker', base.worker if base else (name if kind == 'builtin' else ''))).strip()
    base_url = str(raw.get('base_url', '')).strip()
    model = str(raw.get('model', '')).strip()
    api_key = str(raw.get('api_key', '')).strip()
    api_key_env = str(raw.get('api_key_env', '')).strip()
    timeout_s = float(raw.get('timeout_s', 30.0))
    raw_cmd = raw.get('command', ())
    command = tuple(str(part) for part in raw_cmd) if isinstance(raw_cmd, (list, tuple)) else ()
    entrypoint = str(raw.get('entrypoint', '')).strip()
    auto_lid = bool(raw.get('auto_lid', base.auto_lid if base else (role == 'primary')))
    script_probe = bool(raw.get('script_probe', base.script_probe if base else False))
    lang_codes = {str(k): str(v) for k, v in (raw.get('lang_codes') or (base.lang_codes if base else {})).items()}
    env = {str(k): str(v) for k, v in (raw.get('env') or {}).items()}

    if kind == 'builtin' and worker not in BUILTIN_ENGINES:
        raise ValueError(f'Unknown built-in ASR worker {worker!r} for engine {name!r}')
    if kind == 'openai_http' and not base_url:
        raise ValueError(f'ASR engine {name!r} with kind="openai_http" requires base_url')
    if kind == 'command' and not command:
        raise ValueError(f'ASR engine {name!r} with kind="command" requires non-empty command')
    if kind == 'python' and ':' not in entrypoint:
        raise ValueError(f'ASR engine {name!r} with kind="python" requires entrypoint "module:Class"')

    return AsrEngineSpec(
        name=name,
        kind=kind,
        role=role,
        worker=worker,
        base_url=base_url,
        model=model,
        api_key=api_key,
        api_key_env=api_key_env,
        timeout_s=timeout_s,
        command=command,
        entrypoint=entrypoint,
        auto_lid=auto_lid,
        script_probe=script_probe,
        lang_codes=lang_codes,
        env=env,
    )


class AsrRouter:
    """Validated language -> ASR engine router decoupled from any specific model."""

    def __init__(
        self,
        routes: dict[str, str],
        engines: dict[str, AsrEngineSpec],
        *,
        default_engine: str | None = None,
    ):
        self.routes = dict(routes)
        self.engines = dict(engines)
        self.default_engine = default_engine

    @property
    def policy(self) -> dict[str, str]:
        return dict(self.routes)

    def route(self, language: str) -> str:
        if language in self.routes:
            return self.routes[language]
        if self.default_engine:
            return self.default_engine
        raise KeyError(f'No ASR route configured for language {language!r}')

    def engine(self, name: str) -> AsrEngineSpec:
        if name in self.engines:
            return self.engines[name]
        if name in BUILTIN_ENGINES:
            return BUILTIN_ENGINES[name]
        raise KeyError(f'Unknown ASR engine {name!r}')

    def uses_legacy_whisper(self) -> bool:
        return any(
            self.engine(name).kind == 'builtin' and self.engine(name).builtin_worker == 'whisper'
            for name in self.routes.values()
        )

    def uses_modern_primary(self) -> bool:
        return any(
            not (self.engine(name).kind == 'builtin' and self.engine(name).builtin_worker in ('whisper', 'omni'))
            for name in self.routes.values()
        )

    def primary_engines(self) -> set[str]:
        return {name for name in self.routes.values() if self.engine(name).role == 'primary'}

    def script_probe_engines(self) -> set[str]:
        return {name for name in self.routes.values() if self.engine(name).script_probe}

    def language_code_for(self, engine_name: str, language: str) -> str | None:
        return self.engine(engine_name).lang_codes.get(language)

    @classmethod
    def from_config(cls, raw: dict[str, Any], supported_languages: set[str] | frozenset[str]) -> 'AsrRouter':
        if not isinstance(raw, dict):
            raise ValueError('Invalid ASR routing policy')

        engines: dict[str, AsrEngineSpec] = dict(BUILTIN_ENGINES)
        default_engine: str | None = None

        if 'routes' in raw or 'engines' in raw or 'default_engine' in raw:
            raw_engines = raw.get('engines') or {}
            if not isinstance(raw_engines, dict):
                raise ValueError('Invalid ASR routing policy: engines must be an object')
            for eng_name, spec in raw_engines.items():
                engines[str(eng_name)] = _parse_engine(str(eng_name), spec)
            default_engine = raw.get('default_engine')
            if default_engine is not None:
                default_engine = str(default_engine).strip()
                if default_engine not in engines:
                    raise ValueError(f'Unknown default ASR engine: {default_engine!r}')
            raw_routes = raw.get('routes') or {}
            if not isinstance(raw_routes, dict):
                raise ValueError('Invalid ASR routing policy: routes must be an object')
            routes = {str(k): str(v) for k, v in raw_routes.items()}
            if default_engine:
                for lang in supported_languages:
                    routes.setdefault(lang, default_engine)
        else:
            routes = {str(k): str(v) for k, v in raw.items()}

        if not supported_languages.issubset(set(routes)):
            raise ValueError('Invalid ASR routing policy')
        if not raw.get('engines') and set(routes) != set(supported_languages):
            raise ValueError('Invalid ASR routing policy')
        for lang, eng_name in routes.items():
            if eng_name not in engines:
                raise ValueError(f'Invalid ASR routing policy: unknown engine {eng_name!r} for {lang!r}')

        router = cls(routes, engines, default_engine=default_engine)
        if router.uses_legacy_whisper() and router.uses_modern_primary():
            raise ValueError('Choose one primary ASR family for automatic language detection')
        return router

    @classmethod
    def load(
        cls,
        *,
        policy: dict[str, Any] | None = None,
        path: Path | None = None,
        supported_languages: set[str] | frozenset[str],
    ) -> 'AsrRouter':
        if policy is not None:
            return cls.from_config(dict(policy), supported_languages)
        env_path = os.environ.get('YEOUL_ASR_ROUTING_FILE', '').strip()
        target = Path(env_path) if env_path else (path or DEFAULT_ROUTING_PATH)
        raw = json.loads(target.read_text(encoding='utf-8'))
        return cls.from_config(raw, supported_languages)
