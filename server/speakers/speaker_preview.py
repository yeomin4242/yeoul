"""Fast live view; slow path exclusively owns gallery and final regions.

Shares resident native weights; owns a separate official ultra-low-latency cache.
Never enrolls, reserves or updates a voice reference. All IDs come from the causal
slow-path gallery. Existing acoustic match thresholds are unchanged.
"""
from .speaker_tracking import SpeakerTracker

class ReadOnlyGallery:
    def __init__(self,gallery):self.gallery=gallery
    def __getattr__(self,key):return getattr(self.gallery,key)
    def identify(self,a,update=False,**kw):
        lookup=getattr(self.gallery,'preview_identify',None)
        return lookup(a) if lookup else self.gallery.identify(a,False,allow_new=False)
    def probe_identify(self,a,slot,allow_new,allow_reserve,**kw):return self.identify(a)
    def release_reservations(self,*args):pass

class PreviewTracker(SpeakerTracker):
    def discard(self):
        # This cache never supplies caption evidence. Avoid encoding an obsolete
        # last region just to close a display-only stream.
        self.current=None
        self.finish()

    def _recognize(self,end):
        super()._recognize(end)
        if self.current is None or self.current['speaker_status']=='mixed' or self.current['speaker_id'] is not None and not self.current.get('provisional',False):return
        looked=self._probe(end,1.0,self.current['slot'],False)
        if looked and looked[1].get('speaker_id') is not None:
            number=looked[1]['speaker_id'];self.slot_members[self.current['slot']].add(number)
            self.bindings[self.current['slot']]={'speaker_id':number,'observed_s':end*.01}
            self.current.update(speaker_id=number,speaker_status='matched',provisional=True)

