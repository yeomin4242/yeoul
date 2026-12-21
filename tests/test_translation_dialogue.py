"""Only a recent confirmed term question may disambiguate a phonetic echo."""
import copy,unittest
from server.intelligence.meeting_context import make_context
from server.translation.translation_dialogue import TermMemory

class TranslationDialogueTests(unittest.TestCase):
 def setUp(self):
  self.memory=TermMemory();self.memory.observe('system','en','What is turnip in Korean?',97*16000)
  self.text='Ah, suum. But they have different texture and different flavor than Korean suum.'
 def context(self,**kw):
  return self.memory.context(make_context(),kw.get('source','system'),kw.get('language','en'),kw.get('target','ko'),kw.get('start',97*16000),kw.get('text',self.text))
 def test_actual_phonetic_echo_receives_confirmed_question_and_dictionary(self):
  for alias in ('suum','zuma','sunmu','zimmo'):
   context=self.context(text=self.text.replace('suum',alias))
   self.assertTrue(context['enabled']);self.assertIn('What is turnip in Korean?',context['topic']);self.assertIn('순무',context['topic'])
 def test_actual_unequal_phonetic_spellings_and_korean_suffix_still_refer_back(self):
  context=self.context(text='Ah, suumoo. But they have different texture and different flavor than Korean suumoona.')
  self.assertTrue(context['enabled']);self.assertIn('순무',context['topic'])
 def test_other_source_expired_or_wrong_direction_never_borrows_question(self):
  for options in ({'source':'mic'},{'start':109*16000},{'language':'ko'},{'target':'en'}):
   self.assertFalse(self.context(**options)['enabled'])
 def test_explicit_other_ingredient_or_unrelated_name_is_not_replaced(self):
  for alias in ('beef','oyster','kumquat','Beethoven'):
   self.assertFalse(self.context(text=self.text.replace('suum',alias))['enabled'])
 def test_question_itself_and_arbitrary_followup_receive_no_answer_hint(self):
  for text in ('What is turnip in Korean?','Korean food is delicious.','Ah, suum. Nice to meet you.'):
   self.assertFalse(self.context(text=text)['enabled'])
 def test_existing_references_are_preserved_and_source_text_is_never_rewritten(self):
  base=make_context(True,'Original user topic');before=copy.deepcopy(base)
  result=self.memory.context(base,'system','en','ko',97*16000,self.text)
  self.assertEqual(base,before);self.assertIn('Original user topic',result['topic']);self.assertEqual(self.text,'Ah, suum. But they have different texture and different flavor than Korean suum.')
 def test_new_term_question_replaces_old_one_and_memory_is_session_local(self):
  self.memory.observe('system','en','What is scallop in Korean?',98*16000)
  self.assertFalse(self.context(start=99*16000)['enabled'])
  self.assertFalse(TermMemory().context(make_context(),'system','en','ko',97*16000,self.text)['enabled'])

class IngredientEllipsisTests(unittest.TestCase):
 def test_soft_c_foreign_echo_and_elliptical_korean_comparison_keep_the_confirmed_ingredient(self):
  m=TermMemory();m.observe('system','en','What is turnip in Korean?',97*16000)
  text='Ah, cinema. But they have different texture and different flavor than Korean. So we.'
  c=m.context(make_context(),'system','en','ko',97*16000,text)
  self.assertTrue(c['enabled']);self.assertIn('순무',c['topic'])
 def test_no_recent_question_or_explicit_other_food_cannot_borrow_the_ingredient(self):
  m=TermMemory();text='Ah, cinema. But they have different texture and different flavor than Korean. So we.'
  self.assertFalse(m.context(make_context(),'system','en','ko',97*16000,text)['enabled'])
  m.observe('system','en','What is turnip in Korean?',97*16000)
  self.assertFalse(m.context(make_context(),'system','en','ko',110*16000,text)['enabled'])
  self.assertFalse(m.context(make_context(),'system','en','ko',97*16000,text.replace('cinema','beef'))['enabled'])
