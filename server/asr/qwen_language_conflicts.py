"""Resolve a Korean script/header conflict only with CTC and a PCM re-decode."""
from difflib import SequenceMatcher
from .qwen_sentences import lexical

def _korean_majority(text):
    letters=[char for char in text if char.isalpha()]
    hangul=sum('\uac00'<=char<='\ud7af'for char in letters)
    # Independent CTC still needs its stricter script verdict. A Korean
    # sentence may keep a foreign proper name in Latin spelling here.
    return hangul>=8 and hangul*2>len(letters)

def korean_conflict(result,ctc_language,selected):
    text=result.get('text','')
    return (ctc_language=='ko' and 'ko'in selected and result.get('language')in selected
            and result.get('language')!='ko' and _korean_majority(text))

def confirmed_korean(original,rechecked):
    text=rechecked.get('text','')
    return bool(rechecked.get('type')=='result' and rechecked.get('language')=='ko'
                and rechecked.get('reliable') and not rechecked.get('repetition_rejected')
                and not rechecked.get('decode_cap_reached') and _korean_majority(text)
                and SequenceMatcher(None,lexical(original.get('text','')),lexical(text),autojunk=False).ratio()>=.85)
