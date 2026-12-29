"""Resident MLX model subprocesses and one ordered native diarization model."""
import asyncio
from contextlib import contextmanager
import base64
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
LANGUAGES = {'ko': 'Korean', 'en': 'English', 'ru': 'Russian', 'vi': 'Vietnamese', 'km': 'Khmer', 'bn': 'Bengali'}

class TranslationWorkerRestarted(RuntimeError):
    """The source must get a fresh translation revision after a partial stream."""

def _unavailable(worker):
    process=getattr(worker,'process',None)
    return bool(getattr(worker,'broken',False) or process is not None and process.poll() is not None)

def warmup_payloads(name, *, korean_refinement=False):
    if name == 'qwen':
        return [{'text': 'Please confirm the meeting time.', 'language_name': 'English',
                 'target_language_name': 'Korean'}]
    # Speech workers receive a silent first pass. A second long silent
    # pass adds startup work even when the meeting never has a long utterance.
    silent=base64.b64encode(b'\0\0'*16000).decode()
    if name=='cohere_asr':
        return [{'pcm16':silent,'language':'en','align_sentences':True}]
    return [{'pcm16':silent,'language':'en'}]+(
        [{'pcm16':silent,'language':'ko','korean_refine':True,'auto_language':False}]
        if name=='qwen_asr' and korean_refinement else [])


@contextmanager
def _cancel_aware_slot(lock, cancel):
    """Cancelled waiters do not block on an unrelated inference owner."""
    acquired = False
    try:
        while not cancel.is_set():
            if lock.acquire(timeout=.025):
                acquired = True
                break
        yield acquired
    finally:
        if acquired:
            lock.release()


def _worker_python(name: str) -> str:
    override = os.environ.get(f'YEOUL_{name.upper()}_PYTHON') or os.environ.get('YEOUL_WORKER_PYTHON')
    if override:
        return override
    if name == 'omni':
        omni = ROOT / 'work/omni-env/bin/python'
        if omni.is_file():
            return str(omni)
    if sys.prefix != sys.base_prefix and Path(sys.executable).is_file():
        return sys.executable
    for candidate in (ROOT / '.venv/bin/python', ROOT / 'work/bench-env/bin/python'):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


class ModelWorker:
    def __init__(self, name, *, spec=None):
        self.name = name
        self.spec = spec
        self.instance_id = uuid.uuid4().hex
        self.completed_speech_calls = 0
        self.broken = False
        self.cancel_drain_seconds = 5.0
        self.serial = threading.Lock()
        self.writes = threading.Lock()
        self.counter = 0
        self.responses = queue.Queue(maxsize=1024)
        logs = ROOT / 'work/server-logs'
        logs.mkdir(parents=True, exist_ok=True)
        self.log = (logs / f'{name}.log').open('a')
        from .mlx_residency import worker_environment
        base_env = {**os.environ, 'HF_HUB_OFFLINE': '1', 'TOKENIZERS_PARALLELISM': 'false'}
        if spec is not None and spec.env:
            base_env.update(spec.env)
        if spec is not None and spec.kind == 'command':
            cmd = list(spec.command)
        elif spec is not None and spec.kind == 'python':
            cmd = [_worker_python(name), str(ROOT / 'server/model_worker.py'), name, '--live', '--entrypoint', spec.entrypoint]
        else:
            worker_id = spec.builtin_worker if spec is not None else name
            cmd = [_worker_python(worker_id), str(ROOT / 'server/model_worker.py'), worker_id, '--live']
        self.process = subprocess.Popen(
            cmd,
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
            text=True, bufsize=1, env=worker_environment(name, base_env))
        self.reader = threading.Thread(target=self._receive, daemon=True)
        self.reader.start()
        try:
            self.ready = self._read(600)
            if self.ready.get('type') != 'ready':
                raise RuntimeError(f'{name} failed to load; inspect work/server-logs/{name}.log')
        except Exception:
            self.close()
            raise

    def _receive(self):
        try:
            for line in self.process.stdout:
                self.responses.put(json.loads(line))
        finally:
            self.responses.put(None)

    def _read(self, timeout):
        result = self.responses.get(timeout=timeout)
        if result is None:
            self.broken=True
            raise RuntimeError(f'{self.name} worker exited')
        return result

    def _send(self, value):
        with self.writes:
            self.process.stdin.write(json.dumps(value, ensure_ascii=False) + '\n')
            self.process.stdin.flush()

    def call(self, payload, cancel, on_delta=None):
        # Cancellation does not need this serial lock: the owner polls the event
        # while reading and writes the control separately from GPU execution.
        with _cancel_aware_slot(self.serial, cancel) as acquired:
            if not acquired:
                return {'type': 'cancelled', 'generation_tokens': 0}
            if getattr(self, 'broken', False):
                raise RuntimeError(f'{self.name} worker is unavailable')
            if cancel.is_set():
                return {'type': 'cancelled', 'generation_tokens': 0}
            self.counter += 1
            identity = self.counter
            self._send({**payload, 'request_id': identity, 'sample_id': payload.get('sample_id', 'live')})
            deadline = time.monotonic() + (240 if payload.get('op') in ('summary','question','notes_revision','refine_transcript','batch_translate','refine_and_translate') else 90)
            cancellation_sent = False
            cancellation_at = None
            callback_error = None
            while True:
                if cancel.is_set() and not cancellation_sent:
                    self._send({'op': 'cancel', 'request_id': identity})
                    cancellation_sent = True
                    cancellation_at = time.monotonic()
                if cancellation_at is not None and time.monotonic() - cancellation_at >= getattr(self, 'cancel_drain_seconds', 5.0):
                    self._abort_stalled()
                    if callback_error is not None:raise callback_error
                    return {'type': 'cancelled', 'generation_tokens': 0, 'worker_aborted': True}
                if time.monotonic() >= deadline:
                    self.close()
                    raise TimeoutError(f'{self.name} worker timed out and was stopped')
                try:
                    result = self._read(.025)
                except queue.Empty:
                    continue
                if result.get('request_id') != identity:
                    self.close()
                    raise RuntimeError('Model protocol identity mismatch')
                kind = result['type']
                if kind == 'delta':
                    if on_delta and not cancel.is_set() and callback_error is None:
                        try:on_delta(result)
                        except Exception as error:
                            # Drain this request before another one can own the
                            # shared response queue. Do not cancel the caller's
                            # job: it may recover a malformed format separately.
                            callback_error=error
                            if not cancellation_sent:
                                self._send({'op':'cancel','request_id':identity})
                                cancellation_sent=True
                                cancellation_at=time.monotonic()
                elif kind in ('result', 'cancelled'):
                    if callback_error is not None:raise callback_error
                    # Cancellation can arrive while _read waits for a terminal
                    # result. The response has been drained, but its content
                    # no longer belongs to the caller's active request.
                    if kind == 'result' and cancel.is_set():
                        return {'type':'cancelled','request_id':identity,
                                'generation_tokens':result.get('generation_tokens',0),
                                'elapsed_s':result.get('elapsed_s')}
                    if (kind=='result' and not payload.get('public_warmup') and 'warmup_s' in getattr(self,'ready',{})
                            and isinstance(result.get('text'),str) and result['text'].strip()):
                        self.completed_speech_calls=getattr(self,'completed_speech_calls',0)+1
                    return result
                elif kind == 'error':
                    # Do not leak transcript/prompt data in client errors.
                    if result.get('worker_unusable') is True:self._abort_stalled()
                    raise RuntimeError(f'{self.name} inference failed')
                else:
                    raise RuntimeError('Unexpected model response')

    def _abort_stalled(self):
        # The process remains quarantined even if the OS cannot reap a GPU task.
        self.broken = True
        print(json.dumps({'event':'model.worker_aborted','model':self.name}),flush=True)
        try:self.process.kill()
        except (OSError, ProcessLookupError):pass

    def close(self):
        if getattr(self, 'broken', False) and self.process.poll() is None:
            try:self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:return
        if self.process.poll() is None:
            try:
                self._send({'op': 'quit'})
                self.process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    try:self.process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        self.broken=True
                        return
        self.reader.join(timeout=1)
        self.process.stdin.close()
        self.process.stdout.close()
        self.log.close()


class ModelPool:
    def __init__(self, speech_activity="hybrid", speaker_tracking="auto", *, asr_policy=None,
                 llm_base_url=None, llm_api_key=None, llm_model=None):
        if speech_activity not in {"hybrid", "energy"}:
            raise ValueError("Unknown speech activity mode")
        if speaker_tracking not in {'auto','native','legacy'}:raise ValueError('Unknown speaker tracking mode')
        self.speaker_tracking_choice=speaker_tracking
        self.native_speaker=None
        self.native_preview=None
        self.native_speaker_status='legacy' if speaker_tracking=='legacy' else 'loading'
        self.speech_mode = speech_activity
        self.speech_detector = None
        self.speech_status = "loading" if speech_activity == "hybrid" else "energy"
        self.workers = {}
        self._llm_base_url = (llm_base_url if llm_base_url is not None else os.environ.get('YEOUL_LLM_BASE_URL', '')).strip()
        self._llm_api_key = (llm_api_key if llm_api_key is not None else os.environ.get('YEOUL_LLM_API_KEY', '')).strip()
        self._llm_model = (llm_model if llm_model is not None else os.environ.get('YEOUL_LLM_MODEL', '')).strip()
        self.llm_backend_name = 'openai_http' if self._llm_base_url else 'mlx_worker'
        self.prepare_cancel=threading.Event()
        self.prepare_gate = asyncio.Lock()
        self.prepare_inflight = {}
        from .translation_budget import RecoveryClock
        self.translation_budget=RecoveryClock()
        self.speaker_encoder = None
        self._asr_speaker_task = None
        self.speaker_status = "loading"
        from server.asr.routing import AsrRouter
        self.router = AsrRouter.load(policy=asr_policy, supported_languages=set(LANGUAGES))
        self.policy = self.router.policy

    async def prepare(self, languages, *, transcription_only=False):
        return await self._prepare_shared(languages, retry_joined=True, transcription_only=transcription_only)

    def required_models(self, languages, *, transcription_only=False):
        required = {self.router.route(language) for language in languages}
        # Single-language or explicit transcription-only sessions skip the
        # translator. Summary preparation passes no languages and loads qwen.
        if not transcription_only and len(languages) != 1:
            required.add('qwen')
        if len(languages) > 1 and not self.router.uses_modern_primary():
            required.add('whisper')
        return required

    async def _prepare_shared(self, languages, *, retry_joined, transcription_only=False):
        selected = tuple(sorted(set(languages)))
        required = self.required_models(selected, transcription_only=transcription_only)
        # _prepare depends on the language set only through the required
        # model kinds and whether speech infrastructure is needed.
        key = (bool(selected), tuple(sorted(required)))
        task = self.prepare_inflight.get(key)
        joined = task is not None
        if task is None:
            async def run():
                async with self.prepare_gate:
                    if transcription_only:
                        return await self._prepare(list(selected), transcription_only=True)
                    return await self._prepare(list(selected))
            task = asyncio.create_task(run())
            self.prepare_inflight[key] = task
            def finished(done):
                if self.prepare_inflight.get(key) is done:
                    self.prepare_inflight.pop(key, None)
                if not done.cancelled():
                    error = done.exception()
                    if error is not None:
                        print(json.dumps({'event':'model.shared_prepare_failed','error_type':type(error).__name__}),flush=True)
            task.add_done_callback(finished)
        try:
            return await asyncio.shield(task)
        except Exception:
            if not joined or not retry_joined:
                raise
            if self.prepare_inflight.get(key) is task:
                self.prepare_inflight.pop(key, None)
            # A new session may join a disconnected session's failing load.
            # Retry once, without hiding failures of the new attempt.
            return await self._prepare_shared(languages, retry_joined=False, transcription_only=transcription_only)

    def create_speech_activity_stream(self):
        return self.speech_detector.stream() if self.speech_detector else None

    def create_speaker_tracking(self, emit, registry, on_registry):
        if self.native_speaker_status!='ready':return None
        from server.speakers.speaker_tracking_service import SpeakerTrackingService
        from server.speakers.tracking_registry import TrackingRegistry
        return SpeakerTrackingService(self.native_speaker,self.speaker_encoder,self.speech_detector,emit,
            registry=TrackingRegistry.from_registry(registry),on_registry=on_registry,preview_native=self.native_preview)

    async def _prepare(self, languages, *, transcription_only=False):
        if languages and self.speech_status == 'loading':
            from server.speakers.speech_activity import SpeechActivityDetector
            try:
                self.speech_detector = await asyncio.to_thread(SpeechActivityDetector)
                self.speech_status = 'hybrid'
            except (ImportError, RuntimeError, ValueError, OSError):
                self.speech_status = 'energy_fallback'
        if languages and self.speaker_status == 'loading':
            from server.speakers.speakers import SpeakerEncoder, MODEL_PATH
            try:
                if not MODEL_PATH.is_file():
                    raise FileNotFoundError('Speaker model not installed')
                self.speaker_encoder = await asyncio.to_thread(SpeakerEncoder)
                self.speaker_status = 'ready'
            except (ImportError, RuntimeError, ValueError, OSError):
                self.speaker_status = 'unavailable'
        if languages and self.native_speaker_status=='loading':
            try:
                if self.speaker_encoder is None or self.speech_detector is None:raise RuntimeError('Speech evidence unavailable')
                from server.speakers.native_diarization import NativeDiarizer
                def load_native():
                    import torch
                    torch.set_num_threads(4)
                    try:torch.set_num_interop_threads(1)
                    except RuntimeError:pass
                    return NativeDiarizer(ROOT/'work/speaker-models/nemotron3')
                self.native_speaker=await asyncio.to_thread(load_native)
                try:self.native_preview=self.native_speaker.view('ultra_low_latency')
                except Exception:self.native_preview=None
                self.native_speaker_status='ready'
            except Exception:
                self.native_speaker_status='unavailable'
                if self.speaker_tracking_choice=='native':raise RuntimeError('Native speaker model unavailable') from None
        required = self.required_models(languages, transcription_only=transcription_only)
        for name in sorted(required):
            existing = self.workers.get(name)
            proc = getattr(existing, 'process', None) if existing is not None else None
            if existing is not None and getattr(existing, 'broken', False) and (proc is None or proc.poll() is None):
                raise RuntimeError(f'{name} worker has not exited')
            if existing is not None and proc is not None and proc.poll() is not None:
                self.workers.pop(name).close()
            if name not in self.workers:
                if name == 'qwen' and self._llm_base_url:
                    from .llm_backend import OpenAIHttpBackend
                    self.workers[name] = OpenAIHttpBackend(
                        self._llm_base_url,
                        api_key=self._llm_api_key,
                        model=self._llm_model,
                    )
                else:
                    spec = self.router.engine(name) if name != 'qwen' else None
                    if spec is not None and spec.kind == 'openai_http':
                        from server.asr.http_asr import OpenAIHttpAsrBackend
                        self.workers[name] = OpenAIHttpAsrBackend(
                            name,
                            spec.base_url,
                            model=spec.model,
                            api_key=spec.resolved_api_key(),
                            timeout=spec.timeout_s,
                        )
                    elif spec is not None and (spec.kind != 'builtin' or spec.builtin_worker != name or spec.env):
                        self.workers[name] = await asyncio.to_thread(ModelWorker, name, spec=spec)
                    else:
                        self.workers[name] = await asyncio.to_thread(ModelWorker, name)
            worker = self.workers[name]
            if 'warmup_s' not in worker.ready:
                begin = time.monotonic()
                for payload in warmup_payloads(name,korean_refinement=bool(worker.ready.get('korean_refinement'))):
                    result = await asyncio.to_thread(worker.call, payload, self.prepare_cancel)
                    if result['type'] != 'result':
                        raise RuntimeError(f'{name} warmup failed')
                worker.ready['warmup_s'] = time.monotonic() - begin
        return {name: worker.ready for name, worker in self.workers.items()}

    def _public_translation_warmup(self):
        from .translation_public_warmup import PublicTranslationWarmup
        if not hasattr(self,'translation_public_warmup'):
            self.translation_public_warmup=PublicTranslationWarmup(self)
        return self.translation_public_warmup

    async def prepare_translation_prefixes(self, languages, primary, fallback, *, context=None):
        if len(languages)<2:return
        from server.asr.language_policy import destination
        from .translation_public_warmup import PublicTranslationSpec
        pairs=[[LANGUAGES[source],LANGUAGES[destination(source,languages,primary,fallback)]] for source in languages]
        reference=bool(context and context.get('enabled') and any(context.get(k)for k in ('topic','resources','entries','meeting_title')))
        spec=PublicTranslationSpec.capture(pairs,reference)
        await self._public_translation_warmup().prepare(spec,threading.Event())

    async def restore_translation_public_warmup(self):
        await self._public_translation_warmup().restore(self.prepare_cancel)

    async def prepare_summary(self):
        task = asyncio.create_task(self.prepare([]))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.shield(task)
            raise

    async def summarize(self, text, stage, style='structured', language='ko', template=None, personal_context=None, *, temperature=None, retry_hint=None):
        cancel = threading.Event()
        payload = {'op': 'summary', 'text': text, 'stage': stage, 'style': style, 'language': language, 'template': template, 'personal_context': personal_context}
        if temperature is not None:
            payload['temperature'] = temperature
        if retry_hint is not None:
            payload['retry_hint'] = retry_hint
        task = asyncio.create_task(asyncio.to_thread(self.workers['qwen'].call, payload, cancel))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            # Drain the worker response before allowing live translation to reuse it.
            await asyncio.shield(task)
            raise

    async def revise_notes(self, notes, evidence, feedback, language='ko', stage='final'):
        cancel = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(self.workers['qwen'].call,
            {'op':'notes_revision','notes':notes,'evidence':evidence,'feedback':feedback,'language':language,'stage':stage},cancel))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(task)
            raise

    async def refine_transcript(self, items, *, language='', meeting_title='', topic='', resources=(), glossary_entries=()):
        cancel = threading.Event()
        payload = {
            'op': 'refine_transcript',
            'items': items,
            'language': language,
            'meeting_title': meeting_title,
            'topic': topic,
            'resources': list(resources),
            'glossary_entries': list(glossary_entries),
        }
        task = asyncio.create_task(asyncio.to_thread(self.workers['qwen'].call, payload, cancel))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(task)
            raise

    async def batch_translate(self, items, *, source_language, target_language, meeting_title='', topic='', resources=(), glossary_entries=()):
        cancel = threading.Event()
        payload = {
            'op': 'batch_translate',
            'items': items,
            'source_language_name': LANGUAGES.get(source_language, source_language),
            'target_language_name': LANGUAGES.get(target_language, target_language),
            'meeting_title': meeting_title,
            'topic': topic,
            'resources': list(resources),
            'glossary_entries': list(glossary_entries),
        }
        task = asyncio.create_task(asyncio.to_thread(self.workers['qwen'].call, payload, cancel))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(task)
            raise

    async def refine_and_translate(self, items, *, source_language, target_language, meeting_title='', topic='', resources=(), glossary_entries=()):
        cancel = threading.Event()
        payload = {
            'op': 'refine_and_translate',
            'items': items,
            'source_language_name': LANGUAGES.get(source_language, source_language),
            'target_language_name': LANGUAGES.get(target_language, target_language),
            'meeting_title': meeting_title,
            'topic': topic,
            'resources': list(resources),
            'glossary_entries': list(glossary_entries),
        }
        task = asyncio.create_task(asyncio.to_thread(self.workers['qwen'].call, payload, cancel))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(task)
            raise

    async def recognize(self, job):
        if self.router.uses_modern_primary():
            from server.asr.asr_recognition import recognize
            from server.asr.asr_worker_recovery import ASRRecovery
            if not hasattr(self,'asr_recovery'):self.asr_recovery=ASRRecovery(self)
            return await self.asr_recovery.recognize(job,lambda:recognize(self,job))
        from server.intelligence.meeting_context import vocabulary
        from server.pipeline.live_clauses import completed
        from server.asr.language_evidence import script_language,latin_evidence_ready,shared_latin_prefix
        from server.pipeline.caption_state import (AudioSpan, LanguageEvidence, RecognitionState, korean_english_capable,
            ASRObservation, freeze, english_prefix_verifiable, english_prefix_candidate, english_language_anchor, language_handoff_anchor)
        request=getattr(job, 'request', None)
        caption=request.caption if request is not None else RecognitionState.capture(job.caption)
        audio=request.audio if request is not None else bytes(job.audio)
        language=caption.language
        evidence=[]
        owner=request.span if request is not None else AudioSpan(getattr(caption,'source',''), getattr(caption,'start',0), getattr(caption,'start',0)+len(audio)//2)
        async def detect(pcm, candidates, start=None):
            detected=await asyncio.to_thread(self.workers['whisper'].call,
                {'op':'detect_language','pcm16':base64.b64encode(pcm).decode('ascii'),'languages':list(candidates)},job.cancel)
            if detected['type']!='cancelled':
                first=owner.start if start is None else start
                evidence.append(LanguageEvidence(AudioSpan(owner.source,first,first+len(pcm)//2),
                    detected.get('language',language),bool(detected.get('reliable')),'whisper_lid'))
            return detected
        async def verify_earlier_english():
            from server.asr.english_window_evidence import proposal_end,verified_anchor
            proposed=proposal_end(getattr(caption,'observation',None))
            # The draft chooses only a bounded PCM window. Its wording is
            # not retained unless two fresh original-audio decodes agree.
            if proposed is not None and owner.start<proposed and proposed+round(1.2*16000)<=owner.end:
                frames=proposed-owner.start
                prefix_lid=await detect(audio[:(frames+round(.2*16000))*2],selected)
                if prefix_lid['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                if prefix_lid.get('reliable') and prefix_lid.get('language')=='en':
                    observations=[]
                    for lookahead in(.4,.8):
                        length=frames+round(lookahead*16000)
                        verified_prefix=await asyncio.to_thread(self.workers['whisper'].call,
                            {'pcm16':base64.b64encode(audio[:length*2]).decode('ascii'),
                             'language':'en','partial':True,'align_words':True},job.cancel)
                        if verified_prefix['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                        observations.append(ASRObservation(AudioSpan(owner.source,owner.start,owner.start+length),
                            job.revision,'en',verified_prefix.get('text',''),freeze(verified_prefix.get('word_timings',[])),()))
                        if len(observations)==1:
                            old=getattr(caption,'observation',None)
                            if (isinstance(old,ASRObservation) and old.language=='en'
                                    and old.revision<job.revision and owner.covers(old.span)
                                    and old.span.end-observations[0].span.end>=round(.4*16000)):
                                lexical=[dict(w) for w in old.words if any(c.isalnum() for c in dict(w)['word'])]
                                if lexical and lexical[0]['start_s']==0 and 1.5<lexical[0]['end_s']<=2:
                                    reused=verified_anchor(observations[0],old,evidence)
                                    if reused is not None:
                                        return {'type':'language_transition','language':'en','transition_anchor':reused,
                                            'observation':observations[0],'verification_windows':(observations[0],old),
                                            'verification_reused_observation':True,'language_evidence':tuple(evidence)}
                    anchored=verified_anchor(*observations,evidence)
                    if anchored is not None:
                        return {'type':'language_transition','language':'en','transition_anchor':anchored,
                            'observation':observations[-1],'verification_windows':tuple(observations),'language_evidence':tuple(evidence)}
            return None
        verified=None
        verified_audio=audio
        early_latin=False
        language_rechecked=False
        short_context_verified=False
        short_language_verified=False
        late_child=False
        onset_frames=0
        selected=request.language_candidates if request is not None else getattr(job,'language_candidates',())
        prior=getattr(caption,'left_context_language','') or getattr(caption,'previous_language','')
        established=any(anchor.language==language and owner.covers(anchor.span)
            for anchor in getattr(caption,'language_anchors',()))
        if (job.final and korean_english_capable(selected, self.policy) and language=='ko'
                and getattr(caption,'language_confirmed',False)
                and caption.speech_observed and getattr(caption,'right_context',b'')
                and .4*32000<=len(audio)<=1.6*32000):
            # A short live owner may have inherited LID from a much longer
            # mixed-language parent. Verify its ORIGINAL PCM, not that parent.
            detected=await detect(audio,selected)
            if detected['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            if detected.get('reliable') and detected.get('language')=='en' and not established:
                language='en';short_language_verified=True
            language_rechecked=True
        # A tiny borrowed word can look English at startup. On a suspected
        # switch into English, verify the final's fuller ORIGINAL audio once.
        # A real English reply remains English; the prior language is no prompt.
        preview_due=(not job.final and not getattr(caption,'language_recheck_reliable',False)
            and len(audio)//2>=max(int(2.4*16000),getattr(caption,'language_recheck_end',0)+int(1.6*16000)))
        bilingual=korean_english_capable(selected, self.policy) and language=='ko' and prior in selected
        bilingual_due=(not job.final and bilingual and len(audio)//2>=max(3*16000,getattr(caption,'language_recheck_end',0)+3*16000))
        english_due=(not job.final and language=='en' and korean_english_capable(selected,self.policy)
            and len(audio)//2>=max(3*16000,getattr(caption,'language_recheck_end',0)+3*16000))
        if (getattr(caption,'language_confirmed',False)
                and (english_due or (bilingual and (job.final or bilingual_due)) or (language=='en' and (job.final or preview_due)
                    and prior and prior!='en' and prior in selected and 'en' in selected))
                and len(audio)>=int(2.4*16000)*2):
            # A short Korean reply may flow directly into English. Recheck new
            # original audio at a bounded cadence, never a generated transcript.
            probe=audio[-4*16000*2:] if bilingual_due or english_due else audio[:6*16000*2]
            probe_start=owner.end-len(probe)//2 if bilingual_due or english_due else owner.start
            detected=await detect(probe,selected,probe_start)
            if detected['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            scoped=evidence[-1]
            handoff=language_handoff_anchor(getattr(caption,'language_anchors',()),language,owner,evidence,selected)
            if handoff is not None:
                return {'type':'language_transition','language':language,'transition_anchor':handoff,
                    'language_evidence':tuple(evidence)}
            earlier_evidence=getattr(caption,'language_evidence',())
            previous=english_prefix_candidate(getattr(caption,'observation',None),earlier_evidence)
            if (language=='en' and not established and scoped.reliable and scoped.language in selected
                    and scoped.language!='en' and previous is not None
                    and owner.covers(previous.span) and previous.span.start==owner.start
                    and english_prefix_verifiable(previous,earlier_evidence)):
                # Re-observe the ORIGINAL earlier prefix with at most 400ms of
                # real lookahead. This result describes that probe, not the owner.
                frames=min(len(audio)//2,previous.span.end-owner.start+round(.4*16000))
                if owner.start+frames>previous.span.end:
                    probe_audio=audio[:frames*2]
                    verified_prefix=await asyncio.to_thread(self.workers['whisper'].call,
                        {'pcm16':base64.b64encode(probe_audio).decode('ascii'),'language':'en',
                         'partial':True,'align_words':True},job.cancel)
                    if verified_prefix['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                    observation=ASRObservation(AudioSpan(owner.source,owner.start,owner.start+frames),
                        job.revision,'en',verified_prefix.get('text',''),
                        freeze(verified_prefix.get('word_timings',[])),())
                    anchored=english_language_anchor(previous,observation,earlier_evidence)
                    if anchored is not None:
                        return {'type':'language_transition','language':'en','transition_anchor':anchored,
                            'observation':observation,'verification_prefix':previous,'language_evidence':tuple(evidence)}
            if (language=='en' and previous is None and not established and scoped.reliable
                    and scoped.language in selected and scoped.language!='en'
                    and getattr(caption,'left_parent_id','') and job.budget.remaining()>1
                    and getattr(caption,'observation',None)is not None and completed(caption.observation.text)):
                # Final owners use the same acoustic proof; Session partitions
                # their original PCM under the original shared ASR deadline.
                recovered=await verify_earlier_english()
                if recovered is not None:return recovered
            if (scoped.reliable and scoped.language in selected and scoped.language!=language
                    and not scoped.applies_to(owner) and not established):
                # A scoped probe can expose an inherited wrong language without
                # proving the rest of the owner. Confirm once from ALL original
                # owned PCM under the same cancellation/deadline before changing it.
                confirmed=await detect(audio,selected)
                if confirmed['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                if confirmed.get('language')==scoped.language and evidence[-1].applies_to(owner):
                    detected=confirmed;scoped=evidence[-1]
            # A prefix or tail probe can relabel this owner only when its
            # reliable evidence covers the owner's complete PCM span.
            if detected.get('language') in selected and scoped.applies_to(owner) and (detected['language']==language or not established):
                language=detected['language']
            language_rechecked=True
        candidates=() if getattr(caption,'language_confirmed',False) else selected
        if len(candidates)==1:language=candidates[0]
        elif candidates:
            short=len(audio)<3*16000*2
            corroborated=None
            # Independent CTC corroboration belongs only to routes that use
            # that model. The fast Whisper-only policy must never start it.
            omni_candidates = any(self.policy[code] == 'omni' for code in candidates)
            # Independent script evidence already determines the same language
            # as the old override. Keep that ordering for live snapshots at
            # and beyond three seconds too; final recognition stays unchanged.
            if omni_candidates and 'km' in candidates and (short or not job.final):
                probe=getattr(job,'language_probe',b'') if not job.final else b''
                if isinstance(probe,bytes) and probe and audio.startswith(probe):
                    verified_audio=probe
                verified=await asyncio.to_thread(self.workers['omni'].call,
                    {'pcm16':base64.b64encode(verified_audio).decode('ascii'),'language':language,'partial':not job.final,'script_probe':True},job.cancel)
                if verified['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                corroborated=script_language(verified.get('text',''),candidates)
            if corroborated:
                language=corroborated
                reliable=True
                evidence.append(LanguageEvidence(AudioSpan(owner.source,owner.start,owner.start+len(verified_audio)//2),language,True,'omni_script'))
            else:
                onset=getattr(job,'language_probe',b'')if not job.final else b''
                if not isinstance(onset,bytes)or not onset or not audio.startswith(onset):onset=audio[:6*16000*2]
                late_child=(not job.final and korean_english_capable(candidates, self.policy)
                    and getattr(caption,'left_parent_id','') and prior in ('ko','en')
                    and len(audio)>=3*32000 and not getattr(job,'language_probe',b''))
                first=audio[:round(1.2*32000)]if late_child else onset
                onset_frames=len(first)//2
                detected=await detect(first,candidates)
                if late_child and detected['type']!='cancelled' and not detected.get('reliable'):
                    onset_frames=len(onset)//2
                    detected=await detect(onset,candidates)
                if detected['type']=='cancelled':return detected
                language=detected['language']
                if language not in candidates:raise ValueError('Invalid detected language')
                reliable=detected.get('reliable',False)
                context=getattr(caption,'left_context',b'')
                context_language=getattr(caption,'left_context_language','')
                # An unreliable subsecond English guess often describes music
                # or the tail of the preceding reply. Recheck contiguous PCM,
                # never force the previous language or feed its text as a prompt.
                if (job.final and not reliable and language=='en' and len(audio)<=int(1.6*32000)
                        and context_language in candidates and context_language not in ('en','km','bn')
                        and len(context)>=int(.4*32000)):
                    full=context[-64000:]+audio
                    detected_context=await asyncio.to_thread(self.workers['whisper'].call,
                        {'op':'detect_language','pcm16':base64.b64encode(full).decode('ascii'),'languages':list(candidates)},job.cancel)
                    if detected_context['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                    if detected_context.get('reliable') and detected_context.get('language')==context_language:
                        language=context_language;reliable=True;short_context_verified=True
                ambiguous=omni_candidates and (('km' in candidates and (short or language in ('vi','km'))) or (
                    not reliable and any(code in candidates for code in ('km','bn'))))
                if ambiguous:
                    if verified is None:
                        verified=await asyncio.to_thread(self.workers['omni'].call,
                            {'pcm16':base64.b64encode(audio).decode('ascii'),'language':language,'partial':not job.final,'script_probe':True},job.cancel)
                        if verified['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                    corroborated=script_language(verified.get('text',''),candidates)
                    if corroborated:
                        language=corroborated
                        reliable=True
                        evidence.append(LanguageEvidence(AudioSpan(owner.source,owner.start,owner.start+len(verified_audio)//2),language,True,'omni_script'))
                    elif not job.final and 'km' in candidates and short:
                        # Latin script alone is not a language decision. Only
                        # specific matching text from BOTH ASRs can bypass the
                        # existing wait; unreliable LID and tiny audio cannot.
                        early_latin=(reliable and language=='en'
                            and len(audio)>=int(1.2*16000*2)
                            and latin_evidence_ready(verified.get('text','')))
                        if not early_latin:return {'type':'language_pending'}
            if not reliable and not job.final:return {'type':'language_pending'}
        if job.cancel.is_set():return {'type':'cancelled'}
        name=self.policy[language]
        if name=='omni' and verified is not None:
            if verified_audio != audio or (job.final and verified.get('omni_stage') == 'ctc'):
                # Script corroboration owns only its onset probe. Recognition
                # still returns all original PCM, including the aligned tail.
                omni_lang = {'bn': 'ben_Beng', 'km': 'khm_Khmr'}.get(language)
                verified=await asyncio.to_thread(self.workers['omni'].call,
                    {'pcm16':base64.b64encode(audio).decode('ascii'),'language':language,'partial':not job.final,**({'omni_lang':omni_lang} if omni_lang else {})},job.cancel)
                if verified['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
            return {**verified,'language':language,'language_evidence':tuple(evidence)}
        payload={'pcm16':base64.b64encode(audio).decode('ascii'),'language':language,'partial':not job.final,'align_words':bool(getattr(job,'align_words',False) and name=='whisper' and (job.final or language in ('ko','en')))}
        if name=='whisper':
            if job.final and language=='ko' and caption.speech_observed:
                payload['confirmed_short_speech']=True
                payload['verify_quiet_lexical']=True
            from server.pipeline.caption_turns import _reading_units
            # Quality metadata only; never a decoder prompt. A low-level live
            # observation can collapse before the final audio job is scheduled.
            if caption.speech_observed:payload['expected_text']=caption.text
            if getattr(caption,'quiet_boost',False):payload['quiet_boost']=True
            if job.final:
                if caption.repetition_suspected:payload['timed_repetition_recovery']=True
                payload['expected_text']=caption.text
                payload['speech_end_s']=max(0,min(len(audio)//2,getattr(caption,'speech_end',0)-caption.start))/16000
                payload['stable_text']=getattr(caption,'stable_text','')
                payload['stable_edge']=getattr(caption,'stable_text','')
                if getattr(caption,'right_context',b''):
                    from server.asr.english_idioms import short_greeting,sense
                    greeting_edge=(language=='en' and len(audio)<=5*16000*2 and short_greeting(getattr(caption,'text','')))
                    formula_edge=language=='en' and len(audio)<=1.6*32000 and sense(caption.text)is not None
                    payload['right_context']=base64.b64encode(caption.right_context[:8000] if greeting_edge or short_language_verified or formula_edge else caption.right_context).decode('ascii')
                    payload['replay_gain']=getattr(caption,'replay_gain',1.)
            context=getattr(caption,'left_context',b'')
            same_language=getattr(caption,'left_context_language','')==language
            if short_context_verified and same_language and context:
                payload['short_context']=base64.b64encode(context[-64000:]).decode('ascii')
            if job.final and caption.speech_observed and same_language and context:
                if 1.6*32000<=len(audio)<=20*32000:
                    payload['recovery_context']=base64.b64encode(context[-32000:]).decode('ascii')
                parent=getattr(caption,'left_speaker_id',None)
                same_voice=parent is not None and parent==caption.speaker_id and caption.speaker_status in('matched','provisional') and getattr(caption,'left_speaker_status','')in('matched','provisional')
                if same_voice and getattr(caption,'left_context_prefix',''):
                    payload['dedupe_context']=base64.b64encode(context[-64000:]).decode('ascii')
                    payload['dedupe_anchor']=caption.left_context_prefix
            if caption.speech_observed and caption.language==language and _reading_units(caption.text)>=4 and len(audio)>=16000*2*1.6:
                payload['recover_quiet']=True
        hints=vocabulary(getattr(job,'context',None),language) if name=='whisper' else []
        if hints:payload['vocabulary']=hints
        result=await asyncio.to_thread(self.workers[name].call,payload,job.cancel)
        if result['type']=='cancelled':return result
        # Investigate an unpunctuated English lead only after the foreign decode
        # actually omits it. Ordinary LID changes do not pay for two extra ASRs.
        if (language=='ko' and caption.language=='en' and not established
                and getattr(caption,'language_confirmed',False)
                and korean_english_capable(selected,self.policy)
                and getattr(caption,'left_parent_id','') and job.budget.remaining()>1
                and getattr(caption,'observation',None)is not None and not completed(caption.observation.text)
                and any(item.language=='ko'and item.applies_to(owner)for item in evidence)):
            from server.asr.english_window_evidence import missing_english_lead
            if missing_english_lead(result):
                recovered=await verify_earlier_english()
                if recovered is not None:return {**recovered,'verification_after_leading_gap':True}
        if early_latin:
            shared=shared_latin_prefix(verified.get('text',''),result.get('text',''))
            if not shared:return {'type':'language_pending'}
            return {**result,'text':shared,'language':language}
        if not job.final and name=='whisper':
            from server.asr.asr_utils import repetitive_preview
            suspected=bool(result.get('draft_repetitive') or repetitive_preview(result.get('text','')))
            if result.get('draft_repetitive'):return {'type':'language_pending','repetition_suspected':True}
            if suspected:result={**result,'repetition_suspected':True}
        from server.asr.english_idioms import sense
        formula_verified=(late_child and language=='en' and detected.get('reliable') and sense(result.get('text',''))is not None)
        return {**result,'language':language,'language_evidence':tuple(evidence),**({'language_rechecked':True,'language_recheck_reliable':bool(detected.get('reliable') and detected.get('language')==language)}if language_rechecked or formula_verified else{}),**({'language_recheck_frames':onset_frames}if formula_verified else{})}

    async def translate_draft(self, job, on_delta):
        task=asyncio.create_task(self.translate(job,on_delta))
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            job.cancel.set()
            await asyncio.shield(task)
            raise

    async def question(self, entries, question, stage, language, history,preparation_context=None,live=False):
        cancel=threading.Event()
        task=asyncio.create_task(asyncio.to_thread(self.workers['qwen'].call,
            {'op':'question','entries':entries,'question':question,'stage':stage,'language':language,'history':history,'live':live,**({'preparation_context':preparation_context} if preparation_context is not None else {})},cancel))
        try:return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(task)
            raise

    async def embed_speaker(self, audio, check_turns=False):
        if self.speaker_encoder is None:
            return {'status': 'unavailable'}
        return await asyncio.to_thread(self.speaker_encoder.encode, audio, check_turns)

    async def embed_asr_speaker(self, audio, check_turns=False):
        # Only ASR-side verification shares this slot; native speaker tracking
        # and ordinary preview probes retain their existing concurrency.
        if self._asr_speaker_task is not None and not self._asr_speaker_task.done():
            return {'status': 'unavailable'}
        task = asyncio.create_task(self.embed_speaker(audio, check_turns))
        self._asr_speaker_task = task
        def settled(done):
            if self._asr_speaker_task is done:
                self._asr_speaker_task = None
            if not done.cancelled():
                done.exception()
        task.add_done_callback(settled)
        return await asyncio.shield(task)

    async def translate(self, job, on_delta):
        from server.pipeline.caption_state import TranslationSource
        snapshot=getattr(job,'translation_source',None)
        if snapshot is None:
            snapshot=TranslationSource.capture(job.caption,job.text,getattr(job,'source_revision',0),
                getattr(job,'end',getattr(job.caption,'start',0)),getattr(job,'context',{}))
            job.translation_source=snapshot
        context=snapshot.context()
        polarity_retry=False
        subject_retry=False
        def payload(text):
            return {'text':text,'stream':True,'language_name':LANGUAGES[snapshot.language],
                'target_language_name':LANGUAGES[snapshot.target],
                **({'temperature':job.temperature}if getattr(job,'temperature',None) is not None else {}),
                **({'polarity_retry':True}if polarity_retry else {}),
                **({'subject_retry':True}if subject_retry else {}),
                **({'context':context,'source_language':snapshot.language,'target_language':snapshot.target} if context.get('enabled') else {})}
        parts=getattr(job,'parts',())
        private_negative_parts=None
        if getattr(job,'final',True) and not parts and (snapshot.language,snapshot.target)==('ko','en'):
            from .translation_fidelity import negative_parts
            private_negative_parts=negative_parts(snapshot.text)
        loop=asyncio.get_running_loop()
        timer=None
        job_created=getattr(job,'created',time.monotonic())
        def expire():
            nonlocal timer
            if getattr(job,'completed',False) or getattr(job.caption,'locked',False) or job.cancel.is_set():return
            # A draft may be promoted in place with a new final budget.
            remaining=self.translation_budget.remaining(getattr(job,'created',job_created))
            if remaining>0:
                timer=loop.call_later(remaining,expire)
                return
            job.reason='translation_deadline';job.cancel.set()
        timer=loop.call_later(max(0,self.translation_budget.remaining(job_created)),expire)
        def run():
            # The second guarded attempt must change the decoding protocol:
            # repeating identical greedy private-parts payloads cannot repair
            # their invalid JSON or negative scope. Keep the whole source and
            # existing polarity/subject retry flags for the plain fallback.
            if private_negative_parts and not polarity_retry:
                # Internal clause boundaries do not change source ownership or
                # public speaker parts. No JSON draft is published as caption text.
                from .translation_fidelity import polarity_ok
                from .translation_subjects import subject_ok
                source,target=LANGUAGES[snapshot.language],LANGUAGES[snapshot.target]
                result=self.workers['qwen'].call({**payload(snapshot.text),
                    'source_parts':private_negative_parts,'polarity_parts':True,'polarity_retry':True},
                    job.cancel,lambda event:None)
                if result['type']=='cancelled' or job.cancel.is_set():return {'type':'cancelled'}
                try:values=json.loads(result.get('text',''))
                except (ValueError,TypeError):values=None
                valid=(isinstance(values,list) and len(values)==len(private_negative_parts)
                       and not result.get('truncated') and all(isinstance(t,str) and t.strip() and len(t)<=16384 for t in values))
                if valid:
                    try:
                        for value in values:value.encode('utf-8')
                    except UnicodeError:valid=False
                if valid:
                    valid=all(polarity_ok(original,translated,source,target) and subject_ok(original,translated,source,target)
                              for original,translated in zip(private_negative_parts,values))
                if not valid:return {**result,'text':'','polarity_parts_invalid':True}
                text=' '.join(value.strip()for value in values)
                on_delta({'text_delta':text})
                return {**result,'text':text,'polarity_parts':True}
            if not parts:return self.workers['qwen'].call(payload(snapshot.text),job.cancel,on_delta)
            from .part_translation import prefixes,PartTranslationError
            if getattr(job,'parts_retry',False):
                translated=[];statuses=[];result={}
                for index,part in enumerate(parts):
                    if job.cancel.is_set():return {'type':'cancelled'}
                    raw='';published=''
                    def plain_delta(value):
                        nonlocal raw,published
                        raw+=value['text_delta']
                        if len(raw)>16384:raise PartTranslationError('Part translation too large')
                        text=raw.strip()
                        if text!=published:
                            on_delta({'part_index':index,'text_delta':text[len(published):]});published=text
                    result=self.workers['qwen'].call({**payload(snapshot.text),'source_parts':list(parts),'translate_part':index},job.cancel,plain_delta)
                    if result['type']=='cancelled':return result
                    text=result['text'].strip()
                    if text!=raw.strip():raise PartTranslationError('Fragment stream changed')
                    translated.append(text)
                    statuses.append('empty_translation' if not text else 'truncated' if result.get('truncated') else 'ok')
                return {**result,'text':'\n\n'.join(translated),'parts':translated,'part_statuses':statuses,'parts_incomplete':'empty_translation' in statuses,'truncated':'truncated' in statuses}
            raw='';outputs=['']*len(parts)
            def delta(value):
                nonlocal raw
                raw+=value['text_delta']
                if len(raw)>131072:raise PartTranslationError('Part translation too large')
                for index,text in enumerate(prefixes(raw,len(parts))):
                    if not text.startswith(outputs[index]):raise PartTranslationError('Part translation regressed')
                    if text!=outputs[index]:
                        on_delta({'part_index':index,'text_delta':text[len(outputs[index]):]});outputs[index]=text
            if job.cancel.is_set():return {'type':'cancelled'}
            result=self.workers['qwen'].call({**payload(snapshot.text),'source_parts':list(parts),'part_retry':bool(getattr(job,'parts_retry',False))},job.cancel,delta)
            if result['type']=='cancelled':return result
            try:translated=json.loads(result['text'])
            except ValueError as error:
                if not result.get('truncated'):raise PartTranslationError('Invalid part translation JSON') from error
                translated=prefixes(result['text'],len(parts));translated+=['']*(len(parts)-len(translated))
            if not isinstance(translated,list) or len(translated)!=len(parts) or any(not isinstance(t,str) or len(t)>16384 for t in translated):raise PartTranslationError('Part translation count changed')
            for text in translated:text.encode('utf-8')
            if any(not text.startswith(outputs[i]) for i,text in enumerate(translated)):raise PartTranslationError('Final part translation regressed')
            outputs=[text.strip() for text in translated]
            statuses=['empty_translation' if not text else 'truncated' if result.get('truncated') else 'ok' for text in outputs]
            return {**result,'text':'\n\n'.join(outputs),'parts':outputs,'part_statuses':statuses,'parts_incomplete':'empty_translation' in statuses}
        published=False
        emit_delta=on_delta
        def tracked_delta(value):
            nonlocal published
            published=True;emit_delta(value)
        on_delta=tracked_delta
        def guarded_run():
            nonlocal on_delta,polarity_retry,subject_retry
            from .translation_fidelity import annotations,polarity_ok,TranslationPolarityError
            source,target=LANGUAGES[snapshot.language],LANGUAGES[snapshot.target]
            from .translation_subjects import subject_ok,reference_ok,impersonal_ok,validate_subject_reference,TranslationSubjectError
            reference=context.get('_subject_reference')if (source,target)==('Korean','English')else None
            impersonal=not parts and (source,target)==('Korean','English') and validate_subject_reference(reference,snapshot.text) is None
            def person_ok(value):return reference_ok(snapshot.text,value,reference) and (not impersonal or impersonal_ok(snapshot.text,value))
            hints=annotations(snapshot.text,source,target)
            if not (hints.get('negative_spans')or hints.get('subject_honorifics')):return run()
            publish=on_delta;buffer=[];on_delta=buffer.append
            try:
                for attempt in range(2):
                    if job.cancel.is_set():return {'type':'cancelled'}
                    buffer.clear();polarity_retry=bool(attempt and hints.get('negative_spans'));subject_retry=bool(attempt and hints.get('subject_honorifics'));result=run()
                    if result['type']=='cancelled':return result
                    if polarity_ok(snapshot.text,result.get('text',''),source,target) and subject_ok(snapshot.text,result.get('text',''),source,target) and person_ok(result.get('text','')):
                        for value in buffer:
                            if job.cancel.is_set():return {'type':'cancelled'}
                            publish(value)
                        return result
                if not (subject_ok(snapshot.text,result.get('text',''),source,target) and person_ok(result.get('text',''))):raise TranslationSubjectError('Source grammatical subject was not preserved')
                raise TranslationPolarityError('Universal negative was not preserved')
            finally:on_delta=publish;polarity_retry=False;subject_retry=False
        async def recover():
            from .translation_worker_recovery import TranslationRecovery
            if not hasattr(self,'translation_recovery'):
                self.translation_recovery=TranslationRecovery(self)
            return await self.translation_recovery.ready(job)
        try:
            if job.cancel.is_set():return {'type':'cancelled'}
            if not await recover():return {'type':'cancelled'}
            if job.cancel.is_set():return {'type':'cancelled'}
            try:return await asyncio.to_thread(guarded_run)
            except (RuntimeError,OSError):
                if job.cancel.is_set():return {'type':'cancelled'}
                if not _unavailable(self.workers['qwen']):raise
                if not await recover():return {'type':'cancelled'}
                if job.cancel.is_set():return {'type':'cancelled'}
                if published:raise TranslationWorkerRestarted() from None
                return await asyncio.to_thread(guarded_run)
        finally:timer.cancel()

    async def close(self):
        self.prepare_cancel.set()
        translation_recovery=getattr(self,'translation_recovery',None)
        if translation_recovery is not None:await translation_recovery.close()
        recovery=getattr(self,'asr_recovery',None)
        if recovery is not None:await recovery.close()
        pending = tuple(self.prepare_inflight.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        async with self.prepare_gate:
            for worker in self.workers.values():
                await asyncio.to_thread(worker.close)
            self.workers.clear()
            self.native_speaker=None
            self.native_preview=None
