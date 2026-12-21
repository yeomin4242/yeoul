"""Prune an impossible shorter head; never confirm a boundary or source.

The inherited route requires BOTH fresh heads. Its first input is always the
shorter one, so every eligible end needs boundary()'s existing 100ms of real
lookahead in this very input. A second call cannot repair that missing context.
"""
from .qwen_sentences import RATE,_complete_probe_alignment,_edge,candidates


def can_confirm_as_first(result,frames):
    if (not isinstance(result,dict)or result.get('type')!='result'
            or result.get('language')!='ko'or result.get('reliable')is not True
            or type(frames)is not int or frames<=0
            or type(result.get('audio_prefix_frames'))is not int
            or result['audio_prefix_frames']!=frames):return False
    alignment=result.get('sentence_alignment');text=result.get('text')
    if not _complete_probe_alignment(alignment,text,frames):return False
    for index in candidates(text,'ko',aligned_continuation=True):
        edge=_edge(alignment,index)
        if edge is not None and frames/RATE-edge[0]['end_s']>=.1-2/RATE-1e-9:
            return True
    return False
