"""Immutable evidence contracts; mutable captions remain wire projections."""
from dataclasses import dataclass
import json


def freeze(value):
    if isinstance(value, dict):
        return tuple((key, freeze(item)) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class AudioSpan:
    source: str
    start: int
    end: int

    def __post_init__(self):
        if self.start < 0 or self.end < self.start:
            raise ValueError('Invalid audio span')

    def covers(self, other):
        return self.source == other.source and self.start <= other.start and self.end >= other.end


@dataclass(frozen=True)
class QwenCallIdentity:
    model_instance: str
    inference_id: str


@dataclass(frozen=True)
class QwenHeadInvocation:
    """Server-created call provenance; JSON worker output cannot supply it."""
    span: AudioSpan
    pcm_sha256: str
    model_instance: str
    inference_id: str
    options_json: str


@dataclass(frozen=True)
class QwenProbeAttempt:
    """Host-started confirmed probe; never reconstructed from worker JSON."""
    request: object
    key: str
    word_end_frames: int
    invocation: QwenHeadInvocation
    deferred_retry: bool = False
    exhausted: bool = False


@dataclass(frozen=True)
class QwenProbeDeferred:
    """One scheduling permit; contains no request, alignment or ASR result."""
    span: AudioSpan
    pcm_sha256: str
    key: str
    word_end_frames: int
    wide_frames: int
    invocation: QwenHeadInvocation


@dataclass(frozen=True)
class LanguageEvidence:
    span: AudioSpan
    language: str
    reliable: bool
    method: str

    def applies_to(self, owner):
        return self.reliable and self.span.covers(owner)


@dataclass(frozen=True)
class RecognitionState:
    values: tuple

    @classmethod
    def capture(cls, caption):
        names=('source','language','target','start','text','speech_observed','speech_end','script_probe_frames','sentence_probe_key','sentence_probe_end','sentence_probe_deferred','recognition_terms','naming_question',
               'language_confirmed','language_recheck_reliable','language_recheck_end','qwen_korean_loanword',
               'left_context_language','previous_language','left_parent_id','left_context',
               'left_context_prefix','left_speaker_id','left_speaker_status','right_context',
               'speaker_id','speaker_status','quiet_boost','replay_gain','stable_text','repetition_suspected','language_anchors','language_evidence','observation')
        return cls(tuple((name,freeze(getattr(caption,name))) for name in names if hasattr(caption,name)))

    def __getattr__(self, name):
        for key, value in self.values:
            if key == name:
                return value
        raise AttributeError(name)


@dataclass(frozen=True)
class ASRRequest:
    span: AudioSpan
    audio: bytes
    language_candidates: tuple
    caption: RecognitionState
    sentence_alignment: str = ''
    preview_probes_allowed: bool = True
    sentence_origin: object = None

    @classmethod
    def capture(cls, job):
        span = AudioSpan(job.caption.source, job.caption.start, job.end)
        if len(job.audio) != 2 * (span.end - span.start):
            raise ValueError('ASR request span does not match PCM')
        aligned=getattr(job.caption,'last_sentence_alignment',None)
        from server.asr.qwen_timing_origin import TimingOrigin
        origin=getattr(job.caption,'last_sentence_origin',None)
        if getattr(job.caption,'last_sentence_origin_owner','')!=getattr(job.caption,'identity',None):origin=None
        return cls(span, bytes(job.audio), tuple(job.language_candidates), RecognitionState.capture(job.caption),
                   json.dumps(aligned) if isinstance(aligned,dict) else '',
                   bool(getattr(job,'preview_probes_allowed',True)),origin if isinstance(origin,TimingOrigin) else None)


@dataclass(frozen=True)
class ASRObservation:
    span: AudioSpan
    revision: int
    language: str
    text: str
    words: tuple
    language_evidence: tuple


@dataclass(frozen=True)
class ASRPrefix:
    """Observed word prefix; its original model-input span remains provenance."""
    observation: ASRObservation
    word_count: int

    @property
    def span(self):return self.observation.span

    @property
    def revision(self):return self.observation.revision

    @property
    def language(self):return self.observation.language

    @property
    def words(self):return self.observation.words[:self.word_count]

    @property
    def text(self):return ''.join(dict(word)['word'] for word in self.words)


@dataclass(frozen=True)
class ClauseProjection:
    """Original input clocks and observed words behind a clause-local proof."""
    input_span: AudioSpan
    prior_input_span: AudioSpan
    interval: AudioSpan
    word_indices: tuple
    prior_word_indices: tuple
    words: tuple
    prior_words: tuple


@dataclass(frozen=True)
class SourceCommit:
    span: AudioSpan
    revision: int
    language: str
    target: str
    text: str


@dataclass(frozen=True)
class TranslationSource:
    span: AudioSpan
    revision: int
    language: str
    target: str
    text: str
    context_json: str
    parts: tuple = ()

    @classmethod
    def capture(cls, caption, text, revision, end, context):
        return cls(AudioSpan(caption.source, caption.start, end), revision,
                   caption.language, caption.target, text,
                   json.dumps(context, ensure_ascii=False, sort_keys=True),
                   tuple(part["text"] for part in getattr(caption,"parts",())))

    def context(self):
        return json.loads(self.context_json)


def korean_english_capable(selected, policy):
    """Pair safeguards require both acoustic decoders, with full LID selection."""
    return {'ko', 'en'}.issubset(selected) and all(policy.get(code) == 'whisper' for code in ('ko', 'en'))

@dataclass(frozen=True)
class LanguageAnchor:
    """Earlier language corroborated by two complete, confident word clocks."""
    span: AudioSpan
    language: str
    text: str


def language_anchor(previous, current, evidence):
    """LID alone, weak words and a single decode never establish past speech."""
    from .live_clauses import completed, _short_english_formula
    from server.speakers.word_speakers import annotate_words
    import re
    if (previous is None or previous.language != current.language
            or previous.span.source != current.span.source or previous.span.start != current.span.start
            or previous.revision >= current.revision or previous.span.end >= current.span.end
            or not (completed(previous.text) or _short_english_formula(previous.text))):
        return None
    english=english_language_anchor(previous,current,evidence)
    if english is not None:return english
    # Formula completion belongs only to the specialized standalone/two-clock
    # path; a strong chronological continuation cannot use the generic fallback.
    if previous.language=='en' and _short_english_formula(previous.text):return None
    try:
        def lexical(observation):
            words=[dict(word) for word in observation.words]
            rows=annotate_words(observation.text,words,observation.span.start,observation.span.end,[])['words']
            return [{**row,'probability':word['probability']} for row,word in zip(rows,[w for w in words if w['word']])
                    if any(ch.isalnum() for ch in row['text'])]
        old=lexical(previous);current_words=lexical(current);new=current_words[:len(old)]
        plain=lambda value:re.sub(r'[\W_]+','',value).casefold()
        if len(old)<2 or len(old)!=len(new) or [plain(row['text']) for row in old]!=[plain(row['text']) for row in new]:
            return None
        for rows in (old,new):
            if min(row['probability'] for row in rows)<.75 or max(row['probability'] for row in rows)<.9:
                return None
            if any(not .04*16000<=row['end_sample']-row['start_sample']<=1.5*16000 for row in rows):
                return None
        if any(abs(a[key]-b[key])>.12*16000 for a,b in zip(old,new) for key in ('start_sample','end_sample')):
            return None
        span=AudioSpan(current.span.source,current.span.start,max(old[-1]['end_sample'],new[-1]['end_sample']))
        if len(current_words)>len(old) and current_words[len(old)]['start_sample']<span.end:
            return None
        if not any(item.language==current.language and item.applies_to(span) for item in evidence):
            return None
        return LanguageAnchor(span,current.language,previous.text)
    except (ValueError,TypeError,KeyError,AssertionError):
        return None


def english_prefix_verifiable(observation, evidence):
    """Eligibility for one acoustic recheck; reuse established English guards."""
    from .live_clauses import completed, _short_english_formula, _formula_scores, _sensitive_opening
    from server.speakers.word_speakers import annotate_words
    if (observation is None or observation.language!='en' or not observation.text.isascii()
            or not (completed(observation.text) or _short_english_formula(observation.text))):
        return False
    try:
        words=[dict(word) for word in observation.words]
        annotate_words(observation.text,words,observation.span.start,observation.span.end,[])
        lexical=[word for word in words if any(ch.isalnum() for ch in word['word'])]
        if _short_english_formula(observation.text):
            if not _formula_scores([word['probability'] for word in lexical]):return False
            selected=lexical
        else:
            selected=lexical
            if selected and selected[0]['probability']<.5 and not _sensitive_opening(selected[0]['word']):
                selected=selected[1:]
            if len(selected)<4 or min(word['probability'] for word in selected)<.75:return False
        if not selected or any(not .04<=word['end_s']-word['start_s']<=1.5 for word in selected):return False
        span=AudioSpan(observation.span.source,observation.span.start,
            observation.span.start+round(lexical[-1]['end_s']*16000))
        return any(item.language=='en' and item.applies_to(span) for item in evidence)
    except (ValueError,TypeError,KeyError,AssertionError):
        return False


def english_prefix_candidate(observation,evidence):
    """Select only an observed, explicitly completed leading sentence when needed."""
    from .caption_turns import _sentence_end
    from server.speakers.word_speakers import annotate_words
    if observation is None:return None
    if english_prefix_verifiable(observation,evidence):return observation
    if observation.language!='en' or not observation.text.isascii():return None
    try:
        words=[dict(word) for word in observation.words]
        annotate_words(observation.text,words,observation.span.start,observation.span.end,[])
        prefix=''
        for index,word in enumerate(words,1):
            prefix+=word['word']
            # No implicit extraction from a chronological clause or a partial address.
            if not _sentence_end(prefix):continue
            candidate=ASRPrefix(observation,index)
            if english_prefix_verifiable(candidate,evidence):return candidate
        return None
    except (ValueError,TypeError,KeyError,AssertionError):
        return None


def english_language_anchor(previous,current,evidence):
    """Apply existing formula/body two-clock checks to an unchanged English prefix."""
    from .live_clauses import completed, _comparison_tokens, repeated_english_frontier, _short_english_formula
    from server.speakers.word_speakers import annotate_words
    if (previous is None or current.language!='en' or previous.language!='en'
            or previous.span.source!=current.span.source or previous.span.start!=current.span.start
            or previous.revision>=current.revision or previous.span.end>=current.span.end
            or not english_prefix_verifiable(previous,evidence)):
        return None
    try:
        words=[dict(word) for word in current.words if dict(word).get('word')]
        rows=annotate_words(current.text,words,current.span.start,current.span.end,[])['words']
        prefix=''
        for index,row in enumerate(rows):
            prefix+=row['text']
            implicit=(_short_english_formula(current.text) and _short_english_formula(prefix)
                and _comparison_tokens(prefix)==_comparison_tokens(current.text))
            if not (completed(prefix) or implicit) or _comparison_tokens(prefix)!=_comparison_tokens(previous.text):continue
            observed=words[:index+1]
            cut=repeated_english_frontier(prefix,observed,current.span.start,current.span.end,
                {'text':previous.text,'words':[dict(word) for word in previous.words],'end':previous.span.end},
                available_end=current.span.end)
            if cut is None:return None
            old_lexical=[dict(word) for word in previous.words if any(ch.isalnum() for ch in dict(word)['word'])]
            lexical=[word for word in observed if any(ch.isalnum() for ch in word['word'])]
            end=current.span.start+round(max(old_lexical[-1]['end_s'],lexical[-1]['end_s'])*16000)
            following=next((word for word in words[index+1:] if any(ch.isalnum() for ch in word['word'])),None)
            if following is not None and current.span.start+round(following['start_s']*16000)<end:return None
            span=AudioSpan(current.span.source,current.span.start,end)
            if not any(item.language=='en' and item.applies_to(span) for item in evidence):return None
            return LanguageAnchor(span,'en',previous.text)
        return None
    except (ValueError,TypeError,KeyError,AssertionError,IndexError):
        return None


def language_handoff_anchor(anchors, language, owner, evidence, selected):
    """Shared request/actor eligibility for an exact, independently timed split."""
    eligible=[anchor for anchor in anchors if anchor.language==language
        and anchor.span.source==owner.source and anchor.span.start==owner.start
        and owner.covers(anchor.span) and round(.4*16000)<=anchor.span.end-owner.start
        and owner.end-anchor.span.end>=round(.4*16000)
        and any(item.reliable and item.language in selected and item.language!=anchor.language
            and owner.covers(item.span) and item.span.end>=anchor.span.end+round(.4*16000)
            for item in evidence)]
    return max(eligible,key=lambda item:item.span.end) if eligible else None
