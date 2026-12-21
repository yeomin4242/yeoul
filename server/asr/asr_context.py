"""Trim a contextual re-decode to owned PCM using actual word clocks."""
import re
import math
from difflib import SequenceMatcher
from .qwen_sentences import lexical,signature


def _anchor_words(text):
    return [signature(match.group())for match in re.finditer(r'[가-힣]+|[A-Za-z]+|\d+(?:[.,]\d+)*',text)]


def _near_anchor(original,fresh,*,left):
    """Find whole-word agreement near a name, allowing one changed neighbor."""
    a,b=_anchor_words(original),_anchor_words(fresh)
    if not a and not b:return (0,True)
    a=a[-4:]if left else a[:4];b=b[-4:]if left else b[:4]
    best=0
    for block in SequenceMatcher(None,a,b,autojunk=False).get_matching_blocks():
        if not block.size:continue
        da=len(a)-block.a-block.size if left else block.a
        db=len(b)-block.b-block.size if left else block.b
        if max(da,db)<=1:best=max(best,sum(len(word)for word in a[block.a:block.a+block.size]))
    return best,False


def _heard_name_spans(text,term):
    """Keep raw alignment offsets for the existing official-spelling alias.

    Only canonical_spelling's already supported 질렛 spelling is eligible.
    Nearby names remain nominations, never fresh evidence. Normalizing the
    complete hypothesis first would invalidate its original character clocks.
    """
    from .korean_vocabulary import name_occurrences,canonical_spelling
    spans=[(a,b,text[a:b])for a,b,_ in name_occurrences(text,term,near=False)]
    for match in re.finditer(r'(?<![가-힣])질렛',text):
        tail=text[match.start():]
        normalized=canonical_spelling({'text':tail,'language':'ko','reliable':True},term)['text']
        if not normalized.startswith('질레트'):continue
        names=name_occurrences(normalized,term,near=False)
        if not names or names[0][0]!=0:continue
        _,end,_=names[0]
        # The existing spelling alias adds one syllable; particle changes lie
        # outside the name. Never use normalized offsets against raw clocks.
        raw_end=match.start()+end-1
        decoded_name=normalized[:end]
        if '질레트'+text[match.start()+2:raw_end]!=decoded_name:continue
        if any(a<raw_end and b>match.start()for a,b,_ in spans):continue
        spans.append((match.start(),raw_end,decoded_name))
    return sorted(spans)


def repair_occurrences(original,result,term,owned_frames,*,left_frames=0):
    """Copy newly heard name spans only; preserve every other original character.

    The caller must re-decode exactly left PCM plus owned PCM. This validates
    all name clocks and one-to-one surrounding anchors, not a dictionary guess
    or the unrelated predicate/quantity changes in the fresh full hypothesis.
    """
    from .korean_vocabulary import name_occurrences,shaving_cue
    if (not isinstance(original,str) or not original or len(original)>4096
            or not shaving_cue(original)
            or type(owned_frames)is not int or type(left_frames)is not int
            or owned_frames<=0 or left_frames<0):return None
    old=name_occurrences(original,term)
    if not old or all(exact for _,_,exact in old):return None
    if (not isinstance(result,dict) or result.get('type')!='result' or result.get('language')!='ko'
            or result.get('reliable')is not True
            or any(result.get(key)for key in ('decode_cap_reached','repetition_rejected','repetition_suspected','truncated'))):return None
    text=result.get('text');a=result.get('sentence_alignment');frames=left_frames+owned_frames
    if (not isinstance(text,str)or not isinstance(a,dict)or a.get('text')!=text
            or a.get('audio_frames')!=frames or result.get('audio_prefix_frames')!=frames
            or a.get('aligned_prefix_chars')is not None):return None
    pieces=a.get('pieces');left=left_frames/16000
    if not isinstance(pieces,list)or not pieces:return None
    previous_char=0;previous_start=0.;owned_start=None
    try:
        for piece in pieces:
            begin,end=piece['start_char'],piece['end_char'];start,stop=piece['start_s'],piece['end_s']
            if (type(begin)is not int or type(end)is not int or not previous_char<=begin<end<=len(text)
                    or lexical(text[previous_char:begin])
                    or any(isinstance(t,bool)or not isinstance(t,(float,int))or not math.isfinite(t)for t in (start,stop))
                    or not 0<=start<=stop<=frames/16000+.02 or start<previous_start-.02):return None
            previous_char=end;previous_start=start
            if owned_start is None and stop>left+.04:
                if start<left-.08:return None
                owned_start=begin
        if lexical(text[previous_char:])or owned_start is None:return None
        fresh=[]
        for begin,end,decoded_name in _heard_name_spans(text,term):
            units=[p for p in pieces if p['start_char']<end and p['end_char']>begin]
            if not units:return None
            start=min(p['start_s']for p in units);stop=max(p['end_s']for p in units)
            if stop<=left+.04:continue  # A name heard only in prior PCM is not current evidence.
            if (begin<owned_start or start<left-.08 or stop<=start
                    or any(p['end_s']<=p['start_s']for p in units)
                    or any(c.isalnum()and not any(p['start_char']<=i<p['end_char']for p in units)
                           for i,c in enumerate(text[begin:end],begin))):return None
            fresh.append((begin,end,start,stop,decoded_name))
    except (KeyError,TypeError,ValueError):return None
    if len(fresh)!=len(old):return None
    repairs=[]
    for index,((begin,end,exact),(new_begin,new_end,start,stop,decoded_name)) in enumerate(zip(old,fresh)):
        old_left=old[index-1][1]if index else 0
        new_left=fresh[index-1][1]if index else owned_start
        old_right=old[index+1][0]if index+1<len(old)else len(original)
        new_right=fresh[index+1][0]if index+1<len(fresh)else len(text)
        l,lb=_near_anchor(original[old_left:begin],text[new_left:new_begin],left=True)
        r,rb=_near_anchor(original[end:old_right],text[new_end:new_right],left=False)
        if not ((lb and r>=5)or(rb and l>=5)or(l>=2 and r>=2 and l+r>=6)):return None
        if not exact:repairs.append({'source_span':(begin,end),'decoded_span':(new_begin,new_end),
                                    'decoded_name':decoded_name,'start_s':start,'end_s':stop})
    value=original
    for repair in reversed(repairs):
        begin,end=repair['source_span'];value=value[:begin]+repair['decoded_name']+value[end:]
    if value==original:return None
    return {**{key:value for key,value in result.items()if key!='sentence_alignment'},'text':value,
            'audio_prefix_frames':owned_frames,'audio_prefix_s':owned_frames/16000,
            'term_occurrence_refined':True,'name_occurrence_evidence':repairs}

def owned_term(result,term,left_frames,owned_frames,*,original=None):
    a=result.get('sentence_alignment');text=result.get('text','')
    if (not result.get('reliable')or result.get('language')!='ko' or not isinstance(a,dict)
            or a.get('text')!=text or a.get('audio_frames')!=left_frames+owned_frames
            or a.get('aligned_prefix_chars')is not None):return None
    pieces=a.get('pieces',[]);left=left_frames/16000
    letters=[];positions=[]
    for i,c in enumerate(text):
        for char in lexical(c):letters.append(char);positions.append(i)
    compact=''.join(letters)
    from .korean_vocabulary import aligned_term_spans,repeated_term_spans,repeated_repair_spans
    needle=lexical(term)
    if not needle:return None
    # An exact name in the left context must not hide another occurrence in
    # this caption. Each occurrence has to pass its own word-clock check.
    for match in re.finditer(re.escape(needle),compact):
        begin_char,last_char=positions[match.start()],positions[match.end()-1]+1
        if not aligned_term_spans(result,[(begin_char,last_char)],left_frames+owned_frames,left_s=left):continue
        units=[p for p in pieces if p['start_char']<last_char and p['end_char']>begin_char]
        first=next((p['start_char']for p in pieces if p['end_s']>left+.04),None)
        if first is None:continue
        first=min(first,begin_char)if min(p['start_s']for p in units)<left else first
        start=first
        while start<len(text) and text[start]in ' ,，':start+=1
        kept=text[start:].rstrip(' ,，')
        if original is not None and repeated_term_spans(original,term):
            spans=repeated_repair_spans(original,kept,term)
            if not spans or not aligned_term_spans(result,[(a+start,b+start)for a,b in spans],
                                                   left_frames+owned_frames,left_s=left):continue
        if lexical(term)in lexical(kept):return kept
    return None

def accept_owned(original,text,*,term=None):
    from .korean_refinement import numbers,negative
    from .korean_vocabulary import preserves_public_names
    if (not text or not preserves_public_names(original,text)
            or numbers(original)!=numbers(text) or negative(original)!=negative(text)):return False
    if term is not None:
        from .korean_vocabulary import repeated_term_spans,repeated_repair_spans
        if repeated_term_spans(original,term):return bool(repeated_repair_spans(original,text,term))
    # Preserve the independently recognized predicate after the name. The
    # earlier ASR prefix can be an artifact of the cut, not owned speech.
    words=original.split();tail=' '.join(words[-3:])
    return (len(signature(tail))>=6 and signature(text).endswith(signature(tail))
            and .45*len(original)<=len(text)<=1.5*len(original)
            and SequenceMatcher(None,signature(original),signature(text),autojunk=False).ratio()>=.5)
