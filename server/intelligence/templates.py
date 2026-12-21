"""Private reusable note layouts; preferences never replace evidence rules."""
import json
import re
import time
import uuid
from server.storage.archive import LibraryError, short_text

BUILTINS = {
    'technical': ('기술 검토', 'Technical review', [('검토 배경','Context'),('비교·수치·제약','Comparisons, metrics and constraints'),('결정과 근거','Decisions and rationale'),('실험·다음 할 일','Experiments and next steps')]),
    'standup': ('주간 회의', 'Weekly sync', [('진행 상황','Progress'),('막힌 점·위험','Blockers and risks'),('결정 사항','Decisions'),('다음 할 일','Next steps')]),
    'one-on-one': ('1:1', 'One-on-one', [('주요 이야기','Discussion'),('피드백·지원 요청','Feedback and support'),('약속·후속 확인','Commitments and follow-up')]),
    'customer': ('고객 인터뷰', 'Customer interview', [('사용 맥락','Usage context'),('문제·요구·실제 인용','Problems, needs and quotes'),('반응·미확인 가설','Reactions and unverified hypotheses'),('후속 확인','Follow-up')]),
}

def validate_template(value):
    if not isinstance(value, dict) or set(value) - {'name','description','sections'}:
        raise LibraryError('템플릿 이름과 항목을 확인해 주세요.')
    name = short_text(value.get('name'), 80)
    description = value.get('description', '')
    if not isinstance(description, str) or len(description) > 800 or '\0' in description:
        raise LibraryError('템플릿 설명은 800자 이내로 입력해 주세요.')
    items = value.get('sections')
    if not isinstance(items, list) or not 2 <= len(items) <= 8:
        raise LibraryError('템플릿 항목은 2~8개로 구성해 주세요.')
    sections, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {'title','guidance'}:
            raise LibraryError('템플릿 항목 형식을 확인해 주세요.')
        title = short_text(item.get('title'), 60)
        guidance = item.get('guidance', '')
        if any(c in title for c in '#[]<>') or title.casefold() in seen:
            raise LibraryError('항목 제목은 중복 없이 입력하고 #, 괄호 표시, 꺾쇠는 제외해 주세요.')
        if not isinstance(guidance, str) or len(guidance) > 500 or '\0' in guidance:
            raise LibraryError('항목별 작성 안내는 500자 이내로 입력해 주세요.')
        seen.add(title.casefold()); sections.append({'title':title,'guidance':guidance.strip()})
    return {'name':name,'description':description.strip(),'sections':sections}


def initialize_templates(db):
    db.execute('''CREATE TABLE IF NOT EXISTS note_templates (
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)''')


class TemplateManagement:
    def templates(self, language='ko'):
        if language not in ('ko','en'): raise LibraryError('템플릿 언어를 확인해 주세요.')
        en = language == 'en'
        result = [{'id':key,'revision':0,'builtin':True,'archived':False,'name':v[1 if en else 0],
            'description':'','sections':[{'title':pair[1 if en else 0],'guidance':''} for pair in v[2]]} for key,v in BUILTINS.items()]
        return result + [{'id':row['id'],'revision':row['revision'],'builtin':False,'archived':bool(row['archived']),**json.loads(row['data'])}
            for row in self.db.execute('SELECT * FROM note_templates ORDER BY updated_at DESC,id')]

    def resolve_template(self, identity, language='ko'):
        if not isinstance(identity,str): raise LibraryError('사용할 템플릿을 선택해 주세요.')
        template = next((t for t in self.templates(language) if t['id']==identity and not t['archived']), None)
        if template is None: raise LibraryError('템플릿이 숨겨졌거나 삭제되었습니다. 다른 템플릿을 선택해 주세요.')
        return template

    def save_template(self, identity, revision, value):
        data = validate_template(value)
        if identity is None:
            if self.db.execute('SELECT COUNT(*) FROM note_templates').fetchone()[0] >= 100:
                raise LibraryError('개인 템플릿은 최대 100개까지 보관할 수 있습니다.')
            identity = 'custom-' + uuid.uuid4().hex
            if revision not in (None,0): raise LibraryError('새 템플릿 버전을 확인해 주세요.')
            with self.db: self.db.execute('INSERT INTO note_templates VALUES(?,1,?,0,?)',(identity,json.dumps(data,ensure_ascii=False),time.time()))
        else:
            self._template_revision(identity,revision)
            with self.db: self.db.execute('UPDATE note_templates SET data=?,revision=revision+1,updated_at=? WHERE id=?',(json.dumps(data,ensure_ascii=False),time.time(),identity))
        return next(t for t in self.templates() if t['id']==identity)

    def _template_revision(self, identity, revision):
        if not isinstance(identity,str) or identity in BUILTINS:
            raise LibraryError('기본 템플릿은 복사해서 수정해 주세요.')
        row = self.db.execute('SELECT * FROM note_templates WHERE id=?',(identity,)).fetchone()
        if row is None: raise LibraryError('템플릿을 찾을 수 없습니다.', 'not_found')
        if type(revision) is not int or revision != row['revision']:
            raise LibraryError('템플릿이 먼저 변경되었습니다. 입력한 내용을 보관하고 최신 목록을 확인해 주세요.', 'conflict')
        return row

    def archive_template(self, identity, revision, archived):
        self._template_revision(identity,revision)
        if type(archived) is not bool: raise LibraryError('템플릿 숨김 상태를 확인해 주세요.')
        with self.db: self.db.execute('UPDATE note_templates SET archived=?,revision=revision+1,updated_at=? WHERE id=?',(archived,time.time(),identity))
        return next(t for t in self.templates() if t['id']==identity)


def normalize_template_notes(output):
    # Only repair duplicated list markers on the two exact empty placeholders.
    # Never add citations or alter factual text to make validation succeed.
    return re.sub(r'(?m)^(\s*)(?:[-*+]\s+){2,}(No confirmed information\.?|확인된 내용 없음\.?)\s*$',r'\1- \2',output)


def validate_template_notes(output, evidence, template, language, speaker_numbers=None):
    """Require the exact chosen layout and evidence on each logical content unit."""
    cite = re.compile(r'\[([CSN][0-9]+)\]')
    if not isinstance(output,str) or not cite.findall(output) or any(i not in evidence for i in cite.findall(output)):
        raise LibraryError('템플릿 정리본의 전사 근거를 확인하지 못했습니다.')
    prose='\n'.join(line for line in output.splitlines() if not line.lstrip().startswith('#'))
    claimed={int(n) for n in re.findall(r'(?:\bspeaker|화자)\s*#?\s*(\d+)',prose,re.IGNORECASE)}
    if speaker_numbers is not None and claimed-set(speaker_numbers):
        raise LibraryError('원문에 없는 화자 번호가 생성되어 저장하지 않았습니다. 기존 정리본은 유지됩니다.')
    expected = [s['title'] for s in template['sections']]
    headings, title_seen, body, block, indent = [], False, False, [], None
    placeholders = {'확인된 내용 없음.','확인된 내용 없음','No confirmed information.','No confirmed information'}
    def flush():
        nonlocal block,indent,body
        if block:
            plain = ' '.join(re.sub(r'^(?:[-*+]\s+|\d+[.)]\s+)','',s.strip()) for s in block)
            if not re.search(r'[^\W\d_]',cite.sub('',plain)) or (plain not in placeholders and not cite.search(plain)):
                raise LibraryError('템플릿 정리본에 내용 또는 근거가 없는 항목이 있습니다.')
            body=True
        block=[];indent=None
    for raw in output.splitlines():
        line=raw.strip()
        if not line:
            if indent is None:flush()
            continue
        heading=re.fullmatch(r'(#{1,6})\s+(.+?)\s*#*',line)
        if heading:
            flush();level=len(heading[1]);name=heading[2].strip()
            if level==1 and not title_seen and not headings and len(name)>=3:title_seen=True
            elif level==2 and title_seen and (not headings or body):headings.append(name);body=False
            else:raise LibraryError('템플릿 정리본의 제목 또는 항목 순서를 확인해 주세요.')
            continue
        if not headings:raise LibraryError('템플릿 항목 제목 없이 본문이 시작되었습니다.')
        offset=len(raw.expandtabs(4))-len(raw.expandtabs(4).lstrip())
        if re.match(r'(?:[-*+]\s+|\d+[.)]\s+)',line):
            if indent is None or offset<=indent:flush();indent=offset
        elif indent is not None and offset<=indent:flush()
        block.append(line)
    flush()
    if headings!=expected or not body:
        raise LibraryError('선택한 템플릿 항목이 누락되거나 변경되었습니다. 기존 정리본은 유지됩니다.')
