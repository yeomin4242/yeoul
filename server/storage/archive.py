"""Meeting organization, exact search hits, trash and bounded notes versions."""
import json
import math
import time


class LibraryError(ValueError):
    """A safe Korean message suitable for the client."""
    def __init__(self, message, code='invalid_argument'):
        super().__init__(message)
        self.code = code


def initialize_archive(db):
    columns = {row['name'] for row in db.execute('PRAGMA table_info(meetings)')}
    fields = [('folder', "TEXT NOT NULL DEFAULT ''"), ('tags', "TEXT NOT NULL DEFAULT '[]'"),
              ('favorite', 'INTEGER NOT NULL DEFAULT 0'), ('metadata_revision', 'INTEGER NOT NULL DEFAULT 0'),
              ('notes_revision', 'INTEGER NOT NULL DEFAULT 0'), ('trashed_at', 'REAL'),
              ('notes_format', "TEXT NOT NULL DEFAULT '{}'" )]
    for name, declaration in fields:
        if name not in columns:
            db.execute(f'ALTER TABLE meetings ADD COLUMN {name} {declaration}')
    db.executescript('''CREATE TABLE IF NOT EXISTS notes_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, created_at REAL NOT NULL, reason TEXT NOT NULL,
        notes TEXT, sources TEXT NOT NULL, UNIQUE(meeting_id,revision));
        CREATE INDEX IF NOT EXISTS notes_versions_meeting ON notes_versions(meeting_id,revision);''')
    if 'format' not in {row['name'] for row in db.execute('PRAGMA table_info(notes_versions)')}:
        db.execute("ALTER TABLE notes_versions ADD COLUMN format TEXT NOT NULL DEFAULT '{}'")


def short_text(value, limit, empty=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise LibraryError(f'텍스트는 줄바꿈 없이 {limit}자 이내로 입력해 주세요.')
    value = value.strip()
    if not empty and not value:
        raise LibraryError('내용을 입력해 주세요.')
    return value


def excerpt(text, needle):
    position = max(0, text.casefold().find(needle))
    start = max(0, position - 55)
    return ('…' if start else '') + text[start:start + 180] + ('…' if len(text) > start + 180 else '')


class ArchiveManagement:
    """Methods for MeetingLibrary, whose SQLite owner also provides get/_summary."""
    def update_metadata(self, meeting_id, expected_revision, patch):
        detail = self.get(meeting_id)
        if detail['trashed_at'] is not None: raise LibraryError('휴지통에서 복원한 뒤 회의 정보를 바꿔 주세요.')
        if type(expected_revision) is not int or expected_revision != detail['metadata_revision']:
            raise LibraryError('회의 정보가 먼저 변경되었습니다. 최신 내용을 불러온 뒤 다시 시도해 주세요.', 'conflict')
        if not isinstance(patch, dict) or not patch or set(patch) - {'title','folder','tags','favorite'}:
            raise LibraryError('변경할 회의 정보를 확인해 주세요.')
        values = {key: detail[key] for key in ('title','folder','tags','favorite')}
        if 'title' in patch: values['title'] = short_text(patch['title'], 200)
        if 'folder' in patch: values['folder'] = short_text(patch['folder'], 80, True)
        if 'favorite' in patch:
            if type(patch['favorite']) is not bool: raise LibraryError('즐겨찾기 상태가 올바르지 않습니다.')
            values['favorite'] = patch['favorite']
        if 'tags' in patch:
            if not isinstance(patch['tags'], list) or len(patch['tags']) > 20:
                raise LibraryError('태그는 최대 20개까지 추가할 수 있습니다.')
            tags = [short_text(tag, 40) for tag in patch['tags']]
            seen = set(); values['tags'] = []
            for tag in tags:
                if tag.casefold() not in seen:
                    values['tags'].append(tag); seen.add(tag.casefold())
        with self.db:
            self.db.execute('UPDATE meetings SET title=?,folder=?,tags=?,favorite=?,metadata_revision=metadata_revision+1 WHERE id=?',
                (values['title'], values['folder'], json.dumps(values['tags'], ensure_ascii=False), int(values['favorite']), meeting_id))
        return self.get(meeting_id)

    def catalog(self):
        rows = self.db.execute('SELECT folder,tags FROM meetings WHERE trashed_at IS NULL').fetchall()
        return {'folders': sorted({r['folder'] for r in rows if r['folder']}, key=str.casefold),
                'tags': sorted({tag for r in rows for tag in json.loads(r['tags'])}, key=str.casefold),
                'trash_count': self.db.execute('SELECT COUNT(*) FROM meetings WHERE trashed_at IS NOT NULL').fetchone()[0]}

    def _search_hit(self, row, needle):
        for kind, text in [('title', row['title']), ('tags', row['folder'] + ' ' + ' '.join(json.loads(row['tags']))), ('notes', row['notes'] or '')]:
            if needle in text.casefold(): return {'kind':kind,'snippet':excerpt(text,needle)}
        caption = self.db.execute(
            '''SELECT c.row_id,c.text,c.translation FROM captions c JOIN sessions s ON c.session_id=s.id
               WHERE c.meeting_id=? AND (instr(casefold(c.text),?)>0 OR instr(casefold(c.translation),?)>0)
               ORDER BY s.ordinal,c.start_sample,c.row_id LIMIT 1''',
            (row['id'], needle, needle),
        ).fetchone()
        if caption is not None:
            for kind, text in [('transcript', caption['text']), ('translation', caption['translation'])]:
                if needle in text.casefold():
                    return {'kind': kind, 'snippet': excerpt(text, needle), 'reference': f"C{caption['row_id']:06d}"}
        annotation = self.annotations(row['id'])
        for kind, text in [('memo',annotation['raw_notes']),('speakers',' '.join(annotation['aliases'].values()))]:
            if needle in text.casefold(): return {'kind':kind,'snippet':excerpt(text,needle)}
        shot = self.db.execute(
            'SELECT row_id,ocr_text FROM snapshots WHERE meeting_id=? AND instr(casefold(ocr_text),?)>0 ORDER BY row_id LIMIT 1',
            (row['id'], needle),
        ).fetchone()
        if shot is not None:
            return {'kind': 'screen', 'snippet': excerpt(shot['ocr_text'], needle), 'reference': f"S{shot['row_id']:06d}"}
        return None

    def list(self, query='', filters=None):
        if not isinstance(query,str) or len(query)>1000: raise LibraryError('검색어는 1,000자 이내로 입력해 주세요.')
        filters = {} if filters is None else filters
        if not isinstance(filters,dict) or set(filters)-{'folder','tag','favorite','status','date_from','date_to','sort','trash'}:
            raise LibraryError('검색 필터가 올바르지 않습니다.')
        for field in ('favorite','trash'):
            if field in filters and type(filters[field]) is not bool: raise LibraryError('필터 상태가 올바르지 않습니다.')
        for field in ('folder','tag'):
            if field in filters: short_text(filters[field],80,True)
        if filters.get('status','') not in ('','recording','completed','interrupted'): raise LibraryError('회의 상태 필터가 올바르지 않습니다.')
        if filters.get('sort','recent') not in ('recent','oldest','title'): raise LibraryError('정렬을 확인해 주세요.')
        for field in ('date_from','date_to'):
            if field in filters and (type(filters[field]) not in (int,float) or not math.isfinite(filters[field])): raise LibraryError('날짜 범위가 올바르지 않습니다.')
        if filters.get('date_from',-math.inf)>filters.get('date_to',math.inf): raise LibraryError('시작일이 종료일보다 늦습니다.')
        rows = self.db.execute('SELECT * FROM meetings ORDER BY started_at DESC,id').fetchall()
        matched=[]
        needle=query.strip().casefold()
        for row in rows:
            if bool(row['trashed_at'] is not None)!=filters.get('trash',False):continue
            if 'folder' in filters and row['folder']!=filters['folder']:continue
            if filters.get('tag') and filters['tag'].casefold() not in {t.casefold() for t in json.loads(row['tags'])}:continue
            if filters.get('favorite') and not row['favorite']:continue
            if filters.get('status') and row['status']!=filters['status']:continue
            if not filters.get('date_from',-math.inf)<=row['started_at']<=filters.get('date_to',math.inf):continue
            hit=self._search_hit(row,needle) if needle else None
            if needle and hit is None:continue
            matched.append((row,hit))
        result=self._summaries([row for row,_ in matched])
        for item,(_,hit) in zip(result,matched):
            # Listing needs only note availability/preview; opening uses get().
            if item['notes'] is not None:item['notes']=item['notes'][:180]
            if hit:item['match']=hit
        if filters.get('sort')=='oldest':result.sort(key=lambda r:(r['started_at'],r['id']))
        if filters.get('sort')=='title':result.sort(key=lambda r:(r['title'].casefold(),-r['started_at'],r['id']))
        return result

    def set_trash(self, meeting_id, trashed):
        detail=self.get(meeting_id)
        if type(trashed) is not bool or detail['status']=='recording':raise LibraryError('회의 종료 후 휴지통으로 이동하거나 복원할 수 있습니다.')
        with self.db:
            self.db.execute('UPDATE meetings SET trashed_at=? WHERE id=?',(time.time() if trashed else None,meeting_id))
            if trashed:
                self.db.execute("UPDATE auto_notes_jobs SET state='cancelled',error='',updated_at=?,revision=revision+1 WHERE meeting_id=? AND state IN ('queued','running','failed')",(time.time(),meeting_id))
        return self.get(meeting_id)

    def _commit_notes(self, meeting_id, notes, sources, reason, expected_revision=None, notes_format=None):
        detail=self.get(meeting_id)
        if detail['status']=='recording' or detail['trashed_at'] is not None:raise LibraryError('회의 종료 후 보관함에서 정리본을 저장해 주세요.')
        if not isinstance(notes,str) or len(notes)>200000:raise LibraryError('정리본은 200,000자 이내여야 합니다.')
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision!=detail['notes_revision']):
            raise LibraryError('정리본이 먼저 변경되었습니다. 작성한 내용을 복사하고 최신 버전을 확인해 주세요.', 'conflict')
        revision=detail['notes_revision'];now=time.time()
        notes_format = detail['notes_format'] if notes_format is None else notes_format
        with self.db:
            if detail['notes'] is not None:
                self.db.execute('INSERT OR IGNORE INTO notes_versions(meeting_id,revision,created_at,reason,notes,sources,format) VALUES(?,?,?,?,?,?,?)',
                    (meeting_id,revision,now,'이전 정리본',detail['notes'],json.dumps(detail['note_sources'],ensure_ascii=False),json.dumps(detail['notes_format'],ensure_ascii=False)))
            self.db.execute('INSERT INTO notes_versions(meeting_id,revision,created_at,reason,notes,sources,format) VALUES(?,?,?,?,?,?,?)',
                (meeting_id,revision+1,now,reason,notes,json.dumps(sources,ensure_ascii=False),json.dumps(notes_format,ensure_ascii=False)))
            self.db.execute('UPDATE meetings SET notes=?,notes_revision=?,notes_format=? WHERE id=?',(notes,revision+1,json.dumps(notes_format,ensure_ascii=False),meeting_id))
            self.db.execute('INSERT INTO note_sources VALUES(?,?) ON CONFLICT(meeting_id) DO UPDATE SET data=excluded.data',(meeting_id,json.dumps(sources,ensure_ascii=False)))
            self.db.execute('DELETE FROM notes_versions WHERE meeting_id=? AND revision NOT IN (SELECT revision FROM notes_versions WHERE meeting_id=? ORDER BY revision DESC LIMIT 30)',(meeting_id,meeting_id))
        return self.get(meeting_id)

    def notes_history(self, meeting_id):
        detail=self.get(meeting_id)
        return [{key:row[key] for key in ('id','revision','created_at','reason')}|{'current':row['revision']==detail['notes_revision'],'preview':(row['notes'] or '')[:140]}
            for row in self.db.execute('SELECT * FROM notes_versions WHERE meeting_id=? ORDER BY revision DESC',(meeting_id,))]

    def notes_version(self, meeting_id, version_id):
        self.get(meeting_id)
        if type(version_id) is not int:raise LibraryError('정리본 버전을 골라 주세요.')
        row=self.db.execute('SELECT * FROM notes_versions WHERE meeting_id=? AND id=?',(meeting_id,version_id)).fetchone()
        if row is None:raise LibraryError('이 회의의 정리본 버전을 찾을 수 없습니다.', 'not_found')
        return {key:row[key] for key in ('id','revision','created_at','reason','notes')}|{'note_sources':json.loads(row['sources']),'notes_format':json.loads(row['format'])}

    def restore_version(self, meeting_id, version_id, expected_revision):
        version=self.notes_version(meeting_id,version_id)
        if type(expected_revision) is not int:raise LibraryError('현재 정리본 버전을 확인해 주세요.')
        return self._commit_notes(meeting_id,version['notes'],version['note_sources'],f"버전 {version['revision']} 복원",expected_revision,version['notes_format'])

    def rollback_notes(self, meeting_id, notes, sources, revision, notes_format=None):
        # The summary busy gate remains held until this compensation completes.
        with self.db:
            self.db.execute('UPDATE meetings SET notes=?,notes_revision=?,notes_format=? WHERE id=?',(notes,revision,json.dumps(notes_format or {},ensure_ascii=False),meeting_id))
            self.db.execute('INSERT INTO note_sources VALUES(?,?) ON CONFLICT(meeting_id) DO UPDATE SET data=excluded.data',(meeting_id,json.dumps(sources,ensure_ascii=False)))
            self.db.execute('DELETE FROM notes_versions WHERE meeting_id=? AND revision>?',(meeting_id,revision))
