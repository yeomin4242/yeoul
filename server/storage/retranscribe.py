"""Post-meeting high-precision re-transcription from archived PCM recordings."""
import asyncio
import base64
import json
import math
import re
import threading
import time
from types import SimpleNamespace

import numpy as np

from server.intelligence.transcript_refine import (
    parse_refined_and_translated_batch,
    parse_refined_batch,
    parse_translated_batch,
)
from server.storage.archive import LibraryError
from server.storage.recordings import RATE
from server.storage.review import drained_call
from server.translation.models import LANGUAGES
from server.translation.translation_fidelity import has_mixed_script_glitch

OWNED_S = 24
LEFT_S = 4
RIGHT_S = 2
SILENCE_RMS = 0.004
MIN_GROUP_S = 6.0
MIN_GROUP_WORDS = 14
SOFT_MAX_GROUP_S = 16.0
HARD_MAX_GROUP_S = 22.0
PAUSE_SPLIT_S = 1.4
LONG_PAUSE_SPLIT_S = 3.0
REFINE_BATCH_SIZE = 10
TRANSLATE_BATCH_SIZE = 8
DIARIZE_MAX_S = 8.0

_COHERE_LANGUAGES = frozenset({'ko', 'en', 'vi'})
_SENTENCE_END = re.compile(r'[.!?。？！][\"\'\)\]]*$')
_CLAUSE_BREAK = re.compile(r'[,;:，；：][\"\'\)\]]*$')
_DANGLING_EN_WORD = re.compile(
    r'^(?:i|we|you|he|she|they|it|the|a|an|and|or|but|if|as|at|by|for|from|in|into|of|on|to|with|without|about|until|till|since|because|while|when|where|that|which|who|whom|whose|this|these|those|my|your|our|their|his|her|its|very|more|most|some|any|every|each|no|not|so|then|than|just|only|also|can|could|will|would|shall|should|may|might|must|is|are|was|were|be|been|being|have|has|had|do|does|did|hundred|thousand|million|billion)[.,;:]*$',
    re.I,
)
_DANGLING_EN_END = re.compile(
    r'\b(?:the|a|an|and|or|but|if|as|at|by|for|from|in|into|of|on|to|with|without|about|until|till|since|because|while|when|where|that|which|who|whom|whose|this|these|those|my|your|our|their|his|her|its|very|more|most|some|any|every|each|no|not|hundred|thousand|million|billion)\.$',
    re.I,
)


def _pcm_rms(pcm: bytes) -> float:
    if not pcm or len(pcm) < 2:
        return 0.0
    arr = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
    if arr.size == 0:
        return 0.0
    arr = arr - float(arr.mean())
    return float(np.sqrt(np.mean(arr * arr)))


def _dedupe_boundary_words(previous_words, current_words, max_overlap=6):
    """Trim duplicated words across adjacent re-transcription windows."""
    if not previous_words or not current_words:
        return current_words
    norm = lambda w: re.sub(r'^[^\w가-힣]+|[^\w가-힣]+$', '', w.lower())
    prev_tail = [norm(w['word']) for w in previous_words[-max_overlap:]]
    curr_head = [norm(w['word']) for w in current_words[:max_overlap]]
    limit = min(len(prev_tail), len(curr_head))
    for k in range(limit, 0, -1):
        if prev_tail[-k:] == curr_head[:k] and any(prev_tail[-k:]):
            return current_words[k:]
    return current_words


def _is_dangling_token(token: str, language: str) -> bool:
    return language == 'en' and bool(_DANGLING_EN_WORD.match(token.strip()))


def _group_words_into_segments(words, language):
    """Group timestamped words into readable, clause-complete caption segments."""
    if not words:
        return []
    segments = []
    buf = []

    def flush():
        if not buf:
            return
        text = ' '.join(w['word'].strip() for w in buf if w['word'].strip()).strip()
        if text:
            segments.append({
                'text': text,
                'start_sample': buf[0]['start_sample'],
                'end_sample': max(buf[-1]['end_sample'], buf[0]['start_sample'] + 160),
                'language': language,
            })
        buf.clear()

    for w in words:
        if buf:
            gap_s = (w['start_sample'] - buf[-1]['end_sample']) / RATE
            last_token = buf[-1]['word'].strip()
            last_ended = bool(_SENTENCE_END.search(last_token)) and not (
                language == 'en' and _DANGLING_EN_END.search(last_token)
            )
            # Avoid stranding tiny 1-2 word leads ("I" / "So") across brief pauses.
            if gap_s >= LONG_PAUSE_SPLIT_S:
                flush()
            elif gap_s >= PAUSE_SPLIT_S and (
                last_ended or (len(buf) >= 3 and not _is_dangling_token(last_token, language))
            ):
                flush()
        buf.append(w)
        dur_s = (buf[-1]['end_sample'] - buf[0]['start_sample']) / RATE
        token = w['word'].strip()
        is_end = bool(_SENTENCE_END.search(token)) and not (language == 'en' and _DANGLING_EN_END.search(token))
        if is_end and (dur_s >= MIN_GROUP_S or len(buf) >= MIN_GROUP_WORDS):
            flush()
        elif dur_s >= SOFT_MAX_GROUP_S:
            # Between soft and hard duration limits, wait for a clean clause or non-dangling word boundary.
            if is_end or _CLAUSE_BREAK.search(token) or (dur_s >= HARD_MAX_GROUP_S - 2.0 and not _is_dangling_token(token, language)) or dur_s >= HARD_MAX_GROUP_S:
                flush()
    flush()
    return segments


def _inherit_speaker(prior_index, session_id, source, start_sample, end_sample):
    """Inherit dominant speaker assignment from overlapping prior captions."""
    candidates = prior_index.get((session_id, source))
    if not candidates:
        return None, 'unavailable'
    best_overlap = 0
    best_speaker = (None, 'unavailable')
    for p_start, p_end, speaker_id, speaker_status in candidates:
        overlap = min(end_sample, p_end) - max(start_sample, p_start)
        if overlap > best_overlap and speaker_id is not None:
            best_overlap = overlap
            best_speaker = (speaker_id, speaker_status or 'matched')
    return best_speaker


def _resolve_target_language(language, languages, preferred_targets, source):
    if len(languages) <= 1:
        return language
    pref = preferred_targets.get((source, language))
    if pref and pref in languages and pref != language:
        return pref
    if 'ko' in languages and language != 'ko':
        return 'ko'
    for candidate in languages:
        if candidate != language:
            return candidate
    return language


def _merge_glossary_entries(reference_context, current_glossary):
    merged = []
    seen = set()
    for source in (
        (reference_context or {}).get('entries') or (),
        (current_glossary or {}).get('entries') or (),
    ):
        for entry in source:
            if not isinstance(entry, dict) or not entry.get('enabled', True):
                continue
            term = str(entry.get('term', '')).strip()
            if not term or term.casefold() in seen:
                continue
            seen.add(term.casefold())
            merged.append(entry)
    return merged


def initialize_retranscribe(db):
    db.execute(
        '''CREATE TABLE IF NOT EXISTS retranscribe_backups (
            meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            languages TEXT NOT NULL,
            notices TEXT NOT NULL,
            captions TEXT NOT NULL
        )'''
    )


def _normalize_retranscribe_languages(raw):
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise LibraryError('재전사 언어를 1~3개 선택해 주세요.')
    cleaned = []
    for item in raw:
        if not isinstance(item, str) or item not in LANGUAGES:
            raise LibraryError('지원하지 않는 재전사 언어입니다.')
        if item not in cleaned:
            cleaned.append(item)
    if not (1 <= len(cleaned) <= 3):
        raise LibraryError('재전사 언어를 1~3개 선택해 주세요.')
    return cleaned


class RetranscribeManagement:
    """Storage methods mixed into MeetingLibrary for post-meeting re-transcription."""

    def can_undo_retranscribe(self, meeting_id):
        row = self.db.execute(
            'SELECT 1 FROM retranscribe_backups WHERE meeting_id=? LIMIT 1',
            (meeting_id,),
        ).fetchone()
        return bool(row)

    def retranscribe_scope(self, meeting_id):
        detail = self.get(meeting_id)
        if detail['status'] == 'recording':
            raise LibraryError('회의 종료 후 고정밀 재전사를 실행해 주세요.')
        if detail['trashed_at'] is not None:
            raise LibraryError('휴지통에서 복원한 뒤 고정밀 재전사를 실행해 주세요.')
        if not detail['recordings']:
            raise LibraryError('저장된 원본 음성이 없어 재전사할 수 없습니다.')
        return {'detail': detail, 'glossary': self.glossary()}

    def replace_captions(self, meeting_id, captions, languages=None):
        detail = self.get(meeting_id)
        if detail['status'] == 'recording' or detail['trashed_at'] is not None:
            raise LibraryError('회의 종료 후 보관함에서 재전사 결과를 저장할 수 있습니다.')
        if not isinstance(captions, list) or not captions:
            raise LibraryError('저장할 재전사 결과가 없습니다.')
        normalized_languages = _normalize_retranscribe_languages(languages)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            meeting_row = self.db.execute(
                'SELECT languages, notices FROM meetings WHERE id=?',
                (meeting_id,),
            ).fetchone()
            prior_rows = self.db.execute(
                '''SELECT session_id, utterance_id, source, language, target_language,
                          start_sample, end_sample, text, translation, status,
                          source_final, locked, speaker_id, speaker_status, parts
                   FROM captions WHERE meeting_id=? ORDER BY row_id''',
                (meeting_id,),
            ).fetchall()
            backup_captions = [dict(row) for row in prior_rows]
            self.db.execute(
                '''INSERT INTO retranscribe_backups(meeting_id, created_at, languages, notices, captions)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(meeting_id) DO UPDATE SET
                     created_at=excluded.created_at,
                     languages=excluded.languages,
                     notices=excluded.notices,
                     captions=excluded.captions''',
                (
                    meeting_id,
                    time.time(),
                    meeting_row['languages'] if meeting_row else json.dumps(detail['languages']),
                    meeting_row['notices'] if meeting_row else json.dumps(detail['notices'], ensure_ascii=False),
                    json.dumps(backup_captions, ensure_ascii=False),
                ),
            )
            if normalized_languages is not None:
                self.db.execute(
                    'UPDATE meetings SET languages=? WHERE id=?',
                    (json.dumps(normalized_languages), meeting_id),
                )
            self.db.execute('DELETE FROM captions WHERE meeting_id=?', (meeting_id,))
            for idx, item in enumerate(captions):
                self.db.execute(
                    '''INSERT INTO captions(
                        meeting_id, session_id, utterance_id, source, language, target_language,
                        start_sample, end_sample, text, translation, status, source_final, locked,
                        speaker_id, speaker_status, parts
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,1,1,?,?,?)''',
                    (
                        meeting_id,
                        item['session_id'],
                        f'retranscribe-{idx:06d}',
                        item['source'],
                        item['language'],
                        item['target_language'],
                        int(item['start_sample']),
                        int(item['end_sample']),
                        item['text'],
                        item.get('translation', ''),
                        item.get('status', 'ok'),
                        item.get('speaker_id'),
                        item.get('speaker_status', 'unavailable'),
                        '[]',
                    ),
                )
            self.notice(
                meeting_id,
                '저장된 원본 음성으로 고정밀 재전사를 완료했습니다. 기존 회의록은 필요 시 다시 정리해 주세요.',
            )
        return self.get(meeting_id)

    def undo_retranscribe(self, meeting_id):
        detail = self.get(meeting_id)
        if detail['status'] == 'recording' or detail['trashed_at'] is not None:
            raise LibraryError('회의 종료 후 보관함에서 이전 전사를 되돌릴 수 있습니다.')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            backup = self.db.execute(
                'SELECT languages, notices, captions FROM retranscribe_backups WHERE meeting_id=?',
                (meeting_id,),
            ).fetchone()
            if backup is None:
                raise LibraryError('되돌릴 이전 전사가 없습니다.')
            existing_sessions = {
                row['id']
                for row in self.db.execute('SELECT id FROM sessions WHERE meeting_id=?', (meeting_id,))
            }
            restored = json.loads(backup['captions'])
            self.db.execute('DELETE FROM captions WHERE meeting_id=?', (meeting_id,))
            for idx, item in enumerate(restored):
                if item.get('session_id') not in existing_sessions:
                    continue
                self.db.execute(
                    '''INSERT INTO captions(
                        meeting_id, session_id, utterance_id, source, language, target_language,
                        start_sample, end_sample, text, translation, status, source_final, locked,
                        speaker_id, speaker_status, parts
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        meeting_id,
                        item['session_id'],
                        item.get('utterance_id') or f'restored-{idx:06d}',
                        item['source'],
                        item['language'],
                        item['target_language'],
                        int(item['start_sample']),
                        int(item['end_sample']),
                        item.get('text', ''),
                        item.get('translation', ''),
                        item.get('status', 'ok'),
                        int(item.get('source_final', 1)),
                        int(item.get('locked', 1)),
                        item.get('speaker_id'),
                        item.get('speaker_status', 'unavailable'),
                        item.get('parts', '[]'),
                    ),
                )
            self.db.execute(
                'UPDATE meetings SET languages=?, notices=? WHERE id=?',
                (backup['languages'], backup['notices'], meeting_id),
            )
            self.db.execute('DELETE FROM retranscribe_backups WHERE meeting_id=?', (meeting_id,))
        return self.get(meeting_id)


async def _decode_window(backend, pcm, left_frames, right_frames, languages, cancel):
    """Decode one bounded PCM window using Cohere (with bidirectional context) or fallback recognize()."""
    workers = getattr(backend, 'workers', {}) or {}
    cohere_worker = workers.get('cohere_asr')
    cohere_langs = [lang for lang in languages if lang in _COHERE_LANGUAGES]
    if cohere_worker is not None and cohere_langs:
        payload = {
            'pcm16': base64.b64encode(pcm).decode('ascii'),
            'language': cohere_langs[0],
            'languages': cohere_langs,
            'auto_language': len(cohere_langs) > 1,
            'align_sentences': True,
            'transcript_mode': 'clean',
            'left_context_frames': left_frames,
            'right_context_frames': right_frames,
        }
        result = await drained_call(asyncio.to_thread(cohere_worker.call, payload, cancel), cancel)
        if result.get('type') == 'result':
            text = (result.get('text') or '').strip()
            if text:
                return result
        # If meeting includes omni-only languages (km/bn) and Cohere produced nothing,
        # run a fast CTC script probe first so non-speech chimes never trigger slow LLM decoding.
        omni_langs = [lang for lang in languages if lang not in _COHERE_LANGUAGES]
        omni_worker = workers.get('omni')
        if omni_worker is not None and omni_langs:
            from server.asr.language_evidence import script_language
            owned_pcm = pcm[left_frames * 2 : len(pcm) - right_frames * 2]
            probe_payload = {
                'pcm16': base64.b64encode(owned_pcm).decode('ascii'),
                'language': omni_langs[0],
                'partial': True,
                'script_probe': True,
            }
            probe_result = await drained_call(asyncio.to_thread(omni_worker.call, probe_payload, cancel), cancel)
            detected_omni = script_language(probe_result.get('text', ''), omni_langs) if probe_result.get('type') == 'result' else None
            if detected_omni:
                omni_lang = {'bn': 'ben_Beng', 'km': 'khm_Khmr'}.get(detected_omni)
                omni_payload = {
                    'pcm16': base64.b64encode(owned_pcm).decode('ascii'),
                    'language': detected_omni,
                    'partial': False,
                    **({'omni_lang': omni_lang} if omni_lang else {}),
                }
                omni_result = await drained_call(asyncio.to_thread(omni_worker.call, omni_payload, cancel), cancel)
                if omni_result.get('type') == 'result' and (omni_result.get('text') or '').strip():
                    return {**omni_result, 'language': detected_omni}
        return result

    # Fallback path for Whisper, OpenAI HTTP ASR, Omni-only, or FakeModels in tests.
    owned_pcm = pcm[left_frames * 2 : len(pcm) - right_frames * 2]
    hint = languages[0] if languages else 'ko'
    target = languages[1] if len(languages) > 1 else hint
    job = SimpleNamespace(
        caption=SimpleNamespace(language=hint, target=target, language_confirmed=len(languages) == 1),
        audio=owned_pcm,
        final=True,
        cancel=cancel,
        context={},
        language_candidates=tuple(languages),
        align_words=False,
    )
    return await drained_call(backend.recognize(job), cancel)


async def _diarize_segments(library, backend, meeting_id, tracks_by_key, segments, prior_speakers, emit_progress):
    """Run offline 2-pass speaker clustering with SpeakerRegistry, preserving prior speaker IDs when aligned."""
    from server.storage.meetings import storage_call

    # Always compute inherited prior speakers as baseline/alignment anchor.
    inherited = [
        _inherit_speaker(prior_speakers, seg['session_id'], seg['source'], seg['start_sample'], seg['end_sample'])
        for seg in segments
    ]
    if not hasattr(backend, 'embed_speaker') or getattr(backend, 'speaker_encoder', None) is None:
        return inherited

    from server.speakers.speakers import SpeakerRegistry

    registry = SpeakerRegistry(first_number=1)
    analyses = []
    cluster_ids = []
    total = max(1, len(segments))

    # Pass 1: extract embeddings and enroll voices into a clean offline registry.
    for idx, seg in enumerate(segments):
        track = tracks_by_key.get((seg['session_id'], seg['source']))
        analysis = None
        if track is not None:
            seg_start = max(0, seg['start_sample'] - track['first_sample'])
            track_len = track['end_sample'] - track['first_sample']
            seg_samples = min(int(DIARIZE_MAX_S * RATE), max(0, seg['end_sample'] - seg['start_sample']))
            if seg_samples > 0 and seg_start < track_len:
                seg_samples = min(seg_samples, track_len - seg_start)
                if seg_samples >= int(0.45 * RATE):
                    try:
                        pcm = await storage_call(library, 'recording_pcm', meeting_id, track['id'], seg_start, seg_samples)
                        analysis = await backend.embed_speaker(pcm, check_turns=False)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        analysis = None
        analyses.append(analysis)
        if isinstance(analysis, dict) and analysis.get('status') == 'ok':
            ident = registry.identify(analysis, update=True, allow_new=True)
            cluster_ids.append((ident.get('speaker_id'), ident.get('speaker_status', 'unavailable')))
        else:
            cluster_ids.append((None, 'unavailable'))
        if idx % 8 == 0 or idx == len(segments) - 1:
            emit_progress('diarize', idx + 1, total, 45 + int(10 * (idx + 1) / total))

    if not registry.voices:
        return inherited

    # Pass 2: re-identify provisional/unassigned segments against the complete voice set.
    for idx, (cid, status) in enumerate(cluster_ids):
        analysis = analyses[idx]
        if (cid is None or status != 'matched') and isinstance(analysis, dict) and analysis.get('status') == 'ok':
            ident = registry.identify(analysis, update=False, allow_new=False)
            if ident.get('speaker_id') is not None:
                cluster_ids[idx] = (ident['speaker_id'], ident.get('speaker_status', 'matched'))

    # Consolidate tiny 1-2 segment outlier clusters into major clusters if cosine similarity >= 0.48
    # (prevents reverb/speakerphone drift from spawning phantom speaker IDs).
    from server.speakers.speakers import unit
    cluster_vecs = {}
    for idx, (cid, _) in enumerate(cluster_ids):
        analysis = analyses[idx]
        if cid is not None and isinstance(analysis, dict) and analysis.get('embedding') is not None:
            cluster_vecs.setdefault(cid, []).append(unit(analysis['embedding']))
    centroids = {cid: unit(np.mean(vecs, axis=0)) for cid, vecs in cluster_vecs.items() if vecs}
    major_cids = [cid for cid, vecs in cluster_vecs.items() if len(vecs) >= 3]
    if major_cids:
        remap_small = {}
        for cid, vecs in cluster_vecs.items():
            if len(vecs) < 3 and cid in centroids:
                best_sim, best_major = max(
                    (float(centroids[cid] @ centroids[m]), m) for m in major_cids if m in centroids
                )
                if best_sim >= 0.48:
                    remap_small[cid] = best_major
        if remap_small:
            cluster_ids = [
                (remap_small.get(cid, cid), status) for cid, status in cluster_ids
            ]

    # Map offline cluster IDs onto prior speaker IDs where they overlap strongly, so user aliases stay intact.
    votes = {}
    prior_max = 0
    for (cid, _), (prior_id, _) in zip(cluster_ids, inherited):
        if prior_id is not None:
            prior_max = max(prior_max, prior_id)
        if cid is not None and prior_id is not None:
            bucket = votes.setdefault(cid, {})
            bucket[prior_id] = bucket.get(prior_id, 0) + 1

    cluster_to_speaker = {}
    used_prior = set()
    # Assign highest-vote matches first to keep mapping 1-to-1.
    ranked_pairs = sorted(
        ((count, cid, pid) for cid, bucket in votes.items() for pid, count in bucket.items()),
        reverse=True,
    )
    for _count, cid, pid in ranked_pairs:
        if cid not in cluster_to_speaker and pid not in used_prior:
            cluster_to_speaker[cid] = pid
            used_prior.add(pid)
    next_id = prior_max + 1
    for cid, _ in cluster_ids:
        if cid is not None and cid not in cluster_to_speaker:
            if not votes and cid not in used_prior:
                cluster_to_speaker[cid] = cid
                used_prior.add(cid)
            else:
                while next_id in used_prior:
                    next_id += 1
                cluster_to_speaker[cid] = next_id
                used_prior.add(next_id)
                next_id += 1

    resolved = []
    for idx, (cid, status) in enumerate(cluster_ids):
        if cid is not None:
            resolved.append((cluster_to_speaker[cid], status if status in ('matched', 'provisional') else 'matched'))
        elif inherited[idx][0] is not None:
            resolved.append(inherited[idx])
        else:
            resolved.append((None, 'unavailable'))

    # Fill tiny (<1.5s gap) adjacent same-source utterances when surrounded by/next to an identified speaker.
    for idx, (sid, _) in enumerate(resolved):
        if sid is not None:
            continue
        seg = segments[idx]
        if idx > 0 and resolved[idx - 1][0] is not None:
            prev = segments[idx - 1]
            if prev['session_id'] == seg['session_id'] and prev['source'] == seg['source']:
                if (seg['start_sample'] - prev['end_sample']) / RATE <= 1.5:
                    resolved[idx] = (resolved[idx - 1][0], 'provisional')
                    continue
        if idx + 1 < len(resolved) and resolved[idx + 1][0] is not None:
            nxt = segments[idx + 1]
            if nxt['session_id'] == seg['session_id'] and nxt['source'] == seg['source']:
                if (nxt['start_sample'] - seg['end_sample']) / RATE <= 1.5:
                    resolved[idx] = (resolved[idx + 1][0], 'provisional')

    # Auto-match unnamed discovered clusters against saved cross-meeting voice profiles.
    try:
        from server.storage.voice_profiles import match_voice_to_profiles
        saved_profiles = await storage_call(library, 'voice_profile_vectors')
        if saved_profiles:
            annotations = await storage_call(library, 'annotations', meeting_id)
            aliases = dict(annotations.get('aliases') or {})
            used_names = {v.casefold() for v in aliases.values() if isinstance(v, str) and v.strip()}
            rev = annotations.get('revision', 0)
            voices_by_cid = {v.number: v for v in registry.voices}
            for cid, mapped_sid in cluster_to_speaker.items():
                if str(mapped_sid) in aliases:
                    continue
                voice = voices_by_cid.get(cid)
                matched_name = match_voice_to_profiles(voice, saved_profiles)
                if matched_name and matched_name.casefold() not in used_names:
                    try:
                        updated = await storage_call(
                            library,
                            'update_annotations',
                            meeting_id,
                            rev,
                            {'type': 'rename_speaker', 'speaker_id': mapped_sid, 'name': matched_name},
                        )
                        rev = updated.get('revision', rev + 1)
                        aliases[str(mapped_sid)] = matched_name
                        used_names.add(matched_name.casefold())
                    except LibraryError:
                        break
    except Exception:
        pass

    return resolved


async def retranscribe_meeting(library, backend, value, on_progress=None):
    """Re-transcribe a completed meeting from its stored PCM recordings with diarization, proofreading, and batch translation."""
    from server.storage.meetings import storage_call

    meeting_id = value.get('meeting_id')
    do_refine = value.get('refine', True) is not False
    do_translate = value.get('translate', True) is not False
    do_diarize = value.get('diarize', True) is not False
    override_languages = _normalize_retranscribe_languages(value.get('languages'))
    scope = await storage_call(library, 'retranscribe_scope', meeting_id)
    detail = scope['detail']
    glossary = scope['glossary']
    languages = override_languages if override_languages is not None else (list(detail['languages']) or ['ko', 'en'])

    def emit_progress(phase, completed, total, percent):
        if on_progress is not None:
            on_progress({
                'meeting_id': meeting_id,
                'phase': phase,
                'completed': int(completed),
                'total': int(total),
                'percent': max(0, min(100, int(percent))),
            })

    emit_progress('asr', 0, 1, 2)

    # Build lookup tables from prior captions to preserve speaker IDs & live translation directions.
    prior_speakers = {}
    direction_counts = {}
    for cap in detail['captions']:
        prior_speakers.setdefault((cap['session_id'], cap['source']), []).append(
            (cap['start_sample'], cap['end_sample'], cap.get('speaker_id'), cap.get('speaker_status'))
        )
        key = (cap['source'], cap['language'])
        if cap['target_language'] != cap['language']:
            counts = direction_counts.setdefault(key, {})
            counts[cap['target_language']] = counts.get(cap['target_language'], 0) + 1
    preferred_targets = {
        key: max(counts.items(), key=lambda pair: pair[1])[0]
        for key, counts in direction_counts.items()
        if key[1] in languages
    } if override_languages is None or set(override_languages) == set(detail['languages']) else {}

    cancel = threading.Event()
    await drained_call(backend.prepare(languages), cancel)
    if do_refine or (do_translate and len(languages) > 1):
        if 'qwen' not in (getattr(backend, 'workers', {}) or {}) and hasattr(backend, 'prepare_summary'):
            await drained_call(backend.prepare_summary(), cancel)

    total_windows = sum(
        max(0, math.ceil((track['end_sample'] - track['first_sample']) / (OWNED_S * RATE)))
        for track in detail['recordings']
        if track['end_sample'] > track['first_sample']
    ) or 1
    done_windows = 0
    tracks_by_key = {(track['session_id'], track['source']): track for track in detail['recordings']}

    segments = []
    for track in detail['recordings']:
        total_samples = track['end_sample'] - track['first_sample']
        if total_samples <= 0:
            continue
        track_words = []
        track_fallback_segments = []

        for owned_offset in range(0, total_samples, OWNED_S * RATE):
            owned_samples = min(OWNED_S * RATE, total_samples - owned_offset)
            win_start = max(0, owned_offset - LEFT_S * RATE)
            win_end = min(total_samples, owned_offset + owned_samples + RIGHT_S * RATE)
            left_frames = owned_offset - win_start
            right_frames = win_end - (owned_offset + owned_samples)
            win_samples = win_end - win_start
            done_windows += 1
            if win_samples <= 0:
                continue
            pcm = await storage_call(library, 'recording_pcm', meeting_id, track['id'], win_start, win_samples)
            owned_pcm = pcm[left_frames * 2 : len(pcm) - right_frames * 2]
            if _pcm_rms(owned_pcm) < SILENCE_RMS:
                emit_progress('asr', done_windows, total_windows, 2 + int(43 * done_windows / total_windows))
                continue

            result = await _decode_window(backend, pcm, left_frames, right_frames, languages, cancel)
            emit_progress('asr', done_windows, total_windows, 2 + int(43 * done_windows / total_windows))
            if result.get('type') == 'cancelled' or cancel.is_set():
                raise asyncio.CancelledError()
            if result.get('type') != 'result':
                continue
            text = (result.get('text') or '').strip()
            if not text:
                continue
            lang = result.get('language') if result.get('language') in languages else languages[0]
            abs_owned_start = track['first_sample'] + owned_offset
            word_timings = result.get('word_timings') or []
            if word_timings:
                abs_words = [
                    {
                        'word': w['word'],
                        'start_sample': abs_owned_start + int(round(float(w['start_s']) * RATE)),
                        'end_sample': abs_owned_start + int(round(float(w['end_s']) * RATE)),
                        'language': lang,
                    }
                    for w in word_timings
                    if isinstance(w, dict) and (w.get('word') or '').strip()
                ]
                deduped = _dedupe_boundary_words(track_words, abs_words)
                track_words.extend(deduped)
            else:
                track_fallback_segments.append({
                    'text': text,
                    'start_sample': abs_owned_start,
                    'end_sample': abs_owned_start + owned_samples,
                    'language': lang,
                })

        if track_words:
            run = []
            run_lang = None
            for w in track_words:
                if run and w['language'] != run_lang:
                    for seg in _group_words_into_segments(run, run_lang):
                        segments.append({**seg, 'session_id': track['session_id'], 'source': track['source'], 'ordinal': track['ordinal']})
                    run = []
                run_lang = w['language']
                run.append(w)
            if run:
                for seg in _group_words_into_segments(run, run_lang):
                    segments.append({**seg, 'session_id': track['session_id'], 'source': track['source'], 'ordinal': track['ordinal']})

        for seg in track_fallback_segments:
            segments.append({**seg, 'session_id': track['session_id'], 'source': track['source'], 'ordinal': track['ordinal']})

    if not segments:
        raise LibraryError('저장된 음성에서 인식 가능한 발화를 찾지 못했습니다. 기존 전사는 유지됩니다.')

    segments.sort(key=lambda item: (item['ordinal'], item['start_sample'], item['source']))

    # Offline 2-pass speaker diarization (falls back to inherited speakers when encoder unavailable).
    if do_diarize:
        speakers = await _diarize_segments(
            library, backend, meeting_id, tracks_by_key, segments, prior_speakers, emit_progress
        )
    else:
        speakers = [
            _inherit_speaker(prior_speakers, seg['session_id'], seg['source'], seg['start_sample'], seg['end_sample'])
            for seg in segments
        ]

    # Conservative LLM proofreading + translation grounded in meeting title, topic, docs, and enabled glossary.
    ref_context = detail.get('reference_context') or {}
    merged_glossary = _merge_glossary_entries(ref_context, glossary)
    trans_context = {
        'enabled': bool(ref_context.get('enabled') or merged_glossary or detail.get('title')),
        'topic': ref_context.get('topic', ''),
        'resources': ref_context.get('resources') or [],
        'entries': merged_glossary,
        **({'meeting_title': detail['title']} if detail.get('title') else {}),
    }
    targets = [
        _resolve_target_language(seg['language'], languages, preferred_targets, seg['source'])
        for seg in segments
    ]
    translations = [''] * len(segments)
    statuses = ['ok'] * len(segments)

    async def _translate_single(idx):
        seg = segments[idx]
        lang, target = seg['language'], targets[idx]

        def _make_job(temperature=None):
            return SimpleNamespace(
                caption=SimpleNamespace(
                    language=lang,
                    target=target,
                    locked=False,
                    source=seg['source'],
                    start=seg['start_sample'],
                ),
                text=seg['text'],
                final=True,
                created=time.monotonic(),
                completed=False,
                cancel=cancel,
                context=trans_context,
                parts=(),
                end=seg['end_sample'],
                temperature=temperature,
            )

        res = await drained_call(backend.translate(_make_job(), lambda _: None), cancel)
        if res.get('type') == 'cancelled' or cancel.is_set():
            raise asyncio.CancelledError()
        if res.get('type') == 'result' and res.get('text', '').strip():
            cand = res['text'].strip()
            if has_mixed_script_glitch(seg['text'], cand, lang, target):
                retried = await drained_call(backend.translate(_make_job(0.2), lambda _: None), cancel)
                if (
                    retried.get('type') == 'result'
                    and retried.get('text', '').strip()
                    and not has_mixed_script_glitch(seg['text'], retried['text'].strip(), lang, target)
                ):
                    cand = retried['text'].strip()
            translations[idx] = cand
        else:
            statuses[idx] = 'translation_error'

    # Fast single-pass diff-proofread + batch-translate when both refine and translate are enabled.
    used_combined = False
    if do_refine and do_translate and hasattr(backend, 'refine_and_translate'):
        cross_indices = [
            idx for idx, seg in enumerate(segments)
            if seg['language'] != targets[idx] and seg['text'].strip()
        ]
        same_indices = [
            idx for idx, seg in enumerate(segments)
            if seg['language'] == targets[idx] and seg['text'].strip()
        ]
        if cross_indices:
            used_combined = True
            batches = []
            cur = []
            cur_pair = None
            for idx in cross_indices:
                pair = (segments[idx]['language'], targets[idx])
                if cur and (pair != cur_pair or len(cur) >= TRANSLATE_BATCH_SIZE):
                    batches.append((cur_pair, cur))
                    cur = []
                cur_pair = pair
                cur.append(idx)
            if cur:
                batches.append((cur_pair, cur))

            total_items = max(1, len(cross_indices) + len(same_indices))
            done_items = 0
            for (src_lang, tgt_lang), idxs in batches:
                items = [{'id': i, 'text': segments[idx]['text']} for i, idx in enumerate(idxs)]
                emit_progress('refine', done_items, total_items, 55 + int(43 * done_items / total_items))
                combined_res = None
                try:
                    combined_res = await drained_call(
                        backend.refine_and_translate(
                            items,
                            source_language=src_lang,
                            target_language=tgt_lang,
                            meeting_title=detail.get('title', ''),
                            topic=ref_context.get('topic', ''),
                            resources=ref_context.get('resources') or (),
                            glossary_entries=merged_glossary,
                        ),
                        cancel,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    combined_res = None
                if isinstance(combined_res, dict) and combined_res.get('type') == 'cancelled':
                    raise asyncio.CancelledError()
                refined_map, trn_map = (
                    parse_refined_and_translated_batch(
                        combined_res.get('text', ''), items, src_lang, tgt_lang, merged_glossary
                    )
                    if isinstance(combined_res, dict) and combined_res.get('type') == 'result'
                    else ({i: item['text'] for i, item in enumerate(items)}, {})
                )
                for i, idx in enumerate(idxs):
                    segments[idx]['text'] = refined_map.get(i, segments[idx]['text'])
                    if i in trn_map:
                        translations[idx] = trn_map[i]
                    else:
                        await _translate_single(idx)
                    done_items += 1
                emit_progress('translate', done_items, total_items, 55 + int(43 * done_items / total_items))

            # Proofread any same-language captions if present.
            if same_indices and hasattr(backend, 'refine_transcript'):
                for start in range(0, len(same_indices), REFINE_BATCH_SIZE):
                    idxs = same_indices[start : start + REFINE_BATCH_SIZE]
                    items = [{'id': i, 'text': segments[idx]['text']} for i, idx in enumerate(idxs)]
                    try:
                        refined = await drained_call(
                            backend.refine_transcript(
                                items,
                                language=LANGUAGES.get(segments[idxs[0]]['language'], ''),
                                meeting_title=detail.get('title', ''),
                                topic=ref_context.get('topic', ''),
                                resources=ref_context.get('resources') or (),
                                glossary_entries=merged_glossary,
                            ),
                            cancel,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        refined = None
                    if isinstance(refined, dict) and refined.get('type') == 'result':
                        mapped = parse_refined_batch(refined.get('text', ''), items)
                        for i, idx in enumerate(idxs):
                            segments[idx]['text'] = mapped.get(i, segments[idx]['text'])
                    done_items += len(idxs)
                    emit_progress('refine', done_items, total_items, 55 + int(43 * done_items / total_items))

    if not used_combined:
        if do_refine and hasattr(backend, 'refine_transcript'):
            refine_batches = list(range(0, len(segments), REFINE_BATCH_SIZE))
            for b_idx, start_idx in enumerate(refine_batches):
                batch = segments[start_idx : start_idx + REFINE_BATCH_SIZE]
                items = [{'id': i, 'text': seg['text']} for i, seg in enumerate(batch)]
                batch_langs = {seg['language'] for seg in batch}
                lang_label = LANGUAGES.get(next(iter(batch_langs)), '') if len(batch_langs) == 1 else ', '.join(
                    LANGUAGES.get(code, code) for code in sorted(batch_langs)
                )
                try:
                    refined = await drained_call(
                        backend.refine_transcript(
                            items,
                            language=lang_label,
                            meeting_title=detail.get('title', ''),
                            topic=ref_context.get('topic', ''),
                            resources=ref_context.get('resources') or (),
                            glossary_entries=merged_glossary,
                        ),
                        cancel,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    refined = None
                if isinstance(refined, dict) and refined.get('type') == 'result':
                    mapped = parse_refined_batch(refined.get('text', ''), items)
                    for i, seg in enumerate(batch):
                        seg['text'] = mapped.get(i, seg['text'])
                emit_progress('refine', b_idx + 1, max(1, len(refine_batches)), 55 + int(20 * (b_idx + 1) / max(1, len(refine_batches))))

        if do_translate:
            need_indices = [
                idx for idx, seg in enumerate(segments)
                if seg['language'] != targets[idx] and seg['text'].strip()
            ]
            total_need = max(1, len(need_indices))
            translated_done = 0

            if hasattr(backend, 'batch_translate') and need_indices:
                batches = []
                cur = []
                cur_pair = None
                for idx in need_indices:
                    pair = (segments[idx]['language'], targets[idx])
                    if cur and (pair != cur_pair or len(cur) >= TRANSLATE_BATCH_SIZE):
                        batches.append((cur_pair, cur))
                        cur = []
                    cur_pair = pair
                    cur.append(idx)
                if cur:
                    batches.append((cur_pair, cur))

                for (src_lang, tgt_lang), idxs in batches:
                    items = [{'id': i, 'text': segments[idx]['text']} for i, idx in enumerate(idxs)]
                    batch_ok = {}
                    try:
                        batch_res = await drained_call(
                            backend.batch_translate(
                                items,
                                source_language=src_lang,
                                target_language=tgt_lang,
                                meeting_title=detail.get('title', ''),
                                topic=ref_context.get('topic', ''),
                                resources=ref_context.get('resources') or (),
                                glossary_entries=merged_glossary,
                            ),
                            cancel,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        batch_res = None
                    if isinstance(batch_res, dict) and batch_res.get('type') == 'cancelled':
                        raise asyncio.CancelledError()
                    if isinstance(batch_res, dict) and batch_res.get('type') == 'result':
                        batch_ok = parse_translated_batch(
                            batch_res.get('text', ''), items, src_lang, tgt_lang, merged_glossary
                        )
                    for i, idx in enumerate(idxs):
                        if i in batch_ok:
                            translations[idx] = batch_ok[i]
                        else:
                            await _translate_single(idx)
                        translated_done += 1
                    emit_progress('translate', translated_done, total_need, 75 + int(23 * translated_done / total_need))
            else:
                for idx in need_indices:
                    await _translate_single(idx)
                    translated_done += 1
                    emit_progress('translate', translated_done, total_need, 75 + int(23 * translated_done / total_need))

    final_captions = []
    for idx, seg in enumerate(segments):
        speaker_id, speaker_status = speakers[idx]
        final_captions.append({
            'session_id': seg['session_id'],
            'source': seg['source'],
            'language': seg['language'],
            'target_language': targets[idx],
            'start_sample': seg['start_sample'],
            'end_sample': seg['end_sample'],
            'text': seg['text'],
            'translation': translations[idx],
            'status': statuses[idx],
            'speaker_id': speaker_id,
            'speaker_status': speaker_status,
        })

    emit_progress('saving', 1, 1, 99)
    if override_languages is not None:
        return await storage_call(library, 'replace_captions', meeting_id, final_captions, override_languages)
    return await storage_call(library, 'replace_captions', meeting_id, final_captions)
