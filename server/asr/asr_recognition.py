"""Live Qwen3-ASR routing with an independent lightweight CTC for Khmer/Bengali."""
import asyncio
import base64
import json
import hashlib
import uuid
import time

from server.pipeline.caption_state import AudioSpan, LanguageEvidence, RecognitionState, QwenHeadInvocation, QwenCallIdentity
from .language_evidence import script_language
from server.intelligence.meeting_context import vocabulary


def _product_nomination(text):
    """A preview can select the first decoder, never supply its source words."""
    from .korean_vocabulary import PRODUCTS,shaving_cue,name_occurrences
    from .korean_name_edge import nomination
    return bool(nomination(text) or shaving_cue(text) and any(name_occurrences(text,name)
        or name_occurrences(text,name.split()[0]) for name,_ in PRODUCTS))


async def recognize(pool, job):
    request = getattr(job, 'request', None)
    caption = request.caption if request is not None else RecognitionState.capture(job.caption)
    audio = request.audio if request is not None else bytes(job.audio)
    selected = request.language_candidates if request is not None else getattr(job, 'language_candidates', ())
    selected = tuple(selected) or (caption.language,)
    owner = request.span if request is not None else AudioSpan(caption.source, caption.start, caption.start + len(audio)//2)
    language = selected[0] if len(selected) == 1 else caption.language
    preview_probes_allowed = job.final or getattr(request if request is not None else job,'preview_probes_allowed',True)is True
    from .korean_loans import ambiguous,korean_content
    router = getattr(pool, 'router', None)
    direct_engine = pool.policy.get(language)
    direct_spec = router.engine(direct_engine) if (router is not None and direct_engine) else None

    # Pluggable non-builtin ASR engines (openai_http, custom command, custom Python worker)
    # route cleanly without coupling to Cohere/Qwen/Omni heuristics.
    if direct_spec is not None and direct_spec.kind != 'builtin':
        encoded = base64.b64encode(audio).decode('ascii')
        forced = len(selected) == 1 or bool(getattr(caption, 'language_confirmed', False))
        lang_code = direct_spec.lang_codes.get(language)
        payload = {
            'pcm16': encoded,
            'language': lang_code or language,
            'partial': not job.final,
            'auto_language': not forced and direct_spec.auto_lid,
        }
        worker = pool.workers[direct_engine]
        result = await asyncio.to_thread(worker.call, payload, job.cancel)
        if result.get('type') != 'result':
            return result
        detected_lang = result.get('language') or language
        if detected_lang not in selected:
            detected_lang = language
        return {**result, 'language': detected_lang}

    cohere_candidates=[code for code in selected if pool.policy[code]=='cohere_asr']
    qwen_candidates=[code for code in selected if pool.policy[code]=='qwen_asr']
    if cohere_candidates and not (pool.policy.get(language)=='qwen_asr' and (len(selected)==1 or getattr(caption,'language_confirmed',False))):
        primary_worker='cohere_asr'
        candidates=cohere_candidates
    elif qwen_candidates:
        primary_worker='qwen_asr'
        candidates=qwen_candidates
    else:
        primary_worker=direct_engine or 'qwen_asr'
        candidates=[code for code in selected if pool.policy.get(code)==primary_worker]
    korean_ready=bool(getattr(pool.workers['qwen_asr'],'ready',{}).get('korean_refinement'))if primary_worker=='qwen_asr' and 'qwen_asr'in pool.workers else False
    loan_active=bool(preview_probes_allowed and korean_ready and pool.policy.get(language)=='qwen_asr'
                     and getattr(caption,'qwen_korean_loanword',False) and 'ko'in selected)
    if job.final and loan_active and _product_nomination(caption.text):
        # A sticky loanword route must not bypass the independent BASE source
        # and ordinary specialist acceptance checks for a nominated name.
        loan_active=False
    loan_checked=loan_active
    if loan_active:language='ko'
    evidence = []
    full_ctc_language = None
    encoded = base64.b64encode(audio).decode('ascii')
    timing_calls=[]
    confirmed_started=False

    def call_identity(result):
        return next((identity for observed,identity in timing_calls if observed is result),None)

    async def call(name, *, sentence_probe=None, deferred_retry=False, **options):
        if job.cancel.is_set():return {'type':'cancelled'}
        worker=pool.workers[name]
        identity=QwenCallIdentity(getattr(worker,'instance_id',''),uuid.uuid4().hex)if name in ('qwen_asr','cohere_asr')else None
        payload={'pcm16':encoded, 'language':language, 'partial':not job.final, **options}
        def invoke():
            nonlocal confirmed_started
            if job.cancel.is_set():return {'type':'cancelled'}
            if sentence_probe is not None:
                confirmed_started=True
                probe_extra.update(sentence_probe_key=sentence_probe['key'],sentence_probe_end=sentence_probe['word_end_frames'])
            if sentence_probe is not None and identity is not None and request is not None:
                from .qwen_probe_attempt import capture
                pcm=base64.b64decode(payload['pcm16'])
                invocation=QwenHeadInvocation(AudioSpan(owner.source,owner.start,owner.start+len(pcm)//2),
                    hashlib.sha256(pcm).hexdigest(),identity.model_instance,identity.inference_id,
                    json.dumps({k:v for k,v in payload.items()if k!='pcm16'},sort_keys=True))
                attempt=capture(request,sentence_probe,invocation,deferred_retry=deferred_retry)
                if attempt is not None:job.sentence_probe_attempt=attempt
            return worker.call(payload,job.cancel)
        result = await asyncio.to_thread(invoke)
        # Scheduling permission is server-owned, never worker-supplied proof.
        cleaned={key:value for key,value in result.items()if key not in (
            'primary_preview_complete','sentence_origin','head_invocation',
            'sentence_probe_attempt','sentence_probe_key','sentence_probe_end','name_edge_refined')}
        if identity is not None:timing_calls.append((cleaned,identity))
        return cleaned

    # A confirmed specialist owner (e.g. Omni) needs just one decode with explicit
    # language conditioning from the router's engine config when available.
    if pool.policy[language] == 'omni' and (len(selected) == 1 or getattr(caption, 'language_confirmed', False)):
        omni_lang = router.language_code_for('omni', language) if router is not None else {'bn': 'ben_Beng', 'km': 'khm_Khmr'}.get(language)
        result = await call('omni', **({'omni_lang': omni_lang} if omni_lang else {}))
        return {**result, 'language':language}

    # A caption can contain the next language immediately after a live split.
    # The prior owner and a CTC script are not instructions to translate that
    # speech into one primary language. Let the primary ASR identify every
    # multilingual snapshot itself; only an explicitly single-language session is forced.
    forced = len(selected) == 1
    probe_extra = {}
    # A freshly split child already has an owned, rebased draft. It can
    # nominate two unhinted auto-LID checks before a longer mixed window
    # erases its quiet onset. Only those checks can establish a prefix cut;
    # neither the inherited words nor the child's whole language are adopted.
    if (preview_probes_allowed and not job.final and request is not None and request.sentence_alignment
            and language=='ko' and language in candidates and not getattr(caption,'language_confirmed',False)
            and getattr(caption,'left_parent_id',None) and getattr(caption,'speech_observed',False)
            and set(selected)=={'ko','en','ru','vi','km','bn'}
            and not vocabulary(getattr(job,'context',None),'ko')
            and not vocabulary(getattr(job,'context',None),'en')):
        from .qwen_sentences import inherited_korean_probe,confirmed_inherited_korean
        observed=json.loads(request.sentence_alignment)
        proposed=inherited_korean_probe(observed,caption.text,len(audio)//2)
        if proposed and (getattr(job,'budget',None) is None or job.budget.remaining()>1.2):
            checks=[]
            for offset in (.12,.36):
                if getattr(job,'budget',None) is not None and job.budget.remaining()<.3:break
                frames=proposed['word_end_frames']+round(offset*16000)
                head_audio=audio[:frames*2]
                head_options={'language':'ko','languages':candidates,'auto_language':True,'align_sentences':True,
                              'quiet_boost':bool(getattr(caption,'quiet_boost',False)),'repetition_penalty':1.1}
                head_hash=hashlib.sha256(head_audio).hexdigest();head_options_json=json.dumps(head_options,sort_keys=True)
                try:
                    checked=await call(primary_worker,pcm16=base64.b64encode(head_audio).decode('ascii'),**head_options)
                except (RuntimeError,ValueError):break
                if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                aligned=checked.get('sentence_alignment')
                if (checked.get('type')=='result' and checked.get('reliable') is True
                        and checked.get('language')=='ko' and checked.get('audio_prefix_frames')==frames
                        and isinstance(aligned,dict) and aligned.get('audio_frames')==frames
                        and aligned.get('text')==checked.get('text')
                        and not any(checked.get(k)for k in ('decode_cap_reached','truncated','repetition_rejected','repetition_suspected'))):
                    checks.append(checked)
                    if len(checks)==1:
                        from .qwen_timing_origin import strict_single_inherited
                        identity=call_identity(checked)
                        invocation=QwenHeadInvocation(AudioSpan(owner.source,owner.start,owner.start+frames),
                            head_hash,identity.model_instance,identity.inference_id,head_options_json)
                        if strict_single_inherited(request.sentence_origin,observed,checked,owner,audio,
                                getattr(pool.workers[primary_worker],'instance_id',''),head_options=head_options,
                                head_model_instance=invocation.model_instance,head_inference_id=invocation.inference_id):
                            return {'type':'inherited_sentence_agreement','language':'ko',
                                    'head_check':checked,'head_invocation':invocation}
                        from .qwen_inherited_admission import can_confirm_as_first
                        if not can_confirm_as_first(checked,frames):
                            # The shorter head can no longer participate in a
                            # valid fresh pair. Preserve time for mandatory
                            # full-owned CTC/BASE instead of a useless call.
                            break
                else:break
            if len(checks)==2 and confirmed_inherited_korean(*checks,observed,caption.text,len(audio)//2,owner.start):
                return {'type':'inherited_sentence_probe','language':'ko','head_checks':checks}
    if (preview_probes_allowed and not job.final and language in candidates and getattr(caption,'language_confirmed',False)
            and getattr(caption,'speech_observed',False) and request is not None and request.sentence_alignment
            and not(language=='en' and korean_ready and ambiguous(getattr(caption,'text',''),caption))):
        from .qwen_sentences import probe_candidate,verified_probe,confirmed_probe_pair,allows_probe_confirmation,allows_short_korean_probe
        from .qwen_probe_attempt import has_probe_budget
        observed=json.loads(request.sentence_alignment)
        proposed=probe_candidate(observed,language,len(audio)//2,getattr(caption,'sentence_probe_key',''),attempted_end=getattr(caption,'sentence_probe_end',0))
        if proposed is not None and (getattr(job,'budget',None) is None or job.budget.remaining()>1):
            options={'auto_language':not forced,'languages':candidates,'align_sentences':True}
            if loan_active or language=='ko' and korean_ready and korean_content(getattr(caption,'text','')):
                options.update(auto_language=False,korean_refine=True)
            if getattr(caption,'quiet_boost',False):options['quiet_boost']=True
            hints=vocabulary(getattr(job,'context',None),language)
            if not hints and language=='ko':hints=list(getattr(caption,'recognition_terms',()))
            if hints:options['vocabulary']=hints
            from .qwen_probe_attempt import deferred_for,exhausted
            search_incomplete=False
            continuation=deferred_for(getattr(caption,'sentence_probe_deferred',None),request,proposed,
                options,getattr(pool.workers[primary_worker],'instance_id',None))
            if continuation:
                observations=[]
                # One retry, using only fresh original wide windows. Start at
                # the previously last opportunity; all original pairs remain
                # eligible, with no old/cancelled result reused as proof.
                # This extra rescue is deliberately late-only. Early growing
                # snapshots retain the permit and ordinary primary route.
                if (len(audio)//2-proposed['word_end_frames']>=4*16000
                        and proposed['frames']+round(.64*16000)<=len(audio)//2):
                    for offset in (.64,0,.32):
                        if not has_probe_budget(job):
                            search_incomplete=True
                            break
                        frames=proposed['frames']+round(offset*16000)
                        extra=await call(primary_worker,sentence_probe=proposed,deferred_retry=True,
                            pcm16=base64.b64encode(audio[:frames*2]).decode('ascii'),**options)
                        if extra['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                        aligned=extra.get('sentence_alignment')
                        if not (extra.get('reliable') and extra.get('language')==language
                                and isinstance(aligned,dict) and aligned.get('audio_frames')==frames
                                and aligned.get('text')==extra.get('text')):continue
                        for prior in observations:
                            if confirmed_probe_pair(prior,aligned,observed,language,owner.start,owner.end,
                                    getattr(caption,'sentence_probe_key',''),attempted_end=getattr(caption,'sentence_probe_end',0)):
                                return {'type':'sentence_probe_pair','sentence_alignment':prior,
                                    'sentence_confirmation':aligned,'language':language,**probe_extra}
                        observations.append(aligned)
                else:search_incomplete=True
            else:
                # A short Korean clause can be followed immediately by a louder
                # different language. Long lookahead can erase its real predicate.
                # Verify two narrower original PCM windows before the wider probe;
                # the actor independently checks these exact frame counts/clocks.
                short_korean=language=='ko' and allows_short_korean_probe(observed,proposed)
                if (language=='ko' and (1.2*16000<=proposed['word_end_frames']<=3*16000 or short_korean)
                        and len(audio)>=2.4*32000):
                    tight=[]
                    for offset in (.12,.36):
                        frames=proposed['word_end_frames']+round(offset*16000)
                        if frames>len(audio)//2 or not has_probe_budget(job):
                            search_incomplete=True
                            break
                        extra=await call(primary_worker,sentence_probe=proposed,pcm16=base64.b64encode(audio[:frames*2]).decode('ascii'),**options)
                        if extra['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                        aligned=extra.get('sentence_alignment')
                        if (extra.get('reliable') and extra.get('language')==language and isinstance(aligned,dict)
                                and aligned.get('audio_frames')==frames and aligned.get('text')==extra.get('text')):
                            tight.append(aligned)
                    if len(tight)==2 and confirmed_probe_pair(*tight,observed,language,owner.start,owner.end,
                            getattr(caption,'sentence_probe_key',''),attempted_end=getattr(caption,'sentence_probe_end',0)):
                        return {'type':'sentence_probe_pair','sentence_alignment':tight[0],
                                'sentence_confirmation':tight[1],'language':language,**probe_extra}
                checked={}
                if has_probe_budget(job):
                    checked=await call(primary_worker,sentence_probe=proposed,pcm16=base64.b64encode(audio[:proposed['frames']*2]).decode('ascii'),**options)
                else:search_incomplete=True
                if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                aligned=checked.get('sentence_alignment')
                if (checked.get('reliable') and checked.get('language')==language and isinstance(aligned,dict)
                        and aligned.get('audio_frames')==proposed['frames']
                        and aligned.get('text')==checked.get('text')
                        and verified_probe(aligned,observed,language,owner.start,owner.end)):
                    return {'type':'sentence_probe','sentence_alignment':aligned,'language':language,**probe_extra}
                # Long Korean speech or a greeting can change a word in every
                # full-window decode. Verify bounded original PCM independently;
                # do not make its old wording a requirement or an ASR prompt.
                if allows_probe_confirmation(observed,language) and len(audio)>=(2.4 if language=='ko'else 6)*32000 and (proposed['word_end_frames']>=(1.2 if language=='ko'else 3)*16000 or short_korean):
                    observations=[]
                    if (checked.get('reliable') and checked.get('language')==language and isinstance(aligned,dict)
                            and aligned.get('audio_frames')==proposed['frames'] and aligned.get('text')==checked.get('text')):
                        observations.append(aligned)
                    for offset in (.32,.64):
                        frames=proposed['frames']+round(offset*16000)
                        if frames>len(audio)//2 or not has_probe_budget(job):
                            search_incomplete=True
                            break
                        extra=await call(primary_worker,sentence_probe=proposed,pcm16=base64.b64encode(audio[:frames*2]).decode('ascii'),**options)
                        if extra['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                        confirmation=extra.get('sentence_alignment')
                        if not (extra.get('reliable') and extra.get('language')==language and isinstance(confirmation,dict)
                                and confirmation.get('audio_frames')==frames and confirmation.get('text')==extra.get('text')):continue
                        for prior in observations:
                            if confirmed_probe_pair(prior,confirmation,observed,language,owner.start,owner.end,getattr(caption,'sentence_probe_key',''),attempted_end=getattr(caption,'sentence_probe_end',0)):
                                return {'type':'sentence_probe_pair','sentence_alignment':prior,'sentence_confirmation':confirmation,
                                        'language':language,**probe_extra}
                        observations.append(confirmation)
            if confirmed_started:
                if continuation or not search_incomplete:exhausted(job)
                else:probe_extra.clear()
    probe_frames = getattr(caption, 'script_probe_frames', 0)
    script_due = (not getattr(caption, 'language_confirmed', False) or job.final
                  or len(audio)//2 >= max(2*16000, probe_frames+2*16000))
    if len(selected)>1 and any(pool.policy[code]=='omni'for code in selected) and script_due:
        # This worker owns only Khmer/Bengali. A Korean/Russian CTC string in a
        # mixed span must not override Qwen's primary-language recognition.
        # An established primary-language preview needs only the newly arrived
        # PCM (at least two seconds), rather than re-decoding its whole prefix.
        # Finals and unconfirmed owners still check the entire original span.
        probe_start = (min(probe_frames,max(0,len(audio)//2-2*16000))
                       if not job.final and getattr(caption,'language_confirmed',False) else 0)
        trace_script=bool(preview_probes_allowed and not job.final and language=='en' and getattr(caption,'language_confirmed',False)
            and set(selected)=={'ko','en','ru','vi','km','bn'}
            and not vocabulary(getattr(job,'context',None),'en') and not vocabulary(getattr(job,'context',None),'ko'))
        result = await call('omni',pcm16=base64.b64encode(audio[probe_start*2:]).decode('ascii'),
                            script_probe=True,**({'trace_script':True}if trace_script else{}))
        script_trace=result.get('ctc_trace')
        probe_frames = len(audio)//2
        if result['type'] == 'cancelled' or job.cancel.is_set():return {'type':'cancelled'}
        script = script_language(result.get('text', ''), selected)
        if probe_start==0:full_ctc_language=script
        if script and pool.policy[script] == 'omni':
            omni_lang = {'bn': 'ben_Beng', 'km': 'khm_Khmr'}.get(script)
            if job.final and (probe_start or result.get('omni_stage') == 'ctc'):
                # Refine final bn/km caption on full owned PCM with LLM 1B language conditioning.
                result = await call('omni', **({'omni_lang': omni_lang} if omni_lang else {}))
                if result['type'] == 'cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                refined_script = script_language(result.get('text',''),selected)
                if refined_script and pool.policy[refined_script] == 'omni':
                    script = refined_script
            elif probe_start:
                # A suffix is not the language/transcript of the whole caption.
                # Confirm the full owned PCM before handing it to the CTC route.
                result = await call('omni', script_probe=True)
                if result['type'] == 'cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                script = script_language(result.get('text',''),selected)
        if script and pool.policy[script] == 'omni':
            language = script
            evidence.append(LanguageEvidence(owner, language, True, 'omni_script'))
            return {**result, 'language':language, 'language_evidence':tuple(evidence),'script_probe_frames':probe_frames}
        if script == 'ru' and primary_worker == 'cohere_asr' and pool.policy.get('ru') == 'qwen_asr' and 'qwen_asr' in pool.workers:
            primary_worker = 'qwen_asr'
            candidates = qwen_candidates
            language = 'ru'
            evidence.append(LanguageEvidence(owner, 'ru', True, 'omni_cyrillic_route'))

        if trace_script and script_trace is not None and request is not None and request.sentence_alignment:
            from .asr_script_probe import probe
            async def primary_call(name, **kw):
                return await call(primary_worker if name=='qwen_asr' else name, **kw)
            checked=await probe(primary_call,audio,owner,script_trace,probe_start,json.loads(request.sentence_alignment),candidates,
                cancel=job.cancel,budget=getattr(job,'budget',None),quiet=getattr(caption,'quiet_boost',False))
            if checked is not None:return checked

    if not candidates:
        # Multiple CTC-only languages share one script-sensitive decode.
        if not job.final:return {'type':'language_pending',**probe_extra}
        return {**result, 'language':language, 'language_evidence':tuple(evidence)}
    if language not in candidates:language = candidates[0]
    hints = vocabulary(getattr(job, 'context', None), language)
    options = {'auto_language':not forced, 'languages':candidates}
    if loan_active:options.update(auto_language=False,korean_refine=True)
    # Closed English replies may finish before 1.6s. The worker aligns only
    # eligible completed candidates, so growing fragments add no aligner work.
    if not job.final and len(audio) >= (.8 if language=='en' else 1.6)*32000:options['align_sentences'] = True
    if job.final and primary_worker == 'cohere_asr':options['align_sentences'] = True
    if hints:options['vocabulary'] = hints
    if getattr(caption, 'quiet_boost', False):options['quiet_boost'] = True
    result = await call(primary_worker, **options)
    primary_result=result if not options.get('korean_refine')else None
    if result['type'] == 'cancelled' or job.cancel.is_set():return {'type':'cancelled'}
    if loan_active and not korean_content(result.get('text','')):
        loan_active=False
        options={**{k:v for k,v in options.items()if k!='korean_refine'},'auto_language':not forced}
        result=await call(primary_worker,**options)
        primary_result=result
        if result['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
    if (preview_probes_allowed and not loan_checked and not forced and korean_ready and 'ko'in candidates
            and result.get('language')=='en' and ambiguous(result.get('text',''),caption)):
        try:
            checked=await call(primary_worker,language='ko',auto_language=False,languages=candidates,
                               korean_refine=True,align_sentences=not job.final)
        except (RuntimeError,ValueError):checked={}
        if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
        if checked.get('reliable') and korean_content(checked.get('text','')):
            result=checked;language='ko';loan_active=True;primary_result=None
    # A textual language header can disagree with its own Korean output.
    # Only a full-span independent CTC script plus a fresh fixed-Korean decode
    # of the exact owned PCM can resolve that conflict; a suffix cannot do so.
    from .qwen_language_conflicts import korean_conflict,confirmed_korean
    if (job.final and not forced and korean_conflict(result,full_ctc_language,candidates)
            and (getattr(job,'budget',None) is None or job.budget.remaining()>1)):
        result={**result,'script_header_conflict':True}
        try:checked=await call(primary_worker,language='ko',auto_language=False,languages=candidates)
        except (RuntimeError,ValueError):checked={}
        if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
        if confirmed_korean(result,checked):
            # This confirms a language label, not a better word sequence.
            result={**result,'language':'ko','script_header_rechecked':True};language='ko'
            evidence.append(LanguageEvidence(owner,'ko',True,'ctc_qwen_script_confirmation'))
    detected = result.get('language')
    if (not forced and primary_worker == 'cohere_asr' and qwen_candidates
            and 'qwen_asr' in pool.workers and (detected not in candidates or not result.get('reliable'))):
        qwen_check = await call('qwen_asr', language=qwen_candidates[0], auto_language=True,
                                languages=qwen_candidates,
                                **({'quiet_boost': True} if getattr(caption, 'quiet_boost', False) else {}))
        if qwen_check.get('type') == 'cancelled' or job.cancel.is_set():
            return {'type': 'cancelled'}
        if qwen_check.get('reliable') and qwen_check.get('language') in qwen_candidates:
            primary_worker = 'qwen_asr'
            candidates = qwen_candidates
            result = qwen_check
            detected = qwen_check.get('language')
            language = detected
    if not forced and (detected not in candidates or not result.get('reliable')):
        if not job.final:return {'type':'language_pending',**probe_extra}
        # Skip redundant forced-language retry when auto-LID returned empty on
        # unconfirmed non-speech (e.g., chimes/background noise) under Cohere.
        if (primary_worker == 'cohere_asr' and not (result.get('text') or '').strip()
                and not result.get('repetition_rejected')
                and not getattr(caption, 'speech_observed', False)):
            pass
        else:
            # A short final may not identify a selected language. Retry its owned
            # PCM once with the configured language, under the original deadline.
            if detected in candidates:language = detected
            result = await call(primary_worker, **{**options, 'auto_language':False})
            if result['type'] == 'cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            detected = result.get('language')
    language = detected if detected in candidates else language
    # For Cohere 2.0 finals, re-decode once with bounded rolling bidirectional context
    # (up to 16s left + up to 1.5s right within Cohere's 35s native encoder window)
    # and built-in word timestamps to recover boundary/homophone accuracy without
    # dropping owned speech or leaking the prior caption's tail.
    if (job.final and primary_worker == 'cohere_asr' and not result.get('repetition_rejected')
            and (getattr(job, 'budget', None) is None or job.budget.remaining() > 1.0)):
        left = getattr(caption, 'left_context', b'')
        right = getattr(caption, 'right_context', b'')[:int(1.5 * 32000)]
        right = right[:len(right) // 2 * 2]
        max_window = 30 * 32000
        if len(audio) + len(right) > max_window:
            right = right[:max(0, (max_window - len(audio)) // 2 * 2)]
        max_left = max(0, (max_window - len(audio) - len(right)) // 2 * 2)
        if len(left) > max_left:
            left = left[-max_left:] if max_left else b''
        if (len(left) >= 16000 * 2 or len(right) >= int(0.3 * 32000)) and len(left) + len(audio) + len(right) <= max_window:
            try:
                ctx_payload = {
                    'pcm16': base64.b64encode(left + audio + right).decode('ascii'),
                    'left_context_frames': len(left) // 2,
                    'auto_language': not forced,
                    'languages': candidates,
                    'align_sentences': True,
                    **({'right_context_frames': len(right) // 2} if right else {}),
                    **({'quiet_boost': True} if getattr(caption, 'quiet_boost', False) else {}),
                }
                ctx_result = await call('cohere_asr', **ctx_payload)
            except (RuntimeError, ValueError):
                ctx_result = {}
            if ctx_result.get('type') == 'cancelled' or job.cancel.is_set():
                return {'type': 'cancelled'}
            from .qwen_sentences import lexical
            base_text = (result.get('text') or '').strip()
            ctx_text = (ctx_result.get('text') or '').strip()
            ctx_words = list(ctx_result.get('word_timings') or [])
            # Dedupe up to 6 leaked boundary words already committed at the tail of left_context_prefix.
            prev_prefix = (getattr(caption, 'left_context_prefix', '') or '').strip()
            if prev_prefix and len(ctx_words) > 1:
                prev_tokens = [t for t in (lexical(tok) for tok in prev_prefix.split()) if t]
                if prev_tokens:
                    max_overlap = min(6, len(prev_tokens), len(ctx_words) - 1)
                    drop = 0
                    for k in range(max_overlap, 0, -1):
                        if ctx_words[0]['start_s'] > 0.25 or ctx_words[k - 1]['end_s'] > 1.2:
                            continue
                        head_tokens = [lexical(w['word']) for w in ctx_words[:k]]
                        if all(head_tokens) and head_tokens == prev_tokens[-k:]:
                            drop = k
                            break
                    if drop:
                        ctx_words = ctx_words[drop:]
                        ctx_text = ' '.join(w['word'] for w in ctx_words).strip()
            base_lex = lexical(base_text)
            ctx_lex = lexical(ctx_text)
            ctx_lang = ctx_result.get('language')
            if (ctx_result.get('type') == 'result' and ctx_result.get('reliable') is True
                    and not ctx_result.get('repetition_rejected') and not ctx_result.get('decode_cap_reached')
                    and ctx_text and ctx_lang in candidates
                    and (not base_lex or len(ctx_lex) >= max(1, int(len(base_lex) * 0.55)))):
                result = {
                    **ctx_result,
                    'text': ctx_text,
                    'word_timings': ctx_words,
                    'audio_prefix_frames': len(audio) // 2,
                    'audio_prefix_s': len(audio) / 32000,
                    'rolling_context_refined': True,
                }
                language = ctx_lang
    # A validated primary and required LID retain ownership. Only additional
    # final enhancements share this elapsed allowance; in-flight work drains
    # normally and accepted results are never rolled back when it expires.
    enhancement_deadline=time.monotonic()+2.
    async def refine(**options):
        if (time.monotonic()>=enhancement_deadline
                or getattr(job,'budget',None) is not None and job.budget.remaining()<=0):
            return {'type':'refinement_skipped'}
        return await call(primary_worker,**options)
    if job.final and language=='en' and not hints:
        from server.translation.translation_dialogue import ingredient_question
        from .qwen_sentences import signature
        question=ingredient_question(result.get('text',''))
        if question and question['source_term'].casefold()!=question['term']:
            try:
                retried=await refine(language='en',auto_language=False,languages=['en'],vocabulary=[question['term']])
            except (RuntimeError,ValueError):retried={}
            if retried.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            confirmed=ingredient_question(retried.get('text',''))
            def without_term(text,term):
                import re
                return signature(re.sub(r'\b'+re.escape(term)+r'\b','TERM',text,count=1,flags=re.I))
            if (confirmed and retried.get('reliable') and retried.get('language')=='en'
                    and confirmed['source_term'].casefold()==question['term']
                    and without_term(result['text'],question['source_term'])==without_term(retried['text'],question['term'])):
                result={**retried,'ingredient_refined':True}
    if job.final and language=='en' and not hints and (getattr(job,'budget',None) is None or job.budget.remaining()>1):
        from .english_food_echo import nomination,candidate
        question=getattr(caption,'naming_question','')
        proposed=nomination(result.get('text',''),question)
        left=getattr(caption,'left_context',b'')[-2*32000:]
        if proposed and len(left)==2*32000 and len(left)+len(audio)<=20*32000:
            try:
                contextual=await refine(language='en',languages=['en'],auto_language=False,
                    pcm16=base64.b64encode(left+audio).decode('ascii'),align_sentences=True)
            except (RuntimeError,ValueError):contextual={}
            if contextual.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            owned=candidate(contextual,result.get('text',''),question,len(left)//2,len(audio)//2)
            if owned:
                result={key:value for key,value in contextual.items()if key!='sentence_alignment'}
                result.update(text=owned,audio_prefix_s=len(audio)/32000,audio_prefix_frames=len(audio)//2,food_echo_refined=True)
    if (job.final and language=='ko' and not hints and not loan_active
            and (getattr(job,'budget',None) is None or job.budget.remaining()>1.5)):
        from .korean_name_edge import nomination,confirmed
        original=result.get('text','');right=getattr(caption,'right_context',b'')
        if nomination(original) and .4*32000<=len(audio)<=8*32000 and len(right)>=7680*2:
            checks=[];invocations=[]
            for frames in (3840,7680):
                raw=audio+right[:frames*2]
                edge_options={'language':'ko','languages':['ko'],'auto_language':False,
                    'korean_refine':False,'quiet_boost':False,'repetition_penalty':1.1,
                    'align_sentences':True}
                try:checked=await refine(pcm16=base64.b64encode(raw).decode('ascii'),**edge_options)
                except (RuntimeError,ValueError):break
                if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                identity=call_identity(checked)
                if identity is None:break
                checks.append(checked)
                invocations.append(QwenHeadInvocation(
                    AudioSpan(owner.source,owner.start,owner.start+len(raw)//2),
                    hashlib.sha256(raw).hexdigest(),identity.model_instance,identity.inference_id,
                    json.dumps({**edge_options,'partial':False},sort_keys=True)))
            value=confirmed(*checks,original,len(audio)//2,invocations=invocations,
                owner=owner,audio=audio,right=right,
                model_instance=getattr(pool.workers[primary_worker],'instance_id',''))if len(checks)==2 else None
            if value:
                # Only the independently decoded owned prefix is adopted. The
                # two raw extended alignments keep their actual input frames.
                result={k:v for k,v in result.items()if k!='sentence_alignment'}
                result.update(text=value,name_edge_refined=True)
    if (job.final and language=='ko' and not loan_active and not result.get('script_header_rechecked')
            and not result.get('name_edge_refined')
            and getattr(pool.workers[primary_worker],'ready',{}).get('korean_refinement')):
        from .korean_refinement import eligible,accept,numeric_confirmation_needed
        if eligible(result.get('text','')):
            try:
                refined=await refine(language='ko',languages=['ko'],auto_language=False,
                                   korean_refine=True,**({'vocabulary':hints} if hints else {}))
            except (RuntimeError,ValueError):
                refined={}
            if refined.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            confirmation=None
            if (numeric_confirmation_needed(result.get('text',''),refined) and len(audio)<=19.75*32000
                    and (getattr(job,'budget',None) is None or job.budget.remaining()>1)):
                try:
                    confirmation=await refine(language='ko',languages=['ko'],auto_language=False,
                        korean_refine=True,pcm16=base64.b64encode(audio+b'\0\0'*4000).decode('ascii'),
                        **({'vocabulary':hints} if hints else {}))
                except (RuntimeError,ValueError):confirmation={}
                if confirmation.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            if accept(result.get('text',''),refined,confirmation):
                # The primary model still owns language identification. The
                # specialist sees exactly this final's PCM, never its drafts.
                reliable=result.get('reliable',False)
                result={**refined,'language':'ko','reliable':reliable,'korean_refined':True}
    if (job.final and language=='ko' and not hints
            and (getattr(job,'budget',None) is None or job.budget.remaining()>1.2)):
        from .korean_negative_edge import nomination,confirmed
        preview=getattr(caption,'text','');right=getattr(caption,'right_context',b'')
        original=result.get('text','')
        if nomination(original,preview) and .4*32000<=len(audio)<=8*32000 and len(right)>=3840*2:
            checks=[]
            for frames in (1920,3840):
                options={'language':'ko','languages':['ko'],'auto_language':False,'align_sentences':True,
                         'pcm16':base64.b64encode(audio+right[:frames*2]).decode('ascii')}
                if loan_active or result.get('korean_refined'):options['korean_refine']=True
                try:checked=await refine(**options)
                except (RuntimeError,ValueError):break
                if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                checks.append(checked)
            owned=confirmed(*checks,original,preview,len(audio)//2)if len(checks)==2 else None
            if owned:
                result={key:value for key,value in checks[0].items()if key!='sentence_alignment'}
                result.update(text=owned,audio_prefix_s=len(audio)/32000,audio_prefix_frames=len(audio)//2,negative_edge_refined=True)
    if job.final and language=='ko' and not hints and (getattr(job,'budget',None) is None or job.budget.remaining()>1):
        from .korean_vocabulary import retry_terms,accept_retry,canonical_spelling,repeated_term_spans,PRODUCTS
        from .asr_context import repair_occurrences
        attempted=set()
        # A verified beard correction can expose a separate repeated name error.
        # At most two distinct terms share the original final's deadline.
        for _ in range(2):
            if getattr(job,'budget',None) is not None and job.budget.remaining()<=1:break
            original=result.get('text','')
            terms,term=retry_terms(original,' '.join((getattr(caption,'text',''),*getattr(caption,'recognition_terms',()))))
            if not terms or term in attempted:break
            attempted.add(term)
            repeated=bool(repeated_term_spans(original,term))
            name_retry=any(term in (name.replace(' ',''),name.split()[0])for name,_ in PRODUCTS)
            retry_options={}
            if repeated or name_retry:
                # Preserve a separately verified word while checking each name.
                terms=list(dict.fromkeys((*terms,*[word for word in ('수염','면도')if word in original])))
                retry_options={'align_sentences':True,'repetition_penalty':1.0}
            try:
                checked=await refine(language='ko',languages=['ko'],auto_language=False,vocabulary=terms,**retry_options)
            except (RuntimeError,ValueError):checked={}
            if checked.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            scoped=repair_occurrences(original,checked,term,len(audio)//2)if name_retry else None
            if scoped:
                result={**{k:v for k,v in result.items()if k!='sentence_alignment'},
                    'text':scoped['text'],'term_occurrence_refined':True}
                continue
            checked=canonical_spelling(checked,term)
            if not name_retry and accept_retry(original,checked,term,owned_frames=len(audio)//2):
                result={**checked,'terminology_refined':True}
                continue
            left=getattr(caption,'left_context',b'')[-2*32000:]
            if (left and getattr(caption,'left_context_language','')=='ko' and len(left)+len(audio)<=20*32000
                    and (getattr(job,'budget',None) is None or job.budget.remaining()>1)):
                from .asr_context import owned_term,accept_owned
                try:
                    contextual=await refine(language='ko',languages=['ko'],auto_language=False,
                        pcm16=base64.b64encode(left+audio).decode('ascii'),vocabulary=terms,align_sentences=True,
                        **({'repetition_penalty':1.0}if repeated or name_retry else{}))
                except (RuntimeError,ValueError):contextual={}
                if contextual.get('type')=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                scoped=repair_occurrences(original,contextual,term,len(audio)//2,left_frames=len(left)//2)if name_retry else None
                if scoped:
                    result={**{k:v for k,v in result.items()if k!='sentence_alignment'},
                        'text':scoped['text'],'term_occurrence_refined':True}
                    continue
                owned=owned_term(contextual,term,len(left)//2,len(audio)//2,original=original)
                if not name_retry and accept_owned(original,owned,term=term):
                    result={k:v for k,v in contextual.items()if k!='sentence_alignment'}
                    result.update(text=owned,audio_prefix_s=len(audio)/32000,audio_prefix_frames=len(audio)//2,context_refined=True)
                    continue
            break
    if not job.final and (result.get('repetition_rejected') or len(audio) < .8*32000 and not forced):
        return {'type':'language_pending',**probe_extra}
    evidence.append(LanguageEvidence(owner, language, bool(result.get('reliable')), 'qwen_korean_loanword'if loan_active else'qwen_asr_lid'))
    primary_complete=bool(not job.final and result is primary_result and result.get('type')=='result'
        and result.get('reliable')is True and result.get('language')in candidates
        and isinstance(result.get('text'),str)and bool(result['text'].strip())
        and len(audio)==2*(owner.end-owner.start)
        and type(result.get('audio_prefix_frames'))is int and result['audio_prefix_frames']==len(audio)//2
        and not any(result.get(key)for key in ('decode_cap_reached','truncated','repetition_rejected','repetition_suspected')))
    origin=None
    if primary_complete:
        from .qwen_timing_origin import create
        identity=call_identity(result)
        origin=create({**result,'primary_preview_complete':True},owner,audio,model_instance=identity.model_instance,
            inference_id=identity.inference_id,auto_language=not forced,selected=selected,
            vocabulary=hints,korean_refine=bool(options.get('korean_refine')),
            options={**options,'quiet_boost':bool(options.get('quiet_boost')),'repetition_penalty':1.1})
    return {**result, 'language':language, 'language_evidence':tuple(evidence),
            'script_probe_frames':probe_frames,
            'korean_loanword':loan_active,
            'language_rechecked':not forced, 'language_recheck_reliable':bool(result.get('reliable')),**probe_extra,
            **({'sentence_origin':origin}if origin is not None else{}),
            **({'primary_preview_complete':True}if primary_complete else{})}
