"""Annotate a narrow, explicit Korean won amount without changing its source.

This intentionally does not parse large units, decimals, signs, ranges, or
split/connected numerals. Unsupported forms must not yield a smaller suffix
amount. Unspaced single-digit forms such as 일원 are ambiguous ordinary nouns.
"""
import re


_DIGITS={char:value for value,char in enumerate('일이삼사오육칠팔구',1)}
_UNITS={'천':1000,'백':100,'십':10}
_INTEGER=re.compile(r'(?:[일이삼사오육칠팔구]?천)?(?:[일이삼사오육칠팔구]?백)?(?:[일이삼사오육칠팔구]?십)?[일이삼사오육칠팔구]?')
_AMOUNT=re.compile(r'(?<![\w가-힣])([일이삼사오육칠팔구십백천]+)([ \t]*)원')
# Only clearly grammatical currency continuations, never arbitrary noun tails.
_AFTER=re.compile(r'(?:이(?:고|며|면|라|야|었|에|겠|지)|입|을|은|에|도|만|부터|까지|으로|짜리|정도|과|와)')
_PREVIOUS_NUMBER=re.compile(r'(?:[영공일이삼사오육칠팔구십백천만억조점\d.,]+)(?:과|와|하고|이나|나|에서|부터|까지)?$')
_UNSUPPORTED_WORDS={'마이너스','음수','플러스','점','콤마','내지','또는','혹은','그리고','및','에서','부터'}


def _integer(text):
    if not text or not _INTEGER.fullmatch(text):return None
    total=0;digit=None
    for char in text:
        if char in _DIGITS:digit=_DIGITS[char]
        else:
            total+=(digit if digit is not None else 1)*_UNITS[char]
            digit=None
    return total+(digit or 0)


def annotations(text):
    result=[]
    for match in _AMOUNT.finditer(text):
        numeral,space=match[1],match[2]
        # 일원/이원/삼원 can be an organization member, duality, a name, etc.
        if len(numeral)==1 and numeral in _DIGITS and not space:continue
        value=_integer(numeral)
        if value is None:continue
        tail=text[match.end():]
        if tail and (tail[0].isalnum() or tail[0]=='_') and not _AFTER.match(tail):continue
        prefix=text[:match.start()].rstrip(" \t\n([{\"'“‘")
        if prefix:
            if prefix[-1]in '-−–—+/':continue
            previous=re.search(r'[^\s]+$',prefix)
            previous=previous.group().strip("([{\"'“‘)]}\"'”’") if previous else ''
            if (previous in _UNSUPPORTED_WORDS or _PREVIOUS_NUMBER.fullmatch(previous)
                    or re.fullmatch(r'(?:음수|마이너스|플러스)(?:인|로|의)?',previous)):continue
        result.append({'source':match.group(),'value':value,'unit':'KRW',
                       'start_char':match.start(),'end_char':match.end()})
    return result
