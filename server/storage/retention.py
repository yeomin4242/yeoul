"""Explicit, delayed transcript-only retention for the local archive."""
import asyncio
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
from pathlib import Path
import secrets
import tempfile
import time
from .archive import LibraryError

DAY=86400
COOLDOWN=7*DAY
PERIODS=(1,7,30,90,180,365)
NOTICE='설정한 보관 기간에 따라 이전 원문과 번역을 삭제했습니다. 정리본·메모·이미지에는 관련 내용이 남아 있을 수 있습니다.'

def days(value):
    if value is not None and (type(value) is not int or value not in PERIODS):raise LibraryError('전사 보관 기간을 선택해 주세요.')
    return value

def timestamp(value):
    if type(value) not in (int,float) or not math.isfinite(value) or value<0:raise LibraryError('서버 시간을 확인해 주세요.')
    return value

class RetentionManagement:
    @property
    def retention_path(self):return self.path.with_name(self.path.name+'.retention.json')

    def retention_policy(self):
        default={'version':1,'revision':0,'days':None,'configured_at':None,'active_at':None}
        try:
            if self.retention_path.stat().st_size>4096 or self.retention_path.stat().st_mode&0o077:raise ValueError()
            result=json.loads(self.retention_path.read_text())
        except FileNotFoundError:return default
        except (OSError,ValueError):raise LibraryError('서버의 전사 보관 설정을 읽지 못했습니다. 자동 삭제를 중단했습니다.') from None
        if not isinstance(result,dict) or set(result)!=set(default) or type(result['version']) is not int or result['version']!=1 or type(result['revision']) is not int or not 1<=result['revision']<2**53:raise LibraryError('전사 보관 설정 형식을 확인해 주세요. 자동 삭제를 중단했습니다.')
        days(result['days'])
        if result['days'] is not None:
            timestamp(result['configured_at']);timestamp(result['active_at'])
            if result['active_at']<result['configured_at']+COOLDOWN:raise LibraryError('전사 보관 대기 기간을 확인해 주세요. 자동 삭제를 중단했습니다.')
        elif result['configured_at'] is not None or result['active_at'] is not None:raise LibraryError('전사 보관 설정 형식을 확인해 주세요.')
        return result

    @contextlib.contextmanager
    def _retention_lock(self):
        with open(str(self.retention_path)+'.lock','a+b') as lock:
            os.fchmod(lock.fileno(),0o600)
            try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise LibraryError('다른 전사 보관 작업이 진행 중입니다. 잠시 뒤 다시 시도해 주세요.', 'busy') from None
            try:yield
            finally:fcntl.flock(lock.fileno(),fcntl.LOCK_UN)

    def _write_retention(self,value):
        fd,name=tempfile.mkstemp(prefix='.retention-',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w') as file:
                os.fchmod(file.fileno(),0o600);json.dump(value,file,separators=(',',':'));file.flush();os.fsync(file.fileno())
            os.replace(name,self.retention_path)
            directory=os.open(self.path.parent,os.O_RDONLY)
            try:os.fsync(directory)
            finally:os.close(directory)
        finally:Path(name).unlink(missing_ok=True)

    def retention_version(self):
        return hashlib.sha256((self.backup_version()+json.dumps(self.retention_policy(),sort_keys=True)).encode()).hexdigest()

    def retention_preview(self,period,cutoff=None,offset=0,expected=None):
        period=days(period);now=timestamp(time.time())
        if type(offset) is not int or not 0<=offset<=1_000_000:raise LibraryError('미리보기 위치를 확인해 주세요.')
        version=self.retention_version()
        if expected is not None and expected!=version:raise LibraryError('보관함 또는 설정이 바뀌었습니다. 다시 검토해 주세요.')
        cutoff=now-period*DAY if cutoff is None and period is not None else cutoff
        if period is not None:timestamp(max(0,cutoff))
        condition="m.status!='recording' AND m.ended_at IS NOT NULL AND m.ended_at<? AND (EXISTS(SELECT 1 FROM captions c WHERE c.meeting_id=m.id AND (c.text!='' OR c.translation!='')) OR EXISTS(SELECT 1 FROM offline_recoveries r WHERE r.meeting_id=m.id AND (r.text!='' OR r.translation!='')))"
        params=(cutoff,) if period is not None else (0,)
        counts=self.db.execute('SELECT COUNT(*),COALESCE(SUM(m.notes IS NOT NULL),0) FROM meetings m WHERE '+condition,params).fetchone()
        rows=self.db.execute('SELECT m.id,m.title,m.ended_at,m.notes IS NOT NULL AS has_notes,m.trashed_at IS NOT NULL AS trashed FROM meetings m WHERE '+condition+' ORDER BY m.ended_at,m.id LIMIT 50 OFFSET ?',params+(offset,)).fetchall()
        return {'policy':self.retention_policy(),'version':version,'days':period,'cutoff':cutoff,'meeting_count':counts[0],'meetings_with_notes':counts[1],'items':[dict(row)|{'has_notes':bool(row['has_notes']),'trashed':bool(row['trashed'])} for row in rows],'offset':offset,'next_offset':offset+50 if offset+len(rows)<counts[0] else None,'cooldown_seconds':COOLDOWN}

    def retention_configure(self,period,revision,version,confirmed):
        period=days(period)
        if confirmed is not True:raise LibraryError('보관 기간과 삭제 영향을 확인해 주세요.')
        with self._retention_lock():
            current=self.retention_policy()
            if type(revision) is not int or revision!=current['revision'] or version!=self.retention_version():raise LibraryError('보관함 또는 설정이 바뀌었습니다. 다시 검토해 주세요.')
            if current['days']==period:return current
            now=timestamp(time.time());value={'version':1,'revision':revision+1,'days':period,'configured_at':now if period is not None else None,'active_at':now+COOLDOWN if period is not None else None};self._write_retention(value);return value

    def retention_pause_for_import(self):
        # Retention is a server-local choice, never imported from a backup.
        current=self.retention_policy()
        if current['days'] is not None:self.retention_configure(None,current['revision'],self.retention_version(),True)

    def transcript_storage(self,identity):
        row=self.db.execute('SELECT data FROM meeting_contexts WHERE meeting_id=?',(identity,)).fetchone();value=json.loads(row[0]) if row else {}
        state=value.get('transcript_storage',{}) if isinstance(value,dict) and value.get('version')==1 else {}
        if not isinstance(state,dict):raise LibraryError('전사 보관 상태를 확인해 주세요.')
        if state:
            timestamp(state.get('deleted_at'))
            floor=state.get('next_speaker_number')
            if type(floor) is not int or not 1<=floor<=1_000_001:raise LibraryError('전사 보관의 화자 번호를 확인해 주세요.')
            revision=state.get('revision',0)
            if type(revision) is not int or not 0<=revision<=9_000_000_000_000_000:raise LibraryError('전사 보관 버전을 확인해 주세요.')
            sealed=state.get('sealed_through_ordinal',-1)
            if type(sealed) is not int or sealed< -1:raise LibraryError('전사 보관의 확정 범위를 확인해 주세요.')
            ordinal=state.get('erased_through_ordinal',-1)
            if type(ordinal) is not int or ordinal< -1:raise LibraryError('전사 보관의 연결 범위를 확인해 주세요.')
        return state

    def retention_read_state(self,session_ids=None,caption_keys=None):
        """A metadata-only reader lease response, with targeted cache invalidation."""
        if session_ids is None:session_ids=[]
        if not isinstance(session_ids,list) or len(session_ids)>1000 or any(not isinstance(s,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',s) for s in session_ids):raise LibraryError('전사 연결 범위를 확인해 주세요.')
        if caption_keys is None:caption_keys=[]
        if not isinstance(caption_keys,list) or len(caption_keys)>1000 or any(not isinstance(k,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}:[A-Za-z0-9_-]{1,128}',k) for k in caption_keys):raise LibraryError('전사 문장 범위를 확인해 주세요.')
        digest=hashlib.sha256(b'yeoul-source-state-v1\n')
        for row in self.db.execute('SELECT m.id,c.data FROM meetings m LEFT JOIN meeting_contexts c ON c.meeting_id=m.id ORDER BY m.id'):
            envelope=json.loads(row['data']) if row['data'] else {}
            digest.update(json.dumps([row['id'],envelope.get('voice_epoch'),envelope.get('transcript_storage')],sort_keys=True,separators=(',',':')).encode())
        retired=[]
        for session in dict.fromkeys(session_ids):
            row=self.db.execute('SELECT meeting_id,ordinal FROM sessions WHERE id=?',(session,)).fetchone()
            if row is None or row['ordinal']<=self.transcript_storage(row['meeting_id']).get('erased_through_ordinal',-1):retired.append(session)
        missing=[]
        for key in dict.fromkeys(caption_keys):
            session,utterance=key.split(':')
            source=self.db.execute('SELECT meeting_id,ordinal FROM sessions WHERE id=?',(session,)).fetchone()
            if source:
                storage=self.transcript_storage(source['meeting_id'])
                sealed=max(storage.get('sealed_through_ordinal',-1),storage.get('erased_through_ordinal',-1))
                if source['ordinal']<=sealed and not self.db.execute('SELECT 1 FROM captions WHERE session_id=? AND utterance_id=?',(session,utterance)).fetchone():missing.append(key)
        return {'source_version':digest.hexdigest(),'retired_session_ids':retired,'retired_caption_keys':missing}

    def _erase_transcripts(self,identities,now,selected_rows=None):
        from server.intelligence.meeting_context import rotate_voice_epochs
        from .annotations import highest_speaker_number
        result={'meetings':0,'captions':0,'questions':0,'preparations':0,'meeting_ids':[]}
        for identity in identities:
            records=self.db.execute('SELECT * FROM captions WHERE meeting_id=?',(identity,)).fetchall();all_records=records;records=records if selected_rows is None else [r for r in records if r['row_id'] in selected_rows];keys={r['session_id']+':'+r['utterance_id'] for r in records}|{f"C{r['row_id']:06d}" for r in records};floor=max([r['speaker_id'] or 0 for r in all_records]+[self.transcript_storage(identity).get('next_speaker_number',1)-1,highest_speaker_number(self.annotations(identity))])+1
            from server.pipeline.caption_turns import decoded_parts,part_key
            floor=max(floor,max((p['speaker_id'] or 0 for r in all_records for p in decoded_parts(r['parts'],r['text'],r['start_sample'],r['end_sample'])),default=0)+1)
            for row in records:
                parent=row['session_id']+':'+row['utterance_id'];parts=decoded_parts(row['parts'],row['text'],row['start_sample'],row['end_sample']);keys.update(part_key(parent,p['index']) for p in parts)
            qids=[r[0] for r in self.db.execute('SELECT question_id FROM question_meetings WHERE meeting_id=?',(identity,))]
            for q in qids:self.db.execute('DELETE FROM meeting_questions WHERE id=?',(q,))
            result['questions']+=len(qids)
            preps=[r[0] for r in self.db.execute('SELECT preparation_id FROM preparation_meetings WHERE meeting_id=?',(identity,))]
            for p in preps:self.db.execute("UPDATE meeting_preparations SET brief=NULL,source_hash='',revision=revision+1,notice='참고 전사가 삭제되었습니다. 원문 근거를 다시 확인해 주세요.' WHERE id=?",(p,))
            result['preparations']+=len(preps)
            # Keep user-written memo/aliases and history; remove deleted caption links in every version.
            for table in ['meeting_annotations','annotation_history']:
                for row in self.db.execute('SELECT revision,data FROM '+table+' WHERE meeting_id=?',(identity,)).fetchall():
                    state=json.loads(row['data']);state['overrides']={k:v for k,v in state.get('overrides',{}).items() if k not in keys};state['bookmarks']=[k for k in state.get('bookmarks',[]) if k not in keys]
                    state['revision']=row['revision']+(1 if table=='meeting_annotations' else 0)
                    self.db.execute('UPDATE '+table+' SET data=? WHERE meeting_id=? AND revision=?',(json.dumps(state,ensure_ascii=False),identity,row['revision']))
            self.db.execute('UPDATE meeting_annotations SET revision=revision+1 WHERE meeting_id=?',(identity,))
            self.db.execute("UPDATE auto_notes_jobs SET state='cancelled',error='전사가 삭제되어 자동 정리를 중단했습니다.',updated_at=?,revision=revision+1 WHERE meeting_id=? AND state IN ('awaiting','queued','running','failed')",(now,identity))
            self.db.execute('DELETE FROM retranscribe_backups WHERE meeting_id=?',(identity,))
            if selected_rows is None:
                self.db.execute('DELETE FROM offline_recoveries WHERE meeting_id=?',(identity,))
                self.db.execute('DELETE FROM review_gaps WHERE meeting_id=?',(identity,))
            ordinal=self.db.execute('SELECT COALESCE(MAX(ordinal),-1) FROM sessions WHERE meeting_id=?',(identity,)).fetchone()[0]
            previous=self.transcript_storage(identity)
            self.db.executemany('DELETE FROM captions WHERE meeting_id=? AND row_id=?',[(identity,r['row_id']) for r in records]);self.notice(identity,NOTICE if selected_rows is None else '선택한 전사와 번역을 삭제했습니다. 정리본·메모·이미지·기존 백업에는 내용이 남아 있을 수 있습니다.');rotate_voice_epochs(self.db,[identity])
            row=self.db.execute('SELECT data FROM meeting_contexts WHERE meeting_id=?',(identity,)).fetchone();envelope=json.loads(row[0]);envelope['transcript_storage']={'deleted_at':now,'next_speaker_number':floor,'erased_through_ordinal':ordinal if selected_rows is None else previous.get('erased_through_ordinal',-1),'sealed_through_ordinal':ordinal,'revision':previous.get('revision',0)+1};self.db.execute('UPDATE meeting_contexts SET data=? WHERE meeting_id=?',(json.dumps(envelope,ensure_ascii=False),identity))
            result['meetings']+=1;result['captions']+=len(records);result['meeting_ids'].append(identity)
        return result

    def retention_sweep(self,limit=100):
        if type(limit) is not int or not 1<=limit<=100:raise LibraryError('전사 보관 작업 크기를 확인해 주세요.')
        policy=self.retention_policy();now=timestamp(time.time())
        if policy['days'] is None or now<policy['active_at']:return {'meetings':0,'captions':0,'questions':0,'preparations':0}
        with self._retention_lock(),self.db:
            policy=self.retention_policy();now=timestamp(time.time())
            if policy['days'] is None or now<policy['active_at']:return {'meetings':0,'captions':0,'questions':0,'preparations':0}
            self.db.execute('BEGIN IMMEDIATE')
            rows=self.db.execute("SELECT m.id FROM meetings m WHERE m.status!='recording' AND m.ended_at IS NOT NULL AND m.ended_at<? AND (EXISTS(SELECT 1 FROM captions c WHERE c.meeting_id=m.id AND (c.text!='' OR c.translation!='')) OR EXISTS(SELECT 1 FROM offline_recoveries r WHERE r.meeting_id=m.id AND (r.text!='' OR r.translation!=''))) ORDER BY m.ended_at,m.id LIMIT ?",(now-policy['days']*DAY,limit)).fetchall()
            return self._erase_transcripts([r[0] for r in rows],now)

class RetentionControls:
    """Reviewed policy changes and idle-only bounded maintenance."""
    def __init__(self,server,interval=60):
        self.server=server;self.interval=interval;self.reviews={};self.held_until=0.;self.runner=None;self.current=None;self.closed=False;self.wake=asyncio.Event();self.last_result=None;self.error=''
    def hold(self):self.held_until=max(self.held_until,time.monotonic()+60)
    def start(self):
        if self.runner is None and not self.closed and self.server.library:self.runner=asyncio.create_task(self.run())
    async def call(self,name,*args):
        from .meetings import storage_call
        return await storage_call(self.server.library,name,*args)
    async def drain(self):
        self.hold()
        if self.current:
            with contextlib.suppress(Exception):await asyncio.shield(self.current)
    async def state(self,session_ids=None,caption_keys=None):
        state=await self.call('retention_read_state',session_ids,caption_keys)
        try:policy=await self.call('retention_policy');error=self.error
        except LibraryError as cause:policy=None;error=str(cause)
        return {**state,'policy':policy,'last_result':self.last_result,'error':error}
    async def handle(self,value):
        self.hold();op=value['op']
        if op in ('retention_state','retention_touch'):return await self.state(value.get('session_ids'),value.get('caption_keys'))
        if op=='retention_preview':
            period=days(value.get('days'));token=value.get('review_token')
            if token is None:
                preview=await self.call('retention_preview',period)
                token=secrets.token_urlsafe(24);self.reviews={k:v for k,v in self.reviews.items() if v['expires']>time.monotonic()}
                while len(self.reviews)>=4:self.reviews.pop(next(iter(self.reviews)))
                self.reviews[token]={'expires':time.monotonic()+600,'preview':preview,'result':None}
            else:
                review=self.reviews.get(token) if isinstance(token,str) else None
                if not review or review['expires']<=time.monotonic():raise LibraryError('보관 기간 검토가 만료됐습니다. 다시 검토해 주세요.')
                original=review['preview']
                if period!=original['days']:raise LibraryError('보관 기간이 바뀌었습니다. 다시 검토해 주세요.')
                preview=await self.call('retention_preview',period,original['cutoff'],value.get('offset',0),original['version'])
            return {**preview,'review_token':token}
        if op=='retention_configure':
            token=value.get('review_token');review=self.reviews.get(token) if isinstance(token,str) else None
            if not review or review['expires']<=time.monotonic() or value.get('confirmed') is not True:raise LibraryError('보관 기간 검토와 삭제 영향 확인이 필요합니다.')
            if review['result'] is not None:return review['result']
            if self.server.busy:raise LibraryError('회의와 AI 작업이 끝난 뒤 보관 기간을 바꿔 주세요.', 'busy')
            self.server.busy=True;self.server.busy_reason='retention'
            try:
                p=review['preview'];result=await self.call('retention_configure',p['days'],p['policy']['revision'],p['version'],True);review['result']={'policy':result,'last_result':self.last_result,'error':''};self.error='';self.start();self.wake.set();return review['result']
            finally:self.server.busy=False;self.server.busy_reason=None;self.server.auto_notes.kick()
        raise LibraryError('전사 보관 요청을 확인해 주세요.')
    async def sweep(self):
        if self.closed or self.server.busy or time.monotonic()<self.held_until:return None
        policy=await self.call('retention_policy')
        if policy['days'] is None or time.time()<policy['active_at'] or self.server.busy or time.monotonic()<self.held_until:return None
        self.server.busy=True;self.server.busy_reason='retention'
        try:
            result=await self.call('retention_sweep',10)
            if result['meetings']:
                for identity in result['meeting_ids']:self.server.voice_continuity.entries.pop(identity,None)
                self.last_result={**result,'at':time.time()}
            self.error='';return result
        finally:self.server.busy=False;self.server.busy_reason=None;self.server.auto_notes.kick()
    async def run(self):
        while not self.closed:
            try:
                self.current=asyncio.create_task(self.sweep());await asyncio.shield(self.current)
            except (LibraryError,OSError) as error:self.error=str(error) if isinstance(error,LibraryError) else '자동 전사 보관 작업을 완료하지 못했습니다. 서버 저장 공간과 권한을 확인해 주세요.'
            except Exception:self.error='자동 전사 보관 작업을 완료하지 못했습니다. 다음 유휴 시간에 다시 시도합니다.'
            finally:self.current=None
            self.wake.clear()
            try:await asyncio.wait_for(self.wake.wait(),self.interval)
            except asyncio.TimeoutError:pass
    async def close(self):
        self.closed=True
        if self.current:
            with contextlib.suppress(Exception):await asyncio.shield(self.current)
        if self.runner:
            self.runner.cancel();await asyncio.gather(self.runner,return_exceptions=True)
