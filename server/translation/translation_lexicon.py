"""Bounded public word senses for Khmer; no network or private utterance cache."""
import json
from pathlib import Path
import re
import unicodedata
import regex

INSTRUCTION=(' The user JSON contains text and lexical_hints. Translate only text. lexical_hints are dictionary senses for exact Khmer content words in the source, not additional speech or events. Use a listed sense supported by the source; retain each explicit substance name and numeric value rather than a generic category. Never omit a substance or invent a scene. Preserve negative answers and repetitions. User reference_context preferred spellings take precedence for matching terms.')
INSTRUCTION+=' Keep each action attached to its stated subject and object. Do not replace the subject of a later clause with an earlier action.'
PART_INSTRUCTION=' lexical_hints contains dictionary senses only for exact words in that source item. Keep each specific substance, quantity, subject and object attached to its original item. Do not copy words or facts from another item or from unused dictionary senses.'
_trie=None
_catalog=None
_units=()
_ambiguous=frozenset()

def hints(text):
    global _trie,_units,_catalog,_ambiguous
    if _trie is None:
        data=json.loads((Path(__file__).resolve().parents[2]/'config/khmer-lexicon.json').read_text())
        entries=data['entries']
        _ambiguous=frozenset(term for term,senses in entries.items()if len(senses)>2)
        _catalog={term:'; '.join(senses[:2])for term,senses in entries.items()}
        _units=tuple(word for word,senses in entries.items() if any(re.search(r'\b(?:century|year|month|week|day|hour|minute|second|metre|meter|kilogram|litre|liter)\b',s,re.I) for s in senses))
        _trie={}
        for term,senses in entries.items():
            pos=set(data['parts_of_speech'][term]);numeral='num' in pos
            # This is a lexical backstop, not a forced segmentation of every
            # function word. Longer nouns/names avoid misleading particle senses.
            selected=numeral or (pos.intersection({'noun','name'}) and not pos.intersection({'verb','adj','adv','prep','pron','particle','conj','det'}))
            key=re.sub(r'[\s\u200b\ufeff]','',term);node=_trie
            for char in key:node=node.setdefault(char,{})
            node[None]=(term,senses[:2],numeral,selected)
    # Whitespace is ignored only during dictionary lookup. The original source
    # remains byte-identical in the prompt, source revisions, UI and archive.
    lookup=re.sub(r'[\s\u200b\ufeff]','',unicodedata.normalize('NFC',text))
    corrective='មិនមែន' in text
    result=[];seen=set();i=0
    while i<len(lookup):
        if not '\u1780'<=lookup[i]<='\u17ff' or unicodedata.category(lookup[i]).startswith('M') or i and lookup[i-1]=='\u17d2':i+=1;continue
        node=_trie;j=i;match=None
        while j<len(lookup) and lookup[j]in node:
            node=node[lookup[j]];j+=1
            if None in node and (j==len(lookup) or not unicodedata.category(lookup[j]).startswith('M')):match=(j,node[None])
        if match:
            i,(term,senses,numeral,selected)=match
            if not selected or corrective and term in _ambiguous:continue
            if len(term)<4 and not numeral and not regex.search(r'(?<![\p{L}\p{M}])'+regex.escape(term)+r'(?![\p{L}\p{M}])',text):continue
            if numeral and not regex.search(r'(?<![\p{L}\p{M}])'+regex.escape(term)+r'(?![\p{L}\p{M}])',text) and not any(lookup.startswith(unit,i)for unit in _units):continue
            if term not in seen:result.append({'term':term,'senses':senses});seen.add(term)
        else:i+=1
    # Prefer longer content words over particles; the source stays in full.
    selected=sorted(range(len(result)),key=lambda n:-len(result[n]['term']))[:6]
    return [result[n]for n in sorted(selected)]

def messages(rows,text,lexical):
    data={'lexical_hints':{item['term']:'; '.join(item['senses']) for item in lexical},'text':text}
    if 'reference_context' in rows[0]['content']:data['reference_context']=json.loads(rows[1]['content'])['reference_context']
    return [{'role':'system','content':rows[0]['content'].replace('utterance','text')+INSTRUCTION},
            {'role':'user','content':json.dumps(data,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e')}]


def public_hints(value):
    if _catalog is None:hints('')
    return isinstance(value,dict) and 1<=len(value)<=6 and all(isinstance(term,str) and isinstance(sense,str) and _catalog.get(term)==sense for term,sense in value.items())
