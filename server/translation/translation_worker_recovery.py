"""Pool-owned translator repair; a caller never owns the shared outage clock."""
from server.asr.asr_worker_recovery import ASRRecovery


class TranslationUnavailable(RuntimeError):
    pass


class _Owner:
    def __init__(self, pool, job):
        self.pool, self.job = pool, job

    def remaining(self):
        return max(0., self.pool.translation_budget.remaining(self.job.created))

    def stopped(self):
        return self.job.cancel.is_set() or self.remaining() <= 0


class TranslationRecovery(ASRRecovery):
    """Reuse the tested reap/prepare incident state machine, not ASR inference.

    A late process exit is deferred, not a failed model load. Each original
    generation has one shared repair; original source/deadlines remain owned
    by callers. Only the repair controls the bounded recovery allowance.
    """
    event_name = 'model.translation_recovery'

    def __init__(self, pool):
        super().__init__(pool)
        self._outages = {}

    async def _prepare_worker(self, name, language):
        # Empty languages prepares the translator alone, preserving ASR/VAD.
        await self.pool.prepare([])
        await self.pool.restore_translation_public_warmup()

    def _end_outage(self, state):
        entry = self._outages.pop(id(state), None)
        if entry is not None:
            self.pool.translation_budget.end(entry[1])

    async def _repair(self, name, language, state):
        if id(state) not in self._outages:
            self._outages[id(state)] = (state, self.pool.translation_budget.begin())
        try:
            await super()._repair(name, language, state)
        finally:
            if not state.awaiting_exit:
                self._end_outage(state)

    def _launch(self, required):
        tasks = super()._launch(required)
        for state, _ in tuple(self._outages.values()):
            if state.task.done() and not state.awaiting_exit:
                self._end_outage(state)
        return tasks

    async def ready(self, job):
        owner = _Owner(self.pool, job)
        required = {'qwen': None}
        self._launch(required)
        if await self._ready(owner, required):
            return True
        if owner.remaining() <= 0 and not job.cancel.is_set():
            job.reason = 'translation_deadline'
            job.cancel.set()
        if self._closed or owner.stopped():
            return False
        raise TranslationUnavailable('Translator recovery did not complete')

    async def close(self):
        await super().close()
        for state, _ in tuple(self._outages.values()):
            self._end_outage(state)
