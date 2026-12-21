"""Private reusable questions, separate from note-layout templates."""
import json
import re
import time
import uuid
from server.storage.archive import LibraryError, short_text

BUILTINS = [
    ('decisions','결정과 이유','어떤 결정을 왜 내렸나요?'),
    ('actions','담당자·할 일','확정된 할 일과 담당자·기한을 정리해 주세요. 제안과 미정 사항은 구분해 주세요.'),
    ('unresolved','미정 사항','아직 결정되지 않은 것은 무엇인가요?'),
    ('follow-up','후속 문안','회의에서 확인된 내용으로 참가자에게 보낼 후속 문안 초안을 작성해 주세요. 확정된 사실만 쓰고 전송하지 마세요.'),
]

def initialize_saved_questions(db):
    db.execute('''CREATE TABLE IF NOT EXISTS saved_questions (
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)''')

def validate_saved_question(value):
    if not isinstance(value,dict) or set(value)!={'name','question','language','usage','favorite'}:
        raise LibraryError('저장할 질문의 이름·내용·언어·사용 범위를 확인해 주세요.')
    name=short_text(value['name'],80);question=value['question']
    if not isinstance(question,str) or not question.strip() or len(question)>1500 or '\0' in question:
        raise LibraryError('저장할 질문은 1,500자 이내로 입력해 주세요.')
    if value['language'] not in ('ko','en') or value['usage'] not in ('both','single','multiple') or type(value['favorite']) is not bool:
        raise LibraryError('질문의 답변 언어·사용 범위·즐겨찾기를 확인해 주세요.')
    return {**value,'name':name,'question':question.strip()}

class SavedQuestionManagement:
    def saved_questions(self, query='', include_archived=False):
        if not isinstance(query,str) or len(query)>200 or type(include_archived) is not bool:
            raise LibraryError('질문 검색 조건을 확인해 주세요.')
        items=[{'id':identity,'name':name,'question':question,'language':'ko','usage':'both','favorite':False,'revision':0,'builtin':True,'archived':False} for identity,name,question in BUILTINS]
        items += [{'id':r['id'],'revision':r['revision'],'builtin':False,'archived':bool(r['archived']),**json.loads(r['data'])}
            for r in self.db.execute('SELECT * FROM saved_questions ORDER BY updated_at DESC,id')]
        needle=query.strip().casefold()
        return sorted([item for item in items if (include_archived or not item['archived']) and needle in (item['name']+' '+item['question']).casefold()],
            key=lambda item:(not item['favorite'],not item['builtin'],item['name'].casefold(),item['id']))

    def save_saved_question(self, identity, revision, value):
        data=validate_saved_question(value)
        if identity is None:identity='custom-'+uuid.uuid4().hex
        if not isinstance(identity,str) or not re.fullmatch(r'custom-[a-f0-9]{32}',identity):
            raise LibraryError('기본 질문은 사본으로 저장해 주세요.')
        if type(revision) is not int or revision<0:raise LibraryError('질문 버전을 확인해 주세요.')
        row=self.db.execute('SELECT * FROM saved_questions WHERE id=?',(identity,)).fetchone()
        if row is None:
            if revision!=0:raise LibraryError('저장한 질문을 찾을 수 없습니다.', 'not_found')
            if self.db.execute('SELECT COUNT(*) FROM saved_questions').fetchone()[0]>=200:
                raise LibraryError('개인 질문은 최대 200개까지 보관할 수 있습니다.')
            with self.db:self.db.execute('INSERT INTO saved_questions VALUES(?,1,?,0,?)',(identity,json.dumps(data,ensure_ascii=False),time.time()))
        elif revision==0 and row['revision']==1 and not row['archived'] and json.loads(row['data'])==data:
            pass  # Retry the same creation after an unknown network outcome.
        else:
            if revision!=row['revision']:raise LibraryError('다른 변경이 먼저 저장되었습니다. 입력을 유지하고 최신 질문을 다시 불러오거나 사본으로 저장해 주세요.', 'conflict')
            with self.db:self.db.execute('UPDATE saved_questions SET revision=revision+1,data=?,updated_at=? WHERE id=?',(json.dumps(data,ensure_ascii=False),time.time(),identity))
        return next(item for item in self.saved_questions(include_archived=True) if item['id']==identity)

    def archive_saved_question(self, identity, revision, archived):
        if not isinstance(identity,str) or type(revision) is not int or type(archived) is not bool:
            raise LibraryError('숨길 질문과 버전을 확인해 주세요.')
        row=self.db.execute('SELECT * FROM saved_questions WHERE id=?',(identity,)).fetchone()
        if row is None:raise LibraryError('기본 질문은 숨길 수 없습니다. 개인 사본을 사용해 주세요.')
        if revision!=row['revision']:raise LibraryError('질문이 먼저 변경되었습니다. 최신 목록을 불러온 뒤 다시 시도해 주세요.', 'conflict')
        with self.db:self.db.execute('UPDATE saved_questions SET revision=revision+1,archived=?,updated_at=? WHERE id=?',(archived,time.time(),identity))
        return next(item for item in self.saved_questions(include_archived=True) if item['id']==identity)

    def resolve_saved_question(self, identity, revision, count):
        if not isinstance(identity,str) or type(revision) is not int or type(count) is not int or count<1:
            raise LibraryError('실행할 질문과 회의 범위를 확인해 주세요.')
        item=next((p for p in self.saved_questions() if p['id']==identity),None)
        if item is None:raise LibraryError('숨겨졌거나 사용할 수 없는 질문입니다. 질문을 다시 선택해 주세요.')
        if item['revision']!=revision:raise LibraryError('저장한 질문이 변경되었습니다. 최신 내용을 다시 불러와 확인해 주세요.')
        if (item['usage']=='single' and count!=1) or (item['usage']=='multiple' and count<2):
            raise LibraryError('저장한 질문의 사용 범위와 선택한 회의 수가 다릅니다.')
        return item
