"""Authenticated WebSocket transport for live caption sessions and archive RPC."""
import argparse
import asyncio
from collections import deque
import hmac
from http import HTTPStatus
import json
import logging
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import sys
import time

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from server.intelligence.auto_notes import AutoNotes
from server.intelligence.composer import SpeakingDrafts
from server.intelligence.live_questions import LiveQuestions
from server.intelligence.meeting_context import context_summary, make_context, meeting_title, with_meeting_title
from server.intelligence.notes_revision import NotesRevisions
from server.intelligence.personal_context import personal_context
from server.intelligence.preparations import PreparationStartError
from server.pipeline.session import Session, StreamingPolicy
from server.speakers.continuity import VoiceContinuity, validate_resume
from server.speakers.voice_recovery import CheckpointDelivery, VoiceRecovery
from server.storage.backups import ArchiveTransfers
from server.storage.meetings import LibraryError, SerializedMeetingLibrary, storage_call
from server.storage.recordings import RecordingWriter
from server.storage.retention import RetentionControls
from server.storage.transcript_deletion import TranscriptDeletionControls
from server.translation.models import ModelPool, ROOT
from .api_contract import API_VERSION, ApiError, RequestTrace, TracedConnection
from .protocol import decode_request


class Outbox:
    """Bounded network backlog; finals survive coalescing of draft snapshots."""
    def __init__(self, connection, limit=256):
        self.connection = connection
        self.limit = limit
        self.items = deque()
        self.changed = asyncio.Event()
        self.failed = False
        self.sequence = 0
        self.sending = False

    def emit(self, item):
        if self.failed:
            return
        if item['type']=='speaker.activity':
            pending=next((i for i,e in enumerate(self.items) if e['type']=='speaker.activity' and e.get('source')==item.get('source') and e.get('session_id')==item.get('session_id')),None)
            if pending is not None:self.items[pending]=item;self.changed.set();return
        if item['type']=='voice.checkpoint':
            pending=next((i for i,e in enumerate(self.items) if e['type']=='voice.checkpoint'),None)
            if pending is not None:
                self.items[pending]=item;self.changed.set();return
        if len(self.items) >= self.limit:
            discard = next((value for value in self.items if value['type'] in (
                'source.partial', 'translation.delta', 'translation.part_delta', 'translation.partial', 'speaker.activity', 'compose.progress', 'question.progress', 'live_question.progress')), None)
            if discard is None:
                self.failed = True
                asyncio.create_task(self.connection.close(1013, 'caption backlog exceeded; reconnect'))
                return
            self.items.remove(discard)
        self.items.append(item)
        self.changed.set()

    async def run(self):
        while True:
            if not self.items:
                self.changed.clear()
                await self.changed.wait()
            item = self.items.popleft()
            self.sequence += 1
            self.sending = True
            try:
                await asyncio.wait_for(self.connection.send(json.dumps({**item, 'event_seq': self.sequence}, ensure_ascii=False)), 10)
            finally:
                self.sending = False

    async def drain(self):
        deadline = time.monotonic() + 10
        while (self.items or self.sending) and time.monotonic() < deadline and not self.failed:
            await asyncio.sleep(.01)


class CaptionServer:
    def __init__(self, backend, token, vad_threshold=.0015, library=None, streaming=None, *, max_sessions=4):
        from .session_manager import SessionManager
        self.backend, self.token = backend, token
        self.vad_threshold = vad_threshold
        self.streaming = streaming or StreamingPolicy()
        self.library = library
        self.sessions = SessionManager(max_sessions=max_sessions)
        self._legacy_live_session = None
        self._legacy_live_meeting = None
        self.started = time.time()
        self.snapshot_gate = asyncio.Lock()
        self.voice_continuity=VoiceContinuity()
        self.retention=RetentionControls(self)
        self.transcript_deletion=TranscriptDeletionControls(self)
        self.voice_recovery=VoiceRecovery(token)
        self.speaker_registries=self.voice_continuity.entries
        self.auto_notes = AutoNotes(self)
        self.composer = SpeakingDrafts(self)
        self.auxiliary_lock=asyncio.Lock()
        self.live_questions=LiveQuestions(self)
        self.backups = ArchiveTransfers(self)
        self.notes_revisions=NotesRevisions(library,backend)
        self.active_preparation_generation = None
        from server.translation.model_prewarm import ModelPrewarm
        self.model_prewarm = ModelPrewarm(backend)

    @property
    def busy(self):
        return self.sessions.exclusive_reason is not None or self.sessions.any_live or self._legacy_live_session is not None

    @busy.setter
    def busy(self, value):
        if value:
            if self.sessions.exclusive_reason is None and not self.sessions.any_live and self._legacy_live_session is None:
                self.sessions.exclusive_reason = 'manual'
        else:
            self.sessions.exclusive_reason = None

    @property
    def busy_reason(self):
        if self.sessions.exclusive_reason is not None:
            return self.sessions.exclusive_reason
        if self.sessions.any_live or self._legacy_live_session is not None:
            return 'meeting'
        return None

    @busy_reason.setter
    def busy_reason(self, value):
        if value == 'meeting':
            if self.sessions.exclusive_reason == 'manual':
                self.sessions.exclusive_reason = None
        else:
            self.sessions.exclusive_reason = value

    @property
    def live_session(self):
        if self._legacy_live_session is not None:
            return self._legacy_live_session
        entry = self.sessions.first_entry()
        return entry.session if entry is not None else None

    @live_session.setter
    def live_session(self, value):
        self._legacy_live_session = value

    @property
    def live_meeting(self):
        if self._legacy_live_meeting is not None:
            return self._legacy_live_meeting
        entry = self.sessions.first_entry()
        return entry.meeting_id if entry is not None else None

    @live_meeting.setter
    def live_meeting(self, value):
        self._legacy_live_meeting = value

    def resolve_live_session(self, session_id=None, meeting_id=None):
        if session_id is not None:
            entry = self.sessions.get_by_session(session_id)
            if entry is not None:
                return entry.session, entry.meeting_id
        if meeting_id is not None:
            entry = self.sessions.get_by_meeting(meeting_id)
            if entry is not None:
                return entry.session, entry.meeting_id
        if self._legacy_live_session is not None:
            if session_id is None or self._legacy_live_session.identity == session_id:
                if meeting_id is None or self._legacy_live_meeting == meeting_id:
                    return self._legacy_live_session, self._legacy_live_meeting
        return None, None

    def _model_health(self):
        workers = self.backend.workers.items() if hasattr(self.backend, 'workers') else ()
        return {
            'loaded_models': sorted(name for name, worker in workers if not getattr(worker, 'broken', False)),
            'unavailable_models': sorted(name for name, worker in workers if getattr(worker, 'broken', False)),
            'model_prewarm': self.model_prewarm.status,
            'active_sessions': self.sessions.active_count,
            'max_sessions': self.sessions.max_sessions,
            'llm_backend': getattr(self.backend, 'llm_backend_name', 'mlx_worker'),
        }

    async def http(self, connection, request):
        if request.path == '/healthz':
            response = connection.respond(HTTPStatus.OK, json.dumps({
                'status': 'ok', 'busy': self.busy, 'uptime_s': round(time.time() - self.started, 1),
                'api_version': API_VERSION,
                **self._model_health(),
                'speaker_tracking':getattr(self.backend,'native_speaker_status','legacy'),
                'speaker_preview':'ready' if getattr(self.backend,'native_preview',None) is not None else 'unavailable',
                'speech_activity': getattr(self.backend, 'speech_status', 'energy'),
            }))
            response.headers['Content-Type'] = 'application/json'
            return response
        supplied = request.headers.get_all('Authorization')
        if request.path not in ('/ws', '/library') or len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), ('Bearer ' + self.token).encode()):
            trace = RequestTrace()
            response = connection.respond(HTTPStatus.UNAUTHORIZED, json.dumps(trace.failure('Bearer authorization required', 'unauthorized')))
            response.headers['Content-Type'] = 'application/json'
            trace.finish()
            return response
        return None

    async def handle_library(self, connection):
        from .rpc_router import dispatch_rpc
        await dispatch_rpc(self, connection)

    async def handle(self, connection):
        if getattr(getattr(connection, 'request', None), 'path', '/ws') == '/library':
            return await self.handle_library(connection)
        trace = RequestTrace()
        connection = TracedConnection(connection, trace)
        await self.retention.drain()
        await self.auto_notes.preempt()
        self.composer.yield_to_captions()
        rejection = self.sessions.rejection_reason()
        if rejection is not None:
            if rejection == 'summary':
                await connection.send(json.dumps({'type': 'server.busy', 'reason': 'summary',
                    'error': '회의록 또는 질문 작업 중입니다. 완료하거나 취소한 뒤 자막을 시작해 주세요.', 'code': 'busy', 'retryable': True}, ensure_ascii=False))
            await connection.close(1013, 'server is busy')
            return
        slot_id = self.sessions.reserve_live_slot()
        if slot_id is None:
            await connection.close(1013, 'server is busy')
            return
        session = None
        recording = None
        meeting_id = None
        continuity_key = None
        completed = False
        storage_failed = False
        storage_finished = False
        terminal_event = None
        command_trace = None
        outbox = Outbox(connection)
        writer = asyncio.create_task(outbox.run())
        def writer_done(task):
            if not task.cancelled() and task.exception() is not None:
                outbox.failed = True
                asyncio.create_task(connection.close(1013, 'caption delivery timed out'))
        writer.add_done_callback(writer_done)
        try:
            message = decode_request(await asyncio.wait_for(connection.recv(), 15))
            trace.bind(message, live=True)
            if not isinstance(message, dict) or message.get('type') != 'start':
                raise ValueError('First message must be start')
            if type(message.get('auto_notes',False)) is not bool or message.get('auto_notes_language','ko') not in ('ko','en'):
                raise ValueError('Invalid automatic notes setting')
            if message.get('auto_notes') and message.get('save_transcript') is not True:
                raise ValueError('Automatic notes require transcript saving')
            if type(message.get('save_audio',False)) is not bool or message.get('save_audio',False) and message.get('save_transcript') is not True:
                raise ValueError('Audio saving requires transcript archive')
            validate_resume(message)
            if message.get('voice_recovery') is not None and (type(message['voice_recovery']) is not int or message['voice_recovery'] not in (1,2)):raise ValueError('Invalid recovery capability')
            if message.get('voice_recovery') in (1,2) and (not message.get('meeting_id') or type(message.get('annotation_revision',0)) is not int or not 0<=message.get('annotation_revision',0)<=2**53-1):raise ValueError('Invalid recovery binding')
            checkpoint_stamp=None;checkpoint_at=0.;checkpoint_ready=False
            delivery=CheckpointDelivery() if message.get('voice_recovery')==2 else None
            def checkpoint():
                nonlocal checkpoint_stamp,checkpoint_at
                if message.get('voice_recovery') not in (1,2) or session is None or not checkpoint_ready:return
                stamp=(session.speakers.revision,session.annotations['revision'],len(session.known_caption_keys))
                if checkpoint_stamp==stamp and time.monotonic()-checkpoint_at<300:return
                checkpoint_stamp=stamp;checkpoint_at=time.monotonic()
                try:
                    token=self.voice_recovery.seal(session,message.get('meeting_id'),bool(meeting_id))
                    checkpoint_id=secrets.token_hex(16)
                    if delivery:delivery.register(checkpoint_id,session.annotations['revision'])
                    frame={'type':'voice.checkpoint','session_id':session.identity,'logical_meeting_id':message.get('meeting_id'),'status':'ready','token':token,'checkpoint_id':checkpoint_id}
                except (ValueError,TypeError,OverflowError):frame={'type':'voice.checkpoint','session_id':session.identity,'logical_meeting_id':message.get('meeting_id'),'status':'unavailable'}
                # Private control frames bypass transcript storage and the React bridge.
                outbox.emit(frame)
            def storage_error():
                nonlocal storage_failed
                if not storage_failed:
                    storage_failed = True
                    outbox.emit({'type': 'storage.error', 'error': '전사 저장에 실패했습니다. 이 회의의 기록이 일부 누락될 수 있습니다.'})
            def emit(event):
                nonlocal terminal_event
                if event['type'] in ('session.paused', 'session.resumed', 'session.finished', 'pong') and command_trace:
                    event = {**event, 'request_id': command_trace.identity}
                if event['type'] in ('model.error', 'storage.error', 'protocol.error', 'server.error'):
                    event = {**event, 'code': event.get('code', {'model.error':'model_error','storage.error':'storage_error','protocol.error':'invalid_request','server.error':'internal_error'}[event['type']]), 'retryable': event['type']=='model.error'}
                if event["type"] in ("caption.started","source.partial","caption.ended","translation.pending","translation.started"):
                    self.composer.yield_to_captions()
                    self.live_questions.yield_to_captions()
                if event['type'] == 'session.finished':
                    self.live_questions.yield_to_captions()
                    terminal_event = event
                    return
                if event['type']!='session.finished':checkpoint()
                if meeting_id and not storage_failed:
                    try:
                        if isinstance(self.library, SerializedMeetingLibrary):
                            self.library.offer_event(meeting_id, event, storage_error)
                        else:
                            self.library.event(meeting_id, event)
                    except (LibraryError, sqlite3.Error, OSError):
                        storage_error()
                outbox.emit(event)
            async def finish_storage():
                nonlocal storage_finished
                if storage_finished or not meeting_id:
                    return
                storage_finished = True
                try:
                    if recording:recording.flush()
                    if isinstance(self.library, SerializedMeetingLibrary):
                        await self.library.drain()
                    if recording:await storage_call(self.library,'recording_finish',session.identity,completed and not recording.failed)
                    await storage_call(self.library, 'finish', meeting_id, completed and not storage_failed,
                        '전사 저장에 실패하여 기록이 일부 누락될 수 있습니다.' if storage_failed else (None if completed else '연결이 끊겨 전사가 중단되었습니다. 확정되지 않은 음성이 누락될 수 있습니다.'))
                except (LibraryError, sqlite3.Error, OSError):
                    storage_error()
            catalog={'revision':0,'entries':[]}
            context_unavailable=False
            if message.get('context_enabled') is True and self.library is not None:
                try:catalog=await storage_call(self.library,'glossary')
                except (LibraryError,sqlite3.Error,OSError):context_unavailable=True
            try:
                title=meeting_title(message.get('meeting_title',''))
                profile=personal_context(message.get('personal_context'))
                reference_context=make_context(message.get('context_enabled',False),message.get('meeting_topic',''),message.get('reference_documents',[]),catalog)
                reference_context=with_meeting_title(reference_context,title)
            except LibraryError as error:raise ValueError('Invalid meeting context') from error
            if 'transcription_only' in message and type(message['transcription_only']) is not bool:
                raise ValueError('transcription_only must be a boolean')
            session = Session(self.backend, message.get('languages'), message.get('sources'), emit, self.vad_threshold, self.streaming,context=reference_context,
                              auto_language=message.get('auto_language',False),translation_language=message.get('translation_language'),fallback_language=message.get('fallback_language'),
                              transcription_only=message.get('transcription_only',False))
            if type(message.get('speaker_turns',0)) is not int or message.get('speaker_turns',0) not in (0,1):raise ValueError('Invalid speaker turn capability')
            session.caption_turns=message.get('speaker_turns')==1
            if type(message.get('whole_caption_translation',0)) is not int or message.get('whole_caption_translation',0) not in (0,1):raise ValueError('Invalid translation capability')
            session.whole_caption_translation=message.get('whole_caption_translation')==1
            session.recovery_delivery=delivery
            if type(message.get('save_transcript', False)) is not bool:
                raise ValueError('save_transcript must be a boolean')
            if message.get('preparation') is not None and (not message.get('save_transcript') or self.library is None):raise PreparationStartError('회의 준비를 기록과 연결하려면 전사 저장과 보관함이 필요합니다.')
            if message.get('save_transcript', False):
                if self.library is None:
                    storage_error()
                else:
                    try:
                        meeting_id = await storage_call(self.library, 'begin', message.get('meeting_id'), session.identity, session.languages,message.get('preparation'),title)
                    except (LibraryError, sqlite3.Error, OSError) as error:
                        if message.get('preparation') is not None:raise PreparationStartError(str(error) if isinstance(error,LibraryError) else '선택한 회의 준비를 연결하지 못했습니다. 최신 준비를 확인한 뒤 다시 시작해 주세요.') from error
                        storage_error()
            if meeting_id:
                await storage_call(self.library,'configure_auto_notes',meeting_id,message.get('auto_notes',False),message.get('auto_notes_language','ko'))
            if message.get('save_audio') and meeting_id:
                recording=RecordingWriter(self.library,meeting_id,session.identity,session.event)
            if message.get('save_audio') and not recording:
                session.event('recording.error',error='서버 보관함을 사용할 수 없어 음성을 저장하지 못했습니다.')
            profile_applied=False
            session.annotation_scope = meeting_id or session.identity
            session._profile_library = self.library
            session._profile_meeting_id = meeting_id
            try:
                session.voice_profiles = await storage_call(self.library, 'voice_profile_vectors')
            except Exception:
                session.voice_profiles = []
            if meeting_id:
                session.annotations = await storage_call(self.library, 'annotations', meeting_id)
                try:
                    session.context=await storage_call(self.library,'attach_context',meeting_id,session.context,profile)
                    profile_applied=bool(await storage_call(self.library,'meeting_personal_context',meeting_id))
                except (LibraryError,sqlite3.Error,OSError):storage_error()
            continuity_key,speaker_continuity=await self.voice_continuity.attach(session,meeting_id,message,self.library,self.voice_recovery if message.get('voice_recovery') in (1,2) else None)
            session.event('session.loading')
            try:
                if session.transcription_only and len(session.languages) > 1:
                    preparing = asyncio.create_task(self.backend.prepare(session.languages, transcription_only=True))
                else:
                    preparing = asyncio.create_task(self.backend.prepare(session.languages))
                def observe_preparation(task):
                    if task.cancelled():
                        return
                    error = task.exception()
                    if error is not None:
                        print(json.dumps({'event':'model.prepare_failed', 'error_type':type(error).__name__}), flush=True)
                preparing.add_done_callback(observe_preparation)
                if hasattr(connection, 'wait_closed'):
                    disconnected = asyncio.create_task(connection.wait_closed())
                    try:
                        done, _ = await asyncio.wait((preparing, disconnected), return_when=asyncio.FIRST_COMPLETED)
                        if disconnected in done:
                            preparing.cancel()
                            await asyncio.gather(preparing, return_exceptions=True)
                            return
                        loaded = await preparing
                    finally:
                        disconnected.cancel()
                        await asyncio.gather(disconnected, return_exceptions=True)
                else:
                    loaded = await preparing
                prepare_prefixes=getattr(self.backend,'prepare_translation_prefixes',None)
                if prepare_prefixes is not None and not session.transcription_only:
                    prefix_task = asyncio.create_task(prepare_prefixes(session.languages,session.translation_language,session.fallback_language,context=session.context))
                    if hasattr(connection, 'wait_closed'):
                        disconnected = asyncio.create_task(connection.wait_closed())
                        try:
                            done, _ = await asyncio.wait((prefix_task, disconnected), return_when=asyncio.FIRST_COMPLETED)
                            if disconnected in done:
                                prefix_task.cancel()
                                await asyncio.gather(prefix_task, return_exceptions=True)
                                return
                            await prefix_task
                        finally:
                            disconnected.cancel()
                            if not prefix_task.done():
                                prefix_task.cancel()
                            await asyncio.gather(disconnected, prefix_task, return_exceptions=True)
                    else:
                        await prefix_task
            except OSError as error:
                # Executable/model failures must not be reported as archive
                # failures by the outer storage exception handler.
                raise RuntimeError('Model startup failed') from error
            await session.start_speakers()
            if not self.sessions.register_session(slot_id, session, meeting_id):
                await connection.send(json.dumps({'type': 'server.busy', 'reason': 'meeting_active',
                    'error': '이미 진행 중인 회의입니다. 기존 연결을 종료한 뒤 다시 연결해 주세요.', 'code': 'busy', 'retryable': True}, ensure_ascii=False))
                await connection.close(1013, 'meeting already active')
                return
            session.event('session.ready', transcript_revision=(await storage_call(self.library,'transcript_storage',meeting_id)).get('revision',0) if meeting_id else 0, meeting_title_applied=bool(title and session.context.get('meeting_title')==title), audio_recording=bool(recording), sample_rate=16000, channels=1, encoding='pcm_s16le',
                          policy=getattr(self.backend, 'policy', {}),
                          loaded_models=list(loaded), language_detection='selected_languages' if session.auto_language else 'explicit_hints',
                          translation_language=session.translation_language,fallback_language=session.fallback_language,
                          transcription_only=session.transcription_only,
                          speaker_identification=getattr(self.backend, 'speaker_status', 'unavailable'),
                          speaker_tracking='native' if session.native_speakers else 'legacy',
                          speaker_preview=bool(session.native_speakers and getattr(session.native_speakers.service,'preview_native',None) is not None),speaker_turns=1 if session.caption_turns and session.native_speakers else 0,
                          speech_activity=getattr(self.backend, 'speech_status', 'energy'),
                          speaker_continuity=speaker_continuity, next_speaker_number=session.speakers.next_number, annotations=session.annotations,
                          reference_context=context_summary(session.context), context_glossary_unavailable=context_unavailable,
                          personal_context={'version':1,'enabled':profile_applied},
                          prepared_agenda=await storage_call(self.library,'meeting_preparation',meeting_id) if meeting_id else None,
                          streaming={'profile': self.streaming.name,
                                     'first_partial_s': self.streaming.first_partial_s,
                                     'minimum_partial_interval_s': self.streaming.partial_interval_s,
                                     'translation_interval_s': self.streaming.translation_interval_s,
                                     'adaptive': self.streaming.adaptive},
                          **({'meeting_id': meeting_id} if meeting_id else {}))
            if getattr(self.backend, 'speech_status', '') == 'energy_fallback':
                session.event('speech.activity_fallback', start_sample=0)
            checkpoint_ready=True
            checkpoint()
            if speaker_continuity == 'recovered':session.event('speaker.recovered',error='서버 재시작 후 화자 기준을 복구했습니다.')
            if speaker_continuity == 'reset':
                session.event('speaker.reset')
            async for raw in connection:
                command_trace = RequestTrace()
                try:
                    value = decode_request(raw)
                    command_trace.bind(value, live=True)
                    if not isinstance(value, dict):
                        raise ValueError('Message must be a JSON object')
                    kind = value.get('type')
                    if kind == 'audio':
                        accepted=await session.receive_audio(value)
                        if recording:recording.write(accepted)
                    elif kind == 'flush':
                        if 'source' in value:
                            source = value['source']
                            if not isinstance(source, str) or source not in session.sources:
                                raise ValueError('Unknown audio source')
                            if recording:recording.flush(source)
                            session.flush_source(source)
                        else:
                            if recording:recording.flush()
                            session.flush()
                    elif kind == 'pause':
                        async with self.snapshot_gate:
                            if recording:recording.flush()
                            session.pause()
                            await session.pause_speakers()
                    elif kind == 'resume':
                        async with self.snapshot_gate:
                            session.resume()
                    elif kind == 'stop':
                        async with self.snapshot_gate:
                            self.sessions.unregister_session(session.identity)
                        await session.stop()
                        completed = True
                        await finish_storage()
                        if terminal_event:
                            outbox.emit(terminal_event)
                        await outbox.drain()
                        break
                    elif kind == 'voice.checkpoint_ack' and delivery is not None:
                        delivery.acknowledge(value.get('checkpoint_id'))
                    elif kind == 'ping':
                        session.event('pong')
                    else:
                        raise ValueError('Unknown message type')
                except (ValueError, TypeError, KeyError) as error:
                    command_trace.code = error.code if isinstance(error, ApiError) else 'invalid_request'
                    session.event('protocol.error', error='Invalid message; check PCM format, source, sequence and session state', code=command_trace.code, request_id=command_trace.identity)
                finally:
                    if command_trace.operation not in ('audio', 'ping', 'voice.checkpoint_ack') or command_trace.code != 'ok':
                        command_trace.finish()
        except ConnectionClosed:
            pass
        except PreparationStartError as error:
            outbox.emit({'type':'preparation.error','error':str(error)})
            await outbox.drain()
            await connection.close(1008,'invalid meeting preparation')
        except ApiError as error:
            trace.code = error.code
            outbox.emit({'type': 'protocol.error', **trace.failure(str(error), error.code)})
            await outbox.drain()
            await connection.close(1008, 'incompatible or invalid API request')
        except asyncio.TimeoutError:
            # TimeoutError is also an OSError. A missing start message is a
            # transport/protocol timeout, not evidence that SQLite lost data.
            outbox.emit({'type': 'protocol.error', 'error': 'Invalid start message or start timeout'})
            await outbox.drain()
            await connection.close(1008, 'invalid session start')
        except (LibraryError, sqlite3.Error, OSError):
            outbox.emit({'type': 'storage.error', 'error': '전사 저장을 시작하지 못했습니다. 저장 설정과 서버 상태를 확인해 주세요.'})
            await outbox.drain()
            await connection.close(1011, 'transcript storage failed')
        except (ValueError, TypeError, KeyError):
            outbox.emit({'type': 'protocol.error', 'error': 'Invalid start message or start timeout'})
            await outbox.drain()
            await connection.close(1008, 'invalid session start')
        except Exception:
            outbox.emit({'type': 'server.error', 'error': 'Server/model startup failed; inspect local worker logs'})
            await outbox.drain()
            await connection.close(1011, 'model failure')
        finally:
            trace.finish()
            self.live_questions.yield_to_captions()
            async with self.snapshot_gate:
                if session is not None:
                    self.sessions.unregister_session(session.identity)
            if session:
                if getattr(session,'recovery_delivery',None):session.recovery_delivery.close()
                await session.close()
                self.voice_continuity.release(continuity_key,session,meeting_id,completed)
            if session and meeting_id and not storage_finished:
                await finish_storage()
                await outbox.drain()
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
            self.sessions.release_live_slot(slot_id)
            self.auto_notes.kick()


def read_token(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(secrets.token_urlsafe(32) + '\n')
    if path.stat().st_mode & 0o077:
        raise ValueError('Token file permissions must be 0600')
    token = path.read_text().strip()
    if len(token) < 32:
        raise ValueError('Token must contain at least 32 characters')
    return token


async def main():
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    logging.getLogger('websockets').setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--token-file', type=Path, default=ROOT / 'work/server-token')
    parser.add_argument('--library-file', type=Path, default=ROOT / 'work/library/meetings.sqlite3')
    parser.add_argument('--vad-threshold', type=float, default=.0015, help='RMS gate; tune for input level/noise')
    parser.add_argument('--speech-activity', choices=['hybrid', 'energy'], default='hybrid',
                        help='Local neural speech evidence supplements the RMS gate, or energy-only compatibility mode')
    parser.add_argument('--speaker-tracking',choices=['auto','native','legacy'],default='auto')
    parser.add_argument('--streaming-profile', choices=['realtime', 'balanced'], default='realtime',
                        help='Early incremental captions, or the previous one-second cadence')
    parser.add_argument('--prewarm-languages', default='',
                        help='Optionally prepare local models for comma-separated language codes before the first meeting')
    parser.add_argument('--prewarm-transcription-only', action='store_true',
                        help='Prewarm only the ASR model(s) for the selected languages without loading the 27B translator LLM')
    parser.add_argument('--max-sessions', type=int, default=int(os.environ.get('YEOUL_MAX_SESSIONS', '4')),
                        help='Maximum concurrent live caption sessions (default: 4)')
    args = parser.parse_args()
    from server.translation.model_prewarm import parse_prewarm_languages
    try:
        warm_languages = parse_prewarm_languages(args.prewarm_languages)
    except ValueError as error:
        parser.error(str(error))
    backend = ModelPool(speech_activity=args.speech_activity,speaker_tracking=args.speaker_tracking)
    try:
        library = await SerializedMeetingLibrary.create(args.library_file)
    except (sqlite3.Error, OSError):
        library = None
        print('Meeting archive unavailable; live captions remain available without saving.', file=sys.stderr, flush=True)
    app = CaptionServer(backend, read_token(args.token_file), args.vad_threshold, library,
                        StreamingPolicy.profile(args.streaming_profile), max_sessions=args.max_sessions)
    app.auto_notes.kick()
    app.retention.start()
    done = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, done.set)
    try:
        async with serve(app.handle, args.host, args.port, process_request=app.http,
                         max_size=16*1024*1024, max_queue=8, write_limit=32768,
                         compression=None, ping_interval=20, ping_timeout=20,
                         close_timeout=5):
            print(json.dumps({'status': 'listening', 'host': args.host, 'port': args.port,
                              'token_file': str(args.token_file)}), flush=True)
            app.model_prewarm.start(warm_languages, transcription_only=args.prewarm_transcription_only)
            await done.wait()
    finally:
        await app.model_prewarm.close()
        await app.retention.close()
        await app.backups.close()
        await app.auto_notes.close()
        await backend.close()
        if library is not None:
            await library.close()


if __name__ == '__main__':
    asyncio.run(main())
