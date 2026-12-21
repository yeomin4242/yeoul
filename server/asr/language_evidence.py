"""Conservative script corroboration for automatic multilingual routing.

CTC Latin text cannot distinguish Vietnamese from English, and short CTC
hallucinations must not count as evidence. Nothing here expands the selection.
"""
import re
import unicodedata


def script_language(text, selected):
    letters = [ord(c) for c in text if c.isalpha()]
    if len(letters) < 4:
        return None
    for language, low, high in [('km', 0x1780, 0x17FF), ('bn', 0x0980, 0x09FF),
                                ('ko', 0xAC00, 0xD7AF), ('ru', 0x0400, 0x052F)]:
        count = sum(low <= code <= high for code in letters)
        if language in selected and count >= 4 and count / len(letters) >= .8:
            return language
    return None


def latin_words(text):
    normalized = unicodedata.normalize('NFKC', text).casefold()
    words = re.findall(r'[^\W\d_]+', normalized)
    if any('LATIN' not in unicodedata.name(c, '') for word in words for c in word):
        return []
    # Common ASR boilerplate is weak evidence, even when both decoders copy it.
    if any(words[:len(prefix)] == prefix for prefix in [
            ['thank', 'you'], ['thanks', 'for'], ['subtitles', 'by'],
            ['please', 'subscribe'], ['cảm', 'ơn'], ['xin', 'chào']]):
        return []
    return words


def latin_evidence_ready(text):
    words = latin_words(text)
    # The measured fast path is English only. Accented names/text can wait for
    # the normal decision rather than turning Vietnamese into an English hint.
    return len(words) >= 4 and sum(map(len, words)) >= 18 and all(w.isascii() for w in words)


def shared_latin_prefix(first, second):
    a, b = latin_words(first), latin_words(second)
    count = 0
    for left, right in zip(a, b):
        if left != right:
            break
        count += 1
    if not (count >= 4 and sum(map(len, a[:count])) >= 18
            and count >= .8 * min(len(a), len(b))):
        return ''
    # Keep Whisper's spelling and casing, and exclude any uncorroborated tail.
    normalized = unicodedata.normalize('NFKC', second)
    spans = list(re.finditer(r'[^\W\d_]+', normalized))
    if len(spans) != len(b):
        return ''
    return normalized[:spans[count-1].end()].strip()
