"""Declarative RPC operation router for /library WebSocket requests."""
import asyncio
import contextlib
import json
import re
import sqlite3
from websockets.exceptions import ConnectionClosed

from server.intelligence.collection_questions import ask_collection
from server.intelligence.preparations import generate_preparation
from server.intelligence.questions import ask_meetings
from server.intelligence.term_suggestions import suggest_terms
from server.storage.annotations import change_annotations
from server.storage.archive import LibraryError
from server.storage.meetings import generate_notes, storage_call
from server.storage.recordings import export_recording
from server.transport.api_contract import ApiError, RequestTrace, TracedConnection, capabilities
from server.transport.protocol import decode_request


async def _handle_capabilities(server, _conn, _val, _ctx):
    return {**capabilities(), **server._model_health()}


async def _handle_update_annotations(server, _conn, value, _ctx):
    if server.busy_reason in ('summary', 'auto_summary'):
        raise LibraryError('회의록 또는 질문 작업이 끝난 뒤 메모·화자 정보를 바꿔 주세요.', 'busy')
    meeting_id = value.get('meeting_id')
    if meeting_id:
        result = await storage_call(
            server.library, 'update_annotations', meeting_id, value.get('expected_revision'), value.get('operation')
        )
        session, _ = server.resolve_live_session(meeting_id=meeting_id)
        if session:
            session.annotations = result
            await session.sync_speaker_annotations()
            session.event('meeting.annotations', annotations=result)
        return result

    session, _ = server.resolve_live_session(session_id=value.get('session_id'))
    if not session or session.identity != value.get('session_id') or session.stopping or session.closed:
        raise LibraryError('현재 회의 연결에서만 변경할 수 있습니다.')
    current = session.annotations
    if type(value.get('expected_revision')) is not int or value['expected_revision'] != current['revision']:
        raise LibraryError('다른 변경이 먼저 저장되었습니다. 최신 내용을 불러온 뒤 다시 시도해 주세요.', 'conflict')
    annotation_operation = value.get('operation')
    if isinstance(annotation_operation, dict) and annotation_operation.get('type') == 'undo':
        if not session.annotation_history:
            raise LibraryError('되돌릴 변경이 없습니다.')
        result = session.annotation_history.pop()
    else:
        keys = getattr(session, 'known_caption_keys', set()) | {
            session.identity + ':' + c.identity for c in session.captions.values()
        }
        result = change_annotations(current, annotation_operation, keys)
        session.annotation_history = (session.annotation_history + [current])[-20:]
    result = {**result, 'revision': current['revision'] + 1, 'can_undo': bool(session.annotation_history)}
    session.annotations = result
    await session.sync_speaker_annotations()
    session.event('meeting.annotations', annotations=result)
    if getattr(session, 'recovery_delivery', None):
        await session.recovery_delivery.wait(result['revision'])
    return result


async def _handle_live_aux(server, connection, value, ctx):
    from server.transport.app import Outbox

    operation = value.get('op')
    await server.auto_notes.preempt()
    progress = Outbox(connection, limit=8)
    ctx['progress_writer'] = asyncio.create_task(progress.run())
    runner = server.composer if operation == 'compose' else server.live_questions
    ctx['generation'] = asyncio.create_task(runner.run(value, progress.emit))
    ctx['watcher'] = asyncio.create_task(connection.wait_closed())
    completed, _ = await asyncio.wait((ctx['generation'], ctx['watcher']), return_when=asyncio.FIRST_COMPLETED)
    if ctx['generation'] not in completed:
        ctx['trace'].code = 'cancelled'
        ctx['generation'].cancel()
        await asyncio.gather(ctx['generation'], return_exceptions=True)
        ctx['aborted'] = True
        return None
    result = await ctx['generation']
    await progress.drain()
    return result


async def _handle_add_snapshot(server, _conn, value, _ctx):
    meeting_id = value.get('meeting_id')
    async with server.snapshot_gate:
        session, live_meeting_id = server.resolve_live_session(session_id=value.get('session_id'), meeting_id=meeting_id)
        if (
            not session
            or live_meeting_id != meeting_id
            or session.identity != value.get('session_id')
            or session.paused
            or session.closed
            or session.stopping
        ):
            raise LibraryError('현재 저장 중이며 일시정지하지 않은 회의에만 화면을 추가할 수 있습니다.')
        result = await storage_call(server.library, 'add_snapshot', meeting_id, session.identity, value)
        session.question_evidence.add_screen(result)
        return result


async def _handle_get_preparation(server, _conn, value, _ctx):
    result = await storage_call(server.library, 'get_preparation', value.get('preparation_id'))
    result['generation_in_progress'] = server.active_preparation_generation == value.get('preparation_id')
    return result


async def _handle_retry_auto_notes(server, _conn, value, _ctx):
    result = await storage_call(server.library, 'retry_auto_notes', value.get('meeting_id'))
    server.auto_notes.kick()
    return result


async def _handle_exclusive_op(server, connection, value, ctx):
    from server.transport.app import Outbox

    operation = value.get('op')
    meeting_id = value.get('meeting_id')
    await server.auto_notes.preempt()
    server.composer.yield_to_captions()
    if server.busy:
        raise LibraryError('실시간 자막 또는 회의록 생성이 진행 중입니다. 종료 후 다시 시도해 주세요.', 'busy')

    model_ops = (
        'review_retry', 'recover_audio', 'retranscribe', 'enroll_voice_profile', 'revise_notes', 'generate',
        'ask', 'ask_collection', 'generate_preparation', 'suggest_terms',
    )
    if operation in model_ops:
        server.busy = True
        server.busy_reason = 'summary'
        ctx['owns_busy'] = True
        if operation == 'generate_preparation':
            server.active_preparation_generation = value.get('preparation_id')
        progress = None
        if operation in ('review_retry', 'recover_audio'):
            from server.storage.review import recover_audio, review_retry
            fn = review_retry if operation == 'review_retry' else recover_audio
            ctx['generation'] = asyncio.create_task(fn(server.library, server.backend, value))
        elif operation == 'retranscribe':
            from server.storage.retranscribe import retranscribe_meeting
            request_id = value.get('request_id')
            emit_retranscribe = None
            if isinstance(request_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', request_id):
                progress = Outbox(connection, limit=16)
                ctx['progress_writer'] = asyncio.create_task(progress.run())
                def emit_retranscribe(state):
                    progress.emit({'type': 'retranscribe.progress', 'request_id': request_id, **state})
            ctx['generation'] = asyncio.create_task(
                retranscribe_meeting(server.library, server.backend, value, emit_retranscribe)
            )
        elif operation == 'enroll_voice_profile':
            from server.storage.voice_profiles import enroll_speaker_profile
            ctx['generation'] = asyncio.create_task(
                enroll_speaker_profile(
                    server.library, server.backend, meeting_id, value.get('speaker_id'), value.get('name')
                )
            )
        elif operation == 'ask_collection':
            request_id = value.get('request_id')
            if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', request_id):
                raise LibraryError('질문 요청 번호를 확인해 주세요.')
            progress = Outbox(connection, limit=8)
            ctx['progress_writer'] = asyncio.create_task(progress.run())
            def emit_question(state):
                progress.emit({'type': 'question.progress', 'request_id': request_id, **state})
            ctx['generation'] = asyncio.create_task(
                ask_collection(
                    server.library, server.backend, value.get('selector'), value.get('fingerprint'),
                    value.get('question'), value.get('language', 'ko'), value.get('prompt_id'),
                    value.get('prompt_revision'), emit_question,
                )
            )
        elif operation == 'revise_notes':
            ctx['generation'] = asyncio.create_task(server.notes_revisions.create(value))
        elif operation == 'suggest_terms':
            ctx['generation'] = asyncio.create_task(suggest_terms(server.backend, value))
        elif operation == 'generate_preparation':
            ctx['generation'] = asyncio.create_task(
                generate_preparation(server.library, server.backend, value.get('preparation_id'), value.get('expected_revision'))
            )
        elif operation == 'ask':
            ctx['generation'] = asyncio.create_task(
                ask_meetings(
                    server.library, server.backend, value.get('meeting_ids'), value.get('question'),
                    value.get('language', 'ko'), value.get('prompt_id'), value.get('prompt_revision'),
                )
            )
        else:
            ctx['generation'] = asyncio.create_task(
                generate_notes(
                    server.library, server.backend, meeting_id, value.get('style', 'structured'),
                    value.get('language', 'ko'), value.get('template_id'),
                )
            )
        ctx['watcher'] = asyncio.create_task(connection.wait_closed())
        completed, _ = await asyncio.wait((ctx['generation'], ctx['watcher']), return_when=asyncio.FIRST_COMPLETED)
        if ctx['generation'] not in completed:
            ctx['trace'].code = 'cancelled'
            ctx['generation'].cancel()
            await asyncio.gather(ctx['generation'], return_exceptions=True)
            ctx['aborted'] = True
            return None
        result = await ctx['generation']
        if progress is not None:
            await progress.drain()
        return result

    if operation == 'apply_notes_revision':
        return await server.notes_revisions.apply(value)
    if operation == 'save_notes':
        return await storage_call(server.library, 'save_notes', meeting_id, value.get('notes'), value.get('expected_revision'))
    if operation in ('trash', 'restore_trash'):
        return await storage_call(server.library, 'set_trash', meeting_id, operation == 'trash')
    if operation == 'restore_version':
        return await storage_call(server.library, 'restore_version', meeting_id, value.get('version_id'), value.get('expected_revision'))
    if operation == 'delete_recordings':
        return await storage_call(server.library, 'delete_recordings', meeting_id)
    if operation == 'retranscribe_undo':
        return await storage_call(server.library, 'undo_retranscribe', meeting_id)
    if operation == 'delete_snapshot':
        return await storage_call(server.library, 'delete_snapshot', meeting_id, value.get('snapshot_id'))
    return await storage_call(server.library, 'delete', meeting_id)


def _storage_op(method, arg_builder):
    async def handler(server, _conn, value, _ctx):
        return await storage_call(server.library, method, *arg_builder(value))
    return handler


async def _handle_retention(server, _conn, value, _ctx):
    return await server.retention.handle(value)


async def _handle_transcript_delete(server, _conn, value, _ctx):
    return await server.transcript_deletion.handle(value)


async def _handle_backup(server, connection, value, _ctx):
    return await server.backups.handle(connection, value)


async def _handle_audio_export(server, connection, value, _ctx):
    return await export_recording(server.library, connection, value.get('meeting_id'), value.get('track_id'))


async def _handle_cancel_auto_notes(server, _conn, value, _ctx):
    return await server.auto_notes.cancel(value.get('meeting_id'))


async def _handle_discard_notes_revision(server, _conn, value, _ctx):
    return server.notes_revisions.discard(value)


RPC_HANDLERS = {
    'capabilities': _handle_capabilities,
    'list_page': _storage_op('list_page', lambda v: (v.get('query', ''), v.get('filters'), v.get('cursor'), v.get('page_size', 50))),
    'meeting_header': _storage_op('meeting_header', lambda v: (v.get('meeting_id'),)),
    'meeting_page': _storage_op('meeting_page', lambda v: (v.get('meeting_id'), v.get('section'), v.get('cursor'), v.get('page_size', 50), v.get('source_version'), v.get('reference'), v.get('at'))),
    'retention_state': _handle_retention,
    'retention_touch': _handle_retention,
    'retention_preview': _handle_retention,
    'retention_configure': _handle_retention,
    'transcript_delete_preview': _handle_transcript_delete,
    'transcript_delete_confirm': _handle_transcript_delete,
    'backup_export': _handle_backup,
    'backup_inspect': _handle_backup,
    'backup_restore': _handle_backup,
    'backup_discard': _handle_backup,
    'backup_recoveries': _handle_backup,
    'backup_review_recovery': _handle_backup,
    'backup_status': _handle_backup,
    'backup_merge_catalog': _handle_backup,
    'backup_merge_preview': _handle_backup,
    'backup_merge': _handle_backup,
    'compose': _handle_live_aux,
    'ask_live': _handle_live_aux,
    'update_annotations': _handle_update_annotations,
    'preparations': _storage_op('preparations', lambda v: (v.get('query', ''), v.get('archived', False), v.get('cursor'))),
    'get_preparation': _handle_get_preparation,
    'save_preparation': _storage_op('save_preparation', lambda v: (v.get('preparation_id'), v.get('expected_revision'), v.get('preparation'))),
    'archive_preparation': _storage_op('archive_preparation', lambda v: (v.get('preparation_id'), v.get('expected_revision'), v.get('archived'))),
    'glossary': _storage_op('glossary', lambda _v: ()),
    'save_glossary': _storage_op('save_glossary', lambda v: (v.get('expected_revision'), v.get('entries'))),
    'voice_profiles': _storage_op('list_voice_profiles', lambda _v: ()),
    'rename_voice_profile': _storage_op('rename_voice_profile', lambda v: (v.get('profile_id'), v.get('name'))),
    'delete_voice_profile': _storage_op('delete_voice_profile', lambda v: (v.get('profile_id'),)),
    'auto_notes_status': _storage_op('auto_notes_status', lambda v: (v.get('meeting_id'),)),
    'cancel_auto_notes': _handle_cancel_auto_notes,
    'retry_auto_notes': _handle_retry_auto_notes,
    'list': _storage_op('list', lambda v: (v.get('query', ''), v.get('filters'))),
    'catalog': _storage_op('catalog', lambda _v: ()),
    'templates': _storage_op('templates', lambda v: (v.get('language', 'ko'),)),
    'export': _storage_op('export_meeting', lambda v: (v.get('meeting_id'), v.get('format'), v.get('options'))),
    'collection_scope': _storage_op('collection_scope', lambda v: (v.get('selector'), v.get('fingerprint'), v.get('offset', 0))),
    'collection_scopes': _storage_op('collection_scopes', lambda v: (v.get('cursor'),)),
    'collection_history': _storage_op('collection_history', lambda v: (v.get('selector'), v.get('cursor'))),
    'question_history': _storage_op('question_history', lambda v: (v.get('meeting_ids'), v.get('cursor'))),
    'saved_questions': _storage_op('saved_questions', lambda v: (v.get('query', ''), v.get('include_archived', False))),
    'save_saved_question': _storage_op('save_saved_question', lambda v: (v.get('prompt_id'), v.get('expected_revision'), v.get('prompt'))),
    'archive_saved_question': _storage_op('archive_saved_question', lambda v: (v.get('prompt_id'), v.get('expected_revision'), v.get('archived'))),
    'save_template': _storage_op('save_template', lambda v: (v.get('template_id'), v.get('expected_revision'), v.get('template'))),
    'archive_template': _storage_op('archive_template', lambda v: (v.get('template_id'), v.get('expected_revision'), v.get('archived'))),
    'update_metadata': _storage_op('update_metadata', lambda v: (v.get('meeting_id'), v.get('expected_revision'), v.get('patch'))),
    'notes_history': _storage_op('notes_history', lambda v: (v.get('meeting_id'),)),
    'notes_version': _storage_op('notes_version', lambda v: (v.get('meeting_id'), v.get('version_id'))),
    'get': _storage_op('get', lambda v: (v.get('meeting_id'),)),
    'add_snapshot': _handle_add_snapshot,
    'audio_clip': _storage_op('recording_clip', lambda v: (v.get('meeting_id'), v.get('track_id'), v.get('offset', 0))),
    'audio_export': _handle_audio_export,
    'get_snapshot': _storage_op('get_snapshot', lambda v: (v.get('meeting_id'), v.get('snapshot_id'), v.get('thumbnail', False))),
    'discard_notes_revision': _handle_discard_notes_revision,
    'review_retry': _handle_exclusive_op,
    'recover_audio': _handle_exclusive_op,
    'retranscribe': _handle_exclusive_op,
    'retranscribe_undo': _handle_exclusive_op,
    'enroll_voice_profile': _handle_exclusive_op,
    'revise_notes': _handle_exclusive_op,
    'apply_notes_revision': _handle_exclusive_op,
    'generate': _handle_exclusive_op,
    'ask': _handle_exclusive_op,
    'ask_collection': _handle_exclusive_op,
    'generate_preparation': _handle_exclusive_op,
    'suggest_terms': _handle_exclusive_op,
    'save_notes': _handle_exclusive_op,
    'delete': _handle_exclusive_op,
    'delete_recordings': _handle_exclusive_op,
    'delete_snapshot': _handle_exclusive_op,
    'trash': _handle_exclusive_op,
    'restore_trash': _handle_exclusive_op,
    'restore_version': _handle_exclusive_op,
}

_INVALIDATE_MEETING_OPS = frozenset({
    'delete', 'trash', 'save_notes', 'restore_version', 'generate',
    'update_annotations', 'delete_snapshot', 'transcript_delete_confirm', 'retranscribe', 'retranscribe_undo', 'enroll_voice_profile',
})
_INVALIDATE_ALL_OPS = frozenset({'backup_restore', 'retention_configure'})


async def dispatch_rpc(server, connection):
    trace = RequestTrace()
    connection = TracedConnection(connection, trace)
    ctx = {'trace': trace, 'generation': None, 'watcher': None, 'progress_writer': None, 'owns_busy': False, 'aborted': False}
    operation = None
    try:
        value = decode_request(await asyncio.wait_for(connection.recv(), 15))
        trace.bind(value)
        if not isinstance(value, dict):
            raise LibraryError('회의 기록 기능을 사용할 수 없습니다.')
        operation, meeting_id = value.get('op'), value.get('meeting_id')
        server.retention.hold()
        if not server.library and operation not in ('capabilities', 'compose', 'ask_live') and (
            operation != 'update_annotations' or meeting_id
        ):
            raise LibraryError('회의 기록 기능을 사용할 수 없습니다.', 'unavailable')
        handler = RPC_HANDLERS.get(operation)
        if handler is None:
            raise LibraryError('지원하지 않는 기록 요청입니다.')
        result = await handler(server, connection, value, ctx)
        if ctx['aborted']:
            return
        if operation in _INVALIDATE_MEETING_OPS:
            server.notes_revisions.invalidate(meeting_id)
        elif operation in _INVALIDATE_ALL_OPS:
            server.notes_revisions.invalidate()
        await connection.send(json.dumps({'ok': True, 'result': result}, ensure_ascii=False))
    except ConnectionClosed:
        trace.code = 'cancelled'
    except (ApiError, LibraryError) as error:
        with contextlib.suppress(ConnectionClosed):
            await connection.send(json.dumps(trace.failure(str(error), error.code), ensure_ascii=False))
    except asyncio.TimeoutError:
        with contextlib.suppress(ConnectionClosed):
            await connection.send(json.dumps(trace.failure('기록 요청 시간이 초과되었습니다.', 'timeout'), ensure_ascii=False))
    except (sqlite3.Error, OSError):
        with contextlib.suppress(ConnectionClosed):
            await connection.send(json.dumps(trace.failure('기록 저장소를 처리하지 못했습니다. 이전 기록은 유지됩니다.', 'storage_error'), ensure_ascii=False))
    except (ValueError, TypeError, KeyError):
        with contextlib.suppress(ConnectionClosed):
            await connection.send(json.dumps(trace.failure('기록 요청 형식이 올바르지 않습니다.', 'invalid_request'), ensure_ascii=False))
    except Exception:
        with contextlib.suppress(ConnectionClosed):
            msg = (
                '발언 준비 번역에 실패했습니다. 입력 초안은 유지됩니다.' if operation == 'compose'
                else '회의 질문에 실패했습니다. 입력과 이전 답변은 유지됩니다.' if operation == 'ask_live'
                else '회의록 처리에 실패했습니다. 이전 정리본은 유지됩니다.'
            )
            await connection.send(json.dumps(trace.failure(msg, 'internal_error'), ensure_ascii=False))
    finally:
        if ctx['generation'] and not ctx['generation'].done():
            ctx['generation'].cancel()
            await asyncio.gather(ctx['generation'], return_exceptions=True)
        if ctx['watcher']:
            ctx['watcher'].cancel()
            await asyncio.gather(ctx['watcher'], return_exceptions=True)
        if ctx['progress_writer']:
            ctx['progress_writer'].cancel()
            await asyncio.gather(ctx['progress_writer'], return_exceptions=True)
        if ctx['owns_busy']:
            server.active_preparation_generation = None
            server.busy = False
            server.busy_reason = None
            server.auto_notes.kick()
        trace.finish()
