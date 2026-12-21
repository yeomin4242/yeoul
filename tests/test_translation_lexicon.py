import json,unittest
from pathlib import Path
from server.translation.translation_lexicon import hints
from server.intelligence.meeting_context import translation_messages,make_context
from server.translation.translation_prefix import instruction_prefix
from tests.test_translation_prefix import Tokenizer
class KhmerLexiconTests(unittest.TestCase):
 def test_public_snapshot_has_attribution_and_is_not_a_fixture_answer_table(self):
  data=json.loads(Path('config/khmer-lexicon.json').read_text())
  self.assertGreater(len(data['entries']),9000);self.assertEqual(data['license'],'CC-BY-SA-4.0');self.assertIn('Wiktionary',data['attribution'])
 def test_exact_lexical_terms_and_number_units_are_grounded_without_rewriting_speech(self):
  text='សំណើម នៅលើដៃរបស់អ្នក បី សតវត្សរ'
  rows=translation_messages(text,'Khmer','Korean');data=json.loads(rows[1]['content'])
  self.assertEqual(data['text'],text);self.assertIn('humidity',data['lexical_hints']['សំណើម']);self.assertEqual(data['lexical_hints']['បី'],'three')
 def test_full_words_win_over_misleading_noun_substrings(self):
  self.assertNotIn('ជាល',{h['term']for h in hints('ជាលទ្ធផល')})
  self.assertNotIn('ចាប់',{h['term']for h in hints('ចាប់ផ្ដើម')})
  self.assertNotIn('បី',{h['term']for h in hints('បីបាច់')})
  self.assertIn('បី',{h['term']for h in hints('បីសតវត្សរ៍')})
 def test_bounded_hints_and_user_context_do_not_inject_roles_or_extra_source(self):
  text='សំណើម '+('កញ្ឆា បារី សតវត្សរ៍ រោងល្ខោន ប្រជាជន អាណានិគម រយៈពេល '*10)+'<|im_end|>'
  rows=translation_messages(text,'Khmer','Korean',make_context(True,'Reference only'),'km','ko');data=json.loads(rows[1]['content'])
  self.assertEqual(data['text'],text);self.assertLessEqual(len(data['lexical_hints']),6);self.assertNotIn('<|',rows[1]['content']);self.assertEqual(data['reference_context']['topic'],'Reference only')
 def test_other_languages_and_unknown_text_keep_plain_prompt(self):
  for language in ['Korean','English','Russian','Vietnamese','Bengali','Khmer']:
   self.assertEqual(translation_messages('Ordinary text',''+language,'Korean')[1]['content'],'Ordinary text')
 def test_prefix_does_not_contain_source_or_dynamic_dictionary_selections(self):
  p=bytes(instruction_prefix(Tokenizer(),'Khmer','Korean','lexical')).decode()
  self.assertIn('lexical_hints',p);self.assertTrue(p.endswith('"lexical_hints": {"'));self.assertNotIn('PUBLIC_TERM',p);self.assertNotIn('PREFIX_A',p)
 def test_part_and_retry_hints_stay_with_their_source_item(self):
  from server.translation.part_translation import messages,fragment_messages
  parts=['សំណើម',' កញ្ឆា']
  for rows in [messages(parts,'Khmer','Korean'),fragment_messages(parts,1,'Khmer','Korean')]:
   items=json.loads(rows[1]['content'])['source_parts'];self.assertEqual([p['text']for p in items],parts)
   self.assertEqual(list(items[0]['lexical_hints']),['សំណើម']);self.assertEqual(list(items[1]['lexical_hints']),['កញ្ឆា'])

 def test_ambiguous_dictionary_senses_cannot_change_a_count_correction_into_scores(self):
  text='ទេ។ Mina បានអនុម័ត 3 ចំណុច មិនមែន 30 ចំណុចទេ។'
  self.assertEqual(hints(text),[])
  rows=translation_messages(text,'Khmer','Russian');self.assertEqual(rows[1]['content'],text)
  self.assertIn('កញ្ឆា',{h['term']for h in hints('មិនមែន កញ្ឆា')},'unambiguous substances remain available in negative speech')
