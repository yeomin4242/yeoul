import asyncio,json,tempfile,unittest
from pathlib import Path
from server.storage.meetings import MeetingLibrary,LibraryError
from server.intelligence.questions import ask_meetings
from tests.test_meetings import event
from tests.test_questions import QuestionModel

CONTENT={'name':'주간 확인','question':'확정된 기한은?','language':'en','usage':'both','favorite':False}
IDENTITY='custom-'+'1'*32

class SavedQuestionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'store.sqlite';self.store=MeetingLibrary(self.path)
        for name in ['a','b']:
            self.store.begin(name,'session-'+name,['ko','en']);self.store.event(name,{**event('source.final',text='The deadline Friday is confirmed.'),'session_id':'session-'+name});self.store.finish(name,True)
    def tearDown(self):self.store.close();self.tmp.cleanup()
    async def test_creation_retry_cas_search_favorite_and_restart(self):
        first=self.store.save_saved_question(IDENTITY,0,CONTENT)
        retry=self.store.save_saved_question(IDENTITY,0,CONTENT);self.assertEqual(retry,first);self.assertEqual(len(self.store.saved_questions()),5)
        with self.assertRaises(LibraryError):self.store.save_saved_question(IDENTITY,0,{**CONTENT,'name':'conflicting retry'})
        changed=self.store.save_saved_question(IDENTITY,1,{**CONTENT,'name':'ПРОЕКТ','question':'Search this unique phrase','favorite':True})
        self.assertEqual(self.store.saved_questions('проект')[0]['id'],IDENTITY);self.assertEqual(self.store.saved_questions('UNIQUE')[0]['id'],IDENTITY)
        with self.assertRaises(LibraryError):self.store.save_saved_question(IDENTITY,1,CONTENT)
        self.store.close();self.store=MeetingLibrary(self.path);self.assertEqual(self.store.saved_questions()[0]['id'],IDENTITY);self.assertEqual(self.store.resolve_saved_question(IDENTITY,2,1),changed)
    async def test_hidden_restore_usage_and_invalid_requests(self):
        self.store.save_saved_question(IDENTITY,0,{**CONTENT,'usage':'single'})
        with self.assertRaises(LibraryError):self.store.resolve_saved_question(IDENTITY,1,2)
        self.store.archive_saved_question(IDENTITY,1,True);self.assertFalse(any(p['id']==IDENTITY for p in self.store.saved_questions()))
        with self.assertRaises(LibraryError):self.store.resolve_saved_question(IDENTITY,2,1)
        self.store.archive_saved_question(IDENTITY,2,False);self.assertEqual(self.store.resolve_saved_question(IDENTITY,3,1)['revision'],3)
        for changes in [{'name':''},{'question':' '},{'question':'x'*1501},{'language':'sql'},{'usage':'all records'},{'favorite':1}]:
            with self.assertRaises(LibraryError):self.store.save_saved_question(None,0,{**CONTENT,**changes})
        for bad in ['decisions',False,[],{}]:
            with self.assertRaises(LibraryError):self.store.save_saved_question(bad,0,CONTENT)
        with self.assertRaises(LibraryError):self.store.saved_questions(include_archived=1)
    async def test_canonical_prompt_and_original_snapshot_are_used_during_concurrent_edit(self):
        prompt=self.store.save_saved_question(IDENTITY,0,CONTENT);model=QuestionModel();model.block=asyncio.Event()
        task=asyncio.create_task(ask_meetings(self.store,model,['a'],'client override','ko',prompt['id'],1))
        for _ in range(100):
            if model.calls:break
            await asyncio.sleep(.001)
        self.store.save_saved_question(IDENTITY,1,{**CONTENT,'name':'edited later','question':'different question'})
        model.block.set();result=await task
        self.assertEqual(model.calls[0][1],CONTENT['question']);self.assertEqual(result['language'],'en');self.assertEqual(result['prompt_snapshot'],prompt)
        self.assertEqual(result['question'],CONTENT['question']);self.assertEqual(result['prompt_snapshot']['revision'],1)
        with self.assertRaises(LibraryError):await ask_meetings(self.store,model,['a'],None,'ko',IDENTITY,1)
        self.assertEqual(len(self.store.question_history(['a'])['items']),1)
        self.store.delete('a');self.assertTrue(any(p['id']==IDENTITY for p in self.store.saved_questions()))
    async def test_multiple_only_scope_and_hidden_prompt_cannot_run(self):
        self.store.save_saved_question(IDENTITY,0,{**CONTENT,'usage':'multiple'})
        model=QuestionModel()
        with self.assertRaises(LibraryError):await ask_meetings(self.store,model,['a'],None,'ko',IDENTITY,1)
        result=await ask_meetings(self.store,model,['a','b'],None,'ko',IDENTITY,1);self.assertTrue(result['found'])
        self.store.archive_saved_question(IDENTITY,1,True)
        with self.assertRaises(LibraryError):await ask_meetings(self.store,model,['a','b'],None,'ko',IDENTITY,2)
    async def test_capacity_applies_to_new_definitions_but_not_idempotent_retry_or_edit(self):
        for index in range(200):self.store.save_saved_question('custom-'+f'{index:032x}',0,CONTENT)
        with self.assertRaises(LibraryError):self.store.save_saved_question(None,0,CONTENT)
        self.assertEqual(self.store.save_saved_question('custom-'+f'{0:032x}',0,CONTENT)['revision'],1)
        self.assertEqual(self.store.save_saved_question('custom-'+f'{0:032x}',1,{**CONTENT,'name':'edited at capacity'})['revision'],2)
    async def test_authenticated_management_and_prompt_execution_rpc(self):
        from websockets.asyncio.client import connect
        from websockets.asyncio.server import serve
        from server.transport.app import CaptionServer
        app=CaptionServer(QuestionModel(),'x'*32,library=self.store);server=await serve(app.handle,'127.0.0.1',0,process_request=app.http);url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/library'
        async def rpc(**value):
            async with connect(url,additional_headers={'Authorization':'Bearer '+'x'*32}) as ws:await ws.send(json.dumps(value));return json.loads(await ws.recv())
        try:
            saved=(await rpc(op='save_saved_question',prompt_id=IDENTITY,expected_revision=0,prompt=CONTENT))['result']
            self.assertEqual(len((await rpc(op='saved_questions',query='주간'))['result']),1)
            result=await rpc(op='ask',meeting_ids=['a'],prompt_id=saved['id'],prompt_revision=1);self.assertTrue(result['ok']);self.assertEqual(result['result']['prompt_snapshot']['name'],CONTENT['name'])
            self.assertFalse((await rpc(op='ask',meeting_ids=['a'],prompt_id=saved['id'],prompt_revision=0))['ok'])
            self.assertTrue((await rpc(op='archive_saved_question',prompt_id=IDENTITY,expected_revision=1,archived=True))['ok'])
            self.assertFalse(any(p['id']==IDENTITY for p in (await rpc(op='saved_questions'))['result']))
            self.assertTrue(any(p['id']==IDENTITY for p in (await rpc(op='saved_questions',include_archived=True))['result']))
        finally:server.close();await server.wait_closed()

if __name__=='__main__':unittest.main()
