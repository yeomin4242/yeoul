"""Qwen3-ASR 1.7B + ForcedAligner 0.6B (MLX) resident ASR worker."""
import importlib.metadata
import json
import os
from pathlib import Path

from .base import decode_pcm16


class QwenAsrWorker:
    def __init__(self, root, args):
        self.root = root
        self.args = args
        self.mx = None
        self.model = None
        self.korean_model = None
        self.sentence_aligner = None
        self.versions = {}
        self.model_path = Path(os.environ.get('YEOUL_QWEN_ASR_MODEL_PATH') or (root / 'work/model-cache/qwen-asr'))
        self.aligner_path = Path(os.environ.get('YEOUL_QWEN_ALIGNER_PATH') or (root / 'work/model-cache/qwen-aligner'))

    def load(self):
        import mlx.core as mx
        from mlx_audio.stt.utils import load_model

        if not mx.metal.is_available():
            raise RuntimeError('MLX Metal unavailable')
        path = self.model_path
        if not (path / 'model.safetensors').is_file():
            raise RuntimeError(f'Local Qwen ASR checkpoint missing at {path}; run: uv run yeoul setup --languages ru')
        self.mx = mx
        self.model = load_model(str(path))
        mx.eval(self.model.parameters())
        quality = json.loads((self.root / 'config/asr-quality.json').read_text())
        if set(quality) != {'korean_refinement'} or type(quality['korean_refinement']) is not bool:
            raise ValueError('Invalid ASR quality configuration')
        if quality['korean_refinement']:
            self.korean_model = load_model(str(self.root / 'work/model-cache/qwen-asr-ko'))
            mx.eval(self.korean_model.parameters())
        alignment_path = self.aligner_path
        if not (alignment_path / 'model.safetensors').is_file():
            raise RuntimeError(f'Local sentence aligner missing at {alignment_path}; run: uv run yeoul setup --languages ru')
        self.sentence_aligner = load_model(str(alignment_path))
        mx.eval(self.sentence_aligner.parameters())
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
            'checkpoint': 'Qwen3-ASR-1.7B',
            'word_timestamps': False,
            'sentence_aligner': 'Qwen3-ForcedAligner-0.6B',
            'korean_refinement': self.korean_model is not None,
            'device': 'metal',
            'precision': '4bit',
            'versions': self.versions,
        }

    def handle(self, request, check_cancel, emit, begin, state):
        from server.asr.qwen_asr import transcribe

        waveform, extra = decode_pcm16(request)
        chosen = self.model
        if request.get('korean_refine'):
            if self.korean_model is None or request.get('language') != 'ko' or request.get('auto_language'):
                raise ValueError('Korean refinement requires a loaded Korean checkpoint and fixed Korean routing')
            chosen = self.korean_model
        result = transcribe(chosen, waveform, request, check_cancel, self.sentence_aligner)
        text = result.pop('text')
        extra.update(result)
        return {'text': text, 'first_token_s': None, 'first_visible_text_s': None, **extra}
