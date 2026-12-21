from unittest import TestCase
import numpy as np
from server.speakers.native_diarization import NativeDiarizationStream

class Model:
    first_samples,chunk_samples,step_frames = 16680,17040,72
    def audio_chunk_start(self, frame):return frame*160-256
    def infer(self,wave,first,last,cache):
        frames = 0 if cache is None else cache['frames']
        start = 0 if first else self.audio_chunk_start(frames)
        count = (start+len(wave))//160-frames if last else 72
        p = np.full((count,8),.1,np.float32);p[:,0]=.9
        return p,{'frames':frames+count}

class NativeDiarizationTests(TestCase):
    def test_independent_stream_caches_and_exact_final_tail(self):
        model=Model();a=NativeDiarizationStream(model,stream_id='a');b=NativeDiarizationStream(model,stream_id='b')
        ca,cb=[],[]
        for n in range(20):
            ca.extend(a.append_audio(b'\0'*3200,n*1600))
            if n<10:cb.extend(b.append_audio(b'\0'*3200,n*1600))
        ca.extend(a.finish());cb.extend(b.finish())
        assert sum(len(c.active) for c in ca)==200 and sum(len(c.active) for c in cb)==100
        assert a.cache is b.cache is None and not len(a.buffer) and not len(b.buffer)
        assert all(c.stream_id=='a' for c in ca) and all(c.stream_id=='b' for c in cb)
        assert ca[-1].final and cb[-1].final and a.finish()==[]
        assert a.peak_buffer_samples<2*16000 and b.peak_buffer_samples<2*16000

    def test_partial_first_chunk_and_nonzero_origin_preserve_positions(self):
        s=NativeDiarizationStream(Model(),origin_sample=12345)
        assert s.append_audio(b'\0'*3200,12345)==[]
        chunks=s.finish();assert len(chunks)==1 and len(chunks[0].active)==10
        assert chunks[0].input_end_sample==12345+1600
        with self.assertRaises(ValueError):s.append_audio(b'\0\0',12345+1600)

    def test_bad_sequence_never_mutates_input(self):
        s=NativeDiarizationStream(Model())
        with self.assertRaises(ValueError):s.append_audio(b'\0'*3200,10)
        assert s.input_samples==0 and not len(s.buffer)

    def test_invalid_model_probability_closes_stream_without_cached_data(self):
        class Broken(Model):
            def infer(self,*args):return np.full((72,8),np.nan),{'frames':72}
        s=NativeDiarizationStream(Broken())
        s.append_audio(b'\0'*32000,0)
        with self.assertRaises(ValueError):s.append_audio(b'\0'*3200,16000)
        assert s.failed and s.cache is None and not len(s.buffer)
        with self.assertRaises(ValueError):s.append_audio(b'\0\0',17600)

    def test_invalid_final_result_cannot_resume_a_cleared_cache(self):
        class BrokenFinal(Model):
            def infer(self,wave,first,last,cache):
                if last:return np.full((10,8),np.nan),None
                return super().infer(wave,first,last,cache)
        s=NativeDiarizationStream(BrokenFinal());s.append_audio(b'\0'*3200,0)
        with self.assertRaises(ValueError):s.finish()
        assert s.closed and s.failed and s.cache is None and not len(s.buffer)
        with self.assertRaises(ValueError):s.append_audio(b'\0\0',1600)

    def test_invalid_stream_identity_matches_tracker_contract(self):
        for value in ['', 'a/b', 'a b', '\n', 3, 'x'*129]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                NativeDiarizationStream(Model(),stream_id=value)

    def test_optional_cache_discard_never_runs_a_final_inference(self):
        class Counted(Model):
            calls=0
            def infer(self,*args):self.calls+=1;return super().infer(*args)
        model=Counted();stream=NativeDiarizationStream(model)
        stream.append_audio(b'\0'*32000,0);stream.append_audio(b'\0'*3200,16000);calls=model.calls
        stream.discard();self.assertEqual(stream.finish(),[]);self.assertEqual(calls,model.calls)
        self.assertTrue(stream.closed);self.assertIsNone(stream.cache);self.assertFalse(len(stream.buffer))
