"""Immutable provenance for a narrow inherited-clock optimization.

Server callers own invocation provenance: UUIDs/options must come from actual
calls, not JSON returned by a worker. In particular, the caller binds each head
invocation to its exact current PCM prefix. Failure always means using the
existing two-head verification; no text here becomes a final transcript.
"""
from dataclasses import dataclass, replace
import hashlib
import json
import math
import unicodedata
import uuid

from server.pipeline.caption_state import AudioSpan
from .korean_clauses import ambiguous_comparison
from .qwen_sentences import candidates, inherited_korean_probe, lexical, signature, tail as rebase_tail, verified_probe


SELECTED = frozenset(('ko', 'en', 'ru', 'vi', 'km', 'bn'))
QWEN = frozenset(('ko', 'en', 'ru', 'vi'))
MODEL = 'Qwen3-ASR-1.7B'
RATE = 16000
BAD_RESULT = ('decode_cap_reached', 'truncated', 'repetition_rejected', 'repetition_suspected',
              'korean_refined', 'korean_loanword', 'context_refined', 'terminology_refined',
              'term_occurrence_refined', 'negative_edge_refined', 'food_echo_refined', 'script_header_rechecked')


@dataclass(frozen=True)
class TimingOrigin:
    span: AudioSpan
    pcm_sha256: str
    text: str
    alignment_sha256: str
    model_instance: str
    inference_id: str
    original_span: AudioSpan
    original_pcm_sha256: str
    offset_frames: int = 0
    model: str = MODEL
    auto_language: bool = True
    quiet_boost: bool = False
    repetition_penalty: float = 1.1
    input_gain: float = 1.


def _uuid(value):
    try:
        return isinstance(value, str) and uuid.UUID(value).hex == value and uuid.UUID(value).int != 0
    except (ValueError, TypeError, AttributeError):
        return False


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def _span(value):
    return (isinstance(value, AudioSpan) and value.source in ('system', 'mic')
            and type(value.start) is int and type(value.end) is int and 0 <= value.start < value.end)


def _pcm(span, audio):
    if not _span(span) or not isinstance(audio, (bytes, bytearray)):
        return None
    value = bytes(audio)
    return value if len(value) == 2 * (span.end - span.start) else None


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _alignment_sha(alignment):
    try:
        return _sha(json.dumps(alignment, sort_keys=True, ensure_ascii=False,
                               separators=(',', ':'), allow_nan=False).encode('utf-8'))
    except (ValueError, TypeError, UnicodeError):
        return None


def _positive_alignment(alignment, text, frames):
    if (not isinstance(alignment, dict) or not isinstance(text, str) or not text.strip()
            or len(text) > 4096 or alignment.get('text') != text
            or type(frames) is not int or not 0 < frames <= 20 * RATE
            or type(alignment.get('audio_frames')) is not int or alignment['audio_frames'] != frames
            or alignment.get('aligned_prefix_chars') is not None):
        return False
    pieces = alignment.get('pieces')
    if not isinstance(pieces, list) or not pieces:
        return False
    end_char = 0
    last_end = 0.
    try:
        for piece in pieces:
            x, y, a, b = (piece[key] for key in ('start_char', 'end_char', 'start_s', 'end_s'))
            if (type(x) is not int or type(y) is not int or not end_char <= x < y <= len(text)
                    or lexical(text[end_char:x]) or not lexical(text[x:y])
                    or any(type(t) not in (int, float) or not math.isfinite(t) for t in (a, b))
                    or not 0 <= a < b <= frames / RATE + 1 / RATE
                    or a < last_end - .02):
                return False
            end_char, last_end = y, b
        return not lexical(text[end_char:]) and _alignment_sha(alignment) is not None
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _options(options):
    if not isinstance(options, dict) or options.get('auto_language') is not True:
        return False
    languages = options.get('languages')
    return (isinstance(languages, (tuple, list)) and len(languages) == 4
            and all(isinstance(code, str) for code in languages) and set(languages) == QWEN
            and options.get('quiet_boost') is False
            and type(options.get('repetition_penalty')) in (int, float) and options['repetition_penalty'] == 1.1
            and options.get('korean_refine', False) is False
            and not any(options.get(key) for key in ('vocabulary', 'hints', 'hotwords', 'system_prompt', 'prefix', 'expected_text')))


def _result(result, frames):
    return (isinstance(result, dict) and result.get('type') == 'result'
            and result.get('language') == 'ko' and result.get('reliable') is True
            and type(result.get('audio_prefix_frames')) is int and result['audio_prefix_frames'] == frames
            and type(result.get('input_gain')) in (int, float) and result['input_gain'] == 1.
            and not any(result.get(key) for key in BAD_RESULT)
            and _positive_alignment(result.get('sentence_alignment'), result.get('text'), frames))


def create(result, source_span, source_audio, *, model_instance, inference_id,
           auto_language, selected, options=None, vocabulary=(), korean_refine=False, model=MODEL):
    """Capture only a server-confirmed ordinary full-owned BASE auto-Korean result."""
    audio = _pcm(source_span, source_audio)
    if (audio is None or not _uuid(model_instance) or not _uuid(inference_id)
            or model != MODEL or auto_language is not True or korean_refine is not False or vocabulary
            or not isinstance(selected, (tuple, list)) or len(selected) != 6
            or not all(isinstance(code, str) for code in selected) or set(selected) != SELECTED
            or not _options(options) or not isinstance(result, dict)
            or result.get('primary_preview_complete') is not True or not _result(result, len(audio) // 2)):
        return None
    digest = _sha(audio)
    return TimingOrigin(source_span, digest, result['text'], _alignment_sha(result['sentence_alignment']),
                        model_instance, inference_id, source_span, digest)


def validate(origin, observed, source_span, audio, model_instance=None):
    """Check an exact old observation against unchanged PCM at the current owner start."""
    current = _pcm(source_span, audio)
    if (not isinstance(origin, TimingOrigin) or current is None or not _span(origin.span)
            or not _span(origin.original_span) or not _uuid(origin.model_instance) or not _uuid(origin.inference_id)
            or model_instance is not None and (not _uuid(model_instance) or model_instance != origin.model_instance)
            or origin.model != MODEL or origin.auto_language is not True or origin.quiet_boost is not False
            or type(origin.repetition_penalty) not in (int, float) or origin.repetition_penalty != 1.1
            or type(origin.input_gain) not in (int, float) or origin.input_gain != 1.
            or type(origin.offset_frames) is not int or origin.offset_frames < 0
            or origin.span.source != origin.original_span.source
            or origin.span.start != origin.original_span.start + origin.offset_frames
            or origin.span.end != origin.original_span.end
            or origin.original_span.end - origin.original_span.start > 20 * RATE
            or source_span.source != origin.span.source or source_span.start != origin.span.start
            or source_span.end < origin.span.end
            or not all(_digest(value) for value in (origin.pcm_sha256, origin.alignment_sha256, origin.original_pcm_sha256))):
        return False
    frames = origin.span.end - origin.span.start
    return (_positive_alignment(observed, origin.text, frames)
            and _alignment_sha(observed) == origin.alignment_sha256
            and _sha(current[:frames * 2]) == origin.pcm_sha256
            and (origin.offset_frames != 0 or origin.pcm_sha256 == origin.original_pcm_sha256))


def derive(origin, observed, tail, cut_frames, source_span, source_audio):
    """Hash the actual child subset while retaining the original model-input identity."""
    if (not validate(origin, observed, source_span, source_audio) or type(cut_frames) is not int
            or not 0 < cut_frames < origin.span.end - origin.span.start or not isinstance(tail, dict)):
        return None
    expected = rebase_tail(observed, tail.get('text'), cut_frames)
    frames = origin.span.end - origin.span.start - cut_frames
    if (not _positive_alignment(tail, tail.get('text'), frames) or expected is None
            or _alignment_sha(expected) != _alignment_sha(tail)):
        return None
    audio = _pcm(source_span, source_audio)
    subset = audio[cut_frames * 2:(cut_frames + frames) * 2]
    return replace(origin, span=AudioSpan(origin.span.source, origin.span.start + cut_frames, origin.span.end),
                   pcm_sha256=_sha(subset), text=tail['text'], alignment_sha256=_alignment_sha(tail),
                   offset_frames=origin.offset_frames + cut_frames)


def _literal(text):
    return ' '.join(unicodedata.normalize('NFC', text).split())


def _clause(alignment, proposed):
    return next((index for index in candidates(alignment['text'], 'ko', aligned_continuation=True)
                 if signature(alignment['text'][:index]) == proposed['key']), None)


def _words(alignment, stop):
    pieces = alignment['pieces']
    if any(piece['start_char'] < stop < piece['end_char'] for piece in pieces):
        return None
    return [(_literal(alignment['text'][p['start_char']:p['end_char']]), p['start_s'], p['end_s'])
            for p in pieces if p['end_char'] <= stop]


def strict_single_inherited(origin, observed, head, source_span, audio, model_instance, *,
                            head_options, head_model_instance, head_inference_id):
    """Return an existing strict cut or abstain; invocation metadata is server-owned."""
    if (not validate(origin, observed, source_span, audio, model_instance)
            or not _uuid(head_model_instance) or head_model_instance != model_instance
            or not _uuid(head_inference_id) or head_inference_id == origin.inference_id
            or not _options(head_options)):
        return None
    available = source_span.end - source_span.start
    proposed = inherited_korean_probe(observed, origin.text, available)
    if proposed is None:
        return None
    frames = proposed['word_end_frames'] + round(.12 * RATE)
    if frames > available or not _result(head, frames):
        return None
    alignment = head['sentence_alignment']
    fresh_proposed = inherited_korean_probe(alignment, head['text'], available)
    if (fresh_proposed is None or fresh_proposed['key'] != proposed['key']
            or abs(fresh_proposed['word_end_frames'] - proposed['word_end_frames']) > round(.12 * RATE)
            or abs(alignment['audio_frames'] - observed['audio_frames']) < round(.24 * RATE)):
        return None
    fresh_span = AudioSpan(source_span.source, source_span.start, source_span.start + frames)
    original = origin.original_span
    overlap = max(0, min(original.end, fresh_span.end) - max(original.start, fresh_span.start))
    if original.end - original.start + frames - 2 * overlap < round(.24 * RATE):
        return None
    old_stop, fresh_stop = _clause(observed, proposed), _clause(alignment, fresh_proposed)
    if old_stop is None or fresh_stop is None:
        return None
    old_text, fresh_text = observed['text'][:old_stop], head['text'][:fresh_stop]
    if (_literal(old_text) != _literal(fresh_text)
            or ambiguous_comparison(_literal(old_text).rstrip(',，'))
            or ambiguous_comparison(_literal(fresh_text).rstrip(',，'))):
        return None
    old_words, fresh_words = _words(observed, old_stop), _words(alignment, fresh_stop)
    if (not old_words or not fresh_words or len(old_words) != len(fresh_words)
            or any(a[0] != b[0] or abs(a[1] - b[1]) > .16 + 1e-9 or abs(a[2] - b[2]) > .12 + 1e-9
                   for a, b in zip(old_words, fresh_words))):
        return None
    cut = verified_probe(alignment, observed, 'ko', source_span.start, source_span.end, tight=True)
    if (not cut or cut.get('agreed') is not True or cut.get('clock_agreed') is not True
            or cut.get('body_clock_agreed') or cut.get('brief_clock_agreed')
            or _literal(cut.get('text', '')) != _literal(old_text)
            or not source_span.start < cut['sample'] < fresh_span.end):
        return None
    return cut
