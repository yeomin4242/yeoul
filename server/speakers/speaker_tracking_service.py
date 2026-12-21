"""Optional meeting owner for native speaker tracking, independent of ASR audio.

Models are supplied by the caller. One ordered worker owns both input caches and
all gallery mutations; public callbacks execute on the calling event loop.
ModelPool supplies this service to Session when native diarization is ready.
"""
import asyncio
from .speaker_tracking import SpeakerTracker
from .tracking_registry import TrackingRegistry
from .speaker_preview import PreviewTracker,ReadOnlyGallery
from server.storage.annotations import speaker_number,speaker_root
from .speakers import SpeakerRegistry,Voice,unit

RATE = 16000

class SpeakerTrackingService:
    def __init__(self, native, encoder, detector, emit, *, registry=None,
                 max_pending_samples=2*RATE, reference_refresh=True, on_registry=None, preview_native=None):
        if type(max_pending_samples) is not int or not RATE <= max_pending_samples <= 12*RATE:
            raise ValueError('Invalid speaker queue budget')
        if type(reference_refresh) is not bool:
            raise ValueError('Invalid reference refresh mode')
        self.native, self.encoder, self.detector = native, encoder, detector
        self.preview_native=preview_native
        self._preview_owned={}
        self._preview_failed=set()
        self._preview_lag_budget=min(RATE//2,max_pending_samples//4)
        self.registry = registry if registry is not None else TrackingRegistry()
        self.emit = emit
        self.on_registry=on_registry or (lambda value:None)
        self._registry_stamp=None
        self.max_pending_samples = max_pending_samples
        self.reference_refresh = reference_refresh
        self.accepted_end = {'mic':0,'system':0}
        self.pending_samples = {'mic':0,'system':0}
        self._processed_end = {'mic':0,'system':0}
        self._owned, self._resetting = {}, {}
        self._queue = asyncio.Queue(maxsize=64)
        self._closing = self.closed = False
        self._finish_task = None
        self._failure = None
        self._event_seq = 0
        self._events = []
        self._task = asyncio.create_task(self._run())

    def _check(self):
        if self._failure is not None:
            raise RuntimeError('Speaker tracking failed')
        if self._closing or self.closed:
            raise ValueError('Speaker tracking is closed')

    def offer_audio(self, source, raw, sample_start):
        self._check()
        if source not in self.accepted_end or source in self._resetting:
            raise ValueError('Speaker source unavailable')
        if type(sample_start) is not int or sample_start != self.accepted_end[source]:
            raise ValueError('Non-contiguous speaker input')
        if not isinstance(raw,bytes) or not raw or len(raw)%2 or len(raw)>RATE*2:
            raise ValueError('Invalid speaker PCM16 block')
        samples=len(raw)//2
        # Refusal is explicit. The caller must retry or reset after a real gap;
        # advancing the clock here would silently conceal unprocessed speech.
        if self.pending_samples[source]+samples>self.max_pending_samples or self._queue.full():
            return False
        self._queue.put_nowait(('audio',source,(raw,sample_start),None))
        self.pending_samples[source]+=samples
        self.accepted_end[source]+=samples
        return True

    async def barrier(self):
        self._check()
        return await self._command('barrier',None,None)

    async def identify_fallback(self, audio, *, allow_new=True):
        self._check()
        return await self._command('fallback',None,(bytes(audio),bool(allow_new)))

    async def set_merges(self, merges):
        self._check()
        if not isinstance(merges,dict) or len(merges)>1024:
            raise ValueError('Invalid speaker merges')
        snapshot={}
        for key,value in merges.items():
            if not isinstance(key,str) or not key.isascii() or not key.isdecimal() or str(int(key))!=key:
                raise ValueError('Invalid speaker merge key')
            speaker_number(int(key));speaker_number(value)
            snapshot[key]=value
        for key in snapshot:speaker_root(int(key),snapshot)
        return await self._command('merges',None,snapshot)

    async def reset_source(self, source, next_sample):
        self._check()
        if source not in self.accepted_end or source in self._resetting or type(next_sample) is not int or next_sample<self.accepted_end[source]:
            raise ValueError('Invalid speaker input reset')
        identity=object()
        self._resetting[source]=identity
        operation=asyncio.create_task(self._command('reset',source,next_sample))
        def settled(task):
            failed=task.cancelled() or task.exception() is not None
            if failed and self._resetting.get(source) is identity:
                self._resetting.pop(source,None)
        operation.add_done_callback(settled)
        # Caller cancellation leaves the queued transaction owned by the actor.
        await asyncio.shield(operation)

    async def finish(self):
        if self._finish_task is not None:
            await asyncio.shield(self._finish_task)
            return
        if self._closing or self.closed:
            await self._task
            return
        self._closing=True
        async def finish_owned():
            await self._command('finish',None,None)
            await self._task
        self._finish_task=asyncio.create_task(finish_owned())
        # The initiating waiter may time out while the queue is full. Keep the
        # transaction alive and observe any failure even if nobody waits again.
        def observe(task):
            if not task.cancelled():task.exception()
        self._finish_task.add_done_callback(observe)
        await asyncio.shield(self._finish_task)

    async def _command(self, kind, source, value):
        if self._task.done():
            await self._task
            raise ValueError('Speaker tracking is closed')
        future=asyncio.get_running_loop().create_future()
        await self._queue.put((kind,source,value,future))
        # A preceding inference may have failed while a full queue was waiting.
        if (self._failure is not None or self._task.done()) and not future.done():
            future.set_exception(RuntimeError('Speaker tracking failed'))
        return await asyncio.shield(future)

    def _event(self, kind, source, stream, value):
        if kind=='speaker.region':
            value={**value,'start_sample':stream.origin_sample+round(value['start']*RATE),
                   'end_sample':stream.origin_sample+round(value['end']*RATE),
                   'input_through_sample':stream.origin_sample+stream.input_samples}
        elif kind=='speaker.activity' and self.preview_native is not None and source not in self._preview_failed:
            value={**value,'preview_internal':True}
        self._events.append({'type':kind,'source':source,'stream_id':stream.identity,
                             'speaker_scope':self.registry.scope,**value,'origin_sample':stream.origin_sample})

    def _stream(self, source, start):
        if source not in self._owned:
            native=self.native.stream(origin_sample=start)
            tracker=SpeakerTracker(source,native.identity,self.encoder,self.detector.stream(),registry=self.registry,
                origin_sample=start,reference_refresh=self.reference_refresh,
                on_region=lambda v:self._event('speaker.region',source,native,v),
                on_activity=lambda v:self._event('speaker.activity',source,native,v))
            self._owned[source]=(native,tracker)
        return self._owned[source]

    def _preview_stream(self,source,start):
        if source not in self._preview_owned:
            native=self.preview_native.stream(origin_sample=start)
            tracker=PreviewTracker(source,native.identity,self.encoder,self.detector.stream(),
                registry=ReadOnlyGallery(self.registry),origin_sample=start,reference_refresh=False,
                on_activity=lambda value:self._event('speaker.preview_activity',source,native,value))
            self._preview_owned[source]=(native,tracker)
        return self._preview_owned[source]

    def _finish_preview(self,source):
        pair=self._preview_owned.pop(source,None)
        if pair is None:return
        native,tracker=pair
        try:
            tracker.append_audio(b'',self._processed_end[source],final=True)
            self._consume(native,tracker,native.finish())
        finally:
            try:native.finish()
            finally:tracker.finish()

    def _preview_audio(self,source,raw,start):
        if self.preview_native is None or source in self._preview_failed:return
        try:
            lag=max(self.accepted_end[name]-self._processed_end[name] for name in self.accepted_end)
            if lag>self._preview_lag_budget:
                if source in self._preview_owned:
                    self._discard_preview(source)
                    self._events.append({'type':'speaker.preview_skipped','source':source,'speaker_scope':self.registry.scope})
                return
            native,tracker=self._preview_stream(source,start)
            tracker.append_audio(raw,start)
            self._consume(native,tracker,native.append_audio(raw,start))
        except Exception:
            # An optional display cache must not take down caption attribution.
            # Finishing clears its last public number; subsequent slow activity
            # resumes normal display after its clock catches up.
            self._preview_failed.add(source)
            try:self._discard_preview(source)
            except Exception:pass
            self._events.append({'type':'speaker.preview_fallback','source':source,'speaker_scope':self.registry.scope})

    def _discard_preview(self,source):
        pair=self._preview_owned.pop(source,None)
        if pair:
            native,tracker=pair
            try:native.discard()
            finally:tracker.discard()

    def _close_preview(self,source):
        try:self._finish_preview(source)
        except Exception:
            self._preview_failed.add(source)
            self._events.append({'type':'speaker.preview_fallback','source':source,'speaker_scope':self.registry.scope})

    def _consume(self, native, tracker, chunks):
        for chunk in chunks:
            tracker.consume(chunk.stream_id,chunk.start_frame,chunk.active,chunk.strong,chunk.input_end_sample)

    def _finish_source(self, source):
        owned=self._owned.pop(source,None)
        if owned is None:
            self._close_preview(source)
            return
        native,tracker=owned
        try:
            tracker.append_audio(b'',self._processed_end[source],final=True)
            self._consume(native,tracker,native.finish())
        finally:
            # Both paths release PCM even if model finalization fails.
            try:
                try:native.finish()
                finally:tracker.finish()
            finally:self._close_preview(source)

    def _process(self, kind, source, value):
        self._events=[]
        if kind=='audio':
            raw,start=value
            native,tracker=self._stream(source,start)
            tracker.append_audio(raw,start)
            self._consume(native,tracker,native.append_audio(raw,start))
            self._processed_end[source]=start+len(raw)//2
            self._preview_audio(source,raw,start)
        elif kind=='merges':
            self.registry.merges=value
        elif kind=='reset':
            self._finish_source(source)
            self._processed_end[source]=value
            self._preview_failed.discard(source)
        elif kind=='finish':
            for name in dict.fromkeys([*self._owned,*self._preview_owned]):self._finish_source(name)
        elif kind=='fallback':
            raw,allow_new=value
            try:
                analysis=self.encoder.encode(raw,True,allow_short_match=True)
            except TypeError:
                analysis=self.encoder.encode(raw,True)
            result={'speaker_id':None,'speaker_status':analysis.get('status','unavailable')}
            if analysis.get('status')=='ok':
                clean_new=bool(allow_new and not analysis.get('short_match_only') and analysis.get('duration',0)>=1.6 and analysis.get('speech_s',0)>=1.4 and analysis.get('overlap_s',0)<0.15)
                enriched={**analysis,'context_quality':{'status':'ok'} if clean_new else {'status':'insufficient'}}
                result=self.registry.identify(enriched,update=False,allow_new=False)
                if result.get('speaker_id') is None and clean_new and self.registry.novel(analysis) and self.registry._count()<1024 and self.registry.next_number<=1000000:
                    if analysis.get('duration',0)>=2.4:
                        result=SpeakerRegistry.identify(self.registry,analysis,update=False,allow_new=True,merges=self.registry.merges)
                    else:
                        number=self.registry.next_number;self.registry.next_number+=1
                        ch=analysis.get('channel_embedding')
                        self.registry.pending_voices.append(Voice(number,[unit(analysis['embedding'])],[] if ch is None else [unit(ch)],not analysis.get('narrowband',False)))
                        self.registry.revision+=1
                        result={'speaker_id':number,'speaker_status':'reserved'}
            stamp=(self.registry.revision,self.registry.next_number,tuple(sorted(self.registry.merges.items())))
            snapshot=None
            if stamp!=self._registry_stamp:
                snapshot=SpeakerRegistry(self.registry.next_number);snapshot.scope=self.registry.scope;snapshot.revision=self.registry.revision
                snapshot.voices=[Voice(v.number,[x.copy() for x in v.samples],[x.copy() for x in v.channel_samples],v.fullband) for v in self.registry.voices]
                snapshot.pending_voices=[Voice(v.number,[x.copy() for x in v.samples],[x.copy() for x in v.channel_samples],v.fullband) for v in self.registry.pending_voices]
                self._registry_stamp=stamp
            return self._events,result,snapshot
        stamp=(self.registry.revision,self.registry.next_number,tuple(sorted(self.registry.merges.items())))
        snapshot=None
        if stamp!=self._registry_stamp:
            snapshot=SpeakerRegistry(self.registry.next_number);snapshot.scope=self.registry.scope;snapshot.revision=self.registry.revision
            snapshot.voices=[Voice(v.number,[x.copy() for x in v.samples],[x.copy() for x in v.channel_samples],v.fullband) for v in self.registry.voices]
            snapshot.pending_voices=[Voice(v.number,[x.copy() for x in v.samples],[x.copy() for x in v.channel_samples],v.fullband) for v in self.registry.pending_voices]
            self._registry_stamp=stamp
        return self._events,dict(self._processed_end),snapshot

    def _cleanup(self):
        self._events=[]
        for source in dict.fromkeys([*self._owned,*self._preview_owned]):
            try:self._finish_source(source)
            except Exception:pass
        self._events=[]

    async def _run(self):
        current=None
        try:
            while True:
                current=await self._queue.get()
                kind,source,value,future=current
                try:
                    operation=asyncio.create_task(asyncio.to_thread(self._process,kind,source,value))
                    try:
                        events,watermarks,snapshot=await asyncio.shield(operation)
                    except asyncio.CancelledError:
                        # Native inference cannot be killed safely; let its
                        # single owner settle before releasing its cache.
                        await asyncio.gather(operation,return_exceptions=True)
                        raise
                    if snapshot is not None:self.on_registry(snapshot)
                    if kind=='reset':
                        self.accepted_end[source]=value
                        self._resetting.pop(source,None)
                    for event in events:
                        self._event_seq+=1
                        self.emit({**event,'event_seq':self._event_seq})
                    if future is not None and not future.done():future.set_result(watermarks)
                    if kind=='finish':return
                finally:
                    if kind=='audio':self.pending_samples[source]-=len(value[0])//2
                    self._queue.task_done()
                current=None
        except (Exception,asyncio.CancelledError) as error:
            self._failure=True
            self._closing=True
            if current is not None and current[3] is not None and not current[3].done():
                current[3].set_exception(RuntimeError('Speaker tracking failed'))
            while not self._queue.empty():
                kind,source,value,future=self._queue.get_nowait()
                if kind=='audio':self.pending_samples[source]-=len(value[0])//2
                if future is not None and not future.done():future.set_exception(RuntimeError('Speaker tracking failed'))
                self._queue.task_done()
            await asyncio.to_thread(self._cleanup)
            if isinstance(error,asyncio.CancelledError):raise
            self.emit({'type':'speaker.tracking_error','speaker_scope':self.registry.scope})
        finally:
            # Commands already waiting for queue room may have resumed while
            # cache cleanup awaited its owner thread.
            while not self._queue.empty():
                kind,source,value,future=self._queue.get_nowait()
                if kind=='audio':self.pending_samples[source]-=len(value[0])//2
                if future is not None and not future.done():future.set_exception(RuntimeError('Speaker tracking failed'))
                self._queue.task_done()
            self.closed=True
