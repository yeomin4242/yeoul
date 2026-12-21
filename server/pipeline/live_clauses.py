"""Choose an agreed, aligned clause boundary without guessing audio clocks."""
import re
import math
from server.speakers.word_speakers import annotate_words
from .caption_turns import _reading_units,_sentence_end,_word_boundary,_boundary_strength
from server.asr.korean_clauses import closed_predicate as _closed_korean_predicate
RATE=16000

def collapsed_body_cut(text,words,start,end,prior):
    """Independently finalize a strong owner before a stretched-word collapse.

    The prior is not a final transcript. It locates PCM for a new final decode;
    all later PCM remains buffered for the next language/utterance.
    """
    if (not isinstance(prior,dict)or type(prior.get('end'))is not int
            or not start<prior['end']<end or not _closed_korean_predicate(prior.get('text',''))
            or not 8<=_reading_units(prior['text'])<=36
            or _reading_units(text)>=.6*_reading_units(prior['text'])):return None
    try:
        current=annotate_words(text,words,start,end,[])['words']
        old=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        now=[r for r in current if any(c.isalnum()for c in r['text'])]
        before=[(r,w)for r,w in zip(old,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])]
        if not 1<=len(now)<=3 or now[0]['end_sample']-now[0]['start_sample']<2*RATE or len(before)<4:return None
        body=before[-4:];scores=[w['probability']for _,w in body]
        if min(scores)<.4 or sum(scores)/4<.75 or scores[-1]<.7:return None
        if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in body):return None
        cut=body[-1][0]['end_sample']
        if cut-start<1.6*RATE or prior['end']-cut<.1*RATE or end-cut<.8*RATE:return None
        return {'sample':cut,'text':prior['text'].strip(),'remainder':'','agreed':False,'body_agreed':True,'requires_redecode':True}
    except (ValueError,AssertionError,KeyError,TypeError):return None

def tail_alignment(words,text,start,cut,end):
    """Carry an actually decoded tail clock into its cropped audio owner.

    This is one prior observation, never a finalized source. The next decode
    still has to agree with both its words and its shifted audio clocks.
    """
    import math
    if not text or not start<=cut<end:return None
    try:
        if not words or any(not isinstance(w.get('word'),str)for w in words):return None
        offset=(cut-start)/RATE;duration=(end-start)/RATE
        for i in range(len(words)):
            if ''.join(w['word']for w in words[i:]).strip()!=text:continue
            tail=[];last=-1.
            for w in words[i:]:
                a,b,p=w['start_s'],w['end_s'],w['probability']
                if not all(isinstance(v,(int,float))and math.isfinite(v)for v in(a,b,p)):return None
                if not 0<=a<=b<=duration+.05 or a<last-.005 or not 0<=p<=1 or a<offset-.005:return None
                last=a;tail.append({**w,'start_s':max(0.,a-offset),'end_s':max(0.,b-offset)})
            tail[0]['word']=tail[0]['word'].lstrip();tail[-1]['word']=tail[-1]['word'].rstrip()
            if ''.join(w['word']for w in tail)!=text:return None
            return {'text':text,'words':tail,'end':end}
    except (KeyError,TypeError,ValueError):return None
    return None

def completed(text):
    return _sentence_end(text) or _closed_korean_predicate(text) or bool(re.search(r'(?:습니다|합니다|입니다|어요|아요|더라고|니까|같아|해줘|자고|야지|[았었였했왔갔됐]다)[.!?]?$',text.rstrip()))

def prior_tail(prior,start,cut):
    """Crop a prior independent observation without cutting a lexical word."""
    if not isinstance(prior,dict) or not start<cut<prior.get('end',start):return None
    try:
        offset=(cut-start)/RATE;words=prior['words']
        if any(any(c.isalnum()for c in w['word']) and w['start_s']<offset-.005 and w['end_s']>offset+.005 for w in words):return None
        first=next((i for i,w in enumerate(words)if any(c.isalnum()for c in w['word'])and w['start_s']>=offset-.005),None)
        if first is None:return None
        text=''.join(w['word']for w in words[first:]).strip()
        return tail_alignment(words,text,start,cut,prior['end'])
    except (KeyError,TypeError,ValueError):return None

def fast_short_completed(text):
    # Short Korean predicates and complete questions can be whole clauses.
    # Both still require two agreeing word clocks in frontier(); fragments
    # without a sentence ending and short English filler keep the normal limit.
    units=_reading_units(text)
    if not bool(re.search(r'[가-힣]',text)):return False
    return (4<=units<8 and len(text.split())<=2 and bool(re.search(r'(?:습니다|합니다|입니다|어요|아요|더라(?:고(?:요)?)?|니까|같아|해줘|자고|야지|[았었였했왔갔됐]다)[.!?]?$',text.rstrip()))
        or 4<=units<8 and 2<=len(text.split())<=4 and _closed_korean_predicate(text)
        or 4<=units<=12 and len(text.split())<=4 and bool(re.search(r'[았었였했왔갔됐]다[.!?]?$',text.rstrip()))
        or 6<=units<=12 and 2<=len(text.split())<=4 and text.rstrip().endswith('?')
            and not re.search(r'(?:^|\s)(?:그런|이런|저런|어떤|무슨|있는|없는|하는|되는|같은)\?$',text.rstrip())
        or 4<=units<=12 and len(text.split())<=3 and text.rstrip().endswith('!'))

def _attached_korean_tail(text):
    last=text.rstrip()[-1:]
    if not last or not '\uac00'<=last<='\ud7a3':return False
    # Korean attributive forms end in ㄴ/ㄹ; case particles also require the
    # following predicate. Only weak reading-length cuts use this guard.
    return (ord(last)-0xac00)%28 in (4,8) or last in '는를의이가'


def _repeated_clock(prefix,rows,words,lexical,start,end,prior):
    if not isinstance(prior,dict) or not start<prior.get('end',start)<=end:return False
    spoken=''.join(w['text'] for w in rows[:lexical+1])
    if not isinstance(prior.get('text'),str) or not prior['text'].startswith(spoken):return False
    try:
        old=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        old_words=[w for w in prior['words']if w['word']]
        old_prefix='';index=None
        for i,row in enumerate(old):
            old_prefix+=row['text']
            if old_prefix==spoken:index=i;break
        if index is None:return False
        indices=[i for i in range(lexical+1)if any(c.isalnum()for c in rows[i]['text'])]
        old_indices=[i for i in range(index+1)if any(c.isalnum()for c in old[i]['text'])]
        if len(indices)<3 or len(old_indices)<3:return False
        for values,selected in [(words,indices),(old_words,old_indices)]:
            scores=[values[i]['probability']for i in selected]
            if min(scores)<.12 or sum(scores)/len(scores)<.4:return False
        return all(abs(rows[lexical][key]-old[index][key])<=round(.08*RATE)for key in ('start_sample','end_sample'))
    except (ValueError,AssertionError,KeyError,TypeError):return False

def _recognized_sentence(prefix,previous,rows,words,lexical):
    """A repeated sentence body with a now-recognized tail can use one good clock.

    Unlike an unrecognized acoustic frontier, its following words independently
    locate the new turn. Never commit this fuzzy agreement without final ASR.
    """
    normalize=lambda value:re.sub(r'[\W_]+','',value).casefold()
    old=[previous]
    first,_,rest=previous.strip().partition(' ')
    if rest and _reading_units(first)<=6:old.append(rest)
    indices=[i for i in range(lexical+1)if any(c.isalnum()for c in rows[i]['text'])]
    for skip in (0,1):
        selected=indices[skip:]
        if skip and (not indices or _reading_units(rows[indices[0]]['text'].strip())>6):continue
        if len(selected)<4:continue
        body=''.join(rows[i]['text']for i in selected)
        if _reading_units(body)<8:continue
        scores=[words[i]['probability']for i in selected]
        if min(scores)<.5 or sum(scores)/len(scores)<.75 or scores[-1]<.7:continue
        if any(normalize(value).startswith(normalize(body))for value in old):return True
    return False

def _short_punctuated_clock(prefix,rows,words,index,start,end,prior):
    """Two real short clause clocks may differ slightly around an ellipsis."""
    if not isinstance(prior,dict) or not start<prior.get('end',start)<end:return None
    if not re.search(r'[가-힣]',prefix) or not _sentence_end(prefix) or not 6<=_reading_units(prefix)<=12:return None
    plain=lambda s:re.sub(r'[\W_]+','',s).casefold()
    try:
        current=[(r,w)for r,w in zip(rows[:index],words[:index])if any(c.isalnum()for c in r['text'])]
        old_rows=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        old=[(r,w)for r,w in zip(old_rows,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])][:len(current)]
        if not 3<=len(current)<=5 or len(old)!=len(current):return None
        if [plain(r['text'])for r,_ in current]!=[plain(r['text'])for r,_ in old]:return None
        if len({plain(r['text'])for r,_ in current})<2:return None
        for values in(current,old):
            scores=[w['probability']for _,w in values]
            if min(scores)<.12 or sum(scores)/len(scores)<.45 or scores[-1]<.2:return None
            if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in values):return None
        a,b=current[-1][0],old[-1][0]
        if any(abs(a[k]-b[k])>round(.18*RATE)for k in('start_sample','end_sample')):return None
        return min(a['end_sample'],b['end_sample'])
    except (KeyError,ValueError,TypeError,AssertionError):return None

def _korean_predicate_clock(prefix,rows,words,index,start,end,prior):
    """Punctuation can change while a complete spoken predicate stays timed.

    Match every owned word and the following word against an independent
    observation. This nominates PCM for final ASR, never source wording.
    """
    if (not _closed_korean_predicate(prefix.rstrip().rstrip(',，')) or _sentence_end(prefix)
            or not 6<=_reading_units(prefix)<=16 or not isinstance(prior,dict)
            or not start<prior.get('end',start)<end):return None
    plain=lambda s:_comparison_word(s.strip()).casefold()
    try:
        current=[(r,w)for r,w in zip(rows,words)if any(c.isalnum()for c in r['text'])]
        owned=[(r,w)for r,w in zip(rows[:index],words[:index])if any(c.isalnum()for c in r['text'])]
        old_rows=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        old=[(r,w)for r,w in zip(old_rows,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])]
        n=len(owned)
        if not 3<=n<=5 or len(current)<=n or len(old)<=n:return None
        left=[plain(r['text'])for r,_ in current[:n+1]];right=[plain(r['text'])for r,_ in old[:n+1]]
        changes=[i for i,(a,b)in enumerate(zip(left,right))if a!=b]
        if changes:
            # A brief nominal lead can acquire/drop its copula. Its noun stem,
            # complete following predicate and next word still have to agree.
            # All lead PCM stays owned by final ASR; never revise source text.
            if len(changes)!=1 or changes[0]>=n-1 or changes[0]>1:return None
            j=changes[0];a,b=left[j],right[j]
            if _sensitive_opening(a+' '+b):return None
            stems=lambda value:{value}|{value[:-len(suffix)]for suffix in ('이야','이에요','입니다','이네요','예요')if value.endswith(suffix)and len(value)-len(suffix)>=2}
            if not stems(a)&stems(b):return None
            if any(values[n-1][1]['probability']<.7 or values[n][1]['probability']<.6 for values in(current,old)):return None
        for values in(current,old):
            scores=[w['probability']for _,w in values[:n]]
            if any(not isinstance(v,(int,float))or not math.isfinite(v)or not .2<=v<=1 for v in scores):return None
            if sum(scores)/n<.4 or scores[-1]<.5:return None
            if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in values[:n+1]):return None
        if any(abs(current[i][0][k]-old[i][0][k])>.12*RATE for i in range(n+1)for k in('start_sample','end_sample')):return None
        return min(current[n-1][0]['end_sample'],old[n-1][0]['end_sample'])
    except (KeyError,ValueError,TypeError,AssertionError):return None

def _short_question_clock(prefix,rows,words,index,start,end,prior):
    """Two speech clocks can locate a cut despite one weak cropped onset.

    This never certifies the source wording: independent final ASR still owns
    that decision. Require the following two actual words to agree too, and
    never use a changing negative/number as a disposable onset.
    """
    if not isinstance(prior,dict) or not start<prior.get('end',start)<end:return None
    if not prefix.rstrip().endswith('?') or not re.search(r'[가-힣]',prefix) or not 4<=_reading_units(prefix)<=12:return None
    plain=lambda s:re.sub(r'[\W_]+','',s).casefold()
    try:
        current=[(r,w)for r,w in zip(rows,words)if any(c.isalnum()for c in r['text'])]
        owned=[(r,w)for r,w in zip(rows[:index],words[:index])if any(c.isalnum()for c in r['text'])]
        old_rows=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        old=[(r,w)for r,w in zip(old_rows,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])]
        if len(owned)!=2 or len(current)<4 or len(old)<4:return None
        if plain(owned[-1][0]['text'])!=plain(old[1][0]['text']):return None
        different=plain(owned[0][0]['text'])!=plain(old[0][0]['text'])
        for values in(current,old):
            if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in values[:4]):return None
            if values[0][1]['probability']<.12 or min(w['probability']for _,w in values[1:4])<.8:return None
            if different:
                first=plain(values[0][0]['text'])
                if not 1<=len(first)<=3 or not re.fullmatch('[가-힣]+',first):return None
                if re.search(r'안|못|아니|없|않|한|두|세|네|다섯|여섯|일|이|삼|사|오|육|칠|팔|구|십|백|천|만',first):return None
                if values[0][0]['start_sample']>start+.04*RATE or values[0][1]['probability']>.4:return None
        for i in range(1,4):
            if plain(current[i][0]['text'])!=plain(old[i][0]['text']):return None
        if any(abs(current[i][0][key]-old[i][0][key])>.12*RATE for i in range(4)for key in('start_sample','end_sample')):return None
        return min(owned[-1][0]['end_sample'],old[1][0]['end_sample'])
    except (KeyError,ValueError,TypeError,AssertionError):return None

def _two_word_clock(prefix,rows,words,index,start,end,prior):
    """A punctuation-only revision must not discard strong spoken agreement."""
    if not isinstance(prior,dict) or not start<prior.get('end',start)<end:return None
    if not re.search(r'[가-힣]',prefix) or not 4<=_reading_units(prefix)<=12:return None
    plain=lambda s:re.sub(r'[\W_]+','',s).casefold()
    try:
        current=[(r,w)for r,w in zip(rows[:index],words[:index])if any(c.isalnum()for c in r['text'])]
        if len(current)!=2:return None
        old_rows=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        old=[(r,w)for r,w in zip(old_rows,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])]
        # Both snapshots include actual following speech. A lone repeated
        # fragment or a hallucinated punctuation mark cannot locate a cut.
        if len(old)<2 or sum(any(c.isalnum()for c in r['text'])for r in rows[index:])<2:return None
        if _boundary_strength(rows[index-1],rows[index],prefix)<2:return None
        if [plain(r['text'])for r,_ in current]!=[plain(r['text'])for r,_ in old[:2]]:return None
        for values in(current,old[:2]):
            if min(w['probability']for _,w in values)<.75:return None
            if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in values):return None
        if any(abs(current[i][0][k]-old[i][0][k])>.12*RATE for i in range(2)for k in('start_sample','end_sample')):return None
        return min(current[-1][0]['end_sample'],old[1][0]['end_sample'])
    except (KeyError,ValueError,TypeError,AssertionError):return None

def _sensitive_opening(text):
    tokens=re.findall(r'\w+',text)
    numbers={'한','두','세','네','하나','둘','셋','넷','다섯','여섯','일','이','삼','사','오','육','칠','팔','구','십','백','천','만'}
    english={'no','not','never','without','none','cannot','neither','nor','nobody','nothing','nowhere',
             'hardly','rarely','seldom','except','unless','only','zero','one','two','three','four',
             'five','six','seven','eight','nine','ten','eleven','twelve','thirteen','fourteen',
             'fifteen','sixteen','seventeen','eighteen','nineteen','twenty','thirty','forty',
             'fifty','sixty','seventy','eighty','ninety','hundred','thousand','million','billion',
             'trillion','dozen','half','quarter','first','second','third','fourth','fifth','sixth',
             'seventh','eighth','ninth','tenth','few','several','many','more','less','fewer','twice'}
    count=r'(?:한|두|세|네|다섯|여섯)(?:개|명|번|분|초|배|원|시간|가지|장|대|병|잔)'
    # Case/topic/additive particles do not make an attached count disposable.
    particles=r'(?:(?:에게서|한테서|으로|에게|한테|에서|까지|부터|처럼|보다|마다|조차|마저|밖에|만큼|이랑|이든지|든지|이든|든|이며|이면|라도|나|은|는|이|가|을|를|의|에|와|과|도|만|씩|랑))*'
    return (any(c.isdigit()for c in text)or bool(re.search(r"n['’]t\b",text,re.I))
        or any(t in numbers or t.casefold()in english or t.startswith(('안','못','아니','없','않'))
            or re.fullmatch(count+particles,t)for t in tokens))

def _comparison_word(text):
    text=text.strip().casefold().replace('’',"'")
    # Decimal points, percentages and signs are meaning, not sentence marks.
    if any(c.isdigit()for c in text):return text.rstrip('.!?。？！')
    return re.sub(r"[^\w']|_",'',text)

def _comparison_tokens(text):
    return [_comparison_word(w)for w in text.split()if _comparison_word(w)]

def _brief_revised_opening(rows,index,prior,prefix):
    """Keep a brief unsettled lead attached to a twice-timed complete body.

    This only locates an audio owner. All leading PCM still goes through final
    ASR, and neither a count nor a negative may be treated as a disposable lead.
    """
    if not _closed_korean_predicate(prefix):return False
    ends=[j for j in range(1,index)if _sentence_end(''.join(r['text']for r in rows[:j]))]
    if not ends:return False
    opening=''.join(r['text']for r in rows[:ends[-1]])
    body=''.join(r['text']for r in rows[ends[-1]:index])
    if len(re.findall(r'\w+',body))<3 or _reading_units(body)<8:return False
    previous=prior.get('text','')if isinstance(prior,dict)else''
    old_end=next((i for i in range(1,len(previous)+1)if _sentence_end(previous[:i])),None)
    if old_end is None:return False
    def brief(text):
        tokens=re.findall(r'\w+',text)
        return 1<=len(tokens)<=3 and _reading_units(text)<=10 and not _sensitive_opening(text)
    if not brief(opening):return False
    old_head=previous[:old_end]
    if _comparison_tokens(body)==_comparison_tokens(old_head):return True
    if not brief(old_head):return False
    following=previous[old_end:].lstrip()
    stop=next((i for i in range(1,len(following)+1)if _sentence_end(following[:i])),len(following))
    return _comparison_tokens(body)==_comparison_tokens(following[:stop])

def _english_body_clock(prefix,rows,words,index,start,end,prior):
    """Locate a complete repeated body without waiting on a brief opening.

    All opening words remain in the owned PCM and must pass normal final ASR.
    Only strong, exactly matching body words and clocks establish the edge.
    """
    if not prefix.isascii()or not _sentence_end(prefix)or not isinstance(prior,dict)or not start<prior.get('end',start)<end:return None
    try:
        stops=[j for j in range(1,index)if _sentence_end(''.join(r['text']for r in rows[:j]))]
        if not stops:return None
        head=stops[-1];opening=''.join(r['text']for r in rows[:head])
        def lexical(rs,ws):return [(r,w)for r,w in zip(rs,ws)if any(c.isalnum()for c in r['text'])]
        lead=lexical(rows[:head],words[:head]);body=lexical(rows[head:index],words[head:index]);tail=lexical(rows[index:],words[index:])
        if not 1<=len(lead)<=3 or not 4<=len(body)<=12 or len(tail)<2 or _sensitive_opening(opening):return None
        if lead[-1][0]['end_sample']-start>3*RATE:return None
        if any(not isinstance(w.get('probability'),(int,float))or not math.isfinite(w['probability'])or not .5<=w['probability']<=1 for _,w in tail[:2]):return None
        old=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words'];old_words=[w for w in prior['words']if w['word']]
        for old_head in range(1,len(old)):
            if len(lexical(old[:old_head],old_words[:old_head]))>3:break
            old_opening=''.join(r['text']for r in old[:old_head])
            if not _sentence_end(old_opening)or _sensitive_opening(old_opening):continue
            old_lead=lexical(old[:old_head],old_words[:old_head])
            if not 1<=len(old_lead)<=3 or old_lead[-1][0]['end_sample']-start>3*RATE:continue
            for stop in range(old_head+1,len(old)+1):
                if len(lexical(old[old_head:stop],old_words[old_head:stop]))>12:break
                if not _sentence_end(''.join(r['text']for r in old[old_head:stop])):continue
                earlier=lexical(old[old_head:stop],old_words[old_head:stop])
                if len(earlier)!=len(body)or [_comparison_word(r['text'])for r,_ in body]!=[_comparison_word(r['text'])for r,_ in earlier]:continue
                valid=True
                for values in(body,earlier):
                    scores=[w['probability']for _,w in values]
                    if any(not isinstance(v,(int,float))or not math.isfinite(v)or not 0<=v<=1 for v in scores)or min(scores)<.7 or sum(scores)/len(scores)<.85:valid=False
                for values in(lead,old_lead,body,earlier):
                    if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in values):valid=False
                if not valid:continue
                if any(abs(a[k]-b[k])>round(.12*RATE)for (a,_),(b,_)in zip(body,earlier)for k in('start_sample','end_sample')):continue
                lexical_end=max(body[-1][0]['end_sample'],earlier[-1][0]['end_sample'])
                next_start=tail[0][0]['start_sample']
                if next_start<lexical_end or lexical_end-start<round(2.4*RATE):continue
                return lexical_end+min(round(.05*RATE),(next_start-lexical_end)//2)
    except (KeyError,TypeError,ValueError,AssertionError,IndexError):return None
    return None


def boundary(text,previous,words,start,end,*,allow_unstable=False,previous_alignment=None,catch_up=False,allow_english_clock=False,available_end=None):
    from .session import stable_prefix
    stable=stable_prefix(previous,text);agreed_length=len(stable)
    bounded=bool(allow_unstable and end-start>=4*RATE)
    if allow_unstable:stable=text
    if _reading_units(stable)<4:return None
    try:
        rows=annotate_words(text,words,start,end,[])['words']
        words=[w for w in words if w['word']]
    except (ValueError,AssertionError):return None
    prefix='';candidates=[]
    for i in range(1,len(rows)):
        prefix+=rows[i-1]['text']
        if len(prefix)>len(stable):break
        units=_reading_units(prefix)
        strong_two_clock=_two_word_clock(prefix,rows,words,i,start,end,previous_alignment) if allow_unstable else None
        short_clock=_short_punctuated_clock(prefix,rows,words,i,start,end,previous_alignment) if allow_unstable else None
        if short_clock is None and allow_unstable:short_clock=_short_question_clock(prefix,rows,words,i,start,end,previous_alignment)
        if short_clock is None:short_clock=strong_two_clock
        predicate_clock=_korean_predicate_clock(prefix,rows,words,i,start,end,previous_alignment)if allow_unstable else None
        if predicate_clock is not None:short_clock=predicate_clock
        body_clock=(repeated_body_frontier(prefix,words[:i],start,end,previous_alignment,available_end=end)
                    if allow_unstable and short_clock is None and _closed_korean_predicate(prefix) else None)
        if body_clock is not None:short_clock=body_clock['sample']
        english_clock=_english_body_clock(prefix,rows,words,i,start,end,previous_alignment)if allow_unstable and allow_english_clock else None
        if english_clock is not None:short_clock=english_clock
        short_agreed_sentence=units>=4 and len(prefix)<=agreed_length and completed(prefix)
        if (units<8 and not short_agreed_sentence and short_clock is None) or units>64 or not _word_boundary(rows[i-1],rows[i]):continue
        # A short finished sentence may be below the duration/reading minimum.
        # Never jump over it to crop an unagreed multi-clause prefix: the new
        # crop can lose the following clause when decoded without its context.
        unsettled_opening=bool(len(prefix)>agreed_length and any(len(''.join(r['text']for r in rows[:j]))>agreed_length and _sentence_end(''.join(r['text']for r in rows[:j])) for j in range(1,i)))
        if re.match(r'(?:때|수|것|거|줄|듯)(?:[은는이가을를에]|\s|$)',rows[i]['text'].lstrip()):continue
        if re.search(r'(?:^|\s)(?:있는|없는|하는|되는|같은|어떤|무슨)$',prefix.rstrip()):continue
        strength=_boundary_strength(rows[i-1],rows[i],prefix)
        if predicate_clock is not None or body_clock is not None:strength=max(strength,2)
        if prefix.isascii():
            from server.asr.english_clauses import transition
            if transition(prefix,''.join(r['text']for r in rows[i:])):strength=max(strength,2)
        if units>36 and not (prefix.isascii() and strength>=2):continue
        # English reading length alone cannot locate a clause. Cutting a
        # question before its complement makes each independent crop repeat
        # the edge word and asks translation to finish an unfinished thought.
        if not re.search(r'[가-힣]',text) and strength<2:continue
        if re.search(r'(?:이며|주고|더라고|니까|거야|해줘|자고|야지|[았었였했왔갔됐]다)[.!?]?$',prefix.rstrip()):strength=max(strength,2)
        # A length target is not evidence of a Korean clause boundary. Keep
        # modifiers/subjects attached to the next word when speech is contiguous.
        if (strength<2 and _attached_korean_tail(prefix)
                and rows[i]['start_sample']-rows[i-1]['end_sample']<int(.35*RATE)):continue
        # A real repeated reply belongs to its own audio. Never slice a run of
        # the same lexical word merely because it crosses the reading target.
        plain=lambda value:re.sub(r'[\W_]+','',value).casefold()
        if (plain(rows[i-1]['text']) and plain(rows[i-1]['text'])==plain(rows[i]['text'])
                and rows[i]['start_sample']-rows[i-1]['end_sample']<int(.35*RATE)):continue
        if strength<2 and _reading_units(''.join(w['text']for w in rows[i:]))<8:continue
        if strength<2 and (units<18 or end-start<4*RATE):continue
        # A punctuation token has no duration; use its preceding spoken word.
        lexical=next((j for j in range(i-1,-1,-1)if any(c.isalnum()for c in rows[j]['text'])),None)
        if lexical is None:continue
        if (_closed_korean_predicate(prefix) and not _sentence_end(prefix)
                and sum(any(c.isalnum()for c in r['text'])for r in rows[:i])<=2
                and short_clock is None):continue
        last=rows[lexical]
        if not .04*RATE<=last['end_sample']-last['start_sample']<=1.5*RATE:continue
        body_agreed=short_clock is not None or bool(allow_unstable and len(prefix)>agreed_length and strength>=2 and _body_agreement(rows,words,lexical,start,end,previous_alignment))
        if unsettled_opening and english_clock is None and predicate_clock is None and body_clock is None and not (body_agreed and strength==4 and _brief_revised_opening(rows,i,previous_alignment,prefix)):continue
        clock_matched=False
        if allow_unstable and len(prefix)>agreed_length and strength==4 and isinstance(previous_alignment,dict):
            clock_matched=bool(frontier(prefix,words[:i],start,end,previous_alignment))
        repeated_sentence=bool(allow_unstable and len(prefix)>agreed_length and strength==4 and _reading_units(''.join(r['text']for r in rows[i:]))>=8 and _recognized_sentence(prefix,previous,rows,words,lexical))
        if len(prefix)>agreed_length and not bounded and not clock_matched and not repeated_sentence and not body_agreed:continue
        low_score=words[lexical]['probability']<.5
        if low_score and not clock_matched and not body_agreed and not (allow_unstable and len(prefix)<=agreed_length and _repeated_clock(prefix,rows,words,lexical,start,end,previous_alignment)):continue
        requires_redecode=True
        cut=short_clock if short_clock is not None else rows[i-1]['end_sample']
        if short_clock is None and cut-last['end_sample']>round(.5*RATE):cut=last['end_sample']+round(.1*RATE)
        minimum=.4 if short_clock is not None or short_agreed_sentence and fast_short_completed(prefix) else 2.5 if len(prefix)>agreed_length and not clock_matched and not repeated_sentence and not body_agreed else 1.2
        if not start+int(minimum*RATE)<=cut<=end-int(.4*RATE):continue
        # Put the cut inside a measured inter-word gap, never into the next word.
        if short_clock is None:cut+=min(int(.1*RATE),max(0,rows[i]['start_sample']-cut)//2)
        candidates.append((i,cut,prefix,units,strength,requires_redecode,body_agreed,strong_two_clock is not None))
    if not candidates:return None
    agreed=[c for c in candidates if len(c[2])<=agreed_length]
    if agreed:candidates=agreed
    sentences=[c for c in candidates if c[4]==4]
    chosen=sentences[0]if sentences else max(candidates,key=lambda c:(c[4],-abs(c[3]-24)))
    # When live inference is already behind, verifying several tiny completed
    # clauses separately creates another preview/final cycle for each one.
    # Keep a compact, agreed PCM owner and verify it once; display parts still
    # preserve every source/translation pair. Fresh speech keeps its first cut.
    # Latest owned PCM measures backlog; only the observed clocks select a cut.
    if catch_up and re.search(r'[가-힣]',text) and sentences and max(end,available_end or end)-sentences[0][1]>3*RATE:
        compact=[c for c in sentences if c[1]<=start+4*RATE and len(c[2])<=agreed_length]
        if compact:chosen=compact[-1]
    i,cut,prefix,_,_,requires_redecode,body_agreed,strong_two=chosen
    lexical=next(j for j in range(i-1,-1,-1)if any(c.isalnum()for c in rows[j]['text']))
    clock_agreed=bool(len(prefix)<=agreed_length and completed(prefix) and _repeated_clock(prefix,rows,words,lexical,start,end,previous_alignment))
    return {'sample':cut,'text':prefix.strip(),'remainder':''.join(w['text']for w in rows[i:]).strip(),'agreed':len(prefix)<=agreed_length,'requires_redecode':requires_redecode,'body_agreed':body_agreed,'strong_two_clock':strong_two,'clock_agreed':clock_agreed}

def _short_english_formula(text):
    from server.asr.english_idioms import sense
    return text.isascii() and sense(text) is not None

def _formula_scores(scores):
    # Exact formula wording and every word clock are checked independently.
    # A borderline first word cannot hide very strong repeated remaining words.
    if not scores or any(not isinstance(v,(int,float))or not math.isfinite(v)or not 0<=v<=1 for v in scores):return False
    return (min(scores)>=.5 and sum(scores)/len(scores)>=.8 and scores[-1]>=.85
        or 2<=len(scores)<=4 and scores[0]>=.4 and min(scores[1:])>=.85
            and sum(scores[1:])/len(scores[1:])>=.9)


def frontier(text,words,start,end,prior,*,available_end=None,allow_short_completed=False):
    """Move a twice-timed clause frontier, without waiting for tail words.

    This is only a provisional audio boundary: normal final ASR must recheck
    its prefix. The caller separately requires fresh positive speech in the tail.
    """
    if not isinstance(prior,dict) or type(prior.get('end'))is not int or not start<prior['end']<end:return None
    if re.search(r'(?:^|\s)(?:있는|없는|하는|되는|같은|어떤|무슨)$',text.rstrip()):return None
    english_formula=bool(allow_short_completed and _short_english_formula(text)
        and _comparison_tokens(text)==_comparison_tokens(prior.get('text','')))
    short=english_formula or bool(allow_short_completed and fast_short_completed(text) and re.sub(r'[\W_]+','',text).casefold()==re.sub(r'[\W_]+','',prior.get('text','')).casefold())
    if not (4 if short else 8)<=_reading_units(text)<=36:return None
    try:
        rows=annotate_words(text,words,start,end,[])['words']
        old=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        pairs=[(r,w)for r,w in zip(rows,[w for w in words if w['word']])if any(c.isalnum()for c in r['text'])]
        previous=[(r,w)for r,w in zip(old,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])]
        if (short and pairs and pairs[0][0]['end_sample']-pairs[0][0]['start_sample']<=.04*RATE
                and pairs[0][1]['probability']<.4 and not re.search(r'[았었였했왔갔됐]다[.!?]?$',text.rstrip())):return None
        for values in(pairs,previous):
            if len(values)<(2 if short else 4)and not(short and len(values)==1 and _reading_units(values[0][0]['text'])>=5 and re.search(r'[가-힣]',values[0][0]['text'])):return None
        if english_formula:
            if len(pairs)!=len(previous):return None
            for values in(pairs,previous):
                scores=[w['probability']for _,w in values]
                if not _formula_scores(scores):return None
                if any(not .04*RATE<=r['end_sample']-r['start_sample']<=1.5*RATE for r,_ in values):return None
            if any(abs(a[k]-b[k])>round(.12*RATE)for (a,_),(b,_)in zip(pairs,previous)for k in('start_sample','end_sample')):return None
        def variants(values):
            if short:
                yield 0,re.sub(r'[\W_]+','', ''.join(r['text']for r,_ in values)).casefold();return
            for skip in (0,1,2):
                if skip and (len(values)<5 or _reading_units(values[0][0]['text'].strip())>6):continue
                if skip and _sensitive_opening(''.join(r['text']for r,_ in values[:skip])):continue
                if skip==2:
                    # A repeated complete body can have two weak onset words.
                    # They remain in owned PCM/final ASR; only the comparison
                    # omits them. Counts/negation and weak bodies cannot do so.
                    lead=''.join(r['text']for r,_ in values[:2])
                    scores=[w['probability']for _,w in values[2:]]
                    if (not allow_short_completed or not completed(text)or len(scores)<4
                            or _reading_units(lead)>6 or _sensitive_opening(lead)
                            or any(w['probability']>=.4 for _,w in values[:2])
                            or min(scores)<.4 or sum(scores)/len(scores)<.75 or scores[-1]<.7):continue
                # Rank only eligible acoustic comparisons. Otherwise the
                # longer exact match wins with a weak onset, fails below, and
                # hides the valid repeated body at skip=1/2.
                scores=[w['probability']for _,w in values[skip:]]
                if min(scores)<.12 or sum(scores)/len(scores)<.4:continue
                body=re.sub(r'[\W_]+','', ''.join(r['text']for r,_ in values[skip:])).casefold()
                if _reading_units(body)>=8:yield skip,body
        matches=[]
        for first,left in variants(pairs):
            for second,right in variants(previous):
                if (first==2 or second==2)and left!=right:continue
                if (first==2 or second==2)and _comparison_tokens(text)!=_comparison_tokens(prior['text']):continue
                if abs(len(left)-len(right))>2:continue
                costs=list(range(len(right)+1))
                for i,x in enumerate(left,1):
                    nxt=[i]
                    for j,y in enumerate(right,1):nxt.append(min(nxt[-1]+1,costs[j]+1,costs[j-1]+(x!=y)))
                    costs=nxt
                if costs[-1]<=2:matches.append((costs[-1],-min(len(left),len(right)),first,second))
        if not matches:return None
        _,_,first,second=min(matches)
        for values,skip in ((pairs,first),(previous,second)):
            selected=values[skip:]
            if short and len(selected)>1 and selected[0][1]['probability']<.12 and _reading_units(selected[0][0]['text'].strip())<=2:
                remaining=[w['probability']for _,w in selected[1:]]
                polite=(_closed_korean_predicate(text)and len(remaining)>=2
                    and not _sensitive_opening(selected[0][0]['text'])
                    and min(remaining)>=.7 and sum(remaining)/len(remaining)>=.8)
                if _reading_units(selected[-1][0]['text'].strip())>=4 or polite:selected=selected[1:]
            scores=[w['probability']for _,w in selected]
            if min(scores)<.12 or sum(scores)/len(scores)<.4:return None
        a,b=pairs[-1][0],previous[-1][0]
        if not .04*RATE<=a['end_sample']-a['start_sample']<=1.5*RATE:return None
        if abs(a['end_sample']-b['end_sample'])>round(.08*RATE) or abs(a['start_sample']-b['start_sample'])>round(.4*RATE):return None
        cut=rows[-1]['end_sample']
        if english_formula:
            # Punctuation has no audible duration and may span the next voice.
            # Preserve its lexical word and only a bounded quiet edge.
            cut=a['end_sample']+min(round(.05*RATE),max(0,cut-a['end_sample'])//2)
        elif cut-a['end_sample']>round(.5*RATE):cut=a['end_sample']+round(.1*RATE)
        live_end=end if available_end is None else available_end
        if type(live_end)is not int or live_end<end:return None
        # A second, longer acoustic observation can verify a complete word
        # that the first snapshot had only just finished. Requiring another
        # 250 ms in that OLD snapshot makes the agreeing new decode useless.
        # Keep full lexical agreement (including negation/counts) and strong
        # independently timed final words; final ASR still verifies all PCM.
        edge_verified=bool(allow_short_completed and _closed_korean_predicate(text)
            and _comparison_tokens(text)==_comparison_tokens(prior['text'])
            and len(pairs)==len(previous) and 4<=len(pairs)<=20
            and end-prior['end']>=int(.4*RATE) and live_end-cut>=RATE
            and all(values[-1][1]['probability']>=.7
                and values[-1][0]['end_sample']-values[-1][0]['start_sample']>=.08*RATE
                and sum(w['probability']for _,w in values)/len(values)>=.5
                for values in (pairs,previous)))
        old_margin=0 if edge_verified else int(.25*RATE)
        if cut<start+int((.4 if short else 1.2)*RATE) or live_end-cut<int(.8*RATE) or prior['end']-b['end_sample']<old_margin:return None
        strength=_boundary_strength(rows[-1],{'text':'','start_sample':end},text)
        # The known standalone formula is complete even when ASR omits its mark;
        # its exact words, scores and both acoustic clocks were checked above.
        if english_formula:strength=max(strength,2)
        if re.search(r'(?:이며|주고|더라고|니까|거야|해줘|자고|야지|[았었였했왔갔됐]다)[.!?]?$',text.rstrip()):strength=max(strength,2)
        if strength<2:return None
        return {'sample':cut,'text':text.strip(),'remainder':'','agreed':False,'requires_redecode':True,'frontier':True}
    except (ValueError,AssertionError,KeyError,TypeError,IndexError):return None

def repeated_body_frontier(text,words,start,end,prior,*,available_end):
    """Verify an exact complete body despite changing lead/trailing words.

    Only acoustic comparisons omit those words: the entire prefix PCM and text
    are still independently decoded by final ASR. Every body word must agree.
    """
    if (not _closed_korean_predicate(text)or not 8<=_reading_units(text)<=36
            or not isinstance(prior,dict)or type(prior.get('end'))is not int
            or not start<prior['end']<end or type(available_end)is not int or available_end<end):return None
    normalize=_comparison_word
    try:
        rows=annotate_words(text,words,start,end,[])['words']
        old_rows=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words']
        pairs=[(r,w)for r,w in zip(rows,[w for w in words if w['word']])if any(c.isalnum()for c in r['text'])]
        old=[(r,w)for r,w in zip(old_rows,[w for w in prior['words']if w['word']])if any(c.isalnum()for c in r['text'])]
        if len(pairs)<4:return None
        last=pairs[-1][0]
        if not .04*RATE<=last['end_sample']-last['start_sample']<=1.5*RATE:return None
        def variants(values):
            for skip in range(5):
                core=values[skip:];lead=''.join(r['text']for r,_ in values[:skip])
                if len(core)<4 or _reading_units(''.join(r['text']for r,_ in core))<8:continue
                if skip and (_reading_units(lead)>10 or _sensitive_opening(lead)):continue
                lead_score=sum(w['probability']for _,w in values[:skip])/skip if skip else 1.
                if skip and lead_score>.6:continue
                scores=[w['probability']for _,w in core]
                if min(scores)<.4 or sum(scores)/len(scores)<.75 or scores[-1]<.7:continue
                yield core,lead_score
        for j,(terminal,_)in enumerate(old):
            if (normalize(terminal['text'])!=normalize(last['text'])
                    or abs(terminal['end_sample']-last['end_sample'])>round(.08*RATE)
                    or abs(terminal['start_sample']-last['start_sample'])>round(.4*RATE)):continue
            if j+1<len(old)and not _word_boundary(terminal,old[j+1][0]):continue
            for current,lead_score in variants(pairs):
                for previous,old_score in variants(old[:j+1]):
                    if min(lead_score,old_score)>.4 or len(current)!=len(previous):continue
                    if [normalize(r['text'])for r,_ in current]!=[normalize(r['text'])for r,_ in previous]:continue
                    if any(abs(a[key]-b[key])>round(tolerance*RATE)
                           for (a,_),(b,_)in zip(current,previous)
                           for key,tolerance in [('start_sample',.4),('end_sample',.16)]):continue
                    cut=last['end_sample']
                    if cut<start+round(1.2*RATE)or available_end-cut<round(.8*RATE)or prior['end']-terminal['end_sample']<round(.1*RATE):continue
                    return {'sample':cut,'text':text.strip(),'remainder':'','agreed':False,
                            'requires_redecode':True,'frontier':True,'body_agreed':True}
    except (ValueError,AssertionError,KeyError,TypeError,IndexError):return None
    return None

def _near_text(a,b):
    if abs(len(a)-len(b))>2:return False
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        nxt=[i]
        for j,y in enumerate(b,1):nxt.append(min(nxt[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=nxt
    return row[-1]<=2

def _body_agreement(rows,words,lexical,start,end,prior):
    """Two timed, high-confidence bodies can differ in one short leading word."""
    if not isinstance(prior,dict)or not start<prior.get('end',start)<end:return False
    try:
        old=annotate_words(prior['text'],prior['words'],start,prior['end'],[])['words'];old_words=[w for w in prior['words']if w['word']]
        last=rows[lexical];normalize=lambda s:re.sub(r'[\W_]+','',s).casefold()
        matches=[i for i,r in enumerate(old)if (normalize(r['text'])==normalize(last['text']) or min(len(normalize(r['text'])),len(normalize(last['text'])))>=3 and min(words[lexical]['probability'],old_words[i]['probability'])>=.7 and _near_text(normalize(r['text']),normalize(last['text']))) and any(c.isalnum()for c in r['text']) and abs(r['end_sample']-last['end_sample'])<=round(.16*RATE) and abs(r['start_sample']-last['start_sample'])<=round(.4*RATE)]
        if not matches:return False
        j=min(matches,key=lambda i:abs(old[i]['end_sample']-last['end_sample']))
        def variants(items,raw,stop):
            selected=[i for i in range(stop+1)if any(c.isalnum()for c in items[i]['text'])]
            for skip in(0,1,2):
                chosen=selected[skip:]
                removed=''.join(items[i]['text']for i in selected[:skip])
                if not chosen or skip and _reading_units(removed.strip())>10:continue
                body=''.join(items[i]['text']for i in chosen);scores=[raw[i]['probability']for i in chosen]
                short=not skip and len(chosen)<3 and _reading_units(body)>=6
                if not short and (len(chosen)<3 or _reading_units(body)<8):continue
                threshold=.75 if short else .6
                if min(scores)<.1 or sum(scores)/len(scores)<threshold or scores[-1]<.25:continue
                if not .04*RATE<=items[chosen[-1]]['end_sample']-items[chosen[-1]]['start_sample']<=1.5*RATE:continue
                yield normalize(body),sum(scores)/len(scores),skip
        return any((a[0]==b[0] and min(a[1],b[1])>=(.65 if a[2]or b[2]else .6) or min(len(a[0]),len(b[0]))>=12 and min(a[1],b[1])>=.6 and _near_text(a[0],b[0])) for a in variants(rows,words,lexical)for b in variants(old,old_words,j))
    except (KeyError,ValueError,TypeError,AssertionError):return False


def repeated_english_frontier(text,words,start,end,prior,*,available_end):
    """Locate a whole repeated English sentence despite uncertain language LID.

    This permits only final verification of its original PCM. It does not
    certify language or bypass the final audio language check.
    """
    formula=_short_english_formula(text)
    if (not text.isascii()or (not _sentence_end(text) and not formula)or len(text.split())<(2 if formula else 4)
            or not isinstance(prior,dict)or _comparison_tokens(text)!=_comparison_tokens(prior.get('text',''))):return None
    try:
        current=[w for w in words if any(c.isalnum()for c in w['word'])]
        previous=[w for w in prior['words']if any(c.isalnum()for c in w['word'])]
        if len(current)!=len(previous)or len(current)<(2 if formula else 4):return None
        for values in(current,previous):
            if formula:
                scores=[w['probability']for w in values]
                if not _formula_scores(scores):return None
                continue
            selected=values
            if values[0]['probability']<.5 and not _sensitive_opening(values[0]['word']):selected=values[1:]
            if len(selected)<4 or min(w['probability']for w in selected)<.75:return None
        if any(abs(a[k]-b[k])>t for a,b in zip(current,previous)for k,t in [('start_s',.4),('end_s',.16)]):return None
        return frontier(text,words,start,end,prior,available_end=available_end,allow_short_completed=formula)
    except (TypeError,ValueError,KeyError):return None


def completed_korean_frontier(text,words,start,end,prior,*,available_end):
    """A completed predicate may retain its independently timed body past a weak lead."""
    if (not _closed_korean_predicate(text) or not isinstance(prior,dict)
            or not _closed_korean_predicate(prior.get('text',''))):return None
    if _protected_tokens(text)!=_protected_tokens(prior['text']):return None
    try:
        rows=annotate_words(text,words,start,end,[])['words']
        lexical=next(i for i in range(len(rows)-1,-1,-1) if any(ch.isalnum() for ch in rows[i]['text']))
        if not _body_agreement(rows,[word for word in words if word['word']],lexical,start,end,prior):return None
        cut=frontier(text,words,start,end,prior,available_end=available_end,allow_short_completed=True)
        return {**cut,'body_agreed':True} if cut is not None else None
    except (ValueError,TypeError,KeyError,AssertionError,StopIteration):return None


def _protected_tokens(text):
    return [token for token in _comparison_tokens(text) if _sensitive_opening(token)]


def projected_korean_frontier(text,words,start,end,prior,*,available_end,source=''):
    """Project an explicitly completed prior clause onto whole current words.

    Projection changes only the comparison view. The cut owns the entire raw
    prefix, including earlier discourse, and still requires independent final ASR.
    """
    from .caption_state import AudioSpan,ClauseProjection,freeze
    if not isinstance(prior,dict) or not start<prior.get('end',start)<end:return None
    try:
        current=[word for word in words if word['word']]
        old=[word for word in prior['words'] if word['word']]
        annotate_words(text,current,start,end,[])
        annotate_words(prior['text'],old,start,prior['end'],[])
        first=0
        for stop in range(1,len(old)+1):
            clause=old[first:stop];clause_text=''.join(word['word'] for word in clause)
            if not _sentence_end(clause_text):continue
            indices=tuple(range(first,stop));first=stop
            lexical=[word for word in clause if any(ch.isalnum() for ch in word['word'])]
            if not lexical:continue
            left,right=lexical[0]['start_s'],lexical[-1]['end_s']
            selected=tuple(i for i,word in enumerate(current)
                if word['start_s']<word['end_s'] and word['start_s']<right and word['end_s']>left)
            if not selected:continue
            observed=[current[i] for i in selected]
            local_text=''.join(word['word'] for word in observed)
            local_prior={**prior,'text':clause_text,'words':clause}
            cut=completed_korean_frontier(local_text,observed,start,end,local_prior,available_end=available_end)
            if cut is None:continue
            last=selected[-1]
            prefix=''.join(word['word'] for word in current[:last+1])
            old_prefix=''.join(word['word'] for word in old[:stop])
            if _protected_tokens(prefix)!=_protected_tokens(old_prefix):continue
            following=next((word for word in current[last+1:] if any(ch.isalnum() for ch in word['word'])),None)
            if following is not None and start+round(following['start_s']*RATE)<cut['sample']:continue
            projection=ClauseProjection(AudioSpan(source,start,end),AudioSpan(source,start,prior['end']),
                AudioSpan(source,start+round(left*RATE),start+round(right*RATE)),selected,indices,
                freeze(observed),freeze(clause))
            return {**cut,'text':prefix.strip(),
                'remainder':''.join(word['word'] for word in current[last+1:]).strip(),
                'clause_projection':projection}
        return None
    except (ValueError,TypeError,KeyError,AssertionError,IndexError):return None
