"""Pure async fake processes/pool; no worker process, model or GPU is started."""
import asyncio
import subprocess
import threading
import time
from types import SimpleNamespace
import unittest
import uuid

from server.asr.asr_budget import ASRBudget
from server.asr.asr_worker_recovery import ASRRecovery,ASRUnavailable,is_unavailable
from server.pipeline.caption_state import ASRRequest
from server.pipeline.session import Caption,Job


class Process:
    def __init__(self,alive=False,unreapable=False):
        self.alive=alive;self.unreapable=unreapable;self.waits=[]
    def poll(self):return None if self.alive else -9
    def wait(self,timeout):
        self.waits.append(timeout)
        if self.unreapable:raise subprocess.TimeoutExpired('fake_asr',timeout)
        self.alive=False;return -9


class Worker:
    def __init__(self,broken=False,*,alive=False,unreapable=False):
        self.broken=broken;self.process=Process(alive=alive or not broken,unreapable=unreapable)
        self.instance_id=uuid.uuid4().hex;self.completed_speech_calls=0
        self.ready={'warmup_s':.01}


class Pool:
    policy={'ko':'qwen_asr','en':'qwen_asr','ru':'qwen_asr','vi':'qwen_asr','km':'omni','bn':'omni'}
    def __init__(self,workers,*,fail=False,release=None):
        self.workers=dict(workers);self.calls=[];self.fail=fail;self.release=release;self.preparing=asyncio.Event()
    async def _prepare_shared(self,languages,*,retry_joined):
        self.calls.append((tuple(languages),retry_joined));self.preparing.set()
        if self.release is not None:await self.release.wait()
        else:await asyncio.sleep(.002)
        name=self.policy[languages[0]]
        if self.fail:
            self.workers.pop(name,None)
            raise RuntimeError('Fake load failure')
        old=self.workers.get(name)
        if old is not None and old.process.poll() is None:raise AssertionError('Replacement overlaps live process')
        self.workers[name]=Worker()


class WarmupPool(Pool):
    def __init__(self,*,fail=False):
        super().__init__({'qwen_asr':Worker(broken=True)})
        self.fail_warmup=fail;self.warmup_entered=asyncio.Event();self.warmup_release=asyncio.Event()
        self.prepare_cancel=threading.Event()
    async def _prepare_shared(self,languages,*,retry_joined):
        self.calls.append((tuple(languages),retry_joined))
        replacement=Worker();replacement.ready={};self.workers['qwen_asr']=replacement
        self.warmup_entered.set();await self.warmup_release.wait()
        if self.fail_warmup or self.prepare_cancel.is_set():raise RuntimeError('Fake warmup failed or cancelled')
        replacement.ready['warmup_s']=.02


def job(*,final=False,selected=('ko','en','ru','vi','km','bn'),seconds=.5):
    caption=Caption('system','ko','en',100,end=16100)
    j=Job(caption,1,final,audio=b'\1\0'*16000,end=16100,language_candidates=selected,
          budget=ASRBudget.start(seconds=seconds))
    j.request=ASRRequest.capture(j)
    return j


class ASRRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def controller(self,pool):
        recovery=ASRRecovery(pool);self.addAsyncCleanup(recovery.close);return recovery

    async def test_healthy_operation_does_not_prepare_or_change_budget(self):
        qwen,omni=Worker(),Worker();pool=Pool({'qwen_asr':qwen,'omni':omni,'qwen':Worker(broken=True)})
        r=await self.controller(pool);j=job();budget=j.budget;calls=[]
        async def operation():calls.append(j.request.audio);return {'type':'result','text':'정상 원문'}
        result=await r.recognize(j,operation)
        self.assertEqual(result['text'],'정상 원문');self.assertEqual(pool.calls,[])
        self.assertEqual(calls,[j.request.audio]);self.assertIs(j.budget,budget)

    async def test_concurrent_owners_share_one_singleton_asr_repair_without_translator(self):
        old=Worker(broken=True);qwen=Worker();release=asyncio.Event()
        pool=Pool({'omni':old,'qwen_asr':qwen,'qwen':Worker(broken=True)},release=release)
        r=await self.controller(pool);calls=[]
        async def operation():calls.append(True);return {'type':'result','text':'speech'}
        tasks=[asyncio.create_task(r.recognize(job(),operation))for _ in range(3)]
        await pool.preparing.wait();self.assertEqual(pool.calls,[(('km',),False)])
        release.set();results=await asyncio.gather(*tasks)
        self.assertTrue(all(x['type']=='result'for x in results));self.assertEqual(len(calls),3)
        self.assertIs(pool.workers['qwen_asr'],qwen);self.assertIsNot(pool.workers['omni'],old)

    async def test_new_healthy_object_remains_blocked_until_shared_warmup_finishes(self):
        pool=WarmupPool();r=await self.controller(pool);seen=[]
        async def operation():seen.append(True);return {'type':'result','text':'warmed output'}
        first=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        await pool.warmup_entered.wait()
        self.assertFalse(is_unavailable(pool.workers['qwen_asr']))
        self.assertNotIn('warmup_s',pool.workers['qwen_asr'].ready)
        second=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        await asyncio.sleep(.03)
        self.assertFalse(seen);self.assertFalse(second.done());self.assertEqual(len(pool.calls),1)
        pool.warmup_release.set();results=await asyncio.gather(first,second)
        self.assertTrue(all(result['type']=='result'for result in results));self.assertEqual(len(seen),2)

    async def test_failed_warmup_live_object_stays_latched_until_explicit_preparation_completes(self):
        pool=WarmupPool(fail=True);r=await self.controller(pool);seen=[]
        async def operation():
            seen.append(True);pool.workers['qwen_asr'].completed_speech_calls+=1
            return {'type':'result','text':'explicitly prepared output'}
        first=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        await pool.warmup_entered.wait();pool.warmup_release.set()
        self.assertEqual((await first)['type'],'language_pending')
        self.assertFalse(is_unavailable(pool.workers['qwen_asr']))
        for _ in range(5):self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        with self.assertRaises(ASRUnavailable):await r.recognize(job(final=True,selected=('ko',)),operation)
        self.assertFalse(seen);self.assertEqual(len(pool.calls),1)
        pool.workers['qwen_asr'].ready['warmup_s']=.02
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['text'],'explicitly prepared output')
        self.assertEqual(len(seen),1);self.assertEqual(len(pool.calls),1)

    async def test_pool_shutdown_cancelled_warmup_is_drained_without_premature_owner_rpc(self):
        pool=WarmupPool();r=await self.controller(pool);seen=[]
        async def operation():seen.append(True);return {'type':'result'}
        first=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        await pool.warmup_entered.wait()
        second=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        await asyncio.sleep(0)
        pool.prepare_cancel.set();pool.warmup_release.set()
        await asyncio.wait_for(r.close(),.1)
        results=await asyncio.gather(first,second)
        self.assertTrue(all(result['type']=='language_pending'for result in results));self.assertFalse(seen)
        self.assertNotIn('warmup_s',pool.workers['qwen_asr'].ready)

    async def test_required_models_use_frozen_selected_request_not_mutable_job(self):
        pool=Pool({'qwen_asr':Worker(),'omni':Worker(broken=True),'qwen':Worker(broken=True)})
        r=await self.controller(pool);j=job(selected=('ko',));j.language_candidates=('km','bn');j.caption.language='km'
        async def operation():return {'type':'result','text':'한국어'}
        self.assertEqual((await r.recognize(j,operation))['text'],'한국어')
        self.assertFalse(pool.calls)

    async def test_confirmed_frozen_omni_owner_does_not_wait_for_unrelated_broken_qwen_asr(self):
        for language in ('km','bn'):
            qwen=Worker(broken=True);omni=Worker()
            pool=Pool({'qwen_asr':qwen,'omni':omni});r=await self.controller(pool);j=job()
            j.caption.language=language;j.caption.language_confirmed=True
            j.request=ASRRequest.capture(j)
            # A later mutable projection cannot broaden this frozen invocation.
            j.caption.language='ko';j.caption.language_confirmed=False
            seen=[]
            async def operation():
                seen.append(pool.workers['omni'].instance_id)
                return {'type':'result','text':'owned CTC transcript','language':language}
            with self.subTest(language=language):
                result=await r.recognize(j,operation)
                self.assertEqual(result['language'],language);self.assertEqual(seen,[omni.instance_id])
                self.assertFalse(pool.calls);self.assertIs(pool.workers['qwen_asr'],qwen)

    async def test_broken_alive_is_reaped_with_one_second_bound_before_any_prepare(self):
        old=Worker(broken=True,alive=True);pool=Pool({'qwen_asr':old});r=await self.controller(pool)
        async def operation():return {'type':'result','text':'new'}
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['text'],'new')
        self.assertEqual(old.process.waits,[1]);self.assertEqual(pool.calls,[(('ko',),False)])

    async def test_unreapable_generation_stays_quarantined_and_finals_end_explicitly(self):
        old=Worker(broken=True,alive=True,unreapable=True);pool=Pool({'qwen_asr':old});r=await self.controller(pool)
        calls=[]
        async def operation():calls.append(True);raise AssertionError('No RPC while quarantined')
        for _ in range(5):self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        with self.assertRaises(ASRUnavailable):await r.recognize(job(final=True,selected=('ko',)),operation)
        self.assertFalse(calls);self.assertFalse(pool.calls);self.assertEqual(old.process.waits,[1])

    async def test_cancelled_owner_launches_shared_repair_without_retrying_or_owning_cancellation(self):
        release=asyncio.Event();pool=Pool({'qwen_asr':Worker(broken=True)},release=release);r=await self.controller(pool)
        j=job(selected=('ko',));j.cancel.set();calls=[]
        async def operation():calls.append(True);return {'type':'result'}
        self.assertEqual((await r.recognize(j,operation))['type'],'cancelled')
        await pool.preparing.wait();release.set();await r.close()
        self.assertFalse(calls);self.assertFalse(is_unavailable(pool.workers['qwen_asr']))

    async def test_cancelled_waiter_task_does_not_cancel_shared_load_for_another_owner(self):
        release=asyncio.Event();pool=Pool({'qwen_asr':Worker(broken=True)},release=release);r=await self.controller(pool)
        async def operation():return {'type':'result','text':'healthy'}
        first=asyncio.create_task(r.recognize(job(selected=('ko',)),operation));await pool.preparing.wait()
        second=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):await first
        release.set();self.assertEqual((await second)['text'],'healthy');self.assertEqual(len(pool.calls),1)

    async def test_original_deadline_expires_without_cancelling_shared_repair_or_extending_final(self):
        release=asyncio.Event();pool=Pool({'qwen_asr':Worker(broken=True)},release=release);r=await self.controller(pool)
        j=job(final=True,selected=('ko',),seconds=.01);budget=j.budget;calls=[]
        async def operation():calls.append(True);return {'type':'result'}
        with self.assertRaises(ASRUnavailable):await r.recognize(j,operation)
        self.assertIs(j.budget,budget);self.assertFalse(calls)
        release.set();await r.close();self.assertFalse(is_unavailable(pool.workers['qwen_asr']))

    async def test_failed_load_missing_worker_is_latched_instead_of_reloading_on_every_preview(self):
        pool=Pool({'qwen_asr':Worker(broken=True)},fail=True);r=await self.controller(pool);calls=[]
        async def operation():calls.append(True);return {'type':'result'}
        for _ in range(20):self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        with self.assertRaises(ASRUnavailable):await r.recognize(job(final=True,selected=('ko',)),operation)
        self.assertEqual(len(pool.calls),1);self.assertFalse(calls)

    async def test_healthy_runtime_error_is_never_swallowed_or_misclassified_as_reload(self):
        pool=Pool({'qwen_asr':Worker()});r=await self.controller(pool)
        async def operation():raise RuntimeError('ordinary inference error')
        with self.assertRaisesRegex(RuntimeError,'ordinary inference error'):
            await r.recognize(job(selected=('ko',)),operation)
        self.assertFalse(pool.calls)

    async def test_midcall_failure_retries_once_with_same_frozen_pcm_and_new_worker_identity(self):
        old=Worker();pool=Pool({'qwen_asr':old});r=await self.controller(pool);j=job(selected=('ko',));seen=[]
        async def operation():
            worker=pool.workers['qwen_asr'];seen.append((worker.instance_id,j.request.audio,j.budget))
            if worker is old:
                worker.broken=True;worker.process.alive=False;raise RuntimeError('worker exited')
            worker.completed_speech_calls+=1
            return {'type':'result','text':'new actual output','model_instance':worker.instance_id}
        result=await r.recognize(j,operation)
        self.assertEqual(len(seen),2);self.assertEqual(seen[0][1:],seen[1][1:])
        self.assertNotEqual(seen[0][0],seen[1][0]);self.assertEqual(result['model_instance'],seen[1][0])
        self.assertEqual(pool.calls,[(('ko',),False)])

    async def test_second_failure_before_normal_speech_does_not_spin_through_replacements(self):
        pool=Pool({'qwen_asr':Worker()});r=await self.controller(pool);seen=[]
        async def operation():
            worker=pool.workers['qwen_asr'];seen.append(worker.instance_id)
            worker.broken=True;worker.process.alive=False;raise RuntimeError('worker exited')
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        self.assertEqual(len(seen),2);self.assertEqual(len(pool.calls),1)
        for _ in range(4):self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        with self.assertRaises(ASRUnavailable):await r.recognize(job(final=True,selected=('ko',)),operation)
        self.assertEqual(len(seen),2);self.assertEqual(len(pool.calls),1)

    async def test_late_old_worker_failure_retries_the_already_replaced_instance_without_another_load(self):
        old,new=Worker(),Worker();pool=Pool({'qwen_asr':old});r=await self.controller(pool);seen=[]
        async def operation():
            current=pool.workers['qwen_asr'];seen.append(current.instance_id)
            if current is old:
                old.broken=True;old.process.alive=False
                pool.workers['qwen_asr']=new
                raise RuntimeError('late failure from replaced worker')
            current.completed_speech_calls+=1
            return {'type':'result','text':'fresh worker','model_instance':current.instance_id}
        result=await r.recognize(job(selected=('ko',)),operation)
        self.assertEqual(seen,[old.instance_id,new.instance_id])
        self.assertEqual(result['model_instance'],new.instance_id);self.assertFalse(pool.calls)

    async def test_explicit_new_generation_with_normal_speech_clears_an_old_failed_load_latch(self):
        pool=Pool({'qwen_asr':Worker(broken=True)},fail=True);r=await self.controller(pool)
        async def operation():
            pool.workers['qwen_asr'].completed_speech_calls+=1
            return {'type':'result','text':'normal speech'}
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        pool.fail=False;manual=Worker();pool.workers['qwen_asr']=manual
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'result')
        manual.broken=True;manual.process.alive=False
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'result')
        self.assertEqual(len(pool.calls),2)

    async def test_raw_nonempty_result_cannot_substitute_for_server_normal_speech_counter(self):
        pool=Pool({'qwen_asr':Worker(broken=True)});r=await self.controller(pool)
        async def operation():return {'type':'result','text':'nonempty is not the trusted counter'}
        await r.recognize(job(selected=('ko',)),operation)
        worker=pool.workers['qwen_asr'];worker.broken=True;worker.process.alive=False
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
        self.assertEqual(len(pool.calls),1)

    async def test_thread_cancel_event_retires_waiter_promptly_but_not_shared_repair(self):
        release=asyncio.Event();pool=Pool({'qwen_asr':Worker(broken=True)},release=release);r=await self.controller(pool)
        j=job(selected=('ko',))
        async def operation():return {'type':'result','text':'new worker'}
        first=asyncio.create_task(r.recognize(j,operation));await pool.preparing.wait();j.cancel.set()
        self.assertEqual((await asyncio.wait_for(first,.1))['type'],'cancelled')
        self.assertFalse(r._repairs['qwen_asr'].task.done())
        second=asyncio.create_task(r.recognize(job(selected=('ko',)),operation))
        release.set();self.assertEqual((await second)['text'],'new worker');self.assertEqual(len(pool.calls),1)
    async def test_real_normal_speech_counter_allows_later_independent_incident(self):
        old=Worker(broken=True);pool=Pool({'qwen_asr':old});r=await self.controller(pool)
        async def operation():
            pool.workers['qwen_asr'].completed_speech_calls+=1
            return {'type':'result','text':'normal speech'}
        await r.recognize(job(selected=('ko',)),operation)
        replacement=pool.workers['qwen_asr'];replacement.broken=True;replacement.process.alive=False
        await r.recognize(job(selected=('ko',)),operation)
        self.assertEqual(len(pool.calls),2);self.assertIsNot(pool.workers['qwen_asr'],replacement)

    async def test_aborted_cancelled_operation_still_repairs_but_never_retries_expired_owner(self):
        pool=Pool({'qwen_asr':Worker()});r=await self.controller(pool);j=job(selected=('ko',));seen=[]
        async def operation():
            seen.append(True);worker=pool.workers['qwen_asr'];worker.broken=True;worker.process.alive=False
            j.cancel.set();return {'type':'cancelled','worker_aborted':True}
        self.assertEqual((await r.recognize(j,operation))['type'],'cancelled')
        # Confirm repair started before shutdown; close must block unstarted loads.
        await asyncio.wait_for(pool.preparing.wait(),.2)
        await r.close();self.assertEqual(len(seen),1);self.assertEqual(len(pool.calls),1)

    async def test_changed_request_audio_after_failure_cannot_be_retried(self):
        pool=Pool({'qwen_asr':Worker()});r=await self.controller(pool);j=job(selected=('ko',));seen=[]
        async def operation():
            from dataclasses import replace
            seen.append(True);worker=pool.workers['qwen_asr'];worker.broken=True;worker.process.alive=False
            j.request=replace(j.request,audio=b'\2\0'*16000)
            raise RuntimeError('worker exited')
        self.assertEqual((await r.recognize(j,operation))['type'],'language_pending');self.assertEqual(len(seen),1)

    async def test_shutdown_drains_repair_started_after_owner_cancel_before_closing_workers(self):
        release=asyncio.Event();pool=Pool({'qwen_asr':Worker(broken=True)},release=release);r=await self.controller(pool)
        j=job(selected=('ko',));j.cancel.set()
        async def operation():raise AssertionError('closed owner never infers')
        await r.recognize(j,operation);await pool.preparing.wait()
        closing=asyncio.create_task(r.close());await asyncio.sleep(0);self.assertFalse(closing.done())
        release.set();await closing
        self.assertEqual(len(pool.calls),1)
        self.assertEqual((await r.recognize(job(selected=('ko',)),operation))['type'],'language_pending')
