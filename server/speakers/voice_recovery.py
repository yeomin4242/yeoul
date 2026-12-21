"""Opaque meeting-local recovery frames. No file or archive writes."""
import base64
import copy
from functools import lru_cache
import hashlib
import json
import re
import time
import zlib
import numpy as np
from cryptography.fernet import Fernet,InvalidToken
from .speakers import MODEL_PATH,SpeakerRegistry,Voice

MAX_TOKEN=14*1024*1024
MAX_PLAIN=24*1024*1024
TTL=3600
@lru_cache(maxsize=1)
def model_fingerprint():
    return 'campplus-full-channel-v1:'+ (hashlib.sha256(MODEL_PATH.read_bytes()).hexdigest() if MODEL_PATH.is_file() else 'unavailable')

def integer(value,low,high):
    if type(value) is not int or not low<=value<=high:raise ValueError('Invalid recovery integer')
    return value

def vector_bytes(value):
    array=np.asarray(value,dtype='<f4')
    if array.ndim!=1 or not 1<=len(array)<=512 or not np.isfinite(array).all() or not .999<=float(np.linalg.norm(array))<=1.001:raise ValueError('Invalid recovery vector')
    return base64.b64encode(array.tobytes()).decode('ascii')

def restore_vector(value,dimension):
    if not isinstance(value,str) or len(value)>2800:raise ValueError('Invalid recovery vector')
    raw=base64.b64decode(value,validate=True)
    if len(raw)!=dimension*4:raise ValueError('Invalid recovery dimensions')
    array=np.frombuffer(raw,dtype='<f4').copy();vector_bytes(array)
    return array

class VoiceRecovery:
    def __init__(self,token,model=None,clock=time.time):
        key=base64.urlsafe_b64encode(hashlib.sha256(b'yeoul-voice-recovery-v1\0'+token.encode()).digest())
        self.cipher=Fernet(key);self.model=model if model is not None else model_fingerprint();self.clock=clock

    def seal(self,session,identity,saved):
        registry=session.speakers
        pending=getattr(registry,'pending_voices',[])
        if len(registry.voices)+len(pending)>1024 or len(session.known_caption_keys)>100000:raise ValueError('Recovery capacity reached')
        all_voices=[*registry.voices,*pending]
        dimension=len(all_voices[0].samples[0]) if all_voices else 0
        voices=[{'number':v.number,'samples':[vector_bytes(x) for x in v.samples], 'channels':[vector_bytes(x) for x in v.channel_samples],'fullband':v.fullband} for v in registry.voices]
        # v2 keeps provisional acoustic identities separate from confirmed
        # references. v1 frames remain readable with an empty pending gallery.
        pending_data=[{'number':v.number,'samples':[vector_bytes(x) for x in v.samples], 'channels':[vector_bytes(x) for x in v.channel_samples],'fullband':v.fullband} for v in pending]
        payload={'version':2,'pending':pending_data,'model':self.model,'archive_epoch':getattr(session,'archive_voice_epoch',None),'identity':identity,'saved':saved,'languages':sorted(session.languages),'scope':registry.scope,'next':registry.next_number,'dimension':dimension,'voices':voices,'annotation_scope':session.annotation_scope,'annotations':session.annotations,'keys':sorted(session.known_caption_keys)}
        plain=json.dumps(payload,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        if len(plain)>MAX_PLAIN:raise ValueError('Recovery capacity reached')
        token=self.cipher.encrypt_at_time(zlib.compress(plain,1),int(self.clock())).decode('ascii')
        if len(token)>MAX_TOKEN:raise ValueError('Recovery capacity reached')
        return token

    def open(self,token,identity,saved,languages,floor=1,annotation_floor=0,archive_epoch=None):
        integer(floor,1,1_000_001);integer(annotation_floor,0,2**53-1)
        if not isinstance(token,str) or not 1<=len(token)<=MAX_TOKEN:raise ValueError('Invalid recovery token')
        try:
            compressed=self.cipher.decrypt_at_time(token.encode('ascii'),TTL,int(self.clock()))
            decoder=zlib.decompressobj();plain=decoder.decompress(compressed,MAX_PLAIN+1)
            if len(plain)>MAX_PLAIN or not decoder.eof or decoder.unused_data:raise ValueError('Recovery capacity reached')
            data=json.loads(plain)
        except (InvalidToken,UnicodeError,zlib.error,TypeError) as error:raise ValueError('Recovery unavailable') from error
        if not isinstance(data,dict) or type(data.get('version')) is not int or data.get('version') not in (1,2) or data.get('model')!=self.model or data.get('archive_epoch')!=archive_epoch or data.get('identity')!=identity or data.get('saved') is not saved or data.get('languages')!=sorted(languages):raise ValueError('Recovery context changed')
        scope=data.get('scope');annotation_scope=data.get('annotation_scope')
        if not isinstance(scope,str) or not re.fullmatch(r'[a-f0-9]{32}',scope) or not isinstance(annotation_scope,str) or not re.fullmatch(r'[A-Za-z0-9:_-]{1,320}',annotation_scope):raise ValueError('Invalid recovery scope')
        number=integer(data.get('next'),1,1_000_001);dimension=integer(data.get('dimension'),0,512)
        if number<floor:raise ValueError('Recovery is older than displayed numbers')
        voices=data.get('voices');pending=data.get('pending',[]) if data['version']==2 else [];keys=data.get('keys');annotations=data.get('annotations')
        if not isinstance(pending,list) or not isinstance(voices,list) or len(voices)+len(pending)>1024:raise ValueError('Invalid recovery collection')
        if not isinstance(voices,list) or not 0<=len(voices)<=1024 or not isinstance(keys,list) or len(keys)>100000 or any(not isinstance(k,str) or not 1<=len(k)<=320 for k in keys):raise ValueError('Invalid recovery collection')
        if not isinstance(annotations,dict) or not {'revision','aliases','merges','overrides','bookmarks','raw_notes','can_undo','last_change'}<=set(annotations) or not all(isinstance(annotations[k],dict) for k in ('aliases','merges','overrides')) or not isinstance(annotations['bookmarks'],list) or not isinstance(annotations['raw_notes'],str) or len(annotations['raw_notes'])>50000:raise ValueError('Invalid recovery annotations')
        if integer(annotations['revision'],0,2**53-1)<annotation_floor:raise ValueError('Recovery is older than displayed metadata')
        if bool(voices or pending)!=(dimension>0):raise ValueError('Invalid recovery dimensions')
        registry=SpeakerRegistry(number);registry.scope=scope;seen=set()
        for target,items in [(registry.voices,voices),(registry.pending_voices,pending)]:
            for v in items:
                if not isinstance(v,dict):raise ValueError('Invalid recovery voice')
                ident=integer(v.get('number'),1,number-1)
                if ident in seen or type(v.get('fullband')) is not bool:raise ValueError('Invalid recovery voice')
                seen.add(ident);samples=v.get('samples');channels=v.get('channels')
                limit=1 if target is registry.pending_voices else 6
                if not isinstance(samples,list) or not 1<=len(samples)<=limit or not isinstance(channels,list) or len(channels)>limit:raise ValueError('Invalid recovery samples')
                target.append(Voice(ident,[restore_vector(x,dimension) for x in samples],[restore_vector(x,dimension) for x in channels],v['fullband']))
        registry.revision=1
        restored=copy.deepcopy(annotations);restored['can_undo']=False
        return registry,annotation_scope,restored,set(keys)

class CheckpointDelivery:
    """A metadata RPC succeeds only after the client cached the same revision."""
    def __init__(self,timeout=3):
        import asyncio
        from collections import OrderedDict
        self.pending=OrderedDict();self.revision=-1;self.changed=asyncio.Event();self.closed=False;self.timeout=timeout
    def register(self,identity,revision):
        self.pending[identity]=revision
        while len(self.pending)>16:self.pending.popitem(last=False)
    def acknowledge(self,identity):
        if not isinstance(identity,str) or not re.fullmatch(r'[a-f0-9]{32}',identity):raise ValueError('Invalid recovery acknowledgement')
        if identity in self.pending:self.revision=max(self.revision,self.pending[identity]);self.changed.set()
    async def wait(self,revision):
        import asyncio
        from server.storage.archive import LibraryError
        try:
            async with asyncio.timeout(self.timeout):
                while self.revision<revision and not self.closed:
                    self.changed.clear();await self.changed.wait()
            if self.closed:raise TimeoutError()
        except TimeoutError:raise LibraryError('화자·메모 복구 정보의 수신을 확인하지 못했습니다. 작성한 메모를 유지하고 연결을 확인한 뒤 다시 저장해 주세요.')
    def close(self):self.closed=True;self.changed.set()
