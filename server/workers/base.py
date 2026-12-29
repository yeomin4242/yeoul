"""Shared JSONL control protocol, cancellation reader, and audio framing for resident workers."""
import argparse
import base64
import contextlib
import importlib
import json
from pathlib import Path
import queue
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]


class Cancelled(Exception):
    """Raised cooperatively inside inference when the host cancels an active request."""


def slice_waveform(waveform, request):
    from server.asr.audio_prefix import MISSING_ENDPOINT, prefix_frame_count

    waveform = waveform[:prefix_frame_count(len(waveform), request.get('audio_end_s', MISSING_ENDPOINT))]
    return waveform, {
        'audio_prefix_s': len(waveform) / 16000,
        'audio_prefix_frames': len(waveform),
    }


def decode_pcm16(request, *, max_seconds=30):
    """Decode bounded live mono 16kHz PCM16 base64 into float32 [-1, 1]."""
    import numpy as np

    max_frames = int(max_seconds) * 16000
    raw = base64.b64decode(request['pcm16'], validate=True)
    if not raw or len(raw) % 2 or len(raw) > max_frames * 2:
        raise ValueError(f'PCM must contain 1..{max_frames} mono PCM16 frames')
    waveform = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768
    return slice_waveform(waveform, request)


def _load_entrypoint(entrypoint: str):
    if ':' not in entrypoint:
        raise ValueError(f'Worker entrypoint must be "module.path:ClassName", got {entrypoint!r}')
    mod_name, attr_name = entrypoint.split(':', 1)
    mod = importlib.import_module(mod_name)
    return getattr(mod, attr_name)


WORKER_REGISTRY: dict[str, str] = {
    'cohere_asr': 'server.workers.cohere:CohereAsrWorker',
    'qwen_asr': 'server.workers.qwen_asr:QwenAsrWorker',
    'omni': 'server.workers.omni:OmniAsrWorker',
    'qwen': 'server.workers.qwen_llm:QwenLlmWorker',
}


def register_worker(name: str, entrypoint: str) -> None:
    """Register a custom worker class (`module:ClassName`) under a logical engine name."""
    WORKER_REGISTRY[name] = entrypoint


def _build_engine(name, args):
    entrypoint = getattr(args, 'entrypoint', None) or WORKER_REGISTRY.get(name)
    if not entrypoint:
        raise ValueError(f'Unsupported worker model: {name}')
    factory = _load_entrypoint(entrypoint)
    return factory(ROOT, args)


def run_worker_main(argv=None):
    parser = argparse.ArgumentParser(description='Resident JSONL inference worker for Yeoul.')
    parser.add_argument('model', help='Logical engine name (e.g. cohere_asr, qwen_asr, omni, qwen, or custom)')
    parser.add_argument('--entrypoint', default=None, help='Optional custom worker class (module.path:ClassName)')
    parser.add_argument('--device', default='mps', choices=['mps', 'cpu'])
    parser.add_argument('--live', action='store_true', help='Accept bounded live PCM16 requests')
    parser.add_argument('--omni-model-card', choices=['omniASR_CTC_1B_v2', 'omniASR_CTC_3B_v2', 'omniASR_LLM_1B_v2'])
    parser.add_argument('--precision', default='auto', choices=['auto', 'bf16', 'fp16', 'fp32'])
    args = parser.parse_args(argv)

    started = time.perf_counter()
    protocol_stdout = sys.stdout

    def emit(value):
        print(json.dumps(value, ensure_ascii=False), file=protocol_stdout, flush=True)

    try:
        with contextlib.redirect_stdout(sys.stderr):
            import psutil
            self_proc = psutil.Process()
            engine = _build_engine(args.model, args)
            engine.load()
            engine.sync()
        emit({
            'type': 'ready',
            'model': args.model,
            **engine.ready_metadata(),
            'load_s': time.perf_counter() - started,
            'rss_bytes': self_proc.memory_info().rss,
            **engine.memory(),
        })
    except Exception:
        emit({'type': 'startup_error', 'error': traceback.format_exc()})
        raise

    requests_q = queue.Queue(maxsize=4)
    controls = {}
    control_lock = threading.Lock()

    def receive():
        try:
            for line in sys.stdin:
                request = json.loads(line)
                op = request.get('op')
                with control_lock:
                    if op in ('cancel', 'quit'):
                        for identity, event in controls.items():
                            if op == 'quit' or identity == request.get('request_id'):
                                event.set()
                    else:
                        controls[request['request_id']] = threading.Event()
                if op == 'cancel':
                    continue
                requests_q.put(request)
                if op == 'quit':
                    return
        finally:
            with control_lock:
                for event in controls.values():
                    event.set()
            requests_q.put({'op': 'quit'})

    threading.Thread(target=receive, daemon=True).start()

    while True:
        request = requests_q.get()
        if request.get('op') == 'quit':
            break
        cancelled = controls[request['request_id']]

        def check_cancel(*_):
            if cancelled.is_set():
                raise Cancelled()

        begin = time.perf_counter()
        state = {'generated_tokens': 0, 'cached_instruction_tokens': None}
        try:
            check_cancel()
            engine.sync()
            engine.reset_peak_memory()
            begin = time.perf_counter()
            with contextlib.redirect_stdout(sys.stderr):
                payload = engine.handle(request, check_cancel, emit, begin, state)
            if payload is None:
                continue
            engine.sync()
            check_cancel()
            emit({
                'type': 'result',
                'request_id': request['request_id'],
                'sample_id': request.get('sample_id', 'live'),
                'elapsed_s': time.perf_counter() - begin,
                'rss_bytes': self_proc.memory_info().rss,
                **engine.memory(),
                **payload,
            })
        except Cancelled:
            engine.sync()
            emit({
                'type': 'cancelled',
                'request_id': request['request_id'],
                'sample_id': request.get('sample_id'),
                'elapsed_s': time.perf_counter() - begin,
                'generation_tokens': state['generated_tokens'],
                **(
                    {'cached_instruction_tokens': state['cached_instruction_tokens']}
                    if state['cached_instruction_tokens'] is not None
                    else {}
                ),
            })
        except Exception:
            failure = traceback.format_exc()
            unusable = False
            try:
                engine.sync()
            except Exception:
                unusable = True
            emit({
                'type': 'error',
                'request_id': request.get('request_id'),
                'sample_id': request.get('sample_id'),
                'error': failure,
                **({'worker_unusable': True} if unusable else {}),
            })
        finally:
            with control_lock:
                controls.pop(request['request_id'], None)
