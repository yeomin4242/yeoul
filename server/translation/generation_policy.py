"""Small, cancellable prefill steps for verified translation directions."""


def prefill_step_size(request):
    # Keep other directions and non-translation operations on their existing
    # numerical path. Different prefill boundaries can change model output.
    if (request.get('op') is None
            and request.get('language_name') in ('Korean', 'English')
            and request.get('target_language_name') in ('Korean', 'English')):
        return 64
    return 128
