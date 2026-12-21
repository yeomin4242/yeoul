import unittest
import numpy as np
from server.speakers.pending_slot_evidence import PendingSlotEvidence
from server.speakers.speaker_tracking import SpeakerTracker
from server.speakers.tracking_registry import TrackingRegistry
from server.speakers.speakers import Voice


class Detector:
    def classify(self, raw):
        return True, True


class QualityRuntime:
    def run(self, names, payload):
        result = np.zeros((1, 589, 7), np.float32)
        result[:, :, 1] = 1
        return [result]


class Encoder:
    quality = type('Quality', (), {'session': QualityRuntime()})()

    def __init__(self, unusable=False):
        self.unusable = unusable

    def encode(self, raw, check_turns=False):
        pcm = np.frombuffer(raw, dtype='<i2')
        if pcm.mean() < 0 and self.unusable:
            return {'status': 'insufficient', 'speech_s': 0.}
        query = ([.2, .55, np.sqrt(.6575)] if pcm.mean() < 0 else [1., 0., 0.])
        vector = np.array(query, np.float32)
        return dict(status='ok', embedding=vector, channel_embedding=vector.copy(),
                    narrowband=False, duration=len(pcm)/16000,
                    speech_s=len(pcm)/16000-.02)


def play(next_value=-1000, unusable=False):
    registry = TrackingRegistry()
    registry.voices = [Voice(1, [np.array([0., 1., 0.])], [np.array([0., 1., 0.])])]
    registry.next_number = 2
    tracker = SpeakerTracker('system', 'slot-regression', Encoder(unusable), Detector(), registry=registry)
    rows = []
    frame = 0
    for phase, value, repeats in [('known', 1000, 5), ('quiet', 0, 3), ('next', next_value, 12)]:
        for index in range(repeats):
            raw = np.full(6400, value, dtype='<i2').tobytes()
            tracker.append_audio(raw, frame*160)
            active = np.zeros((40, 8), bool)
            if value:
                active[:, 0] = True
            point = tracker.consume('slot-regression', frame, active, active, (frame+40)*160)
            frame += 40
            rows.append((phase, (index+1)*.4, point['speaker_id']))
    tracker.finish()
    return rows, tracker


class PendingSlotTrackerTests(unittest.TestCase):
    def test_different_ambiguous_voice_cannot_keep_an_excluded_pending_slot_number(self):
        rows, _ = play()
        self.assertIn(2, [number for phase, _, number in rows if phase == 'known'])
        late = [number for phase, elapsed, number in rows if phase == 'next' and elapsed >= 2.88]
        self.assertTrue(late)
        self.assertTrue(all(number is None for number in late), late)

    def test_same_voice_return_retains_its_number(self):
        rows, _ = play(next_value=1500)
        late = [number for phase, elapsed, number in rows if phase == 'next' and elapsed >= 2.88]
        self.assertTrue(all(number == 2 for number in late), late)

    def test_unusable_features_do_not_disconfirm_a_voice(self):
        rows, _ = play(unusable=True)
        late = [number for phase, elapsed, number in rows if phase == 'next' and elapsed >= 2.88]
        self.assertTrue(all(number == 2 for number in late), late)

    def test_close_clears_metadata_and_audio(self):
        _, tracker = play()
        self.assertFalse(tracker._pending_slot_evidence._state)
        self.assertEqual(tracker.retained_audio_samples, 0)


class PendingSlotEvidenceTests(unittest.TestCase):
    def fixture(self):
        tracker = SpeakerTracker('system', 'policy', Encoder(), Detector(), registry=TrackingRegistry())
        tracker.registry.pending_voices = [Voice(1, [np.array([1., 0.])], [np.array([1., 0.])])]
        tracker.registry.next_number = 2
        tracker.current = dict(start=0., slot=0, speaker_id=1, speaker_status='tracked', provisional=True)
        tracker.bindings[0] = dict(speaker_id=1, observed_s=0.)
        tracker.slot_members[0] = {1}
        return tracker, PendingSlotEvidence()

    def analysis(self):
        return dict(status='ok', duration=3., speech_s=2.,
                    embedding=np.array([.2, np.sqrt(.96)]),
                    channel_embedding=np.array([.2, np.sqrt(.96)]),
                    context_quality=dict(status='ok', speech_s=2.))

    def observe(self, evidence, tracker, end, *, analysis=None, number=None, length=3.):
        evidence.observe(tracker, end, length,
                         (analysis or self.analysis(), dict(speaker_id=number)))

    def test_two_fresh_long_observations_required(self):
        tracker, evidence = self.fixture()
        for end in [200, 200, 223]:
            self.observe(evidence, tracker, end)
            self.assertFalse(evidence.suppress(tracker, end))
        self.observe(evidence, tracker, 224)
        self.assertFalse(evidence.suppress(tracker, 223))
        self.assertTrue(evidence.suppress(tracker, 224))
        self.assertIsNone(tracker.current['speaker_id'])

    def test_confirmed_reference_and_current_confirmed_id_are_preserved(self):
        for confirmed_gallery in [False, True]:
            tracker, evidence = self.fixture()
            if confirmed_gallery:
                tracker.registry.voices = tracker.registry.pending_voices
                tracker.registry.pending_voices = []
            else:
                tracker.current['provisional'] = False
            for end in [200, 240]:
                self.observe(evidence, tracker, end)
            self.assertFalse(evidence.suppress(tracker, 240))
            self.assertEqual(tracker.current['speaker_id'], 1)

    def test_any_direct_match_in_current_episode_is_protected_after_three_seconds(self):
        tracker, evidence = self.fixture()
        self.observe(evidence, tracker, 100, number=1, length=1.)
        for end in [500, 540]:
            self.observe(evidence, tracker, end)
        self.assertFalse(evidence.suppress(tracker, 540))

    def test_direct_match_clears_an_existing_rejection(self):
        tracker, evidence = self.fixture()
        for end in [200, 240]:
            self.observe(evidence, tracker, end)
        self.assertTrue(evidence.suppress(tracker, 240))
        self.observe(evidence, tracker, 250, number=1, length=1.6)
        tracker.current.update(speaker_id=1, provisional=True)
        self.assertFalse(evidence.suppress(tracker, 250))

    def test_ambiguous_original_strong_channel_missing_channel_and_resampling_are_preserved(self):
        patches = [dict(embedding=np.array([.5, np.sqrt(.75)])),
                   dict(channel_embedding=np.array([.8, .6])),
                   dict(channel_embedding=None), dict(narrowband_resampled=True)]
        for patch in patches:
            tracker, evidence = self.fixture()
            analysis = self.analysis()
            analysis.update(patch)
            for end in [200, 240]:
                self.observe(evidence, tracker, end, analysis=analysis)
            self.assertFalse(evidence.suppress(tracker, 240), patch.keys())

    def test_narrow_pending_reference_is_preserved(self):
        tracker, evidence = self.fixture()
        tracker.registry.pending_voices[0].fullband = False
        for end in [200, 240]:
            self.observe(evidence, tracker, end)
        self.assertFalse(evidence.suppress(tracker, 240))

    def test_bad_context_insufficient_speech_or_short_window_is_not_negative_evidence(self):
        patches = [dict(status='mixed'), dict(speech_s=1.59),
                   dict(context_quality=dict(status='mixed', speech_s=2.)),
                   dict(context_quality=dict(status='ok', speech_s=1.59))]
        for patch in patches:
            tracker, evidence = self.fixture()
            analysis = self.analysis()
            analysis.update(patch)
            for end in [200, 240]:
                self.observe(evidence, tracker, end, analysis=analysis)
            self.assertFalse(evidence.suppress(tracker, 240))
        tracker, evidence = self.fixture()
        for end in [200, 240]:
            self.observe(evidence, tracker, end, length=1.6)
        self.assertFalse(evidence.suppress(tracker, 240))

    def test_scope_episode_merge_and_reference_changes_invalidate_prior_rejection(self):
        for change in ['scope', 'episode', 'merge', 'reference']:
            tracker, evidence = self.fixture()
            for end in [200, 240]:
                self.observe(evidence, tracker, end)
            if change == 'scope':
                tracker.registry.scope = 'different-meeting'
            elif change == 'episode':
                tracker.current['start'] = 2.5
            elif change == 'merge':
                tracker.registry.merges = {'2': 1}
            else:
                tracker.registry.pending_voices[0].samples = [np.array([.99, .1])]
            self.assertFalse(evidence.suppress(tracker, 250), change)

    def test_mixed_speech_is_not_reclassified_as_simple_uncertainty(self):
        tracker, evidence = self.fixture()
        for end in [200, 240]:
            self.observe(evidence, tracker, end)
        tracker.current.update(speaker_id=None, speaker_status='mixed', provisional=False)
        self.assertFalse(evidence.suppress(tracker, 240))
        self.assertEqual(tracker.current['speaker_status'], 'mixed')


class PendingSlotCaptionTests(unittest.TestCase):
    def test_retiring_a_wrong_live_guess_preserves_the_previous_locked_caption(self):
        from types import SimpleNamespace
        from server.pipeline.session import Caption
        from server.speakers.native_session_speakers import NativeSessionSpeakers
        registry = TrackingRegistry()
        registry.voices = [Voice(1, [np.array([0., 1., 0.])], [np.array([0., 1., 0.])])]
        registry.next_number = 2
        updates = []
        session = SimpleNamespace(sources={'system': None}, captions={}, speakers=registry,
                                  annotations={'merges': {}}, closed=False, paused=False,
                                  stopping=False, event=lambda kind, *args, **kwargs:
                                  updates.append((kind, args[0].speaker_id if args else None)))
        bridge = NativeSessionSpeakers(session, lambda *args: None)
        tracker = SpeakerTracker('system', 'caption-guard', Encoder(), Detector(), registry=registry,
                                 on_region=lambda event: bridge.observe(dict(event, type='speaker.region',
                                     source='system', stream_id='caption-guard', start_sample=round(event['start']*16000),
                                     end_sample=round(event['end']*16000), input_through_sample=round(event['end']*16000), origin_sample=0)),
                                 on_activity=lambda event: bridge.observe(dict(event, type='speaker.activity')))
        locked = current = None
        frame = 0
        for phase, value, repeats in [('known', 1000, 5), ('quiet', 0, 3), ('next', -1000, 12)]:
            for _ in range(repeats):
                if phase == 'next' and current is None:
                    self.assertEqual(locked.speaker_id, 2)
                    current = Caption('system', 'en', 'ko', frame*160)
                    session.captions[current.identity] = current
                if current is not None:
                    current.end = (frame+40)*160
                tracker.append_audio(np.full(6400, value, dtype='<i2').tobytes(), frame*160)
                active = np.zeros((40, 8), bool)
                if value:
                    active[:, 0] = True
                tracker.consume('caption-guard', frame, active, active, (frame+40)*160)
                frame += 40
            if phase == 'known':
                locked = Caption('system', 'en', 'ko', 0, end=frame*160,
                                 speaker_id=tracker.current['speaker_id'], locked=True)
                session.captions[locked.identity] = locked
        tracker.finish()
        self.assertIsNone(current.speaker_id)
        self.assertEqual(locked.speaker_id, 2)
        self.assertIn(('speaker.updated', None), updates)


class PendingSlotResurrectionTests(unittest.TestCase):
    fixture = PendingSlotEvidenceTests.fixture
    analysis = PendingSlotEvidenceTests.analysis
    observe = PendingSlotEvidenceTests.observe
    def test_ambiguous_probe_cannot_revive_a_disconfirmed_guess(self):
        tracker, evidence = self.fixture()
        for end in [200, 240]:
            self.observe(evidence, tracker, end)
        self.assertTrue(evidence.suppress(tracker, 240))
        gray = self.analysis()
        gray['embedding'] = np.array([.5, np.sqrt(.75)])
        self.observe(evidence, tracker, 280, analysis=gray)
        self.assertTrue(evidence.suppress(tracker, 280))
        self.assertIsNone(tracker.current['speaker_id'])

    def test_ambiguous_probe_resets_only_incomplete_negative_evidence(self):
        tracker, evidence = self.fixture()
        self.observe(evidence, tracker, 200)
        gray = self.analysis()
        gray['embedding'] = np.array([.5, np.sqrt(.75)])
        self.observe(evidence, tracker, 240, analysis=gray)
        self.observe(evidence, tracker, 280)
        self.assertFalse(evidence.suppress(tracker, 280))
        self.assertEqual(tracker.current['speaker_id'], 1)
