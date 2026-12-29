"""Audio framing, VAD gating, ASR scheduling, and pause/flush lifecycle mixin."""
import base64
import math
import time

import numpy as np

from server.asr.language_policy import destination
from server.speakers.speech_activity import QUIET_RESET_FRAMES
from server.transport.protocol import MAX_SAFE_INTEGER
from .models import (
    CONSERVATIVE_ENDPOINT_FRAMES,
    ENDPOINT_FRAMES,
    FINAL_LIMIT,
    MAX_FRAMES,
    PRIMARY_ASR,
    RATE,
    Caption,
    Job,
    _left_context_bytes,
)


class AudioIngestMixin:
    def audio(self, message):
        if self.stopping or self.closed:
            raise ValueError('Session is stopping')
        if self.paused:
            raise ValueError('Capture is paused')
        source_name = message.get('source')
        if source_name not in self.sources:
            raise ValueError('Unknown source')
        seq, start = message.get('seq'), message.get('sample_start')
        if (type(seq) is not int or type(start) is not int
                or not 0 <= seq <= MAX_SAFE_INTEGER or not 0 <= start <= MAX_SAFE_INTEGER):
            raise ValueError('seq and sample_start must be non-negative safe integers')
        encoded = message.get('pcm16')
        if not isinstance(encoded, str) or len(encoded) > 42668:
            raise ValueError('PCM frame must contain at most one second')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise ValueError('Invalid PCM base64') from None
        if not raw or len(raw) % 2 or len(raw) > RATE * 2:
            raise ValueError('PCM must be non-empty mono PCM16, at most 16000 frames')
        if start + len(raw) // 2 > MAX_SAFE_INTEGER:
            raise ValueError('Audio endpoint exceeds safe integer range')
        source = self.sources[source_name]
        alignment=message.get('initial_alignment',False)
        if type(alignment) is not bool:raise ValueError('Invalid alignment flag')
        if seq <= source.seq:
            self.event('audio.duplicate', source=source_name, seq=seq)
            return
        if alignment and not (source.seq==-1 and seq==0 and source.expected==0 and start>0):
            raise ValueError('Initial alignment is only valid on the first offset frame')
        if start < source.expected:
            raise ValueError('Overlapping audio sample range')
        if start > source.expected:
            self.flush_source(source_name, 'audio_gap')
            self.event('audio.gap', source=source_name, start_sample=source.expected,
                       end_sample=start, missing_frames=start - source.expected, initial_alignment=alignment)
            source.preroll = b''
        source.seq = seq
        source.expected = start + len(raw) // 2
        # Carry incomplete blocks between packets: identical PCM must have the
        # same VAD decisions regardless of how the network packetizes it.
        if not source.pending:
            source.pending_start = start
        source.pending.extend(raw)
        while len(source.pending) >= 3200:
            block = bytes(source.pending[:3200])
            del source.pending[:3200]
            block_start = source.pending_start
            source.pending_start += 1600
            self.block(source_name, block, block_start)

        return source_name,raw,start

    def block(self, source_name, raw, start):
        source = self.sources[source_name]
        if source.caption:
            remaining = MAX_FRAMES - len(source.audio) // 2
            if len(raw) // 2 > remaining:
                self.block(source_name, raw[:remaining * 2], start)
                self.block(source_name, raw[remaining * 2:], start + remaining)
                return
        past=source.recent_audio
        recent_cap = (18 if 'cohere_asr' in (getattr(self.backend, 'policy', {}) or {}).values() else 4) * RATE * 2
        source.recent_audio=(past+raw)[-recent_cap:]
        wave = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768
        voiced = float(np.sqrt(np.mean(wave * wave))) >= self.vad_threshold
        speech_confirmed = False
        detected = None
        if not source.speech_activity_initialized:
            factory = getattr(self.backend, 'create_speech_activity_stream', None)
            source.speech_activity = factory() if factory else None
            source.speech_activity_initialized = True
        if source.speech_activity is not None:
            try:
                detected, speech_confirmed = source.speech_activity.classify(raw)
                # Confirmation belongs to a currently positive frame. Recurrent
                # evidence from the previous caption cannot certify a new tail.
                speech_confirmed = bool(detected and speech_confirmed)
                voiced = voiced or detected
            except (RuntimeError, ValueError, OSError):
                source.speech_activity = None
                source.speech_resume = None
                self.event('speech.activity_fallback', source=source_name, start_sample=start)
        frames = len(wave)
        if source.caption is None:
            if not voiced:
                source.preroll = (source.preroll + raw)[-6400:]
                return
            caption = Caption(source_name, source.language,
                              destination(source.language,self.languages,self.translation_language,self.fallback_language),
                              start - len(source.preroll) // 2)
            caption.previous_language=source.last_language
            context=past[:-len(source.preroll)] if source.preroll else past
            caption.left_context=context[-_left_context_bytes(self.backend):]
            caption.left_context_language=source.recent_language or source.last_language
            if getattr(self.backend, 'speaker_status', 'ready') == 'unavailable':
                caption.speaker_status = 'unavailable'
            source.caption = caption
            if not source.first_caption_id:source.first_caption_id=caption.identity
            caption.end = start + frames
            source.audio = bytearray(source.preroll)
            source.preroll = b''
            self.captions[caption.identity] = caption
            self.event('caption.started', caption)
        source.audio.extend(raw)
        source.voiced += frames if voiced else 0
        source.silent = 0 if voiced else source.silent + frames
        # Energy remains the fallback for quiet/unsupported speech. Once this
        # utterance has positive speech evidence, background music or fan noise
        # must not keep its endpoint open until the twenty-second hard limit.
        if detected is True and source.speech_silent>=2*RATE:
            source.speech_resume=(start,source.caption.vad_speech_observed,source.caption.speech_end)
        elif detected is False and source.speech_silent+frames>=QUIET_RESET_FRAMES:
            # The recurrent detector keeps positive evidence through a brief
            # dropout. Preserve its onset nomination until the same reset;
            # only a currently positive confirmation may validate a split.
            source.speech_resume=None
        source.current_speech = speech_confirmed
        source.speech_confirmed = source.speech_confirmed or speech_confirmed
        source.speech_silent = (source.speech_silent + frames
                                if detected is False else 0)
        caption = source.caption
        caption.speech_observed = caption.speech_observed or speech_confirmed
        caption.vad_speech_observed = caption.vad_speech_observed or speech_confirmed
        caption.end = start + frames
        if speech_confirmed:caption.speech_end=caption.end
        if speech_confirmed and source.speech_resume is not None:
            self.split_resumed_speech(source_name)
            caption=source.caption
        available = len(source.audio) // 2
        # CTC loses context when a neural-VAD false negative cuts through
        # continuous speech. Keep its energy-based endpoint; use the extra
        # background endpoint only after Whisper routing is established.
        speech_endpoint = (getattr(self.backend, 'policy', {}).get(caption.language) in ('whisper', *PRIMARY_ASR)
                           and (not self.auto_language or caption.language_confirmed))
        if (self.native_speakers is None and hasattr(self.backend, 'embed_speaker') and getattr(self.backend, 'speaker_status', 'ready') != 'unavailable'
                and available >= int(1.6 * RATE) and available - source.voice_probe_frames >= int(.8 * RATE)):
            source.voice_probe_frames = available
            self.voice_pending[source_name] = (caption, bytes(source.audio[-int(1.6 * RATE) * 2:]), caption.end - int(1.6 * RATE))
            self.voice_changed.set()
        if available >= MAX_FRAMES:
            self.flush_source(source_name, 'max_duration', drain_pending=False)
        elif (source.silent >= (ENDPOINT_FRAMES if source.speech_confirmed or source.speech_activity is None else CONSERVATIVE_ENDPOINT_FRAMES) or
              speech_endpoint and source.speech_confirmed and source.speech_silent >= CONSERVATIVE_ENDPOINT_FRAMES or
              self.native_silence_endpoint(source_name)):
            self.flush_source(source_name, 'silence', drain_pending=False)
        else:
            # Whisper-Flow-style incremental hypotheses: send an early draft,
            # then decode only the newest available snapshot. Measured decode
            # cost backs off the cadence instead of creating an audio backlog.
            model = getattr(self.backend, 'policy', {}).get(caption.language, caption.language)
            hop = self.streaming.partial_interval_s
            # Before LID succeeds the configured source language is only a
            # placeholder, not the worker that will handle this utterance.
            # Do not inherit another language's decoder backoff. The mailbox
            # still bounds work to one newest pending snapshot per input.
            if self.streaming.adaptive and not (self.auto_language and not caption.language_confirmed):
                if self.caption_turns and self.native_speakers is not None and self.streaming.name=='realtime':
                    # One newest pending snapshot is already bounded per input.
                    # Keep it fresh while alignment/final rechecks run, instead
                    # of leaving a completed worker waiting on an old cooldown.
                    hop=max(hop,min(.6,self.asr_seconds.get(model,0)*.6))
                else:
                    hop = max(hop, min(1.5, self.asr_seconds.get(model, 0) * 1.1))
            due = source.scheduled_frames == 0 or available - source.scheduled_frames >= math.ceil(hop * RATE)
            if available >= math.ceil(self.streaming.first_partial_s * RATE) and due:
                source.scheduled_frames = available
                self.schedule_asr(caption, bytes(source.audio), False)

    def background_preview_waits(self,caption):
        active=self.active_translation
        return bool(active and active.final and not active.completed and not active.cancel.is_set()
            and self.sources[caption.source].speech_activity is not None
            and not (caption.vad_speech_observed or caption.speech_observed))

    def native_silence_endpoint(self,name):
        source=self.sources[name];caption=source.caption;native=self.native_speakers
        if (native is None or getattr(native,'failed',False) or caption is None
                or source.current_speech
                or source.speech_silent<CONSERVATIVE_ENDPOINT_FRAMES
                or getattr(self.backend,'policy',{}).get(caption.language) not in (*PRIMARY_ASR,'whisper')):return False
        live=native.live.get(name)
        if live and live['end_sample']>caption.end-CONSERVATIVE_ENDPOINT_FRAMES:return False
        closed=[r['end_sample']for r in native.regions.get(name,())
                if r['end_sample']<=caption.end
                and min(caption.end,r['end_sample'])-max(caption.start,r['start_sample'])>=RATE//4]
        if not closed:return False
        last=max(closed)
        return last>=caption.speech_end-round(.35*RATE) and caption.end-last>=CONSERVATIVE_ENDPOINT_FRAMES

    def split_resumed_speech(self,name):
        source=self.sources[name];caption=source.caption;native=self.native_speakers
        resume=source.speech_resume;source.speech_resume=None
        if (resume is None or native is None or getattr(native,'failed',False)
                or caption is None or caption.ending or len(self.asr_queue.finals)>=FINAL_LIMIT
                or getattr(self.backend,'policy',{}).get(caption.language) not in (*PRIMARY_ASR,'whisper')):return False
        onset,prior_vad,prior_end=resume
        live=native.live.get(name)
        # An independently observed continuing quiet voice vetoes a VAD gap.
        if live and live['start_sample']<onset-round(.4*RATE) and live['end_sample']>=onset-round(.2*RATE):return False
        cut=onset-round(.2*RATE);offset=cut-caption.start
        if offset<2*RATE or caption.end-cut<round(.4*RATE):return False
        audio=bytes(source.audio);end=caption.end
        if not 0<offset<len(audio)//2:return False
        caption.end=cut;caption.speech_end=min(prior_end,cut);caption.vad_speech_observed=prior_vad
        caption.speech_observed=prior_vad or any(
            min(cut,r['end_sample'])-max(caption.start,r['start_sample'])>=RATE//4
            for r in native.regions.get(name,()))
        native.apply(caption)
        self.event('caption.ended',caption)
        self.schedule_asr(caption,audio[:offset*2],True,'speech_onset')
        child=Caption(name,source.language,caption.target,cut,end=end,speech_end=end,
                      speech_observed=True,vad_speech_observed=True,previous_language=caption.language)
        child.left_context=audio[max(0,offset-_left_context_bytes(self.backend)//2)*2:offset*2]
        child.left_context_language=caption.language;child.left_parent_id=caption.identity
        source.caption=child;source.audio=bytearray(audio[offset*2:]);source.preroll=b''
        source.scheduled_frames=source.voice_probe_frames=0;source.voice_candidate=None
        source.voiced=len(source.audio)//2;source.silent=source.speech_silent=0
        source.speech_confirmed=source.current_speech=True
        self.captions[child.identity]=child;native.apply(child)
        self.event('caption.started',child)
        return True

    def expire_asr(self, job):
        caption=job.caption
        # Retirement belongs to this exact job even after its owner committed or
        # became terminal. A late timer must never invalidate the verified source.
        if job in self.asr_queue.finals:self.asr_queue.finals.remove(job)
        if self.asr_queue.partials.get(caption.source) is job:self.asr_queue.partials.pop(caption.source)
        if job.completed:return
        job.reason='asr_deadline'
        job.cancel_requested_at=time.monotonic()
        job.cancel.set()
        if caption.locked or caption.commit is not None:return
        if job.final and not self.closed:
            caption.text='';caption.translation='';caption.parts=[]
            if caption.desired:caption.desired.cancel.set()
            self.finish(caption,'deadline_exceeded',stage='asr')

    def schedule_asr(self, caption, audio, final, reason='', *, budget=None):
        if caption.locked or caption.source_final:
            return
        # Keep recording and independent VAD running, but do not let an
        # unconfirmed background probe delay verified speech's translation.
        # Real speech previews and every final ASR still proceed normally.
        if not final and self.background_preview_waits(caption):return
        inherited_probe=self.inherited_korean_probe(caption,len(audio)//2)if not final else None
        if (not final and not inherited_probe and self.auto_language and len(self.languages)>1
                and not caption.language_confirmed and not caption.qwen_onset_probed
                and getattr(self.backend,'policy',{}).get(caption.language) in PRIMARY_ASR
                and len(audio)>round(2.4*RATE)*2):
            # A delayed sentence cut can create an owner after several more
            # seconds have arrived. Identify its onset before a later language
            # dominates the entire preview. Keep source PCM and final ASR whole.
            audio=audio[:round(2.4*RATE)*2]
        caption.revision += 1
        job = Job(caption, caption.revision, final, audio=audio, reason=reason, end=caption.start+len(audio)//2, context=self.context,
                  **({'budget':budget,'created':budget.created_at} if budget is not None else {}))
        if self.auto_language:job.language_candidates=tuple(self.languages)
        if final:
            caption.ending = True
            self.awaiting_final_asr.add(caption.identity)
            self.translation_queue.discard(caption)
            if not self.hold_translation_for_final(caption):
                self.cancel_partial_translation('final_asr_pending')
            if self.active_asr and self.active_asr.caption is caption and not self.active_asr.final:
                self.active_asr.cancel.set()
        if not self.asr_queue.offer(job):
            self.finish(caption, 'overloaded', stage='asr')
            return None
        if final:
            job.budget_timer=self.loop.call_later(job.budget.remaining(),self.expire_asr,job)
        return job

    def inherited_korean_probe(self,caption,frames):
        """An owned child draft only nominates fresh, unhinted prefix checks."""
        from server.intelligence.meeting_context import vocabulary
        if (not self.auto_language or set(self.languages)!={'ko','en','ru','vi','km','bn'}
                or getattr(self.backend,'policy',{}).get('ko') not in PRIMARY_ASR
                or caption.language!='ko' or caption.language_confirmed or not caption.left_parent_id
                or not caption.speech_observed or vocabulary(self.context,'ko') or vocabulary(self.context,'en')):return None
        from server.asr.qwen_sentences import inherited_korean_probe
        return inherited_korean_probe(caption.last_sentence_alignment,caption.text,frames)

    def flush_source(self, name, reason='flush', drain_pending=True):
        source = self.sources[name]
        if drain_pending and source.pending:
            raw, start = bytes(source.pending), source.pending_start
            source.pending.clear()
            self.block(name, raw, start)
        caption = source.caption
        if caption:
            if caption.language_confirmed:source.recent_language=caption.language
            self.event('caption.ended', caption)
            if source.voiced >= int(.2 * RATE):
                self.schedule_asr(caption, bytes(source.audio[:MAX_FRAMES * 2]), True, reason)
            else:
                caption.text = caption.translation = ''
                self.finish(caption, 'no_speech')
        source.caption = None
        source.audio = bytearray()
        source.preroll = b''
        source.voiced = source.silent = source.scheduled_frames = source.voice_probe_frames = 0
        source.speech_silent = 0
        source.speech_confirmed = False
        source.speech_resume = None
        source.voice_candidate = None
        if reason in {'pause', 'audio_gap', 'stop'}:
            source.recent_audio=b'';source.recent_language=''
            if source.speech_activity is not None:source.speech_activity.reset()

    def flush(self, reason='flush'):
        for name in self.sources:
            self.flush_source(name, reason)

    def pause(self):
        self.flush('pause')
        self.paused = True
        self.event('session.paused')

    def resume(self):
        self.paused = False
        self.event('session.resumed')
