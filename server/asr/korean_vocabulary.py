"""Small public terminology candidates, confirmed by a new decode of owned PCM.

Only names/ordinary words occur here, never clip transcripts or replacement
sentences. User vocabulary takes precedence at the recognition call site.
"""
import re
import math
import unicodedata
from difflib import SequenceMatcher
from server.translation.translation_dialogue import _distance

# Product spelling: https://gillette.com/en-us/products/gillette-labs/
# Korean transliteration: 질레트 랩스. Domain cue prevents hints in other topics.
PRODUCTS=(('질레트 랩스','면도'),)
_PARTICLES=('이라는','이라고','이랑','으로','부터','까지','랑','이','가','을','를','은','는','도','의','에','만','로','와','과','')


def shaving_cue(text):
    return bool(re.search(r'(?<![가-힣])(?:면도(?:기)?|수염)(?=\s|[이가을를은는도의에로와과만]|날|부터|까지|[.!?,]|$)',text))


def name_occurrences(text,term,*,near=True):
    """Return complete public-name token spans as (start, end, exact).

    These are nominations only. A name-only repair still needs an independent
    decode of the same PCM, complete clocks and one-to-one context anchors.
    """
    compact=lambda value:re.sub(r'\s','',value)
    spec=next((name for name,_ in PRODUCTS if compact(term)in (compact(name),name.split()[0])),None)
    if spec is None:return ()
    target=compact(term);brand=spec.split()[0];tokens=list(re.finditer(r'[가-힣]+',text));found=[]
    initial=lambda char:(ord(char)-0xAC00)//588
    # A standalone noun must retain its consonant skeleton, allowing the
    # ordinary aspirated/plain stop confusions. This excludes e.g. 질려서.
    stop_groups={0:0,15:0,3:3,16:3,7:7,17:7,12:12,14:12}
    def skeleton(value):return tuple(stop_groups.get(initial(c),initial(c))for c in value)
    for i,first in enumerate(tokens):
        options=[]
        for width in ((1,)if target==brand else(1,2,3)):
            if i+width>len(tokens):continue
            last=tokens[i+width-1]
            if any(text[a.end():b.start()].strip()for a,b in zip(tokens[i:i+width],tokens[i+1:i+width])):continue
            for suffix in _PARTICLES:
                if suffix and (not last.group().endswith(suffix)or len(last.group())<=len(suffix)):continue
                end=last.end()-len(suffix);value=compact(text[first.start():end])
                exact=value==target
                if exact:options.append((0,0,first.start(),end,True));continue
                if not near or not value.startswith(('질','지')):continue
                if any(cue in value for cue in ('면도','수염')):continue
                if target==brand:
                    if len(value)!=len(target) or skeleton(value)!=skeleton(target):continue
                    limit=.43
                else:
                    if not len(target)-1<=len(value)<=len(target)+1:continue
                    limit=.5
                a,b=unicodedata.normalize('NFD',target),unicodedata.normalize('NFD',value)
                distance=_distance(a,b)/max(len(a),len(b))
                if distance<=limit:options.append((distance,abs(len(value)-len(target)),first.start(),end,False))
        if options:
            best=min(options,key=lambda item:(item[0],item[1],item[3]-item[2]))
            found.append(best)
    selected=[]
    for _,_,begin,end,exact in sorted(found,key=lambda item:(item[2],item[0],item[1])):
        if selected and begin<selected[-1][1]:continue
        selected.append((begin,end,exact))
    return tuple(selected)

def repeated_term_spans(text,term):
    """Nominate a near repeat, never rewrite it without a new audio decode.

    A complete earlier brand and shaving context are required. Only a single
    jamo difference in a complete brand token (plus a particle) is considered;
    substrings inside ordinary words are not evidence of another mention.
    """
    for name,domain in PRODUCTS:
        brand=name.split()[0]
        if term!=brand or not any(cue in text for cue in (domain,'수염')):continue
        exact=False;spans=[]
        for match in re.finditer(r'(?<![가-힣])[가-힣]+',text):
            token=match.group();part=token[:len(brand)];suffix=token[len(brand):]
            if suffix not in ('','이','가','을','를','은','는','도','의','에','만','부터','까지','로','으로','와','과','랑','이랑'):continue
            if part==brand:exact=True
            elif (len(part)==len(brand) and part[0]==brand[0]
                  and _distance(unicodedata.normalize('NFD',brand),unicodedata.normalize('NFD',part))==1):
                spans.append((match.start(),match.start()+len(brand)))
        if exact:return tuple(spans)
    return ()


def repeated_repair_spans(original,text,term):
    """Return repaired result spans only when every other lexical unit survives."""
    from .qwen_sentences import lexical,signature
    spans=repeated_term_spans(original,term)
    if not spans:return None
    expected=original;repaired=[];shift=0
    for begin,end in spans:
        repaired.append((begin+shift,begin+shift+len(term)))
        shift+=len(term)-(end-begin)
    for begin,end in reversed(spans):expected=expected[:begin]+term+expected[end:]
    if signature(expected)!=signature(text):return None
    positions=[]
    for i,char in enumerate(text):positions.extend([i]*len(lexical(char)))
    return tuple((positions[len(lexical(expected[:begin]))],
                  positions[len(lexical(expected[:end]))-1]+1)for begin,end in repaired)


def aligned_term_spans(result,spans,frames,*,left_s=0):
    """Require clocks for each nominated occurrence, not an earlier exact name."""
    a=result.get('sentence_alignment');text=result.get('text','')
    if (not isinstance(a,dict) or a.get('text')!=text or a.get('audio_frames')!=frames
            or not isinstance(frames,int) or isinstance(frames,bool) or frames<=0
            or a.get('aligned_prefix_chars')is not None):return False
    pieces=a.get('pieces',[])
    if not isinstance(pieces,list) or not pieces:return False
    try:
        for piece in pieces:
            begin,end=piece['start_char'],piece['end_char'];start,stop=piece['start_s'],piece['end_s']
            if (not isinstance(begin,int) or not isinstance(end,int) or not 0<=begin<end<=len(text)
                    or not math.isfinite(start) or not math.isfinite(stop)
                    or not 0<=start<=stop<=frames/16000+.02):return False
        for begin,end in spans:
            units=[p for p in pieces if p['start_char']<end and p['end_char']>begin]
            if not units:return False
            if any(char.isalnum() and not any(p['start_char']<=i<p['end_char'] for p in units)
                   for i,char in enumerate(text[begin:end],begin)):return False
            start=min(p['start_s']for p in units);stop=max(p['end_s']for p in units)
            if stop<=start or stop<left_s+.04 or (start+stop)/2<left_s-.08:return False
    except (KeyError,TypeError,ValueError):return False
    return True

def retry_terms(text, draft=""):
    compact=re.sub(r'[^가-힣]','',text)
    if any(word in text or word in draft for word in ('면도','질레트','수염')) and re.search(r'수(?:영|업|험)\s*날',text):
        return ['면도','수염'],'수염'
    for name,domain in PRODUCTS:
        brand=name.split()[0]
        if repeated_term_spans(text,brand):return [brand],brand
        term=name.replace(' ','')
        if domain in text and term not in compact:
            target=unicodedata.normalize('NFD',term)
            for word in re.findall('[가-힣 ]+',text):
                word=word.replace(' ','')
                for size in (len(term)-1,len(term),len(term)+1):
                    for start in range(len(word)-size+1):
                        part=word[start:start+size]
                        if not part.startswith(('질','지')):continue
                        value=unicodedata.normalize('NFD',part)
                        if _distance(target,value)/max(len(target),len(value))<=.5:
                            return [name,domain],term
        if shaving_cue(text) and any(not exact for _,_,exact in name_occurrences(text,brand)):
            return [brand],brand
        # An earlier preview nominates a spelling only. Re-hear it in this PCM.
        brand=name.split()[0]
        if brand in draft and brand not in text:
            target=unicodedata.normalize('NFD',brand)
            for token in re.findall('[가-힣]+',text):
                for start in range(len(token)-len(brand)+1):
                    part=unicodedata.normalize('NFD',token[start:start+len(brand)])
                    if _distance(target,part)/max(len(target),len(part))<=.43:
                        return [brand],brand
    if '프로그램'in draft and '프로그램'not in text:
        target=unicodedata.normalize('NFD','프로그램')
        for token in re.findall('[가-힣]+',text):
            for size in (3,4,5):
                for start in range(len(token)-size+1):
                    part=unicodedata.normalize('NFD',token[start:start+size])
                    if _distance(target,part)/max(len(target),len(part))<=.5:
                        return ['프로그램'],'프로그램'
    return [],None

def preserves_public_names(original,text):
    """Apply refinement's existing proper-name spelling veto to word retries.

    This only rejects a candidate that loses an existing public spelling;
    it neither nominates a name nor changes either source hypothesis.
    """
    compact=lambda value:re.sub(r'\s','',value)
    before,after=compact(original),compact(text)
    return all(compact(term)not in before or compact(term)in after
               for name,_ in PRODUCTS for term in (name,name.split()[0]))


def accept_retry(original,result,term,*,owned_frames=None):
    from .korean_refinement import negative,numbers
    text=result.get('text','')
    if (result.get('type')!='result' or not result.get('reliable') or result.get('language')!='ko'
            or result.get('repetition_rejected') or result.get('decode_cap_reached')):return False
    if not preserves_public_names(original,text):return False
    if repeated_term_spans(original,term):
        spans=repeated_repair_spans(original,text,term)
        return bool(spans and aligned_term_spans(result,spans,owned_frames))
    clean=lambda value:re.sub(r'[^가-힣0-9]','',value)
    return (term in clean(text) and numbers(original)==numbers(text)
            and negative(original)==negative(text)
            and .65*len(original)<=len(text)<=1.45*len(original)
            and SequenceMatcher(None,clean(original),clean(text),autojunk=False).ratio()>=.62)


def canonical_spelling(result,term):
    """Official spelling of a name just heard in a targeted audio re-decode.

    질렛 is the same Gillette loanword without the Korean epenthetic 으.
    This is never applied to arbitrary source or a different reference term.
    """
    if '질레트'not in term or not result.get('reliable')or result.get('language')!='ko':return result
    value=result.get('text','')
    def replace(match):
        suffix=match[1]or ''
        return '질레트'+{'이라는':'라는','이라고':'라고','이랑':'랑','으로':'로','이':'가','을':'를','은':'는','과':'와'}.get(suffix,suffix)
    text=re.sub(r'(?<![가-힣])질렛(이라는|이라고|이랑|으로|이|을|은|과)?(?=랩스|[\s.,!?]|$|의|에|도|만|부터|까지)',replace,value)
    if text==value:return result
    return {**{k:v for k,v in result.items()if k!='sentence_alignment'},'text':text,'name_spelling_refined':True}
