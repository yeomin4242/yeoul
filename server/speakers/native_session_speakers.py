"""Event-loop integration of independent speaker regions with immutable captions."""
import asyncio
from collections import deque
from server.storage.annotations import speaker_root

RATE=16000

def attribution(start,end,regions,live=None,gaps=(),merges=None,overlaps=()):
    if end<=start:return {'speaker_id':None,'speaker_status':'pending'}
    candidates=[r for r in [*regions,*([live] if live else [])] if r['start_sample']<end and r['end_sample']>start]
    if any(a<end and b>start for a,b in gaps):
        return {'speaker_id':None,'speaker_status':'unavailable'}
    if sum(max(0,min(end,b)-max(start,a)) for a,b in overlaps)>=int(.2*RATE):return {'speaker_id':None,'speaker_status':'mixed'}
    edges=sorted({start,end,*[max(start,r['start_sample']) for r in candidates],*[min(end,r['end_sample']) for r in candidates]})
    lengths={};raw={};unknown=0;observed=0
    for a,b in zip(edges,edges[1:]):
        owners={r.get('speaker_id') for r in candidates if r['start_sample']<=a and r['end_sample']>=b}
        if not owners:continue
        observed+=b-a
        people={speaker_root(n,merges or {}) for n in owners if n is not None}
        if len(people)>1:return {'speaker_id':None,'speaker_status':'mixed'}
        if not people:unknown+=b-a;continue
        person=next(iter(people));lengths[person]=lengths.get(person,0)+b-a
        raw.setdefault(person,next(n for n in owners if n is not None))
    if len(lengths)>1:
        second=sorted(lengths.values())[-2]
        if second>=int(.4*RATE) or (second>=int(.2*RATE) and second>=.22*max(1,observed)):
            return {'speaker_id':None,'speaker_status':'mixed'}
    if lengths:
        best=max(lengths,key=lengths.get)
        min_span=int(.20*RATE) if (end-start)<int(1.6*RATE) else int(.25*RATE)
        if lengths[best]>=min_span and lengths[best]>=.75*max(1,observed) and lengths[best]>=.5*max(min_span,end-start-int(.8*RATE)):
            rows=[r for r in candidates if r.get('speaker_id') is not None and speaker_root(r['speaker_id'],merges or {})==best]
            return {'speaker_id':raw[best],'speaker_status':'provisional' if rows and all(r.get('provisional',False) for r in rows) else 'matched'}
    return {'speaker_id':None,'speaker_status':'uncertain' if observed else 'pending'}

class NativeSessionSpeakers:
    def __init__(self,session,factory):
        self.session=session
        self.regions={s:deque(maxlen=4096) for s in session.sources}
        self.overlaps={s:deque(maxlen=4096) for s in session.sources}
        self.live={};self.gaps={s:deque(maxlen=1024) for s in session.sources}
        self.reset_tasks={};self.failed=False
        self.service=factory(self.observe,session.speakers,self.snapshot)
    def snapshot(self,registry):
        # The event loop only reads this copy; the worker owns a separate gallery.
        self.session.speakers=registry
    async def start(self):
        await self.service.set_merges(self.session.annotations['merges'])
    def apply(self,caption):
        if self.failed:
            changed=caption.speaker_id is not None or caption.speaker_status!='unavailable'
            caption.speaker_id,caption.speaker_status=None,'unavailable'
            return changed
        result=attribution(caption.start,caption.end,self.regions[caption.source],self.live.get(caption.source),self.gaps[caption.source],self.session.annotations['merges'],self.overlaps[caption.source])
        if result['speaker_id'] is None and result['speaker_status'] in ('pending','uncertain'):
            fb=getattr(caption,'fallback_speaker',None)
            if fb is not None:
                result={'speaker_id':fb[0],'speaker_status':fb[1]}
        if result['speaker_status']in('matched','provisional','mixed'):caption.speech_observed=True
        changed=(caption.speaker_id,caption.speaker_status)!=(result['speaker_id'],result['speaker_status'])
        caption.speaker_id,caption.speaker_status=result['speaker_id'],result['speaker_status']
        return changed
    async def fallback(self,caption,audio):
        if self.failed or not hasattr(self.service,'identify_fallback'):
            return False
        self.apply(caption)
        if caption.speaker_id is not None or caption.speaker_status not in ('pending','uncertain'):
            return False
        if len(audio)<int(.45*RATE)*2:
            return False
        result=await self.service.identify_fallback(audio,allow_new=True)
        number=result.get('speaker_id') if isinstance(result,dict) else None
        if number is None:
            return False
        status='matched' if result.get('speaker_status') in ('matched','new') else 'provisional'
        caption.fallback_speaker=(number,status)
        caption.speaker_id,caption.speaker_status=number,status
        caption.speech_observed=True
        return True
    def _publish_activity(self,event):
        source=event['source']
        if self.session.closed or self.session.paused or self.session.stopping:return
        exposed={k:v for k,v in event.items() if k not in ['type','speaker_scope','event_seq','overlap_spans','preview_internal']}
        if self.gaps[source] and event['input_through_sample']<=self.gaps[source][-1][1]:exposed.update(active=False,speaker_id=None)
        self.session.event('speaker.activity',**exposed)
    def _publish_recent(self,event):
        # A closed acoustic region is past speech, never current activity.
        if self.failed or self.session.closed or self.session.paused or self.session.stopping:return
        source=event['source'];number=event.get('speaker_id')
        start,end,through,origin=(event.get(k) for k in ('start_sample','end_sample','input_through_sample','origin_sample'))
        if type(number) is not int or not 1<=number<=1000000 or event.get('speaker_status') not in {'new','matched','reserved','tracked'} or any(type(v) is not int for v in (start,end,through,origin)):return
        if not 0<=origin<=start<end<=through or end-start<RATE//4 or through-end>2*RATE:return
        if self.gaps[source] and through<=self.gaps[source][-1][1] or any(a<end and b>start for a,b in self.gaps[source]):return
        self.session.event('speaker.recent',source=source,stream_id=event['stream_id'],
            origin_sample=origin,start_sample=start,end_sample=end,input_through_sample=through,
            speaker_id=number,provisional=bool(event.get('provisional',False)))
    def observe(self,event):
        kind=event['type'];source=event.get('source')
        if kind=='speaker.tracking_error':
            self.failed=True;self.live.clear()
            self.session.event('speaker.tracking_error')
            return
        if self.session.closed:return
        if kind=='speaker.preview_activity':
            # Display-only observations never enter caption regions, overlap
            # evidence, or the final word-to-speaker assignment.
            self._publish_activity(event)
            return
        if kind in ('speaker.preview_fallback','speaker.preview_skipped'):
            self.session.event(kind,source=source)
            return
        if kind=='speaker.region':
            self.regions[source].append(event)
            self._publish_recent(event)
            if self.live.get(source,{}).get('start_sample',-1)<=event['end_sample']:self.live.pop(source,None)
        elif kind=='speaker.activity':
            for a,b in event.get('overlap_spans',[]):
                spans=self.overlaps[source]
                if spans and spans[-1][1]>=a:spans[-1]=(spans[-1][0],max(b,spans[-1][1]))
                else:spans.append((a,b))
            start=event.get('region_start_sample')
            if type(start) is int and event.get('active'):
                self.live[source]={'start_sample':start,'end_sample':event['observed_through_sample'],'speaker_id':event['speaker_id'],'provisional':event.get('provisional',False)}
            else:self.live.pop(source,None)
            if not event.get('preview_internal'):self._publish_activity(event)
        for caption in self.session.captions.values():
            if caption.source==source and not caption.locked and self.apply(caption):
                self.session.event('speaker.updated',caption)
    def gap(self,source,start,end):
        spans=self.gaps[source]
        new=not spans or spans[-1][1]<start
        if not new:spans[-1]=(spans[-1][0],max(end,spans[-1][1]))
        else:spans.append((start,end))
        self.live.pop(source,None)
        if new:self.session.event('speaker.tracking_gap',source=source,start_sample=start,end_sample=end)
    async def audio(self,source,raw,start):
        end=start+len(raw)//2
        if self.failed or self.service.closed:
            self.gap(source,start,end);return
        reset=self.reset_tasks.get(source)
        if reset and not reset.done():self.gap(source,start,end);return
        if reset:
            self.reset_tasks.pop(source,None)
            if reset.exception() is not None:
                self.failed=True;self.gap(source,start,end);return
        try:
            if self.service.accepted_end[source]!=start:await self.service.reset_source(source,start)
            if not self.service.offer_audio(source,raw,start):
                self.gap(source,start,end)
                self.reset_tasks[source]=asyncio.create_task(self.service.reset_source(source,end))
        except (RuntimeError,ValueError):
            self.failed=True;self.gap(source,start,end)
    async def barrier(self):
        if not self.failed and not self.service.closed:
            try:
                if self.session.stopping:await self.service.finish()
                else:await self.service.barrier()
            except (RuntimeError,ValueError):self.failed=True
    async def pause(self):
        await self._resets()
        if not self.service.closed and not self.failed:
            for source in self.session.sources:await self.service.reset_source(source,self.session.sources[source].expected)
        self.live.clear()
    async def _resets(self):
        if self.reset_tasks:
            await asyncio.gather(*self.reset_tasks.values(),return_exceptions=True)
            self.reset_tasks.clear()
    async def finish(self):
        await self._resets()
        await self.service.finish()
