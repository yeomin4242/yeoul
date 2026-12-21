import asyncio,csv,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary,LibraryError
from tests.test_meetings import event
from tests.test_server import FakeModels
from tests.test_snapshots import shot

ALL={'notes':True,'transcript':True,'memo':True,'screens':True}
DEFAULT={**ALL,'memo':False,'screens':False}
class ExportTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=MeetingLibrary(Path(self.tmp.name)/'db.sqlite3');s=self.store
  s.begin('a','first:connection',['ko','en'])
  s.event('a',{**event('source.final',text='첫 발언 ខ្មែរ বাংলা Русский',speaker_id=1,speaker_status='new'),'session_id':'first:connection'})
  s.event('a',{**event('caption.final',text='첫 발언 ខ្មែរ বাংলা Русский',translation='Translation line 1\nline 2, "quoted"',status='ok',speaker_id=1,speaker_status='new'),'session_id':'first:connection'})
  self.screen=s.add_snapshot('a','first:connection',{**shot(),'ocr_text':'Long OCR '+('자료 '*1200)})
  s.finish('a',False,'연결 중단 구간')
  s.begin('a','second',['ko','en']);s.event('a',{**event('source.final',utterance='returned',text='Returned voice',language='en',target_language='ko',speaker_id=1,speaker_status='matched'),'session_id':'second'});s.event('a',{**event('caption.final',utterance='returned',text='Returned voice',translation='복귀',status='ok',speaker_id=1,speaker_status='matched'),'session_id':'second'});s.finish('a',True)
  self.key=s.get('a')['captions'][0]['key']
  for operation in [{'type':'rename_speaker','speaker_id':2,'name':'민수'}, {'type':'assign_caption','caption_key':self.key,'speaker_id':2}, {'type':'bookmark','caption_key':self.key,'enabled':True},{'type':'save_raw_notes','text':'Private memo 123'}]:
   s.update_annotations('a',s.annotations('a')['revision'],operation)
  s.save_generated_notes('a','## 결정\n원래 정리 [C000001] [N000001] ['+self.screen['id']+']',{'C000001':'quoted speech','N000001':'private quoted memo',self.screen['id']:'private quoted OCR'},0)
  s.update_metadata('a',0,{'title':'=Budget/../회의:*?','tags':['Asker'],'folder':'Project'})
 def tearDown(self):self.store.close();self.tmp.cleanup()
 async def test_json_scope_full_ocr_speaker_correction_reconnect_and_immutable_store(self):
  before=self.store.get('a');result=self.store.export_meeting('a','json',ALL);data=json.loads(result['content'])
  self.assertEqual(data['version'],1);self.assertEqual([c['connection'] for c in data['captions']],[1,2]);self.assertEqual(data['captions'][1]['text'],'Returned voice')
  first=data['captions'][0];self.assertEqual(first['speaker_id'],1);self.assertEqual(first['effective_speaker_id'],2);self.assertEqual(first['speaker_label'],'화자 2 · 민수');self.assertTrue(first['speaker_corrected']);self.assertTrue(first['bookmarked'])
  self.assertEqual(data['personal_memo'],'Private memo 123');self.assertGreater(len(data['screens'][0]['ocr_text']),2000)
  self.assertNotIn('jpeg_base64',result['content']);self.assertNotIn('thumbnail',result['content']);self.assertNotIn('/',result['filename']);self.assertNotIn(':',result['filename'])
  self.assertEqual(result['bytes'],len(result['content'].encode()));self.assertEqual(self.store.get('a'),before)
  data=json.loads(self.store.export_meeting('a','json',DEFAULT)['content']);self.assertIsNone(data['personal_memo']);self.assertEqual(data['screens'],[]);self.assertEqual(data['notes']['sources'],{'C000001':'quoted speech'})
  empty=json.loads(self.store.export_meeting('a','json',{'notes':True,'transcript':False,'memo':False,'screens':False})['content']);self.assertEqual(empty['captions'],[]);self.assertEqual(empty['notes']['sources'],{})
 async def test_markdown_text_and_csv_preserve_quotes_unicode_metadata_and_formula_protection(self):
  for format in ['markdown','text','csv']:
   result=self.store.export_meeting('a',format,ALL);self.assertIn('ខ្មែរ বাংলা Русский',result['content']);self.assertIn('민수',result['content']);self.assertIn('C000001',result['content']);self.assertIn('Private memo 123',result['content'])
  md=self.store.export_meeting('a','markdown',ALL)['content'];self.assertIn('## 결정\n원래 정리',md);self.assertIn('연결 2',md)
  with self.store.db:self.store.db.execute('UPDATE captions SET text=? WHERE row_id=1',(' \t=HYPERLINK("danger")\nnew line',))
  rows=list(csv.DictReader(io.StringIO(self.store.export_meeting('a','csv',ALL)['content'].lstrip('\ufeff'))))
  self.assertEqual(rows[0]['text'],"'=Budget/../회의:*?");self.assertTrue(next(r for r in rows if r['kind']=='caption')['text'].startswith("' \t="));self.assertIn('new line',next(r for r in rows if r['kind']=='caption')['text'])
  self.assertEqual(next(r for r in rows if r['kind']=='caption')['translation'],'Translation line 1\nline 2, "quoted"')
 async def test_validation_trash_recording_limits_and_no_cross_meeting_data(self):
  for format,options in [('html',ALL),('json',{}),('json',{**ALL,'extra':True}),('json',{k:False for k in ALL}),('json',{**ALL,'notes':1})]:
   with self.assertRaises(LibraryError):self.store.export_meeting('a',format,options)
  with self.assertRaises(LibraryError):self.store.export_meeting('missing','json',ALL)
  self.store.update_metadata('a',1,{'title':'가'*200});self.assertLessEqual(len(self.store.export_meeting('a','json',ALL)['filename'].encode()),240)
  self.store.begin('other','s3',['ko','en']);self.store.event('other',{**event('source.final',text='SECRET OTHER MEETING'),'session_id':'s3'})
  with self.assertRaises(LibraryError):self.store.export_meeting('other','json',ALL)
  self.assertNotIn('SECRET OTHER MEETING',self.store.export_meeting('a','json',ALL)['content'])
  self.store.set_trash('a',True)
  with self.assertRaises(LibraryError):self.store.export_meeting('a','json',ALL)
  self.store.set_trash('a',False)
  with patch('server.storage.exports.MAX_EXPORT_BYTES',5):
   with self.assertRaises(LibraryError):self.store.export_meeting('a','json',ALL)
 async def test_authenticated_export_rpc_roundtrip_and_failure(self):
  app=CaptionServer(FakeModels(),'private-test-token',library=self.store)
  async with serve(app.handle,'127.0.0.1',0,process_request=app.http,max_size=2*1024*1024) as server:
   port=server.sockets[0].getsockname()[1]
   async with connect(f'ws://127.0.0.1:{port}/library',additional_headers={'Authorization':'Bearer private-test-token'}) as ws:
    await ws.send(json.dumps({'op':'export','meeting_id':'a','format':'json','options':DEFAULT}));r=json.loads(await ws.recv());self.assertTrue(r['ok']);self.assertEqual(json.loads(r['result']['content'])['meeting']['id'],'a')
   async with connect(f'ws://127.0.0.1:{port}/library',additional_headers={'Authorization':'Bearer private-test-token'}) as ws:
    await ws.send(json.dumps({'op':'export','meeting_id':'a','format':'json','options':{}}));r=json.loads(await ws.recv());self.assertFalse(r['ok'])

 def test_exports_srt_and_vtt_subtitles_and_requires_transcript(self):
  srt=self.store.export_meeting('a','srt',{'notes':False,'transcript':True,'memo':False,'screens':False})
  self.assertEqual(srt['extension'],'srt');self.assertTrue(srt['filename'].endswith('.srt'))
  self.assertIn('00:00:00,000 --> ',srt['content']);self.assertIn('1\n00:00:00,000 -->',srt['content'])
  vtt=self.store.export_meeting('a','vtt',{'notes':False,'transcript':True,'memo':False,'screens':False})
  self.assertEqual(vtt['extension'],'vtt');self.assertTrue(vtt['content'].startswith('WEBVTT\n\n'))
  self.assertIn('00:00:00.000 --> ',vtt['content'])
  with self.assertRaises(LibraryError):
   self.store.export_meeting('a','srt',{'notes':True,'transcript':False,'memo':False,'screens':False})
