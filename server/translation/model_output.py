"""Remove a leading model reasoning envelope before publishing streamed text."""


class VisibleText:
    OPEN='<think>'
    CLOSE='</think>'

    def __init__(self):
        self.phase='prefix'
        self.pending=''

    def push(self,text):
        if self.phase=='answer':return text
        self.pending+=text
        while True:
            if self.phase=='reasoning':
                position=self.pending.find(self.CLOSE)
                if position<0:
                    # Keep only enough suffix to match a split closing marker.
                    self.pending=self.pending[-(len(self.CLOSE)-1):]
                    return ''
                self.pending=self.pending[position+len(self.CLOSE):]
                self.phase='prefix'
            candidate=self.pending.lstrip()
            if candidate.startswith(self.CLOSE):
                self.pending=candidate[len(self.CLOSE):]
                continue
            if candidate.startswith(self.OPEN):
                self.pending=candidate[len(self.OPEN):]
                self.phase='reasoning'
                continue
            if not candidate or self.OPEN.startswith(candidate) or self.CLOSE.startswith(candidate):return ''
            self.phase='answer';self.pending=''
            return candidate

    def finish(self):
        # A truncated leading control marker or unfinished envelope is not text.
        return ''
