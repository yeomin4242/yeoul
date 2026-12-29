"""Qwen 3.8 27B (MLX) resident LLM worker for live translation, summaries, and Q&A."""
import importlib.metadata
import json
import os
from pathlib import Path
import time


def build_llm_messages(request):
    """Build chat messages and extract optional subject reference for any LLM op."""
    from server.intelligence.meeting_context import translation_messages
    from server.intelligence.questions import question_messages
    from server.intelligence.summary_prompt import summary_messages
    from server.intelligence.term_suggestions import term_messages

    op = request.get('op')
    subject_reference = None
    if op is None and isinstance(request.get('context'), dict) and '_subject_reference' in request['context']:
        subject_reference = request['context']['_subject_reference']
        request = {
            **request,
            'context': {k: v for k, v in request['context'].items() if k != '_subject_reference'},
        }

    if op in ('summary', 'question', 'notes_revision', 'refine_transcript', 'batch_translate', 'refine_and_translate') or request.get('source_parts') is not None:
        messages = []
    else:
        messages = translation_messages(
            request['text'],
            request['language_name'],
            request['target_language_name'],
            request.get('context'),
            request.get('source_language'),
            request.get('target_language'),
        )

    if request.get('source_parts') is not None:
        from server.translation.part_translation import fragment_messages, messages as part_messages
        if type(request.get('translate_part')) is int:
            messages = fragment_messages(
                request['source_parts'],
                request['translate_part'],
                request['language_name'],
                request['target_language_name'],
                request.get('context'),
                request.get('source_language'),
                request.get('target_language'),
            )
        else:
            messages = part_messages(
                request['source_parts'],
                request['language_name'],
                request['target_language_name'],
                request.get('context'),
                request.get('source_language'),
                request.get('target_language'),
                retry=request.get('part_retry') is True,
            )

    if op == 'summary':
        messages = summary_messages(
            request['text'],
            request.get('stage', 'final'),
            request.get('style', 'structured'),
            request.get('language', 'ko'),
            request.get('template'),
            request.get('personal_context'),
            retry_hint=request.get('retry_hint'),
        )
    elif op == 'question':
        if request.get('stage') == 'vocabulary':
            messages = term_messages(request['entries'], request['question'])
        else:
            messages = question_messages(
                request['entries'],
                request['question'],
                request.get('stage', 'answer'),
                request.get('language', 'ko'),
                request.get('history'),
                request.get('preparation_context'),
                request.get('live', False),
            )
    elif op == 'notes_revision':
        from server.intelligence.notes_revision_prompt import messages as revision_messages
        messages = revision_messages(
            request['notes'],
            request['evidence'],
            request['feedback'],
            request.get('language', 'ko'),
            request.get('stage', 'final'),
        )
    elif op == 'refine_transcript':
        from server.intelligence.transcript_refine import refine_messages
        messages = refine_messages(
            request['items'],
            language=request.get('language', ''),
            meeting_title=request.get('meeting_title', ''),
            topic=request.get('topic', ''),
            resources=request.get('resources') or (),
            glossary_entries=request.get('glossary_entries') or (),
        )
    elif op == 'batch_translate':
        from server.intelligence.transcript_refine import batch_translate_messages
        messages = batch_translate_messages(
            request['items'],
            source_language=request['source_language_name'],
            target_language=request['target_language_name'],
            meeting_title=request.get('meeting_title', ''),
            topic=request.get('topic', ''),
            resources=request.get('resources') or (),
            glossary_entries=request.get('glossary_entries') or (),
        )
    elif op == 'refine_and_translate':
        from server.intelligence.transcript_refine import refine_and_translate_messages
        messages = refine_and_translate_messages(
            request['items'],
            source_language=request['source_language_name'],
            target_language=request['target_language_name'],
            meeting_title=request.get('meeting_title', ''),
            topic=request.get('topic', ''),
            resources=request.get('resources') or (),
            glossary_entries=request.get('glossary_entries') or (),
        )

    if op is None and request.get('polarity_retry') is True:
        from server.translation.translation_fidelity import polarity_retry_messages
        messages = polarity_retry_messages(messages, request['text'], request['language_name'], request['target_language_name'])
    if op is None and request.get('subject_retry') is True:
        from server.translation.translation_subjects import retry_messages
        messages = retry_messages(messages, request['text'], request['language_name'], request['target_language_name'])
    if op is None and not request.get('source_parts'):
        from server.translation.translation_subjects import impersonal_messages, reference_messages, validate_subject_reference
        if subject_reference is not None and validate_subject_reference(subject_reference, request['text']) is not None:
            messages = reference_messages(
                messages,
                request['text'],
                request['language_name'],
                request['target_language_name'],
                subject_reference,
                retry=request.get('subject_retry') is True,
            )
        else:
            messages = impersonal_messages(
                messages,
                request['text'],
                request['language_name'],
                request['target_language_name'],
                retry=request.get('subject_retry') is True,
            )

    return request, messages, subject_reference


def compute_token_limit(request, live=True):
    from server.intelligence.summary_prompt import summary_token_limit

    op = request.get('op')
    if op == 'question':
        if request.get('live') and request.get('stage') == 'answer':
            return 1536
        return 3072 if request.get('stage') == 'answer' else 2048
    if op == 'summary':
        return summary_token_limit(request.get('stage', 'final'), request.get('style', 'structured'))
    if op == 'notes_revision':
        return 4096 if request.get('stage') == 'final' else 2048
    if op in ('refine_transcript', 'batch_translate', 'refine_and_translate'):
        return 3072
    return 512 if live else 256


class QwenLlmWorker:
    def __init__(self, root, args):
        self.root = root
        self.args = args
        self.mx = None
        self.model = None
        self.tokenizer = None
        self.resident_budget = 0
        self.translation_prefixes = None
        self.stream_generate = None
        self.make_sampler = None
        self.versions = {}

    def load(self):
        import mlx.core as mx
        from mlx_lm import load, stream_generate
        from mlx_lm.sample_utils import make_sampler
        from server.translation.mlx_residency import load_resident
        from server.translation.translation_prefix import TranslationPrefixCache

        if not mx.metal.is_available():
            raise RuntimeError('MLX Metal unavailable')
        self.mx = mx
        model_path = Path(os.environ.get('YEOUL_LLM_MODEL_PATH') or (self.root / 'work/model-cache/qwen'))
        self.model, self.tokenizer, self.resident_budget = load_resident(mx, load, model_path)
        self.translation_prefixes = TranslationPrefixCache(self.model, self.tokenizer)
        self.stream_generate = stream_generate
        self.make_sampler = make_sampler
        self.versions = {x: importlib.metadata.version(x) for x in ('mlx', 'mlx-lm')}

    def sync(self):
        self.mx.synchronize()

    def reset_peak_memory(self):
        self.mx.reset_peak_memory()

    def memory(self):
        return {
            'mlx_active_bytes': self.mx.get_active_memory(),
            'mlx_peak_bytes': self.mx.get_peak_memory(),
        }

    def ready_metadata(self):
        return {
            'resident_budget_bytes': self.resident_budget,
            'device': 'metal',
            'precision': '4bit',
            'versions': self.versions,
        }

    def _select_prefix_kind(self, request, messages, subject_reference, check_cancel):
        kind = (
            f"parts{len(request['source_parts'])}"
            if request.get('source_parts') and not request.get('part_retry') and type(request.get('translate_part')) is not int
            else 'plain'
        )
        if kind.startswith('parts') and kind != 'parts2':
            self.translation_prefixes.prepare(request['language_name'], request['target_language_name'], check_cancel, kind)
        if (
            request.get('polarity_parts') is True
            and len(request.get('source_parts', ())) == 2
            and (request['language_name'], request['target_language_name']) == ('Korean', 'English')
        ):
            from server.translation.translation_fidelity import annotations
            if any(annotations(part, 'Korean', 'English').get('negative_spans') for part in request['source_parts']):
                kind = 'negative_parts2_reference' if 'reference_context' in messages[0]['content'] else 'negative_parts2'
                self.translation_prefixes.prepare(request['language_name'], request['target_language_name'], check_cancel, kind)
        from server.translation.translation_numbers import INSTRUCTION as NUM_INSTRUCTION
        if not request.get('source_parts') and messages[0]['content'].endswith(NUM_INSTRUCTION):
            kind = 'quantity_context' if 'reference_context' in messages[0]['content'] else 'quantity'
        from server.translation.translation_lexicon import INSTRUCTION as LEXICAL_INSTRUCTION
        if not request.get('source_parts') and messages[0]['content'].endswith(LEXICAL_INSTRUCTION):
            kind = 'lexical'
        if kind == 'plain' and not request.get('source_parts') and 'reference_context' in messages[0]['content']:
            kind = 'reference'
            self.translation_prefixes.prepare(request['language_name'], request['target_language_name'], check_cancel, kind)
        if not request.get('source_parts') and not request.get('subject_retry') and 'subject_honorifics' in messages[0]['content']:
            kind = 'subject_reference' if 'reference_context' in messages[0]['content'] else 'subject'
            self.translation_prefixes.prepare(request['language_name'], request['target_language_name'], check_cancel, kind)
        if not request.get('source_parts') and not request.get('polarity_retry') and 'negative_spans' in messages[0]['content']:
            kind = 'negative_reference' if 'reference_context' in messages[0]['content'] else 'negative'
            self.translation_prefixes.prepare(request['language_name'], request['target_language_name'], check_cancel, kind)
        if (
            not request.get('source_parts')
            and (request['language_name'], request['target_language_name']) == ('Korean', 'English')
            and subject_reference is not None
        ):
            from server.translation.translation_subjects import validate_subject_reference
            if validate_subject_reference(subject_reference, request['text']) is not None:
                has_ref = 'reference_context' in json.loads(messages[1]['content'])
                kind = 'subject_evidence_reference' if has_ref else 'subject_evidence'
                self.translation_prefixes.prepare('Korean', 'English', check_cancel, kind)
        if (
            not request.get('source_parts')
            and not request.get('subject_retry')
            and (request['language_name'], request['target_language_name']) == ('Korean', 'English')
        ):
            from server.translation.translation_subjects import impersonal_eligible, validate_subject_reference
            if validate_subject_reference(subject_reference, request['text']) is None and impersonal_eligible(request['text']):
                has_ref = 'reference_context' in json.loads(messages[1]['content'])
                kind = 'subject_impersonal_reference' if has_ref else 'subject_impersonal'
                self.translation_prefixes.prepare('Korean', 'English', check_cancel, kind)
        return kind

    def handle(self, request, check_cancel, emit, begin, state):
        from server.translation.generation_policy import prefill_step_size
        from server.translation.model_output import VisibleText
        if not hasattr(self, '_proc'):
            import psutil
            self._proc = psutil.Process()

        if request.get('op') == 'prepare_translation_prefixes':
            pairs = request['pairs']
            if not isinstance(pairs, list) or len(pairs) > 8:
                raise ValueError('Invalid translation pairs')
            from server.translation.translation_prefix import prepared_kinds
            counts = []
            for source, target in pairs:
                kinds = (
                    ['plain'] if request.get('warmup_only') is True
                    else prepared_kinds(source, request.get('reference'), target=target)
                )
                counts.extend(self.translation_prefixes.prepare(source, target, check_cancel, kind) for kind in kinds)
            self.sync()
            emit({
                'type': 'result',
                'request_id': request['request_id'],
                'sample_id': request.get('sample_id', 'live'),
                'text': '',
                'elapsed_s': time.perf_counter() - begin,
                'prepared_prefixes': len(counts),
                'prefix_token_counts': counts,
            })
            return None

        if request.get('op') not in ('question', 'notes_revision', 'refine_transcript', 'batch_translate', 'refine_and_translate') and not request['text'].strip():
            emit({
                'type': 'result',
                'request_id': request['request_id'],
                'sample_id': request.get('sample_id', 'live'),
                'text': '',
                'elapsed_s': 0.0,
                'first_token_s': None,
                'first_visible_text_s': None,
                'skipped_empty_asr': True,
                'rss_bytes': self._proc.memory_info().rss,
                **self.memory(),
            })
            return None

        request, messages, subject_reference = build_llm_messages(request)
        prompt = self.tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
        cache_options = {}
        extra = {}
        if request.get('op') is None:
            kind = self._select_prefix_kind(request, messages, subject_reference, check_cancel)
            if kind == 'lexical':
                prompt, cache_options, cached = self.translation_prefixes.fork_lexical(
                    prompt, messages, request['language_name'], request['target_language_name'], check_cancel
                )
            else:
                prompt, cache_options, cached = self.translation_prefixes.fork(
                    prompt, request['language_name'], request['target_language_name'], kind, check_cancel
                )
            extra['cached_instruction_tokens'] = cached
            state['cached_instruction_tokens'] = cached

        token_limit = compute_token_limit(request, live=self.args.live)
        step_kw = (
            {'prefill_step_size': prefill_step_size(request)}
            if request.get('op') in (None, 'notes_revision') or (request.get('op') == 'question' and request.get('live') is True)
            else {}
        )
        raw_temp = request.get('temperature', 0.0)
        temp = float(raw_temp) if isinstance(raw_temp, (int, float)) and not isinstance(raw_temp, bool) and 0.0 <= float(raw_temp) <= 1.0 else 0.0
        generator = self.stream_generate(
            self.model,
            self.tokenizer,
            prompt,
            max_tokens=token_limit,
            sampler=self.make_sampler(temp=temp),
            prompt_progress_callback=check_cancel,
            **cache_options,
            **step_kw,
        )
        visible = VisibleText()
        pieces, last = [], None
        first_token = first_text = None
        try:
            for part in generator:
                check_cancel()
                state['generated_tokens'] = part.generation_tokens
                if first_token is None:
                    first_token = time.perf_counter() - begin
                text_delta = visible.push(part.text)
                if first_text is None and text_delta.strip():
                    first_text = time.perf_counter() - begin
                pieces.append(text_delta)
                if request.get('stream') and text_delta:
                    emit({
                        'type': 'delta',
                        'request_id': request['request_id'],
                        'sample_id': request.get('sample_id', 'live'),
                        'text_delta': text_delta,
                        'elapsed_s': time.perf_counter() - begin,
                    })
                last = part
        finally:
            generator.close()

        text = ''.join(pieces).strip()
        if last:
            extra.update({
                'prompt_tokens': last.prompt_tokens,
                'generation_tokens': last.generation_tokens,
                'prompt_tps': last.prompt_tps,
                'generation_tps': last.generation_tps,
                'finish_reason': last.finish_reason,
                'truncated': last.finish_reason == 'length',
            })
        return {'text': text, 'first_token_s': first_token, 'first_visible_text_s': first_text, **extra}
