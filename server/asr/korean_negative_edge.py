"""Recover one missing final negative only from two new, unhinted PCM decodes.

The caller owns provenance: both requests must use identical owned PCM and
checkpoint, followed by exactly 120/240 ms of the same captured real right
context, with no vocabulary/text hints. Metadata alone cannot prove that.
Preview text nominates a check; it is never a source replacement.
"""
import math
import re

from .korean_clauses import closed_predicate
from .korean_refinement import negative,numbers
from .qwen_sentences import lexical,signature

RATE=16000
_RIGHT=(1920,3840)
_EPS=1e-9
_LAST=re.compile(r'([가-힣]+)[\s.!?。？！,…]*$')


def _predicate(word):
    # 아니 alone is a discourse filler; a finite negative predicate is needed.
    return bool((negative(word) and closed_predicate(word)) or re.fullmatch(r'(?:몰라|모르겠어)(?:요)?',word))


def _tail(text):
    if not isinstance(text,str) or not text.strip() or len(text)>4096:return None
    if any(char in text for char in '\"\'“”‘’「」『』?？') or '<|' in text or '|>' in text:return None
    match=_LAST.search(text.rstrip())
    if not match or not _predicate(match[1]):return None
    return match[1],match.start(1),match.end(1)


def _has_negative(text):
    return bool(negative(text) or '몰라' in text)


def nomination(original,preview):
    """Nominate a missing finite negative, never accept the preview as truth."""
    if not isinstance(original,str) or not original.strip() or len(original)>4096:return False
    for text in (original,preview):
        if not isinstance(text,str) or any(char in text for char in '\"\'“”‘’「」『』?？'):return False
        if re.search(r'[\x00-\x1f\x7f]',text) or '<|' in text or '|>' in text:return False
        try:text.encode('utf-8')
        except UnicodeEncodeError:return False
    if _has_negative(original):return False
    tail=_tail(preview)
    if tail is None:return False
    # A single appended predicate is deliberately narrower than arbitrary
    # negative scope repair or moving multiple clauses between owners.
    finite=[word for word in re.findall(r'[가-힣]+',preview) if _predicate(word)]
    return len(finite)==1


def _owned(result,owned_frames,right_frames,original):
    if (not isinstance(result,dict) or result.get('type')!='result'
            or result.get('reliable') is not True or result.get('language')!='ko'
            or any(result.get(key) for key in ('truncated','decode_cap_reached','repetition_rejected',
                'repetition_suspected','vocabulary','hints'))):return None
    text=result.get('text');a=result.get('sentence_alignment');frames=owned_frames+right_frames
    if (not isinstance(text,str) or not isinstance(a,dict) or a.get('text')!=text
            or a.get('audio_frames')!=frames or result.get('audio_prefix_frames')!=frames
            or a.get('aligned_prefix_chars') is not None):return None
    pieces=a.get('pieces')
    if not isinstance(pieces,list) or not pieces:return None
    previous_char=0;previous_start=0.;covered=[]
    try:
        for piece in pieces:
            begin,end=piece['start_char'],piece['end_char']
            start,stop=piece['start_s'],piece['end_s']
            if (type(begin) is not int or type(end) is not int or not previous_char<=begin<end<=len(text)
                    or isinstance(start,bool) or isinstance(stop,bool)
                    or not all(isinstance(t,(int,float)) and math.isfinite(t) for t in (start,stop))
                    or not 0<=start<=stop<=frames/RATE+.02 or start<previous_start-.02):return None
            if lexical(text[previous_char:begin]):return None
            covered.append(lexical(text[begin:end]));previous_char=end;previous_start=start
        if lexical(text[previous_char:]) or ''.join(covered)!=lexical(text):return None
    except (KeyError,TypeError,ValueError):return None
    owned_s=owned_frames/RATE
    kept=[]
    for piece in pieces:
        if piece['start_s']>=owned_s or piece['end_s']>owned_s+.08+_EPS:break
        kept.append(piece)
    if not kept:return None
    stop=kept[-1]['end_char']
    # Retain only punctuation/spacing already generated after the last complete
    # owned word. Never fabricate a sentence ending or retain the next word.
    while stop<len(text) and not text[stop].isalnum():stop+=1
    value=text[:stop].rstrip()
    tail=_tail(value)
    if tail is None or signature(value[:tail[1]])!=signature(original):return None
    if numbers(value)!=numbers(original):return None
    units=[p for p in kept if p['start_char']<tail[2] and p['end_char']>tail[1]]
    if not units or units[0]['start_char']!=tail[1] or units[-1]['end_char']!=tail[2]:return None
    # Only the NEW predicate needs positive clocks; pre-existing source words
    # can have zero-width aligner units and are preserved by exact signature.
    if any(p['end_s']-p['start_s']<.04-_EPS for p in units):return None
    start=min(p['start_s'] for p in units);end=max(p['end_s'] for p in units)
    if not .04-_EPS<=end-start<=1.5 or start>owned_s-.08+_EPS:return None
    following=pieces[len(kept):]
    if following and (following[0]['start_s']<owned_s-.08-_EPS or following[0]['start_s']<end-.02):return None
    return value,tail[0],start,end


def confirmed(first,second,original,preview,owned_frames):
    """Return an actual fresh decoded substring after two matching owned proofs."""
    if type(owned_frames) is not int or not .4*RATE<=owned_frames<=8*RATE:return None
    if not nomination(original,preview):return None
    a=_owned(first,owned_frames,_RIGHT[0],original)
    b=_owned(second,owned_frames,_RIGHT[1],original)
    if not a or not b or signature(a[0])!=signature(b[0]) or a[1]!=b[1]:return None
    proposed=_tail(preview)[0]
    # A polite 요 may vary in the nominating preview, but both new decodes
    # must independently produce the very same complete predicate.
    family=lambda word:word[:-1] if word.endswith('요') else word
    if family(a[1])!=family(proposed):return None
    if abs(a[2]-b[2])>.08+_EPS or abs(a[3]-b[3])>.08+_EPS:return None
    return a[0]
