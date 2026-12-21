"""Whole-archive snapshots and reviewed replacement restore, streamed in bounded frames."""
import asyncio
import hashlib
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import uuid
from .archive import LibraryError
from .archive_merge import SelectiveMergeManagement

CHUNK=256*1024
MAX_BYTES=32*1024**3
MAGIC=b'YEOULBK1'

def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while block:=f.read(CHUNK):h.update(block)
    return h.hexdigest()

def schema(db,without_parts=False,without_audio=False,without_review=False,without_managed=False):
    rows=[tuple(r) for r in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name")]
    if without_managed:
        from .migrations import is_managed_schema_object
        rows=[r for r in rows if not is_managed_schema_object(r[0],r[1],r[2])]
    if without_review:
        rows=[r for r in rows if r[2] not in ('review_gaps','review_translations','offline_recoveries')]
        rows=[(*r[:3],re.sub(r',\s*session_sample INTEGER','',r[3]) if r[1]=='snapshots' else r[3]) for r in rows]
    if without_audio:rows=[r for r in rows if r[2] not in ('audio_tracks','audio_chunks')]
    if without_parts:rows=[(*r[:3],re.sub(r",\s*parts TEXT NOT NULL DEFAULT '\[\]'",'',r[3]) if r[1]=='captions' else r[3]) for r in rows]
    return hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()

def counts(db):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    names={'meetings':'meetings','captions':'captions','screens':'snapshots','versions':'notes_versions','questions':'meeting_questions','preparations':'meeting_preparations','templates':'note_templates','recipes':'saved_questions','glossary':'meeting_vocabulary'}
    result={k:db.execute('SELECT COUNT(*) FROM "'+v+'"').fetchone()[0] if v in tables else 0 for k,v in names.items()}
    result['glossary']=sum(len(json.loads(r[0])) for r in db.execute('SELECT data FROM meeting_vocabulary'))
    result['trash']=db.execute('SELECT COUNT(*) FROM meetings WHERE trashed_at IS NOT NULL').fetchone()[0]
    return result

def check_manifest(value):
    if not isinstance(value,dict) or value.get('format')!='yeoul.archive-backup' or (type(value.get('version')) is not int or value['version']!=1) or type(value.get('bytes')) is not int or not 1<=value['bytes']<=MAX_BYTES or not isinstance(value.get('sha256'),str) or not re.fullmatch('[a-f0-9]{64}',value['sha256']):
        raise LibraryError('여울 보관함 백업 파일 형식이나 용량을 확인해 주세요.')
    if type(value.get('created_at')) not in (int,float) or not math.isfinite(value['created_at']) or value['created_at']<0:
        raise LibraryError('백업 생성 시간을 확인해 주세요.')
    return value

class BackupManagement(SelectiveMergeManagement):
    def backup_version(self):
        if not hasattr(self,'_backup_nonce'):self._backup_nonce=uuid.uuid4().hex
        return f'{self._backup_nonce}:{self.db.total_changes}:{self.db.execute("PRAGMA data_version").fetchone()[0]}'

    def backup_create(self):
        if self.db.execute("SELECT 1 FROM meetings WHERE status='recording' LIMIT 1").fetchone():raise LibraryError('진행 중인 회의를 종료한 뒤 백업해 주세요.')
        folder=self.path.parent/'transfers';folder.mkdir(mode=0o700,exist_ok=True)
        fd,path=tempfile.mkstemp(prefix='archive-',suffix='.sqlite3',dir=folder);os.close(fd)
        try:
            with sqlite3.connect(path) as target:
                self.db.backup(target)
                target.execute('PRAGMA journal_mode=DELETE')
            for suffix in ('-wal', '-shm'):
                Path(path + suffix).unlink(missing_ok=True)
            size=Path(path).stat().st_size
            if size>MAX_BYTES:raise LibraryError('백업이 32GiB를 넘습니다. 보관함 크기를 확인해 주세요.')
            manifest={'format':'yeoul.archive-backup','version':1,'created_at':time.time(),'bytes':size,'sha256':digest(path),'schema':schema(self.db),'counts':counts(self.db)}
            return {'path':path,'manifest':manifest,'target_version':self.backup_version()}
        except BaseException:
            Path(path).unlink(missing_ok=True);raise

    def backup_inspect(self,path,manifest):
        check_manifest(manifest)
        if Path(path).stat().st_size!=manifest['bytes'] or digest(path)!=manifest['sha256']:raise LibraryError('백업 파일의 크기 또는 해시가 다릅니다. 원본 파일을 다시 선택해 주세요.')
        uri=Path(path).resolve().as_uri()+'?mode=ro'
        try:
            with sqlite3.connect(uri,uri=True) as source:
                source.execute('PRAGMA trusted_schema=OFF');source.execute('PRAGMA query_only=ON')
                if schema(source) not in tuple(schema(self.db,p,a,r,m) for p in (False,True) for a in (False,True) for r in (False,True) for m in (False,True)) or schema(source)!=manifest.get('schema'):raise LibraryError('이 서버와 백업의 보관함 구조가 다릅니다. 같은 버전의 여울에서 복구해 주세요.')
                if source.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or source.execute('PRAGMA foreign_key_check').fetchone():raise LibraryError('백업의 데이터 또는 인용 관계가 손상되어 복구할 수 없습니다.')
                if source.execute("SELECT 1 FROM meetings WHERE status='recording' LIMIT 1").fetchone():raise LibraryError('진행 중인 회의가 포함된 백업은 복구할 수 없습니다.')
                if 'parts' in {r[1] for r in source.execute('PRAGMA table_info(captions)')}:
                    from server.pipeline.caption_turns import validate_parts
                    if source.execute('SELECT 1 FROM captions WHERE length(CAST(parts AS BLOB))>131072 OR json_valid(parts)=0 LIMIT 1').fetchone():raise LibraryError('백업의 화자별 문단 형식 또는 크기를 확인해 주세요.')
                    for row in source.execute("SELECT parts,text,start_sample,end_sample FROM captions WHERE parts!='[]'"):
                        try:validate_parts(json.loads(row[0]),row[1],row[2],row[3])
                        except (ValueError,TypeError,RecursionError) as error:raise LibraryError('백업의 화자별 문단과 원문이 다릅니다.') from error
                from .recordings import validate_recordings
                validate_recordings(source)
                imported=counts(source)
                if imported!=manifest.get('counts'):raise LibraryError('백업의 내용과 설명이 일치하지 않습니다.')
            return {'incoming':manifest,'current':counts(self.db),'target_version':self.backup_version()}
        except sqlite3.Error as e:raise LibraryError('올바른 여울 SQLite 백업이 아닙니다.') from e

    def backup_recoveries(self):
        folder=self.path.parent/'recovery';items=[]
        if folder.exists():
            for directory in folder.iterdir():
                if directory.is_symlink() or not re.fullmatch('[a-f0-9]{32}',directory.name):continue
                try:
                    meta=json.loads((directory/'manifest.json').read_text());check_manifest(meta)
                    if (directory/'archive.sqlite3').is_file():items.append({'id':directory.name,'manifest':meta})
                except (OSError,ValueError,LibraryError):continue
        return sorted(items,key=lambda x:x['manifest']['created_at'],reverse=True)

    def backup_recovery(self,identity):
        if not isinstance(identity,str) or not re.fullmatch('[a-f0-9]{32}',identity):raise LibraryError('복구 전 사본을 찾을 수 없습니다.', 'not_found')
        folder=self.path.parent/'recovery'/identity
        if folder.is_symlink():raise LibraryError('복구 전 사본 위치가 올바르지 않습니다.')
        try:
            manifest=json.loads((folder/'manifest.json').read_text());path=folder/'archive.sqlite3'
            if path.is_symlink():raise OSError()
            return {'path':str(path),'manifest':manifest}
        except (OSError,ValueError) as e:raise LibraryError('복구 전 사본을 읽지 못했습니다.') from e

    def backup_restore(self,path,manifest,expected):
        # All calls share the archive's one storage thread. No metadata or recording
        # write can interleave between this version check, recovery copy and commit.
        if expected!=self.backup_version():raise LibraryError('검토 중 보관함이 바뀌었습니다. 백업을 다시 검토해 주세요.', 'conflict')
        self.backup_inspect(path,manifest)
        recovery=self.backup_create();identity=uuid.uuid4().hex
        folder=self.path.parent/'recovery'/identity;folder.mkdir(parents=True,mode=0o700)
        try:
            os.replace(recovery['path'],folder/'archive.sqlite3')
            with open(folder/'manifest.json','x') as f:
                os.chmod(f.name,0o600);json.dump(recovery['manifest'],f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
            # Make a private staging copy: keep the original backup/recovery image
            # unchanged while suspending jobs that must not start by themselves.
            fd,stage=tempfile.mkstemp(dir=self.path.parent/'transfers',suffix='.sqlite3');os.close(fd)
            try:
                shutil.copyfile(path,stage)
                with sqlite3.connect(stage) as source:
                    if 'parts' not in {r[1] for r in source.execute('PRAGMA table_info(captions)')}:source.execute("ALTER TABLE captions ADD COLUMN parts TEXT NOT NULL DEFAULT '[]'")
                    from .recordings import initialize_recordings
                    initialize_recordings(source)
                    from .review import initialize_review
                    initialize_review(source)
                    from server.intelligence.meeting_context import rotate_voice_epochs
                    rotate_voice_epochs(source)
                    old_revision=self.db.execute('SELECT revision FROM meeting_vocabulary WHERE id=1').fetchone()[0]
                    incoming_revision=source.execute('SELECT revision FROM meeting_vocabulary WHERE id=1').fetchone()[0]
                    source.execute('UPDATE meeting_vocabulary SET revision=? WHERE id=1',(max(old_revision,incoming_revision)+1,))
                    paused=source.execute("SELECT COUNT(*) FROM auto_notes_jobs WHERE state IN ('queued','running','awaiting')").fetchone()[0]
                    source.execute("UPDATE auto_notes_jobs SET state='cancelled',error='백업 복구 후 직접 재시도해 주세요.',revision=revision+1 WHERE state IN ('queued','running','awaiting')");source.commit()
                    self.retention_pause_for_import()
                    source.backup(self.db)
                from .migrations import migrate
                migrate(self.db)
                self.db.execute('PRAGMA foreign_keys=ON');self._backup_nonce=uuid.uuid4().hex
                return {'restored':True,'recovery_id':identity,'counts':counts(self.db),'paused_jobs':paused}
            finally:Path(stage).unlink(missing_ok=True)
        except (OSError,sqlite3.Error) as e:raise LibraryError('복구를 완료하지 못했습니다. 복구 전 사본을 확인해 주세요.', 'storage_error') from e

class ArchiveTransfers:
    def __init__(self,app):
        self.app=app;self.pending={};self.receipts={};self.receipt_tokens={};self.receipt_reviews={};self.cleanup_task=None;self.lock_file=None
    def acquire(self):
        app=self.app
        store=getattr(app.library,'store',app.library)
        if store is not None:
            lock=open(store.path.parent/'backup-transfer.lock','a+b');os.fchmod(lock.fileno(),0o600)
            try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:lock.close()
            else:
                self.lock_file=lock
                folder=store.path.parent/'transfers'
                if folder.exists():
                    for path in folder.iterdir():
                        if path.name.endswith('.sqlite3') and path.name.startswith(('archive-','upload-','tmp')):path.unlink(missing_ok=True)
    async def call(self,name,*args):
        from .meetings import storage_call
        return await storage_call(self.app.library,name,*args)
    def discard(self,token,force=False):
        if self.pending.get(token,{}).get("committing") and not force:return
        value=self.pending.pop(token,None)
        if value and value['owned']:Path(value['path']).unlink(missing_ok=True)
    async def close(self):
        if self.cleanup_task:self.cleanup_task.cancel();await asyncio.gather(self.cleanup_task,return_exceptions=True)
        for token in list(self.pending):self.discard(token)
        if self.lock_file:self.lock_file.close();self.lock_file=None
    async def reap(self):
        while True:
            await asyncio.sleep(30)
            for token,value in list(self.pending.items()):
                if time.monotonic()>value['expires']:self.discard(token)
    async def prepare(self,path,manifest,owned):
        try:preview=await self.call('backup_inspect',path,manifest)
        except BaseException:
            if owned:Path(path).unlink(missing_ok=True)
            raise
        for old in list(self.pending):self.discard(old)
        token=secrets.token_urlsafe(32)
        self.pending[token]={'path':path,'manifest':manifest,'target':preview['target_version'],'expires':time.monotonic()+600,'owned':owned}
        if self.cleanup_task is None:self.cleanup_task=asyncio.create_task(self.reap())
        return {**preview,'restore_token':token,'expires_in':600}
    async def handle(self,connection,value):
        op=value['op']
        if self.lock_file is None:self.acquire()
        if self.lock_file is None:raise LibraryError('이 보관함의 백업 작업을 다른 서버가 사용 중입니다. 서버 연결을 확인해 주세요.')
        if op=='backup_discard':self.discard(value.get('restore_token'));return {'discarded':True}
        if op=='backup_status':return self.receipts.get(value.get('request_id'),{'state':'unknown'})
        if op=='backup_recoveries':return {'items':await self.call('backup_recoveries')}
        await self.app.auto_notes.preempt();self.app.composer.yield_to_captions()
        if self.app.busy:raise LibraryError('회의와 AI 작업을 종료한 뒤 백업·복구해 주세요.', 'busy')
        self.app.busy=True;self.app.busy_reason='backup'
        path=None;cleanup=False
        try:
            if op=='backup_export':
                snapshot=await self.call('backup_create');path=snapshot['path'];cleanup=True
                await connection.send(json.dumps({'type':'backup.manifest','manifest':snapshot['manifest']}))
                with open(path,'rb') as stream:
                    while chunk:=stream.read(CHUNK):await connection.send(chunk)
                return {'saved':True,'sha256':snapshot['manifest']['sha256']}
            if op=='backup_inspect':
                manifest=check_manifest(value.get('manifest'));folder=getattr(self.app.library,'store',self.app.library).path.parent/'transfers';folder.mkdir(mode=0o700,exist_ok=True)
                fd,path=tempfile.mkstemp(prefix='upload-',suffix='.sqlite3',dir=folder);cleanup=True
                total=0;h=hashlib.sha256()
                with os.fdopen(fd,'wb') as out:
                    await connection.send(json.dumps({'type':'backup.ready'}))
                    while total<manifest['bytes']:
                        chunk=await asyncio.wait_for(connection.recv(),30)
                        if not isinstance(chunk,bytes) or not 1<=len(chunk)<=CHUNK or total+len(chunk)>manifest['bytes']:raise LibraryError('백업 전송 순서 또는 크기가 올바르지 않습니다.')
                        out.write(chunk);h.update(chunk);total+=len(chunk)
                    out.flush();os.fsync(out.fileno())
                if h.hexdigest()!=manifest['sha256']:raise LibraryError('전송한 백업의 해시가 다릅니다.')
                result=await self.prepare(path,manifest,True);cleanup=False;return result
            if op=='backup_review_recovery':
                item=await self.call('backup_recovery',value.get('recovery_id'))
                return await self.prepare(item['path'],item['manifest'],False)
            if op in ('backup_merge_catalog','backup_merge_preview','backup_merge'):
                identity=value.get('request_id');token=value.get('restore_token')
                if not isinstance(token,str) or len(token)>128:raise LibraryError('백업 검토 정보를 확인해 주세요.')
                if op=='backup_merge' and (not isinstance(identity,str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}',identity)):raise LibraryError('병합 요청 번호를 확인해 주세요.')
                if op=='backup_merge' and identity in self.receipts:
                    if self.receipt_tokens.get(identity)!=token or self.receipt_reviews.get(identity)!=value.get('review_token'):
                        raise LibraryError('이미 사용한 병합 요청 번호입니다.')
                    return self.receipts[identity]
                pending=self.pending.get(token)
                if not pending or pending['expires']<time.monotonic() or pending.get('committing'):
                    raise LibraryError('백업 검토가 만료됐거나 사용 중입니다. 다시 검토해 주세요.')
                if pending['target']!=await self.call('backup_version'):
                    raise LibraryError('검토 중 보관함이 바뀌었습니다. 백업을 다시 검토해 주세요.', 'conflict')
                if op=='backup_merge_catalog':
                    return await self.call('merge_catalog',pending['path'],pending['manifest'],value.get('filters'),value.get('offset',0),value.get('page_size',50))
                if op=='backup_merge_preview':
                    result=await self.call('merge_preview',pending['path'],pending['manifest'],value.get('selection'),pending['target'])
                    review=secrets.token_urlsafe(32);pending['merge_review']={'token':review,'selection':result['selection']}
                    return {**result,'review_token':review}
                if not isinstance(identity,str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}',identity):raise LibraryError('병합 요청 번호를 확인해 주세요.')
                reviewed=pending.get('merge_review')
                if not reviewed or value.get('review_token')!=reviewed['token'] or value.get('confirmed') is not True:
                    raise LibraryError('선택한 회의와 병합 영향을 먼저 확인해 주세요.')
                pending['committing']=True
                self.receipt_tokens[identity]=token;self.receipt_reviews[identity]=reviewed['token'];self.receipts[identity]={'state':'committing'}
                try:
                    result=await self.call('merge_commit',pending['path'],pending['manifest'],reviewed['selection'],pending['target'])
                    self.receipts[identity]={'state':'done',**result}
                    for mid in result['replaced_ids']:self.app.speaker_registries.pop(mid,None)
                    return self.receipts[identity]
                except BaseException:
                    self.receipts[identity]={'state':'failed'};raise
                finally:self.discard(token,force=True)
            if op=='backup_restore':
                identity=value.get('request_id');token=value.get('restore_token')
                if not isinstance(identity,str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}',identity):raise LibraryError('복구 요청 번호를 확인해 주세요.')
                if identity in self.receipts:
                    if self.receipt_tokens[identity]!=token:raise LibraryError('이미 사용한 복구 요청 번호입니다.')
                    return self.receipts[identity]
                pending=self.pending.get(token)
                if not pending or pending['expires']<time.monotonic() or value.get('confirmed') is not True:raise LibraryError('복구 검토가 만료됐거나 확인되지 않았습니다. 다시 검토해 주세요.')
                pending['committing']=True
                self.receipt_tokens[identity]=token
                self.receipts[identity]={'state':'committing'}
                try:
                    result=await self.call('backup_restore',pending['path'],pending['manifest'],pending['target'])
                    self.receipts[identity]={'state':'done',**result};self.app.speaker_registries.clear()
                    return self.receipts[identity]
                except BaseException:
                    self.receipts[identity]={'state':'failed'};raise
                finally:self.discard(token,force=True)
            raise LibraryError('지원하지 않는 백업 요청입니다.')
        finally:
            if cleanup and path:Path(path).unlink(missing_ok=True)
            self.app.busy=False;self.app.busy_reason=None;self.app.auto_notes.kick()
