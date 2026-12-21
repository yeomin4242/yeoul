"""Conservative clause transitions shared by live cuts and reading parts.

These locate candidate boundaries, never certify words or replace final ASR.
"""
import re


def parenthetical(left,right):
    return bool(left.rstrip().endswith(',') and (re.match(
        r'(?:I\s+(?:think|guess|mean)|you\s+know)(?:\s*,|\s+(?:very|really|quite|pretty|particularly|extremely|well)\b)',right.lstrip(),re.I)
        or re.search(r'\b(?:I\s+(?:think|guess|mean)|you\s+know),\s*$',left,re.I)))


def transition(left,right,*,aligned_continuation=False):
    words=re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)?",left)
    if len(words)<4 or re.search(r'[^\x00-\x7f]',left):return False
    # A length target, preposition, auxiliary or adjective is not a thought.
    if words[-1].lower() in {'a','an','the','to','of','in','on','for','with','from','at','by',
            'and','or','but','because','that','which','who','whose','is','are','was','were',
            'be','been','being','have','has','had','can','could','would','should','will',
            'very','so','such','specific'}:return False
    right=right.lstrip()
    # A Qwen cut can corroborate this actual conjunction's word clock in two
    # independent audio windows. Other callers still need the fuller clause.
    if aligned_continuation and re.match(r'(?:because(?!\s+of\b)|although|whereas)\b',right,re.I):return True
    if left.rstrip().endswith((',', ';')) and re.match(
            r'(?:and\s+)?(?:so|then|now)\s+(?:I|we|you|they|he|she|it|this|that)\s+'
            r'(?:am|are|is|was|were|have|has|had|will|would|can|could|do|does|did)\b',right,re.I):return True
    # Require the start of a real following clause, not "because of" or a
    # lone conjunction at the currently decoded audio edge.
    return bool(re.match(r'(?:because(?!\s+of\b)|although|whereas|however|instead\s+of)\s+\S+\s+\S+',right,re.I))
