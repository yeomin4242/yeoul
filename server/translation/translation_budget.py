"""Bounded outage allowance; source versions and inference budgets stay fixed."""
from collections import deque
import time

class RecoveryClock:
    def __init__(self,now=time.monotonic):
        self.now=now;self.started=None;self.intervals=deque(maxlen=8)
    def begin(self):
        if self.started is None:self.started=self.now()
        return self.started
    def end(self,token):
        if self.started is not None and token==self.started:
            self.intervals.append((self.started,self.now()));self.started=None
    def allowance(self,created):
        now=self.now();intervals=list(self.intervals)
        if self.started is not None:intervals.append((self.started,now))
        return min(25.,sum(max(0.,min(end,now)-max(start,created))for start,end in intervals))
    def remaining(self,created):return 20+self.allowance(created)-(self.now()-created)
    def recent(self):
        return self.started is not None or bool(self.intervals and self.now()-self.intervals[-1][1]<25)
