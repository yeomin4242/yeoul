"""Finite conversational endings shared by live and reading boundaries.

These nominate a clause only. Independent word clocks, positive following
speech and final ASR still verify its audio; modifiers are not sentence ends.
"""
import re

_PREDICATE=re.compile(
    r'(?:습니다|합니다|입니다|세요|어요|아요|네요|해요|예요|이에요|에요|거든요|'
    r'더라고(?:요)?|(?:은데|는데|던데)(?:요)?|겠어|같아|해줘|자고|야지|'
    r'[았었였했왔갔됐]다)[.!?]?$')
_HORTATIVE=re.compile(
    r'(?:(?<![가-힣])(?:보자|먹자|마시자)|(?:해보자|가보자|살펴보자|시작하자|걸보자))[.!?]?$')
_NEGATIVE_COPULA=re.compile(r'아니(?:잖아(?:요)?|죠|지|야|다)[.!?]?$')

def closed_predicate(text):
    return bool(_PREDICATE.search(text.rstrip()) or _HORTATIVE.search(text.rstrip())
                or _NEGATIVE_COPULA.search(text.rstrip()))

def ambiguous_comparison(text):
    """Qwen can hear attributive 똑같은 as finite 똑같아 before a late 아니다."""
    return bool(re.search(r'(?:다|모두|전부)\s*똑같(?:아(?:요)?|다)[.!?]?$',text.rstrip()))
