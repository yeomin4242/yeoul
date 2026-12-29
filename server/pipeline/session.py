"""Event-loop-owned live caption session coordinator."""
import asyncio
import base64
import hashlib
import json
import math
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field

import numpy as np
import regex

from server.asr.asr_budget import ASRBudget
from server.asr.language_policy import destination, selection
from server.intelligence.live_questions import MeetingEvidence
from server.intelligence.meeting_context import validate_context
from server.speakers.speakers import SpeakerRegistry, unit
from server.speakers.speech_activity import QUIET_RESET_FRAMES
from server.storage.annotations import empty_annotations, speaker_root
from server.translation.models import TranslationWorkerRestarted
from server.translation.part_translation import PartTranslationError
from server.translation.translation_dialogue import TermMemory
from server.translation.translation_units import project_caption, translation_matches
from server.transport.protocol import MAX_SAFE_INTEGER
from .caption_state import (
    ASRObservation,
    ASRRequest,
    AudioSpan,
    LanguageAnchor,
    LanguageEvidence,
    SourceCommit,
    TranslationSource,
    freeze,
    korean_english_capable,
    language_anchor,
    language_handoff_anchor,
)
from .caption_turns import build_parts, part_key
from .asr_pipeline import AsrPipelineMixin
from .audio_ingest import AudioIngestMixin
from .models import (
    CONSERVATIVE_ENDPOINT_FRAMES,
    ENDPOINT_FRAMES,
    FINAL_LIMIT,
    MAX_FRAMES,
    PRIMARY_ASR,
    RATE,
    Caption,
    Job,
    Mailbox,
    Source,
    StreamingPolicy,
    _left_context_bytes,
    _primary_worker,
    stable_prefix,
    stable_translation_prefix,
)
from .translation_pipeline import TranslationPipelineMixin
from .voice_pipeline import VoicePipelineMixin


class Session(AudioIngestMixin, VoicePipelineMixin, AsrPipelineMixin, TranslationPipelineMixin):
    def __init__(self, backend, languages, sources, emit, vad_threshold=.0015, streaming=None, speakers=None, context=None, *, auto_language=False, translation_language=None, fallback_language=None, transcription_only=False):
        self.translation_language,self.fallback_language=selection(languages,translation_language,fallback_language)
        if type(auto_language) is not bool:raise ValueError('Invalid automatic language setting')
        if type(transcription_only) is not bool:raise ValueError('Invalid transcription_only setting')
        self.auto_language=auto_language
        self.transcription_only = bool(transcription_only or len(languages) == 1)
        if not isinstance(sources, dict) or set(sources) != {'mic', 'system'}:
            raise ValueError('Set mic and system language hints from the selected pair')
        if auto_language:sources={name:self.translation_language for name in sources}
        elif any(x not in languages for x in sources.values()):raise ValueError('Set input language hints from the selected languages')
        self.native_speakers = None
        self.caption_turns = False
        self.whole_caption_translation = False
        self.context = validate_context(context)
        self.translation_terms = TermMemory()
        self.speakers = speakers if speakers is not None else SpeakerRegistry()
        self.voice_profiles = []
        self._matched_voice_roots = set()
        self._profile_library = None
        self._profile_meeting_id = None
        self._profile_apply_lock = None
        self.identity = uuid.uuid4().hex
        self.annotation_scope = self.identity
        self.annotations = empty_annotations()
        self.annotation_history = []
        self.known_caption_keys = set()
        self.question_evidence = MeetingEvidence()
        if not math.isfinite(vad_threshold) or not 0 < vad_threshold < 1:
            raise ValueError('VAD threshold must be between zero and one')
        self.vad_threshold = vad_threshold
        self.streaming = streaming or StreamingPolicy()
        self.asr_seconds = {}
        self.backend, self.emit_callback = backend, emit
        self.languages = languages
        self.sources = {key: Source(value) for key, value in sources.items()}
        self.captions = OrderedDict()
        self.asr_queue, self.translation_queue = Mailbox(), Mailbox()
        self.active_asr = self.active_translation = None
        self._asr_voice_probe = None
        self.voice_pending = OrderedDict()
        self.voice_changed = asyncio.Event()
        self.awaiting_final_asr = set()
        self.paused = self.closed = self.stopping = False
        self.loop = asyncio.get_running_loop()
        self.tasks = [asyncio.create_task(self.asr_loop()), asyncio.create_task(self.translation_loop()), asyncio.create_task(self.voice_loop())]

    async def start_speakers(self):
        factory=getattr(self.backend,'create_speaker_tracking',None)
        if factory and getattr(self.backend,'native_speaker_status',None)=='ready':
            from server.speakers.native_session_speakers import NativeSessionSpeakers
            self.native_speakers=NativeSessionSpeakers(self,factory)
            await self.native_speakers.start()

    async def receive_audio(self,message):
        accepted=self.audio(message)
        if accepted and self.native_speakers:
            await self.native_speakers.audio(*accepted)
        return accepted

    async def sync_speaker_annotations(self):
        if self.native_speakers and not self.native_speakers.service.closed:
            await self.native_speakers.service.set_merges(self.annotations['merges'])

    async def pause_speakers(self):
        if self.native_speakers:await self.native_speakers.pause()

    async def _apply_matched_voice_alias(self, root_id, name):
        if self.closed or self.stopping:
            return
        if self._profile_apply_lock is None:
            self._profile_apply_lock = asyncio.Lock()
        async with self._profile_apply_lock:
            if self.closed or self.stopping:
                return
            aliases = self.annotations.get('aliases') or {}
            if str(root_id) in aliases or any(v.casefold() == name.casefold() for v in aliases.values()):
                return
            operation = {'type': 'rename_speaker', 'speaker_id': root_id, 'name': name}
            if self._profile_library is not None and self._profile_meeting_id:
                from server.storage.meetings import storage_call
                try:
                    updated = await storage_call(
                        self._profile_library,
                        'update_annotations',
                        self._profile_meeting_id,
                        self.annotations.get('revision', 0),
                        operation,
                    )
                except Exception:
                    return
            else:
                from server.storage.annotations import change_annotations
                try:
                    next_state = change_annotations(self.annotations, operation, set())
                except ValueError:
                    return
                updated = {**next_state, 'revision': self.annotations.get('revision', 0) + 1, 'can_undo': bool(self.annotation_history)}
            self.annotations = updated
            self.event('meeting.annotations', annotations=updated)

    def _maybe_match_voice_profile(self, speaker_id):
        if not self.voice_profiles or speaker_id is None or self.closed or self.stopping:
            return
        from server.storage.annotations import speaker_root
        from server.storage.voice_profiles import match_voice_to_profiles
        root_id = speaker_root(speaker_id, self.annotations.get('merges') or {})
        if root_id is None or root_id in self._matched_voice_roots:
            return
        aliases = self.annotations.get('aliases') or {}
        if str(root_id) in aliases:
            self._matched_voice_roots.add(root_id)
            return
        voice = next((v for v in getattr(self.speakers, 'voices', ()) if v.number == speaker_id or speaker_root(v.number, self.annotations.get('merges') or {}) == root_id), None)
        if voice is None:
            return
        matched_name = match_voice_to_profiles(voice, self.voice_profiles)
        if matched_name:
            self._matched_voice_roots.add(root_id)
            used = {v.casefold() for v in aliases.values() if isinstance(v, str)}
            if matched_name.casefold() not in used:
                asyncio.create_task(self._apply_matched_voice_alias(root_id, matched_name))

    def event(self, kind, caption=None, **values):
        if self.closed:
            return
        if caption is not None and caption.speaker_id is not None and kind in ('speaker.updated', 'source.final', 'caption.final'):
            self._maybe_match_voice_profile(caption.speaker_id)
        if kind=='source.partial' and caption is not None and caption.language_recheck_reliable:
            from server.asr.asr_terms import observe
            observe(caption,values.get('text',caption.text))
        if kind=='source.final' and caption is not None:
            self.translation_terms.observe(caption.source,caption.language,caption.text,values.get('end_sample',caption.end),
                                           speaker_id=caption.speaker_id,speaker_status=caption.speaker_status)
        value = {'type': kind, 'session_id': self.identity, 'server_time': time.time(), 'speaker_scope': self.speakers.scope, 'annotation_scope': self.annotation_scope}
        if caption:
            key=self.identity+':'+caption.identity
            self.known_caption_keys.add(key)
            self.known_caption_keys.update(part_key(key,p['index']) for p in caption.parts)
            value.update(source=caption.source, utterance_id=caption.identity,
                         language=caption.language, target_language=caption.target,
                         start_sample=caption.start, end_sample=caption.end,
                         source_revision=caption.applied,
                         translation_revision=caption.translation_revision,
                         speaker_id=caption.speaker_id, speaker_status=caption.speaker_status)
            if self.transcription_only:value['transcription_only']=True
        if caption and caption.parts and kind in ('source.final','caption.final'):value['parts']=[dict(p) for p in caption.parts]
        event={**value, **values}
        if caption and kind.startswith('translation.'):
            job=caption.desired
            if job and event.get('translation_revision')==job.revision and event.get('source_revision')==job.source_revision:
                event['translation_source_text']=job.text
        self.question_evidence.observe(event)
        self.emit_callback(event)

    def finish(self, caption, status='ok', **values):
        if caption.locked:
            return
        if self.native_speakers:self.native_speakers.apply(caption)
        caption.source_final = caption.locked = True
        caption.left_context=b'';caption.left_context_prefix='';caption.right_context=b''
        caption.last_sentence_alignment=None
        for part in caption.parts:
            if part.get('status','translation_pending')=='translation_pending':part['status']=status if status in ('ok','truncated','empty_translation','deadline_exceeded','translation_error') else 'cancelled'
        if caption.parts and not all(p.get('translation_scope')=='caption' for p in caption.parts):caption.translation='\n\n'.join(p['translation'] for p in caption.parts)
        was_waiting = caption.identity in self.awaiting_final_asr
        self.awaiting_final_asr.discard(caption.identity)
        # A timeout can finish a caption while its ASR worker is still
        # unwinding. Wake another input's queued draft immediately rather than
        # waiting for that worker's eventual return.
        if was_waiting and not self.awaiting_final_asr:
            self.translation_queue.changed.set()
        self.asr_queue.discard(caption)
        self.translation_queue.discard(caption)
        for queued in tuple(self.translation_queue.finals):
            if queued.caption is caption:
                self.translation_queue.finals.remove(queued)
                queued.cancel.set()
                if queued.translation_queue_timer is not None:
                    queued.translation_queue_timer.cancel()
                    queued.translation_queue_timer = None
        if (self.active_translation is not None and self.active_translation.caption is caption
                and self.active_translation.translation_queue_timer is not None):
            self.active_translation.translation_queue_timer.cancel()
            self.active_translation.translation_queue_timer = None
        if caption.desired and not caption.desired.final:
            caption.desired.cancel.set()
        self.event('caption.final', caption, text=caption.text,
                   translation=caption.translation, status=status, **values)
        # Keep bounded metadata only, never raw audio in caption history.
        while len(self.captions) > 1000:
            key = next((key for key, item in self.captions.items() if item.locked), None)
            if key is None:
                break
            self.captions.pop(key)

    async def stop(self, timeout=30):
        self.stopping = True
        if self.native_speakers:await self.native_speakers.finish()
        self.flush('stop')
        deadline = time.monotonic() + timeout
        while any(not caption.locked for caption in self.captions.values()):
            if time.monotonic() >= deadline:
                for caption in list(self.captions.values()):
                    if not caption.locked:
                        if caption.desired:
                            caption.desired.cancel.set()
                        self.finish(caption, 'deadline_exceeded')
                break
            await asyncio.sleep(.025)
        self.event('session.finished')

    async def close(self):
        self.closed = True
        for queued in self.translation_queue.finals:
            if queued.translation_queue_timer is not None:
                queued.translation_queue_timer.cancel()
                queued.translation_queue_timer = None
        if self.native_speakers:await self.native_speakers.finish()
        for job in (self.active_asr, self.active_translation):
            if job:
                job.cancel.set()
        # Model calls run in threads: drain their terminal responses before reuse.
        for task in self.tasks:
            if (task is self.tasks[0] and not self.active_asr) or (task is self.tasks[1] and not self.active_translation):
                task.cancel()
        deadline = time.monotonic() + 95
        while (self.active_asr or self.active_translation) and time.monotonic() < deadline:
            await asyncio.sleep(.025)
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
