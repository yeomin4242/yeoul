"""Agree on a sentence's PCM boundary without inventing word confidence scores."""
import math
import re
import unicodedata

from server.pipeline.caption_turns import _reading_units, _sentence_end
from .korean_clauses import closed_predicate,ambiguous_comparison
from .english_clauses import transition
from .english_idioms import sense

RATE = 16000
ALIGNED_LANGUAGES = {'ko', 'en', 'ru'}
VOCATIVE = r'(?:(?:[Oo]h|[Aa]h)[,!]?\s+)?([Hh]ello|[Hh]i|[Hh]ey)[,!]?\s+([A-Z][a-z]{1,23})[.!]'


def lexical(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def signature(text):
    text = unicodedata.normalize('NFKC', text).casefold().replace('’', "'").replace('−', '-')
    # Preserve signs, decimal points and contractions when comparing hypotheses.
    return ''.join(c for i,c in enumerate(text) if c.isalnum() or c in "+-'%"
                   or c in '.:/' and i > 0 and i+1 < len(text) and text[i-1].isdigit() and text[i+1].isdigit())


def _brief_completed(text):
    """Closed short greetings/predicates, not arbitrary two-word fragments."""
    if not _sentence_end(text) or not 2 <= len(text.split()) <= 4:return False
    value=text.casefold().replace('’',"'")
    if re.match(r'^(?:hello|hi|hey|thanks|thank)\b|^good\s+(?:morning|afternoon|evening)\b',value):return True
    if re.fullmatch(r'(?:much|far|even|slightly)\s+(?:better|worse|milder|stronger|weaker|faster|slower|easier|harder|safer|closer|further|lower|higher|larger|smaller|older|newer|warmer|colder|cheaper|softer|tougher)[.!?]',value):return True
    if sense(text) is not None:return True
    words=re.findall(r"[a-z]+(?:'[a-z]+)?",value)
    if (len(words)==3 and words[0] in {'i','you','we','they','he','she','it'}
            and words[-1] in {'me','you','him','her','it','us','them'}
            and words[1] not in {'and','or','but','to','of','for','with','from','at','in','on','always','never'}):return True
    return bool(len(words)==2 and re.match(r"^(?:i|you|we|they|he|she|it)'(?:m|re|s|ve|d|ll)\b",value)
                and words[-1] not in {'not','no','so','very','a','the','to','of','is','are','be','been','have','has','had'})


def _brief_korean(text):
    # A Korean inflected word can be a full sentence. Nominal punctuation and
    # attributives do not qualify; independent word clocks are still required.
    return bool(1<=len(text.split())<=2 and _reading_units(text)>=4
                and closed_predicate(text.rstrip(',，')))


def candidates(text, language, *, aligned_continuation=False):
    if language not in ALIGNED_LANGUAGES:return []
    result = []
    for match in re.finditer(r'\S+(?:\s+|$)', text):
        end = match.start() + len(match.group().rstrip())
        prefix = text[:end].strip()
        if (language=='en' and re.match(r'^(?:much|far|even|slightly)\b',prefix,re.I)
                and re.search(r'\b(?:than|as|to|of|with|from|for)[.!?]$',prefix,re.I)):continue
        if (language=='en' and re.search(
                r'\b(?:until|of|with|from|into|onto|during|between|without|within|regarding|which|whom|whose|because|while|although|though|unless|if|whether|and|or|but|the|a|an|my|our|their|your|its|hundred|thousand|million|billion)\.$',
                prefix, re.I)):
            # Do not cut mid-phrase on a spurious period after a dangling function word or number scale.
            continue
        if (language=='en' and re.fullmatch(VOCATIVE,prefix) and re.match(
                r'(?:good|nice|great|lovely)(?:[.!]?$|\s+to(?:[.!]?$|\s+(?:see|meet)\b))',text[end:].lstrip(),re.I)):
            # "Hello, Alex. Good to see you again" is one greeting. Cutting
            # the vocative alone can leave a tiny following greeting fragment.
            continue
        brief=(language=='en' and _reading_units(prefix)>=4 and _brief_completed(prefix)
               or language=='ko' and _brief_korean(prefix))
        if (_reading_units(prefix) < 8 or len(prefix.split()) < 3) and not brief:continue
        complete = _sentence_end(prefix)
        if language == 'en':complete = complete or transition(prefix, text[end:],aligned_continuation=aligned_continuation)
        if language == 'ru' and re.search(r'\b[А-Яа-яЁё]\.$', prefix):complete = False
        if language == 'ko':
            # Qwen inserts periods on nouns/attributives too ("똑같은.").
            # Punctuation alone cannot detach a following negative predicate.
            # A model's comma after a finite conversational ending does not
            # make that predicate incomplete. Clocks still have to agree.
            finite=closed_predicate(prefix.rstrip(',，'))
            nominal=bool(re.search(r'[가-힣]{2,}(?:은|는|을|를|의|에서|으로|라고)[.!?]?$' ,prefix))
            dangling=bool(re.search(r'(?:그래서|그러니까|그러면|그리고|그런데|하지만|따라서|이렇게|그렇게|저렇게|왜냐하면)[.!?]?$' ,prefix))
            same_noun=bool(re.search(r'(?:다|모두|전부)\s*똑같은\b',prefix))
            complete = (complete and not(nominal or same_noun or dangling)) or finite or bool(re.search(r'(?:이며|으며|했고|됐고|였고|이고)[,，;.!?]?$' ,prefix))
        if complete:result.append(end)
    return result


def snapshot(text, items, frames, *, allow_partial=False):
    """Map the aligner's cleaned units back onto the exact generated text."""
    positions = []
    letters = []
    for index,char in enumerate(text):
        for value in unicodedata.normalize('NFKC', char).casefold():
            if value.isalnum():letters.append(value);positions.append(index)
    plain = ''.join(letters)
    cursor = 0
    pieces = []
    last_start = 0.
    try:
        for item in items:
            value = lexical(item.text)
            if not value:continue
            if plain[cursor:cursor+len(value)] != value:return None
            a,b = float(item.start_time),float(item.end_time)
            if not all(math.isfinite(x) for x in (a,b)) or not 0 <= a <= b or a < last_start-.02:return None
            if b>frames/RATE+.02:
                # A trailing draft can extend beyond the available PCM. Keep
                # only clocks already proven inside it; never clip a time or
                # remove words from the generated source.
                if allow_partial and len(pieces)>=3:
                    return {'text':text,'audio_frames':frames,'pieces':pieces,
                            'aligned_prefix_chars':pieces[-1]['end_char']}
                return None
            pieces.append({'start_char':positions[cursor], 'end_char':positions[cursor+len(value)-1]+1,
                           'start_s':a, 'end_s':b})
            cursor += len(value);last_start = a
    except (AttributeError, IndexError, TypeError, ValueError):return None
    if not pieces or cursor != len(plain):return None
    return {'text':text, 'audio_frames':frames, 'pieces':pieces}


def _edge(alignment, char_end):
    prefix = alignment['text'][:char_end]
    last = next((i for i in range(len(prefix)-1,-1,-1) if prefix[i].isalnum()), None)
    if last is None:return None
    for index,piece in enumerate(alignment['pieces']):
        if piece['start_char'] <= last < piece['end_char']:
            if piece['end_char'] > char_end:return None
            following = alignment['pieces'][index+1:]
            duration = piece['end_s']-piece['start_s']
            if duration < .04:
                # The aligner sometimes gives a final copula a zero-length
                # span. Bracket it with real surrounding units, using the next
                # word's start, rather than deleting the word or its audio.
                unit = lexical(alignment['text'][piece['start_char']:piece['end_char']])
                if unit not in ('is','are','was','were') or index == 0 or not following:return None
                before = alignment['pieces'][index-1];after = following[0]
                if not (.08 <= before['end_s']-before['start_s'] <= 1.5
                        and .08 <= after['end_s']-after['start_s'] <= 1.5
                        and .04 <= after['start_s']-before['end_s'] <= .35
                        and before['end_s']-.02 <= piece['start_s'] <= piece['end_s'] <= after['start_s']):return None
                edge = {**piece,'start_s':before['end_s'],'end_s':after['start_s'],
                        'following_anchor':lexical(alignment['text'][after['start_char']:after['end_char']])}
                return edge, after['start_s']
            if duration > 1.5:return None
            if following and following[0]['start_s'] < piece['end_s']-.02:return None
            return piece, following[0]['start_s'] if following else None
    return None


def tail(alignment, text, offset_frames):
    """Keep an existing observation of the exact tail, rebased to its PCM."""
    if not isinstance(alignment,dict) or not text:return None
    try:
        original = alignment['text']
        frames = alignment['audio_frames']-offset_frames
        if not 0 < offset_frames < alignment['audio_frames'] or not original.endswith(text):return None
        char_offset = len(original)-len(text)
        if any(p['end_char'] <= char_offset and p['end_s'] > offset_frames/RATE+1/RATE
               for p in alignment['pieces']):return None
        kept = [p for p in alignment['pieces'] if p['end_char'] > char_offset]
        if not kept or any(p['start_char'] < char_offset for p in kept):return None
        if lexical(text) != ''.join(lexical(original[p['start_char']:p['end_char']]) for p in kept):return None
        pieces = []
        for p in kept:
            a,b = p['start_s']-offset_frames/RATE,p['end_s']-offset_frames/RATE
            # One PCM sample of rounding is allowed; never trim a real word
            # crossing the cut or extend a clock beyond the observed audio.
            if not -1/RATE-1e-9 <= a <= b <= frames/RATE+.02:return None
            pieces.append({**p,'start_char':p['start_char']-char_offset,'end_char':p['end_char']-char_offset,
                           'start_s':max(0.,a),'end_s':max(0.,b)})
        return {'text':text,'audio_frames':frames,'pieces':pieces}
    except (KeyError,TypeError,ValueError):return None


def timed_tail(alignment,cut_frames):
    """Preserve a fully observed, whole-word tail as a nomination only.

    The caller owns the frozen PCM/span. This helper neither confirms its
    language nor promotes old words to final source. Fresh proof and final ASR
    remain mandatory. Only tail()'s one-sample cut-rounding tolerance applies.
    """
    if not isinstance(alignment,dict) or type(cut_frames)is not int:return None
    text=alignment.get('text');frames=alignment.get('audio_frames')
    if (type(frames)is not int or not 0<cut_frames<frames<=20*RATE
            or not _complete_probe_alignment(alignment,text,frames)):return None
    cut_s=cut_frames/RATE;epsilon=1/RATE+1e-9;pieces=alignment['pieces']
    # Input scope is exact. An aligner's trailing overrun is not owned audio.
    if any(p['end_s']>frames/RATE+1e-9 for p in pieces):return None
    # A zero-clock unit on the cut cannot be assigned to either owner safely.
    if any(abs(p['start_s']-cut_s)<=epsilon and abs(p['end_s']-cut_s)<=epsilon for p in pieces):return None
    first=next((i for i,p in enumerate(pieces)if p['end_s']>cut_s+epsilon),None)
    if first is None:return None
    kept=pieces[first:]
    if (any(p['start_s']<cut_s-epsilon for p in kept)
            or not any(p['end_s']>p['start_s']for p in kept)):return None
    begin=kept[0]['start_char']
    token=next((m for m in re.finditer(r'\S+',text)if m.start()<=begin<m.end()),None)
    if token is None or lexical(text[token.start():begin]):return None
    # Include signs, decimal punctuation and opening marks belonging to the
    # complete token. Never split a lexical word at a subword alignment unit.
    value=tail(alignment,text[token.start():],cut_frames)
    if value is None or not _complete_probe_alignment(value,value['text'],value['audio_frames']):return None
    return value


def _short_clock(alignment, index, previous=None, old_index=None):
    """A short full sentence needs real interior clocks, not padding to 1.2s."""
    def units(value, stop):
        return [(lexical(value['text'][p['start_char']:p['end_char']]),p)
                for p in value['pieces'] if p['end_char']<=stop]
    now=units(alignment,index)
    anchors={word for word,p in now if .04<=p['end_s']-p['start_s']<=1.5}
    if len(anchors)<3 or sum(p['end_s']-p['start_s'] for _,p in now)<.5:return False
    if previous is not None:
        old=units(previous,old_index)
        if [w for w,_ in now]!=[w for w,_ in old]:return False
        if not _short_clock(previous,old_index):return False
        if any(abs(a[key]-b[key])>.16+1e-9
               for (_,a),(_,b) in zip(now,old) for key in ('start_s','end_s')):return False
    return True


def brief_korean_clock(alignment,index):
    """A brief closed predicate must have complete positive real word clocks."""
    if not isinstance(alignment,dict):return False
    try:
        text=alignment['text'][:index]
        if not _brief_korean(text):return False
        last=re.search(r'([가-힣]+)[.!?,，]*\s*$',text)
        if last is None:return False
        pieces=[p for p in alignment['pieces'] if p['start_char']<last.end(1) and p['end_char']>last.start(1)]
        if (not pieces or pieces[0]['start_char']!=last.start(1)
                or pieces[-1]['end_char']!=last.end(1)):return False
        if any(p['start_char']<last.start(1) or p['end_char']>last.end(1)
               or not all(isinstance(p[key],(int,float)) and not isinstance(p[key],bool)
                          and math.isfinite(p[key]) for key in ('start_s','end_s'))
               or not 0<=p['start_s']<p['end_s']<=alignment['audio_frames']/RATE+.02
               or not .04-1e-9<=p['end_s']-p['start_s']<=1.5 for p in pieces):return False
        return max(p['end_s']for p in pieces)-min(p['start_s']for p in pieces)<=1.5
    except (KeyError,TypeError,ValueError,IndexError):return False


def _brief_signature(text):
    value=signature(text)
    return value[:-1] if value.endswith('요') else value


def _brief_korean_candidate(current,previous,index,old_indices):
    """Corroborate only terminal politeness variation; never rewrite text."""
    if not brief_korean_clock(current,index):return None
    edge=_edge(current,index)
    if edge is None:return None
    key=_brief_signature(current['text'][:index])
    for old_index in old_indices:
        if not brief_korean_clock(previous,old_index):continue
        if key!=_brief_signature(previous['text'][:old_index]):continue
        old=_edge(previous,old_index)
        if old is not None and abs(edge[0]['end_s']-old[0]['end_s'])<=.12+1e-9:return old_index
    return None


def allows_short_korean_probe(observed,proposed):
    """Recheck a producer's sub-1.2-second proposal against actual brief clocks."""
    if not isinstance(observed,dict) or not isinstance(proposed,dict):return False
    frames=proposed.get('word_end_frames')
    if type(frames) is not int or not .6*RATE<=frames<1.2*RATE:return False
    try:
        for index in candidates(observed['text'],'ko'):
            if signature(observed['text'][:index])!=proposed.get('key'):continue
            edge=_edge(observed,index)
            if edge and round(edge[0]['end_s']*RATE)==frames and brief_korean_clock(observed,index):return True
    except (KeyError,TypeError,ValueError,IndexError):pass
    return False


def probe_candidate(alignment, language, available_frames, attempted='', *, attempted_end=0):
    """Use bounded original PCM to verify a pending leading clause once."""
    if not isinstance(alignment,dict):return None
    try:
        frames=alignment['audio_frames']
        if available_frames-frames < round(.24*RATE):return None
        for index in candidates(alignment['text'],language):
            key=signature(alignment['text'][:index])
            # Failed shorter prefixes must not block a later full sentence or
            # alternate with it forever. Only advance along this hypothesis.
            if attempted.startswith(key):continue
            edge=_edge(alignment,index)
            brief=(language=='en' and _brief_completed(alignment['text'][:index])
                   or language=='ko' and _brief_korean(alignment['text'][:index]))
            if edge is None or edge[0]['end_s']<.6:continue
            if attempted_end and round(edge[0]['end_s']*RATE)<=attempted_end+round(.12*RATE):continue
            if edge[0]['end_s']<1.2 and not (brief or _short_clock(alignment,index)):continue
            if available_frames/RATE-edge[0]['end_s']<1-2/RATE-1e-9:continue
            # A punctuation mark at the audio edge is not a boundary. The
            # original observation needs context; the new probe adds >=450ms.
            if edge[1] is None and frames/RATE-edge[0]['end_s']<.1:continue
            probe_frames=math.ceil((edge[0]['end_s']+.45)*RATE)
            if abs(probe_frames-frames)<round(.24*RATE):probe_frames=frames+round(.24*RATE)
            if probe_frames>available_frames:continue
            return {'key':key,'frames':probe_frames,'word_end_frames':round(edge[0]['end_s']*RATE)}
    except (KeyError,TypeError,ValueError):pass
    return None


def _complete_probe_alignment(observed,text,frames):
    """Check complete exact-source coverage, including words before a cut."""
    if (not isinstance(observed,dict) or not isinstance(text,str) or not text.strip()
            or len(text)>4096 or observed.get('text')!=text or type(frames)is not int or frames<=0
            or observed.get('audio_frames')!=frames or observed.get('aligned_prefix_chars')is not None):return False
    pieces=observed.get('pieces')
    if not isinstance(pieces,list) or not pieces:return False
    end_char=0;last_start=0.
    try:
        for piece in pieces:
            x,y=piece['start_char'],piece['end_char'];a,b=piece['start_s'],piece['end_s']
            if (type(x)is not int or type(y)is not int or not end_char<=x<y<=len(text)
                    or lexical(text[end_char:x])):return False
            if (any(isinstance(t,bool) or not isinstance(t,(int,float)) or not math.isfinite(t)for t in (a,b))
                    or not 0<=a<=b<=frames/RATE+.02 or a<last_start-.02):return False
            end_char=y;last_start=a
        return not lexical(text[end_char:])
    except (KeyError,TypeError,ValueError,IndexError):return False


def inherited_korean_probe(observed,text,available_frames):
    """Nominate two fresh auto-LID heads from an inherited, owned Korean draft.

    This does not confirm a child's language or words. Callers must retain
    independent speech activity and revalidate both actual head results with
    confirmed_probe_pair before splitting; every final still owns a fresh ASR.
    """
    if (not isinstance(observed,dict) or not isinstance(text,str) or not text.strip()
            or len(text)>4096 or observed.get('text')!=text
            or type(available_frames)is not int or not 2.4*RATE<=available_frames<=20*RATE):return None
    frames=observed.get('audio_frames')
    if (type(frames)is not int or not 0<frames<=available_frames
            or not _complete_probe_alignment(observed,text,frames)):return None
    # An inherited tail is rebased by tail() to this child's unchanged PCM.
    # Validate that exact source/clock coverage before suppressing onset ASR.
    try:
        proposed=probe_candidate(observed,'ko',available_frames)
        if proposed is None:return None
        edge=proposed['word_end_frames']
        if not (1.2*RATE<=edge<=3*RATE or allows_short_korean_probe(observed,proposed)):return None
        if edge+round(.36*RATE)>available_frames:return None
        return proposed
    except (KeyError,TypeError,ValueError,IndexError):return None


def confirmed_inherited_korean(first,second,observed,text,owner_frames,start):
    """Validate actual unhinted auto-LID results before a prefix-only cut.

    PCM, auto-LID options, independent VAD and immutable request ownership remain
    the caller's responsibility; result metadata alone cannot prove provenance.
    """
    if type(start)is not int or start<0:return None
    proposed=inherited_korean_probe(observed,text,owner_frames)
    if proposed is None:return None
    for result,offset in ((first,.12),(second,.36)):
        frames=proposed['word_end_frames']+round(offset*RATE)
        if (not isinstance(result,dict) or result.get('type')!='result'
                or result.get('language')!='ko' or result.get('reliable')is not True
                or type(result.get('audio_prefix_frames'))is not int or result['audio_prefix_frames']!=frames
                or any(result.get(k)for k in ('decode_cap_reached','truncated','repetition_rejected',
                                             'repetition_suspected','vocabulary','hints','korean_refine'))
                or not _complete_probe_alignment(result.get('sentence_alignment'),result.get('text'),frames)):return None
    return confirmed_probe_pair(first['sentence_alignment'],second['sentence_alignment'],observed,
                                'ko',start,start+owner_frames)


def verified_probe(alignment, observed, language, start, available_end, *, tight=False):
    """Two different real windows can corroborate a bounded prefix probe."""
    if not isinstance(alignment,dict) or not isinstance(observed,dict):return None
    try:
        shorter,longer=sorted((alignment,observed),key=lambda a:a['audio_frames'])
        if longer['audio_frames']>available_end-start:return None
        cut=boundary(longer,shorter,language,start,start+longer['audio_frames'],available_end, tight=tight)
        return {**cut,'remainder':''} if cut else None
    except (KeyError,TypeError,ValueError):return None


def allows_probe_confirmation(observed, language):
    return language=='ko' or bool(language=='en' and isinstance(observed,dict)
        and re.match(VOCATIVE+r'\s+(?:[Gg]ood|[Nn]ice|[Gg]reat|[Ll]ovely)\s+to\s+(?:see|meet)\b',observed.get('text','')))


def confirmed_probe_pair(first, second, observed, language, start, available_end, attempted='', *, attempted_end=0):
    """Bounded decodes can verify a volatile long Korean clause or greeting."""
    if not allows_probe_confirmation(observed,language) or available_end-start<(2.4 if language=='ko'else 6)*RATE:return None
    if not isinstance(first,dict) or not isinstance(second,dict):return None
    proposed=probe_candidate(observed,language,available_end-start,attempted,attempted_end=attempted_end)
    if proposed is None:return None
    short=language=='ko' and allows_short_korean_probe(observed,proposed)
    if proposed['word_end_frames']<(1.2 if language=='ko'else 3)*RATE and not short:return None
    if short:
        key=_brief_signature(proposed['key'])
        if not all(any(_brief_signature(a['text'][:index])==key and brief_korean_clock(a,index)
                       for index in candidates(a['text'],'ko'))for a in (first,second)):return None
    frames={proposed['frames']+round(offset*RATE) for offset in (0,.32,.64)}
    tight_frames={proposed['word_end_frames']+round(offset*RATE)for offset in (.12,.36)}
    tight=(language=='ko' and proposed['word_end_frames']<=3*RATE
           and {first.get('audio_frames'),second.get('audio_frames')}==tight_frames)
    if not tight and (first.get('audio_frames')not in frames or second.get('audio_frames')not in frames):return None
    cut=verified_probe(first,second,language,start,available_end,tight=tight)
    if cut is None or abs(cut['sample']-start-proposed['word_end_frames'])>round(.22*RATE):return None
    return cut


def _continued_clock(current, previous, index, old_index):
    """A still-growing following clause must already have a real agreed onset."""
    def onset(alignment,offset):
        piece=next((p for p in alignment['pieces'] if p['start_char']>=offset),None)
        if piece is None or not .08<=piece['end_s']-piece['start_s']<=1.5:return None
        word=lexical(alignment['text'][piece['start_char']:piece['end_char']])
        if word not in ('because','although','whereas'):return None
        return word,piece['start_s'],piece['end_s']
    a,b=onset(current,index),onset(previous,old_index)
    if not a or not b or a[0]!=b[0] or abs(a[1]-b[1])>.12:return False
    # Its onset protects the cut; its growing tail belongs to the next caption.
    # Allow three 80ms aligner steps for that tail, while the owned final word
    # still needs the original strict start/end agreement below.
    return abs(a[2]-b[2])<=.24+1e-9


def _vocative_candidate(current, previous, index, old_indices):
    """A varying name nominates PCM only; fresh final ASR still owns its words."""
    from server.pipeline.live_clauses import _sensitive_opening
    def parse(alignment,stop):
        text=alignment['text'][:stop].strip()
        if not text.isascii():return None
        match=re.fullmatch(VOCATIVE+r'\s+(.+)',text)
        if not match or _sensitive_opening(match[2]):return None
        name=next((p for p in alignment['pieces'] if p['start_char']==match.start(2) and p['end_char']==match.end(2)),None)
        body=[p for p in alignment['pieces'] if match.start(3)<=p['start_char'] and p['end_char']<=stop]
        if not name or not .04<=name['end_s']-name['start_s']<=3 or not 4<=len(body)<=12:return None
        words=[lexical(alignment['text'][p['start_char']:p['end_char']]) for p in body]
        return match[1].casefold(),signature(match[3]),name,body,words
    now=parse(current,index)
    if now is None:return None
    for old_index in old_indices:
        old=parse(previous,old_index)
        if old is None or now[:2]!=old[:2] or now[4]!=old[4]:continue
        pairs=[(now[2],old[2]),*zip(now[3],old[3])]
        if any(abs(a[key]-b[key])>.16+1e-9 for a,b in pairs for key in ('start_s','end_s')):continue
        anchors=set();valid=True
        for word,a,b in zip(now[4],now[3],old[3]):
            lengths=[p['end_s']-p['start_s'] for p in (a,b)]
            if any(not 0<=d<=1.5 for d in lengths) or min(lengths)<.04 and word not in ('to','you','a','the','and','of','it'):
                valid=False;break
            if min(lengths)>=.04:anchors.add(word)
        if valid and len(anchors)>=3:return old_index
    return None


def _korean_sensitive_opening(text):
    from server.pipeline.live_clauses import _sensitive_opening
    # Before a case-marked lexical noun, 이 is a demonstrative, not Sino 2.
    # Actual count classifiers and all other sensitive content stay protected.
    units=r'(?:개|명|번|분|초|배|원|시간|가지|장|대|병|잔|년|개월|월|일|살|미터|킬로그램)'
    def demonstrative(match):
        noun=match[1]
        return match[0]if re.fullmatch(units+r'(?:을|를|은|는|이|가|의|에)',noun)else noun
    value=re.sub(r'(?<!\w)이\s+([가-힣]+(?:을|를|은|는|이|가|의|에))(?=\s|$)',demonstrative,text)
    return _sensitive_opening(value)


def _korean_body_candidate(current, previous, index, old_indices):
    """Nominate PCM from agreed predicate clocks, never commit fuzzy text."""
    from server.pipeline.live_clauses import _sensitive_opening
    def parse(alignment,stop,width):
        text=alignment['text'][:stop].strip()
        if not closed_predicate(text.rstrip(',，')):return None
        parts=[p for p in alignment['pieces'] if p['end_char']<=stop]
        # Keep the eight-second body bound with one 80 ms aligner-grid
        # step of slack. Two independently agreed clocks can land at 8.08;
        # this does not relax lexical, polarity or real-anchor checks.
        if not 4<=len(parts)<=24 or parts[-1]['end_s']>8.08+1e-9:return None
        body=parts[-width:];head=alignment['text'][:body[0]['start_char']]
        # Three real predicate units can corroborate a short reply after a
        # volatile opening. Beyond three seconds require more lexical content
        # and eight 80ms alignment steps of real speech within five seconds.
        brief=width==3
        extended=brief and (len(parts)>8 or body[-1]['end_s']>3)
        if extended and (len(parts)>16 or body[-1]['end_s']>5):return None
        # Names/discourse may vary. Numbers, negation and earlier complete
        # sentences may never be silently ignored as a volatile introduction.
        if _korean_sensitive_opening(head) or any(c in head for c in '.!?。？！'):return None
        words=[lexical(alignment['text'][p['start_char']:p['end_char']]) for p in body]
        # Compare colloquial grammatical forms only for clock corroboration;
        # never rewrite either ASR hypothesis or the independently decoded final.
        words=['것' if word=='거' else word[:-1] if word.endswith(('데요','아니잖아요')) else word for word in words]
        if len(set(words))<3 or sum(map(len,words))<(8 if extended else 6 if brief else 10):return None
        durations=[p['end_s']-p['start_s'] for p in body]
        # The quantifier 다 may receive one zero-length aligner unit. Keep it
        # in the exact lexical comparison; require three other real anchors.
        if any(not 0<=d<=1.5 or d<.04 and word!='다' for word,d in zip(words,durations)):return None
        if sum(d>=.04 for d in durations)<3 or sum(durations)<(.64 if extended else .5 if brief else .8):return None
        return words,body
    for width in (4,3):
        now=parse(current,index,width)
        if now is None:continue
        for old_index in old_indices:
            old=parse(previous,old_index,width)
            if old is None or now[0]!=old[0]:continue
            if all(abs(a[key]-b[key])<=.16+1e-9
                   for a,b in zip(now[1],old[1]) for key in ('start_s','end_s')):return old_index
    return None


def _english_intro_candidate(current,previous,index,old_indices):
    """A short varying pronoun cannot hold an independently timed predicate."""
    from server.pipeline.live_clauses import _sensitive_opening
    def parse(alignment,stop):
        text=alignment['text'][:stop].strip()
        if not text.isascii() or not _sentence_end(text) or _sensitive_opening(text):return None
        head=re.match(r'(?:(?:but|and|so|well),?\s+)?(?:i|you|we|they|it|he|she)\s+',text,re.I)
        if not head:return None
        body=[p for p in alignment['pieces'] if head.end()<=p['start_char'] and p['end_char']<=stop]
        if not 4<=len(body)<=10 or body[-1]['end_s']>3:return None
        words=[lexical(alignment['text'][p['start_char']:p['end_char']])for p in body]
        anchors=set();duration=0.
        for word,p in zip(words,body):
            length=p['end_s']-p['start_s']
            if not 0<=length<=1.5:return None
            if length<.04 and word not in {'to','be','is','are','was','were','had','have','has','do','does','did','a','the','and','of'}:return None
            if length>=.04:anchors.add(word);duration+=length
        return (words,body) if len(anchors)>=3 and duration>=.5 else None
    now=parse(current,index)
    if now is None:return None
    for old_index in old_indices:
        old=parse(previous,old_index)
        if old is None or now[0]!=old[0]:continue
        if all(abs(a[k]-b[k])<=.16+1e-9 for a,b in zip(now[1],old[1])for k in ('start_s','end_s')):return old_index
    return None


def _english_naming_candidate(current,previous,index,old_indices):
    """A single target-vowel variation may corroborate a question's audio cut.

    Every word must have a complete positive clock in both raw prefixes. The
    four unchanged words and all five word clocks corroborate the boundary;
    neither spelling of the target is a final transcript or a replacement.
    """
    pattern=re.compile(r'What (is|does) ([A-Za-z]{3,24}) in '
        r'(Korean|English|Russian|Vietnamese|Khmer|Bengali)\?',re.I)
    def parse(alignment,stop):
        text=alignment.get('text');frames=alignment.get('audio_frames')
        if (not isinstance(text,str)or not 0<len(text)<=4096
                or type(frames)is not int or frames<=0
                or type(stop)is not int or not 0<stop<=len(text)):return None
        prefix=text[:stop]
        if pattern.fullmatch(prefix)is None:return None
        all_pieces=alignment.get('pieces')
        if not isinstance(all_pieces,list)or not all_pieces:return None
        covered=alignment.get('aligned_prefix_chars')
        if covered is not None and (type(covered)is not int or not 0<covered<=len(text)
                or covered!=all_pieces[-1]['end_char']
                or covered<stop and lexical(text[covered:stop])):return None
        words=list(re.finditer(r'[A-Za-z]+',prefix))
        pieces=[p for p in all_pieces if p['start_char']<stop]
        if len(words)!=5 or len(pieces)!=5:return None
        last=0.
        for word,piece in zip(words,pieces):
            a,b=piece['start_s'],piece['end_s']
            if (type(piece['start_char'])is not int or type(piece['end_char'])is not int
                    or piece['start_char']!=word.start()or piece['end_char']!=word.end()
                    or any(type(t)not in(int,float)or not math.isfinite(t)for t in(a,b))
                    or not 0<=last<=a<b<=frames/RATE
                    or not .04-1e-9<=b-a<=1.5):return None
            last=b
        return [word.group().casefold()for word in words],pieces
    try:
        now=parse(current,index)
        if now is None:return None
        for old_index in old_indices:
            old=parse(previous,old_index)
            if old is None:continue
            a,b=now[0],old[0]
            if a[:2]+a[3:]!=b[:2]+b[3:]or a[2]==b[2]or len(a[2])!=len(b[2]):continue
            changes=[(x,y)for x,y in zip(a[2],b[2])if x!=y]
            if len(changes)!=1 or not all(x in'aeiou'and y in'aeiou'for x,y in changes):continue
            if all(abs(x[k]-y[k])<=.12+1e-9
                   for x,y in zip(now[1],old[1])for k in('start_s','end_s')):return old_index
    except (KeyError,TypeError,ValueError,AttributeError,IndexError):return None
    return None


def _korean_predicate_candidate(current,previous,index,old_indices):
    """Corroborate only a last finite word's first-syllable audio uncertainty.

    The rest of that inflected word and the entire preceding lexical prefix
    must agree. This selects a cut only; final ASR still decides the predicate.
    """
    from .korean_refinement import numbers,negative
    def parse(alignment,stop):
        text=alignment.get('text');frames=alignment.get('audio_frames')
        if (not isinstance(text,str)or not 0<len(text)<=4096 or type(frames)is not int or frames<=0
                or type(stop)is not int or not 0<stop<=len(text)):return None
        prefix=text[:stop]
        if (any(c in prefix for c in '\"\'“”‘’「」『』`?？!！')
                or not closed_predicate(prefix.rstrip(',，'))):return None
        word=re.search(r'([가-힣]{2,})[.!?,，]*$',prefix)
        if word is None:return None
        # Uncertain negative/prohibitive operators cannot borrow phonetic
        # agreement. This is conservative even for ambiguous positive stems.
        if negative(word[1])or word[1].startswith(('몰','마','말')):return None
        anchors={lexical(m.group())for m in re.finditer(r'\S+',prefix[:word.start(1)])if lexical(m.group())}
        if len(anchors)<3:return None
        all_pieces=alignment.get('pieces')
        if not isinstance(all_pieces,list)or not all_pieces:return None
        covered=alignment.get('aligned_prefix_chars')
        if covered is not None and (type(covered)is not int or not 0<covered<=len(text)
                or covered!=all_pieces[-1]['end_char']
                or covered<stop and lexical(text[covered:stop])):return None
        pieces=[p for p in all_pieces if p['start_char']<stop]
        if not 4<=len(pieces)<=24:return None
        last_char=0;last_stop=0.
        for p in pieces:
            x,y=p['start_char'],p['end_char'];a,b=p['start_s'],p['end_s']
            if (type(x)is not int or type(y)is not int or not last_char<=x<y<=stop
                    or lexical(text[last_char:x])or not lexical(text[x:y])
                    or any(type(t)not in(int,float)or not math.isfinite(t)for t in(a,b))
                    or not 0<=last_stop<=a<b<=min(frames/RATE,8.08)
                    or not .04-1e-9<=b-a<=1.5):return None
            last_char=y;last_stop=b
        if lexical(text[last_char:stop]):return None
        return prefix,word,pieces
    def near(a,b):
        # Keep every inflection character after the first syllable unchanged.
        # Do not mistake a later tense/mood edit for stem uncertainty.
        if len(a)!=len(b)or a[1:]!=b[1:]or a[0]==b[0]:return False
        x,y=ord(a[0])-0xAC00,ord(b[0])-0xAC00
        return x%28==y%28 and sum(i!=j for i,j in zip(
            (x//588,(x%588)//28),(y//588,(y%588)//28)))<=2
    try:
        now=parse(current,index)
        if now is None:return None
        for old_index in old_indices:
            old=parse(previous,old_index)
            if old is None:continue
            text,word,pieces=now;prior,old_word,old_pieces=old
            if not near(word[1],old_word[1]):continue
            if (signature(text[:word.start(1)])!=signature(prior[:old_word.start(1)])
                    or numbers(text)!=numbers(prior)or negative(text)!=negative(prior)
                    or ('몰라'in text)!=('몰라'in prior)
                    or ''.join(c for c in text if not(c.isalnum()or c.isspace()))
                       !=''.join(c for c in prior if not(c.isalnum()or c.isspace()))
                    or len(pieces)!=len(old_pieces)):continue
            if all(abs(a[k]-b[k])<=.12+1e-9
                   for a,b in zip(pieces,old_pieces)for k in('start_s','end_s')):return old_index
    except (KeyError,TypeError,ValueError,AttributeError,IndexError):return None
    return None


def boundary(current, previous, language, start, end, available_end, *, tight=False):
    """Two different audio snapshots must agree on both text and end clock."""
    if not isinstance(current,dict) or not isinstance(previous,dict):return None
    try:
        if current['audio_frames'] != end-start or not 0 < previous['audio_frames'] < current['audio_frames']:return None
        if current['audio_frames']-previous['audio_frames'] < round(.24*RATE):return None
        ordinary_now=set(candidates(current['text'],language))
        ordinary_old=set(candidates(previous['text'],language))
        old_candidates = {signature(previous['text'][:i]):i for i in candidates(previous['text'],language,aligned_continuation=True)}
        for index in candidates(current['text'],language,aligned_continuation=True):
            prefix = current['text'][:index].strip()
            old_index = old_candidates.get(signature(prefix))
            body_agreed=False
            brief_clock_agreed=False
            if old_index is None and language=='en':
                old_index=_vocative_candidate(current,previous,index,old_candidates.values())
                if old_index is None:
                    old_index=_english_intro_candidate(current,previous,index,old_candidates.values())
                    body_agreed=old_index is not None
                if old_index is None:
                    old_index=_english_naming_candidate(current,previous,index,old_candidates.values())
                    body_agreed=old_index is not None
            if old_index is None and language=='ko':
                old_index=_brief_korean_candidate(current,previous,index,old_candidates.values())
                brief_clock_agreed=old_index is not None
            if old_index is None and language=='ko':
                old_index=_korean_body_candidate(current,previous,index,old_candidates.values())
                body_agreed=old_index is not None
            if old_index is None and language=='ko':
                old_index=_korean_predicate_candidate(current,previous,index,old_candidates.values())
                body_agreed=old_index is not None
            if old_index is None:continue
            if (index not in ordinary_now or old_index not in ordinary_old) and not _continued_clock(current,previous,index,old_index):continue
            now = _edge(current,index);old = _edge(previous,old_index)
            if now is None or old is None:continue
            edge,following = now;old_edge,old_following = old
            if ((current.get('aligned_prefix_chars') is not None or previous.get('aligned_prefix_chars') is not None)
                    and following is None and old_following is None):continue
            if edge.get('following_anchor') != old_edge.get('following_anchor'):continue
            tolerance=.16 if language=='ko' and body_agreed else .12
            if abs(edge['end_s']-old_edge['end_s']) > tolerance+1e-9:continue
            if abs(edge['start_s']-old_edge['start_s']) > .16+1e-9:continue
            last = max(edge['end_s'],old_edge['end_s'])
            brief=(language=='en' and _brief_completed(prefix)
                   or language=='ko' and _brief_korean(prefix))
            if last<.6 or last<1.2 and not (brief or _short_clock(current,index,previous,old_index)):continue
            # An owner/sample offset and an 80ms aligner grid can differ by two
            # PCM samples at the 100ms guard. This is rounding, not less context.
            context=1.0 if language=='ko' and ambiguous_comparison(prefix.rstrip(',，')) else .24 if tight and language=='ko' else .4
            if current['audio_frames']/RATE-last < context or previous['audio_frames']/RATE-old_edge['end_s'] < .1-2/RATE-1e-9:continue
            if any(point is not None and last > point+1/RATE for point in (following,old_following)):continue
            # A small real gap may protect the final phoneme. Never cross the
            # next aligned unit, and never promote an aligned transcript as final.
            onsets=[point for point in (following,old_following) if point is not None]
            margin = min(.06, max(0.,min(onsets)-last)/2) if onsets else .06
            cut = start + math.ceil((last+margin)*RATE)
            if any(point is not None and cut-start > point*RATE+1 for point in (following,old_following)):continue
            if not start < cut < end or available_end-cut < round(.4*RATE):continue
            return {'sample':cut, 'text':prefix, 'remainder':current['text'][index:].strip(),
                    'agreed':not body_agreed and not brief_clock_agreed, 'clock_agreed':True, 'qwen_sentence':True,
                    **({'body_clock_agreed':True}if body_agreed else {}),
                    **({'brief_clock_agreed':True}if brief_clock_agreed else {})}
    except (KeyError,TypeError,ValueError,IndexError):return None
    return None
