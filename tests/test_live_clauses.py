from tests.asr_helpers import legacy_pool
import asyncio,copy,unittest
from server.pipeline.session import Session
from tests.test_server import FakeModels,packet,until
from tests.test_word_speakers import word
R=16000
TEXT='We have reviewed the complete report. Now we are preparing the next steps.'
WORDS=[word('We',0,.2),word(' have',.2,.4),word(' reviewed',.4,.6),word(' the',.6,.8),word(' complete',.8,1.1),word(' report.',1.1,1.6),word(' Now',1.8,2),word(' we',2,2.2),word(' are',2.2,2.4),word(' preparing',2.4,2.7),word(' the',2.7,2.8),word(' next',2.8,3),word(' steps.',3,3.2)]
class Native:
 failed=False;regions={'mic':[],'system':[]};live={};gaps={'mic':[],'system':[]};overlaps={'mic':[],'system':[]}
 async def barrier(self):pass
 def apply(self,c):c.speech_observed=True
 async def finish(self):pass
class LiveClauseTests(unittest.IsolatedAsyncioTestCase):
 async def test_continuous_speech_starts_the_next_paragraph_before_silence_or_stop(self):
  backend=FakeModels();events=[];final_context=[]
  async def recognize(job):
   backend.calls.append(('asr',job));job.caption.speech_observed=True
   if job.final:
    final_context.append(bytes(job.caption.right_context))
    return {'type':'result','text':'We have reviewed the complete report.'}
   return {'type':'result','text':TEXT,'word_timings':WORDS}
  backend.recognize=recognize
  s=Session(backend,['en','ko'],{'mic':'en','system':'ko'},events.append);s.caption_turns=True;s.native_speakers=Native();self.addAsyncCleanup(s.close)
  for i in range(46):
   s.audio(packet(i,i*1600));await asyncio.sleep(.002)
  await until(lambda:any(e['type']=='source.final' and e.get('end_reason')=='stable_clause'for e in events))
  final=next(e for e in events if e['type']=='source.final'and e.get('end_reason')=='stable_clause')
  self.assertLess(final['end_sample'],s.sources['mic'].expected)
  self.assertTrue(any(e['type']=='caption.started'and e['utterance_id']!=final['utterance_id']for e in events))
  self.assertTrue(any(kind=='asr'and job.align_words and not job.final for kind,job in backend.calls))
  self.assertFalse(s.stopping)
  active=s.sources['mic'];self.assertEqual(active.caption.start+len(active.audio)//2,active.expected)
  prefix_jobs=[j for kind,j in backend.calls if kind=='asr'and j.final and j.caption.identity==final['utterance_id']]
  self.assertEqual(len(prefix_jobs),1)
  self.assertGreaterEqual(len(final_context[0]),int(.8*R)*2) # final cleanup releases the mutable caption's audio
  await until(lambda:any(e['type']=='caption.final'and e['utterance_id']==final['utterance_id']and e.get('translation')for e in events))

class BoundarySafetyTests(unittest.TestCase):
 def test_only_agreed_complete_prefix_is_cut_and_all_text_is_preserved(self):
  from server.pipeline.live_clauses import boundary
  result=boundary(TEXT,TEXT,WORDS,0,5*R);self.assertIsNotNone(result)
  self.assertEqual(result['text'],'We have reviewed the complete report.')
  self.assertEqual(result['text']+' '+result['remainder'],TEXT)
  self.assertIsNone(boundary(TEXT,'We have rejected the earlier report.',WORDS,0,5*R))
 def test_bad_or_low_confidence_word_clocks_do_not_force_a_boundary(self):
  from server.pipeline.live_clauses import boundary
  bad=copy.deepcopy(WORDS)
  for item in bad:item['probability']=.1
  self.assertIsNone(boundary(TEXT,TEXT,bad,0,5*R))
  self.assertIsNone(boundary(TEXT,TEXT,WORDS,0,R))
  self.assertIsNone(boundary(TEXT,TEXT,[{}],0,5*R))
 def test_tail_has_real_audio_context_and_tiny_responses_are_not_forced_apart(self):
  from server.pipeline.live_clauses import boundary
  self.assertIsNone(boundary(TEXT,TEXT,WORDS,0,2*R))
  self.assertIsNone(boundary('Yes. No.','Yes. No.',[word('Yes.',0,.3),word(' No.',.4,.7)],0,5*R))

class AlignmentRoutingTests(unittest.IsolatedAsyncioTestCase):
 async def test_live_alignment_is_opt_in_and_only_enabled_for_validated_languages(self):
  from server.pipeline.session import Caption,Job
  payloads=[]
  class Worker:
   def call(self,payload,cancel):payloads.append(payload);return {'type':'result','text':'speech'}
  pool=legacy_pool();pool.workers={'whisper':Worker()}
  for language,final,expected in [('en',False,True),('ko',False,True),('ru',False,False),('vi',False,False),('ru',True,True)]:
   caption=Caption('mic',language,'ko'if language!='ko'else'en',0);caption.language_confirmed=True
   await pool.recognize(Job(caption,1,final,audio=b'\0\0'*R*3,align_words=True))
   self.assertEqual(payloads[-1]['align_words'],expected)

class BoundedWindowTests(unittest.TestCase):
 def test_unstable_prefix_has_no_early_cut_but_a_speech_confirmed_long_window_can_be_redecoded(self):
  from server.pipeline.live_clauses import boundary
  words=[{**w,'start_s':w['start_s']*2,'end_s':w['end_s']*2}for w in WORDS]
  self.assertIsNone(boundary(TEXT,'A changing initial hypothesis',words,0,7*R))
  cut=boundary(TEXT,'A changing initial hypothesis',words,0,7*R,allow_unstable=True)
  self.assertIsNotNone(cut);self.assertFalse(cut['agreed']);self.assertGreaterEqual(cut['sample'],2.5*R)
  self.assertEqual(cut['text']+' '+cut['remainder'],TEXT)

class EmptyPartialTests(unittest.IsolatedAsyncioTestCase):
 async def test_empty_draft_keeps_last_speech_and_next_alignment_eligible(self):
  backend=FakeModels();events=[];partials=0
  async def recognize(job):
   nonlocal partials
   backend.calls.append(('asr',job))
   if job.final:return {'type':'result','text':''}
   partials+=1
   return {'type':'result','text':'We have reviewed the complete report.' if partials%2 else ''}
  backend.recognize=recognize
  s=Session(backend,['en','ko'],{'mic':'en','system':'ko'},events.append);s.caption_turns=True;s.native_speakers=Native();self.addAsyncCleanup(s.close)
  for i in range(36):
   s.audio(packet(i,i*1600));await asyncio.sleep(.003)
  await until(lambda:partials>=4)
  self.assertTrue(any(e['type']=='source.partial'and e.get('text')for e in events))
  self.assertFalse(any(e['type']=='source.partial'and not e.get('text')for e in events))
  self.assertTrue(s.sources['mic'].caption.text)
  aligned=[job for kind,job in backend.calls if kind=='asr'and len(job.audio)>=2*R*2 and not job.final]
  self.assertTrue(aligned);self.assertTrue(all(job.align_words for job in aligned))
  await s.stop()
  self.assertEqual(next(e for e in reversed(events)if e['type']=='source.final')['text'],'')

class PrefixBoundaryTests(unittest.TestCase):
 def test_a_completed_agreed_word_is_not_discarded_when_more_speech_arrives(self):
  from server.pipeline.session import stable_prefix
  self.assertEqual(stable_prefix('We reviewed the report','We reviewed the report. Next steps.'),'We reviewed the report.')
  self.assertEqual(stable_prefix('안 나오더라고','안 나오더라고. 아니 가족들이랑','ko'),'안 나오더라고.')
  self.assertEqual(stable_prefix('The value is 1','The value is 1.5 today'),'The value is')
  self.assertEqual(stable_prefix('The value is 1','The value is 1.'),'The value is')
  self.assertEqual(stable_prefix('The value is 1','The value is 1,'),'The value is')
  self.assertEqual(stable_prefix('The value is 1','The value is 1. Next'),'The value is 1.')
  self.assertEqual(stable_prefix('We translate','We translated the report'),'We')
 def test_the_agreed_sentence_boundary_can_be_cut_before_the_long_window_fallback(self):
  from server.pipeline.live_clauses import boundary
  text='We have reviewed the complete report. Now we are preparing the next steps.'
  cut=boundary(text,'We have reviewed the complete report',WORDS,0,int(3.8*R))
  self.assertIsNotNone(cut);self.assertTrue(cut['agreed']);self.assertEqual(cut['text'],'We have reviewed the complete report.')

class TranslationSourceTests(unittest.IsolatedAsyncioTestCase):
 async def test_streamed_translation_names_the_job_source_even_if_live_caption_has_changed(self):
  from server.pipeline.session import Caption,Job
  events=[];s=Session(FakeModels(),['en','ko'],{'mic':'en','system':'ko'},events.append);self.addAsyncCleanup(s.close)
  caption=Caption('mic','en','ko',0,text='We are meeting tomorrow.',applied=2,translation_revision=1)
  job=Job(caption,1,False,text='You are moving tomorrow.',source_revision=1);caption.desired=job
  s.delta(job,{'text_delta':'당신은 이사합니다.'})
  self.assertEqual(events[-1]['translation_source_text'],'You are moving tomorrow.')
  self.assertEqual(events[-1]['source_revision'],1)

class RepeatedClockTests(unittest.TestCase):
 def test_low_token_score_with_two_matching_word_clocks_is_redecoded_instead_of_waiting_four_seconds(self):
  from server.pipeline.live_clauses import boundary
  text='정한이 형이 얘기를 안 해주고 내가 언제 얘기해 줄 거야'
  words=[word('정한이',0,1.06),word(' 형이',1.06,1.26),word(' 얘기를',1.26,1.34),word(' 안',1.34,1.54),word(' 해주고',1.54,1.84),word(' 내가',1.84,2.28),word(' 언제',2.28,2.6),word(' 얘기해',2.6,3.18),word(' 줄',3.18,3.3),word(' 거야',3.3,3.58)]
  for row,p in zip(words,[.33,.36,.49,.98,.17,.29,.52,.5,.26,.27]):row['probability']=p
  previous='정한이 형이 얘기를 안 해주고';prior={'text':previous,'words':copy.deepcopy(words[:5]),'end':3*R}
  self.assertIsNone(boundary(text,previous,words,0,int(3.6*R),allow_unstable=True))
  cut=boundary(text,previous,words,0,int(3.6*R),allow_unstable=True,previous_alignment=prior)
  self.assertIsNotNone(cut);self.assertEqual(cut['text'],previous);self.assertTrue(cut['requires_redecode']);self.assertLess(cut['sample'],2*R)
  # A moved clock, contradictory wording, or generally poor scores cannot certify it.
  bad=copy.deepcopy(prior);bad['words'][-1]['end_s']+=.2
  self.assertIsNone(boundary(text,previous,words,0,int(3.6*R),allow_unstable=True,previous_alignment=bad))
  bad=copy.deepcopy(prior);bad['text']='전혀 다른 말입니다'
  self.assertIsNone(boundary(text,previous,words,0,int(3.6*R),allow_unstable=True,previous_alignment=bad))
  bad=copy.deepcopy(prior)
  for row in bad['words']:row['probability']=.13
  self.assertIsNone(boundary(text,previous,words,0,int(3.6*R),allow_unstable=True,previous_alignment=bad))

class AcousticFrontierTests(unittest.TestCase):
 def test_a_twice_aligned_complete_clause_can_advance_into_unrecognized_spoken_tail(self):
  from server.pipeline.live_clauses import frontier
  previous='정한이 형이 얘기를 안 해줘';text='정한이 형이 얘기를 안 해주고'
  old=[word('정한이',0,1.06),word(' 형이',1.06,1.28),word(' 얘기를',1.28,1.42),word(' 안',1.42,1.6),word(' 해줘',1.6,1.82)]
  words=[word('정한이',0,1.06),word(' 형이',1.06,1.26),word(' 얘기를',1.26,1.42),word(' 안',1.42,1.58),word(' 해주고',1.58,1.84)]
  for rows in (old,words):
   for row,p in zip(rows,[.35,.3,.53,.98,.15]):row['probability']=p
  prior={'text':previous,'words':old,'end':int(2.2*R)}
  cut=frontier(text,words,0,int(2.7*R),prior)
  self.assertIsNotNone(cut);self.assertEqual(cut['sample'],int(1.84*R));self.assertEqual(cut['remainder'],'');self.assertTrue(cut['requires_redecode'])
  self.assertIsNone(frontier(text,words,0,int(2.3*R),prior))
  bad=copy.deepcopy(prior);bad['words'][-1]['end_s']=1.52
  self.assertIsNone(frontier(text,words,0,int(2.7*R),bad))
  bad=copy.deepcopy(prior);bad['text']='앞부분이 완전히 다릅니다'
  self.assertIsNone(frontier(text,words,0,int(2.7*R),bad))
 def test_incomplete_short_phrases_and_low_quality_words_never_force_a_frontier(self):
  from server.pipeline.live_clauses import frontier
  text='We want to';words=[word('We',0,.4),word(' want',.4,1.1),word(' to',1.1,1.4)]
  self.assertIsNone(frontier(text,words,0,3*R,{'text':text,'words':words,'end':2*R}))

class FrontierSessionTests(unittest.IsolatedAsyncioTestCase):
 async def test_the_frontier_redecodes_real_prefix_pcm_and_keeps_its_tail_contiguous(self):
  from server.pipeline.session import Caption,Job
  backend=FakeModels();events=[];s=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append);self.addAsyncCleanup(s.close)
  s.caption_turns=True;s.native_speakers=Native()
  old=[word('정한이',0,1.06),word(' 형이',1.06,1.28),word(' 얘기를',1.28,1.42),word(' 안',1.42,1.6),word(' 해줘',1.6,1.82)]
  words=[word('정한이',0,1.06),word(' 형이',1.06,1.26),word(' 얘기를',1.26,1.42),word(' 안',1.42,1.58),word(' 해주고',1.58,1.84)]
  for rows in (old,words):
   for row,p in zip(rows,[.35,.3,.53,.98,.15]):row['probability']=p
  caption=Caption('mic','ko','en',0,end=int(2.7*R),text='정한이 형이 얘기를 안 해주고',speech_observed=True,last_alignment={'text':'정한이 형이 얘기를 안 해줘','words':old,'end':int(2.2*R)})
  s.captions[caption.identity]=caption;source=s.sources['mic'];source.caption=caption;source.first_caption_id=caption.identity;source.audio=bytearray(b'\1\0'*int(2.7*R));source.expected=int(2.7*R)
  original_pcm=bytes(source.audio)
  job=Job(caption,1,False,audio=original_pcm,end=caption.end)
  # New audio arriving during inference must not alter the recovery snapshot.
  source.audio.extend(b'\2\0'*int(.5*R));source.expected+=int(.5*R);caption.end=source.expected
  # Old speech confirmation alone cannot authorize a new spoken tail.
  self.assertFalse(s.split_live_clause(job,{'word_timings':words},'정한이 형이 얘기를 안 해줘'))
  source.current_speech=True
  self.assertTrue(s.split_live_clause(job,{'word_timings':words},'정한이 형이 얘기를 안 해줘'))
  self.assertFalse(caption.source_final);self.assertTrue(caption.ending)
  self.assertEqual(s.asr_queue.finals[0].audio+caption.right_context,original_pcm)
  final=s.asr_queue.finals[0];self.assertEqual(final.reason,'acoustic_frontier');self.assertEqual(len(final.audio)//2,int(1.84*R))
  child=source.caption;self.assertEqual(child.left_context_prefix,'');self.assertEqual(child.left_parent_id,caption.identity);self.assertEqual(len(child.left_context)//2,int(1.84*R))
  self.assertEqual(source.caption.start+len(source.audio)//2,source.expected)
  self.assertFalse(any(e['type']=='source.final'for e in events))
  child.end=child.start+int(2.7*R);child.text=caption.text;child.speech_observed=True;child.last_alignment={'text':'정한이 형이 얘기를 안 해줘','words':old,'end':child.start+int(2.2*R)};source.audio=bytearray(b'\1\0'*int(2.7*R));source.expected=child.end
  self.assertFalse(s.split_live_clause(Job(child,2,False,end=child.end),{'word_timings':words},'정한이 형이 얘기를 안 해줘'))

class FrontierContinuationTests(unittest.TestCase):
 def test_changed_leading_filler_does_not_hide_a_twice_timed_complete_clause(self):
  from server.pipeline.live_clauses import frontier
  old=[word('나',0,.08),word(' 나올',.08,.22),word(' 줄',.22,.34),word(' 알았는데',.34,.62),word(' 안',.62,.78),word(' 나오더라고',.78,1.14),word('.',1.14,1.28)]
  words=copy.deepcopy(old);words[0]['word']='그래서'
  text=''.join(w['word']for w in words);prior={'text':''.join(w['word']for w in old),'words':old,'end':int(1.8*R)}
  cut=frontier(text,words,0,int(2.2*R),prior)
  self.assertIsNotNone(cut);self.assertEqual(cut['sample'],round(1.28*R));self.assertTrue(cut['requires_redecode']) # retain normal punctuation and the complete spoken ending

class PreviewSchedulingTests(unittest.IsolatedAsyncioTestCase):
 async def test_one_live_tail_preview_can_precede_one_final_but_cannot_starve_backlogged_finals(self):
  from server.pipeline.session import Mailbox,Caption,Job
  for backlog in (1,2):
   box=Mailbox();a=Caption('mic','ko','en',0);b=Caption('mic','ko','en',16000)
   finals=[Job(a,i,True)for i in range(backlog)]
   for final in finals:box.offer(final)
   preview=Job(b,1,False);box.offer(preview);box.preview_caption=b
   first=await box.get();self.assertIs(first,preview if backlog==1 else finals[0])
   if backlog==1:self.assertIs(await box.get(),finals[0])

class FrontierTokenizationTests(unittest.TestCase):
 def test_korean_spacing_and_one_leading_filler_keep_the_same_measured_frontier(self):
  from server.pipeline.live_clauses import frontier
  old=[word('정한이',0,1.06),word(' 형이',1.06,1.26),word(' 얘기를',1.26,1.42),word(' 안',1.42,1.58),word(' 해주고',1.58,1.84)]
  words=[word('아',0,.1),word(' 정한이',.1,1.06),word(' 형이',1.06,1.26),word(' 얘기를',1.26,1.42),word(' 안해주고',1.42,1.84)]
  for r,p in zip(old,[.35,.3,.53,.98,.15]):r['probability']=p
  for r,p in zip(words,[.05,.35,.3,.53,.7]):r['probability']=p
  text=''.join(w['word']for w in words);prior={'text':''.join(w['word']for w in old),'words':old,'end':int(2.6*R)}
  cut=frontier(text,words,0,int(3.1*R),prior)
  self.assertIsNotNone(cut);self.assertEqual(cut['sample'],int(1.84*R));self.assertTrue(cut['requires_redecode'])
 def test_real_buffer_lookahead_is_used_without_changing_the_asr_word_clock(self):
  from server.pipeline.live_clauses import frontier
  text='We have completed the report.';words=[word('We',0,.2),word(' have',.2,.4),word(' completed',.4,1.1),word(' the',1.1,1.3),word(' report.',1.3,1.84)]
  prior={'text':text,'words':copy.deepcopy(words),'end':int(2.2*R)}
  self.assertIsNone(frontier(text,words,0,int(2.6*R),prior))
  cut=frontier(text,words,0,int(2.6*R),prior,available_end=int(3.1*R))
  self.assertIsNotNone(cut);self.assertEqual(cut['sample'],int(1.84*R))

class ShortSentenceSafetyTests(unittest.TestCase):
 def test_unagreed_window_does_not_skip_a_short_completed_sentence_and_swallow_its_following_clause(self):
  from server.pipeline.live_clauses import boundary
  text='근데 안 나오더라고. 아니 가족들이랑 같이 사니까 패턴이 안 맞으니까 그래서 그래. 내가'
  rows=[word('근데',0,.1),word(' 안',.1,.25),word(' 나오더라고.',.25,.7),word(' 아니',.7,1),word(' 가족들이랑',1,1.5),word(' 같이',1.5,1.8),word(' 사니까',1.8,2),word(' 패턴이',2,2.4),word(' 안',2.4,2.6),word(' 맞으니까',2.6,3.3),word(' 그래서',3.3,3.6),word(' 그래.',3.6,4),word(' 내가',4,4.3)]
  result=boundary(text,'안 나오더라고. 아니 가족들이랑 같이 사니까 패턴이 안 맞으니까 그래서 그렇지.',rows,0,5*R,allow_unstable=True)
  self.assertIsNone(result)
  # With two observations the longer prefix can be committed exactly, without
  # throwing away its family clause through another cropped decode.
  agreed=boundary(text,text,rows,0,5*R,allow_unstable=True)
  self.assertIsNotNone(agreed);self.assertTrue(agreed['agreed'])

class ShortAgreedSentenceTests(unittest.TestCase):
 def test_short_agreed_sentence_opens_the_following_clause_without_waiting_for_a_longer_prefix(self):
  from server.pipeline.live_clauses import boundary
  text='안 나오더라고. 아니 가족들이랑 같이 사니까 패턴이 안 맞으니까'
  rows=[word('안',0,.2),word(' 나오더라고.',.2,1.3),word(' 아니',1.3,1.5),word(' 가족들이랑',1.5,2),word(' 같이',2,2.2),word(' 사니까',2.2,2.5),word(' 패턴이',2.5,2.8),word(' 안',2.8,3),word(' 맞으니까',3,3.4)]
  result=boundary(text,'안 나오더라고',rows,0,4*R,allow_unstable=True)
  self.assertIsNotNone(result);self.assertTrue(result['agreed']);self.assertEqual(result['text'],'안 나오더라고.')
  self.assertEqual(result['remainder'],'아니 가족들이랑 같이 사니까 패턴이 안 맞으니까')

class PrefixClockSafetyTests(unittest.TestCase):
 def test_a_changed_leading_filler_cannot_delay_a_twice_timed_completed_sentence(self):
  from server.pipeline.live_clauses import boundary
  old='나혼자서 나올 줄 알았는데 안 나오더라고'
  text='그래서 나올 줄 알았는데 안 나오더라고. 아니 가족들이랑 같이 사니까 패턴이 안 맞으니까'
  rows=[word('그래서',0,0),word(' 나올',0,.22),word(' 줄',.22,.34),word(' 알았는데',.34,.62),word(' 안',.62,.78),word(' 나오더라고',.78,1.14),word('.',1.14,1.26),word(' 아니',1.26,1.68),word(' 가족들이랑',1.68,2.4),word(' 같이',2.4,2.6),word(' 사니까',2.6,2.92),word(' 패턴이',2.92,3.5),word(' 안',3.5,3.62),word(' 맞으니까',3.62,3.92)]
  for row in rows[7:]:
   for key in ('start_s','end_s'):row[key]=1.26+(row[key]-1.26)*.55
  for row in rows:row['probability']=.6
  previous=copy.deepcopy(rows[:6]);previous[0]['word']='나혼자서'
  prior={'text':old,'words':previous,'end':2*R}
  cut=boundary(text,old,rows,0,3*R,allow_unstable=True,previous_alignment=prior)
  self.assertIsNotNone(cut);self.assertLess(cut['sample'],1.4*R);self.assertTrue(cut['requires_redecode']);self.assertFalse(cut['agreed'])
  self.assertTrue(cut['remainder'].startswith('아니 가족들이랑'))
  bad=copy.deepcopy(prior);bad['words'][-1]['end_s']+=.3
  self.assertIsNone(boundary(text,old,rows,0,3*R,allow_unstable=True,previous_alignment=bad))

class RecognizedTailSentenceTests(unittest.TestCase):
 def test_high_confidence_completed_sentence_with_repeated_body_can_release_a_recognized_tail(self):
  from server.pipeline.live_clauses import boundary
  old='나혼자서 나올 줄 알았는데 안 나오더라고'
  text='그래서 나올 줄 알았는데 안 나오더라고. 아니 가족들이랑 같이 사니까'
  rows=[word('그래서',0,0),word(' 나올',0,.22),word(' 줄',.22,.34),word(' 알았는데',.34,.62),word(' 안',.62,.78),word(' 나오더라고',.78,1.14),word('.',1.14,1.26),word(' 아니',1.26,1.68),word(' 가족들이랑',1.68,2.4),word(' 같이',2.4,2.6),word(' 사니까',2.6,2.92)]
  for row,p in zip(rows,[.49,.81,.58,.98,.63,.86,.25,.32,.66,.92,.96]):row['probability']=p
  cut=boundary(text,old,rows,0,3*R,allow_unstable=True)
  self.assertIsNotNone(cut);self.assertLess(cut['sample'],1.4*R);self.assertTrue(cut['requires_redecode']);self.assertFalse(cut['agreed']);self.assertEqual(cut['remainder'],'아니 가족들이랑 같이 사니까')
  self.assertIsNone(boundary(text,'전혀 다른 내용입니다',rows,0,3*R,allow_unstable=True))
  self.assertIsNone(boundary(text,old,rows,0,3*R))
  bad=copy.deepcopy(rows)
  for row in bad:row['probability']=.55
  self.assertIsNone(boundary(text,old,bad,0,3*R,allow_unstable=True))

class AgreedBodyTests(unittest.TestCase):
 def test_a_stable_spoken_body_survives_one_changed_name_without_cropped_redecode(self):
  from server.pipeline.live_clauses import boundary
  text='재민아 술 먹으면 조금 취해서 나올 줄 알았는데 안 나오더라고'
  words=[word('재민아',0,.4),word(' 술',.4,.6),word(' 먹으면',.6,1),word(' 조금',1,1.2),word(' 취해서',1.2,1.5),word(' 나올',1.5,1.8),word(' 줄',1.8,2),word(' 알았는데',2,2.5),word(' 안',2.5,2.7),word(' 나오더라고',2.7,3.2)]
  previous='세민아 술 먹으면 조금 취해서 나올 줄 알았는데';old=copy.deepcopy(words[:8]);old[0]['word']='세민아'
  r=boundary(text,previous,words,0,int(3.5*R),allow_unstable=True,previous_alignment={'text':previous,'words':old,'end':3*R})
  self.assertIsNotNone(r);self.assertTrue(r['body_agreed']);self.assertTrue(r['requires_redecode']);self.assertIn('술 먹으면 조금 취해서 나올 줄 알았는데',r['text'])
  bad=copy.deepcopy(old)
  for w in bad:w['probability']=.2
  r=boundary(text,previous,words,0,int(3.5*R),allow_unstable=True,previous_alignment={'text':previous,'words':bad,'end':3*R})
  self.assertTrue(r is None or not r.get('body_agreed'))

class PunctuationAgreementTests(unittest.TestCase):
 def test_punctuation_change_does_not_redecode_and_erase_an_already_repeated_body(self):
  from server.pipeline.live_clauses import boundary
  text='Alex we have reviewed the complete report. Next we will discuss the budget.'
  rows=[word('Alex',0,.3),word(' we',.3,.5),word(' have',.5,.7),word(' reviewed',.7,1),word(' the',1,1.2),word(' complete',1.2,1.5),word(' report.',1.5,1.8),word(' Next',1.8,2),word(' we',2,2.2),word(' will',2.2,2.4),word(' discuss',2.4,2.6),word(' the',2.6,2.8),word(' budget.',2.8,3)]
  for r in rows:r['probability']=.63
  old=copy.deepcopy(rows[:7]);old[0]['word']='Alex!';previous=''.join(w['word']for w in old)
  cut=boundary(text,previous,rows,0,int(3.5*R),allow_unstable=True,previous_alignment={'text':previous,'words':old,'end':int(2.4*R)})
  self.assertIsNotNone(cut);self.assertTrue(cut['body_agreed']);self.assertTrue(cut['requires_redecode'])

class NativePreviewCadenceTests(unittest.IsolatedAsyncioTestCase):
 async def test_native_live_preview_remains_fresh_without_removing_the_pending_job_bound(self):
  backend=FakeModels();events=[];s=Session(backend,['en','ko'],{'mic':'en','system':'ko'},events.append)
  self.addAsyncCleanup(s.close);s.caption_turns=True;s.native_speakers=Native()
  s.audio(packet(0,0,9600));await until(lambda: any(e['type']=='source.partial'for e in events))
  s.asr_seconds['whisper']=2
  s.audio(packet(1,9600,9600));await until(lambda:sum(e['type']=='source.partial'for e in events)>=2)
  self.assertLessEqual(len(s.asr_queue.partials),1)

class TimedMorphologyTests(unittest.TestCase):
 def test_small_morphology_change_can_propose_the_same_timed_boundary_but_other_content_cannot(self):
  from server.pipeline.live_clauses import boundary
  before='근데 내가 봤을 때 잘 안 되는 거 같아.';after='근데 내가 봤을 때 잘 안 된 거 같아.'
  def timed(text):return [word((' 'if i else'')+t,i*.3,(i+1)*.3)for i,t in enumerate(text.split())]
  words=timed(after+' Now');prior={'text':before,'words':timed(before),'end':4*R}
  cut=boundary(after+' Now',before,words,0,int(4.3*R),allow_unstable=True,previous_alignment=prior)
  self.assertTrue(cut['body_agreed']);self.assertEqual(cut['text'],after)
  changed={'text':'오늘 회의에서 우리는 새로운 제품 계획을 검토한다.','words':timed('오늘 회의에서 우리는 새로운 제품 계획을 검토한다.'),'end':4*R}
  cut=boundary(after+' Now',changed['text'],words,0,int(4.3*R),allow_unstable=True,previous_alignment=changed)
  self.assertFalse(cut and cut.get('body_agreed'))

class CompletedTailSessionTests(unittest.IsolatedAsyncioTestCase):
 async def test_later_completed_sentence_advances_with_fresh_speech_before_tail_words_are_recognized(self):
  from server.pipeline.session import Caption,Job
  backend=FakeModels();events=[];s=Session(backend,['en','ko'],{'mic':'en','system':'ko'},events.append);self.addAsyncCleanup(s.close)
  s.caption_turns=True;s.native_speakers=Native();text='We have reviewed the report.'
  words=[word('We',0,.3),word(' have',.3,.6),word(' reviewed',.6,1),word(' the',1,1.3),word(' report.',1.3,1.7)]
  c=Caption('mic','en','ko',5*R,end=8*R,text=text,speech_observed=True,last_alignment={'text':text,'words':words,'end':int(7.3*R)})
  source=s.sources['mic'];source.caption=c;source.first_caption_id='already-finished';source.audio=bytearray(b'\1\0'*3*R);source.expected=c.end;s.captions[c.identity]=c
  job=Job(c,1,False,end=c.end)
  self.assertFalse(s.split_live_clause(job,{'word_timings':words},text))
  source.current_speech=True
  self.assertTrue(s.split_live_clause(job,{'word_timings':words},text))
  self.assertTrue(c.ending);self.assertFalse(c.source_final);self.assertEqual(source.caption.start+len(source.audio)//2,source.expected)
  self.assertEqual(s.asr_queue.finals[0].reason,'acoustic_frontier')

class ConfirmedContextTests(unittest.IsolatedAsyncioTestCase):
 async def test_next_paragraph_uses_verified_parent_words_and_never_its_old_draft(self):
  from server.pipeline.session import Caption
  s=Session(FakeModels(),['en','ko'],{'mic':'en','system':'ko'},lambda e:None);self.addAsyncCleanup(s.close)
  parent=Caption('mic','en','ko',0,end=3*R,text='Actually we always agree.')
  child=Caption('mic','en','ko',3*R,left_parent_id=parent.identity,left_context=b'\1\0'*2*R,left_context_language='en',left_context_prefix='an old draft')
  s.captions[parent.identity]=parent;s.captions[child.identity]=child
  words=[word('Actually',0,.6),word(' we',.7,1.1),word(' always',1.1,2.1),word(' agree.',2.1,3)]
  s.confirm_left_context(parent,words);self.assertEqual(child.left_context_prefix,'')
  parent.source_final=True;s.confirm_left_context(parent,words);self.assertEqual(child.left_context_prefix,'always agree.')
  s.confirm_left_context(parent,[word('Wrong words',0,1)]);self.assertEqual(child.left_context_prefix,'')

class ShortCompletedClauseTests(unittest.TestCase):
 def test_real_short_native_clause_can_advance_without_waiting_for_family_words(self):
  from server.pipeline.live_clauses import frontier
  words=[word('안',0,.12),word(' 나오더라고',.12,.52)];words[0]['probability']=.09
  prior={'text':'안 나오더라고','words':copy.deepcopy(words),'end':int(1.24*R)}
  cut=frontier('안 나오더라고',words,0,int(1.64*R),prior,allow_short_completed=True)
  self.assertIsNotNone(cut);self.assertEqual(cut['sample'],int(.52*R));self.assertTrue(cut['requires_redecode'])
  self.assertIsNone(frontier('안 나오더라고',words,0,int(1.64*R),prior))
 def test_short_frontier_does_not_create_tiny_english_or_incomplete_clauses(self):
  from server.pipeline.live_clauses import frontier
  for text in ['You.','Absolutely.','안 나오는']:
   words=[word((' 'if i else'')+t,i*.2,(i+1)*.2)for i,t in enumerate(text.split())]
   self.assertIsNone(frontier(text,words,0,2*R,{'text':text,'words':words,'end':int(1.5*R)},allow_short_completed=True))

class ShortQuestionSafetyTests(unittest.TestCase):
 def test_short_question_fragments_do_not_take_the_fast_predicate_path(self):
  from server.pipeline.live_clauses import frontier,boundary
  text='내가 언제 그런?';words=[word('내가',0,.2),word(' 언제',.2,.5),word(' 그런?',.5,1.1)]
  self.assertIsNone(frontier(text,words,0,3*R,{'text':text,'words':words,'end':2*R},allow_short_completed=True))
  full=words+[word(' 언제',1.18,1.4),word(' 그랬어?',1.4,1.8)]
  self.assertIsNone(boundary(text+' 언제 그랬어?',text,full,0,3*R))


class ShortExclamationTests(unittest.TestCase):
 def test_agreed_three_word_korean_exclamation_advances_but_question_fragment_does_not(self):
  from server.pipeline.live_clauses import frontier
  text='앞으로 가 바보야!';words=[word('앞으로',0,1.1),word(' 가',1.1,1.32),word(' 바보야!',1.32,1.88)]
  prior={'text':text,'words':copy.deepcopy(words),'end':int(2.6*R)}
  self.assertIsNotNone(frontier(text,words,0,3*R,prior,allow_short_completed=True))
  prior['text']='앞으로 가 누구야!'
  self.assertIsNone(frontier(text,words,0,3*R,prior,allow_short_completed=True))
  self.assertIsNone(frontier(text,words,0,int(2.4*R),{**prior,'text':text,'end':int(2.2*R)},allow_short_completed=True))

class TailAlignmentCarryTests(unittest.TestCase):
 def test_exact_observed_tail_is_shifted_without_mutating_parent_clocks(self):
  from server.pipeline.live_clauses import tail_alignment,frontier
  parent=[word('앞문장',0,2),word(' 안',3,3.12),word(' 나오더라고',3.12,3.52)];saved=copy.deepcopy(parent)
  prior=tail_alignment(parent,'안 나오더라고',5*R,8*R,int(9.2*R))
  self.assertIsNotNone(prior);self.assertEqual(parent,saved);self.assertEqual(prior['end'],int(9.2*R))
  self.assertEqual(''.join(w['word']for w in prior['words']),'안 나오더라고')
  self.assertAlmostEqual(prior['words'][-1]['end_s'],.52)
  newer=[word('안',0,.12),word(' 나오더라고',.12,.54)]
  cut=frontier('안 나오더라고',newer,8*R,int(9.6*R),prior,allow_short_completed=True)
  self.assertIsNotNone(cut);self.assertTrue(cut['requires_redecode'])
 def test_fabricated_words_or_a_cut_inside_the_next_word_cannot_seed_agreement(self):
  from server.pipeline.live_clauses import tail_alignment
  for text,cut in [('다른 문장',3*R),('안 나오더라고',int(3.1*R))]:
   self.assertIsNone(tail_alignment([word('앞문장',0,2),word(' 안',3,3.12),word(' 나오더라고',3.12,3.52)],text,0,cut,5*R))
 def test_invalid_or_out_of_snapshot_clocks_cannot_seed_agreement(self):
  from server.pipeline.live_clauses import tail_alignment
  for bad in [float('nan'),-1,8]:
   self.assertIsNone(tail_alignment([word('Next',bad,9)],'Next',0,R,5*R))

class WeakKoreanBoundaryTests(unittest.TestCase):
 def test_reading_length_never_separates_an_attributive_from_its_noun(self):
  from server.pipeline.live_clauses import boundary
  text='이번에는 우리 부서에서 함께 검토했던 새로운 보고서를 내일 모두 확인합니다'
  pieces=text.split();rows=[word((' 'if i else'')+v,i*.3,(i+1)*.3)for i,v in enumerate(pieces)]
  cut=boundary(text,text,rows,0,5*R,allow_unstable=True)
  self.assertTrue(cut is None or not cut['text'].endswith(('정리했던','새로운','보고서를')),cut)
 def test_a_subject_stays_with_its_following_predicate(self):
  from server.pipeline.live_clauses import boundary
  text='우리 부서에서 함께 준비한 이번 보고서의 자세한 내용이 공개되었으면 좋겠네요'
  pieces=text.split();rows=[word((' 'if i else'')+v,i*.3,(i+1)*.3)for i,v in enumerate(pieces)]
  cut=boundary(text,text,rows,0,5*R,allow_unstable=True)
  self.assertTrue(cut is None or not cut['text'].endswith(('준비한','보고서의','자세한','내용이')),cut)
 def test_adjacent_real_repetitions_stay_on_one_side_of_the_audio_cut(self):
  from server.pipeline.live_clauses import boundary
  text='저희가 여기까지 함께 준비하고 드디어 도착했다 도착했다 이제 모두 함께 시작합니다'
  pieces=text.split();rows=[word((' 'if i else'')+v,i*.35,(i+1)*.35)for i,v in enumerate(pieces)]
  cut=boundary(text,text,rows,0,6*R,allow_unstable=True)
  self.assertFalse(cut and cut['text'].endswith('도착했다')and cut['remainder'].startswith('도착했다'),cut)

class AgreedTailReuseTests(unittest.IsolatedAsyncioTestCase):
 async def test_already_twice_timed_complete_tail_skips_a_redundant_preview(self):
  from server.pipeline.session import Caption,Job
  backend=FakeModels();events=[];s=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append);self.addAsyncCleanup(s.close)
  s.caption_turns=True;s.native_speakers=Native()
  parts=['오늘 회의는 여기서 마칩니다.','내일 오전에 다시 만납니다.','다음 일정을 함께 확인합니다.']
  pieces=' '.join(parts).split();words=[word((' 'if i else'')+v,i*.4,(i+1)*.4)for i,v in enumerate(pieces)];text=''.join(w['word']for w in words)
  end=6*R;prior={'text':text,'words':copy.deepcopy(words),'end':int(5.6*R)}
  caption=Caption('mic','ko','en',0,end=end,text=text,speech_observed=True,last_alignment=prior)
  s.captions[caption.identity]=caption;source=s.sources['mic'];source.caption=caption;source.first_caption_id=caption.identity;source.audio=bytearray(b'\1\0'*end);source.expected=end
  self.assertTrue(s.split_live_clause(Job(caption,1,False,audio=bytes(source.audio),end=end),{'word_timings':words},text))
  self.assertEqual([j.caption.text for j in s.asr_queue.finals],parts[:2])
  self.assertEqual(source.caption.text,parts[2]);self.assertEqual(source.caption.start+len(source.audio)//2,end)
  self.assertTrue(all(j.final and j.audio and not j.caption.source_final for j in s.asr_queue.finals))
 async def test_a_moved_prior_tail_clock_cannot_skip_independent_recognition(self):
  from server.pipeline.session import Caption,Job
  backend=FakeModels();events=[];s=Session(backend,['ko','en'],{'mic':'ko','system':'en'},events.append);self.addAsyncCleanup(s.close)
  s.caption_turns=True;s.native_speakers=Native()
  parts=['오늘 회의는 여기서 마칩니다.','내일 오전에 다시 만납니다.','다음 일정을 함께 확인합니다.'];pieces=' '.join(parts).split();words=[word((' 'if i else'')+v,i*.4,(i+1)*.4)for i,v in enumerate(pieces)];text=''.join(w['word']for w in words);old=copy.deepcopy(words);old[7]['end_s']-=.3
  end=6*R;caption=Caption('mic','ko','en',0,end=end,text=text,speech_observed=True,last_alignment={'text':text,'words':old,'end':int(5.6*R)})
  s.captions[caption.identity]=caption;source=s.sources['mic'];source.caption=caption;source.audio=bytearray(b'\1\0'*end);source.expected=end
  self.assertTrue(s.split_live_clause(Job(caption,1,False,audio=bytes(source.audio),end=end),{'word_timings':words},text));self.assertEqual(len(s.asr_queue.finals),1)

class CatchUpBoundaryTests(unittest.TestCase):
 def test_delayed_short_sentences_share_one_owned_verification_without_losing_text(self):
  from server.pipeline.live_clauses import boundary
  text='오늘은 모두 모였습니다. 정말 좋은 생각입니다. 이제 다음 안건을 확인합니다.';pieces=text.split();words=[word((' 'if i else'')+v,i*.4,(i+1)*.4)for i,v in enumerate(pieces)]
  cut=boundary(text,text,words,0,6*R,allow_unstable=True,catch_up=True)
  self.assertEqual(cut['text'],'오늘은 모두 모였습니다. 정말 좋은 생각입니다.');self.assertEqual(cut['text']+' '+cut['remainder'],text);self.assertLessEqual(cut['sample'],4*R)
 def test_fresh_speech_and_english_keep_the_first_sentence_boundary(self):
  from server.pipeline.live_clauses import boundary
  for catch_up,end in [(False,6*R),(True,4*R)]:
   text='오늘은 모두 모였습니다. 정말 좋은 생각입니다. 이제 다음 안건을 확인합니다.';words=[word((' 'if i else'')+v,i*.4,(i+1)*.4)for i,v in enumerate(text.split())]
   cut=boundary(text,text,words,0,end,allow_unstable=True,catch_up=catch_up);self.assertEqual(cut['text'],'오늘은 모두 모였습니다.')
  cut=boundary(TEXT,TEXT,WORDS,0,6*R,catch_up=True);self.assertEqual(cut['text'],'We have reviewed the complete report.')

