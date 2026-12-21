"""Bounded local speech/overlap checks; these local frame classes are not identities."""
from pathlib import Path
import numpy as np

MODEL_PATH = Path(__file__).resolve().parents[2] / 'work/speaker-models/speaker-segmentation.onnx'
RATE = 16000
WINDOW = 160000
RECEPTIVE_FIELD = 991
SHIFT = 270


def frame_summary(scores, length):
    if scores.ndim != 2 or scores.shape[1] != 7 or not np.isfinite(scores).all():
        raise ValueError('Invalid speech segmentation output')
    # Right padding supplies context, not extra recorded speech.
    centers = np.arange(len(scores)) * SHIFT + RECEPTIVE_FIELD / 2
    classes = scores[centers < length].argmax(axis=-1)
    return {'speech_s': float(np.count_nonzero(classes > 0) * SHIFT / RATE),
            'overlap_s': float(np.count_nonzero(classes >= 4) * SHIFT / RATE)}


class SpeechQuality:
    def __init__(self, path=MODEL_PATH):
        if not Path(path).is_file():
            raise FileNotFoundError('Speech segmentation model not installed')
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), options, providers=['CPUExecutionProvider'])
        metadata = self.session.get_modelmeta().custom_metadata_map
        expected = {'model_type':'pyannote-segmentation-3.0','sample_rate':'16000',
                    'num_classes':'7','receptive_field_size':'991','receptive_field_shift':'270'}
        if any(metadata.get(key) != value for key, value in expected.items()):
            raise ValueError('Unsupported speech segmentation model')

    def analyze(self, wave, check_turns=False, *, allow_short=False):
        size = min(len(wave), 3 * RATE)
        if size < int((.2 if allow_short else .8) * RATE):
            return {'status':'insufficient','speech_s':0.,'overlap_s':0.}
        offsets = sorted({0, (len(wave)-size)//2, len(wave)-size}) if check_turns else [0]
        speech = overlap = 0.
        mixed = False
        for offset in offsets:
            crop = wave[offset:offset+size]
            padded = np.pad(crop, (0, WINDOW-len(crop))).astype(np.float32)[None,None,:]
            scores = self.session.run(None, {'x':padded})[0]
            if scores.ndim != 3 or scores.shape[0] != 1:
                raise ValueError('Invalid speech segmentation dimensions')
            value = frame_summary(scores[0], len(crop))
            speech = max(speech,value['speech_s'])
            overlap = max(overlap,value['overlap_s'])
            mixed = mixed or value['overlap_s'] >= max(.35,.25*value['speech_s'])
        status = 'insufficient' if speech < .6 else 'mixed' if mixed else 'ok'
        return {'status':status,'speech_s':speech,'overlap_s':overlap}
