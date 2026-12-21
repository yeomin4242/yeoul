"""Explicitly reviewed deletion of selected archived utterances, never live drafts."""
import re
import secrets
import time
from .archive import LibraryError

class TranscriptDeletionManagement:
    def transcript_delete_preview(self,identity,caption_ids):
        detail=self.get(identity)
        if detail['status']=='recording' or detail['ended_at'] is None:raise LibraryError('회의를 종료한 뒤 전사를 삭제할 수 있습니다.')
        if detail['trashed_at'] is not None:raise LibraryError('휴지통에서 복원한 뒤 전사를 삭제해 주세요.')
        if not isinstance(caption_ids,list) or not 1<=len(caption_ids)<=200 or any(not isinstance(c,str) or not re.fullmatch(r'C[0-9]{6,}',c) for c in caption_ids) or len(set(caption_ids))!=len(caption_ids):raise LibraryError('삭제할 발화를 1~200개 선택해 주세요.')
        selected=set(caption_ids);items=[c for c in detail['captions'] if c['id'] in selected]
        if len(items)!=len(selected):raise LibraryError('선택한 전사가 바뀌었습니다. 최신 내용을 다시 선택해 주세요.')
        return {'meeting_id':identity,'title':detail['title'],'version':self.backup_version(),'items':items,'caption_count':len(items),'remaining_count':len(detail['captions'])-len(items)}

    def transcript_delete(self,identity,caption_ids,version):
        # Acquire the SQLite write transaction before checking the preview fingerprint.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            preview=self.transcript_delete_preview(identity,caption_ids)
            if not isinstance(version,str) or preview['version']!=version:raise LibraryError('검토 중 보관함이 바뀌었습니다. 삭제할 내용을 다시 검토해 주세요.', 'conflict')
            selected={int(c[1:]) for c in caption_ids}
            result=self._erase_transcripts([identity],time.time(),selected)
            return {'deleted_count':result['captions'],'meeting':self.get(identity)}

class TranscriptDeletionControls:
    def __init__(self,server):self.server=server;self.reviews={}
    async def call(self,name,*args):
        from .meetings import storage_call
        return await storage_call(self.server.library,name,*args)
    async def handle(self,value):
        now=time.monotonic();self.reviews={k:v for k,v in self.reviews.items() if v['expires']>now}
        if value['op']=='transcript_delete_preview':
            preview=await self.call('transcript_delete_preview',value.get('meeting_id'),value.get('caption_ids'))
            while len(self.reviews)>=4:self.reviews.pop(next(iter(self.reviews)))
            token=secrets.token_urlsafe(24);self.reviews[token]={'expires':now+600,'meeting_id':preview['meeting_id'],'caption_ids':[c['id'] for c in preview['items']],'version':preview['version'],'result':None}
            return {**preview,'review_token':token}
        token=value.get('review_token');review=self.reviews.get(token) if isinstance(token,str) else None
        if not review or value.get('confirmed') is not True:raise LibraryError('선택한 전사와 삭제 영향을 먼저 확인해 주세요.')
        if review['result'] is not None:return review['result']
        await self.server.retention.drain()
        await self.server.auto_notes.preempt()
        self.server.composer.yield_to_captions()
        if self.server.busy:raise LibraryError('회의와 AI 작업이 끝난 뒤 전사를 삭제해 주세요.', 'busy')
        self.server.busy=True;self.server.busy_reason='transcript_delete'
        try:
            result=await self.call('transcript_delete',review['meeting_id'],review['caption_ids'],review['version'])
            self.server.voice_continuity.entries.pop(review['meeting_id'],None)
            # Receipts contain retained data only; never cache deleted utterance text.
            self.reviews={k:v for k,v in self.reviews.items() if v['meeting_id']!=review['meeting_id']}
            review['result']=result;self.reviews[token]=review;return result
        finally:self.server.busy=False;self.server.busy_reason=None;self.server.auto_notes.kick()
