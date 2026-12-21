"""Production coroutine/thread cancellation adapter, without GPU or model loading."""
import asyncio
import threading
import unittest
from server.translation.models import ModelPool

class SummaryAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_question_cancellation_drains_worker_before_reuse(self):
        entered,cancelled,release=threading.Event(),threading.Event(),threading.Event()
        class Worker:
            def call(self,payload,cancel):
                self.payload=payload;entered.set()
                if not cancel.wait(2):raise AssertionError('Question cancellation was not forwarded')
                cancelled.set();release.wait(2);return {'type':'cancelled'}
        worker=Worker();pool=ModelPool();pool.workers={'qwen':worker}
        task=asyncio.create_task(pool.question([{'id':'E000001','text':'evidence'}],'Why?','answer','ko',[]))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait,1));task.cancel();self.assertTrue(await asyncio.to_thread(cancelled.wait,1));self.assertFalse(task.done());self.assertEqual(worker.payload['op'],'question')
        finally:release.set()
        with self.assertRaises(asyncio.CancelledError):await task
    async def test_cancel_signals_worker_and_waits_for_ack_before_reuse(self):
        entered, saw_cancel, acknowledge = threading.Event(), threading.Event(), threading.Event()
        class Worker:
            def call(self, payload, cancel):
                if payload['text'] == 'next':
                    return {'type':'result','text':'next complete'}
                entered.set()
                if not cancel.wait(2):
                    raise AssertionError('Cancellation was not forwarded to model worker')
                saw_cancel.set()
                if not acknowledge.wait(2):
                    raise AssertionError('Test acknowledgement timeout')
                return {'type':'cancelled'}
        pool = ModelPool()
        pool.workers = {'qwen':Worker()}
        task = asyncio.create_task(pool.summarize('first', 'final'))
        self.assertTrue(await asyncio.to_thread(entered.wait, 1))
        task.cancel()
        try:
            self.assertTrue(await asyncio.to_thread(saw_cancel.wait, 1))
            await asyncio.sleep(.02)
            self.assertFalse(task.done(), 'Cancellation must drain terminal worker response')
        finally:
            acknowledge.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await pool.summarize('next','final'))['text'], 'next complete')

if __name__ == '__main__':
    unittest.main()
