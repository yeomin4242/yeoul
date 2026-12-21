import copy,unittest
from server.speakers.word_speakers import annotate_words
R=16000
def region(a,b,n,**kw):return {'start_sample':round(a*R),'end_sample':round(b*R),'speaker_id':n,**kw}
def word(text,a,b,p=.9):return {'word':text,'start_s':a,'end_s':b,'probability':p}
class WordSpeakersTests(unittest.TestCase):
 def test_one_caption_two_people_without_rewriting_or_reordering_source(self):
  text='Yes. 다음 주에 확인할게요.';words=[word('Yes.',0,.3),word(' 다음 주에',.4,1),word(' 확인할게요.',1,1.5)];before=copy.deepcopy(words)
  r=annotate_words(text,words,0,2*R,[region(0,.35,1),region(.4,1.6,9)])
  self.assertEqual([v['speaker_id'] for v in r['runs']],[1,9]);self.assertEqual(''.join(v['text'] for v in r['runs']),text);self.assertEqual(words,before)
 def test_crossing_people_and_sustained_overlap_stay_mixed(self):
  for regions,overlaps in [([region(0,.25,1),region(.25,.5,2)],[]),([region(0,.5,1)],[(1000,2000)])]:
   r=annotate_words('Yes',[word('Yes',0,.5)],0,R,regions,overlaps=overlaps);self.assertEqual(r['words'][0]['speaker_status'],'mixed');self.assertIsNone(r['words'][0]['speaker_id'])
 def test_gap_unknown_and_low_probability_are_not_assigned(self):
  for regions,kw,status in [([region(0,.5,1)],{'gaps':[(100,200)]},'unavailable'),([region(0,.1,1)],{},'uncertain'),([],{},'uncertain')]:
   r=annotate_words('a',[word('a',0,.5)],0,R,regions,**kw);self.assertIsNone(r['words'][0]['speaker_id']);self.assertEqual(r['words'][0]['speaker_status'],status)
  self.assertIsNone(annotate_words('a',[word('a',0,.5,.1)],0,R,[region(0,.5,1)])['words'][0]['speaker_id'])
 def test_timing_and_identity_are_source_relative_with_provisional_state(self):
  r=annotate_words('Hi',[word('Hi',0,.2)],10*R,11*R,[region(10,10.2,7,provisional=True)])
  self.assertEqual(r['words'][0]['speaker_id'],7);self.assertEqual(r['words'][0]['start_sample'],10*R);self.assertEqual(r['words'][0]['speaker_status'],'provisional')
 def test_zero_time_punctuation_does_not_create_a_new_voice_or_change_unicode(self):
  r=annotate_words('Добрый день!',[word('Добрый',0,.4),word(' день',.4,.8),word('!',.8,.8)],0,R,[region(0,.8,3)])
  self.assertEqual(len(r['runs']),1);self.assertEqual(r['runs'][0]['text'],'Добрый день!')
 def test_invalid_alignment_fails_instead_of_guessing_or_changing_text(self):
  for words in [[word('b',0,.5)],[word('a',float('nan'),.5)],[word('a',0,2)],[word('a',0,.5,p=2)],[word('a',.3,.5),word('',.1,.2)]]:
   with self.assertRaises(ValueError):annotate_words('a',words,0,R,[])
 def test_duplicate_overlap_reports_use_union_and_raw_numbers_are_not_merged(self):
  r=annotate_words('ab',[word('a',0,.2),word('b',.3,.5)],0,R,[region(0,.2,1),region(.3,.5,2)],overlaps=[(0,100),(0,100)])
  self.assertEqual([v['speaker_id'] for v in r['words']],[1,2])
 def test_conflicting_unknown_evidence_cannot_be_silently_ignored(self):
  r=annotate_words('Yes',[word('Yes',0,.5)],0,R,[region(0,.5,1),region(0,.5,None)])
  self.assertIsNone(r['words'][0]['speaker_id'])
 def test_zero_time_lexical_word_does_not_borrow_previous_person(self):
  r=annotate_words('Hi yes',[word('Hi',0,.2),word(' yes',.2,.2)],0,R,[region(0,.5,1)])
  self.assertEqual(r['words'][0]['speaker_id'],1);self.assertIsNone(r['words'][1]['speaker_id'])
 def test_malformed_region_or_boolean_identity_is_rejected(self):
  for rows in [[{'start_sample':0,'end_sample':100}], [region(0,.5,True)], [region(.5,0,1)]]:
   with self.assertRaises(ValueError):annotate_words('a',[word('a',0,.5)],0,R,rows)
