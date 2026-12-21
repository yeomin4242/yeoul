"""Bounded, cancellable Qwen3-ASR decoding; no translation or Whisper retries."""
import math
import time

LANGUAGES = {'ko':'Korean', 'en':'English', 'ru':'Russian', 'vi':'Vietnamese'}
CODES = {name.casefold():code for code,name in LANGUAGES.items()}


def transcribe(model, waveform, request, check_cancel, aligner=None):
    language = request['language']
    if language not in LANGUAGES:
        raise ValueError('Unsupported Qwen ASR language')
    automatic = request.get('auto_language') is True
    candidates = request.get('languages', list(LANGUAGES))
    if not candidates or any(code not in LANGUAGES for code in candidates):
        raise ValueError('Unsupported Qwen ASR candidates')
    duration = len(waveform) / 16000
    cap = min(512, max(48, math.ceil(duration * 24)))
    begin = time.perf_counter()
    input_gain = 1.0
    if request.get('quiet_boost') is True:
        from .asr_utils import quiet_normalize
        waveform, input_gain = quiet_normalize(waveform)
    text = []
    detected = language if not automatic else None
    first = None
    tokens = 0
    check_cancel()
    # Only internal, evidence-selected retries relax repetition suppression.
    # Ordinary live decoding retains its measured default.
    penalty=request.get('repetition_penalty',1.1)
    if isinstance(penalty,bool) or penalty not in (1.0,1.1):raise ValueError('Unsupported repetition penalty')
    options = dict(max_tokens=cap, temperature=0.0, repetition_penalty=penalty,
                   language=None if automatic else LANGUAGES[language])
    if request.get('vocabulary'):
        from server.intelligence.meeting_context import bounded_whisper_hint
        hint, _, _ = bounded_whisper_hint(request['vocabulary'], model._tokenizer.encode)
        if hint:options['system_prompt'] = hint
    stream = model.stream_transcribe(waveform, **options)
    try:
        for part in stream:
            check_cancel()
            if part.text:
                if first is None:first = time.perf_counter() - begin
                text.append(part.text)
            if automatic and part.language:
                detected = CODES.get(part.language.strip().casefold())
            tokens = max(tokens, part.generation_tokens)
    finally:
        stream.close()
    check_cancel()
    value = ''.join(text).strip()
    from .asr_utils import pathological
    rejected = pathological({'text':value})
    extra = {}
    if request.get('align_sentences') is True and aligner is not None and not rejected:
        from .qwen_sentences import candidates as sentence_candidates, snapshot
        alignment_language = detected if automatic else language
        if sentence_candidates(value, alignment_language, aligned_continuation=True):
            check_cancel()
            alignment_begin = time.perf_counter()
            try:
                items = aligner.generate(waveform, value, LANGUAGES[alignment_language])
                aligned = snapshot(value, items, len(waveform), allow_partial=True)
                if aligned is not None:extra['sentence_alignment'] = aligned
            except Exception as error:
                extra['sentence_alignment_error'] = type(error).__name__
            extra['sentence_alignment_s'] = time.perf_counter() - alignment_begin
            check_cancel()
    return {'text':'' if rejected else value, 'language':detected,
            'reliable':bool(value and not rejected and detected in candidates),
            'decode_cap':cap, 'decode_cap_reached':tokens >= cap,
            'generation_tokens':tokens, 'first_visible_text_s':first,
            'repetition_rejected':rejected, 'input_gain':input_gain, **extra}
