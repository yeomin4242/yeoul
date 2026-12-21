"""Selected recognition languages and one deterministic translation destination."""
SUPPORTED = {'ko', 'en', 'ru', 'vi', 'km', 'bn'}


def selection(languages, primary=None, fallback=None):
    if (not isinstance(languages, list) or not 1 <= len(languages) <= len(SUPPORTED)
            or any(not isinstance(x, str) or x not in SUPPORTED for x in languages)
            or len(set(languages)) != len(languages)):
        raise ValueError('Choose one or more distinct supported languages')
    primary = languages[0] if primary is None else primary
    if primary not in languages:raise ValueError('Translation language must be selected')
    others = [x for x in languages if x != primary]
    fallback = (others[0] if others else None) if fallback is None else fallback
    if fallback is not None and fallback not in others:raise ValueError('Fallback translation language must differ from primary')
    return primary, fallback


def destination(source, languages, primary, fallback):
    # A single-language session transcribes without a translation request.
    if len(languages) == 1:return source
    return fallback if source == primary else primary
