"""Recheck an English loanword opening after a Korean source, using real PCM."""
import re
from .qwen_sentences import candidates

def ambiguous(text,caption):
    prior=getattr(caption,'left_context_language','')or getattr(caption,'previous_language','')
    if (getattr(caption,'language','')=='ko' and getattr(caption,'language_confirmed',False)
            and korean_content(getattr(caption,'text',''))):return True
    return bool(prior=='ko' and re.match(r'^(?:(?:ah|oh)[,!]?\s+)?(?:okay|ok)\b',text,re.I))

def korean_content(text):
    hangul=re.findall('[가-힣]',text);letters=sum(c.isalpha()for c in text)
    # Repeated 오케이 alone is not Korean language evidence. Require a real
    # finite Korean clause as well as substantial non-Latin lexical content.
    return len(hangul)>=8 and len(hangul)/max(1,letters)>=.75 and bool(candidates(text,'ko'))
