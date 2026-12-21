"""Session ownership, deletion and separate recovery output regressions."""
import asyncio
import base64
import copy
import tempfile
import unittest
from pathlib import Path
from server.storage.meetings import MeetingLibrary, LibraryError
from server.storage.review import review_retry, recover_audio
from server.pipeline.caption_turns import part_key
from tests.test_meetings import event
from tests.test_snapshots import shot
from tests.test_caption_turns import TEXT, parts, translated

class Backend:
    def __init__(self):self.recognitions=0;self.translations=0;self.entered=asyncio.Event();self.release=asyncio.Event();self.block=False;self.language='en'
    async def prepare(self,languages):return {}
    async def recognize(self,job):
        self.recognitions+=1;self.entered.set()
        if self.block:await self.release.wait()
        return {'type':'cancelled'} if job.cancel.is_set() else {'type':'result','text':'Public fixture only.','language':self.language}
    async def translate(self,job,delta):
        self.translations+=1
        return {'type':'result','text':'검토용 번역 '+job.caption.target}

class ReviewRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=MeetingLibrary(self.root/'archive.sqlite3');self.store.begin('meeting','session',['ko','en']);self.backend=Backend()
    async def asyncTearDown(self):self.store.close();self.temp.cleanup()
    def caption(self,status='translation_error',session='session'):
        self.store.event('meeting',event('source.final',session_id=session,text='Original source.'))
        self.store.event('meeting',event('caption.final',session_id=session,status=status,translation='Original fixed translation.'))
        return self.store.get('meeting')['captions'][-1]
    def recovery(self,**patch):
        return {'meeting_id':'meeting','segment_id':'offline-1','transcript_revision':0,'source':'system','language':'en','target_language':'en','fallback_language':'ko','pcm16':base64.b64encode(b'\x01\x00'*16000).decode(),**patch}
    async def test_session_identity_and_screenshot_sample_survive_reconnect(self):
        first=self.caption();self.store.recording_append('meeting','session','mic',16000,b'\0\0'*16000)
        one=self.store.add_snapshot('meeting','session',shot(session_sample=8000))
        self.store.finish('meeting',False);self.store.begin('meeting','reconnect',['ko','en']);second=self.caption(session='reconnect')
        self.store.recording_append('meeting','reconnect','mic',16000,b'\1\0'*16000)
        two=self.store.add_snapshot('meeting','reconnect',shot(session_sample=12000));self.store.finish('meeting',True)
        detail=self.store.get('meeting');self.assertEqual([c['session_ordinal'] for c in detail['captions']],[0,1]);self.assertEqual(first['start_sample'],second['start_sample'])
        self.assertEqual([(s['session_id'],s['session_sample']) for s in detail['snapshots']],[('session',8000),('reconnect',12000)])
        self.assertEqual(one['session_id'],'session');self.assertEqual(two['session_id'],'reconnect');self.assertEqual([t['first_sample'] for t in detail['recordings']],[16000,16000])
    async def test_part_only_bookmark_is_actionable_and_erasure_cannot_resurrect_gap(self):
        self.store.event('meeting',event('source.final',text=TEXT,parts=parts()));self.store.event('meeting',event('caption.final',text=TEXT,parts=translated(),translation='fixed',status='ok'))
        self.store.update_annotations('meeting',0,{'type':'bookmark','caption_key':part_key('session:u',1),'enabled':True})
        items=self.store.get('meeting')['review_items'];self.assertEqual(len(items),1);self.assertEqual(items[0]['kind'],'bookmark');self.assertFalse(items[0]['retry_eligible'])
        gap=event('audio.gap',start=16000,end_sample=32000);self.store.event('meeting',gap);self.store.event('meeting',gap)
        self.assertEqual(len([i for i in self.store.get('meeting')['review_items'] if i['kind']=='gap']),1)
        self.store.finish('meeting',True)
        with self.store.db:self.store._erase_transcripts(['meeting'],1)
        self.store.event('meeting',gap);self.assertEqual(self.store.get('meeting')['review_items'],[])
    async def test_retry_preserves_fixed_captions_and_rejects_deleted_completion(self):
        self.caption();self.store.finish('meeting',True);before=copy.deepcopy(self.store.get('meeting')['captions']);item=self.store.get('meeting')['review_items'][0]
        value={'meeting_id':'meeting','caption_id':item['id'],'source_hash':item['source_hash']};result=await review_retry(self.store,self.backend,value)
        self.assertEqual(result['captions'],before);self.assertEqual(result['review_items'][0]['retry_translation'],'검토용 번역 en')
        with self.store.db:self.store._erase_transcripts(['meeting'],1,{int(item['id'][1:])})
        with self.assertRaises(LibraryError):self.store.save_review_translation('meeting',item['id'],item['source_hash'],'late')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM review_translations').fetchone()[0],0)
    async def test_recovery_is_separate_idempotent_and_binds_input_routing(self):
        self.caption();self.store.finish('meeting',True);before=self.store.get('meeting')['captions'];value=self.recovery()
        result=await recover_audio(self.store,self.backend,value);again=await recover_audio(self.store,self.backend,value)
        self.assertEqual(result,again);self.assertEqual(self.backend.recognitions,1);self.assertEqual(result['target_language'],'ko');self.assertTrue(result['translation'])
        self.assertEqual(self.store.get('meeting')['captions'],before);self.assertEqual(len(self.store.get('meeting')['recovered_segments']),1)
        for patch in ({'source':'mic'},{'language':'ko'},{'fallback_language':'en'}):
            with self.assertRaises(LibraryError):await recover_audio(self.store,self.backend,{**value,**patch})
    async def test_trash_live_and_transcript_deletion_block_recovery(self):
        with self.assertRaises(LibraryError):await recover_audio(self.store,self.backend,self.recovery())
        self.caption();self.store.finish('meeting',True);self.store.set_trash('meeting',True)
        with self.assertRaises(LibraryError):await recover_audio(self.store,self.backend,self.recovery())
        self.store.set_trash('meeting',False);await recover_audio(self.store,self.backend,self.recovery())
        with self.store.db:self.store._erase_transcripts(['meeting'],1)
        self.assertEqual(self.store.get('meeting')['recovered_segments'],[])
        with self.assertRaises(LibraryError):await recover_audio(self.store,self.backend,self.recovery())
    async def test_interrupted_recovery_drains_and_retry_has_no_duplicate_result(self):
        self.store.finish('meeting',True);self.backend.block=True
        pending=asyncio.create_task(recover_audio(self.store,self.backend,self.recovery()));await self.backend.entered.wait();pending.cancel();await asyncio.sleep(0)
        self.assertFalse(pending.done());self.backend.release.set()
        with self.assertRaises(asyncio.CancelledError):await pending
        self.assertEqual(self.store.get('meeting')['recovered_segments'],[]);self.backend.block=False
        await recover_audio(self.store,self.backend,self.recovery());self.assertEqual(len(self.store.get('meeting')['recovered_segments']),1)
    async def test_invalid_or_oversized_audio_does_not_start_model(self):
        self.store.finish('meeting',True)
        for pcm in ('?', 'A'*1280001,base64.b64encode(b'odd').decode()):
            with self.assertRaises(LibraryError):await recover_audio(self.store,self.backend,self.recovery(pcm16=pcm))
        self.assertEqual(self.backend.recognitions,0)
    async def test_backup_copy_remaps_review_and_recovery_without_losing_original(self):
        self.caption();self.store.event('meeting',event('audio.gap',start=16000,end_sample=32000));self.store.finish('meeting',True)
        item=self.store.get('meeting')['review_items'][0];await review_retry(self.store,self.backend,{'meeting_id':'meeting','caption_id':item['id'],'source_hash':item['source_hash']});await recover_audio(self.store,self.backend,self.recovery())
        backup=self.store.backup_create();target=MeetingLibrary(self.root/'copy'/'archive.sqlite3')
        try:
            revision=target.backup_inspect(backup['path'],backup['manifest'])['target_version'];result=target.merge_commit(backup['path'],backup['manifest'],[{'id':'meeting','action':'copy'}],revision);detail=target.get(result['meeting_ids'][0])
            self.assertNotEqual(detail['captions'][0]['session_id'],'session');self.assertEqual(detail['review_items'][0]['retry_translation'],'검토용 번역 en');self.assertEqual(len(detail['recovered_segments']),1);self.assertEqual(detail['review_items'][1]['session_id'],detail['captions'][0]['session_id'])
            self.assertEqual(len(self.store.get('meeting')['recovered_segments']),1)
        finally:target.close()
    async def test_retry_hash_ignores_annotation_changes_for_saved_and_inflight_results(self):
        failed=[{**p,'status':'translation_error','translation':''} for p in parts()]
        self.store.event('meeting',event('source.final',text=TEXT,parts=parts()))
        self.store.event('meeting',event('caption.final',text=TEXT,parts=failed,status='translation_error'))
        self.store.finish('meeting',True);item=self.store.get('meeting')['review_items'][0]
        request={'meeting_id':'meeting','caption_id':item['id'],'source_hash':item['source_hash']}
        await review_retry(self.store,self.backend,request)
        self.store.update_annotations('meeting',0,{'type':'bookmark','caption_key':part_key('session:u',1),'enabled':True})
        self.store.update_annotations('meeting',1,{'type':'assign_caption','caption_key':part_key('session:u',0),'speaker_id':8})
        self.store.update_annotations('meeting',2,{'type':'rename_speaker','speaker_id':8,'name':'User alias'})
        current=self.store.get('meeting')['review_items'][0]
        self.assertEqual(current['source_hash'],item['source_hash']);self.assertTrue(current['retry_translation'])
        entered=asyncio.Event();release=asyncio.Event()
        async def delayed(job,delta):entered.set();await release.wait();return {'type':'result','text':'inflight result'}
        self.backend.translate=delayed
        task=asyncio.create_task(review_retry(self.store,self.backend,request));await entered.wait()
        self.store.update_annotations('meeting',3,{'type':'bookmark','caption_key':part_key('session:u',1),'enabled':False});release.set()
        self.assertEqual((await task)['review_items'][0]['retry_translation'],'inflight result')
        with self.store.db:self.store.db.execute("UPDATE captions SET text='Actual changed source' WHERE meeting_id='meeting'")
        with self.assertRaises(LibraryError):self.store.save_review_translation('meeting',item['id'],item['source_hash'],'stale')

    async def test_cancellation_during_prepare_drains_thread_for_retry_and_recovery(self):
        import threading
        self.caption();self.store.finish('meeting',True);item=self.store.get('meeting')['review_items'][0]
        for operation,value in [(review_retry,{'meeting_id':'meeting','caption_id':item['id'],'source_hash':item['source_hash']}),(recover_audio,self.recovery())]:
            entered=threading.Event();release=threading.Event();finished=threading.Event()
            async def prepare(_):
                def initialize():entered.set();release.wait(3);finished.set()
                await asyncio.to_thread(initialize)
            self.backend.prepare=prepare
            task=asyncio.create_task(operation(self.store,self.backend,value))
            self.assertTrue(await asyncio.to_thread(entered.wait,1));task.cancel();await asyncio.sleep(.01)
            self.assertFalse(task.done());self.assertFalse(finished.is_set());release.set()
            with self.assertRaises(asyncio.CancelledError):await task
            self.assertTrue(finished.is_set());self.assertEqual(self.backend.recognitions,0);self.assertEqual(self.backend.translations,0)
        self.assertEqual(self.store.get('meeting')['recovered_segments'],[])

    async def test_retention_includes_and_erases_recovery_only_meeting(self):
        from unittest.mock import patch
        from server.storage.retention import DAY,COOLDOWN
        self.store.finish('meeting',True);await recover_audio(self.store,self.backend,self.recovery())
        now=2_000_000_000
        with self.store.db:self.store.db.execute('UPDATE meetings SET ended_at=? WHERE id=?',(now-40*DAY,'meeting'))
        with patch('server.storage.retention.time.time',return_value=now) as clock:
            preview=self.store.retention_preview(30);self.assertEqual(preview['meeting_count'],1)
            self.store.retention_configure(30,0,preview['version'],True);clock.return_value+=COOLDOWN
            self.assertEqual(self.store.retention_sweep()['meetings'],1)
        self.assertEqual(self.store.get('meeting')['recovered_segments'],[])

    async def test_selected_caption_erasure_preserves_unrelated_recovery_outputs(self):
        caption=self.caption();self.store.finish('meeting',True);await recover_audio(self.store,self.backend,self.recovery())
        before=self.store.get('meeting')['recovered_segments']
        preview=self.store.transcript_delete_preview('meeting',[caption['id']]);self.store.transcript_delete('meeting',[caption['id']],preview['version'])
        self.assertEqual(self.store.get('meeting')['captions'],[]);self.assertEqual(self.store.get('meeting')['recovered_segments'],before)
