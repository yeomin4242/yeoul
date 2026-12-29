"""Core streaming pipeline data models, queues, and prefix-agreement helpers."""
import asyncio
import math
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field

import regex

from server.asr.asr_budget import ASRBudget

RATE = 16000
MAX_FRAMES = 20 * RATE
PRIMARY_ASR = ('qwen_asr', 'cohere_asr')


def _left_context_bytes(backend):
    policy = getattr(backend, 'policy', {}) or {}
    return (16 if 'cohere_asr' in policy.values() else 2) * RATE * 2


def _primary_worker(backend, language=None):
    policy = getattr(backend, 'policy', {}) or {}
    name = policy.get(language) if language else None
    if name not in PRIMARY_ASR:
        name = 'cohere_asr' if 'cohere_asr' in policy.values() else 'qwen_asr'
    return getattr(backend, 'workers', {}).get(name)
# A bounded 200ms breathing margin avoids clipping a short thinking pause.
# Keep this acoustic clock independent of ASR and speaker-worker completion.
ENDPOINT_FRAMES = int(.35 * RATE)
# Keep enough context for uncertain audio and neural dropouts over music/noise.
CONSERVATIVE_ENDPOINT_FRAMES = int(.8 * RATE)
FINAL_LIMIT = 8


@dataclass(frozen=True)
class StreamingPolicy:
    name: str = 'realtime'
    first_partial_s: float = .6
    partial_interval_s: float = .4
    translation_interval_s: float = 1
    adaptive: bool = True

    @classmethod
    def profile(cls, name):
        if name == 'realtime':
            return cls()
        if name == 'balanced':
            return cls(name, 1, 1, 2, False)
        raise ValueError('Unknown streaming profile')


def _khmer_projection(value):
    # CTC word spacing is not a Khmer character change. Ignore only separators
    # between Khmer characters for agreement, preserving Latin/digit boundaries
    # and returning offsets into the unchanged current source.
    ignored=set()
    for m in regex.finditer(r'[ \u200b]+',value):
        if m.start()and m.end()<len(value) and all('\u1780'<=c<='\u17ff' and unicodedata.category(c)[0]in'LM' for c in(value[m.start()-1],value[m.end()])):
            ignored.update(range(m.start(),m.end()))
    return [(m.group(),m.end())for m in regex.finditer(r'\X',value)if m.start()not in ignored]


def stable_prefix(previous, current, language='en'):
    if language=='km':
        a,b=_khmer_projection(previous),_khmer_projection(current);end=0
        for (left,_),(right,offset)in zip(a,b):
            if left!=right:break
            end=offset
        return current[:end].strip()
    a, b = regex.findall(r'\X', previous), regex.findall(r'\X', current)
    count = 0
    for left, right in zip(a, b):
        if left != right:
            break
        count += 1
    prefix = ''.join(b[:count])
    # A following space/sentence mark confirms the matched word; truncating it
    # delays both translation and the aligned clause boundary by another ASR.
        # Decimal digits and word continuations still require the earlier boundary.
        # A trailing decimal separator is ambiguous until another character or
        # matching observation confirms it; it can be the start of 1.5 or 1,000.
    if count < len(b) and language != 'km':
        separators='.,!?;:，。！？；：។।'
        decimal=(count>0 and b[count] in '.,' and b[count-1].isdigit()
                 and (count+1==len(b) or b[count+1].isdigit()))
        complete=b[count].isspace() or b[count] in separators and not decimal
        if complete:
            while count<len(b) and b[count] in separators:
                count+=1
            prefix=''.join(b[:count])
        else:
            prefix = prefix.rsplit(' ', 1)[0] if ' ' in prefix else ''
    return prefix.strip()


def stable_translation_prefix(older, previous, current, language):
    stable = stable_prefix(previous, current, language)
    if language != 'km':
        # A newer hypothesis can shrink at the end of a number: an earlier
        # "30" followed by "3" is not agreement on the value 3. Wait for a
        # second observation rather than translating a truncated quantity.
        if (current and current[-1].isdecimal() and previous.startswith(current)
                and len(previous) > len(current)):
            suffix = previous[len(current):]
            if suffix[0].isdecimal() or (len(suffix) > 1 and suffix[0] in '.,' and suffix[1].isdecimal()):
                stable = regex.sub(r'\S+$', '', stable).rstrip()
        elif (len(current) >= 2 and current[-1] in '.,' and current[-2].isdecimal()
                and previous.startswith(current) and len(previous) > len(current)
                and previous[len(current)].isdecimal()):
            # The separator is part of an earlier decimal or grouped number,
            # not yet evidence that the shortened value is a full sentence.
            stable = regex.sub(r'\S+$', '', stable).rstrip()
        return stable
    # CTC Khmer spacing shifts between observations. Agreement on characters
    # alone can end inside the next word, making MT invent its meaning.
    # Require one more observation for drafts, then retreat a cut unspaced run.
    # Source display, clause alignment and final translation stay unchanged.
    stable = stable_prefix(older, stable, language)
    if stable and len(stable) < len(current):
        following = current[len(stable)]
        if not following.isspace() and following not in '.,!?;:។':
            stable = stable.rsplit(' ', 1)[0] if ' ' in stable else ''
    return stable.strip()


@dataclass(eq=False)
class Caption:
    source: str
    language: str
    target: str
    start: int
    identity: str = field(default_factory=lambda: uuid.uuid4().hex)
    end: int = 0
    revision: int = 0
    applied: int = 0
    recognized_end: int = 0
    text: str = ''
    previous: str = ''
    ending: bool = False
    source_final: bool = False
    locked: bool = False
    translation_revision: int = 0
    translation: str = ''
    desired: object = None
    last_translation_at: float = -math.inf
    speaker_id: object = None
    speaker_status: str = "pending"
    voice_reference: object = None
    speaker_observed_end: int = 0
    speech_observed: bool = False
    vad_speech_observed: bool = False
    speech_end: int = 0
    parts: list = field(default_factory=list)
    language_confirmed: bool = False
    previous_language: str = ''
    language_recheck_end: int = 0
    language_recheck_reliable: bool = False
    child_onset_probed: bool = False
    qwen_onset_probed: bool = False
    qwen_korean_loanword: bool = False
    preview_requires_primary: bool = False
    first_translation_prepared: bool = False
    last_alignment: object = None
    last_sentence_alignment: object = None
    last_sentence_origin: object = None
    last_sentence_origin_owner: str = ''
    sentence_probe_key: str = ''
    sentence_probe_end: int = 0
    sentence_probe_deferred: object = None
    recognition_terms: tuple = ()
    naming_question: str = ''
    script_probe_frames: int = 0
    stable_text: str = ''
    quiet_boost: bool = False
    left_context: bytes = b''
    left_context_language: str = ''
    left_context_prefix: str = ''
    left_parent_id: str = ''
    left_speaker_id: object = None
    left_speaker_status: str = 'pending'
    replay_gain: float = 1.
    right_context: bytes = b''
    repetition_suspected: bool = False
    observation: object = None
    commit: object = None
    language_evidence: tuple = ()
    language_anchors: tuple = ()
    boundary_projection: object = None


@dataclass(eq=False)
class Job:
    caption: Caption
    revision: int
    final: bool
    audio: bytes = b''
    text: str = ''
    created: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    output: str = ''
    reason: str = ''
    completed: bool = False
    status: str = 'ok'
    cancel_requested_at: object = None
    end: int = 0
    source_revision: int = 0
    context: dict = field(default_factory=dict)
    align_words: bool = False
    parts: tuple = ()
    parts_retry: int = 0
    worker_retry: int = 0
    glitch_retry: int = 0
    temperature: object = None
    language_candidates: tuple = ()
    language_probe: bytes = b''
    withheld: bool = False
    budget: object = None
    request: object = None
    preview_probes_allowed: bool = True
    sentence_probe_attempt: object = None
    translation_source: object = None
    translation_unit: object = None
    budget_timer: object = None
    translation_queue_timer: object = None

    def __post_init__(self):
        if self.budget is None:
            self.budget = ASRBudget.start(self.created, 20 if self.final else 3)


class Mailbox:
    def __init__(self):
        self.finals = deque()
        self.final_limit = FINAL_LIMIT
        self.partials = OrderedDict()
        self.preview_caption = None
        self.changed = asyncio.Event()

    def offer(self, job):
        source = job.caption.source
        if job.final:
            if len(self.finals) >= self.final_limit:
                return False
            pending = self.partials.get(source)
            # A delayed older final must not evict the newer caption's only
            # preview on this input. Final priority remains unchanged.
            if pending and pending.caption is job.caption:
                self.partials.pop(source)
                pending.cancel.set()
            self.finals.append(job)
        else:
            old = self.partials.get(source)
            if old:
                old.cancel.set()
            # Replacing a snapshot must not put its input behind a later one.
            # OrderedDict assignment preserves an existing key's waiting slot.
            self.partials[source] = job
        self.changed.set()
        return True

    def discard(self, caption):
        job = self.partials.get(caption.source)
        if job and job.caption is caption:
            self.partials.pop(caption.source).cancel.set()

    async def get(self):
        while True:
            if self.preview_caption is not None:
                caption=self.preview_caption;self.preview_caption=None
                job=self.partials.get(caption.source)
                if len(self.finals)==1 and job and job.caption is caption:
                    return self.partials.pop(caption.source)
            if self.finals:
                return self.finals.popleft()
            if self.partials:
                return self.partials.popitem(last=False)[1]
            self.changed.clear()
            await self.changed.wait()

    def __bool__(self):
        return bool(self.finals or self.partials)


@dataclass
class Source:
    language: str
    last_language: str = ''
    seq: int = -1
    expected: int = 0
    preroll: bytes = b''
    caption: object = None
    audio: bytearray = field(default_factory=bytearray)
    voiced: int = 0
    silent: int = 0
    scheduled_frames: int = 0
    pending: bytearray = field(default_factory=bytearray)
    pending_start: int = 0
    voice_probe_frames: int = 0
    voice_candidate: object = None
    speech_activity: object = None
    speech_activity_initialized: bool = False
    speech_silent: int = 0
    speech_confirmed: bool = False
    speech_resume: object = None
    current_speech: bool = False
    first_caption_id: str = ''
    recent_audio: bytes = b''
    recent_language: str = ''

