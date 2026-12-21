import asyncio,base64,io,json,struct,tempfile,unittest,wave
from pathlib import Path
from unittest.mock import patch
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from server.transport.app import CaptionServer
from server.storage.meetings import MeetingLibrary,SerializedMeetingLibrary,LibraryError
from server.storage.recordings import RecordingWriter,RATE,export_recording
from tests.test_server import FakeModels,packet,until

class RecordingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.lib=MeetingLibrary(Path(self.tmp.name)/'archive.sqlite3')
        self.lib.begin('meeting','session',['ko','en'])
    async def asyncTearDown(self):self.lib.close();self.tmp.cleanup()
    async def test_exact_pcm_separate_sources_and_silent_gaps(self):
        a=struct.pack('<h',123)*16000;b=struct.pack('<h',-234)*16000
        self.lib.recording_append('meeting','session','mic',0,a)
        self.lib.recording_append('meeting','session','mic',32000,b)
        self.lib.recording_append('meeting','session','system',0,b)
        with self.assertRaises(LibraryError):self.lib.recording_clip('meeting','session:mic',0)
        self.lib.recording_finish('session',True);self.lib.finish('meeting',True)
        detail=self.lib.get('meeting');self.assertEqual(len(detail['recordings']),2)
        mic=next(t for t in detail['recordings'] if t['source']=='mic');self.assertEqual(mic['missing_s'],1)
        data=base64.b64decode(self.lib.recording_clip('meeting',mic['id'],0)['wav_base64'])
        with wave.open(io.BytesIO(data)) as f:
            self.assertEqual((f.getframerate(),f.getnchannels(),f.getsampwidth()),(16000,1,2))
            self.assertEqual(f.readframes(f.getnframes()),a+b'\0'*32000+b)
        self.assertEqual(self.lib.recording_pcm('meeting','session:system',0,16000),b)
        with self.assertRaises(LibraryError):self.lib.recording_pcm('other','session:mic',0,16000)
        with self.assertRaises(LibraryError):self.lib.recording_pcm('meeting',mic['id'],-1,16000)
        with self.assertRaises(LibraryError):self.lib.recording_pcm('meeting',mic['id'],0,RATE*31)
    async def test_disabled_writer_limits_restarts_delete_and_backups(self):
        errors=[];w=RecordingWriter(self.lib,'meeting','session',lambda *a,**k:errors.append(a))
        w.write(('mic',b'\1\0'*1600,0));self.assertFalse(self.lib.recordings('meeting'));w.flush()
        with patch('server.storage.recordings.MAX_BYTES',3200):w.write(('system',b'\2\0'*16000,0))
        self.assertTrue(w.failed);self.assertEqual(len(errors),1)
        self.lib.recording_finish('session',False);self.lib.finish('meeting',False)
        self.lib.begin('meeting','session2',['ko','en']);self.lib.recording_append('meeting','session2','mic',0,b'\3\0'*1600)
        self.lib.recording_finish('session2',True);self.lib.finish('meeting',True)
        tracks=self.lib.get('meeting')['recordings'];self.assertEqual([t['status'] for t in tracks],['interrupted','completed'])
        backup=self.lib.backup_create();self.lib.backup_inspect(backup['path'],backup['manifest'])
        self.lib.delete_recordings('meeting');self.assertEqual(self.lib.db.execute('select count(*) from audio_chunks').fetchone()[0],0)
        self.lib.backup_restore(backup['path'],backup['manifest'],self.lib.backup_version());self.assertEqual(len(self.lib.get('meeting')['recordings']),2)
        self.lib.delete('meeting');self.assertEqual(self.lib.db.execute('select count(*) from audio_chunks').fetchone()[0],0)
    async def test_real_socket_only_valid_accepted_packets_recorded_pause_and_resume(self):
        app=CaptionServer(FakeModels(),'a'*32,library=self.lib)
        async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
            port=server.sockets[0].getsockname()[1];url=f'ws://127.0.0.1:{port}/ws';headers={'Authorization':'Bearer '+'a'*32}
            for enabled in [False,True]:
                mid='on' if enabled else 'off'
                async with connect(url,additional_headers=headers) as ws:
                    await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'save_audio':enabled,'meeting_id':mid}))
                    while True:
                        e=json.loads(await ws.recv())
                        if e['type']=='session.ready':self.assertEqual(e['audio_recording'],enabled);break
                    p=packet(0,0);await ws.send(json.dumps(p));await ws.send(json.dumps(p))
                    await ws.send('{"type":"pause"}')
                    await ws.send(json.dumps(packet(1,1600)))
                    await ws.send('{"type":"resume"}')
                    await ws.send(json.dumps(packet(2,3200)))
                    await ws.send('{"type":"stop"}')
                    async for raw in ws:
                        if json.loads(raw)['type']=='session.finished':break
                await until(lambda:not app.busy,seconds=3)
                tracks=self.lib.get(mid)['recordings'];self.assertEqual(len(tracks),int(enabled))
                if enabled:self.assertEqual(tracks[0]['stored_bytes'],6400);self.assertEqual(tracks[0]['missing_s'],.1)
    async def test_serialized_queue_flushes_tail_and_restart_marks_interrupted(self):
        path=Path(self.tmp.name)/'async.sqlite3';store=await SerializedMeetingLibrary.create(path)
        await store.call('begin','m','s',['ko','en']);writer=RecordingWriter(store,'m','s',lambda *a,**k:None)
        writer.write(('system',b'\1\0'*1600,0));writer.flush();await store.drain();await store.close()
        other=MeetingLibrary(path)
        self.assertEqual(other.get('m')['recordings'][0]['status'],'interrupted');other.close()
    async def test_legacy_backup_and_selective_copy_preserve_audio(self):
        import sqlite3
        from server.storage.backups import digest,schema
        self.lib.recording_append('meeting','session','mic',0,b'\1\0'*16000)
        self.lib.recording_finish('session',True);self.lib.finish('meeting',True)
        backup=self.lib.backup_create()
        selection=[{'id':'meeting','action':'copy'}]
        version=self.lib.backup_version()
        self.lib.merge_preview(backup['path'],backup['manifest'],selection,version)
        result=self.lib.merge_commit(backup['path'],backup['manifest'],selection,version)
        copied=self.lib.get(result['meeting_ids'][0])['recordings'];self.assertEqual(len(copied),1)
        self.assertNotEqual(copied[0]['id'],'session:mic')
        self.assertEqual(self.lib.recording_pcm(result['meeting_ids'][0],copied[0]['id'],0,16000),b'\1\0'*16000)
        legacy=self.lib.backup_create()
        with sqlite3.connect(legacy['path']) as db:
            db.execute('DROP TABLE audio_chunks');db.execute('DROP TABLE audio_tracks')
            old_schema=schema(db)
        manifest={**legacy['manifest'],'sha256':digest(legacy['path']),'bytes':Path(legacy['path']).stat().st_size,'schema':old_schema}
        self.lib.backup_inspect(legacy['path'],manifest)
        self.lib.backup_restore(legacy['path'],manifest,self.lib.backup_version())
        self.assertEqual(self.lib.get('meeting')['recordings'],[])

    async def test_export_wire_hash_binary_bounds_and_disconnect_flush(self):
        import hashlib
        from tests.test_meetings import event
        app=CaptionServer(FakeModels(),'a'*32,library=self.lib)
        self.lib.recording_append('meeting','session','mic',0,b'\1\0'*16000)
        self.lib.recording_finish('session',True);self.lib.finish('meeting',True)
        async with serve(app.handle,'127.0.0.1',0,process_request=app.http) as server:
            port=server.sockets[0].getsockname()[1];headers={'Authorization':'Bearer '+'a'*32}
            async with connect(f'ws://127.0.0.1:{port}/library',additional_headers=headers) as ws:
                await ws.send(json.dumps({'op':'audio_export','meeting_id':'meeting','track_id':'session:mic'}))
                header=json.loads(await ws.recv());self.assertEqual(header['type'],'audio.export')
                data=bytearray()
                while len(data)<header['bytes']:
                    block=await ws.recv();self.assertIsInstance(block,bytes);self.assertLessEqual(len(block),256*1024);data.extend(block)
                receipt=json.loads(await ws.recv());self.assertEqual(receipt['result']['sha256'],hashlib.sha256(data).hexdigest())
                self.assertEqual(data[44:],b'\1\0'*16000)
            async with connect(f'ws://127.0.0.1:{port}/ws',additional_headers=headers) as ws:
                await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'save_audio':True,'meeting_id':'disconnect'}))
                while json.loads(await ws.recv())['type']!='session.ready':pass
                await ws.send(json.dumps(packet(0,0)))
                await ws.send('{"type":"ping"}')
                while json.loads(await ws.recv())['type']!='pong':pass
            await until(lambda:not app.busy,seconds=3)
        tracks=self.lib.get('disconnect')['recordings'];self.assertEqual(len(tracks),1);self.assertEqual(tracks[0]['stored_bytes'],3200);self.assertEqual(tracks[0]['status'],'interrupted')
        self.lib._erase_transcripts(['meeting'],0)
        self.assertEqual(self.lib.recording_pcm('meeting','session:mic',0,16000),b'\1\0'*16000)
