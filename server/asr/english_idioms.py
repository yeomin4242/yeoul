"""Narrow public senses for standalone conversational formulas, never ASR edits."""
import re


def sense(text):
    # Collins COBUILD, "after": the standalone convention invites another
    # person to go first. A longer chronological statement is not this formula.
    if re.fullmatch(r'\s*(?:please[,!]?\s+)?after\s+you(?:\s+(?:guys|all))?[.!?,]?\s*',text,re.I):
        return 'A polite invitation for the addressed person or people to go first; not a chronological statement.'
    return None


def short_greeting(text):
    """Recognize a short greeting context; never extract or replace a name."""
    return bool(len(text.split())<=16 and re.match(r"\s*(?:hello|hi|hey)\b",text,re.I)
        and re.search(r"\b(?:see|meet)\s+you\b",text,re.I))
