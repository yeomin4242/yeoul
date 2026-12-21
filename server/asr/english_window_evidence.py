"""Bounded original-audio proposals; a weak draft is never source evidence."""
import math
from server.pipeline.caption_state import AudioSpan,LanguageAnchor

RATE=16000
DISCOURSE=frozenset(('yeah','yes','okay','ok','well','so','exactly','right','indeed','ah','oh'))

def lexical(observation):
    from server.speakers.word_speakers import annotate_words
    words=[dict(w)for w in observation.words if dict(w).get('word')]
    annotate_words(observation.text,words,observation.span.start,observation.span.end,[])
    return [w for w in words if any(c.isalnum()for c in w['word'])]

def lexical_onsets(observation):
    """Compare acoustic starts without allocating predicted punctuation to a word.

    Only contiguous punctuation after the preceding lexical end is discounted.
    Raw word timings, end clocks and the audio partition remain unchanged.
    """
    starts=[];previous=None;punctuation=None
    for value in observation.words:
        word=dict(value);a,b=word['start_s'],word['end_s']
        if any(c.isalnum()for c in word['word']):
            onset=a
            if (punctuation is not None and previous is not None
                    and abs(punctuation[0]-previous)<=.021 and abs(punctuation[1]-a)<=.021):
                onset=punctuation[0]
            starts.append(onset);previous=b;punctuation=None
        elif word['word'].strip() and all(c.isspace()or c in '.,!?;:…'for c in word['word']):
            if punctuation is None:punctuation=(a,b)
            elif abs(punctuation[1]-a)<=.021:punctuation=(punctuation[0],b)
            else:punctuation=None
        else:punctuation=None
    return starts

def proposal_end(observation):
    """Select an audio window to investigate, without certifying any text."""
    from .language_evidence import latin_words
    if observation is None or observation.language!='en' or not observation.text.isascii() or not latin_words(observation.text):return None
    try:
        words=lexical(observation);scores=[w['probability']for w in words]
        if not 4<=len(words)<=48 or min(scores)<.3 or sum(scores)/len(scores)<.75 or scores[-1]<.85:return None
        if any(not .04<=w['end_s']-w['start_s']<=(2.0 if i==0 and w['start_s']==0 else 1.5) for i,w in enumerate(words)):return None
        frames=round(words[-1]['end_s']*RATE)
        return observation.span.start+frames if .6*RATE<=frames<=6*RATE else None
    except (ValueError,TypeError,KeyError,AssertionError):return None

def verified_anchor(first,second,evidence):
    """Require two independently observed windows plus scoped acoustic LID.

    All lexical tokens, including repetitions, numbers and negation, must agree.
    A proposal alone never certifies words; both supplied observations must
    meet the acoustic scores, exact-token and timing checks below.
    A normal final ASR still verifies the resulting partition independently.
    """
    from server.pipeline.live_clauses import _comparison_tokens
    if (first.language!='en' or second.language!='en' or first.span.source!=second.span.source
            or first.span.start!=second.span.start or not first.span.end<second.span.end
            or proposal_end(first) is None):return None
    try:
        old=lexical(first);all_new=lexical(second);new=all_new[:len(old)]
        if len(new)!=len(old) or [_comparison_tokens(w['word'])for w in old]!=[_comparison_tokens(w['word'])for w in new]:return None
        for words in(old,new):
            scores=[w['probability']for w in words]
            discourse=DISCOURSE
            is_discourse=lambda word:word['word'].strip().strip('.,!?;:').casefold()in discourse
            content=[word['probability']for word in words if not is_discourse(word)]
            # Agreement still includes every interjection, count and negative.
            # Low-confidence discourse markers cannot weaken content checks.
            average=[word['probability']for word in words if not(is_discourse(word)and word['probability']<.5)] if len(content)>=2 else scores
            if (any(not math.isfinite(v)for v in scores) or scores[0]<.35
                    or any(w['probability']<(.35 if is_discourse(w)else .5)for w in words[1:])
                    or sum(average)/len(average)<.8 or scores[-1]<.85):return None
            # A leading DTW word can include preceding silence. Only the end
            # clock partitions PCM; keep the onset and demand stronger body
            # confidence in BOTH fresh decodes before accepting this exception.
            long_onset=(words[0]['start_s']==0 and 1.5<words[0]['end_s']<=2
                and scores[0]>=.5 and min(scores[1:])>=.85
                and sum(scores[1:])/len(scores[1:])>=.9)
            if any(not .04<=w['end_s']-w['start_s']<=(2 if i==0 and long_onset else 1.5)
                   for i,w in enumerate(words)):return None
        if any(abs(a['end_s']-b['end_s'])>.12 for a,b in zip(old,new)):return None
        first_onsets=lexical_onsets(first);second_onsets=lexical_onsets(second)
        if any(abs(a['start_s']-b['start_s'])>.12 and abs(first_onsets[i]-second_onsets[i])>.12
               for i,(a,b)in enumerate(zip(old,new))):return None
        last=max(old[-1]['end_s'],new[-1]['end_s'])
        if len(all_new)>len(old)and all_new[len(old)]['start_s']<last:return None
        body=AudioSpan(first.span.source,first.span.start,first.span.start+round(last*RATE))
        covered=[item.span.end for item in evidence if item.language=='en'and item.applies_to(body)]
        if not covered:return None
        # Quantized word ends can clip the audible final syllable. Keep at most
        # one clock tolerance, within acoustic LID and before a following word.
        boundary=min(body.end+round(.12*RATE),max(covered),first.span.end,second.span.end)
        if len(all_new)>len(old):boundary=min(boundary,first.span.start+round(all_new[len(old)]['start_s']*RATE))
        span=AudioSpan(body.source,body.start,boundary)
        return LanguageAnchor(span,'en',first.text)
    except (ValueError,TypeError,KeyError,AssertionError):return None


def missing_english_lead(result):
    """A leading Korean word swallowed time already observed as English.

    This only gates a new acoustic investigation. It never nominates words or
    an audio boundary, and absent/malformed alignment provides no evidence.
    """
    try:
        words=result.get('word_timings',[])
        if not isinstance(words,list) or ''.join(w['word']for w in words)!=result.get('text'):return False
        first=next((w for w in words if any(c.isalnum()for c in w['word'])),None)
        if first is None or not any('가'<=c<='힣'for c in first['word']):return False
        a,b=first['start_s'],first['end_s']
        if not all(type(v)in(int,float)and math.isfinite(v)for v in(a,b))or not 0<=a<=b:return False
        return a>=.4 or b-a>=1.5
    except (ValueError,TypeError,KeyError):return False
