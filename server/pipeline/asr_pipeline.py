"""ASR execution loop, live clause splitting, and left-context confirmation mixin."""
import asyncio
import hashlib
import json
import math
import time

import regex

from server.asr.asr_budget import ASRBudget
from server.asr.language_policy import destination
from .caption_state import (
    ASRObservation,
    ASRRequest,
    LanguageAnchor,
    LanguageEvidence,
    SourceCommit,
    freeze,
    korean_english_capable,
    language_anchor,
)
from .caption_turns import build_parts
from .models import (
    CONSERVATIVE_ENDPOINT_FRAMES,
    FINAL_LIMIT,
    PRIMARY_ASR,
    RATE,
    Caption,
    Job,
    _left_context_bytes,
    _primary_worker,
    stable_prefix,
    stable_translation_prefix,
)


class AsrPipelineMixin:
    def endpoint_completed_source(self,job,result):
        c=job.caption;source=self.sources[c.source]
        if (job.final or self.paused or self.stopping or c.ending or source.caption is not c
                or not self.caption_turns or not c.language_confirmed or c.language not in ('ko','en')
                or source.speech_activity is None or source.current_speech or source.speech_confirmed
                or source.speech_silent<CONSERVATIVE_ENDPOINT_FRAMES
                or c.speech_end<c.start+int(.2*RATE) or c.end-c.speech_end<CONSERVATIVE_ENDPOINT_FRAMES
                or not result.get('word_timings')):return False
        from .live_clauses import frontier,completed
        if c.language=='ko':
            from server.asr.korean_clauses import closed_predicate
            if not closed_predicate(c.text):return False
        elif not completed(c.text):return False
        # A quiet later speaker must not inherit an earlier speaker's endpoint.
        # Require the latest lexical clock to be covered by observed voice.
        lexical=[w for w in result['word_timings']if any(ch.isalnum()for ch in w.get('word',''))]
        if not lexical:return False
        last=lexical[-1].get('end_s')
        if not isinstance(last,(int,float))or not math.isfinite(last)or c.start+round(last*RATE)>c.speech_end+round(.35*RATE):return False
        cut=frontier(c.text,result['word_timings'],c.start,job.end,c.last_alignment,available_end=c.end,allow_short_completed=True)
        if cut is None or cut['remainder'].strip()or cut['text'].strip()!=c.text.strip():return False
        # Only a twice-timed full utterance over continuing non-speech qualifies.
        # Keep ALL PCM for final recognition; do not promote a draft or voice ID.
        self.flush_source(c.source,'silence')
        return True

    def split_live_clause(self,job,result,previous,*,_depth=0,_verified_cut=None,_verified_language_prefix=False):
        caption=job.caption;source=self.sources[caption.source]
        qwen = getattr(self.backend,'policy',{}).get(caption.language) in PRIMARY_ASR
        if (self.streaming.name!='realtime' or not (self.caption_turns or qwen) or self.paused or self.stopping or
                len(self.asr_queue.finals)>=FINAL_LIMIT or
                caption.ending or source.caption is not caption or (self.auto_language and not caption.language_confirmed and _depth==0
                    and not (_verified_language_prefix and qwen and caption.language=='ko' and caption.speech_observed and _verified_cut)) or
                caption.language not in (('ko','en','ru') if qwen else ('ko','en')) or
                not qwen and (getattr(self.backend,'policy',{}).get(caption.language)!='whisper' or not result.get('word_timings'))):return False
        prior_alignment=caption.last_alignment
        prior_language=caption.left_context_language or caption.previous_language
        uncertain_switch=bool(self.auto_language and caption.language=='en' and prior_language and prior_language!='en' and not caption.language_recheck_reliable)
        from .live_clauses import boundary,repeated_english_frontier
        if qwen:
            if not caption.speech_observed:return False
            from server.asr.qwen_sentences import boundary as sentence_boundary
            alignment = result.get('sentence_alignment')
            if not isinstance(alignment, dict) or alignment.get('text') != caption.text:alignment = None
            cut = (_verified_cut if _verified_cut is not None else
                   sentence_boundary(alignment, caption.last_sentence_alignment, caption.language,
                                     caption.start, job.end, caption.end))
            # A missing alignment is not a new observation. Keep the last real
            # window so the next valid decode can still independently agree.
            if alignment is not None:
                caption.last_sentence_alignment = alignment
                from server.asr.qwen_timing_origin import validate as valid_origin
                request=job.request;origin=result.get('sentence_origin')
                model_instance=getattr(_primary_worker(self.backend,caption.language),'instance_id',None)
                caption.last_sentence_origin=(origin if request is not None and valid_origin(
                    origin,alignment,request.span,request.audio,model_instance=model_instance) else None)
                caption.last_sentence_origin_owner=caption.identity if caption.last_sentence_origin is not None else ''
            if cut is None:return False
            # Avoid mid-speech micro-cuts (<4s) under Cohere while speech is actively
            # accumulating (<10s) so Cohere keeps rich sentence-level context.
            if (getattr(self.backend, 'policy', {}).get(caption.language) == 'cohere_asr'
                    and _depth == 0 and _verified_cut is None
                    and cut['sample'] - caption.start < 4 * RATE
                    and caption.end - caption.start < 10 * RATE):
                return False
        else:
            if _verified_cut is not None:
                cut=_verified_cut
            elif uncertain_switch:
                if not caption.speech_observed or not source.current_speech:return False
                cut=repeated_english_frontier(caption.text,result['word_timings'],caption.start,job.end,caption.last_alignment,available_end=caption.end)
                if cut is None:return False
            else:
                cut=boundary(caption.text,previous,result['word_timings'],caption.start,job.end,allow_unstable=caption.speech_observed,previous_alignment=caption.last_alignment,catch_up=self.auto_language and caption.language=='ko',allow_english_clock=caption.language=='en' and caption.language_confirmed,available_end=caption.end)
            if cut is not None and not uncertain_switch and not cut['agreed'] and not cut.get('body_agreed'):cut=None
            live=self.native_speakers.live.get(caption.source)if self.native_speakers else None
            fresh_native=bool(caption.speech_observed and live and live['end_sample']>=caption.end-int(.6*RATE) and live['end_sample']-max(job.end,live['start_sample'])>=int(.2*RATE))
            if cut is None and (source.current_speech or fresh_native):
                from .live_clauses import frontier,completed
                normalize=lambda value:regex.sub(r'[\W_]+','',value).casefold()
                prior=caption.last_alignment
                completed_repeat=bool(isinstance(prior,dict) and normalize(prior.get('text',''))==normalize(caption.text)
                    and completed(caption.text))
                # Later paragraphs can advance on a fully repeated completed sentence.
                # Never carry the startup-only fuzzy/incomplete clause rule forward.
                if source.first_caption_id==caption.identity or completed_repeat:
                    cut=frontier(caption.text,result['word_timings'],caption.start,job.end,caption.last_alignment,available_end=caption.end,allow_short_completed=completed_repeat)
                if cut is None and caption.speech_observed and caption.language=='ko':
                    from .live_clauses import completed_korean_frontier
                    cut=completed_korean_frontier(caption.text,result['word_timings'],caption.start,job.end,caption.last_alignment,available_end=caption.end)
                if cut is None and caption.speech_observed:
                    from .live_clauses import repeated_body_frontier
                    cut=repeated_body_frontier(caption.text,result['word_timings'],caption.start,job.end,caption.last_alignment,available_end=caption.end)
                if cut is None and caption.speech_observed and caption.language=='ko':
                    from .live_clauses import projected_korean_frontier
                    cut=projected_korean_frontier(caption.text,result['word_timings'],caption.start,job.end,caption.last_alignment,available_end=caption.end,source=caption.source)
            if cut is None:return False
        from .caption_turns import _reading_units
        if (caption.language=='ko' and regex.search(r'\p{Hangul}',cut['remainder'])
                and len(cut['remainder'].split())==1 and _reading_units(cut['remainder'])<4
                and cut['remainder'].rstrip().endswith(('?','？'))):
            from .live_clauses import completed
            if (not cut['agreed']or not completed(cut['text'])
                    or previous.rstrip().endswith(cut['remainder'])):return False
            # Verify this tiny tail from its own unchanged audio. An unverified
            # one-word question must not hold the agreed parent or be displayed
            # as the next source before its independent decode.
            cut={**cut,'remainder':''}
        if _depth:
            # Do not manufacture tiny context-free replies from a long clause.
            # Reuse only independently agreeing clocks, including a complete
            # multiword sentence. Every queued final still verifies owned PCM.
            if not (cut.get('strong_two_clock') or cut.get('clock_agreed')) or len(cut['remainder'].split())<2 or _reading_units(cut['remainder'])<4:return False
        audio=bytes(source.audio);offset=cut['sample']-caption.start;end=caption.end
        speech_end=caption.speech_end
        if not 0<offset<len(audio)//2:return False
        nominated_tail=None;nominated_origin=None
        from server.intelligence.meeting_context import vocabulary
        if (qwen and self.auto_language and set(self.languages)=={'ko','en','ru','vi','km','bn'}
                and not vocabulary(job.context,'ko') and not vocabulary(job.context,'en')
                and caption.language=='ko' and _verified_cut is not None
                and result.get('type') in ('sentence_probe','sentence_probe_pair','inherited_sentence_probe','inherited_sentence_agreement')
                and not cut['remainder'] and job.request is not None):
            request=job.request
            # A bounded head does not observe the later words. Reuse only the
            # full, frozen earlier observation of this exact unchanged owner,
            # as a draft nomination for two NEW head checks, never as a final.
            if (request.span.source==caption.source and request.span.start==caption.start
                    and request.span.end==job.end and request.span.end-request.span.start==len(request.audio)//2
                    and len(request.audio)%2==0 and bytes(job.audio)==request.audio
                    and audio[:len(request.audio)]==request.audio
                    and request.caption.text==caption.text and request.sentence_alignment):
                from server.asr.qwen_sentences import timed_tail
                try:observed=json.loads(request.sentence_alignment)
                except (ValueError,TypeError):observed=None
                if (isinstance(observed,dict) and observed.get('text')==request.caption.text
                        and type(observed.get('audio_frames'))is int
                        and observed['audio_frames']<=len(request.audio)//2):
                    nominated_tail=timed_tail(observed,offset)
                    if nominated_tail is not None:
                        from server.asr.qwen_timing_origin import derive
                        nominated_origin=derive(request.sentence_origin,observed,nominated_tail,offset,
                                                request.span,request.audio)
        caption.boundary_projection=cut.get('clause_projection')
        self.asr_queue.discard(caption)
        if _depth:
            # The full tail was already published at revision zero. Its clamp
            # is a new source view; equal revisions are ignored by the client.
            caption.revision+=1
            caption.applied=caption.revision
        caption.stable_text=cut['text']
        caption.speech_end=min(speech_end,cut['sample'])
        caption.end=cut['sample'];caption.text=cut['text'];caption.recognized_end=cut['sample'];caption.translation=''
        self.event('source.partial',caption,text=caption.text,end_sample=caption.end,translation_reset=True)
        self.event('caption.ended',caption)
        # Preview the tail immediately, but verify final words with real right
        # context: cropping at the last word can drop an otherwise stable clause.
        caption.right_context=(job.audio or audio[:max(0,job.end-caption.start)*2])[offset*2:]
        gain=result.get('input_gain',1.)
        caption.replay_gain=float(gain)if isinstance(gain,(int,float))and 1<=gain<=4 else 1.
        self.schedule_asr(caption,audio[:offset*2],True,'acoustic_frontier'if cut.get('frontier')else'stable_clause')
        next_caption=Caption(caption.source,caption.language,caption.target,cut['sample'],end=end,speech_end=max(cut['sample'],speech_end))
        context=caption.left_context if caption.left_context_language==caption.language else b''
        next_caption.left_context=(context+audio[:offset*2])[-_left_context_bytes(self.backend):]
        next_caption.left_context_language=caption.language
        next_caption.left_parent_id=caption.identity
        next_caption.quiet_boost=caption.quiet_boost
        next_caption.text=cut['remainder'];next_caption.recognized_end=job.end
        from .live_clauses import tail_alignment
        # This tail was already recognized in real audio. Preserve that first
        # clock for the next independent decode, including short questions and
        # multi-clause tails. Validation rejects words crossing the cut.
        next_caption.last_alignment=tail_alignment(result.get('word_timings',[]),next_caption.text,caption.start,cut['sample'],job.end)
        if qwen:
            from server.asr.qwen_sentences import tail as sentence_tail
            next_caption.last_sentence_alignment=sentence_tail(result.get('sentence_alignment'),next_caption.text,offset)
            if next_caption.last_sentence_alignment is not None and job.request is not None:
                from server.asr.qwen_timing_origin import derive
                next_caption.last_sentence_origin=derive(result.get('sentence_origin'),result.get('sentence_alignment'),
                    next_caption.last_sentence_alignment,offset,job.request.span,job.request.audio)
            if next_caption.last_sentence_alignment is None and nominated_tail is not None:
                next_caption.text=nominated_tail['text']
                next_caption.last_sentence_alignment=nominated_tail
                next_caption.last_sentence_origin=nominated_origin
                next_caption.recognized_end=next_caption.start+nominated_tail['audio_frames']
                # block() records the end of a currently positive 100ms VAD
                # block. If that entire block belongs to the child, retain
                # this independent speech evidence, without a language/ID.
                if caption.vad_speech_observed and speech_end-cut['sample']>=round(.1*RATE):
                    next_caption.speech_observed=True
                    next_caption.vad_speech_observed=True
            elif next_caption.last_sentence_alignment is None and not next_caption.text:
                next_caption.recognized_end=next_caption.start
            if next_caption.last_sentence_origin is not None:next_caption.last_sentence_origin_owner=next_caption.identity
        # A pending speaker identity does not erase already observed speech in
        # this very PCM tail. Carry only voice activity, never a voice ID/profile.
        # Without this, chained short clauses lose their two-clock eligibility
        # until the diarizer happens to cover their new caption object.
        if (korean_english_capable(self.languages, getattr(self.backend, 'policy', {})) and caption.language=='ko'
                and caption.speech_observed and next_caption.last_alignment
                and speech_end-cut['sample']>=round(.2*RATE)):
            covered=(speech_end-cut['sample'])/RATE
            spoken=[w for w in next_caption.last_alignment['words']
                if any(ch.isalnum()for ch in w['word']) and w['end_s']<=covered+.05
                and .04<=w['end_s']-w['start_s']<=1.5 and w['probability']>=.5]
            if (len(spoken)>=2 and max(w['probability']for w in spoken)>=.7
                    and sum(w['end_s']-w['start_s']for w in spoken)>=.2):
                next_caption.speech_observed=True
        source.caption=next_caption;source.audio=bytearray(audio[offset*2:]);source.preroll=b''
        source.scheduled_frames=source.voiced=len(source.audio)//2;source.voice_probe_frames=0;source.voice_candidate=None
        source.speech_confirmed=False
        self.captions[next_caption.identity]=next_caption
        if self.native_speakers:self.native_speakers.apply(next_caption)
        source.speech_confirmed=bool(next_caption.text and next_caption.speech_observed)
        self.event('caption.started',next_caption)
        if next_caption.text:self.event('source.partial',next_caption,text=next_caption.text,end_sample=next_caption.recognized_end)
        # One full snapshot can already confirm more than one clause against
        # the previous independent snapshot. Reuse those actual tail clocks
        # for boundary selection, instead of decoding a redundant preview.
        # Every queued final still runs ASR/LID on its owned PCM normally.
        chained=False
        current_alignment=next_caption.last_alignment
        if _depth<2 and caption.language=='ko' and current_alignment is not None:
            from .live_clauses import prior_tail
            earlier=prior_tail(prior_alignment,caption.start,cut['sample'])
            if earlier is not None and earlier['end']<job.end:
                next_caption.last_alignment=earlier
                snapshot=job.audio or audio[:max(0,job.end-caption.start)*2]
                observed_job=Job(next_caption,next_caption.revision,False,audio=snapshot[offset*2:],end=job.end,context=job.context)
                chained=self.split_live_clause(observed_job,{**result,'text':current_alignment['text'],'word_timings':current_alignment['words']},earlier['text'],_depth=_depth+1)
                if not chained:next_caption.last_alignment=current_alignment
        # A recognized tail is already visible. Do not postpone the immutable
        # source/translation for another preview unless the tail is still empty.
        if not chained:
            if not qwen and not next_caption.text and len(self.asr_queue.finals)==1:self.asr_queue.preview_caption=next_caption
            self.schedule_asr(next_caption,bytes(source.audio),False)
        return True

    def confirm_left_context(self,caption,words):
        children=[c for c in self.captions.values()if c.left_parent_id==caption.identity]
        for child in children:
            child.left_context_prefix='';child.left_speaker_id=None;child.left_speaker_status='pending'
        if not caption.source_final or not children or not caption.text:return
        from server.speakers.word_speakers import annotate_words
        try:rows=annotate_words(caption.text,words,caption.start,caption.end,[])['words']
        except (ValueError,AssertionError,TypeError):return
        for child in children:
            if not child.left_context or child.left_context_language!=caption.language:continue
            first=caption.end-len(child.left_context)//2-int(.05*RATE)
            child.left_context_prefix=''.join(r['text']for r in rows if r['start_sample']>=first).strip()
            child.left_speaker_id=caption.speaker_id;child.left_speaker_status=caption.speaker_status

    def retain_sentence_probe_attempt(self,job):
        """Cancellation retires a result, not a host-started optional attempt."""
        from server.asr.qwen_probe_attempt import validated,defer,deferred_for,same_probe_owner
        request=job.request;attempt=job.sentence_probe_attempt;caption=job.caption
        if (job.final or request is None or caption.locked or caption.commit is not None
                or caption.language!=request.caption.language
                or self.sources[caption.source].caption is not caption
                or request.span.source!=caption.source or request.span.start!=caption.start
                or job.end!=request.span.end or bytes(job.audio)!=request.audio
                or bytes(self.sources[caption.source].audio[:len(request.audio)])!=request.audio
                or getattr(self.backend,'policy',{}).get(request.caption.language) not in PRIMARY_ASR):
            return
        proposed=validated(attempt,request)
        if proposed is None:return
        current=getattr(_primary_worker(self.backend,request.caption.language),'instance_id',None)
        if current!=attempt.invocation.model_instance:return
        try:options=json.loads(attempt.invocation.options_json)
        except (ValueError,TypeError):return
        previous=caption.sentence_probe_deferred
        related=same_probe_owner(previous,request,options,current)
        anchor_end=proposed['word_end_frames']
        if related:anchor_end=max(anchor_end,previous.word_end_frames)
        if attempt.deferred_retry:
            state=getattr(request.caption,'sentence_probe_deferred',None)
            if not deferred_for(state,request,proposed,options,current):return
            anchor_end=max(anchor_end,state.word_end_frames)
        if not attempt.exhausted and not attempt.deferred_retry:
            if related:
                if abs(previous.word_end_frames-proposed['word_end_frames'])>round(.12*RATE):
                    # Retire the superseded zone monotonically without storing
                    # its key: a higher zone may have the same spelling.
                    caption.sentence_probe_end=max(caption.sentence_probe_end,previous.word_end_frames)
                if proposed['word_end_frames']<=caption.sentence_probe_end+round(.12*RATE):
                    caption.sentence_probe_deferred=None
                    return
            caption.sentence_probe_deferred=defer(attempt,request)
            return
        caption.sentence_probe_deferred=None
        caption.sentence_probe_key=proposed['key']
        caption.sentence_probe_end=max(caption.sentence_probe_end,anchor_end)

    async def asr_loop(self):
        while True:
            job = await self.asr_queue.get()
            if self.closed:
                return
            caption = job.caption
            if caption.locked or caption.commit is not None or job.cancel.is_set() or (not job.final and caption.ending):
                continue
            if not job.final and self.background_preview_waits(caption):continue
            if job.budget is None:
                job.budget = ASRBudget.start(job.created, 20 if job.final else 3)
            if job.budget.expired():
                self.expire_asr(job)
                continue
            # A delayed child can already contain the next language's speech.
            # Probe its real onset once; keep the complete source buffer and
            # every final intact. Later snapshots are never stuck at this cap.
            if (not job.final and self.auto_language and self.caption_turns and self.native_speakers is not None
                    and korean_english_capable(self.languages, getattr(self.backend, 'policy', {})) and caption.left_parent_id
                    and not caption.language_confirmed and not caption.child_onset_probed
                    and not self.inherited_korean_probe(caption,len(job.audio)//2)
                    and len(job.audio)>4*RATE*2):
                caption.child_onset_probed=True
                probe_end=caption.start+4*RATE
                prior=caption.last_alignment
                if (isinstance(prior,dict)and type(prior.get('end'))is int
                        and probe_end<prior['end']<=caption.start+12*RATE
                        and prior['end']<=job.end and prior.get('text')==caption.text):
                    from .live_clauses import tail_alignment
                    # A cropped child already has this genuine aligned tail.
                    # Do not step behind that observation and throw away its
                    # second clock. Long valid tails retain a separate 4s LID
                    # probe instead of rewinding their ASR audio to that probe.
                    if tail_alignment(prior.get('words'),caption.text,caption.start,caption.start,prior['end']):
                        if prior['end']>caption.start+round(5.6*RATE):
                            job.language_probe=job.audio[:4*RATE*2]
                        probe_end=min(job.end,prior['end']+round(.4*RATE))
                job.audio=job.audio[:(probe_end-caption.start)*2]
                job.end=probe_end
            qwen_preview=not job.final and getattr(self.backend,'policy',{}).get(caption.language) in PRIMARY_ASR
            if qwen_preview:
                # Mark actual dispatch, not just queuing: the latest-only
                # mailbox may replace a pending first probe. A pending result
                # must let the next window grow past an inconclusive onset.
                caption.qwen_onset_probed=True
                job.preview_probes_allowed=not caption.preview_requires_primary
            caption.naming_question=self.translation_terms.question_for_asr(caption.source,caption.start)
            job.request = ASRRequest.capture(job)
            if qwen_preview:
                # Spend optional eligibility at actual dispatch. Cancellation,
                # invalid proof and deadlines still owe this owner a primary.
                caption.preview_requires_primary=True
            self.active_asr = job
            started = time.monotonic()
            expire_asr=lambda:self.expire_asr(job)
            deadline_timer=job.budget_timer or self.loop.call_later(job.budget.remaining(),expire_asr)
            try:
                async def voice_analysis():
                    if (self.native_speakers is not None and not job.final) or not hasattr(self.backend, 'embed_speaker'):
                        return None
                    if self.native_speakers is not None and (
                        caption.vad_speech_observed or len(job.audio)>RATE*2*9
                        or len(job.audio)>int(1.6*RATE)*2 and (caption.speech_observed or caption.speaker_id is not None)
                    ):
                        # Native tracking already owns voice identity. The
                        # extra final probe is only needed for the conservative
                        # short, unconfirmed non-speech filter below.
                        return None
                    if not job.final and (caption.speaker_id is not None or len(job.audio) < RATE * 2 * 1.6):
                        return None
                    return await self.bounded_asr_voice(job, check_turns=job.final)
                job.align_words=bool(self.caption_turns and ((job.final and self.native_speakers is not None) or (not job.final and self.streaming.name=='realtime' and len(job.audio)>=RATE*2 and caption.language in ('ko','en'))))
                result, voice = await asyncio.gather(self.backend.recognize(job), voice_analysis())
                if job.budget.expired():
                    expire_asr()
                    continue
                from server.asr.asr_utils import weak_word_evidence
                weak_short=bool(job.final and self.native_speakers is not None and len(job.audio)<=int(1.6*RATE)*2 and weak_word_evidence(result))
                if weak_short and voice is None and hasattr(self.backend,'embed_speaker'):
                    voice=await self.bounded_asr_voice(job,check_turns=True)
                if job.budget.expired():expire_asr()
                if self.closed or caption.locked or caption.commit is not None or job.cancel.is_set() or result['type'] == 'cancelled':
                    continue
                if result.get('sentence_probe_key'):caption.sentence_probe_key=result['sentence_probe_key']
                if result.get('sentence_probe_end'):caption.sentence_probe_end=max(caption.sentence_probe_end,result['sentence_probe_end'])
                if result.get('repetition_suspected'):caption.repetition_suspected=True
                if result['type']=='language_pending':continue
                if not job.final and caption.ending:
                    continue
                if job.revision <= caption.applied:
                    continue
                if result['type']=='inherited_sentence_agreement':
                    from .caption_state import QwenHeadInvocation
                    from server.asr.qwen_timing_origin import strict_single_inherited
                    from server.intelligence.meeting_context import vocabulary
                    request=job.request;invocation=result.get('head_invocation');cut=None
                    model_instance=getattr(_primary_worker(self.backend,request.caption.language if request is not None else caption.language),'instance_id',None)
                    if (not job.final and request is not None and isinstance(invocation,QwenHeadInvocation)
                            and request.preview_probes_allowed is True
                            and model_instance and invocation.model_instance==model_instance
                            and self.inherited_korean_probe(caption,len(request.audio)//2)
                            and request.span.source==caption.source and request.span.start==caption.start
                            and request.span.end==request.span.start+len(request.audio)//2 and len(request.audio)%2==0
                            and job.end==request.span.end and bytes(job.audio)==request.audio
                            and self.sources[caption.source].caption is caption
                            and bytes(self.sources[caption.source].audio[:len(request.audio)])==request.audio
                            and set(request.language_candidates)=={'ko','en','ru','vi','km','bn'}
                            and request.caption.language=='ko' and not request.caption.language_confirmed
                            and request.caption.left_parent_id and request.caption.speech_observed
                            and not vocabulary(job.context,'ko') and not vocabulary(job.context,'en')
                            and invocation.span.source==request.span.source and invocation.span.start==request.span.start
                            and request.span.covers(invocation.span) and invocation.span.end>invocation.span.start
                            and invocation.pcm_sha256==hashlib.sha256(request.audio[:2*(invocation.span.end-invocation.span.start)]).hexdigest()
                            and request.sentence_alignment):
                        try:head_options=json.loads(invocation.options_json)
                        except (ValueError,TypeError):head_options=None
                        observed=json.loads(request.sentence_alignment)
                        cut=strict_single_inherited(request.sentence_origin,observed,result.get('head_check'),
                            request.span,request.audio,model_instance,head_options=head_options,
                            head_model_instance=invocation.model_instance,head_inference_id=invocation.inference_id)
                        if cut is not None and result['head_check'].get('audio_prefix_frames')!=invocation.span.end-invocation.span.start:
                            cut=None
                    if cut is None:raise ValueError('InvalidInheritedSentenceAgreement')
                    applied=caption.applied;caption.applied=job.revision
                    if not self.split_live_clause(job,result,caption.text,_verified_cut=cut,_verified_language_prefix=True):
                        caption.applied=applied
                    continue
                if result['type']=='inherited_sentence_probe':
                    from server.asr.qwen_sentences import confirmed_inherited_korean
                    from server.intelligence.meeting_context import vocabulary
                    request=job.request;checks=result.get('head_checks');cut=None
                    if (not job.final and request is not None and self.inherited_korean_probe(caption,len(request.audio)//2)
                            and request.span.source==caption.source and request.span.start==caption.start
                            and request.span.end==request.span.start+len(request.audio)//2 and len(request.audio)%2==0
                            and job.end==request.span.end and bytes(job.audio)==request.audio
                            and set(request.language_candidates)=={'ko','en','ru','vi','km','bn'}
                            and request.caption.language=='ko' and not request.caption.language_confirmed
                            and request.caption.left_parent_id and request.caption.speech_observed
                            and not vocabulary(job.context,'ko') and not vocabulary(job.context,'en')
                            and request.sentence_alignment and isinstance(checks,list) and len(checks)==2):
                        observed=json.loads(request.sentence_alignment)
                        cut=confirmed_inherited_korean(*checks,observed,request.caption.text,len(request.audio)//2,request.span.start)
                    if cut is None:raise ValueError('InvalidInheritedKoreanProbe')
                    applied=caption.applied;caption.applied=job.revision
                    if not self.split_live_clause(job,result,caption.text,_verified_cut=cut,_verified_language_prefix=True):
                        caption.applied=applied
                    continue
                if result['type']=='qwen_script_transition':
                    from server.asr.qwen_script_transition import confirmed
                    from server.intelligence.meeting_context import vocabulary
                    proof=None
                    if (not job.final and self.auto_language and set(self.languages)=={'ko','en','ru','vi','km','bn'}
                            and getattr(self.backend,'policy',{}).get('en') in PRIMARY_ASR
                            and getattr(self.backend,'policy',{}).get('ko') in PRIMARY_ASR
                            and job.request is not None and job.request.caption.language=='en'
                            and set(job.request.language_candidates)=={'ko','en','ru','vi','km','bn'}
                            and job.request.span.source==caption.source and job.request.span.start==caption.start
                            and not vocabulary(job.context,'en') and not vocabulary(job.context,'ko')
                            and getattr(job.request.caption,'language_confirmed',False) and caption.language=='en'
                            and isinstance(result.get('head_checks'),list) and len(result['head_checks'])==2
                            and job.request.sentence_alignment):
                        proof=confirmed(*result['head_checks'],result.get('tail_check'),result.get('ctc_trace'),
                            result.get('ctc_probe_start'),json.loads(job.request.sentence_alignment),job.request.span)
                    if proof is None:raise ValueError('InvalidQwenScriptTransition')
                    anchor,evidence=proof
                    caption.language_anchors=tuple(dict.fromkeys((*caption.language_anchors,anchor)))[-8:]
                    caption.language_evidence=tuple(dict.fromkeys((*caption.language_evidence,evidence)))[-16:]
                    self.split_language_evidence(job,(evidence,))
                    continue
                if result['type'] in ('sentence_probe','sentence_probe_pair'):
                    from server.asr.qwen_sentences import probe_candidate,verified_probe,confirmed_probe_pair
                    observed=json.loads(job.request.sentence_alignment) if job.request.sentence_alignment else None
                    proposed=probe_candidate(observed,caption.language,len(job.audio)//2,
                                             getattr(job.request.caption,'sentence_probe_key',''),attempted_end=getattr(job.request.caption,'sentence_probe_end',0))
                    aligned=result.get('sentence_alignment')
                    valid=(not job.final and proposed is not None and result.get('language')==caption.language
                           and result.get('sentence_probe_key')==proposed['key'] and isinstance(aligned,dict))
                    if result['type']=='sentence_probe_pair':
                        cut=confirmed_probe_pair(aligned,result.get('sentence_confirmation'),observed,caption.language,
                            caption.start,job.end,getattr(job.request.caption,'sentence_probe_key',''),attempted_end=getattr(job.request.caption,'sentence_probe_end',0)) if valid else None
                    else:
                        valid=valid and aligned.get('audio_frames')==proposed['frames']
                        cut=verified_probe(aligned,observed,caption.language,caption.start,job.end) if valid else None
                    if cut is not None:
                        applied=caption.applied;caption.applied=job.revision
                        if not self.split_live_clause(job,result,caption.text,_verified_cut=cut):caption.applied=applied
                    continue
                evidence=tuple(item for item in result.get('language_evidence',()) if isinstance(item,LanguageEvidence))
                if result['type']=='language_transition':
                    anchor=result.get('transition_anchor');observation=result.get('observation')
                    if (not isinstance(anchor,LanguageAnchor) or anchor.language!=caption.language
                            or not job.request.span.covers(anchor.span) or anchor.span.start!=caption.start
                            or (observation is None and anchor not in caption.language_anchors)
                            or (observation is not None and (not isinstance(observation,ASRObservation)
                                or not job.request.span.covers(observation.span) or observation.language!=anchor.language
                                or observation.revision!=job.revision or observation.span.start!=anchor.span.start))):
                        raise ValueError('InvalidLanguageTransition')
                    caption.language_evidence=tuple(dict.fromkeys((*caption.language_evidence,*evidence)))[-16:]
                    caption.language_anchors=tuple(dict.fromkeys((*caption.language_anchors,anchor)))[-8:]
                    if observation is not None:caption.observation=observation
                    if self.split_language_evidence(job,evidence):continue
                    if job.final:raise ValueError('UnresolvedLanguageTransition')
                    continue
                caption.language_evidence=tuple(dict.fromkeys((*caption.language_evidence,*evidence)))[-16:]
                observation=ASRObservation(job.request.span,job.revision,result.get('language',caption.language),
                    result.get('text',''),freeze(result.get('word_timings',[])),evidence)
                anchor=language_anchor(caption.observation,observation,caption.language_evidence)
                if anchor is not None:
                    caption.language_anchors=tuple(dict.fromkeys((*caption.language_anchors,anchor)))[-8:]
                caption.observation=observation
                if self.split_language_evidence(job,evidence):continue
                if result.get('repetition_rejected'):
                    caption.text=caption.translation=''
                    raise ValueError('RepetitiveDecode')
                if result.get('quiet_boost_used') is True:caption.quiet_boost=True
                from server.asr.asr_utils import low_confidence
                from .caption_turns import _reading_units
                collapsed=(low_confidence(result.get('avg_logprob')) and _reading_units(caption.text)>=8
                           and _reading_units(result.get('text',''))<.45*_reading_units(caption.text))
                if job.final and result.get('context_empty') and _reading_units(caption.text)>=8:raise ValueError('ContextASRUncertain')
                if collapsed:
                    if job.final:raise ValueError('LowConfidenceASR')
                    continue
                # A transient empty draft is not evidence that earlier speech disappeared.
                # Keep the source and its alignment eligibility until a final decode decides.
                if not job.final and not result.get('text','').strip():
                    continue
                if (not job.final and self.auto_language and korean_english_capable(self.languages, getattr(self.backend, 'policy', {}))
                        and caption.language=='ko' and caption.speech_observed and caption.last_alignment):
                    from .live_clauses import collapsed_body_cut
                    cut=collapsed_body_cut(result['text'],result.get('word_timings',[]),caption.start,job.end,caption.last_alignment)
                    if cut is not None:
                        applied=caption.applied;caption.applied=job.revision
                        if self.split_live_clause(job,{**result,'text':caption.text,'word_timings':caption.last_alignment['words']},caption.text,_verified_cut=cut):continue
                        caption.applied=applied
                if self.native_speakers is not None and job.final:
                    # The caption deadline includes this barrier. Once expired,
                    # its speaker result can no longer be committed and must
                    # not hold up the next ASR job. Cancelling the waiter does
                    # not cancel the speaker service's queued audio processing.
                    try:
                        await asyncio.wait_for(self.native_speakers.barrier(), timeout=job.budget.remaining())
                    except asyncio.TimeoutError:
                        expire_asr()
                        continue
                if job.budget.expired():expire_asr()
                if self.closed or caption.locked or job.cancel.is_set():continue
                language_reset=False
                if 'korean_loanword'in result:caption.qwen_korean_loanword=bool(result['korean_loanword'])
                if result.get('language_rechecked'):
                    caption.language_recheck_end=result.get('language_recheck_frames',len(job.audio)//2)
                    caption.language_recheck_reliable=bool(result.get('language_recheck_reliable',True))
                if self.auto_language:
                    language=result.get('language',caption.language)
                    if language not in self.languages:raise ValueError('ASR language outside selection')
                    if language!=caption.language:
                        language_reset=True
                        caption.last_sentence_alignment=None
                        caption.last_sentence_origin=None
                        caption.last_sentence_origin_owner=''
                        caption.sentence_probe_key='';caption.sentence_probe_end=0
                        caption.sentence_probe_deferred=None
                        self.translation_queue.discard(caption)
                        if caption.desired:caption.desired.cancel.set()
                        caption.desired=None;caption.translation='';caption.parts=[]
                        caption.stable_text='';caption.previous='';caption.last_alignment=None;caption.first_translation_prepared=False
                    caption.language=language
                    caption.target=destination(language,self.languages,self.translation_language,self.fallback_language)
                    caption.language_confirmed=True
                if getattr(self.backend,'policy',{}).get(caption.language)=='omni':
                    caption.qwen_korean_loanword=False
                if self.native_speakers is None and voice is not None and (job.final or job.end >= caption.speaker_observed_end):
                    caption.speaker_observed_end = job.end
                    if voice.get('status') in ('ok','mixed'):
                        caption.speech_observed = True
                    if voice.get('status') == 'ok' and caption.voice_reference is None:
                        caption.voice_reference = voice['embedding']
                    # A tentative voice boundary is not independent evidence of a new
                    # person. If the first fragment was still ambiguous, let its
                    # final analysis match existing people, but do not create a
                    # fresh profile from that fragment alone. Clear live probes
                    # and ordinary complete utterances still register newcomers.
                    allow_new = not (job.final and job.reason == 'speaker_change'
                                     and caption.speaker_id is None
                                     and caption.speaker_status == 'uncertain')
                    identity = self.speakers.identify(voice, update=job.final, allow_new=allow_new, merges=self.annotations['merges'])
                    # A short final can retain a prior confident match. A detected
                    # mixed turn must explicitly withdraw the single-voice label.
                    if identity['speaker_id'] is not None or caption.speaker_id is None or identity['speaker_status'] not in ('insufficient', 'uncertain'):
                        caption.speaker_id = identity['speaker_id']
                        caption.speaker_status = identity['speaker_status']
                if job.budget.expired():
                    expire_asr();continue
                caption.applied = job.revision
                caption.script_probe_frames = result.get('script_probe_frames',caption.script_probe_frames)
                caption.recognized_end = job.end
                previous = caption.text
                # These three quality windows cover the entire input only up to
                # nine seconds. Never suppress unexamined long audio, a short
                # untested reply, or a turn with earlier positive speech evidence.
                filtered_noise = (job.final and voice is not None and
                    voice.get('status') == 'insufficient' and voice.get('speech_s',-1) == 0 and
                    voice.get('full_input_checked') is True and
                    len(job.audio) <= RATE*2*9 and (
                        not caption.speech_observed and caption.speaker_id is None or
                        self.native_speakers is not None and len(job.audio)<=int(1.6*RATE)*2 and (not caption.vad_speech_observed or weak_short)))
                caption.text = '' if filtered_noise else result['text'].strip()
                if (qwen_preview and result.get('primary_preview_complete') is True
                        and result.get('type')=='result' and result.get('reliable') is True
                        and getattr(self.backend,'policy',{}).get(caption.language) in PRIMARY_ASR
                        and job.request.span.source==caption.source and job.request.span.start==caption.start
                        and job.end==job.request.span.end and bytes(job.audio)==job.request.audio
                        and len(job.request.audio)%2==0
                        and len(job.request.audio)==2*(job.request.span.end-job.request.span.start)
                        and not any(result.get(key)for key in ('korean_loanword','korean_refined',
                            'decode_cap_reached','truncated','repetition_rejected','repetition_suspected'))):
                    caption.preview_requires_primary=False
                if job.final:
                    if self.native_speakers is not None and caption.text and not self.native_speakers.failed and not job.budget.expired():
                        try:
                            await asyncio.wait_for(self.native_speakers.fallback(caption, job.audio), timeout=min(1.5, max(0.05, job.budget.remaining())))
                        except Exception:
                            pass
                    if job.align_words and result.get('word_timings') and not self.native_speakers.failed and caption.text:
                        native=self.native_speakers
                        try:caption.parts=build_parts(caption.text,result['word_timings'],caption.start,job.end,[*native.regions[caption.source],*([native.live[caption.source]] if native.live.get(caption.source) else [])],gaps=list(native.gaps[caption.source]),overlaps=list(native.overlaps[caption.source]),language=caption.language)
                        except (ValueError,AssertionError):caption.parts=[]
                        if self.whole_caption_translation:
                            for part in caption.parts:part['translation_scope']='caption'
                    if job.budget.expired():
                        expire_asr();continue
                    caption.commit = SourceCommit(job.request.span, job.revision, caption.language, caption.target, caption.text)
                    caption.source_final = True
                    if caption.text:self.sources[caption.source].last_language=caption.language
                    self.confirm_left_context(caption,result.get('word_timings',[]))
                    self.awaiting_final_asr.discard(caption.identity)
                    self.event('source.final', caption, text=caption.text, end_reason=job.reason, end_sample=job.end,
                               **({'non_speech_filtered':True} if filtered_noise else {}))
                    if caption.text:
                        self.schedule_translation(caption, caption.text, True)
                    else:
                        caption.translation = ''
                        self.finish(caption, 'no_speech' if filtered_noise or result.get('context_only') else 'empty_asr')
                else:
                    caption.stable_text=stable_prefix(previous,caption.text,caption.language)
                    if self.endpoint_completed_source(job,result):continue
                    if self.split_live_clause(job,result,previous):continue
                    if result.get('word_timings'):
                        caption.last_alignment={'text':caption.text,'words':result['word_timings'],'end':job.end}
                    # The audio clock/revision still advances, but an unchanged
                    # hypothesis must not reset the reader's pending state or
                    # scroll anchor. A second matching observation still counts
                    # toward stable-prefix translation below.
                    if caption.text != previous:
                        self.event('source.partial', caption, text=caption.text, end_sample=job.end,**({'translation_reset':True}if language_reset else{}))
                    stable = stable_translation_prefix(caption.previous, previous, caption.text, caption.language)
                    caption.previous = previous
                    confirmed = self.confirm_first_translation(caption, stable)
                    if len(regex.findall(r'\X', stable)) >= (3 if caption.language == 'km' else 4) and ((not confirmed and time.monotonic() - caption.last_translation_at >= self.streaming.translation_interval_s) or self.completed_translation_ready(caption,stable)):
                        self.schedule_translation(caption, stable, False)
                    if not previous or language_reset:
                        self.prepare_first_translation(caption)
            except Exception as error:
                if self.closed or caption.locked or job.cancel.is_set() or job.revision<caption.applied:
                    continue
                if not job.final and caption.ending:continue
                self.event('model.error', caption, stage='asr', error=type(error).__name__)
                if job.final:
                    # A failed final must not freeze an earlier partial translation
                    # beneath the longer, still-unverified source hypothesis.
                    caption.translation='';caption.parts=[]
                    self.finish(caption, 'asr_error')
            finally:
                try:self.retain_sentence_probe_attempt(job)
                except Exception:
                    # Invalid private bookkeeping cannot terminate the ASR
                    # actor or invalidate a separately verified source.
                    pass
                deadline_timer.cancel()
                job.completed = True
                model = getattr(self.backend, 'policy', {}).get(caption.language, caption.language)
                elapsed = time.monotonic() - started
                # Final rechecks include lookahead/alignment work. Their cost
                # must not slow every subsequent live preview; the mailbox
                # already bounds pending work and gives final jobs priority.
                if not job.final:
                    self.asr_seconds[model] = .7 * self.asr_seconds.get(model, elapsed) + .3 * elapsed
                self.active_asr = None
                self.translation_queue.changed.set()
