"""Resident worker recovery witnesses and bounded preparation shutdown."""
import asyncio,queue,threading,unittest
from unittest.mock import patch
from server.translation.models import ModelPool,ModelWorker


class RecoveryProtocolTests(unittest.TestCase):
    def test_nonempty_live_result_witness_excludes_warmup_empty_and_cancelled_responses(self):
        for warm,text,cancelled,expected in ((False,'speech',False,0),(True,'',False,0),(True,'speech',False,1),(True,'speech',True,0),(True,'啊',False,1)):
            with self.subTest(warm=warm,text=text,cancelled=cancelled):
                w=ModelWorker.__new__(ModelWorker);w.name='omni';w.serial=threading.Lock();w.counter=0;w.responses=queue.Queue();w.broken=False;w._send=lambda value:None
                w.ready={'warmup_s':1}if warm else{};w.completed_speech_calls=0
                w.responses.put({'type':'cancelled'if cancelled else'result','request_id':1,'text':text,
                                 **({'reliable':False,'decode_cap_reached':True}if text=='啊'else{})})
                w.call({},threading.Event());self.assertEqual(w.completed_speech_calls,expected)

    def test_failed_gpu_drain_stops_worker_and_never_sends_a_second_request(self):
        class Process:
            killed=False
            def kill(self):self.killed=True
            def poll(self):return -9 if self.killed else None
        w=ModelWorker.__new__(ModelWorker);w.name='omni';w.serial=threading.Lock();w.counter=0;w.responses=queue.Queue();w.broken=False;sent=[];w._send=sent.append;w.process=Process()
        w.responses.put({'type':'error','request_id':1,'worker_unusable':True})
        with self.assertRaises(RuntimeError):w.call({},threading.Event())
        self.assertTrue(w.broken);self.assertTrue(w.process.killed)
        with self.assertRaises(RuntimeError):w.call({},threading.Event())
        self.assertEqual(len(sent),1)


class PreparationShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_pool_shutdown_cancels_warmup_waiting_for_its_worker(self):
        pool=ModelPool(speech_activity='energy',speaker_tracking='legacy');pool.speaker_status='unavailable'
        created=[];sent=[]
        class Worker(ModelWorker):
            def __init__(self,name):
                self.name=name;self.serial=threading.Lock();self.serial.acquire();self.ready={};self.process=self;self.broken=False;self.counter=0
                created.append(self)
            def poll(self):return None
            def _send(self,value):sent.append(value);raise AssertionError('Cancelled warmup must not be sent')
            def close(self):
                if self.serial.locked():self.serial.release()
        preparation=None
        try:
            with patch('server.translation.models.ModelWorker',Worker):
                preparation=asyncio.create_task(pool.prepare(['ko']))
                for _ in range(200):
                    if created:break
                    await asyncio.sleep(.002)
                self.assertTrue(created)
                await asyncio.wait_for(pool.close(),1)
                with self.assertRaises(RuntimeError):await preparation
                self.assertEqual(sent,[])
        finally:
            pool.prepare_cancel.set()
            for w in created:w.close()
            await pool.close()
            if preparation is not None:await asyncio.gather(preparation,return_exceptions=True)
