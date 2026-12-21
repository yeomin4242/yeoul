"""Opt-in, persistent post-meeting notes; live captions take priority."""
import asyncio
import contextlib
import sqlite3
import time

from server.storage.archive import LibraryError


def initialize_auto_notes(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS auto_notes_jobs (
        meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
        state TEXT NOT NULL, language TEXT NOT NULL,
        notes_revision INTEGER NOT NULL, error TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS auto_notes_queue ON auto_notes_jobs(state,updated_at);''')
    # A completed commit survives restart; interrupted inference can be retried.
    db.execute('''UPDATE auto_notes_jobs SET state=CASE WHEN EXISTS (
        SELECT 1 FROM meetings m WHERE m.id=meeting_id AND m.notes IS NOT NULL
        AND m.notes_revision>auto_notes_jobs.notes_revision) THEN 'completed' ELSE 'queued' END, revision=revision+1
        WHERE state='running' ''')


class AutoNotesManagement:
    def configure_auto_notes(self, meeting_id, enabled, language):
        if type(enabled) is not bool or language not in ('ko','en'):
            raise LibraryError('자동 정리 설정이 올바르지 않습니다.')
        detail = self.get(meeting_id)
        with self.db:
            self.db.execute('''INSERT OR IGNORE INTO auto_notes_jobs
                (meeting_id,state,language,notes_revision,updated_at) VALUES(?,?,?,?,?)''',
                (meeting_id,'awaiting' if enabled else 'off',language,detail['notes_revision'],time.time()))
        return self.auto_notes_status(meeting_id)

    def auto_notes_status(self, meeting_id):
        row = self.db.execute('SELECT state,language,error,updated_at,revision FROM auto_notes_jobs WHERE meeting_id=?',(meeting_id,)).fetchone()
        return dict(row) if row else None

    def complete_auto_notes(self, meeting_id, completed):
        if not completed:
            return
        count = self.db.execute("SELECT COUNT(*) FROM captions WHERE meeting_id=? AND source_final=1 AND trim(text)!=''",(meeting_id,)).fetchone()[0]
        self.db.execute("UPDATE auto_notes_jobs SET state=?,error=?,updated_at=?,revision=revision+1 WHERE meeting_id=? AND state='awaiting'",
            ('queued' if count else 'skipped','' if count else '저장된 확정 원문이 없어 자동 정리를 건너뛰었습니다.',time.time(),meeting_id))

    def next_auto_notes(self):
        row = self.db.execute('''SELECT a.* FROM auto_notes_jobs a JOIN meetings m ON m.id=a.meeting_id
            WHERE a.state='queued' AND m.status='completed' AND m.trashed_at IS NULL
            ORDER BY a.updated_at,a.meeting_id LIMIT 1''').fetchone()
        return dict(row) if row else None

    def set_auto_notes_state(self, meeting_id, state, error=''):
        if state not in ('queued','running','completed','failed','cancelled','skipped'):
            raise LibraryError('자동 정리 상태가 올바르지 않습니다.')
        with self.db:
            self.db.execute('UPDATE auto_notes_jobs SET state=?,error=?,updated_at=?,revision=revision+1 WHERE meeting_id=?',
                (state,error,time.time(),meeting_id))
        return self.auto_notes_status(meeting_id)

    def retry_auto_notes(self, meeting_id):
        detail = self.get(meeting_id)
        job = detail.get('auto_notes')
        if not job or job['state'] not in ('failed','cancelled') or detail['status']!='completed' or detail['trashed_at'] is not None:
            raise LibraryError('종료한 회의의 실패하거나 취소된 자동 정리만 다시 시도할 수 있습니다.')
        if detail['notes'] or not any(c['text'].strip() for c in detail['captions']):
            raise LibraryError('이미 정리본이 있거나 확정 원문이 없습니다. 정리 형식에서 직접 생성해 주세요.')
        with self.db:
            self.db.execute("UPDATE auto_notes_jobs SET state='queued',notes_revision=?,error='',updated_at=?,revision=revision+1 WHERE meeting_id=?",
                (detail['notes_revision'],time.time(),meeting_id))
        return self.auto_notes_status(meeting_id)


class AutoNotes:
    def __init__(self, server):
        self.server = server
        self.wake = asyncio.Event()
        self.runner = self.task = None
        self.meeting_id = None
        self.interrupted_state = 'queued'
        self.yield_until = 0.
        self.closed = False
        self.interrupt_lock = asyncio.Lock()

    def kick(self):
        if self.closed or self.server.library is None:
            return
        if self.runner is None:
            self.runner = asyncio.create_task(self.run())
        self.wake.set()

    async def interrupt(self, state):
        async with self.interrupt_lock:
            from server.storage.meetings import storage_call
            self.yield_until = time.monotonic()+1
            task, meeting_id = self.task, self.meeting_id
            if task and not task.done():
                self.interrupted_state = state
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
                # A task cancelled before its first instruction cannot run finally.
                if self.meeting_id == meeting_id:
                    await storage_call(self.server.library,'set_auto_notes_state',meeting_id,state)
                    self.server.busy=False;self.server.busy_reason=None;self.meeting_id=None
                    self.wake.set()

    async def preempt(self):
        await self.interrupt('queued')

    async def cancel(self, meeting_id):
        from server.storage.meetings import storage_call
        if self.meeting_id == meeting_id and self.task and not self.task.done():
            await self.interrupt('cancelled')
        else:
            await storage_call(self.server.library,'get',meeting_id)
        state = await storage_call(self.server.library,'auto_notes_status',meeting_id)
        if state and state['state'] in ('awaiting','queued','failed'):
            await storage_call(self.server.library,'set_auto_notes_state',meeting_id,'cancelled')
        return await storage_call(self.server.library,'auto_notes_status',meeting_id)

    async def generate(self, job):
        from server.storage.meetings import generate_notes,storage_call
        server = self.server
        try:
            await storage_call(server.library,'set_auto_notes_state',job['meeting_id'],'running')
            detail = await storage_call(server.library,'get',job['meeting_id'])
            if detail['notes'] or detail['notes_revision']!=job['notes_revision']:
                await storage_call(server.library,'set_auto_notes_state',job['meeting_id'],'skipped','기존 정리본 또는 수정 이력을 유지했습니다. 필요하면 직접 다시 정리해 주세요.')
                return
            await generate_notes(server.library,server.backend,job['meeting_id'],'topics',job['language'])
            await storage_call(server.library,'set_auto_notes_state',job['meeting_id'],'completed')
        except asyncio.CancelledError:
            # generate_notes drains/rolls back a cancelled SQLite commit. If it
            # had already returned, retain the completed result instead of retrying.
            detail = await storage_call(server.library,'get',job['meeting_id'])
            state = 'completed' if detail['notes'] and detail['notes_revision']>job['notes_revision'] else self.interrupted_state
            await storage_call(server.library,'set_auto_notes_state',job['meeting_id'],state)
        except LibraryError as error:
            await storage_call(server.library,'set_auto_notes_state',job['meeting_id'],'failed',str(error))
        except Exception:
            with contextlib.suppress(LibraryError,sqlite3.Error,OSError):
                await storage_call(server.library,'set_auto_notes_state',job['meeting_id'],'failed','자동 정리에 실패했습니다. 전사와 이전 기록은 유지됩니다. 다시 시도해 주세요.')
        finally:
            server.busy = False
            server.busy_reason = None
            self.meeting_id = None
            self.wake.set()

    async def run(self):
        from server.storage.meetings import storage_call
        while True:
            await self.wake.wait()
            self.wake.clear()
            if self.server.busy:
                continue
            await asyncio.sleep(max(0,self.yield_until-time.monotonic()))
            if self.server.busy:
                continue
            try:
                job = await storage_call(self.server.library,'next_auto_notes')
            except (LibraryError,sqlite3.Error,OSError):
                await asyncio.sleep(1)
                self.wake.set()
                continue
            if job is None or self.server.busy:
                continue
            self.server.busy = True
            self.server.busy_reason = 'auto_summary'
            self.meeting_id = job['meeting_id']
            self.interrupted_state = 'queued'
            self.task = asyncio.create_task(self.generate(job))
            try:
                await asyncio.shield(self.task)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise

    async def close(self):
        self.closed = True
        await self.preempt()
        if self.runner:
            self.runner.cancel()
            await asyncio.gather(self.runner,return_exceptions=True)
