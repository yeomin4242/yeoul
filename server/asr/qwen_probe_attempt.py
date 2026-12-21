"""Retain confirmed optional attempts across cancelled response application."""
import hashlib
import json
import math
import uuid
from dataclasses import replace

from server.pipeline.caption_state import ASRRequest,AudioSpan,QwenHeadInvocation,QwenProbeAttempt,QwenProbeDeferred
from .qwen_sentences import probe_candidate


def has_probe_budget(job):
    budget=getattr(job,'budget',None)
    if budget is None:return True
    remaining=budget.remaining()
    return type(remaining)in (int,float) and math.isfinite(remaining) and remaining>1.5


def _uuid(value):
    try:return isinstance(value,str) and uuid.UUID(value).hex==value and uuid.UUID(value).int!=0
    except (ValueError,TypeError,AttributeError):return False


def validated(attempt,request):
    if (not isinstance(attempt,QwenProbeAttempt) or not isinstance(request,ASRRequest)
            or attempt.request is not request or request.preview_probes_allowed is not True
            or type(attempt.deferred_retry)is not bool or type(attempt.exhausted)is not bool
            or not request.caption.language_confirmed or not request.caption.speech_observed
            or request.caption.language not in ('ko','en','ru','vi') or not request.sentence_alignment
            or len(request.audio)%2 or len(request.audio)!=2*(request.span.end-request.span.start)):
        return None
    invocation=attempt.invocation
    if (not isinstance(invocation,QwenHeadInvocation) or not _uuid(invocation.model_instance)
            or not _uuid(invocation.inference_id) or not request.span.covers(invocation.span)
            or invocation.span.start!=request.span.start or invocation.span.end<=invocation.span.start):return None
    frames=invocation.span.end-invocation.span.start
    if invocation.pcm_sha256!=hashlib.sha256(request.audio[:frames*2]).hexdigest():return None
    try:
        options=json.loads(invocation.options_json)
        observed=json.loads(request.sentence_alignment)
        if (not isinstance(options,dict) or options.get('language')!=request.caption.language
                or options.get('partial')is not True or options.get('align_sentences')is not True
                or type(options.get('auto_language'))is not bool):return None
        proposed=probe_candidate(observed,request.caption.language,len(request.audio)//2,
            request.caption.sentence_probe_key,attempted_end=request.caption.sentence_probe_end)
        if (not proposed or attempt.key!=proposed['key']
                or type(attempt.word_end_frames)is not int
                or attempt.word_end_frames!=proposed['word_end_frames']):return None
        windows={proposed['frames']+round(offset*16000)for offset in (0,.32,.64)}
        if request.caption.language=='ko' and proposed['word_end_frames']<=3*16000:
            windows.update(proposed['word_end_frames']+round(offset*16000)for offset in (.12,.36))
        return proposed if frames in windows else None
    except (ValueError,TypeError,KeyError,AttributeError):return None


def capture(request,proposed,invocation,*,deferred_retry=False):
    attempt=QwenProbeAttempt(request,proposed['key'],proposed['word_end_frames'],invocation,deferred_retry)
    return attempt if validated(attempt,request)is not None else None


def exhausted(job):
    if isinstance(job.sentence_probe_attempt,QwenProbeAttempt):
        job.sentence_probe_attempt=replace(job.sentence_probe_attempt,exhausted=True)


def defer(attempt,request):
    proposed=validated(attempt,request)
    if proposed is None or attempt.deferred_retry or attempt.exhausted:return None
    return QwenProbeDeferred(request.span,hashlib.sha256(request.audio).hexdigest(),
        attempt.key,attempt.word_end_frames,proposed['frames'],attempt.invocation)


def same_probe_owner(state,request,options,model_instance):
    """One unchanged input/decoder scope; does not use old text as proof."""
    if (not isinstance(state,QwenProbeDeferred) or not isinstance(request,ASRRequest)
            or not isinstance(state.span,AudioSpan) or not isinstance(options,dict)
            or request.preview_probes_allowed is not True
            or not request.caption.language_confirmed or not request.caption.speech_observed
            or state.span.source!=request.span.source or state.span.start!=request.span.start
            or not request.span.covers(state.span)
            or len(request.audio)!=2*(request.span.end-request.span.start)
            or type(state.word_end_frames)is not int
            or not 0<state.word_end_frames<=state.span.end-state.span.start
            or type(state.wide_frames)is not int
            or not 0<state.wide_frames<=state.span.end-state.span.start):return False
    invocation=state.invocation
    if (not isinstance(invocation,QwenHeadInvocation) or not isinstance(invocation.span,AudioSpan)
            or not _uuid(model_instance) or invocation.model_instance!=model_instance
            or not _uuid(invocation.inference_id)
            or invocation.span.start!=request.span.start or not state.span.covers(invocation.span)
            or invocation.span.end<=invocation.span.start):return False
    frames=invocation.span.end-invocation.span.start
    windows={state.wide_frames+round(offset*16000)for offset in (0,.32,.64)}
    windows.update(state.word_end_frames+round(offset*16000)for offset in (.12,.36))
    expected={'language':request.caption.language,'partial':True,**options}
    return (frames in windows and invocation.options_json==json.dumps(expected,sort_keys=True)
        and state.pcm_sha256==hashlib.sha256(request.audio[:2*(state.span.end-state.span.start)]).hexdigest()
        and invocation.pcm_sha256==hashlib.sha256(request.audio[:frames*2]).hexdigest())


def deferred_for(state,request,proposed,options,model_instance):
    """Share one scheduling permit within the existing 120ms acoustic zone.

    Current words and current windows still require two fresh ASR proofs. Old
    candidate spelling, clocks and outputs are never adopted as source proof.
    """
    return bool(proposed and same_probe_owner(state,request,options,model_instance)
        and abs(state.word_end_frames-proposed['word_end_frames'])<=round(.12*16000))
