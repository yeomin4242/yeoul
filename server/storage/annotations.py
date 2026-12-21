"""User-owned meeting metadata, separate from immutable model output."""
import copy
import json


def empty_annotations():
    return {'revision': 0, 'aliases': {}, 'merges': {}, 'overrides': {}, 'bookmarks': [], 'raw_notes': '', 'can_undo': False, 'last_change': ''}


def speaker_root(number, merges):
    seen = set()
    while number is not None and str(number) in merges:
        if number in seen:
            raise ValueError('화자 연결에 순환이 있습니다.')
        seen.add(number)
        number = merges[str(number)]
    return number


def speaker_number(value):
    if type(value) is not int or not 1 <= value <= 1_000_000:
        raise ValueError('올바른 화자 번호가 필요합니다.')
    return value


def change_annotations(current, operation, known_keys):
    if not isinstance(operation, dict):
        raise ValueError('변경 내용이 필요합니다.')
    result = copy.deepcopy(current)
    kind = operation.get('type')
    if kind == 'rename_speaker':
        number = speaker_root(speaker_number(operation.get('speaker_id')), result['merges'])
        name = operation.get('name')
        if not isinstance(name, str) or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError('이름은 줄바꿈 없이 80자 이내로 입력해 주세요.')
        if name.strip():
            result['aliases'][str(number)] = name.strip()
        else:
            result['aliases'].pop(str(number), None)
        label = '화자 이름'
    elif kind == 'merge_speaker':
        source = speaker_root(speaker_number(operation.get('from_id')), result['merges'])
        target = speaker_root(speaker_number(operation.get('into_id')), result['merges'])
        if source == target:
            raise ValueError('서로 다른 화자를 골라 주세요.')
        result['merges'][str(source)] = target
        label = '화자 합치기'
    elif kind in ('assign_caption', 'bookmark'):
        key = operation.get('caption_key')
        if not isinstance(key, str) or key not in known_keys:
            raise ValueError('이 회의에 속한 자막을 골라 주세요.')
        if kind == 'assign_caption':
            if operation.get('automatic') is True:
                result['overrides'].pop(key, None)
            else:
                number = operation.get('speaker_id')
                result['overrides'][key] = None if number is None else speaker_number(number)
            label = '발화 화자 수정'
        else:
            enabled = operation.get('enabled')
            if type(enabled) is not bool:
                raise ValueError('중요 표시 상태가 필요합니다.')
            marked = set(result['bookmarks'])
            marked.add(key) if enabled else marked.discard(key)
            result['bookmarks'] = sorted(marked)
            label = '중요 표시'
    elif kind == 'save_raw_notes':
        text = operation.get('text')
        if not isinstance(text, str) or len(text) > 50000:
            raise ValueError('개인 메모는 50,000자 이내로 입력해 주세요.')
        result['raw_notes'] = text
        label = '개인 메모'
    else:
        raise ValueError('지원하지 않는 변경입니다.')
    if len(json.dumps(result, ensure_ascii=False).encode()) > 1_000_000:
        raise ValueError('회의별 메모·화자 수정 한도에 도달했습니다.')
    result['last_change'] = label
    return result


def presented_speaker(caption, annotations):
    key = caption.get('key', '')
    manual = key in annotations['overrides']
    number = annotations['overrides'].get(key) if manual else caption.get('speaker_id')
    number = speaker_root(number, annotations['merges'])
    return {'effective_speaker_id': number, 'speaker_name': annotations['aliases'].get(str(number), ''),
            'speaker_corrected': manual or number != caption.get('speaker_id'),
            'bookmarked': key in annotations['bookmarks']}


def highest_speaker_number(state):
    """Manual names and assignments reserve numbers in the same meeting too."""
    values=[*state.get('aliases',{}),*state.get('merges',{}),*state.get('merges',{}).values(),*state.get('overrides',{}).values()]
    return max((int(value) for value in values if value is not None and str(value).isdigit() and 1<=int(value)<=1_000_000),default=0)
