"""Cohere Transcribe 2.0 (8-bit MLX) resident ASR worker."""
import importlib.metadata
import os
from pathlib import Path

from .base import decode_pcm16


class CohereAsrWorker:
    def __init__(self, root, args):
        self.root = root
        self.args = args
        self.mx = None
        self.model = None
        self.versions = {}
        self.model_path = Path(os.environ.get('YEOUL_COHERE_MODEL_PATH') or (root / 'work/model-cache/cohere-asr'))

    def load(self):
        import mlx.core as mx
        from mlx_audio.stt.utils import load_model

        if not mx.metal.is_available():
            raise RuntimeError('MLX Metal unavailable')
        path = self.model_path
        if not (path / 'model.safetensors').is_file():
            raise RuntimeError(f'Local ASR checkpoint missing at {path}; run: uv run yeoul setup')
        self.mx = mx
        self.model = load_model(str(path))
        mx.eval(self.model.parameters())
        self.versions = {x: importlib.metadata.version(x) for x in ('mlx', 'mlx-audio')}

    def sync(self):
        self.mx.synchronize()

    def reset_peak_memory(self):
        self.mx.reset_peak_memory()

    def memory(self):
        return {
            'mlx_active_bytes': self.mx.get_active_memory(),
            'mlx_peak_bytes': self.mx.get_peak_memory(),
        }

    def ready_metadata(self):
        return {
            'checkpoint': 'Cohere-Transcribe-2.0-8bit',
            'word_timestamps': True,
            'sentence_aligner': 'built-in',
            'korean_refinement': False,
            'device': 'metal',
            'precision': '8bit',
            'versions': self.versions,
        }

    def handle(self, request, check_cancel, emit, begin, state):
        from server.asr.cohere_asr import transcribe

        waveform, extra = decode_pcm16(request, max_seconds=35)
        result = transcribe(self.model, waveform, request, check_cancel)
        text = result.pop('text')
        extra.update(result)
        return {'text': text, 'first_token_s': None, 'first_visible_text_s': None, **extra}
