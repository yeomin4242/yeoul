"""Investigate a CTC script cue using fresh Qwen prefixes and its actual tail."""
import base64
from .qwen_script_transition import nomination,head_cut,confirmed


async def probe(call,audio,owner,trace,probe_start,observed,candidates,*,cancel,budget=None,quiet=False):
    """The caller owns frozen PCM and the confirmed English/multilingual gate."""
    proposed=nomination(trace,probe_start,observed,len(audio)//2)
    if proposed is None or len(audio)!=2*(owner.end-owner.start):return None
    if budget is not None and budget.remaining()<=1.5:return None
    checks=[]
    for frames in proposed['head_frames']:
        if cancel.is_set():return {'type':'cancelled'}
        if budget is not None and budget.remaining()<=.3:return None
        try:
            result=await call('qwen_asr',pcm16=base64.b64encode(audio[:frames*2]).decode('ascii'),
                language='en',languages=candidates,auto_language=True,align_sentences=True,
                **({'quiet_boost':True}if quiet else{}))
        except (RuntimeError,ValueError):return None
        if result.get('type')=='cancelled' or cancel.is_set():return {'type':'cancelled'}
        checks.append(result)
    cut=head_cut(*checks,proposed,owner.start,len(audio)//2)
    if cut is None:return None
    if budget is not None and budget.remaining()<=.3:return None
    offset=cut['sample']-owner.start
    try:
        tail=await call('qwen_asr',pcm16=base64.b64encode(audio[offset*2:]).decode('ascii'),
            language='ko',languages=candidates,auto_language=True,
            **({'quiet_boost':True}if quiet else{}))
    except (RuntimeError,ValueError):return None
    if tail.get('type')=='cancelled' or cancel.is_set():return {'type':'cancelled'}
    if confirmed(*checks,tail,trace,probe_start,observed,owner) is None:return None
    return {'type':'qwen_script_transition','language':'en','head_checks':checks,'tail_check':tail,
            'ctc_trace':trace,'ctc_probe_start':probe_start}
