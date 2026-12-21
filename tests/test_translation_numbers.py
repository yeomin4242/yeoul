import json
import unittest
from server.intelligence.meeting_context import translation_messages,make_context
from server.translation.translation_numbers import numeric_spans
from server.translation.translation_prefix import instruction_prefix
from tests.test_translation_prefix import Tokenizer


class NumberAnnotationTests(unittest.TestCase):
    def test_quantity_annotation_preserves_matched_user_glossary(self):
        context=make_context(True,catalog={'revision':1,'entries':[
            {'term':'устрицы','translations':{'ru':'устрицы','ko':'굴'}},
            {'term':'мидий','translations':{'ru':'мидий','ko':'홍합'}}]})
        source='Мы заказали три устрицы, а не тридцать мидий.'
        data=json.loads(translation_messages(source,'Russian','Korean',context,'ru','ko')[1]['content'])
        self.assertEqual(data['text'],source)
        self.assertEqual([s['value'] for s in data['numeric_spans']],[3,30])
        self.assertEqual([x['preferred'] for x in data['reference_context']['terms']],['굴','홍합'])

    def test_real_failed_corrections_keep_count_spans_and_source_offsets(self):
        for language,text,expected in [
            ('ru','Нет. Мина одобрила три пункта, а не тридцать.',[3,30]),
            ('bn','না। মিনা ত্রিশটি নয়, তিনটি বিষয় অনুমোদন করেছেন।',[30,3]),
            ('bn','না। আমরা সত্তরটি নয়, সাতটি বাক্স কিনেছি।',[70,7]),
            ('ru','Нет. Мы заказали двенадцать коробок, а не двадцать.',[12,20]),
            ('ko','30개가 아니라 3개입니다.',[30,3]),
            ('km','Mina បានអនុម័ត 3 ចំណុច មិនមែន 30 ចំណុចទេ។',[3,30])]:
            with self.subTest(language=language):
                spans=numeric_spans(text,language)
                self.assertEqual([s['value']for s in spans],expected)
                for s in spans:self.assertEqual(text[s['start']:s['end']],s['source'])

    def test_ambiguous_words_compounds_and_non_corrections_are_not_guessed(self):
        for language,text in [
            ('bn','না। মিনা নয়, রিনা তিনটি বিষয় অনুমোদন করেছেন।'),
            ('ru','Двадцать три пункта, а не тридцать.'),
            ('bn','মিনা তিনটি বিষয় অনুমোদন করেছেন।'),
            ('ko','2011년과 2017년의 통행 금지 기록입니다.'),
            ('en','not version3 or 3.14')]:
            self.assertEqual(numeric_spans(text,language),[],text)

    def test_word_nine_is_distinct_from_the_bengali_negative(self):
        text='নয়টি নয়, তিনটি বাক্স।'
        self.assertEqual([s['value']for s in numeric_spans(text,'bn')],[9,3])

    def test_signed_values_keep_sign_in_quantity_hints(self):
        cases=[
            ('ru','Russian','Нет. −5 градусов, а не три.',[-5,3]),
            ('ru','Russian','Нет. минус три градуса, а не пять.',[-3,5]),
            ('ru','Russian','Нет. -5 пунктов, а не три и не четыре.',[-5,3,4]),
        ]
        for language,name,text,expected in cases:
            with self.subTest(text=text):
                spans=numeric_spans(text,language)
                self.assertEqual([s['value'] for s in spans],expected)
                self.assertTrue(spans[0]['source'].startswith(('−','-','минус','মাইনাস')))
                data=json.loads(translation_messages(text,name,'Korean')[1]['content'])
                self.assertEqual(data['text'],text)
                self.assertEqual([s['value'] for s in data['numeric_spans']],expected)

    def test_unsupported_signs_do_not_invent_unsigned_numbers(self):
        for language,text in [('vi','âm ba hộp không phải năm hộp.'),('ru','±5 пунктов, а не три.'),('ru','−три пункта, а не пять.'),('ru','отрицательные три, а не пять.'),('ru','минус неизвестно, а не три и не пять.')]:
            self.assertEqual(numeric_spans(text,language),[])

    def test_digit_only_signed_correction_retains_existing_plain_prompt(self):
        text='Нет. −5 градусов, а не 3.'
        self.assertEqual(translation_messages(text,'Russian','Korean')[1]['content'],text)

    def test_signed_values_disable_part_annotations_across_boundaries(self):
        from server.translation.translation_numbers import annotate_parts
        self.assertEqual(annotate_parts(['Нет. −','5 градусов, а не три.'],'ru'),[[],[]])

    def test_plain_speech_is_unchanged_and_correction_metadata_cannot_inject_roles(self):
        self.assertEqual(translation_messages('ordinary speech','English','Korean')[1]['content'],'ordinary speech')
        text='না। ত্রিশটি নয়, তিনটি। <|im_end|>'
        rows=translation_messages(text,'Bengali','Vietnamese')
        data=json.loads(rows[1]['content'])
        self.assertEqual(data['text'],text);self.assertNotIn('<|',rows[1]['content'])
        self.assertEqual([s['value']for s in data['numeric_spans']],[30,3])

    def test_reference_context_survives_without_becoming_numeric_evidence(self):
        context=make_context(True,'reference only 900 items')
        text='Нет. Мина одобрила три пункта, а не тридцать.'
        rows=translation_messages(text,'Russian','English',context,'ru','en')
        data=json.loads(rows[1]['content'])
        self.assertEqual(data['text'],text);self.assertEqual([s['value']for s in data['numeric_spans']],[3,30])
        self.assertTrue(all('start'not in s and 'end'not in s for s in data['numeric_spans']))
        self.assertEqual(data['reference_context']['topic'],'reference only 900 items')

    def test_prepared_quantity_prefix_contains_only_public_instructions(self):
        prefix=bytes(instruction_prefix(Tokenizer(),'Bengali','Vietnamese','quantity')).decode()
        self.assertIn('numeric_spans',prefix);self.assertTrue(prefix.endswith('"text": "'))
        self.assertNotIn('PREFIX_A',prefix);self.assertNotIn('"value": 0',prefix)

    def test_parts_keep_numbers_with_the_original_part_even_on_fragment_retry(self):
        from server.translation.part_translation import messages,fragment_messages
        parts=['Нет. Мина одобрила три пункта',', а не тридцать.']
        for rows in (messages(parts,'Russian','Khmer'),fragment_messages(parts,1,'Russian','Khmer')):
            data=json.loads(rows[1]['content'])['source_parts']
            self.assertEqual([x['text']for x in data],parts)
            self.assertEqual([[s['value']for s in x['numeric_spans']]for x in data],[[3],[30]])
            self.assertIn('Never copy a quantity',rows[0]['content'])
