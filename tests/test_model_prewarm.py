import asyncio
import contextlib
import io
import unittest

from server.translation.model_prewarm import ModelPrewarm, parse_prewarm_languages


class ParsePrewarmTests(unittest.TestCase):
    def test_explicit_supported_languages_only(self):
        self.assertEqual(parse_prewarm_languages(''), [])
        self.assertEqual(parse_prewarm_languages(' ko, en,km '), ['ko', 'en', 'km'])
        for value in ('ko,ko', 'ko,', 'ko,unknown'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_prewarm_languages(value)


class ModelPrewarmTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_does_not_call_backend(self):
        class Backend:
            async def prepare(self, languages):
                self.fail('must not prepare')
        warm = ModelPrewarm(Backend())
        warm.start([])
        await warm.close()
        self.assertEqual(warm.status, 'disabled')
        self.assertIsNone(warm.task)

    async def test_background_model_preparation_reports_ready(self):
        started, release = asyncio.Event(), asyncio.Event()
        class Backend:
            async def prepare(self, languages):
                self.languages = languages
                started.set()
                await release.wait()
        backend = Backend()
        warm = ModelPrewarm(backend)
        warm.start(['ko', 'en'])
        self.assertEqual(warm.status, 'loading')
        await started.wait()
        self.assertEqual(backend.languages, ['ko', 'en'])
        release.set()
        await warm.task
        self.assertEqual(warm.status, 'ready')
        await warm.close()

    async def test_failed_prewarm_does_not_raise_to_server(self):
        class Backend:
            async def prepare(self, languages):
                raise OSError('model unavailable')
        warm = ModelPrewarm(Backend())
        with contextlib.redirect_stdout(io.StringIO()):
            warm.start(['ko', 'en'])
            await warm.task
        self.assertEqual(warm.status, 'failed')
        await warm.close()

    async def test_close_cancels_waiter(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        class Backend:
            async def prepare(self, languages):
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
        warm = ModelPrewarm(Backend())
        warm.start(['ko', 'en'])
        await started.wait()
        await warm.close()
        self.assertTrue(cancelled.is_set())
        self.assertTrue(warm.task.cancelled())


if __name__ == '__main__':
    unittest.main()
