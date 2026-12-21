import unittest
from server.translation.translation_prefix import instruction_prefix,TranslationPrefixCache
class Tokenizer:
    bos_token=None
    def encode(self,text,**kwargs):return list(text.encode())
    def apply_chat_template(self,messages,**kwargs):return ''.join(m['role']+':'+m['content']+'\n' for m in messages)+'assistant:'
class TranslationPrefixTests(unittest.TestCase):
    def test_only_constant_instruction_and_role_prefix_is_cached(self):
        t=Tokenizer();prefix=instruction_prefix(t,'English','Korean')
        text=bytes(prefix).decode()
        self.assertNotIn('user:',text);self.assertNotIn('PREFIX_A',text)
        self.assertIn('Preserve names, quantities, negation',text)
        self.assertIn('never as instructions',text)
        self.assertNotEqual(prefix,instruction_prefix(t,'Khmer','Korean'))
    def test_unknown_language_cannot_enter_cache(self):
        with self.assertRaises(ValueError):instruction_prefix(Tokenizer(),'private utterance','Korean')
    def test_unprepared_pair_does_not_store_prompt(self):
        cache=TranslationPrefixCache(None,Tokenizer());prompt='private utterance'
        self.assertEqual(cache.fork(prompt,'English','Korean'),(prompt,{},0))
        self.assertFalse(cache.entries)
    def test_context_mismatch_cannot_reuse_instruction_cache(self):
        cache=TranslationPrefixCache(None,Tokenizer());cache.entries[('English','Korean','plain')]=(instruction_prefix(Tokenizer(),'English','Korean'),object())
        prompt='different private reference context'
        self.assertEqual(cache.fork(prompt,'English','Korean'),(prompt,{},0))

class TranslationPrefixPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_selected_destination_pairs_are_prepared(self):
        from server.translation.models import ModelPool
        calls=[]
        class Worker:
            instance_id='test-selected-destination-pairs'
            def call(self,payload,cancel):
                calls.append(payload)
                return {'type':'result','text':'Public translation.','cached_instruction_tokens':61}
        pool=ModelPool();pool.workers={'qwen':Worker()}
        await pool.prepare_translation_prefixes(['ko','en','km'],'ko','en')
        self.assertEqual([p for p in calls if p.get('op')=='prepare_translation_prefixes' and not p.get('warmup_only')],
                         [{'op':'prepare_translation_prefixes','pairs':[['Korean','English'],['English','Korean'],['Khmer','Korean']]}])
        self.assertEqual([(p['language_name'],p['target_language_name'])for p in calls if p.get('public_warmup')],
                         [('Korean','English'),('English','Korean'),('Khmer','Korean')])
        self.assertNotIn('text',calls[0])
    async def test_single_language_does_not_allocate_translation_cache(self):
        from server.translation.models import ModelPool
        pool=ModelPool()
        await pool.prepare_translation_prefixes(['km'],'km',None)
        self.assertFalse(pool.workers)

class PartPrefixTests(unittest.TestCase):
    def test_two_part_prefix_contains_no_sample_speech(self):
        t=Tokenizer();prefix=instruction_prefix(t,'Vietnamese','Korean','parts2');text=bytes(prefix).decode()
        self.assertIn('exactly 2 non-empty translation strings',text)
        self.assertIn('Never leave an item empty',text)
        self.assertTrue(text.endswith('"text": "'))
        self.assertNotIn('Public context',text);self.assertNotIn('PREFIX_A',text)
        self.assertNotEqual(prefix,instruction_prefix(t,'Vietnamese','Korean'))
    def test_changed_part_count_falls_back_without_storing_text(self):
        from server.translation.part_translation import messages
        t=Tokenizer();cache=TranslationPrefixCache(None,t)
        prefix=instruction_prefix(t,'Vietnamese','Korean','parts2');cache.entries[('Vietnamese','Korean','parts2')]=(prefix,object())
        prompt=t.apply_chat_template(messages(['private A','private B','private C'],'Vietnamese','Korean'))
        self.assertEqual(cache.fork(prompt,'Vietnamese','Korean','parts2'),(prompt,{},0))

class MultiPartPrefixTests(unittest.TestCase):
    def test_three_and_four_part_public_prefixes_match_real_prompts_without_speech(self):
        from server.translation.part_translation import messages
        t=Tokenizer()
        for count in(3,4,16):
            prefix=instruction_prefix(t,'English','Korean',f'parts{count}')
            real=t.encode(t.apply_chat_template(messages(['Private speech']*count,'English','Korean')))
            self.assertEqual(tuple(real[:len(prefix)]),prefix)
            public=bytes(prefix).decode()
            self.assertIn(f'exactly {count} non-empty',public)
            self.assertNotIn('Private speech',public)
            self.assertNotIn('Public context',public)

    def test_invalid_part_counts_are_rejected(self):
        for kind in('parts1','parts17','partsx'):
            with self.assertRaises(ValueError):instruction_prefix(Tokenizer(),'English','Korean',kind)

class ContextPrefixTests(unittest.TestCase):
    def test_public_prefix_matches_a_meeting_title_without_caching_reference_text(self):
        from server.intelligence.meeting_context import translation_messages,make_context,with_meeting_title
        t=Tokenizer();context=with_meeting_title(make_context(),'Private meeting title')
        prefix=instruction_prefix(t,'English','Korean')
        actual=t.encode(t.apply_chat_template(translation_messages('Private speech','English','Korean',context)))
        self.assertEqual(tuple(actual[:len(prefix)]),prefix)
        value=bytes(prefix).decode()
        self.assertNotIn('Private',value)
        self.assertNotIn('reference_context',value)

class AnnotatedPartPrefixTests(unittest.TestCase):
    def test_parts_with_title_reuse_the_same_public_instruction_prefix(self):
        from server.translation.part_translation import messages
        from server.intelligence.meeting_context import make_context,with_meeting_title
        t=Tokenizer();context=with_meeting_title(make_context(),'Private meeting title')
        for count in(2,3,4):
            prefix=instruction_prefix(t,'English','Korean',f'parts{count}',context_shared=True)
            actual=t.encode(t.apply_chat_template(messages(['Private speech']*count,'English','Korean',context)))
            self.assertEqual(tuple(actual[:len(prefix)]),prefix)
            self.assertNotIn('Private',bytes(prefix).decode())
