import asyncio,copy,json,sqlite3,tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace
from server.pipeline.caption_turns import build_parts,validate_parts,part_key,decoded_parts
from server.storage.annotations import empty_annotations
from server.storage.meetings import MeetingLibrary,generate_notes
from server.intelligence.live_questions import MeetingEvidence
from server.translation.models import ModelPool
from server.pipeline.session import Session,Caption,Job
from server.storage.backups import schema,digest
from server.storage.archive import LibraryError
from tests.test_meetings import event,NotesBackend
from tests.test_word_speakers import region,word
from tests.test_server import FakeModels,until
R=16000
TEXT='Yes. 다음 주에 확인할게요.'
def parts():return build_parts(TEXT,[word('Yes.',0,.3),word(' 다음 주에',.4,.7),word(' 확인할게요.',.7,.9)],0,R,[region(0,.35,1),region(.4,.95,9)])
def translated():return [{**p,'translation':['네.','I will check next week.'][p['index']],'status':'ok'} for p in parts()]

class PartsTests(unittest.TestCase):
 def test_parts_preserve_source_unicode_native_ids_and_clocks(self):
  p=parts();self.assertEqual([x['speaker_id'] for x in p],[1,9]);self.assertEqual(''.join(x['text'] for x in p),TEXT);self.assertEqual(p,validate_parts(p,TEXT,0,R))
 def test_low_asr_probability_is_not_a_boundary_but_number_needs_an_anchor(self):
  p=build_parts('Hi all Yes',[word('Hi',0,.2),word(' all',.2,.4,.1),word(' Yes',.6,.9,.1)],0,R,[region(0,.45,1),region(.6,.95,2)])
  self.assertEqual([x['speaker_id'] for x in p],[1,None]);self.assertEqual(p[0]['text'],'Hi all');self.assertEqual(p[1]['speaker_status'],'uncertain')
 def test_unknown_overlap_and_invalid_or_fragmented_alignment_never_guess(self):
  words=[word('Hi',0,.3),word(' yes',.5,.8)]
  self.assertEqual(build_parts('Hi yes',words,0,R,[],overlaps=[(0,R)]),[])
  for change in [{'text':'wrong'},{'index':True},{'speaker_id':True},{'start_sample':-1},{'status':'invented'}]:
   p=parts();p[0].update(change)
   with self.assertRaises(ValueError):validate_parts(p,TEXT,0,R)
  self.assertEqual(decoded_parts('not json',TEXT,0,R),[])

class StorePartsTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.a=MeetingLibrary(self.root/'a/db.sqlite3');self.b=MeetingLibrary(self.root/'b/db.sqlite3');self.a.begin('meeting','session',['ko','en'])
 async def asyncTearDown(self):self.a.close();self.b.close();self.tmp.cleanup()
 def add(self):
  self.a.event('meeting',event('source.final',text=TEXT,parts=parts(),speaker_status='mixed'))
  self.a.event('meeting',event('caption.final',text=TEXT,parts=translated(),translation='네.\n\nI will check next week.',status='ok',speaker_status='mixed'))
 def test_source_and_translations_freeze_and_parent_corrections_inherit(self):
  self.add();p=self.a.get('meeting')['captions'][0];self.assertEqual([x['translation'] for x in p['parts']],['네.','I will check next week.'])
  key=p['key'];self.a.update_annotations('meeting',0,{'type':'assign_caption','caption_key':key,'speaker_id':5});self.a.update_annotations('meeting',1,{'type':'assign_caption','caption_key':part_key(key,1),'speaker_id':9})
  who=self.a.get('meeting')['captions'][0]['parts'];self.assertEqual([x['effective_speaker_id'] for x in who],[5,9])
  self.a.update_annotations('meeting',2,{'type':'bookmark','caption_key':key,'enabled':True});self.assertEqual([p['bookmarked'] for p in self.a.get('meeting')['captions'][0]['parts']],[True,False])
  before=copy.deepcopy(self.a.get('meeting')['captions']);bad=translated();bad[0]['speaker_id']=70
  self.a.event('meeting',event('source.final',text='late',parts=[]));self.a.event('meeting',event('caption.final',parts=bad,translation='late',status='error'))
  self.assertEqual(self.a.get('meeting')['captions'],before)
 async def test_summaries_questions_and_exports_use_each_source_part_with_same_citation(self):
  self.add();self.a.finish('meeting',True);b=NotesBackend();await generate_notes(self.a,b,'meeting');material='\n'.join(text for text,stage in b.calls);self.assertIn('speaker 9',material);self.assertIn('speaker 1',material)
  opts={'notes':True,'transcript':True,'memo':False,'screens':False}
  for fmt in ['markdown','text','csv']:
   value=self.a.export_meeting('meeting',fmt,opts)['content'];self.assertIn('화자 9',value);self.assertIn('I will check next week.',value)
  value=json.loads(self.a.export_meeting('meeting','json',opts)['content']);self.assertEqual(len(value['captions']),1);self.assertEqual(len(value['captions'][0]['parts']),2)
  evidence=MeetingEvidence();evidence.observe(event('source.final',text=TEXT,parts=parts()));items,_,meta=evidence.snapshot('meeting',empty_annotations());self.assertEqual(meta['caption_count'],meta['available_caption_count']);self.assertEqual([x['speaker']['number'] for x in items],[1,9]);self.assertEqual(items[1]['reference'],'session:u.part.1')
  altered=parts();altered[1]['speaker_id']=80;evidence.observe(event('caption.final',parts=altered,speaker_status='mixed'));self.assertEqual(evidence.snapshot('meeting',empty_annotations())[0][1]['speaker']['number'],9)
  evidence.observe(event('speaker.updated',speaker_id=88,speaker_status='matched'));self.assertIsNone(evidence.captions['session:u']['speaker_id'])
 def test_backup_restore_merge_remaps_child_annotations_and_erasure_reserves_numbers(self):
  self.add();self.a.finish('meeting',True);key='session:u.part.1';self.a.update_annotations('meeting',0,{'type':'bookmark','caption_key':key,'enabled':True});self.a.update_annotations('meeting',1,{'type':'assign_caption','caption_key':key,'speaker_id':9})
  b=self.a.backup_create();review=self.b.backup_inspect(b['path'],b['manifest']);self.b.backup_restore(b['path'],b['manifest'],review['target_version']);self.assertTrue(self.b.get('meeting')['captions'][0]['parts'][1]['bookmarked'])
  version=self.b.backup_version();review=self.b.merge_preview(b['path'],b['manifest'],[{'id':'meeting','action':'copy'}],version);result=self.b.merge_commit(b['path'],b['manifest'],review['selection'],version)
  copied=next(m for m in self.b.list() if m['id']!='meeting');p=self.b.get(copied['id'])['captions'][0]['parts'][1];self.assertNotEqual(p['key'],key);self.assertTrue(p['bookmarked']);self.assertEqual(p['effective_speaker_id'],9)
  with self.a.db:self.a._erase_transcripts(['meeting'],time.time())
  self.assertEqual(self.a.get('meeting')['captions'],[]);self.assertFalse(self.a.annotations('meeting')['bookmarks']);self.assertFalse(self.a.annotations('meeting')['overrides']);self.assertGreaterEqual(self.a.transcript_storage('meeting')['next_speaker_number'],10)
 def test_old_backup_schema_only_column_migrates_and_unknown_schema_still_rejected(self):
  self.a.finish('meeting',True);b=self.a.backup_create()
  with sqlite3.connect(b['path']) as db:
   db.execute('ALTER TABLE captions DROP COLUMN parts');b['manifest'].update(schema=schema(db))
  b['manifest'].update(bytes=Path(b['path']).stat().st_size,sha256=digest(b['path']))
  review=self.b.backup_inspect(b['path'],b['manifest']);self.b.backup_restore(b['path'],b['manifest'],review['target_version']);self.assertIn('parts',[r[1] for r in self.b.db.execute('PRAGMA table_info(captions)')])
  with sqlite3.connect(b['path']) as db:db.execute('CREATE TABLE surprise(n)');b['manifest'].update(schema=schema(db))
  b['manifest'].update(bytes=Path(b['path']).stat().st_size,sha256=digest(b['path']))
  with self.assertRaises(LibraryError):self.b.backup_inspect(b['path'],b['manifest'])
 def test_invalid_parts_in_backup_rejected_before_restore(self):
  self.add();self.a.finish('meeting',True);b=self.a.backup_create()
  with sqlite3.connect(b['path']) as db:db.execute("UPDATE captions SET parts='{}'")
  b['manifest'].update(bytes=Path(b['path']).stat().st_size,sha256=digest(b['path']))
  with self.assertRaises(LibraryError):self.b.backup_inspect(b['path'],b['manifest'])

class StreamingPartsTests(unittest.IsolatedAsyncioTestCase):
 async def test_real_session_pipeline_opt_in_and_legacy_fallback(self):
  for enabled in (False,True):
   backend=FakeModels();events=[];s=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append);self.addAsyncCleanup(s.close)
   class Native:
    failed=False;regions={'mic':[region(0,.35,1),region(.4,.95,9)]};live={};gaps={'mic':[]};overlaps={'mic':[]}
    async def barrier(self):pass
    def apply(self,c):c.speaker_id=None;c.speaker_status='mixed'
    async def close(self):pass
    async def finish(self):pass
   s.native_speakers=Native();s.caption_turns=enabled
   async def recognize(job):return {'type':'result','text':TEXT,'word_timings':[word('Yes.',0,.3),word(' 다음 주에',.4,.7),word(' 확인할게요.',.7,.9)]}
   async def translate(job,callback):
    if job.parts:
     for i,t in enumerate(['네.','I will check next week.']):callback({'part_index':i,'text_delta':t})
     await asyncio.sleep(.01)
     return {'type':'result','text':'네.\n\nI will check next week.','parts':['네.','I will check next week.'],'part_statuses':['ok','ok']}
    return {'type':'result','text':'legacy'}
   backend.recognize=recognize;backend.translate=translate
   c=Caption('mic','ko','en',0);c.end=R;s.captions[c.identity]=c;s.schedule_asr(c,b'\0\0'*R,True);await until(lambda:c.locked)
   final=next(e for e in events if e['type']=='caption.final');self.assertEqual('parts' in final,enabled)
   if enabled:
    self.assertEqual([p['translation'] for p in final['parts']],['네.','I will check next week.']);self.assertTrue(any(e['type']=='translation.part_delta' for e in events));before=copy.deepcopy(final);s.delta(c.desired,{'part_index':0,'text_delta':'late'});self.assertEqual(final,before)
 async def test_model_adapter_serial_parts_cancellation_and_deadline_ack(self):
  entered=threading.Event();seen=[]
  class Worker:
   def call(self,payload,cancel,callback):
    seen.append(payload['text'])
    if payload['text']=='wait':entered.set();cancel.wait(2);return {'type':'cancelled'}
    raw=json.dumps([t.upper() for t in payload['source_parts']])
    for ch in raw:callback({'text_delta':ch})
    return {'type':'result','text':raw}
  pool=ModelPool();pool.workers={'qwen':Worker()};c=Caption('mic','ko','en',0);j=Job(c,1,True,text='one two',parts=('one','two'));d=[]
  value=await pool.translate(j,d.append);self.assertEqual(value['parts'],['ONE','TWO']);self.assertEqual(sorted({v['part_index'] for v in d}),[0,1]);self.assertEqual(seen,['one two'])
  j=Job(c,2,True,text='wait',parts=('wait','never'));j.created=time.monotonic()-19.95;value=await pool.translate(j,d.append);self.assertEqual(value['type'],'cancelled');self.assertEqual(j.reason,'translation_deadline');self.assertNotIn('never',seen)

class PartPunctuationOwnershipTests(unittest.TestCase):
 def test_punctuation_stays_with_previous_phrase_when_voice_changes_at_comma(self):
  text='Hello Alex, please begin the tasting.'
  words=[word('Hello',0,.2),word(' Alex',.2,.5),word(',',.5,.6),word(' please',.6,.7),word(' begin',.7,.9),word(' the',.9,1.1),word(' tasting.',1.1,1.4)]
  p=build_parts(text,words,0,2*R,[region(0,.5,1),region(.5,1.5,2)],language='en')
  self.assertEqual(len(p),2);self.assertEqual(p[0]['text'],'Hello Alex,');self.assertEqual(p[1]['text'],' please begin the tasting.')
