import asyncio
import tempfile
from pathlib import Path
import unittest

import numpy as np
from server.speakers.speakers import SpeakerRegistry, unit
from server.pipeline.session import Session
from server.storage.meetings import MeetingLibrary
from tests.test_server import FakeModels, packet, until
from tests.test_meetings import event


def voice(vector, duration=3):
    return {'status': 'ok', 'embedding': unit(vector), 'duration': duration}


class SpeakerRegistryTests(unittest.TestCase):
    def test_new_and_returning_people_keep_append_only_numbers(self):
        registry = SpeakerRegistry()
        self.assertEqual([registry.identify(voice(v))['speaker_id'] for v in np.eye(5)], [1, 2, 3, 4, 5])
        self.assertEqual(registry.identify(voice([.98, .1, 0, 0, 0]))['speaker_id'], 1)
        self.assertEqual(registry.identify(voice([0, 0, 1, .1, 0]))['speaker_id'], 3)
        self.assertEqual(registry.next_number, 6)

    def test_short_unknown_near_tie_and_mixed_are_not_invented_people(self):
        registry = SpeakerRegistry()
        self.assertIsNone(registry.identify(voice([1, 0], .9))['speaker_id'])
        registry.identify(voice([1, 0])); registry.identify(voice([0, 1]))
        self.assertIsNone(registry.identify(voice([1, 1]))['speaker_id'])
        self.assertIsNone(registry.identify({'status': 'mixed'})['speaker_id'])
        self.assertEqual(registry.next_number, 3)

    def test_retained_number_floor_and_bad_embeddings(self):
        self.assertEqual(SpeakerRegistry(12).identify(voice([1, 0]))['speaker_id'], 12)
        for bad in ([0, 0], [float('nan'), 1], [[1, 0]]):
            with self.assertRaises(ValueError): unit(bad)


class SpeakerFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_final_text_and_speaker_are_immutable_against_late_work(self):
        class Backend(FakeModels):
            async def embed_speaker(self, audio, check_turns=False):
                return voice([1, 0])
        events=[]; backend=Backend(); session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            session.audio(packet(0,0,16000)); session.audio(packet(1,16000,16000)); session.flush()
            await until(lambda:any(e['type']=='caption.final' for e in events))
            final=next(e for e in events if e['type']=='caption.final')
            self.assertEqual(final['speaker_id'],1)
            self.assertTrue(any(e['type']=='caption.ended' for e in events))
            caption=session.captions[final['utterance_id']]
            session.schedule_asr(caption,b'\x01\0'*32000,True)
            await asyncio.sleep(.02)
            self.assertEqual([e for e in events if e['type']=='caption.final'],[final])
        finally: await session.close()

    async def test_speaker_failure_does_not_break_transcription(self):
        class Backend(FakeModels):
            async def embed_speaker(self, audio, check_turns=False): raise RuntimeError('test')
        events=[]; session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        try:
            session.audio(packet(0,0,16000));session.audio(packet(1,16000,16000));session.flush()
            await until(lambda:any(e['type']=='caption.final' for e in events))
            final=next(e for e in events if e['type']=='caption.final')
            self.assertEqual(final['status'],'ok');self.assertEqual(final['speaker_status'],'unavailable')
        finally:await session.close()

    async def test_archive_preserves_labels_and_locked_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'archive.sqlite3'; store=MeetingLibrary(path)
            meeting=store.begin('m','session',['ko','en'])
            store.event(meeting,event('source.final',text='hello',speaker_id=3,speaker_status='matched'))
            store.event(meeting,event('caption.final',translation='안녕',speaker_id=3,speaker_status='matched'))
            store.event(meeting,event('caption.final',translation='stale',speaker_id=7))
            store.close();store=MeetingLibrary(path)
            caption=store.get(meeting)['captions'][0]
            self.assertEqual(caption['speaker_id'],3);self.assertEqual(caption['translation'],'안녕')
            store.close()

    async def test_continuous_speaker_change_splits_audio_without_dropping_samples(self):
        class Backend(FakeModels):
            async def embed_speaker(self, audio, check_turns=False):
                wave=np.frombuffer(audio,dtype='<i2')
                return voice([1,0] if np.mean(wave)>=0 else [0,1],len(wave)/16000)
        events=[]; backend=Backend(); session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
        all_audio=bytearray()
        try:
            seq=0
            for value, count in [(4000,30),(-4000,40),(4000,40)]:
                for _ in range(count):
                    raw=np.full(1600,value,dtype='<i2').tobytes();all_audio.extend(raw)
                    import base64
                    session.audio({'type':'audio','source':'system','seq':seq,'sample_start':seq*1600,'pcm16':base64.b64encode(raw).decode()})
                    seq+=1;await asyncio.sleep(.002)
            await session.stop()
            finals=[job for kind,job in backend.calls if kind=='asr' and job.final]
            self.assertGreaterEqual(sum(job.reason=='speaker_change' for job in finals),2)
            self.assertEqual(b''.join(job.audio for job in finals),bytes(all_audio))
            self.assertEqual([e['speaker_id'] for e in events if e['type']=='caption.final'],[1,2,1])
        finally:await session.close()

    async def test_transport_reconnect_retains_voice_registry_and_completed_meeting_releases_it(self):
        import json
        from websockets.asyncio.client import connect
        from websockets.asyncio.server import serve
        from server.transport.app import CaptionServer
        class Backend(FakeModels):
            async def embed_speaker(self, audio, check_turns=False):return voice([1,0])
        with tempfile.TemporaryDirectory() as directory:
            store=MeetingLibrary(Path(directory)/'archive.sqlite3');app=CaptionServer(Backend(),'a'*32,library=store)
            server=await serve(app.handle,'127.0.0.1',0,process_request=app.http)
            url=f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws';headers={'Authorization':'Bearer '+'a'*32}
            async def ready(ws):
                while True:
                    e=json.loads(await ws.recv())
                    if e['type']=='session.ready':return e
            try:
                async with connect(url,additional_headers=headers) as ws:
                    await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'meeting_id':'m'}))
                    initial=await ready(ws)
                    await ws.send(json.dumps(packet(0,0,16000)));await ws.send(json.dumps(packet(1,16000,16000)));await ws.send('{"type":"flush"}')
                    while json.loads(await ws.recv())['type']!='caption.final':pass
                await until(lambda:not app.busy)
                async with connect(url,additional_headers=headers) as ws:
                    await ws.send(json.dumps({'type':'start','languages':['ko','en'],'sources':{'mic':'ko','system':'en'},'save_transcript':True,'meeting_id':'m'}))
                    resumed=await ready(ws)
                    self.assertEqual(initial['speaker_scope'],resumed['speaker_scope'])
                    self.assertEqual(resumed['speaker_continuity'],'resumed')
                    await ws.send(json.dumps(packet(0,0,16000)));await ws.send(json.dumps(packet(1,16000,16000)));await ws.send('{"type":"stop"}')
                    finals=[]
                    async for raw in ws:
                        e=json.loads(raw)
                        if e['type']=='caption.final':finals.append(e)
                    self.assertEqual(finals[0]['speaker_id'],1)
                await until(lambda:not app.busy)
                self.assertNotIn('m',app.speaker_registries)
            finally:
                server.close();await server.wait_closed();store.close()

class ActiveSpeakerTests(unittest.IsolatedAsyncioTestCase):
    async def test_uncertain_cut_fragment_cannot_register_a_duplicate_but_can_match_an_existing_person(self):
        from server.pipeline.session import Caption
        for final_vector,expected in [([0,1],None),([1,0],1)]:
            class Backend(FakeModels):
                async def embed_speaker(self,audio,check_turns=False):return voice(final_vector)
            events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
            session.speakers.identify(voice([1,0]))
            caption=Caption('system','en','ko',0,end=32000)
            caption.speaker_status='uncertain'
            session.captions[caption.identity]=caption
            try:
                session.schedule_asr(caption,b'\x01\0'*32000,True,'speaker_change')
                await until(lambda:any(e['type']=='caption.final' for e in events))
                self.assertEqual(events[-1]['speaker_id'],expected)
                self.assertEqual(session.speakers.next_number,2)
            finally:await session.close()

    async def test_complete_new_voice_after_an_uncertain_probe_can_still_register(self):
        from server.pipeline.session import Caption
        class Backend(FakeModels):
            async def embed_speaker(self,audio,check_turns=False):return voice([0,1])
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        session.speakers.identify(voice([1,0]))
        caption=Caption('system','en','ko',0,end=48000);caption.speaker_status='uncertain'
        session.captions[caption.identity]=caption
        try:
            session.schedule_asr(caption,b'\x01\0'*48000,True,'silence')
            await until(lambda:any(e['type']=='caption.final' for e in events))
            self.assertEqual(events[-1]['speaker_id'],2)
            self.assertEqual(session.speakers.next_number,3)
        finally:await session.close()

    async def test_confident_same_person_adapts_without_splitting_or_training_profiles(self):
        from server.pipeline.session import Caption
        vectors={1:[.8,.6,0],2:[.65,.76,0],3:[.3,.954,0],4:[0,0,1]}
        class Backend(FakeModels):
            async def embed_speaker(self,audio,check_turns=False):
                value=int(np.frombuffer(audio,dtype='<i2')[0])
                return voice(vectors.get(value,[1,0,0]))
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        source=session.sources['system'];caption=Caption('system','en','ko',0,end=96000)
        caption.voice_reference=unit([1,0,0]);caption.speaker_id=1;caption.speaker_status='matched'
        source.caption=caption;source.audio=bytearray(np.ones(96000,dtype='<i2').tobytes())
        session.captions[caption.identity]=caption
        session.speakers.identify(voice([1,0,0]))
        session.speakers.voices[0].samples.append(unit([.3,.954,0]))
        revision=session.speakers.revision
        references=[x.copy() for x in session.speakers.voices[0].samples]
        async def probe(value,start):
            session.voice_pending['system']=(caption,np.full(25600,value,dtype='<i2').tobytes(),start)
            session.voice_changed.set()
            await until(lambda:caption.speaker_observed_end>=start+25600 or source.caption is not caption)
        try:
            for i,value in enumerate([1,2,3,3]):await probe(value,i*12800)
            self.assertIs(source.caption,caption)
            self.assertFalse(any(e['type']=='caption.ended' for e in events))
            self.assertGreater(float(caption.voice_reference@unit(vectors[3])),.45)
            self.assertAlmostEqual(float(np.linalg.norm(caption.voice_reference)),1.,places=5)
            self.assertEqual(session.speakers.revision,revision)
            self.assertEqual(len(session.speakers.voices[0].samples),2)
            for before,after in zip(references,session.speakers.voices[0].samples):np.testing.assert_array_equal(before,after)
            # A clearly different new voice must still split and get number 2.
            await probe(4,51200);await probe(4,64000)
            self.assertTrue(any(e['type']=='caption.started' and e['speaker_id']==2 for e in events))
            self.assertEqual(session.speakers.next_number,3)
        finally:await session.close()

    async def test_similar_known_person_needs_nonoverlapping_agreement_without_reference_drift(self):
        from server.pipeline.session import Caption
        class Backend(FakeModels):
            async def embed_speaker(self,audio,check_turns=False):return voice([.8,.6])
        events=[];session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},events.append)
        source=session.sources['system'];caption=Caption('system','en','ko',0,end=96000)
        caption.voice_reference=unit([1,0]);caption.speaker_id=1;caption.speaker_status='matched'
        source.caption=caption;source.audio=bytearray(np.ones(96000,dtype='<i2').tobytes())
        session.captions[caption.identity]=caption
        session.speakers.identify(voice([1,0]))
        session.speakers.identify(voice([0,1]))
        session.speakers.voices[1].samples=[unit([.8,.6])]
        before=caption.voice_reference.copy()
        try:
            for start in [16000,28800]:
                session.voice_pending['system']=(caption,np.ones(25600,dtype='<i2').tobytes(),start)
                session.voice_changed.set();await until(lambda:caption.speaker_observed_end==start+25600)
                self.assertIs(source.caption,caption)
            np.testing.assert_array_equal(caption.voice_reference,before)
            self.assertEqual(caption.speaker_id,1)
            session.voice_pending['system']=(caption,np.ones(25600,dtype='<i2').tobytes(),41600)
            session.voice_changed.set()
            await until(lambda:source.caption is not caption)
            self.assertTrue(any(e['type']=='caption.started' and e['speaker_id']==2 for e in events))
            self.assertEqual(session.speakers.next_number,3)
        finally:await session.close()

    async def test_user_merged_numbers_do_not_become_a_false_known_person_change(self):
        from server.pipeline.session import Caption
        class Backend(FakeModels):
            async def embed_speaker(self,audio,check_turns=False):return voice([.8,.6])
        session=Session(Backend(),['ko','en'],{'mic':'ko','system':'en'},lambda e:None)
        source=session.sources['system'];caption=Caption('system','en','ko',0,end=96000)
        caption.voice_reference=unit([1,0]);caption.speaker_id=1;caption.speaker_status='matched'
        source.caption=caption;source.audio=bytearray(np.ones(96000,dtype='<i2').tobytes())
        session.captions[caption.identity]=caption
        session.speakers.identify(voice([1,0]));session.speakers.identify(voice([0,1]))
        session.speakers.voices[1].samples=[unit([.8,.6])]
        session.annotations['merges']={'2':1}
        try:
            for start in [16000,28800,41600]:
                session.voice_pending['system']=(caption,np.ones(25600,dtype='<i2').tobytes(),start)
                session.voice_changed.set();await until(lambda:caption.speaker_observed_end==start+25600)
            self.assertIs(source.caption,caption);self.assertIsNone(source.voice_candidate)
            self.assertEqual(session.speakers.next_number,3)
            self.assertEqual([v.number for v in session.speakers.voices],[1,2])
        finally:await session.close()

    async def test_ambiguous_first_probe_can_match_an_existing_person_before_the_turn_ends(self):
        class Backend(FakeModels):
            def __init__(self):super().__init__();self.probes=0
            async def embed_speaker(self,audio,check_turns=False):
                self.probes+=1
                return voice([.55,.835]) if self.probes==1 else voice([.98,.2])
        backend=Backend();events=[];session=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append)
        session.speakers.identify(voice([1,0]))
        try:
            session.audio(packet(0,0,16000));session.audio(packet(1,16000,16000))
            await until(lambda:any(e['type']=='speaker.updated' for e in events))
            self.assertIsNone(next(e for e in events if e['type']=='speaker.updated')['speaker_id'])
            session.audio(packet(2,32000,12800))
            await until(lambda:any(e['type']=='speaker.updated' and e.get('speaker_id')==1 for e in events))
            self.assertFalse(any(e['type']=='caption.ended' for e in events))
            self.assertEqual(session.speakers.next_number,2)
        finally:await session.close()

    async def test_retry_does_not_allocate_a_new_identity_or_relax_matching_thresholds(self):
        registry=SpeakerRegistry();registry.identify(voice([1,0,0]))
        self.assertIsNone(registry.identify(voice([0,1,0]),allow_new=False)['speaker_id'])
        self.assertIsNone(registry.identify(voice([.55,.835,0]),allow_new=False)['speaker_id'])
        self.assertEqual(registry.next_number,2);self.assertEqual(len(registry.voices),1)
        self.assertEqual(registry.identify(voice([.98,.1,0]),allow_new=False)['speaker_id'],1)
