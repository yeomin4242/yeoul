import unittest

from server.translation.generation_policy import prefill_step_size


class PrefillPolicyTests(unittest.TestCase):
    def test_korean_english_translation_uses_smaller_steps(self):
        for source, target in [('Korean', 'English'), ('English', 'Korean')]:
            with self.subTest(source=source, target=target):
                self.assertEqual(prefill_step_size({'language_name': source, 'target_language_name': target}), 64)

    def test_other_directions_and_non_translation_operations_keep_existing_steps(self):
        for request in [
            {'language_name': 'Khmer', 'target_language_name': 'Korean'},
            {'language_name': 'Korean', 'target_language_name': 'Khmer'},
            {'language_name': 'English', 'target_language_name': 'Bengali'},
            {'language_name': 'Russian', 'target_language_name': 'English'},
            {'op': 'question', 'live': True, 'language_name': 'Korean', 'target_language_name': 'English'},
            {'op': 'notes_revision', 'language_name': 'English', 'target_language_name': 'Korean'},
            {},
        ]:
            with self.subTest(request=request):
                self.assertEqual(prefill_step_size(request), 128)
