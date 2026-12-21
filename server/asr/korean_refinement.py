"""Conservative final-only Korean decoding with the same Qwen3-ASR family."""
import re


def negative(text):
    return bool(re.search(r'아니|않|없|모르|(?:^|\s)(?:안|못)|지\s*(?:마|말)',text))


def eligible(text):
    return bool(re.search(r'[가-힣]',text) and not negative(text))


def numbers(text):
    """Compare quantities, including Sino-Korean forms before explicit units."""
    values=[]
    for match in re.finditer(r'\d+(?:[.,]\d+)*|(?<![가-힣])([일이삼사오육칠팔구십백천만]{1,12})(?=\s*(?:년|개월|명|개|원|시|분|초|살|번|미터|킬로그램))',text):
        if not match[1]:values.append((match.start(),match.group().replace(',','')));continue
        total=section=number=0
        for char in match[1]:
            if char in '일이삼사오육칠팔구':number='일이삼사오육칠팔구'.index(char)+1
            elif char=='만':total+=(section+number or 1)*10000;section=number=0
            else:section+=(number or 1)*{'십':10,'백':100,'천':1000}[char];number=0
        values.append((match.start(),str(total+section+number)))
    return tuple(value for _,value in values)


def numeric_confirmation_needed(original,candidate):
    # A currency immediately qualifying taste is an observed acoustic ambiguity.
    # Real prices, changed quantities and arbitrary dropped numbers stay guarded.
    return bool(re.search(r'\d[\d,]*원\s+맛',original)
                and len(numbers(original))==1 and not numbers(candidate.get('text',''))
                and '맛'in candidate.get('text','') and valid(original,candidate))


def valid(original,candidate):
    text=candidate.get('text','')
    from .korean_vocabulary import PRODUCTS,name_occurrences,shaving_cue
    from .korean_name_edge import nomination,_original_spans
    compact=lambda value:re.sub(r'\s','',value)
    # Preserve the fresh primary's precise phonetic uncertainty even without
    # a domain cue. This veto supplies no spelling and adopts no other words.
    # Count the entire family so one retained occurrence cannot hide a loss.
    for brand in nomination(original):
        if len(_original_spans(text,brand))<len(_original_spans(original,brand)):return False
    # A current owned near-name is uncertainty to preserve, not authority to
    # replace it with a dictionary word. Reject only losing all such evidence
    # in the same public-brand family; no preview or hint supplies this cue.
    if shaving_cue(original):
        for name,_ in PRODUCTS:
            brand=name.split()[0]
            if (any(not exact for _,_,exact in name_occurrences(original,brand))
                    and not name_occurrences(text,brand)):return False
    # A second decoder must not erase an already exact public proper name.
    for name,_ in (*PRODUCTS,('수염','면도'),('프로그램','방송')):
        for term in (name,name.split()[0]):
            if compact(term)in compact(original) and compact(term)not in compact(text):return False
    return bool(candidate.get('type')=='result' and candidate.get('language')=='ko'
                and candidate.get('reliable') and re.search(r'[가-힣]',text)
                and not candidate.get('repetition_rejected') and not candidate.get('decode_cap_reached')
                and .5*len(original)<=len(text)<=2*len(original) and not negative(text))


def accept(original,candidate,confirmation=None):
    if not valid(original,candidate):return False
    if numbers(original)==numbers(candidate['text']):return True
    if confirmation is not None and numeric_confirmation_needed(original,candidate):
        from .qwen_sentences import signature
        return valid(original,confirmation) and signature(candidate['text'])==signature(confirmation.get('text',''))
    return False
