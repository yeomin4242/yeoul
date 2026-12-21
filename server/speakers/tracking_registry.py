"""Meeting-wide numbering with independent per-input native slots.

Local slots are scoped by input and stream. Short evidence retains an immutable
meeting-local pending identity; confirmed references still require longer evidence.
"""
from collections import deque
from .speakers import Voice, unit
from .speakers import SpeakerRegistry as BaseRegistry

class _GuardRegistry(BaseRegistry):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.enrollments = deque(maxlen=2048)

    def identify(self, analysis, update=False, *, allow_new=True, **kwargs):
        result = super().identify(analysis, update, allow_new=allow_new and analysis.get('context_quality', {}).get('status') == 'ok', **kwargs)
        if result.get('speaker_status') == 'new':
            self.enrollments.append({'speaker_id': result['speaker_id'], 'window_end_s': analysis.get('window_end_s'), 'context_status': analysis['context_quality']['status']})
        return result

class TrackingRegistry(_GuardRegistry):

    def __init__(self, first_number=1, merges=None):
        super().__init__(first_number)
        self.merges = merges if merges is not None else {}
        self.reserved = {}
        self.reservation_events = deque(maxlen=2048)

    def _count(self):
        # Legacy/local slot handles must not count an acoustic identity twice.
        pending={v.number for v in self.pending_voices}
        return len(self.voices)+len(pending)+len(set(self.reserved.values())-pending)

    def _pending_match(self,a):
        # Use the established full/channel match and ambiguity checks. Pending
        # evidence stays immutable and visibly provisional until a long,
        # quality-checked observation independently matches the same identity.
        if not self.pending_voices:return {'speaker_id':None,'speaker_status':'uncertain'}
        view=BaseRegistry(self.next_number)
        view.voices=[*self.voices,*self.pending_voices]
        result=view.identify(a,False,allow_new=False,merges=self.merges)
        if result.get('speaker_id') is not None and any(v.number==result['speaker_id'] for v in self.pending_voices):
            return {**result,'speaker_status':'reserved'}
        return {'speaker_id':None,'speaker_status':'uncertain'}

    def preview_identify(self,a):
        known=super().identify(a,False,allow_new=False,merges=self.merges)
        return known if known.get('speaker_id') is not None or a.get('status')!='ok' else self._pending_match(a)

    def identify(self, a, update=False, *, allow_new=True, **kwargs):
        kwargs.setdefault('merges', self.merges)
        eligible = allow_new and a.get('duration', 0) >= 2.4 and a.get('status') == 'ok' and a.get('context_quality', {}).get('status') == 'ok'
        known=super().identify(a,update,allow_new=False,**kwargs)
        if known.get('speaker_id') is not None or a.get('status')!='ok':return known
        pending=self._pending_match(a)
        if pending.get('speaker_id') is not None:
            if not eligible:return pending
            number=pending['speaker_id'];channel=a.get('channel_embedding')
            self.pending_voices=[v for v in self.pending_voices if v.number!=number]
            self.voices.append(Voice(number,[unit(a['embedding'])],[] if channel is None else [unit(channel)],not a.get('narrowband',False)))
            self.reserved={slot:n for slot,n in self.reserved.items() if n!=number}
            self.revision+=1
            self.enrollments.append({'speaker_id':number,'window_end_s':a.get('window_end_s'),'context_status':'ok','reserved_before_reference':True})
            return {'speaker_id':number,'speaker_status':'new'}
        if not eligible or not self.novel(a):return known
        if self._count()>=1024 or self.next_number>1000000:return {'speaker_id':None,'speaker_status':'capacity'}
        return super().identify(a,update,allow_new=True,**kwargs)

    def novel(self, a):
        if a.get('status') != 'ok':
            return False
        v = unit(a['embedding'])
        ch = unit(a['channel_embedding']) if a.get('channel_embedding') is not None else None
        scores = []
        for voice in [*self.voices,*self.pending_voices]:
            narrow = ch is not None and (a.get('narrowband', False) or not voice.fullband)
            samples = voice.channel_samples if narrow else voice.samples
            q = ch if narrow else v
            if samples:
                scores.append(max((float(q @ s) for s in samples)))
        return not scores or max(scores) < 0.45

    def reservation_novel(self, a):
        # A new native cache has no reliable slot history yet. One feature view
        # resembling a known voice is enough to defer a provisional new number;
        # long confirmed enrollment keeps its existing rule and thresholds.
        if not self.novel(a):return False
        full=unit(a['embedding'])
        channel=unit(a['channel_embedding']) if a.get('channel_embedding') is not None else None
        for voice in [*self.voices,*self.pending_voices]:
            if voice.samples and max(float(full @ sample) for sample in voice.samples)>=.45:return False
            if channel is not None and voice.channel_samples and max(float(channel @ sample) for sample in voice.channel_samples)>=.45:return False
        return True

    def probe_identify(self, a, slot, allow_new, allow_reserve, *, conservative=False):
        result=self.identify(a,True,allow_new=allow_new)
        number=result.get('speaker_id')
        if number is not None:
            previous=self.reserved.pop(slot,None)
            if result.get('speaker_status')=='reserved':self.reserved[slot]=number
            if previous is not None and previous!=number:
                self.reservation_events.append({'action':'release_slot','slot':slot,'number':previous,'matched_number':number,'audio_s':a.get('window_end_s')})
            return result
        good=a.get('status')=='ok' and a.get('context_quality',{}).get('status')=='ok' and self.novel(a)
        if allow_reserve and good and a.get('duration',0)>=1.6 and a.get('speech_s',0)>=1.6 and a['context_quality'].get('speech_s',0)>=1.6 and self._count()<1024 and self.next_number<=1000000:
            if conservative and not self.reservation_novel(a):return {**result,'reservation_ambiguous':True}
            number=self.next_number;self.next_number+=1;channel=a.get('channel_embedding')
            self.pending_voices.append(Voice(number,[unit(a['embedding'])],[] if channel is None else [unit(channel)],not a.get('narrowband',False)))
            self.reserved[slot]=number;self.revision+=1
            self.reservation_events.append({'action':'reserve','slot':slot,'number':number,'audio_s':a.get('window_end_s')})
            return {'speaker_id':number,'speaker_status':'reserved'}
        return result

    def release_reservations(self, source, stream_id):
        for key in list(self.reserved):
            if isinstance(key, tuple) and key[:2] == (source, stream_id):
                number = self.reserved.pop(key)
                self.reservation_events.append({'action': 'release_slot', 'slot': key, 'number': number, 'reason': 'stream_closed'})

    @classmethod
    def from_registry(cls, previous, merges=None):
        current = cls(previous.next_number, dict(merges or {}))
        current.scope, current.revision = (previous.scope, previous.revision)
        current.voices = [Voice(v.number, [x.copy() for x in v.samples], [x.copy() for x in v.channel_samples], v.fullband) for v in previous.voices]
        current.pending_voices = [Voice(v.number,[x.copy() for x in v.samples],[x.copy() for x in v.channel_samples],v.fullband) for v in getattr(previous,'pending_voices',[])]
        return current
