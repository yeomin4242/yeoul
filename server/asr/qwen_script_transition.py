"""CTC nominates en->ko PCM checks; only fresh Qwen owns text/language proof.

Caller requirements: a non-final, confirmed English Qwen owner in six-language
mode; frozen owned PCM; CTC on exactly its full/suffix span; two unhinted auto
Qwen head prefixes and an unhinted auto Qwen tail on the same PCM. This pure
module cannot establish request provenance from model metadata alone.
"""
import math
import re
import unicodedata

from server.pipeline.caption_state import AudioSpan,LanguageAnchor,LanguageEvidence
from .language_evidence import script_language
from server.pipeline.live_clauses import _sensitive_opening
from .qwen_sentences import boundary,candidates,lexical,signature,_edge

RATE=16000
_QUANT=re.compile(r'\b(?:all|every|each|both|either|neither|none|most)\b',re.I)
_DISCOURSE={'oh','ah','um','uh','hmm','well','yes','no','okay','ok','right'}


def _integer(value):return type(value) is int


def _english(text):
    if not isinstance(text,str) or not text.strip() or len(text)>4096:return False
    letters=[c for c in text if c.isalpha()]
    if len(letters)<12 or any('LATIN' not in unicodedata.name(c,'') for c in letters):return False
    return True


def _alignment(a,text,frames):
    if (not isinstance(a,dict) or a.get('text')!=text or a.get('audio_frames')!=frames
            or a.get('aligned_prefix_chars') is not None):return False
    pieces=a.get('pieces')
    if not isinstance(pieces,list) or not pieces:return False
    char_end=0;last_start=0.;covered=[]
    try:
        for p in pieces:
            x,y=p['start_char'],p['end_char'];start,end=p['start_s'],p['end_s']
            if not _integer(x) or not _integer(y) or not char_end<=x<y<=len(text):return False
            if lexical(text[char_end:x]):return False
            if any(isinstance(t,bool) or not isinstance(t,(int,float)) or not math.isfinite(t) for t in (start,end)):return False
            if not 0<=start<=end<=frames/RATE+.02 or start<last_start-.02:return False
            covered.append(lexical(text[x:y]));char_end=y;last_start=start
        return not lexical(text[char_end:]) and ''.join(covered)==lexical(text)
    except (KeyError,TypeError,ValueError):return False


def _observed(observed,owner_frames):
    """Safe draft candidates inside its actual aligned prefix, not cut proof."""
    if not isinstance(observed,dict):return []
    frames=observed.get('audio_frames');text=observed.get('text')
    if not _integer(frames) or not 0<frames<=owner_frames or not _english(text):return []
    pieces=observed.get('pieces')
    if not isinstance(pieces,list) or not pieces or not isinstance(pieces[-1],dict):return []
    covered=pieces[-1].get('end_char')
    if not _integer(covered) or not 0<covered<=len(text):return []
    limit=observed.get('aligned_prefix_chars',covered)
    if (not _integer(limit) or not covered<=limit<=len(text)
            or lexical(text[covered:limit])):return []
    # Validate every supplied piece against the exact covered source prefix.
    # Unaligned trailing draft words cannot veto a covered earlier candidate.
    aligned={**observed,'text':text[:limit]}
    aligned.pop('aligned_prefix_chars',None)
    if not _alignment(aligned,text[:limit],frames):return []
    return [index for index in candidates(text,'en')
            if (index<=limit or not lexical(text[limit:index]))
            and _content_english(text[:index])]


def _content_english(text):
    if not _english(text) or _sensitive_opening(text) or _QUANT.search(text):return False
    sections=[s for s in re.split(r'[.!?]+',text) if s.strip()]
    words=re.findall(r'[A-Za-z]+',sections[-1]) if sections else []
    return bool(words and not all(word.casefold()in _DISCOURSE for word in words))


def _bursts(trace):
    """Input-frame-center Hangul groups, never words or token probabilities."""
    if not isinstance(trace,dict) or trace.get('sample_rate')!=RATE:return None
    frames=trace.get('audio_frames');count=trace.get('ctc_frames')
    stride=trace.get('stride_samples');field=trace.get('receptive_field_samples')
    offset=trace.get('frame_center_offset_samples');blank=trace.get('blank_id')
    if stride!=320 or field!=400 or blank!=0 or offset!=199.5:return None
    if (not all(_integer(v) and v>0 for v in (frames,count,stride,field))
            or not _integer(blank) or not isinstance(offset,(int,float)) or isinstance(offset,bool)
            or not math.isfinite(offset) or offset!=(field-1)/2
            or frames<field or count!=(frames-field)//stride+1):return None
    skipped=trace.get('skipped_runs',{})
    if not isinstance(skipped,dict) or skipped.get('control',0) or skipped.get('unknown',0):return None
    runs=trace.get('runs')
    if not isinstance(runs,list) or not runs or len(runs)>count:return None
    groups=[];group=[];last_end=0;chars=[]
    try:
        for run in runs:
            first,end=run['frame_start'],run['frame_end'];token=run['token_id'];char=run['char']
            if (not all(_integer(v) for v in (first,end,token)) or not last_end<=first<end<=count
                    or token==blank or not isinstance(char,str) or len(char)!=1):return None
            last_end=end;chars.append(char)
            start_peak=math.floor(first*stride+offset)
            last_peak=math.floor((end-1)*stride+offset)
            if not 0<=start_peak<=last_peak<frames:return None
            if '\uac00'<=char<='\ud7a3':
                if group and start_peak-group[-1][2]>round(.24*RATE):
                    groups.append(group);group=[]
                group.append((char,start_peak,last_peak))
            elif char!=' ':
                if group:groups.append(group);group=[]
        if group:groups.append(group)
        if not isinstance(trace.get('text'),str) or ''.join(chars).strip()!=trace['text'].strip():return None
    except (KeyError,TypeError,ValueError,OverflowError):return None
    return [g for g in groups if len(g)>=8 and len({item[0]for item in g})>=3
            and g[-1][2]-g[0][1]>=round(.35*RATE)]


def nomination(trace,probe_start,observed,owner_frames):
    """Nominate bounded head windows from dense script peaks, not CTC words."""
    if (not _integer(owner_frames) or not 0<owner_frames<=20*RATE
            or not _integer(probe_start) or not 0<=probe_start<owner_frames):return None
    observed_candidates=_observed(observed,owner_frames)
    if not observed_candidates:return None
    if not isinstance(trace,dict) or trace.get('audio_frames')!=owner_frames-probe_start:return None
    groups=_bursts(trace)
    if not groups:return None
    # A mixed full-window draft can place the English word clocks at zero or
    # after the real transition. It nominates checks, never constrains fresh
    # prefix evidence. Keep its usable end only as diagnostic metadata.
    observed_end=None;observed_candidate=False
    for index in observed_candidates:
        prefix=observed['text'][:index]
        if _content_english(prefix):
            observed_candidate=True
            edge=_edge(observed,index)
            if edge:observed_end=round(edge[0]['end_s']*RATE)
            break
    if not observed_candidate:return None
    for group in groups:
        first=probe_start+group[0][1];end=probe_start+group[-1][2]
        heads=(first+round(.12*RATE),first+round(.44*RATE))
        if not .6*RATE<=heads[0]<heads[1]<=owner_frames:continue
        return {'head_frames':heads,'burst_start_frames':first,'burst_end_frames':end,
                'hangul_chars':len(group),'probe_start':probe_start,
                'trace_frames':trace['audio_frames'],'owner_frames':owner_frames,
                'observed_end_frames':observed_end,
                'proof_scope':(probe_start,owner_frames),'method':'dense_hangul_nomination'}
    return None


def _result(result,language,frames):
    return (isinstance(result,dict) and result.get('type')=='result'
            and result.get('language')==language and result.get('reliable') is True
            and _integer(result.get('audio_prefix_frames')) and result['audio_prefix_frames']==frames
            and isinstance(result.get('text'),str) and bool(result['text'].strip())
            and not any(result.get(key)for key in ('decode_cap_reached','truncated','repetition_rejected',
                       'repetition_suspected','vocabulary','hints')))


def head_cut(first,second,proposal,owner_start,owner_frames):
    """Use exact fresh English agreement and existing clocks to nominate a cut."""
    if not _integer(owner_start) or owner_start<0 or not isinstance(proposal,dict):return None
    if proposal.get('owner_frames')!=owner_frames or not _integer(owner_frames):return None
    burst=proposal.get('burst_start_frames');heads=proposal.get('head_frames')
    if (not _integer(burst) or not isinstance(heads,(list,tuple)) or len(heads)!=2
            or any(not _integer(v) for v in heads)
            or tuple(heads)!=(burst+round(.12*RATE),burst+round(.44*RATE))
            or not .6*RATE<=heads[0]<heads[1]<=owner_frames):return None
    for result,frames in ((first,heads[0]),(second,heads[1])):
        if not _result(result,'en',frames) or not _english(result['text']):return None
        if not _alignment(result.get('sentence_alignment'),result['text'],frames):return None
    a,b=first['sentence_alignment'],second['sentence_alignment']
    cut=boundary(b,a,'en',owner_start,owner_start+heads[1],owner_start+owner_frames)
    if (not cut or not cut.get('agreed') or cut.get('body_clock_agreed') or cut.get('brief_clock_agreed')
            or not _content_english(cut['text'])):return None
    relative=cut['sample']-owner_start
    if (relative<burst-round(1.5*RATE)
            or relative>burst+round(.08*RATE)):return None
    key=signature(cut['text'])
    if not any(signature(a['text'][:index])==key for index in candidates(a['text'],'en')):return None
    return cut


def confirmed(first,second,tail,trace,probe_start,observed,owner):
    """Rebuild the complete proof; CTC alone never establishes an anchor."""
    if (not isinstance(owner,AudioSpan) or owner.source not in ('system','mic')
            or not _integer(owner.start) or not _integer(owner.end) or owner.start>=owner.end):return None
    frames=owner.end-owner.start
    proposed=nomination(trace,probe_start,observed,frames)
    if proposed is None:return None
    cut=head_cut(first,second,proposed,owner.start,frames)
    if cut is None:return None
    tail_frames=owner.end-cut['sample']
    if not _result(tail,'ko',tail_frames):return None
    text=tail['text'];hangul=[c for c in text if '\uac00'<=c<='\ud7a3']
    if len(hangul)<6 or len(set(hangul))<3 or script_language(text,('ko',))!='ko':return None
    return (LanguageAnchor(AudioSpan(owner.source,owner.start,cut['sample']),'en',cut['text']),
            LanguageEvidence(AudioSpan(owner.source,cut['sample'],owner.end),'ko',True,'qwen_script_transition_tail'))
