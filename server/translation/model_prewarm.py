"""Optional, local-only model preparation before the first meeting."""
import asyncio
import json

from server.asr.language_policy import selection


def parse_prewarm_languages(value):
    if not value:
        return []
    languages = [item.strip() for item in value.split(',')]
    selection(languages)
    return languages


class ModelPrewarm:
    def __init__(self, backend):
        self.backend = backend
        self.status = 'disabled'
        self.task = None

    def start(self, languages, *, transcription_only=False):
        if not languages:
            return
        if self.task is not None:
            raise RuntimeError('Model prewarm already started')
        self.status = 'loading'
        self.task = asyncio.create_task(self._run(tuple(languages), transcription_only=bool(transcription_only)))

    async def _run(self, languages, *, transcription_only=False):
        try:
            # ModelPool shares its in-flight work with a simultaneous meeting.
            # No captions, audio, meeting context, or translation cache are made.
            if transcription_only:
                await self.backend.prepare(list(languages), transcription_only=True)
            else:
                await self.backend.prepare(list(languages))
            self.status = 'ready'
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.status = 'failed'
            print(json.dumps({'event': 'model.prewarm_failed', 'error_type': type(error).__name__}), flush=True)

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
