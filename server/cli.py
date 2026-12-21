"""Unified `yeoul` CLI for one-command setup, server startup, status, and tests."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]

BUILTIN_DOWNLOAD_TARGETS = {
    'cohere_asr': ('cohere-asr',),
    'qwen_asr': ('qwen-asr', 'qwen-aligner'),
    'omni': ('omni-1b', 'omni-llm-1b'),
}
ALL_LANGUAGES = ('ko', 'en', 'vi', 'ru', 'bn', 'km')


def load_dotenv(path: Path | None = None) -> None:
    """Load key=value pairs from .env without overriding already-set shell env vars."""
    env_file = path or (ROOT / '.env')
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        if line.startswith('export '):
            line = line[7:].strip()
        key, value = line.split('=', 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _ensure_omni_env() -> None:
    omni_python = ROOT / 'work/omni-env/bin/python'
    if omni_python.is_file():
        return
    uv = shutil.which('uv')
    if not uv:
        raise RuntimeError('uv is required to provision work/omni-env for Bengali/Khmer models.')
    print('Provisioning isolated uv environment for Omnilingual ASR (work/omni-env)...', flush=True)
    subprocess.run([uv, 'venv', '--python', '3.12', str(ROOT / 'work/omni-env')], check=True, cwd=ROOT)
    subprocess.run(
        [
            uv, 'pip', 'install', '--python', str(omni_python),
            'torch==2.8.0', 'torchaudio==2.8.0', 'numpy==1.26.4', 'psutil', 'omnilingual-asr==0.2.0',
        ],
        check=True,
        cwd=ROOT,
    )


def _cmd_setup(args: argparse.Namespace) -> int:
    load_dotenv()
    from server.asr.routing import AsrRouter
    router = AsrRouter.load(supported_languages=set(ALL_LANGUAGES))
    raw_langs = ','.join(ALL_LANGUAGES) if args.all_languages else args.languages
    languages = [code.strip().lower() for code in raw_langs.split(',') if code.strip()]
    unknown = [code for code in languages if code not in router.routes and not router.default_engine]
    if unknown:
        print(f"Unsupported language code(s): {', '.join(unknown)}. Supported: {', '.join(ALL_LANGUAGES)}", file=sys.stderr)
        return 2

    targets: list[str] = []
    needs_omni_env = False
    for code in languages:
        engine_name = router.route(code)
        spec = router.engine(engine_name)
        if spec.kind != 'builtin':
            print(f"Skipping local weight download for '{code}' (routed to {spec.kind} engine '{engine_name}').", flush=True)
            continue
        if spec.builtin_worker == 'omni':
            needs_omni_env = True
        for model in BUILTIN_DOWNLOAD_TARGETS.get(spec.builtin_worker, ()):
            if model not in targets:
                targets.append(model)
    if not args.skip_llm and not os.environ.get('YEOUL_LLM_BASE_URL') and not os.environ.get('YEOUL_LLM_MODEL_PATH'):
        targets.append('qwen')

    if needs_omni_env:
        _ensure_omni_env()

    if targets:
        print(f"Downloading models for [{', '.join(languages)}]: {', '.join(targets)}", flush=True)
        subprocess.run([sys.executable, '-m', 'tools.download_models', *targets], check=True, cwd=ROOT)

    print('Verifying local VAD & speaker models...', flush=True)
    subprocess.run([sys.executable, str(ROOT / 'tools/setup_speakers.py')], check=True, cwd=ROOT)
    print('Setup complete. Start the server with: uv run yeoul start', flush=True)
    return 0


def _cmd_start(args: argparse.Namespace, extra: list[str]) -> int:
    load_dotenv()
    host = args.host or os.environ.get('YEOUL_HOST', '127.0.0.1')
    port = str(args.port or os.environ.get('YEOUL_PORT', '8765'))
    max_sessions = str(args.max_sessions or os.environ.get('YEOUL_MAX_SESSIONS', '4'))
    prewarm = '' if args.no_prewarm else (
        args.prewarm_languages if args.prewarm_languages is not None
        else os.environ.get('YEOUL_PREWARM_LANGUAGES', 'ko,en')
    )

    server_cmd = [
        sys.executable, '-m', 'server',
        '--host', host,
        '--port', port,
        '--max-sessions', max_sessions,
    ]
    if prewarm:
        server_cmd.extend(['--prewarm-languages', prewarm])
        if not args.prewarm_llm:
            server_cmd.append('--prewarm-transcription-only')
    server_cmd.extend(extra)

    caffeinate = '/usr/bin/caffeinate'
    if not args.no_caffeinate and sys.platform == 'darwin' and os.path.exists(caffeinate):
        cmd = [caffeinate, '-i', *server_cmd]
    else:
        cmd = server_cmd

    os.chdir(ROOT)
    os.execv(cmd[0], cmd)
    return 0  # unreachable


def _cmd_status(args: argparse.Namespace) -> int:
    load_dotenv()
    host = args.host or os.environ.get('YEOUL_HOST', '127.0.0.1')
    port = args.port or int(os.environ.get('YEOUL_PORT', '8765'))
    url = f'http://{host}:{port}/healthz'
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f'Yeoul server is not reachable at {url} ({exc})', file=sys.stderr)
        return 1

    print(f"Status:       {data.get('status')} (uptime {data.get('uptime_s')}s)")
    print(f"Sessions:     {data.get('active_sessions')}/{data.get('max_sessions')}")
    print(f"Prewarm:      {data.get('model_prewarm')} (loaded: {', '.join(data.get('loaded_models', [])) or 'none'})")
    print(f"LLM backend:  {data.get('llm_backend')}")
    print(f"Speakers/VAD: {data.get('speaker_tracking')} / {data.get('speech_activity')}")
    return 0


def _cmd_test(_args: argparse.Namespace) -> int:
    subprocess.run([sys.executable, str(ROOT / 'tools/generate_api_contract.py'), '--check'], check=True, cwd=ROOT)
    result = subprocess.run(
        [sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'],
        cwd=ROOT,
    )
    return result.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='yeoul',
        description='Yeoul on-device multilingual meeting server CLI.',
    )
    sub = parser.add_subparsers(dest='command')

    start = sub.add_parser('start', help='Start the Yeoul server with smart defaults (loads .env + caffeinate)')
    start.add_argument('--host', default=None, help='Bind address (default: YEOUL_HOST or 127.0.0.1)')
    start.add_argument('--port', type=int, default=None, help='Bind port (default: YEOUL_PORT or 8765)')
    start.add_argument('--max-sessions', type=int, default=None, help='Max concurrent meetings (default: 4)')
    start.add_argument('--prewarm-languages', default=None, help='Comma-separated languages to prewarm (default: ko,en)')
    start.add_argument('--no-prewarm', action='store_true', help='Skip model prewarming at startup')
    start.add_argument('--prewarm-llm', action='store_true', help='Also prewarm the local 27B translator LLM at startup')
    start.add_argument('--no-caffeinate', action='store_true', help='Disable macOS idle-sleep prevention wrapper')

    setup = sub.add_parser('setup', help='Download required local models, VAD, and speaker weights in one step')
    setup.add_argument('--languages', default='ko,en', help='Comma-separated language codes (default: ko,en)')
    setup.add_argument('--all-languages', action='store_true', help='Install models for all 6 languages (ko,en,vi,ru,bn,km)')
    setup.add_argument('--skip-llm', action='store_true', help='Skip downloading local Qwen 27B weights (for external LLM server)')

    status = sub.add_parser('status', help='Check running Yeoul server health')
    status.add_argument('--host', default=None)
    status.add_argument('--port', type=int, default=None)

    sub.add_parser('test', help='Verify API contract and run the Python test suite')
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Allow `uv run yeoul` with no subcommand to default to `start`
    if not argv or argv[0].startswith('-'):
        if not argv or argv[0] not in ('-h', '--help'):
            argv = ['start', *argv]
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if args.command == 'start':
        return _cmd_start(args, extra)
    if args.command == 'setup':
        if extra:
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
        return _cmd_setup(args)
    if args.command == 'status':
        if extra:
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
        return _cmd_status(args)
    if args.command == 'test':
        if extra:
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
        return _cmd_test(args)
    parser.print_help()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
