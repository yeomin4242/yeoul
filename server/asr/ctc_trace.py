"""Optional same-forward Omni CTC emission evidence; never a source transcript.

The caller still executes the existing pipeline once. Metadata failures leave
that call unchanged and are reported by ``validated`` only after its original
transcript is available. Model-forward errors propagate normally.

Frame bounds are zero-based, half-open emission indices, not word timestamps.
No torch import, model loading, or extra forward occurs in this module.
"""
import copy
from contextlib import contextmanager


STRIDE_SAMPLES=320
RECEPTIVE_FIELD_SAMPLES=400
SAMPLE_RATE=16000
BLANK_ID=0
_CONTROL_NAMES=frozenset(('<s>','<pad>','</s>'))


class TraceUnavailable(ValueError):
    """Optional metadata is unavailable; keep the successful original transcript."""


def collapse_runs(ids):
    """Collapse adjacent IDs before dropping blank/control emissions."""
    runs=[]
    for frame,token_id in enumerate(ids):
        if type(token_id) is not int or token_id<0:raise TraceUnavailable('Invalid CTC token ID')
        if runs and runs[-1]['token_id']==token_id:runs[-1]['frame_end']=frame+1
        else:runs.append({'token_id':token_id,'frame_start':frame,'frame_end':frame+1})
    return runs


def _lengths(layout):
    values=getattr(layout,'seq_lens',None)
    if values is None:raise TraceUnavailable('Missing valid sequence lengths')
    result=[]
    for value in values:
        if isinstance(value,bool):raise TraceUnavailable('Boolean sequence length')
        length=int(value)
        if length!=value or length<=0:raise TraceUnavailable('Invalid sequence length')
        result.append(length)
    return result


class CTCTraceCapture:
    """Capture exactly one batch-one forward for the declared actual PCM scope."""
    def __init__(self,pipeline,audio_frames):
        self.pipeline=pipeline
        self.audio_frames=list(audio_frames)
        if (len(self.audio_frames)!=1 or type(self.audio_frames[0]) is not int
                or self.audio_frames[0]<RECEPTIVE_FIELD_SAMPLES):
            raise TraceUnavailable('Expected one actual 16 kHz audio sample count')
        tokenizer_model=getattr(getattr(pipeline,'tokenizer',None),'_model',None)
        self._lookup=getattr(tokenizer_model,'index_to_token',None)
        if not callable(self._lookup):raise TraceUnavailable('Resident character tokenizer lookup is unavailable')
        if self._lookup(BLANK_ID)!='<s>':raise TraceUnavailable('Unexpected local CTC blank vocabulary')
        if not callable(getattr(pipeline,'token_decoder',None)):raise TraceUnavailable('Missing resident token decoder')
        self._tokens={}
        self._traces=[]
        self.forward_calls=0
        self.unavailable_reason=None
        self._validated=False
        self._enabled=True

    def _invalidate(self,reason):
        # Store only a string. Exception tracebacks would retain the original
        # logits through the hook's local variables.
        if self.unavailable_reason is None:self.unavailable_reason=reason
        self._traces.clear()
        self._tokens.clear()

    def _token(self,token_id):
        if token_id not in self._tokens:self._tokens[token_id]=self._lookup(token_id)
        return self._tokens[token_id]

    def _hook(self,module,args,output):
        if not self._enabled:return None
        self.forward_calls+=1
        if self.unavailable_reason is not None:return None
        try:self._observe(args,output)
        except Exception as error:self._invalidate(f'{type(error).__name__}: {error}')
        # Never replace output or turn a metadata failure into a forward error.
        return None

    def _observe(self,args,output):
        if self._validated or self.forward_calls!=1:raise TraceUnavailable('Expected exactly one observed CTC forward')
        if not isinstance(output,tuple) or len(output)!=2 or len(args)<2:
            raise TraceUnavailable('Expected Wav2Vec2AsrModel logits/layout output')
        logits,layout=output
        if len(logits.shape)!=3 or logits.shape[0]!=1:
            raise TraceUnavailable('Expected batch-one time/vocabulary logits')
        input_lengths=_lengths(args[1]);output_lengths=_lengths(layout)
        if input_lengths!=self.audio_frames or len(output_lengths)!=1:
            raise TraceUnavailable('Forward audio does not match the declared input scope')
        audio_frames=input_lengths[0];length=output_lengths[0]
        expected=(audio_frames-RECEPTIVE_FIELD_SAMPLES)//STRIDE_SAMPLES+1
        if length!=expected or length>logits.shape[1]:
            raise TraceUnavailable('CTC frontend stride/layout does not match the pinned architecture')
        # Only tiny argmax IDs cross to CPU. No logits/tensor enters state.
        cpu_ids=logits.argmax(dim=-1)[0,:length].detach().cpu()
        runs=collapse_runs(cpu_ids.tolist())
        collapsed=cpu_ids[[run['frame_start']for run in runs]]
        # Use every collapsed ID, including controls, in the same resident
        # decoder as the public pipeline. Filter only the separate char trace.
        text=self.pipeline.token_decoder(collapsed)
        if not isinstance(text,str):raise TraceUnavailable('Token decoder did not return text')
        chars=[];skipped={'blank':0,'control':0,'unknown':0}
        for run in runs:
            token_id=run['token_id'];token=self._token(token_id)
            if token_id==BLANK_ID:skipped['blank']+=1;continue
            if token in _CONTROL_NAMES:skipped['control']+=1;continue
            if token=='<unk>':skipped['unknown']+=1;continue
            if not isinstance(token,str) or len(token)!=1:
                raise TraceUnavailable('A non-character token requires a different trace adapter')
            chars.append({**run,'char':token})
        self._traces.append({'text':text,'audio_frames':audio_frames,'ctc_frames':length,
            'sample_rate':SAMPLE_RATE,'stride_samples':STRIDE_SAMPLES,
            'receptive_field_samples':RECEPTIVE_FIELD_SAMPLES,
            'frame_center_offset_samples':(RECEPTIVE_FIELD_SAMPLES-1)/2,
            'blank_id':BLANK_ID,'runs':chars,'skipped_runs':skipped})

    def validated(self,transcripts):
        """Return compact evidence, or raise metadata-only TraceUnavailable."""
        if self.unavailable_reason is not None:raise TraceUnavailable(self.unavailable_reason)
        try:
            if isinstance(transcripts,str):raise TraceUnavailable('Pass the unchanged pipeline transcript list')
            texts=list(transcripts)
            if len(texts)!=1 or len(self._traces)!=1 or self.forward_calls!=1:
                raise TraceUnavailable('Missing or extra CTC forward rows')
            if self._traces[0]['text']!=texts[0]:
                raise TraceUnavailable('Trace text differs from the original pipeline transcript')
            result=copy.deepcopy(self._traces)
        except Exception as error:
            self._invalidate(f'{type(error).__name__}: {error}')
            raise TraceUnavailable(self.unavailable_reason) from None
        self._validated=True
        return result


class _UnavailableCapture:
    def __init__(self,reason):self.unavailable_reason=reason;self.forward_calls=0
    def validated(self,transcripts):raise TraceUnavailable(self.unavailable_reason)


@contextmanager
def capture_ctc_trace(pipeline,*,audio_frames):
    """Observe an optional request, remove its hook, and preserve model errors.

    with capture_ctc_trace(pipeline, audio_frames=[len(waveform)]) as capture:
        texts = pipeline.transcribe(inputs, batch_size=1)  # exactly once
        try: traces = capture.validated(texts)
        except TraceUnavailable: traces = None  # retain texts unchanged
    """
    capture=None;handle=None;reason=None
    try:
        capture=CTCTraceCapture(pipeline,audio_frames)
        handle=pipeline.model.register_forward_hook(capture._hook)
    except Exception as error:reason=f'{type(error).__name__}: {error}'
    if handle is None:
        yield _UnavailableCapture(reason or 'CTC trace hook is unavailable')
        return
    try:yield capture
    finally:
        capture._enabled=False
        try:handle.remove()
        except Exception as error:capture._invalidate(f'Hook cleanup unavailable: {type(error).__name__}')
