import base64
from types import SimpleNamespace
import unittest

from server.asr.qwen_sentences import boundary, candidates, signature, snapshot, tail, probe_candidate

R = 16000
TEXT = 'We have reviewed the complete report. Now we are preparing the next steps.'
UNITS = [('We',0,.2),('have',.2,.4),('reviewed',.4,.6),('the',.6,.8),
         ('complete',.8,1.1),('report',1.1,1.6),('Now',1.8,2),('we',2,2.2),
         ('are',2.2,2.4),('preparing',2.4,2.7),('the',2.7,2.8),('next',2.8,3),('steps',3,3.2)]


def aligned(text=TEXT, frames=4*R, units=UNITS):
    return snapshot(text,[SimpleNamespace(text=t,start_time=a,end_time=b)for t,a,b in units],frames)


class SentenceBoundaryTests(unittest.TestCase):
    def test_complete_following_clause_preserves_the_boundary_when_a_period_becomes_a_comma(self):
        left='Here is the complete plan'
        self.assertIn(len(left)+1,candidates(left+', and so this is how we proceed','en'))
        for text in (left+', and so',left+', and so this',
                     'Here is the very, and so this is how we proceed'):
            self.assertFalse(candidates(text,'en'),text)

    def test_brief_complete_english_predicate_can_release_the_following_language(self):
        text="We're ready. The next topic is a new plan"
        units=[("We're",0,.3),('ready',.3,.9),('The',1.2,1.35),('next',1.35,1.5),
               ('topic',1.5,1.8),('is',1.8,2),('a',2,2.1),('new',2.1,2.3),('plan',2.3,2.6)]
        old=aligned(text,round(3.1*R),units);new=aligned(text,round(3.5*R),units)
        cut=boundary(new,old,'en',0,round(3.5*R),4*R)
        self.assertIsNotNone(cut)
        self.assertEqual(cut['text'],"We're ready.")
        self.assertLess(cut['sample'],round(1.2*R))
        self.assertTrue(candidates('We know it.','en'))
        for text in ('Yeah yeah.','Three people.',"We're not.",'Hello Dr.','We and them.'):
            self.assertFalse(candidates(text,'en'),text)

    def test_bounded_probe_does_not_add_work_to_a_fast_completed_clause(self):
        prefix=TEXT.split('. ')[0]+'.'
        self.assertIsNone(probe_candidate(aligned(prefix,round(1.85*R),UNITS[:6]),'en',round(2.2*R)))

    def test_probe_needs_distinct_audio_context_and_does_not_repeat_a_failed_candidate(self):
        previous=aligned();proposed=probe_candidate(previous,'en',6*R)
        self.assertIsNotNone(proposed)
        self.assertLess(proposed['frames'],previous['audio_frames'])
        self.assertIsNone(probe_candidate(previous,'en',round(4.1*R)))
        prefix=TEXT.split('. ')[0]+'.'
        self.assertIsNone(probe_candidate(aligned(prefix,round(1.65*R),UNITS[:6]),'en',6*R))
        retried=probe_candidate(previous,'en',6*R,proposed['key'])
        self.assertTrue(retried is None or retried['key']!=proposed['key'])

    def test_request_freezes_alignment_before_the_mutable_caption_is_revised(self):
        import json
        from server.pipeline.session import Caption,Job
        from server.pipeline.caption_state import ASRRequest
        c=Caption('mic','en','en',0,last_sentence_alignment=aligned())
        request=ASRRequest.capture(Job(c,1,False,audio=b'\0\0'*(6*R),end=6*R))
        c.last_sentence_alignment['text']='Revised later.';c.last_sentence_alignment['pieces'][0]['end_s']=99
        kept=json.loads(request.sentence_alignment)
        self.assertEqual(kept['text'],TEXT);self.assertEqual(kept['pieces'][0]['end_s'],.2)

    def test_tail_rebase_never_crops_a_word_or_changes_lexical_content(self):
        current=aligned();text='Now we are preparing the next steps.'
        observed=tail(current,text,round(1.66*R))
        self.assertEqual(observed['audio_frames'],round(2.34*R))
        self.assertEqual(observed['text'],text)
        self.assertAlmostEqual(observed['pieces'][0]['start_s'],.14)
        for value,offset in [(text,round(1.9*R)),('we are preparing the next steps.',round(1.66*R)),
                             (text.replace('next','last'),round(1.66*R)),(text,4*R)]:
            self.assertIsNone(tail(current,value,offset))

    def test_clock_tolerance_cannot_cut_into_the_following_word(self):
        old=aligned(frames=round(3.5*R));new=aligned()
        old['text']=old['text'].rstrip('.');new['text']=new['text'].rstrip('.')
        old['pieces'][5]['end_s']=1.68
        new['pieces'][6]['start_s']=1.6
        self.assertIsNone(boundary(new,old,'en',0,4*R,4*R))

    def test_complete_clause_does_not_wait_for_decoder_to_insert_a_late_period(self):
        text='The team has reviewed all the current reports because we need the results'
        words=text.split();units=[(w,i*.2,(i+1)*.2)for i,w in enumerate(words)]
        old=aligned(text,round(3.5*R),units);new=aligned(text,4*R,units)
        cut=boundary(new,old,'en',0,4*R,4*R)
        self.assertIsNotNone(cut)
        self.assertEqual(cut['text'],'The team has reviewed all the current reports')
        self.assertEqual(cut['remainder'],'because we need the results')

    def test_clause_separator_needs_a_real_continuation_and_a_finished_left_side(self):
        for text in ('The team has reviewed all the reports because',
                     'The team has reviewed all the reports because of the problem',
                     'The team was never able to because we were busy',
                     'The team has reviewed all the specific because we were busy'):
            self.assertEqual(candidates(text,'en'),[],text)

    def test_late_punctuation_does_not_invalidate_a_twice_aligned_clause(self):
        text='The team has reviewed all the current reports because we need the results'
        units=[(w,i*.2,(i+1)*.2)for i,w in enumerate(text.split())]
        old=aligned(text,round(3.5*R),units)
        new=aligned(text.replace('reports because','reports. Because'),4*R,units)
        cut=boundary(new,old,'en',0,4*R,4*R)
        self.assertIsNotNone(cut)
        self.assertEqual(cut['text'],'The team has reviewed all the current reports.')

    def test_two_real_windows_can_cut_a_stable_sentence_without_word_probabilities(self):
        old=aligned(frames=round(3.5*R));new=aligned()
        cut=boundary(new,old,'en',100,100+4*R,100+4*R)
        self.assertEqual(cut['text'],'We have reviewed the complete report.')
        self.assertEqual(cut['text']+' '+cut['remainder'],TEXT)
        self.assertTrue(100+1.6*R <= cut['sample'] <= 100+1.8*R)
        self.assertTrue(all('probability' not in p for p in new['pieces']))

    def test_missing_or_same_audio_window_never_confirms_a_draft(self):
        current=aligned()
        for old in (None,current,aligned(frames=round(3.9*R))):
            self.assertIsNone(boundary(current,old,'en',0,4*R,4*R))

    def test_wrong_or_drifting_clocks_do_not_cut(self):
        for change in ('drift','zero','overlap','frames'):
            old=aligned(frames=round(3.5*R));new=aligned()
            old['text']=old['text'].rstrip('.');new['text']=new['text'].rstrip('.')
            if change=='drift':old['pieces'][5]['end_s']-=.2
            elif change=='zero':new['pieces'][5]['start_s']=new['pieces'][5]['end_s']
            elif change=='overlap':new['pieces'][6]['start_s']=1.3
            else:new['audio_frames']-=1
            self.assertIsNone(boundary(new,old,'en',0,4*R,4*R),change)

    def test_changed_negation_number_or_body_never_confirms_old_prefix(self):
        for text in (TEXT.replace('reviewed','rejected'),TEXT.replace('We have','We have not'),TEXT.replace('complete','two')):
            old=aligned(frames=round(3.5*R));old['text']=text
            self.assertIsNone(boundary(aligned(),old,'en',0,4*R,4*R))
        self.assertNotEqual(signature('The rate is 1.5.'),signature('The rate is 15.'))
        self.assertNotEqual(signature('The rate is -10.'),signature('The rate is 10.'))
        self.assertNotEqual(signature('Use 1/2 of it.'),signature('Use 12 of it.'))
        self.assertNotEqual(signature('Start at 10:30.'),signature('Start at 1030.'))
        self.assertNotEqual(signature("We can't do it."),signature('We can do it.'))

    def test_alignment_text_must_cover_the_exact_lexical_content(self):
        self.assertIsNone(aligned(text=TEXT.replace('reviewed','rejected')))
        self.assertIsNone(aligned(units=UNITS[:-1]))
        result=aligned(text=TEXT.replace('report.','report!'))
        self.assertEqual(result['text'],TEXT.replace('report.','report!'))

    def test_korean_finite_clause_is_allowed_but_an_unfinished_modifier_is_not(self):
        text='다리의 수직 간격은 15m이며 공사는 다음 달에 시작합니다.'
        ends=candidates(text,'ko')
        self.assertIn(text.index(' 공사는'),ends)
        self.assertFalse(candidates('우리가 앞으로 검토해야 하는 중요한','ko'))
        self.assertFalse(candidates('We spoke with Dr.','en'))
        self.assertFalse(candidates('The rate was 3.14','en'))

    def test_zero_length_copula_requires_two_agreeing_following_word_anchors(self):
        text='We know how acidic the chemical is. The cabbage juice changes'
        units=[('We',0,.15),('know',.15,.4),('how',.4,.55),('acidic',.55,.9),
               ('the',.9,1),('chemical',1,1.5),('is',1.6,1.6),('The',1.8,1.9),
               ('cabbage',1.9,2.1),('juice',2.1,2.3),('changes',2.3,2.6)]
        old=aligned(text,round(3.4*R),units);new=aligned(text,round(3.8*R),units)
        cut=boundary(new,old,'en',0,round(3.8*R),4*R)
        self.assertEqual(cut['text'],'We know how acidic the chemical is.')
        self.assertEqual(cut['sample'],round(1.8*R))
        old['pieces'][7]['start_s']=2.0
        self.assertIsNone(boundary(new,old,'en',0,round(3.8*R),4*R))


class SentenceActorTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_probe_partitions_original_pcm_and_still_runs_fresh_final_asr(self):
        import json
        from server.pipeline.session import Session, Caption
        from server.asr.qwen_sentences import probe_candidate
        from tests.test_server import FakeModels, until
        from tests.test_live_clauses import Native
        backend=FakeModels();backend.policy={'en':'qwen_asr'};events=[];final_audio=[];order=[]
        async def recognize(job):
            order.append(job.final)
            if job.final:
                final_audio.append(bytes(job.audio));return {'type':'result','text':'Independent final words.'}
            if job.caption.left_parent_id:return {'type':'result','text':'Fresh tail words.'}
            observed=json.loads(job.request.sentence_alignment)
            proposed=probe_candidate(observed,'en',len(job.audio)//2)
            prefix=TEXT.split('. ')[0]+'.'
            return {'type':'sentence_probe','language':'en','sentence_probe_key':proposed['key'],
                    'sentence_alignment':aligned(prefix,proposed['frames'],UNITS[:6])}
        backend.recognize=recognize
        session=Session(backend,['en'],{'mic':'en','system':'en'},events.append)
        session.native_speakers=Native();self.addAsyncCleanup(session.close)
        original=b'\1\0'*(3*R)+b'\2\0'*(3*R)
        parent=Caption('mic','en','en',0,text=TEXT,end=6*R,speech_end=6*R,
                       speech_observed=True,language_confirmed=True,last_sentence_alignment=aligned())
        session.captions[parent.identity]=parent
        source=session.sources['mic'];source.caption=parent;source.audio=bytearray(original);source.expected=6*R
        session.schedule_asr(parent,original,False)
        await until(lambda:parent.source_final)
        final=next(e for e in events if e['type']=='source.final')
        self.assertTrue(order[1], 'Fresh final ASR must precede the next caption preview')
        self.assertEqual(final['text'],'Independent final words.')
        self.assertEqual(final_audio[0]+bytes(source.audio),original)
        self.assertEqual(final['end_sample'],source.caption.start)
        self.assertEqual(final['end_reason'],'stable_clause')

    async def test_split_preserves_the_already_observed_tail_alignment_for_the_next_decode(self):
        from server.pipeline.session import Session, Caption, Job
        from tests.test_server import FakeModels
        from tests.test_live_clauses import Native
        backend=FakeModels();backend.policy={'en':'qwen_asr'}
        session=Session(backend,['en'],{'mic':'en','system':'en'},lambda e:None)
        session.native_speakers=Native();self.addAsyncCleanup(session.close)
        parent=Caption('mic','en','en',0,text=TEXT,end=4*R,speech_end=4*R,
                       speech_observed=True,language_confirmed=True)
        session.captions[parent.identity]=parent
        source=session.sources['mic'];source.caption=parent;source.audio=bytearray(b'\1\0'*(4*R));source.expected=4*R
        parent.last_sentence_alignment=aligned(frames=round(3.5*R))
        job=Job(parent,1,False,audio=bytes(source.audio),end=4*R)
        self.assertTrue(session.split_live_clause(job,{'sentence_alignment':aligned()},TEXT))
        child=source.caption;tail=child.last_sentence_alignment
        self.assertIsNotNone(tail)
        self.assertEqual(tail['text'],child.text)
        self.assertEqual(tail['audio_frames'],job.end-child.start)
        self.assertAlmostEqual(tail['pieces'][0]['start_s'],1.8-child.start/R)
        self.assertTrue(all(p['start_s']>=0 for p in tail['pieces']))
        self.assertEqual(bytes(source.audio),job.audio[child.start*2:])

    async def test_split_partitions_all_pcm_and_runs_fresh_final_asr_before_commit(self):
        from server.pipeline.session import Session
        from tests.test_server import FakeModels, packet, until
        from tests.test_live_clauses import Native
        backend=FakeModels();backend.policy={'en':'qwen_asr','ko':'qwen_asr'}
        events=[];final_audio=[]
        async def recognize(job):
            job.caption.speech_observed=True
            if job.final:
                final_audio.append(bytes(job.audio))
                return {'type':'result','text':'Independent final recognition.'}
            if job.caption.left_parent_id:return {'type':'result','text':'Now we are preparing the next steps.'}
            if len(job.audio)<round(3.4*R)*2:return {'type':'result','text':'We have reviewed the complete report.'}
            return {'type':'result','text':TEXT,'sentence_alignment':aligned(frames=len(job.audio)//2)}
        backend.recognize=recognize
        session=Session(backend,['en'],{'mic':'en','system':'en'},events.append)
        session.native_speakers=Native();self.addAsyncCleanup(session.close)
        original=[]
        for i in range(42):
            raw=((i+1)*100).to_bytes(2,'little',signed=True)*1600;original.append(raw)
            message=packet(i,i*1600);message['pcm16']=base64.b64encode(raw).decode()
            session.audio(message);await __import__('asyncio').sleep(.003)
        await until(lambda:any(e['type']=='source.final' for e in events))
        first=next(e for e in events if e['type']=='source.final')
        self.assertEqual(first['text'],'Independent final recognition.')
        self.assertEqual(first['end_reason'],'stable_clause')
        tail=session.sources['mic']
        self.assertEqual(len(final_audio),1)
        self.assertEqual(len(final_audio[0])+len(tail.audio),42*1600*2)
        self.assertEqual(final_audio[0]+bytes(tail.audio),b''.join(original))
        self.assertEqual(first['end_sample'],tail.caption.start)
        self.assertEqual(tail.caption.start+len(tail.audio)//2,tail.expected)
        self.assertFalse(session.stopping)
