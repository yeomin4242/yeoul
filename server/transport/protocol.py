"""Shared request envelope validation before live or library state changes."""
import json
import math

MAX_SAFE_INTEGER = 2**53 - 1
MAX_DEPTH = 64


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON member')
        result[key] = value
    return result


def _constant(value):
    raise ValueError('Non-finite JSON number')


def decode_request(raw):
    """Reject ambiguous/non-interoperable JSON without leaking payloads in errors."""
    try:
        value = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
        if not isinstance(value, dict):
            raise ValueError('Request must be a JSON object')
        pending = [(value, 1)]
        while pending:
            item, depth = pending.pop()
            if isinstance(item, (dict, list)):
                if depth > MAX_DEPTH:
                    raise ValueError('JSON nesting limit exceeded')
                if isinstance(item, dict):
                    for key in item:
                        key.encode('utf-8')
                    children = item.values()
                else:
                    children = item
                pending.extend((child, depth + 1) for child in children)
            elif isinstance(item, float) and not math.isfinite(item):
                raise ValueError('Non-finite JSON number')
            elif isinstance(item, str):
                item.encode('utf-8')
        return value
    except (RecursionError, UnicodeError) as error:
        raise ValueError('Invalid JSON encoding or nesting') from error
