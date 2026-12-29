"""Conservative, context-grounded post-ASR transcript proofreading via LLM."""
import json
import re

_CODE_FENCE = re.compile(r'^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$', re.S | re.I)
_HANGUL = re.compile(r'[가-힣]')
_LATIN = re.compile(r'[A-Za-z]')
_FOREIGN_CJK = re.compile(r'[\u3040-\u30ff\u4e00-\u9fff]')

SYSTEM_PROMPT = (
    'You are a conservative post-ASR transcript proofreader for meeting recordings.\n'
    'Your task is to lightly proofread a sequence of ASR utterances from the same meeting.\n'
    'Rules:\n'
    '1. Fix ONLY clear speech-recognition errors: phonetically misheard proper nouns, '
    'place names, personal names, acronyms, domain terminology, split/merged words, '
    'and broken sentence punctuation.\n'
    '2. Use surrounding utterances, meeting_title, topic, reference_documents, and glossary '
    'to resolve domain terms and proper names accurately.\n'
    '3. Keep the original spoken language of every item. NEVER translate an item into another language.\n'
    '4. NEVER add new facts, invent speaker labels, summarize, drop clauses, or flip '
    'affirmation/negation (e.g. do not turn "do" into "don\'t" or vice versa).\n'
    '5. Preserve numbers, percentages, dates, and units unless the ASR clearly produced a '
    'phonetic misrecognition of a domain term.\n'
    '6. If an item is already accurate or ambiguous, return its text unchanged.\n'
    '7. Output ONLY a valid JSON array of objects with the exact same integer "id" values '
    'and corrected "text" strings: [{"id": 0, "text": "..."}]. No markdown fences or commentary.'
)


def refine_messages(items, *, language='', meeting_title='', topic='', resources=(), glossary_entries=()):
    """Build chat messages for conservative post-ASR proofreading."""
    payload = {'items': [{'id': int(item['id']), 'text': str(item['text'])} for item in items]}
    if language:
        payload['language'] = str(language)
    if meeting_title:
        payload['meeting_title'] = str(meeting_title)[:200]
    if topic:
        payload['topic'] = str(topic)[:500]
    if resources:
        payload['reference_documents'] = [
            {'title': str(doc.get('title', ''))[:80], 'text': str(doc.get('text', ''))[:800]}
            for doc in list(resources)[:3]
            if isinstance(doc, dict) and (doc.get('title') or doc.get('text'))
        ]
    if glossary_entries:
        terms = []
        for entry in list(glossary_entries)[:100]:
            if not isinstance(entry, dict):
                continue
            term = str(entry.get('term', '')).strip()
            if not term:
                continue
            item = {'term': term[:80]}
            translations = entry.get('translations')
            if isinstance(translations, dict):
                clean = {str(k): str(v)[:120] for k, v in translations.items() if isinstance(v, str) and v.strip()}
                if clean:
                    item['translations'] = clean
            terms.append(item)
        if terms:
            payload['glossary'] = terms
    return [
        {'role': 'system', 'content': SYSTEM_PROMPT},
        {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
    ]


def _safe_candidate(original, candidate):
    """Reject empty, wildly divergent, translated, or script-drifted LLM edits."""
    if not isinstance(candidate, str):
        return False
    refined = ' '.join(candidate.strip().split())
    orig = ' '.join(str(original).strip().split())
    if not refined or not orig:
        return False
    if len(refined) < max(1, int(len(orig) * 0.55)) or len(refined) > int(len(orig) * 1.45) + 24:
        return False
    if _FOREIGN_CJK.search(refined) and not _FOREIGN_CJK.search(orig):
        return False
    orig_ko = len(_HANGUL.findall(orig))
    orig_en = len(_LATIN.findall(orig))
    ref_ko = len(_HANGUL.findall(refined))
    ref_en = len(_LATIN.findall(refined))
    # Reject accidental translation from English to Korean or Korean to English.
    if orig_en >= 6 and orig_ko == 0 and ref_ko > max(3, ref_en):
        return False
    if orig_ko >= 4 and orig_ko >= orig_en and ref_ko == 0 and ref_en >= 6:
        return False
    return True


def parse_refined_batch(raw_text, originals):
    """Parse LLM JSON array and safely fall back to originals on any drift."""
    fallback = {int(item['id']): str(item['text']).strip() for item in originals}
    if not isinstance(raw_text, str) or not raw_text.strip():
        return fallback
    cleaned = raw_text.strip()
    fenced = _CODE_FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        start = cleaned.find('[')
        end = cleaned.rfind(']')
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start:end + 1])
            except ValueError:
                parsed = None
    if not isinstance(parsed, list):
        return fallback
    by_id = {}
    for entry in parsed:
        if isinstance(entry, dict) and type(entry.get('id')) is int and isinstance(entry.get('text'), str):
            by_id[entry['id']] = entry['text']
    result = {}
    for item in originals:
        idx = int(item['id'])
        orig = str(item['text']).strip()
        cand = by_id.get(idx)
        result[idx] = ' '.join(cand.strip().split()) if cand is not None and _safe_candidate(orig, cand) else orig
    return result


BATCH_TRANSLATE_SYSTEM_PROMPT = (
    'You are a faithful meeting transcript translator.\n'
    'Translate every utterance in "items" from source_language into natural, accurate target_language.\n'
    'Rules:\n'
    '1. Use surrounding items, meeting_title, topic, reference_documents, and glossary '
    'for domain terminology and preferred spellings.\n'
    '2. Preserve exact meaning, polarity (negation/affirmation), numbers, dates, units, and speaker uncertainty.\n'
    '3. NEVER summarize, omit clauses, merge items, or add facts not present in the source.\n'
    '4. For Korean output, write natural Korean prose only: never fuse Hangul syllables with lowercase English fragments and never add parenthetical English glosses.\n'
    '5. Output ONLY a valid JSON array of objects with the exact same integer "id" values '
    'and translated "text" strings: [{"id": 0, "text": "..."}]. No markdown fences or commentary.'
)


def batch_translate_messages(
    items,
    *,
    source_language,
    target_language,
    meeting_title='',
    topic='',
    resources=(),
    glossary_entries=(),
):
    """Build chat messages for fast, context-aware batch translation of transcript segments."""
    payload = {
        'source_language': str(source_language),
        'target_language': str(target_language),
        'items': [{'id': int(item['id']), 'text': str(item['text'])} for item in items],
    }
    if meeting_title:
        payload['meeting_title'] = str(meeting_title)[:200]
    if topic:
        payload['topic'] = str(topic)[:500]
    if resources:
        payload['reference_documents'] = [
            {'title': str(doc.get('title', ''))[:80], 'text': str(doc.get('text', ''))[:800]}
            for doc in list(resources)[:3]
            if isinstance(doc, dict) and (doc.get('title') or doc.get('text'))
        ]
    if glossary_entries:
        terms = []
        for entry in list(glossary_entries)[:100]:
            if not isinstance(entry, dict):
                continue
            term = str(entry.get('term', '')).strip()
            if not term:
                continue
            item = {'term': term[:80]}
            translations = entry.get('translations')
            if isinstance(translations, dict):
                clean = {str(k): str(v)[:120] for k, v in translations.items() if isinstance(v, str) and v.strip()}
                if clean:
                    item['translations'] = clean
            terms.append(item)
        if terms:
            payload['glossary'] = terms
    return [
        {'role': 'system', 'content': BATCH_TRANSLATE_SYSTEM_PROMPT},
        {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
    ]


_PAREN_ENGLISH_GLOSS = re.compile(r'(?<=[가-힣])\s*\(([A-Za-z][A-Za-z0-9 +\-/]{1,64})\)')
_ACRONYM_ONLY = re.compile(r'^[A-Z0-9][A-Z0-9+\-/]{1,7}$')


def strip_unrequested_english_glosses(source, translated, source_lang, target_lang, glossary_entries=()):
    """Remove unsolicited parenthetical English glosses like '명확화(clarification)' from Korean translations."""
    if not isinstance(translated, str) or not translated:
        return translated
    if target_lang not in ('ko', 'Korean') or source_lang not in ('en', 'English'):
        return translated
    glossary_blobs = set()
    for entry in glossary_entries or ():
        if isinstance(entry, dict):
            for val in (entry.get('translations') or {}).values():
                if isinstance(val, str) and '(' in val:
                    glossary_blobs.add(val)

    def _replace(match):
        inner = match.group(1).strip()
        if _ACRONYM_ONLY.fullmatch(inner):
            return match.group(0)
        if f'({inner})' in (source or ''):
            return match.group(0)
        if any(f'({inner})' in blob for blob in glossary_blobs):
            return match.group(0)
        return ''

    cleaned = _PAREN_ENGLISH_GLOSS.sub(_replace, translated)
    return ' '.join(cleaned.split())


def parse_translated_batch(raw_text, originals, source_lang, target_lang, glossary_entries=()):
    """Parse batch JSON translations, returning only validated entries (missing ones fall back)."""
    from server.translation.translation_fidelity import has_mixed_script_glitch

    if not isinstance(raw_text, str) or not raw_text.strip():
        return {}
    cleaned = raw_text.strip()
    fenced = _CODE_FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        start = cleaned.find('[')
        end = cleaned.rfind(']')
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start:end + 1])
            except ValueError:
                parsed = None
    if not isinstance(parsed, list):
        return {}
    by_id = {}
    for entry in parsed:
        if isinstance(entry, dict) and type(entry.get('id')) is int and isinstance(entry.get('text'), str):
            by_id[entry['id']] = entry['text'].strip()
    validated = {}
    for item in originals:
        idx = int(item['id'])
        orig = str(item['text']).strip()
        cand = by_id.get(idx, '')
        if not cand or len(cand) > max(240, len(orig) * 4 + 120):
            continue
        if has_mixed_script_glitch(orig, cand, source_lang, target_lang):
            continue
        # Reject verbatim untranslated copy when translating longer cross-script sentences.
        if source_lang != target_lang and len(orig) >= 16 and cand.casefold() == orig.casefold():
            continue
        cand = strip_unrequested_english_glosses(orig, cand, source_lang, target_lang, glossary_entries)
        validated[idx] = cand
    return validated


REFINE_AND_TRANSLATE_SYSTEM_PROMPT = (
    'You are a conservative post-ASR proofreader and faithful meeting translator.\n'
    'For every item in "items" (spoken in source_language):\n'
    '1. Lightly check the ASR text for clear speech-recognition errors (misheard proper nouns, '
    'place names, personal names, acronyms, domain terms from meeting_title/topic/reference_documents/glossary, '
    'or split/merged words). Keep the original source_language. NEVER add facts, drop clauses, or flip negation.\n'
    '2. Translate each item (using the corrected wording if fixed) naturally and faithfully into target_language. '
    'For Korean output, write natural Korean prose only: never fuse Hangul syllables with lowercase English fragments and never add parenthetical English glosses.\n'
    '3. To stay fast and compact, output ONLY a valid JSON array with integer "id" and "translation" for EVERY item, '
    'and include "text" ONLY for items where you actually fixed a clear ASR error:\n'
    '[{"id": 0, "translation": "..."}, {"id": 1, "text": "<corrected source>", "translation": "..."}]\n'
    'No markdown fences or commentary.'
)


def refine_and_translate_messages(
    items,
    *,
    source_language,
    target_language,
    meeting_title='',
    topic='',
    resources=(),
    glossary_entries=(),
):
    """Build chat messages for a single-pass diff-proofread + batch-translate LLM call."""
    payload = {
        'source_language': str(source_language),
        'target_language': str(target_language),
        'items': [{'id': int(item['id']), 'text': str(item['text'])} for item in items],
    }
    if meeting_title:
        payload['meeting_title'] = str(meeting_title)[:200]
    if topic:
        payload['topic'] = str(topic)[:500]
    if resources:
        payload['reference_documents'] = [
            {'title': str(doc.get('title', ''))[:80], 'text': str(doc.get('text', ''))[:800]}
            for doc in list(resources)[:3]
            if isinstance(doc, dict) and (doc.get('title') or doc.get('text'))
        ]
    if glossary_entries:
        terms = []
        for entry in list(glossary_entries)[:100]:
            if not isinstance(entry, dict):
                continue
            term = str(entry.get('term', '')).strip()
            if not term:
                continue
            item = {'term': term[:80]}
            translations = entry.get('translations')
            if isinstance(translations, dict):
                clean = {str(k): str(v)[:120] for k, v in translations.items() if isinstance(v, str) and v.strip()}
                if clean:
                    item['translations'] = clean
            terms.append(item)
        if terms:
            payload['glossary'] = terms
    return [
        {'role': 'system', 'content': REFINE_AND_TRANSLATE_SYSTEM_PROMPT},
        {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
    ]


def parse_refined_and_translated_batch(raw_text, originals, source_lang, target_lang, glossary_entries=()):
    """Parse combined diff-proofread + translate JSON array into (refined_texts, valid_translations)."""
    from server.translation.translation_fidelity import has_mixed_script_glitch

    refined_texts = {int(item['id']): str(item['text']).strip() for item in originals}
    translations = {}
    if not isinstance(raw_text, str) or not raw_text.strip():
        return refined_texts, translations
    cleaned = raw_text.strip()
    fenced = _CODE_FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        start = cleaned.find('[')
        end = cleaned.rfind(']')
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start:end + 1])
            except ValueError:
                parsed = None
    if not isinstance(parsed, list):
        return refined_texts, translations

    by_id = {}
    for entry in parsed:
        if isinstance(entry, dict) and type(entry.get('id')) is int:
            by_id[entry['id']] = entry

    for item in originals:
        idx = int(item['id'])
        orig = str(item['text']).strip()
        entry = by_id.get(idx)
        if not entry:
            continue
        cand_text = entry.get('text')
        if isinstance(cand_text, str) and _safe_candidate(orig, cand_text):
            refined_texts[idx] = ' '.join(cand_text.strip().split())
        cand_trn = entry.get('translation')
        if isinstance(cand_trn, str):
            cand_trn = cand_trn.strip()
            src_for_check = refined_texts[idx]
            if (
                cand_trn
                and len(cand_trn) <= max(240, len(src_for_check) * 4 + 120)
                and not has_mixed_script_glitch(src_for_check, cand_trn, source_lang, target_lang)
                and not (source_lang != target_lang and len(src_for_check) >= 16 and cand_trn.casefold() == src_for_check.casefold())
            ):
                translations[idx] = strip_unrequested_english_glosses(
                    src_for_check, cand_trn, source_lang, target_lang, glossary_entries
                )
    return refined_texts, translations

