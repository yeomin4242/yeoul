"""Opt-in, bounded PCM archive. SQLite owns audio so deletion/backup stay atomic."""
import base64
import hashlib
import json
import sqlite3
import struct
import time
from .archive import LibraryError

RATE = 16000
MAX_BYTES = 1024**3
MAX_SAMPLES = RATE * 8 * 3600
BLOCK = 256 * 1024

def initialize_recordings(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS audio_tracks (
            id TEXT PRIMARY KEY, meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            source TEXT NOT NULL CHECK(source IN ('mic','system')), created_at REAL NOT NULL,
            first_sample INTEGER NOT NULL, end_sample INTEGER NOT NULL,
            stored_bytes INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
            UNIQUE(session_id,source));
        CREATE TABLE IF NOT EXISTS audio_chunks (
            track_id TEXT NOT NULL REFERENCES audio_tracks(id) ON DELETE CASCADE,
            start_sample INTEGER NOT NULL, pcm BLOB NOT NULL,
            PRIMARY KEY(track_id,start_sample));
        CREATE INDEX IF NOT EXISTS audio_tracks_meeting ON audio_tracks(meeting_id);
    ''')

def wav_header(samples):
    size = samples * 2
    return struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', 36+size, b'WAVE', b'fmt ', 16, 1, 1, RATE, RATE*2, 2, 16, b'data', size)

class RecordingManagement:
    def recording_append(self, meeting_id, session_id, source, start, pcm):
        if source not in ('mic','system') or type(start) is not int or start<0 or not isinstance(pcm,bytes) or not pcm or len(pcm)%2 or len(pcm)>64000:
            raise LibraryError('음성 저장 형식이 올바르지 않습니다.')
        if start+len(pcm)//2>MAX_SAMPLES:raise LibraryError('음성 저장은 연결당 8시간까지 지원합니다.')
        session=self.db.execute('SELECT 1 FROM sessions JOIN meetings ON meetings.id=sessions.meeting_id WHERE sessions.id=? AND meetings.id=? AND meetings.status=?',(session_id,meeting_id,'recording')).fetchone()
        if not session:raise LibraryError('진행 중인 회의에만 음성을 저장할 수 있습니다.')
        identity=session_id+':'+source
        with self.db:
            track=self.db.execute('SELECT * FROM audio_tracks WHERE id=?',(identity,)).fetchone()
            if track and (track['status']!='recording' or start<track['end_sample']):raise LibraryError('이미 저장한 음성 구간은 덮어쓸 수 없습니다.')
            total=self.db.execute('SELECT COALESCE(SUM(stored_bytes),0) FROM audio_tracks WHERE meeting_id=?',(meeting_id,)).fetchone()[0]
            if total+len(pcm)>MAX_BYTES:raise LibraryError('회의 음성이 1GiB에 도달해 음성 저장을 중단했습니다.')
            if not track:
                self.db.execute('INSERT INTO audio_tracks VALUES(?,?,?,?,?,?,?,?,?)',(identity,meeting_id,session_id,source,time.time(),start,start,0,'recording'))
            self.db.execute('INSERT INTO audio_chunks VALUES(?,?,?)',(identity,start,pcm))
            self.db.execute('UPDATE audio_tracks SET end_sample=?,stored_bytes=stored_bytes+? WHERE id=?',(start+len(pcm)//2,len(pcm),identity))

    def recording_finish(self, session_id, completed):
        with self.db:
            self.db.execute("UPDATE audio_tracks SET status=? WHERE session_id=? AND status='recording'",('completed' if completed else 'interrupted',session_id))

    def recordings(self, meeting_id):
        return [{**dict(r),'duration_s':(r['end_sample']-r['first_sample'])/RATE,
                 'missing_s':max(0,(r['end_sample']-r['first_sample']-r['stored_bytes']//2)/RATE)}
                for r in self.db.execute('SELECT a.*,s.ordinal FROM audio_tracks a JOIN sessions s ON s.id=a.session_id WHERE a.meeting_id=? ORDER BY s.ordinal,a.source',(meeting_id,))]

    def recording_track(self, meeting_id, identity):
        row=self.db.execute('SELECT a.*,m.status AS meeting_status,m.trashed_at FROM audio_tracks a JOIN meetings m ON m.id=a.meeting_id WHERE a.id=? AND a.meeting_id=?',(identity,meeting_id)).fetchone()
        if not row:raise LibraryError('저장된 음성을 찾을 수 없습니다.', 'not_found')
        if row['meeting_status']=='recording' or row['trashed_at'] is not None:raise LibraryError('회의 종료 후 휴지통에서 복원한 기록의 음성을 열어 주세요.')
        return dict(row)

    def recording_pcm(self, meeting_id, identity, offset, samples):
        row=self.recording_track(meeting_id,identity)
        if type(offset) is not int or type(samples) is not int or offset<0 or not 1<=samples<=RATE*30:raise LibraryError('음성 재생 구간이 올바르지 않습니다.')
        length=row['end_sample']-row['first_sample']
        if offset>=length:raise LibraryError('음성 범위를 벗어났습니다.')
        end=min(offset+samples,length);start=row['first_sample']+offset;stop=row['first_sample']+end
        result=bytearray((end-offset)*2)
        # Query only overlapping bounded blocks; gaps are explicit in track metadata.
        for chunk in self.db.execute('SELECT start_sample,pcm FROM audio_chunks WHERE track_id=? AND start_sample>=? AND start_sample<? ORDER BY start_sample',(identity,max(0,start-32000),stop)):
            a=max(start,chunk['start_sample']);b=min(stop,chunk['start_sample']+len(chunk['pcm'])//2)
            if b>a:result[(a-start)*2:(b-start)*2]=chunk['pcm'][(a-chunk['start_sample'])*2:(b-chunk['start_sample'])*2]
        return bytes(result)

    def recording_clip(self, meeting_id, identity, offset):
        pcm=self.recording_pcm(meeting_id,identity,offset,RATE*30)
        return {'wav_base64':base64.b64encode(wav_header(len(pcm)//2)+pcm).decode(),'offset':offset,'samples':len(pcm)//2}

    def delete_recordings(self, meeting_id):
        self.get(meeting_id)
        if self.db.execute('SELECT status FROM meetings WHERE id=?',(meeting_id,)).fetchone()[0]=='recording':raise LibraryError('회의 종료 후 음성을 삭제해 주세요.')
        with self.db:self.db.execute('DELETE FROM audio_tracks WHERE meeting_id=?',(meeting_id,))
        return self.get(meeting_id)

class RecordingWriter:
    """One second per source in RAM; storage queue limits never block inference."""
    def __init__(self, library, meeting, session, emit):
        self.library,self.meeting,self.session,self.emit=library,meeting,session,emit
        self.buffers={};self.failed=False
    def error(self):
        if not self.failed:
            self.failed=True;self.buffers.clear()
            self.emit('recording.error',error='음성 저장이 중단됐습니다. 자막은 계속 표시되며 저장된 음성은 보존됩니다.')
    def flush(self, source=None):
        from .meetings import SerializedMeetingLibrary
        for name in list(self.buffers) if source is None else [source]:
            entry=self.buffers.pop(name,None)
            if not entry or self.failed:continue
            start,pcm=entry
            try:
                args=(self.meeting,self.session,name,start,bytes(pcm))
                if isinstance(self.library,SerializedMeetingLibrary):self.library.offer_recording(args,self.error)
                else:self.library.recording_append(*args)
            except (LibraryError,OSError,sqlite3.Error):self.error()
    def write(self, accepted):
        if not accepted or self.failed:return
        source,pcm,start=accepted
        entry=self.buffers.get(source)
        if entry and start!=entry[0]+len(entry[1])//2:self.flush(source);entry=None
        if self.failed:return
        if not entry:entry=(start,bytearray());self.buffers[source]=entry
        entry[1].extend(pcm)
        if len(entry[1])>=32000:self.flush(source)

async def export_recording(library, connection, meeting, identity):
    from .meetings import storage_call
    track=await storage_call(library,'recording_track',meeting,identity)
    samples=track['end_sample']-track['first_sample'];size=44+samples*2
    await connection.send(json.dumps({'type':'audio.export','bytes':size}))
    digest=hashlib.sha256();header=wav_header(samples);digest.update(header)
    await connection.send(header)
    for offset in range(0,samples,BLOCK//2):
        data=await storage_call(library,'recording_pcm',meeting,identity,offset,min(BLOCK//2,samples-offset))
        digest.update(data)
        import asyncio
        await asyncio.wait_for(connection.send(data),20)
    return {'bytes':size,'sha256':digest.hexdigest()}


def validate_recordings(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='audio_tracks'").fetchone():return
    if db.execute("SELECT 1 FROM audio_chunks WHERE length(pcm)=0 OR length(pcm)>64000 OR length(pcm)%2!=0 OR start_sample<0 LIMIT 1").fetchone():raise LibraryError('백업 음성 형식이 올바르지 않습니다.')
    for row in db.execute('SELECT a.id,a.meeting_id,a.session_id,a.source,a.first_sample,a.end_sample,a.stored_bytes,a.status,s.meeting_id FROM audio_tracks a JOIN sessions s ON s.id=a.session_id'):
        identity,meeting,session,source,first,end,size,status,owner=row
        if source not in ('mic','system') or identity!=session+':'+source or meeting!=owner or not 0<=first<end<=MAX_SAMPLES or not 0<size<=MAX_BYTES or status not in ('completed','interrupted'):raise LibraryError('백업 음성의 연결과 범위를 확인해 주세요.')
        previous=first;total=0
        for start,length in db.execute('SELECT start_sample,length(pcm) FROM audio_chunks WHERE track_id=? ORDER BY start_sample',(identity,)):
            if start<previous or start+length//2>end:raise LibraryError('백업 음성 구간이 겹칩니다.')
            previous=start+length//2;total+=length
        if total!=size or previous!=end:raise LibraryError('백업 음성 크기가 다릅니다.')
    if db.execute('SELECT meeting_id FROM audio_tracks GROUP BY meeting_id HAVING SUM(stored_bytes)>? LIMIT 1',(MAX_BYTES,)).fetchone():raise LibraryError('백업 음성 용량 한도를 확인해 주세요.')
