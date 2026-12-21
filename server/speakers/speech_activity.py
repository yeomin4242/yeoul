"""Per-input recurrent speech evidence; original PCM always reaches ASR unchanged."""
from pathlib import Path
import hashlib
import numpy as np
from .speakers import normalize_voice

MODEL_PATH = Path(__file__).resolve().parents[2] / 'work/speaker-models/silero-vad.onnx'
MODEL_SHA256 = '1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3'
# At 16kHz, recurrent speech evidence resets after 600ms of quiet.
QUIET_RESET_FRAMES = 9600


class SpeechActivityDetector:
    def __init__(self, path=MODEL_PATH):
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != MODEL_SHA256:
            raise ValueError('Speech activity model checksum mismatch')
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        try:
            self.runtime = ort.InferenceSession(str(path), sess_options=options,
                                               providers=['CPUExecutionProvider'])
        except Exception as error:
            raise RuntimeError('Speech activity runtime unavailable') from error
        if {x.name for x in self.runtime.get_inputs()} != {'input', 'state', 'sr'}:
            raise ValueError('Unexpected speech activity model interface')
        self.stream().classify(b'\0' * 1024)

    def stream(self):
        return SpeechActivityStream(self.runtime)


class SpeechActivityStream:
    def __init__(self, runtime):
        self.runtime = runtime
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.context = np.zeros((1, 64), np.float32)
        self.pending = np.empty(0, np.float32)
        self.active = False
        self.quiet_frames = self.speech_frames = 0

    def classify(self, raw):
        if not raw or len(raw) % 2 or len(raw) > 3200:
            raise ValueError('Speech activity input must be 1..1600 PCM16 frames')
        frames = len(raw) // 2
        self.pending = np.concatenate((self.pending, np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768))
        probabilities = []
        while len(self.pending) >= 512:
            # Gain affects only detection, never the ASR PCM or voice references.
            chunk = normalize_voice(self.pending[:512])[None, :]
            self.pending = self.pending[512:]
            samples = np.concatenate((self.context, chunk), axis=1)
            try:
                out, state = self.runtime.run(None, {'input': samples, 'state': self.state,
                                                    'sr': np.array(16000, np.int64)})
            except Exception as error:
                raise RuntimeError('Speech activity inference unavailable') from error
            value = np.asarray(out)
            if value.shape != (1, 1) or not np.isfinite(value).all() or not 0 <= value.item() <= 1:
                raise ValueError('Invalid speech activity probability')
            if np.asarray(state).shape != (2, 1, 128) or not np.isfinite(state).all():
                raise ValueError('Invalid speech activity state')
            self.state = state
            self.context = samples[:, -64:]
            probability = float(value.item())
            probabilities.append(probability)
            if probability >= .5:
                self.speech_frames = min(16000, self.speech_frames + 512)
        voiced = max(probabilities, default=0) >= (.35 if self.active else .5)
        if voiced:
            self.active = True
            self.quiet_frames = 0
        else:
            self.quiet_frames += frames
            if self.quiet_frames >= QUIET_RESET_FRAMES:
                self.active = False
                self.speech_frames = 0
        return voiced, self.speech_frames >= 3200
