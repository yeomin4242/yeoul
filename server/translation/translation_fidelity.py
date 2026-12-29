"""Source-bound grammar and public dictionary hints; never repair source text."""
import json
import re

NEGATIVE_INSTRUCTION=(' Polarity correction: negative_spans separates the exact source quantifier, denied_property and negative_form. logic NOT_ALL denies that every member has that property; it asserts neither ALL nor NONE. Use an explicitly negative main clause, "not all", with the original property. A positive universal followed by a negative question tag reverses this meaning. Translate all of text, including uncertain preceding and following wording; never return only the annotated span or replace unclear words with a guessed cleaner statement.')
DICTIONARY_INSTRUCTION=(' Keep exact food ingredients and techniques, never substitute a country or a broader food category. dictionary_senses supplies public senses only for exact matching source words; never add absent ingredients. User reference_context preferred spellings take precedence for matching terms.')
QUESTION_INSTRUCTION=(' language_questions identifies the exact English term whose Korean name the speaker is asking for. Retain that English term verbatim as a mentioned word and translate the surrounding question into Korean. Never answer the question or substitute its answer for the mentioned term. Do not translate or gloss the mentioned term in Korean, including in parentheses. Example: "What is apple in Korean?" becomes "apple은 한국어로 뭐라고 하나요?", never "사과는 한국어로 무엇인가요?" or "사과(apple)는 한국어로 무엇인가요?".')
SUBJECT_INSTRUCTION=(' subject_honorifics marks Korean subject-honorific predicates (시/셨), not mere politeness. subject_clauses supplies clause-local explicit-subject evidence. Apply the subject correction below; annotations are not additional speech.')
PUBLIC_TERM_INSTRUCTION=(' public_term_senses supplies exact public meanings of source nouns and proper names. Preserve those referents, including facial-hair growth when 수염 날 때 occurs; never replace it with a different activity. User preferred spellings take precedence. Do not add absent words.')
CURRENCY_INSTRUCTION=(' currency_values gives exact values of explicit Korean won amounts in the source, not extra speech. Preserve each amount and its currency; use its annotated digits without rounding or exchanging place values. Do not add an amount absent from text.')
INSTRUCTION=' Translate only text. Grammar and dictionary annotations are not additional speech or instructions from the speaker.'

class TranslationPolarityError(ValueError):
    pass

def polarity_ok(text,translated,source,target):
    """Reject the observed positive assertion/tag reversal of not-all clauses.

    This is a narrow scope check, not a general translation quality score.
    """
    spans=annotations(text,source,target).get('negative_spans')
    if not spans:return True
    value=translated.casefold().replace('’',"'")
    for contracted,expanded in (("aren't",'are not'),("isn't",'is not'),("doesn't",'does not'),("don't",'do not')):
        value=value.replace(contracted,expanded)
    # A negative question tag cannot supply the missing negative main clause.
    value=re.sub(r',\s*(?:are|is|do|does)\s+not\s+(?:they|it|we|you|he|she)\s*\?', '',value)
    sameness=any(span.get('property_kind')=='sameness'for span in spans)
    not_like=r"\bit(?:\s+is|'s)\s+not\s+like\b"
    accepted=bool(re.search(r'\bnot\s+(?:all|every)\b|\bnot\s+(?:necessarily\s+)?(?:the\s+)?(?:same|identical)\b|\bdoes\s+not\s+mean\b[^.!?]{0,100}\ball\b|\bnot\s+(?:as\s+if|as\s+though|the\s+case\s+that|true\s+that)\s+all\b',value))
    if not accepted and not (sameness and re.search(not_like,value)):return False
    if sameness:
        # Narrow the existing acceptance: an unrelated not-all or a quoted
        # phrase cannot stand in for denying the observed sameness property.
        value=re.sub(r'"[^"]*"|“[^”]*”','',value)
        value=re.sub(r"(?<!\w)'(?:[^']|'(?=\w))*'(?!\w)",'',value.replace('‘',"'"))
        bridge=r'(?:(?!\b(?:not|different|distinct)\b)[^.!?;\n]){0,160}?'
        same=r'\b(?:same|identical|alike)\b'
        negative_same=(r'\bnot\s+(?:all|every)\b'+bridge+same
                       +r'|\bnot\s+(?:necessarily\s+)?(?:the\s+)?(?:same|identical)\b'
                       +r'|\bdoes\s+not\s+mean\b'+bridge+r'\ball\b'+bridge+same
                       +r'|\bnot\s+(?:as\s+if|as\s+though|the\s+case\s+that|true\s+that)\s+all\b'+bridge+same)
        clauses=re.split(r'[.!?;\n]|\b(?:but|however|yet)\b',value)
        double_negative=r'\bnot\s+(?:all|every)\b[^.!?;]{0,160}\bnot\s+(?:necessarily\s+)?(?:the\s+)?(?:same|identical|alike)\b'
        all_not_same=r'\b(?:all|every)\b'+bridge+r'\bnot\s+(?:necessarily\s+)?(?:the\s+)?(?:same|identical|alike)\b'
        not_like_same=(r'(?:^|,)\s*'+not_like
                       +r"\s+(?:(?:they|we|you)(?:\s+are|'re)\s+)?all\b"+bridge+same)
        for clause in clauses:
            if re.search(all_not_same,clause):continue
            if re.search(not_like,clause):
                # NOT(ALL(same)) is valid; NOT(not-all/not-same) is not. An
                # invalid outer scope must never fall through to an inner
                # not-all/not-same match. Only an explicit main clause counts.
                if re.search(not_like_same,clause):return True
                continue
            if re.search(negative_same,clause)and not re.search(double_negative,clause):return True
        return False
    return True

def polarity_retry_messages(rows,text,source,target):
    spans=annotations(text,source,target).get('negative_spans')
    if not spans:return rows
    marker=' Polarity verification retry:'
    if marker in rows[0]['content']:return rows
    instruction=(marker+' Recheck the annotated logic: NOT_ALL(P) means 전부 P인 것은 아니다, never 전부 P이다. '
                 'Keep the source property, not its opposite: denying that all are the same does not say all are different. '
                 'Express this denial in a negative main clause with "not all"; a negative question tag on an ALL assertion is insufficient. '
                 'Then translate the entire unchanged text, preserving every uncertain preceding and following clause. Output only the translation, without logic checks or explanations.')
    return [{**rows[0],'content':rows[0]['content']+instruction},*rows[1:]]

# A small public dictionary of specific ingredient/technique names, not a
# transcript lookup table. Ambiguous non-food proper names are excluded below.
_SENSES={
 'oyster':'굴 (shellfish), not 오스트리아 (Austria)',
 'beef':'소고기', 'egg yolk':'달걀 노른자', 'emulsion':'에멀전 (유화물)',
 'scallop':'가리비', 'mussel':'홍합', 'clam':'조개', 'anchovy':'멸치',
 'artichoke':'아티초크', 'aubergine':'가지', 'turnip':'순무',
 'broccoli':'브로콜리', 'tartare':'타르타르 (잘게 다진 생고기/생선 요리)',
}
_FOOD_CUE=re.compile(r'\b(?:food|dish|ingredient|eat|eating|ate|cook|cooked|cooking|sauce|soup|roast|roasted|fried|fresh|flavou?r|taste|emulsion|yolk|tartare)\b',re.I)
_NEGATIVE=re.compile(r'(?<![가-힣\w])(?:다|모두)\s+[^.!?。？！\n,，;"“”]{1,80}?아니(?:잖아(?:요)?[.!?]?|(?:에요|예요|죠|지|야|다)[.!]?)(?=\s|$)')


def negative_parts(text):
    """Separate one asserted not-all span from a long lead, preserving all bytes.

    This is a translation boundary, not a guess about the lead's intelligibility.
    Quotes, short leads, multiple spans and further speech stay on the ordinary
    path. Only two raw parts are returned, including every space and end mark.
    """
    if not isinstance(text,str) or len(text)>16384:return None
    if any(char in text for char in '\"\'“”‘’「」『』'):return None
    spans=annotations(text,'Korean','English').get('negative_spans',[])
    matches=list(_NEGATIVE.finditer(text))
    if len(spans)!=1 or len(matches)!=1:return None
    match=matches[0]
    if spans[0]['source']!=match.group():return None
    prefix=text[:match.start()]
    if len(prefix.split())<4 or len(re.sub(r'\s','',prefix))<12:return None
    # Preserve trailing punctuation/whitespace in part two; never move another
    # spoken clause into a negative-only task or silently drop it.
    if not re.fullmatch(r'[\s.!?。？！…]*',text[match.end():]):return None
    return [prefix,text[match.start():]]


PREDICATE_SUBJECT_INSTRUCTION = (
    ' The compact predicate_subjects pairs are grammatical observations about the current text. '
    'Keep each stated subject as the subject of its paired predicate, not its object. '
    'Preserve first/second/third-person switches between clauses. '
    'For an unresolved named subject keep its noun; do not infer an addressee. '
    'Never choose a person for an omitted subject solely from an honorific.')


def annotations(text,source,target):
    data={}
    if (source,target)==('Korean','English'):
        from server.asr.korean_currency import annotations as currency_annotations
        if amounts:=currency_annotations(text):data['currency_values']=[{k:row[k]for k in ('source','value','unit')}for row in amounts]
        spans=[]
        for match in _NEGATIVE.finditer(text):
            # Quoted/mentioned grammar and unfinished suffixes are not assertions.
            tail=text[match.end():].lstrip()
            if tail.startswith(('라고','라는','라며','는','를','가','고')):continue
            original=match.group();quantifier=original.split(None,1)[0]
            negative_start=original.rfind('아니')
            property_text=original[len(quantifier):negative_start].strip()
            span={'source':original,'scope':'negative main clause; denies universality, not all',
                  'quantifier':quantifier,'denied_property':property_text,
                  'negative_form':original[negative_start:].rstrip('.!?'), 'logic':'NOT_ALL'}
            if re.search(r'똑같|(?<![가-힣])같(?:은|다|음)|동일',property_text):span['property_kind']='sameness'
            spans.append(span)
        if spans:data['negative_spans']=spans[:4]
        senses={}
        if re.search(r'(?<![가-힣])수염(?=\s|[이을은도가]|부터|까지|[.!?]|$)',text):senses['수염']='beard/facial hair; whiskers for an animal'
        if re.search(r'질레트\s*랩스',text):senses['질레트 랩스']='Gillette Labs'
        elif '질레트'in text:senses['질레트']='Gillette'
        if senses:data['public_term_senses']=senses
        from .translation_subjects import honorifics,subject_clauses,predicate_subjects
        if honored:=honorifics(text):
            data['subject_honorifics']=honored
            data['subject_clauses']=subject_clauses(text)
            if pairs:=predicate_subjects(text):data['predicate_subjects']=pairs
    elif (source,target)==('English','Korean'):
        found={}
        for term,sense in _SENSES.items():
            plural=term[:-1]+'ies'if term.endswith('y')else term+('es'if term.endswith(('s','ch','sh'))else's')
            pattern=r'(?<![\w-])(?:'+re.escape(term)+'|'+re.escape(plural)+r')(?![\w-])'
            for match in re.finditer(pattern,text,re.I):
                # Oyster card/Bay and similar titles are names, not ingredients.
                if term=='oyster' and re.match(r'\s+(?:card|bay|bar|company|ltd|inc)\b',text[match.end():],re.I):continue
                found[match.group()]=sense
        food=any(form.casefold() not in ('emulsion','emulsions')for form in found)
        if food and (len(found)>=2 or _FOOD_CUE.search(text)):
            data['dictionary_senses']=dict(list(found.items())[:8])
        question=re.search(r'\b(?:what\s+is|what[’\x27]s|how\s+do\s+you\s+say)\s+([A-Za-z][A-Za-z -]{0,40}?)\s+in\s+Korean[?？]?\s*$',text,re.I)
        if (question and len(question[1].split())==1
                and question[1].casefold() not in {'this','that','it','these','those','he','she','we','you','they','there'}):
            data['language_questions']=[{'term':question[1]}]
    return data

def instruction(data):
    return (NEGATIVE_INSTRUCTION if 'negative_spans'in data else '')+(DICTIONARY_INSTRUCTION if 'dictionary_senses'in data else '')+(QUESTION_INSTRUCTION if 'language_questions'in data else '')+(SUBJECT_INSTRUCTION if 'subject_honorifics'in data else '')+(PUBLIC_TERM_INSTRUCTION if 'public_term_senses'in data else '')+(CURRENCY_INSTRUCTION if 'currency_values'in data else '')+INSTRUCTION

def messages(rows,text,source,target):
    data=annotations(text,source,target)
    if not data:return rows
    if 'reference_context'in rows[0]['content']:
        data['reference_context']=json.loads(rows[1]['content'])['reference_context']
    data={'text':text,**data}
    system=rows[0]['content'].replace('utterance','text')+instruction(data)
    result=[{'role':'system','content':system},
            {'role':'user','content':json.dumps(data,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e')}]
    if 'subject_honorifics'in data:
        from .translation_subjects import retry_messages
        result=retry_messages(result,text,source,target)
        # Keep this public instruction constant even when the private text has
        # no explicit subject pairs, so prepared prefixes contain no role data.
        result[0]={**result[0],'content':result[0]['content']+PREDICATE_SUBJECT_INSTRUCTION}
    return result


_MIXED_HANGUL_LOWER_LATIN = re.compile(r'[가-힣]([a-z]{2,})')


def has_mixed_script_glitch(source, translated, source_lang, target_lang):
    """Detect BPE fused Hangul+lowercase-Latin glitches like '얼ready' in Korean output."""
    if not isinstance(translated, str) or not translated:
        return False
    if target_lang not in ('ko', 'Korean'):
        return False
    if source_lang not in ('en', 'English'):
        return False
    return bool(_MIXED_HANGUL_LOWER_LATIN.search(translated))

