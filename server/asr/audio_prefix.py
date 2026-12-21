"""Choose a PCM prefix without rounding an implicit full input through seconds."""
import math


MISSING_ENDPOINT = object()


def prefix_frame_count(total_frames, audio_end_s=MISSING_ENDPOINT):
    """Preserve full input frames; explicit seconds retain legacy floor semantics.

    PCM size/rate validation belongs to the worker. Explicit endpoints retain
    float conversion, including its existing numeric-string and bool behavior.
    """
    if type(total_frames) is not int or total_frames <= 0:
        raise ValueError('Audio must contain a positive integer number of frames')
    if audio_end_s is MISSING_ENDPOINT:
        return total_frames
    end_s = float(audio_end_s)
    if not math.isfinite(end_s) or not 0 < end_s <= total_frames / 16000 + 0.00001:
        raise ValueError('Invalid audio prefix endpoint')
    frames = min(total_frames, math.floor(end_s * 16000))
    if frames == 0:
        raise ValueError('Audio prefix is empty')
    return frames
