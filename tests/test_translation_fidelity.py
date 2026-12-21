"""Explicit source grammar and exact dictionary senses, never guessed speech."""
import json,unittest
from server.intelligence.meeting_context import translation_messages,make_context

class TranslationFidelityTests(unittest.TestCase):
 def test_garbled_lead_does_not_erase_the_explicit_negative_scope(self):
  text='그냥 모면 모고, 목이면 고기고 면도기라고 다 똑같은 면도기 아니잖아요.'
  rows=translation_messages(text,'Korean','English')
  data=json.loads(rows[1]['content'])
  self.assertEqual(data['text'],text)
  self.assertEqual(data['negative_spans'][0]['source'],'다 똑같은 면도기 아니잖아요.')
  self.assertIn('negative main clause',rows[0]['content'])
 def test_food_terms_stay_exact_and_absent_words_cannot_be_hinted(self):
  for text,forms in [('Oyster emulsion and egg yolk.',{'Oyster','emulsion','egg yolk'}),('Our take on oysters and beef in London.',{'oysters','beef'})]:
   with self.subTest(text=text):
    data=json.loads(translation_messages(text,'English','Korean')[1]['content'])
    self.assertEqual(data['text'],text)
    self.assertEqual(set(data['dictionary_senses']),forms)
    self.assertIn('굴',next(value for key,value in data['dictionary_senses'].items()if key.casefold().startswith('oyster')))
 def test_plain_non_food_and_positive_or_ambiguous_questions_keep_plain_payload(self):
  for text,source,target in [('We approved the plan.','English','Korean'),('다 똑같은 면도기잖아요.','Korean','English'),('다 똑같은 거 아니에요?','Korean','English'),('모두 같은 것은 아니잖아요라고 말했다.','Korean','English'),('아니잖아요는 부정 표현입니다.','Korean','English'),('We took the Oyster card to Oyster Bay.','English','Korean')]:
   with self.subTest(text=text):self.assertEqual(translation_messages(text,source,target)[1]['content'],text)
 def test_reference_context_keeps_user_preferred_spellings_and_exact_source(self):
  context=make_context(True,catalog={'revision':1,'entries':[{'term':'oyster','translations':{'ko':'참굴'},'enabled':True}]})
  rows=translation_messages('Oyster emulsion.','English','Korean',context,'en','ko')
  data=json.loads(rows[1]['content']);self.assertEqual(data['text'],'Oyster emulsion.')
  self.assertEqual(data['reference_context']['terms'][0]['preferred'],'참굴')
  self.assertIn('preferred spellings take precedence',rows[0]['content'])
 def test_no_new_annotations_for_other_directions(self):
  self.assertEqual(translation_messages('Oyster emulsion.','English','Russian')[1]['content'],'Oyster emulsion.')
  self.assertEqual(translation_messages('모두 동의한 것은 아니잖아요.','Korean','Vietnamese')[1]['content'],'모두 동의한 것은 아니잖아요.')
 def test_annotations_never_cross_source_items(self):
  from server.translation.part_translation import messages,fragment_messages
  parts=['Oyster emulsion.','We approved the plan.']
  data=json.loads(messages(parts,'English','Korean')[1]['content'])
  self.assertIn('dictionary_senses',data['source_parts'][0])
  self.assertNotIn('dictionary_senses',data['source_parts'][1])
  self.assertNotIn('dictionary_senses',fragment_messages(parts,1,'English','Korean')[0]['content'])
  negative=['모두 동의한 것은 아니잖아요.','다음 주에 검토해요.']
  data=json.loads(messages(negative,'Korean','English')[1]['content'])
  self.assertEqual(len(data['source_parts'][0]['negative_spans']),1)
  self.assertNotIn('negative_spans',data['source_parts'][1])
 def test_dictionary_regular_plurals_and_non_food_emulsion(self):
  data=json.loads(translation_messages('Fresh anchovies and mussels.','English','Korean')[1]['content'])
  self.assertEqual(set(data['dictionary_senses']),{'anchovies','mussels'})
  text='The emulsion is used in the engine.'
  self.assertEqual(translation_messages(text,'English','Korean')[1]['content'],text)
 def test_asking_for_a_word_keeps_the_question_subject_in_the_original_language(self):
  for text,term in [('What is turnip in Korean?','turnip'),('How do you say hello in Korean?','hello')]:
   with self.subTest(text=text):
    rows=translation_messages(text,'English','Korean');data=json.loads(rows[1]['content'])
    self.assertEqual(data['text'],text);self.assertEqual(data['language_questions'],[{'term':term}])
    self.assertIn('Never answer',rows[0]['content'])
 def test_pronouns_and_reference_phrases_are_not_protected_dictionary_mentions(self):
  for text in ('What is this in Korean?','What is her name in Korean?','How do you say that in Korean?'):
   with self.subTest(text=text):self.assertEqual(translation_messages(text,'English','Korean')[1]['content'],text)
