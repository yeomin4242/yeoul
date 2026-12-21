"""Opt-in summary preferences, never speech evidence or speaker identity."""
from server.storage.archive import LibraryError
from .meeting_context import text

FIELDS={'name':80,'role':120,'company':120,'focus':300}
def personal_context(value=None):
    if value is None:return None
    if not isinstance(value,dict) or set(value)-({'enabled'}|set(FIELDS)) or type(value.get('enabled')) is not bool:
        raise LibraryError('내 정보 형식과 사용 여부를 확인해 주세요.')
    result={key:text(value.get(key,''),limit,'내 정보',key=='focus') for key,limit in FIELDS.items()}
    return {'enabled':True,**result} if value['enabled'] and any(result.values()) else None
