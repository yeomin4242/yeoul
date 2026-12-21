"""Disconfirm only unverified native-slot guesses using existing acoustic probes.

Confirmed meeting references and direct matches within the current episode are
protected. No extra inference, PCM storage, or retained embedding is introduced.
"""
from server.storage.annotations import speaker_root
from .speakers import unit


class PendingSlotEvidence:
    def __init__(self):
        self._state = {}

    @staticmethod
    def _direct_stamp(tracker, number):
        current, gallery = tracker.current, tracker.registry
        if current is None:
            return None
        return (gallery.scope, current['start'], current['slot'],
                speaker_root(number, gallery.merges), tuple(sorted(gallery.merges.items())))

    @staticmethod
    def _reference_stamp(tracker, number):
        current, gallery = tracker.current, tracker.registry
        if current is None:
            return None
        root = speaker_root(number, gallery.merges)
        references = [
            (voice.number, voice.fullband, tuple(id(v) for v in voice.samples),
             tuple(id(v) for v in voice.channel_samples))
            for voice in [*gallery.voices, *gallery.pending_voices]
            if speaker_root(voice.number, gallery.merges) == root
        ]
        if not references:
            return None
        return (gallery.scope, current['start'], current['slot'], number,
                tuple(sorted(gallery.merges.items())), tuple(references))

    @staticmethod
    def _excludes_pending_reference(tracker, analysis, number):
        gallery = tracker.registry
        root = speaker_root(number, gallery.merges)
        if analysis.get('narrowband_resampled', False) or any(
            speaker_root(voice.number, gallery.merges) == root for voice in gallery.voices
        ):
            return False
        references = [voice for voice in gallery.pending_voices
                      if speaker_root(voice.number, gallery.merges) == root]
        if (not references or not all(voice.fullband for voice in references)
                or analysis.get('embedding') is None or analysis.get('channel_embedding') is None):
            return False
        original = unit(analysis['embedding'])
        channel = unit(analysis['channel_embedding'])
        originals = [value for voice in references for value in voice.samples]
        channels = [value for voice in references for value in voice.channel_samples]
        # Reuse the registry's original novelty floor and strong channel match.
        return (bool(originals and channels)
                and all(float(original @ value) < .45 for value in originals)
                and all(float(channel @ value) < .72 for value in channels))

    def observe(self, tracker, end, length, result):
        if tracker.current is None or result is None:
            return
        analysis, identity = result
        number = identity.get('speaker_id')
        if number is not None:
            key = self._reference_stamp(tracker, number)
            self._state['direct'] = self._direct_stamp(tracker, number)
            if key is not None:
                self._state['positive'] = (key, end)
                self._state.pop('negative', None)
            return
        if length != 3.0:
            return
        binding = tracker.bindings.get(tracker.current['slot'])
        number = binding.get('speaker_id') if binding else None
        context = analysis.get('context_quality', {})
        if (number is None or analysis.get('status') != 'ok'
                or analysis.get('duration', 0) < 1.6 or analysis.get('speech_s', 0) < 1.6
                or context.get('status') != 'ok' or context.get('speech_s', 0) < 1.6):
            return
        key = self._reference_stamp(tracker, number)
        if key is None:
            return
        if self._state.get('direct') == self._direct_stamp(tracker, number):
            self._state.pop('negative', None)
            return
        if not self._excludes_pending_reference(tracker, analysis, number):
            negative = self._state.get('negative')
            # An ambiguous lookup cannot rehabilitate a disconfirmed slot guess.
            # A direct match or a new episode/reference can establish it again.
            if not negative or negative['count'] < 2:
                self._state.pop('negative', None)
            return
        first = max(0, end - 300, round(tracker.current['start'] * 100) - 20)
        positive = self._state.get('positive')
        if positive and positive[0] == key and positive[1] >= first:
            return
        negative = self._state.get('negative')
        if negative is None or negative['key'] != key:
            self._state['negative'] = dict(key=key, end=end, count=1)
        elif end - negative['end'] >= 24:
            negative.update(end=end, count=min(2, negative['count'] + 1))

    def suppress(self, tracker, end):
        current = tracker.current
        binding = tracker.bindings.get(current['slot']) if current else None
        negative = self._state.get('negative')
        if (current and current.get('speaker_status') != 'mixed'
                and binding and negative and negative['count'] >= 2
                and negative['end'] <= end
                and self._reference_stamp(tracker, binding['speaker_id']) == negative['key']
                and (current.get('speaker_id') is None or current.get('provisional', False))):
            current.update(speaker_id=None, speaker_status='uncertain', provisional=False)
            return True
        return False

    def clear(self):
        self._state.clear()
