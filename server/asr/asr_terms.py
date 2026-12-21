"""Public spellings heard earlier in this caption; candidates, never source truth."""
import re


def observe(caption,text):
    if getattr(caption,'language','')!='ko':return
    from .korean_vocabulary import PRODUCTS
    found=[];compact=re.sub(r'\s','',text)
    for name,_ in PRODUCTS:
        for term in (name,name.split()[0]):
            if term.replace(' ','')in compact:found.append(term)
    for term in ('수염','프로그램'):
        if re.search(r'(?<![가-힣])'+term+r'(?=\s|[이을은는가도의에]|부터|까지|[.!?]|$)',text):found.append(term)
    caption.recognition_terms=tuple(dict.fromkeys((*getattr(caption,'recognition_terms',()),*found)))[:8]
