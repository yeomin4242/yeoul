"""Bounded causal speaker tracking for the native session path. ASR PCM is unchanged.

One input owner calls append_audio/consume in order. The gallery may be shared
between mic and system owners, but model slots and reservations never are.
"""
from collections import defaultdict
import copy
import re
import numpy as np
from server.storage.annotations import speaker_root
from .pending_slot_evidence import PendingSlotEvidence
from .speakers import normalize_voice
from .speaker_quality import RATE, WINDOW, SHIFT, RECEPTIVE_FIELD
from .tracking_registry import TrackingRegistry

FRAME = 160
HISTORY_SECONDS = 12

class WindowExpired(ValueError):
    pass

class _History:
    def __init__(self, capacity, columns=None):
        self.capacity = capacity
        self.data = np.empty((0,) if columns is None else (0, columns), dtype=np.int16 if columns is None else bool)
        self.end = 0
    def __len__(self):
        return self.end
    @property
    def floor(self):
        return self.end - len(self.data)
    def append(self, value):
        self.end += len(value)
        self.data = np.concatenate((self.data, value))[-self.capacity:]
    def clear(self):
        self.data = self.data[:0].copy()
    def __getitem__(self, key):
        if isinstance(key, tuple):
            if len(key) != 2:
                raise ValueError('Invalid history columns')
            return self[key[0]][..., key[1]]
        if isinstance(key, slice):
            a, b = key.start if key.start is not None else self.floor, key.stop if key.stop is not None else self.end
            if key.step not in (None, 1):
                raise ValueError('Non-contiguous history access')
            if a < self.floor or b > self.end or b < a:
                raise WindowExpired('Speaker observation outside retained audio')
            return self.data[a-self.floor:b-self.floor]
        if key < self.floor or key >= self.end:
            raise WindowExpired('Speaker frame outside retained history')
        return self.data[key-self.floor]

class _Sink:
    def __init__(self, emit):
        self.emit = emit
    def append(self, value):
        self.emit(copy.deepcopy(value))

def quality_with_history(quality, pcm, first, end):
    if not 0 <= first < end <= len(pcm):
        raise ValueError('Invalid speaker quality window')
    start = max(0, end-WINDOW)
    raw = pcm[first:end].astype(np.float32)/32768
    normalized = normalize_voice(raw)
    nonzero = np.abs(raw) > 1e-8
    gain = float(np.median(normalized[nonzero]/raw[nonzero])) if nonzero.any() else 1.
    wave = np.clip(pcm[start:end].astype(np.float32)/32768*gain, -1., 1.)
    left = WINDOW-len(wave)
    padded = np.pad(wave, (left, 0)).astype(np.float32)[None, None, :]
    scores = quality.session.run(None, {'x':padded})[0][0]
    if scores.ndim != 2 or scores.shape[1] != 7 or not len(scores) or not np.isfinite(scores).all():
        raise ValueError('Invalid speaker quality output')
    centers = np.arange(len(scores))*SHIFT+RECEPTIVE_FIELD/2
    classes = scores[(centers >= first-start+left) & (centers < WINDOW)].argmax(-1)
    speech = float((classes > 0).sum()*SHIFT/RATE)
    overlap = float((classes >= 4).sum()*SHIFT/RATE)
    return {'status':'insufficient' if speech < .6 else 'mixed' if overlap >= max(.35, .25*speech) else 'ok', 'speech_s':speech, 'overlap_s':overlap, 'context_start_s':start/RATE, 'target_start_s':first/RATE, 'target_end_s':end/RATE}

class SpeakerTracker:
    def __init__(self, source, stream_id, encoder, detector, *, registry=None,
                 origin_sample=0, on_region=None, on_activity=None, diagnostics=None, reference_refresh=False):
        if source not in ('mic', 'system') or not isinstance(stream_id, str) or not re.fullmatch(r'[A-Za-z0-9:_-]{1,128}',stream_id):
            raise ValueError('Invalid speaker stream identity')
        if type(origin_sample) is not int or origin_sample < 0:
            raise ValueError('Invalid speaker stream origin')
        if type(reference_refresh) is not bool:
            raise ValueError('Invalid reference refresh mode')
        self._reference_refresh = reference_refresh
        self._recent_closed, self._boundary_attempt = {}, {}
        self.source, self.stream_id, self.origin_sample = source, stream_id, origin_sample
        self.E, self.detector = encoder, detector
        self.registry = registry if registry is not None else TrackingRegistry()
        # A fresh model cache with a populated meeting gallery must distinguish
        # a returning voice from a genuinely new person before reserving a number.
        self._existing_gallery = bool(self.registry.voices or getattr(self.registry,'pending_voices',[]))
        self._pending_slot_evidence = PendingSlotEvidence()
        self.ambiguous_slots = set()
        self.pcm = _History(HISTORY_SECONDS*RATE)
        self.mask, self.strong = _History(HISTORY_SECONDS*100, 8), _History(HISTORY_SECONDS*100, 8)
        self.neural = _History(HISTORY_SECONDS*100, 1)
        self._neural_pending = b''
        self._neural_samples = 0
        self.current, self.switch_candidate = None, None
        self.quiet = self.source_frames = self.last_active_end = self.version = 0
        self.bindings, self.slot_members = {}, defaultdict(set)
        self.closed = self.audio_final = False
        self._on_activity = on_activity or (lambda value: None)
        self.episodes = _Sink(on_region or (lambda value: None))
        emit = diagnostics or (lambda kind, value: None)
        self.analyses = _Sink(lambda value:emit('probe', value))
        self.provisional_decisions = _Sink(lambda value:emit('provisional', value))
        self._boundary_events = _Sink(lambda value:emit('boundary_refresh', value))

    def _finish_region(self, end):
        prior = self.current
        if self.current is not None:
            if self.last_active_end > round(self.current['start'] * 100):
                self._recognize(self.last_active_end)
            self.current['end'] = end
            self.episodes.append(self.current)
            self.current = None
        self.switch_candidate = None
        if self._reference_refresh and prior and prior['speaker_id'] is not None and not prior.get('provisional', False):
            self._recent_closed[prior['slot']] = {'end_frame': round(end * 100), 'number': prior['speaker_id']}

    def _probe(self, end, length, latest, allow_new, *, allow_short_match=False):
        first = max(0, end - round(length * 100), round(self.current['start'] * 100) - 20)
        a = self.mask[first:end]
        c = a.sum(1)
        single = c == 1
        total = int((c > 0).sum())
        dominant = int(a.sum(0).argmax())
        purity = float(np.sum(single & a[:, dominant])) / max(1, total)
        if allow_short_match:
            if dominant != latest or purity < 0.88 or np.sum(c > 1) * 0.01 >= 0.12 or (np.sum(single) * 0.01 < 0.45) or (self.neural[first:end].sum() < 15):
                return None
        elif dominant != latest or purity < 0.85 or np.sum(c > 1) * 0.01 >= 0.2 or (np.sum(single) * 0.01 < min(1.6, length * 0.7)) or (self.neural[first:end].sum() < 20):
            return None
        raw = self.pcm[first * 160:min(len(self.pcm), end * 160)].astype('<i2').tobytes()
        if allow_short_match:
            try:
                analysis = self.E.encode(raw, True, allow_short_match=True)
            except TypeError:
                analysis = self.E.encode(raw, True)
        else:
            analysis = self.E.encode(raw, True)
        new_ok = (not allow_short_match) and allow_new and length >= 3.0 and (analysis.get('duration', 0) >= 2.4)
        context_quality = quality_with_history(self.E.quality, self.pcm, first * 160, min(len(self.pcm), end * 160)) if length >= 3.0 and analysis.get('duration', 0) >= 1.6 else {'status': 'insufficient'}
        analysis = {**analysis, 'context_quality': context_quality, 'window_end_s': end * 0.01}
        identity = self.registry.probe_identify(analysis, (self.source, self.stream_id, self.current['slot']), allow_new=new_ok, allow_reserve=(not allow_short_match) and allow_new and length >= 3.0 and (not self.slot_members[self.current['slot']]) and self.current['slot'] not in self.ambiguous_slots, conservative=self._existing_gallery)
        if identity.get('reservation_ambiguous'):self.ambiguous_slots.add(self.current['slot'])
        self.analyses.append({'episode_start_s': self.current['start'], 'start_s': first * 0.01, 'end_s': end * 0.01, 'length_s': length, 'slot': latest, 'quality': analysis['status'], 'context_quality': context_quality, 'purity': round(purity, 3), 'allow_new': new_ok and context_quality['status'] == 'ok', **identity})
        result = (analysis, identity)
        self._pending_slot_evidence.observe(self, end, length, result)
        return result

    def _recognize(self, end):
        looked = self._probe(end, 3.0, self.current['slot'], self.current['speaker_id'] is None or self.current.get('provisional', False))
        if not looked or looked[1]['speaker_id'] is None:
            short = self._probe(end, 1.6, self.current['slot'], False)
            if short and short[1]['speaker_id'] is not None:
                looked = short
        if (not looked or looked[1]['speaker_id'] is None) and self.current['speaker_id'] is None and self.registry.voices:
            ultra = self._probe(end, 0.9, self.current['slot'], False, allow_short_match=True)
            if ultra and ultra[1]['speaker_id'] is not None:
                looked = ultra
        if looked:
            analysis, identity = looked
            number = identity['speaker_id']
            if number is not None:
                if identity.get('speaker_status') in ('new', 'matched', 'reserved'):
                    self.slot_members[self.current['slot']].add(number)
                    self.bindings[self.current['slot']] = {'speaker_id': number, 'observed_s': end * 0.01}
                if self.current['speaker_id'] is None or self.current['speaker_id'] == number or self.current.get('provisional', False):
                    self.current['speaker_id'] = number
                    self.current['speaker_status'] = identity['speaker_status']
                    self.current['provisional'] = identity.get('speaker_status') in ('reserved', 'provisional')
                    self.switch_candidate = None
                else:
                    vector = analysis['embedding']
                    if self.switch_candidate is None or self.switch_candidate['target'] != number or float(self.switch_candidate['vector'] @ vector) < 0.6:
                        self.switch_candidate = {'target': number, 'start': max(self.current['start'] + 0.4, end * 0.01 - 3.0), 'observed': end * 0.01, 'vector': vector}
                    elif end * 0.01 - self.switch_candidate['observed'] >= 1.6:
                        boundary = self.switch_candidate['start']
                        old = self.current
                        self.current = {**old, 'start': boundary, 'speaker_id': number, 'speaker_status': identity['speaker_status'], 'provisional': False}
                        old['end'] = boundary
                        self.episodes.append(old)
                        self.switch_candidate = None
            elif analysis['status'] == 'mixed':
                self.current['speaker_id'] = None
                self.current['speaker_status'] = 'mixed'
                self.current['provisional'] = False
                self.switch_candidate = None
        if looked and looked[1]['speaker_id'] is None and (looked[0].get('status') == 'ok') and (self.current['speaker_id'] is not None) and (not self.current.get('provisional', False)):
            vector = looked[0]['embedding']
            if self.switch_candidate is None or self.switch_candidate['target'] is not None or float(self.switch_candidate['vector'] @ vector) < 0.6:
                self.switch_candidate = {'target': None, 'start': max(self.current['start'] + 0.4, end * 0.01 - 3.0), 'observed': end * 0.01, 'vector': vector}
            elif end * 0.01 - self.switch_candidate['observed'] >= 1.6:
                result = self.registry.identify(looked[0], update=True, allow_new=True)
                if result['speaker_id'] is not None:
                    boundary = self.switch_candidate['start']
                    old = self.current
                    self.current = {**old, 'start': boundary, 'speaker_id': result['speaker_id'], 'speaker_status': result['speaker_status'], 'provisional': False}
                    old['end'] = boundary
                    self.episodes.append(old)
                    self.switch_candidate = None
        self._track_provisional(end)

    def _track_provisional(self, end):
        if self._pending_slot_evidence.suppress(self, end):
            return
        if self.current is None or self.current['speaker_status'] == 'mixed' or (self.current['speaker_id'] is not None and (not self.current.get('provisional', False))):
            return
        first = max(round(self.current['start'] * 100), end - 100)
        slot = self.current['slot']
        duration = (end - first) * 0.01
        binding = self.bindings.get(slot)
        if duration < 0.3:
            return
        valid = slot not in self.ambiguous_slots and binding is not None and len({speaker_root(n, self.registry.merges) for n in self.slot_members[slot]}) == 1 and (end * 0.01 - binding['observed_s'] <= 60.0)
        if valid:
            solo = self.mask[first:end].sum(1) == 1
            valid = np.sum(solo & self.strong[first:end, slot]) * 0.01 >= max(0.3, duration * 0.7) and self.neural[first:end].sum() >= 20
        if valid:
            q = quality_with_history(self.E.quality, self.pcm, first * 160, min(len(self.pcm), end * 160))
            valid = q['speech_s'] >= 0.25 and q['overlap_s'] < 0.1
        if valid:
            self.current['speaker_id'] = binding['speaker_id']
            self.current['speaker_status'] = 'tracked'
            self.current['provisional'] = True
        elif self.current.get('provisional', False):
            self.current['speaker_id'] = None
            self.current['speaker_status'] = 'uncertain'
            self.current['provisional'] = False
        self.provisional_decisions.append({'audio_s': end * 0.01, 'slot': slot, 'speaker_id': self.current['speaker_id'], 'provisional': self.current.get('provisional', False), 'members': len(self.slot_members[slot]), 'binding_age_s': None if binding is None else end * 0.01 - binding['observed_s']})

    def _refresh_boundary(self, slot, end):
        if not self._reference_refresh or slot in self.ambiguous_slots:
            return
        prior = self._recent_closed.get(slot)
        binding = self.bindings.get(slot)
        if end - self._boundary_attempt.get(slot, -1000) < 50:
            return
        if prior is None or binding is None or (not 0 <= end - prior['end_frame'] <= 30) or (not 0 < end * 0.01 - binding['observed_s'] <= 0.6):
            return
        number = binding['speaker_id']
        root = lambda n: speaker_root(n, self.registry.merges)
        if root(prior['number']) != root(number) or len({root(n) for n in self.slot_members[slot]}) != 1:
            return
        if not any((root(v.number) == root(number) for v in self.registry.voices)):
            return
        first = max(self.mask.floor, end - 300)
        if end - first < 240:
            return
        active = self.mask[first:end]
        counts = active.sum(1)
        speech = counts > 0
        single = counts == 1
        purity = float((single & active[:, slot]).sum()) / max(1, int(speech.sum()))
        if purity < 0.85 or (counts > 1).sum() * 0.01 >= 0.2 or self.neural[first:end].sum() < 20:
            return
        for other in np.flatnonzero(active.any(0)):
            if other != slot and (int(other) in self.ambiguous_slots or any((root(n) != root(number) for n in self.slot_members[int(other)]))):
                return
        self._boundary_attempt[slot] = end
        analysis = self.E.encode(self.pcm[first * 160:end * 160].astype('<i2').tobytes(), True)
        if analysis.get('status') != 'ok' or analysis.get('duration', 0) < 2.4:
            return
        context = quality_with_history(self.E.quality, self.pcm, first * 160, end * 160)
        if context['status'] != 'ok':
            return
        analysis = {**analysis, 'context_quality': context, 'window_end_s': end * 0.01}
        match = self.registry.identify(analysis, False, allow_new=False)
        accepted = match.get('speaker_id') is not None and root(match['speaker_id']) == root(number) and (match.get('speaker_similarity', 0) >= 0.72)
        if accepted:
            revision = self.registry.revision
            self.registry.identify(analysis, True, allow_new=False)
            accepted = self.registry.revision > revision
        self._boundary_events.append({'source': self.source, 'slot': slot, 'start_s': first * 0.01, 'end_s': end * 0.01, 'expected_number': number, 'purity': purity, 'context_quality': context, 'accepted': accepted, **match})
    def append_audio(self, raw, sample_start, *, final=False):
        if self.closed or self.audio_final:
            raise ValueError('Speaker audio stream is closed')
        if type(sample_start) is not int or sample_start != self.origin_sample+len(self.pcm):
            raise ValueError('Non-contiguous speaker audio')
        if not isinstance(raw, bytes) or not raw and not final or len(raw) % 2 or len(raw) > RATE*2:
            raise ValueError('Invalid PCM16 speaker block')
        self.pcm.append(np.frombuffer(raw, dtype='<i2'))
        self._neural_pending += raw
        while len(self._neural_pending) >= 3200:
            block, self._neural_pending = self._neural_pending[:3200], self._neural_pending[3200:]
            self._classify(block)
        if final:
            if self._neural_pending:
                self._classify(self._neural_pending)
                self._neural_pending = b''
            self.audio_final = True

    def _classify(self, block):
        voiced, confirmed = self.detector.classify(block)
        end = self._neural_samples+len(block)//2
        frames = (end+FRAME-1)//FRAME-self._neural_samples//FRAME
        self.neural.append(np.full((frames, 1), voiced and confirmed, bool))
        self._neural_samples = end

    def consume(self, stream_id, start_frame, active, strong, observed_end_sample):
        if self.closed or stream_id != self.stream_id:
            raise ValueError('Stale speaker model stream')
        if type(start_frame) is not int or start_frame != self.source_frames:
            raise ValueError('Non-contiguous speaker model output')
        active, strong = np.asarray(active), np.asarray(strong)
        if (active.dtype != np.bool_ or strong.dtype != np.bool_ or active.ndim != 2
                or active.shape != strong.shape or active.shape[1] != 8 or not 1 <= len(active) <= 200
                or np.any(strong & ~active)):
            raise ValueError('Invalid speaker activity frames')
        end = start_frame+len(active)
        if type(observed_end_sample) is not int:
            raise ValueError('Invalid observed speaker sample')
        observed = observed_end_sample-self.origin_sample
        if not end*FRAME <= observed <= len(self.pcm):
            raise ValueError('Speaker model used unavailable audio')
        # Validate before mutating history: retained quality context must be real.
        self.pcm[max(0, end*FRAME-WINDOW):end*FRAME]
        if self.current is not None:
            self.pcm[max(0, self.last_active_end*FRAME-WINDOW):self.last_active_end*FRAME]
        if end > len(self.neural):
            raise ValueError('Speaker speech evidence has not arrived')
        self.mask.append(active)
        self.strong.append(strong)
        for k in range(start_frame, end):
            speakers = np.flatnonzero(self.mask[k])
            slot = int(speakers[0]) if len(speakers) == 1 else None
            if slot is None:
                self.quiet += 1
                if len(speakers) > 1 or self.quiet >= 30:
                    self._finish_region(k*.01)
            else:
                if self.current is None or self.current['slot'] != slot:
                    self._finish_region(k*.01)
                    self.current = {'start':k*.01, 'end':None, 'slot':slot, 'speaker_id':None,
                                    'speaker_status':'pending', 'provisional':False}
                    if self._reference_refresh:
                        self._refresh_boundary(slot,k)
                self.quiet = 0
                self.last_active_end = k+1
        self.source_frames = end
        if self.current is not None and self.quiet == 0:
            self._recognize(end)
        self.version += 1
        latest = np.flatnonzero(self.mask[end-1])
        point = {'recorded_s':observed/RATE, 'committed_audio_s':end*.01,
                 'speaker_id':self.current['speaker_id'] if self.current is not None and len(latest) == 1 else None,
                 'provisional':bool(self.current and self.current.get('provisional',False))}
        overlap_mask=self.mask[start_frame:end].sum(1)>1
        changes=np.flatnonzero(np.diff(np.r_[False,overlap_mask,False]))
        overlap_spans=[(self.origin_sample+(start_frame+int(a))*FRAME,self.origin_sample+(start_frame+int(b))*FRAME) for a,b in zip(changes[::2],changes[1::2])]
        self._on_activity({'source':self.source, 'stream_id':self.stream_id, 'version':self.version,
                           'overlap_spans':overlap_spans,
                           'observed_through_sample':self.origin_sample+end*FRAME,
                           'input_through_sample':observed_end_sample, 'region_start_sample':self.origin_sample+round(self.current['start']*RATE) if self.current else None, 'active':bool(len(latest)>0), 'overlap':bool(len(latest)>1), **point})
        return point

    def finish(self):
        if self.closed:
            return
        try:
            self._finish_region(len(self.pcm)/RATE)
        finally:
            self._pending_slot_evidence.clear()
            self.registry.release_reservations(self.source, self.stream_id)
            self.closed = True
            self.current = self.switch_candidate = None
            self._recent_closed.clear()
            self._boundary_attempt.clear()
            self.bindings.clear()
            self.slot_members.clear()
            self.ambiguous_slots.clear()
            self.version += 1
            for history in (self.pcm, self.mask, self.strong, self.neural):
                history.clear()
            self._neural_pending = b''
            reset = getattr(self.detector, 'reset', None)
            try:
                if reset is not None:
                    reset()
            finally:
                self._on_activity({'source':self.source, 'stream_id':self.stream_id, 'version':self.version, 'speaker_id':None, 'active':False, 'overlap':False, 'provisional':False, 'final':True, 'observed_through_sample':self.origin_sample+self.source_frames*FRAME, 'input_through_sample':self.origin_sample+len(self.pcm), 'recorded_s':len(self.pcm)/RATE, 'committed_audio_s':self.source_frames*.01})

    @property
    def retained_audio_samples(self):
        return len(self.pcm.data)
