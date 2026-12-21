"""Session-local reference for a recent ingredient naming question.

No source replacement or video lookup: a dictionary sense plus a confirmed
question can disambiguate a repeated phonetic echo in the following comparison.
"""
import re
import json
from .translation_fidelity import annotations,_SENSES

_INITIAL='g kk n d tt r m b pp s ss _ j jj ch k t p h'.split()
_VOWEL='a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i'.split()
_FINAL='_ g kk gs n nj nh d l lg lm lb ls lt lp lh m b bs s ss ng j ch k t p h'.split()

def _syllable_key(text):
    result=[]
    for char in text:
        index=ord(char)-0xAC00
        if 0<=index<11172:
            result.extend((_INITIAL[index//588],_VOWEL[index//28%21],_FINAL[index%28]))
    return ''.join(result).replace('_','')

def _distance(a,b):
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        following=[i]
        for j,y in enumerate(b,1):following.append(min(following[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=following
    return row[-1]

def _echo_matches(expected,echo):
    # English ASR alternates long-vowel spellings and can retain a Korean
    # particle after a foreign noun. Compare only; never rewrite source text.
    if _named_food(echo):return False
    value=re.sub(r'u{2,}','u',re.sub(r'o{2,}','u',echo)).replace('z','s')
    value=re.sub(r'c(?=[eiy])','s',value)
    forms=[value]+[value[:-len(s)]for s in ('na','neun','nun','ga','wa','do','reul','eul','yo')if value.endswith(s)and len(value)>len(s)+2]
    return any(_distance(expected,form)<=3 and _distance(expected,form)/max(len(expected),len(form))<=.6 for form in forms)


def _named_food(word):
    # These actual food names are counterevidence to a phonetic echo, never
    # replacement vocabulary. In particular sundae must not become sunmu.
    return word in _SENSES or word.rstrip('s') in _SENSES or word in ('sujebi','sundae','carrot')


def _weak_naming_reference(expected,echo,following,text):
    """A repeated unknown near-sound can request context, not establish identity."""
    if (not expected or not following or _named_food(echo)
            or echo!=following[1].casefold() or echo[:2]!=expected[:2]):return False
    if not re.search(r'\btexture\b',text,re.I) or not re.search(r'\bflavou?r\b',text,re.I):return False
    comparison=re.search(r'\bthan\s+(?:the\s+)?Korean\s+([A-Za-z][A-Za-z-]{1,19})\b',text,re.I)
    if not comparison or comparison[1].casefold()!=echo:return False
    distance=_distance(expected,echo)
    return distance<=4 and distance/max(len(expected),len(echo))<=2/3

def ingredient_question(text):
    """A dictionary candidate for a narrowly formed ingredient naming query."""
    query=annotations(text,'English','Korean').get('language_questions')
    if not query or len(text)>120:return None
    source=query[0]['term'].casefold();term=source
    if term not in _SENSES:
        # British post-vocalic r can disappear in an ASR spelling. A candidate
        # must retain all other consonants and be an unambiguous close word.
        def keys(word):
            variants=(word,re.sub(r'(?<=[aeiou])r(?=[^aeiou]|$)','',word))
            return {re.sub('[aeiou]','',v)for v in variants}
        choices=[( _distance(source,word),word)for word in _SENSES
                 if keys(source)&keys(word) and _distance(source,word)<=2]
        choices.sort()
        if not choices or len(choices)>1 and choices[0][0]==choices[1][0]:return None
        term=choices[0][1]
    sense=_SENSES[term];korean=re.match(r'[가-힣 ]+',sense)
    return {'source_term':query[0]['term'],'term':term,'korean':korean.group().strip()}if korean else None

_KO_HOMONYMS = re.compile(
    r'(?<![가-힣])(?:굴|무|배|밤|말|눈|김|감|파|장)(?:이|가|은|는|을|를|의|도|만|면|고|이랑|랑|과|와|에서|으로|로|에|\s|[.,!?]|$)'
)
_FOOD_TOPIC_CUES = re.compile(
    r'(?:oyster|turnip|radish|emulsion|yolk|flavour|flavor|taste|texture|dish|food|chef|beef|meat|tartar|milder|delicious|eat|eating|먹|맛|향|식감|순무|고기|음식|요리|굴)',
    re.I,
)


class TermMemory:
    def __init__(self):
        self.questions={}
        self.subjects={}
        self.latest_subjects={}
        self.recent={}

    @staticmethod
    def _speaker(speaker_id,speaker_status):
        # Provisional/mixed IDs cannot establish subject continuity. A missing
        # status keeps the standalone legacy API usable without diarization.
        return speaker_id if speaker_id is not None and speaker_status in (None,'new','matched','tracked') else None

    def observe(self,source,language,text,end,*,speaker_id=None,speaker_status=None):
        if text and text.strip():
            ring=self.recent.setdefault(source,[])
            ring.append((end,language,text.strip()))
            if len(ring)>8:del ring[:-8]
        from .translation_subjects import explicit_subject,honorifics
        speaker=self._speaker(speaker_id,speaker_status)
        key=(source,speaker)
        role=explicit_subject(text) if language=='ko' else None
        if role or language!='ko' or not honorifics(text):
            # An explicit role switch blocks stale borrowing, but does not
            # erase the other speakers' third-person topics.
            confirmed=bool(speaker is not None and speaker_status in ('new','matched','tracked'))
            self.subjects[key]=(end,text,role,confirmed)
            self.latest_subjects[source]=key
            # Memory is session-local and bounded even on long meetings.
            if len(self.subjects)>64:
                oldest=min(self.subjects,key=lambda item:self.subjects[item][0])
                self.subjects.pop(oldest)
        if language!='en':return
        query=annotations(text,'English','Korean').get('language_questions')
        if not query:return
        # A new question supersedes a previous one, including an unsupported
        # word. Only confirmed source events call this method.
        self.questions.pop(source,None)
        ingredient=ingredient_question(text)
        if ingredient:self.questions[source]=(end,text,ingredient['term'],ingredient['korean'])

    def question_for_asr(self,source,start):
        entry=self.questions.get(source)
        if not entry or not -.1*16000<=start-entry[0]<=10*16000:return ''
        return entry[1]

    def context(self,base,source,language,target,start,text,*,speaker_id=None,speaker_status=None):
        # A caller may reuse a previous snapshot as a base. Internal evidence
        # must be regenerated for this utterance, never inherited by accident.
        if '_subject_reference' in base:base={k:v for k,v in base.items() if k!='_subject_reference'}
        if (language,target)==('ko','en'):
            from .translation_subjects import honorifics,explicit_subject,subject_mentions
            key=self.latest_subjects.get(source)
            prior=self.subjects.get(key)
            cues=honorifics(text)
            # An explicit current subject outranks a previous topic. A quoted
            # mention never creates either the stored or the current role.
            if (prior and prior[2] in ('third','unresolved') and 0<=start-prior[0]<=4*16000
                    and cues and not explicit_subject(text)):
                speaker=self._speaker(speaker_id,speaker_status)
                same=speaker is not None and key==(source,speaker)
                continuity=('Same identified speaker; this can support topic continuity, not prove it.' if same else
                            'Speaker changed or is uncertain. This is a possible prior topic only; '
                            'do not resolve an omitted subject from this reference alone, and do not convert '
                            'a prior addressee into the current speaker.')
                subjects=subject_mentions(prior[1])
                if prior[2]=='unresolved':
                    continuity+=(' The honorific title does not distinguish an addressee from a third person; do not fix it to they or you. '
                                 'If continuity is supported, retain the exact named/titled referent as a noun subject. Do not infer gender.')
                subject={key:subjects[-1][key] for key in ('source','role')} if subjects else None
                reference=('Previous confirmed Korean source (context only, not additional speech): '
                           +json.dumps({'text':prior[1], 'recent_explicit_subject':subject},ensure_ascii=False)+' '+continuity)
                internal=None
                if same and prior[2]=='third' and prior[3] and speaker_status in ('new','matched','tracked'):
                    from .translation_subjects import validate_subject_reference
                    internal=validate_subject_reference({'source':prior[1],'subject':subjects[-1]['source'],
                        'role':'third','same_speaker':True},text)
                if internal is not None:
                    # Keep private grammatical evidence out of the user's
                    # topic and its public 500-character validation budget.
                    base={**base,'enabled':True,'_subject_reference':internal}
                else:
                    topic='\n'.join(filter(None,(base.get('topic',''),reference)))
                    if len(topic)<=500:base={**base,'enabled':True,'topic':topic}
            if _KO_HOMONYMS.search(text):
                recent=[item[2] for item in self.recent.get(source,())
                        if 0<=start-item[0]<=30*16000 and item[2]!=text.strip()
                        and _FOOD_TOPIC_CUES.search(item[2])][-2:]
                if recent:
                    excerpt=' | '.join(recent)[:220]
                    hint=f'Recent transcript (context only for word sense, not additional speech): {excerpt}'
                    topic='\n'.join(filter(None,(base.get('topic',''),hint)))
                    if len(topic)<=500:base={**base,'enabled':True,'topic':topic}
        entry=self.questions.get(source)
        if not entry or (language,target)!=('en','ko'):return base
        end,question,term,korean=entry
        if not -.1*16000<=start-end<=10*16000:return base
        match=re.match(r'\s*(?:Ah|Oh)[,，]?\s+([A-Za-z][A-Za-z-]{1,19})[.!?,]?',text,re.I)
        if not match:return base
        echo=match[1].casefold()
        expected=_syllable_key(korean)
        following=re.search(r'\bKorean\s+([A-Za-z][A-Za-z-]{1,19})\b',text,re.I)
        elliptical=bool(re.search(r'\bthan\s+(?:the\s+)?Korean[.!?]',text,re.I))
        strong=(expected and _echo_matches(expected,echo)
                and (following and _echo_matches(expected,following[1].casefold()) or elliptical)
                and re.search(r'\b(?:texture|flavou?r|taste)\b',text,re.I))
        if strong:
            reference=(f'Previous confirmed question: {question} The current English speaker repeats the Korean name being discussed. '
                       f'The initial word {echo!r} can be a phonetic ASR spelling of that cited name, not a new topic. '
                       f'The Korean comparison can omit the repeated ingredient noun. '
                       f'This reference is not additional speech. Public dictionary: {term} = {korean}.')
        else:return base
        # This small internal addition is never written into the user's meeting
        # context or shared instruction cache. Snapshot capture freezes it.
        return {**base,'enabled':True,'topic':'\n'.join(filter(None,(base.get('topic',''),reference)))}
