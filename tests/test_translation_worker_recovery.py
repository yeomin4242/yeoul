"""A quarantined translator must not poison the remaining live session."""
import asyncio,threading,unittest
from unittest.mock import AsyncMock
from server.translation.models import ModelPool
from server.pipeline.session import Caption,Job

class Process:
 def __init__(self,worker):self.worker=worker
 def poll(self):return -9 if self.worker.broken else None
 def wait(self,timeout):self.worker.broken=True;return -9

class Worker:
 def __init__(self,broken=False,fail_on_call=False):
  self.broken=broken;self.fail_on_call=fail_on_call;self.calls=[];self.process=Process(self)
 def call(self,payload,cancel,on_delta):
  self.calls.append(payload)
  if self.broken or self.fail_on_call:
   self.broken=True;raise RuntimeError('qwen worker is unavailable')
  on_delta({'text_delta':'확인했습니다.'});return {'type':'result','text':'확인했습니다.'}

class TranslationWorkerRecoveryTests(unittest.IsolatedAsyncioTestCase):
 def setup_pool(self,**options):
  pool=ModelPool();old=Worker(**options);new=Worker();pool.workers={'qwen':old,'qwen_asr':object()};asr=pool.workers['qwen_asr']
  async def prepare(languages):
   await asyncio.sleep(.005);pool.workers['qwen']=new
   return {'qwen':{}}
  pool._prepare=AsyncMock(side_effect=prepare)
  return pool,old,new,asr
 def job(self):return Job(Caption('system','en','ko',0),1,True,text='Please confirm.')
 async def test_existing_quarantine_recovers_once_for_concurrent_live_callers(self):
  pool,old,new,asr=self.setup_pool(broken=True)
  results=await asyncio.gather(*(pool.translate(self.job(),lambda _:None)for _ in range(3)))
  self.assertTrue(all(r['text']=='확인했습니다.'for r in results));self.assertEqual(pool._prepare.await_count,1)
  self.assertIs(pool.workers['qwen_asr'],asr);self.assertFalse(old.calls)
 async def test_worker_that_dies_after_initial_check_retries_unchanged_source(self):
  pool,old,new,_=self.setup_pool(fail_on_call=True);deltas=[]
  result=await pool.translate(self.job(),deltas.append)
  self.assertEqual(result['text'],'확인했습니다.');self.assertEqual(len(deltas),1)
  self.assertEqual(old.calls[0],new.calls[0]);self.assertEqual(pool._prepare.await_count,1)
 async def test_cancelled_job_does_not_reload_or_publish(self):
  pool,old,new,_=self.setup_pool(broken=True);job=self.job();job.cancel.set();deltas=[]
  self.assertEqual((await pool.translate(job,deltas.append))['type'],'cancelled')
  self.assertFalse(deltas);pool._prepare.assert_not_awaited()
 async def test_sigkill_must_be_reaped_before_shared_preparation_checks_the_old_worker(self):
  pool,old,new,_=self.setup_pool(broken=True)
  class Process:
   reaped=False
   def poll(self):return -9 if self.reaped else None
   def wait(self,timeout):self.reaped=True;return -9
  old.process=Process()
  async def prepare(languages):
   if old.process.poll() is None:raise RuntimeError('qwen worker has not exited')
   pool.workers['qwen']=new
  pool._prepare=AsyncMock(side_effect=prepare)
  self.assertEqual((await pool.translate(self.job(),lambda _:None))['text'],'확인했습니다.')
  self.assertTrue(old.process.reaped)
 async def test_healthy_worker_inference_error_is_not_misclassified_as_a_restart(self):
  pool,old,new,_=self.setup_pool()
  def fail(*a):raise RuntimeError('inference failed')
  old.call=fail
  with self.assertRaisesRegex(RuntimeError,'inference failed'):await pool.translate(self.job(),lambda _:None)
  pool._prepare.assert_not_awaited()

class InterruptedStreamTests(unittest.IsolatedAsyncioTestCase):
 async def test_retry_keeps_its_frozen_dialogue_context_after_a_new_question_arrives(self):
  from server.translation.models import TranslationWorkerRestarted
  from server.pipeline.session import Session
  from tests.test_server import FakeModels,until
  backend=FakeModels();jobs=[]
  async def translate(job,delta):
   jobs.append(job)
   if len(jobs)==1:
    session.translation_terms.observe('system','en','What is scallop in Korean?',110*16000)
    raise TranslationWorkerRestarted()
   return {'type':'result','text':'아, 순무.'}
  backend.translate=translate
  session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},lambda _:None);self.addAsyncCleanup(session.close)
  session.translation_terms.observe('system','en','What is turnip in Korean?',97*16000)
  c=Caption('system','en','ko',97*16000,end=100*16000,recognized_end=100*16000,source_final=True,text='Ah, suum. Different texture and flavor than Korean suum.')
  session.captions[c.identity]=c;session.schedule_translation(c,c.text,True);await until(lambda:c.locked)
  self.assertEqual(len(jobs),2);self.assertIn('순무',jobs[0].context['topic'])
  self.assertEqual(jobs[0].translation_source,jobs[1].translation_source)

 async def test_partial_response_is_retried_with_a_new_revision_and_same_deadline(self):
  from server.translation.models import TranslationWorkerRestarted
  from server.pipeline.session import Session
  from tests.test_server import FakeModels,until
  backend=FakeModels();jobs=[];events=[]
  async def translate(job,delta):
   jobs.append(job)
   if len(jobs)==1:
    delta({'text_delta':'unfinished old'});raise TranslationWorkerRestarted()
   return {'type':'result','text':'새 번역입니다.'}
  backend.translate=translate
  session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append);self.addAsyncCleanup(session.close)
  caption=Caption('system','en','ko',0);caption.text='Confirmed text.';caption.applied=2;caption.end=16000;caption.recognized_end=16000;caption.source_final=True;session.captions[caption.identity]=caption
  session.schedule_translation(caption,caption.text,True)
  await until(lambda:caption.locked)
  self.assertEqual(len(jobs),2);self.assertEqual(jobs[0].created,jobs[1].created)
  self.assertGreater(jobs[1].revision,jobs[0].revision)
  final=next(e for e in events if e['type']=='caption.final')
  self.assertEqual(final['translation'],'새 번역입니다.');self.assertEqual(final['status'],'ok')
  self.assertEqual([e['reason']for e in events if e['type']=='translation.retrying'],['worker_restart'])
