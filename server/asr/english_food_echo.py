"""Verify a weak food-name echo using a new decode of actual contextual PCM.

The caller owns the unhinted two-second left-context decode. The earlier
question nominates a candidate only; neither the question nor a dictionary
spelling is ever substituted into the current source.
"""
import math
import re

from .qwen_sentences import signature
from server.translation.translation_dialogue import ingredient_question,_syllable_key,_echo_matches,_weak_naming_reference


_INITIAL=re.compile(r'\s*(?:Ah|Oh)[,，]?\s+([A-Za-z][A-Za-z-]{1,19})[.!?,]?',re.I)
_COMPARISON=re.compile(r'\bthan\s+(?:the\s+)?Korean\s+([A-Za-z][A-Za-z-]{1,19})\b',re.I)


def _shape(text):
    initial=_INITIAL.match(text);comparison=_COMPARISON.search(text)
    if not initial or not comparison or initial[1].casefold()!=comparison[1].casefold():return None
    return initial,comparison


def nomination(text,parent_question):
    if not isinstance(text,str) or not isinstance(parent_question,str) or len(text)>16384:return None
    ingredient=ingredient_question(parent_question)
    shape=_shape(text)
    if not ingredient or not shape:return None
    initial,comparison=shape;expected=_syllable_key(ingredient['korean'])
    if _echo_matches(expected,initial[1].casefold()):return None
    if not _weak_naming_reference(expected,initial[1].casefold(),comparison,text):return None
    return {'question':parent_question,'term':ingredient['term'],'expected_korean':ingredient['korean'],
            'expected_sound':expected,'echo':initial[1],
            'spans':(initial.span(1),comparison.span(1))}


def _masked(text,shape):
    for begin,end in sorted((match.span(1)for match in shape),reverse=True):
        text=text[:begin]+'ECHO'+text[end:]
    return signature(text)


def candidate(contextual_result,original,question,left_frames,owned_frames):
    """Return only owned text when two newly heard aliases change and nothing else."""
    nominated=nomination(original,question)
    if (not nominated or left_frames!=32000 or not isinstance(owned_frames,int)
            or isinstance(owned_frames,bool) or owned_frames<=0):return None
    result=contextual_result
    if (not isinstance(result,dict) or result.get('type')!='result' or result.get('language')!='en' or not result.get('reliable')
            or result.get('repetition_rejected') or result.get('decode_cap_reached')
            or result.get('vocabulary') or result.get('hinted')):return None
    text=result.get('text','');alignment=result.get('sentence_alignment')
    frames=left_frames+owned_frames;left=left_frames/16000
    if (not isinstance(alignment,dict) or alignment.get('text')!=text
            or alignment.get('audio_frames')!=frames or alignment.get('aligned_prefix_chars')is not None):return None
    starts=list(re.finditer(r'(?<![A-Za-z])(?:Ah|Oh)[,，]?\s+[A-Za-z]',text,re.I))
    if len(starts)!=1:return None
    begin=starts[0].start();owned=text[begin:];shape=_shape(owned)
    if (not shape or not _echo_matches(nominated['expected_sound'],shape[0][1].casefold())
            or _masked(original,_shape(original))!=_masked(owned,shape)):return None
    pieces=alignment.get('pieces')
    if not isinstance(pieces,list) or not pieces:return None
    covered=set();previous_char=0;previous_time=0;owned_units=[]
    try:
        for piece in pieces:
            a,b=piece['start_char'],piece['end_char'];start,end=piece['start_s'],piece['end_s']
            if (not isinstance(a,int) or not isinstance(b,int) or not 0<=previous_char<=a<b<=len(text)
                    or not math.isfinite(start) or not math.isfinite(end)
                    or not 0<=start<=end<=frames/16000+.02 or start<previous_time-.02):return None
            covered.update(range(a,b));previous_char=b;previous_time=start
            if a<begin<b:return None
            if b<=begin:
                if end>left+.08:return None
            else:
                if start<left-.08:return None
                owned_units.append(piece)
        if any(char.isalnum() and i not in covered for i,char in enumerate(text)):return None
        if (not owned_units or owned_units[0]['start_char']!=begin
                or owned_units[0]['end_s']<=left+.04
                or owned_units[0]['end_s']<=owned_units[0]['start_s']):return None
        for match in shape:
            a,b=match.span(1);a+=begin;b+=begin
            units=[p for p in owned_units if p['start_char']<b and p['end_char']>a]
            if not units or max(p['end_s']for p in units)<=min(p['start_s']for p in units):return None
    except (KeyError,TypeError,ValueError):return None
    return owned
