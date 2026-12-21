"""Versioned SQLite schema migrations with automatic pre-migration backup."""
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

SCHEMA_VERSION = 3

MANAGED_TABLE_PREFIXES = ('schema_migrations', 'meetings_fts', 'captions_fts')
MANAGED_INDEX_NAMES = frozenset({'captions_meeting_session', 'meetings_status_started'})
MANAGED_TRIGGER_NAMES = frozenset({
    'meetings_fts_ai', 'meetings_fts_au', 'meetings_fts_ad',
    'captions_fts_ai', 'captions_fts_au', 'captions_fts_ad',
})


def is_managed_schema_object(obj_type: str, name: str, tbl_name: str) -> bool:
    if tbl_name.startswith(MANAGED_TABLE_PREFIXES) or name.startswith(MANAGED_TABLE_PREFIXES):
        return True
    if obj_type == 'index' and name in MANAGED_INDEX_NAMES:
        return True
    if obj_type == 'trigger' and name in MANAGED_TRIGGER_NAMES:
        return True
    return False


def backup_before_migration(db_path: Path) -> Path | None:
    """Atomically snapshot an existing database before applying schema migrations."""
    db_path = Path(db_path)
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    backup_path = db_path.with_name(f'{db_path.name}.v1.bak')
    if backup_path.exists():
        return None
    try:
        ro = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            version = ro.execute('PRAGMA user_version').fetchone()[0]
            has_meetings = ro.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meetings'"
            ).fetchone() is not None
        finally:
            ro.close()
    except sqlite3.Error:
        return None
    if not has_meetings or version >= SCHEMA_VERSION:
        return None

    fd, tmp = tempfile.mkstemp(prefix='.v1-bak-', dir=db_path.parent)
    os.close(fd)
    try:
        os.chmod(tmp, 0o600)
        shutil.copyfile(db_path, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, backup_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return backup_path


def _apply_initial_fts_and_indexes(db: sqlite3.Connection):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at REAL NOT NULL,
            description TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS captions_meeting_session
            ON captions(meeting_id, session_id, start_sample);
        CREATE INDEX IF NOT EXISTS meetings_status_started
            ON meetings(trashed_at, started_at DESC, id);

        CREATE VIRTUAL TABLE IF NOT EXISTS meetings_fts USING fts5(
            meeting_id UNINDEXED,
            title,
            notes,
            tokenize='unicode61'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS captions_fts USING fts5(
            caption_row_id UNINDEXED,
            meeting_id UNINDEXED,
            text,
            translation,
            tokenize='unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS meetings_fts_ai AFTER INSERT ON meetings BEGIN
            INSERT INTO meetings_fts(meeting_id, title, notes)
            VALUES (NEW.id, COALESCE(NEW.title, ''), COALESCE(NEW.notes, ''));
        END;
        CREATE TRIGGER IF NOT EXISTS meetings_fts_au AFTER UPDATE OF title, notes ON meetings BEGIN
            DELETE FROM meetings_fts WHERE meeting_id = OLD.id;
            INSERT INTO meetings_fts(meeting_id, title, notes)
            VALUES (NEW.id, COALESCE(NEW.title, ''), COALESCE(NEW.notes, ''));
        END;
        CREATE TRIGGER IF NOT EXISTS meetings_fts_ad AFTER DELETE ON meetings BEGIN
            DELETE FROM meetings_fts WHERE meeting_id = OLD.id;
        END;

        CREATE TRIGGER IF NOT EXISTS captions_fts_ai AFTER INSERT ON captions BEGIN
            INSERT INTO captions_fts(caption_row_id, meeting_id, text, translation)
            VALUES (NEW.row_id, NEW.meeting_id, COALESCE(NEW.text, ''), COALESCE(NEW.translation, ''));
        END;
        CREATE TRIGGER IF NOT EXISTS captions_fts_au AFTER UPDATE OF text, translation ON captions BEGIN
            DELETE FROM captions_fts WHERE caption_row_id = OLD.row_id;
            INSERT INTO captions_fts(caption_row_id, meeting_id, text, translation)
            VALUES (NEW.row_id, NEW.meeting_id, COALESCE(NEW.text, ''), COALESCE(NEW.translation, ''));
        END;
        CREATE TRIGGER IF NOT EXISTS captions_fts_ad AFTER DELETE ON captions BEGIN
            DELETE FROM captions_fts WHERE caption_row_id = OLD.row_id;
        END;
    ''')

    with db:
        db.execute('DELETE FROM meetings_fts')
        db.execute(
            "INSERT INTO meetings_fts(meeting_id, title, notes) "
            "SELECT id, COALESCE(title, ''), COALESCE(notes, '') FROM meetings"
        )
        db.execute('DELETE FROM captions_fts')
        db.execute(
            "INSERT INTO captions_fts(caption_row_id, meeting_id, text, translation) "
            "SELECT row_id, meeting_id, COALESCE(text, ''), COALESCE(translation, '') FROM captions"
        )
        db.execute(
            'INSERT OR REPLACE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)',
            (SCHEMA_VERSION, time.time(), 'WAL mode, composite indexes, and FTS5 search indexes'),
        )
    db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')


def _rebuild_fts_trigram(db: sqlite3.Connection):
    db.executescript('''
        DROP TRIGGER IF EXISTS meetings_fts_ai;
        DROP TRIGGER IF EXISTS meetings_fts_au;
        DROP TRIGGER IF EXISTS meetings_fts_ad;
        DROP TRIGGER IF EXISTS captions_fts_ai;
        DROP TRIGGER IF EXISTS captions_fts_au;
        DROP TRIGGER IF EXISTS captions_fts_ad;
        DROP TABLE IF EXISTS meetings_fts;
        DROP TABLE IF EXISTS captions_fts;

        CREATE VIRTUAL TABLE meetings_fts USING fts5(
            meeting_id UNINDEXED,
            title,
            notes,
            tokenize='trigram case_sensitive 0'
        );
        CREATE VIRTUAL TABLE captions_fts USING fts5(
            caption_row_id UNINDEXED,
            meeting_id UNINDEXED,
            text,
            translation,
            tokenize='trigram case_sensitive 0'
        );

        CREATE TRIGGER meetings_fts_ai AFTER INSERT ON meetings BEGIN
            INSERT INTO meetings_fts(meeting_id, title, notes)
            VALUES (NEW.id, COALESCE(NEW.title, ''), COALESCE(NEW.notes, ''));
        END;
        CREATE TRIGGER meetings_fts_au AFTER UPDATE OF title, notes ON meetings BEGIN
            DELETE FROM meetings_fts WHERE meeting_id = OLD.id;
            INSERT INTO meetings_fts(meeting_id, title, notes)
            VALUES (NEW.id, COALESCE(NEW.title, ''), COALESCE(NEW.notes, ''));
        END;
        CREATE TRIGGER meetings_fts_ad AFTER DELETE ON meetings BEGIN
            DELETE FROM meetings_fts WHERE meeting_id = OLD.id;
        END;

        CREATE TRIGGER captions_fts_ai AFTER INSERT ON captions BEGIN
            INSERT INTO captions_fts(caption_row_id, meeting_id, text, translation)
            VALUES (NEW.row_id, NEW.meeting_id, COALESCE(NEW.text, ''), COALESCE(NEW.translation, ''));
        END;
        CREATE TRIGGER captions_fts_au AFTER UPDATE OF text, translation ON captions BEGIN
            DELETE FROM captions_fts WHERE caption_row_id = OLD.row_id;
            INSERT INTO captions_fts(caption_row_id, meeting_id, text, translation)
            VALUES (NEW.row_id, NEW.meeting_id, COALESCE(NEW.text, ''), COALESCE(NEW.translation, ''));
        END;
        CREATE TRIGGER captions_fts_ad AFTER DELETE ON captions BEGIN
            DELETE FROM captions_fts WHERE caption_row_id = OLD.row_id;
        END;
    ''')
    with db:
        db.execute(
            "INSERT INTO meetings_fts(meeting_id, title, notes) "
            "SELECT id, COALESCE(title, ''), COALESCE(notes, '') FROM meetings"
        )
        db.execute(
            "INSERT INTO captions_fts(caption_row_id, meeting_id, text, translation) "
            "SELECT row_id, meeting_id, COALESCE(text, ''), COALESCE(translation, '') FROM captions"
        )
        db.execute(
            'INSERT OR REPLACE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)',
            (3, time.time(), 'v3 FTS5 trigram case-insensitive substring search indexes'),
        )
    db.execute('PRAGMA user_version = 3')


def migrate(db: sqlite3.Connection) -> int:
    """Apply pending schema migrations idempotently and enable tuned WAL mode."""
    db.execute('PRAGMA foreign_keys = ON')
    db.execute('PRAGMA secure_delete = ON')
    db.execute('PRAGMA journal_mode = WAL')
    db.execute('PRAGMA synchronous = NORMAL')
    db.execute('PRAGMA temp_store = MEMORY')
    db.execute('PRAGMA cache_size = -16384')
    db.execute('PRAGMA mmap_size = 67108864')
    db.execute('PRAGMA busy_timeout = 5000')
    current = db.execute('PRAGMA user_version').fetchone()[0]
    if current < 2:
        _apply_initial_fts_and_indexes(db)
    if current < 3:
        _rebuild_fts_trigram(db)
    return db.execute('PRAGMA user_version').fetchone()[0]
