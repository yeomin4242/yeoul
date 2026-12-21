"""Bounded, RAM-only caches of public translation instructions, never utterances."""
import copy
import json
from collections import OrderedDict
from server.intelligence.meeting_context import translation_messages

NAMES=frozenset(('Korean','English','Russian','Vietnamese','Khmer','Bengali'))


def _fork_cache(cache,check_cancel):
    """Materialize one copied layer at a time, with bounded cancellation work."""
    import mlx.core as mx
    if not isinstance(cache,(list,tuple)):
        check_cancel();result=copy.deepcopy(cache);check_cancel()
        return result
    result=[]
    for layer in cache:
        check_cancel()
        copied=copy.deepcopy(layer)
        state=getattr(copied,'state',None)
        if state is not None:mx.eval(state)
        check_cancel()
        result.append(copied)
    return tuple(result) if isinstance(cache,tuple) else result

def prepared_kinds(source, reference=False, *, target=None):
    """Prepare only public prefixes that this session can request."""
    kinds=['plain','parts2']
    if source in ('Russian','Bengali','Vietnamese'):
        kinds.append('quantity')
        if reference is True:kinds.append('quantity_context')
    if source=='Khmer':kinds.append('lexical')
    if source=='Korean' and target in (None,'English'):kinds.extend(('subject','subject_reference','subject_evidence','subject_evidence_reference','subject_impersonal','subject_impersonal_reference','negative','negative_reference','negative_parts2','negative_parts2_reference'))
    if reference is True:kinds.append('reference')
    return kinds

def encode_prompt(tokenizer,prompt):
    special=tokenizer.bos_token is None or not prompt.startswith(tokenizer.bos_token)
    return list(tokenizer.encode(prompt,add_special_tokens=special))

def instruction_prefix(tokenizer,source,target,kind='plain',*,context_shared=False):
    if source not in NAMES or target not in NAMES:raise ValueError('Unsupported translation language')
    def tokens(sentinel,context=None):
        if kind=='plain':messages=translation_messages(sentinel,source,target,context)
        elif kind in ('negative','negative_reference'):
            if (source,target)!=('Korean','English'):raise ValueError('Unsupported negative instruction pair')
            from server.intelligence.meeting_context import make_context
            messages=translation_messages(sentinel+' 모두 같은 것은 아니잖아요.',source,target,
                make_context(True,'Public topic')if kind=='negative_reference'else None)
        elif kind in ('negative_parts2','negative_parts2_reference'):
            if (source,target)!=('Korean','English'):raise ValueError('Unsupported negative parts pair')
            from server.intelligence.meeting_context import make_context
            from .part_translation import messages as part_messages
            from .translation_fidelity import polarity_retry_messages
            parts=[sentinel+' ','모두 같은 것은 아니잖아요.']
            messages=part_messages(parts,source,target,make_context(True,'Public topic')if kind.endswith('_reference')else None)
            messages=polarity_retry_messages(messages,''.join(parts),source,target)
        elif kind in ('subject_impersonal','subject_impersonal_reference'):
            if (source,target)!=('Korean','English'):raise ValueError('Unsupported impersonal pair')
            from server.intelligence.meeting_context import make_context
            from .translation_subjects import impersonal_messages
            lead='이'if sentinel=='PREFIX_A'else'그'
            value=lead+' 내용을 '+sentinel+' 모르시는데.'
            messages=translation_messages(value,source,target,make_context(True,'Public topic')if kind.endswith('_reference')else None)
            messages=impersonal_messages(messages,value,source,target)
        elif kind in ('subject_evidence','subject_evidence_reference'):
            if (source,target)!=('Korean','English'):raise ValueError('Unsupported subject evidence pair')
            from server.intelligence.meeting_context import make_context
            from .translation_subjects import reference_messages
            # Vary the FIRST source character as well as a sentinel. No fixed
            # source prefix or prior referent can enter this public cache.
            lead='이'if sentinel=='PREFIX_A'else'그'
            value=lead+' 내용을 '+sentinel+' 모르시는데.'
            messages=translation_messages(value,source,target,make_context(True,'Public topic')if kind.endswith('_reference')else None)
            messages=reference_messages(messages,value,source,target,{'source':'사람들이 내용을 몰라요.','subject':'사람들이','role':'third','same_speaker':True})
        elif kind in ('subject','subject_reference'):
            if (source,target)!=('Korean','English'):raise ValueError('Unsupported subject instruction pair')
            from server.intelligence.meeting_context import make_context
            messages=translation_messages(sentinel+' 모르시는데.',source,target,
                make_context(True,'Public topic')if kind=='subject_reference'else None)
        elif kind=='reference':
            from server.intelligence.meeting_context import make_context
            messages=translation_messages(sentinel,source,target,make_context(True,'Public topic'))
        elif kind in ('quantity','quantity_context'):
            from server.intelligence.meeting_context import number_messages,make_context
            if kind=='quantity_context'and context is None:context=make_context(True,'Public topic')
            messages=number_messages(translation_messages(sentinel,source,target,context),sentinel,[{'source':'0','value':0,'start':0,'end':1}])
        elif kind=='lexical':
            from .translation_lexicon import messages as lexical_messages
            messages=lexical_messages(translation_messages('Public text',source,target),'Public text',[{'term':sentinel,'senses':['Public sense']}])
        elif kind.startswith('parts') and kind[5:].isdigit() and 2<=int(kind[5:])<=16:
            from .part_translation import messages as part_messages
            messages=part_messages([sentinel]+['Public context']*(int(kind[5:])-1),source,target,context)
        else:raise ValueError('Unsupported instruction kind')
        rendered=tokenizer.apply_chat_template(messages,tokenize=False,add_generation_prompt=True,enable_thinking=False)
        return encode_prompt(tokenizer,rendered)
    rendered=[tokens('PREFIX_A'),tokens('UNRELATED_B')]
    if kind=='plain' or context_shared:
        # Titles and idiom hints append public system instructions. Cache only
        # their shared base, so these requests also reuse it; never cache refs.
        from server.intelligence.meeting_context import make_context,with_meeting_title
        rendered.append(tokens('PUBLIC_TEXT',with_meeting_title(make_context(),'Public topic')))
    size=0
    for values in zip(*rendered):
        if any(value!=values[0] for value in values):break
        size+=1
    return tuple(rendered[0][:size])


def lexical_instruction_prefix(tokenizer,messages,source,target,*,open_ended=False):
    """Only public dictionary senses may precede the variable private text."""
    from .translation_lexicon import public_hints,messages as lexical_messages
    if source!='Khmer' or target not in NAMES:return None
    try:data=json.loads(messages[1]['content'])
    except (ValueError,IndexError,KeyError,TypeError):return None
    if (not isinstance(data,dict) or set(data) not in ({'lexical_hints','text'},{'lexical_hints','text','reference_context'})
            or not isinstance(data['text'],str) or not public_hints(data['lexical_hints'])):return None
    context=None
    if 'reference_context' in data:
        if not isinstance(data['reference_context'],dict):return None
        from server.intelligence.meeting_context import make_context
        # Reference VALUES are after the varying text and never enter the
        # prefix. Reconstruct only their fixed public system instructions.
        context=make_context(True,'Public topic')
    rendered=[]
    for sentinel in ('PREFIX_A','UNRELATED_B'):
        lexical=[{'term':term,'senses':[sense]}for term,sense in data['lexical_hints'].items()]
        rows=lexical_messages(translation_messages(sentinel,source,target,context),sentinel,lexical)
        if rows[0]!=messages[0]:return None
        prompt=tokenizer.apply_chat_template(rows,tokenize=False,add_generation_prompt=True,enable_thinking=False)
        rendered.append(encode_prompt(tokenizer,prompt))
    if open_ended:
        # The hypothetical extra public key is never prefilled. Its divergence
        # locates a checkpoint before the current dictionary is closed, so a
        # later ASR snapshot can append another definition without replaying it.
        lexical.append({'term':'PUBLIC_BOUNDARY','senses':['Public boundary']})
        rows=lexical_messages(translation_messages('Public text',source,target,context),'Public text',lexical)
        rendered.append(encode_prompt(tokenizer,tokenizer.apply_chat_template(rows,tokenize=False,add_generation_prompt=True,enable_thinking=False)))
    size=0
    for values in zip(*rendered):
        if any(value!=values[0]for value in values):break
        size+=1
    return tuple(rendered[0][:size])

class TranslationPrefixCache:
    def __init__(self,model,tokenizer,limit=32):
        self.model=model;self.tokenizer=tokenizer;self.limit=limit;self.entries=OrderedDict();self.lexical_entries=OrderedDict();self.part_entries=OrderedDict()

    def prepare(self,source,target,check_cancel,kind='plain'):
        key=(source,target,kind)
        if key in self.entries and (not kind.startswith('parts') or key in self.part_entries):
            self.entries.move_to_end(key)
            if key in self.part_entries:self.part_entries.move_to_end(key)
            return len(self.entries[key][0])
        import mlx.core as mx
        from mlx_lm.models.cache import make_prompt_cache
        tokens=instruction_prefix(self.tokenizer,source,target,kind)
        if not tokens:return 0
        check_cancel();cache=make_prompt_cache(self.model)
        base_entry=None
        if kind.startswith('parts'):
            base=instruction_prefix(self.tokenizer,source,target,kind,context_shared=True)
            if base and len(base)<len(tokens) and tokens[:len(base)]==base:
                if kind=='parts2':
                    self.model(mx.array([base]),cache=cache)
                    mx.eval([layer.state for layer in cache]);check_cancel()
                else:
                    for offset in range(0,len(base),128):
                        self.model(mx.array([base[offset:offset+128]]),cache=cache)
                        mx.eval([layer.state for layer in cache]);check_cancel()
                base_entry=(base,_fork_cache(cache,check_cancel))
        tail=tokens[len(base_entry[0]):] if base_entry else tokens
        if kind in ('quantity_context','reference'):
            base=self.entries.get((source,target,'plain'))
            if base and len(base[0])<len(tokens)and tokens[:len(base[0])]==base[0]:
                cache=_fork_cache(base[1],check_cancel);tail=tokens[len(base[0]):]
        if tail:
            if kind=='reference':
                # This may run lazily after eviction. Keep live cancellation
                # bounded even when no prepared base prefix remains.
                for offset in range(0,len(tail),128):
                    self.model(mx.array([tail[offset:offset+128]]),cache=cache)
                    mx.eval([layer.state for layer in cache]);check_cancel()
            else:
                self.model(mx.array([tail]),cache=cache)
                mx.eval([layer.state for layer in cache]);check_cancel()
        self.entries[key]=(tokens,cache)
        if base_entry:
            self.part_entries[key]=base_entry;self.part_entries.move_to_end(key)
            while len(self.part_entries)>8:self.part_entries.popitem(last=False)
        while len(self.entries)>self.limit:self.entries.popitem(last=False)
        return len(tokens)

    def fork(self,prompt,source,target,kind='plain',check_cancel=lambda:None):
        key=(source,target,kind)
        choices=[(self.entries,key,self.entries.get(key)),(self.part_entries,key,self.part_entries.get(key))]
        if kind in ('quantity','quantity_context','lexical','reference'):
            base=(source,target,'plain');choices.append((self.entries,base,self.entries.get(base)))
        if not any(entry is not None for _,_,entry in choices):return prompt,{},0
        tokens=encode_prompt(self.tokenizer,prompt)
        for entries,entry_key,entry in choices:
            if entry is None:continue
            prefix,cache=entry
            if len(tokens)<=len(prefix) or tuple(tokens[:len(prefix)])!=prefix:continue
            import mlx.core as mx
            entries.move_to_end(entry_key)
            return mx.array(tokens[len(prefix):]),{'prompt_cache':_fork_cache(cache,check_cancel)},len(prefix)
        return prompt,{},0

    def fork_lexical(self,prompt,messages,source,target,check_cancel):
        check_cancel()
        prefix=lexical_instruction_prefix(self.tokenizer,messages,source,target)
        tokens=encode_prompt(self.tokenizer,prompt)
        if not prefix or len(tokens)<=len(prefix) or tuple(tokens[:len(prefix)])!=prefix:
            return self.fork(prompt,source,target,'lexical',check_cancel)
        contextual = 'reference_context' in json.loads(messages[1]['content'])
        if contextual:
            # Keep exactly the baseline 128-token prefill boundaries. Arbitrary
            # cache cut points can alter hybrid model arithmetic and its output.
            base_key=(source,target,'plain')
            base=self.entries.get(base_key)
            if not base or tuple(prefix[:len(base[0])])!=base[0]:
                return self.fork(prompt,source,target,'lexical',check_cancel)
            size=len(base[0])+(len(prefix)-len(base[0]))//128*128
            if size<=len(base[0]):return self.fork(prompt,source,target,'lexical',check_cancel)
            prefix=prefix[:size]
            self.entries.move_to_end(base_key)
        key=(source,target,prefix)
        entry=self.lexical_entries.get(key)
        import mlx.core as mx
        if entry is None:
            from mlx_lm.models.cache import make_prompt_cache
            bases=[self.entries.get((source,target,kind)) for kind in ('lexical','plain')]
            candidates=[base for base in bases if base and tuple(prefix[:len(base[0])])==base[0]]
            candidates.extend(value for (s,t,_),value in self.lexical_entries.items()
                              if s==source and t==target and len(value[0])<=len(prefix) and tuple(prefix[:len(value[0])])==value[0])
            if candidates:
                old,old_cache=max(candidates,key=lambda value:len(value[0]));offset=len(old);cache=_fork_cache(old_cache,check_cancel)
            else:offset=0;cache=make_prompt_cache(self.model)
            opening=None if contextual else lexical_instruction_prefix(self.tokenizer,messages,source,target,open_ended=True)
            checkpoints=[]
            if opening and offset<=len(opening)<len(prefix) and prefix[:len(opening)]==opening:checkpoints.append((opening,True))
            checkpoints.append((prefix,False))
            for checkpoint,retain_copy in checkpoints:
                for start in range(offset,len(checkpoint),128):
                    check_cancel();self.model(mx.array([checkpoint[start:start+128]]),cache=cache)
                    mx.eval([layer.state for layer in cache])
                check_cancel();offset=len(checkpoint)
                self.lexical_entries[(source,target,checkpoint)]=(checkpoint,_fork_cache(cache,check_cancel) if retain_copy else cache)
                while len(self.lexical_entries)>8:self.lexical_entries.popitem(last=False)
            entry=self.lexical_entries[key]
        self.lexical_entries.move_to_end(key)
        return mx.array(tokens[len(prefix):]),{'prompt_cache':_fork_cache(entry[1],check_cancel)},len(prefix)
