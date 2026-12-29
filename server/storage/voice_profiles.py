"""Opt-in persistent speaker voiceprint profiles for automatic cross-meeting speaker naming."""
import time
import uuid

import numpy as np

from server.speakers.speakers import RATE, unit
from server.storage.archive import LibraryError

MAX_VOICE_PROFILES = 50
MAX_ENROLL_CLIPS = 6
ENROLL_CLIP_MIN_S = 0.8
ENROLL_CLIP_MAX_S = 8.0


def initialize_voice_profiles(db):
    db.execute(
        '''CREATE TABLE IF NOT EXISTS voice_profiles (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            embedding BLOB NOT NULL,
            channel_embedding BLOB,
            sample_count INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )'''
    )


def _validate_profile_name(name):
    if not isinstance(name, str):
        raise LibraryError('화자 이름을 입력해 주세요.')
    cleaned = ' '.join(name.split()).strip()
    if not cleaned or len(cleaned) > 80:
        raise LibraryError('화자 이름은 1~80자로 입력해 주세요.')
    return cleaned


def _encode_vector(vec):
    arr = unit(np.asarray(vec, dtype=np.float32))
    return arr.astype('<f4').tobytes()


def _decode_vector(blob):
    if not blob:
        return None
    arr = np.frombuffer(blob, dtype='<f4').copy()
    if arr.ndim != 1 or arr.size == 0 or not np.isfinite(arr).all():
        return None
    return unit(arr)


def match_voice_profile(analysis, profiles, *, threshold=0.66, margin=0.06):
    """Return the matched profile name for a speaker analysis dict, or None if uncertain."""
    if not profiles or not isinstance(analysis, dict) or analysis.get('status') != 'ok':
        return None
    if 'embedding' not in analysis:
        return None
    try:
        query_full = unit(analysis['embedding'])
    except ValueError:
        return None
    query_channel = None
    if analysis.get('channel_embedding') is not None:
        try:
            query_channel = unit(analysis['channel_embedding'])
        except ValueError:
            query_channel = None
    narrow = bool(analysis.get('narrowband', False))

    scores = []
    for profile in profiles:
        emb = profile.get('embedding')
        if emb is None or emb.shape != query_full.shape:
            continue
        ch_emb = profile.get('channel_embedding')
        if narrow and query_channel is not None and ch_emb is not None and ch_emb.shape == query_channel.shape:
            sim = float(query_channel @ ch_emb)
        else:
            sim = float(query_full @ emb)
        scores.append((sim, profile['name']))
    if not scores:
        return None
    scores.sort(key=lambda pair: pair[0], reverse=True)
    best_sim, best_name = scores[0]
    if best_sim < threshold:
        return None
    if len(scores) > 1 and (best_sim - scores[1][0]) < margin:
        return None
    return best_name


def match_voice_to_profiles(voice, profiles, *, threshold=0.66, margin=0.06):
    """Match a SpeakerRegistry Voice instance against stored voice profiles."""
    if not profiles or voice is None:
        return None
    samples = getattr(voice, 'samples', None) or []
    ch_samples = getattr(voice, 'channel_samples', None) or []
    if not samples and not ch_samples:
        return None
    analysis = {
        'status': 'ok',
        'embedding': unit(np.mean(samples, axis=0)) if samples else unit(np.mean(ch_samples, axis=0)),
        'narrowband': not bool(getattr(voice, 'fullband', True)),
    }
    if ch_samples:
        analysis['channel_embedding'] = unit(np.mean(ch_samples, axis=0))
    return match_voice_profile(analysis, profiles, threshold=threshold, margin=margin)


class VoiceProfileManagement:
    """SQLite storage mixin for persistent user-enrolled speaker voice profiles."""

    def list_voice_profiles(self):
        rows = self.db.execute(
            'SELECT id, name, sample_count, created_at, updated_at FROM voice_profiles ORDER BY updated_at DESC, name ASC'
        ).fetchall()
        return [
            {
                'id': row['id'],
                'name': row['name'],
                'sample_count': int(row['sample_count']),
                'created_at': float(row['created_at']),
                'updated_at': float(row['updated_at']),
            }
            for row in rows
        ]

    def voice_profile_vectors(self):
        rows = self.db.execute(
            'SELECT id, name, embedding, channel_embedding, sample_count FROM voice_profiles ORDER BY updated_at DESC'
        ).fetchall()
        profiles = []
        for row in rows:
            emb = _decode_vector(row['embedding'])
            if emb is None:
                continue
            ch_emb = _decode_vector(row['channel_embedding'])
            profiles.append({
                'id': row['id'],
                'name': row['name'],
                'embedding': emb,
                'channel_embedding': ch_emb,
                'sample_count': int(row['sample_count']),
            })
        return profiles

    def save_voice_profile(self, name, embedding, channel_embedding=None, sample_count=1, profile_id=None):
        cleaned = _validate_profile_name(name)
        new_emb = unit(np.asarray(embedding, dtype=np.float32))
        new_ch = unit(np.asarray(channel_embedding, dtype=np.float32)) if channel_embedding is not None else None
        count = max(1, int(sample_count))
        now = time.time()

        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            existing = None
            if isinstance(profile_id, str) and profile_id:
                existing = self.db.execute('SELECT * FROM voice_profiles WHERE id=?', (profile_id,)).fetchone()
            if existing is None:
                rows = self.db.execute('SELECT * FROM voice_profiles').fetchall()
                existing = next((r for r in rows if r['name'].casefold() == cleaned.casefold()), None)
            if existing is not None:
                old_emb = _decode_vector(existing['embedding'])
                old_ch = _decode_vector(existing['channel_embedding'])
                old_count = max(1, int(existing['sample_count']))
                if old_emb is not None and old_emb.shape == new_emb.shape:
                    blended = unit(old_emb * min(old_count, 12) + new_emb * min(count, 6))
                else:
                    blended = new_emb
                if new_ch is not None and old_ch is not None and old_ch.shape == new_ch.shape:
                    blended_ch = unit(old_ch * min(old_count, 12) + new_ch * min(count, 6))
                else:
                    blended_ch = new_ch if new_ch is not None else old_ch
                total_count = min(999, old_count + count)
                pid = existing['id']
                self.db.execute(
                    'UPDATE voice_profiles SET name=?, embedding=?, channel_embedding=?, sample_count=?, updated_at=? WHERE id=?',
                    (
                        cleaned,
                        _encode_vector(blended),
                        _encode_vector(blended_ch) if blended_ch is not None else None,
                        total_count,
                        now,
                        pid,
                    ),
                )
            else:
                current_total = self.db.execute('SELECT COUNT(*) FROM voice_profiles').fetchone()[0]
                if current_total >= MAX_VOICE_PROFILES:
                    raise LibraryError(f'기억된 목소리는 최대 {MAX_VOICE_PROFILES}명까지 저장할 수 있습니다.')
                pid = 'vp-' + uuid.uuid4().hex[:12]
                self.db.execute(
                    '''INSERT INTO voice_profiles(id, name, embedding, channel_embedding, sample_count, created_at, updated_at)
                       VALUES(?,?,?,?,?,?,?)''',
                    (
                        pid,
                        cleaned,
                        _encode_vector(new_emb),
                        _encode_vector(new_ch) if new_ch is not None else None,
                        count,
                        now,
                        now,
                    ),
                )
            row = self.db.execute(
                'SELECT id, name, sample_count, created_at, updated_at FROM voice_profiles WHERE id=?',
                (pid,),
            ).fetchone()
        return {
            'id': row['id'],
            'name': row['name'],
            'sample_count': int(row['sample_count']),
            'created_at': float(row['created_at']),
            'updated_at': float(row['updated_at']),
        }

    def rename_voice_profile(self, profile_id, name):
        if not isinstance(profile_id, str) or not profile_id:
            raise LibraryError('목소리 프로필 식별자가 필요합니다.')
        cleaned = _validate_profile_name(name)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT id FROM voice_profiles WHERE id=?', (profile_id,)).fetchone()
            if row is None:
                raise LibraryError('기억된 목소리 프로필을 찾을 수 없습니다.', 'not_found')
            others = self.db.execute('SELECT id, name FROM voice_profiles WHERE id!=?', (profile_id,)).fetchall()
            if any(r['name'].casefold() == cleaned.casefold() for r in others):
                raise LibraryError('같은 이름의 목소리 프로필이 이미 있습니다.')
            self.db.execute('UPDATE voice_profiles SET name=?, updated_at=? WHERE id=?', (cleaned, time.time(), profile_id))
        return self.list_voice_profiles()

    def delete_voice_profile(self, profile_id):
        if not isinstance(profile_id, str) or not profile_id:
            raise LibraryError('목소리 프로필 식별자가 필요합니다.')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            cursor = self.db.execute('DELETE FROM voice_profiles WHERE id=?', (profile_id,))
            if cursor.rowcount == 0:
                raise LibraryError('기억된 목소리 프로필을 찾을 수 없습니다.', 'not_found')
        return self.list_voice_profiles()


async def enroll_speaker_profile(library, backend, meeting_id, speaker_id, name):
    """Extract voice embeddings for one speaker from saved meeting recordings and save as a reusable profile."""
    from server.storage.meetings import storage_call

    cleaned = _validate_profile_name(name)
    if type(speaker_id) is not int or speaker_id < 1:
        raise LibraryError('등록할 화자 번호를 확인해 주세요.')
    if not hasattr(backend, 'embed_speaker') or getattr(backend, 'speaker_encoder', None) is None:
        raise LibraryError('화자 음성 인코더가 준비되지 않아 목소리를 등록할 수 없습니다.')

    detail = await storage_call(library, 'get', meeting_id)
    if detail.get('trashed_at') is not None:
        raise LibraryError('휴지통에서 복원한 뒤 목소리를 기억해 주세요.')
    recordings = detail.get('recordings') or []
    if not recordings:
        raise LibraryError('저장된 원본 음성이 있어야 목소리를 기억할 수 있습니다.')

    tracks_by_key = {(t['session_id'], t['source']): t for t in recordings}
    candidates = []
    for cap in detail.get('captions') or []:
        eff = cap.get('effective_speaker_id', cap.get('speaker_id'))
        if eff != speaker_id:
            continue
        track = tracks_by_key.get((cap.get('session_id'), cap.get('source')))
        if track is None:
            continue
        seg_start = max(0, int(cap['start_sample']) - int(track['first_sample']))
        track_len = int(track['end_sample']) - int(track['first_sample'])
        seg_samples = min(int(ENROLL_CLIP_MAX_S * RATE), max(0, int(cap['end_sample']) - int(cap['start_sample'])))
        if seg_start >= track_len or seg_samples < int(ENROLL_CLIP_MIN_S * RATE):
            continue
        seg_samples = min(seg_samples, track_len - seg_start)
        if seg_samples < int(ENROLL_CLIP_MIN_S * RATE):
            continue
        candidates.append((seg_samples, track['id'], seg_start))

    if not candidates:
        raise LibraryError('이 화자의 충분한 음성 구간(0.8초 이상)이 없어 목소리를 등록할 수 없습니다.')

    # Prefer the longest, cleanest utterances first.
    candidates.sort(key=lambda item: item[0], reverse=True)
    embeddings = []
    channel_embeddings = []
    for seg_samples, track_id, seg_start in candidates[: MAX_ENROLL_CLIPS * 2]:
        if len(embeddings) >= MAX_ENROLL_CLIPS:
            break
        pcm = await storage_call(library, 'recording_pcm', meeting_id, track_id, seg_start, seg_samples)
        if not pcm:
            continue
        analysis = await backend.embed_speaker(pcm, check_turns=False)
        if isinstance(analysis, dict) and analysis.get('status') == 'ok' and 'embedding' in analysis:
            embeddings.append(unit(analysis['embedding']))
            if 'channel_embedding' in analysis:
                channel_embeddings.append(unit(analysis['channel_embedding']))

    if not embeddings:
        raise LibraryError('음성 품질이 충분하지 않아 목소리를 추출하지 못했습니다.')

    # Filter out obvious cross-talk outliers when >= 3 clips are available.
    if len(embeddings) >= 3:
        keep = []
        for idx, vec in enumerate(embeddings):
            sims = [float(vec @ other) for j, other in enumerate(embeddings) if j != idx]
            if max(sims) >= 0.45:
                keep.append(idx)
        if keep:
            embeddings = [embeddings[i] for i in keep]
            if len(channel_embeddings) >= max(keep) + 1:
                channel_embeddings = [channel_embeddings[i] for i in keep]

    mean_emb = unit(np.mean(embeddings, axis=0))
    mean_ch = unit(np.mean(channel_embeddings, axis=0)) if channel_embeddings else None
    profile = await storage_call(library, 'save_voice_profile', cleaned, mean_emb, mean_ch, len(embeddings))
    profiles = await storage_call(library, 'list_voice_profiles')

    annotations = detail.get('annotations') or {}
    if annotations.get('aliases', {}).get(str(speaker_id)) != cleaned:
        try:
            annotations = await storage_call(
                library,
                'update_annotations',
                meeting_id,
                annotations.get('revision', 0),
                {'type': 'rename_speaker', 'speaker_id': speaker_id, 'name': cleaned},
            )
        except LibraryError:
            pass

    return {'profile': profile, 'profiles': profiles, 'annotations': annotations}
