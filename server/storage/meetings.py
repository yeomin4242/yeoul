"""Private transcript archive and bounded, evidence-based local meeting notes."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import inspect
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import uuid
import unicodedata

from .recordings import RecordingManagement, initialize_recordings
from .retranscribe import RetranscribeManagement, initialize_retranscribe
from .voice_profiles import VoiceProfileManagement, initialize_voice_profiles
from .review import ReviewManagement, initialize_review
from .snapshots import validate_snapshot, MAX_MEETING_BYTES, MAX_SNAPSHOTS
from .annotations import empty_annotations, change_annotations
from server.pipeline.caption_turns import decoded_parts,part_key,evidence_captions,same_sources


from server.intelligence.notes_revision import RevisionStorage
from .archive import ArchiveManagement, LibraryError, initialize_archive
from server.intelligence.templates import TemplateManagement, initialize_templates, validate_template_notes, normalize_template_notes
from server.intelligence.questions import QuestionManagement, initialize_questions
from server.intelligence.collection_questions import CollectionQuestions
from server.intelligence.saved_questions import SavedQuestionManagement, initialize_saved_questions
from .exports import ExportManagement
from .backups import BackupManagement
from server.intelligence.auto_notes import AutoNotesManagement, initialize_auto_notes
from server.intelligence.meeting_context import ContextManagement, initialize_context, mentioned
from server.intelligence.preparations import PreparationManagement, initialize_preparations
from .retention import RetentionManagement
from .transcript_deletion import TranscriptDeletionManagement
from .archive_pages import PagedArchive
from .migrations import backup_before_migration, migrate


class MeetingLibrary(PagedArchive, VoiceProfileManagement, RetranscribeManagement, ReviewManagement, RecordingManagement, RevisionStorage, TranscriptDeletionManagement, RetentionManagement, BackupManagement, CollectionQuestions, ArchiveManagement, TemplateManagement, QuestionManagement, SavedQuestionManagement, ExportManagement, AutoNotesManagement, ContextManagement, PreparationManagement):
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.parent.chmod(0o700)
        backup_before_migration(self.path)
        self.db = sqlite3.connect(self.path)
        self.path.chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.create_function('casefold', 1, lambda value: value.casefold() if value else '', deterministic=True)
        self.db.executescript('''
            PRAGMA foreign_keys=ON;
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS meetings (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, started_at REAL NOT NULL,
                ended_at REAL, status TEXT NOT NULL, languages TEXT NOT NULL,
                notes TEXT, notices TEXT NOT NULL DEFAULT '[]');
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS captions (
                row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                utterance_id TEXT NOT NULL, source TEXT NOT NULL, language TEXT NOT NULL,
                target_language TEXT NOT NULL, start_sample INTEGER NOT NULL, end_sample INTEGER NOT NULL,
                text TEXT NOT NULL DEFAULT '', translation TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending', source_final INTEGER NOT NULL DEFAULT 0,
                locked INTEGER NOT NULL DEFAULT 0, UNIQUE(session_id, utterance_id));
            CREATE TABLE IF NOT EXISTS snapshots (
                row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                capture_id TEXT NOT NULL UNIQUE, captured_at REAL NOT NULL, elapsed_ms INTEGER NOT NULL,
                app_name TEXT NOT NULL, window_title TEXT NOT NULL, ocr_text TEXT NOT NULL,
                width INTEGER NOT NULL, height INTEGER NOT NULL, jpeg BLOB NOT NULL, thumbnail BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS meeting_annotations (
                meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS annotation_history (
                meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(meeting_id,revision));
            CREATE TABLE IF NOT EXISTS note_sources (
                meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS snapshots_meeting ON snapshots(meeting_id,captured_at,row_id);
            CREATE INDEX IF NOT EXISTS sessions_meeting ON sessions(meeting_id,ordinal);
            CREATE INDEX IF NOT EXISTS captions_meeting ON captions(meeting_id,source_final);
            CREATE INDEX IF NOT EXISTS captions_session ON captions(session_id,start_sample,source);
        ''')
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(captions)')}
        for name, declaration in [('speaker_id', 'INTEGER'), ('speaker_status', "TEXT NOT NULL DEFAULT 'unavailable'"),('parts',"TEXT NOT NULL DEFAULT '[]'")]:
            if name not in columns:
                self.db.execute(f'ALTER TABLE captions ADD COLUMN {name} {declaration}')
        initialize_recordings(self.db)
        initialize_retranscribe(self.db)
        initialize_voice_profiles(self.db)
        initialize_review(self.db)
        initialize_archive(self.db)
        initialize_templates(self.db)
        initialize_questions(self.db)
        initialize_saved_questions(self.db)
        initialize_auto_notes(self.db)
        initialize_context(self.db)
        initialize_preparations(self.db)
        self.schema_version = migrate(self.db)
        # A process restart cannot leave a meeting claiming to still record.
        for row in self.db.execute("SELECT id FROM meetings WHERE status='recording'").fetchall():
            self.finish(row['id'], False, '서버가 재시작되어 전사가 중단되었습니다. 확정되지 않은 음성은 포함되지 않습니다.')
        self.db.commit()

    def close(self):
        self.db.close()

    def begin(self, meeting_id, session_id, languages,preparation=None,title=''):
        from server.intelligence.meeting_context import meeting_title
        title=meeting_title(title)
        if meeting_id is None:
            meeting_id = uuid.uuid4().hex
        if not isinstance(meeting_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', meeting_id):
            raise LibraryError('회의 식별자가 올바르지 않습니다.')
        row = self.db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone()
        selected_preparation=self.preparation_start(preparation,meeting_id)
        if row and json.loads(row['languages']) != languages:
            raise LibraryError('다른 언어 설정으로 저장된 회의입니다. 새 회의를 시작해 주세요.')
        with self.db:
            if row:
                if row['trashed_at'] is not None:
                    raise LibraryError('휴지통의 회의는 복원한 뒤 다시 연결해 주세요.')
                if row['status'] == 'completed':
                    raise LibraryError('종료된 회의에는 전사를 추가할 수 없습니다. 새 회의를 시작해 주세요.')
                self.db.execute("UPDATE meetings SET status='recording', ended_at=NULL WHERE id=?", (meeting_id,))
                self.notice(meeting_id, '연결이 복구되었습니다. 연결이 끊긴 동안의 음성이 일부 누락될 수 있습니다.')
            else:
                now = time.time()
                self.db.execute('INSERT INTO meetings(id,title,started_at,status,languages) VALUES(?,?,?,?,?)',
                                (meeting_id, time.strftime('%Y-%m-%d %H:%M 회의', time.localtime(now)), now, 'recording', json.dumps(languages)))
            ordinal = self.db.execute('SELECT COALESCE(MAX(ordinal),-1)+1 FROM sessions WHERE meeting_id=?', (meeting_id,)).fetchone()[0]
            self.db.execute('INSERT INTO sessions VALUES(?,?,?)', (session_id, meeting_id, ordinal))
            self.use_preparation(selected_preparation,meeting_id)
            if title and row is None:self.db.execute('UPDATE meetings SET title=? WHERE id=?',(title,meeting_id))
        return meeting_id

    def notice(self, meeting_id, value):
        row = self.db.execute('SELECT notices FROM meetings WHERE id=?', (meeting_id,)).fetchone()
        if row is None:
            raise LibraryError('회의를 찾을 수 없습니다.', 'not_found')
        values = json.loads(row['notices'])
        if value not in values:
            values.append(value)
            self.db.execute('UPDATE meetings SET notices=? WHERE id=?', (json.dumps(values, ensure_ascii=False), meeting_id))

    def event(self, meeting_id, event):
        kind = event['type']
        if kind == 'speaker.reset':
            with self.db:
                self.notice(meeting_id, '화자 음성 기준이 초기화되어 번호를 이어서 부여했습니다. 이전 화자와의 일치 여부는 다시 확인해야 합니다.')
            return
        if kind == 'audio.gap':
            if event.get('initial_alignment') is True:return
            session=self.db.execute('SELECT ordinal FROM sessions WHERE meeting_id=? AND id=?',(meeting_id,event.get('session_id'))).fetchone()
            if session is not None and session['ordinal']<=self.transcript_storage(meeting_id).get('erased_through_ordinal',-1):return
            with self.db:
                if session is not None and event.get('source') in ('mic','system') and type(event.get('start_sample')) is int and type(event.get('end_sample')) is int and 0<=event['start_sample']<event['end_sample']:
                    self.db.execute('INSERT OR IGNORE INTO review_gaps(meeting_id,session_id,source,start_sample,end_sample) VALUES(?,?,?,?,?)',(meeting_id,event['session_id'],event['source'],event['start_sample'],event['end_sample']))
                self.notice(meeting_id, f"{event.get('source', '')} 오디오 누락: {event.get('start_sample', 0) / 16000:.1f}–{event.get('end_sample', 0) / 16000:.1f}초 (해당 연결 기준)")
            return
        if kind not in ('caption.started', 'source.final', 'caption.final'):
            return
        source=self.db.execute('SELECT ordinal FROM sessions WHERE meeting_id=? AND id=?',(meeting_id,event['session_id'])).fetchone()
        storage=self.transcript_storage(meeting_id)
        if source is None or source['ordinal']<=max(storage.get('sealed_through_ordinal',-1),storage.get('erased_through_ordinal',-1)):return
        values = (meeting_id, event['session_id'], event['utterance_id'], event['source'], event['language'],
                  event['target_language'], event['start_sample'], event['end_sample'])
        key = (event['session_id'], event['utterance_id'])
        with self.db:
            self.db.execute('''INSERT OR IGNORE INTO captions(meeting_id,session_id,utterance_id,source,language,
                target_language,start_sample,end_sample) VALUES(?,?,?,?,?,?,?,?)''', values)
            if kind in ('source.final', 'caption.final'):
                number = event.get('speaker_id')
                if type(number) is not int or not 1 <= number <= 1_000_000:
                    number = None
                self.db.execute('UPDATE captions SET speaker_id=?,speaker_status=? WHERE session_id=? AND utterance_id=? AND locked=0',
                    (number, str(event.get('speaker_status', 'unavailable'))[:32], *key))
            if kind == 'source.final':
                parts=decoded_parts(event.get('parts'),event.get('text',''),event['start_sample'],event['end_sample'])
                self.db.execute('UPDATE captions SET parts=? WHERE session_id=? AND utterance_id=? AND source_final=0 AND locked=0',(json.dumps(parts,ensure_ascii=False),*key))
                self.db.execute('''UPDATE captions SET text=?, end_sample=?, language=?, target_language=?, source_final=1,status='translation_pending'
                    WHERE session_id=? AND utterance_id=? AND source_final=0 AND locked=0''',
                    (event.get('text', ''), event['end_sample'], event['language'],event['target_language'], *key))
            elif kind == 'caption.final':
                original=self.db.execute('SELECT * FROM captions WHERE session_id=? AND utterance_id=?',key).fetchone()
                before=decoded_parts(original['parts'],original['text'],original['start_sample'],original['end_sample'])
                parts=decoded_parts(event.get('parts'),original['text'],original['start_sample'],original['end_sample'])
                if same_sources(before,parts):self.db.execute('UPDATE captions SET parts=? WHERE session_id=? AND utterance_id=? AND locked=0',(json.dumps(parts,ensure_ascii=False),*key))
                # Never promote a mutable ASR draft when final ASR failed.
                self.db.execute('''UPDATE captions SET translation=?,status=?,end_sample=?,locked=1
                    WHERE session_id=? AND utterance_id=? AND locked=0''',
                    (event.get('translation', ''), event.get('status', 'unknown'), event['end_sample'], *key))
                if event.get('status') not in ('ok', 'no_speech', 'empty_asr'):
                    self.notice(meeting_id, '일부 발화의 인식 또는 번역이 완료되지 않았습니다. 회의록은 저장된 확정 원문만 사용합니다.')

    def finish(self, meeting_id, completed, notice=None):
        with self.db:
            self.db.execute("UPDATE audio_tracks SET status='interrupted' WHERE meeting_id=? AND status='recording'", (meeting_id,))
            self.db.execute('UPDATE meetings SET status=?,ended_at=COALESCE(ended_at,?) WHERE id=?',
                            ('completed' if completed else 'interrupted', time.time(), meeting_id))
            self.complete_auto_notes(meeting_id, completed)
            if notice:
                self.notice(meeting_id, notice)
            if self.db.execute("SELECT 1 FROM captions WHERE meeting_id=? AND locked=0 LIMIT 1", (meeting_id,)).fetchone():
                self.notice(meeting_id, '확정되지 않은 발화 또는 번역이 남아 있습니다. 회의록에는 확정 원문만 반영됩니다.')
            # A closed transport will never finish these translations. Preserve
            # committed source text, seal it against late events, and leave
            # mutable ASR drafts hidden rather than promoting them to evidence.
            for row in self.db.execute("SELECT row_id,parts,text,start_sample,end_sample FROM captions WHERE meeting_id=? AND source_final=1 AND text!='' AND locked=0", (meeting_id,)).fetchall():
                parts = decoded_parts(row['parts'], row['text'], row['start_sample'], row['end_sample'])
                for part in parts:
                    if part['status'] == 'translation_pending':
                        part['status'] = 'cancelled'
                self.db.execute("UPDATE captions SET status='cancelled',locked=1,parts=? WHERE row_id=? AND locked=0",
                                (json.dumps(parts, ensure_ascii=False), row['row_id']))

    def _summary(self, row, *, auto_notes=..., caption_count=...):
        result = {key: row[key] for key in ('id', 'title', 'started_at', 'ended_at', 'status', 'notes', 'folder', 'metadata_revision', 'notes_revision', 'trashed_at')}
        result['auto_notes'] = self.auto_notes_status(row['id']) if auto_notes is ... else auto_notes
        result['tags'] = json.loads(row['tags'])
        result['favorite'] = bool(row['favorite'])
        result['notes_format'] = json.loads(row['notes_format'])
        result['caption_count'] = (
            self.db.execute('SELECT COUNT(*) FROM captions WHERE meeting_id=? AND source_final=1 AND text!=?', (row['id'], '')).fetchone()[0]
            if caption_count is ... else caption_count
        )
        return result

    def _summaries(self, rows):
        """Batch-load meeting summaries in O(1) SQL queries instead of 2*N per page."""
        if not rows:
            return []
        ids = [row['id'] for row in rows]
        counts = {}
        auto_notes = {}
        for offset in range(0, len(ids), 500):
            batch = ids[offset:offset + 500]
            placeholders = ','.join('?' * len(batch))
            for mid, count in self.db.execute(
                f"SELECT meeting_id, COUNT(*) FROM captions WHERE meeting_id IN ({placeholders}) AND source_final=1 AND text!='' GROUP BY meeting_id",
                batch,
            ):
                counts[mid] = count
            for job in self.db.execute(
                f"SELECT meeting_id, state, language, error, updated_at, revision FROM auto_notes_jobs WHERE meeting_id IN ({placeholders})",
                batch,
            ):
                auto_notes[job['meeting_id']] = {
                    'state': job['state'],
                    'language': job['language'],
                    'error': job['error'],
                    'updated_at': job['updated_at'],
                    'revision': job['revision'],
                }
        return [
            self._summary(row, auto_notes=auto_notes.get(row['id']), caption_count=counts.get(row['id'], 0))
            for row in rows
        ]

    def get(self, meeting_id):
        if not isinstance(meeting_id, str):
            raise LibraryError('회의 식별자가 필요합니다.')
        row = self.db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone()
        if row is None:
            raise LibraryError('회의를 찾을 수 없습니다.', 'not_found')
        result = self._summary(row)
        result['languages'], result['notices'] = json.loads(row['languages']), json.loads(row['notices'])
        result['reference_context'] = self.meeting_context(meeting_id)
        result['personal_context'] = self.meeting_personal_context(meeting_id)
        result['prepared_agenda'] = self.meeting_preparation(meeting_id)
        result['transcript_storage'] = self.transcript_storage(meeting_id)
        result['annotations'] = self.annotations(meeting_id)
        sources = self.db.execute('SELECT data FROM note_sources WHERE meeting_id=?', (meeting_id,)).fetchone()
        result['note_sources'] = json.loads(sources['data']) if sources else {}
        # Stable evidence IDs use the insertion identity; presentation follows capture
        # position per connection, even if ASR/translation completes out of order.
        rows = self.db.execute('''SELECT c.*,s.ordinal AS session_ordinal FROM captions c JOIN sessions s ON c.session_id=s.id
            WHERE c.meeting_id=? AND (c.source_final=1 OR c.locked=1)
              AND NOT (c.text='' AND c.status IN ('no_speech','empty_asr'))
            ORDER BY s.ordinal,c.start_sample,c.source,c.row_id''', (meeting_id,)).fetchall()
        result['recordings'] = self.recordings(meeting_id)
        result['can_undo_retranscribe'] = self.can_undo_retranscribe(meeting_id)
        result['captions'] = self._present_captions(rows, result['annotations'])
        result['snapshots'] = [{**self._snapshot_metadata(item), 'ocr_text': item['ocr_text'][:2000], 'ocr_truncated': len(item['ocr_text']) > 2000} for item in self.db.execute(
            'SELECT row_id,session_id,session_sample,capture_id,captured_at,elapsed_ms,app_name,window_title,ocr_text,width,height FROM snapshots WHERE meeting_id=? ORDER BY captured_at,row_id', (meeting_id,)).fetchall()]
        result['review_items']=self.review_items(meeting_id,result['captions'],result['annotations'])
        result['recovered_segments']=[dict(r) for r in self.db.execute('SELECT segment_id,source,text,language,translation,target_language FROM offline_recoveries WHERE meeting_id=? ORDER BY segment_id',(meeting_id,))]
        return result

    def annotations(self, meeting_id):
        if not self.db.execute('SELECT 1 FROM meetings WHERE id=?', (meeting_id,)).fetchone():
            raise LibraryError('회의를 찾을 수 없습니다.', 'not_found')
        row = self.db.execute('SELECT data,revision FROM meeting_annotations WHERE meeting_id=?', (meeting_id,)).fetchone()
        state = {**empty_annotations(), **(json.loads(row['data']) if row else {})}
        state['revision'] = row['revision'] if row else 0
        state['can_undo'] = bool(self.db.execute('SELECT 1 FROM annotation_history WHERE meeting_id=? LIMIT 1', (meeting_id,)).fetchone())
        return state

    def update_annotations(self, meeting_id, expected_revision, operation):
        if self.db.execute('SELECT trashed_at FROM meetings WHERE id=?',(meeting_id,)).fetchone() and self.get(meeting_id)['trashed_at'] is not None:
            raise LibraryError('휴지통에서 복원한 뒤 메모·화자 정보를 바꿔 주세요.')
        current = self.annotations(meeting_id)
        if type(expected_revision) is not int or expected_revision != current['revision']:
            raise LibraryError('다른 변경이 먼저 저장되었습니다. 최신 내용을 불러온 뒤 다시 시도해 주세요.', 'conflict')
        with self.db:
            if isinstance(operation, dict) and operation.get('type') == 'undo':
                previous = self.db.execute('SELECT * FROM annotation_history WHERE meeting_id=? ORDER BY revision DESC LIMIT 1', (meeting_id,)).fetchone()
                if previous is None:
                    raise LibraryError('되돌릴 변경이 없습니다.')
                state = json.loads(previous['data'])
                self.db.execute('DELETE FROM annotation_history WHERE meeting_id=? AND revision=?', (meeting_id, previous['revision']))
            else:
                keys=set()
                if isinstance(operation,dict) and operation.get('type') in ('assign_caption','bookmark'):
                    for r in self.db.execute('SELECT * FROM captions WHERE meeting_id=?',(meeting_id,)):
                        parent=r['session_id']+':'+r['utterance_id'];keys.add(parent)
                        keys.update(part_key(parent,p['index']) for p in decoded_parts(r['parts'],r['text'],r['start_sample'],r['end_sample']))
                try:
                    state = change_annotations(current, operation, keys)
                except ValueError as error:
                    raise LibraryError(str(error)) from error
                self.db.execute('INSERT INTO annotation_history VALUES(?,?,?)', (meeting_id, current['revision'], json.dumps(current, ensure_ascii=False)))
                self.db.execute('DELETE FROM annotation_history WHERE meeting_id=? AND revision NOT IN (SELECT revision FROM annotation_history WHERE meeting_id=? ORDER BY revision DESC LIMIT 20)', (meeting_id, meeting_id))
            state['revision'] = current['revision'] + 1
            self.db.execute('INSERT INTO meeting_annotations VALUES(?,?,?) ON CONFLICT(meeting_id) DO UPDATE SET revision=excluded.revision,data=excluded.data',
                (meeting_id, state['revision'], json.dumps(state, ensure_ascii=False)))
        return self.annotations(meeting_id)

    def save_generated_notes(self, meeting_id, notes, sources, expected_revision=None, notes_format=None):
        return self._commit_notes(meeting_id, notes, sources, 'AI 정리', expected_revision, notes_format or {})

    def restore_generated_notes(self, meeting_id, notes, sources):
        with self.db:
            self.db.execute('UPDATE meetings SET notes=? WHERE id=?', (notes, meeting_id))
            self.db.execute('INSERT INTO note_sources VALUES(?,?) ON CONFLICT(meeting_id) DO UPDATE SET data=excluded.data', (meeting_id, json.dumps(sources, ensure_ascii=False)))

    @staticmethod
    def _snapshot_metadata(row):
        return {'id': f"S{row['row_id']:06d}", **{key: row[key] for key in
            ('capture_id', 'captured_at', 'elapsed_ms', 'app_name', 'window_title', 'ocr_text', 'width', 'height')}, **{key:row[key] for key in ('session_id','session_sample') if key in row.keys()}}

    def add_snapshot(self, meeting_id, session_id, value):
        row = self.db.execute("SELECT s.id FROM sessions s JOIN meetings m ON s.meeting_id=m.id "
            "WHERE m.id=? AND s.id=? AND m.status='recording' AND s.ordinal=(SELECT MAX(ordinal) FROM sessions WHERE meeting_id=m.id)",
            (meeting_id, session_id)).fetchone()
        if row is None:
            raise LibraryError('현재 저장 중인 회의에만 화면을 추가할 수 있습니다.')
        try:
            image, thumbnail = validate_snapshot(value)
        except ValueError as error:
            raise LibraryError('화면 이미지 또는 메타데이터 형식·크기 한도를 확인해 주세요.') from error
        duplicate = self.db.execute('SELECT * FROM snapshots WHERE capture_id=?', (value['capture_id'],)).fetchone()
        if duplicate:
            if duplicate['meeting_id'] != meeting_id or duplicate['session_id'] != session_id:
                raise LibraryError('다른 회의에서 사용한 화면 식별자입니다.')
            return self._snapshot_metadata(duplicate)
        count, total = self.db.execute('SELECT COUNT(*),COALESCE(SUM(length(jpeg)+length(thumbnail)+length(CAST(ocr_text AS BLOB))+length(CAST(app_name AS BLOB))+length(CAST(window_title AS BLOB))),0) FROM snapshots WHERE meeting_id=?', (meeting_id,)).fetchone()
        metadata_bytes = sum(len(value[key].encode('utf-8')) for key in ('ocr_text', 'app_name', 'window_title'))
        if count >= MAX_SNAPSHOTS or total + len(image) + len(thumbnail) + metadata_bytes > MAX_MEETING_BYTES:
            raise LibraryError('회의당 화면 저장 한도(200장·64MiB)에 도달했습니다.')
        with self.db:
            cursor = self.db.execute('''INSERT INTO snapshots(meeting_id,session_id,capture_id,captured_at,elapsed_ms,app_name,window_title,ocr_text,width,height,jpeg,thumbnail)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (meeting_id, session_id, *(value[key] for key in
                ('capture_id','captured_at','elapsed_ms','app_name','window_title','ocr_text','width','height')), image, thumbnail))
            sample=value.get('session_sample')
            if type(sample) is int and 0<=sample<=16000*8*3600:self.db.execute('UPDATE snapshots SET session_sample=? WHERE row_id=?',(sample,cursor.lastrowid))
        return self._snapshot_metadata(self.db.execute('SELECT * FROM snapshots WHERE row_id=?', (cursor.lastrowid,)).fetchone())

    def snapshot_evidence(self, meeting_id):
        return [self._snapshot_metadata(row) for row in self.db.execute(
            "SELECT row_id,capture_id,captured_at,elapsed_ms,app_name,window_title,ocr_text,width,height FROM snapshots WHERE meeting_id=? ORDER BY captured_at,row_id", (meeting_id,)).fetchall()]

    def get_snapshot(self, meeting_id, snapshot_id, thumbnail=False):
        if not isinstance(meeting_id, str) or not self.db.execute('SELECT 1 FROM meetings WHERE id=?', (meeting_id,)).fetchone():
            raise LibraryError('회의를 찾을 수 없습니다.', 'not_found')
        if not isinstance(snapshot_id, str) or not re.fullmatch(r'S[0-9]{6,}', snapshot_id) or type(thumbnail) is not bool:
            raise LibraryError('화면 식별자 또는 미리보기 설정이 올바르지 않습니다.')
        row = self.db.execute('SELECT * FROM snapshots WHERE meeting_id=? AND row_id=?', (meeting_id, int(snapshot_id[1:]))).fetchone()
        if row is None:
            raise LibraryError('저장된 화면을 찾을 수 없습니다.', 'not_found')
        return {**self._snapshot_metadata(row), 'jpeg_base64': base64.b64encode(row['thumbnail' if thumbnail else 'jpeg']).decode('ascii')}

    def delete_snapshot(self, meeting_id, snapshot_id):
        if self.get(meeting_id)['status'] == 'recording':
            raise LibraryError('회의 종료 후 화면을 삭제할 수 있습니다.')
        self.get_snapshot(meeting_id, snapshot_id)
        with self.db:
            if '[' + snapshot_id + ']' in (self.get(meeting_id)['notes'] or ''):
                self.notice(meeting_id, f'정리본이 인용한 화면 [{snapshot_id}]이 삭제되었습니다. 해당 근거를 다시 확인해 주세요.')
            self.db.execute('DELETE FROM snapshots WHERE meeting_id=? AND row_id=?', (meeting_id, int(snapshot_id[1:])))
        return {'deleted': True}

    def save_notes(self, meeting_id, notes, expected_revision=None):
        return self._commit_notes(meeting_id, notes, self.get(meeting_id)['note_sources'], '수정 저장', expected_revision)

    def restore_notes(self, meeting_id, notes):
        # Internal compensation after a cancelled generation; None must stay NULL.
        with self.db:
            self.db.execute('UPDATE meetings SET notes=? WHERE id=?', (notes, meeting_id))

    def delete(self, meeting_id):
        if self.get(meeting_id)['status'] == 'recording':
            raise LibraryError('진행 중인 회의는 삭제할 수 없습니다.', 'busy')
        with self.db:
            self.db.execute('DELETE FROM meetings WHERE id=?', (meeting_id,))
        return {'deleted': True}


class SerializedMeetingLibrary:
    """A single storage thread owns SQLite; capture only enqueues bounded writes."""
    def __init__(self, executor, store, write_limit=256):
        self.executor = executor
        self.store = store
        self.write_limit = write_limit
        self.pending = set()
        self.loop = asyncio.get_running_loop()

    @classmethod
    async def create(cls, path, write_limit=256, store_factory=MeetingLibrary):
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='meeting-storage')
        try:
            store = await asyncio.get_running_loop().run_in_executor(executor, store_factory, path)
        except BaseException:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        return cls(executor, store, write_limit)

    async def call(self, operation, *args):
        future = self.loop.run_in_executor(self.executor, getattr(self.store, operation), *args)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # A cancelled asyncio waiter cannot cancel a running SQLite commit.
            # Keep the caller/gate alive until that operation actually finishes.
            while not future.done():
                try:
                    await asyncio.shield(future)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not future.cancelled():
                future.exception()
            raise

    def offer_event(self, meeting_id, event, on_error):
        if event['type'] not in ('caption.started', 'source.final', 'caption.final', 'audio.gap', 'speaker.reset'):
            return
        if len(self.pending) >= self.write_limit:
            raise LibraryError('전사 저장 대기열이 가득 찼습니다. 일부 기록이 누락될 수 있습니다.')
        future = self.loop.run_in_executor(self.executor, self.store.event, meeting_id, dict(event))
        self.pending.add(future)
        def completed(done):
            self.pending.discard(done)
            if done.cancelled() or done.exception() is not None:
                on_error()
        future.add_done_callback(completed)

    def offer_recording(self, args, on_error):
        if len(self.pending) >= self.write_limit:
            raise LibraryError('음성 저장 대기열이 가득 찼습니다.')
        future = self.loop.run_in_executor(self.executor, self.store.recording_append, *args)
        self.pending.add(future)
        def completed(done):
            self.pending.discard(done)
            if done.cancelled() or done.exception() is not None:on_error()
        future.add_done_callback(completed)

    async def drain(self):
        while self.pending:
            await asyncio.gather(*tuple(self.pending), return_exceptions=True)

    async def close(self):
        await self.drain()
        await self.call('close')
        await asyncio.to_thread(self.executor.shutdown, wait=True)


async def storage_call(library, operation, *args):
    if isinstance(library, SerializedMeetingLibrary):
        return await library.call(operation, *args)
    return getattr(library, operation)(*args)


SECTIONS = ('요약', '주요 논의', '결정 사항', '할 일', '미정 사항')
SUMMARY_LIMIT = 6000
MAX_TRANSCRIPT_CHARS = 2_000_000
CITATION = re.compile(r'\[([CSN][0-9]+)\]')
_GROUPED_CITATIONS = re.compile(r'\[([CSN][0-9]+(?:\s*[,;]\s*[CSN][0-9]+)+)\]')
_CODE_FENCE = re.compile(r'^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$', re.DOTALL)


def normalize_topic_headings(output, language='ko'):
    """Ensure a single top-level # title and a single trailing Next Steps section."""
    if not isinstance(output, str):
        return output
    expected_last = 'Next Steps' if language == 'en' else '다음 할 일'
    placeholders = {
        '- No confirmed next steps.', '- No confirmed next steps',
        '- 확인된 할 일 없음.', '- 확인된 할 일 없음',
        '- 확인된 다음 할 일 없음.', '- 확인된 다음 할 일 없음',
    }
    raw_lines = output.splitlines()
    title_seen = False
    lines = []
    for index, raw in enumerate(raw_lines):
        stripped = raw.strip()
        heading = re.fullmatch(r'(#{1,6})\s+(.+?)\s*#*', stripped)
        if heading:
            level = len(heading.group(1))
            text = heading.group(2).strip()
            if level == 1:
                if not title_seen:
                    title_seen = True
                    lines.append(raw)
                else:
                    next_nonempty = next((l.strip() for l in raw_lines[index + 1:] if l.strip()), '')
                    if re.fullmatch(r'#{1,6}\s+.+', next_nonempty):
                        continue
                    lines.append('## ' + text)
                continue
            if level >= 3 and title_seen:
                next_nonempty = next((l.strip() for l in raw_lines[index + 1:] if l.strip()), '')
                if re.fullmatch(r'#{1,6}\s+.+', next_nonempty):
                    continue
                lines.append('## ' + text)
                continue
        lines.append(raw)

    # Consolidate any repeated or out-of-order Next Steps sections at the end.
    header, sections = [], []
    current_title, current_body = None, []
    for raw in lines:
        m = re.fullmatch(r'##\s+(.+?)\s*#*', raw.strip())
        if m:
            if current_title is not None:
                sections.append((current_title, current_body))
            current_title = m.group(1).strip()
            current_body = []
        elif current_title is None:
            header.append(raw)
        else:
            current_body.append(raw)
    if current_title is not None:
        sections.append((current_title, current_body))

    next_bodies = [body for title, body in sections if title == expected_last]
    if len(next_bodies) > 1 or (len(next_bodies) == 1 and sections and sections[-1][0] != expected_last):
        kept = [(title, body) for title, body in sections if title != expected_last]
        merged_items = []
        for body in next_bodies:
            for item in body:
                if item.strip() and item not in merged_items:
                    merged_items.append(item)
        non_placeholder = [item for item in merged_items if item.strip() not in placeholders]
        final_next = non_placeholder if non_placeholder else (merged_items[:1] if merged_items else [])
        rebuilt = list(header)
        for title, body in kept:
            rebuilt.append('## ' + title)
            rebuilt.extend(body)
        if final_next:
            rebuilt.append('## ' + expected_last)
            rebuilt.extend(final_next)
        return '\n'.join(rebuilt)
    return '\n'.join(lines)


def normalize_citations(output, allowed):
    """Expand grouped citation brackets and canonicalize zero-padded IDs in allowed."""
    if not isinstance(output, str):
        return output
    text = output.strip()
    fenced = _CODE_FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    # Expand comma/semicolon-grouped brackets like [C000001, C000002] into [C000001][C000002].
    def expand_group(match):
        ids = [item.strip() for item in re.split(r'\s*[,;]\s*', match.group(1))]
        return ''.join(f'[{item}]' for item in ids)
    text = _GROUPED_CITATIONS.sub(expand_group, text)
    # Models occasionally drop or repeat a leading zero in a zero-padded 6-digit ID
    # (e.g. [C00022] or [C0000001] for [C000022]/[C000001]). Canonicalize only
    # zero-padded spellings (4..16 digits starting with '0') when that exact ID
    # is present in allowed; never repair unpadded [C1] or unknown IDs.
    def canonical(match):
        identity = match.group(1)
        if identity in allowed:
            return match.group(0)
        digits = identity[1:]
        if not (4 <= len(digits) <= 16 and digits.startswith('0')):
            return match.group(0)
        candidate = identity[0] + f"{int(digits):06d}"
        return '[' + candidate + ']' if candidate in allowed else match.group(0)
    return CITATION.sub(canonical, text)


def split_text(text, limit=SUMMARY_LIMIT):
    """No truncation: every character, including a single very long utterance, goes through inference."""
    return [text[offset:offset + limit] for offset in range(0, len(text), limit)]


def validate_notes(output, evidence):
    """Check Markdown units and citation provenance, not the truth of model claims."""
    citations = CITATION.findall(output)
    if not citations or any(identity not in evidence for identity in citations):
        raise LibraryError('정리본의 전사 근거를 검증하지 못했습니다. 다시 시도해 주세요.', 'model_error')
    found = set()
    bodies = {title: False for title in SECTIONS}
    current = None
    block, bullet_indent = [], None
    placeholder_pattern = re.compile(r'(?:확인된 (?:결정 사항|결정|사항|할 일|미정 사항) 없음|없음|미정|담당자[:：]? 미정|기한[:：]? 미정)[.!。]?')

    def flush():
        nonlocal block, bullet_indent
        if not block:
            return
        plain_lines = [re.sub(r'^(?:[-*+]\s+|\d+[.)]\s+)', '', line.strip()) for line in block]
        content = CITATION.sub('', ' '.join(plain_lines))
        content = re.sub(r'(?:전사 )?근거[:：]?', '', content).strip(' -*+0123456789.()[]:：')
        if not re.search(r'[^\W\d_]', content):
            raise LibraryError('정리본에 내용이 없는 근거 표시가 있습니다. 다시 시도해 주세요.')
        placeholders = all(placeholder_pattern.fullmatch(line) for line in plain_lines)
        if not placeholders and not CITATION.search('\n'.join(block)):
            raise LibraryError('정리본에 전사 근거가 없는 내용이 있습니다. 다시 시도해 주세요.')
        if current is not None:
            bodies[current] = True
        block, bullet_indent = [], None

    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            # Blank lines delimit paragraphs; a bullet's indented subtree remains
            # one logical unit until the next sibling item or section heading.
            if bullet_indent is None:
                flush()
            continue
        heading = re.fullmatch(r'#{1,6}\s+(.+?)\s*#*', line)
        if heading:
            flush()
            title = heading.group(1).strip()
            if title in SECTIONS:
                found.add(title)
                current = title
            elif not CITATION.search(title):
                raise LibraryError('정리본에 검증되지 않은 제목이 있습니다. 다시 시도해 주세요.')
            continue
        indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())
        item = re.match(r'(?:[-*+]\s+|\d+[.)]\s+)', line)
        if item:
            if bullet_indent is None or indent <= bullet_indent:
                flush()
                bullet_indent = indent
        elif bullet_indent is not None and indent <= bullet_indent:
            flush()
        block.append(line)
    flush()
    if found != set(SECTIONS) or not all(bodies.values()):
        raise LibraryError('정리본의 다섯 항목 제목이 누락되었습니다. 다시 시도해 주세요.')


def validate_topic_notes(output, evidence, language='ko'):
    """Validate topic layout and per-unit provenance, including nested lists."""
    if not isinstance(output, str):
        raise LibraryError('정리본 형식이 올바르지 않습니다.')
    citations = CITATION.findall(output)
    if not citations or any(identity not in evidence for identity in citations):
        raise LibraryError('정리본의 전사·화면 근거를 검증하지 못했습니다. 다시 시도해 주세요.')
    expected_last = 'Next Steps' if language == 'en' else '다음 할 일'
    title_seen, sections, section_has_body = False, [], False
    block, bullet_indent = [], None
    placeholders = (
        'No confirmed next steps.', 'No confirmed next steps',
        '확인된 할 일 없음.', '확인된 할 일 없음',
        '확인된 다음 할 일 없음.', '확인된 다음 할 일 없음',
    )

    def flush():
        nonlocal block, bullet_indent, section_has_body
        if not block:
            return
        plain = ' '.join(re.sub(r'^(?:[-*+]\s+|\d+[.)]\s+)', '', line.strip()) for line in block)
        content = CITATION.sub('', plain).strip(' -*+0123456789.()[]:：')
        if not re.search(r'[^\W\d_]', content):
            raise LibraryError('내용이 없는 정리 항목이 있습니다.')
        if plain not in placeholders and not CITATION.search(plain):
            raise LibraryError('정리본에 전사·화면 근거가 없는 내용이 있습니다.')
        if sections and sections[-1] == expected_last and plain not in placeholders and not re.search(r'\*\*[^*]+\*\*', plain):
            raise LibraryError('마지막 할 일의 행동 문구는 굵게 표시해야 합니다.')
        section_has_body = True
        block, bullet_indent = [], None

    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            if bullet_indent is None:
                flush()
            continue
        heading = re.fullmatch(r'(#{1,6})\s+(.+?)\s*#*', line)
        if heading:
            flush()
            level, text = len(heading[1]), heading[2].strip()
            if level == 1:
                if title_seen or sections or len(CITATION.sub('', text).strip()) < 3:
                    raise LibraryError('회의 제목 형식이 올바르지 않습니다.')
                title_seen = True
            elif level == 2:
                if not title_seen or (sections and not section_has_body) or expected_last in sections:
                    raise LibraryError('주제별 정리 항목이 비어 있거나 순서가 올바르지 않습니다.')
                sections.append(text)
                section_has_body = False
            else:
                raise LibraryError('주제별 정리본은 # 제목과 ## 주제 제목을 사용해야 합니다.')
            continue
        if not sections:
            raise LibraryError('주제 제목 없이 본문이 시작되었습니다.')
        indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())
        if re.match(r'(?:[-*+]\s+|\d+[.)]\s+)', line):
            if bullet_indent is None or indent <= bullet_indent:
                flush()
                bullet_indent = indent
        elif bullet_indent is not None and indent <= bullet_indent:
            flush()
        block.append(line)
    flush()
    if not title_seen or len(sections) < 2 or sections[-1] != expected_last or not section_has_body:
        raise LibraryError('회의 제목·논의 주제·마지막 할 일 항목을 확인하지 못했습니다.')


def reduce_groups(pieces, limit=SUMMARY_LIMIT):
    groups, group = [], ''
    for raw in pieces:
        piece = raw.strip()
        if len(piece) > limit:
            raise LibraryError('중간 정리본이 너무 길어 통합하지 못했습니다. 이전 정리본은 유지됩니다.')
        candidate = group + ('\n\n' if group else '') + piece
        if len(candidate) > limit:
            groups.append(group)
            group = piece
        else:
            group = candidate
    if group:
        groups.append(group)
    return groups


async def generate_notes(library, backend, meeting_id, style='structured', language='ko', template_id=None):
    if style not in ('structured', 'topics', 'template') or language not in ('ko', 'en'):
        raise LibraryError('정리 방식 또는 언어가 올바르지 않습니다.')
    template = await storage_call(library, 'resolve_template', template_id, language) if style == 'template' else None
    detail = await storage_call(library, 'get', meeting_id)
    if detail.get('trashed_at') is not None:
        raise LibraryError('휴지통에서 복원한 뒤 회의록을 정리해 주세요.')
    if detail['status'] == 'recording':
        raise LibraryError('회의가 끝난 뒤 정리할 수 있습니다.')
    captions = [c for c in detail['captions'] if c['text'].strip()]
    if not captions:
        raise LibraryError('저장된 확정 원문이 없어 회의록을 만들 수 없습니다.')
    screenshots = await storage_call(library, 'snapshot_evidence', meeting_id)
    raw_notes = detail.get('annotations', {}).get('raw_notes', '')
    if len(raw_notes) + sum(len(c['text']) for c in captions) + sum(len(shot['ocr_text']) for shot in screenshots) > MAX_TRANSCRIPT_CHARS:
        raise LibraryError('전사·화면 텍스트가 2,000,000자를 초과하여 한 번에 정리할 수 없습니다. 원문은 보존되며 이전 정리본은 유지됩니다.')
    await backend.prepare_summary()
    lines = []
    for caption in evidence_captions(captions):
        number = caption.get('effective_speaker_id', caption.get('speaker_id'))
        speaker = f"speaker {number} (voice estimate; user correction={caption.get('speaker_corrected', False)})" if number else 'speaker unknown'
        if caption.get('speaker_name'):
            speaker += ' user-provided alias=' + json.dumps(caption['speaker_name'], ensure_ascii=False)
        prefix = f"[{caption['id']}] ({caption['source']}, {caption['language']}, {speaker}) "
        for part in split_text(caption['text'], SUMMARY_LIMIT - len(prefix) - 1):
            lines.append((prefix + part + '\n', caption['id']))
    for shot in screenshots:
        prefix = f"[{shot['id']}] (SCREEN TEXT, {shot['app_name']}, elapsed_ms={shot['elapsed_ms']}) "
        for part in split_text(shot['ocr_text'], SUMMARY_LIMIT - len(prefix) - 1):
            lines.append((prefix + part + '\n', shot['id']))
    if raw_notes.strip():
        prefix = '[N000001] (USER PERSONAL NOTE, not a spoken quote or proof of agreement) '
        for part in split_text(raw_notes, SUMMARY_LIMIT - len(prefix) - 1):
            lines.append((prefix + part + '\n', 'N000001'))
    chunks, current, evidence = [], '', set()
    for line, identity in lines:
        if current and len(current) + len(line) > SUMMARY_LIMIT:
            chunks.append((current, evidence))
            current, evidence = '', set()
        current += line
        evidence.add(identity)
    if current:
        chunks.append((current, evidence))

    profile=detail.get('personal_context')
    restricted_profile_names=[]
    if profile:
        original=unicodedata.normalize('NFKC','\n'.join(c['text']+'\n'+c.get('speaker_name','') for c in captions)+'\n'+raw_notes+'\n'+'\n'.join(s['ocr_text'] for s in screenshots)).casefold()
        restricted_profile_names=[profile[key] for key in ('name','company') if len(profile[key])>=2 and not mentioned(profile[key],original)]
    summarize_params = inspect.signature(backend.summarize).parameters
    supports_retry_kwargs = (
        ('temperature' in summarize_params and 'retry_hint' in summarize_params)
        or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in summarize_params.values())
    )

    async def summarize(text, stage, evidence=None):
        retry_schedule = (0.0, 0.25, 0.45) if supports_retry_kwargs else (0.0,)
        last_error = None
        retry_hint = None
        for attempt, temp in enumerate(retry_schedule):
            extra = {}
            if attempt > 0 and supports_retry_kwargs:
                extra = {'temperature': temp, 'retry_hint': retry_hint}
            # Legacy fakes/older model adapters keep their two-argument contract.
            if profile:
                result = await backend.summarize(text, stage, style=style, language=language, template=template, personal_context=profile, **extra)
            elif template:
                result = await backend.summarize(text, stage, style=style, language=language, template=template, **extra)
            elif extra:
                result = await backend.summarize(text, stage, style=style, language=language, **extra)
            else:
                result = await backend.summarize(text, stage) if style == 'structured' and language == 'ko' else await backend.summarize(text, stage, style=style, language=language)
            try:
                if result.get('type') != 'result' or result.get('truncated') or not result.get('text', '').strip():
                    raise LibraryError('정리 생성이 완료되지 않았습니다. 이전 정리본은 유지됩니다. 다시 시도해 주세요.')
                output = result['text'].strip()
                if restricted_profile_names:
                    normalized = unicodedata.normalize('NFKC', output).casefold()
                    if any(mentioned(value, normalized) for value in restricted_profile_names):
                        raise LibraryError('원문에 없는 내 정보가 정리본에 포함되어 저장하지 않았습니다. 이전 정리본은 유지됩니다. 다시 정리해 주세요.')
                # Each stage may cite only evidence carried by its own input.
                allowed = set(CITATION.findall(text)) if evidence is None else evidence
                output = normalize_citations(output, allowed)
                if template:
                    output = normalize_template_notes(output)
                    validate_template_notes(output, allowed, template, language,
                        {c.get('effective_speaker_id', c.get('speaker_id')) for c in captions if c.get('effective_speaker_id', c.get('speaker_id')) is not None})
                elif style == 'topics':
                    output = normalize_topic_headings(output, language)
                    validate_topic_notes(output, allowed, language)
                else:
                    validate_notes(output, allowed)
                return output
            except LibraryError as error:
                last_error = error
                retry_hint = str(error)
                if attempt + 1 < len(retry_schedule):
                    print(json.dumps({
                        'event': 'notes.validation_retry',
                        'stage': stage,
                        'style': style,
                        'attempt': attempt + 1,
                        'error': retry_hint,
                    }, ensure_ascii=False), file=sys.stderr, flush=True)
                    continue
                raise
        raise last_error

    pieces = [await summarize(chunk, 'final' if len(chunks) == 1 else 'chunk', evidence) for chunk, evidence in chunks]
    for _ in range(12):
        if len(pieces) == 1:
            notes = pieces[0]
            break
        groups = reduce_groups(pieces)
        if len(groups) >= len(pieces):
            raise LibraryError('정리본을 충분히 압축하지 못했습니다. 이전 정리본은 유지됩니다.')
        pieces = [await summarize(group, 'final' if len(groups) == 1 else 'reduce') for group in groups]
    else:
        raise LibraryError('회의록 통합 한도를 초과했습니다. 이전 정리본은 유지됩니다.')
    if detail['notices']:
        status = ('\n\n## Transcript status\n' if language == 'en' else '\n\n## 전사 누락·상태 안내\n') + '\n'.join('- ' + notice for notice in detail['notices'])
        if style == 'topics':
            final_heading = '## Next Steps' if language == 'en' else '## 다음 할 일'
            offset = notes.rfind(final_heading)
            notes = notes[:offset].rstrip() + status + '\n\n' + notes[offset:]
        else:
            notes += status
    try:
        args = (meeting_id, notes, {'N000001': raw_notes} if raw_notes.strip() else {}, detail.get('notes_revision'))
        if template:
            return await storage_call(library, 'save_generated_notes', *args, {'style':style,'language':language,'template':template,**({'personal_context':profile} if profile else {})})
        return await storage_call(library, 'save_generated_notes', *args, {'style':style,'language':language,**({'personal_context':profile} if profile else {})})
    except asyncio.CancelledError:
        # The serialized save has drained before cancellation reaches here. Undo
        # a commit made during that wait before the server releases its busy gate.
        restore = asyncio.create_task(storage_call(library, 'rollback_notes', meeting_id, detail['notes'], detail.get('note_sources', {}), detail.get('notes_revision', 0), detail.get('notes_format', {})))
        while not restore.done():
            try:
                await asyncio.shield(restore)
            except asyncio.CancelledError:
                continue
        restore.result()
        raise
