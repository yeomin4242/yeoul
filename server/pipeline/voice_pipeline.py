"""Speaker voice embedding loop, speaker turn splits, and language-evidence splits."""
import asyncio

import numpy as np

from server.speakers.speakers import unit
from server.storage.annotations import speaker_root
from .caption_state import AudioSpan, TranslationSource, language_handoff_anchor
from .models import FINAL_LIMIT, RATE, Caption, _left_context_bytes


class VoicePipelineMixin:
    async def voice_loop(self):
        # One newest probe per input; speaker work cannot build an audio backlog.
        while True:
            if not self.voice_pending:
                self.voice_changed.clear()
                await self.voice_changed.wait()
                continue
            name, (caption, audio, start) = self.voice_pending.popitem(last=False)
            source = self.sources[name]
            try:
                analysis = await self.backend.embed_speaker(audio)
            except Exception:
                continue
            if self.closed or self.stopping or source.caption is not caption or caption.ending:
                continue
            observed_end = start + len(audio)//2
            if observed_end < caption.speaker_observed_end:
                continue
            caption.speaker_observed_end = observed_end
            if analysis.get('status') in ('ok','mixed'):
                caption.speech_observed = True
            if analysis.get('status') != 'ok':
                source.voice_candidate = None
                if analysis.get('status') == 'mixed' and (caption.speaker_id is not None or caption.speaker_status != 'mixed'):
                    caption.speaker_id = None
                    caption.speaker_status = 'mixed'
                    self.event('speaker.updated', caption)
                continue
            vector = analysis['embedding']
            if caption.voice_reference is None:
                caption.voice_reference = vector
                identity = self.speakers.identify(analysis, merges=self.annotations['merges'])
                caption.speaker_id, caption.speaker_status = identity['speaker_id'], identity['speaker_status']
                self.event('speaker.updated', caption)
                continue
            similarity = float(np.asarray(caption.voice_reference) @ np.asarray(vector))
            identity = self.speakers.identify(analysis, allow_new=False, merges=self.annotations['merges'])
            current_person = speaker_root(caption.speaker_id,self.annotations['merges'])
            matched_person = speaker_root(identity['speaker_id'],self.annotations['merges'])
            known_other = (caption.speaker_id is not None and identity['speaker_id'] is not None
                           and matched_person != current_person
                           and identity.get('speaker_similarity',0) > .72)
            if similarity >= .45 and not known_other:
                source.voice_candidate = None
                # A single opening window is a poor permanent reference for
                # changing pronunciation. Adapt only while both the current
                # reference and the meeting registry confidently support the
                # same person. This never trains another person's profile.
                if similarity >= .6 and caption.speaker_id is not None:
                    if (matched_person == current_person
                            and identity.get('speaker_similarity',0) > .72):
                        caption.voice_reference = unit(
                            .75*np.asarray(caption.voice_reference) + .25*np.asarray(vector))
                # An ambiguous first window must not postpone a returning voice
                # until final ASR. Retry only existing identities; a short sliding
                # probe is not grounds to allocate another person number.
                if caption.speaker_id is None and caption.speaker_status == 'uncertain':
                    if identity['speaker_id'] is not None:
                        caption.speaker_id, caption.speaker_status = identity['speaker_id'], identity['speaker_status']
                        self.event('speaker.updated', caption)
                continue
            candidate = source.voice_candidate
            target = matched_person if known_other else None
            previous_target = candidate[2] if candidate is not None and len(candidate)>2 else None
            if (candidate is None or previous_target != target
                    or float(np.asarray(candidate[1]) @ np.asarray(vector)) < .6):
                source.voice_candidate = (start, vector, target)
                continue
            # Similar voices may not cross the raw-distance threshold. A known
            # returning person needs agreement from non-overlapping probes
            # before overriding that anchor; one transient match is insufficient.
            if known_other and similarity >= .45 and start-candidate[0] < int(1.6*RATE):
                continue
            self.split_voice(name, caption, candidate[0] + int(.3 * RATE), analysis)

    def split_voice(self, name, caption, boundary, analysis):
        source = self.sources[name]
        cut = boundary - caption.start
        if (source.caption is not caption or caption.ending or len(self.asr_queue.finals)>=FINAL_LIMIT
                or cut < int(.4 * RATE) or len(source.audio) // 2 - cut < int(.8 * RATE)):
            return
        audio = bytes(source.audio)
        end = caption.end
        speech_end=caption.speech_end
        caption.speech_end=min(speech_end,boundary)
        caption.end = boundary
        caption.speaker_observed_end = min(caption.speaker_observed_end,boundary)
        self.event('caption.ended', caption)
        self.schedule_asr(caption, audio[:cut * 2], True, 'speaker_change')
        next_caption = Caption(name, source.language, caption.target, boundary, end=end, speech_end=max(boundary,speech_end))
        context=caption.left_context if caption.left_context_language==caption.language else b''
        next_caption.left_context=(context+audio[:cut*2])[-_left_context_bytes(self.backend):]
        next_caption.left_context_language=caption.language
        next_caption.left_parent_id=caption.identity
        next_caption.quiet_boost=caption.quiet_boost
        next_caption.voice_reference = analysis['embedding']
        next_caption.speaker_observed_end = end
        next_caption.speech_observed = True
        identity = self.speakers.identify(analysis, merges=self.annotations['merges'])
        next_caption.speaker_id, next_caption.speaker_status = identity['speaker_id'], identity['speaker_status']
        source.caption = next_caption
        source.audio = bytearray(audio[cut * 2:])
        source.scheduled_frames = source.voice_probe_frames = len(source.audio) // 2
        source.voice_candidate = None
        source.voiced = len(source.audio) // 2
        self.captions[next_caption.identity] = next_caption
        self.event('caption.started', next_caption)
        self.schedule_asr(next_caption, bytes(source.audio), False)

    def split_language_evidence(self,job,evidence):
        caption=job.caption;source=self.sources[caption.source]
        if not self.auto_language or caption.locked or caption.commit is not None:return False
        if job.final:
            # A flushed final owns its immutable request, even if recording has
            # already advanced to another caption on this source.
            if job.request is None or job.budget.expired():return False
            audio=job.request.audio;end=job.request.span.end
        else:
            if caption.ending or self.paused or self.stopping or source.caption is not caption:return False
            audio=bytes(source.audio);end=caption.end
        anchor=language_handoff_anchor(caption.language_anchors,caption.language,
            AudioSpan(caption.source,caption.start,end),evidence,self.languages)
        if anchor is None:return False
        # A final split needs two final slots. Check before changing either
        # owner or emitting events so overload keeps the original final PCM.
        # Live splits need one final slot; their suffix remains a live draft.
        slots=2 if job.final else 1
        if len(self.asr_queue.finals)+slots>FINAL_LIMIT:return False
        boundary=anchor.span.end
        cut=boundary-caption.start
        speech_end=caption.speech_end;right_context=caption.right_context
        if not round(.4*RATE)<=cut<=len(audio)//2-round(.4*RATE):return False
        self.asr_queue.discard(caption);self.translation_queue.discard(caption)
        old=caption.desired
        snapshot=TranslationSource.capture(caption,anchor.text,job.revision,boundary,self.context)
        prior=old.translation_source if old else None
        # Retain only a fully completed exact-input draft. The final ASR must
        # still verify the owner before schedule_translation can publish it.
        retain=bool(old and old.completed and old.status=='ok' and old.output.strip() and not old.cancel.is_set()
            and not old.final and prior and not prior.parts and not snapshot.parts
            and prior.span.source==snapshot.span.source and prior.span.start==snapshot.span.start
            and old.text==snapshot.text and prior.revision<=snapshot.revision and prior.text==snapshot.text
            and prior.language==snapshot.language and prior.target==snapshot.target
            and prior.context_json==snapshot.context_json)
        if old and not retain:old.cancel.set()
        if retain:old.withheld=True
        caption.desired=old if retain else None;caption.translation='';caption.parts=[]
        caption.text=anchor.text;caption.applied=job.revision;caption.recognized_end=boundary
        caption.end=boundary;caption.speech_end=min(speech_end,boundary)
        caption.right_context=audio[cut*2:]
        self.event('source.partial',caption,text=caption.text,end_sample=boundary,translation_reset=True)
        self.event('caption.ended',caption)
        budget=job.budget if job.final else None
        parent_job=self.schedule_asr(caption,audio[:cut*2],True,'language_evidence',budget=budget)
        child=Caption(caption.source,caption.language,caption.target,boundary,end=end,
            speech_end=max(boundary,min(end,speech_end)),previous_language=caption.language)
        child.left_context=(caption.left_context+audio[:cut*2])[-_left_context_bytes(self.backend):] if 'cohere_asr' in (getattr(self.backend,'policy',{}) or {}).values() else audio[:cut*2][-2*RATE*2:]
        child.left_context_language=caption.language;child.left_parent_id=caption.identity
        child.quiet_boost=caption.quiet_boost
        child.right_context=right_context if job.final else b''
        if not job.final:
            source.caption=child;source.audio=bytearray(audio[cut*2:]);source.preroll=b''
            source.scheduled_frames=source.voiced=len(source.audio)//2
            source.voice_probe_frames=0;source.voice_candidate=None;source.speech_confirmed=False
        # Keep an older final's newly discovered suffix before newer owners in
        # the session's source order, without modifying their PCM or live state.
        items=list(self.captions.items())
        index=next((i+1 for i,(key,_) in enumerate(items) if key==caption.identity),len(items))
        items.insert(index,(child.identity,child));self.captions.clear();self.captions.update(items)
        if self.native_speakers:self.native_speakers.apply(child)
        self.event('caption.started',child)
        # The new owner's real PCM decides its language; the tail guess is no label.
        child_job=self.schedule_asr(child,audio[cut*2:],job.final,'language_evidence' if job.final else '',budget=budget)
        if job.final:
            split_jobs=[item for item in (parent_job,child_job) if item is not None]
            queued=[item for item in self.asr_queue.finals if item not in split_jobs]
            index=next((i for i,item in enumerate(queued)
                if item.caption.source==caption.source and item.caption.start>=caption.start),len(queued))
            queued[index:index]=split_jobs
            self.asr_queue.finals.clear();self.asr_queue.finals.extend(queued)
        return True

    async def bounded_asr_voice(self, job, *, check_turns):
        if job.budget.expired():
            self.expire_asr(job)
            return {'status': 'unavailable'}
        pending = self._asr_voice_probe
        if pending is not None and not pending.done():
            return {'status': 'unavailable'}
        probe = getattr(self.backend, 'embed_asr_speaker', self.backend.embed_speaker)
        task = asyncio.create_task(probe(job.audio, check_turns=check_turns))
        self._asr_voice_probe = task
        def settled(done):
            if self._asr_voice_probe is done:
                self._asr_voice_probe = None
            if not done.cancelled():
                done.exception()
        task.add_done_callback(settled)
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=job.budget.remaining())
        except asyncio.TimeoutError:
            self.expire_asr(job)
            return {'status': 'unavailable'}
        except Exception:
            return {'status': 'unavailable'}
