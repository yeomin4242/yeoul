"""Archived review evidence and explicitly requested post-meeting inference."""
import asyncio
import base64
import hashlib
import json
import re
import threading
from types import SimpleNamespace
from .archive import LibraryError
from server.pipeline.caption_turns import part_key


def initialize_review(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS review_gaps (
        id INTEGER PRIMARY KEY, meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        source TEXT NOT NULL, start_sample INTEGER NOT NULL, end_sample INTEGER NOT NULL,
        UNIQUE(session_id,source,start_sample,end_sample));
      CREATE TABLE IF NOT EXISTS review_translations (
        caption_row INTEGER PRIMARY KEY REFERENCES captions(row_id) ON DELETE CASCADE,
        source_hash TEXT NOT NULL, translation TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS offline_recoveries (
        meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
        segment_id TEXT NOT NULL, source TEXT NOT NULL, text TEXT NOT NULL,
        language TEXT NOT NULL, translation TEXT NOT NULL, target_language TEXT NOT NULL,
        source_hash TEXT NOT NULL, PRIMARY KEY(meeting_id,segment_id));
    ''')
    columns={r[1] for r in db.execute('PRAGMA table_info(snapshots)')}
    if 'session_sample' not in columns:db.execute('ALTER TABLE snapshots ADD COLUMN session_sample INTEGER')


def source_hash(caption):
    parts=[{key:part.get(key) for key in ('index','text','start_sample','end_sample')} for part in caption.get('parts') or []]
    source=[caption.get(key) for key in ('key','source','text','language','target_language','start_sample','end_sample')]
    return hashlib.sha256(json.dumps([source,parts],sort_keys=True,ensure_ascii=False).encode()).hexdigest()


class ReviewManagement:
    def review_items(self, meeting_id, captions, annotations, include_gaps=True):
        items=[]
        marks=set(annotations['bookmarks'])
        for c in captions:
            parts=c.get('parts') or [c]
            failed=any(p.get('status') not in ('ok','no_speech','empty_asr') for p in parts)
            marked=c['key'] in marks or any(part_key(c['key'],p['index']) in marks for p in parts if 'index' in p)
            if failed or marked:
                retry=self.db.execute('SELECT * FROM review_translations WHERE caption_row=?',(int(c['id'][1:]),)).fetchone()
                digest=source_hash(c)
                items.append({'id':c['id'],'kind':'translation' if failed else 'bookmark','caption_id':c['id'],
                    'session_id':c['session_id'],'session_ordinal':c['session_ordinal'],'source':c['source'],'start_sample':c['start_sample'],'end_sample':c['end_sample'],
                    'source_hash':digest,'text':c['text'],'retry_eligible':bool(failed and c['text'].strip() and c['language']!=c['target_language']),
                    'retry_translation':retry['translation'] if retry and retry['source_hash']==digest else None,'bookmarked':marked})
        for r in self.db.execute('SELECT g.*,s.ordinal AS session_ordinal FROM review_gaps g JOIN sessions s ON s.id=g.session_id WHERE g.meeting_id=? ORDER BY g.id',(meeting_id,)) if include_gaps else ():
            items.append({**dict(r),'id':f"G{r['id']:06d}",'kind':'gap','retry_eligible':False})
        return items

    def review_source(self, meeting_id, caption_id, expected_hash):
        detail=self.get(meeting_id)
        if detail['status']=='recording' or detail['trashed_at'] is not None:raise LibraryError('회의 종료 후 휴지통에서 복원한 전사를 검토해 주세요.')
        item=next((c for c in detail['captions'] if c['id']==caption_id),None)
        if not item or source_hash(item)!=expected_hash:raise LibraryError('전사 근거가 바뀌었거나 삭제되었습니다. 다시 불러와 주세요.', 'conflict')
        review=next((r for r in detail['review_items'] if r['id']==caption_id),None)
        if not review or not review['retry_eligible']:raise LibraryError('이 전사는 번역 재시도 대상이 아닙니다.')
        return item

    def save_review_translation(self, meeting_id, caption_id, expected_hash, translation):
        self.review_source(meeting_id,caption_id,expected_hash)
        with self.db:self.db.execute('INSERT OR REPLACE INTO review_translations VALUES(?,?,?)',(int(caption_id[1:]),expected_hash,translation))
        return self.get(meeting_id)

    def recovery_scope(self, meeting_id, revision):
        detail=self.get(meeting_id)
        if detail['status']=='recording' or detail['trashed_at'] is not None:raise LibraryError('회의 종료 후 휴지통에서 복원한 회의의 음성만 복구할 수 있습니다.')
        if type(revision) is not int or revision!=detail['transcript_storage'].get('revision',0):raise LibraryError('전사가 삭제되거나 보관 상태가 바뀌어 이전 음성을 복구할 수 없습니다. 로컬 음성을 폐기해 주세요.')
        return detail

    def recovery_existing(self, meeting_id, segment_id, revision, digest):
        self.recovery_scope(meeting_id,revision)
        row=self.db.execute('SELECT * FROM offline_recoveries WHERE meeting_id=? AND segment_id=?',(meeting_id,segment_id)).fetchone()
        if row and row['source_hash']!=digest:raise LibraryError('이미 처리된 복구 구간의 음성이 다릅니다.')
        return dict(row) if row else None

    def save_recovery(self, meeting_id, segment_id, revision, digest, source, text, language, translation, target):
        self.recovery_scope(meeting_id,revision)
        with self.db:self.db.execute('INSERT OR IGNORE INTO offline_recoveries VALUES(?,?,?,?,?,?,?,?)',(meeting_id,segment_id,source,text,language,translation,target,digest))
        return self.recovery_existing(meeting_id,segment_id,revision,digest)


async def drained_call(coro, cancel):
    task=asyncio.create_task(coro)
    try:return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancel.set()
        while not task.done():
            try:await asyncio.shield(task)
            except asyncio.CancelledError:continue
            except Exception:break
        if not task.cancelled():task.exception()
        raise


async def review_retry(library, backend, value):
    from .meetings import storage_call
    c=await storage_call(library,'review_source',value.get('meeting_id'),value.get('caption_id'),value.get('source_hash'))
    job=SimpleNamespace(caption=SimpleNamespace(language=c['language'],target=c['target_language']),text=c['text'],cancel=threading.Event(),context={},parts=())
    await drained_call(backend.prepare([c['language'],c['target_language']]),job.cancel)
    result=await drained_call(backend.translate(job,lambda _:None),job.cancel)
    if result.get('type')!='result' or result.get('truncated') or not result.get('text','').strip():raise LibraryError('번역을 완료하지 못했습니다. 확정 원문과 이전 번역은 유지됩니다.', 'model_error')
    return await storage_call(library,'save_review_translation',value.get('meeting_id'),c['id'],value.get('source_hash'),result['text'].strip())


async def recover_audio(library, backend, value):
    from .meetings import storage_call
    meeting,segment,revision=value.get('meeting_id'),value.get('segment_id'),value.get('transcript_revision')
    if not isinstance(segment,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',segment) or value.get('source') not in ('mic','system'):raise LibraryError('복구 구간 형식을 확인해 주세요.')
    encoded=value.get('pcm16')
    if not isinstance(encoded,str) or not 1<=len(encoded)<=1280000:raise LibraryError('복구 음성 크기를 확인해 주세요.')
    try:pcm=base64.b64decode(encoded,validate=True)
    except (ValueError,TypeError):raise LibraryError('복구 음성 형식을 확인해 주세요.') from None
    if not 0<len(pcm)<=30*16000*2 or len(pcm)%2:raise LibraryError('복구 음성은 16kHz 모노 30초 이내여야 합니다.')
    digest=hashlib.sha256(json.dumps([value.get('source'),value.get('language'),value.get('target_language'),value.get('fallback_language')],separators=(',',':')).encode()+b'\0'+pcm).hexdigest()
    prior=await storage_call(library,'recovery_existing',meeting,segment,revision,digest)
    if prior:return prior
    detail=await storage_call(library,'recovery_scope',meeting,revision)
    languages=detail['languages'];hint=value.get('language')
    if hint not in languages:raise LibraryError('회의에서 선택한 언어를 지정해 주세요.')
    target=value.get('target_language')
    if target not in languages:raise LibraryError('회의에서 선택한 번역 언어를 지정해 주세요.')
    job=SimpleNamespace(caption=SimpleNamespace(language=hint,target=target,language_confirmed=False),audio=pcm,final=True,cancel=threading.Event(),context={},language_candidates=tuple(languages),align_words=False)
    await drained_call(backend.prepare(languages),job.cancel)
    result=await drained_call(backend.recognize(job),job.cancel)
    if result.get('type')!='result' or result.get('truncated'):raise LibraryError('복구 인식이 완료되지 않았습니다. 암호화 음성은 유지됩니다.')
    text=result.get('text','').strip();language=result.get('language',hint);translation=''
    if language==target and len(languages)>1:
        fallback=value.get('fallback_language')
        if fallback not in languages or fallback==target:raise LibraryError('회의에서 선택한 서로 다른 보조 번역 언어를 지정해 주세요.')
        target=fallback
        job.caption.target=target
    if language not in languages:raise LibraryError('복구 인식 언어를 확인하지 못했습니다.')
    if text and language!=target:
        job.caption.language=language;job.text=text;job.parts=()
        translated=await drained_call(backend.translate(job,lambda _:None),job.cancel)
        if translated.get('type')!='result' or translated.get('truncated') or not translated.get('text','').strip():raise LibraryError('복구 번역이 완료되지 않았습니다. 암호화 음성은 유지됩니다.')
        translation=translated['text'].strip()
    return await storage_call(library,'save_recovery',meeting,segment,revision,digest,value['source'],text,language,translation,target)
