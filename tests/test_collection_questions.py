import asyncio,json,tempfile,threading,unittest
from pathlib import Path
from server.storage.meetings import MeetingLibrary,SerializedMeetingLibrary,storage_call,LibraryError
from server.intelligence.collection_questions import ask_collection,collection_selector
from server.intelligence.questions import compact,question_messages
from tests.test_meetings import event

class Model:
    def __init__(self):self.seen=[];self.calls=0;self.block=None;self.hook=None;self.started=asyncio.Event()
    async def prepare_summary(self):pass
    async def question(self,entries,question,stage,language,history):
        self.calls+=1;self.started.set()
        assert len(compact(entries))<=6000
        if self.block:await self.block.wait()
        if self.hook:self.hook();self.hook=None
        sources=[]
        for e in entries:
            if stage=='extract':self.seen.append((e['meeting_id'],e['reference'],e['text']))
            for phrase in ('deadline Friday','Task completed Monday','Task cancelled Tuesday'):
                if phrase in e['text']:sources.append({'id':e['id'],'quote':phrase})
        value={'sources':sources} if stage=='extract' else {'found':bool(sources),'items':[{'text':'Confirmed statements.','sources':sources[:12]}]} if sources else {'found':False,'items':[]}
        return {'type':'result','text':json.dumps(value)}

class CollectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'s.sqlite';self.store=MeetingLibrary(self.path);self.model=Model()
        for n in range(25):self.add(f'm{n:02}',('deadline Friday' if n==0 else 'Task completed Monday' if n==12 else 'Task cancelled Tuesday' if n==24 else 'No task update.')+f' Meeting marker {n}.',n)
        self.add('outside','PRIVATE OUTSIDE: deadline Friday',99,'Other');self.add('trash','deadline Friday',100);self.store.set_trash('trash',True)
        self.store.begin('recording','srecording',['ko','en']);self.store.update_metadata('recording',0,{'folder':'Project'})
    def add(self,identity,text,order,folder='Project'):
        self.store.begin(identity,'s'+identity,['ko','en']);self.store.event(identity,{**event('source.final',text=text),'session_id':'s'+identity});self.store.finish(identity,True)
        self.store.update_metadata(identity,0,{'folder':folder,'title':identity,'tags':['CHECK'] if order%2 else ['other'],'favorite':order%2==1})
        with self.store.db:self.store.db.execute('UPDATE meetings SET started_at=? WHERE id=?',(1000+order,identity))
    def tearDown(self):self.store.close();self.tmp.cleanup()
    async def test_full_folder_over_twenty_chronology_end_evidence_and_history_survive_restart(self):
        scope=self.store.collection_scope({'folder':'Project'});self.assertEqual(scope['meeting_count'],25);self.assertEqual(scope['excluded_count'],2)
        progress=[];answer=await ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],'What changed?',progress=progress.append)
        self.assertEqual(answer['meeting_ids'],[f'm{n:02}' for n in range(25)])
        self.assertEqual({mid for mid,_,_ in self.model.seen},set(answer['meeting_ids']));self.assertNotIn('PRIVATE OUTSIDE',compact(self.model.seen))
        self.assertEqual({s['meeting_id'] for s in answer['items'][0]['sources']},{'m00','m12','m24'})
        self.assertEqual(progress[-1]['processed_meetings'],25);self.assertEqual(progress[-1]['processed_characters'],scope['source_characters'])
        self.assertEqual(getattr(self.store,'_collection_scanners',{}),{})
        self.store.close();self.store=MeetingLibrary(self.path)
        self.assertEqual(self.store.collection_history({'folder':'Project'})['items'][0]['id'],answer['id'])
        # Changing the membership does not hide older snapshots from scope history.
        self.add('new','new later text',101)
        self.assertEqual(len(self.store.collection_history({'folder':'Project'})['items']),1)
        with self.assertRaises(LibraryError):await ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],'stale')
        self.store.delete('m24');self.assertEqual(self.store.collection_history({'folder':'Project'})['items'],[])
    async def test_more_than_two_million_characters_are_all_scanned_without_full_get(self):
        self.add('huge','unrelated '*210001+'deadline Friday',110,'Huge')
        scope=self.store.collection_scope({'folder':'Huge'});self.assertGreater(scope['source_characters'],2_000_000)
        original=self.store.get
        def forbidden(*args):raise AssertionError('Do not load complete meeting detail or AI notes')
        self.store.get=forbidden
        try:answer=await ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],'When?','en')
        finally:self.store.get=original
        self.assertTrue(answer['found']);self.assertGreater(answer['scanned_chunks'],500)
        self.assertTrue(any('deadline Friday' in text for _,_,text in self.model.seen));self.assertEqual(answer['source_characters'],scope['source_characters'])
    async def test_filtered_members_and_paginated_preview_do_not_sample(self):
        scope=self.store.collection_scope({'folder':'Project','tag':'check','favorite':True,'date_from':1002,'date_to':1010,'status':'completed'})
        self.assertEqual([m['id'] for m in scope['members']],['m03','m05','m07','m09'])
        for n in range(35):self.add(f'extra{n:02}','additional',200+n)
        first=self.store.collection_scope({'folder':'Project'});self.assertEqual(first['meeting_count'],60);self.assertEqual(len(first['members']),50)
        second=self.store.collection_scope(first['selector'],first['fingerprint'],first['next_offset']);self.assertEqual(len(second['members']),10);self.assertIsNone(second['next_offset'])
        self.assertFalse({m['id'] for m in first['members']}&{m['id'] for m in second['members']})
        for invalid in [{'trash':True},{'query':'secret'},{'favorite':1},{'date_to':float('nan')},{'date_from':3,'date_to':2}]:
            with self.assertRaises(LibraryError):collection_selector(invalid)
    async def test_mutation_during_model_does_not_save_and_cancellation_releases_scanner(self):
        scope=self.store.collection_scope({'folder':'Project'})
        self.model.hook=lambda:self.store.update_annotations('m12',0,{'type':'save_raw_notes','text':'Changed reference.'})
        with self.assertRaises(LibraryError):await ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],'When?')
        self.assertEqual(self.store.collection_history(scope['selector'])['items'],[])
        scope=self.store.collection_scope(scope['selector']);self.model.block=asyncio.Event();self.model.started.clear()
        task=asyncio.create_task(ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],'cancel'))
        await asyncio.wait_for(self.model.started.wait(),2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(self.store._collection_scanners,{})
        self.assertEqual(self.store.collection_history(scope['selector'])['items'],[])
    async def test_saved_questions_full_scope_and_keyset_history(self):
        scope=self.store.collection_scope({'folder':'Project'})
        recipe=self.store.saved_questions()[0]
        await ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],None,prompt_id=recipe['id'],prompt_revision=recipe['revision'])
        for n in range(22):self.store.save_collection_question(str(n),scope['selector'],scope['fingerprint'],'Unknown','ko',{'found':False,'items':[],'meetings':scope['members'],'scanned_chunks':1,'source_characters':scope['source_characters']})
        first=self.store.collection_history(scope['selector']);second=self.store.collection_history(scope['selector'],first['next_cursor'])
        self.assertEqual(len(first['items']),20);self.assertEqual(len(second['items']),3)
        with self.assertRaises(LibraryError):self.store.collection_history({},first['next_cursor'])
        self.assertIn('completion is unknown',question_messages([], 'What remains?')[0]['content'])
    async def test_old_scopes_remain_discoverable_when_all_meetings_leave_the_folder(self):
        scope=self.store.collection_scope({'folder':'Project'})
        result=await ask_collection(self.store,self.model,scope['selector'],scope['fingerprint'],'What changed?')
        with self.store.db:self.store.db.execute("UPDATE meetings SET folder='Renamed' WHERE folder='Project'")
        self.assertEqual(self.store.collection_scope({'folder':'Project'})['meeting_count'],0)
        saved=self.store.collection_scopes();self.assertEqual(saved['items'][0]['selector'],{'folder':'Project'});self.assertEqual(saved['items'][0]['question_count'],1)
        self.assertEqual(self.store.collection_history(saved['items'][0]['selector'])['items'][0]['id'],result['id'])
        # More than one page of distinct scopes is reachable, with no repeated rows.
        for n in range(53):
            selector={'date_from':n};preview=self.store.collection_scope(selector)
            self.store.save_collection_question('old-scope-'+str(n),selector,preview['fingerprint'],'What changed?','en',{'found':False,'items':[]})
        first=self.store.collection_scopes();second=self.store.collection_scopes(first['next_cursor'])
        self.assertEqual(len(first['items']),50);self.assertEqual(len(second['items']),4)
        self.assertFalse({compact(v['selector']) for v in first['items']}&{compact(v['selector']) for v in second['items']})

    async def test_cancel_during_commit_rolls_back_only_new_answer(self):
        serialized=await SerializedMeetingLibrary.create(Path(self.tmp.name)/'serialized.sqlite')
        for op,args in [('begin',('a','sa',['ko','en'])),('event',('a',{**event('source.final',text='deadline Friday'),'session_id':'sa'})),('finish',('a',True))]:await storage_call(serialized,op,*args)
        scope=await storage_call(serialized,'collection_scope',{})
        entered,release=threading.Event(),threading.Event();original=serialized.store.save_collection_question
        def blocking(*args):result=original(*args);entered.set();release.wait(3);return result
        serialized.store.save_collection_question=blocking
        task=asyncio.create_task(ask_collection(serialized,self.model,{},scope['fingerprint'],'When?'))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait,3));task.cancel();release.set()
            with self.assertRaises(asyncio.CancelledError):await task
            self.assertEqual((await storage_call(serialized,'collection_history',{}))['items'],[])
        finally:release.set();await serialized.close()

class CollectionTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_request_binding_busy_and_disconnect(self):
        from websockets.asyncio.server import serve
        from websockets.asyncio.client import connect
        from server.transport.app import CaptionServer
        with tempfile.TemporaryDirectory() as temp:
            store=MeetingLibrary(Path(temp)/'s.sqlite');store.begin('a','sa',['ko','en']);store.event('a',{**event('source.final',text='deadline Friday'),'session_id':'sa'});store.finish('a',True)
            scope=store.collection_scope({});model=Model();app=CaptionServer(model,'x'*32,library=store);server=await serve(app.handle,'127.0.0.1',0,process_request=app.http);url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/library'
            request={'op':'ask_collection','request_id':'test-request','selector':{},'fingerprint':scope['fingerprint'],'question':'When?'}
            try:
                async with connect(url,additional_headers={'Authorization':'Bearer '+'x'*32}) as ws:
                    await ws.send(json.dumps(request));frames=[]
                    while True:
                        frame=json.loads(await ws.recv());frames.append(frame)
                        if 'ok' in frame:break
                    self.assertTrue(frames[-1]['ok']);self.assertTrue(all(f['request_id']=='test-request' for f in frames[:-1]));self.assertEqual(frames[-2]['stage'],'saving')
                model.block=asyncio.Event()
                async with connect(url,additional_headers={'Authorization':'Bearer '+'x'*32}) as ws:
                    await ws.send(json.dumps(request));self.assertEqual(json.loads(await ws.recv())['type'],'question.progress');self.assertTrue(app.busy)
                for _ in range(100):
                    if not app.busy:break
                    await asyncio.sleep(.005)
                self.assertFalse(app.busy);self.assertEqual(len(store.collection_history({})['items']),1);self.assertEqual(store._collection_scanners,{})
            finally:server.close();await server.wait_closed();store.close()

if __name__=='__main__':unittest.main()
