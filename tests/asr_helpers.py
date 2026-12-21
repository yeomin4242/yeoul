"""Explicit historical routing for tests of Whisper-specific acoustic recovery."""
from server.translation.models import ModelPool

LEGACY_POLICY = {'ko':'whisper', 'en':'whisper', 'ru':'whisper', 'vi':'whisper',
                 'km':'omni', 'bn':'omni'}
QWEN_POLICY = {'ko':'qwen_asr', 'en':'qwen_asr', 'ru':'qwen_asr', 'vi':'qwen_asr',
               'km':'omni', 'bn':'omni'}


def legacy_pool(**kwargs):
    return ModelPool(asr_policy=LEGACY_POLICY, **kwargs)


def qwen_pool(**kwargs):
    return ModelPool(asr_policy=QWEN_POLICY, **kwargs)
