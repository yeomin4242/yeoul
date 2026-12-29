"""Translation scheduling, deadline management, delta emission, and worker loop mixin."""
import math
import time

import regex

from server.translation.models import TranslationWorkerRestarted
from server.translation.part_translation import PartTranslationError
from server.translation.translation_units import project_caption, translation_matches
from .caption_state import TranslationSource
from .models import (
    CONSERVATIVE_ENDPOINT_FRAMES,
    ENDPOINT_FRAMES,
    FINAL_LIMIT,
    PRIMARY_ASR,
    RATE,
    Job,
)


class TranslationPipelineMixin:
    def cancel_partial_translation(self, reason):
        job = self.active_translation
        if job and not job.final and not job.cancel.is_set():
            job.reason = reason
            job.cancel_requested_at = time.monotonic()
            job.cancel.set()
            self.event('translation.cancelling', job.caption, reason=reason,
                       cancelled_revision=job.revision)

    def hold_translation_for_final(self,caption):
        job=self.active_translation
        if (self.closed or job is None or job.final or job.completed or job.cancel.is_set()
                or job.caption is not caption or caption.desired is not job
                or caption.language not in ('ko','en')
                or (self.auto_language and not caption.language_confirmed)
                or self.translation_queue.finals or job.text!=caption.text
                or job.context!=self.context or not 4<=len(job.output.strip())<=512
                or time.monotonic()-job.created>2):return False
        from .live_clauses import completed
        from .caption_turns import _reading_units
        if not completed(job.text)or _reading_units(job.text)>24:return False
        # A nearly finished exact-input translation can outlive final ASR.
        # Keep new output private until that ASR verifies the exact source.
        # An unproductive hold expires promptly; changed final input still
        # cancels immediately through the normal source/revision checks.
        job.withheld=True
        def expire():
            if (not self.closed and self.active_translation is job
                    and caption.desired is job and not job.completed and not job.final):
                self.cancel_partial_translation('final_asr_pending')
        self.loop.call_later(.35,expire)
        return True

    def translation_endpoint_pending(self,caption):
        source=self.sources[caption.source]
        if source.caption is not caption:return False
        # Do not start a fresh prefill in the last 150 ms of a known endpoint.
        # It would be cancelled immediately and still occupy the shared GPU.
        margin=int(.15*RATE)
        endpoint=ENDPOINT_FRAMES if source.speech_confirmed or source.speech_activity is None else CONSERVATIVE_ENDPOINT_FRAMES
        if source.silent>=endpoint-margin:return True
        whisper=(getattr(self.backend,'policy',{}).get(caption.language) in ('whisper',*PRIMARY_ASR)
                 and (not self.auto_language or caption.language_confirmed))
        return bool(whisper and source.speech_confirmed and source.speech_silent>=CONSERVATIVE_ENDPOINT_FRAMES-margin)

    def arm_queued_translation_deadline(self, job):
        """A final can expire while another translation still owns the worker."""
        if job.translation_queue_timer is not None:
            job.translation_queue_timer.cancel()
        remaining = max(0, self.translation_remaining(job))
        job.translation_queue_timer = self.loop.call_later(remaining, self.expire_queued_translation, job)

    def expire_queued_translation(self, job):
        if job not in self.translation_queue.finals and self.active_translation is not job:
            return
        remaining = self.translation_remaining(job)
        if remaining > 0:
            self.arm_queued_translation_deadline(job)
            return
        if job.translation_queue_timer is not None:
            job.translation_queue_timer.cancel()
            job.translation_queue_timer = None
        if job in self.translation_queue.finals:
            self.translation_queue.finals.remove(job)
        job.reason = 'translation_deadline'
        job.cancel.set()
        caption = job.caption
        if not self.closed and not caption.locked and caption.desired is job:
            self.finish(caption, 'deadline_exceeded', stage='translation')

    def translation_remaining(self,job):
        clock=getattr(self.backend,'translation_budget',None)
        return clock.remaining(job.created) if clock else 20-(time.monotonic()-job.created)

    def schedule_translation(self, caption, text, final, *, retry_from=None, withheld=False, retry_kind='parts'):
        clock=getattr(self.backend,'translation_budget',None)
        self.translation_queue.final_limit=2*FINAL_LIMIT if clock and clock.recent() else FINAL_LIMIT
        if final:
            # Timer callbacks can be delayed by event-loop work. Retire due
            # jobs before checking queue capacity for this newly committed text.
            for queued in tuple(self.translation_queue.finals):
                if self.translation_remaining(queued)<=0:
                    self.expire_queued_translation(queued)
        if not final and self.translation_endpoint_pending(caption):return
        if caption.locked or (caption.source_final and not final):
            return
        if self.transcription_only:
            if final:self.finish(caption,'ok')
            return
        old = caption.desired
        context=self.translation_terms.context(self.context,caption.source,caption.language,caption.target,caption.start,text,
                                               speaker_id=caption.speaker_id,speaker_status=caption.speaker_status)
        snapshot=TranslationSource.capture(caption,text,caption.applied,caption.recognized_end,context)
        if retry_from is not None and retry_from.translation_source is not None:
            snapshot=retry_from.translation_source
        if retry_from is None and (old and old.text == text and old.translation_source is not None
                and old.translation_source.language == snapshot.language and old.translation_source.target == snapshot.target
                and old.translation_source.context_json == snapshot.context_json
                and old.translation_source.parts == snapshot.parts
                and (old.translation_source == snapshot or (not final and not old.final
                    and ((old.completed and old.status=='ok' and bool(old.output.strip()))
                         or (old is self.active_translation
                             and not old.completed and not old.withheld))
                    and old.translation_source.span.source == snapshot.span.source
                    and old.translation_source.span.start == snapshot.span.start
                    and old.translation_source.span.end <= snapshot.span.end
                    and old.translation_source.revision <= snapshot.revision) or (final and caption.commit is not None
                    and caption.commit.text == snapshot.text and caption.commit.revision == snapshot.revision
                    and caption.commit.span == snapshot.span and caption.commit.language == snapshot.language
                    and caption.commit.target == snapshot.target
                    and old.translation_source.span.source == snapshot.span.source
                    and old.translation_source.span.start == snapshot.span.start
                    # Translation depends on the verified text and context,
                    # not how much extra audio the earlier observation owned.
                    # A shorter final may reuse only a completed, successful
                    # output; pending or failed work keeps the prior rule.
                    and (old.translation_source.span.end <= snapshot.span.end or
                         (old.completed and old.status=='ok' and bool(old.output.strip())))
                    and old.translation_source.revision <= snapshot.revision))
                and not old.cancel.is_set()) and not (final and caption.parts):
            if not final and old.translation_source != snapshot:
                # The exact text/context still owns this newer observation.
                # Keep identical active work too: restarting the same prefill
                # on every CTC observation otherwise starves its first token.
                # Re-publish only completed output; never extend the budget.
                old.translation_source = snapshot
                old.source_revision = caption.applied
                old.end = caption.recognized_end
                caption.last_translation_at = time.monotonic()
                if old.completed and not old.withheld:
                    caption.translation = old.output
                    self.event('translation.partial', caption, text=old.output, status=old.status,
                               source_revision=old.source_revision, end_sample=old.end)
            if final:
                old.withheld = False
                old.final = True
                old.created = time.monotonic()
                old.translation_source = snapshot
                old.source_revision = caption.applied
                old.end = caption.recognized_end
                if old.completed:
                    caption.translation = old.output
                    self.finish(caption, old.status)
                    return
                if old is not self.active_translation:
                    self.translation_queue.discard(caption)
                    # discard sets cancel: this same pending snapshot is promoted.
                    old.cancel.clear()
                    if not self.translation_queue.offer(old):
                        self.finish(caption, 'overloaded', stage='translation')
                    else:
                        self.arm_queued_translation_deadline(old)
                else:
                    self.arm_queued_translation_deadline(old)
            return
        caption.translation_revision += 1
        caption.translation = ''
        job = Job(caption, caption.translation_revision, final, text=text,
                  end=caption.recognized_end, source_revision=caption.applied, context=self.context,parts=tuple(p['text'] for p in caption.parts) if final and not self.whole_caption_translation else ())
        job.translation_source = snapshot
        job.context = snapshot.context()
        if final and caption.parts and caption.commit is not None:
            job.translation_unit = project_caption(
                caption_key=self.identity+':'+caption.identity, source=caption.source,
                source_revision=caption.applied, start=caption.start, end=caption.recognized_end,
                text=text, language=caption.language, target=caption.target,
                context=job.context, parts=caption.parts).translation
        job.withheld = withheld
        if retry_from is not None:
            job.created=retry_from.created
            job.parts_retry=retry_from.parts_retry+(retry_kind=='parts')
            job.worker_retry=retry_from.worker_retry+(retry_kind=='worker')
            job.glitch_retry=retry_from.glitch_retry+(retry_kind=='glitch')
            if retry_kind=='glitch':
                job.temperature=0.2
        if final:
            for part in caption.parts:part.update(translation='',status='translation_pending')
        caption.desired = job
        caption.last_translation_at = time.monotonic()
        if final or (self.active_translation and self.active_translation.caption is caption):
            self.cancel_partial_translation('newer_source')
        if old:
            old.cancel.set()
        if not self.translation_queue.offer(job):
            self.finish(caption, 'overloaded', stage='translation')
        else:
            if final:self.arm_queued_translation_deadline(job)
            self.event('translation.pending', caption, is_final_source=final,
                       translation_revision=job.revision,
                       source_revision=job.source_revision, end_sample=job.end)

    def completed_translation_ready(self,caption,stable):
        # Do not hold an agreed complete source behind the draft cadence when
        # the preceding draft finished and no queued work would be displaced.
        # This changes only start time; normal revision/cancellation and exact
        # final-source reuse still own the result.
        old=caption.desired
        if (self.streaming.name!='realtime' or caption.language not in ('ko','en')
                or (self.auto_language and not caption.language_confirmed) or stable!=caption.text
                or self.active_translation is not None or self.translation_queue
                or self.awaiting_final_asr or old is None or old.final
                or not old.completed or old.status!='ok' or old.cancel.is_set()
                or old.withheld or old.text==stable):return False
        if self.auto_language and len(self.languages)>1:
            age=caption.recognized_end-caption.start-caption.language_recheck_end
            if not caption.language_recheck_reliable or caption.language_recheck_end<=0 or not 0<=age<=RATE:return False
        source=self.sources[caption.source]
        if source.speech_activity is not None and not source.current_speech:return False
        from .live_clauses import completed
        return completed(stable)

    def prepare_first_translation(self, caption):
        # Compute once while the second ASR observation is in flight. Output
        # stays private until the exact input is in the agreed source prefix.
        # Khmer CTC drafts often revise word-internal characters: wait for the
        # safe agreed prefix instead of spending the worker on a first guess.
        if (caption.language == 'km' or self.streaming.name != 'realtime' or caption.first_translation_prepared
                or caption.desired is not None or self.transcription_only
                or (self.auto_language and not caption.language_confirmed)):
            return
        text = caption.text
        if caption.language != 'km':
            text = text.rsplit(' ', 1)[0] if ' ' in text else ''
        if len(regex.findall(r'\X', text)) < 4:
            return
        caption.first_translation_prepared = True
        self.schedule_translation(caption, text, False, withheld=True)

    def confirm_first_translation(self, caption, stable):
        job = caption.desired
        if job is None or not job.withheld or job.cancel.is_set():
            return False
        def complete_prefix(value, prefix):
            if not value.startswith(prefix):return False
            if len(value)==len(prefix):return True
            following=value[len(prefix)]
            if following.isspace():return True
            # Decimal punctuation may be part of the same numeric token.
            if following in '.,' and prefix[-1:].isdigit() and len(value)>len(prefix)+1 and value[len(prefix)+1].isdigit():return False
            return following in '.,!?;:，。！？；：។।'
        if complete_prefix(stable,job.text):
            job.withheld = False
            caption.last_translation_at = time.monotonic()
            if job.output:
                self.event('translation.delta', caption, text=job.output,
                           is_final_source=False, translation_revision=job.revision,
                           source_revision=job.source_revision, end_sample=job.end)
            if job.completed:
                caption.translation = job.output
                self.event('translation.partial', caption, text=job.output,
                           status=job.status, source_revision=job.source_revision,
                           end_sample=job.end)
            return True
        if not complete_prefix(caption.text,job.text):
            if self.active_translation is job:
                self.cancel_partial_translation('source_revised')
            job.cancel.set()
            self.translation_queue.discard(caption)
            caption.desired = None
            caption.last_translation_at = -math.inf
        return False

    def translation_matches_commit(self,job):
        commit=job.caption.commit
        if not job.final or commit is None:return True
        snapshot=job.translation_source
        matches=bool(snapshot and snapshot.span==commit.span and snapshot.revision==commit.revision
            and snapshot.text==commit.text and snapshot.language==commit.language and snapshot.target==commit.target)
        if not matches or job.translation_unit is None:
            return matches
        return translation_matches(job.translation_unit, caption_key=self.identity+':'+job.caption.identity,
            source=commit.span.source, source_revision=commit.revision, start=commit.span.start,
            end=commit.span.end, text=commit.text, language=commit.language, target=commit.target,
            context=job.context)

    def delta(self, job, value):
        caption = job.caption
        if self.closed or caption.locked or job.cancel.is_set() or job.completed or caption.desired is not job or not self.translation_matches_commit(job):
            return
        if caption.source_final and not job.final:
            return
        if job.parts:
            index=value.get('part_index')
            if type(index) is not int or not 0<=index<len(caption.parts):return
            part=caption.parts[index];part['translation']+=value['text_delta']
            self.event('translation.part_delta',caption,part_index=index,text=part['translation'],translation_revision=job.revision,source_revision=job.source_revision)
            return
        job.output += value['text_delta']
        if job.withheld:
            return
        self.event('translation.delta', caption, text=job.output,
                   is_final_source=job.final, translation_revision=job.revision,
                   source_revision=job.source_revision, end_sample=job.end)

    async def translation_loop(self):
        while True:
            # Let final ASR preempt drafts before starting more Qwen work.
            if self.awaiting_final_asr and not self.translation_queue.finals:
                self.translation_queue.changed.clear()
                await self.translation_queue.changed.wait()
                continue
            job = await self.translation_queue.get()
            if job.translation_queue_timer is not None:
                job.translation_queue_timer.cancel()
                job.translation_queue_timer = None
            if self.closed:
                return
            caption = job.caption
            if caption.locked or job.cancel.is_set() or caption.desired is not job or not self.translation_matches_commit(job):
                continue
            # get() may have started waiting before a final ASR was queued.
            # Recheck after wakeup so a newly offered draft cannot occupy the
            # shared GPU while that final is being verified. Keep the same
            # job/revision; a later source update can still replace it.
            if not job.final and self.awaiting_final_asr:
                self.translation_queue.offer(job)
                continue
            if job.final and self.translation_remaining(job)<=0:
                self.finish(caption, 'deadline_exceeded', stage='translation')
                continue
            if not job.final and time.monotonic() - job.created > 3:
                job.cancel.set()
                continue
            self.active_translation = job
            if job.final:
                self.arm_queued_translation_deadline(job)
            self.event('translation.started', caption, text='', is_final_source=job.final,
                       translation_revision=job.revision, source_revision=job.source_revision,
                       end_sample=job.end)
            try:
                result = await self.backend.translate(job, lambda value: self.loop.call_soon_threadsafe(self.delta, job, value))
                if result['type'] == 'cancelled':
                    self.event('translation.cancelled', caption, cancelled_revision=job.revision,
                               generation_tokens=result.get('generation_tokens', 0),
                               worker_elapsed_s=result.get('elapsed_s'),
                               cancellation_ack_s=(time.monotonic() - job.cancel_requested_at) if job.cancel_requested_at is not None else None)
                    if job.final and job.reason=='translation_deadline' and not self.closed and not caption.locked and caption.desired is job:self.finish(caption,'deadline_exceeded',stage='translation')
                    continue
                if self.closed or caption.locked or job.cancel.is_set() or caption.desired is not job or not self.translation_matches_commit(job):
                    continue
                if job.final and self.translation_remaining(job)<=0:
                    job.reason='translation_deadline';job.cancel.set()
                    self.finish(caption,'deadline_exceeded',stage='translation')
                    continue
                if job.withheld:
                    job.output = result['text'].strip()
                    job.completed = True
                    job.status = 'empty_translation' if not job.output else ('truncated' if result.get('truncated') else 'ok')
                    continue
                caption.translation = result['text'].strip()
                if (job.final and not job.parts and not job.glitch_retry and not result.get('truncated')
                        and caption.translation and self.translation_remaining(job) > 0):
                    from server.translation.translation_fidelity import has_mixed_script_glitch
                    if has_mixed_script_glitch(job.text, caption.translation, caption.language, caption.target):
                        job.completed = True
                        self.event('translation.retrying', caption, reason='mixed_script_glitch', translation_revision=job.revision)
                        self.schedule_translation(caption, job.text, True, retry_from=job, retry_kind='glitch')
                        continue
                if job.parts:
                    translated=result.get('parts');statuses=result.get('part_statuses',[])
                    if not isinstance(translated,list) or len(translated)!=len(caption.parts) or any(not isinstance(t,str) for t in translated):raise ValueError('Translation part mismatch')
                    if len(statuses)!=len(translated) or any(s not in ('ok','truncated','empty_translation') for s in statuses):raise ValueError('Translation part status mismatch')
                    if job.final and not job.parts_retry and not result.get('truncated') and any(not t.strip() for t in translated) and self.translation_remaining(job)>0:
                        # A complete JSON response can still omit a fragment.
                        # Retry once under the original deadline and a new
                        # translation revision; superseded deltas stay ignored.
                        job.completed=True
                        self.event('translation.retrying',caption,reason='empty_part',translation_revision=job.revision)
                        self.schedule_translation(caption,job.text,True,retry_from=job)
                        continue
                    for i,t in enumerate(translated):caption.parts[i].update(translation=t,status=statuses[i])
                status = 'empty_translation' if not caption.translation or result.get('parts_incomplete') else ('truncated' if result.get('truncated') else 'ok')
                job.completed = True
                job.status = status
                if job.final:
                    self.finish(caption, status)
                else:
                    self.event('translation.partial', caption, text=caption.translation, status=status,
                               source_revision=job.source_revision, end_sample=job.end)
                    # A completed draft can be reused only if its full input matches
                    # the later final source; retain result on the desired job.
                    job.output = caption.translation
            except TranslationWorkerRestarted as error:
                if self.closed or caption.locked or caption.desired is not job:continue
                if job.cancel.is_set():
                    if job.final and job.reason=='translation_deadline':self.finish(caption,'deadline_exceeded',stage='translation')
                    continue
                if job.final and not job.worker_retry and self.translation_remaining(job)>0:
                    job.completed=True
                    self.event('translation.retrying',caption,reason='worker_restart',translation_revision=job.revision)
                    self.schedule_translation(caption,job.text,True,retry_from=job,retry_kind='worker')
                elif job.final:
                    self.finish(caption,'translation_error')
            except PartTranslationError as error:
                if self.closed or caption.locked or caption.desired is not job:continue
                if job.cancel.is_set():
                    if job.final and job.reason=='translation_deadline':self.finish(caption,'deadline_exceeded',stage='translation')
                    continue
                if job.final and self.translation_remaining(job)<=0:
                    self.finish(caption,'deadline_exceeded',stage='translation');continue
                if job.final and job.parts and not job.parts_retry:
                    job.completed=True
                    self.event('translation.retrying',caption,reason='part_format',translation_revision=job.revision)
                    self.schedule_translation(caption,job.text,True,retry_from=job)
                else:
                    self.event('model.error',caption,stage='translation',error=type(error).__name__)
                    if job.final and not caption.locked and caption.desired is job:self.finish(caption,'translation_error')
            except Exception as error:
                if self.closed or caption.locked or caption.desired is not job:continue
                if job.cancel.is_set():
                    if job.final and job.reason=='translation_deadline':self.finish(caption,'deadline_exceeded',stage='translation')
                    continue
                self.event('model.error', caption, stage='translation', error=type(error).__name__)
                if job.final:
                    self.finish(caption, 'translation_error')
            finally:
                if job.translation_queue_timer is not None:
                    job.translation_queue_timer.cancel()
                    job.translation_queue_timer = None
                self.active_translation = None
