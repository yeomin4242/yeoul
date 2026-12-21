"""Bounded ASR-owner waits around pool-owned, deduplicated worker recovery."""
import asyncio
from dataclasses import dataclass
import math
import json
import subprocess
import time


class ASRUnavailable(RuntimeError):
    """An active final cannot finish because its required ASR worker is unavailable."""


def is_unavailable(worker):
    if worker is None:
        return True
    process = getattr(worker, 'process', None)
    return bool(getattr(worker, 'broken', False)
                or process is not None and process.poll() is not None)


def _warm_ready(worker):
    ready = getattr(worker, 'ready', None)
    value = ready.get('warmup_s') if isinstance(ready, dict) else None
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


@dataclass
class _Repair:
    worker: object
    task: object = None
    replacement: object = None
    failed: bool = False
    awaiting_exit: bool = False


class _Owner:
    def __init__(self, job):
        self.job = job
        self.final = bool(job.final)
        self.budget = getattr(job, 'budget', None)
        self.deadline = getattr(job, 'created', time.monotonic()) + (20 if self.final else 3)
        self.request = getattr(job, 'request', None)
        self.input = self.snapshot()

    def remaining(self):
        value = self.budget.remaining() if self.budget is not None else self.deadline - time.monotonic()
        return max(0., value) if isinstance(value, (int, float)) and math.isfinite(value) else 0.

    def cancelled(self):
        return self.job.cancel.is_set()

    def stopped(self):
        return self.cancelled() or self.remaining() <= 0

    def snapshot(self):
        request = getattr(self.job, 'request', None)
        if request is not None:
            span = request.span
            return (bytes(request.audio), span.source, span.start, span.end, tuple(request.language_candidates))
        caption = self.job.caption
        return (bytes(self.job.audio), caption.source, caption.start, self.job.end,
                tuple(getattr(self.job, 'language_candidates', ())))

    def unchanged(self):
        return getattr(self.job, 'request', None) is self.request and self.snapshot() == self.input


class ASRRecovery:
    """One repair per incident; cancellation never belongs to its first waiter.

    A replacement must return a nonempty post-warmup inference result before
    another automatic recovery is allowed. This witnesses worker liveness,
    never transcript correctness. Preparation owns its own cancellation and
    prepare_gate; this controller never modifies the owner's original budget.
    """
    event_name = 'model.asr_recovery'

    def __init__(self, pool):
        self.pool = pool
        self._repairs = {}
        self._closed = False

    def _required(self, job):
        request = getattr(job, 'request', None)
        caption = request.caption if request is not None else job.caption
        selected = tuple(request.language_candidates if request is not None
                         else getattr(job, 'language_candidates', ())) or (caption.language,)
        language = selected[0] if len(selected) == 1 else caption.language
        router = getattr(self.pool, 'router', None)
        chosen = self.pool.policy.get(language)
        chosen_spec = router.engine(chosen) if (router is not None and chosen) else None
        if chosen and (chosen == 'omni' or (chosen_spec is not None and chosen_spec.kind != 'builtin')) and (
                len(selected) == 1 or getattr(caption, 'language_confirmed', False)):
            return {chosen: language}
        required = {}
        for lang in selected:
            kind = self.pool.policy.get(lang)
            if kind and kind != 'whisper':
                required.setdefault(kind, lang)
        return required

    def _prune_stable(self):
        for name, state in tuple(self._repairs.items()):
            current = self.pool.workers.get(name)
            witnesses = (state.replacement, current if current is not state.worker else None)
            if (state.task.done() and any(type(getattr(worker, 'completed_speech_calls', None)) is int
                    and worker.completed_speech_calls > 0 for worker in witnesses if worker is not None)):
                self._repairs.pop(name, None)

    async def _prepare_worker(self, name, language):
        await self.pool._prepare_shared([language], retry_joined=False)

    async def _repair(self, name, language, state):
        preparing = False
        try:
            if self._closed:return
            worker = state.worker
            if worker is not None:
                process = getattr(worker, 'process', None)
                if process is None:
                    raise ASRUnavailable('Quarantined ASR process cannot be checked')
                if process.poll() is None:
                    try:
                        await asyncio.to_thread(process.wait, timeout=1)
                    except subprocess.TimeoutExpired:
                        if process.poll() is None:
                            state.awaiting_exit = True
                            print(json.dumps({'event':self.event_name,'model':name,'phase':'exit_deferred'}),flush=True)
                            return
                if process.poll() is None:
                    raise ASRUnavailable('Quarantined ASR process has not exited')
            # Singleton selection prepares only this ASR kind, never the translator.
            if self._closed:return
            preparing = True
            print(json.dumps({'event':self.event_name,'model':name,'phase':'prepare_begin'}),flush=True)
            await self._prepare_worker(name, language)
            replacement = self.pool.workers.get(name)
            if replacement is worker or is_unavailable(replacement):
                raise ASRUnavailable('Required ASR worker was not replaced')
            state.replacement = replacement
        except BaseException as error:
            print(json.dumps({'event':self.event_name,'model':name,
                'phase':'prepare_failed'if preparing else'reap_failed','error_type':type(error).__name__}),flush=True)
            state.failed = True
            replacement = self.pool.workers.get(name)
            if replacement is not state.worker:
                state.replacement = replacement
            raise

    def _launch(self, required):
        if self._closed:
            return []
        self._prune_stable()
        pending = []
        for name, language in required.items():
            worker = self.pool.workers.get(name)
            state = self._repairs.get(name)
            if state is not None and not state.task.done():
                # _prepare publishes the new object before awaiting warmup.
                # A healthy process is not yet a completed shared repair.
                pending.append(state.task)
                continue
            if state is not None and state.awaiting_exit:
                # The bounded reap expired before any preparation was attempted.
                # Poll the original process even while its broken flag is set.
                if state.worker.process.poll() is None:
                    pending.append(state.task)
                    continue
                state.awaiting_exit = False
                if worker is not state.worker:
                    # An old deferred incident cannot restart a different generation.
                    state.failed = True
                    state.replacement = worker
                    state.task = asyncio.get_running_loop().create_future()
                    state.task.set_exception(ASRUnavailable('Deferred ASR generation was superseded'))
                    state.task.exception()
                    print(json.dumps({'event':self.event_name,'model':name,'phase':'generation_superseded'}),flush=True)
                    pending.append(state.task)
                    continue
                print(json.dumps({'event':self.event_name,'model':name,'phase':'exit_confirmed'}),flush=True)
                state.task = asyncio.create_task(self._repair(name, language, state))
                def resumed(done):
                    if not done.cancelled():done.exception()
                state.task.add_done_callback(resumed)
                pending.append(state.task)
                continue
            if state is not None and state.failed:
                # A failed warmup may leave a live, unprepared replacement.
                # Only a later completed preparation or real speech can lift
                # that latch; failed loads must never become an RPC bypass.
                if not is_unavailable(worker) and _warm_ready(worker):
                    continue
                pending.append(state.task)
                continue
            if not is_unavailable(worker):
                continue
            if state is None:
                state = _Repair(worker)
                self._repairs[name] = state
                state.task = asyncio.create_task(self._repair(name, language, state))
                # Retrieve failures even after every original owner has left.
                def finished(done):
                    if not done.cancelled():
                        done.exception()
                state.task.add_done_callback(finished)
            pending.append(state.task)
        return pending

    async def _ready(self, owner, required):
        while True:
            tasks = self._launch(required)
            for task in tasks:
                while not task.done():
                    if owner.stopped():
                        return False
                    await asyncio.sleep(min(.025, owner.remaining()))
                if task.cancelled() or task.exception() is not None:
                    return False
            if self._closed or owner.stopped():
                return False
            deferred = any(state.awaiting_exit for name,state in self._repairs.items() if name in required)
            if not deferred:
                return all(not is_unavailable(self.pool.workers.get(name)) for name in required)
            # A late exit can still recover within this original owner's budget.
            # Only poll in _launch; never repeat the blocking one-second wait.
            await asyncio.sleep(min(.025, owner.remaining()))

    @staticmethod
    def _unavailable(owner):
        if owner.cancelled():
            return {'type': 'cancelled'}
        if owner.final:
            raise ASRUnavailable('Required ASR worker is unavailable within the original deadline')
        return {'type': 'language_pending'}

    async def recognize(self, job, operation_async_factory):
        owner = _Owner(job)
        required = self._required(job)
        # Repair remains useful to the next owner even if this job already ended.
        self._launch(required)
        if not await self._ready(owner, required):
            return self._unavailable(owner)
        for attempt in range(2):
            if owner.stopped() or not owner.unchanged():
                return self._unavailable(owner)
            attempted_workers = tuple(self.pool.workers.get(name) for name in required)
            try:
                result = await operation_async_factory()
            except asyncio.CancelledError:
                self._launch(required)
                raise
            except (RuntimeError, OSError):
                # Another owner may already have replaced the failed object.
                broken = (any(is_unavailable(worker) for worker in attempted_workers)
                          or any(is_unavailable(self.pool.workers.get(name)) for name in required))
                if not broken:
                    raise
                self._launch(required)
                if attempt or not await self._ready(owner, required):
                    return self._unavailable(owner)
                continue
            broken = any(is_unavailable(self.pool.workers.get(name)) for name in required)
            self._launch(required)
            if owner.stopped() or not owner.unchanged():
                return self._unavailable(owner)
            if broken and isinstance(result, dict) and result.get('type') == 'cancelled':
                if attempt or not await self._ready(owner, required):
                    return self._unavailable(owner)
                continue
            return result
        return self._unavailable(owner)

    async def close(self):
        """Pool shutdown drains repairs, including a reap not yet in prepare_inflight."""
        self._closed = True
        tasks = tuple(state.task for state in self._repairs.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
