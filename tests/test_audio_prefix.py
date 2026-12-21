"""PCM identity and legacy explicit endpoints, without loading a worker model."""
import ast
import copy
from pathlib import Path
import unittest

import numpy as np

from server.asr.audio_prefix import MISSING_ENDPOINT, prefix_frame_count
from server.workers.base import slice_waveform as worker_prefix


class AudioPrefixTests(unittest.TestCase):
    def test_every_valid_full_pcm_length_is_preserved_as_an_exact_integer(self):
        for frames in range(1, 320001):
            actual = prefix_frame_count(frames)
            self.assertIs(type(actual), int)
            self.assertEqual(actual, frames)

    def test_known_float_loss_and_probe_lengths_keep_the_last_pcm_sample(self):
        for frames in (32001, 257280, 259840, 128640, 129920, 37760, 30080, 33920):
            waveform = np.zeros(frames, dtype=np.float32)
            waveform[-1] = .75
            kept = waveform[:prefix_frame_count(frames, MISSING_ENDPOINT)]
            with self.subTest(frames=frames):
                self.assertEqual(len(kept), frames)
                self.assertEqual(kept[-1], .75)

    def test_explicit_seconds_preserve_floor_conversion_and_existing_schema(self):
        cases = ((.08001, 1280), (.12, 1920), (.36, 5760), (1.5, 24000),
                 ('1.5', 24000), (True, 16000), (32001 / 16000, 32000),
                 (32001 / 16000 + .000001, 32001))
        for endpoint, expected in cases:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(prefix_frame_count(32001, endpoint), expected)

    def test_explicit_invalid_nonfinite_out_of_range_and_subsample_endpoints_fail(self):
        for endpoint in (False, 0, -1, float('nan'), float('inf'), -float('inf'),
                         'nan', 'invalid', 3, 32001 / 16000 + .00002, 1e-12):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                prefix_frame_count(32001, endpoint)
        for endpoint in (None, [], {}):
            with self.subTest(endpoint=endpoint), self.assertRaises(TypeError):
                prefix_frame_count(32001, endpoint)

    def test_total_frames_requires_positive_integer_and_missing_is_distinct_from_none(self):
        for frames in (True, False, 0, -1, 32001., '32001', None):
            with self.subTest(frames=frames), self.assertRaises(ValueError):
                prefix_frame_count(frames)
        self.assertEqual(prefix_frame_count(32001, MISSING_ENDPOINT), 32001)
        with self.assertRaises(TypeError):
            prefix_frame_count(32001, None)

    def test_real_worker_slice_preserves_default_pcm_and_reports_its_actual_length(self):
        waveform = np.zeros(32001, dtype=np.float32)
        waveform[-1] = .75
        kept, extra = worker_prefix(waveform, {})
        np.testing.assert_array_equal(kept, waveform)
        self.assertEqual(kept[-1], .75)
        self.assertEqual(extra, {'audio_prefix_s': 32001 / 16000, 'audio_prefix_frames': 32001})

    def test_real_worker_explicit_prefix_crops_audio_rather_than_overriding_metadata(self):
        waveform = np.arange(32001, dtype=np.float32)
        kept, extra = worker_prefix(waveform, {'audio_end_s': 1.5})
        np.testing.assert_array_equal(kept, waveform[:24000])
        self.assertEqual(extra, {'audio_prefix_s': 1.5, 'audio_prefix_frames': 24000})
        with self.assertRaises(TypeError):
            worker_prefix(waveform, {'audio_end_s': None})
