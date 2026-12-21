"""Conservative number annotations for explicit spoken count corrections.

These are source spans, never replacement speech or inferred decisions. Unknown
number words are left alone. In particular, no age or omitted unit is inferred.
"""
import unicodedata
import regex

WORDS = {
    'ru': dict(zip(('ноль один одна одно два две три четыре пять шесть семь восемь девять десять '
                    'одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать '
                    'семнадцать восемнадцать девятнадцать двадцать тридцать сорок пятьдесят '
                    'шестьдесят семьдесят восемьдесят девяносто').split(),
                   (0,1,1,1,2,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,30,40,50,60,70,80,90))),
    'bn': dict(zip(('শূন্য এক দুই তিন চার পাঁচ ছয় সাত আট নয় দশ এগারো বারো তেরো চৌদ্দ পনেরো '
                    'ষোলো সতেরো আঠারো উনিশ বিশ ত্রিশ চল্লিশ পঞ্চাশ ষাট সত্তর আশি নব্বই').split(),
                   (0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,30,40,50,60,70,80,90)))
}
# Single Vietnamese number words can also be ordinary words (ba=father,
# năm=year). Bare words require a count classifier; compounds have a bounded
# arithmetic grammar. Unsupported powers/decimals stay in the original prompt.
VI_ONES=dict(zip('một hai ba bốn năm sáu bảy tám chín'.split(),range(1,10)))
VI_TAIL={**VI_ONES,'mốt':1,'tư':4,'lăm':5}


def vietnamese_spans(text):
    if regex.search(r'(?<![\p{L}\p{M}])(?:âm|trừ|trăm|nghìn|ngàn|triệu|tỷ|tỉ|phẩy|rưỡi|chục)(?![\p{L}\p{M}])',text,regex.I):return None
    token='(?:'+'|'.join(sorted(map(regex.escape,set(VI_TAIL)|{'mười','mươi'}),key=len,reverse=True))+')'
    pattern=r'(?<![\p{L}\p{M}\p{N}])'+token+r'(?:\s+'+token+r')*(?![\p{L}\p{M}\p{N}])'
    result=[]
    for match in regex.finditer(pattern,text,regex.I):
        words=match.group().casefold().split();value=None
        if len(words)==1:
            if (words[0]in VI_ONES or words[0]=='mười')and regex.match(r'\s+(?:mục|cái|chiếc|hộp|chai|người|yêu\s+cầu|sản\s+phẩm|tấn|lít|kg|mét|quả)(?![\p{L}\p{M}])',text[match.end():],regex.I):
                value=10 if words[0]=='mười'else VI_ONES[words[0]]
        elif len(words)==2 and words[0]=='mười'and words[1]in VI_TAIL:value=10+VI_TAIL[words[1]]
        elif len(words)in (2,3)and words[0]in VI_ONES and VI_ONES[words[0]]>=2 and words[1]=='mươi':
            if len(words)==2:value=10*VI_ONES[words[0]]
            elif words[2]in VI_TAIL:value=10*VI_ONES[words[0]]+VI_TAIL[words[2]]
        if value is None or regex.search(r'\bthứ\s+$',text[:match.start()],regex.I):return None
        result.append({'source':match.group(),'value':value,'start':match.start(),'end':match.end()})
    return result


CORRECTION = {
    'ko': r'아니라|아닌|말고', 'en': r'\bnot\b', 'ru': r'\bа\s+не\b',
    'vi': r'\bkhông\s+phải\b', 'km': r'មិនមែន', 'bn': r'(?<![\p{L}\p{M}])(?:নয়|নয়)(?![\p{L}\p{M}])'
}


def numeric_spans(text, language):
    """Annotate only unambiguous, bounded quantities in an explicit correction.

    Russian compounds are deliberately not interpreted as separate values:
    двадцать три must not be asserted to mean two independent counts, 20 and 3.
    Bengali নয় can mean nine OR not; only a suffixed count is accepted there.
    """
    pattern = CORRECTION.get(language)
    if not pattern or not regex.search(pattern, text, regex.I): return []
    # Approximate or multiple signs are not a single signed quantity.
    if language=='ru' and regex.search(r'[±∓]',text):return []
    spans=[]
    digit_pattern=(r'(?<![\p{L}\p{M}\p{N}.,+\-−﹣－＋])(?:[+\-−﹣－＋]\s*)?\p{Nd}+(?![\p{N}]|[.,]\p{N})' if language=='ru'
                   else r'(?<![\p{L}\p{M}\p{N}.,+\-])\p{Nd}+(?![\p{N}]|[.,]\p{N})')
    for m in regex.finditer(digit_pattern, text):
        digits=''.join(str(unicodedata.decimal(c)) for c in m.group() if c.isdecimal())
        if len(digits)>18:return []
        value=int(digits)*(-1 if m.group()[0] in '-−﹣－' else 1)
        spans.append({'source':m.group(), 'value':value,
                      'start':m.start(), 'end':m.end()})
    if language=='vi':
        values=vietnamese_spans(text)
        if values is None:return []
        spans.extend(values)
    words=WORDS.get(language,{})
    if language=='ru':
        number_words='|'.join(sorted(map(regex.escape,words),key=len,reverse=True))
        if (regex.search(r'[+\-−﹣－＋]\s*(?:'+number_words+r')(?![\p{L}\p{M}])',text,regex.I)
                or regex.search(r'(?<![\p{L}\p{M}])отрицательн[\p{L}\p{M}]*(?![\p{L}\p{M}])',text,regex.I)):
            return []
    sign_pattern={'ru':r'минус'}.get(language)
    sign_matches=list(regex.finditer(r'(?<![\p{L}\p{M}])(?:'+sign_pattern+r')(?![\p{L}\p{M}])',text,regex.I)) if sign_pattern else []
    used_signs=set()
    if words:
        alternation='|'.join(sorted(map(regex.escape,words),key=len,reverse=True))
        suffix=r'(?:টি|টা|খানা)' if language=='bn' else ''
        for m in regex.finditer(r'(?<![\p{L}\p{M}\p{N}])('+alternation+')'+suffix+r'(?![\p{L}\p{M}\p{N}])',text,regex.I):
            sign=next((s for s in sign_matches if s.end()<=m.start() and not text[s.end():m.start()].strip()),None)
            start=sign.start() if sign else m.start()
            if sign:used_signs.add(sign.start())
            row={'source':text[start:m.end()], 'value':words[m.group(1).casefold()]*(-1 if sign else 1), 'start':start, 'end':m.end()}
            if language=='bn' or regex.match(r'\s+пункт(?:а|ов)?\b',text[m.end():],regex.I):row['unit']='count of items'
            spans.append(row)
    if len(used_signs)!=len(sign_matches):return []
    spans.sort(key=lambda s:s['start'])
    if language=='ru' and any(not text[a['end']:b['start']].strip() for a,b in zip(spans,spans[1:])):
        return []  # Unsupported compound; never guess its composition.
    return spans if 2<=len(spans)<=16 else []


INSTRUCTION = (' Translate only text in the user JSON. numeric_spans annotates source number values and count classifiers; preserve their quantities, units and negation scope. Rejected counts describe the same object as the accepted count. Use digits for these values.')


def needs_annotation(spans):
    """Plain digit-only speech keeps the existing non-annotated prompt."""
    return any(regex.search(r'\p{L}',s['source']) for s in spans)


def annotate_parts(parts, language):
    """Attach a quantity only to the part containing its exact source span."""
    spans=numeric_spans(''.join(parts),language) if language in ('ru','bn','vi') else []
    if not needs_annotation(spans):return [[]for _ in parts]
    edges=[];total=0
    for part in parts:
        edges.append((total,total+len(part)));total+=len(part)
    if language=='ru' and any(s['value']<0 and not any(a<=s['start'] and s['end']<=b for a,b in edges) for s in spans):return [[]for _ in parts]
    result=[];offset=0
    for part in parts:
        result.append([{k:v for k,v in s.items() if k in ('source','value','unit')}
                       for s in spans if offset<=s['start'] and s['end']<=offset+len(part)])
        offset+=len(part)
    return result


PART_INSTRUCTION = (' numeric_spans annotates only the numeric values and count classifiers present in that source item. Preserve their quantities, units and negation scope. Use digits for these values. Never copy a quantity or assertion from another item.')
