import json
import unittest

from server.transport.protocol import decode_request


class RequestEncodingTests(unittest.TestCase):
    def test_real_multilingual_envelope_preserves_content(self):
        request = {'op': 'save_notes', 'notes': '한국어 English Русский Tiếng Việt ខ្មែរ বাংলা 😀',
                   'options': {'enabled': True, 'offset': 0, 'unused': None}}
        self.assertEqual(decode_request(json.dumps(request)), request)
        self.assertEqual(decode_request(json.dumps(request, ensure_ascii=False).encode()), request)

    def test_nesting_boundary_and_invalid_unicode_are_bounded(self):
        self.assertIsInstance(decode_request('{"data":' + '[' * 63 + '0' + ']' * 63 + '}')['data'], list)
        for raw in ['{"data":' + '[' * 64 + '0' + ']' * 64 + '}',
                    r'{"op":"list","data":"\ud800"}', r'{"\ud800":0}', b'\xff',
                    '{"data":{"op":"a","op":"b"}}', '[]', 'null']:
            with self.subTest(raw=repr(raw)[:70]), self.assertRaises(ValueError):
                decode_request(raw)
