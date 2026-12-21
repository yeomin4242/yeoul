"""Pure, conservative word-to-voice attribution; ASR text is never rewritten.

Alignment is optional evidence, not a reason to suppress or replace transcription.
The caller must keep the original caption if timing validation fails.
"""
import math
import unicodedata

RATE=16000
MAX_WORDS=512
MAX_TEXT=16384

def _number(value):
    return type(value) is int and 1<=value<=1000000

def _clock(value):
    return type(value) is int and value>=0

def _ranges(values):
    if not isinstance(values,(list,tuple)) or len(values)>8192:raise ValueError('Invalid voice time ranges')
    result=[]
    for value in values:
        if not isinstance(value,(list,tuple)) or len(value)!=2:raise ValueError('Invalid voice time range')
        a,b=value
        if not _clock(a) or not _clock(b) or b<a:raise ValueError('Invalid voice time range')
        result.append((a,b))
    return result

def _overlap(a,b,ranges):
    # Use union coverage; duplicate range reports must not inflate overlap.
    clipped=sorted((max(a,x),min(b,y)) for x,y in ranges if x<b and y>a)
    total=0;end=a
    for first,last in clipped:
        total+=max(0,last-max(end,first));end=max(end,last)
    return total

def _owner(a,b,regions,gaps,overlaps):
    if b-a<round(.04*RATE) or b-a>round(1.5*RATE):return None,'uncertain'
    if _overlap(a,b,gaps):return None,'unavailable'
    if _overlap(a,b,overlaps)>=round(.02*RATE):return None,'mixed'
    rows=[r for r in regions if r['start_sample']<b and r['end_sample']>a]
    edges=sorted({a,b,*[max(a,r['start_sample']) for r in rows],*[min(b,r['end_sample']) for r in rows]})
    counts={};ambiguous=0;provisional={}
    for first,last in zip(edges,edges[1:]):
        active=[r for r in rows if r['start_sample']<=first and r['end_sample']>=last]
        people={r['speaker_id'] for r in active if r['speaker_id'] is not None}
        if len(people)>1:ambiguous+=last-first;continue
        if len(people)!=1 or any(r['speaker_id'] is None for r in active):continue
        person=next(iter(people));counts[person]=counts.get(person,0)+last-first
        provisional[person]=provisional.get(person,True) and all(r.get('provisional',False) for r in active if r['speaker_id']==person)
    if ambiguous>=round(.02*RATE):return None,'mixed'
    if not counts:return None,'uncertain'
    best=max(counts,key=counts.get)
    if sum(n for p,n in counts.items() if p!=best)>=round(.02*RATE):return None,'mixed'
    if counts[best]<(b-a)*.8:return None,'uncertain'
    return best,'provisional' if provisional[best] else 'matched'

def annotate_words(text,words,start_sample,end_sample,regions,*,gaps=(),overlaps=()):
    """Return raw word identities and adjacent runs, preserving exact source text.

    Word timing is relative to the unchanged ASR input. Number assignments use
    source-audio clocks, never wall receipt time or calendar participant names.
    Caller/UI annotations may resolve aliases/merges later; raw IDs stay intact.
    """
    if not isinstance(text,str) or len(text)>MAX_TEXT or not _clock(start_sample) or not _clock(end_sample) or end_sample<=start_sample:raise ValueError('Invalid aligned caption')
    if not isinstance(words,list) or not 1<=len(words)<=MAX_WORDS or not isinstance(regions,(list,tuple)) or len(regions)>8192:raise ValueError('Invalid aligned word count')
    checked=[];last=0.;duration=(end_sample-start_sample)/RATE
    for w in words:
        if not isinstance(w,dict) or not isinstance(w.get('word'),str) or len(w['word'])>MAX_TEXT:raise ValueError('Invalid aligned word')
        a,b,p=w.get('start_s'),w.get('end_s'),w.get('probability')
        if any(type(v) not in (int,float) or not math.isfinite(v) for v in (a,b,p)) or not 0<=a<=b<=duration+.021 or a<last or not 0<=p<=1:raise ValueError('Invalid aligned word timing')
        checked.append((w['word'],min(end_sample,start_sample+round(a*RATE)),min(end_sample,start_sample+round(b*RATE)),p));last=b
    if ''.join(w[0] for w in checked)!=text:raise ValueError('Alignment changed source text')
    for r in regions:
        if not isinstance(r,dict) or 'speaker_id' not in r or not _clock(r.get('start_sample')) or not _clock(r.get('end_sample')) or r['end_sample']<r['start_sample'] or r.get('speaker_id') is not None and not _number(r['speaker_id']) or type(r.get('provisional',False)) is not bool:raise ValueError('Invalid voice region')
    gaps,overlaps=_ranges(gaps),_ranges(overlaps)
    assigned=[];runs=[]
    for word,a,b,p in checked:
        if not word:continue
        identity,status=_owner(a,b,regions,gaps,overlaps) if p>=.5 else (None,'uncertain')
        # Zero-time punctuation carries no speech; keep it with the prior word.
        lexical=any(unicodedata.category(c)[0] in ('L','N') for c in word)
        if b==a and not lexical and assigned:identity,status=assigned[-1]['speaker_id'],assigned[-1]['speaker_status']
        row={'text':word,'start_sample':a,'end_sample':b,'speaker_id':identity,'speaker_status':status};assigned.append(row)
        if runs and (runs[-1]['speaker_id'],runs[-1]['speaker_status'])==(identity,status):
            runs[-1]['text']+=word;runs[-1]['end_sample']=b
        else:runs.append(dict(row))
    assert ''.join(r['text'] for r in runs)==text
    return {'words':assigned,'runs':runs}
