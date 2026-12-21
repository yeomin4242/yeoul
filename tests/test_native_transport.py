import asyncio,json,tempfile,unittest
from pathlib import Path
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect
from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary
from tests.test_native_session import Backend
from tests.test_server import packet,until

class TransportTests(unittest.IsolatedAsyncioTestCase):
 async def test_native_server_restart_recovers_the_same_meeting_number(self):
  token=None;scope=None;frames=[]
  for index in range(2):
   app=CaptionServer(Backend(),'a'*32)
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
    port=server.sockets[0].getsockname()[1]
    async with connect(f'ws://127.0.0.1:{port}/ws',additional_headers={'Authorization':'Bearer '+'a'*32}) as ws:
     ready=asyncio.Event();received=[]
     async def read():
      nonlocal token
      async for raw in ws:
       e=json.loads(raw)
       if e['type']=='voice.checkpoint':
        if e.get('status')=='ready':token=e['token'];await ws.send(json.dumps({'type':'voice.checkpoint_ack','checkpoint_id':e['checkpoint_id']}))
        continue
       received.append(e)
       if e['type']=='session.ready':ready.set()
     reader=asyncio.create_task(read())
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':False,'meeting_id':'native-restart','resuming':bool(index),'next_speaker_number':2 if index else 1,'voice_recovery':2,**({'voice_checkpoint':token} if token else {})}))
     await asyncio.wait_for(ready.wait(),3);r=next(e for e in received if e['type']=='session.ready')
     self.assertEqual(r['speaker_tracking'],'native')
     if index:self.assertEqual(r['speaker_continuity'],'recovered');self.assertEqual(r['speaker_scope'],scope)
     scope=r['speaker_scope']
     for k in range(36):
      await ws.send(json.dumps(packet(k,k*1600)))
      await until(lambda:app.live_session.sources['mic'].expected>=(k+1)*1600)
      if k%3==0:await app.live_session.native_speakers.barrier()
     await app.live_session.native_speakers.barrier();await until(lambda:any(e['type']=='speaker.activity' and e.get('speaker_id')==1 for e in received))
     self.assertTrue(token);frames.append(received)
     if index:await ws.send('{"type":"stop"}');await reader
     else:await ws.close();await reader
   self.assertTrue(all(e.get('speaker_id') in (None,1) for e in frames[-1]))
 async def test_saved_caption_keeps_the_native_number_for_library_and_question_evidence(self):
  with tempfile.TemporaryDirectory() as directory:
   library=MeetingLibrary(Path(directory)/'test.sqlite3');app=CaptionServer(Backend(),'a'*32,library=library)
   async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
    port=server.sockets[0].getsockname()[1]
    async with connect(f'ws://127.0.0.1:{port}/ws',additional_headers={'Authorization':'Bearer '+'a'*32}) as ws:
     await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'meeting_id':'native-saved'}))
     async def read():
      events=[]
      async for value in ws:events.append(json.loads(value))
      return events
     reader=asyncio.create_task(read());await until(lambda:app.live_session is not None)
     for k in range(36):
      await ws.send(json.dumps(packet(k,k*1600)))
      await until(lambda:app.live_session.sources['mic'].expected>=(k+1)*1600)
      if k%3==0:await app.live_session.native_speakers.barrier()
     session=app.live_session;await ws.send('{"type":"stop"}');events=await reader
     detail=library.get('native-saved');self.assertTrue(detail['captions']);self.assertEqual({c['speaker_id'] for c in detail['captions']},{1})
     self.assertTrue(any(e['type']=='caption.final' and e.get('speaker_id')==1 for e in events))
     self.assertTrue(session.question_evidence.captions)
     self.assertEqual({c["speaker_id"] for c in session.question_evidence.captions.values()},{1})
   library.close()
