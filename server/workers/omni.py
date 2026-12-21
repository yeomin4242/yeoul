"""Meta Omnilingual ASR 2-stage Hybrid (CTC 1B v2 drafts + LLM 1B v2 finals) resident worker."""
import importlib.metadata
import os

from .base import decode_pcm16


class OmniAsrWorker:
    def __init__(self, root, args):
        self.root = root
        self.args = args
        self.torch = None
        self.model = None
        self.ctc_model = None
        self.omni_card = None
        self.dtype = None
        self.versions = {}

    def load(self):
        cache = self.root / 'work/model-cache'
        live_default = (
            'omniASR_LLM_1B_v2'
            if (cache / 'omniASR-LLM-1B-v2.pt').is_file() and (cache / 'omni-llm-1b-cards/local.yaml').is_file()
            else 'omniASR_CTC_1B_v2'
        )
        self.omni_card = self.args.omni_model_card or (live_default if self.args.live else 'omniASR_CTC_3B_v2')
        if self.omni_card == 'omniASR_LLM_1B_v2' and not all(
            (cache / name).is_file()
            for name in ('omniASR-LLM-1B-v2.pt', 'omniASR_tokenizer_written_v2.model', 'omni-llm-1b-cards/local.yaml')
        ):
            raise RuntimeError('Install the local LLM 1B speech model with: python -m tools.download_models omni-llm-1b')
        if self.omni_card == 'omniASR_CTC_1B_v2' and not all(
            (cache / name).is_file()
            for name in ('omniASR-CTC-1B-v2.pt', 'omniASR_tokenizer_written_v2.model', 'omni-1b-cards/local.yaml')
        ):
            raise RuntimeError('Install the local 1B speech model with: python -m tools.download_models omni-1b')

        os.environ['FAIRSEQ2_CACHE_DIR'] = str(cache / 'fairseq2')
        hybrid_ctc = bool(
            self.args.live
            and self.omni_card == 'omniASR_LLM_1B_v2'
            and (cache / 'omniASR-CTC-1B-v2.pt').is_file()
            and (cache / 'omni-1b-cards/local.yaml').is_file()
        )
        if hybrid_ctc:
            hybrid_dir = cache / 'omni-hybrid-cards'
            hybrid_dir.mkdir(parents=True, exist_ok=True)
            hybrid_yaml = (
                f"name: omniASR_LLM_1B_v2@user\n"
                f"checkpoint: {cache / 'omniASR-LLM-1B-v2.pt'}\n"
                f"---\n"
                f"name: omniASR_CTC_1B_v2@user\n"
                f"checkpoint: {cache / 'omniASR-CTC-1B-v2.pt'}\n"
                f"---\n"
                f"name: omniASR_tokenizer_written_v2@user\n"
                f"tokenizer: {cache / 'omniASR_tokenizer_written_v2.model'}\n"
            )
            card_file = hybrid_dir / 'local.yaml'
            if not card_file.is_file() or card_file.read_text('utf-8') != hybrid_yaml:
                card_file.write_text(hybrid_yaml, encoding='utf-8')
            os.environ['FAIRSEQ2_USER_ASSET_DIR'] = str(hybrid_dir)
        else:
            card_dir = (
                'omni-llm-1b-cards' if self.omni_card == 'omniASR_LLM_1B_v2'
                else 'omni-1b-cards' if self.omni_card == 'omniASR_CTC_1B_v2'
                else 'omni-cards'
            )
            os.environ['FAIRSEQ2_USER_ASSET_DIR'] = str(cache / card_dir)

        import torch
        from omnilingual_asr.models.inference.pipeline import ASRInferencePipeline

        self.torch = torch
        torch.set_num_threads(8)
        precision = os.environ.get('BENCH_OMNI_PRECISION', self.args.precision)
        use_bf16 = precision == 'bf16' or (
            precision == 'auto'
            and self.args.device == 'mps'
            and self.omni_card in ('omniASR_CTC_1B_v2', 'omniASR_LLM_1B_v2')
        )
        self.dtype = (
            torch.bfloat16 if use_bf16
            else torch.float32 if precision == 'fp32' or (self.args.device == 'cpu' and precision == 'auto')
            else torch.float16
        )
        self.model = ASRInferencePipeline(model_card=self.omni_card, device=self.args.device, dtype=self.dtype)
        if hybrid_ctc:
            self.ctc_model = ASRInferencePipeline(model_card='omniASR_CTC_1B_v2', device=self.args.device, dtype=self.dtype)
        self.versions = {x: importlib.metadata.version(x) for x in ('torch', 'fairseq2', 'omnilingual-asr')}

    def sync(self):
        if self.args.device == 'mps':
            self.torch.mps.synchronize()

    def reset_peak_memory(self):
        pass

    def memory(self):
        return {'mps_allocated_bytes': self.torch.mps.current_allocated_memory()} if self.args.device == 'mps' else {}

    def ready_metadata(self):
        return {
            'checkpoint': self.omni_card,
            **({'draft_checkpoint': 'omniASR_CTC_1B_v2'} if self.ctc_model is not None else {}),
            'device': self.args.device,
            'precision': str(self.dtype),
            'versions': self.versions,
        }

    def handle(self, request, check_cancel, emit, begin, state):
        waveform, extra = decode_pcm16(request)
        inputs = [{'waveform': waveform, 'sample_rate': 16000}]
        omni_lang = request.get('omni_lang')
        use_ctc = self.ctc_model is not None and (
            request.get('partial') is True
            or request.get('script_probe') is True
            or request.get('trace_script') is True
        )
        active_model = self.ctc_model if use_ctc else self.model
        active_card = 'omniASR_CTC_1B_v2' if use_ctc else self.omni_card
        omni_kw = {'lang': [omni_lang]} if (omni_lang and active_card == 'omniASR_LLM_1B_v2') else {}
        if request.get('trace_script') is True and self.args.live and active_card == 'omniASR_CTC_1B_v2':
            from server.asr.ctc_trace import capture_ctc_trace, TraceUnavailable
            with capture_ctc_trace(active_model, audio_frames=[len(waveform)]) as captured:
                transcripts = active_model.transcribe(inputs, batch_size=1)
            try:
                extra['ctc_trace'] = captured.validated(transcripts)[0]
            except TraceUnavailable:
                extra['ctc_trace_unavailable'] = True
        else:
            transcripts = active_model.transcribe(inputs, batch_size=1, **omni_kw)
        extra['omni_stage'] = 'ctc' if active_card == 'omniASR_CTC_1B_v2' else 'llm'
        return {
            'text': transcripts[0].strip(),
            'first_token_s': None,
            'first_visible_text_s': None,
            **extra,
        }
