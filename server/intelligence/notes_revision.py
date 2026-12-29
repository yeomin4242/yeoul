"""Preview/apply note revisions with bounded inference and atomic source/version checks."""
from dataclasses import dataclass
import hashlib
import json
import re
import secrets
import time

from server.storage.archive import LibraryError
from server.pipeline.caption_turns import evidence_captions
from .notes_revision_prompt import LIMIT

CITATION=re.compile(r'\[([CSN]\d+)\]')
EMPTY={'확인된 내용 없음.','확인된 내용 없음','No confirmed information.','No confirmed information'}
MAX_PROPOSALS=16
TTL=900

def fingerprint(detail, screenshots):
    # Include original source text and speaker corrections, not only note revision.
    value={k:detail.get(k) for k in ('id','title','status','trashed_at','notes','notes_revision','notes_format','note_sources','annotations','captions','notices','transcript_storage','personal_context')}
    value['screens']=screenshots
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(',',':')).encode()).hexdigest()

class RevisionStorage:
    def revision_material(self, meeting_id):
        detail=self.get(meeting_id)
        if detail['status']=='recording' or detail.get('trashed_at') is not None:
            raise LibraryError('회의 종료 후 보관함의 회의록을 수정해 주세요.')
        if not (detail.get('notes') or '').strip():raise LibraryError('수정할 회의록이 없습니다. 먼저 정리본을 만들어 주세요.')
        screens=self.snapshot_evidence(meeting_id)
        return detail,screens,fingerprint(detail,screens)

    def commit_revision(self, meeting_id, notes, note_sources, language, expected_revision, expected_sources):
        detail,screens,current=self.revision_material(meeting_id)
        if current!=expected_sources or detail['notes_revision']!=expected_revision:
            raise LibraryError('회의 기록이 바뀌었습니다. 최신 기록으로 수정안을 다시 만들어 주세요.', 'conflict')
        return self._commit_notes(meeting_id,notes,note_sources,'AI 피드백 수정',expected_revision,{'style':'feedback','language':language})

def validate(output, allowed, final=True):
    if not isinstance(output,str) or not output.strip() or len(output)>50000 or '\0' in output or '```' in output:
        raise LibraryError('수정안을 완성하지 못했습니다. 기존 회의록은 유지됩니다.', 'model_error')
    ids=CITATION.findall(output)
    if any(i not in allowed for i in ids):raise LibraryError('수정안의 원문 근거를 확인하지 못했습니다.')
    title=False;sections=0;section_body=False;units=0;block=[];indent=None
    def flush():
        nonlocal block,indent,section_body,units
        if not block:return
        plain=' '.join(re.sub(r'^(?:[-*+]\s+|\d+[.)]\s+)','',line.strip()) for line in block)
        if plain not in EMPTY and not CITATION.search(plain):raise LibraryError('근거가 없는 수정 내용이 있어 적용하지 않았습니다.', 'model_error')
        if not re.search(r'[^\W\d_]',CITATION.sub('',plain)):raise LibraryError('내용이 없는 근거 표시가 있습니다.')
        section_body=True;units+=1
        block=[];indent=None
    for raw in output.splitlines():
        line=raw.strip()
        if not line:
            if indent is None:flush()
            continue
        heading=re.fullmatch(r'(#{1,3})\s+(.+)',line)
        if heading:
            flush()
            if final and sections and not section_body:raise LibraryError('내용이 없는 수정 항목이 있습니다.')
            if heading[1]=='#':
                if title or sections or len(heading[2].strip())<2:raise LibraryError('수정안 제목을 확인해 주세요.')
                title=True
            else:
                if final and not title:raise LibraryError('수정안 제목이 없습니다.')
                sections+=1;section_body=False
            continue
        if final and not sections:raise LibraryError('수정안의 본문 구성을 확인하지 못했습니다.')
        depth=len(raw.expandtabs(4))-len(raw.expandtabs(4).lstrip())
        if re.match(r'(?:[-*+]\s+|\d+[.)]\s+)',line):
            if indent is None or depth<=indent:flush();indent=depth
        elif indent is not None and depth<=indent:flush()
        block.append(line)
    flush()
    if not units or final and (not title or not sections or not section_body):raise LibraryError('수정안의 제목·내용을 확인하지 못했습니다.')
    return output.strip()

def pack(lines):
    groups=[];group=''
    for line in lines:
        if len(line)>LIMIT:raise LibraryError('수정 자료 구간이 너무 깁니다.')
        if group and len(group)+len(line)+1>LIMIT:groups.append(group.rstrip());group=''
        group+=line+'\n'
    if group:groups.append(group.rstrip())
    return groups

def material(detail,screens):
    # Source packets repeat the stable evidence ID even when one long source is split.
    rows=[]
    for c in evidence_captions(detail['captions']):
        speaker=c.get('effective_speaker_id',c.get('speaker_id'))
        header=f"[{c['id']}] (TRANSCRIPT; {c['source']}; speaker {speaker or 'unknown'}; alias {json.dumps(c.get('speaker_name'),ensure_ascii=True)}) "
        rows.append((header,c['text']))
    for s in screens:rows.append((f"[{s['id']}] (SCREEN TEXT; elapsed_ms={s['elapsed_ms']}) ",s['ocr_text']))
    memo=detail.get('annotations',{}).get('raw_notes','')
    if memo.strip():rows.append(('[N000001] (USER PERSONAL NOTE; not spoken or agreed) ',memo))
    if sum(len(t) for _,t in rows)>2_000_000:raise LibraryError('수정에 참고할 원문·화면·메모는 2,000,000자 이내여야 합니다.')
    lines=[]
    for header,text in rows:
        if not text.strip():continue
        for offset in range(0,len(text),4000):lines.append(header+text[offset:offset+4000])
    if not lines:raise LibraryError('수정에 참고할 확정 원문·화면 글자·메모가 없습니다.')
    return pack(lines),{'N000001':memo} if memo.strip() else {}

@dataclass
class Proposal:
    meeting_id:str
    revision:int
    sources:str
    notes:str
    note_sources:dict
    language:str
    expires:float

class NotesRevisions:
    def __init__(self,library,backend):self.library=library;self.backend=backend;self.proposals={}
    def prune(self):
        now=time.monotonic()
        self.proposals={key:p for key,p in self.proposals.items() if p.expires>now}
    async def create(self,value):
        from server.storage.meetings import storage_call
        feedback=value.get('feedback');language=value.get('language','ko');expected=value.get('expected_revision')
        if not isinstance(feedback,str) or not feedback.strip() or len(feedback)>1000 or '\0' in feedback or language not in ('ko','en') or type(expected) is not int:
            raise LibraryError('수정 요청은 1,000자 이내로 입력하고 정리본 버전을 확인해 주세요.')
        detail,screens,stamp=await storage_call(self.library,'revision_material',value.get('meeting_id'))
        if detail['notes_revision']!=expected:raise LibraryError('정리본이 바뀌었습니다. 최신 내용을 확인해 주세요.')
        chunks,note_sources=material(detail,screens)
        allowed=set(CITATION.findall('\n'.join(chunks)))
        await self.backend.prepare_summary()
        async def run(notes,evidence,stage):
            result=await self.backend.revise_notes('' if stage=='evidence' else notes,evidence,feedback.strip(),language,stage)
            if result.get('type')!='result' or result.get('truncated') or not result.get('text','').strip():raise LibraryError('수정 생성을 끝내지 못했습니다. 기존 회의록은 유지됩니다.')
            output=result['text'].strip()
            if stage=='notes':
                if len(output)>1500:raise LibraryError('긴 회의록의 수정 문맥을 압축하지 못했습니다.')
                return output
            if stage=='evidence':
                # A packet-local absence checklist is not a meeting-level fact.
                # Remove only exact empty-checklist lines, never repair factual citations.
                output='\n'.join(line for line in output.splitlines() if not re.fullmatch(r'\s*[-*+]\s+[^:\[\]\n]{1,80}[:：]\s*(?:확인된 내용 없음\.?|No confirmed information\.?)\s*',line)).strip() or '- 확인된 내용 없음.'
            from server.storage.meetings import normalize_citations
            stage_allowed = set(CITATION.findall(evidence))
            if '```' not in output:
                output = normalize_citations(output, stage_allowed)
            return validate(output, stage_allowed, stage=='final')
        context=detail['notes']
        for _ in range(12):
            if len(context)<=LIMIT:break
            groups=pack([context[i:i+4500] for i in range(0,len(context),4500)])
            pieces=[await run(group,'','notes') for group in groups]
            new='\n\n'.join(pieces)
            if len(new)>=len(context):raise LibraryError('긴 회의록의 수정 문맥을 줄이지 못했습니다.')
            context=new
        else:raise LibraryError('회의록 수정 문맥의 통합 한도를 초과했습니다.')
        for _ in range(12):
            if len(chunks)==1:break
            pieces=[await run(context,chunk,'evidence') for chunk in chunks]
            if any(len(p)>1500 for p in pieces):raise LibraryError('긴 원문을 수정 문맥으로 압축하지 못했습니다.')
            reduced=pack(pieces)
            if len(reduced)>=len(chunks):raise LibraryError('긴 원문의 수정 근거를 통합하지 못했습니다.')
            chunks=reduced
        else:raise LibraryError('수정 근거의 통합 한도를 초과했습니다.')
        notes=await run(context,chunks[0],'final')
        validate(notes,allowed)
        if language=='ko' and not re.search('[가-힣]',notes):raise LibraryError('한국어 수정안을 완성하지 못했습니다. 다시 요청해 주세요.', 'model_error')
        numbers={c.get('effective_speaker_id',c.get('speaker_id')) for c in evidence_captions(detail['captions'])}
        claimed={int(n) for n in re.findall(r'(?:\bspeaker|화자)\s*#?\s*(\d+)',CITATION.sub('',notes),re.IGNORECASE)}
        if claimed-numbers:raise LibraryError('원문에 없는 화자 번호가 생성되어 적용하지 않았습니다.', 'model_error')
        _,_,current=await storage_call(self.library,'revision_material',detail['id'])
        if stamp!=current:raise LibraryError('수정 중 회의 기록이 바뀌었습니다. 최신 기록으로 다시 요청해 주세요.', 'conflict')
        self.prune()
        if len(self.proposals)>=MAX_PROPOSALS:self.proposals.pop(next(iter(self.proposals)))
        identity=secrets.token_urlsafe(24)
        self.proposals[identity]=Proposal(detail['id'],expected,stamp,notes,note_sources,language,time.monotonic()+TTL)
        return {'proposal_id':identity,'meeting_id':detail['id'],'expected_revision':expected,'notes':notes,'language':language,'expires_in_s':TTL}
    async def apply(self,value):
        from server.storage.meetings import storage_call
        self.prune();key=value.get('proposal_id')
        p=self.proposals.get(key) if isinstance(key,str) else None
        if not p or p.meeting_id!=value.get('meeting_id'):raise LibraryError('수정안이 만료되었습니다. 다시 만들어 주세요.')
        if type(value.get('expected_revision')) is not int or p.revision!=value['expected_revision']:raise LibraryError('수정안의 정리본 버전이 다릅니다.', 'conflict')
        result=await storage_call(self.library,'commit_revision',p.meeting_id,p.notes,p.note_sources,p.language,p.revision,p.sources)
        self.proposals.pop(key,None)
        return result
    def invalidate(self,meeting_id=None):
        self.proposals={key:p for key,p in self.proposals.items() if meeting_id is not None and p.meeting_id!=meeting_id}
    def discard(self,value):
        key=value.get('proposal_id');p=self.proposals.get(key) if isinstance(key,str) else None
        if p and p.meeting_id==value.get('meeting_id'):self.proposals.pop(key,None)
        return {'discarded':True}
