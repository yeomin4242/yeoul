"""Optional local native diarizer; no model is loaded by production imports.

The shared model is serialized; every input stream owns its cache and bounded PCM.
Only activity masks leave this layer. No audio, logits or feature cache is written.
"""
from dataclasses import dataclass
import copy
import hashlib
import json
import re
from pathlib import Path
import threading
import uuid
import numpy as np

RATE = 16000
FRAME = 160

@dataclass(frozen=True)
class DiarizationChunk:
    stream_id: str
    start_frame: int
    active: np.ndarray
    strong: np.ndarray
    input_end_sample: int
    final: bool = False

class NativeDiarizer:
    def __init__(self, model_directory, device='mps'):
        import torch
        from transformers import AutoProcessor, AutoModelForAudioFrameClassification
        path = Path(model_directory)
        config = json.loads((path/'config.json').read_text())
        if config.get('model_type') != 'nemotron3_diarization':
            raise ValueError('Unsupported native speaker model')
        digest = hashlib.sha256()
        for name in ['config.json','processor_config.json','model.safetensors']:
            with (path/name).open('rb') as handle:
                while block := handle.read(1024*1024):
                    digest.update(block)
        self.fingerprint = 'nemotron3-low-latency-v1:'+digest.hexdigest()
        self.processor = AutoProcessor.from_pretrained(path,local_files_only=True,trust_remote_code=False)
        self.processor.set_streaming_mode('low_latency')
        self.model = AutoModelForAudioFrameClassification.from_pretrained(path,local_files_only=True,trust_remote_code=False).eval().to(device)
        self.device, self.lock = device, threading.Lock()
        self.first_samples = self.processor.num_samples_first_audio_chunk
        self.chunk_samples = self.processor.num_samples_per_audio_chunk
        self.step_frames = self.processor.num_mel_frames_per_step
        self.input_latency_ms = self.processor.streaming_latency_ms

    def view(self, mode):
        if mode not in {'low_latency','very_low_latency','ultra_low_latency'}:
            raise ValueError('Unsupported native streaming mode')
        other=copy.copy(self)
        other.processor=copy.deepcopy(self.processor)
        other.processor.set_streaming_mode(mode)
        other.first_samples=other.processor.num_samples_first_audio_chunk
        other.chunk_samples=other.processor.num_samples_per_audio_chunk
        other.step_frames=other.processor.num_mel_frames_per_step
        other.input_latency_ms=other.processor.streaming_latency_ms
        other.fingerprint=self.fingerprint+':'+mode
        return other

    def audio_chunk_start(self, frame):
        return self.processor.audio_chunk_start(frame)

    def infer(self, wave, first, last, cache):
        import torch
        with self.lock, torch.inference_mode():
            inputs = self.processor(wave,sampling_rate=RATE,is_streaming=True,is_first_audio_chunk=first,
                                    is_last_audio_chunk=last,return_tensors='pt').to(self.device,dtype=self.model.dtype)
            result = self.model(**inputs,speaker_cache=cache)
            probabilities = result.logits.detach().sigmoid().cpu().numpy()[0]
            return probabilities, result.speaker_cache

    def stream(self, *, stream_id=None, origin_sample=0):
        return NativeDiarizationStream(self,stream_id=stream_id,origin_sample=origin_sample)

class NativeDiarizationStream:
    def __init__(self, model, *, stream_id=None, origin_sample=0):
        if type(origin_sample) is not int or origin_sample < 0:
            raise ValueError('Invalid native audio origin')
        self.model = model
        self.identity = stream_id if stream_id is not None else uuid.uuid4().hex
        if not isinstance(self.identity,str) or not re.fullmatch(r'[A-Za-z0-9:_-]{1,128}',self.identity):
            raise ValueError('Invalid native stream identity')
        self.origin_sample = origin_sample
        self.input_samples = self.output_frames = self.cursor = self.buffer_start = 0
        self.cache = None
        self.buffer = np.empty(0,np.int16)
        self.closed = self.failed = False
        self.peak_buffer_samples = 0

    def discard(self):
        """Retire an optional stale display cache without running more inference."""
        self.closed=True
        self.cache=None
        self.buffer=np.empty(0,np.int16)

    def append_audio(self, raw, sample_start):
        if self.closed or self.failed:
            raise ValueError('Native speaker stream is closed')
        if type(sample_start) is not int or sample_start != self.origin_sample+self.input_samples:
            raise ValueError('Non-contiguous native speaker audio')
        if not isinstance(raw,bytes) or not raw or len(raw)%2 or len(raw)>RATE*2:
            raise ValueError('Invalid native PCM16 block')
        self.buffer = np.concatenate((self.buffer,np.frombuffer(raw,dtype='<i2')))
        self.input_samples += len(raw)//2
        self.peak_buffer_samples = max(self.peak_buffer_samples,len(self.buffer))
        chunks = []
        try:
            while True:
                begin = 0 if self.cursor == 0 else self.model.audio_chunk_start(self.cursor)
                needed = self.model.first_samples if self.cursor == 0 else self.model.chunk_samples
                if begin+needed > self.input_samples:
                    break
                chunks.append(self._run(begin,begin+needed,False))
                self.cursor += self.model.step_frames
                self._discard_before(self.model.audio_chunk_start(self.cursor))
        except Exception:
            self.failed = True
            self.cache = None
            self.buffer = np.empty(0,np.int16)
            raise
        return chunks

    def _discard_before(self, sample):
        sample = min(self.input_samples,max(self.buffer_start,sample))
        self.buffer = self.buffer[sample-self.buffer_start:].copy()
        self.buffer_start = sample

    def _run(self, begin, end, last):
        if begin < self.buffer_start or end > self.input_samples:
            raise ValueError('Native audio window expired')
        wave = self.buffer[begin-self.buffer_start:end-self.buffer_start].astype(np.float32)/32768
        p,cache = self.model.infer(wave,self.cursor==0,last,self.cache)
        p = np.asarray(p)
        if p.ndim != 2 or p.shape[1] != 8 or not np.isfinite(p).all() or np.any((p<0)|(p>1)):
            raise ValueError('Invalid native speaker probabilities')
        if not last and len(p) != self.model.step_frames:
            raise ValueError('Invalid native streaming frame count')
        if last:
            valid = max(0,self.input_samples//FRAME-self.output_frames)
            if len(p) < valid or len(p) > valid+1:
                raise ValueError('Incomplete native final frames')
            p = p[:valid]
        start = self.output_frames
        self.output_frames += len(p)
        self.cache = cache
        return DiarizationChunk(self.identity,start,(p>.5).copy(),(p>.8).copy(),self.origin_sample+end,last)

    def finish(self):
        if self.closed:
            return []
        if self.failed:
            self.closed = True
            return []
        chunks = []
        try:
            begin = 0 if self.cursor == 0 else self.model.audio_chunk_start(self.cursor)
            if begin < self.input_samples:
                chunk = self._run(begin,self.input_samples,True)
                if len(chunk.active):
                    chunks.append(chunk)
            self.closed = True
            return chunks
        except Exception:
            self.failed = self.closed = True
            raise
        finally:
            self.cache = None
            self.buffer = np.empty(0,np.int16)
            self.buffer_start = self.input_samples
