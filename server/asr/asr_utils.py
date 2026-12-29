"""Shared ASR signal and output quality helpers."""
import math
import re
import numpy as np


def highpass_rumble(wave, cutoff_hz=85.0, sample_rate=16000):
    """Remove sub-vocal DC offset and low-frequency fan/HVAC rumble without ringing."""
    if len(wave) < 512 or not np.any(wave):
        return wave
    spectrum = np.fft.rfft(wave.astype(np.float32, copy=False))
    freqs = np.fft.rfftfreq(len(wave), 1.0 / sample_rate)
    mask = 1.0 / np.sqrt(1.0 + (cutoff_hz / np.maximum(freqs, 1e-6)) ** 4)
    mask[0] = 0.0
    return np.fft.irfft(spectrum * mask, n=len(wave)).astype(np.float32)


def quiet_normalize(wave):
    """Apply bounded gain recovery for quiet, independently confirmed speech."""
    if not len(wave):
        return wave, 1.0
    rms = float(np.sqrt(np.mean(np.square(wave))))
    peak = float(np.max(np.abs(wave)))
    if not 0.003 <= rms < 0.06 or not 0 < peak < 0.6:
        return wave, 1.0
    gain = min(4.0, 0.1 / rms, 0.95 / peak)
    return (wave * gain).astype(np.float32), gain


def repetitive_preview(text):
    words = re.findall(r'\w+', text.casefold())
    return any(len(set(words[i:i + 5])) == 1 for i in range(len(words) - 4))


def pathological(result):
    """Detect degenerate single-character or phrase repetition loops."""
    text = result.get('text', '').strip()
    if len(text) < 80:
        return False
    return bool(re.search(r'(\S)\1{23,}', text) or re.search(r'(.{2,48}?)\1{7,}', text))


def low_confidence(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value < -1.2


def weak_word_evidence(result):
    """Return True when word timings show low-probability or degenerate durations."""
    try:
        words = [w for w in result.get('word_timings', []) if any(c.isalnum() for c in w['word'])]
        if not words:
            return False
        if any(
            not all(isinstance(w[k], (int, float)) and math.isfinite(w[k]) for k in ('start_s', 'end_s', 'probability'))
            for w in words
        ):
            return False
        return min(w['probability'] for w in words) < 0.2 or all(w['end_s'] - w['start_s'] < 0.04 for w in words)
    except (KeyError, TypeError):
        return False
