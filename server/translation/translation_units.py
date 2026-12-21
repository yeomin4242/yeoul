"""Independent source-speaker observations and translation ownership.

This module defines an immutable projection only. It does not mutate a
caption, allocate annotation keys, publish events, or decide sentence cuts.
Character offsets are Python Unicode code-point offsets in the exact committed
source text; sample offsets refer to the source audio clock.
"""
from dataclasses import dataclass
import json

from server.pipeline.caption_turns import validate_parts, part_key


@dataclass(frozen=True)
class SpeakerSpan:
    key: str
    text_start: int
    text_end: int
    audio_start: int
    audio_end: int
    speaker_id: int | None
    speaker_status: str


@dataclass(frozen=True)
class TranslationUnit:
    caption_key: str
    source: str
    source_revision: int
    audio_start: int
    audio_end: int
    text_start: int
    text_end: int
    text: str
    language: str
    target: str
    context_json: str


@dataclass(frozen=True)
class CaptionProjection:
    speaker_spans: tuple[SpeakerSpan, ...]
    translation: TranslationUnit


def project_caption(*, caption_key, source, source_revision, start, end, text,
                    language, target, context, parts):
    """Project one finalized caption; never join unrelated caption owners.

    A missing parts list retains the parent source identity. Existing parts
    keep their annotation keys; no translated text is assigned to a speaker.
    Source revision, routing, span, text, and canonical context bind results.
    """
    if not isinstance(caption_key, str) or not caption_key:
        raise ValueError('Invalid caption key')
    if source not in ('mic', 'system') or type(source_revision) is not int or source_revision < 0:
        raise ValueError('Invalid source identity')
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        raise ValueError('Invalid source audio span')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Invalid source text')
    if not isinstance(language, str) or not language or not isinstance(target, str) or not target:
        raise ValueError('Invalid language routing')
    if not isinstance(context, dict):
        raise ValueError('Invalid translation context')
    encoded_context = json.dumps(context, ensure_ascii=False, sort_keys=True, allow_nan=False)
    rows = validate_parts(parts, text, start, end) if parts else []
    spans = []
    offset = 0
    for part in rows:
        next_offset = offset + len(part['text'])
        spans.append(SpeakerSpan(part_key(caption_key, part['index']), offset, next_offset,
                                 part['start_sample'], part['end_sample'],
                                 part['speaker_id'], part['speaker_status']))
        offset = next_offset
    unit = TranslationUnit(caption_key, source, source_revision, start, end,
                           0, len(text), text, language, target, encoded_context)
    return CaptionProjection(tuple(spans), unit)


def translation_matches(unit, *, caption_key, source, source_revision, start, end,
                        text, language, target, context):
    """Reject late results when any fact that owns the translation changes."""
    try:
        current = project_caption(caption_key=caption_key, source=source,
                                  source_revision=source_revision, start=start, end=end,
                                  text=text, language=language, target=target,
                                  context=context, parts=[]).translation
    except (TypeError, ValueError):
        return False
    return unit == current


def projection_record(projection):
    """Return a JSON-safe relationship record, without assigning translation to a speaker.

    Text offsets count Unicode code points, not UTF-16 code units. Existing
    part keys are references only: this function does not migrate annotations.
    """
    if not isinstance(projection, CaptionProjection):
        raise TypeError('Invalid caption projection')
    unit = projection.translation
    return {
        'schema': 1,
        'offset_unit': 'unicode_code_points',
        'source': {'caption_key': unit.caption_key, 'input': unit.source,
                   'revision': unit.source_revision, 'audio_start': unit.audio_start,
                   'audio_end': unit.audio_end, 'text': unit.text,
                   'language': unit.language, 'target': unit.target},
        'speakers': [{'key': span.key, 'text_start': span.text_start,
                      'text_end': span.text_end, 'audio_start': span.audio_start,
                      'audio_end': span.audio_end, 'speaker_id': span.speaker_id,
                      'speaker_status': span.speaker_status}
                     for span in projection.speaker_spans],
        'translation': {'text_start': unit.text_start, 'text_end': unit.text_end},
    }


@dataclass(frozen=True)
class TranslationSourceSet:
    """Ordered, committed owners only; this is not a sentence detector.

    Every source remains independently identifiable; the caller must establish
    that grouping is semantically appropriate before calling this constructor.
    """
    units: tuple[TranslationUnit, ...]

    @classmethod
    def from_commits(cls, units, *, commits, max_gap_samples):
        if not isinstance(units,(tuple,list)) or not 1<=len(units)<=8:
            raise ValueError('Invalid translation owner count')
        if type(max_gap_samples) is not int or max_gap_samples<0:
            raise ValueError('Invalid gap bound')
        if not all(isinstance(u,TranslationUnit) for u in units):
            raise ValueError('Translation units required')
        from server.pipeline.caption_state import SourceCommit
        if not isinstance(commits,(list,tuple)) or len(commits)!=len(units) or not all(isinstance(c,SourceCommit) for c in commits):
            raise ValueError('A source commit is required for each unit')
        for unit,commit in zip(units,commits):
            if (unit.source,unit.audio_start,unit.audio_end,unit.source_revision,unit.language,unit.target,unit.text)!=(commit.span.source,commit.span.start,commit.span.end,commit.revision,commit.language,commit.target,commit.text):
                raise ValueError('Translation unit differs from committed source')
            if (type(unit.source_revision) is not int or unit.source_revision<0 or
                type(unit.audio_start) is not int or type(unit.audio_end) is not int or
                not 0<=unit.audio_start<unit.audio_end or not isinstance(unit.text,str) or not unit.text.strip() or
                unit.text_start!=0 or unit.text_end!=len(unit.text)):
                raise ValueError('Invalid full-source translation span')
        first=units[0]
        first_session,separator,_=first.caption_key.partition(':')
        if not separator or not first_session:raise ValueError('Session-scoped caption key required')
        seen=set()
        for index,unit in enumerate(units):
            session,sep,_=unit.caption_key.partition(':')
            if not sep or session!=first_session or unit.source!=first.source:
                raise ValueError('Translation owners must share session and input')
            if (unit.language,unit.target,unit.context_json)!=(first.language,first.target,first.context_json):
                raise ValueError('Translation owners must share routing and context')
            if unit.caption_key in seen:raise ValueError('Duplicate translation owner')
            seen.add(unit.caption_key)
            if index:
                gap=unit.audio_start-units[index-1].audio_end
                if not 0<=gap<=max_gap_samples:raise ValueError('Overlapping or separated translation owners')
        return cls(tuple(units))

    def matches(self, current_units):
        """A result is publishable only while every owner is byte-identical."""
        return isinstance(current_units,(tuple,list)) and self.units==tuple(current_units)
