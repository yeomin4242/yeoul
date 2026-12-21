import asyncio,unittest
from server.translation.models import ModelPool

class SharedPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool=ModelPool(speech_activity='energy',speaker_tracking='legacy')
        self.started=asyncio.Event();self.release=asyncio.Event();self.calls=[]
        async def fake(languages):
            self.calls.append(tuple(languages));self.started.set();await self.release.wait();return {'ready':tuple(languages)}
        self.pool._prepare=fake
    async def asyncTearDown(self):
        self.release.set();await self.pool.close()
    async def test_same_languages_share_and_cancelled_waiter_does_not_cancel_model(self):
        a=asyncio.create_task(self.pool.prepare(['ko','en']));await self.started.wait()
        b=asyncio.create_task(self.pool.prepare(['en','ko']));await asyncio.sleep(0)
        a.cancel()
        with self.assertRaises(asyncio.CancelledError):await a
        self.release.set();self.assertEqual((await b)['ready'],('en','ko'));self.assertEqual(self.calls,[('en','ko')])
    async def test_different_language_sets_are_not_coalesced(self):
        self.pool.policy['km']='omni'
        a=asyncio.create_task(self.pool.prepare(['ko','en']));await self.started.wait()
        b=asyncio.create_task(self.pool.prepare(['ko','km']));await asyncio.sleep(0)
        self.release.set();await asyncio.gather(a,b);self.assertEqual(self.calls,[('en','ko'),('km','ko')])
    async def test_failure_removed_so_retry_can_start(self):
        count=0
        async def flaky(languages):
            nonlocal count
            count+=1
            if count==1:raise RuntimeError('fixture')
            return {'ready':True}
        self.pool._prepare=flaky
        with self.assertRaises(RuntimeError):await self.pool.prepare(['ko','en'])
        await asyncio.sleep(0);self.assertTrue((await self.pool.prepare(['ko','en']))['ready']);self.assertEqual(count,2)
    async def test_close_waits_for_started_shared_prepare(self):
        waiter=asyncio.create_task(self.pool.prepare(['ko','en']));await self.started.wait();waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):await waiter
        closing=asyncio.create_task(self.pool.close());await asyncio.sleep(.02);self.assertFalse(closing.done())
        self.release.set();await closing;self.assertFalse(self.pool.prepare_inflight)
    async def test_joiner_retries_once_when_shared_load_fails(self):
        count=0
        async def flaky(languages):
            nonlocal count
            count+=1
            if count==1:
                self.started.set();await self.release.wait();raise RuntimeError('first load failed')
            return {'ready':True}
        self.pool._prepare=flaky
        first=asyncio.create_task(self.pool.prepare(['ko','en']));await self.started.wait()
        second=asyncio.create_task(self.pool.prepare(['ko','en']));await asyncio.sleep(0)
        self.release.set()
        with self.assertRaises(RuntimeError):await first
        self.assertTrue((await second)['ready']);self.assertEqual(count,2)
    async def test_same_required_models_share_despite_different_languages(self):
        a=asyncio.create_task(self.pool.prepare(['ko','en']));await self.started.wait()
        b=asyncio.create_task(self.pool.prepare(['ko','en','vi']));await asyncio.sleep(0)
        self.release.set();await asyncio.gather(a,b)
        self.assertEqual(self.calls,[('en','ko')])
