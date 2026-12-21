"""Stable source-text parts inside one caption; no audio recutting or new evidence IDs."""
import json
import re
import unicodedata
from server.speakers.word_speakers import annotate_words
from server.storage.annotations import presented_speaker
from server.asr.korean_clauses import closed_predicate

MAX_PARTS=16
KEY_SEPARATOR='.part.'
SOURCE_FIELDS=('index','text','start_sample','end_sample','speaker_id','speaker_status')
PART_STATUSES={'translation_pending','ok','empty_translation','truncated','deadline_exceeded','translation_error','cancelled'}
def same_sources(a,b):return bool(a) and [(tuple(p[k] for k in SOURCE_FIELDS),p.get('translation_scope')) for p in a]==[(tuple(p[k] for k in SOURCE_FIELDS),p.get('translation_scope')) for p in b]

def part_key(parent,index):return parent+KEY_SEPARATOR+str(index)

def validate_parts(value,text,start,end):
    if not isinstance(value,list) or not 2<=len(value)<=MAX_PARTS:raise ValueError('Invalid caption parts')
    result=[];previous=start
    for index,part in enumerate(value):
        if not isinstance(part,dict) or part.get('index')!=index or type(part.get('index')) is not int or not isinstance(part.get('text'),str) or not part['text'].strip():raise ValueError('Invalid caption part text')
        a,b,n=part.get('start_sample'),part.get('end_sample'),part.get('speaker_id')
        if type(a) is not int or type(b) is not int or not start<=previous<=a<=b<=end or n is not None and (type(n) is not int or not 1<=n<=1000000 or b==a):raise ValueError('Invalid caption part time')
        if part.get('speaker_status') not in ('matched','provisional','uncertain','mixed','unavailable','pending'):raise ValueError('Invalid caption part speaker')
        translated=part.get('translation','')
        if not isinstance(translated,str) or len(translated)>16384:raise ValueError('Invalid caption part translation')
        status=part.get('status','translation_pending')
        if status not in PART_STATUSES:raise ValueError('Invalid caption part status')
        scope=part.get('translation_scope')
        if scope not in (None,'caption'):raise ValueError('Invalid translation scope')
        result.append({k:part[k] for k in SOURCE_FIELDS}|{'translation':translated,'status':status}|({'translation_scope':scope} if scope else {}));previous=b
    if any(p.get('translation_scope')=='caption' for p in result) and not all(p.get('translation_scope')=='caption' for p in result):raise ValueError('Inconsistent translation scope')
    if ''.join(p['text'] for p in result)!=text or len(json.dumps(result,ensure_ascii=False).encode())>131072:raise ValueError('Caption parts changed source text')
    return result

# A reading unit is a sentence/clause, not a run of speaker confidence.
MIN_READING_UNITS=8
MAX_READING_UNITS=28

def _reading_units(text):
    return sum(0 if unicodedata.category(c).startswith('M') else .25 if c.isspace() else 1 if unicodedata.east_asian_width(c) in ('W','F') else .5 for c in text)

def _sentence_end(text):
    text=text.rstrip().rstrip('"“”\'’)]}')
    return bool(text and text.endswith(('.', '?', '!', '。', '？', '！', '។', '।')) and not re.search(r'(?:[A-Za-z]\.){2,}$',text) and not re.search(r'\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e)\.$',text,re.IGNORECASE))

def _reading_part(words,index):
    lexical=[w for w in words if any(c.isalnum() for c in w['text'])]
    numbers={w['speaker_id'] for w in lexical if w['speaker_id'] is not None}
    statuses={w['speaker_status'] for w in lexical}
    number=None;status='mixed' if 'mixed' in statuses else 'unavailable' if 'unavailable' in statuses else 'uncertain'
    if len(numbers)==1 and not statuses.intersection({'mixed','unavailable'}):
        candidate=next(iter(numbers))
        total=sum(max(1,w['end_sample']-w['start_sample'])for w in lexical)
        known=sum(max(1,w['end_sample']-w['start_sample'])for w in lexical if w['speaker_id']==candidate)
        anchored=any(w['_anchored']and w['speaker_id']==candidate for w in lexical)
        zero_unknown=any(w['speaker_id']is None and w['start_sample']==w['end_sample']for w in lexical)
        if anchored and not zero_unknown and total and known/total>=.8:
            number=candidate
            status='matched' if all(w['speaker_id']==candidate and w['speaker_status']=='matched'for w in lexical)else 'provisional'
    return {'index':index,'text':''.join(w['text']for w in words),'start_sample':words[0]['start_sample'],'end_sample':words[-1]['end_sample'],'speaker_id':number,'speaker_status':status,'translation':'','status':'translation_pending'}

def _word_boundary(previous,following):
    # Whisper can align several pieces of one Korean/English word separately.
    # A timed token boundary by itself is not a place to cut the sentence.
    return bool(following['text'][:1].isspace() or _sentence_end(previous['text']) or
                any('\u3040'<=c<='\u30ff' or '\u4e00'<=c<='\u9fff' for c in following['text'][:1]))

def _boundary_strength(previous,following,prefix):
    left=prefix.rstrip();right=following['text'].lstrip()
    if _sentence_end(left):return 4
    if left.endswith((',', ';', '，', '；', '៖')):return 3
    if re.match(r'(?:그리고|그런데|하지만|그래서|특히|그러면|근데)(?:\s|$)',right):return 2
    if closed_predicate(left):return 2
    if re.search(r'(?:때는|때에는|보니까|지만|는데|하고|해서|하며|으며|거든요|습니다|어요|아요)[.!?]?$' ,left):return 2
    if following['start_sample']-previous['end_sample']>=2400:return 1
    return 0

def _split_reading(words,*,language=None):
    result=[]
    while words:
        weights=[_reading_units(w['text'])for w in words];total=sum(weights);units=0.;candidates=[];prefix=''
        for i in range(1,len(words)):
            units+=weights[i-1];prefix+=words[i-1]['text']
            if units<MIN_READING_UNITS or total-units<MIN_READING_UNITS:continue
            if language!='en' and units>MAX_READING_UNITS+MIN_READING_UNITS:continue
            if not _word_boundary(words[i-1],words[i]):continue
            # Keep bound nouns with the expression that introduces them.
            if re.match(r'(?:때|수|것|거|줄|듯)(?:[은는이가을를에]|\s|$)',words[i]['text'].lstrip()):continue
            strength=_boundary_strength(words[i-1],words[i],prefix)
            if language=='en':
                from server.asr.english_clauses import transition,parenthetical
                following=''.join(w['text']for w in words[i:])
                if parenthetical(prefix,following):continue
                if transition(prefix,following):strength=max(strength,2)
                # Wrap a long clause in the client. Arbitrary length/gap cuts
                # make the translator borrow meaning from its neighbor.
                if strength<2:continue
            candidates.append((i,units,strength))
        sentence=next((i for i,_,strength in candidates if strength==4),None)
        if sentence is not None:cut=sentence
        elif total>MAX_READING_UNITS and candidates:
            cut=max(candidates,key=lambda c:(c[2],-abs(c[1]-MAX_READING_UNITS)))[0]
        else:result.append(words);break
        result.append(words[:cut]);words=words[cut:]
    return result

def build_parts(text,words,start,end,regions,*,gaps=(),overlaps=(),language=None):
    confident=annotate_words(text,words,start,end,regions,gaps=gaps,overlaps=overlaps)['words']
    raw=annotate_words(text,[{**w,'probability':1.} for w in words],start,end,regions,gaps=gaps,overlaps=overlaps)['words']
    turns=[];current=[];last_number=None
    for w,anchor in zip(raw,confident):
        w={**w,'_anchored':w['speaker_id'] is not None and anchor['speaker_id']==w['speaker_id'] and any(c.isalnum() for c in w['text'])}
        # Alignment gives punctuation a duration too. A voice change there
        # must not leave the next phrase beginning with an orphan comma.
        if current and re.fullmatch(r'\s*[,.;:!?。？！、，；：]+\s*',w['text']):
            w={**w,'speaker_id':current[-1]['speaker_id'],'speaker_status':current[-1]['speaker_status'],'_anchored':False}
        number=w['speaker_id']
        if current and number is not None and last_number is not None and number!=last_number:
            turns.append(current);current=[]
        current.append(w)
        if number is not None:last_number=number
    if current:turns.append(current)
    # Confidence changes stay inside the phrase; actual voice changes stay apart.
    groups=[group for turn in turns for group in _split_reading(turn,language=language)]
    if not 2<=len(groups)<=MAX_PARTS:return []
    parts=[_reading_part(group,i)for i,group in enumerate(groups)]
    try:return validate_parts(parts,text,start,end)
    except ValueError:return []

def decoded_parts(raw,text,start,end):
    if not raw:return []
    try:return validate_parts(json.loads(raw) if isinstance(raw,str) else raw,text,start,end)
    except (ValueError,TypeError,RecursionError):return []

def presented_parts(caption,annotations):
    parts=decoded_parts(caption.get('parts'),caption['text'],caption['start_sample'],caption['end_sample']);parent=caption.get('key','')
    for p in parts:
        key=part_key(parent,p['index']);inherited=parent in annotations['overrides'] and key not in annotations['overrides']
        p['key']=key;p.update(presented_speaker({**p,'key':parent if inherited else key},annotations))
        p['bookmarked']=key in annotations['bookmarks'] or p['index']==0 and parent in annotations['bookmarks']
    return parts

def evidence_captions(captions):
    for caption in captions:
        if caption.get('parts'):
            for p in caption['parts']:yield {**caption,**p,'id':caption['id']}
        else:yield caption
