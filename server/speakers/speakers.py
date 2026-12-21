"""Meeting-scoped voice numbers. Reference vectors stay only in server RAM."""
from dataclasses import dataclass, field
from pathlib import Path
import threading
import numpy as np
from .speaker_quality import SpeechQuality
from server.storage.annotations import speaker_root

RATE = 16000
MODEL_PATH = Path(__file__).resolve().parents[2] / 'work/speaker-models/campplus-multilingual.onnx'


def unit(vector):
    value = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(value))
    if value.ndim != 1 or not np.isfinite(value).all() or norm < 1e-8:
        raise ValueError('Invalid speaker embedding')
    return value / norm


def narrow_wave(wave):
    spectrum = np.fft.rfft(wave)
    frequency = np.fft.rfftfreq(len(wave), 1/RATE)
    spectrum[(frequency < 100) | (frequency > 3400)] = 0
    return np.fft.irfft(spectrum, n=len(wave)).astype(np.float32)


def narrow_profile(wave):
    power = np.abs(np.fft.rfft(wave)) ** 2
    frequency = np.fft.rfftfreq(len(wave), 1/RATE)
    upper = float(power[frequency > 3900].sum() / max(float(power.sum()), 1e-12))
    # Linear 8→16kHz conversion retains images above 4kHz. Detect the actual
    # interpolation relation as well as ordinary band-limited conversion.
    middle = (wave[:-2:2] + wave[2::2]) / 2
    odd = wave[1:-1:2][:len(middle)]
    residual = float(np.mean((odd-middle)**2) / max(float(np.mean(wave**2)),1e-12)) if len(middle) else 1.
    resampled = residual < .00001
    return upper < .001 or resampled, resampled


def is_narrow(wave):
    return narrow_profile(wave)[0]


def normalize_voice(wave):
    if not len(wave):return wave
    rms = float(np.sqrt(np.mean(wave*wave)))
    if rms < 1e-6 or rms >= .02:return wave
    gain = min(20.,.05/rms,.95/max(float(np.max(np.abs(wave))),1e-8))
    return wave*max(1.,gain)


class SpeakerEncoder:
    def __init__(self, path=MODEL_PATH):
        import sherpa_onnx
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(path), num_threads=2, provider='cpu', debug=False)
        if not config.validate():
            raise ValueError('Speaker model is unavailable')
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self.quality = SpeechQuality()
        self.lock = threading.Lock()

    def _embedding(self, wave):
        stream = self.extractor.create_stream()
        stream.accept_waveform(sample_rate=RATE, waveform=np.ascontiguousarray(wave))
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            return None
        return unit(self.extractor.compute(stream))

    def _short_input_evidence(self, wave, check_turns):
        # Too little voice for an identity is not proof of either speech or
        # silence. Final short inputs still need the full speech check; otherwise
        # an isolated click/decay can survive as Whisper's "you"/"thank you".
        if check_turns and int(.2 * RATE) <= len(wave) <= 9 * RATE:
            quality = (self.quality.analyze(wave, True, allow_short=True) if len(wave)<int(.8*RATE)
                       else self.quality.analyze(wave, True))
            return {**quality, 'status': 'insufficient',
                    'full_input_checked': quality.get('speech_s', -1) == 0}
        return {'status': 'insufficient'}

    def encode(self, pcm, check_turns=False, *, allow_short_match=False):
        # This copy is only for voice features. ASR retains the original PCM.
        recorded_wave = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768
        wave = normalize_voice(recorded_wave)
        original_wave = wave
        blocks = [wave[i:i+1600] for i in range(0,len(wave),1600)]
        voiced = [i for i,block in enumerate(blocks)
                  if len(block) and float(np.sqrt(np.mean(block*block))) >= .003]
        if not voiced:
            return self._short_input_evidence(original_wave, check_turns)
        wave = wave[voiced[0]*1600:min(len(wave),(voiced[-1]+1)*1600)]
        duration = len(wave)/RATE
        short_match = False
        if duration < .8:
            if not allow_short_match or duration < .45:
                return self._short_input_evidence(original_wave, check_turns)
            quality = self.quality.analyze(wave, check_turns, allow_short=True)
            if quality['status'] != 'ok' or quality.get('speech_s', 0) < .4 or quality.get('overlap_s', 0) >= .12:
                return self._short_input_evidence(original_wave, check_turns)
            short_match = True
        else:
            quality = self.quality.analyze(wave,check_turns)
            if quality['status'] != 'ok':
                # Voice-feature edge trimming is not proof that the discarded quiet
                # samples contained no words. Recheck the complete original input
                # before allowing ASR to discard an explicitly non-speech result.
                if quality['status'] == 'insufficient' and quality.get('speech_s',-1) == 0 and check_turns and len(original_wave) <= 9*RATE:
                    complete = self.quality.analyze(original_wave,True) if len(wave) != len(original_wave) else quality
                    if (complete.get('speech_s',-1)>0 and len(recorded_wave)<=int(1.6*RATE)
                            and original_wave is not recorded_wave):
                        # Feature gain can turn a quiet decay into a spurious voice.
                        # The boosted trimmed input already has exactly zero speech;
                        # verify the entire ORIGINAL PCM before certifying noise.
                        complete = self.quality.analyze(recorded_wave,True)
                    quality = {**quality,'full_input_checked':complete.get('speech_s',-1) == 0}
                return quality
        size = min(len(wave),3*RATE)
        offsets = sorted({0,(len(wave)-size)//2,len(wave)-size}) if (check_turns and not short_match) else [0]
        vectors, channels = [], []
        with self.lock:
            for offset in offsets:
                crop = wave[offset:offset+size]
                vector = self._embedding(crop)
                channel = self._embedding(narrow_wave(crop))
                if vector is not None and channel is not None:
                    vectors.append(vector);channels.append(channel)
        if not vectors:
            return {'status':'insufficient'}
        if any(float(a@b) < .45 for a in vectors for b in vectors):
            return {'status':'mixed'}
        narrow, resampled = narrow_profile(wave)
        return {'status':'ok','embedding':unit(np.mean(vectors,axis=0)),
                'channel_embedding':unit(np.mean(channels,axis=0)),
                'narrowband':narrow,'narrowband_resampled':resampled,'duration':duration,
                'speech_s':quality['speech_s'],'overlap_s':quality['overlap_s'],
                **({'short_match_only':True} if short_match else {})}


@dataclass
class Voice:
    number: int
    samples: list = field(default_factory=list)
    channel_samples: list = field(default_factory=list)
    fullband: bool = True


def retain(samples, vector):
    return samples[:1] + (samples[1:] + [vector])[-5:]


class SpeakerRegistry:
    """Only the asyncio session owner mutates this registry."""
    def __init__(self, first_number=1):
        import uuid
        self.scope = uuid.uuid4().hex
        self.voices = []
        self.pending_voices = []
        self.next_number = first_number
        self.revision = 0

    def identify(self, analysis, update=False, *, allow_new=True, merges=None):
        status = analysis.get('status','unavailable')
        if status != 'ok':
            return {'speaker_id':None,'speaker_status':status}
        vector = unit(analysis['embedding'])
        channel = unit(analysis['channel_embedding']) if 'channel_embedding' in analysis else None
        narrow = bool(analysis.get('narrowband',False))
        scores = []
        for voice in self.voices:
            use_channel = channel is not None and (narrow or not voice.fullband)
            samples = voice.channel_samples if use_channel else voice.samples
            query = channel if use_channel else vector
            if samples:
                scores.append((max(float(query@sample) for sample in samples),voice,use_channel))
        scores.sort(key=lambda item:item[0],reverse=True)
        if merges:
            # User-merged profiles are evidence for one person, not competing
            # people. Keep their reference vectors separate so undo is lossless.
            people = {}
            for item in scores:
                people.setdefault(speaker_root(item[1].number, merges), item)
            scores = list(people.values())
        best, voice, use_channel = scores[0] if scores else (-1,None,narrow)
        short_match = bool(analysis.get('short_match_only', False))
        threshold, margin = (.65,.10) if use_channel else (.6,.08)
        if use_channel and analysis.get('duration',0) < 1.6:
            threshold, margin = max(threshold,.72), max(margin,.12)
        if short_match:
            threshold, margin = max(threshold,.66), max(margin,.12)
        if scores and best >= threshold and (len(scores)==1 or best-scores[1][0] >= margin):
            # A naturally dark spectrum can trigger the narrowband heuristic.
            # A weak channel-only match must not override original features that
            # fall below the existing novelty floor. Exact linear 8→16 kHz
            # interpolation is separate evidence of a changed recording channel.
            if (use_channel and narrow and not analysis.get('narrowband_resampled',False)
                    and best < .72 and voice.samples
                    and max(float(vector@sample) for sample in voice.samples) < .45):
                return {'speaker_id':None,'speaker_status':'uncertain'}
            if update and not short_match and best >= .72 and analysis.get('duration',0) >= 1.6:
                self.revision += 1
                if not narrow:
                    voice.samples = retain(voice.samples,vector) if voice.fullband else [vector]
                    voice.fullband = True
                if channel is not None:
                    voice.channel_samples = retain(voice.channel_samples,channel)
            # Preserve the raw match; presentation resolves the user's merge.
            # Undo can then reveal the original attribution on future captions too.
            return {'speaker_id':voice.number,'speaker_status':'provisional' if short_match else 'matched','speaker_similarity':round(best,3)}
        if analysis.get('duration',0) < 1.6 or (scores and best >= .45):
            return {'speaker_id':None,'speaker_status':'uncertain'}
        if not allow_new:
            return {'speaker_id':None,'speaker_status':'uncertain'}
        if len(self.voices) + len(self.pending_voices) >= 1024 or self.next_number > 1_000_000:
            return {'speaker_id':None,'speaker_status':'capacity'}
        voice = Voice(self.next_number,[vector],[] if channel is None else [channel],not narrow)
        self.next_number += 1
        self.voices.append(voice)
        self.revision += 1
        return {'speaker_id':voice.number,'speaker_status':'new'}
