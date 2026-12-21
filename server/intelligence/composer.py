"""Ephemeral speaking drafts. Real captions preempt and drain draft inference."""
import asyncio
import copy
from dataclasses import dataclass
import re
import threading
import time

from server.storage.archive import LibraryError
from .meeting_context import LANGUAGES,make_context,text
from server.storage.meetings import storage_call

@dataclass
class Request:
    identity: str
    stopped: bool = False
    cancel: object = None

class SpeakingDrafts:
    def __init__(self,server):
        self.server=server
        self.current=self.owner=None
        self.last_live=0.

    def release(self,request):
        if self.owner is request:
            self.owner=None
            if self.server.busy_reason=='compose':
                self.server.busy=False;self.server.busy_reason=None
            self.server.auto_notes.kick()

    def yield_to_captions(self):
        self.last_live=time.monotonic()
        if self.current:
            if self.current.cancel:self.current.cancel.set()
            self.release(self.current)

    def quiet(self):
        if time.monotonic()-self.last_live<.5:return False
        server=self.server
        if server.busy and server.busy_reason not in ('meeting','compose'):return False
        if server.busy_reason=='meeting':
            entries=server.sessions.all_entries()
            sessions=[e.session for e in entries] if entries else ([server.live_session] if server.live_session else [])
            if not sessions:return False
            for session in sessions:
                if session.stopping or session.closed:return False
                if session.active_asr or session.active_translation or session.asr_queue or session.translation_queue or session.awaiting_final_asr:return False
                if any(not caption.locked for caption in session.captions.values()):return False
        return True

    async def run(self,value,emit):
        identity=value.get('request_id')
        source,target=value.get('source'),value.get('target')
        if not isinstance(identity,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',identity):raise LibraryError('발언 준비 요청 번호를 확인해 주세요.')
        if source not in LANGUAGES or target not in LANGUAGES or source==target:raise LibraryError('서로 다른 두 지원 언어를 선택해 주세요.')
        utterance=text(value.get('text'),1000,'발언 초안',True)
        if not utterance:raise LibraryError('말할 내용을 먼저 입력해 주세요.')
        session_id=value.get('session_id')
        if session_id is not None:
            session,_=self.server.resolve_live_session(session_id=session_id)
            if not session or session.identity!=session_id or session.stopping or session.closed:raise LibraryError('회의 연결이 바뀌었습니다. 다시 번역해 주세요.')
            if not {source,target}<=set(session.languages):raise LibraryError('현재 회의에서 선택한 언어를 사용해 주세요.')
            context=copy.deepcopy(session.context)
        else:
            catalog=await storage_call(self.server.library,'glossary') if self.server.library and value.get('context_enabled') is True else None
            context=make_context(value.get('context_enabled',False),value.get('meeting_topic',''),value.get('reference_documents',[]),catalog)
        request=Request(identity)
        previous=self.current
        if previous:
            previous.stopped=True
            if previous.cancel:previous.cancel.set()
            self.release(previous)
        self.current=request
        deadline=time.monotonic()+120
        def progress(phase,content=''):
            if self.current is request and not request.stopped:
                emit({'type':'compose.progress','request_id':identity,'phase':phase,'text':content})
        def cancelled():return {'request_id':identity,'status':'cancelled','text':''}
        try:
            progress('waiting')
            while time.monotonic()<deadline:
                if request.stopped:return cancelled()
                if session_id is not None:
                    live,_=self.server.resolve_live_session(session_id=session_id)
                    if not live or live.identity!=session_id:
                        return {'request_id':identity,'status':'session_changed','text':''}
                if self.server.busy_reason=="auto_summary":
                    await self.server.auto_notes.preempt()
                if not self.quiet():
                    await asyncio.sleep(.05);continue
                if not self.server.busy:
                    self.server.busy=True;self.server.busy_reason='compose';self.owner=request
                await self.server.backend.prepare_summary()
                # Loading and live connection preparation can overlap, but workers
                # are initialized once. Re-check ownership/priority after the await.
                if request.stopped:return cancelled()
                if session_id is not None:
                    live,_=self.server.resolve_live_session(session_id=session_id)
                    if not live or live.identity!=session_id:
                        return {'request_id':identity,'status':'session_changed','text':''}
                if not self.quiet():
                    self.release(request);continue
                request.cancel=threading.Event()
                from server.pipeline.session import Caption,Job
                job=Job(Caption('mic',source,target,0),1,False,text=utterance,context=context,cancel=request.cancel)
                accumulated='';loop=asyncio.get_running_loop()
                def delta(part,token=request.cancel):
                    nonlocal accumulated
                    if request.cancel is not token or token.is_set() or request.stopped:return
                    accumulated+=part.get('text_delta','')
                    progress('translating',accumulated)
                progress('translating')
                async with self.server.auxiliary_lock:
                    if not self.quiet():
                        self.release(request);progress('waiting');continue
                    result=await self.server.backend.translate_draft(job,lambda part:loop.call_soon_threadsafe(delta,part))
                if request.stopped:return cancelled()
                if request.cancel.is_set() or result.get('type')=='cancelled':
                    self.release(request);progress('waiting');continue
                translated=result.get('text','').strip()
                return {'request_id':identity,'status':'truncated' if result.get('truncated') else 'done' if translated else 'empty','text':translated,'source':source,'target':target}
            return {'request_id':identity,'status':'busy','text':''}
        finally:
            request.stopped=True
            if request.cancel:request.cancel.set()
            self.release(request)
            if self.current is request:self.current=None
