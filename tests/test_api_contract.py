import asyncio
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from server.transport.api_contract import CONTRACT, API_VERSION
from tests import test_api_boundary as fixtures
from tests.test_meetings import event

class ContractTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.ApiBoundaryTests.asyncSetUp
    asyncTearDown=fixtures.ApiBoundaryTests.asyncTearDown
    rpc=fixtures.ApiBoundaryTests.rpc
    request=fixtures.ApiBoundaryTests.request
    seed=fixtures.ApiBoundaryTests.seed

    async def test_contract_generation_and_version_negotiation(self):
        subprocess.run([sys.executable,'tools/generate_api_contract.py','--check'],check=True)
        response=await self.rpc(json.dumps({'op':'capabilities','api_version':API_VERSION,'request_id':'probe-1'}))
        self.assertEqual(response['api_version'],API_VERSION);self.assertEqual(response['request_id'],'probe-1')
        self.assertEqual(set(response['result']['operations']),set(CONTRACT['x-operations']))
        self.assertIsInstance(response['result']['loaded_models'],list)
        self.assertIsInstance(response['result']['unavailable_models'],list)
        self.assertIn(response['result']['model_prewarm'],('disabled','loading','ready','failed'))
        response=await self.rpc(json.dumps({'op':'list','api_version':99,'request_id':'bad-version'}))
        self.assertEqual((response['code'],response['request_id']),('unsupported_version','bad-version'))
        self.assertFalse(response['retryable']);self.assertTrue((await self.rpc('{"op":"list"}'))['ok'])

    async def test_errors_preserve_safe_messages_and_request_identity(self):
        await self.seed()
        cases=[({'op':'get','meeting_id':'missing'},'not_found'),
               ({'op':'update_metadata','meeting_id':'saved','expected_revision':99,'patch':{'title':'changed'}},'conflict'),
               ({'op':'not-an-operation'},'unsupported_operation'),
               ({'op':'list_page','page_size':0},'invalid_argument')]
        for payload,code in cases:
            response=await self.rpc(json.dumps({**payload,'api_version':API_VERSION,'request_id':'case-1'}))
            self.assertEqual(response['code'],code,response);self.assertEqual(response['request_id'],'case-1');self.assertIsInstance(response['error'],str)
        self.app.busy=True
        try:
            response=await self.rpc(json.dumps({'op':'generate','meeting_id':'saved','request_id':'busy-1'}));self.assertEqual(response['code'],'busy');self.assertTrue(response['retryable'])
        finally:self.app.busy=False

    async def test_payloads_and_exception_messages_never_appear_in_request_logs(self):
        with self.assertLogs('yeoul.api',level='INFO')as logs:
            response=await self.rpc(json.dumps({'op':'list','request_id':'log-1','query':'PRIVATE_TRANSCRIPT_MARKER'}))
        text='\n'.join(logs.output);self.assertIn('log-1',text);self.assertNotIn('PRIVATE_TRANSCRIPT_MARKER',text);self.assertNotIn('private-api-test-token',text)
        original=self.library.call
        async def broken(op,*args):
            if op=='list':raise OSError('PRIVATE_EXCEPTION_CONTENT')
            return await original(op,*args)
        with patch.object(self.library,'call',broken),self.assertLogs('yeoul.api',level='INFO')as logs:
            response=await self.rpc('{"op":"list","request_id":"disk-1"}')
        self.assertEqual(response['code'],'storage_error');self.assertNotIn('PRIVATE_EXCEPTION_CONTENT',json.dumps(response)+str(logs.output))

    async def fixture(self,count=61):
        def create():
            store=self.library.store
            for n in range(count):
                identity=f'm{n:03}';sid='s'+identity;store.begin(identity,sid,['ko','en'])
                store.db.execute('UPDATE meetings SET title=?,started_at=?,folder=?,tags=? WHERE id=?',(('같은 제목'if n%2 else 'Alpha'),1000+n//3,'Folder'if n%3 else '',json.dumps(['태그']if n%2 else []),identity))
                store.event(identity,{**event('source.final',text=f'원문 {n}'),'session_id':sid});store.finish(identity,True)
        await asyncio.get_running_loop().run_in_executor(self.library.executor,create)

    async def test_keyset_pages_match_legacy_all_sorts_unicode_search_and_filters(self):
        await self.fixture()
        for filters,query in [({},''),({'sort':'oldest'},''),({'sort':'title'},''),({'tag':'태그'},''),({'folder':'Folder'},'folder'),({},'원문 6')]:
            expected=await self.request('list',query=query,filters=filters);items=[];cursor=None
            while True:
                page=await self.request('list_page',query=query,filters=filters,cursor=cursor,page_size=7)
                self.assertLessEqual(len(page['items']),7);self.assertEqual(page['total'],len(expected));items+=page['items'];cursor=page['next_cursor']
                if cursor is None:break
            self.assertEqual(items,expected);self.assertEqual(len({i['id']for i in items}),len(items))

    async def test_cursor_integrity_scope_and_source_mutation(self):
        await self.fixture(5)
        page=await self.request('list_page',page_size=2);cursor=page['next_cursor']
        for payload,code in [({'cursor':cursor,'query':'other'},'invalid_cursor'),({'cursor':'x'+cursor[1:]},'invalid_cursor')]:
            r=await self.rpc(json.dumps({'op':'list_page',**payload}));self.assertEqual(r['code'],code)
        await self.request('update_metadata',meeting_id='m000',expected_revision=0,patch={'title':'new'})
        r=await self.rpc(json.dumps({'op':'list_page','cursor':cursor}));self.assertEqual(r['code'],'stale_cursor')

    async def test_detail_pages_and_reference_seek_preserve_all_evidence_without_get(self):
        from tests.test_snapshots import shot
        def create():
            s=self.library.store;s.begin('saved','session',['ko','en'])
            for n in range(117):
                for kind in ('source.final','caption.final'):s.event('saved',event(kind,utterance=f'u{n}',start=n*1600,text=f'문장 {n}',translation=f'Sentence {n}',status='translation_error'if n%17==0 else 'ok'))
            for _ in range(7):s.add_snapshot('saved','session',shot())
            s.finish('saved',True)
            for n in range(8):s.save_recovery('saved',f'offline-{n}',0,f'hash{n}','mic',f'recovery {n}','ko',f'target {n}','en')
        await asyncio.get_running_loop().run_in_executor(self.library.executor,create)
        await self.library.call('save_notes','saved','# 검증\n## 근거\n- 뒤쪽 [C000101] 삭제됨 [C999999] 화면 [S000001]')
        expected=await self.request('get',meeting_id='saved')
        # Both header and all paginated sections must avoid the full-detail implementation.
        with patch.object(self.library.store,'get',side_effect=AssertionError('Unbounded get used')):
            header=await self.request('meeting_header',meeting_id='saved');self.assertEqual(header['captions'],[]);self.assertEqual(header['snapshots'],[]);self.assertEqual(header['available_references'],['C000101','S000001'])
            for section,key in [('captions','captions'),('snapshots','snapshots'),('review','review_items'),('recovered','recovered_segments')]:
                cursor=None;items=[]
                while True:
                    page=await self.request('meeting_page',meeting_id='saved',section=section,cursor=cursor,page_size=11,source_version=header['page_state']['source_version'])
                    items+=page['items'];cursor=page['next_cursor']
                    if not cursor:break
                self.assertEqual(items,expected[key])
            target=expected['captions'][100]['id'];page=await self.request('meeting_page',meeting_id='saved',section='captions',reference=target,page_size=4)
            self.assertEqual(page['items'][0]['id'],target)
            wrong=await self.rpc(json.dumps({'op':'meeting_page','meeting_id':'other','section':'captions','reference':target}));self.assertEqual(wrong['code'],'not_found')

    async def test_stale_detail_and_changed_annotations_cannot_mix_pages(self):
        await self.seed();header=await self.request('meeting_header',meeting_id='saved')
        await self.request('update_annotations',meeting_id='saved',expected_revision=0,operation={'type':'save_raw_notes','text':'memo'})
        r=await self.rpc(json.dumps({'op':'meeting_page','meeting_id':'saved','section':'captions','source_version':header['page_state']['source_version']}));self.assertEqual(r['code'],'stale_cursor')

    async def test_live_version_and_control_request_ids(self):
        from websockets.asyncio.client import connect
        async with connect(self.base+'/ws',additional_headers=self.headers)as ws:
            await ws.send(json.dumps({'type':'start','api_version':API_VERSION,'request_id':'live-root','languages':['ko','en'],'sources':{'mic':'ko','system':'en'}}))
            while True:
                frame=json.loads(await asyncio.wait_for(ws.recv(),2));self.assertEqual(frame['api_version'],API_VERSION);self.assertEqual(frame['request_id'],'live-root')
                if frame['type']=='session.ready':break
            await ws.send('{"type":"pause","api_version":99,"request_id":"bad-control"}')
            frame=json.loads(await ws.recv());self.assertEqual(frame['code'],'unsupported_version');self.assertEqual(frame['request_id'],'bad-control');self.assertFalse(self.app.live_session.paused)
            await ws.send(json.dumps({'type':'ping','api_version':API_VERSION,'request_id':'command-ping'}));frame=json.loads(await ws.recv());self.assertEqual((frame['type'],frame['request_id']),('pong','command-ping'))
            await ws.send(json.dumps({'type':'stop','api_version':API_VERSION,'request_id':'command-stop'}))
            while True:
                frame=json.loads(await ws.recv())
                if frame['type']=='session.finished':self.assertEqual(frame['request_id'],'command-stop');break

    async def test_playback_seeks_unloaded_caption_and_rejects_wrong_session(self):
        await self.seed()
        page=await self.request('meeting_page',meeting_id='saved',section='captions',at={'session_id':'session','source':'mic','sample':100})
        self.assertEqual(len(page['items']),1)
        wrong=await self.request('meeting_page',meeting_id='saved',section='captions',at={'session_id':'outside','source':'mic','sample':100});self.assertEqual(wrong['items'],[])
