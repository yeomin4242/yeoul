"""Two fresh unhinted right-context decodes can verify names, never predicates."""
import hashlib
import json
import math
import re
import unicodedata
import uuid

from server.pipeline.caption_state import AudioSpan,QwenHeadInvocation
from .korean_vocabulary import PRODUCTS,name_occurrences,_PARTICLES
from server.translation.translation_dialogue import _distance
from .korean_refinement import numbers,negative
from .qwen_sentences import signature

RATE=16000
RIGHT=(3840,7680)
BAD=('decode_cap_reached','truncated','repetition_rejected','repetition_suspected',
     'korean_refined','korean_loanword','context_refined','terminology_refined',
     'term_occurrence_refined','negative_edge_refined','food_echo_refined',
     'script_header_rechecked','hinted','vocabulary')


def _safe_text(text):
    if (not isinstance(text,str)or not 0<len(text)<=4096
            or any(c in text for c in '\"\'“”‘’「」『』`')
            or any(ord(c)<32 or ord(c)==127 for c in text)or '<|'in text or '|>'in text):return False
    try:text.encode('utf-8')
    except UnicodeError:return False
    return True


def _original_spans(original,term):
    # Plain/aspirated stop grouping in the broader nomination is deliberately
    # insufficient here: the brand-final syllable must retain its real initial
    # (트/토), excluding ordinary 도/서 verb endings without a word blacklist.
    brand=next(name.split()[0]for name,_ in PRODUCTS
               if term in (name.split()[0],name.replace(' ','')))
    initial=lambda char:(ord(char)-0xAC00)//588
    spans=[]
    for a,b,exact in name_occurrences(original,term):
        raw=''.join(original[a:b].split())
        if exact or len(raw)>=len(brand)and initial(raw[len(brand)-1])==initial(brand[-1]):
            spans.append((a,b,exact))
    target=unicodedata.normalize('NFD',brand)
    # A generic phonetic nomination, not another spelling alias: retain all
    # syllable initials and permit at most two jamo edits with a tight ratio.
    # This admits vowel/coda noise while keeping nearby food/verb forms out.
    for token in re.finditer(r'[가-힣]+',original):
        for suffix in _PARTICLES:
            if suffix and (not token.group().endswith(suffix)or len(token.group())<=len(suffix)):continue
            end=token.end()-len(suffix);raw=original[token.start():end]
            if (raw==brand or len(raw)!=len(brand)
                    or tuple(map(initial,raw))!=tuple(map(initial,brand))):continue
            decomposed=unicodedata.normalize('NFD',raw)
            distance=_distance(target,decomposed)
            if (distance<=2 and distance/max(len(target),len(decomposed))<=.25
                    and not any(a<end and b>token.start()for a,b,_ in spans)):
                spans.append((token.start(),end,False))
    return tuple(sorted(spans))


def nomination(original):
    """Complete phonetic near-name tokens; no alias list or domain guess."""
    if not _safe_text(original):return ()
    terms=[]
    for name,_ in PRODUCTS:
        # The broad full-product matcher can treat a following ordinary word
        # as part of a near name (e.g. an exact brand followed by 한). This
        # narrow edge proof nominates complete brand tokens only.
        term=name.split()[0]
        if term not in terms and any(not exact for _,_,exact in _original_spans(original,term)):
            terms.append(term)
    return tuple(terms)


def _uuid(value):
    try:return isinstance(value,str)and uuid.UUID(value).hex==value and uuid.UUID(value).int!=0
    except (ValueError,TypeError,AttributeError):return False


def _options(value):
    try:options=json.loads(value)
    except (ValueError,TypeError):return False
    required={'language','languages','auto_language','partial','align_sentences','quiet_boost','repetition_penalty'}
    return (isinstance(options,dict)and required<=options.keys()
        and options.keys()<=required|{'korean_refine'}
        and options['language']=='ko'and options['languages']==['ko']
        and options['auto_language']is False and options['partial']is False
        and options['align_sentences']is True and options['quiet_boost']is False
        and options.get('korean_refine',False)is False
        and type(options['repetition_penalty'])in (int,float)and options['repetition_penalty']==1.1)


def _owned(result,owned_frames,right_frames):
    if (not isinstance(result,dict)or result.get('type')!='result'or result.get('language')!='ko'
            or result.get('reliable')is not True or any(result.get(key)for key in BAD)
            or type(result.get('input_gain'))not in (int,float)or result['input_gain']!=1.):return None
    frames=owned_frames+right_frames;text=result.get('text');a=result.get('sentence_alignment')
    if (not _safe_text(text)or not isinstance(a,dict)
            or a.get('text')!=text or type(a.get('audio_frames'))is not int or a['audio_frames']!=frames
            or type(result.get('audio_prefix_frames'))is not int or result['audio_prefix_frames']!=frames
            or a.get('aligned_prefix_chars')is not None):return None
    pieces=a.get('pieces')
    if not isinstance(pieces,list)or not pieces:return None
    previous_char=0;previous_stop=0.;limit=owned_frames/RATE;cut=len(text);kept=[];after=False
    try:
        for p in pieces:
            begin,end=p['start_char'],p['end_char'];start,stop=p['start_s'],p['end_s']
            if (type(begin)is not int or type(end)is not int or not previous_char<=begin<end<=len(text)
                    or any(ch.isalnum()for ch in text[previous_char:begin])
                    or not any(ch.isalnum()for ch in text[begin:end])
                    or any(type(t)not in (int,float)or not math.isfinite(t)for t in (start,stop))
                    or not 0<=start<stop<=frames/RATE or start<previous_stop):return None
            previous_char=end;previous_stop=stop
            if start<limit<stop:return None
            if stop<=limit:
                if after:return None
                kept.append(p)
            else:
                if start<limit:return None
                if not after:cut=begin;after=True
        if any(ch.isalnum()for ch in text[previous_char:])or not kept:return None
    except (KeyError,TypeError,ValueError):return None
    # A subword unit must not make the cut fall inside a lexical token.
    if cut<len(text)and cut>0 and text[cut-1].isalnum()and text[cut].isalnum():return None
    owned=text[:cut].rstrip()
    if not owned or any(p['end_char']>len(owned)for p in kept):return None
    return owned,kept


def _masked(text,spans):
    for index,(a,b,_)in reversed(list(enumerate(spans))):
        text=text[:a]+f' NAME{index} '+text[b:]
    return signature(text)


def _name_clocks(spans,pieces):
    clocks=[]
    for a,b,_ in spans:
        units=[p for p in pieces if p['start_char']<b and p['end_char']>a]
        if not units:return None
        clocks.append((min(p['start_s']for p in units),max(p['end_s']for p in units)))
    return clocks


def confirmed(first,second,original,owned_frames,*,invocations,owner,audio,right,model_instance):
    """Return the actual fresh owned substring after all source/input checks.

    Invocation envelopes are created by the server from literal call options
    and actual PCM before/with each new call; worker JSON cannot supply them.
    The original non-name lexical body, quantities and negation must survive.
    """
    terms=nomination(original)
    if (not terms or type(owned_frames)is not int or not 0<owned_frames<=8*RATE
            or not isinstance(owner,AudioSpan)or owner.source not in ('system','mic')
            or type(owner.start)is not int or type(owner.end)is not int
            or owner.end-owner.start!=owned_frames
            or not isinstance(audio,bytes)or len(audio)!=2*owned_frames
            or not isinstance(right,bytes)or len(right)<RIGHT[1]*2 or not _uuid(model_instance)
            or not isinstance(invocations,(tuple,list))or len(invocations)!=2):return None
    ids=[]
    for invocation,extra in zip(invocations,RIGHT):
        if (not isinstance(invocation,QwenHeadInvocation)or invocation.model_instance!=model_instance
                or not _uuid(invocation.inference_id)or not isinstance(invocation.span,AudioSpan)
                or invocation.span.source!=owner.source or invocation.span.start!=owner.start
                or invocation.span.end!=owner.end+extra or not _options(invocation.options_json)
                or invocation.pcm_sha256!=hashlib.sha256(audio+right[:extra*2]).hexdigest()):return None
        ids.append(invocation.inference_id)
    if ids[0]==ids[1]:return None
    left=_owned(first,owned_frames,RIGHT[0]);other=_owned(second,owned_frames,RIGHT[1])
    if left is None or other is None or left[0]!=other[0]:return None
    text,pieces=left;_,second_pieces=other
    if numbers(original)!=numbers(text)or negative(original)!=negative(text):return None
    # Preserve question/exclamation force while allowing a decoder to omit
    # a terminal full stop before the following context-only word.
    if [c for c in original if c in '?？!！']!=[c for c in text if c in '?？!！']:return None
    for term in terms:
        old=_original_spans(original,term);new=name_occurrences(text,term,near=False)
        if not old or len(old)!=len(new)or _masked(original,old)!=_masked(text,new):continue
        a=_name_clocks(new,pieces);b=_name_clocks(new,second_pieces)
        if (a is not None and b is not None
                and all(abs(x[0]-y[0])<=.12+1e-9 and abs(x[1]-y[1])<=.12+1e-9 for x,y in zip(a,b))):
            return text
    return None
