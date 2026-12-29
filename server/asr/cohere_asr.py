"""Bounded, cancellable Cohere Transcribe 2.0 decoding with built-in word timestamps."""
import math
import re
import time
from types import SimpleNamespace

LANGUAGES = {'ko': 'Korean', 'en': 'English', 'vi': 'Vietnamese'}

_HANGUL = re.compile(r'[가-힣ㄱ-ㅣ]')
_LATIN = re.compile(r'[A-Za-z]')
_VIET_DIACRITICS = re.compile(
    r'[ăâđêôơưĂÂĐÊÔƠƯàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]'
)
_FOREIGN_EAST_ASIAN = re.compile(r'[\u3040-\u30ff\u4e00-\u9fff]')


def detect_language(text, candidates):
    """Infer transcript language among supported candidates, rejecting kana/CJK drift."""
    if not text or not text.strip():
        return None
    if _FOREIGN_EAST_ASIAN.search(text):
        return None
    if 'vi' in candidates and _VIET_DIACRITICS.search(text):
        return 'vi'
    ko = len(_HANGUL.findall(text))
    en = len(_LATIN.findall(text))
    if ko == 0 and en == 0:
        return None
    if ko > 0 and en == 0:
        return 'ko'
    if en > 0 and ko == 0:
        return 'en'
    # Mixed Korean/English: Korean dominates when Hangul characters are at least half of Latin count.
    return 'ko' if ko * 2 >= en else 'en'


def _extract_words(output):
    words = []
    for seg in (getattr(output, 'segments', None) or ()):
        for w in seg.get('words', ()):
            text = w.get('text') or w.get('word') or ''
            if not text:
                continue
            words.append({
                'word': text,
                'start_s': float(w['start']),
                'end_s': float(w['end']),
            })
    return words


def _slice_owned_words(words, left_s, owned_s, *, has_right_context=False):
    """Select words whose midpoint falls inside the owned interval [left_s, left_s + owned_s]."""
    owned = []
    right_limit = left_s + owned_s + (0.0 if has_right_context else 0.05)
    for w in words:
        mid = 0.5 * (w['start_s'] + w['end_s'])
        if left_s <= mid < right_limit and (not has_right_context or w['start_s'] < left_s + owned_s):
            start = max(0.0, w['start_s'] - left_s)
            end = min(owned_s, max(start, w['end_s'] - left_s))
            owned.append({
                'word': w['word'],
                'start_s': round(start, 3),
                'end_s': round(end, 3),
            })
    return owned


def transcribe(model, waveform, request, check_cancel):
    language = request['language']
    if language not in LANGUAGES:
        raise ValueError('Unsupported Cohere ASR language')
    automatic = request.get('auto_language') is True
    candidates = request.get('languages', list(LANGUAGES))
    if not candidates or any(code not in LANGUAGES for code in candidates):
        raise ValueError('Unsupported Cohere ASR candidates')

    left_frames = int(request.get('left_context_frames') or 0)
    right_frames = int(request.get('right_context_frames') or 0)
    if left_frames < 0 or right_frames < 0 or left_frames + right_frames >= len(waveform):
        raise ValueError('Invalid context frames')
    owned_frames = len(waveform) - left_frames - right_frames
    has_context = left_frames > 0 or right_frames > 0
    duration = len(waveform) / 16000
    cap = min(768, max(48, math.ceil(duration * 24)))
    from .asr_utils import highpass_rumble, quiet_normalize
    waveform = highpass_rumble(waveform)
    input_gain = 1.0
    if request.get('quiet_boost') is True:
        waveform, input_gain = quiet_normalize(waveform)

    want_align = bool(request.get('align_sentences') is True or has_context)
    check_cancel()
    begin = time.perf_counter()

    transcript_mode = request.get('transcript_mode', 'clean')
    if transcript_mode not in ('clean', 'verbatim'):
        transcript_mode = 'clean'

    def _run(lang_arg, align):
        return model.generate(
            waveform,
            language=lang_arg,
            transcript_mode=transcript_mode,
            max_tokens=cap,
            word_timestamps=align,
        )

    out = _run('auto' if automatic else language, want_align)
    check_cancel()
    raw_text = (getattr(out, 'text', '') or '').strip()
    words = _extract_words(out) if want_align else []

    if has_context:
        left_s = left_frames / 16000
        owned_s = owned_frames / 16000
        owned_words = _slice_owned_words(words, left_s, owned_s, has_right_context=right_frames > 0)
        value = ' '.join(w['word'] for w in owned_words).strip()
        words = owned_words
    else:
        value = raw_text

    detected = detect_language(value, candidates) if automatic else language

    # Guard against Japanese/CJK script drift under <unklang> on short Korean/English audio.
    if automatic and value and _FOREIGN_EAST_ASIAN.search(value):
        retry_lang = 'ko' if (_HANGUL.search(value) and 'ko' in candidates) else (language if language in candidates else candidates[0])
        out = _run(retry_lang, want_align)
        check_cancel()
        raw_text = (getattr(out, 'text', '') or '').strip()
        words = _extract_words(out) if want_align else []
        if has_context:
            left_s = left_frames / 16000
            owned_s = owned_frames / 16000
            words = _slice_owned_words(words, left_s, owned_s, has_right_context=right_frames > 0)
            value = ' '.join(w['word'] for w in words).strip()
        else:
            value = raw_text
        detected = detect_language(value, candidates) or retry_lang

    from .asr_utils import pathological
    rejected = pathological({'text': value})
    tokens = int(getattr(out, 'generation_tokens', 0) or 0)
    elapsed = time.perf_counter() - begin

    extra = {}
    if words and not rejected:
        extra['word_timings'] = words
    if request.get('align_sentences') is True and words and not rejected:
        from .qwen_sentences import candidates as sentence_candidates, snapshot
        alignment_language = detected if automatic else language
        if alignment_language in LANGUAGES and sentence_candidates(value, alignment_language, aligned_continuation=True):
            items = [
                SimpleNamespace(text=w['word'], start_time=w['start_s'], end_time=w['end_s'])
                for w in words
            ]
            aligned = snapshot(value, items, owned_frames, allow_partial=True)
            if aligned is not None:
                extra['sentence_alignment'] = aligned

    return {
        'text': '' if rejected else value,
        'language': detected,
        'reliable': bool(value and not rejected and detected in candidates),
        'decode_cap': cap,
        'decode_cap_reached': tokens >= cap,
        'generation_tokens': tokens,
        'first_visible_text_s': elapsed if value else None,
        'repetition_rejected': rejected,
        'input_gain': input_gain,
        **({'audio_prefix_frames': owned_frames, 'audio_prefix_s': owned_frames / 16000} if has_context else {}),
        **extra,
    }
